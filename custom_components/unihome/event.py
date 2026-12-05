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

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.event import EventEntity

from .entity import UniHomeEntity, async_setup_platform_entities


def event_refs(desc: Any) -> set[tuple[int, int]]:
    return {(int(r.siid), int(r.eiid)) for r in (getattr(desc, "events", None) or {}).values()}


def event_types(desc: Any) -> list[str]:
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    types = [str(t) for t in opts.get("event_types") or ()]
    if not types:
        types = [str(opts.get("event_type") or desc.key)]
    if getattr(desc, "device_class", None) == "doorbell" and "ring" not in types:
        types.append("ring")
    return types


_ACTION_ALIASES: dict[str, tuple[str, ...]] = {
    "single": ("click", "press"),
    "double": ("double-click", "double_click"),
    "hold": ("long-press", "long_press", "long_click_press"),
}


def resolve_event_type(desc: Any, ev: Any) -> str | None:
    """The HA event type of bus event ``ev`` for entity ``desc``; ``None`` if not ours."""
    ref = (getattr(ev, "siid", None), getattr(ev, "eiid", None))
    if ref not in event_refs(desc):
        return None
    opts: Mapping[str, Any] = getattr(desc, "options", None) or {}
    types = event_types(desc)
    args = getattr(ev, "args", None) or []
    for a in args:
        if isinstance(a, dict) and a.get("action") is not None:
            t = str(a["action"])
            if t in types:
                return t
            for alias in _ACTION_ALIASES.get(t, ()):
                if alias in types:
                    return alias
            return None
    type_arg = opts.get("type_arg")
    if type_arg is not None:
        for a in args:
            if isinstance(a, dict) and a.get("piid") == type_arg and a.get("value") is not None:
                t = str(a["value"])
                return t if t in types else None
    mapped = (opts.get("event_map") or {}).get(f"{ref[0]}.{ref[1]}")
    if mapped:
        return str(mapped[0]) if len(mapped) == 1 else None
    return types[0] if len(types) == 1 else None


_NAME_ARG_KEYS = ("source_name", "scene_name", "name")
_NAME_PROP_HINTS = ("name", "scene", "source")


def source_name(ev: Any, spec: Any = None) -> str | None:
    """Who fired the event, in words: the scene / button / automation a hub names in it.

    Central hub virtual events (backlog P1-7) all share one generic name, so the name comes
    from an argument: by key, or a string argument whose spec property is a name."""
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
            attrs[f"arg_{a['piid']}"] = a.get("value")
        else:             # catalog extras: side, angle, from_side, ...
            for k, v in a.items():
                if k not in ("action", "piid") and isinstance(k, str):
                    attrs.setdefault(k, v)
    return attrs


class UniHomeEvent(UniHomeEntity, EventEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._attr_event_types = event_types(desc)
        self._etype = self._attr_event_types[0]

    def _handle_event(self, ev: Any) -> bool:
        etype = resolve_event_type(self.desc, ev)
        if etype is None:
            return False
        self._trigger_event(etype, event_attributes(ev, self.rt.hub.spec_for(self.did)))
        return True


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "event", UniHomeEvent)
