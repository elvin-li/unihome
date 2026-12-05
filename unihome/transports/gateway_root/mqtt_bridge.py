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

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    Event,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.net.backoff import Backoff, extended_delay
from unihome.net.engine import cancel_tasks, record_connected, record_error
from unihome.transports._common import normalize_excluded
from unihome.transports.base import (
    AmbiguousTransportError,
    NotSupported,
    Transport,
    TransportError,
    TransportHealth,
)

from .converters import ble as ble_conv
from .converters import mgl03 as mgl03_conv
from .converters import zigbee as zigbee_conv
from .mqtt import AsyncMqttClient, MqttClient

_LOG = logging.getLogger(__name__)

ResMap = Mapping[str, tuple[int, int]]

# gateway topics the bridge works with (XG3-style). All overridable via config.
DEFAULT_SUB_TOPICS = ("zigbee/send", "miio/report", "miio/command_ack")
DEFAULT_ZIGBEE_SEND = "zigbee/recv"
DEFAULT_MIIO_SEND = "miio/command"
CODE_TIMEOUT = -704001  # no confirmation from the gateway in time (local code)
CODE_NO_VALUE = -4001   # push-only device with no cached value yet
_CATALOG_KIND_CACHE: dict[str, str] = {}


def _catalog_kind(model: str | None) -> str:
    key = (model or "").strip()
    if not key:
        return ""
    cached = _CATALOG_KIND_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        from .converters import catalog as _cat

        cat = _cat.load()
        hit = cat.lookup(key) or cat.lookup(key.lower())
        kind = hit[1].kind if hit is not None else ""
    except Exception:
        kind = ""
    _CATALOG_KIND_CACHE[key] = kind
    return kind


def _wireless_switch_siid_map(model_low: str, has_urn: bool) -> dict[tuple[int, int], int]:
    """Map legacy lumi button ``(siid, eiid)`` keys to MIoT-Spec-V2 ``switch-sensor`` siids."""
    from .converters import catalog as _cat

    out: dict[tuple[int, int], int] = {}
    if model_low.startswith(("lumi.sensor_switch", "lumi.remote.b1")) or (
        has_urn and model_low.startswith("lumi.sensor_86sw1")
    ):
        k = _cat.lumi_key("13.1.85")
        if k is not None:
            out[k] = 2
        return out
    if not has_urn:
        return out
    if model_low.startswith(("lumi.sensor_86sw2", "lumi.remote.b286acn")):
        pairs: tuple[tuple[str, int], ...] = (("13.1.85", 2), ("13.2.85", 3), ("13.5.85", 4))
    elif model_low.startswith("lumi.remote.b286opcn01"):
        pairs = (("13.1.85", 2), ("13.2.85", 3))
    elif model_low.startswith("lumi.remote.b486opcn01"):
        pairs = (("13.1.85", 2), ("13.2.85", 3), ("13.3.85", 4), ("13.4.85", 5))
    elif model_low.startswith("lumi.remote.b686opcn01"):
        pairs = (
            ("13.1.85", 2), ("13.2.85", 3), ("13.3.85", 4),
            ("13.4.85", 5), ("13.6.85", 6), ("13.7.85", 7),
        )
    else:
        return out
    for res_name, siid in pairs:
        k = _cat.lumi_key(res_name)
        if k is not None:
            out[k] = siid
    return out


@dataclass(slots=True)
class GatewayRootConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    client_id: str = "unihome-gwroot"
    gateway_did: str | None = None
    subscribe_topics: tuple[str, ...] = DEFAULT_SUB_TOPICS
    zigbee_send_topic: str = DEFAULT_ZIGBEE_SEND
    zigbee_recv_topic: str = "zigbee/send"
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
        self._excluded: set[str] = set()
        self.cache: dict[tuple[str, int, int], PropValue] = {}
        self.cache_ts: dict[tuple[str, int, int], float] = {}
        self.clock: Callable[[], float] = time.monotonic
        self.connected = False
        self.on_state: Callable[[bool], None] | None = None  # transport health hook
        self._stopping = False
        self._reconnect_task: asyncio.Task | None = None
        self._force_pair_until: float = 0.0
        self._bg_tasks: set[asyncio.Task] = set()
        self._recent_events: dict[tuple[str, int, int], tuple[float, str]] = {}
        self.heard: set[str] = set()
        self.pending_miio_ids: set[int] = set()
        self._write_ack_cbs: list[Callable[[str, int, int, int], None]] = []
        self.reconnects = 0
        self.instance_id = f"{self.config.host}:{self.config.port}"
        self._origin: Any = self

    def on_write_ack(self, cb: Callable[[str, int, int, int], None]) -> Callable[[], None]:
        """Register a listener for ``miio/command_ack`` write confirmations."""
        self._write_ack_cbs.append(cb)

        def _unsub() -> None:
            try:
                self._write_ack_cbs.remove(cb)
            except ValueError:
                pass

        return _unsub

    def add_devices(self, devices: Iterable[DeviceInfo], *, gateway_did: str | None = None) -> int:
        """Seed or refresh gateway subdevices after cloud sync without clobbering live state."""
        if gateway_did and not self.config.gateway_did:
            self.config.gateway_did = gateway_did
        added = 0
        changed = False
        for d in devices:
            if not d.did or d.did in self._excluded:
                continue
            cur = self.devices.get(d.did)
            if cur is None:
                if len(self.devices) >= 4096:
                    break
                self.devices[d.did] = d
                added += 1
                changed = True
            elif not cur.model and d.model:
                self.devices[d.did] = d
                changed = True
        if changed and self.connected:
            self._emit_devices()
        return added

    def _emit_avail(self, did: str, online: bool) -> None:
        self.bus.publish(AVAILABILITY, AvailEvent(did, online, TransportKind.GATEWAY_ROOT, origin=self._origin))

    def _emit_devices(self) -> None:
        self.bus.publish(
            DEVICES,
            DevicesEvent(TransportKind.GATEWAY_ROOT, list(self.devices.values()), origin=self._origin),
        )

    async def start(self) -> None:
        self._stopping = False
        self.client.on_message(self._on_message)
        hook = getattr(self.client, "on_close", None)
        if callable(hook):
            hook(self._on_lost)
        try:
            await self._open()
        except Exception:
            # the gateway is down at boot: keep trying in the background (the caller still
            # sees this first failure), else it stays down until the entry is reloaded
            if not self._stopping and (self._reconnect_task is None or self._reconnect_task.done()):
                self._reconnect_task = asyncio.get_running_loop().create_task(
                    self._reconnect([], boot=True))
            raise
        if self.devices:
            self._emit_devices()

    async def _open(self) -> None:
        await self.client.connect()
        try:
            topics = list(self.config.subscribe_topics)
            if self.config.subscribe_topics == DEFAULT_SUB_TOPICS and "central/report" not in topics:
                topics.append("central/report")
            await self.client.subscribe(topics)
        except BaseException:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            raise
        self._set_connected(True)

    async def stop(self) -> None:
        self._stopping = True
        self._force_pair_until = 0.0
        bg = list(self._bg_tasks)
        self._bg_tasks.clear()
        await cancel_tasks(bg, exclude_current=False)
        task, self._reconnect_task = self._reconnect_task, None
        await cancel_tasks((task,), exclude_current=False)
        self._set_connected(False)
        await self.client.disconnect()

    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs during push decoding."""
        self._excluded = normalize_excluded(excluded)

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
            self._emit_avail(dev.did, False)
        self.cache.clear()
        self.cache_ts.clear()
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.get_running_loop().create_task(
                self._reconnect([d.did for d in was_online]))

    async def _reconnect(self, restore: list[str], *, boot: bool = False) -> None:
        """Reopen with backoff. ``boot``: the first start failed; retry quietly (debug logs
        only) and announce the devices once connected, as a successful start does."""
        backoff = Backoff(self.config.reconnect_min, self.config.reconnect_max, jitter="spread")
        fails = 1 if boot else 0
        if boot:
            backoff.failed()
        while not self._stopping:
            wait = extended_delay(backoff, fails)
            await asyncio.sleep(wait)
            if self._stopping:
                return
            try:
                await self.client.disconnect()
            except Exception:  # pragma: no cover - best effort cleanup
                pass
            try:
                await self._open()
            except Exception as exc:
                fails += 1
                if not boot and (fails <= 3 or fails % 10 == 0):
                    _LOG.info("gateway_root reconnect failed (%d): %s", fails, type(exc).__name__)
                else:
                    _LOG.debug("gateway_root reconnect failed (%d): %s", fails, type(exc).__name__)
                backoff.failed()
                continue
            self.reconnects += 1
            if boot:
                _LOG.debug("gateway_root broker connected after %d failed attempts", fails)
                if self.devices:
                    self._emit_devices()
                return
            for did in restore:
                dev = self.devices.get(did)
                if dev is not None and dev.online is not True:
                    dev.online = True
                    self._emit_avail(did, True)
            if fails >= 3:
                _LOG.info("gateway_root broker reconnected after %d failed attempts", fails)
            else:
                _LOG.info("gateway_root broker reconnected")
            fails = 0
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
            if _LOG.isEnabledFor(logging.DEBUG):
                _LOG.debug("gateway_root rx [%s] %s", topic, payload[:512].decode("utf-8", "replace"))
            if (
                topic in (self.config.zigbee_recv_topic, "zigbee/send", "zigbee/recv")
                or topic.endswith(("zigbee/send", "zigbee/recv"))
                or topic.startswith("zigbee")
            ):
                self._handle_zigbee(payload)
            elif (
                topic.endswith(("miio/report", "central/report"))
                or "miio" in topic
                or topic.startswith("central/")
            ):
                self._handle_miio(payload, topic=topic)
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
        from unihome.net.jsonwire import loads_object

        self._maybe_force_pair(payload)
        raw = loads_object(payload)
        if (
            isinstance(raw, dict)
            and raw.get("cmd") == "heartbeat"
            and not (isinstance(raw.get("did"), str) and raw.get("did"))
        ):
            params = raw.get("params")
            if isinstance(params, list):
                for entry in params:
                    if not isinstance(entry, dict):
                        continue
                    sub_did = entry.get("did")
                    if isinstance(sub_did, str) and sub_did:
                        sub = {"cmd": "heartbeat", **entry}
                        self._handle_zigbee_item(sub, sub)
            return
        decoded = raw if isinstance(raw, dict) else payload
        self._handle_zigbee_item(raw if isinstance(raw, dict) else None, decoded)

    def _handle_zigbee_item(self, raw: dict | None, decoded: dict | bytes) -> None:
        from .converters import catalog as _cat

        raw_did = raw.get("did") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and isinstance(raw_did, str) and raw_did:
            for k in ("params", "results", "res_list"):
                items = raw.get(k)
                if not isinstance(items, list):
                    continue
                for item in items:
                    if isinstance(item, dict) and item.get("res_name") == "8.0.2102":
                        val = str(item.get("value") or "").strip().lower()
                        if val == "offline":
                            self._mark_offline(raw_did)
                            return
                        if val == "online" and raw_did not in self._excluded:
                            self._touch(raw_did)
        dev = self.devices.get(raw_did) if isinstance(raw_did, str) else None
        model = (dev.model or None) if dev is not None else None
        m_low = (model or "").strip().lower()
        motion_lumi = _cat.lumi_key("3.1.85")
        illum_lumi = _cat.lumi_key("0.3.85")
        batt_lumi = _cat.lumi_key("8.0.2008")
        switch_lumi = _cat.lumi_key("13.1.85")
        is_miot_motion = bool(
            dev is not None
            and (
                m_low == "lumi.sensor_motion.v2"
                or (
                    dev.urn
                    and m_low.startswith(("lumi.sensor_motion", "lumi.motion."))
                )
            )
        )
        is_miot_magnet = bool(
            dev is not None
            and dev.urn
            and m_low.startswith(("lumi.sensor_magnet", "lumi.magnet."))
        )
        is_miot_wleak = bool(dev is not None and dev.urn and m_low.startswith("lumi.sensor_wleak"))
        is_miot_smoke = bool(dev is not None and dev.urn and m_low.startswith("lumi.sensor_smoke"))
        cmd = raw.get("cmd") if isinstance(raw, dict) else None
        rev_miot: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
        if dev is not None and dev.urn:
            for (m_siid, m_piid), (res_name, mode) in zigbee_conv.lumi_miot_prop_map(model).items():
                lk = _cat.lumi_key(res_name)
                if lk is not None:
                    rev_miot.setdefault(lk, []).append((m_siid, m_piid, mode))
        for pv in zigbee_conv.decode_report(decoded, res_map=self.config.res_map, model=model):
            if pv.key.did in self._excluded:
                continue
            prev_wleak = self.cache.get((pv.key.did, 2, 1)) if is_miot_wleak else None
            self._emit_prop(pv)
            if is_miot_motion:
                tup = (pv.key.siid, pv.key.piid)
                if tup == motion_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 1), bool(pv.value), source=pv.source))
                    if pv.value:
                        self.bus.publish(EVENT, Event(did=pv.key.did, siid=2, eiid=1, source=pv.source))
                elif tup == illum_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 2), pv.value, source=pv.source))
                elif tup == batt_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 3, 1), pv.value, source=pv.source))
            elif is_miot_magnet and pv.value is not None:
                tup = (pv.key.siid, pv.key.piid)
                if tup == motion_lumi:
                    # Legacy lumi 3.1.85: 1/True = open, 0/False = closed.
                    # MIoT magnet-sensor 2.1 (contact-state): True = closed, False = open.
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 1), not bool(pv.value), source=pv.source))
                elif tup == batt_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 3, 1), pv.value, source=pv.source))
            if rev_miot and pv.value is not None:
                for m_siid, m_piid, mode in rev_miot.get((pv.key.siid, pv.key.piid), ()):
                    self._emit_prop(PropValue(
                        PropKey(pv.key.did, m_siid, m_piid),
                        zigbee_conv.decode_miot_lumi_val(mode, pv.value),
                        source=pv.source,
                    ))
            if is_miot_wleak and motion_lumi is not None and (pv.key.siid, pv.key.piid) == motion_lumi and pv.value is not None:
                if pv.value:
                    self._emit_event(Event(did=pv.key.did, siid=2, eiid=1, source=pv.source), channel="zigbee")
                elif cmd != "heartbeat" or prev_wleak is None or bool(prev_wleak.value):
                    self._emit_event(Event(did=pv.key.did, siid=2, eiid=2, source=pv.source), channel="zigbee")
            elif is_miot_smoke and switch_lumi is not None and (pv.key.siid, pv.key.piid) == switch_lumi and pv.value:
                self._emit_event(Event(did=pv.key.did, siid=2, eiid=1, source=pv.source), channel="zigbee")
        switch_siid_map = _wireless_switch_siid_map(m_low, bool(dev is not None and dev.urn))
        _btn_eiid = {"single": 1, "double": 2, "hold": 3}
        for ev in zigbee_conv.decode_event(decoded, res_map=self.config.res_map, model=model):
            self._emit_event(ev, channel="zigbee")
            target_siid = switch_siid_map.get((ev.siid, ev.eiid))
            if target_siid is not None:
                a0 = ev.args[0] if ev.args and isinstance(ev.args[0], dict) else {}
                act = a0.get("action")
                act_short = (
                    act
                    if act in _btn_eiid
                    else next((s for s in _btn_eiid if isinstance(act, str) and act.endswith("_" + s)), None)
                )
                if act_short is not None:
                    self._emit_event(
                        Event(
                            did=ev.did,
                            siid=target_siid,
                            eiid=_btn_eiid[act_short],
                            args=[{"value": a0.get("value"), "button_action": act_short}],
                            source=ev.source,
                        ),
                        channel="zigbee",
                    )

    def _emit_event(self, ev: Event, *, channel: str) -> bool:
        if ev.did in self._excluded:
            return False
        now = self.clock()
        ekey = (ev.did, ev.siid, ev.eiid)
        prev = self._recent_events.get(ekey)
        if prev is not None and prev[1] != channel and (now - prev[0]) <= 1.0:
            self._recent_events.pop(ekey, None)
            return False
        if len(self._recent_events) >= 512:
            stale = [k for k, (ts, _ch) in self._recent_events.items() if (now - ts) > 2.0]
            for k in stale:
                self._recent_events.pop(k, None)
            if len(self._recent_events) >= 512:
                self._recent_events.clear()
        self._recent_events[ekey] = (now, channel)
        self._touch(ev.did)
        self.bus.publish(EVENT, ev)
        return True

    def _handle_miio_sync(self, data: dict[str, Any]) -> bool:
        """Handle ``_sync.ble_mesh_keep_alive``, ``_sync.ble_keep_alive``, and ``_sync.ble_mesh_offline``."""
        method = data.get("method")
        if method not in ("_sync.ble_mesh_keep_alive", "_sync.ble_keep_alive", "_sync.ble_mesh_offline"):
            return False
        raw_params = data.get("params")
        if isinstance(raw_params, list):
            items: list[Any] = raw_params
        elif isinstance(raw_params, dict):
            nested = raw_params.get("list")
            items = nested if isinstance(nested, list) else ([raw_params] if "did" in raw_params else [])
        else:
            items = []
        is_offline = method == "_sync.ble_mesh_offline"
        for entry in items:
            if isinstance(entry, dict):
                did = entry.get("did")
                rssi = entry.get("rssi")
            elif isinstance(entry, str):
                did = entry
                rssi = None
            else:
                continue
            if not isinstance(did, str) or not did or did in self._excluded:
                continue
            if is_offline:
                self._mark_offline(did)
                continue
            self._touch(did)
            if isinstance(rssi, (int, float)) and not isinstance(rssi, bool):
                dev = self.devices.get(did)
                if dev is not None:
                    dev.extra["rssi"] = rssi
        return True

    def _handle_miio(self, payload: bytes, *, topic: str = "miio/report") -> None:
        from unihome.net.jsonwire import loads_object

        gw_did = self.config.gateway_did or next(
            (
                d.did
                for d in self.devices.values()
                if mgl03_conv.is_gateway_model(d.model) or _catalog_kind(d.model) == "gateway"
            ),
            None,
        )
        if topic.endswith("command_ack"):
            data = loads_object(payload)
            req_id = data.get("id") if isinstance(data, dict) else None
            # Only handle miio/command_ack frames matching UniHome's own in-flight miio/command id;
            # gateway internal basic_app polls to sleepy Zigbee devices return default values on ack.
            if not (isinstance(req_id, int) and not isinstance(req_id, bool) and req_id in self.pending_miio_ids):
                return
            for pv in mgl03_conv.decode_miio_props(data, default_did=gw_did):
                if pv.key.did in self._excluded or pv.key.did.startswith("lumi."):
                    continue
                self._emit_prop(pv)
            for did, siid, piid, code in mgl03_conv.decode_miio_write_acks(data, default_did=gw_did):
                if did in self._excluded:
                    continue
                if code == 0:
                    self._touch(did)
                for cb in tuple(self._write_ack_cbs):
                    try:
                        cb(did, siid, piid, code)
                    except Exception:
                        pass
            return

        raw_obj = loads_object(payload)
        if isinstance(raw_obj, dict) and self._handle_miio_sync(raw_obj):
            return

        src_obj: Any = raw_obj if isinstance(raw_obj, dict) else payload
        ble_did, _ = ble_conv._frame(src_obj)
        ble_dev = self.devices.get(ble_did) if ble_did else None
        ble_model = (ble_dev.model or None) if ble_dev is not None else None
        props, events = ble_conv.decode_ble_event(src_obj, model=ble_model)
        for pv in props:
            if pv.key.did in self._excluded:
                continue
            self._emit_prop(pv)
        for ev in events:
            self._emit_event(ev, channel="miio")

        is_rpc_result = (
            isinstance(raw_obj, dict)
            and "result" in raw_obj
            and raw_obj.get("method") != "properties_changed"
        )
        for pv in mgl03_conv.decode_miio_props(src_obj, default_did=gw_did):
            if pv.key.did in self._excluded:
                continue
            if is_rpc_result and pv.key.did.startswith("lumi."):
                continue
            self._emit_prop(pv)
        for ev in mgl03_conv.decode_miio_events(src_obj, default_did=gw_did, known_dids=self.devices):
            self._emit_event(ev, channel="miio")

    def _mark_offline(self, did: str) -> None:
        if did in self._excluded:
            return
        self.heard.discard(did)
        dev = self.devices.get(did)
        if dev is None:
            if len(self.devices) >= 4096:
                return
            self.devices[did] = DeviceInfo(
                did=did, model="", parent_did=self.config.gateway_did, online=False
            )
            self._emit_avail(did, False)
        elif dev.online is not False:
            dev.online = False
            self._emit_avail(did, False)

    def _emit_prop(self, pv: PropValue) -> None:
        if pv.key.did in self._excluded:
            return
        tup = (pv.key.did, pv.key.siid, pv.key.piid)
        if pv.code == 0:
            now = self.clock()
            self.cache[tup] = pv
            self.cache_ts[tup] = now
            if len(self.cache) > 65536:
                ttl = self.config.cache_ttl
                stale = [k for k, ts in self.cache_ts.items() if (now - ts) >= ttl]
                for k in stale:
                    self.cache.pop(k, None)
                    self.cache_ts.pop(k, None)
                if len(self.cache) > 65536:
                    for k, _ in sorted(self.cache_ts.items(), key=lambda kv: kv[1])[:32768]:
                        self.cache.pop(k, None)
                        self.cache_ts.pop(k, None)
        self._touch(pv.key.did)
        self.bus.publish(PROP, pv)

    def _touch(self, did: str) -> None:
        """Register an unknown did and mark it online."""
        self.heard.add(did)
        if did not in self.devices:
            if len(self.devices) >= 4096:
                return
            self.devices[did] = DeviceInfo(
                did=did, model="", parent_did=self.config.gateway_did, online=True
            )
            self._emit_avail(did, True)
        elif self.devices[did].online is not True:
            self.devices[did].online = True
            self._emit_avail(did, True)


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
        if getattr(self.bridge, "_origin", self.bridge) is self.bridge:
            self.bridge._origin = self
        self.health = TransportHealth(
            kind=self.kind,
            instance_id=f"{self.config.host}:{self.config.port}",
        )
        self.bridge.on_state = self._on_bridge_state
        self._excluded: set[str] = set()
        self._miio_req_id = 1000
        self._last_op_rtt_ms: dict[str, float] = {}

    def _on_bridge_state(self, connected: bool) -> None:
        if connected:
            record_connected(self.health, state="connected", clock=None)
        else:
            record_error(self.health, "broker connection lost", count=False, disconnect=False)
            self.health.connected = False
            self.health.state = "connecting"
        gw_did = self.config.gateway_did or next(
            (
                d.did
                for d in self.bridge.devices.values()
                if mgl03_conv.is_gateway_model(d.model) or _catalog_kind(d.model) == "gateway"
            ),
            None,
        )
        if gw_did:
            self.bridge._emit_avail(gw_did, connected)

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

        children = [
            d
            for d in self.bridge.devices
            if d.startswith("lumi.") and d != ctl.GATEWAY_DID and d != self.config.gateway_did
        ]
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

    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks and bridge push decoding."""
        self._excluded = normalize_excluded(excluded)
        fn = getattr(self.bridge, "set_excluded", None)
        if callable(fn):
            fn(self._excluded)

    # -- discovery ---------------------------------------------------------
    def add_devices(self, devices: Iterable[DeviceInfo], *, gateway_did: str | None = None) -> int:
        return self.bridge.add_devices(devices, gateway_did=gateway_did)

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.bridge.devices.values())

    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the measured local RTT (ms) for ``did`` on this transport."""
        return self._last_op_rtt_ms.pop(did, None)

    def can_reach(self, did: str) -> bool:
        if not (self.bridge.connected and did not in self._excluded and did in self.bridge.devices):
            return False
        dev = self.bridge.devices.get(did)
        gw_did = self.config.gateway_did
        if (
            gw_did
            and dev is not None
            and did != gw_did
            and dev.parent_did not in (None, "", "0", gw_did)
            and self._is_mesh_subdevice(did)
        ):
            return did in self.bridge.heard
        return True

    # -- control -----------------------------------------------------------
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        self._require_connected()
        pending = [k for k in keys if not self.bridge.fresh((k.did, k.siid, k.piid))]
        t0 = time.monotonic()
        collected = await self._request_and_collect(pending, self.config.get_timeout) if pending else {}
        if collected:
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_rtt(rtt_ms, clock=None)
            for did_hit in {k[0] for k in collected}:
                self._last_op_rtt_ms[did_hit] = rtt_ms
        out: list[PropValue] = []
        cached_hit = False
        for k in keys:
            tup = (k.did, k.siid, k.piid)
            pv = collected.get(tup) or self.bridge.cache.get(tup)
            if pv is None:
                code = CODE_NO_VALUE if self._is_push_only_read(k.did) else -1
                pv = PropValue(key=k, value=None, code=code, source=self.kind)
                if code == CODE_NO_VALUE and k.did not in self._last_op_rtt_ms:
                    self._last_op_rtt_ms[k.did] = 0.2
            else:
                if tup not in collected:
                    cached_hit = True
                    self._last_op_rtt_ms.setdefault(k.did, 0.2)
            out.append(pv)
        if cached_hit and not collected and self.health.rtt_ms_ewma is None:
            self._record_rtt(0.2, clock=None)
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
        t0 = time.monotonic()
        def _encode_zigbee_set(did: str, items: list[Any]) -> bytes:
            dev = self.bridge.devices.get(did)
            model = (dev.model or None) if dev is not None else None
            return zigbee_conv.encode_set(did, items, model=model)

        echoes = await self._publish_and_collect(
            set(want),
            self.config.set_timeout,
            by_did,
            mgl03_conv.encode_miio_set,
            _encode_zigbee_set,
            write_values=want,
        )
        if echoes:
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_rtt(rtt_ms, clock=None)
            for did_hit in {k[0] for k in echoes}:
                self._last_op_rtt_ms[did_hit] = rtt_ms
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
        if self._is_gateway_miio(call.did):
            from unihome.net.jsonwire import dumps_bytes

            self._miio_req_id = (self._miio_req_id + 1) % 2_000_000_000 or 1
            topic = self.config.miio_send_topic
            payload = dumps_bytes({
                "id": int(self._miio_req_id),
                "method": "action",
                "params": {"did": call.did, "siid": call.siid, "aiid": call.aiid, "in": list(call.params)},
            })
        else:
            dev = self.bridge.devices.get(call.did)
            miot_map = zigbee_conv.lumi_miot_prop_map((dev.model or None) if dev is not None else None)
            mapped = miot_map.get((call.siid, 1)) if call.aiid == 1 else None
            if mapped is not None and mapped[0] in ("4.1.85", "4.2.85", "4.3.85") and mapped[1] == "bool":
                from .converters import catalog as _cat

                pv = self.bridge.cache.get((call.did, call.siid, 1))
                if pv is None:
                    lk = _cat.lumi_key(mapped[0])
                    if lk is not None:
                        pv = self.bridge.cache.get((call.did, lk[0], lk[1]))
                cur_val = pv.value if pv is not None else None
                if cur_val is None:
                    got = await self.get_props([PropKey(call.did, call.siid, 1)])
                    if got and got[0].code == 0:
                        cur_val = got[0].value
                target = not (cur_val is True or cur_val == 1)
                res = await self.set_props([PropValue(PropKey(call.did, call.siid, 1), target)])
                if not res or res[0].code != 0:
                    raise TransportError(f"gateway_root zigbee toggle failed: {res[0].code if res else -1}")
                return {"code": 0, "did": call.did, "siid": call.siid, "aiid": call.aiid}
            topic = self.config.zigbee_send_topic
            payload = zigbee_conv.encode_action(call)
        try:
            await self.bridge.publish(topic, payload)
        except TimeoutError as exc:
            raise AmbiguousTransportError(f"gateway_root action timed out: {exc}") from exc
        except (NotSupported, AmbiguousTransportError):
            raise
        except TransportError:
            raise
        except OSError as exc:
            if "not connected" in str(exc).lower():
                raise TransportError(str(exc)) from exc
            if "timeout" in str(exc).lower() or isinstance(exc.__cause__, TimeoutError):
                raise AmbiguousTransportError(f"gateway_root action timed out: {exc}") from exc
            raise TransportError(str(exc)) from exc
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
        if dev is None:
            return False
        proto = (dev.protocol or "").strip().lower()
        if proto in ("ble", "bt") or did.startswith("blt."):
            return True
        if proto in ("mesh", "ble_mesh"):
            return False
        return _catalog_kind(dev.model) == "ble"

    def _is_mesh_subdevice(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        if dev is None or mgl03_conv.is_gateway_model(dev.model) or _catalog_kind(dev.model) == "gateway":
            return False
        if (dev.protocol or "").strip().lower() in ("mesh", "ble_mesh"):
            return True
        urn = (dev.urn or "").strip().lower()
        if len(urn) >= 9 and urn[-9:-2] == ":0000c8" and all(c in "0123456789abcdef" for c in urn[-2:]):
            return True
        return _catalog_kind(dev.model) == "mesh"

    def _is_sleepy_zigbee(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        m = (dev.model or "").strip().lower()
        return m == "lumi.weather" or m.startswith((
            "lumi.sensor_",
            "lumi.weather.",
            "lumi.magnet.",
            "lumi.motion.",
            "lumi.vibration.",
            "lumi.remote.",
            "lumi.sen_ill.",
            "lumi.flood.",
            "lumi.airmonitor.",
            "lumi.lock.",
            "lumi.smoke.",
            "lumi.natgas.",
            "lumi.cube.",
        ))

    def _is_push_only_read(self, did: str) -> bool:
        return self._is_ble(did) or self._is_mesh_subdevice(did) or self._is_sleepy_zigbee(did)

    def _is_gateway_miio(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        if mgl03_conv.is_gateway_model(dev.model) or _catalog_kind(dev.model) == "gateway":
            return True
        if self._is_mesh_subdevice(did):
            return True
        return did.isdigit() and not did.startswith("lumi.")

    async def _request_and_collect(
        self, keys: list[PropKey], timeout: float
    ) -> dict[tuple[str, int, int], PropValue]:
        by_did: dict[str, list[PropKey]] = {}
        for k in keys:
            if self._is_push_only_read(k.did):
                continue  # BLE / BLE Mesh / sleepy Zigbee are push-only; cache serves them
            by_did.setdefault(k.did, []).append(k)
        # Never block 3s waiting for a reply that cannot come
        want = {(k.did, k.siid, k.piid) for ks in by_did.values() for k in ks}

        def _encode_zigbee_get(did: str, items: list[PropKey]) -> bytes:
            dev = self.bridge.devices.get(did)
            model = (dev.model or None) if dev is not None else None
            return zigbee_conv.encode_get(did, items, model=model)

        return await self._publish_and_collect(want, timeout, by_did,
                                               mgl03_conv.encode_miio_get, _encode_zigbee_get)

    async def _publish_and_collect(
        self, want: set[tuple[str, int, int]], timeout: float, by_did: dict[str, list[Any]],
        miio_encode: Callable[..., Any], zigbee_encode: Callable[[str, list[Any]], Any],
        *, write_values: Mapping[tuple[str, int, int], PropValue] | None = None,
    ) -> dict[tuple[str, int, int], PropValue]:
        """Listen for ``want`` first (so no reply is missed), publish one request per device
        (miio topic for the gateway itself, zigbee topic otherwise), return what came back."""
        collector, unsub = self._start_collect(want, timeout, write_values=write_values)
        sent_ids: list[int] = []
        try:
            for did, items in by_did.items():
                if self._is_gateway_miio(did):
                    self._miio_req_id = (self._miio_req_id + 1) % 2_000_000_000 or 1
                    rid = self._miio_req_id
                    sent_ids.append(rid)
                    self.bridge.pending_miio_ids.add(rid)
                    await self.bridge.publish(
                        self.config.miio_send_topic, miio_encode(did, items, req_id=rid))
                else:
                    await self.bridge.publish(self.config.zigbee_send_topic, zigbee_encode(did, items))
            return await collector
        finally:
            for rid in sent_ids:
                self.bridge.pending_miio_ids.discard(rid)
            unsub()
            if not collector.done():
                collector.cancel()

    def _start_collect(
        self,
        want: set[tuple[str, int, int]],
        timeout: float,
        *,
        write_values: Mapping[tuple[str, int, int], PropValue] | None = None,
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

        unsub_prop = self.bus.subscribe(PROP, _h)
        unsub_ack: Callable[[], None] | None = None
        if write_values is not None:
            def _ack_h(did: str, siid: int, piid: int, code: int) -> None:
                tup = (did, siid, piid)
                if tup in want and tup not in got:
                    orig = write_values.get(tup)
                    val = orig.value if orig is not None else None
                    got[tup] = PropValue(key=PropKey(did, siid, piid), value=val, code=code, source=self.kind)
                    if want <= set(got) and not done.done():
                        done.set_result(None)

            unsub_ack = self.bridge.on_write_ack(_ack_h)

        def _unsub_all() -> None:
            unsub_prop()
            if unsub_ack is not None:
                unsub_ack()

        async def _wait() -> dict[tuple[str, int, int], PropValue]:
            try:
                await asyncio.wait_for(done, timeout)
            except TimeoutError:
                pass
            finally:
                _unsub_all()
            return got

        task = loop.create_task(_wait())
        task.add_done_callback(lambda _t: _unsub_all())  # also when cancelled before it ran
        return task, _unsub_all
