"""Switch platform: MIoT on/off services and writable bool props."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeSwitch(UniHomeEntity, SwitchEntity):
    @property
    def _role(self) -> str:
        return "on" if self.has("on") else "value"

    @property
    def is_on(self) -> bool | None:
        v = self.pv(self._role)
        return None if v is None else bool(v)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: False})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "switch", UniHomeSwitch)
    from .esphome_bridge import async_setup_esphome_entities

    await async_setup_esphome_entities(hass, entry, async_add_entities, "switch")
