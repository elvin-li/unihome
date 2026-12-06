"""Water heater platform: on/off, target temperature, operation mode."""
from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity, WaterHeaterEntityFeature
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    alias_legacy_temperature_props,
    const_role_method,
    make_platform_setup,
)
from .entity import UniHomeEntity

F = WaterHeaterEntityFeature
DEFAULT_MODE = "on"


class UniHomeWaterHeater(UniHomeEntity, WaterHeaterEntity):
    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)

    @property
    def native_target_temperature(self) -> float | None:
        return safe_float(self.pv("target_temperature"))

    @property
    def native_current_temperature(self) -> float | None:
        return safe_float(self.pv("current_temperature"))

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(WaterHeaterEntity, desc, with_step=True)
        f = F(0)
        if self.has("target_temperature"):
            f |= F.TARGET_TEMPERATURE
        if self.has("on"):
            f |= F.ON_OFF
        if self.has("on") or self.vlist("mode"):
            f |= F.OPERATION_MODE
        self._attr_supported_features = f

    @property
    def operation_list(self) -> list[str]:
        modes = self.vlist_descriptions("mode") or ([DEFAULT_MODE] if self.has("on") else [])
        return ([STATE_OFF] if self.has("on") else []) + modes

    @property
    def current_operation(self) -> str | None:
        on_b = safe_bool(self.pv("on")) if self.has("on") else None
        if on_b is False:
            return STATE_OFF
        desc = self.pv_describe("mode")
        if desc is not None:
            return desc
        return DEFAULT_MODE if on_b else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if operation_mode == STATE_OFF:
            if self.has("on"):
                await self.async_set_roles({"on": False})
                return
            for v, d in self.vlist("mode"):
                if d.strip().lower() in ("off", "idle", "stop"):
                    await self.async_set_roles({"mode": v})
                    return
            return
        values: dict[str, Any] = {"on": True} if self.has("on") else {}
        if operation_mode != DEFAULT_MODE and self.vlist("mode"):
            values["mode"] = self.lookup("mode", operation_mode)
        await self.async_set_roles(values)


alias_legacy_temperature_props(UniHomeWaterHeater, WaterHeaterEntity)

async_setup_entry = make_platform_setup("water_heater", UniHomeWaterHeater, esphome=True)
