"""Event platform: MIoT spec events and gateway / BLE actions (button clicks, cube, alarms, ...).

One entity per core ``EntityDesc`` of platform ``event``. Two shapes reach it:

* a spec event (core spec rules): one ``events["event"]`` ref, ``options["event_type"]``;
* a catalog action entity (XG3 Zigbee / BLE / Mesh, see
  ``unihome.transports.gateway_root.converters.semantics``): several refs, the full list in
  ``options["event_types"]`` and the type read from the event itself, either an
  ``{"action": ...}`` argument, the argument ``options["type_arg"]`` (a piid), or the single
  type ``options["event_map"]`` gives the ref.

:func:`event_refs` and :func:`resolve_event_type` are shared with :mod:`.device_trigger`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence, Set as AbstractSet
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.event import EventDeviceClass, EventEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity, coerce_device_class



def event_refs(desc: Any) -> set[tuple[int, int]]:
    return {(int(r.siid), int(r.eiid)) for r in (getattr(desc, "events", None) or {}).values()}


_NA_TYPES = frozenset({"na", "n/a"})


def _is_na_event_type(raw: Any) -> bool:
    if raw is None:
        return True
    s = str(raw).strip()
    return not s or s.lower() in _NA_TYPES


def _urn_event_fallback(desc: Any, opts: Mapping[str, Any]) -> str:
    urn = opts.get("urn") or getattr(desc, "urn", None)
    if urn is not None:
        name = getattr(urn, "name", None)
        if not name and isinstance(urn, str):
            parts = urn.split(":")
            if len(parts) >= 4:
                name = parts[3]
        if name and not _is_na_event_type(name):
            return str(name).strip()
    return str(getattr(desc, "key", None) or "event")


def event_types(desc: Any) -> list[str]:
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    raw_list = opts.get("event_types") or ()
    types = [str(t).strip() for t in raw_list if not _is_na_event_type(t)]
    if not types:
        et = opts.get("event_type")
        types = [str(et).strip() if not _is_na_event_type(et) else _urn_event_fallback(desc, opts)]
    raw_dc = getattr(desc, "device_class", None) or opts.get("device_class")
    dc_str = str(getattr(raw_dc, "value", raw_dc) or "").strip().lower()
    if dc_str == "doorbell" and "ring" not in types:
        types.append("ring")
    return types


_ACTION_ALIASES: dict[str, tuple[str, ...]] = {
    "single": ("click", "press"),
    "double": ("double-click", "double_click"),
    "long": ("long-press", "long_press", "hold", "long_click_press"),
    "hold": ("long-press", "long_press", "long_click_press"),
    "long_release": ("long_press_release", "long-press-release", "release"),
    "long_press_release": ("long_press_release", "long-press-release", "release"),
    "doorbell": ("ring",),
}


def _unwrap_scalar_arg(raw_val: Any) -> Any:
    if isinstance(raw_val, (list, tuple)) and len(raw_val) == 1:
        return raw_val[0]
    return raw_val


def _same_arg_value(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    return isinstance(left, (int, str)) and isinstance(right, (int, str)) and str(left) == str(right)


def _event_arg_value(args: Sequence[Any], piid: Any) -> tuple[bool, Any]:
    for arg in args:
        if isinstance(arg, dict) and _same_arg_value(arg.get("piid"), piid):
            return True, _unwrap_scalar_arg(arg.get("value"))
    return False, None


def _lookup_mapped_event_type(vmap: Mapping[Any, Any], raw_val: Any, ev_types: Sequence[str]) -> str | None:
    val = _unwrap_scalar_arg(raw_val)
    if isinstance(val, bool):
        return None
    mapped_type = vmap.get(val)
    if mapped_type is None and isinstance(val, (int, str)):
        mapped_type = vmap.get(str(val))
        if mapped_type is None and isinstance(val, str) and val.isascii() and val.isdigit():
            mapped_type = vmap.get(int(val))
    return str(mapped_type) if (mapped_type is not None and str(mapped_type) in ev_types) else None


def resolve_event_type(
    desc: Any,
    ev: Any,
    *,
    refs: AbstractSet[tuple[int, int]] | None = None,
    types: Sequence[str] | None = None,
) -> str | None:
    """The HA event type of bus event ``ev`` for entity ``desc``; ``None`` if not ours."""
    eff_refs = event_refs(desc) if refs is None else refs
    ref = (getattr(ev, "siid", None), getattr(ev, "eiid", None))
    if ref not in eff_refs:
        return None
    orig = getattr(ev, "origin", None)
    if isinstance(orig, str) and orig.startswith("ble_bridged:"):
        src_ref, _, _ = orig[12:].partition(":")
        src_siid, _, src_eiid = src_ref.partition(".")
        if src_siid.isdigit() and src_eiid.isdigit() and (int(src_siid), int(src_eiid)) in eff_refs:
            return None
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    ev_types = event_types(desc) if types is None else types
    args = getattr(ev, "args", None) or []
    directional_maps = opts.get("directional_event_maps")
    direction_spec = directional_maps.get(f"{ref[0]}.{ref[1]}") if isinstance(directional_maps, Mapping) else None
    if isinstance(direction_spec, Mapping):
        saw_action, raw_action = _event_arg_value(args, direction_spec.get("action_arg"))
        if saw_action and _same_arg_value(raw_action, direction_spec.get("action_value")):
            saw_position, raw_position = _event_arg_value(args, direction_spec.get("position_arg"))
            position_map = direction_spec.get("position_map")
            if saw_position and isinstance(position_map, Mapping):
                directional_type = _lookup_mapped_event_type(position_map, raw_position, ev_types)
                if directional_type is not None:
                    return directional_type
            fallback = str(direction_spec.get("fallback") or "")
            return fallback if fallback in ev_types else None
    value_map = opts.get("value_map")
    type_arg = opts.get("type_arg")
    if isinstance(value_map, Mapping) and value_map and type_arg is not None:
        saw_type_arg = False
        for a in args:
            if isinstance(a, dict) and a.get("piid") == type_arg and a.get("value") is not None:
                saw_type_arg = True
                return _lookup_mapped_event_type(value_map, a["value"], ev_types)
        if not saw_type_arg and len(args) == 1 and not isinstance(args[0], (dict, list, tuple, bool)):
            return _lookup_mapped_event_type(value_map, args[0], ev_types)
        if saw_type_arg or opts.get("button_index") is None:
            return None
    btn_idx_opt = opts.get("button_index")
    if btn_idx_opt is not None:
        for a in args:
            if isinstance(a, dict) and a.get("button") is not None and a.get("press") is not None:
                try:
                    raw_btn = int(a["button"])
                except (TypeError, ValueError):
                    return None
                if raw_btn + 1 != int(btn_idx_opt):
                    return None
                t = str(a["press"])
                if t in ev_types:
                    return t
                for alias in _ACTION_ALIASES.get(t, ()):
                    if alias in ev_types:
                        return alias
                return None
    for a in args:
        if isinstance(a, dict) and a.get("action") is not None:
            t = str(a["action"])
            if t in ev_types:
                return t
            for alias in _ACTION_ALIASES.get(t, ()):
                if alias in ev_types:
                    return alias
            return None
    event_arg_maps = opts.get("event_arg_maps")
    if isinstance(event_arg_maps, Mapping):
        arg_spec = event_arg_maps.get(f"{ref[0]}.{ref[1]}")
        if isinstance(arg_spec, (tuple, list)) and len(arg_spec) == 2 and isinstance(arg_spec[1], Mapping):
            arg_piid, arg_vmap = arg_spec[0], arg_spec[1]
            for a in args:
                if isinstance(a, dict) and a.get("piid") == arg_piid and a.get("value") is not None:
                    return _lookup_mapped_event_type(arg_vmap, a["value"], ev_types)
            if len(args) == 1 and not isinstance(args[0], (dict, list, tuple, bool)):
                return _lookup_mapped_event_type(arg_vmap, args[0], ev_types)
    if type_arg is not None:
        for a in args:
            if isinstance(a, dict) and a.get("piid") == type_arg and a.get("value") is not None:
                t = str(_unwrap_scalar_arg(a["value"]))
                return t if t in ev_types else None
    mapped = (opts.get("event_map") or {}).get(f"{ref[0]}.{ref[1]}")
    if mapped:
        return str(mapped[0]) if len(mapped) == 1 else None
    return ev_types[0] if len(ev_types) == 1 else None


def resolve_prop_event_type(
    desc: Any,
    pv: Any,
    *,
    types: Sequence[str] | None = None,
) -> str | None:
    """Resolve an event_type from a property update mirroring a multi-button event."""
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    source_props = opts.get("source_props") or ()
    value_map = opts.get("value_map")
    if not source_props or not isinstance(value_map, Mapping):
        return None
    ref = (getattr(pv, "siid", None), getattr(pv, "piid", None))
    if not any(len(sp) == 2 and (int(sp[0]), int(sp[1])) == ref for sp in source_props):
        return None
    val = getattr(pv, "value", None)
    if val is None or isinstance(val, bool):
        return None
    ev_types = event_types(desc) if types is None else types
    mapped_type = value_map.get(val)
    if mapped_type is None:
        mapped_type = value_map.get(str(val))
    return str(mapped_type) if (mapped_type is not None and str(mapped_type) in ev_types) else None


_NAME_ARG_KEYS = ("source_name", "scene_name", "name")
_NAME_PROP_HINTS = ("name", "scene", "source", "virtual-param")


def source_name(ev: Any, spec: Any = None) -> str | None:
    """Resolve the event source name from event arguments or matching spec properties."""
    best: tuple[int, str] | None = None
    for a in getattr(ev, "args", None) or ():
        if not isinstance(a, dict):
            continue
        for k in _NAME_ARG_KEYS:
            v = a.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()[:100]
        v = a.get("value")
        if "piid" not in a or not isinstance(v, str) or not v.strip():
            continue
        p = spec.prop(ev.siid, a["piid"]) if spec is not None else None
        if p is None:
            rank = len(_NAME_PROP_HINTS)          # unknown argument: any text will do
        else:
            pname = str(getattr(p, "name", "") or "").lower()
            rank = next((i for i, h in enumerate(_NAME_PROP_HINTS) if h in pname), None)
            if rank is None:
                continue
        if best is None or rank < best[0]:
            best = (rank, v.strip()[:100])
    return best[1] if best else None


def _set_preserving(attrs: dict[str, Any], key: str, value: Any, piid: Any = None) -> None:
    if key not in attrs:
        attrs[key] = value
        return
    if piid is not None:
        cand = f"{key}_p{piid}"
        if cand not in attrs:
            attrs[cand] = value
            return
        n = 2
        while f"{cand}_{n}" in attrs:
            n += 1
        attrs[f"{cand}_{n}"] = value
        return
    n = 1
    while f"{key}_p{n}" in attrs:
        n += 1
    attrs[f"{key}_p{n}"] = value


def event_attributes(ev: Any, spec: Any = None) -> dict[str, Any]:
    """Attributes of one fired event. The time is when UniHome received it, never a device
    clock (hubs send skewed or future stamps)."""
    args = getattr(ev, "args", None) or []
    attrs: dict[str, Any] = {"arguments": args}
    src = getattr(ev, "source", None)
    if src is not None:
        attrs["source"] = getattr(src, "value", None) or str(src)
    name = source_name(ev, spec)
    if name:
        attrs["source_name"] = name
    attrs["received_at"] = datetime.now(UTC).isoformat(timespec="milliseconds")
    spec_arg_piids: tuple[int, ...] = ()
    if spec is not None:
        svcs = getattr(spec, "services", None)
        svc = svcs.get(getattr(ev, "siid", None)) if isinstance(svcs, Mapping) else None
        ev_obj = svc.events.get(getattr(ev, "eiid", None)) if svc is not None else None
        raw_ev_args = getattr(ev_obj, "arguments", None)
        if isinstance(raw_ev_args, (list, tuple)):
            spec_arg_piids = tuple(int(p) for p in raw_ev_args if isinstance(p, int) and not isinstance(p, bool))

    def _flatten_piid_val(piid: Any, raw_val: Any) -> None:
        val = _unwrap_scalar_arg(raw_val)
        _set_preserving(attrs, f"arg_{piid}", val, piid=piid)
        if spec is not None and callable(getattr(spec, "prop", None)):
            prop = spec.prop(ev.siid, piid)
            if prop is not None:
                list_desc_fn = getattr(prop, "list_description", None)
                label = (
                    list_desc_fn(val)
                    if (
                        callable(list_desc_fn)
                        and val is not None
                        and (not isinstance(val, bool) or getattr(prop, "format", "") == "bool")
                    )
                    else None
                )
                raw_name = str(getattr(prop, "name", "") or "").strip().lower()
                if isinstance(label, str) and label.strip():
                    lbl = label.strip()
                    _set_preserving(attrs, f"arg_{piid}_label", lbl, piid=piid)
                    if raw_name:
                        _set_preserving(attrs, raw_name.replace("-", "_"), lbl, piid=piid)
                    if raw_name == "operation-method" and "method" not in attrs:
                        _set_preserving(attrs, "method", lbl, piid=piid)
                elif raw_name == "virtual-param" and isinstance(val, str) and val.strip():
                    v_clean = val.strip()
                    _set_preserving(attrs, "virtual_param", v_clean, piid=piid)
                    _set_preserving(attrs, "event_name", v_clean, piid=piid)

    for idx, a in enumerate(args):
        if not isinstance(a, dict):
            if idx < len(spec_arg_piids) and (a is None or isinstance(a, (bool, int, float, str))):
                _flatten_piid_val(spec_arg_piids[idx], a)
            continue
        if "piid" in a:   # flatten {piid, value} pairs for automations
            piid = a["piid"]
            _flatten_piid_val(piid, a.get("value"))
            for k, v in a.items():
                if k not in ("action", "piid", "value") and isinstance(k, str):
                    _set_preserving(attrs, k, v, piid=piid)
        else:             # catalog extras: side, angle, from_side, ...
            for k, v in a.items():
                if k not in ("action", "piid") and isinstance(k, str):
                    _set_preserving(attrs, k, v)
    return attrs


class UniHomeEvent(UniHomeEntity, EventEntity):
    __slots__ = ("_event_refs",)

    _unrecorded_attributes = UniHomeEntity._unrecorded_attributes | frozenset({
        "received_at",
        "arguments",
        "source",
        "source_name",
        "virtual_param",
        "event_name",
        "angle",
        "side",
        "from_side",
        "illuminance",
        "battery",
        "duration",
        "timestamp",
        "key_id",
        "method",
        "operation_method",
        "abnormal_condition",
        *(f"arg_{i}" for i in range(1, 33)),
        *(f"arg_{i}_label" for i in range(1, 33)),
    })

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        translation_key = self.desc_opts.get("translation_key")
        if isinstance(translation_key, str) and translation_key:
            self._attr_translation_key = translation_key
        self._attr_event_types = event_types(desc)
        self._event_refs = frozenset(event_refs(desc))
        raw_dc = getattr(desc, "device_class", None) or self.desc_opts.get("device_class")
        self._attr_device_class = coerce_device_class(EventDeviceClass, raw_dc)

    def _handle_event(self, ev: Any) -> bool:
        etype = resolve_event_type(
            self.desc,
            ev,
            refs=getattr(self, "_event_refs", None),
            types=getattr(self, "_attr_event_types", None),
        )
        if etype is None:
            return False
        self._trigger_event(etype, event_attributes(ev, self.rt.hub.spec_for(self.did)))
        return True



async_setup_entry = make_platform_setup("event", UniHomeEvent)
