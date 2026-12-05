"""Humidifier platform: humidifiers and dehumidifiers."""
from __future__ import annotations

from homeassistant.components.humidifier import (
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
    role_vlist_prop,
)
from .entity import UniHomeEntity


class UniHomeHumidifier(UniHomeEntity, HumidifierEntity):
    _ratio: float = 1.0

    available_modes = role_vlist_prop("mode")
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
        hr = self.desc_opts.get("humidity_range")
        if hr:
            self._attr_min_humidity = float(round(float(hr[0]) * self._ratio))
            self._attr_max_humidity = float(round(float(hr[1]) * self._ratio))
        if self.vlist("mode"):
            self._attr_supported_features = HumidifierEntityFeature.MODES

    @property
    def is_on(self) -> bool | None:
        return safe_bool(self.pv("on"))

    @property
    def target_humidity(self) -> float | None:
        fv = safe_float(self.pv("target_humidity"))
        if fv is None:
            return None
        return float(round(fv * self._ratio)) if self._ratio != 1.0 else fv

    @property
    def current_humidity(self) -> float | None:
        return safe_float(self.pv("current_humidity"))

    async def async_set_humidity(self, humidity: int | float) -> None:
        fv = safe_float(humidity)
        if fv is None:
            return
        raw = round(fv / self._ratio) if self._ratio != 1.0 else round(fv)
        await self.async_set_roles({"target_humidity": raw})


async_setup_entry = make_platform_setup("humidifier", UniHomeHumidifier)
