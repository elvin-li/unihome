"""Hub: device registry, state cache and spec-checked control on top of a router.

``router`` is duck typed: any object with

* ``async get_props(keys: Iterable[PropKey]) -> list[PropValue]``
* ``async set_props(values: Iterable[PropValue]) -> list[PropValue]``
* ``async call_action(call: ActionCall) -> dict``

(``unihome.router.TransportRouter`` in production, fakes in tests).
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.spec import _PLACEHOLDER_SPEC_PREFIXES, INT_FORMATS, DeviceSpec, SpecError, SpecLoader
from unihome.core.types import (
    DEFAULT_PRIORITY,
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.core.values import (
    SpecValueError,
    check_readable,
    check_writable,
    coerce_action_params,
    coerce_value,
    decode_value,
)

if TYPE_CHECKING:
    from unihome.core.entities import EntityDesc, Overrides

_LOG = logging.getLogger(__name__)

_UNRANKED = 1000

# Virtual siid=90 MiBeacon readings (xiaomihub / BLE_LOCAL) -> candidate MIoT spec prop names.
_VIRTUAL_SENSOR_SIID = 90
_VIRTUAL_PROP_NAMES: dict[int, tuple[str, ...]] = {
    1: ("temperature",),
    2: ("relative-humidity", "humidity"),
    3: ("battery-level",),
    4: ("illumination", "illuminance"),
    5: ("contact-state", "door-state", "window-state"),
    6: ("occupancy-status", "motion-state", "presence-status"),
    7: ("no-one-duration", "no-motion-duration"),
    8: ("submersion-state", "water-leak"),
    9: ("smoke-status", "smoke-concentration", "status"),
}

# BleAdapter direct virtual readings (siid 2..5) -> semantic index in _VIRTUAL_PROP_NAMES.
_BLE_TO_VIRTUAL_PIID: dict[tuple[int, int], int] = {
    (2, 1): 1,   # temperature
    (2, 2): 2,   # humidity
    (2, 3): 4,   # illuminance
    (3, 1): 3,   # battery
    (4, 1): 5,   # contact
    (4, 2): 6,   # motion
    (4, 3): 8,   # moisture_leak
    (4, 4): 9,   # smoke
    (5, 1): 7,   # no_motion
}


_UNSET = object()


def _is_ble_source(source: Any) -> bool:
    if source is TransportKind.BLE:
        return True
    if type(source) is str:
        return source == "ble"
    return source == "ble" or getattr(source, "value", None) == "ble" or str(source) == "ble"


_PLACEHOLDER_MODEL_PREFIXES = _PLACEHOLDER_SPEC_PREFIXES
_PLACEHOLDER_NAME_RE = re.compile(
    r"^(?:"
    r"(?:xiaomi[\s_.-]+)?(?:ble|mesh)[\s_.-]*(?:\d+|device)"
    r"|xiaomi\s+\d+\s*\([^)]+\)"
    r"|miot\s+ble/mesh\b.*"
    r"|xh_[0-9a-f]{8,}"
    r")$",
    re.IGNORECASE,
)


def is_placeholder_model(val: str | None) -> bool:
    if not val:
        return True
    s = val.strip()
    if not s:
        return True
    low = s.lower()
    return low == "xiaomi.unknown" or low.startswith(_PLACEHOLDER_MODEL_PREFIXES)


def is_placeholder_name(val: str | None, *, did: str = "", model: str = "") -> bool:
    if not val:
        return True
    s = val.strip()
    if not s:
        return True
    if did and s == did:
        return True
    if model and s == model and is_placeholder_model(model):
        return True
    return bool(_PLACEHOLDER_NAME_RE.match(s))


class Router(Protocol):
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]: ...
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]: ...
    async def call_action(self, call: ActionCall) -> dict: ...


def _decode_pv_with_spec(spec: DeviceSpec, key: PropKey, pv: PropValue, val: Any) -> tuple[PropValue, Any]:
    svc = spec.services.get(key.siid)
    p = svc.properties.get(key.piid) if svc is not None else None
    if p is None:
        return pv, val
    if p.transform:
        decoded = decode_value(p, val)
    else:
        fmt = p.format
        tv = type(val)
        if (
            (tv is bool and fmt == "bool")
            or (tv is int and fmt in INT_FORMATS and -9007199254740992 < val < 9007199254740992)
            or (tv is float and fmt == "float" and math.isfinite(val))
            or (tv is str and fmt == "string")
        ):
            decoded = val
        else:
            decoded = decode_value(p, val)
    if decoded is not val and (type(decoded) is not type(val) or decoded != val):
        # Copy so the shared bus payload is never mutated across subscribers.
        if type(pv) is PropValue:
            pv = PropValue(key=key, value=decoded, code=0, ts=pv.ts, source=pv.source)
        else:
            pv = dataclasses.replace(pv, value=decoded)
        val = decoded
    return pv, val


def _rank(source: TransportKind | None) -> int:
    return DEFAULT_PRIORITY.get(source, _UNRANKED) if source is not None else _UNRANKED


@dataclass(slots=True)
class DeviceRecord:
    info: DeviceInfo
    sources: set[TransportKind] = field(default_factory=set)
    field_rank: dict[str, int] = field(default_factory=dict)
    availability: dict[Any, bool] = field(default_factory=dict)
    last_seen: float = field(default_factory=time.monotonic)


class Hub:
    """Merges discovery from all transports and fronts control calls."""

    def __init__(
        self,
        bus: EventBus,
        router: Router,
        *,
        spec_loader: SpecLoader | None = None,
        overrides: Overrides | None = None,
        validate: bool = True,
    ) -> None:
        self.bus = bus
        self.router = router
        self.specs = spec_loader
        self.overrides = overrides
        self.validate = validate
        self._devices: dict[str, DeviceRecord] = {}
        self._devices_view: Mapping[str, DeviceInfo] | None = None
        self._children_idx: dict[str, list[DeviceInfo]] | None = None
        self._state: dict[PropKey, PropValue] = {}
        self._did_values: dict[str, dict[tuple[int, int], Any]] = {}
        self._write_ts: dict[PropKey, float] = {}
        self._push_ts: dict[PropKey, float] = {}
        self._spec_tasks: dict[str, asyncio.Future] = {}
        self._dev_specs: dict[str, DeviceSpec] = {}
        self._virtual_index: dict[int, tuple[DeviceSpec, dict[int, tuple[int, int, Any]]]] = {}
        self._bridging: set[PropKey] = set()
        self.spec_errors: dict[str, str] = {}      # did -> why its spec could not be resolved
        self.refresh_filter: Callable[[str, list[PropKey]], list[PropKey]] | None = None
        self._device_listeners: tuple[Callable[[DeviceInfo, bool], None], ...] = ()
        self._spec_listeners: tuple[Callable[[str, DeviceSpec], None], ...] = ()
        self._unsubs: list[Callable[[], None]] = []
        self._avail_origins: dict[int, Any] = {}

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._unsubs:
            return
        self._unsubs = [
            self.bus.subscribe(topics.DEVICES, self._on_devices),
            self.bus.subscribe(topics.PROP, self._on_prop),
            self.bus.subscribe(topics.AVAILABILITY, self._on_avail),
        ]

    def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        for t in list(self._spec_tasks.values()):
            if not t.done():
                t.cancel()
        self._spec_tasks.clear()

    async def __aenter__(self) -> Hub:
        self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.stop()

    # ------------------------------------------------------------- registry

    def _add_listener(self, attr: str, cb: Any) -> Callable[[], None]:
        setattr(self, attr, (*getattr(self, attr), cb))

        def _unsub() -> None:
            cur = getattr(self, attr)
            try:
                idx = cur.index(cb)
            except ValueError:
                return
            setattr(self, attr, cur[:idx] + cur[idx + 1:])

        return _unsub

    def on_device(self, cb: Callable[[DeviceInfo, bool], None]) -> Callable[[], None]:
        """``cb(info, is_new)`` after a device is added or changed."""
        return self._add_listener("_device_listeners", cb)

    def on_spec(self, cb: Callable[[str, DeviceSpec], None]) -> Callable[[], None]:
        """``cb(did, spec)`` after a device's MIoT spec is resolved or set."""
        return self._add_listener("_spec_listeners", cb)

    def _emit_device(self, info: DeviceInfo, is_new: bool) -> None:
        for cb in self._device_listeners:
            try:
                cb(info, is_new)
            except Exception:
                _LOG.exception("device listener failed")

    @property
    def devices(self) -> Mapping[str, DeviceInfo]:
        view = self._devices_view
        if view is None:
            view = self._devices_view = MappingProxyType({did: r.info for did, r in self._devices.items()})
        return view

    def device(self, did: str) -> DeviceInfo | None:
        r = self._devices.get(did)
        return r.info if r else None

    def sources(self, did: str) -> set[TransportKind]:
        r = self._devices.get(did)
        return set(r.sources) if r else set()

    def children(self, parent_did: str) -> list[DeviceInfo]:
        idx = self._children_idx
        if idx is None:
            idx = {}
            for r in self._devices.values():
                p = r.info.parent_did
                if p:
                    idx.setdefault(p, []).append(r.info)
            self._children_idx = idx
        return list(idx.get(parent_did, ()))

    def merge_devices(
        self, source: TransportKind | None, infos: Iterable[DeviceInfo], *, origin: Any = None
    ) -> None:
        now = time.monotonic()
        for info in infos:
            if not info.did:
                continue
            is_new, changed, merged_info = self._merge_one_rec(source, info, origin=origin, now=now)
            if changed and self._device_listeners:
                self._emit_device(merged_info, is_new)

    def _merge_one_rec(
        self, source: TransportKind | None, new: DeviceInfo, *, origin: Any = None, now: float
    ) -> tuple[bool, bool, DeviceInfo]:
        rank = _rank(source)
        did = new.did
        rec = self._devices.get(did)
        if rec is None:
            model = sys.intern(new.model) if type(new.model) is str and new.model else new.model
            info = DeviceInfo(did=did, model=model)
            rec = DeviceRecord(info=info, last_seen=now)
            self._devices[did] = rec
            self._devices_view = None
            self._children_idx = None
            if source is not None:
                rec.sources.add(source)
            fr = rec.field_rank
            if new.ip:
                info.ip = new.ip
                fr["ip"] = rank
            if new.token:
                info.token = new.token
                fr["token"] = rank
            if new.parent_did:
                info.parent_did = new.parent_did
                fr["parent_did"] = rank
            if new.name:
                info.name = new.name
            if new.urn:
                info.urn = sys.intern(new.urn) if type(new.urn) is str else new.urn
            if new.mac:
                info.mac = new.mac
            if new.protocol:
                proto = new.protocol
                info.protocol = sys.intern(proto) if type(proto) is str else proto
            if new.extra:
                extra_urn = new.extra.get("urn")
                if not info.urn and isinstance(extra_urn, str) and extra_urn.strip():
                    info.urn = sys.intern(extra_urn.strip())
                info_extra = info.extra
                for k, v in new.extra.items():
                    if v is not None:
                        info_extra[k] = v
            if new.online is not None:
                self._set_avail(rec, source, new.online, origin=origin)
            return True, True, info

        is_new, changed = False, False
        info = rec.info
        rec.last_seen = now
        if source is not None:
            rec.sources.add(source)

        fr = rec.field_rank
        v_ip = new.ip
        if v_ip:
            cur_rank = fr.get("ip")
            if info.ip is None or cur_rank is None or rank <= cur_rank:
                if info.ip != v_ip:
                    info.ip = v_ip
                    changed = True
                fr["ip"] = rank
        v_tok = new.token
        if v_tok:
            cur_rank = fr.get("token")
            if info.token is None or cur_rank is None or rank <= cur_rank:
                if info.token != v_tok:
                    info.token = v_tok
                    changed = True
                fr["token"] = rank
        v_par = new.parent_did
        if v_par:
            cur_rank = fr.get("parent_did")
            if info.parent_did is None or cur_rank is None or rank <= cur_rank:
                if info.parent_did != v_par:
                    info.parent_did = v_par
                    self._children_idx = None
                    changed = True
                fr["parent_did"] = rank

        v_model = new.model
        if v_model and info.model != v_model and not (
            is_placeholder_model(v_model) and info.model and not is_placeholder_model(info.model)
        ):
            info.model = sys.intern(v_model) if type(v_model) is str else v_model
            changed = True
        v_name = new.name
        if v_name and info.name != v_name and not (
            is_placeholder_name(v_name, did=did, model=v_model)
            and info.name
            and not is_placeholder_name(info.name, did=did, model=info.model)
        ):
            info.name = v_name
            changed = True
        v_urn = new.urn
        if v_urn and info.urn != v_urn:
            if info.urn:
                self._dev_specs.pop(did, None)
            info.urn = sys.intern(v_urn) if type(v_urn) is str else v_urn
            changed = True
        v_mac = new.mac
        if v_mac and info.mac != v_mac:
            info.mac = v_mac
            changed = True
        v_proto = new.protocol
        if v_proto and info.protocol != v_proto:
            info.protocol = sys.intern(v_proto) if type(v_proto) is str else v_proto
            changed = True

        if new.extra:
            extra_urn = new.extra.get("urn")
            if not info.urn and isinstance(extra_urn, str) and extra_urn.strip():
                info.urn = sys.intern(extra_urn.strip())
                changed = True
            info_extra = info.extra
            for k, v in new.extra.items():
                if k == "room" and not v and info_extra.get("room"):
                    continue
                if info_extra.get(k) != v:
                    info_extra[k] = v
                    changed = True
        if new.online is not None:
            changed |= self._set_avail(rec, source, new.online, origin=origin)
        return is_new, changed, info

    def _set_avail(
        self,
        rec: DeviceRecord,
        source: TransportKind | None,
        online: bool,
        *,
        origin: Any = None,
    ) -> bool:
        key: Any = (source, id(origin)) if origin is not None else source
        if origin is not None and callable(getattr(origin, "is_device_confirmed_online", None)):
            self._avail_origins[id(origin)] = origin
        online = bool(online)
        avail = rec.availability
        cleared = avail.pop(None, None) is not None if source is not None else False
        if (
            not cleared
            and avail.get(key) is online
            and not (source is TransportKind.ESPHOME_MESH and online and rec.info.online is False)
        ):
            return False
        avail[key] = online
        if len(avail) == 1:
            merged = online
        else:
            has_confirmed = False
            unconfirmed_mesh: list[Any] = []
            for k, v in avail.items():
                if v is not True:
                    continue
                is_mesh = k is TransportKind.ESPHOME_MESH or (
                    isinstance(k, tuple) and k[0] is TransportKind.ESPHOME_MESH
                )
                orig = self._avail_origins.get(k[1]) if (is_mesh and isinstance(k, tuple)) else None
                if orig is not None and not orig.is_device_confirmed_online(rec.info.did):
                    unconfirmed_mesh.append(orig)
                else:
                    has_confirmed = True
            if has_confirmed:
                merged = True
            elif any(v is False for v in avail.values()):
                merged = False
                for orig in unconfirmed_mesh:
                    mark = getattr(orig, "mark_device_unreachable", None)
                    if callable(mark):
                        mark(rec.info.did, emit=False)
            else:
                merged = any(avail.values())
        if rec.info.online != merged:
            rec.info.online = merged
            return True
        return False

    # ------------------------------------------------------------ bus input

    def _on_devices(self, payload: Any) -> None:
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        source, infos = payload
        self.merge_devices(source, infos, origin=origin)

    def _on_avail(self, payload: Any) -> None:
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        did, online, source = payload
        rec = self._devices.get(did)
        if rec is None:
            return
        if self._set_avail(rec, source, bool(online), origin=origin) and self._device_listeners:
            self._emit_device(rec.info, False)

    def _on_prop(self, pv: Any) -> None:
        if type(pv) is not PropValue and not isinstance(pv, PropValue):
            return
        if pv.code != 0:
            return
        key = pv.key
        if self._bridging and key in self._bridging:
            self._store(pv)
            return
        siid = key.siid
        did = key.did
        if siid == _VIRTUAL_SENSOR_SIID:
            if self._store(pv):
                self._bridge_virtual_prop(pv, key.piid)
            return
        src = pv.source
        if src is not None and (
            src is TransportKind.BLE or (type(src) is not TransportKind and _is_ble_source(src))
        ):
            vpiid = _BLE_TO_VIRTUAL_PIID.get((siid, key.piid))
            if vpiid is not None:
                spec = self._dev_specs.get(did)
                if spec is None:
                    self._store(pv, _spec=None)
                    return
                val_raw = pv.value
                ble_adapter_val = (
                    isinstance(val_raw, bool)
                    if vpiid in (5, 6, 8, 9)
                    else (isinstance(val_raw, (int, float)) and not isinstance(val_raw, bool))
                )
                if ble_adapter_val:
                    hit = self._virtual_target(spec, vpiid)
                    if hit is not None:
                        if hit[0] == siid and hit[1] == key.piid:
                            self._store(pv, _spec=spec)
                        else:
                            self._bridge_virtual_prop(pv, vpiid)
                        return
                    p = spec.prop(siid, key.piid)
                    if p is not None and (p.format != "bool" or isinstance(val_raw, bool)):
                        self._store(pv, _spec=spec)
                    elif p is None:
                        self._store(pv, _spec=None)
                    return
            else:
                spec = self._dev_specs.get(did)
                if spec is not None and spec.prop(siid, key.piid) is None:
                    self._store(pv, _spec=None)
                    return
        state = self._state
        cur = state.get(key)
        ts = pv.ts
        if cur is not None and cur.ts > ts:
            return
        val = pv.value
        dev_specs = self._dev_specs
        if dev_specs:
            spec = dev_specs.get(did)
            if spec is not None:
                pv, val = _decode_pv_with_spec(spec, key, pv, val)
        state[key] = pv
        self._push_ts[key] = ts
        did_values = self._did_values
        dmap = did_values.get(did)
        if dmap is None:
            did_values[did] = {(siid, key.piid): val}
        elif cur is None:
            dmap[(siid, key.piid)] = val
        else:
            cur_val = cur.value
            if type(val) is not type(cur_val) or val != cur_val:
                dmap[(siid, key.piid)] = val

    def _virtual_target(self, spec: DeviceSpec, vpiid: int) -> tuple[int, int, Any] | None:
        sid = id(spec)
        entry = self._virtual_index.get(sid)
        if entry is None or entry[0] is not spec:
            if len(self._virtual_index) >= 512:
                self._virtual_index.clear()
            by_name: dict[str, Any] = {}
            for p in spec.iter_props():
                if (p.readable or p.notifiable) and p.name not in by_name:
                    by_name[p.name] = p
            idx: dict[int, tuple[int, int, Any]] = {}
            for k, names in _VIRTUAL_PROP_NAMES.items():
                for want in names:
                    p = by_name.get(want)
                    if p is not None:
                        idx[k] = (p.siid, p.piid, p)
                        break
            self._virtual_index[sid] = (spec, idx)
        else:
            idx = entry[1]
        return idx.get(vpiid)

    def _bridge_virtual_prop(self, pv: PropValue, vpiid: int | None = None) -> None:
        spec = self._dev_specs.get(pv.key.did)
        if spec is None:
            return
        eff_vpiid = pv.key.piid if vpiid is None else vpiid
        hit = self._virtual_target(spec, eff_vpiid)
        if hit is None:
            return
        siid, piid, prop = hit
        val = pv.value
        if isinstance(val, bool) and not prop.is_bool and prop.is_numeric:
            val = int(val)
        elif isinstance(val, int) and not isinstance(val, bool) and prop.is_bool:
            val = bool(val)
        target_key = PropKey(pv.key.did, siid, piid)
        bridged = PropValue(
            key=target_key,
            value=val,
            code=0,
            ts=pv.ts,
            source=pv.source,
        )
        self._bridging.add(target_key)
        try:
            self.bus.publish(topics.PROP, bridged)
        finally:
            self._bridging.discard(target_key)

    def _replay_virtual_props(self, did: str) -> None:
        dmap = self._did_values.get(did)
        if not dmap:
            return
        spec = self._dev_specs.get(did)
        vkeys: list[tuple[PropKey, int]] = []
        for s, p in dmap:
            if s == _VIRTUAL_SENSOR_SIID:
                vkeys.append((PropKey(did, s, p), p))
            elif 2 <= s <= 5:
                vpiid = _BLE_TO_VIRTUAL_PIID.get((s, p))
                if vpiid is not None:
                    vkeys.append((PropKey(did, s, p), vpiid))
        for vk, vpiid in vkeys:
            pv = self._state.get(vk)
            if pv is None or pv.code != 0:
                continue
            if vk.siid != _VIRTUAL_SENSOR_SIID:
                if not _is_ble_source(pv.source):
                    continue
                hit = self._virtual_target(spec, vpiid) if spec is not None else None
                if hit is None:
                    if spec is not None and spec.prop(vk.siid, vk.piid) is None:
                        continue
                    self._state.pop(vk, None)
                    dmap.pop((vk.siid, vk.piid), None)
                    continue
                if (hit[0], hit[1]) != (vk.siid, vk.piid):
                    self._state.pop(vk, None)
                    dmap.pop((vk.siid, vk.piid), None)
                else:
                    continue
            self._bridge_virtual_prop(pv, vpiid)

    def _prune_write_ts(self, now: float) -> None:
        wts = self._write_ts
        if len(wts) == 1:
            k, t = next(iter(wts.items()))
            if now - t >= 2.5:
                del wts[k]
        else:
            for k in [k for k, t in wts.items() if now - t >= 2.5]:
                del wts[k]

    def _store(
        self,
        pv: PropValue,
        *,
        kind: str = "push",
        _spec: Any = _UNSET,
        read_t0: float | None = None,
    ) -> bool:
        if pv.code != 0:
            return False
        key = pv.key
        is_push = kind == "push"
        if not is_push and kind == "read":
            if read_t0 is not None and self._push_ts:
                p_ts = self._push_ts.get(key)
                if p_ts is not None and p_ts >= read_t0:
                    return False
            if self._write_ts:
                self._prune_write_ts(time.monotonic())
                if key in self._write_ts:
                    return False
        state = self._state
        cur = state.get(key)
        ts = pv.ts
        if cur is not None and cur.ts > ts:
            return False  # out of order: keep the newer value
        val = pv.value
        did = key.did
        spec = (self._dev_specs.get(did) if self._dev_specs else None) if _spec is _UNSET else _spec
        if spec is not None:
            pv, val = _decode_pv_with_spec(spec, key, pv, val)
        state[key] = pv
        if is_push:
            self._push_ts[key] = ts
        did_values = self._did_values
        dmap = did_values.get(did)
        if dmap is None:
            did_values[did] = {(key.siid, key.piid): val}
        elif cur is None or type(val) is not type(cur.value) or val != cur.value:
            dmap[(key.siid, key.piid)] = val
        return True

    # ---------------------------------------------------------------- state

    def cached(self, key: PropKey) -> PropValue | None:
        return self._state.get(key)

    def cached_value(self, did: str, siid: int, piid: int) -> Any:
        dmap = self._did_values.get(did)
        return None if dmap is None else dmap.get((siid, piid))

    def state(self, did: str) -> dict[tuple[int, int], Any]:
        dmap = self._did_values.get(did)
        return dict(dmap) if dmap else {}

    # ----------------------------------------------------------------- spec

    async def ensure_spec(self, did: str) -> DeviceSpec | None:
        spec = self._dev_specs.get(did)
        if spec is not None:
            return spec
        # One resolve per did even when many batches ask at once.
        tasks = self._spec_tasks
        task = tasks.get(did)
        if task is None:
            task = asyncio.ensure_future(self._resolve_spec(did))
            tasks[did] = task
            task.add_done_callback(lambda _t, d=did: tasks.pop(d, None))
        return await asyncio.shield(task)

    async def _resolve_spec(self, did: str) -> DeviceSpec | None:
        info = self.device(did)
        if info is None or self.specs is None:
            return None
        try:
            spec = await self.specs.resolve(info.urn or None, info.model or None)
        except SpecError as e:
            _LOG.warning("no spec for %s (%s): %s", did, info.model, e)
            self.spec_errors[did] = str(e)[:200]
            return None
        except Exception as e:     # a fetcher bug must not stop the device from being created
            _LOG.warning("no spec for %s (%s): %s", did, info.model, type(e).__name__)
            self.spec_errors[did] = type(e).__name__
            return None
        self.spec_errors.pop(did, None)
        if not info.urn:
            info.urn = sys.intern(spec.type) if type(spec.type) is str else spec.type
        self._dev_specs[did] = spec
        self._replay_virtual_props(did)
        self._emit_spec(did, spec)
        return spec

    def set_spec(self, did: str, spec: DeviceSpec) -> None:
        self._dev_specs[did] = spec
        self.spec_errors.pop(did, None)
        self._replay_virtual_props(did)
        self._emit_spec(did, spec)

    def _emit_spec(self, did: str, spec: DeviceSpec) -> None:
        for cb in self._spec_listeners:
            try:
                cb(did, spec)
            except Exception:
                _LOG.exception("spec listener failed")

    def spec_for(self, did: str) -> DeviceSpec | None:
        return self._dev_specs.get(did)

    async def entities(self, did: str) -> list[EntityDesc]:
        spec = self._dev_specs.get(did)
        if spec is None:
            spec = await self.ensure_spec(did)
            if spec is None:
                return []
        from unihome.core.customizes.store import _shipped as _shipped_customizes
        from unihome.core.entities import build_entities

        rec = self._devices.get(did)
        if self.overrides is None and _shipped_customizes.cache_info().currsize == 0:
            await asyncio.to_thread(_shipped_customizes)
        return build_entities(spec, rec.info.model if rec else "", self.overrides)

    # -------------------------------------------------------------- control

    async def get_props(
        self, keys: Iterable[PropKey], *, max_age: float | None = None
    ) -> list[PropValue]:
        """Read props. With ``max_age`` fresh enough cache entries skip the router."""
        if not isinstance(keys, list):
            keys = list(keys)
        result: dict[PropKey, PropValue] = {}
        if max_age is None:
            need = keys
        else:
            now = time.monotonic()
            need = []
            for k in keys:
                cur = self._state.get(k)
                if cur is not None and now - cur.ts <= max_age:
                    result[k] = cur
                else:
                    need.append(k)
        if need:
            if self.validate:
                dev_specs = self._dev_specs
                specs_by_did: dict[str, DeviceSpec | None] = {}
                for k in need:
                    did = k.did
                    spec = dev_specs.get(did)
                    if spec is None:
                        if did not in specs_by_did:
                            specs_by_did[did] = await self.ensure_spec(did)
                        spec = specs_by_did[did]
                    p = spec.prop(k.siid, k.piid) if spec else None
                    if p is not None:
                        check_readable(p)
            read_t0 = time.monotonic()
            for pv in await self.router.get_props(need):
                self._store(pv, kind="read", read_t0=read_t0)
                result[pv.key] = self._state.get(pv.key, pv) if pv.code == 0 else pv
        return [result.get(k) or PropValue(key=k, value=None, code=-1) for k in keys]

    async def get(self, did: str, siid: int, piid: int, *, max_age: float | None = None) -> Any:
        pv = (await self.get_props([PropKey(did, siid, piid)], max_age=max_age))[0]
        if pv.code != 0:
            raise HubError(f"get {did} {siid}.{piid} failed: code {pv.code}")
        return pv.value

    async def set_props(
        self,
        did: str,
        values: Mapping[tuple[int, int], Any],
        *,
        clamp: bool = False,
    ) -> list[PropValue]:
        """Set ``{(siid, piid): value}`` on one device after spec validation."""
        spec = await self.ensure_spec(did) if self.validate else None
        is_mgl03_gw: bool | None = None
        out: list[PropValue] = []
        for (siid, piid), v in values.items():
            if spec is not None:
                p = spec.prop(siid, piid)
                if p is None:
                    if is_mgl03_gw is None:
                        dev = self.device(did)
                        is_mgl03_gw = bool(dev and str(dev.model or "").lower().startswith("lumi.gateway.mgl03"))
                    # Synthetic lumi keys (>= 0x10000) and rooted mgl03 buzzer/LED controls bypass spec checks.
                    if siid >= 0x10000 or (is_mgl03_gw and (siid, piid) in ((3, 22), (6, 6))):
                        out.append(PropValue(key=PropKey(did, siid, piid), value=v))
                        continue
                    raise SpecValueError(f"{did}: no property {siid}.{piid} in spec")
                check_writable(p)
                v = coerce_value(p, v, clamp=clamp)
            out.append(PropValue(key=PropKey(did, siid, piid), value=v))
        if not out:
            return []
        t0 = time.monotonic()
        res = await self.router.set_props(out)
        sent = {pv.key: pv for pv in out}
        now = time.monotonic()
        if self._write_ts:
            self._prune_write_ts(now)
        for r in res:
            if r.key not in sent:
                continue
            rk = r.key
            if r.code == 0:
                self._write_ts[rk] = now
                val = r.value if r.value is not None else sent[rk].value
                self._store(PropValue(key=rk, value=val, source=r.source, ts=now), kind="write")
            elif r.code == 1:
                self._write_ts[rk] = now
                p_ts = self._push_ts.get(rk)
                if p_ts is None or p_ts < t0:
                    self._store(
                        PropValue(key=rk, value=sent[rk].value, source=r.source, ts=now),
                        kind="write",
                    )
        return res

    async def set(self, did: str, siid: int, piid: int, value: Any, *, clamp: bool = False) -> None:
        res = await self.set_props(did, {(siid, piid): value}, clamp=clamp)
        bad = [r for r in res if not is_write_ok(r.code)]
        if bad or not res:
            code = bad[0].code if bad else -1
            raise HubError(f"set {did} {siid}.{piid} failed: code {code}")

    async def action(
        self, did: str, siid: int, aiid: int, params: Iterable[Any] = (), *, clamp: bool = False
    ) -> dict:
        params = tuple(params)
        if self.validate:
            spec = await self.ensure_spec(did)
            if spec is not None:
                a = spec.action(siid, aiid)
                if a is None:
                    raise SpecValueError(f"{did}: no action {siid}.{aiid} in spec")
                params = coerce_action_params(spec, a, params, clamp=clamp)
        return await self.router.call_action(ActionCall(did=did, siid=siid, aiid=aiid, params=params))

    async def refresh(self, did: str, *, concurrency_keys: int = 8) -> list[PropValue]:
        """Read active readable props of a device, one batch at a time.

        The batch size is the first path's own ``read_batch`` when it declares one (larger
        for cloud, 1 for the central hub, which reads one key per round trip anyway), else
        ``concurrency_keys``."""
        spec = await self.ensure_spec(did)
        if spec is None:
            return []
        keys = [PropKey(did, p.siid, p.piid) for p in spec.iter_props() if p.readable]
        if callable(self.refresh_filter):
            filtered = self.refresh_filter(did, keys)
            if filtered:
                keys = filtered
        size = concurrency_keys
        batch_size = getattr(self.router, "read_batch_size", None)
        if callable(batch_size):
            try:
                size = max(1, int(batch_size(did, concurrency_keys)))
            except Exception:
                size = concurrency_keys
        if not keys:
            return []
        if len(keys) <= size:
            return await self.get_props(keys)
        out: list[PropValue] = []
        for i in range(0, len(keys), size):
            out.extend(await self.get_props(keys[i:i + size]))
        return out


class HubError(Exception):
    """Control call completed but the device reported failure."""


__all__ = ["DeviceRecord", "Hub", "HubError", "Router", "is_placeholder_model", "is_placeholder_name"]
