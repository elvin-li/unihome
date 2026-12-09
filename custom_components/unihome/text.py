"""Text platform: writable string properties."""
from __future__ import annotations

from homeassistant.components.text import TextEntity

from ._platform_helpers import make_platform_setup, role_str_prop
from .entity import UniHomeEntity

MAX_LEN = 255


class UniHomeText(UniHomeEntity, TextEntity):
    __slots__ = ("_attr_native_max", "_attr_native_min")
    native_value = role_str_prop()

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._attr_native_min = 0
        self._attr_native_max = max(1, min(MAX_LEN, int(self.desc_opts.get("max_length") or MAX_LEN)))

    async def async_set_value(self, value: str) -> None:
        await self.async_set_roles({"value": str(value)[: self._attr_native_max]})


async_setup_entry = make_platform_setup("text", UniHomeText, esphome=True)
