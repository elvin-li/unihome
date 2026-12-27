"""Light platform: on/off, brightness, colour temperature (kelvin), RGB, effects (MIoT mode)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.light import ColorMode, LightEntity, LightEntityFeature

try:
    from homeassistant.components.light import LightServiceArgument as _LSA

    ATTR_BRIGHTNESS = _LSA.BRIGHTNESS
    ATTR_COLOR_TEMP_KELVIN = _LSA.COLOR_TEMP_KELVIN
    ATTR_EFFECT = _LSA.EFFECT
    ATTR_RGB_COLOR = _LSA.RGB_COLOR
    ATTR_TRANSITION = _LSA.TRANSITION
except ImportError:
    from homeassistant.components.light import (
        ATTR_BRIGHTNESS,
        ATTR_COLOR_TEMP_KELVIN,
        ATTR_EFFECT,
        ATTR_RGB_COLOR,
        ATTR_TRANSITION,
    )
from homeassistant.const import STATE_ON
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    linear_scale,
    make_platform_setup,
)
from .entity import UniHomeEntity


def to_ha_brightness(v: Any, lo: float, hi: float) -> int | None:
    fv = safe_float(v)
    if fv is None:
        return None
    scaled = linear_scale(fv, lo, hi, 1.0, 255.0, degenerate=255.0)
    return None if scaled is None else round(scaled)


def from_ha_brightness(b: int, lo: float, hi: float) -> int:
    if hi <= lo:
        return int(hi)
    scaled = linear_scale(b, 1.0, 255.0, lo, hi)
    assert scaled is not None
    return round(scaled)


def int_to_rgb(v: Any) -> tuple[int, int, int] | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (tuple, list)) and len(v) == 3:
        out = []
        for c in v:
            fc = safe_float(c)
            if fc is None:
                return None
            out.append(max(0, min(255, round(fc))))
        return out[0], out[1], out[2]
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("#") and len(s) == 7:
            try:
                n = int(s[1:], 16)
            except ValueError:
                return None
            return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF
        if s.lower().startswith("0x"):
            try:
                n = int(s, 16)
            except ValueError:
                return None
            if n < 0:
                return None
            return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF
    fn = safe_float(v)
    if fn is None or fn < 0:
        return None
    n = int(fn)
    return (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF


def rgb_to_int(rgb: tuple[int, int, int]) -> int:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return (r << 16) | (g << 8) | b


class UniHomeLight(UniHomeEntity, RestoreEntity, LightEntity):
    __slots__ = (
        "_b_range",
        "_ct_mired",
        "_ct_mired_range",
        "_ct_percent",
        "_ct_raw_range",
        "_forced_mode",
        "_invert",
        "_last_mode",
        "_on_role",
        "_restored",
    )

    @property
    def effect(self) -> str | None:
        v = self.pv("mode")
        return None if v is None else self.label_of("mode", v)

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: bool | None = None
        self._forced_mode: tuple[Any, ColorMode] | None = None
        self._on_role: str = "on" if self.has("on") else "value"
        self._ct_mired_range: tuple[int, int] = (153, 500)
        self._ct_raw_range: tuple[float, float] = (0.0, 100.0)
        self._attr_min_color_temp_kelvin: int = 2700
        self._attr_max_color_temp_kelvin: int = 6500
        o = self.desc_opts
        self._invert: bool = bool(o.get("invert", False))
        self._b_range = tuple(o.get("brightness_range") or (1, 100))
        self._ct_mired = False
        self._ct_percent = False
        modes: set[ColorMode] = set()
        if self.has("color"):
            modes.add(ColorMode.RGB)
        if self.has("color_temp"):
            modes.add(ColorMode.COLOR_TEMP)
            ct = o.get("color_temp_kelvin") or (2700, 6500)
            unit = str(o.get("color_temp_unit") or "").strip().lower()
            if not unit:
                prop = self.role_prop("color_temp")
                unit = str(getattr(prop, "unit", "") or "").strip().lower()
            lo_f = safe_float(ct[0])
            hi_f = safe_float(ct[1])
            lo, hi = (round(lo_f), round(hi_f)) if lo_f is not None and hi_f is not None else (2700, 6500)
            if unit in ("percentage", "%") or (unit not in ("mired", "mireds") and lo < 100 and hi <= 1000):
                self._ct_percent = True
                self._ct_raw_range = (float(lo), float(max(lo + 1, hi)))
                self._attr_min_color_temp_kelvin = 2700
                self._attr_max_color_temp_kelvin = 6500
            elif unit in ("mired", "mireds") or hi <= 1000:
                self._ct_mired = True
                lo = max(1, lo)
                hi = max(lo, hi)
                self._ct_mired_range = (lo, hi)
                self._attr_min_color_temp_kelvin = round(1_000_000 / hi)
                self._attr_max_color_temp_kelvin = round(1_000_000 / lo)
            else:
                if lo <= 0 and hi <= 0:
                    lo, hi = 2700, 6500
                elif lo <= 0:
                    lo = min(2000, hi)
                self._attr_min_color_temp_kelvin = lo
                self._attr_max_color_temp_kelvin = max(lo, hi)
        if not modes:
            modes.add(ColorMode.BRIGHTNESS if self.has("brightness") else ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        self._last_mode = ColorMode.COLOR_TEMP if ColorMode.COLOR_TEMP in modes else next(iter(modes))
        feat = LightEntityFeature(0)
        effects = [label for _, label in self.labels("mode")] if self.has("mode") else []
        if effects:
            self._attr_effect_list = effects
            feat |= LightEntityFeature.EFFECT
        if self.has("transition"):
            feat |= LightEntityFeature.TRANSITION
        if feat:
            self._attr_supported_features = feat

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._attr_supported_color_modes == {ColorMode.ONOFF}:
            val = await self.async_restore_last_value(self._on_role)
            if val is not None:
                self._restored = val == STATE_ON

    @property
    def is_on(self) -> bool | None:
        v = safe_bool(self.pv(self._on_role))
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        return (not v) if self._invert else v

    @property
    def color_temp_kelvin(self) -> int | None:
        fv = safe_float(self.pv("color_temp"))
        if fv is None:
            return None
        if self._ct_percent:
            scaled = linear_scale(
                fv,
                self._ct_raw_range[0],
                self._ct_raw_range[1],
                float(self._attr_min_color_temp_kelvin),
                float(self._attr_max_color_temp_kelvin),
            )
            return None if scaled is None else round(scaled)
        n = round(fv)
        if n <= 0:
            return None
        if self._ct_mired:
            return round(1_000_000 / n)
        return n

    @property
    def brightness(self) -> int | None:
        if not self.has("brightness"):
            return None
        return to_ha_brightness(self.pv("brightness"), *self._b_range)

    @property
    def color_mode(self) -> ColorMode:
        modes = self._attr_supported_color_modes or set()
        if ColorMode.RGB in modes and ColorMode.COLOR_TEMP in modes and self.has("mode"):
            forced = self._forced_mode
            if forced is not None:
                if self.pv("mode") == forced[0]:
                    return forced[1]
                self._forced_mode = None
            desc = self.pv_describe("mode")
            if isinstance(desc, str) and desc.strip():
                low = desc.strip().lower()
                if any(w in low for w in ("color temp", "color_temp", "colortemp", "色温")):
                    return ColorMode.COLOR_TEMP
                if any(w in low for w in ("color", "rgb", "rainbow", "colorful", "colour", "hue", "hsv", "彩", "炫彩", "彩虹")):
                    return ColorMode.RGB
                if any(w in low for w in ("day", "temp", "cct", "sun", "night", "reading", "warm", "cool", "white", "moon", "日光", "月光", "夜灯", "阅读", "白光", "暖光", "冷光")):
                    return ColorMode.COLOR_TEMP
        return self._last_mode

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        return int_to_rgb(self.pv("color")) if self.has("color") else None

    def _transition_value(self, kwargs: Mapping[str, Any]) -> Any | None:
        if not self.has("transition"):
            return None
        if ATTR_TRANSITION not in kwargs:
            return None
        tf = safe_float(kwargs[ATTR_TRANSITION])
        if tf is None or tf < 0:
            return None
        prop = self.role_prop("transition")
        unit = str(getattr(prop, "unit", "") or "").strip().lower()
        return tf * 1000.0 if unit in ("ms", "milliseconds") else tf

    async def async_turn_on(self, **kwargs: Any) -> None:
        on_target = not self._invert
        values: dict[str, Any] = {self._on_role: on_target} if self.is_on is not True else {}
        tv = self._transition_value(kwargs)
        if tv is not None:
            values["transition"] = tv
        if ATTR_BRIGHTNESS in kwargs and self.has("brightness"):
            bf = safe_float(kwargs[ATTR_BRIGHTNESS])
            if bf is not None:
                values["brightness"] = from_ha_brightness(round(bf), *self._b_range)
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self.has("color_temp"):
            kf = safe_float(kwargs[ATTR_COLOR_TEMP_KELVIN])
            if kf is not None:
                k = max(
                    self._attr_min_color_temp_kelvin,
                    min(self._attr_max_color_temp_kelvin, round(kf)),
                )
                if self._ct_percent:
                    scaled = linear_scale(
                        k,
                        float(self._attr_min_color_temp_kelvin),
                        float(self._attr_max_color_temp_kelvin),
                        self._ct_raw_range[0],
                        self._ct_raw_range[1],
                    )
                    if scaled is not None:
                        values["color_temp"] = round(scaled)
                elif self._ct_mired and k > 0:
                    lo_m, hi_m = self._ct_mired_range
                    values["color_temp"] = max(lo_m, min(hi_m, round(1_000_000 / k)))
                else:
                    values["color_temp"] = k
                self._last_mode = ColorMode.COLOR_TEMP
                if self.has("mode") and ATTR_EFFECT not in kwargs:
                    self._forced_mode = (self.pv("mode"), ColorMode.COLOR_TEMP)
        if ATTR_RGB_COLOR in kwargs and self.has("color"):
            values["color"] = rgb_to_int(kwargs[ATTR_RGB_COLOR])
            self._last_mode = ColorMode.RGB
            if self.has("mode") and ATTR_EFFECT not in kwargs:
                self._forced_mode = (self.pv("mode"), ColorMode.RGB)
        if ATTR_EFFECT in kwargs and self.has("mode"):
            values["mode"] = self.lookup_label("mode", kwargs[ATTR_EFFECT])
            self._forced_mode = None
        if not values:
            values[self._on_role] = on_target
        await self.async_set_roles(values)

    async def async_turn_off(self, **kwargs: Any) -> None:
        values: dict[str, Any] = {self._on_role: bool(self._invert)}
        tv = self._transition_value(kwargs)
        if tv is not None:
            values["transition"] = tv
        await self.async_set_roles(values)


async def _async_setup_light_groups(_hass: Any, entry: Any, async_add_entities: Any) -> None:
    """Attach the dynamic local light group platform adder to ``rt.light_groups``."""
    rt = getattr(entry, "runtime_data", None)
    lg = getattr(rt, "light_groups", None) if rt is not None else None
    if lg is not None:
        lg.attach_light_platform(async_add_entities)


async_setup_entry = make_platform_setup(
    "light",
    UniHomeLight,
    esphome=True,
    post_setup=_async_setup_light_groups,
)
