"""Humidifier platform: humidifiers and dehumidifiers."""
from __future__ import annotations

import math
import re
from typing import Any

from homeassistant.components.humidifier import (
    HumidifierAction,
    HumidifierDeviceClass,
    HumidifierEntity,
    HumidifierEntityFeature,
)

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    const_role_method,
    lookup_role_method,
    make_platform_setup,
    role_describe_prop,
)
from .entity import UniHomeEntity, _value_matches

_PCT_RE = re.compile(r"(-?\d+)\s*%?")


def _parse_humidity_enum(vlist: list[tuple[Any, str]]) -> tuple[tuple[Any, int], ...]:
    items: list[tuple[Any, int]] = []
    for raw, lbl in vlist:
        m = _PCT_RE.search(str(lbl).strip())
        if m is None:
            continue
        pct = int(m.group(1))
        if 0 <= pct <= 100:
            items.append((raw, pct))
    return tuple(items)


class UniHomeHumidifier(UniHomeEntity, HumidifierEntity):
    __slots__ = (
        "_hum_enum",
        "_ratio",
    )

    mode = role_describe_prop("mode")
    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)
    async_set_mode = lookup_role_method("mode", "mode")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._attr_device_class = (HumidifierDeviceClass.DEHUMIDIFIER if desc.device_class == "dehumidifier"
                                   else HumidifierDeviceClass.HUMIDIFIER)
        r = safe_float(self.desc_opts.get("target_humidity_ratio"))
        self._ratio = r if r is not None and r > 0 else 1.0
        th_vlist = self.vlist("target_humidity")
        self._hum_enum = _parse_humidity_enum(th_vlist) if th_vlist else ()
        if self._hum_enum:
            self._attr_min_humidity = float(min(pct for _, pct in self._hum_enum))
            self._attr_max_humidity = float(max(pct for _, pct in self._hum_enum))
        else:
            hr = self.desc_opts.get("humidity_range")
            if isinstance(hr, (list, tuple)) and len(hr) >= 2:
                lo = safe_float(hr[0])
                hi = safe_float(hr[1])
                if lo is not None and hi is not None:
                    lo_s = lo * self._ratio
                    hi_s = hi * self._ratio
                    if math.isfinite(lo_s) and math.isfinite(hi_s):
                        self._attr_min_humidity = float(round(lo_s))
                        self._attr_max_humidity = float(round(hi_s))
        modes = self.vlist_descriptions("mode")
        if modes and self.desc_opts.get("without_mode_off"):
            modes = [m for m in modes if str(m).strip().lower() != "off"]
        if modes:
            self._attr_available_modes = modes
            self._attr_supported_features = HumidifierEntityFeature.MODES

    @property
    def is_on(self) -> bool | None:
        return safe_bool(self.pv("on"))

    @property
    def target_humidity(self) -> float | None:
        raw = self.pv("target_humidity")
        if raw is None:
            return None
        if self._hum_enum:
            for val, pct in self._hum_enum:
                if val == raw or _value_matches(val, raw):
                    return float(pct)
            return None
        fv = safe_float(raw)
        if fv is None:
            return None
        if self._ratio == 1.0:
            return fv
        scaled = fv * self._ratio
        return float(round(scaled)) if math.isfinite(scaled) else None

    @property
    def current_humidity(self) -> float | None:
        return safe_float(self.pv("current_humidity"))

    @property
    def action(self) -> Any:
        on_b = self.is_on
        if on_b is False:
            return HumidifierAction.OFF
        if on_b is None:
            return None
        cur = self.current_humidity
        tgt = self.target_humidity
        is_dehum = self._attr_device_class == HumidifierDeviceClass.DEHUMIDIFIER
        if cur is not None and tgt is not None:
            if is_dehum:
                return HumidifierAction.DRYING if cur > tgt else HumidifierAction.IDLE
            return HumidifierAction.HUMIDIFYING if cur < tgt else HumidifierAction.IDLE
        return HumidifierAction.DRYING if is_dehum else HumidifierAction.HUMIDIFYING

    async def async_set_humidity(self, humidity: int | float) -> None:
        fv = safe_float(humidity)
        if fv is None:
            return
        if self._hum_enum:
            nearest_raw = min(
                self._hum_enum,
                key=lambda item: (abs(item[1] - fv), item[1]),
            )[0]
            await self.async_set_roles({"target_humidity": nearest_raw})
            return
        raw = (
            round(fv / self._ratio)
            if (self._ratio and math.isfinite(self._ratio) and self._ratio != 1.0)
            else round(fv)
        )
        await self.async_set_roles({"target_humidity": raw})


async_setup_entry = make_platform_setup("humidifier", UniHomeHumidifier)
