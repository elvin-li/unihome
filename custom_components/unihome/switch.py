"""Switch platform: MIoT on/off services and writable bool props."""
from __future__ import annotations

from typing import Any

from homeassistant.components import switch as ha_switch
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity, coerce_device_class


class UniHomeSwitch(UniHomeEntity, RestoreEntity, SwitchEntity):
    __slots__ = ("_restored",)

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: bool | None = None
        dc_cls = getattr(ha_switch, "SwitchDeviceClass", None)
        raw_dc = getattr(desc, "device_class", None) or self.desc_opts.get("device_class")
        if dc_cls is not None and raw_dc:
            self._attr_device_class = coerce_device_class(dc_cls, raw_dc)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self.async_restore_last_value(self._role)
        if val is not None:
            self._restored = val == STATE_ON

    @property
    def _role(self) -> str:
        return "on" if self.has("on") else "value"

    @property
    def is_on(self) -> bool | None:
        v = safe_bool(self.pv(self._role))
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        return v

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: False})


async_setup_entry = make_platform_setup("switch", UniHomeSwitch, esphome=True)
