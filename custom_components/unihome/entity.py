"""Base entity and the per-entry entity manager (push model, no coordinator)."""
from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from typing import TYPE_CHECKING, Any, TypeVar

from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, PLATFORMS
from .stack_adapter import kind_str

if TYPE_CHECKING:
    from .runtime import UniHomeRuntime

_LOG = logging.getLogger(__name__)

EntityFactory = Callable[["UniHomeRuntime", Any, Any, bool], Entity]
_V = TypeVar("_V")

SPEC_MISSING_KEY = "spec_missing"


def spec_missing_desc() -> Any:
    """Diagnostic sensor for a device whose spec could not be fetched (backlog P1-10).

    The device keeps its HA device entry and availability; this entity says why it has no
    other entities and carries the model and urn a user needs for a report.
    """
    from unihome.core.entities import EntityDesc, Platform

    return EntityDesc(platform=Platform.SENSOR, key=SPEC_MISSING_KEY, name="Spec missing", siid=0,
                      options={"diagnostic": SPEC_MISSING_KEY})


def first_keyword(description: str, table: tuple[tuple[tuple[str, ...], _V], ...]) -> _V | None:
    """Value of the first ``(words, value)`` row with a word inside ``description`` (any case)."""
    d = description.lower()
    for words, value in table:
        if any(w in d for w in words):
            return value
    return None


def role_ref(desc: Any, role: str) -> tuple[int, int] | None:
    r = (getattr(desc, "props", None) or {}).get(role)
    if r is None:
        return None
    return int(r.siid), int(r.piid)


@lru_cache(maxsize=1024)
def _shared_refs(refs: tuple[tuple[int, int], ...]) -> tuple[frozenset[tuple[int, int]], tuple[tuple[int, int], ...]]:
    """One ``(frozenset, tuple)`` per distinct sorted ref tuple: devices of one model share them."""
    return frozenset(refs), refs


def coerce_device_class(enum_cls: Any, raw: Any) -> Any:
    """Convert a raw device_class string to *enum_cls*, returning None if unknown."""
    if not raw:
        return None
    try:
        return enum_cls(raw)
    except ValueError:
        return None


def _map_get(mapping: Mapping[Any, Any], key: Any, default: Any = None) -> Any:
    """Lookup *key* in *mapping* with int/str key fallback for JSON-deserialized dicts."""
    if key in mapping:
        return mapping[key]
    if not isinstance(key, bool) and isinstance(key, (int, float)):
        s = str(key)
        if s in mapping:
            return mapping[s]
    elif isinstance(key, str):
        try:
            ik = int(key)
            if ik in mapping:
                return mapping[ik]
        except ValueError:
            pass
    return default


def _value_matches(a: Any, b: Any) -> bool:
    """Compare option values, allowing int/str equality from JSON-deserialized dicts."""
    if a == b:
        return True
    if a is None or b is None or isinstance(a, bool) or isinstance(b, bool):
        return False
    if isinstance(a, (int, str)) and isinstance(b, (int, str)):
        return str(a) == str(b)
    return False


def _disambiguate_labels(pairs: list[tuple[Any, str]]) -> list[tuple[Any, str]]:
    """Ensure option labels are non-empty and unique by appending ``(value)`` on collisions."""
    if not pairs:
        return pairs
    cleaned = [(v, (lbl.strip() if isinstance(lbl, str) else str(lbl).strip()) or str(v)) for v, lbl in pairs]
    counts: dict[str, int] = {}
    for _, lbl in cleaned:
        k = lbl.lower()
        counts[k] = counts.get(k, 0) + 1
    if all(c == 1 for c in counts.values()):
        return cleaned
    used: set[str] = set()
    out: list[tuple[Any, str]] = []
    for v, lbl in cleaned:
        if counts[lbl.lower()] > 1:
            cand = f"{lbl} ({v})"
            while cand.lower() in used:
                cand = f"{cand}*"
            lbl = cand
        used.add(lbl.lower())
        out.append((v, lbl))
    return out


LINK_STATS = ("last_seen", "path", "latency", "failed")


def link_descs(info: Any) -> list[Any]:
    """Diagnostic link statistics for one device (option ``link_stats``)."""
    from unihome.core.entities import EntityDesc, Platform

    names = {"last_seen": "Last seen", "path": "Active path", "latency": "Path latency",
             "failed": "Failed requests", "rssi": "Signal strength"}
    stats = list(LINK_STATS)
    if isinstance((getattr(info, "extra", None) or {}).get("rssi"), (int, float)):
        stats.append("rssi")
    return [EntityDesc(platform=Platform.SENSOR, key=f"link_{k}", name=names[k], siid=0,
                       options={"diagnostic": "link", "stat": k}) for k in stats]


def _normalize_split_names(info: Any) -> dict[int, str]:
    raw = (getattr(info, "extra", None) or {}).get("split_names") if info is not None else None
    if not isinstance(raw, Mapping) or not raw:
        return {}
    return {
        int(k): v.strip()
        for k, v in raw.items()
        if isinstance(k, (int, str)) and str(k).isdigit() and isinstance(v, str) and v.strip()
    }


def _apply_split_names(info: Any, descs: list[Any]) -> list[Any]:
    """Rename multi-gang primary switch/light entities using Mi Home per-key ``split_names``."""
    splits = _normalize_split_names(info)
    if not splits:
        return descs
    dev_name = (getattr(info, "name", None) or "").strip()
    out: list[Any] = []
    for d in descs:
        if (
            bool(getattr(d, "primary", False))
            and kind_str(d.platform) in ("switch", "light")
            and getattr(d, "siid", 0) in splits
        ):
            custom = splits[d.siid]
            if custom and custom != dev_name:
                d = copy.copy(d)
                d.name = custom
                d.options = {**(getattr(d, "options", None) or {}), "split_name": True}
        out.append(d)
    return out


class UniHomeEntity(Entity):
    """One HA entity backed by one core ``EntityDesc``."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _refs: frozenset[tuple[int, int]] = frozenset()
    _sorted_refs: tuple[tuple[int, int], ...] = ()
    _last_snap: tuple[bool, tuple[tuple[type, Any], ...]] | None = None

    def __init__(self, rt: UniHomeRuntime, info: Any, desc: Any, use_device_name: bool = False) -> None:
        self.rt = rt
        self.did: str = info.did
        self.desc = desc
        self._attr_unique_id = f"{info.did}_{desc.key}"
        self._attr_name = None if use_device_name else desc.name
        shared = getattr(getattr(rt, "manager", None), "device_info_for", None)
        self._attr_device_info = shared(info) if callable(shared) else rt.device_info(info)
        self._attr_entity_registry_enabled_default = not getattr(desc, "disabled", False)
        opts = getattr(desc, "options", None) or {}
        icon = opts.get("icon")
        if isinstance(icon, str) and icon.strip():
            self._attr_icon = icon.strip()
        cat = opts.get("entity_category")
        if cat == "config" and kind_str(getattr(desc, "platform", "")) in ("sensor", "binary_sensor", "event"):
            cat = "diagnostic"
        if cat in ("config", "diagnostic"):
            try:
                from homeassistant.const import EntityCategory

                self._attr_entity_category = EntityCategory(cat)
            except Exception:
                pass
        refs = {role_ref(desc, r) for r in (desc.props or {})}
        refs.discard(None)
        self._refs, self._sorted_refs = _shared_refs(tuple(sorted(refs)))
        self._last_snap = None

    # Optimistic write feedback (R12 hub2): (siid, piid) -> (value shown, owner token) while
    # a write is in flight. The state shows the new value at once; the write's own result
    # (and the hub's push echo) then lands in the cache and the overlay entry goes away.
    _optimistic: dict[tuple[int, int], tuple[Any, object]] | None = None

    def _value(self, siid: int, piid: int) -> Any:
        opt = self._optimistic
        if opt:
            hit = opt.get((siid, piid))
            if hit is not None:
                return hit[0]
        return self.rt.value(self.did, siid, piid)

    def _state_snapshot(self) -> tuple[bool, tuple[tuple[type, Any], ...]]:
        srefs = self._sorted_refs
        if not srefs:
            return (self.available, ())
        if not self._optimistic:
            val_fn = self.rt.value
            did = self.did
            if len(srefs) == 1:
                r0 = srefs[0]
                v0 = val_fn(did, r0[0], r0[1])
                return (self.available, ((type(v0), v0),))
            vals = tuple((type(v), v) for s, p in srefs for v in (val_fn(did, s, p),))
            return (self.available, vals)
        vals = tuple((type(v), v) for s, p in srefs for v in (self._value(s, p),))
        return (self.available, vals)

    def _unchanged_or_update(self) -> bool:
        """Fast path when ``_last_snap`` exists, ``_sorted_refs`` is non-empty, and ``_optimistic`` is None.
        Returns True if state is unchanged (caller skips write); otherwise updates ``_last_snap`` and returns False."""
        last = self._last_snap
        if last is None:
            self._last_snap = self._state_snapshot()
            return False
        avail = self.available
        srefs = self._sorted_refs
        val_fn = self.rt.value
        did = self.did
        if len(srefs) == 1:
            r0 = srefs[0]
            v0 = val_fn(did, r0[0], r0[1])
            lv0 = last[1][0]
            if avail == last[0] and type(v0) is lv0[0] and (v0 is lv0[1] or v0 == lv0[1]):
                return True
            self._last_snap = (avail, ((type(v0), v0),))
            return False
        if avail != last[0]:
            self._last_snap = (avail, tuple((type(v), v) for s, p in srefs for v in (val_fn(did, s, p),)))
            return False
        lvals = last[1]
        for i, (s, p) in enumerate(srefs):
            v = val_fn(did, s, p)
            lv = lvals[i]
            if type(v) is not lv[0] or (v is not lv[1] and v != lv[1]):
                rest = tuple((type(rv), rv) for rs, rp in srefs[i + 1:] for rv in (val_fn(did, rs, rp),))
                self._last_snap = (avail, (*lvals[:i], (type(v), v), *rest))
                return False
        return True

    # ---- push

    async def async_added_to_hass(self) -> None:
        self._last_snap = self._state_snapshot()
        self.async_on_remove(self.rt.subscribe(self.did, self._on_push))

    def async_write_ha_state(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        super().async_write_ha_state()

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind == "prop" and payload is not None:
            if payload not in self._refs:
                return
            if not self._optimistic:
                if self._unchanged_or_update():
                    return
                self.async_write_ha_state()
                return
        elif kind == "event":
            if self._handle_event(payload):
                self.async_write_ha_state()
            return
        elif kind == "avail" and not self._sorted_refs:
            avail = self.available
            if self._last_snap is not None and avail == self._last_snap[0]:
                return
            self._last_snap = (avail, ())
            self.async_write_ha_state()
            return
        elif kind in ("avail", "device", "prop") and self._sorted_refs and not self._optimistic:
            if self._unchanged_or_update():
                return
            self.async_write_ha_state()
            return
        snap = self._state_snapshot()
        # Forced full refresh (kind == "display") and ref-less diagnostic entities always write;
        # prop/avail/device pushes skip no-op writes.
        if kind in ("avail", "device", "prop") and self._sorted_refs:
            if self._last_snap is not None and snap == self._last_snap:
                return
        elif kind in ("avail", "device", "prop") and not self._sorted_refs:
            if self._last_snap is not None and snap == self._last_snap:
                return
        self._last_snap = snap
        self.async_write_ha_state()

    def _handle_event(self, ev: Any) -> bool:
        return False

    @property
    def available(self) -> bool:
        return self.rt.available(self.did)

    # ---- helpers

    @property
    def desc_opts(self) -> dict[str, Any]:
        return getattr(self.desc, "options", None) or {}

    def has(self, role: str) -> bool:
        return role_ref(self.desc, role) is not None

    def pv(self, role: str = "value") -> Any:
        ref = role_ref(self.desc, role)
        if ref is None:
            return None
        return self._value(*ref)

    def pv_bool(self, role: str = "value") -> bool | None:
        v = self.pv(role)
        return None if v is None else bool(v)

    def pv_float(self, role: str = "value") -> float | None:
        v = self.pv(role)
        return None if v is None else float(v)

    def pv_describe(self, role: str = "value") -> str | None:
        v = self.pv(role)
        return None if v is None else self.describe(role, v)

    def vlist_descriptions(self, role: str = "value") -> list[str]:
        return [d for _, d in self.vlist(role)]

    def init_temperature_range(self, entity_cls: Any, desc: Any, *, with_step: bool = False) -> None:
        """Configure HA temperature unit and optional min/max/step from *desc*."""
        from homeassistant.const import UnitOfTemperature

        unit = UnitOfTemperature.FAHRENHEIT if desc.unit == "°F" else UnitOfTemperature.CELSIUS
        if hasattr(entity_cls, "_attr_native_temperature_unit") or hasattr(entity_cls, "native_temperature_unit"):
            self._attr_native_temperature_unit = unit
        else:
            self._attr_temperature_unit = unit
        tr = self.desc_opts.get("temp_range")
        if tr:
            self._attr_min_temp, self._attr_max_temp = float(tr[0]), float(tr[1])
            if with_step and len(tr) > 2 and tr[2]:
                self._attr_target_temperature_step = float(tr[2])

    async def async_restore_last_value(self, role: str = "value") -> str | None:
        """Return the last persisted HA state string when the cached prop value is None."""
        if self.pv(role) is not None:
            return None
        get_last = getattr(self, "async_get_last_state", None)
        if not callable(get_last):
            return None
        last = await get_last()
        if last is None or last.state in (None, "unknown", "unavailable"):
            return None
        return str(last.state)

    def vlist(self, role: str = "value") -> list[tuple[Any, str]]:
        ref = role_ref(self.desc, role)
        if ref is None:
            return []
        lst = self.rt.value_list(self.did, *ref)
        if lst:
            return lst
        vals = self.desc_opts.get("values")
        if role == "value" and isinstance(vals, Mapping):
            return [(k, str(v)) for k, v in vals.items()]
        return []

    def prange(self, role: str) -> tuple[float, float, float | None] | None:
        """(min, max, step) of a role's spec value range, if the spec has one."""
        ref = role_ref(self.desc, role)
        spec = self.rt.hub.spec_for(self.did) if ref is not None else None
        p = spec.prop(*ref) if spec is not None else None
        r = getattr(p, "value_range", None)
        if r is None:
            return None
        return float(r.min), float(r.max), (float(r.step) if r.step else None)

    # Backlog P0-10: value labels in the user's language (display only; rules use spec text)
    def labels(self, role: str = "value") -> list[tuple[Any, str]]:
        tr = self.desc_opts.get("value_labels") if role == "value" else None
        lst = self.vlist(role)
        if not lst:
            return []
        raw = [(v, str(_map_get(tr, v, d))) for v, d in lst] if isinstance(tr, Mapping) else [(v, str(d)) for v, d in lst]
        return _disambiguate_labels(raw)

    def label_of(self, role: str, value: Any) -> str | None:
        pairs = self.labels(role)
        for v, d in pairs:
            if v == value:
                return d
        for v, d in pairs:
            if _value_matches(v, value):
                return d
        return None

    def lookup_label(self, role: str, label: str) -> Any:
        want = label.strip().lower()
        for v, d in self.labels(role):
            if d.strip().lower() == want:
                return v
        return self.lookup(role, label)

    def describe(self, role: str, value: Any) -> str | None:
        pairs = self.vlist(role)
        for v, d in pairs:
            if v == value:
                return d
        for v, d in pairs:
            if _value_matches(v, value):
                return d
        return None

    def lookup(self, role: str, description: str) -> Any:
        want = description.strip().lower()
        for v, d in self.vlist(role):
            if d.strip().lower() == want:
                return v
        raise ValueError(f"{description!r} is not a valid option")

    def _coerce_for_role_write(self, ref: tuple[int, int], value: Any) -> Any:
        spec_for = getattr(getattr(self.rt, "hub", None), "spec_for", None)
        spec = spec_for(self.did) if callable(spec_for) else None
        p = spec.prop(*ref) if spec is not None else None
        if p is None:
            return value
        try:
            from unihome.core.values import coerce_value

            return coerce_value(p, value, clamp=True)
        except Exception:
            return value

    async def async_set_roles(self, values: Mapping[str, Any]) -> None:
        out: dict[tuple[int, int], Any] = {}
        for role, v in values.items():
            ref = role_ref(self.desc, role)
            if ref is not None:
                out[ref] = self._coerce_for_role_write(ref, v)
        if not out:
            return
        token = self._show_optimistic(out)
        try:
            await self.rt.async_set(self.did, out)
        finally:
            # success: the cache has the written value now; failure: back to what the
            # device has (the error still reaches the caller)
            self._end_optimistic(token)

    def _shown(self, ref: tuple[int, int], value: Any) -> Any:
        """``value`` as the cache would hold it after the write (same type and units)."""
        spec_for = getattr(getattr(self.rt, "hub", None), "spec_for", None)
        spec = spec_for(self.did) if callable(spec_for) else None
        p = spec.prop(*ref) if spec is not None else None
        if p is None or not getattr(p, "readable", True):
            return value
        try:
            from unihome.core.values import decode_value

            return decode_value(p, self._coerce_for_role_write(ref, value))
        except Exception:
            return value

    def _show_optimistic(self, out: Mapping[tuple[int, int], Any]) -> object:
        token = object()
        opt = dict(self._optimistic or {})
        for ref, v in out.items():
            if ref in self._refs:
                opt[ref] = (self._shown(ref, v), token)
        self._optimistic = opt
        self._write_now()
        return token

    def _end_optimistic(self, token: object) -> None:
        opt = self._optimistic
        if not opt:
            return
        left = {ref: hit for ref, hit in opt.items() if hit[1] is not token}
        if len(left) == len(opt):
            return
        self._optimistic = left or None
        self._write_now()

    def _write_now(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        snap = self._state_snapshot()
        if self._last_snap is not None and snap == self._last_snap:
            return
        self._last_snap = snap
        self.async_write_ha_state()

    async def async_run_action(self, role: str, params: Iterable[Any] = ()) -> Any:
        ref = (getattr(self.desc, "actions", None) or {}).get(role)
        if ref is None:
            return None
        return await self.rt.async_action(self.did, int(ref.siid), int(ref.aiid), tuple(params))

    def has_action(self, role: str) -> bool:
        return role in (getattr(self.desc, "actions", None) or {})


class EntityManager:
    """Turns hub devices into entities, adding new ones as devices appear."""

    def __init__(self, rt: UniHomeRuntime) -> None:
        self.rt = rt
        self._adders: dict[str, tuple[Callable[[list[Entity]], None], EntityFactory]] = {}
        # descriptions waiting for their platform module to be set up
        self._pending: dict[str, list[tuple[Any, Any, bool]]] = {}
        self.known: set[str] = set()
        self.by_device: dict[str, int] = {}
        self.descs: dict[str, list[Any]] = {}        # did -> descriptions with an entity
        self.objects: dict[str, Entity] = {}         # unique id -> entity object
        # did -> the inputs of the last complete build; a repeat call with the same inputs adds nothing
        self._built: dict[str, tuple[Any, ...]] = {}
        self._dinfo: dict[str, Any] | None = None    # device info shared while one device's entities are made

    @contextmanager
    def _one_device(self) -> Iterator[None]:
        """Entities made inside share one DeviceInfo per device (same content, one object)."""
        outer = self._dinfo
        if outer is None:
            self._dinfo = {}
        try:
            yield
        finally:
            if outer is None:
                self._dinfo = None

    def device_info_for(self, info: Any) -> Any:
        cache = self._dinfo
        if cache is None:
            return self.rt.device_info(info)
        got = cache.get(info.did)
        if got is None:
            got = cache[info.did] = self.rt.device_info(info)
        return got

    def forget(self, did: str) -> list[Entity]:
        """Drop everything known about ``did``; returns its live entity objects."""
        descs = self.descs.pop(did, [])
        self.by_device.pop(did, None)
        self._built.pop(did, None)
        ents = []
        for d in descs:
            uid = f"{did}_{d.key}"
            self.known.discard(uid)
            ent = self.objects.pop(uid, None)
            if ent is not None:
                ents.append(ent)
        for platform, items in list(self._pending.items()):
            kept = [p for p in items if getattr(p[0][1], "did", None) != did]
            if kept:
                self._pending[platform] = kept
            else:
                self._pending.pop(platform, None)
        return ents

    def entity_rows(self, did: str, *, _ent_reg: Any = None) -> list[dict[str, Any]]:
        """Panel rows: the core description plus HA ``entity_id`` and safe MIoT metadata."""
        reg = _ent_reg
        if reg is None:
            try:
                from homeassistant.helpers import entity_registry as er

                hass = getattr(self.rt, "hass", None)
                if hass is not None:
                    reg = er.async_get(hass)
            except Exception:
                reg = None
        use_reg = reg is not None and (
            not isinstance(getattr(reg, "entities", None), Mapping)
            or bool(reg.entities)
            or "async_get_entity_id" in getattr(reg, "__dict__", {})
            or "async_get" in getattr(reg, "__dict__", {})
        )
        spec = None
        try:
            spec = self.rt.hub.spec_for(did)
        except Exception:
            spec = None

        out = []
        for d in self.descs.get(did, ()):
            uid = f"{did}_{d.key}"
            ent = self.objects.get(uid)
            opts = getattr(d, "options", None) or {}
            platform = "sensor" if opts.get("binary_text") else kind_str(d.platform)
            eid = getattr(ent, "entity_id", None) if ent is not None else None
            disabled = bool(getattr(d, "disabled", False))
            if use_reg:
                try:
                    reg_eid = eid or reg.async_get_entity_id(platform, DOMAIN, uid)
                    if reg_eid:
                        eid = reg_eid
                        reg_entry = reg.async_get(reg_eid)
                        if reg_entry is not None and getattr(reg_entry, "disabled_by", None) is not None:
                            disabled = True
                except Exception:
                    pass
            row: dict[str, Any] = {
                "key": d.key,
                "platform": platform,
                "name": d.name,
                "primary": bool(getattr(d, "primary", False)),
                "entity_id": eid,
                "device_class": d.device_class,
                "unit": d.unit,
                "disabled": disabled,
            }
            cat = opts.get("entity_category")
            if cat:
                row["entity_category"] = cat
            disp = self.rt.display_row(did, d)
            if disp is not None:
                row["display"] = disp

            props = getattr(d, "props", None) or {}
            ref = props.get("value") or props.get("on") or next(iter(props.values()), None)
            if ref is not None:
                siid, piid = int(ref.siid), int(ref.piid)
                row["siid"] = siid
                row["piid"] = piid
                if eid is None or disabled:
                    try:
                        val = self.rt.value(did, siid, piid)
                    except Exception:
                        val = None
                    if isinstance(val, (bool, int, float)):
                        row["cur_val"] = val
                lst: list[tuple[Any, str]] = []
                try:
                    lst = list(self.rt.value_list(did, siid, piid) or ())
                except Exception:
                    lst = []
                if not lst and isinstance(opts.get("values"), Mapping):
                    lst = [(k, str(v)) for k, v in opts["values"].items()]
                if lst:
                    vlabels = opts.get("value_labels")
                    pairs = [
                        (
                            v,
                            str(_map_get(vlabels, v, lbl)) if isinstance(vlabels, Mapping) else str(lbl),
                        )
                        for v, lbl in lst[:50]
                        if isinstance(v, (str, int, float, bool))
                    ]
                    choices = [{"v": v, "l": text} for v, text in _disambiguate_labels(pairs)]
                    if choices:
                        row["choices"] = choices
                if platform == "number" and spec is not None:
                    try:
                        prop = spec.prop(siid, piid)
                        vr = getattr(prop, "value_range", None) if prop is not None else None
                        if vr is not None:
                            row["vrange"] = [float(vr.min), float(vr.max), float(vr.step) if getattr(vr, "step", None) else 1.0]
                    except Exception:
                        pass

            actions = getattr(d, "actions", None) or {}
            aref = actions.get("press") or next(iter(actions.values()), None)
            if aref is not None and ("siid" not in row or platform == "button"):
                row["siid"] = int(aref.siid)
                row["aiid"] = int(aref.aiid)

            out.append(row)
        return out

    async def _descriptions(self, did: str) -> list[Any]:
        descs = await self.rt.localize(did, await self._raw_descriptions(did))
        descs = _apply_split_names(self.rt.hub.device(did), descs)
        return self.rt.apply_display(did, descs)

    async def _raw_descriptions(self, did: str) -> list[Any]:
        if getattr(self.rt.hub, "overrides", None) is None:
            from unihome.core.customizes.store import _shipped

            if _shipped.cache_info().currsize == 0:
                exec_job = getattr(self.rt.hass, "async_add_executor_job", None)
                if callable(exec_job):
                    await exec_job(_shipped)
                else:
                    import asyncio

                    await asyncio.to_thread(_shipped)
        if self.rt.option("hide_non_standard", True):
            descs = list(await self.rt.hub.entities(did))
        else:
            # show vendor-namespace entities too: same rules, nothing disabled for being non-standard
            await self.rt.hub.ensure_spec(did)
            spec = self.rt.hub.spec_for(did)
            if spec is None:
                descs = []
            else:
                from unihome.core.entities import build_entities

                info = self.rt.hub.device(did)
                descs = list(build_entities(spec, info.model if info else "",
                                            getattr(self.rt.hub, "overrides", None),
                                            hide_non_standard=False))
        info = self.rt.hub.device(did)
        if info is not None:
            from unihome.core.entities import Platform, ir_remote_desc, is_ir_remote_model
            from unihome.transports.gateway_root.converters.mgl03 import is_mgl03, mgl03_entities

            if is_ir_remote_model(info.model) and not any(d.platform == Platform.REMOTE for d in descs):
                descs.insert(0, ir_remote_desc(info.name or "IR Remote"))
            if is_mgl03(info.model):
                seen_keys = {d.key for d in descs}
                has_alarm = any(d.platform == Platform.ALARM_CONTROL_PANEL for d in descs)
                claimed_props = {
                    (r.siid, r.piid) for d in descs for r in (getattr(d, "props", None) or {}).values()
                }
                for extra in mgl03_entities():
                    if extra.key in seen_keys:
                        continue
                    if extra.platform == Platform.ALARM_CONTROL_PANEL and has_alarm:
                        continue
                    if extra.platform == Platform.SWITCH:
                        ref = extra.props.get("on")
                        if ref is not None and (ref.siid, ref.piid) in claimed_props:
                            continue
                    descs.append(extra)
        return descs

    @callback
    def register(self, platform: str, add: Callable[[list[Entity]], None], factory: EntityFactory) -> None:
        self._adders[platform] = (add, factory)
        pend = self._pending.pop(platform, None)
        if pend:
            with self._one_device():
                ents = [e for e in (self._make(factory, *p) for p in pend) if e is not None]
            for e in ents:
                self.objects[e.unique_id] = e
            if ents:
                add(ents)

    @staticmethod
    def _make(factory: EntityFactory, rt_info: tuple[Any, Any], desc: Any, use_dev: bool) -> Entity | None:
        try:
            return factory(rt_info[0], rt_info[1], desc, use_dev)
        except Exception:
            _LOG.exception("bad entity %s", getattr(desc, "key", "?"))
            return None

    def _build_inputs(self, did: str, info: Any) -> tuple[Any, ...] | None:
        """Everything that decides which entities a build of ``did`` yields (names and other
        text do not: an entity that is already known is never touched again). None while the
        spec is not here yet, so a spec that arrives later still adds its entities."""
        rt = self.rt
        spec = rt.hub.spec_for(did)
        if spec is None:
            return None
        raw = (rt.entry.options or {}).get("display")
        shown = ()
        if isinstance(raw, Mapping) and raw:
            prefix = f"{did}_"
            shown = tuple(sorted((str(k), repr(v)) for k, v in raw.items() if str(k).startswith(prefix)))
        rssi = isinstance((getattr(info, "extra", None) or {}).get("rssi"), (int, float))
        splits_sig = tuple(sorted(_normalize_split_names(info).items()))
        return (spec, getattr(rt.hub, "overrides", None), info.model, rssi, bool(rt.option("hide_non_standard", True)),
                bool(rt.option("link_stats")), shown, splits_sig)

    @staticmethod
    def _same_inputs(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
        # the spec and the customizes are compared by identity: a new object is a new build
        return a[0] is b[0] and a[1] is b[1] and a[2:] == b[2:]

    async def async_add_device(self, did: str) -> int:
        info = self.rt.hub.device(did)
        if info is None or did in self.rt.excluded:
            return 0
        inputs = self._build_inputs(did, info)
        done = self._built.get(did)
        if inputs is not None and done is not None and self._same_inputs(done, inputs):
            return 0       # a second call for the same device (device event plus add_all): nothing new
        try:
            descs = await self._descriptions(did)
        except Exception:
            _LOG.exception("cannot build entities for %s", did)
            return 0
        if not descs and self.rt.hub.spec_for(did) is None:
            # Keep devices whose MIoT spec failed to resolve visible via a diagnostic entity.
            descs = [spec_missing_desc()]
        if self.rt.option("link_stats"):
            descs = list(descs) + link_descs(info)
        by_platform: dict[str, list[Entity]] = {}
        primary_done = False
        added = 0
        with self._one_device():
            for desc in descs:
                platform = kind_str(desc.platform)
                if desc.options.get("binary_text") and platform == "binary_sensor":
                    platform = "sensor"
                if platform not in PLATFORMS:
                    continue  # a platform this HA build has no module for
                uid = f"{did}_{desc.key}"
                if uid in self.known:
                    continue
                is_aux = (getattr(desc, "options", None) or {}).get("entity_category") in ("config", "diagnostic")
                is_prim = bool(getattr(desc, "primary", False)) and not is_aux
                has_split = bool((getattr(desc, "options", None) or {}).get("split_name"))
                use_dev = is_prim and not has_split and not primary_done
                primary_done = primary_done or is_prim
                self.known.add(uid)
                self.descs.setdefault(did, []).append(desc)
                added += 1
                if platform in self._adders:
                    ent = self._make(self._adders[platform][1], (self.rt, info), desc, use_dev)
                    if ent is not None:
                        self.objects[uid] = ent
                        by_platform.setdefault(platform, []).append(ent)
                else:
                    self._pending.setdefault(platform, []).append(((self.rt, info), desc, use_dev))
        for platform, ents in by_platform.items():
            self._adders[platform][0](ents)
        self.by_device[did] = self.by_device.get(did, 0) + added
        after = self._build_inputs(did, info)
        if after is not None and (inputs is None or self._same_inputs(inputs, after)):
            self._built[did] = after             # (inputs that moved during the build are not trusted)
        return added


async def async_setup_platform_entities(hass: Any, entry: Any, async_add_entities: Any,
                                        platform: str, factory: EntityFactory,
                                        *, esphome: bool = False) -> None:
    """Shared ``async_setup_entry`` body of every platform module."""
    rt: UniHomeRuntime = entry.runtime_data
    rt.manager.register(platform, async_add_entities, factory)
    if esphome:
        from .esphome_bridge import async_setup_esphome_entities

        await async_setup_esphome_entities(hass, entry, async_add_entities, platform)
