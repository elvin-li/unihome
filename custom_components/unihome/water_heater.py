"""Water heater platform: on/off, target temperature, operation mode."""
from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity, WaterHeaterEntityFeature
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, UnitOfTemperature

from .entity import UniHomeEntity, async_setup_platform_entities

F = WaterHeaterEntityFeature
DEFAULT_MODE = "on"


class UniHomeWaterHeater(UniHomeEntity, WaterHeaterEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_temperature_unit = (
            UnitOfTemperature.FAHRENHEIT if desc.unit == "°F" else UnitOfTemperature.CELSIUS)
        tr = o.get("temp_range")
        if tr:
            self._attr_min_temp, self._attr_max_temp = float(tr[0]), float(tr[1])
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
        modes = [d for _, d in self.vlist("mode")] or ([DEFAULT_MODE] if self.has("on") else [])
        return ([STATE_OFF] if self.has("on") else []) + modes

    @property
    def current_operation(self) -> str | None:
        if self.has("on") and self.pv("on") is False:
            return STATE_OFF
        v = self.pv("mode")
        if v is not None:
            return self.describe("mode", v)
        return DEFAULT_MODE if self.pv("on") else None

    @property
    def target_temperature(self) -> float | None:
        v = self.pv("target_temperature")
        return None if v is None else float(v)

    @property
    def current_temperature(self) -> float | None:
        v = self.pv("current_temperature")
        return None if v is None else float(v)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if operation_mode == STATE_OFF:
            await self.async_set_roles({"on": False})
            return
        values: dict[str, Any] = {"on": True} if self.has("on") else {}
        if operation_mode != DEFAULT_MODE and self.vlist("mode"):
            values["mode"] = self.lookup("mode", operation_mode)
        await self.async_set_roles(values)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_set_roles({"on": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({"on": False})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "water_heater", UniHomeWaterHeater)
