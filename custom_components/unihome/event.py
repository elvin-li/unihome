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
    return types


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
            return t if t in types else None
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


def event_attributes(ev: Any) -> dict[str, Any]:
    args = getattr(ev, "args", None) or []
    attrs: dict[str, Any] = {"arguments": args}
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
        self._trigger_event(etype, event_attributes(ev))
        return True


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "event", UniHomeEvent)
