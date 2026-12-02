"""Light platform: on/off, brightness, colour temperature (kelvin), RGB, effects (MIoT mode)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)

from .entity import UniHomeEntity, async_setup_platform_entities


def to_ha_brightness(v: Any, lo: float, hi: float) -> int | None:
    if v is None:
        return None
    if hi <= lo:
        return 255
    return max(1, min(255, round((float(v) - lo) / (hi - lo) * 254 + 1)))


def from_ha_brightness(b: int, lo: float, hi: float) -> int:
    if hi <= lo:
        return int(hi)
    return int(max(lo, min(hi, round(lo + (max(1, min(255, b)) - 1) / 254 * (hi - lo)))))


def int_to_rgb(v: Any) -> tuple[int, int, int] | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF


def rgb_to_int(rgb: tuple[int, int, int]) -> int:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (r << 16) | (g << 8) | b


class UniHomeLight(UniHomeEntity, LightEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._b_range = tuple(o.get("brightness_range") or (1, 100))
        modes: set[ColorMode] = set()
        if self.has("color"):
            modes.add(ColorMode.RGB)
        if self.has("color_temp"):
            modes.add(ColorMode.COLOR_TEMP)
            ct = o.get("color_temp_kelvin") or (2700, 6500)
            self._attr_min_color_temp_kelvin = int(ct[0])
            self._attr_max_color_temp_kelvin = int(ct[1])
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if self.has("brightness") else ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        self._last_mode = ColorMode.COLOR_TEMP if ColorMode.COLOR_TEMP in modes else next(iter(modes))
        if self.has("mode") and self.vlist("mode"):
            self._attr_supported_features = LightEntityFeature.EFFECT

    @property
    def is_on(self) -> bool | None:
        v = self.pv("on")
        return None if v is None else bool(v)

    @property
    def brightness(self) -> int | None:
        if not self.has("brightness"):
            return None
        return to_ha_brightness(self.pv("brightness"), *self._b_range)

    @property
    def color_mode(self) -> ColorMode:
        return self._last_mode

    @property
    def color_temp_kelvin(self) -> int | None:
        v = self.pv("color_temp")
        return None if v is None else int(v)

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return int_to_rgb(self.pv("color")) if self.has("color") else None

    @property
    def effect_list(self) -> list[str] | None:
        lst = self.vlist("mode")
        return [d for _, d in lst] or None

    @property
    def effect(self) -> str | None:
        v = self.pv("mode")
        return None if v is None else self.describe("mode", v)

    async def async_turn_on(self, **kwargs: Any) -> None:
        values: dict[str, Any] = {"on": True}
        if ATTR_BRIGHTNESS in kwargs and self.has("brightness"):
            values["brightness"] = from_ha_brightness(kwargs[ATTR_BRIGHTNESS], *self._b_range)
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self.has("color_temp"):
            k = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            values["color_temp"] = max(self._attr_min_color_temp_kelvin,
                                       min(self._attr_max_color_temp_kelvin, k))
            self._last_mode = ColorMode.COLOR_TEMP
        if ATTR_RGB_COLOR in kwargs and self.has("color"):
            values["color"] = rgb_to_int(kwargs[ATTR_RGB_COLOR])
            self._last_mode = ColorMode.RGB
        if ATTR_EFFECT in kwargs and self.has("mode"):
            values["mode"] = self.lookup("mode", kwargs[ATTR_EFFECT])
        await self.async_set_roles(values)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({"on": False})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "light", UniHomeLight)
    from .esphome_bridge import async_setup_esphome_entities

    await async_setup_esphome_entities(hass, entry, async_add_entities, "light")
