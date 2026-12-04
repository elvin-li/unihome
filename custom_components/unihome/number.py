"""Number platform: writable numeric props with a value range."""
from __future__ import annotations

from typing import Any

from homeassistant.components import number as ha_number
from homeassistant.components.number import NumberEntity, NumberMode

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity, coerce_device_class

NumberDeviceClass = getattr(ha_number, "NumberDeviceClass", None)


class UniHomeNumber(UniHomeEntity, NumberEntity):
    _attr_mode = NumberMode.AUTO
    _int: bool = False
    _ratio: float | None = None

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        if NumberDeviceClass is not None:
            self._attr_device_class = coerce_device_class(NumberDeviceClass, desc.device_class)
        raw_ratio = o.get("value_ratio")
        ratio = (
            float(raw_ratio)
            if isinstance(raw_ratio, (int, float)) and not isinstance(raw_ratio, bool) and raw_ratio != 0
            else None
        )
        self._ratio = ratio
        lo = float(o.get("min", 0))
        hi = float(o.get("max", 100))
        step = float(o.get("step") or 1)
        self._int = step.is_integer() and lo.is_integer()
        if ratio is not None and ratio != 1.0:
            from unihome.core.customizes.converters import apply_value_ratio

            scaled_lo = float(apply_value_ratio(lo, ratio))
            scaled_hi = float(apply_value_ratio(hi, ratio))
            lo, hi = min(scaled_lo, scaled_hi), max(scaled_lo, scaled_hi)
            step = abs(float(apply_value_ratio(step, ratio))) or step
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = desc.unit

    @property
    def native_value(self) -> float | None:
        v = self.pv()
        if v is None:
            return None
        if self._ratio is not None:
            from unihome.core.customizes.converters import apply_value_ratio

            v = apply_value_ratio(v, self._ratio)
        return float(v)

    async def async_set_native_value(self, value: float) -> None:
        val = float(value)
        if self._ratio is not None:
            from unihome.core.customizes.converters import invert_value_ratio

            val = invert_value_ratio(val, self._ratio)
        out: Any = int(round(val)) if self._int else val
        await self.async_set_roles({"value": out})


async_setup_entry = make_platform_setup("number", UniHomeNumber, esphome=True)
