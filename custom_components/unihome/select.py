"""Select platform: writable value-list props."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeSelect(UniHomeEntity, SelectEntity):
    @property
    def options(self) -> list[str]:
        return [d for _, d in self.labels()]

    @property
    def current_option(self) -> str | None:
        v = self.pv()
        return None if v is None else self.label_of("value", v)

    async def async_select_option(self, option: str) -> None:
        await self.async_set_roles({"value": self.lookup_label("value", option)})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "select", UniHomeSelect)
    from .esphome_bridge import async_setup_esphome_entities

    await async_setup_esphome_entities(hass, entry, async_add_entities, "select")
