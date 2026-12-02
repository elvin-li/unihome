"""Bridge the rooted gateway's internal MQTT to the UniHome bus + Transport.

:class:`MqttBridge` subscribes to the in-gateway broker, decodes Zigbee reports
and MiBeacon BLE events (see :mod:`.converters`), publishes them on the
:class:`~unihome.core.bus.EventBus`, and keeps a device registry + prop cache.

:class:`GatewayRootTransport` is the :class:`~unihome.transports.base.Transport`
implementation: it drives the bridge and turns ``get_props`` / ``set_props`` /
``call_action`` into commands published back to the gateway, correlating the
replies that come back over the bus.

Nothing roots a device here; the gateway must already be rooted and its broker
reachable. Use :mod:`.root` / :mod:`.panel` for the (gated) rooting flow.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportHealth,
    TransportKind,
)
from unihome.net.backoff import Backoff
from unihome.transports.base import NotSupported, Transport, TransportError

from .converters import ble as ble_conv
from .converters import mgl03 as mgl03_conv
from .converters import zigbee as zigbee_conv
from .mqtt import AsyncMqttClient, MqttClient

_LOG = logging.getLogger(__name__)

ResMap = Mapping[str, tuple[int, int]]

# gateway topics the bridge works with (XG3-style). All overridable via config.
DEFAULT_SUB_TOPICS = ("zigbee/recv", "miio/report")
DEFAULT_ZIGBEE_SEND = "zigbee/send"
DEFAULT_MIIO_SEND = "miio/command"
CODE_TIMEOUT = -704001  # no confirmation from the gateway in time (local code)


@dataclass(slots=True)
class GatewayRootConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    client_id: str = "unihome-gwroot"
    subscribe_topics: tuple[str, ...] = DEFAULT_SUB_TOPICS
    zigbee_send_topic: str = DEFAULT_ZIGBEE_SEND
    miio_send_topic: str = DEFAULT_MIIO_SEND
    devices: list[DeviceInfo] = field(default_factory=list)
    res_map: ResMap | None = None
    get_timeout: float = 3.0
    set_timeout: float = 3.0
    cache_ttl: float = 30.0          # G3: cached props older than this are re-read
    reconnect_min: float = 1.0       # G1: backoff bounds after a lost broker connection
    reconnect_max: float = 60.0


class MqttBridge:
    """Decode broker traffic onto the bus; publish commands back."""

    def __init__(self, bus: EventBus, client: MqttClient, config: GatewayRootConfig) -> None:
        self.bus = bus
        self.client = client
        self.config = config
        self.devices: dict[str, DeviceInfo] = {d.did: d for d in config.devices}
        self.cache: dict[tuple[str, int, int], PropValue] = {}
        self.cache_ts: dict[tuple[str, int, int], float] = {}
        self.clock: Callable[[], float] = time.monotonic
        self.connected = False
        self.on_state: Callable[[bool], None] | None = None  # transport health hook
        self._stopping = False
        self._reconnect_task: asyncio.Task | None = None
        self._force_pair_until: float = 0.0
        self._bg_tasks: set[asyncio.Task] = set()
        self.reconnects = 0

    async def start(self) -> None:
        self._stopping = False
        self.client.on_message(self._on_message)
        hook = getattr(self.client, "on_close", None)
        if callable(hook):
            hook(self._on_lost)
        await self._open()
        if self.devices:
            self.bus.publish(DEVICES, (TransportKind.GATEWAY_ROOT, list(self.devices.values())))

    async def _open(self) -> None:
        await self.client.connect()
        await self.client.subscribe(list(self.config.subscribe_topics))
        self._set_connected(True)

    async def stop(self) -> None:
        self._stopping = True
        self._force_pair_until = 0.0
        for bt in list(self._bg_tasks):
            bt.cancel()
        self._bg_tasks.clear()
        task, self._reconnect_task = self._reconnect_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._set_connected(False)
        await self.client.disconnect()

    def fresh(self, tup: tuple[str, int, int]) -> bool:
        """True when a cached value exists and is younger than ``cache_ttl``."""
        ts = self.cache_ts.get(tup)
        if ts is None or tup not in self.cache:
            return False
        return (self.clock() - ts) < self.config.cache_ttl

    def _set_connected(self, value: bool) -> None:
        self.connected = value
        if self.on_state is not None:
            self.on_state(value)

    # -- G1: lost connection -> offline + backoff reconnect ----------------
    def _on_lost(self) -> None:
        if self._stopping or not self.connected:
            return
        _LOG.warning("gateway_root broker connection lost; reconnecting")
        self._set_connected(False)
        was_online = [d for d in self.devices.values() if d.online is not False]
        for dev in self.devices.values():
            dev.online = False
            self.bus.publish(AVAILABILITY, (dev.did, False, TransportKind.GATEWAY_ROOT))
        self.cache.clear()
        self.cache_ts.clear()
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.get_running_loop().create_task(
                self._reconnect([d.did for d in was_online]))

    async def _reconnect(self, restore: list[str]) -> None:
        backoff = Backoff(self.config.reconnect_min, self.config.reconnect_max, jitter="spread")
        while not self._stopping:
            await asyncio.sleep(backoff.current())
            if self._stopping:
                return
            try:
                await self.client.disconnect()
            except Exception:  # pragma: no cover - best effort cleanup
                pass
            try:
                await self._open()
            except Exception as exc:
                _LOG.info("gateway_root reconnect failed: %s", type(exc).__name__)
                backoff.failed()
                continue
            self.reconnects += 1
            for did in restore:
                dev = self.devices.get(did)
                if dev is not None and dev.online is not True:
                    dev.online = True
                    self.bus.publish(AVAILABILITY, (did, True, TransportKind.GATEWAY_ROOT))
            _LOG.info("gateway_root broker reconnected")
            return

    async def publish(self, topic: str, payload: bytes) -> None:
        await self.client.publish(topic, payload)

    def arm_force_pair(self, seconds: int = 60) -> None:
        """Accept joining Zigbee devices locally (8.0.2110 -> 8.0.2111) for ``seconds``."""
        self._force_pair_until = self.clock() + max(1, min(int(seconds), 254))

    def disarm_force_pair(self) -> None:
        self._force_pair_until = 0.0

    # -- inbound -----------------------------------------------------------
    def _on_message(self, topic: str, payload: bytes) -> None:
        try:
            if topic.endswith("zigbee/recv") or topic.startswith("zigbee"):
                self._handle_zigbee(payload)
            elif topic.endswith("miio/report") or "miio" in topic:
                self._handle_miio(payload)
        except Exception:  # a bad frame must never kill the reader loop
            _LOG.exception("bridge failed to handle message on %s", topic)

    def _maybe_force_pair(self, payload: bytes) -> None:
        if self._force_pair_until <= self.clock():
            return
        from unihome.net.jsonwire import dumps_bytes, loads_object

        from . import control as ctl

        data = loads_object(payload)
        if not isinstance(data, dict):
            return
        params = data.get("params")
        if not isinstance(params, list):
            return
        for item in params:
            if not isinstance(item, dict) or item.get("res_name") != ctl.RES_PAIR_DISCOVERED:
                continue
            mac_val = item.get("value")
            if not mac_val:
                continue
            reply = {
                "cmd": "write",
                "did": ctl.GATEWAY_DID,
                "params": [{"res_name": ctl.RES_PAIR_CMD, "value": mac_val}],
            }
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            t = loop.create_task(self.publish(self.config.zigbee_send_topic, dumps_bytes(reply)))
            self._bg_tasks.add(t)
            t.add_done_callback(self._bg_tasks.discard)

    def _handle_zigbee(self, payload: bytes) -> None:
        self._maybe_force_pair(payload)
        for pv in zigbee_conv.decode_report(payload, res_map=self.config.res_map):
            self._emit_prop(pv)
        for ev in zigbee_conv.decode_event(payload, res_map=self.config.res_map):
            self._touch(ev.did)
            self.bus.publish(EVENT, ev)

    def _handle_miio(self, payload: bytes) -> None:
        props, events = ble_conv.decode_ble_event(payload)
        for pv in props:
            self._emit_prop(pv)
        for ev in events:
            self._touch(ev.did)
            self.bus.publish(EVENT, ev)
        gw_did = next((d.did for d in self.devices.values() if mgl03_conv.is_mgl03(d.model)), None)
        for pv in mgl03_conv.decode_miio_props(payload, default_did=gw_did):
            self._emit_prop(pv)

    def _emit_prop(self, pv: PropValue) -> None:
        tup = (pv.key.did, pv.key.siid, pv.key.piid)
        self.cache[tup] = pv
        self.cache_ts[tup] = self.clock()
        self._touch(pv.key.did)
        self.bus.publish(PROP, pv)

    def _touch(self, did: str) -> None:
        """Register an unknown did and mark it online."""
        if did not in self.devices:
            self.devices[did] = DeviceInfo(did=did, model="", parent_did=self.config.host,
                                           online=True)
            self.bus.publish(AVAILABILITY, (did, True, TransportKind.GATEWAY_ROOT))
        elif self.devices[did].online is not True:
            self.devices[did].online = True
            self.bus.publish(AVAILABILITY, (did, True, TransportKind.GATEWAY_ROOT))


class GatewayRootTransport(Transport):
    kind = TransportKind.GATEWAY_ROOT

    def __init__(
        self,
        bus: EventBus,
        config: GatewayRootConfig | None = None,
        *,
        mqtt_client: MqttClient | None = None,
        bridge: MqttBridge | None = None,
    ) -> None:
        super().__init__(bus)
        self.config = config or GatewayRootConfig()
        if bridge is not None:
            self.bridge = bridge
        else:
            client = mqtt_client or AsyncMqttClient(
                self.config.host, self.config.port,
                client_id=self.config.client_id,
                username=self.config.username, password=self.config.password,
            )
            self.bridge = MqttBridge(bus, client, self.config)
        self.health = TransportHealth(kind=self.kind)
        self.bridge.on_state = self._on_bridge_state
        self._miio_req_id = 1000

    def _on_bridge_state(self, connected: bool) -> None:
        self.health.connected = connected
        self.health.state = "connected" if connected else "connecting"
        if not connected:
            self.health.last_error = "broker connection lost"
        else:
            self.health.last_error = ""

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        await self.bridge.start()
        self.health.connected = self.bridge.connected

    async def stop(self) -> None:
        await self.bridge.stop()
        self.health.connected = False
        self.health.state = "idle"

    # -- gateway control (PARITY P1-2) --------------------------------------
    async def control(self, action: str, *, did: str | None = None, seconds: int = 60,
                      dry_run: bool = True, confirm: str | None = None, root_word: str | None = None,
                      shell: Any = None) -> dict[str, Any]:
        """Pair / force pair / parent scan / stop / remove / reboot; a plan unless confirmed."""
        from . import control as ctl

        children = [d for d in self.bridge.devices if d.startswith("lumi.") and d != ctl.GATEWAY_DID]
        p = ctl.plan(action, self.config.host, did=did, seconds=seconds,
                     zigbee_send_topic=self.config.zigbee_send_topic, children=children)
        publish = self.bridge.publish if self.bridge.connected else None
        res = await ctl.execute(p, dry_run=dry_run, confirm=confirm, root_word=root_word,
                                publish=publish, shell=shell)
        if res.get("ran"):
            if action == "force_pair":
                self.bridge.arm_force_pair(seconds)
            elif action == "pair_stop":
                self.bridge.disarm_force_pair()
        return res

    # -- discovery ---------------------------------------------------------
    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.bridge.devices.values())

    def can_reach(self, did: str) -> bool:
        return self.bridge.connected and did in self.bridge.devices

    # -- control -----------------------------------------------------------
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        self._require_connected()
        pending = [k for k in keys if not self.bridge.fresh((k.did, k.siid, k.piid))]
        if pending:
            collected = await self._request_and_collect(pending, self.config.get_timeout)
        else:
            collected = {}
        out: list[PropValue] = []
        for k in keys:
            tup = (k.did, k.siid, k.piid)
            pv = collected.get(tup) or self.bridge.cache.get(tup)
            if pv is None:
                pv = PropValue(key=k, value=None, code=-1, source=self.kind)
            out.append(pv)
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        self._require_connected()
        by_did: dict[str, list[PropValue]] = {}
        for v in values:
            if self._is_ble(v.key.did):
                raise NotSupported(f"{v.key.did} is a BLE sensor; not writable via gateway")
            by_did.setdefault(v.key.did, []).append(v)
        want = {(v.key.did, v.key.siid, v.key.piid): v for v in values}
        # G2: listen before publishing so an echo during publish() is not lost
        collector, unsub = self._start_collect(set(want), self.config.set_timeout)
        try:
            for did, vs in by_did.items():
                if self._is_gateway_miio(did):
                    self._miio_req_id += 1
                    await self.bridge.publish(
                        self.config.miio_send_topic,
                        mgl03_conv.encode_miio_set(did, vs, req_id=self._miio_req_id),
                    )
                else:
                    await self.bridge.publish(
                        self.config.zigbee_send_topic, zigbee_conv.encode_set(did, vs))
        except BaseException:
            unsub()
            collector.cancel()
            raise
        echoes = await collector
        out: list[PropValue] = []
        for v in values:
            tup = (v.key.did, v.key.siid, v.key.piid)
            echo = echoes.get(tup)
            if echo is not None:
                out.append(echo)
            else:  # no confirmation: a timeout, so the router can count it and fail over
                out.append(PropValue(key=v.key, value=v.value, code=CODE_TIMEOUT,
                                     source=self.kind))
        return out

    async def call_action(self, call: ActionCall) -> dict:
        self._require_connected()
        if self._is_ble(call.did):
            raise NotSupported(f"{call.did} is a BLE device; actions not supported via gateway")
        await self.bridge.publish(self.config.zigbee_send_topic, zigbee_conv.encode_action(call))
        return {"code": 0, "did": call.did, "siid": call.siid, "aiid": call.aiid}

    @property
    def supports_push(self) -> bool:
        return True

    # -- internals ---------------------------------------------------------
    def _require_connected(self) -> None:
        if not self.bridge.connected:
            raise TransportError("gateway_root bridge is not connected")

    def _is_ble(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        return bool(dev and (dev.protocol == "ble" or did.startswith("blt.")))

    def _is_gateway_miio(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        return bool(dev and mgl03_conv.is_mgl03(dev.model))

    async def _request_and_collect(
        self, keys: list[PropKey], timeout: float
    ) -> dict[tuple[str, int, int], PropValue]:
        by_did: dict[str, list[PropKey]] = {}
        for k in keys:
            if self._is_ble(k.did):
                continue  # BLE is push-only; cache serves it
            by_did.setdefault(k.did, []).append(k)
        # BLE is push-only: never wait for a reply that cannot come
        want = {(k.did, k.siid, k.piid) for ks in by_did.values() for k in ks}
        # subscribe before publishing so no reply is missed
        collector, unsub = self._start_collect(want, timeout)
        try:
            for did, ks in by_did.items():
                if self._is_gateway_miio(did):
                    self._miio_req_id += 1
                    await self.bridge.publish(
                        self.config.miio_send_topic,
                        mgl03_conv.encode_miio_get(did, ks, req_id=self._miio_req_id),
                    )
                else:
                    await self.bridge.publish(
                        self.config.zigbee_send_topic, zigbee_conv.encode_get(did, ks))
        except BaseException:
            unsub()
            collector.cancel()
            raise
        return await collector

    def _start_collect(
        self, want: set[tuple[str, int, int]], timeout: float
    ) -> tuple[asyncio.Future[dict[tuple[str, int, int], PropValue]], Callable[[], None]]:
        """Subscribe to PROP *now* (synchronously) and return a task that
        resolves with the matching values once all arrived or on timeout."""
        got: dict[tuple[str, int, int], PropValue] = {}
        loop = asyncio.get_running_loop()
        if not want:
            f: asyncio.Future = loop.create_future()
            f.set_result(got)
            return f, lambda: None
        done = loop.create_future()

        def _h(pv: PropValue) -> None:
            tup = (pv.key.did, pv.key.siid, pv.key.piid)
            if tup in want:
                got[tup] = pv
                if want <= set(got) and not done.done():
                    done.set_result(None)

        unsub = self.bus.subscribe(PROP, _h)

        async def _wait() -> dict[tuple[str, int, int], PropValue]:
            try:
                await asyncio.wait_for(done, timeout)
            except TimeoutError:
                pass
            finally:
                unsub()
            return got

        task = loop.create_task(_wait())
        task.add_done_callback(lambda _t: unsub())  # also when cancelled before it ran
        return task, unsub
