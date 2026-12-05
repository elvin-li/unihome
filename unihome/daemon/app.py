"""Daemon: builds bus + hub from a factory, then exposes MQTT, HTTP and metrics."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .config import Config
from .interfaces import HubLike, StackFactory, health_rows
from .metrics import Metrics

if TYPE_CHECKING:
    from .bridge import MqttBridge
    from .http_api import HttpApi
    from .mqtt import MqttClient

_LOG = logging.getLogger(__name__)

_LAZY_IMPORTS = {
    "MqttBridge": (".bridge", "MqttBridge"),
    "HttpApi": (".http_api", "HttpApi"),
    "MqttClient": (".mqtt", "MqttClient"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_IMPORTS.get(name)
    if spec is not None:
        mod_name, attr = spec
        if mod_name == ".bridge":
            from . import bridge as mod
        elif mod_name == ".http_api":
            from . import http_api as mod
        else:
            from . import mqtt as mod
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _resolve_lazy(name: str) -> Any:
    val = globals().get(name)
    if val is not None:
        return val
    return __getattr__(name)


MqttFactory = Callable[[Config, "MqttBridge"], "MqttClient"]


def default_mqtt_factory(cfg: Config, bridge: MqttBridge) -> MqttClient:
    m = cfg.mqtt
    mqtt_cls = _resolve_lazy("MqttClient")
    return mqtt_cls(
        m.host, m.port,
        client_id=m.client_id or f"unihome-{cfg.node_id}",
        username=m.username, password=m.password, keepalive=m.keepalive,
        tls=m.tls, tls_insecure=m.tls_insecure, ca_file=m.ca_file,
        will_topic=bridge.status_topic, will_payload=b"offline", will_retain=True,
        on_connect=bridge.on_connect,
    )


class Daemon:
    __slots__ = ("cfg", "_stack_factory", "_mqtt_factory", "metrics", "hub", "bridge",
                 "mqtt", "http", "_stopped", "mqtt_start_timeout")

    def __init__(self, cfg: Config, *, stack_factory: StackFactory | None = None,
                 mqtt_factory: MqttFactory = default_mqtt_factory) -> None:
        self.cfg = cfg
        self._stack_factory = stack_factory
        self._mqtt_factory = mqtt_factory
        self.metrics = Metrics()
        self.hub: HubLike | None = None
        self.bridge: MqttBridge | None = None
        self.mqtt: MqttClient | None = None
        self.http: HttpApi | None = None
        self._stopped = asyncio.Event()
        self.mqtt_start_timeout = 5.0  # first-connect wait; the client keeps retrying afterwards

    def _health(self) -> dict[str, Any]:
        return {"mqtt": self.mqtt.connected if self.mqtt else None}

    async def start(self) -> None:
        cfg = self.cfg
        factory = self._stack_factory
        if factory is None:
            from .integration import default_stack_factory

            factory = default_stack_factory
        bus, hub = await factory(cfg)
        self.hub = hub
        await hub.start()
        try:
            self._register_gauges()
            if cfg.http.enabled:
                http_cls = _resolve_lazy("HttpApi")
                self.http = http_cls(cfg.http, hub, self.metrics, self._health)
                await self.http.start()
            if cfg.mqtt.enabled or (cfg.mqtt.enabled is None and cfg.mqtt.host):
                bridge_cls = _resolve_lazy("MqttBridge")
                self.bridge = bridge_cls(cfg, bus, hub, metrics=self.metrics)
                self.mqtt = self._mqtt_factory(cfg, self.bridge)
                self.bridge.bind(self.mqtt)
                self.bridge.attach()
                await self.mqtt.start(timeout=self.mqtt_start_timeout)
        except BaseException:
            await self.stop()
            raise
        _LOG.info("UniHome daemon started (node %s)", cfg.node_id)

    async def stop(self) -> None:
        if self.bridge:
            with contextlib.suppress(Exception):
                await self.bridge.stop()
        if self.mqtt:
            with contextlib.suppress(Exception):
                await self.mqtt.stop()
        if self.http:
            with contextlib.suppress(Exception):
                await self.http.stop()
        if self.hub:
            with contextlib.suppress(Exception):
                await self.hub.stop()
        self.bridge = self.mqtt = self.http = self.hub = None
        self._stopped.set()

    async def run_forever(self) -> None:
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, stop.set)
        await self.start()
        try:
            await stop.wait()
        finally:
            await self.stop()

    def _register_gauges(self) -> None:
        m = self.metrics
        m.describe("unihome_commands_total", "Commands handled, by result")
        m.describe("unihome_command_seconds", "Command round-trip time through the hub")
        m.describe("unihome_state_publishes_total", "State messages published to MQTT")
        m.describe("unihome_http_requests_total", "HTTP API requests")
        m.gauge_fn("unihome_mqtt_connected", "1 when the MQTT broker connection is up",
                   lambda: [({}, 1.0 if self.mqtt and self.mqtt.connected else 0.0)])
        m.gauge_fn("unihome_devices", "Devices known to the bridge",
                   lambda: [({}, float(len(self.bridge._devices)) if self.bridge else 0.0)])

        def transports() -> list[tuple[dict[str, str], float]]:
            return [({"transport": h.kind.value}, 1.0 if h.connected else 0.0)
                    for h in health_rows(self.hub)]

        def rtt() -> list[tuple[dict[str, str], float]]:
            return [({"transport": h.kind.value}, float(h.rtt_ms_ewma))
                    for h in health_rows(self.hub) if h.rtt_ms_ewma is not None]

        def errors() -> list[tuple[dict[str, str], float]]:
            return [({"transport": h.kind.value}, float(h.errors)) for h in health_rows(self.hub)]

        m.gauge_fn("unihome_transport_connected", "1 when a transport is connected", transports)
        m.gauge_fn("unihome_transport_rtt_ms", "Transport round-trip EWMA in milliseconds", rtt)
        m.gauge_fn("unihome_transport_errors", "Transport error count", errors)
