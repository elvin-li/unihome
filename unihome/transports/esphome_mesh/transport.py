"""UniHome Transport implementation for ESPHome Bluetooth Mesh (GATT Proxy + 0x2A ADV + passive RX)."""
from __future__ import annotations



import asyncio
import collections
import contextlib
import logging
import math
import struct
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from unihome.ble import mesh as meshmod
from unihome.ble.adapter import BleAdapter, MeshNode
from unihome.ble.mibeacon import normalize_mac
from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.net.engine import finish_cleanup, spawn_bg_task
from unihome.transports._common import is_sleepy_mesh_model, mark_connected, mark_error
from unihome.transports.base import DeviceOffline, NotSupported, Transport, TransportError

from .health import (
    HealthMonitorConfig,
    LifeguardObserver,
    MeshHealthTracker,
    MeshProbeScheduler,
    PowerSource,
    ProbeCommand,
    ProbeOutcome,
    TrafficSource,
    classify_power_source,
)
from .pool import ActiveGattSession, EspHomeProxyPool, ProxyConfig, proxy_seeds_within_epsilon
from .state import (
    MeshDeviceSpec,
    MeshRule,
    MeshSeqUnavailableError,
    MeshStateStore,
    normalize_single_light_sig_rules,
)

_LOG = logging.getLogger(__name__)
DEFAULT_ACK_TIMEOUT_S = 3.0
_BATCH_ACK_TIMEOUT_CAP_S = 0.8
_GET_CONCURRENCY = 3
_MAX_CACHED_PROPS = 2048
_SLEEPY_CACHE_TTL_S = 60.0
_CONFIRMED_ONLINE_TTL_S = 1800.0
_ADV_SEEN_THROTTLE_S = 5.0
_LIT_WAKE_WINDOW_S = 1.5
_NEAR_FIELD_ZERO_RELAY_RSSI_DBM = -66.0
_ONE_HOP_RELAY_RSSI_DBM = -76.0
_DEFAULT_UNICAST_TTL = 4
_DEFAULT_GROUP_TTL = 3
_DIRECT_TTL0_FAST_TIMEOUT_S = 0.45
_MISSING = object()
_ST_HB_LE = struct.Struct("<HB")
_ST_HhB_LE = struct.Struct("<HhB")
_ST_HHhB_LE = struct.Struct("<HHhB")
_LIGHT_SET_NOTIFY = {1: "8204", 2: "824E", 3: "8266", 4: "8278"}


def _pct_to_lightness(pct: int, *, pct_scale: bool = False) -> int:
    val = max(0, min(100, int(pct)))
    if pct_scale:
        return val
    return 0 if val == 0 else max(1, min(65535, round(val * 65535 / 100)))


def _resolve_rule_target(
    dev: MeshDeviceSpec,
    siid: int,
    piid: int,
    *,
    for_set: bool = False,
) -> tuple[int, str, str, bool]:
    is_grp = meshmod.is_group_address(dev.pri_address)
    is_curtain = dev.category in ("curtain", "cover")
    is_climate = dev.category == "climate"
    rule = dev.learned_rules.get((siid, piid))
    notify = rule.notify.upper() if rule is not None else "C5"
    fmt = rule.fmt if rule is not None else dev.formats.get((siid, piid), "")
    idx = rule.index if rule is not None else 0

    if is_curtain:
        notify, idx = "C5", 0
        if not fmt:
            fmt = "uint8"
    elif is_climate:
        notify, idx = "C5", 0
    elif rule is None and dev.proto in ("auto", "sig"):
        if dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
            notify, idx = "8204", 0 if is_grp else (siid - 2)
        elif for_set and dev.category in ("light", "dimmer", "cct_light", "rgb_light") and siid == 2:
            notify = _LIGHT_SET_NOTIFY.get(piid, notify)
    if dev.proto == "miot":
        notify, idx = "C5", 0
    elif notify == "824E" and meshmod.sig_lightness_uses_raw_u16(
        dev.formats, getattr(dev, "prop_ranges", None), (siid, piid)
    ):
        fmt = "uint16"

    dst = dev.pri_address if is_grp else (dev.pri_address + idx)
    return dst, notify, fmt, is_grp


def _encode_set_access(
    dev: MeshDeviceSpec,
    siid: int,
    piid: int,
    value: Any,
    tid: int,
) -> tuple[int, bytes, str]:
    """Encode a property write into ``(dst_unicast_or_group, access_bytes, notify_tag)``."""
    dst, notify, fmt, is_grp = _resolve_rule_target(dev, siid, piid, for_set=True)
    t = tid & 0xFF
    if notify == "8204":
        op = meshmod.OP_ONOFF_SET_UNACK if is_grp else meshmod.OP_ONOFF_SET
        return dst, op + bytes([1 if bool(value) else 0, t]), "8204"
    if notify == "824E":
        op = meshmod.OP_LIGHTNESS_SET_UNACK if is_grp else meshmod.OP_LIGHTNESS_SET
        eff_formats = dev.formats if (siid, piid) in dev.formats else ({(siid, piid): fmt} if fmt else {})
        lightness_u16 = meshmod.miot_to_sig_lightness(
            int(value),
            eff_formats,
            getattr(dev, "prop_ranges", None),
            (siid, piid),
            pct_scale=meshmod.is_pct_sig_lightness_model(getattr(dev, "model", "")),
        )
        return dst, op + meshmod._U16_LE.pack(lightness_u16) + bytes([t]), "824E"
    if notify in ("8266", "8260"):
        kelvin = max(800, min(20000, int(value)))
        op = meshmod.OP_CTL_TEMP_SET_UNACK if is_grp else meshmod.OP_CTL_TEMP_SET
        return dst, op + meshmod._HH_LE.pack(kelvin, 0) + bytes([t]), notify
    if notify == "8278":
        if isinstance(value, (tuple, list)) and len(value) >= 3:
            hue16, sat16, light16 = meshmod.rgb_to_hsl16(int(value[0]), int(value[1]), int(value[2]))
        else:
            hue16, sat16, light16 = meshmod.rgb24_to_hsl16(int(value))
        return dst, meshmod.encode_hsl_set(light16, hue16, sat16, t, ack=not is_grp), "8278"

    if not fmt:
        if isinstance(value, bool):
            fmt = "bool"
        elif isinstance(value, float):
            fmt = "float"
        elif isinstance(value, int):
            fmt = "uint8" if 0 <= value <= 255 else ("uint16" if 0 <= value <= 65535 else "uint32")
        else:
            fmt = "string"
    val_bytes, miot_type = meshmod.encode_miot_typed_value(fmt, value)
    return dst, meshmod.encode_miot_set(siid, piid, val_bytes, ack=not is_grp, tid=t, miot_type=miot_type), "C5"


def _encode_get_access(dev: MeshDeviceSpec, siid: int, piid: int) -> tuple[int, bytes]:
    dst, notify, _fmt, _is_grp = _resolve_rule_target(dev, siid, piid, for_set=False)
    if notify == "8204":
        return dst, meshmod.OP_ONOFF_GET
    if notify == "824E":
        return dst, meshmod.OP_LIGHTNESS_GET
    if notify == "8266":
        return dst, meshmod.OP_CTL_TEMP_GET
    if notify == "8260":
        return dst, meshmod.OP_CTL_GET
    if notify == "8278":
        return dst, meshmod.OP_LIGHT_HSL_GET
    return dst, meshmod.encode_miot_get(siid, piid)


def _parse_key16(val: Any) -> bytes | None:
    if isinstance(val, Mapping):
        val = val.get("key") or val.get("net_key") or val.get("app_key") or val.get("dev_key")
    if isinstance(val, (bytes, bytearray)):
        b = bytes(val)
        return b if len(b) == 16 else None
    if isinstance(val, str):
        s = val.strip()
        if len(s) == 32:
            with contextlib.suppress(ValueError):
                b = bytes.fromhex(s)
                return b if len(b) == 16 else None
    return None


def _infer_mesh_category(model: str, current: str = "") -> str:
    m = model.lower()
    if any(tok in m for tok in ("light", "bulb", "lamp", "ceiling")):
        return "light"
    if any(tok in m for tok in ("curtain", "cover", "blind")):
        return "curtain"
    if any(tok in m for tok in ("aircondition", "thermostat", "heater", "climate")):
        return "climate"
    if "plug" in m or "outlet" in m:
        return "plug"
    if any(tok in m for tok in ("remote", "button", "knob", "wireless_switch")):
        return "remote"
    if any(tok in m for tok in ("sensor", "magnet", "motion", "thermometer", "hygrometer", "water_leak", "smoke")):
        return "sensor"
    if ".lock." in m or m.endswith(".lock") or "door_lock" in m:
        return "lock"
    return current or "switch"


def _is_sleepy_mesh_device(dev: MeshDeviceSpec) -> bool:
    """Return True for passive/battery BLE Mesh categories without mains actuators."""
    return is_sleepy_mesh_model(
        dev.model,
        dev.category,
        mains_powered=getattr(dev, "mains_powered", None),
    )


class _PendingMeshVerify:
    __slots__ = (
        "already_waited",
        "category",
        "did",
        "event",
        "last_reported",
        "matched",
        "piid",
        "received_any",
        "siid",
        "target",
        "task",
    )

    def __init__(
        self,
        *,
        did: str,
        siid: int,
        piid: int,
        target: Any,
        category: str,
        already_waited: bool = False,
    ) -> None:
        self.did = did
        self.siid = siid
        self.piid = piid
        self.target = target
        self.category = category
        self.already_waited = bool(already_waited)
        self.event = asyncio.Event()
        self.matched = False
        self.received_any = False
        self.last_reported: Any = None
        self.task: asyncio.Task[None] | None = None


class EspHomeMeshTransport(Transport):
    """BLE Mesh 2.0 / 1.0 transport backed by ESPHome Bluetooth proxies."""
    kind: TransportKind = TransportKind.ESPHOME_MESH
    def __init__(
        self,
        bus: EventBus,
        state: MeshStateStore,
        *,
        adapter: BleAdapter | None = None,
        proxies: list[ProxyConfig] | None = None,
        esphome_manager: Any | None = None,
        external_gatt_active: Callable[[], bool] | None = None,
        ack_timeout_s: float = DEFAULT_ACK_TIMEOUT_S,
        client_factory: Callable[[ProxyConfig], Any] | None = None,
        key_provider: Any | None = None,
        command_verify: bool = True,
        command_retries: int = 2,
        verify_wait_s: float = 0.85,
        verify_get_wait_s: float = 1.2,
        clock: Callable[[], float] = time.monotonic,
        health_config: HealthMonitorConfig | None = None,
        health_monitor: bool = True,
        fresh_online_checker: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(bus)
        self.state = state
        self.adapter = adapter or BleAdapter(bus)
        self._clock = clock
        self._health_monitor_enabled = bool(health_monitor)
        self._health_tracker = MeshHealthTracker(health_config, clock=self._clock)
        self._lifeguard = LifeguardObserver()
        self._fresh_online_checker = fresh_online_checker
        self._mac_to_did: dict[str, str] = {}
        self._last_adv_seen_ts: dict[str, float] = {}
        self._last_wake_rx_ts: dict[str, float] = {}
        self._wake_callbacks: dict[str, list[Callable[[], Any]]] = {}
        self._active_writes = 0
        self._unsub_adv_health: Callable[[], None] | None = None
        self._unsub_bus_prop: Callable[[], None] | None = None
        self.ack_timeout_s = max(0.05, float(ack_timeout_s))
        self._key_provider = key_provider
        self.command_verify = bool(command_verify)
        self.command_retries = max(0, min(3, int(command_retries)))
        self._verify_wait_s = max(0.05, float(verify_wait_s))
        self._verify_get_wait_s = max(0.05, float(verify_get_wait_s))
        self._pending_cmd_verify: dict[tuple[str, int, int], _PendingMeshVerify] = {}
        self._cmd_verify_tasks: set[asyncio.Task[None]] = set()
        self._cmd_verify_stats: dict[str, int] = {
            "confirmed": 0,
            "retries": 0,
            "recovered": 0,
            "queries": 0,
            "mismatches": 0,
            "unacked": 0,
        }
        self._heard_dids: set[str] = set()
        self._heard_ts: dict[str, float] = {}
        self._unacked_streak: dict[str, int] = {}
        self._heard_prop_dids: set[str] = set()
        self._heard_prop_keys: dict[str, set[tuple[int, int]]] = {}
        self._heard_prop_key_ts: dict[tuple[str, int, int], float] = {}
        self._unreachable_dids: set[str] = set()
        self._reset_dids: set[str] = set()
        self._sig_u16_seen: set[str] = set()
        self._last_tx_meta: collections.OrderedDict[str, tuple[float, str]] = collections.OrderedDict()
        self._cached_props: collections.OrderedDict[tuple[str, int, int], Any] = collections.OrderedDict()
        self._cached_prop_ts: dict[tuple[str, int, int], float] = {}
        self.avg_ack_ms: float | None = None
        self._write_locks: dict[str, asyncio.Lock] = {}
        self._seq_alloc_lock = asyncio.Lock()
        self._stopped = False
        self.decoder: meshmod.MeshDecoder | None = None
        self.correlator = meshmod.TxCorrelator()
        self.pool = EspHomeProxyPool(
            self.adapter,
            self.state,
            decoder=self.decoder,
            correlator=self.correlator,
            external_gatt_active=external_gatt_active,
            source=self.kind,
            client_factory=client_factory,
            on_gatt_connected=self._on_gatt_connected,
            on_gatt_disconnected=self._on_gatt_disconnected,
            model_for_address=self._model_for_mac,
        )
        self.mesh_pool = self.pool
        if self.state.keys_ready:
            self.state.ensure_rpl_isolation(persist=False)
            if self.state._seq_dirty and getattr(self.state, "_loaded", False) and self.state.path is not None:
                self.state._schedule_urgent_save()
            self.decoder = self._build_decoder()
            self.pool.decoder = self.decoder
        if self.state.proxy_health_seeds:
            self.pool.import_health_seeds(self.state.proxy_health_seeds)
        if proxies:
            self.pool.set_proxies(proxies)
        self._esphome_manager = esphome_manager
        self._mgr_detach: Callable[[], None] | None = None
        self._probe_scheduler = MeshProbeScheduler(
            self._health_tracker,
            self._probe_device,
            on_offline=self._on_health_offline,
            on_online=self._on_health_online,
            is_control_busy=lambda: self._active_writes > 0,
            is_gateway_connected=lambda: bool(self.pool.has_connected_proxy or self.pool.has_adv_tx),
            is_tx_ready=lambda: self.channel != "passive",
            is_fresh_on_other_path=self._fresh_online_checker,
            observer=self._lifeguard,
            clock=self._clock,
        )
        self._register_health_devices()
        self._sync_mesh_to_adapter()
        self._unsub_mesh_learn = self.adapter.add_mesh_listener(self._learn_from_message)
        self._attach_adv_health_listener()
        self._attach_bus_prop_listener()

    def is_device_confirmed_online(self, did: str) -> bool:
        if did not in self._heard_dids or did in self._unreachable_dids or did in self._reset_dids:
            return False
        ts = self._heard_ts.get(did)
        if ts is not None and (self._clock() - ts) >= _CONFIRMED_ONLINE_TTL_S:
            return False
        return True
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return True only when a proxy/TX path is active and *did* was confirmed unreachable/reset."""
        if self._stopped or not self.can_reach(did):
            return False
        if not (self.pool.has_connected_proxy or self.channel != "passive"):
            return False
        return did in self._unreachable_dids or did in self._reset_dids
    def _mark_device_heard(self, did: str) -> bool:
        was_confirmed = self.is_device_confirmed_online(did)
        self._heard_dids.add(did)
        self._heard_ts[did] = self._clock()
        self._unacked_streak.pop(did, None)
        self._unreachable_dids.discard(did)
        self._reset_dids.discard(did)
        return not was_confirmed
    def _device_power_source(self, dev: MeshDeviceSpec) -> PowerSource:
        mp = getattr(dev, "mains_powered", None)
        if mp is True:
            return PowerSource.MAINS
        if mp is False:
            ps = classify_power_source(
                getattr(dev, "model", None),
                getattr(dev, "category", None),
                has_battery_service=True,
            )
            return PowerSource.EVENT_ONLY if ps is PowerSource.EVENT_ONLY else PowerSource.BATTERY
        return classify_power_source(getattr(dev, "model", None), getattr(dev, "category", None))
    def set_device_power_topology(self, did: str, *, mains_powered: bool | None) -> bool:
        """Update runtime/persisted AC mains vs battery power topology for *did* from its MIoT Spec."""
        dev = self.state.devices.get(did)
        if dev is None or dev.mains_powered == mains_powered:
            return False
        dev.mains_powered = mains_powered
        self.state._meta_gen += 1
        self.state._meta_dirty = True
        new_ps = self._device_power_source(dev)
        rec = self._health_tracker.get(did)
        if rec is not None and rec.power_source != new_ps:
            rec.power_source = new_ps
        if new_ps not in (PowerSource.BATTERY, PowerSource.SLEEPY, PowerSource.EVENT_ONLY):
            for (si, pi) in sorted(getattr(dev, "learned_rules", None) or {}):
                self._health_tracker.register_probe_candidate(did, si, pi, verified=True)
            for (si, pi) in sorted(getattr(dev, "formats", None) or {}):
                if pi == 1 and si >= 2:
                    self._health_tracker.register_probe_candidate(did, si, pi, verified=False)
        return True
    def _register_health_devices(self) -> None:
        mac_map: dict[str, str] = {}
        active_dids: set[str] = set()
        now = self._clock()
        for d in self.state.devices.values():
            if d.pri_address <= 0 or meshmod.is_group_address(d.pri_address):
                continue
            active_dids.add(d.did)
            if d.mac:
                with contextlib.suppress(ValueError):
                    mac_map[normalize_mac(d.mac)] = d.did
            if self._health_tracker.get(d.did) is None:
                ps = self._device_power_source(d)
                self._health_tracker.register(
                    d.did,
                    ps,
                    now=now,
                    initial_online=d.did not in self._unreachable_dids and d.did not in self._reset_dids,
                )
            if self._device_power_source(d) not in (PowerSource.BATTERY, PowerSource.SLEEPY, PowerSource.EVENT_ONLY):
                # Seed probe candidates from learned rules first, then formats.
                for (si, pi) in sorted(getattr(d, "learned_rules", None) or {}):
                    self._health_tracker.register_probe_candidate(d.did, si, pi, verified=True)
                for (si, pi) in sorted(getattr(d, "formats", None) or {}):
                    if pi == 1 and si >= 2:
                        self._health_tracker.register_probe_candidate(d.did, si, pi, verified=False)
                if d.category in ("light", "switch", "plug", "outlet", "relay", "curtain", "cover"):
                    self._health_tracker.register_probe_candidate(d.did, 2, 1, verified=False)
        for existing_did in [k for k in list(self._health_tracker._records) if k not in active_dids]:
            self._health_tracker.unregister(existing_did)
        self._mac_to_did = mac_map
    def _attach_adv_health_listener(self) -> None:
        if self._unsub_adv_health is not None:
            return
        add_adv = getattr(self.adapter, "add_adv_listener", None)
        if callable(add_adv):
            self._unsub_adv_health = add_adv(self._on_adv_seen)
    def _attach_bus_prop_listener(self) -> None:
        if self._unsub_bus_prop is not None:
            return
        sub_fn = getattr(self.bus, "subscribe", None)
        if callable(sub_fn):
            self._unsub_bus_prop = sub_fn(PROP, self._on_bus_prop)
    def _note_wake_window(self, did: str, *, now: float | None = None) -> None:
        ts = self._clock() if now is None else float(now)
        if len(self._last_wake_rx_ts) >= 2048 and did not in self._last_wake_rx_ts:
            self._last_wake_rx_ts.pop(next(iter(self._last_wake_rx_ts)), None)
        self._last_wake_rx_ts[did] = ts
        cbs = self._wake_callbacks.pop(did, None)
        if not cbs:
            return
        for cb in cbs:
            try:
                res = cb()
                if asyncio.iscoroutine(res):
                    spawn_bg_task(
                        self._cmd_verify_tasks,
                        res,
                        name=f"unihome_mesh_wake_{did}",
                        log=_LOG,
                        label="esphome_mesh wake_window",
                    )
            except Exception:
                _LOG.debug("wake-window callback failed for %s", did, exc_info=True)
    def in_wake_window(self, did: str, *, window_s: float = _LIT_WAKE_WINDOW_S) -> bool:
        """Return True when *did* transmitted a BLE/Mesh frame within Matter ICD ``ActiveModeThreshold``."""
        ts = self._last_wake_rx_ts.get(did)
        return ts is not None and (self._clock() - ts) <= max(0.05, float(window_s))
    def enqueue_wake_window_callback(
        self,
        did: str,
        cb: Callable[[], Any],
        *,
        window_s: float = _LIT_WAKE_WINDOW_S,
    ) -> bool:
        """Execute *cb* immediately if *did* is in its active RX wake window; else queue for next wake."""
        if self.in_wake_window(did, window_s=window_s):
            res = cb()
            if asyncio.iscoroutine(res):
                spawn_bg_task(
                    self._cmd_verify_tasks,
                    res,
                    name=f"unihome_mesh_wake_{did}",
                    log=_LOG,
                    label="esphome_mesh wake_window",
                )
            return True
        bucket = self._wake_callbacks.setdefault(did, [])
        if len(bucket) >= 8:
            bucket.pop(0)
        bucket.append(cb)
        return False
    def _on_bus_prop(self, pv: Any) -> None:
        if self._stopped or (type(pv) is not PropValue and not isinstance(pv, PropValue)):
            return
        if pv.code != 0 or pv.source is self.kind:
            return
        key = pv.key
        dev = self.state.devices.get(key.did)
        if dev is None:
            return
        if pv.origin != "ble_virtual" or (int(key.siid), int(key.piid)) in dev.formats:
            self._cache_prop_value(dev.did, key.siid, key.piid, pv.value)
        if pv.source in (TransportKind.BLE, TransportKind.XIAOMIHUB):
            self._note_wake_window(dev.did)
    def _on_adv_seen(self, adv: Any) -> None:
        if self._stopped or not self._mac_to_did:
            return
        raw_mac = getattr(adv, "mac", "")
        if not raw_mac:
            return
        try:
            norm_adv_mac = normalize_mac(raw_mac)
        except ValueError:
            return
        did = self._mac_to_did.get(norm_adv_mac)
        if not did:
            return
        now = self._clock()
        self._lifeguard.record_rx(now)
        self._note_wake_window(did, now=now)
        prev = self._last_adv_seen_ts.get(did)
        if prev is not None and (now - prev) < _ADV_SEEN_THROTTLE_S:
            return
        self._last_adv_seen_ts[did] = now
        self._record_passive_beacon(did, now=now)
    def _record_passive_beacon(self, did: str, *, now: float | None = None) -> None:
        woke = self._health_tracker.record_seen(did, source=TrafficSource.PASSIVE_BEACON, now=now)
        rec = self._health_tracker.get(did)
        if rec is not None and rec.state.value == "suspect":
            self._probe_scheduler.wake()
        if woke and self._mark_device_heard(did):
            self.bus.publish(AVAILABILITY, AvailEvent(did, True, self.kind, origin=self))
    def _on_health_offline(self, did: str) -> None:
        if not self._stopped:
            self.mark_device_unreachable(did, emit=True)
    def _on_health_online(self, did: str) -> None:
        if not self._stopped and self._mark_device_heard(did):
            self.bus.publish(AVAILABILITY, AvailEvent(did, True, self.kind, origin=self))
    def set_fresh_online_checker(self, checker: Callable[[str], bool] | None) -> None:
        """Install or clear a cross-path fresh-online predicate used before active probing."""
        self._fresh_online_checker = checker
        sched = getattr(self, "_probe_scheduler", None)
        if sched is not None:
            sched._is_fresh_on_other_path = checker
    def health_diagnostics(self) -> dict[str, Any]:
        """Return bounded diagnostics for the BLE Mesh health monitor and Lifeguard observer."""
        self._lifeguard.set_proxy_state(
            bool(self.pool.has_connected_proxy or self.pool.has_adv_tx),
            conflict=self._all_proxies_conflicted(),
        )
        return self._health_tracker.diagnostics(observer=self._lifeguard)
    async def _probe_device(
        self,
        did: str,
        timeout_s: float,
        *,
        attempt: int = 0,
        last_proxy: str = "",
        last_bearer: str = "",
        cmd: ProbeCommand | None = None,
    ) -> tuple[ProbeOutcome, str, str, float | None]:
        if self._stopped or not self.state.keys_ready or self.decoder is None or not self.state.seq_available:
            return ProbeOutcome.PROXY_DISCONNECTED, "", "", None
        dev = self.state.devices.get(did)
        if dev is None or dev.pri_address <= 0 or meshmod.is_group_address(dev.pri_address):
            return ProbeOutcome.UNVERIFIED_COMMAND, "", "", None
        if self._device_power_source(dev) in (PowerSource.BATTERY, PowerSource.SLEEPY, PowerSource.EVENT_ONLY):
            return ProbeOutcome.UNVERIFIED_COMMAND, "", "", None
        has_gatt = bool(getattr(self.pool, "has_active_gatt", False))
        has_adv_tx = bool(getattr(self.pool, "has_adv_tx", False))
        if not (self.pool.has_connected_proxy or has_adv_tx):
            self._lifeguard.set_proxy_state(False, conflict=False)
            return ProbeOutcome.PROXY_DISCONNECTED, "", "", None
        if self._all_proxies_conflicted() and not has_gatt:
            self._lifeguard.set_proxy_state(True, conflict=True)
            return ProbeOutcome.SCANNER_UNHEALTHY, "", "", None
        self._lifeguard.set_proxy_state(True, conflict=False)
        eff_cmd = cmd or self._health_tracker.select_probe_command(did)
        if eff_cmd is None:
            return ProbeOutcome.UNVERIFIED_COMMAND, "", "", None
        prefer_bearer = ""
        if attempt >= 1:
            if last_bearer == "gatt_proxy" and has_adv_tx:
                prefer_bearer = "adv_0x2a"
            elif last_bearer == "adv_0x2a" and has_gatt:
                prefer_bearer = "gatt"
        t0 = self._clock()
        dst, access = _encode_get_access(dev, eff_cmd.siid, eff_cmd.piid)
        probe_ttl = self._select_tx_ttl(dst, dev, retry_attempt=attempt)
        try:
            pdus = await self._prepare_and_build_pdus(dst, access, count=1, ttl=probe_ttl)
        except Exception as exc:
            _LOG.debug("esphome_mesh health probe build failed for %s: %s", did, exc)
            return ProbeOutcome.TX_FAILED, "", "", None
        if not pdus:
            return ProbeOutcome.TX_FAILED, "", "", None
        fut = self.correlator.register(dst, eff_cmd.siid, eff_cmd.piid)
        try:
            ok, bearer, detail = await self._dispatch_pool_pdus(
                pdus,
                target_did=dev.did,
                target_mac=dev.mac,
                prefer_bearer=prefer_bearer,
                retry_attempt=attempt,
            )
            if not ok:
                low = (detail or "").lower()
                if "busy" in low or "congest" in low or "queue" in low:
                    return ProbeOutcome.CONGESTED, "", bearer, None
                return ProbeOutcome.TX_FAILED, "", bearer, None
            try:
                await asyncio.wait_for(fut, timeout=max(0.05, float(timeout_s)))
                rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
                return ProbeOutcome.RESPONDED, last_proxy, bearer, rtt_ms
            except TimeoutError:
                rec = self._health_tracker.get(did)
                if rec is not None and rec.last_trusted_ts > t0:
                    rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
                    return ProbeOutcome.RESPONDED, rec.best_proxy, bearer, rtt_ms
                if not self._lifeguard.is_rx_healthy(
                    self._clock(),
                    stale_timeout_s=self._health_tracker.config.scanner_stale_timeout_s,
                    has_active_devices=self._health_tracker.has_active_devices(),
                ):
                    return ProbeOutcome.SCANNER_UNHEALTHY, "", bearer, None
                if not eff_cmd.verified:
                    return ProbeOutcome.UNVERIFIED_COMMAND, "", bearer, None
                return ProbeOutcome.NO_RESPONSE, "", bearer, None
        finally:
            if not fut.done():
                fut.cancel()
    def _cache_prop_value(self, did: str, siid: int, piid: int, value: Any) -> None:
        pkey = (did, int(siid), int(piid))
        if pkey in self._cached_props:
            self._cached_props.move_to_end(pkey)
        self._cached_props[pkey] = value
        self._cached_prop_ts[pkey] = time.monotonic()
        while len(self._cached_props) > _MAX_CACHED_PROPS:
            evicted_k, _ = self._cached_props.popitem(last=False)
            self._cached_prop_ts.pop(evicted_k, None)
    def _prune_write_locks(self) -> None:
        for did in [d for d, lk in self._write_locks.items() if d not in self.state.devices and not lk.locked()]:
            self._write_locks.pop(did, None)
    def remove_device(self, did: str) -> None:
        """Remove one Mesh device and prune its per-device locks and caches."""
        self.state.devices.pop(did, None)
        lk = self._write_locks.get(did)
        if lk is not None and not lk.locked():
            self._write_locks.pop(did, None)
        self._heard_dids.discard(did)
        self._heard_ts.pop(did, None)
        self._unacked_streak.pop(did, None)
        self._last_adv_seen_ts.pop(did, None)
        self._health_tracker.unregister(did)
        self._heard_prop_dids.discard(did)
        self._heard_prop_keys.pop(did, None)
        for hk in [k for k in self._heard_prop_key_ts if k[0] == did]:
            self._heard_prop_key_ts.pop(hk, None)
        self._last_wake_rx_ts.pop(did, None)
        self._wake_callbacks.pop(did, None)
        self._unreachable_dids.discard(did)
        self._reset_dids.discard(did)
        self._last_tx_meta.pop(did, None)
        for pk in [k for k in self._cached_props if k[0] == did]:
            self._cached_props.pop(pk, None)
            self._cached_prop_ts.pop(pk, None)
        for vk in [k for k in self._pending_cmd_verify if k[0] == did]:
            self._cancel_pending_verify(vk)
        self._sync_mesh_to_adapter()
    def mark_device_unreachable(self, did: str, *, emit: bool = False) -> None:
        if did and (emit or did not in self._heard_dids):
            self._heard_dids.discard(did)
            self._heard_ts.pop(did, None)
            self._heard_prop_dids.discard(did)
            self._heard_prop_keys.pop(did, None)
            for hk in [k for k in self._heard_prop_key_ts if k[0] == did]:
                self._heard_prop_key_ts.pop(hk, None)
            self._unreachable_dids.add(did)
            self._health_tracker.mark_offline_external(did)
            if emit:
                self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))
    def mark_device_reset(self, did: str) -> None:
        if did:
            self._reset_dids.add(did)
            self._heard_dids.discard(did)
            self._heard_ts.pop(did, None)
            self._unacked_streak.pop(did, None)
            self._heard_prop_dids.discard(did)
            self._heard_prop_keys.pop(did, None)
            for hk in [k for k in self._heard_prop_key_ts if k[0] == did]:
                self._heard_prop_key_ts.pop(hk, None)
            for pk in [k for k in self._cached_props if k[0] == did]:
                self._cached_props.pop(pk, None)
                self._cached_prop_ts.pop(pk, None)
            self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))
    def clear_device_reset(self, did: str) -> None:
        self._reset_dids.discard(did)
        self._unreachable_dids.discard(did)
        self._unacked_streak.pop(did, None)
    def _build_decoder(self) -> meshmod.MeshDecoder:
        dev_keys = {
            d.pri_address: d.dev_key
            for d in self.state.devices.values()
            if d.pri_address > 0 and d.dev_key and len(d.dev_key) == 16
        }
        return meshmod.MeshDecoder(
            self.state.net_key,
            self.state.app_key,
            iv_index=self.state.iv_index,
            device_keys=dev_keys,
            own_address=self.state.unicast_address,
            controller_addr=self.state.unicast_address,
            next_seq=self.state.next_seq,
            ack_indications=lambda: not self.pool.external_gatt_active(),
        )
    def _sync_mesh_to_adapter(self) -> None:
        self._register_health_devices()
        if self.decoder is None:
            return
        nodes = [
            MeshNode(
                did=d.did,
                address=d.pri_address,
                formats=dict(d.formats),
                ele_num=d.ele_num,
                category=d.category,
                mac=d.mac,
                model=getattr(d, "model", ""),
                prop_ranges=dict(getattr(d, "prop_ranges", None) or {}),
            )
            for d in self.state.devices.values()
            if d.pri_address > 0
        ]
        self.adapter.set_mesh(self.decoder, nodes)
    def set_adapter(self, adapter: BleAdapter) -> None:
        """Re-bind transport and proxy pool to *adapter* without leaking old listeners."""
        if self.adapter is adapter and self.pool.adapter is adapter:
            if self._unsub_mesh_learn is None:
                self._unsub_mesh_learn = self.adapter.add_mesh_listener(self._learn_from_message)
            self._attach_adv_health_listener()
            self._sync_mesh_to_adapter()
            return
        if self._unsub_mesh_learn is not None:
            with contextlib.suppress(Exception):
                self._unsub_mesh_learn()
            self._unsub_mesh_learn = None
        if self._unsub_adv_health is not None:
            with contextlib.suppress(Exception):
                self._unsub_adv_health()
            self._unsub_adv_health = None
        self.adapter = adapter
        self.pool.set_adapter(adapter)
        self._unsub_mesh_learn = self.adapter.add_mesh_listener(self._learn_from_message)
        self._attach_adv_health_listener()
        self._sync_mesh_to_adapter()
    def _record_last_tx(self, did: str, ts_mono: float, bearer: str) -> None:
        if did in self._last_tx_meta:
            self._last_tx_meta.move_to_end(did)
        self._last_tx_meta[did] = (ts_mono, bearer)
        while len(self._last_tx_meta) > 256:
            self._last_tx_meta.popitem(last=False)
    def pop_op_rtt_ms(self, did: str) -> float | None:
        store = getattr(self, "_last_op_rtt_ms", None)
        if not store:
            return None
        return store.pop(did, None)
    def _record_link_rtt(self, wire_ms: float, did: str = "") -> float:
        best = self.pool.best_proxy_rtt_ms()
        safe_wire = (
            0.0
            if isinstance(wire_ms, bool) or not isinstance(wire_ms, (int, float)) or not math.isfinite(float(wire_ms))
            else max(0.0, float(wire_ms))
        )
        sample = (
            float(best)
            if (not isinstance(best, bool) and isinstance(best, (int, float)) and math.isfinite(float(best)) and best > 0.0)
            else safe_wire
        )
        if did:
            store = getattr(self, "_last_op_rtt_ms", None)
            if store is None:
                store = {}
                self._last_op_rtt_ms = store
            if len(store) >= 512 and did not in store:
                store.pop(next(iter(store)), None)
            store[did] = min(safe_wire, sample)
        return self._record_rtt(sample, update_state=True)
    def _record_ack_rtt(self, did: str, ack_ms: float, *, bearer: str = "") -> None:
        if not math.isfinite(ack_ms):
            return
        val = max(1.0, min(10000.0, float(ack_ms)))
        self.avg_ack_ms = val if self.avg_ack_ms is None else (0.75 * self.avg_ack_ms + 0.25 * val)
        self.pool.record_device_ack(did, val, bearer=bearer)
    async def _dispatch_pool_pdus(
        self,
        pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        try:
            return await self.pool.send_mesh_pdus_detailed(
                pdus,
                target_did=target_did,
                target_mac=target_mac,
                prefer_bearer=prefer_bearer,
                retry_attempt=retry_attempt,
            )
        except TypeError:
            return await self.pool.send_mesh_pdus_detailed(pdus)
    def _learn_from_message(self, msg: meshmod.MeshMessage, _source_node: str) -> None:
        resolved = self.correlator.resolve(msg)
        hit = self.state.device_by_address(msg.src)
        if hit is None:
            return
        dev, elem_idx = hit

        def _ensure_sig_rule(siid: int, piid: int, fmt: str, index: int, notify: str) -> None:
            existing_rule = dev.learned_rules.get((siid, piid))
            if (
                existing_rule is None
                or existing_rule.fmt != fmt
                or existing_rule.index != index
                or existing_rule.notify != notify
                or dev.learned_proto != "sig"
            ):
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=siid, piid=piid, fmt=fmt, index=index, notify=notify),
                    learned_proto="sig",
                )

        bri_fmt = (
            "uint16"
            if meshmod.sig_lightness_uses_raw_u16(dev.formats, getattr(dev, "prop_ranges", None), (2, 2))
            else (dev.formats.get((2, 2)) or "uint8")
        )
        if msg.kind == "miot_status":
            siid = int(msg.data["siid"])
            piid = int(msg.data["piid"])
            rkey = (siid, piid)
            existing_rule = dev.learned_rules.get(rkey)
            if (
                existing_rule is None
                or existing_rule.notify != "C5"
                or existing_rule.index != 0
                or dev.learned_proto != "miot"
            ):
                raw = bytes(msg.data.get("raw") or b"")
                fmt = dev.formats.get(rkey, "")
                if not fmt:
                    m_type = msg.data.get("miot_type")
                    if m_type == meshmod.MIOT_TYPE_BOOL:
                        fmt = "bool"
                    elif m_type == meshmod.MIOT_TYPE_FLOAT:
                        fmt = "float"
                    elif m_type == meshmod.MIOT_TYPE_NUMBER and len(raw) == 4:
                        fmt = "int32" if (raw[3] & 0x80) and raw != b"\xff\xff\xff\xff" else "uint32"
                    elif dev.category in ("curtain", "cover"):
                        fmt = "uint8" if len(raw) == 1 else ("uint16" if len(raw) == 2 else ("uint32" if len(raw) == 4 else "uint8"))
                    else:
                        fmt = "bool" if len(raw) == 1 and piid == 1 else ("uint16" if len(raw) == 2 else ("uint32" if len(raw) == 4 else "uint8"))
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=siid, piid=piid, fmt=fmt, index=0, notify="C5"),
                    learned_proto="miot",
                )
        elif msg.kind == "onoff":
            _ensure_sig_rule(2 + elem_idx, 1, "bool", elem_idx, "8204")
        elif msg.kind == "lightness":
            _ensure_sig_rule(2, 2, bri_fmt, elem_idx, "824E")
        elif msg.kind == "ctl_temp":
            _ensure_sig_rule(2, 3, "uint16", elem_idx, "8266")
        elif msg.kind == "ctl":
            r_bri = dev.learned_rules.get((2, 2))
            if (
                r_bri is None
                or r_bri.notify != "824E"
                or (r_bri.fmt != bri_fmt and bri_fmt == "uint16")
                or (elem_idx > 0 and r_bri.index != elem_idx)
            ):
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=2, piid=2, fmt=bri_fmt, index=elem_idx, notify="824E"),
                    learned_proto="sig",
                )
            r_ct = dev.learned_rules.get((2, 3))
            eff_ct_idx = (
                r_ct.index
                if (elem_idx == 0 and r_ct is not None and r_ct.notify in ("8260", "8266") and r_ct.index > 0)
                else elem_idx
            )
            if r_ct is None or r_ct.notify != "8266" or r_ct.index != eff_ct_idx or dev.learned_proto != "sig":
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=2, piid=3, fmt="uint16", index=eff_ct_idx, notify="8266"),
                    learned_proto="sig",
                )
        elif msg.kind == "light_hsl":
            _ensure_sig_rule(2, 4, "uint32", elem_idx, "8278")
        self._record_verify_message(dev, elem_idx, msg, unsolicited=not bool(resolved))
        if msg.kind in ("miot_status", "miot_event", "onoff", "lightness", "ctl", "ctl_temp", "light_hsl"):
            self._heard_prop_dids.add(dev.did)
        now = self._clock()
        self._lifeguard.record_rx(now)
        learned_si: int | None = None
        learned_pi: int | None = None
        if msg.kind == "miot_status":
            learned_si = int(msg.data["siid"])
            learned_pi = int(msg.data["piid"])
        elif msg.kind == "onoff":
            learned_si, learned_pi = 2 + elem_idx, 1
        elif msg.kind == "lightness":
            learned_si, learned_pi = 2, 2
        elif msg.kind == "ctl_temp":
            learned_si, learned_pi = 2, 3
        self._note_wake_window(dev.did, now=now)
        woke = self._health_tracker.record_seen(
            dev.did,
            source=TrafficSource.PROBE_REPLY if resolved else TrafficSource.PASSIVE_PROP_EVENT,
            now=now,
            proxy=_source_node,
            siid=learned_si,
            piid=learned_pi,
        )
        if self._mark_device_heard(dev.did) or woke:
            self.bus.publish(AVAILABILITY, AvailEvent(dev.did, True, self.kind, origin=self))
    def _check_verify_prop(
        self, dev: MeshDeviceSpec, siid: int, piid: int, val: Any, *, unsolicited: bool = True
    ) -> None:
        if _LOG.isEnabledFor(logging.DEBUG):
            _LOG.debug("esphome_mesh prop %s %d:%d=%r unsolicited=%s", dev.did, siid, piid, val, unsolicited)
        if unsolicited:
            sk = (int(siid), int(piid))
            keys = self._heard_prop_keys.get(dev.did)
            if keys is None:
                if len(self._heard_prop_keys) < 8192:
                    self._heard_prop_keys[dev.did] = {sk}
                    keys = self._heard_prop_keys[dev.did]
            elif len(keys) < 256:
                keys.add(sk)
            if keys is not None and sk in keys:
                ts_key = (dev.did, sk[0], sk[1])
                if len(self._heard_prop_key_ts) < 65536 or ts_key in self._heard_prop_key_ts:
                    self._heard_prop_key_ts[ts_key] = time.monotonic()
        self._cache_prop_value(dev.did, siid, piid, val)
        pending = self._pending_cmd_verify.get((dev.did, siid, piid))
        if pending is None:
            return
        pending.received_any = True
        pending.last_reported = val
        if meshmod.mesh_values_match(
            val,
            pending.target,
            category=pending.category,
            piid=pending.piid,
        ):
            pending.matched = True
            pending.event.set()
            tx_meta = self._last_tx_meta.pop(dev.did, None)
            if tx_meta is not None:
                self._record_ack_rtt(dev.did, (time.monotonic() - tx_meta[0]) * 1000.0, bearer=tx_meta[1])
    def _record_verify_message(
        self, dev: MeshDeviceSpec, elem_idx: int, msg: meshmod.MeshMessage, *, unsolicited: bool = True
    ) -> None:
        d = msg.data
        kind = msg.kind
        if kind == "onoff":
            self._check_verify_prop(dev, 2 + elem_idx, 1, bool(d.get("on")), unsolicited=unsolicited)
        elif kind == "miot_status":
            siid = int(d["siid"])
            piid = int(d["piid"])
            fmt = dev.formats.get((siid, piid), "")
            val = meshmod.decode_miot_value(fmt, bytes(d.get("raw") or b""), miot_type=d.get("miot_type"))
            if val is not None:
                self._check_verify_prop(dev, siid, piid, val, unsolicited=unsolicited)
        elif kind in ("lightness", "ctl"):
            pct_scale = meshmod.is_pct_sig_lightness_model(getattr(dev, "model", ""))
            raw_l = int(d["lightness"])
            u16_seen = getattr(self, "_sig_u16_seen", None)
            if u16_seen is None:
                u16_seen = set()
                self._sig_u16_seen = u16_seen
            raw_u16_spec = meshmod.sig_lightness_uses_raw_u16(
                dev.formats, getattr(dev, "prop_ranges", None), (2, 2)
            )
            suppress_bri = False
            if not pct_scale and not raw_u16_spec:
                if raw_l > 100:
                    u16_seen.add(dev.did)
                elif "target_lightness" not in d and 1 <= raw_l <= 100 and dev.did in u16_seen:
                    prev_bri = getattr(self, "_cached_props", {}).get((dev.did, 2, 2))
                    if isinstance(prev_bri, (int, float)) and not isinstance(prev_bri, bool) and prev_bri > 1:
                        suppress_bri = True
            elif raw_l > 100:
                pct_scale = False
            if not suppress_bri:
                bri = meshmod.sig_lightness_to_miot(
                    raw_l, dev.formats, getattr(dev, "prop_ranges", None), (2, 2), pct_scale=pct_scale
                )
                self._check_verify_prop(dev, 2, 2, bri, unsolicited=unsolicited)
            if kind == "ctl":
                self._check_verify_prop(dev, 2, 3, d["temperature"], unsolicited=unsolicited)
        elif kind == "ctl_temp":
            self._check_verify_prop(dev, 2, 3, d["temperature"], unsolicited=unsolicited)
        elif kind == "light_hsl":
            bri = meshmod.sig_lightness_to_miot(
                d["lightness"], dev.formats, getattr(dev, "prop_ranges", None), (2, 2)
            )
            self._check_verify_prop(dev, 2, 2, bri, unsolicited=unsolicited)
            self._check_verify_prop(dev, 2, 4, d["rgb"], unsolicited=unsolicited)
    def _cancel_pending_verify(self, key: tuple[str, int, int]) -> None:
        prev = self._pending_cmd_verify.pop(key, None)
        if prev is not None and prev.task is not None:
            if not prev.task.done():
                prev.task.cancel()
            elif not prev.task.cancelled():
                prev.task.exception()

    async def _async_verify_command(self, pending: _PendingMeshVerify) -> None:
        key = (pending.did, pending.siid, pending.piid)
        rec_start = self._health_tracker.get(pending.did)
        start_gen = rec_start.generation if rec_start is not None else None

        def _still_active() -> bool:
            return not self._stopped and self._pending_cmd_verify.get(key) is pending

        retried_any = False

        def _confirm_if_matched() -> bool:
            if not pending.matched:
                return False
            self._cmd_verify_stats["confirmed"] += 1
            if retried_any:
                self._cmd_verify_stats["recovered"] += 1
            return True

        try:
            if not pending.already_waited:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pending.event.wait(), timeout=self._verify_wait_s)
            if _confirm_if_matched():
                return

            for attempt in range(1, self.command_retries + 1):
                if _confirm_if_matched() or not _still_active():
                    return
                lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
                async with lock:
                    if _confirm_if_matched() or not _still_active():
                        return
                    dev = self.state.devices.get(pending.did)
                    if dev is None or dev.pri_address <= 0 or meshmod.is_group_address(dev.pri_address):
                        return
                    dst, access, _notify = _encode_set_access(
                        dev, pending.siid, pending.piid, pending.target, self.state.next_tid()
                    )
                    retry_ttl = self._select_tx_ttl(dst, dev, retry_attempt=attempt)
                    pdus = await self._prepare_and_build_pdus(dst, access, count=2, ttl=retry_ttl)
                    if not pdus:
                        break
                    retry_bearer = ""
                    if attempt % 2 == 1:
                        prev_meta = self._last_tx_meta.get(dev.did)
                        prev_b = prev_meta[1] if prev_meta is not None else ""
                        if prev_b == "gatt_proxy" and self.pool.has_adv_tx:
                            retry_bearer = "adv_0x2a"
                        elif prev_b == "adv_0x2a" and self.pool.has_active_gatt:
                            retry_bearer = "gatt"
                    pending.received_any = False
                    ok, r_bearer, _detail = await self._dispatch_pool_pdus(
                        pdus,
                        target_did=dev.did,
                        target_mac=dev.mac,
                        prefer_bearer=retry_bearer,
                        retry_attempt=attempt,
                    )
                    if ok:
                        retried_any = True
                        self._cmd_verify_stats["retries"] += 1
                        self._record_last_tx(dev.did, time.monotonic(), r_bearer)
                if _confirm_if_matched() or not _still_active():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pending.event.wait(), timeout=self._verify_wait_s)
                if _confirm_if_matched():
                    return

            if _confirm_if_matched() or not _still_active():
                return

            lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
            async with lock:
                if _confirm_if_matched() or not _still_active():
                    return
                rec_cur = self._health_tracker.get(pending.did)
                if self._health_monitor_enabled and rec_cur is not None and rec_cur.probe_inflight:
                    return
                dev = self.state.devices.get(pending.did)
                if dev is None or dev.pri_address <= 0 or meshmod.is_group_address(dev.pri_address):
                    return
                dst, access = _encode_get_access(dev, pending.siid, pending.piid)
                get_pdus = await self._prepare_and_build_pdus(
                    dst, access, count=2, ttl=_DEFAULT_UNICAST_TTL
                )
                if get_pdus:
                    pending.received_any = False
                    q_ok, _q_bearer, _q_detail = await self._dispatch_pool_pdus(
                        get_pdus, target_did=dev.did, target_mac=dev.mac
                    )
                    if q_ok:
                        self._cmd_verify_stats["queries"] += 1

            if _confirm_if_matched() or not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._verify_get_wait_s)
            if not _confirm_if_matched() and pending.received_any and _still_active():
                self._cmd_verify_stats["mismatches"] += 1
                self.bus.publish(
                    PROP,
                    PropValue(
                        key=PropKey(pending.did, pending.siid, pending.piid),
                        value=pending.last_reported,
                        code=0,
                        source=self.kind,
                    ),
                )
            elif not _confirm_if_matched() and not pending.received_any and _still_active():
                self._cmd_verify_stats["unacked"] += 1
                if self._health_monitor_enabled:
                    if self._health_tracker.submit_suspect_evidence(
                        pending.did, reason="verify_unacked", generation=start_gen
                    ):
                        self._probe_scheduler.wake()
                else:
                    self.mark_device_unreachable(pending.did, emit=True)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            _LOG.debug(
                "esphome_mesh verify task failed for %s (%d,%d): %s",
                pending.did,
                pending.siid,
                pending.piid,
                exc,
            )
        finally:
            if self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)
            if pending.did not in self.state.devices:
                lk = self._write_locks.get(pending.did)
                if lk is not None and not lk.locked():
                    self._write_locks.pop(pending.did, None)
    def verify_stats(self) -> dict[str, Any]:
        """Return command ACK verification counters, EWMA ACK latency, and configuration."""
        return {
            "command_verify": self.command_verify,
            "command_retries": self.command_retries,
            "avg_ack_ms": round(self.avg_ack_ms, 1) if self.avg_ack_ms is not None else None,
            "command_verify_stats": dict(self._cmd_verify_stats),
            "heard_devices": len(self._heard_prop_dids),
            "keys_ready": self.state.keys_ready,
            "seq_available": self.state.seq_available,
            "seq_unavailable_reason": self.state.seq_unavailable_reason,
            "mesh_device_count": sum(1 for d in self.state.devices.values() if d.pri_address > 0),
            "channel": self.channel,
            "health": self.health_diagnostics(),
        }
    def _on_gatt_connected(self, _sess: ActiveGattSession) -> None:
        mark_connected(self)
        self._lifeguard.set_proxy_state(True, conflict=self._all_proxies_conflicted())
        self._probe_scheduler.wake()
        for d in self.state.devices.values():
            if d.pri_address > 0 and d.did not in self._reset_dids and d.did not in self._unreachable_dids:
                self.bus.publish(AVAILABILITY, AvailEvent(d.did, True, self.kind, origin=self))
    def _on_gatt_disconnected(self) -> None:
        if not self.pool.has_connected_proxy and not self.pool.has_adv_tx:
            self._lifeguard.set_proxy_state(False, conflict=False)
            for d in self.state.devices.values():
                if d.pri_address > 0:
                    self.bus.publish(AVAILABILITY, AvailEvent(d.did, False, self.kind, origin=self))
    @property
    def supports_push(self) -> bool:
        return True
    def _all_proxies_conflicted(self) -> bool:
        return bool(
            self.pool.has_connected_proxy
            and not getattr(self.pool, "has_unconflicted_proxy", True)
        )
    def has_push(self, did: str) -> bool:
        if self._all_proxies_conflicted():
            return False
        return bool(
            self.health.connected
            and self.can_reach(did)
            and (self.pool.has_connected_proxy or did in self._heard_prop_dids)
        )
    def has_verified_push(self, did: str) -> bool:
        """Return True only after receiving a live Mesh state/event message for *did*."""
        return bool(self.has_push(did) and did in self._heard_prop_dids)
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        """Return True when live push is active and *(siid, piid)* was heard for *did*."""
        si = int(siid)
        pi = int(piid)
        if not (self.has_verified_push(did) and (si, pi) in self._heard_prop_keys.get(did, ())):
            return False
        if max_age_s is not None:
            ts = self._heard_prop_key_ts.get((did, si, pi))
            if ts is None or (time.monotonic() - ts) > float(max_age_s):
                return False
        return True
    def is_push_only_read(self, did: str) -> bool:
        """Return True when active Mesh reads for *did* cannot run on the current proxy pool."""
        dev = self.state.devices.get(did)
        if dev is None or _is_sleepy_mesh_device(dev):
            return True
        has_gatt = bool(getattr(self.pool, "has_gatt_proxy", False))
        has_adv_tx = bool(getattr(self.pool, "has_adv_tx", False))
        if not (has_gatt or has_adv_tx):
            return True
        if self._all_proxies_conflicted() and not has_gatt:
            return True
        return False
    @property
    def channel(self) -> str:
        """Current active Mesh bearer: ``'gatt_proxy'``, ``'adv_0x2a'``, or ``'passive'``."""
        if self.pool.active_session is not None:
            return "gatt_proxy"
        if self.pool.has_adv_tx:
            return "adv_0x2a"
        return "passive"
    async def start(self) -> None:
        self._stopped = False
        if self.state.path is not None and not getattr(self.state, "_loaded", False):
            await asyncio.to_thread(self.state.load)
        if self.state.proxy_health_seeds:
            self.pool.import_health_seeds(self.state.proxy_health_seeds)
        if self._key_provider is not None:
            self.sync_keys(persist=False)
        if self.state.seq_corrupted:
            mark_error(self, self.state.seq_unavailable_reason)
        else:
            if self.state.keys_ready:
                self.state.ensure_rpl_isolation(persist=False)
                self.state.apply_startup_stride(persist=False)
                self._refresh_decoder()
            if self.state.keys_ready:
                try:
                    await self.state.ensure_seq_reserved(1, fsync=True)
                except (MeshSeqUnavailableError, OSError) as exc:
                    mark_error(self, str(exc))
            if self.state._dirty:
                try:
                    await self.state.flush(fsync=True)
                except OSError as exc:
                    mark_error(self, f"mesh SEQ persist failed: {exc}")
        if self._esphome_manager is not None and self._mgr_detach is None:
            self._mgr_detach = self.pool.attach_esphome_manager(self._esphome_manager)
        if self._unsub_mesh_learn is None:
            self._unsub_mesh_learn = self.adapter.add_mesh_listener(self._learn_from_message)
        self._attach_adv_health_listener()
        self._attach_bus_prop_listener()
        self._register_health_devices()
        await self.pool.start()
        mark_connected(self)
        infos = await self.list_devices()
        self.bus.publish(DEVICES, DevicesEvent(self.kind, infos, origin=self))
        for info in infos:
            self.bus.publish(AVAILABILITY, AvailEvent(info.did, bool(info.online), self.kind, origin=self))
        if self._health_monitor_enabled:
            self._probe_scheduler.start()
    async def stop(self) -> None:
        self._stopped = True
        for pending in list(self._pending_cmd_verify.values()):
            if pending.task is not None and not pending.task.done():
                pending.task.cancel()
        self._pending_cmd_verify.clear()
        verify_tasks = list(self._cmd_verify_tasks)
        self._cmd_verify_tasks.clear()
        if self._unsub_mesh_learn is not None:
            with contextlib.suppress(Exception):
                self._unsub_mesh_learn()
            self._unsub_mesh_learn = None
        if self._unsub_adv_health is not None:
            with contextlib.suppress(Exception):
                self._unsub_adv_health()
            self._unsub_adv_health = None
        if self._unsub_bus_prop is not None:
            with contextlib.suppress(Exception):
                self._unsub_bus_prop()
            self._unsub_bus_prop = None
        if self._mgr_detach is not None:
            with contextlib.suppress(Exception):
                self._mgr_detach()
            self._mgr_detach = None

        async def _teardown() -> None:
            try:
                with contextlib.suppress(Exception):
                    await self._probe_scheduler.stop()
            finally:
                try:
                    if verify_tasks:
                        await asyncio.gather(*verify_tasks, return_exceptions=True)
                finally:
                    try:
                        with contextlib.suppress(Exception):
                            await self.pool.stop()
                    finally:
                        seeds = self.pool.export_health_seeds()
                        if seeds and not proxy_seeds_within_epsilon(seeds, self.state.proxy_health_seeds):
                            self.state.update_proxy_health_seeds(seeds, schedule=False)
                        with contextlib.suppress(Exception):
                            await self.state.flush(fsync=True)
                        self.health.connected = False
                        self.health.state = "idle"
                        self._write_locks.clear()
                        self._heard_dids.clear()
                        self._heard_ts.clear()
                        self._unacked_streak.clear()
                        self._last_adv_seen_ts.clear()
                        self._last_wake_rx_ts.clear()
                        self._wake_callbacks.clear()
                        self._health_tracker.clear()
                        self._heard_prop_dids.clear()
                        self._heard_prop_keys.clear()
                        self._heard_prop_key_ts.clear()
                        for d in self.state.devices.values():
                            if d.pri_address > 0:
                                self.bus.publish(AVAILABILITY, AvailEvent(d.did, False, self.kind, origin=self))

        await finish_cleanup(_teardown())
    def _device_infos(self) -> list[DeviceInfo]:
        online = self.pool.has_connected_proxy or self.channel != "passive"
        return [
            DeviceInfo(
                did=d.did,
                model=d.model,
                name=d.did,
                mac=d.mac or None,
                protocol="mesh",
                online=False if (d.did in self._reset_dids or d.did in self._unreachable_dids) else online,
            )
            for d in self.state.devices.values()
            if d.pri_address > 0
        ]
    async def list_devices(self) -> list[DeviceInfo]:
        return self._device_infos()
    def can_reach(self, did: str) -> bool:
        dev = self.state.devices.get(did)
        return (
            dev is not None
            and dev.pri_address > 0
            and self.state.keys_ready
            and self.state.seq_available
            and did not in self._reset_dids
        )
    def _select_tx_ttl(
        self,
        dst: int,
        dev: MeshDeviceSpec | None = None,
        *,
        retry_attempt: int = 0,
    ) -> int:
        """Select proximity-adaptive SIG Mesh TTL (``TTL=0`` zero-relay direct TX when near-field)."""
        if meshmod.is_group_address(dst):
            return _DEFAULT_GROUP_TTL
        if retry_attempt >= 2:
            return 7
        if retry_attempt == 1 or dev is None:
            return _DEFAULT_UNICAST_TTL
        has_gatt = bool(getattr(self.pool, "has_active_gatt", False))
        aff_map = getattr(self.pool, "_device_affinity", None)
        aff = aff_map.get(dev.did) if isinstance(aff_map, Mapping) else None
        prefers_adv = bool(aff is not None and getattr(aff, "preferred_bearer", "") == "adv_0x2a")
        if has_gatt and not prefers_adv:
            sess = getattr(self.pool, "active_session", None)
            dev_mac = (dev.mac or "").strip().upper()
            if sess is not None and dev_mac and str(getattr(sess, "ble_mac", "") or "").strip().upper() == dev_mac:
                return 0
            return _DEFAULT_UNICAST_TTL
        best_rssi_fn = getattr(self.pool, "best_adv_tx_rssi", None)
        best_rssi = best_rssi_fn(dev.did, dev.mac) if callable(best_rssi_fn) else None
        if best_rssi is not None:
            if best_rssi >= _NEAR_FIELD_ZERO_RELAY_RSSI_DBM:
                return 0
            if best_rssi >= _ONE_HOP_RELAY_RSSI_DBM:
                return 2
        return _DEFAULT_UNICAST_TTL
    async def _prepare_and_build_pdus(
        self,
        dst: int,
        access: bytes,
        *,
        count: int = 2,
        ttl: int | None = None,
    ) -> list[bytes]:
        async with self._seq_alloc_lock:
            await self._async_prepare_seq(count)
            return self._build_pdus(dst, access, ttl=ttl)
    async def _async_prepare_seq(self, count: int = 1) -> None:
        if self.state.has_reserved_seq(count):
            return
        try:
            await self.state.ensure_seq_reserved(count, fsync=True)
        except (MeshSeqUnavailableError, OSError) as exc:
            reason = self.state.seq_unavailable_reason or str(exc)
            mark_error(self, reason)
            raise TransportError(reason) from exc
    def _build_pdus(self, dst: int, access: bytes, *, ttl: int | None = None) -> list[bytes]:
        if self.decoder is None:
            return []
        dec_iv = int(getattr(self.decoder, "iv_index", 0) or 0)
        if dec_iv > self.state.iv_index:
            self.state.update_iv_index(dec_iv, persist=True)
        est_len = len(access) + 4
        seg_cnt = 1 if est_len <= 15 else (est_len + 11) // 12
        try:
            seq = self.state.next_seq(seg_cnt)
        except MeshSeqUnavailableError as exc:
            reason = self.state.seq_unavailable_reason or str(exc)
            mark_error(self, reason)
            raise TransportError(reason) from exc
        eff_ttl = (_DEFAULT_GROUP_TTL if meshmod.is_group_address(dst) else 7) if ttl is None else int(ttl)
        pdus, _used = self.decoder.build_access_pdus(
            dst,
            access,
            seq=seq,
            iv_index=self.state.tx_iv_index,
            ttl=eff_ttl,
        )
        return pdus
    def _refresh_decoder(self) -> None:
        self.decoder = self._build_decoder()
        self.pool.decoder = self.decoder
        self._sync_mesh_to_adapter()
    def _require_ready(self) -> None:
        if not self.state.keys_ready or self.decoder is None:
            raise TransportError("mesh keys not configured")
        if not self.state.seq_available:
            reason = self.state.seq_unavailable_reason or "mesh SEQ allocation paused"
            mark_error(self, reason)
            raise TransportError(reason)
    def _require_device(self, did: str) -> MeshDeviceSpec:
        dev = self.state.devices.get(did)
        if dev is None or dev.pri_address <= 0:
            raise NotSupported(f"unknown mesh device: {did}")
        return dev
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        self._require_ready()
        key_list = list(keys)
        if not key_list:
            return []
        results: list[PropValue | None] = [None] * len(key_list)
        active_items: list[tuple[int, PropKey, MeshDeviceSpec]] = []
        for idx, k in enumerate(key_list):
            dev = self._require_device(k.did)
            if meshmod.is_group_address(dev.pri_address):
                raise NotSupported(f"mesh group address does not support get_props: {k.did}")
            if _is_sleepy_mesh_device(dev):
                pkey = (k.did, int(k.siid), int(k.piid))
                cached = self._cached_props.get(pkey, _MISSING)
                ts = self._cached_prop_ts.get(pkey)
                if (
                    cached is not _MISSING
                    and not self._all_proxies_conflicted()
                    and ts is not None
                    and (time.monotonic() - ts) <= _SLEEPY_CACHE_TTL_S
                ):
                    results[idx] = PropValue(key=k, value=cached, code=0, source=self.kind)
                    continue
                if _LOG.isEnabledFor(logging.DEBUG) and cached is not _MISSING:
                    _LOG.debug(
                        "esphome_mesh sleepy cache bypass %s %d:%d (conflicted=%s age=%s)",
                        k.did,
                        k.siid,
                        k.piid,
                        self._all_proxies_conflicted(),
                        f"{time.monotonic() - ts:.1f}s" if ts is not None else "none",
                    )
                raise NotSupported(f"passive/battery mesh device does not support active get_props: {k.did}")
            active_items.append((idx, k, dev))

        if not active_items:
            return [r for r in results if r is not None]

        if self._all_proxies_conflicted() and not getattr(self.pool, "has_gatt_proxy", False):
            if _LOG.isEnabledFor(logging.DEBUG):
                _LOG.debug(
                    "esphome_mesh get_props failover: all connected proxies report subscription_conflict (%s)",
                    [k.did for _, k, _ in active_items[:6]],
                )
            raise TransportError("all ESPHome BLE proxies report advertisement subscription conflict")

        self._active_writes += 1
        try:
            return await self._get_props_inner(results, active_items)
        finally:
            self._active_writes -= 1
    async def _get_props_inner(
        self,
        results: list[PropValue | None],
        active_items: list[tuple[int, PropKey, MeshDeviceSpec]],
    ) -> list[PropValue]:
        async with self._seq_alloc_lock:
            await self._async_prepare_seq(max(1, len(active_items) * 2))

        async def _fetch_one(
            k: PropKey, dev: MeshDeviceSpec, *, mark_unreachable: bool = True
        ) -> PropValue:
            dst, access = _encode_get_access(dev, k.siid, k.piid)
            tx_ttl = self._select_tx_ttl(dst, dev, retry_attempt=0)
            pdus = await self._prepare_and_build_pdus(dst, access, count=2, ttl=tx_ttl)
            fut = self.correlator.register(dst, k.siid, k.piid)
            t0 = time.monotonic()
            try:
                ok, bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
                if not ok:
                    fut.cancel()
                    mark_error(self, detail)
                    raise TransportError(detail)
                try:
                    if tx_ttl == 0 and self.ack_timeout_s > (_DIRECT_TTL0_FAST_TIMEOUT_S + 0.15):
                        try:
                            reply = await asyncio.wait_for(
                                asyncio.shield(fut), timeout=_DIRECT_TTL0_FAST_TIMEOUT_S
                            )
                        except TimeoutError:
                            fb_pdus = await self._prepare_and_build_pdus(
                                dst, access, count=2, ttl=_DEFAULT_UNICAST_TTL
                            )
                            fb_ok, fb_bearer, _fb_detail = await self._dispatch_pool_pdus(
                                fb_pdus, target_did=dev.did, target_mac=dev.mac, retry_attempt=1
                            )
                            if fb_ok:
                                bearer = fb_bearer
                            rem_s = max(0.15, self.ack_timeout_s - (time.monotonic() - t0))
                            reply = await asyncio.wait_for(fut, timeout=rem_s)
                    else:
                        reply = await asyncio.wait_for(fut, timeout=self.ack_timeout_s)
                except TimeoutError as exc:
                    if mark_unreachable:
                        if self._health_monitor_enabled:
                            if self._health_tracker.submit_suspect_evidence(k.did, reason="get_timeout"):
                                self._probe_scheduler.wake()
                        else:
                            self.mark_device_unreachable(k.did, emit=True)
                    raise DeviceOffline(f"mesh get timeout for {k.did} {k.siid}:{k.piid}", code=-704083036) from exc
            finally:
                if not fut.done():
                    fut.cancel()
            self._mark_device_heard(dev.did)
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_link_rtt(rtt_ms, dev.did)
            self._record_ack_rtt(dev.did, rtt_ms, bearer=bearer)
            val = self._extract_reply_value(dev, k.siid, k.piid, reply)
            self._cache_prop_value(dev.did, k.siid, k.piid, val)
            return PropValue(key=k, value=val, code=0, source=self.kind)

        if len(active_items) == 1:
            idx, k, dev = active_items[0]
            results[idx] = await _fetch_one(k, dev)
        else:
            sem = asyncio.Semaphore(_GET_CONCURRENCY)

            async def _bounded_fetch(k: PropKey, dev: MeshDeviceSpec) -> PropValue | BaseException:
                async with sem:
                    try:
                        return await _fetch_one(k, dev, mark_unreachable=False)
                    except (DeviceOffline, NotSupported, TransportError) as exc:
                        return exc

            tasks = [asyncio.create_task(_bounded_fetch(k, dev)) for _idx, k, dev in active_items]
            try:
                fetched = await asyncio.gather(*tasks)
            except BaseException:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            ok_count = sum(1 for item in fetched if isinstance(item, PropValue) and item.code == 0)
            first_err: BaseException | None = None
            offline_dids: set[str] = set()
            for (idx, k, _dev), item in zip(active_items, fetched, strict=True):
                if isinstance(item, PropValue):
                    results[idx] = item
                else:
                    if first_err is None:
                        first_err = item
                    if isinstance(item, DeviceOffline):
                        offline_dids.add(k.did)
                    results[idx] = PropValue(key=k, value=None, code=-4001, source=self.kind)
            if ok_count == 0 and first_err is not None:
                for odid in offline_dids:
                    self.mark_device_unreachable(odid, emit=True)
                raise first_err
        return [r for r in results if r is not None]
    @staticmethod
    def _extract_reply_value(dev: MeshDeviceSpec, siid: int, piid: int, msg: meshmod.MeshMessage) -> Any:
        if msg.kind == "onoff":
            return bool(msg.data.get("on"))
        if msg.kind == "miot_status":
            fmt = dev.formats.get((siid, piid), "")
            return meshmod.decode_miot_value(fmt, bytes(msg.data.get("raw") or b""), miot_type=msg.data.get("miot_type"))
        pct_scale = meshmod.is_pct_sig_lightness_model(getattr(dev, "model", ""))
        if msg.kind == "lightness":
            return meshmod.sig_lightness_to_miot(
                msg.data["lightness"], dev.formats, getattr(dev, "prop_ranges", None), (2, 2), pct_scale=pct_scale
            )
        if msg.kind == "ctl_temp":
            return int(msg.data["temperature"])
        if msg.kind == "ctl":
            return (
                int(msg.data["temperature"])
                if piid == 3
                else meshmod.sig_lightness_to_miot(
                    msg.data["lightness"], dev.formats, getattr(dev, "prop_ranges", None), (2, 2), pct_scale=pct_scale
                )
            )
        if msg.kind == "light_hsl":
            return (
                meshmod.sig_lightness_to_miot(
                    msg.data["lightness"], dev.formats, getattr(dev, "prop_ranges", None), (2, 2)
                )
                if piid == 2
                else msg.data.get("rgb")
            )
        return msg.data

    def build_group_command_pdus(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_u32: int | None = None,
        color_piid: int | None = None,
        sig_hsl: bool = False,
        pct_scale: bool = False,
    ) -> list[bytes]:
        """Build unacknowledged AppKey-encrypted Mesh Network PDUs for a group address (``0xC000..0xFEFF``)."""
        if self.decoder is None or not self.state.keys_ready or not meshmod.is_group_address(group_addr):
            return []
        pdus: list[bytes] = []
        used_explicit = False
        if onoff is not None:
            used_explicit = True
            access = meshmod.OP_ONOFF_SET_UNACK + bytes([1 if bool(onoff) else 0, self.state.next_tid()])
            pdus.extend(self._build_pdus(group_addr, access))
        if brightness_pct is not None and color_temp_k is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), pct_scale=pct_scale)
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = meshmod.OP_CTL_SET_UNACK + _ST_HHhB_LE.pack(lightness_u16, kelvin, 0, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        elif brightness_pct is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), pct_scale=pct_scale)
            access = meshmod.OP_LIGHTNESS_SET_UNACK + _ST_HB_LE.pack(lightness_u16, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        elif color_temp_k is not None:
            used_explicit = True
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = meshmod.OP_CTL_TEMP_SET_UNACK + _ST_HhB_LE.pack(kelvin, 0, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        if rgb_u32 is not None and not isinstance(rgb_u32, bool):
            used_explicit = True
            try:
                rgb_val = int(rgb_u32)
            except (TypeError, ValueError, OverflowError):
                rgb_val = -1
            if 0 <= rgb_val <= 0xFFFFFF:
                c_piid = int(color_piid or 4)
                val_bytes, miot_type = meshmod.encode_miot_typed_value("uint32", rgb_val)
                access = meshmod.encode_miot_set(
                    int(siid), c_piid, val_bytes, ack=False, tid=self.state.next_tid(), miot_type=miot_type
                )
                pdus.extend(self._build_pdus(group_addr, access))
                if sig_hsl:
                    hue16, sat16, light16 = meshmod.rgb24_to_hsl16(rgb_val)
                    hsl_access = meshmod.encode_hsl_set(
                        light16, hue16, sat16, self.state.next_tid(), ack=False
                    )
                    pdus.extend(self._build_pdus(group_addr, hsl_access))
        miot_items: list[tuple[int, int, Any]] = []
        if props is not None:
            used_explicit = True
            miot_items.extend(props)
        elif not used_explicit:
            miot_items.append((siid, piid, value))
        for p_siid, p_piid, p_val in miot_items:
            fmt = "bool" if isinstance(p_val, bool) else ("uint8" if isinstance(p_val, int) else "string")
            val_bytes, miot_type = meshmod.encode_miot_typed_value(fmt, p_val)
            access = meshmod.encode_miot_set(
                int(p_siid), int(p_piid), val_bytes, ack=False, tid=self.state.next_tid(), miot_type=miot_type
            )
            pdus.extend(self._build_pdus(group_addr, access))
        return pdus
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        self._require_ready()
        values_list = list(values)
        if not values_list:
            return []

        self._active_writes += 1
        try:
            return await self._set_props_inner(values_list)
        finally:
            self._active_writes -= 1
    def _model_for_mac(self, ble_mac: str) -> str:
        compact = str(ble_mac or "").strip().upper().replace(":", "")
        if not compact:
            return ""
        for mdev in self.state.devices.values():
            dmac = str(getattr(mdev, "mac", "") or "").strip().upper().replace(":", "")
            if dmac == compact:
                return str(getattr(mdev, "model", "") or "")
        return ""

    async def _set_props_inner(self, values_list: list[PropValue]) -> list[PropValue]:
        # Order power-on (piid==1, True) before brightness/CT writes per device while preserving caller return order.
        indexed_vals = list(enumerate(values_list))
        tx_vals = sorted(
            indexed_vals,
            key=lambda pair: (0 if (pair[1].key.piid == 1 and pair[1].value is True) else 1, pair[0]),
        )
        prepared_tx: list[dict[str, Any]] = []
        async with self._seq_alloc_lock:
            await self._async_prepare_seq(max(1, len(values_list) * 4))
            for orig_idx, pv in tx_vals:
                dev = self._require_device(pv.key.did)
                if dev.did in self._reset_dids:
                    raise DeviceOffline(f"mesh device reset: {dev.did}", code=-704083036)
                is_grp = meshmod.is_group_address(dev.pri_address)
                dst, access, _notify = _encode_set_access(
                    dev, pv.key.siid, pv.key.piid, pv.value, self.state.next_tid()
                )
                await self._async_prepare_seq(4)
                tx_ttl = self._select_tx_ttl(dst, dev, retry_attempt=0)
                pdus = self._build_pdus(dst, access, ttl=tx_ttl)
                prepared_tx.append(
                    {
                        "orig_idx": orig_idx,
                        "pv": pv,
                        "dev": dev,
                        "is_grp": is_grp,
                        "dst": dst,
                        "pdus": pdus,
                        "fut": None,
                        "vkey": (dev.did, pv.key.siid, pv.key.piid),
                        "pending": None,
                        "handoff": False,
                        "t0": 0.0,
                        "reply_ts": 0.0,
                        "bearer": "",
                    }
                )
        prepared = sorted(prepared_tx, key=lambda it: int(it["orig_idx"]))

        unicast_items = [item for item in prepared_tx if not item["is_grp"]]
        for item in unicast_items:
            pv = item["pv"]
            dev = item["dev"]
            fut = self.correlator.register(item["dst"], pv.key.siid, pv.key.piid)

            def _on_fut_done(_f: asyncio.Future[meshmod.MeshMessage], _it: dict[str, Any] = item) -> None:
                _it["reply_ts"] = time.monotonic()

            fut.add_done_callback(_on_fut_done)
            item["fut"] = fut
            vkey = item["vkey"]
            self._cancel_pending_verify(vkey)
            if self.command_verify:
                pending = _PendingMeshVerify(
                    did=dev.did,
                    siid=pv.key.siid,
                    piid=pv.key.piid,
                    target=pv.value,
                    category=dev.category,
                    already_waited=True,
                )
                self._pending_cmd_verify[vkey] = pending
                item["pending"] = pending

        try:
            for item in prepared_tx:
                dev = item["dev"]
                t0 = time.monotonic()
                item["t0"] = t0
                ok, bearer, detail = await self._dispatch_pool_pdus(
                    item["pdus"], target_did=dev.did, target_mac=dev.mac
                )
                if not ok:
                    if item["fut"] is not None and not item["fut"].done():
                        item["fut"].cancel()
                    mark_error(self, detail)
                    raise TransportError(detail)
                item["bearer"] = bearer
                if not item["is_grp"]:
                    self._record_last_tx(dev.did, t0, bearer)

            if unicast_items:
                batch_timeout = (
                    self.ack_timeout_s
                    if len(unicast_items) <= 1
                    else min(self.ack_timeout_s, _BATCH_ACK_TIMEOUT_CAP_S)
                )
                pending_futs = [item["fut"] for item in unicast_items if not item["fut"].done()]
                if pending_futs:
                    await asyncio.wait(pending_futs, timeout=batch_timeout)

            out: list[PropValue] = []
            unacked_dids_this_call: set[str] = set()
            for item in prepared:
                pv = item["pv"]
                dev = item["dev"]
                t0 = item["t0"]
                if item["is_grp"]:
                    self._record_link_rtt((time.monotonic() - t0) * 1000.0, dev.did)
                    out.append(PropValue(key=pv.key, value=pv.value, code=0, source=self.kind))
                    continue

                fut = item["fut"]
                pending = item["pending"]
                bearer = item["bearer"]
                code = 1
                if fut.done() and not fut.cancelled():
                    reply = fut.result()
                    code = 0
                    done_ts = item["reply_ts"] or time.monotonic()
                    self._mark_device_heard(dev.did)
                    self._record_ack_rtt(dev.did, (done_ts - t0) * 1000.0, bearer=bearer)
                    rep_val = self._extract_reply_value(dev, pv.key.siid, pv.key.piid, reply)
                    self._cache_prop_value(dev.did, pv.key.siid, pv.key.piid, rep_val)
                    if pending is not None and not pending.matched:
                        pending.received_any = True
                        pending.last_reported = rep_val
                        if meshmod.mesh_values_match(
                            rep_val, pv.value, category=dev.category, piid=pv.key.piid
                        ):
                            pending.matched = True
                else:
                    if dev.did not in unacked_dids_this_call:
                        unacked_dids_this_call.add(dev.did)
                        self._unacked_streak[dev.did] = self._unacked_streak.get(dev.did, 0) + 1
                    streak = self._unacked_streak.get(dev.did, 0)
                    if self._device_power_source(dev) not in (
                        PowerSource.BATTERY,
                        PowerSource.SLEEPY,
                        PowerSource.EVENT_ONLY,
                    ):
                        if self._health_tracker.submit_suspect_evidence(dev.did, reason="set_timeout"):
                            self._probe_scheduler.wake()
                    if dev.did in self._unreachable_dids or (not self._health_monitor_enabled and streak >= 2):
                        if not self._health_monitor_enabled:
                            self.mark_device_unreachable(dev.did, emit=True)
                        raise DeviceOffline(
                            f"mesh set timeout for {dev.did} {pv.key.siid}:{pv.key.piid}",
                            code=-704083036,
                        )
                    code = 1  # Accepted asynchronously over Mesh bearer

                if pending is not None:
                    if pending.matched:
                        self._cmd_verify_stats["confirmed"] += 1
                        self._last_tx_meta.pop(dev.did, None)
                    else:
                        pending.already_waited = True
                        vtask = spawn_bg_task(
                            self._cmd_verify_tasks,
                            self._async_verify_command(pending),
                            name=f"unihome_mesh_verify_{dev.did}_{pv.key.siid}_{pv.key.piid}",
                            log=_LOG,
                            label="esphome_mesh verify",
                        )
                        pending.task = vtask
                        item["handoff"] = True

                if code == 0:
                    rtt_ms = ((item["reply_ts"] or time.monotonic()) - t0) * 1000.0
                    self._record_link_rtt(rtt_ms, dev.did)
                out.append(PropValue(key=pv.key, value=pv.value, code=code, source=self.kind))
            return out
        finally:
            for item in unicast_items:
                if not item["handoff"]:
                    fut = item["fut"]
                    if fut is not None:
                        if not fut.done():
                            fut.cancel()
                        elif not fut.cancelled():
                            fut.exception()
                    pending = item["pending"]
                    vkey = item["vkey"]
                    if pending is not None and self._pending_cmd_verify.get(vkey) is pending:
                        self._pending_cmd_verify.pop(vkey, None)
    async def call_action(self, call: ActionCall) -> dict:
        self._require_ready()
        dev = self._require_device(call.did)
        parts: list[bytes] = []
        for param in call.params:
            if isinstance(param, (bytes, bytearray)):
                parts.append(bytes(param))
            elif isinstance(param, bool):
                parts.append(b"\x01" if param else b"\x00")
            elif isinstance(param, int):
                if 0 <= param <= 255:
                    parts.append(meshmod.encode_miot_value("uint8", param))
                elif 0 <= param <= 65535:
                    parts.append(meshmod.encode_miot_value("uint16", param))
                else:
                    raise ValueError(f"action uint param out of range: {param}")
            else:
                parts.append(meshmod.encode_miot_value("string", param))
        in_bytes = b"".join(parts)
        access = meshmod.encode_miot_action(call.siid, call.aiid, self.state.next_tid(), in_bytes)
        act_ttl = self._select_tx_ttl(dev.pri_address, dev, retry_attempt=0)
        pdus = await self._prepare_and_build_pdus(dev.pri_address, access, count=4, ttl=act_ttl)
        fut = self.correlator.register(dev.pri_address, call.siid, call.aiid)
        t0 = time.monotonic()
        ack_data: dict[str, Any] = {}
        code = 1
        try:
            ok, bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
            if not ok:
                mark_error(self, detail)
                raise TransportError(detail)
            try:
                reply = await asyncio.wait_for(fut, timeout=self.ack_timeout_s)
                ack_data = dict(reply.data)
                code = 0
                self._mark_device_heard(dev.did)
                self._record_ack_rtt(dev.did, (time.monotonic() - t0) * 1000.0, bearer=bearer)
            except TimeoutError:
                code = 1
        finally:
            if not fut.done():
                fut.cancel()
        if code == 0:
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_link_rtt(rtt_ms, dev.did)
        return {
            "code": code,
            "did": call.did,
            "siid": call.siid,
            "aiid": call.aiid,
            "bearer": bearer,
            "ack": ack_data,
        }
    async def ping(self, did: str | None = None) -> float:
        if did is not None:
            self._require_device(did)
            await self.get_props([PropKey(did, 2, 1)])
            return float(self.health.rtt_ms_ewma or 0.0)
        if not self.pool.has_connected_proxy:
            raise TransportError("no connected ESPHome proxy")
        best = self.pool.best_proxy_rtt_ms()
        if best is not None:
            return self._record_rtt(best, update_state=True)
        if self.health.rtt_ms_ewma is not None:
            return float(self.health.rtt_ms_ewma)
        return 0.0
    def rotate_src_addr(self) -> dict[str, Any]:
        """Rotate controller source unicast address for RPL isolation and rebuild decoder."""
        new_addr = self.state.ensure_rpl_isolation(force_rotate=True, persist=False)
        if self.state._seq_dirty and not self.state.seq_corrupted:
            self.state._schedule_urgent_save()
        if self.state.keys_ready:
            self._refresh_decoder()
        return {"unicast_address": f"0x{new_addr:04X}", "seq": self.state.seq}
    def _ingest_key_provider(self, *, persist: bool = True) -> bool:
        prov = self._key_provider
        if prov is None:
            return False

        devs_by_did: dict[str, DeviceInfo] = {}
        dev_fn = getattr(prov, "devices", None)
        if callable(dev_fn):
            with contextlib.suppress(Exception):
                for d in dev_fn() or ():
                    if isinstance(d, DeviceInfo) and d.did:
                        devs_by_did[d.did] = d
        has_authoritative_devs = bool(devs_by_did)

        changed = False
        if has_authoritative_devs:
            for stale_did in [
                d
                for d in list(self.state.devices)
                if d not in devs_by_did and ":" not in d and ((d.isascii() and d.isdigit()) or d.startswith("blt."))
            ]:
                self.remove_device(stale_did)
                self.state._meta_dirty = True
                self.state._dirty = True
                changed = True

        raw_fn = getattr(prov, "ble_mesh_keys", None)
        if callable(raw_fn):
            raw_keys = raw_fn()
        elif callable(prov):
            raw_keys = prov()
        elif isinstance(prov, Mapping):
            raw_keys = prov
        else:
            return changed
        if not isinstance(raw_keys, Mapping) or not raw_keys:
            return changed

        for did_raw, rec in raw_keys.items():
            if not isinstance(rec, Mapping):
                continue
            did = str(did_raw or "").strip()
            nk = _parse_key16(rec.get("net_key"))
            if nk is not None and nk != self.state.net_key:
                self.state.net_key = nk
                changed = True
            ak = _parse_key16(rec.get("app_key"))
            if ak is not None and ak != self.state.app_key:
                self.state.app_key = ak
                changed = True
            raw_iv = rec.get("iv_index")
            if isinstance(raw_iv, int) and not isinstance(raw_iv, bool) and raw_iv > self.state.iv_index:
                prev_iv = self.state.iv_index
                self.state.update_iv_index(raw_iv, persist=persist)
                if self.state.iv_index != prev_iv:
                    changed = True

            if not did or did.startswith("__"):
                continue
            if has_authoritative_devs and did not in devs_by_did:
                continue
            dinfo = devs_by_did.get(did)
            addr_raw = rec.get("unicast_addr") or rec.get("mesh_addr") or rec.get("pri_address")
            pri_addr = meshmod.parse_mesh_address(addr_raw, allow_group=True)
            dkey = _parse_key16(rec.get("dev_key"))
            raw_mac = str(rec.get("mac") or (dinfo.mac if dinfo else "") or "").strip()
            norm_mac = ""
            if raw_mac:
                with contextlib.suppress(ValueError):
                    norm_mac = normalize_mac(raw_mac)
            model = str(rec.get("model") or (dinfo.model if dinfo else "") or "").strip()
            rec_pdid = rec.get("pdid")
            raw_pdid = (
                rec_pdid
                if (rec_pdid is not None and not isinstance(rec_pdid, bool) and rec_pdid != "")
                else (dinfo.extra.get("pdid") if dinfo and isinstance(dinfo.extra, Mapping) else 0)
            )
            try:
                pdid = 0 if isinstance(raw_pdid, bool) else max(0, int(raw_pdid or 0))
            except (TypeError, ValueError, OverflowError):
                pdid = 0
            raw_ele = rec.get("ele_num")
            try:
                ele_num = 1 if isinstance(raw_ele, bool) else max(1, min(16, int(raw_ele or 1)))
            except (TypeError, ValueError, OverflowError):
                ele_num = 1
            raw_cat = str(rec.get("category") or "").strip()

            existing = self.state.devices.get(did)
            if existing is not None:
                if pri_addr > 0 and existing.pri_address != pri_addr:
                    existing.pri_address = pri_addr
                    changed = True
                if dkey is not None and existing.dev_key != dkey:
                    existing.dev_key = dkey
                    changed = True
                if rec.get("ele_num") is not None and existing.ele_num != ele_num:
                    existing.ele_num = ele_num
                    changed = True
                if pdid and existing.pdid != pdid:
                    existing.pdid = pdid
                    changed = True
                if norm_mac and existing.mac != norm_mac:
                    existing.mac = norm_mac
                    changed = True
                if model and existing.model != model:
                    existing.model = model
                    changed = True
                cat = raw_cat or _infer_mesh_category(existing.model, existing.category)
                if cat and existing.category != cat:
                    existing.category = cat
                    changed = True
                if normalize_single_light_sig_rules(existing):
                    changed = True
                if changed:
                    self.state._meta_dirty = True
                    self.state._dirty = True
            elif pri_addr > 0 or dkey is not None:
                cat = raw_cat or _infer_mesh_category(model)
                self.state.register_device(
                    MeshDeviceSpec(
                        did=did,
                        mac=norm_mac,
                        pri_address=pri_addr,
                        ele_num=ele_num,
                        pdid=pdid,
                        model=model,
                        category=cat,
                        dev_key=dkey,
                    )
                )
                changed = True
        return changed
    def sync_keys(
        self,
        *,
        net_key: bytes | None = None,
        app_key: bytes | None = None,
        iv_index: int | None = None,
        persist: bool = True,
    ) -> bool:
        """Update Mesh network/app keys from explicit args or key_provider and refresh decoder."""
        prev_keys_ready = self.state.keys_ready
        prev_net_key = self.state.net_key
        prev_app_key = self.state.app_key
        prev_iv = self.state.iv_index
        prev_upd = self.state.iv_update_in_progress
        prev_addr = self.state.unicast_address
        prev_dev_keys = {
            d.pri_address: d.dev_key
            for d in self.state.devices.values()
            if d.pri_address > 0 and d.dev_key and len(d.dev_key) == 16
        }
        prev_nodes_fp = tuple(
            sorted(
                (d.did, d.pri_address, d.ele_num, d.mac, d.category)
                for d in self.state.devices.values()
                if d.pri_address > 0
            )
        )

        changed = False
        if self._ingest_key_provider(persist=False):
            changed = True
        if net_key is not None:
            nk = net_key if type(net_key) is bytes else bytes(net_key)
            if nk != self.state.net_key:
                self.state.net_key = nk
                changed = True
        if app_key is not None:
            ak = app_key if type(app_key) is bytes else bytes(app_key)
            if ak != self.state.app_key:
                self.state.app_key = ak
                changed = True
        if iv_index is not None:
            prev_local_iv = self.state.iv_index
            prev_local_upd = self.state.iv_update_in_progress
            self.state.update_iv_index(iv_index, persist=False)
            if self.state.iv_index != prev_local_iv or self.state.iv_update_in_progress != prev_local_upd:
                changed = True

        self._prune_write_locks()
        keys_ready = self.state.keys_ready
        if keys_ready:
            self.state.ensure_rpl_isolation(persist=False)

        urgent_changed = (
            self.state.net_key != prev_net_key
            or self.state.app_key != prev_app_key
            or self.state.iv_index != prev_iv
            or self.state.iv_update_in_progress != prev_upd
            or self.state.unicast_address != prev_addr
        )
        if changed or urgent_changed or self.state._dirty:
            if changed and not self.state.seq_corrupted:
                self.state._meta_dirty = True
            if persist and not self.state.seq_corrupted:
                if urgent_changed:
                    self.state._schedule_urgent_save()
                else:
                    self.state._schedule_debounced_save()
            elif not self.state.seq_corrupted:
                self.state._dirty = True

        if keys_ready:
            cur_dev_keys = {
                d.pri_address: d.dev_key
                for d in self.state.devices.values()
                if d.pri_address > 0 and d.dev_key and len(d.dev_key) == 16
            }
            cur_nodes_fp = tuple(
                sorted(
                    (d.did, d.pri_address, d.ele_num, d.mac, d.category)
                    for d in self.state.devices.values()
                    if d.pri_address > 0
                )
            )
            if self.decoder is None or urgent_changed or cur_dev_keys != prev_dev_keys:
                self._refresh_decoder()
            elif cur_nodes_fp != prev_nodes_fp:
                self._sync_mesh_to_adapter()
            nodes_changed = changed or urgent_changed or not prev_keys_ready or cur_nodes_fp != prev_nodes_fp
            if nodes_changed:
                for d in self.state.devices.values():
                    self._unreachable_dids.discard(d.did)
            self.pool.recheck_nearby_network_matches()
            if self.pool._candidates and not self.pool.has_active_gatt:
                self.pool._gatt_wake.set()
            if nodes_changed and not self._stopped and self.health.connected:
                self.bus.publish(DEVICES, DevicesEvent(self.kind, self._device_infos(), origin=self))
                if self.pool.has_active_gatt or self.pool.has_adv_tx:
                    for d in self.state.devices.values():
                        if d.pri_address > 0 and d.did not in self._reset_dids and d.did not in self._unreachable_dids:
                            self.bus.publish(AVAILABILITY, AvailEvent(d.did, True, self.kind, origin=self))
            return True
        return False


def create_transport(
    kind: TransportKind,
    bus: EventBus,
    options: dict[str, Any] | None = None,
    providers: Any | None = None,
) -> EspHomeMeshTransport:
    """Factory entry point used by ``unihome.stack.default_factory``."""
    del kind
    opts = options or {}
    state_path = opts.get("state_path")
    state = opts.get("state")
    if state is None:
        state = MeshStateStore(
            state_path,
            net_key=bytes.fromhex(str(opts["net_key"])) if opts.get("net_key") else b"",
            app_key=bytes.fromhex(str(opts["app_key"])) if opts.get("app_key") else b"",
            iv_index=int(opts.get("iv_index") or 0),
            auto_load=False,
        )
    proxies = [
        ProxyConfig(
            host=str(p["host"]),
            port=int(p.get("port") or 6053),
            noise_psk=str(p.get("noise_psk") or ""),
            name=str(p.get("proxy_id") or p.get("name") or ""),
            enabled=bool(p.get("enabled", True)),
            mac=str(p.get("mac") or "").strip().upper(),
        )
        for p in (opts.get("proxies") or ())
        if isinstance(p, dict) and p.get("host")
    ]
    key_provider = opts.get("key_provider") or (getattr(providers, "tokens", None) if providers is not None else None)
    tr = EspHomeMeshTransport(
        bus,
        state,
        adapter=opts.get("adapter"),
        proxies=proxies,
        esphome_manager=opts.get("esphome_manager"),
        external_gatt_active=opts.get("external_gatt_active"),
        ack_timeout_s=float(opts.get("ack_timeout_s") or DEFAULT_ACK_TIMEOUT_S),
        key_provider=key_provider,
    )
    if key_provider is not None:
        tr.sync_keys(persist=False)
    return tr
