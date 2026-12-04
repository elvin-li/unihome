"""Climate platform: air conditioners, heaters, thermostats."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE

from ._platform_helpers import (
    alias_legacy_temperature_props,
    const_role_method,
    lookup_role_method,
    make_platform_setup,
    role_describe_prop,
    role_float_prop,
    role_vlist_prop,
)
from .entity import UniHomeEntity, first_keyword

_KEYWORDS: tuple[tuple[tuple[str, ...], HVACMode], ...] = (
    (("auto",), HVACMode.AUTO),
    (("cool",), HVACMode.COOL),
    (("heat", "warm"), HVACMode.HEAT),
    (("dry", "dehumid"), HVACMode.DRY),
    (("fan", "wind", "ventilat"), HVACMode.FAN_ONLY),
)
SWING_ON, SWING_OFF = "on", "off"


def hvac_for(description: str) -> HVACMode | None:
    return first_keyword(description, _KEYWORDS)


class UniHomeClimate(UniHomeEntity, ClimateEntity):
    _enable_turn_on_off_backwards_compatibility = False
    _mode_map: dict[HVACMode, Any] = {}
    _attr_hvac_modes: list[HVACMode] = []
    _swing_vlist: bool = False

    native_target_temperature = role_float_prop("target_temperature")
    native_current_temperature = role_float_prop("current_temperature")
    current_humidity = role_float_prop("current_humidity")
    fan_modes = role_vlist_prop("fan_level")
    fan_mode = role_describe_prop("fan_level")
    async_set_fan_mode = lookup_role_method("fan_level", "fan_mode")
    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(ClimateEntity, desc, with_step=True)
        f = ClimateEntityFeature(0)
        if self.has("target_temperature"):
            f |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self.has("fan_level") and self.vlist("fan_level"):
            f |= ClimateEntityFeature.FAN_MODE
        self._swing_vlist = bool(self.vlist("swing"))
        if self.has("swing"):
            f |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = (
                self.vlist_descriptions("swing") if self._swing_vlist else [SWING_ON, SWING_OFF]
            )
        if self.has("on"):
            f |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        self._attr_supported_features = f
        # HVAC mode -> MIoT mode value (first match wins)
        self._mode_map = {}
        for v, d in self.vlist("mode"):
            m = hvac_for(d)
            if m is not None and m not in self._mode_map:
                self._mode_map[m] = v
        modes = [HVACMode.OFF] if self.has("on") else []
        modes += list(self._mode_map) or [HVACMode.AUTO]
        self._attr_hvac_modes = modes

    @property
    def hvac_mode(self) -> HVACMode | None:
        if self.has("on") and self.pv("on") is False:
            return HVACMode.OFF
        v = self.pv("mode")
        if v is not None:
            for m, mv in self._mode_map.items():
                if mv == v:
                    return m
        if self.has("on") and self.pv("on") is None:
            return None
        if not self._attr_hvac_modes:
            return None
        return next((m for m in self._attr_hvac_modes if m != HVACMode.OFF), None)

    @property
    def swing_mode(self) -> str | None:
        if self._swing_vlist:
            return self.pv_describe("swing")
        v = self.pv("swing")
        return None if v is None else (SWING_ON if v else SWING_OFF)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.async_set_roles({"on": False})
            return
        values: dict[str, Any] = {"on": True}
        if hvac_mode in self._mode_map:
            values["mode"] = self._mode_map[hvac_mode]
        await self.async_set_roles(values)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            if kwargs.get("hvac_mode"):
                await self.async_set_hvac_mode(kwargs["hvac_mode"])
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if self._swing_vlist:
            await self.async_set_roles({"swing": self.lookup("swing", swing_mode)})
        else:
            await self.async_set_roles({"swing": swing_mode == SWING_ON})


alias_legacy_temperature_props(UniHomeClimate, ClimateEntity)

async_setup_entry = make_platform_setup("climate", UniHomeClimate)
