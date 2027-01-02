"""Daemon: builds bus + hub from a factory, then exposes MQTT, HTTP and metrics."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from typing import Any

from .bridge import MqttBridge
from .config import Config
from .http_api import HttpApi
from .interfaces import HubLike, StackFactory, health_rows
from .metrics import Metrics
from .mqtt import MqttClient

_LOG = logging.getLogger(__name__)


MqttFactory = Callable[[Config, MqttBridge], MqttClient]


def default_mqtt_factory(cfg: Config, bridge: MqttBridge) -> MqttClient:
    m = cfg.mqtt
    return MqttClient(
        m.host, m.port,
        client_id=m.client_id or f"unihome-{cfg.node_id}",
        username=m.username, password=m.password, keepalive=m.keepalive,
        tls=m.tls, tls_insecure=m.tls_insecure, ca_file=m.ca_file,
        will_topic=bridge.status_topic, will_payload=b"offline", will_retain=True,
        on_connect=bridge.on_connect,
    )


class Daemon:
    __slots__ = (
        "_mqtt_factory",
        "_stack_factory",
        "_stopped",
        "bridge",
        "cfg",
        "http",
        "hub",
        "metrics",
        "mqtt",
        "mqtt_start_timeout",
    )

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
        try:
            await hub.start()
            self._register_gauges()
            if cfg.http.enabled:
                self.http = HttpApi(cfg.http, hub, self.metrics, self._health)
                await self.http.start()
            if cfg.mqtt.enabled or (cfg.mqtt.enabled is None and cfg.mqtt.host):
                self.bridge = MqttBridge(cfg, bus, hub, metrics=self.metrics)
                self.mqtt = self._mqtt_factory(cfg, self.bridge)
                self.bridge.bind(self.mqtt)
                self.bridge.attach()
                await self.mqtt.start(timeout=self.mqtt_start_timeout)
        except BaseException:
            await self.stop()
            raise
        _LOG.info("UniHome daemon started (node %s)", cfg.node_id)

    async def stop(self) -> None:
        bridge, self.bridge = self.bridge, None
        mqtt, self.mqtt = self.mqtt, None
        http, self.http = self.http, None
        hub, self.hub = self.hub, None
        try:
            if bridge:
                with contextlib.suppress(Exception):
                    await bridge.stop()
            if mqtt:
                with contextlib.suppress(Exception):
                    await mqtt.stop()
            if http:
                with contextlib.suppress(Exception):
                    await http.stop()
            if hub:
                with contextlib.suppress(Exception):
                    await hub.stop()
        finally:
            self._stopped.set()

    async def run_forever(self) -> None:
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        registered: list[signal.Signals] = []
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                continue
            registered.append(sig)
        try:
            await self.start()
            await stop.wait()
        finally:
            for sig in registered:
                with contextlib.suppress(NotImplementedError, RuntimeError):
                    loop.remove_signal_handler(sig)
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
