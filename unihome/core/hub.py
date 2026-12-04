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
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.entities import EntityDesc, Overrides, build_entities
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

_LOG = logging.getLogger(__name__)

# fields merged by source priority; everything else: non-empty wins, latest first
_RANKED_FIELDS = ("ip", "token", "parent_did")
_PLAIN_FIELDS = ("model", "name", "urn", "mac", "protocol")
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
    (5, 1): 7,   # no_motion
}


def _is_ble_source(source: Any) -> bool:
    return source is TransportKind.BLE or source == "ble" or getattr(source, "value", None) == "ble" or str(source) == "ble"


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
    s = (val or "").strip().lower()
    return not s or s == "xiaomi.unknown" or s.startswith(_PLACEHOLDER_MODEL_PREFIXES)


def is_placeholder_name(val: str | None, *, did: str = "", model: str = "") -> bool:
    s = (val or "").strip()
    if not s:
        return True
    if did and s == did:
        return True
    if model and s == model and is_placeholder_model(model):
        return True
    return bool(_PLACEHOLDER_NAME_RE.match(s))


_is_placeholder_model = is_placeholder_model
_is_placeholder_name = is_placeholder_name


class Router(Protocol):
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]: ...
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]: ...
    async def call_action(self, call: ActionCall) -> dict: ...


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
        self._device_infos: dict[str, DeviceInfo] = {}
        self._devices_view: Mapping[str, DeviceInfo] | None = None
        self._state: dict[PropKey, PropValue] = {}
        self._did_values: dict[str, dict[tuple[int, int], Any]] = {}
        self._write_ts: dict[tuple[str, int, int], float] = {}
        self._push_ts: dict[tuple[str, int, int], float] = {}
        self._spec_tasks: dict[str, asyncio.Future] = {}
        self._dev_specs: dict[str, DeviceSpec] = {}
        self._virtual_index: dict[int, tuple[DeviceSpec, dict[int, tuple[int, int, Any]]]] = {}
        self._bridging: set[PropKey] = set()
        self.spec_errors: dict[str, str] = {}      # did -> why its spec could not be resolved
        self.refresh_filter: Callable[[str, list[PropKey]], list[PropKey]] | None = None
        self._device_listeners: tuple[Callable[[DeviceInfo, bool], None], ...] = ()
        self._spec_listeners: tuple[Callable[[str, DeviceSpec], None], ...] = ()
        self._unsubs: list[Callable[[], None]] = []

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

    def on_device(self, cb: Callable[[DeviceInfo, bool], None]) -> Callable[[], None]:
        """``cb(info, is_new)`` after a device is added or changed."""
        self._device_listeners = (*self._device_listeners, cb)

        def _unsub() -> None:
            cur = self._device_listeners
            try:
                idx = cur.index(cb)
            except ValueError:
                return
            self._device_listeners = cur[:idx] + cur[idx + 1:]

        return _unsub

    def on_spec(self, cb: Callable[[str, DeviceSpec], None]) -> Callable[[], None]:
        """``cb(did, spec)`` after a device's MIoT spec is resolved or set."""
        self._spec_listeners = (*self._spec_listeners, cb)

        def _unsub() -> None:
            cur = self._spec_listeners
            try:
                idx = cur.index(cb)
            except ValueError:
                return
            self._spec_listeners = cur[:idx] + cur[idx + 1:]

        return _unsub

    @property
    def devices(self) -> Mapping[str, DeviceInfo]:
        view = self._devices_view
        if view is None:
            if len(self._device_infos) != len(self._devices):
                self._device_infos = {did: r.info for did, r in self._devices.items()}
            view = self._devices_view = MappingProxyType(dict(self._device_infos))
        return view

    def device(self, did: str) -> DeviceInfo | None:
        r = self._devices.get(did)
        return r.info if r else None

    def sources(self, did: str) -> set[TransportKind]:
        r = self._devices.get(did)
        return set(r.sources) if r else set()

    def children(self, parent_did: str) -> list[DeviceInfo]:
        return [r.info for r in self._devices.values() if r.info.parent_did == parent_did]

    def merge_devices(
        self, source: TransportKind | None, infos: Iterable[DeviceInfo], *, origin: Any = None
    ) -> None:
        for info in infos:
            if not info.did:
                continue
            is_new, changed = self._merge_one(source, info, origin=origin)
            if changed:
                merged_info = self._devices[info.did].info
                for cb in self._device_listeners:
                    try:
                        cb(merged_info, is_new)
                    except Exception:
                        _LOG.exception("device listener failed")

    def _merge_one(
        self, source: TransportKind | None, new: DeviceInfo, *, origin: Any = None
    ) -> tuple[bool, bool]:
        rank = _rank(source)
        rec = self._devices.get(new.did)
        if rec is None:
            info = DeviceInfo(did=new.did, model=new.model)
            rec = DeviceRecord(info=info)
            self._devices[new.did] = rec
            self._device_infos[new.did] = info
            self._devices_view = None
            is_new, changed = True, True
        else:
            is_new, changed = False, False
        info = rec.info
        if source is not None:
            rec.sources.add(source)
        rec.last_seen = time.monotonic()

        for f in _RANKED_FIELDS:
            v = getattr(new, f)
            if not v:
                continue
            cur_rank = rec.field_rank.get(f)
            if getattr(info, f) is None or cur_rank is None or rank <= cur_rank:
                if getattr(info, f) != v:
                    setattr(info, f, v)
                    changed = True
                rec.field_rank[f] = rank
        for f in _PLAIN_FIELDS:
            v = getattr(new, f)
            cur = getattr(info, f)
            if not v or cur == v:
                continue
            if f == "model" and cur and not is_placeholder_model(cur) and is_placeholder_model(v):
                continue
            if (
                f == "name"
                and cur
                and not is_placeholder_name(cur, did=new.did, model=info.model)
                and is_placeholder_name(v, did=new.did, model=new.model)
            ):
                continue
            if f == "urn" and cur and cur != v:
                self._dev_specs.pop(new.did, None)
            setattr(info, f, v)
            changed = True
        if new.extra:
            extra_urn = new.extra.get("urn")
            if not info.urn and isinstance(extra_urn, str) and extra_urn.strip():
                info.urn = extra_urn.strip()
                changed = True
            for k, v in new.extra.items():
                if k == "room" and not v and info.extra.get("room"):
                    continue
                if info.extra.get(k) != v:
                    info.extra[k] = v
                    changed = True
        if new.online is not None:
            changed |= self._set_avail(rec, source, new.online, origin=origin)
        return is_new, changed

    def _set_avail(
        self,
        rec: DeviceRecord,
        source: TransportKind | None,
        online: bool,
        *,
        origin: Any = None,
    ) -> bool:
        key: Any = (source, id(origin)) if origin is not None else source
        rec.availability[key] = online
        merged = any(rec.availability.values())
        if rec.info.online != merged:
            rec.info.online = merged
            return True
        return False

    # ------------------------------------------------------------ bus input

    def _on_devices(self, payload: Any) -> None:
        origin = getattr(payload, "origin", None)
        source, infos = payload
        self.merge_devices(source, infos, origin=origin)

    def _on_avail(self, payload: Any) -> None:
        origin = getattr(payload, "origin", None)
        did, online, source = payload
        rec = self._devices.get(did)
        if rec is None:
            return
        if self._set_avail(rec, source, bool(online), origin=origin):
            for cb in self._device_listeners:
                try:
                    cb(rec.info, False)
                except Exception:
                    _LOG.exception("device listener failed")

    def _on_prop(self, pv: Any) -> None:
        if type(pv) is not PropValue and not isinstance(pv, PropValue):
            return
        key = pv.key
        if key in self._bridging:
            self._store(pv)
            return
        if key.siid == _VIRTUAL_SENSOR_SIID:
            if self._store(pv):
                self._bridge_virtual_prop(pv, key.piid)
            return
        if _is_ble_source(pv.source):
            vpiid = _BLE_TO_VIRTUAL_PIID.get((key.siid, key.piid))
            if vpiid is not None:
                spec = self._dev_specs.get(key.did)
                if spec is None:
                    self._store(pv)
                    return
                if pv.code != 0:
                    if spec.prop(key.siid, key.piid) is not None:
                        self._store(pv)
                    return
                ble_adapter_val = (
                    isinstance(pv.value, bool)
                    if vpiid in (5, 6)
                    else (isinstance(pv.value, (int, float)) and not isinstance(pv.value, bool))
                )
                if ble_adapter_val:
                    hit = self._virtual_target(spec, vpiid)
                    if hit is not None:
                        if (hit[0], hit[1]) == (key.siid, key.piid):
                            self._store(pv)
                        else:
                            self._bridge_virtual_prop(pv, vpiid)
                        return
                    p = spec.prop(key.siid, key.piid)
                    if p is not None and (p.format != "bool" or isinstance(pv.value, bool)):
                        self._store(pv)
                    return
        self._store(pv)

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
        hit = self._virtual_target(spec, pv.key.piid if vpiid is None else vpiid)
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
                if hit is None or (hit[0], hit[1]) != (vk.siid, vk.piid):
                    self._state.pop(vk, None)
                    dmap.pop((vk.siid, vk.piid), None)
                    if hit is None:
                        continue
                elif (hit[0], hit[1]) == (vk.siid, vk.piid):
                    continue
            self._bridge_virtual_prop(pv, vpiid)

    def _store(self, pv: PropValue, *, kind: str = "push") -> bool:
        if pv.code != 0:
            return False
        key = pv.key
        k3 = (key.did, key.siid, key.piid)
        if kind == "read":
            w_ts = self._write_ts.get(k3)
            if w_ts is not None and (time.monotonic() - w_ts) < 2.5:
                return False
        cur = self._state.get(key)
        if cur is not None and cur.ts > pv.ts:
            return False  # out of order: keep the newer value
        val = pv.value
        spec = self._dev_specs.get(key.did)
        if spec is not None:
            svc = spec.services.get(key.siid)
            p = svc.properties.get(key.piid) if svc is not None else None
            if p is not None:
                fmt = p.format
                if not p.transform and (
                    (fmt == "bool" and type(val) is bool)
                    or (fmt == "string" and type(val) is str)
                    or (fmt in INT_FORMATS and type(val) is int and -9007199254740992 < val < 9007199254740992)
                    or (fmt == "float" and type(val) is float and math.isfinite(val))
                ):
                    decoded = val
                else:
                    decoded = decode_value(p, val)
                if type(decoded) is not type(val) or (decoded is not val and decoded != val):
                    # copy: the same object reaches every bus subscriber (R1 H1)
                    if type(pv) is PropValue:
                        pv = PropValue(key=key, value=decoded, code=0, ts=pv.ts, source=pv.source)
                    else:
                        pv = dataclasses.replace(pv, value=decoded)
                    val = decoded
        self._state[key] = pv
        if kind == "push":
            prev_p = self._push_ts.get(k3)
            if prev_p is None or pv.ts > prev_p:
                self._push_ts[k3] = pv.ts
        dmap = self._did_values.get(key.did)
        if dmap is None:
            dmap = self._did_values[key.did] = {}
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
        # one resolve per did even when many batches ask at once (R1 H2)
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
            info.urn = spec.type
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
        spec = await self.ensure_spec(did)
        if spec is None:
            return []
        info = self.device(did)
        if self.overrides is None:
            from unihome.core.customizes.store import _shipped

            if _shipped.cache_info().currsize == 0:
                await asyncio.to_thread(_shipped)
        return build_entities(spec, info.model if info else "", self.overrides)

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
                specs_by_did: dict[str, DeviceSpec | None] = {}
                for k in need:
                    if k.did not in specs_by_did:
                        specs_by_did[k.did] = await self.ensure_spec(k.did)
                    spec = specs_by_did[k.did]
                    p = spec.prop(k.siid, k.piid) if spec else None
                    if p is not None:
                        check_readable(p)
            for pv in await self.router.get_props(need):
                self._store(pv, kind="read")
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
        out: list[PropValue] = []
        for (siid, piid), v in values.items():
            if spec is not None:
                p = spec.prop(siid, piid)
                if p is None:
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
        for r in res:
            if r.key not in sent:
                continue
            k3 = (r.key.did, r.key.siid, r.key.piid)
            if r.code == 0:
                self._write_ts[k3] = now
                val = r.value if r.value is not None else sent[r.key].value
                self._store(PropValue(key=r.key, value=val, source=r.source, ts=now), kind="write")
            elif r.code == 1:
                self._write_ts[k3] = now
                p_ts = self._push_ts.get(k3)
                if p_ts is None or p_ts < t0:
                    self._store(
                        PropValue(key=r.key, value=sent[r.key].value, source=r.source, ts=now),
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
        batches = [keys[i:i + size] for i in range(0, len(keys), size)]
        out: list[PropValue] = []
        for b in batches:
            out.extend(await self.get_props(b))
        return out


class HubError(Exception):
    """Control call completed but the device reported failure."""


__all__ = ["Hub", "HubError", "DeviceRecord", "Router", "is_placeholder_model", "is_placeholder_name"]
