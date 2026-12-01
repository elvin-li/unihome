"""Event platform: MIoT events (button clicks, alarms, ...)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeEvent(UniHomeEntity, EventEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._etype = str(self.desc_opts.get("event_type") or desc.key)
        self._attr_event_types = [self._etype]
        ref = (desc.events or {}).get("event")
        self._ref = (int(ref.siid), int(ref.eiid)) if ref is not None else None

    def _handle_event(self, ev: Any) -> bool:
        if self._ref is None or (getattr(ev, "siid", None), getattr(ev, "eiid", None)) != self._ref:
            return False
        args = getattr(ev, "args", None) or []
        attrs = {"arguments": args}
        for a in args:  # flatten {piid, value} pairs for automations
            if isinstance(a, dict) and "piid" in a:
                attrs[f"arg_{a['piid']}"] = a.get("value")
        self._trigger_event(self._etype, attrs)
        return True


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "event", UniHomeEvent)
