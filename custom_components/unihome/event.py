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

from homeassistant.components.event import EventEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity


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
    if getattr(desc, "device_class", None) == "doorbell" and "ring" not in types:
        types.append("ring")
    return types


_ACTION_ALIASES: dict[str, tuple[str, ...]] = {
    "single": ("click", "press"),
    "double": ("double-click", "double_click"),
    "hold": ("long-press", "long_press", "long_click_press"),
}


def resolve_event_type(
    desc: Any,
    ev: Any,
    *,
    refs: AbstractSet[tuple[int, int]] | None = None,
    types: Sequence[str] | None = None,
) -> str | None:
    """The HA event type of bus event ``ev`` for entity ``desc``; ``None`` if not ours."""
    ref = (getattr(ev, "siid", None), getattr(ev, "eiid", None))
    if ref not in (event_refs(desc) if refs is None else refs):
        return None
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    ev_types = event_types(desc) if types is None else types
    args = getattr(ev, "args", None) or []
    for a in args:
        if isinstance(a, dict) and a.get("action") is not None:
            t = str(a["action"])
            if t in ev_types:
                return t
            for alias in _ACTION_ALIASES.get(t, ()):
                if alias in ev_types:
                    return alias
            return None
    type_arg = opts.get("type_arg")
    if type_arg is not None:
        for a in args:
            if isinstance(a, dict) and a.get("piid") == type_arg and a.get("value") is not None:
                t = str(a["value"])
                return t if t in ev_types else None
    mapped = (opts.get("event_map") or {}).get(f"{ref[0]}.{ref[1]}")
    if mapped:
        return str(mapped[0]) if len(mapped) == 1 else None
    return ev_types[0] if len(ev_types) == 1 else None


_NAME_ARG_KEYS = ("source_name", "scene_name", "name")
_NAME_PROP_HINTS = ("name", "scene", "source")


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
    for a in args:
        if not isinstance(a, dict):
            continue
        if "piid" in a:   # flatten {piid, value} pairs for automations
            piid = a["piid"]
            _set_preserving(attrs, f"arg_{piid}", a.get("value"), piid=piid)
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

    _unrecorded_attributes = getattr(EventEntity, "_unrecorded_attributes", frozenset()) | frozenset(
        {"received_at", "arguments", "source"}
    )

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._attr_event_types = event_types(desc)
        self._event_refs = frozenset(event_refs(desc))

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
