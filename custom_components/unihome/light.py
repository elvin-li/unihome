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

from ._platform_helpers import (
    const_role_method,
    linear_scale,
    make_platform_setup,
    role_bool_prop,
    role_describe_prop,
    role_vlist_prop,
)
from .entity import UniHomeEntity, role_ref


def to_ha_brightness(v: Any, lo: float, hi: float) -> int | None:
    scaled = linear_scale(v, lo, hi, 1.0, 255.0, degenerate=255.0)
    return None if scaled is None else round(scaled)


def from_ha_brightness(b: int, lo: float, hi: float) -> int:
    if hi <= lo:
        return int(hi)
    scaled = linear_scale(b, 1.0, 255.0, lo, hi)
    assert scaled is not None
    return round(scaled)


def int_to_rgb(v: Any) -> tuple[int, int, int] | None:
    if isinstance(v, (tuple, list)) and len(v) == 3:
        try:
            r, g, b = (max(0, min(255, int(c))) for c in v)
            return r, g, b
        except (TypeError, ValueError):
            return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF


def rgb_to_int(rgb: tuple[int, int, int]) -> int:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (r << 16) | (g << 8) | b


class UniHomeLight(UniHomeEntity, LightEntity):
    _b_range: tuple[float, float] = (1.0, 100.0)
    _last_mode: ColorMode = ColorMode.ONOFF
    _ct_mired: bool = False
    _ct_mired_range: tuple[int, int] = (153, 500)
    _attr_min_color_temp_kelvin: int = 2700
    _attr_max_color_temp_kelvin: int = 6500

    is_on = role_bool_prop("on")
    effect_list = role_vlist_prop("mode")
    effect = role_describe_prop("mode")
    async_turn_off = const_role_method("on", False)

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
            unit = str(o.get("color_temp_unit") or "").strip().lower()
            if not unit:
                ref = role_ref(desc, "color_temp")
                spec_for = getattr(getattr(rt, "hub", None), "spec_for", None)
                spec = spec_for(self.did) if callable(spec_for) else None
                prop = spec.prop(*ref) if (spec is not None and ref is not None) else None
                unit = str(getattr(prop, "unit", "") or "").strip().lower()
            lo, hi = int(ct[0]), int(ct[1])
            if unit in ("mired", "mireds") or hi <= 1000:
                self._ct_mired = True
                lo = max(1, lo)
                hi = max(lo, hi)
                self._ct_mired_range = (lo, hi)
                self._attr_min_color_temp_kelvin = round(1_000_000 / hi)
                self._attr_max_color_temp_kelvin = round(1_000_000 / lo)
            else:
                self._ct_mired = False
                self._attr_min_color_temp_kelvin = lo
                self._attr_max_color_temp_kelvin = hi
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if self.has("brightness") else ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        self._last_mode = ColorMode.COLOR_TEMP if ColorMode.COLOR_TEMP in modes else next(iter(modes))
        if self.has("mode") and self.vlist("mode"):
            self._attr_supported_features = LightEntityFeature.EFFECT

    @property
    def color_temp_kelvin(self) -> int | None:
        v = self.pv("color_temp")
        if v is None:
            return None
        try:
            n = int(v)
        except (TypeError, ValueError):
            return None
        if self._ct_mired:
            return round(1_000_000 / n) if n > 0 else None
        return n

    @property
    def brightness(self) -> int | None:
        if not self.has("brightness"):
            return None
        return to_ha_brightness(self.pv("brightness"), *self._b_range)

    @property
    def color_mode(self) -> ColorMode:
        return self._last_mode

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return int_to_rgb(self.pv("color")) if self.has("color") else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        values: dict[str, Any] = {"on": True}
        if ATTR_BRIGHTNESS in kwargs and self.has("brightness"):
            values["brightness"] = from_ha_brightness(kwargs[ATTR_BRIGHTNESS], *self._b_range)
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self.has("color_temp"):
            k = max(
                self._attr_min_color_temp_kelvin,
                min(self._attr_max_color_temp_kelvin, int(kwargs[ATTR_COLOR_TEMP_KELVIN])),
            )
            if self._ct_mired and k > 0:
                lo_m, hi_m = self._ct_mired_range
                values["color_temp"] = max(lo_m, min(hi_m, round(1_000_000 / k)))
            else:
                values["color_temp"] = k
            self._last_mode = ColorMode.COLOR_TEMP
        if ATTR_RGB_COLOR in kwargs and self.has("color"):
            values["color"] = rgb_to_int(kwargs[ATTR_RGB_COLOR])
            self._last_mode = ColorMode.RGB
        if ATTR_EFFECT in kwargs and self.has("mode"):
            values["mode"] = self.lookup("mode", kwargs[ATTR_EFFECT])
        await self.async_set_roles(values)


async_setup_entry = make_platform_setup("light", UniHomeLight, esphome=True)
