"""Climate platform: air conditioners, heaters, thermostats."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature

from .entity import UniHomeEntity, async_setup_platform_entities

_KEYWORDS: tuple[tuple[tuple[str, ...], HVACMode], ...] = (
    (("auto",), HVACMode.AUTO),
    (("cool",), HVACMode.COOL),
    (("heat", "warm"), HVACMode.HEAT),
    (("dry", "dehumid"), HVACMode.DRY),
    (("fan", "wind", "ventilat"), HVACMode.FAN_ONLY),
)
SWING_ON, SWING_OFF = "on", "off"


def hvac_for(description: str) -> HVACMode | None:
    d = description.lower()
    for words, mode in _KEYWORDS:
        if any(w in d for w in words):
            return mode
    return None


class UniHomeClimate(UniHomeEntity, ClimateEntity):
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_temperature_unit = (
            UnitOfTemperature.FAHRENHEIT if desc.unit == "°F" else UnitOfTemperature.CELSIUS)
        tr = o.get("temp_range")
        if tr:
            self._attr_min_temp, self._attr_max_temp = float(tr[0]), float(tr[1])
            if len(tr) > 2 and tr[2]:
                self._attr_target_temperature_step = float(tr[2])
        f = ClimateEntityFeature(0)
        if self.has("target_temperature"):
            f |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self.has("fan_level") and self.vlist("fan_level"):
            f |= ClimateEntityFeature.FAN_MODE
        if self.has("swing"):
            f |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = [SWING_ON, SWING_OFF]
        if self.has("on"):
            f |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        self._attr_supported_features = f
        # HVAC mode -> MIoT mode value (first match wins)
        self._mode_map: dict[HVACMode, Any] = {}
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
        return next((m for m in self._attr_hvac_modes if m != HVACMode.OFF), None)

    @property
    def target_temperature(self) -> float | None:
        v = self.pv("target_temperature")
        return None if v is None else float(v)

    @property
    def current_temperature(self) -> float | None:
        v = self.pv("current_temperature")
        return None if v is None else float(v)

    @property
    def current_humidity(self) -> float | None:
        v = self.pv("current_humidity")
        return None if v is None else float(v)

    @property
    def fan_modes(self) -> list[str] | None:
        return [d for _, d in self.vlist("fan_level")] or None

    @property
    def fan_mode(self) -> str | None:
        v = self.pv("fan_level")
        return None if v is None else self.describe("fan_level", v)

    @property
    def swing_mode(self) -> str | None:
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
            values: dict[str, Any] = {"target_temperature": kwargs[ATTR_TEMPERATURE]}
            if kwargs.get("hvac_mode"):
                await self.async_set_hvac_mode(kwargs["hvac_mode"])
            await self.async_set_roles(values)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self.async_set_roles({"fan_level": self.lookup("fan_level", fan_mode)})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self.async_set_roles({"swing": swing_mode == SWING_ON})

    async def async_turn_on(self) -> None:
        await self.async_set_roles({"on": True})

    async def async_turn_off(self) -> None:
        await self.async_set_roles({"on": False})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "climate", UniHomeClimate)
