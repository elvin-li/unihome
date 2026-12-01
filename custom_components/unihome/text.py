"""Text platform: writable string properties."""
from __future__ import annotations

from homeassistant.components.text import TextEntity

from .entity import UniHomeEntity, async_setup_platform_entities

MAX_LEN = 255


class UniHomeText(UniHomeEntity, TextEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._attr_native_min = 0
        self._attr_native_max = max(1, min(MAX_LEN, int(self.desc_opts.get("max_length") or MAX_LEN)))

    @property
    def native_value(self) -> str | None:
        v = self.pv()
        return None if v is None else str(v)

    async def async_set_value(self, value: str) -> None:
        await self.async_set_roles({"value": str(value)[: self._attr_native_max]})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "text", UniHomeText)
