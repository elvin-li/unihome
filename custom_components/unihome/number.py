"""Number platform: writable numeric props with a value range."""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode

from unihome.core.customizes.converters import apply_value_ratio, invert_value_ratio
from unihome.core.values import safe_float

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity, coerce_device_class


class UniHomeNumber(UniHomeEntity, NumberEntity):
    __slots__ = (
        "_int",
        "_precision",
        "_ratio",
    )

    _attr_mode = NumberMode.AUTO

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_device_class = coerce_device_class(NumberDeviceClass, desc.device_class)
        raw_prec = o.get("precision")
        self._precision = (
            raw_prec
            if isinstance(raw_prec, int) and not isinstance(raw_prec, bool) and 0 <= raw_prec <= 6
            else None
        )
        raw_ratio = safe_float(o.get("value_ratio"))
        ratio = raw_ratio if raw_ratio is not None and raw_ratio != 0 else None
        self._ratio = ratio
        lo = safe_float(o.get("min"))
        hi = safe_float(o.get("max"))
        lo = 0.0 if lo is None else lo
        hi = 100.0 if hi is None else hi
        lo, hi = min(lo, hi), max(lo, hi)
        raw_step = safe_float(o.get("step"))
        step = raw_step if raw_step is not None and raw_step > 0 else 1.0
        self._int = step.is_integer() and lo.is_integer()
        if ratio is not None and ratio != 1.0:
            scaled_lo = safe_float(apply_value_ratio(lo, ratio))
            scaled_hi = safe_float(apply_value_ratio(hi, ratio))
            scaled_step = safe_float(apply_value_ratio(step, ratio))
            if scaled_lo is not None and scaled_hi is not None:
                lo, hi = min(scaled_lo, scaled_hi), max(scaled_lo, scaled_hi)
            if scaled_step is not None and abs(scaled_step) > 0:
                step = abs(scaled_step)
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = desc.unit

    @property
    def native_value(self) -> float | None:
        fv = safe_float(self.pv())
        if fv is None:
            return None
        if self._ratio is not None:
            fv = float(apply_value_ratio(fv, self._ratio))
        if not math.isfinite(fv):
            return None
        return round(fv, self._precision) if self._precision is not None else fv

    async def async_set_native_value(self, value: float) -> None:
        val = safe_float(value)
        if val is None or not math.isfinite(val):
            return
        lo = getattr(self, "_attr_native_min_value", None)
        hi = getattr(self, "_attr_native_max_value", None)
        if lo is not None and math.isfinite(lo):
            val = max(float(lo), val)
        if hi is not None and math.isfinite(hi):
            val = min(float(hi), val)
        if self._ratio is not None:
            val = invert_value_ratio(val, self._ratio)
            if not math.isfinite(val):
                return
        out: Any = round(val) if self._int else val
        await self.async_set_roles({"value": out})


async_setup_entry = make_platform_setup("number", UniHomeNumber, esphome=True)
