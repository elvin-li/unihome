"""Hub: device registry, state cache and spec-checked control on top of a router.

``router`` is duck typed: any object with

* ``async get_props(keys: Iterable[PropKey]) -> list[PropValue]``
* ``async set_props(values: Iterable[PropValue]) -> list[PropValue]``
* ``async call_action(call: ActionCall) -> dict``

(``unihome.router.TransportRouter`` in production, fakes in tests).
"""
from __future__ import annotations

import dataclasses

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.entities import EntityDesc, Overrides, build_entities
from unihome.core.spec import DeviceSpec, SpecError, SpecLoader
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


_PLACEHOLDER_MODEL_PREFIXES = (
    "miot.ble",
    "miot.mesh",
    "xiaomi.pdid.",
    "xiaomi.ble.",
    "xiaomi.mesh.",
)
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
    availability: dict[TransportKind | None, bool] = field(default_factory=dict)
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
        self._state: dict[PropKey, PropValue] = {}
        self._spec_tasks: dict[str, asyncio.Future] = {}
        self._dev_specs: dict[str, DeviceSpec] = {}
        self._virtual_index: dict[int, dict[int, tuple[int, int, Any]]] = {}
        self.spec_errors: dict[str, str] = {}      # did -> why its spec could not be resolved
        self._device_listeners: list[Callable[[DeviceInfo, bool], None]] = []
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

    async def __aenter__(self) -> Hub:
        self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.stop()

    # ------------------------------------------------------------- registry

    def on_device(self, cb: Callable[[DeviceInfo, bool], None]) -> Callable[[], None]:
        """``cb(info, is_new)`` after a device is added or changed."""
        self._device_listeners.append(cb)

        def _unsub() -> None:
            if cb in self._device_listeners:
                self._device_listeners.remove(cb)

        return _unsub

    @property
    def devices(self) -> dict[str, DeviceInfo]:
        return {did: r.info for did, r in self._devices.items()}

    def device(self, did: str) -> DeviceInfo | None:
        r = self._devices.get(did)
        return r.info if r else None

    def sources(self, did: str) -> set[TransportKind]:
        r = self._devices.get(did)
        return set(r.sources) if r else set()

    def children(self, parent_did: str) -> list[DeviceInfo]:
        return [r.info for r in self._devices.values() if r.info.parent_did == parent_did]

    def merge_devices(self, source: TransportKind | None, infos: Iterable[DeviceInfo]) -> None:
        for info in infos:
            if not info.did:
                continue
            is_new, changed = self._merge_one(source, info)
            if changed:
                for cb in tuple(self._device_listeners):
                    try:
                        cb(self._devices[info.did].info, is_new)
                    except Exception:
                        _LOG.exception("device listener failed")

    def _merge_one(self, source: TransportKind | None, new: DeviceInfo) -> tuple[bool, bool]:
        rank = _rank(source)
        rec = self._devices.get(new.did)
        if rec is None:
            info = DeviceInfo(did=new.did, model=new.model)
            rec = DeviceRecord(info=info)
            self._devices[new.did] = rec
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
            changed |= self._set_avail(rec, source, new.online)
        return is_new, changed

    def _set_avail(self, rec: DeviceRecord, source: TransportKind | None, online: bool) -> bool:
        rec.availability[source] = online
        merged = any(rec.availability.values())
        if rec.info.online != merged:
            rec.info.online = merged
            return True
        return False

    # ------------------------------------------------------------ bus input

    def _on_devices(self, payload: Any) -> None:
        source, infos = payload
        self.merge_devices(source, infos)

    def _on_avail(self, payload: Any) -> None:
        did, online, source = payload
        rec = self._devices.get(did)
        if rec is None:
            return
        if self._set_avail(rec, source, bool(online)):
            for cb in tuple(self._device_listeners):
                try:
                    cb(rec.info, False)
                except Exception:
                    _LOG.exception("device listener failed")

    def _on_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue):
            stored = self._store(pv)
            if stored and pv.key.siid == _VIRTUAL_SENSOR_SIID:
                self._bridge_virtual_prop(pv)

    def _virtual_target(self, spec: DeviceSpec, vpiid: int) -> tuple[int, int, Any] | None:
        sid = id(spec)
        idx = self._virtual_index.get(sid)
        if idx is None:
            if len(self._virtual_index) >= 512:
                self._virtual_index.clear()
            by_name: dict[str, Any] = {}
            for p in spec.iter_props():
                if (p.readable or p.notifiable) and p.name not in by_name:
                    by_name[p.name] = p
            idx = {}
            for k, names in _VIRTUAL_PROP_NAMES.items():
                for want in names:
                    p = by_name.get(want)
                    if p is not None:
                        idx[k] = (p.siid, p.piid, p)
                        break
            self._virtual_index[sid] = idx
        return idx.get(vpiid)

    def _bridge_virtual_prop(self, pv: PropValue) -> None:
        spec = self._dev_specs.get(pv.key.did)
        if spec is None:
            return
        hit = self._virtual_target(spec, pv.key.piid)
        if hit is None:
            return
        siid, piid, prop = hit
        val = pv.value
        if isinstance(val, bool) and not prop.is_bool and prop.is_numeric:
            val = int(val)
        elif isinstance(val, int) and not isinstance(val, bool) and prop.is_bool:
            val = bool(val)
        bridged = PropValue(
            key=PropKey(pv.key.did, siid, piid),
            value=val,
            code=0,
            ts=pv.ts,
            source=pv.source,
        )
        self.bus.publish(topics.PROP, bridged)

    def _replay_virtual_props(self, did: str) -> None:
        vprops = [
            pv for k, pv in list(self._state.items())
            if k.did == did and k.siid == _VIRTUAL_SENSOR_SIID and pv.code == 0
        ]
        for pv in vprops:
            self._bridge_virtual_prop(pv)

    def _store(self, pv: PropValue) -> bool:
        if pv.code != 0:
            return False
        cur = self._state.get(pv.key)
        if cur is not None and cur.ts > pv.ts:
            return False  # out of order: keep the newer value
        spec = self._dev_specs.get(pv.key.did)
        if spec is not None:
            p = spec.prop(pv.key.siid, pv.key.piid)
            if p is not None:
                # copy: the same object reaches every bus subscriber (R1 H1)
                pv = dataclasses.replace(pv, value=decode_value(p, pv.value))
        self._state[pv.key] = pv
        return True

    # ---------------------------------------------------------------- state

    def cached(self, key: PropKey) -> PropValue | None:
        return self._state.get(key)

    def state(self, did: str) -> dict[tuple[int, int], Any]:
        return {(k.siid, k.piid): v.value for k, v in self._state.items() if k.did == did}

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
        return spec

    def set_spec(self, did: str, spec: DeviceSpec) -> None:
        self._dev_specs[did] = spec
        self.spec_errors.pop(did, None)
        self._replay_virtual_props(did)

    def spec_for(self, did: str) -> DeviceSpec | None:
        return self._dev_specs.get(did)

    async def entities(self, did: str) -> list[EntityDesc]:
        spec = await self.ensure_spec(did)
        if spec is None:
            return []
        info = self.device(did)
        return build_entities(spec, info.model if info else "", self.overrides)

    # -------------------------------------------------------------- control

    async def get_props(
        self, keys: Iterable[PropKey], *, max_age: float | None = None
    ) -> list[PropValue]:
        """Read props. With ``max_age`` fresh enough cache entries skip the router."""
        keys = list(keys)
        now = time.monotonic()
        result: dict[PropKey, PropValue] = {}
        need: list[PropKey] = []
        for k in keys:
            cur = self._state.get(k)
            if max_age is not None and cur is not None and now - cur.ts <= max_age:
                result[k] = cur
            else:
                need.append(k)
        if need:
            if self.validate:
                for k in need:
                    spec = await self.ensure_spec(k.did)
                    p = spec.prop(k.siid, k.piid) if spec else None
                    if p is not None:
                        check_readable(p)
            for pv in await self.router.get_props(need):
                self._store(pv)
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
        res = await self.router.set_props(out)
        sent = {pv.key: pv for pv in out}
        for r in res:
            if is_write_ok(r.code) and r.key in sent:
                # optimistic: the device accepted the write (0=done, 1=async accepted)
                self._store(PropValue(key=r.key, value=sent[r.key].value, source=r.source))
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

    async def refresh(self, did: str, *, concurrency_keys: int = 16) -> list[PropValue]:
        """Read every readable prop of a device, in batches of ``concurrency_keys``."""
        spec = await self.ensure_spec(did)
        if spec is None:
            return []
        keys = [PropKey(did, p.siid, p.piid) for p in spec.iter_props() if p.readable]
        batches = [keys[i:i + concurrency_keys] for i in range(0, len(keys), concurrency_keys)]
        results = await asyncio.gather(*(self.get_props(b) for b in batches))
        return [pv for batch in results for pv in batch]


class HubError(Exception):
    """Control call completed but the device reported failure."""


__all__ = ["Hub", "HubError", "DeviceRecord", "Router", "is_placeholder_model", "is_placeholder_name"]
