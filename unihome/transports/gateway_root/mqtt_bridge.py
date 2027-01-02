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
import contextlib
import logging
import math
import os
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Set as AbstractSet
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import islice
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.device_classify import (
    LUMI_MOTION_MODEL_PREFIXES,
    MAINS_OCCUPANCY_MODELS,
    is_sleepy_device_info,
)
from unihome.core.native import get_native_core
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    Event,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.net.backoff import Backoff, after_session, extended_delay, stable_after
from unihome.net.engine import cancel_tasks, finish_cleanup, format_host_port
from unihome.net.jsonwire import dumps_bytes, loads_object
from unihome.net.mqtt import MqttError
from unihome.transports._common import (
    is_sleepy_mesh_model,
    is_strict_int,
    mark_connected,
    mark_error,
    normalize_excluded,
    should_emit_prop,
)
from unihome.transports.base import (
    AmbiguousTransportError,
    NotSupported,
    Transport,
    TransportError,
    TransportHealth,
)

from . import control as _ctl
from .converters import ble as ble_conv
from .converters import catalog as _cat_conv
from .converters import mgl03 as mgl03_conv
from .converters import zigbee as zigbee_conv
from .mqtt import AsyncMqttClient, MqttClient

_LOG = logging.getLogger(__name__)
_NC = get_native_core()
_PROP_DIFF_CACHE_CLS = _NC.PropDiffCache


def _normalize_template_id(tpl: Any) -> int | str | None:
    if tpl is None or (isinstance(tpl, str) and not tpl.strip()):
        return None
    if is_strict_int(tpl):
        return tpl
    if isinstance(tpl, str):
        s = tpl.strip()
        return int(s) if (s.isascii() and s.isdigit() and len(s) <= 20) else s
    return None
_ZIGBEE_GATE_CLS = getattr(_NC, "NativeZigbeeTelemetryGate", None)
_NATIVE_PARSE_ZB = getattr(_NC, "parse_zigbee_report_py", None)

ResMap = Mapping[str, tuple[int, int]]

# gateway topics the bridge works with (XG3-style). All overridable via config.
DEFAULT_SUB_TOPICS = ("zigbee/send", "miio/report", "miio/command_ack")
DEFAULT_ZIGBEE_SEND = "zigbee/recv"
DEFAULT_MIIO_SEND = "miio/command"
CODE_TIMEOUT = -704001  # no confirmation from the gateway in time (local code)
CODE_NO_VALUE = -4001   # push-only device with no cached value yet
CODE_MESH_OFFLINE = -30013
_POLL_CACHE_TTL_S = 1.0
_MIIO_RPC_DEAD_COOLDOWN_S = 120.0
_MESH_READ_BACKOFF_S = 60.0
_PARENT_SCAN_PACE_EVERY = 4      # parent_scan: pause after this many reads
_PARENT_SCAN_PACE_S = 0.05       # so the gateway's Zigbee send queue is not flooded
_MAINS_MESH_SENSOR_MODELS = MAINS_OCCUPANCY_MODELS
_GROUP_FALLBACK_CODES = frozenset({
    CODE_MESH_OFFLINE,
    -704030013,
    -4004,
    -4003,
    CODE_NO_VALUE,
    -704040002,
    CODE_TIMEOUT,
})


def _partition_collected(
    collected: Mapping[tuple[str, int, int], PropValue],
) -> tuple[dict[tuple[str, int, int], PropValue], set[str], set[str]]:
    """Partition collected values and device outcomes in one pass."""
    ok: dict[tuple[str, int, int], PropValue] = {}
    seen_dids: set[str] = set()
    ok_dids: set[str] = set()
    for key, value in collected.items():
        did = key[0]
        seen_dids.add(did)
        if value.code == 0:
            ok[key] = value
            ok_dids.add(did)
    return ok, seen_dids, ok_dids


_LUMI_3_1_85 = _cat_conv.lumi_key("3.1.85")
_LUMI_0_3_85 = _cat_conv.lumi_key("0.3.85")
_LUMI_8_0_2008 = _cat_conv.lumi_key("8.0.2008")
_LUMI_13_1_85 = _cat_conv.lumi_key("13.1.85")
# Heartbeat-only diagnostic numeric deadbands: (deadband, force_interval_ms)
_HEARTBEAT_NUMERIC_DEADBANDS: dict[tuple[int, int], tuple[float, int]] = {
    k: v
    for k, v in (
        (_cat_conv.lumi_key("8.0.2006"), (1.0, 60_000)),   # chip temperature (°C)
        (_cat_conv.lumi_key("8.0.2007"), (3.0, 30_000)),   # Zigbee LQI
        (_cat_conv.lumi_key("8.0.2036"), (3.0, 30_000)),   # parent/RSSI diagnostic
    )
    if k is not None
}
_WS_SW1_MAP: dict[tuple[int, int], int] = {_LUMI_13_1_85: 2} if _LUMI_13_1_85 is not None else {}


def _ws_map(pairs: tuple[tuple[str, int], ...]) -> dict[tuple[int, int], int]:
    out: dict[tuple[int, int], int] = {}
    for res_name, siid in pairs:
        k = _cat_conv.lumi_key(res_name)
        if k is not None:
            out[k] = siid
    return out


_WS_SW2_MAP = _ws_map((("13.1.85", 2), ("13.2.85", 3), ("13.5.85", 4)))
_WS_B2_MAP = _ws_map((("13.1.85", 2), ("13.2.85", 3)))
_WS_B4_MAP = _ws_map((("13.1.85", 2), ("13.2.85", 3), ("13.3.85", 4), ("13.4.85", 5)))
_WS_B6_MAP = _ws_map((
    ("13.1.85", 2), ("13.2.85", 3), ("13.3.85", 4),
    ("13.4.85", 5), ("13.6.85", 6), ("13.7.85", 7),
))
_BTN_EIID: dict[str, int] = {"single": 1, "double": 2, "hold": 3}


def is_mesh_urn(urn: str) -> bool:
    """Return True when *urn* identifies a BLE Mesh device by its ``:0000c8xx`` suffix."""
    return len(urn) >= 9 and urn[-9:-2] == ":0000c8" and all(c in "0123456789abcdef" for c in urn[-2:])


def _wireless_switch_siid_map(model_low: str, has_urn: bool) -> dict[tuple[int, int], int]:
    """Map legacy lumi button ``(siid, eiid)`` keys to MIoT-Spec-V2 ``switch-sensor`` siids."""
    if model_low.startswith(("lumi.sensor_switch", "lumi.remote.b1")) or (
        has_urn and model_low.startswith("lumi.sensor_86sw1")
    ):
        return _WS_SW1_MAP
    if not has_urn:
        return {}
    if model_low.startswith(("lumi.sensor_86sw2", "lumi.remote.b286acn")):
        return _WS_SW2_MAP
    if model_low.startswith("lumi.remote.b286opcn01"):
        return _WS_B2_MAP
    if model_low.startswith("lumi.remote.b486opcn01"):
        return _WS_B4_MAP
    if model_low.startswith("lumi.remote.b686opcn01"):
        return _WS_B6_MAP
    return {}


@lru_cache(maxsize=512)
def _zigbee_model_traits(
    model_low: str, has_urn: bool
) -> tuple[bool, bool, bool, bool, dict[tuple[int, int], int]]:
    is_miot_motion = model_low == "lumi.sensor_motion.v2" or (
        has_urn and model_low.startswith(LUMI_MOTION_MODEL_PREFIXES)
    )
    is_miot_magnet = has_urn and model_low.startswith(("lumi.sensor_magnet", "lumi.magnet."))
    is_miot_wleak = has_urn and model_low.startswith("lumi.sensor_wleak")
    is_miot_smoke = has_urn and model_low.startswith("lumi.sensor_smoke")
    return (
        is_miot_motion,
        is_miot_magnet,
        is_miot_wleak,
        is_miot_smoke,
        _wireless_switch_siid_map(model_low, has_urn),
    )


def _is_connection_refused(exc: BaseException) -> bool:
    """Return True if *exc* or its short cause/context chain is a ConnectionRefusedError."""
    cur: BaseException | None = exc
    for _ in range(5):
        if cur is None:
            return False
        if isinstance(cur, ConnectionRefusedError):
            return True
        nxt = cur.__cause__ if cur.__cause__ is not None else cur.__context__
        cur = nxt if nxt is not cur else None
    return False


@dataclass(slots=True)
class GatewayRootConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    client_id: str = "unihome-gwroot"
    gateway_did: str | None = None
    model_class: str = ""
    gateway_token: str | None = field(default=None, repr=False)
    subscribe_topics: tuple[str, ...] = DEFAULT_SUB_TOPICS
    zigbee_send_topic: str = DEFAULT_ZIGBEE_SEND
    zigbee_recv_topic: str = "zigbee/send"
    miio_send_topic: str = DEFAULT_MIIO_SEND
    devices: list[DeviceInfo] = field(default_factory=list)
    res_map: ResMap | None = None
    get_timeout: float = 3.0
    mesh_get_timeout: float = 1.5
    set_timeout: float = 3.0
    partial_grace: float = 0.25
    cache_ttl: float = 30.0          # cached props older than this are re-read
    reconnect_min: float = 1.0       # backoff bounds after a lost broker connection
    reconnect_max: float = 60.0
    disconnect_grace: float = 0.0    # optional offline grace window (s) before marking offline
    auto_recover_mqtt: bool = False
    recover_min_failures: int = 3
    recover_boot_grace_s: float = 20.0
    recover_cooldown_s: float = 300.0
    recover_max_attempts: int = 3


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
        self.cache_from_push: dict[tuple[str, int, int], bool] = {}
        self.clock: Callable[[], float] = time.monotonic
        self.connected = False
        self.on_state: Callable[[bool], None] | None = None  # transport health hook
        self.on_pre_connected: Callable[[], Awaitable[None]] | None = None
        self.on_error: Callable[[BaseException], None] | None = None
        self.mqtt_recover: Callable[[], Awaitable[Any]] | None = None
        self.recovery_status: str = "idle"
        self.recovery_reason: str = ""
        self.recovery_hint: str = ""
        self.recovery_attempts: int = 0
        self.recovery_last_attempt_ts: float = 0.0
        self.recovery_last_ok_ts: float = 0.0
        self._recovery_last_mono: float = 0.0
        self._refused_streak: int = 0
        self._last_start_refused: bool = False
        self._recovery_lock = asyncio.Lock()
        self._stopping = False
        self._reconnect_task: asyncio.Task | None = None
        self._restore_pending: list[str] | None = None   # dids the last loss took offline
        self._disconnect_grace: asyncio.TimerHandle | None = None
        self._connected_at: float = 0.0
        self._gw_did_cache: str | None = None
        self._gw_did_dirty: bool = True
        self._force_pair_until: float = 0.0
        self._bg_tasks: set[asyncio.Task] = set()
        self._recent_events: dict[tuple[Any, ...], tuple[float, str]] = {}
        self._ble_frm_dedup: dict[tuple[str, int, int, str], float] = {}
        self.heard: set[str] = set()
        self.prop_pushed: set[str] = set()
        self.prop_pushed_keys: dict[str, set[tuple[int, int]]] = {}
        self.pending_miio_ids: set[int] = set()
        self.pending_miio_reads: set[int] = set()
        self.pending_miio_targets: dict[int, list[tuple[str, int, int]]] = {}
        self.miio_ack_seen: bool = False
        self.mesh_group_members: dict[str, list[str]] = {}
        self._write_ack_cbs: list[Callable[[str, int, int, int], None]] = []
        self._prop_cbs: list[Callable[[PropValue], None]] = []
        self._prop_diff = _PROP_DIFF_CACHE_CLS(32768)
        self._zigbee_gate: Any = _ZIGBEE_GATE_CLS(16384) if _ZIGBEE_GATE_CLS is not None else None
        self.reconnects = 0
        self.instance_id = format_host_port(self.config.host, self.config.port)
        self._origin: Any = self
        self._unsub_prop: Callable[[], None] | None = self.bus.subscribe(PROP, self._on_bus_prop)
        self._index_group_members(self.devices.values())

    def on_write_ack(self, cb: Callable[[str, int, int, int], None]) -> Callable[[], None]:
        """Register a listener for ``miio/command_ack`` write confirmations."""
        self._write_ack_cbs.append(cb)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._write_ack_cbs.remove(cb)

        return _unsub
    def on_prop(self, cb: Callable[[PropValue], None]) -> Callable[[], None]:
        """Register a listener for ``PropValue`` updates decoded by this bridge."""
        self._prop_cbs.append(cb)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._prop_cbs.remove(cb)

        return _unsub
    def recovery_snapshot(self) -> dict[str, Any]:
        """Return secret-free status of optional local MQTT broker recovery."""
        return {
            "enabled": bool(self.config.auto_recover_mqtt),
            "status": self.recovery_status,
            "reason": self.recovery_reason,
            "hint": self.recovery_hint,
            "attempts": int(self.recovery_attempts),
            "max_attempts": int(self.config.recover_max_attempts),
            "cooldown_s": float(self.config.recover_cooldown_s),
            "last_attempt_ts": float(self.recovery_last_attempt_ts),
            "last_ok_ts": float(self.recovery_last_ok_ts),
        }
    def set_auto_recover_mqtt(self, enabled: bool) -> None:
        """Toggle automatic local MQTT recovery live; re-enabling clears backoff/terminal state."""
        on = bool(enabled)
        self.config.auto_recover_mqtt = on
        if on:
            self.recovery_attempts = 0
            self._recovery_last_mono = 0.0
            if self.recovery_status not in ("idle", "recovering", "recovered", "already_listening"):
                self.recovery_status = "idle"
                self.recovery_reason = ""
                self.recovery_hint = ""
    def _clear_recovery_error(self) -> None:
        self._refused_streak = 0
        self.recovery_attempts = 0
        self._recovery_last_mono = 0.0
        if self.recovery_status not in ("idle", "recovered", "already_listening"):
            self.recovery_status = "idle"
            self.recovery_reason = ""
            self.recovery_hint = ""
    def _restore_devices_online(self, restore: Iterable[str] | None = None) -> None:
        gw_did = self._gateway_did()
        target_dids = list(restore) if restore is not None else [
            did for did, dev in self.devices.items() if dev.online is False
        ]
        for did in target_dids:
            dev = self.devices.get(did)
            if dev is None or dev.online is True:
                continue
            if not (
                not gw_did
                or did == gw_did
                or did.startswith("lumi.")
                or (
                    dev.parent_did == gw_did
                    if self._is_mesh_dev(dev)
                    else dev.parent_did in (None, "", "0", gw_did)
                )
            ):
                continue
            dev.online = True
            self._emit_avail(did, True)
    async def trigger_mqtt_recovery(
        self,
        *,
        force: bool = False,
        recover_fn: Callable[[], Awaitable[Any]] | None = None,
    ) -> Any:
        """Run one serialized local MQTT recovery attempt and optionally reconnect immediately."""
        from .root import MqttRecoveryResult

        fn = recover_fn or self.mqtt_recover
        if fn is None:
            return MqttRecoveryResult(
                status="unsupported_model",
                ok=False,
                reason="no MQTT recovery handler configured",
                hint="请确认网关已接入并具备管理权限。",
            )
        async with self._recovery_lock:
            self.recovery_status = "recovering"
            self.recovery_attempts += 1
            self._recovery_last_mono = self.clock()
            self.recovery_last_attempt_ts = time.time()
            try:
                res = await fn()
            except Exception as exc:
                res = MqttRecoveryResult(
                    status="start_failed",
                    ok=False,
                    reason=f"recovery raised {type(exc).__name__}",
                    hint="请检查网关网络与管理权限后手动重试。",
                )
            self.recovery_status = str(getattr(res, "status", "start_failed"))
            self.recovery_reason = str(getattr(res, "reason", "") or "")[:200]
            self.recovery_hint = str(getattr(res, "hint", "") or "")[:240]
            if getattr(res, "ok", False):
                self.recovery_last_ok_ts = time.time()
                if force and not self.connected and not self._stopping:
                    with contextlib.suppress(Exception):
                        await self.client.disconnect()
                    try:
                        await self._open()
                    except Exception as exc:
                        if self.on_error is not None:
                            self.on_error(exc)
                        _LOG.debug("gateway_root immediate reconnect after recovery failed: %s", type(exc).__name__)
                    else:
                        self.reconnects += 1
                        cur_task = asyncio.current_task()
                        rtask = self._reconnect_task
                        if rtask is not None and rtask is not cur_task and not rtask.done():
                            self._reconnect_task = None
                            rtask.cancel()
                        self._refused_streak = 0
                        self.recovery_attempts = 0
                        self._recovery_last_mono = 0.0
                        if self.devices:
                            self._emit_devices()
                        pending, self._restore_pending = self._restore_pending, None
                        self._restore_devices_online(pending)
            elif self.recovery_status in ("permission_denied", "unsupported_model"):
                self.recovery_attempts = max(
                    self.recovery_attempts,
                    max(1, int(self.config.recover_max_attempts)),
                )
            return res
    def add_devices(self, devices: Iterable[DeviceInfo], *, gateway_did: str | None = None) -> int:
        """Seed or refresh gateway subdevices after cloud sync without clobbering live state."""
        if gateway_did and not self.config.gateway_did:
            self.config.gateway_did = gateway_did
        added = 0
        changed = False
        batch: list[DeviceInfo] = []
        for d in devices:
            batch.append(d)
            if (
                (self.config.gateway_did and d.did == self.config.gateway_did)
                or (self.config.host and d.ip == self.config.host and ".gateway." in (d.model or "").lower())
            ):
                if d.token and not self.config.gateway_token:
                    self.config.gateway_token = d.token
                if d.model and not self.config.model_class:
                    from .root import RootManager

                    klass = RootManager().classify(d)
                    if klass != "unknown":
                        self.config.model_class = klass
            if not d.did or d.did in self._excluded:
                continue
            cur = self.devices.get(d.did)
            if cur is None:
                if len(self.devices) >= 4096:
                    break
                self.devices[d.did] = d
                added += 1
                changed = True
            else:
                if not cur.model and d.model:
                    cur.model = d.model
                    changed = True
                if not cur.urn and d.urn:
                    cur.urn = d.urn
                    changed = True
                if not cur.name and d.name:
                    cur.name = d.name
                    changed = True
                if not cur.mac and d.mac:
                    cur.mac = d.mac
                    changed = True
                if not cur.protocol and d.protocol:
                    cur.protocol = d.protocol
                    changed = True
                if not cur.parent_did and d.parent_did:
                    cur.parent_did = d.parent_did
                    changed = True
                if cur.online is None and d.online is not None:
                    cur.online = d.online
                    changed = True
                if d.extra:
                    for ek, ev in d.extra.items():
                        if ev is not None and ek not in cur.extra:
                            cur.extra[ek] = ev
                            changed = True
        self._index_group_members(batch)
        if changed:
            self._gw_did_dirty = True
            if self.connected:
                self._sync_native_prop_diff()
                self._emit_devices()
        return added
    def record_mesh_group_members(self, group_did: str, member_dids: Iterable[Any]) -> None:
        """Cache observed BLE Mesh group member DIDs locally for WAN-outage fallback."""
        if not isinstance(group_did, str) or not group_did or group_did in self._excluded:
            return
        cur = list(self.mesh_group_members.get(group_did, ()))
        seen = set(cur)
        for item in member_dids:
            m_did = item.get("did") if isinstance(item, Mapping) else item
            if (
                not isinstance(m_did, str)
                or not m_did
                or m_did == group_did
                or m_did in self._excluded
                or m_did in seen
            ):
                continue
            if len(cur) >= 256:
                break
            seen.add(m_did)
            cur.append(m_did)
        if cur:
            if group_did not in self.mesh_group_members and len(self.mesh_group_members) >= 512:
                self.mesh_group_members.pop(next(iter(self.mesh_group_members)), None)
            self.mesh_group_members[group_did] = cur
    def mesh_group_members_for(self, group_did: str) -> list[str]:
        """Return deduplicated local member DIDs for *group_did*."""
        out: list[str] = []
        seen: set[str] = set()

        def _add(m_did: Any) -> None:
            if (
                isinstance(m_did, str)
                and m_did
                and m_did != group_did
                and m_did not in self._excluded
                and m_did not in seen
            ):
                seen.add(m_did)
                out.append(m_did)

        for m in self.mesh_group_members.get(group_did, ()):
            _add(m)
        gdev = self.devices.get(group_did)
        if gdev is not None and isinstance(gdev.extra, Mapping):
            for key in ("members", "group_members", "child_dids"):
                raw = gdev.extra.get(key)
                if isinstance(raw, (list, tuple, set)):
                    for item in raw:
                        _add(item.get("did") if isinstance(item, Mapping) else item)
        for d in self.devices.values():
            if not isinstance(d.extra, Mapping):
                continue
            if d.extra.get("group_did") == group_did:
                _add(d.did)
            groups = d.extra.get("groups")
            if isinstance(groups, (list, tuple, set)) and group_did in groups:
                _add(d.did)
        return out
    def _index_group_members(self, devices: Iterable[DeviceInfo]) -> None:
        for d in devices:
            if not d.did or d.did in self._excluded or not isinstance(d.extra, Mapping):
                continue
            for key in ("members", "group_members", "child_dids"):
                raw = d.extra.get(key)
                if isinstance(raw, (list, tuple, set)):
                    self.record_mesh_group_members(d.did, raw)
            gdid = d.extra.get("group_did")
            if isinstance(gdid, str) and gdid:
                self.record_mesh_group_members(gdid, (d.did,))
            groups = d.extra.get("groups")
            if isinstance(groups, (list, tuple, set)):
                for g in groups:
                    if isinstance(g, str) and g:
                        self.record_mesh_group_members(g, (d.did,))
    def _emit_avail(self, did: str, online: bool) -> None:
        self.bus.publish(AVAILABILITY, AvailEvent(did, online, TransportKind.GATEWAY_ROOT, origin=self._origin))
    def _emit_devices(self) -> None:
        self.bus.publish(
            DEVICES,
            DevicesEvent(TransportKind.GATEWAY_ROOT, list(self.devices.values()), origin=self._origin),
        )
    def _native_mqtt_sess(self) -> Any:
        return getattr(self.client, "session", None) or getattr(self.client, "_s", None)

    def _sync_native_prop_diff(self) -> None:
        sess = self._native_mqtt_sess()
        setter = getattr(sess, "set_prop_diff", None)
        if not callable(setter):
            return
        if _LOG.isEnabledFor(logging.DEBUG) or self._force_pair_until > self.clock():
            setter("off", eligible_dids=(), excluded_dids=self._excluded)
            return
        from unihome.transports._common import is_presence_model

        eligible = [
            did
            for did, dev in self.devices.items()
            if did not in self._excluded
            and not is_presence_model(getattr(dev, "model", "") or "")
            and (getattr(dev, "model", "") or "") != "lumi.magnet.ac01"
        ]
        setter("gateway_root", eligible_dids=eligible, excluded_dids=self._excluded)

    def _on_bus_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue) and pv.code == 0 and pv.origin != self.instance_id:
            self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
            if self._zigbee_gate is not None:
                self._zigbee_gate.invalidate_device(pv.key.did)
            sess = self._native_mqtt_sess()
            inv = getattr(sess, "invalidate_prop", None)
            if callable(inv):
                if pv.key.did.startswith("lumi.") and pv.key.siid > 0:
                    inv(pv.key.did, 0, 0)
                else:
                    inv(pv.key.did, pv.key.siid, pv.key.piid)
    async def start(self) -> None:
        self._stopping = False
        if self._unsub_prop is None:
            self._unsub_prop = self.bus.subscribe(PROP, self._on_bus_prop)
        if not _cat_conv.is_loaded():
            await asyncio.to_thread(_cat_conv.load)
        self.client.on_message(self._on_message)
        hook = getattr(self.client, "on_close", None)
        if callable(hook):
            hook(self._on_lost)
        try:
            await self._open()
        except Exception as exc:
            if self.on_error is not None:
                self.on_error(exc)
            _LOG.warning(
                "gateway_root %s:%d failed to connect at startup (%s); retrying in background "
                "(check gateway root / local MQTT port)",
                self.config.host,
                self.config.port,
                type(exc).__name__,
            )
            # the gateway is down at boot: keep trying in the background (the caller still
            # sees this first failure), else it stays down until the entry is reloaded
            self._last_start_refused = _is_connection_refused(exc)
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
            if self._disconnect_grace is not None:
                self._disconnect_grace.cancel()
                self._disconnect_grace = None
            self._connected_at = self.clock()
            if self.on_pre_connected is not None:
                with contextlib.suppress(Exception):
                    await self.on_pre_connected()
        except BaseException:
            with contextlib.suppress(Exception):
                await self.client.disconnect()
            raise
        self._set_connected(True)
        self._sync_native_prop_diff()
    async def stop(self) -> None:
        self._stopping = True
        if self._unsub_prop is not None:
            self._unsub_prop()
            self._unsub_prop = None
        self._force_pair_until = 0.0
        if self._disconnect_grace is not None:
            self._disconnect_grace.cancel()
            self._disconnect_grace = None
        bg = list(self._bg_tasks)
        self._bg_tasks.clear()
        task, self._reconnect_task = self._reconnect_task, None
        self._set_connected(False)
        sess = self._native_mqtt_sess()
        clear_fn = getattr(sess, "clear_prop_diff", None)
        if callable(clear_fn):
            clear_fn()
        self._recent_events.clear()
        self._ble_frm_dedup.clear()

        async def _teardown() -> None:
            try:
                await cancel_tasks(bg, exclude_current=False)
            finally:
                try:
                    await cancel_tasks((task,), exclude_current=False)
                finally:
                    with contextlib.suppress(Exception):
                        await self.client.disconnect()

        await finish_cleanup(_teardown())
    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs during push decoding."""
        self._excluded = normalize_excluded(excluded)
        self._gw_did_dirty = True
        if self.connected:
            self._sync_native_prop_diff()
    def fresh(self, tup: tuple[str, int, int]) -> bool:
        """True when a cached value exists and is younger than ``cache_ttl``."""
        ts = self.cache_ts.get(tup)
        if ts is None or tup not in self.cache:
            return False
        ttl = self.config.cache_ttl
        if not self.cache_from_push.get(tup, True):
            dev = self.devices.get(tup[0])
            if dev is not None and self._is_mesh_dev(dev):
                ttl = min(ttl, _POLL_CACHE_TTL_S)
        return (self.clock() - ts) < ttl
    def _set_connected(self, value: bool) -> None:
        self.connected = value
        if self.on_state is not None:
            self.on_state(value)
    # -- lost connection -> offline + backoff reconnect --------------------
    @staticmethod
    def _is_mesh_dev(dev: DeviceInfo) -> bool:
        did = dev.did
        if did.startswith("group."):
            return False
        proto = (dev.protocol or "").strip().lower()
        if proto in ("mesh", "ble_mesh") or is_mesh_urn((dev.urn or "").strip().lower()):
            return True
        return _cat_conv.model_kind(dev.model) == "mesh"
    def _mark_all_offline(self, dids: set[str] | None = None) -> None:
        for dev in self.devices.values():
            if dids is not None and dev.did not in dids:
                continue
            if dev.online is not False:
                dev.online = False
                self._emit_avail(dev.did, False)
    def _on_lost(self) -> None:
        if self._stopping or not self.connected:
            return
        _LOG.warning("gateway_root broker connection lost; reconnecting")
        self._set_connected(False)
        session_s = max(0.0, self.clock() - self._connected_at) if self._connected_at else 0.0
        gw_did = self._gateway_did()
        owned_dids = {
            d.did
            for d in self.devices.values()
            if not gw_did
            or d.did == gw_did
            or d.did.startswith("lumi.")
            or (
                (d.parent_did == gw_did or d.did in self.heard)
                if self._is_mesh_dev(d)
                else (d.parent_did in (None, "", "0", gw_did) or d.did in self.heard)
            )
        }
        was_online = [d for d in self.devices.values() if d.did in owned_dids and d.online is not False]
        self._restore_pending = [d.did for d in was_online]
        self.heard.clear()
        self.prop_pushed.clear()
        self.prop_pushed_keys.clear()
        if self._disconnect_grace is not None:
            self._disconnect_grace.cancel()
            self._disconnect_grace = None
        if self.config.disconnect_grace > 0:
            loop = asyncio.get_running_loop()

            def _expire() -> None:
                self._disconnect_grace = None
                if not self._stopping and not self.connected:
                    self._mark_all_offline(owned_dids)

            self._disconnect_grace = loop.call_later(self.config.disconnect_grace, _expire)
        else:
            self._mark_all_offline(owned_dids)
        self.cache.clear()
        self.cache_ts.clear()
        self.cache_from_push.clear()
        self._recent_events.clear()
        self._ble_frm_dedup.clear()
        self._prop_diff.clear()
        if self._zigbee_gate is not None:
            self._zigbee_gate.clear()
        self.miio_ack_seen = False
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.get_running_loop().create_task(
                self._reconnect([d.did for d in was_online], session_s=session_s))
    async def _reconnect(self, restore: list[str], *, boot: bool = False, session_s: float = 0.0) -> None:
        """Reopen with backoff. ``boot``: the first start failed; retry quietly (debug logs
        only) and announce the devices once connected, as a successful start does."""
        backoff = Backoff(self.config.reconnect_min, self.config.reconnect_max, jitter="spread")
        stable_s = stable_after(self.config.reconnect_max)
        settle_s = min(1.0, self.config.reconnect_min)
        fails = 1 if boot else 0
        started_mono = self.clock()
        refused_streak = 1 if (boot and self._last_start_refused) else 0
        self._refused_streak = refused_streak
        immediate_retry = False
        first_wait = True
        if boot:
            backoff.failed()
        while not self._stopping:
            if immediate_retry:
                immediate_retry = False
            else:
                if first_wait and not boot and session_s > 0.0:
                    wait = after_session(backoff, session_s, stable_s=stable_s, settle_s=settle_s)
                else:
                    wait = extended_delay(backoff, fails)
                    if self.config.auto_recover_mqtt:
                        wait = min(wait, 15.0)
                first_wait = False
                await asyncio.sleep(wait)
            if self._stopping:
                return
            with contextlib.suppress(Exception):  # best-effort cleanup
                await self.client.disconnect()
            try:
                await self._open()
            except Exception as exc:
                fails += 1
                refused = _is_connection_refused(exc)
                refused_streak = (refused_streak + 1) if refused else 0
                self._refused_streak = refused_streak
                if refused and refused_streak == 1 and fails > 1:
                    backoff.reset()
                    fails = 1
                if self.on_error is not None:
                    self.on_error(exc)
                if not boot and (fails <= 3 or fails % 10 == 0):
                    _LOG.info("gateway_root reconnect failed (%d): %s", fails, type(exc).__name__)
                else:
                    _LOG.debug("gateway_root reconnect failed (%d): %s", fails, type(exc).__name__)
                if (
                    refused
                    and self.config.auto_recover_mqtt
                    and self.mqtt_recover is not None
                    and refused_streak >= max(1, int(self.config.recover_min_failures))
                    and (self.clock() - started_mono) >= max(0.0, float(self.config.recover_boot_grace_s))
                ):
                    max_att = max(1, int(self.config.recover_max_attempts))
                    if self.recovery_attempts >= max_att:
                        if self.recovery_status in ("idle", "recovered", "already_listening"):
                            self.recovery_status = "exhausted"
                            self.recovery_reason = f"reached max MQTT recovery attempts ({max_att})"
                            self.recovery_hint = "请检查网关端 MQTT 服务或管理权限，排除故障后点击立即恢复。"
                    else:
                        cooldown = max(0.0, float(self.config.recover_cooldown_s))
                        since_last = self.clock() - self._recovery_last_mono
                        if self._recovery_last_mono == 0.0 or since_last >= cooldown:
                            res = await self.trigger_mqtt_recovery(force=False)
                            if getattr(res, "ok", False):
                                _LOG.info(
                                    "gateway_root %s:%d MQTT service recovered (%s); reconnecting immediately",
                                    self.config.host,
                                    self.config.port,
                                    getattr(res, "status", "recovered"),
                                )
                                backoff.reset()
                                fails = 0
                                refused_streak = 0
                                self._refused_streak = 0
                                immediate_retry = True
                                continue
                            _LOG.warning(
                                "gateway_root %s:%d MQTT auto-recovery failed (%s): %s",
                                self.config.host,
                                self.config.port,
                                getattr(res, "status", "failed"),
                                getattr(res, "reason", ""),
                            )
                backoff.failed()
                continue
            self.reconnects += 1
            self._clear_recovery_error()
            if boot:
                _LOG.debug("gateway_root broker connected after %d failed attempts", fails)
                if self.devices:
                    self._emit_devices()
                self._restore_devices_online()
                return
            self._restore_pending = None
            self._restore_devices_online(restore)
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
        if self.connected:
            self._sync_native_prop_diff()
    def disarm_force_pair(self) -> None:
        self._force_pair_until = 0.0
        if self.connected:
            self._sync_native_prop_diff()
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
    def _maybe_force_pair(self, payload: bytes | dict[str, Any]) -> None:
        if self._force_pair_until <= self.clock():
            return
        data = payload if isinstance(payload, dict) else loads_object(payload)
        if not isinstance(data, dict):
            return
        params = data.get("params")
        if not isinstance(params, list):
            return
        for item in params:
            if not isinstance(item, dict) or item.get("res_name") != _ctl.RES_PAIR_DISCOVERED:
                continue
            mac_val = item.get("value")
            if not mac_val:
                continue
            reply = {
                "cmd": "write",
                "did": _ctl.GATEWAY_DID,
                "params": [{"res_name": _ctl.RES_PAIR_CMD, "value": mac_val}],
            }
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            def _on_pair_done(task: asyncio.Task[Any]) -> None:
                self._bg_tasks.discard(task)
                if not task.cancelled():
                    exc = task.exception()
                    if exc is not None:
                        _LOG.debug("gateway_root force-pair publish failed: %s", exc)

            t = loop.create_task(self.publish(self.config.zigbee_send_topic, dumps_bytes(reply)))
            self._bg_tasks.add(t)
            t.add_done_callback(_on_pair_done)
    def _handle_zigbee(self, payload: bytes) -> None:
        if (
            _NATIVE_PARSE_ZB is not None
            and isinstance(payload, (bytes, bytearray))
            and self._force_pair_until <= self.clock()
            and b"mi_spec_event" not in payload
        ):
            try:
                env = _NATIVE_PARSE_ZB(payload)
            except ValueError:
                env = False
            if env is not False:
                if env is not None:
                    self._handle_zigbee_parsed_env(env)
                return
        raw = loads_object(payload.rstrip(b"\x00\x08") if isinstance(payload, (bytes, bytearray)) else payload)
        if not isinstance(raw, dict):
            return
        self._maybe_force_pair(raw)
        if (
            raw.get("cmd") == "heartbeat"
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
        self._handle_zigbee_item(raw, raw)

    def _scan_zigbee_meta_and_status(
        self, raw: dict[str, Any], raw_did: str | None, cmd: Any
    ) -> bool:
        """Record Zigbee pairing metadata and handle 8.0.2102 status in one pass.

        Returns True when *raw_did* was marked offline and report decoding should stop.
        """
        is_pair_cmd = cmd in ("pair", "join", "add")

        def _apply_meta(obj: dict[str, Any]) -> None:
            if not (is_pair_cmd or "template_id" in obj or "model" in obj or "pdid" in obj):
                return
            did = obj.get("did") if isinstance(obj.get("did"), str) and obj.get("did") else raw_did
            if isinstance(did, str):
                self._apply_parsed_zigbee_meta(did, obj.get("model"), obj.get("template_id"))

        _apply_meta(raw)
        data_sub = raw.get("data")
        if isinstance(data_sub, dict):
            _apply_meta(data_sub)
        check_status = isinstance(raw_did, str) and bool(raw_did)
        offline = False
        for k in ("params", "results", "res_list"):
            items = raw.get(k)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                _apply_meta(item)
                if check_status and item.get("res_name") == "8.0.2102":
                    val = str(item.get("value") or "").strip().lower()
                    if val == "offline":
                        offline = True
                    elif val == "online" and raw_did not in self._excluded:
                        assert isinstance(raw_did, str)
                        self._touch(raw_did)
        if offline:
            assert isinstance(raw_did, str)
            self._mark_offline(raw_did)
            return True
        return False
    def _apply_parsed_zigbee_meta(self, did: str, model_val: Any, tpl: Any) -> None:
        if not did or did in self._excluded:
            return
        self._touch(did)
        dev = self.devices.get(did)
        if dev is None:
            return
        if isinstance(model_val, str) and model_val.strip() and not dev.model:
            dev.model = model_val.strip()
        norm_tpl = _normalize_template_id(tpl)
        if norm_tpl is not None:
            dev.extra["template_id"] = norm_tpl
    def _handle_zigbee_parsed_env(self, env: Mapping[str, Any]) -> None:
        cmd = env.get("cmd")
        is_pair_cmd = cmd in ("pair", "join", "add")
        top_did = env.get("top_did")
        top_model = env.get("top_model")
        top_tpl = env.get("top_template_id")
        if isinstance(top_did, str) and top_did and (is_pair_cmd or top_model is not None or top_tpl is not None):
            self._apply_parsed_zigbee_meta(top_did, top_model, top_tpl)
        for dev_entry in env.get("devices") or ():
            sub_did = dev_entry.get("did")
            if not isinstance(sub_did, str) or not sub_did:
                continue
            d_model = dev_entry.get("model")
            d_tpl = dev_entry.get("template_id")
            if is_pair_cmd or d_model is not None or d_tpl is not None:
                self._apply_parsed_zigbee_meta(sub_did, d_model, d_tpl)
            st_online = dev_entry.get("status_online")
            if st_online is False:
                self._mark_offline(sub_did)
                continue
            if st_online is True and sub_did not in self._excluded:
                self._touch(sub_did)
            if cmd not in ("report", "heartbeat", "read_rsp", "write_rsp", "event"):
                continue
            dev = self.devices.get(sub_did)
            model = (dev.model or None) if dev is not None else None
            props = (
                zigbee_conv.decode_parsed_device_props(
                    sub_did, dev_entry, res_map=self.config.res_map, model=model
                )
                if cmd in ("report", "heartbeat", "read_rsp", "write_rsp")
                else ()
            )
            events = (
                zigbee_conv.decode_parsed_device_events(
                    sub_did, dev_entry, res_map=self.config.res_map, model=model
                )
                if cmd in ("report", "event")
                else ()
            )
            self._fanout_zigbee_decoded(sub_did, cmd, dev, model, props, events)
    def _should_gate_heartbeat_prop(self, pv: PropValue) -> bool:
        gate = self._zigbee_gate
        if gate is None or pv.code != 0 or isinstance(pv.value, bool) or not isinstance(pv.value, (int, float)):
            return False
        db_cfg = _HEARTBEAT_NUMERIC_DEADBANDS.get((pv.key.siid, pv.key.piid))
        if db_cfg is None:
            return False
        try:
            fval = float(pv.value)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(fval):
            return False
        now_ms = max(0, int(self.clock() * 1000.0))
        return not gate.should_emit_numeric(
            pv.key.did, pv.key.siid, pv.key.piid, fval, now_ms, db_cfg[0], db_cfg[1]
        )
    def _fanout_zigbee_decoded(
        self,
        raw_did: str | None,
        cmd: Any,
        dev: DeviceInfo | None,
        model: str | None,
        props: Iterable[PropValue],
        events: Iterable[Event],
    ) -> None:
        m_low = (model or "").strip().lower()
        has_urn = bool(dev is not None and dev.urn)
        motion_lumi = _LUMI_3_1_85
        illum_lumi = _LUMI_0_3_85
        batt_lumi = _LUMI_8_0_2008
        switch_lumi = _LUMI_13_1_85
        is_miot_motion, is_miot_magnet, is_miot_wleak, is_miot_smoke, switch_siid_map = (
            _zigbee_model_traits(m_low, has_urn) if dev is not None else (False, False, False, False, {})
        )
        rev_miot = zigbee_conv.lumi_miot_reverse_map(model) if has_urn else {}
        is_hb = cmd == "heartbeat"
        for pv in props:
            if pv.key.did in self._excluded:
                continue
            prev_wleak = self.cache.get((pv.key.did, 2, 1)) if is_miot_wleak else None
            skip_bus = is_hb and self._should_gate_heartbeat_prop(pv)
            self._emit_prop(pv, suppress_bus=skip_bus)
            if is_miot_motion:
                tup = (pv.key.siid, pv.key.piid)
                if tup == motion_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 1), bool(pv.value), source=pv.source))
                    if pv.value:
                        self._emit_event(Event(did=pv.key.did, siid=2, eiid=1, source=pv.source), channel="zigbee")
                elif tup == illum_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 2), pv.value, source=pv.source))
                elif tup == batt_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 3, 1), pv.value, source=pv.source))
            elif is_miot_magnet and pv.value is not None:
                tup = (pv.key.siid, pv.key.piid)
                if tup == motion_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 2, 1), not bool(pv.value), source=pv.source))
                elif tup == batt_lumi:
                    self._emit_prop(PropValue(PropKey(pv.key.did, 3, 1), pv.value, source=pv.source))
            if rev_miot and pv.value is not None:
                for m_siid, m_piid, mode in rev_miot.get((pv.key.siid, pv.key.piid), ()):
                    decoded_val = zigbee_conv.decode_miot_lumi_val(mode, pv.value)
                    if decoded_val is None:
                        continue
                    self._emit_prop(PropValue(
                        PropKey(pv.key.did, m_siid, m_piid),
                        decoded_val,
                        source=pv.source,
                    ))
            if is_miot_wleak and motion_lumi is not None and (pv.key.siid, pv.key.piid) == motion_lumi and pv.value is not None:
                if pv.value:
                    self._emit_event(Event(did=pv.key.did, siid=2, eiid=1, source=pv.source), channel="zigbee")
                elif cmd != "heartbeat" or prev_wleak is None or bool(prev_wleak.value):
                    self._emit_event(Event(did=pv.key.did, siid=2, eiid=2, source=pv.source), channel="zigbee")
            elif is_miot_smoke and switch_lumi is not None and (pv.key.siid, pv.key.piid) == switch_lumi and pv.value:
                self._emit_event(Event(did=pv.key.did, siid=2, eiid=1, source=pv.source), channel="zigbee")
        for ev in events:
            self._emit_event(ev, channel="zigbee")
            target_siid = switch_siid_map.get((ev.siid, ev.eiid))
            if target_siid is not None:
                a0 = ev.args[0] if ev.args and isinstance(ev.args[0], dict) else {}
                act = a0.get("action")
                act_short = (
                    act
                    if isinstance(act, str) and act in _BTN_EIID
                    else next((s for s in _BTN_EIID if isinstance(act, str) and act.endswith("_" + s)), None)
                )
                if act_short is not None:
                    self._emit_event(
                        Event(
                            did=ev.did,
                            siid=target_siid,
                            eiid=_BTN_EIID[act_short],
                            args=[{"value": a0.get("value"), "button_action": act_short}],
                            source=ev.source,
                        ),
                        channel="zigbee",
                    )
    def _handle_zigbee_item(self, raw: dict | None, decoded: dict | bytes) -> None:
        raw_did = raw.get("did") if isinstance(raw, dict) else None
        cmd = raw.get("cmd") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and self._scan_zigbee_meta_and_status(raw, raw_did, cmd):
            return
        dev = self.devices.get(raw_did) if isinstance(raw_did, str) else None
        model = (dev.model or None) if dev is not None else None
        props = zigbee_conv.decode_report(decoded, res_map=self.config.res_map, model=model)
        want_events = cmd in ("report", "event", None) and (
            not isinstance(raw, dict)
            or "mi_spec_event" in raw
            or "mi_spec" in raw
            or (
                not self.config.res_map
                and model
                and any(k in raw for k in ("params", "results", "res_list"))
            )
        )
        events = zigbee_conv.decode_event(decoded, res_map=self.config.res_map, model=model) if want_events else ()
        self._fanout_zigbee_decoded(raw_did, cmd, dev, model, props, events)
    @staticmethod
    def _event_arg_sig(ev: Event) -> tuple[Any, ...]:
        args = ev.args
        if not args:
            return ()
        vals: list[Any] = []
        for item in args:
            if isinstance(item, dict):
                if "value" in item:
                    v = item["value"]
                    if isinstance(v, (list, tuple)) and len(v) == 1:
                        v = v[0]
                    if v is None or isinstance(v, (bool, int, float, str, bytes)):
                        vals.append(v)
                elif "button_action" in item:
                    vals.append(item["button_action"])
                elif "action" in item:
                    vals.append(item["action"])
            elif item is None or isinstance(item, (bool, int, float, str, bytes)):
                vals.append(item)
        return tuple(vals)

    def _record_recent_event_key(self, ekey: tuple[Any, ...], now: float, channel: str) -> None:
        if len(self._recent_events) >= 512:
            stale = [k for k, (ts, _ch) in self._recent_events.items() if (now - ts) > 3.0]
            for k in stale:
                self._recent_events.pop(k, None)
            if len(self._recent_events) >= 512:
                self._recent_events.clear()
        self._recent_events[ekey] = (now, channel)

    def _emit_event(self, ev: Event, *, channel: str) -> bool:
        if ev.did in self._excluded:
            return False
        now = self.clock()
        asig = self._event_arg_sig(ev)
        ekey = (ev.did, ev.siid, ev.eiid, asig)
        prev = self._recent_events.get(ekey)
        if prev is not None and prev[1] != channel and (now - prev[0]) <= 2.5:
            return False
        any_key = (ev.did, ev.siid, ev.eiid, "*")
        any_prev = self._recent_events.get(any_key)
        if any_prev is not None and any_prev[1] != channel and (now - any_prev[0]) <= 2.5:
            if not asig:
                return False
            if {any_prev[1], channel} == {"zigbee", "miio"}:
                self._recent_events.pop(any_key, None)
                return False
        if asig:
            empty_prev = self._recent_events.get((ev.did, ev.siid, ev.eiid, ()))
            if empty_prev is not None and empty_prev[1] != channel and (now - empty_prev[0]) <= 2.5:
                return False
        self._record_recent_event_key(ekey, now, channel)
        self._record_recent_event_key((ev.did, ev.siid, ev.eiid, "*"), now, channel)
        self._touch(ev.did)
        if ev.did in self.devices or len(self.devices) < 4096:
            self.prop_pushed.add(ev.did)
        if ev.origin is None:
            ev.origin = self.instance_id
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
            if isinstance(rssi, (int, float)) and not isinstance(rssi, bool) and math.isfinite(rssi):
                dev = self.devices.get(did)
                if dev is not None:
                    dev.extra["rssi"] = rssi
        return True
    def _gateway_did(self) -> str | None:
        if self.config.gateway_did:
            return self.config.gateway_did
        if self._gw_did_dirty:
            self._gw_did_cache = next(
                (
                    d.did
                    for d in self.devices.values()
                    if mgl03_conv.is_gateway_model(d.model) or _cat_conv.model_kind(d.model) == "gateway"
                ),
                None,
            )
            self._gw_did_dirty = False
        return self._gw_did_cache
    def _has_group_payload_keys(self, obj: dict[str, Any]) -> bool:
        if "group_did" in obj or "group_id" in obj or "members" in obj or "member_dids" in obj:
            return True
        did = obj.get("did")
        return isinstance(did, str) and (
            did.startswith("group.")
            or _cat_conv.model_kind(getattr(self.devices.get(did), "model", None)) == "mesh_group"
        )
    def _observe_mesh_group_payload(self, data: dict[str, Any]) -> None:
        """Cache mesh group membership when reported on ``miio/report`` or ``central/report``."""
        containers: list[dict[str, Any]] = []
        if self._has_group_payload_keys(data):
            containers.append(data)
        for sub in (data.get("params"), data.get("result")):
            if isinstance(sub, dict):
                if self._has_group_payload_keys(sub):
                    containers.append(sub)
            elif isinstance(sub, list):
                for it in sub:
                    if isinstance(it, dict) and self._has_group_payload_keys(it):
                        containers.append(it)
        if not containers:
            return
        if containers[0] is not data:
            containers.insert(0, data)
        for obj in containers:
            gdid = obj.get("group_did") or obj.get("group_id")
            if is_strict_int(gdid):
                gdid = f"group.{gdid}"
            elif isinstance(gdid, str):
                gdid = gdid.strip()
                if gdid.isascii() and gdid.isdigit():
                    gdid = f"group.{gdid}"
            else:
                did = obj.get("did")
                gdid = did if isinstance(did, str) and (
                    did.startswith("group.") or _cat_conv.model_kind(getattr(self.devices.get(did), "model", None)) == "mesh_group"
                ) else None
            if not isinstance(gdid, str) or not gdid:
                continue
            for mkey in ("members", "member_dids", "dids", "devices"):
                raw_members = obj.get(mkey)
                if isinstance(raw_members, (list, tuple, set)):
                    self.record_mesh_group_members(gdid, raw_members)
            member_did = obj.get("did")
            if isinstance(member_did, str) and member_did and member_did != gdid:
                self.record_mesh_group_members(gdid, (member_did,))
    def _handle_miio(self, payload: bytes, *, topic: str = "miio/report") -> None:
        gw_did = self._gateway_did()
        if topic.endswith("command_ack"):
            data = loads_object(payload)
            if isinstance(data, dict):
                if "result" in data or "error" in data:
                    self.miio_ack_seen = True
                self._observe_mesh_group_payload(data)
            req_id = data.get("id") if isinstance(data, dict) else None
            # Only honor command_ack IDs for UniHome's own RPCs; for foreign acks, drop
            # sleepy Zigbee (lumi.*) frames (default values on gateway poll), while still
            # accepting valid subdevice (e.g. BLE Mesh) result values.
            if not (is_strict_int(req_id) and req_id in self.pending_miio_ids):
                if isinstance(data, dict) and isinstance(data.get("result"), list):
                    for pv in mgl03_conv.decode_miio_props(data, default_did=gw_did):
                        if (
                            pv.code != 0
                            or pv.value is None
                            or pv.key.did in self._excluded
                            or pv.key.did.startswith("lumi.")
                            or (gw_did and pv.key.did == gw_did)
                        ):
                            continue
                        self._emit_prop(pv)
                return
            props = mgl03_conv.decode_miio_props(data, default_did=gw_did)
            seen_keys: set[tuple[str, int, int]] = set()
            for pv in props:
                if pv.key.did in self._excluded or pv.key.did.startswith("lumi."):
                    continue
                seen_keys.add((pv.key.did, pv.key.siid, pv.key.piid))
                self._emit_prop(pv, from_push=False)
            acks = mgl03_conv.decode_miio_write_acks(data, default_did=gw_did)
            raw_code: int | None = None
            if isinstance(data, dict):
                err = data.get("error")
                cand = err.get("code") if isinstance(err, dict) else data.get("code")
                if is_strict_int(cand) and cand != 0:
                    raw_code = cand
            is_read = req_id in self.pending_miio_reads
            if is_read and isinstance(data, dict) and (isinstance(data.get("result"), list) or raw_code is not None):
                miss_code = raw_code if raw_code is not None else -4004
                for tdid, tsiid, tpiid in self.pending_miio_targets.get(req_id, ()):
                    if tdid in self._excluded or tdid.startswith("lumi."):
                        continue
                    tup = (tdid, tsiid, tpiid)
                    if tup not in seen_keys:
                        self._emit_prop(PropValue(
                            key=PropKey(tdid, tsiid, tpiid),
                            value=None,
                            code=miss_code,
                            source=TransportKind.GATEWAY_ROOT,
                        ), from_push=False)
            if not acks and not is_read and raw_code is not None:
                acks = [(d, s, p, raw_code) for d, s, p in self.pending_miio_targets.get(req_id, ())]
            elif not is_read and isinstance(data, dict) and isinstance(data.get("result"), list):
                covered = {(d, s, p) for d, s, p, _ in acks} | seen_keys
                miss_code = raw_code if raw_code is not None else -4004
                for tdid, tsiid, tpiid in self.pending_miio_targets.get(req_id, ()):
                    if (tdid, tsiid, tpiid) not in covered and tdid not in self._excluded:
                        acks.append((tdid, tsiid, tpiid, miss_code))
            for did, siid, piid, code in acks:
                if did in self._excluded:
                    continue
                if code == 0:
                    self._touch(did)
                elif code in (CODE_MESH_OFFLINE, -704030013):
                    self.heard.discard(did)
                    self.prop_pushed.discard(did)
                    self.prop_pushed_keys.pop(did, None)
                if self._write_ack_cbs:
                    for cb in tuple(self._write_ack_cbs):
                        with contextlib.suppress(Exception):
                            cb(did, siid, piid, code)
            return

        raw_obj = loads_object(payload)
        if raw_obj is None:
            return
        if self._handle_miio_sync(raw_obj):
            return

        ble_did, ble_entries = ble_conv._frame(raw_obj)
        if ble_did:
            params_obj = raw_obj.get("params") if isinstance(raw_obj, dict) else None
            frm_cnt = (
                params_obj.get("frmCnt", params_obj.get("frm_cnt"))
                if isinstance(params_obj, dict)
                else None
            )
            if is_strict_int(frm_cnt) and ble_entries:
                now_ble = self.clock()
                if len(self._ble_frm_dedup) >= 1024:
                    stale_fk = [k for k, ts in self._ble_frm_dedup.items() if (now_ble - ts) > 10.0]
                    for k in stale_fk:
                        self._ble_frm_dedup.pop(k, None)
                    if len(self._ble_frm_dedup) >= 1024:
                        self._ble_frm_dedup.clear()
                kept_entries: list[dict[str, Any]] = []
                for ent in ble_entries:
                    raw_eid = ent.get("eid")
                    raw_edata = ent.get("edata")
                    if is_strict_int(raw_eid) and isinstance(raw_edata, str):
                        fkey = (ble_did, int(frm_cnt), int(raw_eid), raw_edata.lower())
                        prev_fts = self._ble_frm_dedup.get(fkey)
                        if prev_fts is not None and (now_ble - prev_fts) <= 10.0:
                            continue
                        self._ble_frm_dedup[fkey] = now_ble
                    kept_entries.append(ent)
                if not kept_entries:
                    return
                ble_entries = kept_entries
            ble_dev = self.devices.get(ble_did)
            ble_model = (ble_dev.model or None) if ble_dev is not None else None
            props, events = ble_conv.decode_ble_event(raw_obj, model=ble_model, _parsed=(ble_did, ble_entries))
            for pv in props:
                if pv.key.did in self._excluded:
                    continue
                self._emit_prop(pv)
            if events:
                now_ev = self.clock()
                for ent in ble_entries:
                    raw_eid = ent.get("eid")
                    if is_strict_int(raw_eid) and 0x4800 <= raw_eid <= 0x7FFF and (raw_eid & 0x0200) != 0:
                        m_siid = (raw_eid >> 10) & 0x0F
                        m_eiid = 1000 + (raw_eid & 0x01FF)
                        ed_bytes = ble_conv._hex(ent.get("edata"))
                        arg_tup: tuple[Any, ...] = (ed_bytes[0],) if ed_bytes else (0,)
                        self._record_recent_event_key((ble_did, m_siid, m_eiid, arg_tup), now_ev, "ble_event")
                        self._record_recent_event_key((ble_did, m_siid, m_eiid, "*"), now_ev, "ble_event")
                        if not ed_bytes:
                            self._record_recent_event_key((ble_did, m_siid, m_eiid, ()), now_ev, "ble_event")
            ble_orig = f"{self.instance_id}#ble"
            for ev in events:
                if ev.origin is None:
                    ev.origin = ble_orig
                self._emit_event(ev, channel="ble_event")
            return

        self._observe_mesh_group_payload(raw_obj)

        is_prop_changed = raw_obj.get("method") == "properties_changed"
        is_rpc_result = "result" in raw_obj and not is_prop_changed
        for pv in mgl03_conv.decode_miio_props(raw_obj, default_did=gw_did):
            if pv.key.did in self._excluded:
                continue
            if is_rpc_result and pv.key.did.startswith("lumi."):
                continue
            if is_rpc_result:
                self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
            self._emit_prop(pv, from_push=not is_rpc_result, dedup_scalar=is_prop_changed)
        is_central_topic = topic.startswith("central/") or topic.endswith("central/report")
        ev_ch = "central" if is_central_topic else "miio"
        central_orig = f"{self.instance_id}#central" if is_central_topic else None
        for ev in mgl03_conv.decode_miio_events(raw_obj, default_did=gw_did, known_dids=self.devices):
            if central_orig is not None and ev.origin is None:
                ev.origin = central_orig
            self._emit_event(ev, channel=ev_ch)
    def _mark_offline(self, did: str) -> None:
        if did in self._excluded:
            return
        self.heard.discard(did)
        self.prop_pushed.discard(did)
        self.prop_pushed_keys.pop(did, None)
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
    def _emit_prop(
        self,
        pv: PropValue,
        *,
        from_push: bool = True,
        dedup_scalar: bool = False,
        suppress_bus: bool = False,
    ) -> None:
        if pv.key.did in self._excluded:
            return
        tup = (pv.key.did, pv.key.siid, pv.key.piid)
        if pv.code == 0:
            now = self.clock()
            self.cache[tup] = pv
            self.cache_ts[tup] = now
            self.cache_from_push[tup] = bool(from_push)
            if len(self.cache) > 65536:
                ttl = self.config.cache_ttl
                stale = [k for k, ts in self.cache_ts.items() if (now - ts) >= ttl]
                for k in stale:
                    self.cache.pop(k, None)
                    self.cache_ts.pop(k, None)
                    self.cache_from_push.pop(k, None)
                if len(self.cache) > 65536:
                    for k in tuple(islice(self.cache_ts, 32768)):
                        self.cache.pop(k, None)
                        self.cache_ts.pop(k, None)
                        self.cache_from_push.pop(k, None)
        if pv.code == 0 or from_push:
            self._touch(pv.key.did)
        if from_push and pv.code == 0 and (pv.key.did in self.devices or len(self.devices) < 4096):
            self.prop_pushed.add(pv.key.did)
            keys = self.prop_pushed_keys.get(pv.key.did)
            if keys is None:
                if len(self.prop_pushed_keys) < 8192:
                    self.prop_pushed_keys[pv.key.did] = {(pv.key.siid, pv.key.piid)}
            elif len(keys) < 256:
                keys.add((pv.key.siid, pv.key.piid))
        if pv.origin is None:
            pv.origin = self.instance_id
        if self._prop_cbs:
            for cb in tuple(self._prop_cbs):
                with contextlib.suppress(Exception):
                    cb(pv)
        dev = self.devices.get(pv.key.did)
        if (
            dedup_scalar
            and from_push
            and pv.code == 0
            and not should_emit_prop(
                self._prop_diff,
                pv.key.did,
                pv.key.siid,
                pv.key.piid,
                pv.value,
                model=dev.model if dev is not None else None,
                allow_none=True,
            )
        ):
            return
        if suppress_bus:
            return
        self.bus.publish(PROP, pv)
    def _touch(self, did: str) -> None:
        """Register an unknown did and mark it online."""
        if did in self.devices or len(self.devices) < 4096:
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
    supports_active_mesh_read: bool = True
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
            cid = self.config.client_id
            if mqtt_client is None and cid == "unihome-gwroot":
                cid = f"unihome-gwroot-{os.urandom(3).hex()}"
            client = mqtt_client or AsyncMqttClient(
                self.config.host, self.config.port,
                client_id=cid,
                username=self.config.username, password=self.config.password,
            )
            self.bridge = MqttBridge(bus, client, self.config)
        if getattr(self.bridge, "_origin", self.bridge) is self.bridge:
            self.bridge._origin = self
        self.health = TransportHealth(
            kind=self.kind,
            instance_id=format_host_port(self.config.host, self.config.port),
        )
        self.bridge.on_state = self._on_bridge_state
        self.bridge.on_pre_connected = self._warm_ping_before_ready
        self.bridge.on_error = self._on_bridge_error
        if hasattr(self.bridge, "mqtt_recover") and self.bridge.mqtt_recover is None:
            self.bridge.mqtt_recover = self._default_mqtt_recover
        self._peers: tuple[GatewayRootTransport, ...] = ()
        self._excluded: set[str] = set()
        self._miio_req_id = 1000
        self._last_op_rtt_ms: dict[str, float] = {}
        self._has_ping_rtt = False
        self._rtt_from_op = False
        self._rtt_spike_pending = False
        self._ping_cb_count = 0
        self._ping_probe_task: asyncio.Task[None] | None = None
        self._active_mesh_read_ok: set[str] = set()
        self._mesh_read_backoff_until: dict[str, float] = {}
        self._miio_rpc_dead_until: float = 0.0
        self._miio_rpc_warned: bool = False
        on_ping_reg = getattr(getattr(self.bridge, "client", None), "on_ping", None)
        if callable(on_ping_reg):
            on_ping_reg(self._on_ping_rtt)

    def _cancel_ping_probe(self) -> None:
        task, self._ping_probe_task = self._ping_probe_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
    def _on_ping_rtt(self, rtt_ms: float) -> None:
        if isinstance(rtt_ms, bool):
            return
        raw_ms = float(rtt_ms)
        if not math.isfinite(raw_ms):
            return
        self._ping_cb_count += 1
        ms = max(0.0, raw_ms)
        if self._rtt_from_op:
            # Drop the initial op-level RTT estimate once real broker PINGRESP arrives.
            self._rtt_from_op = False
            self._rtt_spike_pending = False
            self.health.rtt_ms_ewma = None
            self._has_ping_rtt = True
            self._record_rtt(ms, clock=None)
            return
        cur = self.health.rtt_ms_ewma
        if cur is not None and cur >= 40.0 and ms < cur * 0.4:
            # Recover immediately from a cold-start event-loop stall once normal low-latency pings arrive.
            self._rtt_spike_pending = False
            self.health.rtt_ms_ewma = None
            self._has_ping_rtt = True
            self._record_rtt(ms, clock=None)
            return
        if self._has_ping_rtt and cur is not None and ms > max(cur * 5.0, 50.0) and not self._rtt_spike_pending:
            self._rtt_spike_pending = True
            self._record_rtt(min(ms, max(cur * 2.5, 25.0)), clock=None)
            return
        self._rtt_spike_pending = False
        self._has_ping_rtt = True
        self._record_rtt(ms, clock=None)
    async def _warm_ping_before_ready(self) -> None:
        ping_fn = getattr(getattr(self.bridge, "client", None), "ping", None)
        if not callable(ping_fn):
            return
        with contextlib.suppress(Exception):
            before = self._ping_cb_count
            rtt = float(await ping_fn(timeout=0.5))
            if self._ping_cb_count == before:
                self._on_ping_rtt(rtt)
        if self._has_ping_rtt and (self.health.rtt_ms_ewma or 0.0) >= 40.0:
            await asyncio.sleep(0)
            with contextlib.suppress(Exception):
                before = self._ping_cb_count
                rtt2 = float(await ping_fn(timeout=0.5))
                if self._ping_cb_count == before:
                    self._on_ping_rtt(rtt2)
    async def ping(self, did: str | None = None, *, timeout: float = 5.0) -> float:
        """Measure MQTT broker link RTT via PINGREQ/PINGRESP (optionally verifying *did* reachability)."""
        self._require_connected()
        if did is not None and not self.can_reach(did):
            raise NotSupported(f"gateway_root cannot reach {did}")
        fn = getattr(getattr(self.bridge, "client", None), "ping", None)
        if callable(fn):
            before = self._ping_cb_count
            try:
                rtt = float(await fn(timeout=timeout))
            except (MqttError, OSError, TimeoutError) as exc:
                raise TransportError(f"gateway_root ping failed: {exc}") from exc
            if self._ping_cb_count == before:
                self._on_ping_rtt(rtt)
            return rtt
        return float(self.health.rtt_ms_ewma or 0.0)
    def _schedule_ping_probe(self) -> None:
        if not callable(getattr(getattr(self.bridge, "client", None), "ping", None)):
            return
        if (
            self._has_ping_rtt
            and self.health.rtt_ms_ewma is not None
            and self.health.rtt_ms_ewma < 40.0
        ):
            return
        self._cancel_ping_probe()
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()

            async def _probe() -> None:
                ok = False
                for delay in (0.0, 0.5, 1.5, 3.0):
                    if delay > 0.0:
                        await asyncio.sleep(delay)
                    if not self.bridge.connected:
                        return
                    try:
                        await self.ping(timeout=2.0)
                        ok = True
                        break
                    except Exception:
                        continue
                if not ok:
                    return
                for _ in range(2):
                    if not self.bridge.connected or (self.health.rtt_ms_ewma or 0.0) < 40.0:
                        return
                    await asyncio.sleep(0.25)
                    if not self.bridge.connected:
                        return
                    with contextlib.suppress(Exception):
                        await self.ping(timeout=2.0)

            task = loop.create_task(_probe(), name="gwroot-ping-probe")
            self._ping_probe_task = task
            bg_tasks = getattr(self.bridge, "_bg_tasks", None)
            if isinstance(bg_tasks, set):
                bg_tasks.add(task)
                task.add_done_callback(bg_tasks.discard)

            def _clear_task(done_t: asyncio.Task[None]) -> None:
                if self._ping_probe_task is done_t:
                    self._ping_probe_task = None
                if not done_t.cancelled():
                    exc = done_t.exception()
                    if exc is not None:
                        _LOG.debug("gateway root ping probe failed: %s", type(exc).__name__)

            task.add_done_callback(_clear_task)
    def _on_bridge_error(self, exc: BaseException) -> None:
        mark_error(self, exc, count=True, disconnect=True)
        self.health.state = "connecting"
        self._has_ping_rtt = False
        self._rtt_spike_pending = False
        self._cancel_ping_probe()
    def set_peers(self, peers: Iterable[GatewayRootTransport]) -> None:
        """Register sibling ``GatewayRootTransport`` instances for multi-gateway Mesh failover."""
        self._peers = tuple(p for p in peers if p is not self)
    def _clear_active_mesh_state(self) -> None:
        self._active_mesh_read_ok.clear()
        self._mesh_read_backoff_until.clear()
        self._miio_rpc_dead_until = 0.0
        self._miio_rpc_warned = False
    def _on_bridge_state(self, connected: bool) -> None:
        if connected:
            mark_connected(self, state="connected", clock=None)
            self._schedule_ping_probe()
        else:
            mark_error(self, "broker connection lost", count=False, disconnect=False)
            self.health.connected = False
            self.health.state = "connecting"
            self._has_ping_rtt = False
            self._rtt_spike_pending = False
            self._cancel_ping_probe()
            self._clear_active_mesh_state()
        gw_did = self.bridge._gateway_did()
        if gw_did:
            self.bridge._emit_avail(gw_did, connected)
    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        await self.bridge.start()
        self.health.connected = self.bridge.connected
    async def stop(self) -> None:
        self._cancel_ping_probe()
        self._last_op_rtt_ms.clear()
        self._clear_active_mesh_state()
        self._has_ping_rtt = False
        self._rtt_spike_pending = False
        self.health.connected = False
        self.health.state = "idle"
        await finish_cleanup(self.bridge.stop())
    def _recovery_device(self) -> DeviceInfo:
        gw_did_fn = getattr(self.bridge, "_gateway_did", None)
        gw_did = self.config.gateway_did or (gw_did_fn() if callable(gw_did_fn) else None) or ""
        gw_dev = self.bridge.devices.get(gw_did) if gw_did else None
        if gw_dev is None and self.config.host:
            ip_matches = [d for d in self.bridge.devices.values() if d.ip == self.config.host]
            gw_dev = next(
                (d for d in ip_matches if ".gateway." in (d.model or "").lower()),
                ip_matches[0] if ip_matches else None,
            )
        token = (gw_dev.token if gw_dev is not None and gw_dev.token else None) or self.config.gateway_token
        model = gw_dev.model if gw_dev is not None and gw_dev.model else ""
        did = gw_dev.did if gw_dev is not None and gw_dev.did else (gw_did or f"gwroot:{self.config.host}")
        mac = gw_dev.mac if gw_dev is not None and gw_dev.mac else None
        extra = dict(gw_dev.extra) if gw_dev is not None and isinstance(gw_dev.extra, dict) else {}
        return DeviceInfo(did=did, model=model, ip=self.config.host, mac=mac, token=token, extra=extra)
    async def _default_mqtt_recover(
        self,
        *,
        runner: Any = None,
        host_runner: Any = None,
    ) -> Any:
        from .root import RootManager

        dev = self._recovery_device()
        return await RootManager().recover_mqtt_service(
            dev,
            port=self.config.port,
            model_class=self.config.model_class or None,
            runner=runner,
            host_runner=host_runner,
        )
    def recovery_snapshot(self) -> dict[str, Any]:
        fn = getattr(self.bridge, "recovery_snapshot", None)
        if callable(fn):
            return fn()
        return {"enabled": bool(self.config.auto_recover_mqtt), "status": "idle"}
    def set_auto_recover_mqtt(self, enabled: bool) -> None:
        self.config.auto_recover_mqtt = bool(enabled)
        fn = getattr(self.bridge, "set_auto_recover_mqtt", None)
        if callable(fn):
            fn(bool(enabled))
    async def recover_mqtt(
        self,
        *,
        force: bool = True,
        runner: Any = None,
        host_runner: Any = None,
    ) -> Any:
        trigger = getattr(self.bridge, "trigger_mqtt_recovery", None)
        if not callable(trigger):
            raise TransportError("bridge does not support MQTT recovery")
        fn = (
            (lambda: self._default_mqtt_recover(runner=runner, host_runner=host_runner))
            if (runner is not None or host_runner is not None)
            else None
        )
        return await trigger(force=force, recover_fn=fn)
    # -- gateway control ---------------------------------------------------
    async def control(self, action: str, *, did: str | None = None, seconds: int = 60,
                      dry_run: bool = True, confirm: str | None = None, root_word: str | None = None,
                      shell: Any = None) -> dict[str, Any]:
        """Pair / force pair / parent scan / stop / remove / reboot; a plan unless confirmed."""
        children = [
            d
            for d in self.bridge.devices
            if d.startswith("lumi.") and d != _ctl.GATEWAY_DID and d != self.config.gateway_did
        ]
        p = _ctl.plan(action, self.config.host, did=did, seconds=seconds,
                      zigbee_send_topic=self.config.zigbee_send_topic, children=children)
        publish = self.bridge.publish if self.bridge.connected else None
        if publish is not None and action == "parent_scan":
            raw_publish, sent = publish, 0

            async def publish(topic: str, payload: bytes) -> None:
                nonlocal sent
                if sent and sent % _PARENT_SCAN_PACE_EVERY == 0:
                    await asyncio.sleep(_PARENT_SCAN_PACE_S)
                sent += 1
                await raw_publish(topic, payload)
        res = await _ctl.execute(p, dry_run=dry_run, confirm=confirm, root_word=root_word,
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
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return True only while connected and *did* is actively owned and non-sleepy."""
        if did.startswith(("blt.", "proxy.")):
            return False
        if not (self.health.connected and self.bridge.connected):
            return False
        if self._is_foreign_unheard_mesh(did):
            return False
        dev = self.bridge.devices.get(did)
        if dev is not None and is_sleepy_device_info(dev):
            return False
        return True
    # -- discovery ---------------------------------------------------------
    def add_devices(self, devices: Iterable[DeviceInfo], *, gateway_did: str | None = None) -> int:
        return self.bridge.add_devices(devices, gateway_did=gateway_did)
    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.bridge.devices.values())
    def _set_op_rtt(self, did: str, rtt_ms: float) -> None:
        if did not in self._last_op_rtt_ms and len(self._last_op_rtt_ms) >= 4096:
            self._last_op_rtt_ms.pop(next(iter(self._last_op_rtt_ms)), None)
        self._last_op_rtt_ms[did] = rtt_ms
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the measured local RTT (ms) for ``did`` on this transport."""
        return self._last_op_rtt_ms.pop(did, None)
    def _is_foreign_unheard_mesh(self, did: str) -> bool:
        if did in self.bridge.heard or not self._is_mesh_subdevice(did):
            return False
        dev = self.bridge.devices.get(did)
        gw_did = self.bridge._gateway_did()
        if dev is None or not gw_did or did == gw_did:
            return False
        if dev.parent_did not in (None, "", "0", gw_did):
            return True
        return any(p.bridge.connected and did in p.bridge.heard for p in self._peers)
    def is_standby_for(self, did: str) -> bool:
        """True when *did* is a BLE Mesh subdevice currently backed by a sibling gateway."""
        return self._is_foreign_unheard_mesh(did)
    def can_reach(self, did: str) -> bool:
        if not (self.bridge.connected and did not in self._excluded and did in self.bridge.devices):
            return False
        if self._is_mesh_group(did):
            return did in self.bridge.heard or bool(self.bridge.mesh_group_members.get(did))
        if self._is_foreign_unheard_mesh(did):
            dev = self.bridge.devices.get(did)
            gw_did = self.bridge._gateway_did()
            return bool(self._peers) or bool(dev is not None and gw_did and dev.parent_did == gw_did)
        return True
    def has_push(self, did: str) -> bool:
        """Per-device push check: Zigbee/gateway push immediately; BLE/Mesh only once a live prop/event pushed."""
        if not self.can_reach(did) or self.is_standby_for(did):
            return False
        if self._is_mesh_subdevice(did) or self._is_ble(did) or self._is_mesh_group(did):
            return did in self.bridge.prop_pushed
        return True
    def is_push_only_read(self, did: str) -> bool:
        """Return True when reads for *did* only consult local push cache."""
        if did in self._active_mesh_read_ok:
            return False
        return self._is_push_only_read(did)
    def has_pushed_key(self, did: str, siid: int, piid: int) -> bool:
        """Return True when *(siid, piid)* has actually been pushed for *did*."""
        if not self.can_reach(did) or self.is_standby_for(did):
            return False
        if self._is_mesh_subdevice(did) or self._is_ble(did) or self._is_mesh_group(did):
            return (siid, piid) in self.bridge.prop_pushed_keys.get(did, ())
        return True
    def prefer_local_active_mesh(self, did: str) -> bool:
        """Return True once this gateway has answered at least one active BLE Mesh get_properties RPC."""
        return bool(self._active_mesh_read_ok)
    # -- control -----------------------------------------------------------
    async def get_props(
        self,
        keys: Iterable[PropKey],
        *,
        allow_active_mesh: bool = False,
    ) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        self._require_connected()
        for k in keys:
            self._last_op_rtt_ms.pop(k.did, None)
        if self.bridge.miio_ack_seen:
            self._miio_rpc_dead_until = 0.0
        now = self.bridge.clock()
        pending = [k for k in keys if not self.bridge.fresh((k.did, k.siid, k.piid))]
        active_mesh_dids: set[str] = set()
        if pending:
            rpc_dead = (not self.bridge.miio_ack_seen) and now < self._miio_rpc_dead_until
            if not rpc_dead:
                for k in pending:
                    did = k.did
                    if (
                        (allow_active_mesh or did in self._active_mesh_read_ok)
                        and self._is_mains_mesh_subdevice(did)
                        and now >= self._mesh_read_backoff_until.get(did, 0.0)
                    ):
                        active_mesh_dids.add(did)
        non_skipped = [
            k for k in pending if not self._is_push_only_read(k.did) or k.did in active_mesh_dids
        ]
        if non_skipped and all(k.did in active_mesh_dids for k in non_skipped):
            req_timeout = min(self.config.get_timeout, self.config.mesh_get_timeout)
        else:
            req_timeout = self.config.get_timeout
        t0 = time.monotonic()
        hit_ts: dict[tuple[str, int, int], float] = {}
        collected = (
            await self._request_and_collect(
                pending,
                req_timeout,
                hit_ts=hit_ts,
                active_mesh_dids=active_mesh_dids,
            )
            if non_skipped
            else {}
        )
        ok_collected, collected_dids, ok_dids = _partition_collected(collected)
        if ok_collected:
            self._record_arrival_rtt(ok_collected, hit_ts, t0)
        if active_mesh_dids:
            ack_now = self.bridge.clock()
            for did in active_mesh_dids:
                if did in ok_dids:
                    self._active_mesh_read_ok.add(did)
                    self._mesh_read_backoff_until.pop(did, None)
                    self._miio_rpc_dead_until = 0.0
                elif did in collected_dids:
                    self._miio_rpc_dead_until = 0.0
                elif not self.bridge.miio_ack_seen:
                    self._miio_rpc_dead_until = ack_now + _MIIO_RPC_DEAD_COOLDOWN_S
                    if not self._miio_rpc_warned:
                        self._miio_rpc_warned = True
                        _LOG.warning(
                            "gateway_root %s:%s did not reply on miio/command_ack for BLE Mesh read "
                            "(%s); confirm openmiio_agent is running on the gateway (stock mosquitto only bridges Zigbee)",
                            self.config.host,
                            self.config.port,
                            did,
                        )
                else:
                    if did not in self._mesh_read_backoff_until and len(self._mesh_read_backoff_until) >= 4096:
                        self._mesh_read_backoff_until.pop(next(iter(self._mesh_read_backoff_until)), None)
                    self._mesh_read_backoff_until[did] = ack_now + _MESH_READ_BACKOFF_S
        out: list[PropValue] = []
        for k in keys:
            tup = (k.did, k.siid, k.piid)
            pv = collected.get(tup)
            if pv is None:
                cached = self.bridge.cache.get(tup)
                if cached is not None and (not self._is_mesh_subdevice(k.did) or self.bridge.fresh(tup)):
                    pv = cached
            if pv is None:
                push_only = (self._is_push_only_read(k.did) and k.did not in self._active_mesh_read_ok) or (
                    k.did in active_mesh_dids
                )
                code = CODE_NO_VALUE if push_only else -1
                pv = PropValue(key=k, value=None, code=code, source=self.kind)
            elif pv.code == 0 and tup not in collected and k.did not in self._last_op_rtt_ms and self.bridge.fresh(tup):
                self._set_op_rtt(k.did, 0.2)
            out.append(pv)
        return out
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        self._require_connected()
        by_did: dict[str, list[PropValue]] = {}
        for v in values:
            self._last_op_rtt_ms.pop(v.key.did, None)
            self.bridge._prop_diff.invalidate_key(v.key.did, v.key.siid, v.key.piid)
            if self._is_ble(v.key.did):
                raise NotSupported(f"{v.key.did} is a BLE sensor; not writable via gateway")
            by_did.setdefault(v.key.did, []).append(v)
        want = {(v.key.did, v.key.siid, v.key.piid): v for v in values}
        # listen before publishing so an echo during publish() is not lost
        t0 = time.monotonic()

        def _encode_zigbee_set(did: str, items: list[Any]) -> bytes:
            return zigbee_conv.encode_set(did, items, model=self._device_model(did))

        hit_ts: dict[tuple[str, int, int], float] = {}
        echoes = await self._publish_and_collect(
            set(want),
            self.config.set_timeout,
            by_did,
            mgl03_conv.encode_miio_set,
            _encode_zigbee_set,
            write_values=want,
            hit_ts=hit_ts,
        )
        if echoes:
            self._record_arrival_rtt(echoes, hit_ts, t0)
        out: list[PropValue] = []
        fallback_items: list[tuple[int, PropValue, list[str]]] = []
        for idx, v in enumerate(values):
            tup = (v.key.did, v.key.siid, v.key.piid)
            echo = echoes.get(tup)
            res = echo if echo is not None else PropValue(
                key=v.key, value=v.value, code=CODE_TIMEOUT, source=self.kind
            )
            if res.code in _GROUP_FALLBACK_CODES and self._is_mesh_group(v.key.did):
                members = [
                    m for m in self.bridge.mesh_group_members_for(v.key.did)
                    if m not in self._excluded and not self._is_mesh_group(m)
                ]
                if members:
                    fallback_items.append((idx, v, members))
            out.append(res)

        if fallback_items:
            member_by_did: dict[str, list[PropValue]] = {}
            member_want: dict[tuple[str, int, int], PropValue] = {}
            for _idx, v, members in fallback_items:
                for m_did in members:
                    pv = PropValue(
                        key=PropKey(m_did, v.key.siid, v.key.piid),
                        value=v.value,
                        source=self.kind,
                    )
                    member_by_did.setdefault(m_did, []).append(pv)
                    member_want[(m_did, v.key.siid, v.key.piid)] = pv
            if member_want:
                fb_t0 = time.monotonic()
                m_echoes = await self._publish_and_collect(
                    set(member_want),
                    self.config.set_timeout,
                    member_by_did,
                    mgl03_conv.encode_miio_set,
                    _encode_zigbee_set,
                    write_values=member_want,
                    pace_every=4,
                    pace_delay=0.02,
                )
                fb_ms = max(0.0, (time.monotonic() - fb_t0) * 1000.0)
                link_ms = (
                    float(self.health.rtt_ms_ewma)
                    if self._has_ping_rtt and self.health.rtt_ms_ewma is not None
                    else None
                )
                for idx, v, members in fallback_items:
                    ok_any = any(
                        (e := m_echoes.get((m_did, v.key.siid, v.key.piid))) is not None and e.code in (0, 1)
                        for m_did in members
                    )
                    if ok_any:
                        ok_pv = PropValue(key=v.key, value=v.value, code=0, source=self.kind)
                        out[idx] = ok_pv
                        self.bridge._emit_prop(ok_pv)
                        self._set_op_rtt(v.key.did, min(fb_ms, link_ms) if link_ms is not None else fb_ms)
        return out
    async def call_action(self, call: ActionCall) -> dict:
        self._require_connected()
        if self._is_ble(call.did):
            raise NotSupported(f"{call.did} is a BLE device; actions not supported via gateway")
        if self._is_gateway_miio(call.did):
            self._miio_req_id = (self._miio_req_id + 1) % 2_000_000_000 or 1
            topic = self.config.miio_send_topic
            payload = dumps_bytes({
                "id": int(self._miio_req_id),
                "method": "action",
                "params": {"did": call.did, "siid": call.siid, "aiid": call.aiid, "in": list(call.params)},
            })
        else:
            miot_map = zigbee_conv.lumi_miot_prop_map(self._device_model(call.did))
            mapped = miot_map.get((call.siid, 1)) if call.aiid == 1 else None
            if mapped is not None and mapped[0] in ("4.1.85", "4.2.85", "4.3.85") and mapped[1] == "bool":
                pv = self.bridge.cache.get((call.did, call.siid, 1))
                if pv is None:
                    lk = _cat_conv.lumi_key(mapped[0])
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
        t0 = time.monotonic()
        try:
            await self.bridge.publish(topic, payload)
        except TimeoutError as exc:
            raise AmbiguousTransportError(f"gateway_root action timed out: {exc}") from exc
        except (NotSupported, AmbiguousTransportError, TransportError):
            raise
        except (MqttError, OSError) as exc:
            if "not connected" in str(exc).lower():
                raise TransportError(str(exc)) from exc
            if "timeout" in str(exc).lower() or isinstance(exc.__cause__, TimeoutError):
                raise AmbiguousTransportError(f"gateway_root action timed out: {exc}") from exc
            raise TransportError(str(exc)) from exc
        if self._has_ping_rtt and self.health.rtt_ms_ewma is not None:
            act_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
            self._set_op_rtt(call.did, min(act_ms, float(self.health.rtt_ms_ewma)))
        return {"code": 0, "did": call.did, "siid": call.siid, "aiid": call.aiid}
    @property
    def supports_push(self) -> bool:
        return True
    # -- internals ---------------------------------------------------------
    def _require_connected(self) -> None:
        if not self.bridge.connected:
            raise TransportError("gateway_root bridge is not connected")
    def _device_model(self, did: str) -> str | None:
        dev = self.bridge.devices.get(did)
        return (dev.model or None) if dev is not None else None
    def _is_ble(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        proto = (dev.protocol or "").strip().lower()
        if proto in ("ble", "bt") or did.startswith("blt."):
            return True
        if proto in ("mesh", "ble_mesh"):
            return False
        return _cat_conv.model_kind(dev.model) == "ble"
    def _is_mesh_subdevice(self, did: str) -> bool:
        if self._is_mesh_group(did):
            return False
        dev = self.bridge.devices.get(did)
        if dev is None or mgl03_conv.is_gateway_model(dev.model) or _cat_conv.model_kind(dev.model) == "gateway":
            return False
        if (dev.protocol or "").strip().lower() in ("mesh", "ble_mesh"):
            return True
        if is_mesh_urn((dev.urn or "").strip().lower()):
            return True
        return _cat_conv.model_kind(dev.model) == "mesh"
    def _record_arrival_rtt(
        self,
        items: Mapping[tuple[str, int, int], Any],
        hit_ts: Mapping[tuple[str, int, int], float],
        t0: float,
    ) -> None:
        now = time.monotonic()
        op_rtts: list[float] = []
        link_ms = (
            float(self.health.rtt_ms_ewma)
            if self._has_ping_rtt and self.health.rtt_ms_ewma is not None
            else None
        )
        min_ts_by_did: dict[str, float | None] = {}
        for k in items:
            did_hit = k[0]
            ts = hit_ts.get(k)
            cur = min_ts_by_did.get(did_hit)
            if ts is not None and (cur is None or ts < cur):
                min_ts_by_did[did_hit] = ts
            elif did_hit not in min_ts_by_did:
                min_ts_by_did[did_hit] = None
        for did_hit, min_ts in min_ts_by_did.items():
            did_rtt = max(0.0, ((min_ts if min_ts is not None else now) - t0) * 1000.0)
            self._set_op_rtt(did_hit, min(did_rtt, link_ms) if link_ms is not None else did_rtt)
            op_rtts.append(did_rtt)
        if op_rtts and not self._has_ping_rtt:
            self._rtt_from_op = True
            self._record_rtt(min(op_rtts), clock=None)

    def _is_sleepy_zigbee(self, did: str) -> bool:
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        m = (dev.model or "").strip().lower()
        return m in ("lumi.weather", "lumi.remote", "lumi.sen_ill", "lumi.vibration") or m.startswith((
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
            "lumi.ctrl_86sw",
            "lumi.86sw",
            "lumi.button.",
            "lumi.knob.",
            "lumi.airrtc.",
        ))
    def _is_mains_mesh_subdevice(self, did: str) -> bool:
        if not self._is_mesh_subdevice(did) or self._is_ble(did) or self._is_mesh_group(did):
            return False
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        extra = getattr(dev, "extra", None)
        if isinstance(extra, Mapping) and (extra.get("sleepy") or extra.get("battery_powered") or extra.get("passive")):
            return False
        return not is_sleepy_mesh_model(dev.model)
    def _is_push_only_read(self, did: str) -> bool:
        return (
            self._is_ble(did)
            or self._is_mesh_subdevice(did)
            or self._is_mesh_group(did)
            or self._is_sleepy_zigbee(did)
        )
    def _is_mesh_group(self, did: str) -> bool:
        if did.startswith("group.") or bool(self.bridge.mesh_group_members.get(did)):
            return True
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        if (dev.protocol or "").strip().lower() == "mesh_group":
            return True
        return _cat_conv.model_kind(dev.model) == "mesh_group"
    def _is_gateway_miio(self, did: str) -> bool:
        if self._is_mesh_group(did):
            return True
        dev = self.bridge.devices.get(did)
        if dev is None:
            return False
        if mgl03_conv.is_gateway_model(dev.model) or _cat_conv.model_kind(dev.model) == "gateway":
            return True
        if self._is_mesh_subdevice(did):
            return True
        return did.isascii() and did.isdigit()
    async def _request_and_collect(
        self,
        keys: list[PropKey],
        timeout: float,
        *,
        hit_ts: dict[tuple[str, int, int], float] | None = None,
        active_mesh_dids: AbstractSet[str] = frozenset(),
    ) -> dict[tuple[str, int, int], PropValue]:
        by_did: dict[str, list[PropKey]] = {}
        for k in keys:
            if self._is_push_only_read(k.did) and k.did not in active_mesh_dids:
                continue  # BLE / sleepy / unprobed BLE Mesh / sleepy Zigbee are push-only
            by_did.setdefault(k.did, []).append(k)
        # Never block 3s waiting for a reply that cannot come
        want = {(k.did, k.siid, k.piid) for ks in by_did.values() for k in ks}
        grace = min(self.config.partial_grace, timeout) if self.config.partial_grace > 0 else None

        def _encode_zigbee_get(did: str, items: list[PropKey]) -> bytes:
            return zigbee_conv.encode_get(did, items, model=self._device_model(did))

        return await self._publish_and_collect(
            want, timeout, by_did, mgl03_conv.encode_miio_get, _encode_zigbee_get,
            partial_grace=grace, hit_ts=hit_ts,
        )
    async def _publish_and_collect(
        self, want: set[tuple[str, int, int]], timeout: float, by_did: dict[str, list[Any]],
        miio_encode: Callable[..., Any], zigbee_encode: Callable[[str, list[Any]], Any],
        *, write_values: Mapping[tuple[str, int, int], PropValue] | None = None,
        partial_grace: float | None = None,
        hit_ts: dict[tuple[str, int, int], float] | None = None,
        pace_every: int = 0,
        pace_delay: float = 0.02,
    ) -> dict[tuple[str, int, int], PropValue]:
        """Listen for ``want`` first (so no reply is missed), publish one request per device
        (miio topic for the gateway itself, zigbee topic otherwise), return what came back."""
        done, got, unsub = self._begin_collect(
            want, timeout, write_values=write_values, partial_grace=partial_grace, hit_ts=hit_ts,
        )
        sent_ids: list[int] = []
        try:
            for sent_n, (did, items) in enumerate(by_did.items(), start=1):
                if self._is_gateway_miio(did):
                    self._miio_req_id = (self._miio_req_id + 1) % 2_000_000_000 or 1
                    rid = self._miio_req_id
                    sent_ids.append(rid)
                    self.bridge.pending_miio_ids.add(rid)
                    if write_values is None:
                        self.bridge.pending_miio_reads.add(rid)
                    self.bridge.pending_miio_targets[rid] = [
                        (did, int(item.key.siid), int(item.key.piid))
                        if hasattr(item, "key")
                        else (did, int(item.siid), int(item.piid))
                        for item in items
                    ]
                    await self.bridge.publish(
                        self.config.miio_send_topic, miio_encode(did, items, req_id=rid))
                else:
                    await self.bridge.publish(self.config.zigbee_send_topic, zigbee_encode(did, items))
                if pace_every > 0 and sent_n % pace_every == 0 and sent_n < len(by_did):
                    await asyncio.sleep(pace_delay)
            if not done.done():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(timeout):
                        await done
            return got
        except MqttError as exc:
            raise TransportError(f"gateway_root publish failed: {exc}") from exc
        finally:
            for rid in sent_ids:
                self.bridge.pending_miio_ids.discard(rid)
                self.bridge.pending_miio_reads.discard(rid)
                self.bridge.pending_miio_targets.pop(rid, None)
            unsub()
            if not done.done():
                done.cancel()
    def _begin_collect(
        self,
        want: set[tuple[str, int, int]],
        timeout: float,
        *,
        write_values: Mapping[tuple[str, int, int], PropValue] | None = None,
        partial_grace: float | None = None,
        hit_ts: dict[tuple[str, int, int], float] | None = None,
    ) -> tuple[asyncio.Future[None], dict[tuple[str, int, int], PropValue], Callable[[], None]]:
        """Subscribe to PROP synchronously without allocating a wrapper Task."""
        got: dict[tuple[str, int, int], PropValue] = {}
        loop = asyncio.get_running_loop()
        done: asyncio.Future[None] = loop.create_future()
        if not want:
            done.set_result(None)
            return done, got, lambda: None
        grace_handle: asyncio.TimerHandle | None = None

        def _arm_grace() -> None:
            nonlocal grace_handle
            if partial_grace is None or partial_grace <= 0 or partial_grace >= timeout or done.done():
                return
            if grace_handle is not None:
                grace_handle.cancel()
            grace_handle = loop.call_later(
                partial_grace, lambda: done.set_result(None) if not done.done() else None
            )

        def _h(pv: PropValue) -> None:
            if pv.source != self.kind:
                return
            tup = (pv.key.did, pv.key.siid, pv.key.piid)
            if tup in want:
                if hit_ts is not None and tup not in hit_ts:
                    hit_ts[tup] = time.monotonic()
                got[tup] = pv
                if len(got) == len(want) and not done.done():
                    done.set_result(None)
                else:
                    _arm_grace()

        on_prop_fn = getattr(self.bridge, "on_prop", None)
        if callable(on_prop_fn):
            unsub_prop = on_prop_fn(_h)

            def _bus_h(pv: PropValue) -> None:
                if pv.origin is None:
                    _h(pv)
        else:
            unsub_prop = None

            def _bus_h(pv: PropValue) -> None:
                if pv.origin in (None, self.bridge.instance_id):
                    _h(pv)

        unsub_bus_prop = self.bus.subscribe(PROP, _bus_h)
        unsub_ack: Callable[[], None] | None = None
        if write_values is not None:
            def _ack_h(did: str, siid: int, piid: int, code: int) -> None:
                tup = (did, siid, piid)
                if tup in want and tup not in got:
                    if hit_ts is not None and tup not in hit_ts:
                        hit_ts[tup] = time.monotonic()
                    orig = write_values.get(tup)
                    val = orig.value if orig is not None else None
                    got[tup] = PropValue(key=PropKey(did, siid, piid), value=val, code=code, source=self.kind)
                    if len(got) == len(want) and not done.done():
                        done.set_result(None)
                    else:
                        _arm_grace()

            unsub_ack = self.bridge.on_write_ack(_ack_h)

        unsubscribed = False

        def _unsub_all() -> None:
            nonlocal grace_handle, unsubscribed
            if unsubscribed:
                return
            unsubscribed = True
            if grace_handle is not None:
                grace_handle.cancel()
                grace_handle = None
            if unsub_prop is not None:
                unsub_prop()
            unsub_bus_prop()
            if unsub_ack is not None:
                unsub_ack()

        return done, got, _unsub_all
    def _start_collect(
        self,
        want: set[tuple[str, int, int]],
        timeout: float,
        *,
        write_values: Mapping[tuple[str, int, int], PropValue] | None = None,
        partial_grace: float | None = None,
        hit_ts: dict[tuple[str, int, int], float] | None = None,
    ) -> tuple[asyncio.Future[dict[tuple[str, int, int], PropValue]], Callable[[], None]]:
        """Subscribe to PROP *now* (synchronously) and return a future that
        resolves with the matching values once all arrived, after partial_grace, or on timeout."""
        loop = asyncio.get_running_loop()
        done, got, unsub = self._begin_collect(
            want, timeout, write_values=write_values, partial_grace=partial_grace, hit_ts=hit_ts,
        )
        res_fut: asyncio.Future[dict[tuple[str, int, int], PropValue]] = loop.create_future()
        if done.done():
            unsub()
            res_fut.set_result(got)
            return res_fut, lambda: None

        safe_timeout = (
            float(timeout)
            if not isinstance(timeout, bool) and math.isfinite(float(timeout)) and float(timeout) >= 0.0
            else 0.0
        )
        cancelled = False

        def _finish() -> None:
            unsub()
            if not res_fut.done():
                if cancelled:
                    res_fut.cancel()
                else:
                    res_fut.set_result(got)

        timeout_handle = loop.call_later(safe_timeout, _finish)

        def _on_done(_f: asyncio.Future[None]) -> None:
            timeout_handle.cancel()
            _finish()

        done.add_done_callback(_on_done)

        def _cancel_and_unsub() -> None:
            nonlocal cancelled
            cancelled = True
            timeout_handle.cancel()
            if not done.done():
                done.cancel()
            unsub()

        return res_fut, _cancel_and_unsub
