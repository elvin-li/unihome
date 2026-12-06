"""Fan platform: fans and air purifiers."""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    const_role_method,
    make_platform_setup,
    set_role_arg_method,
)
from .entity import UniHomeEntity


def pct_from_speed(v: Any, lo: int, hi: int, step: int = 1) -> int | None:
    # floor here and ceil in speed_from_pct, so a percentage read back maps to the same speed
    fv = safe_float(v)
    if fv is None or hi < lo:
        return None
    iv = round(fv)
    step = max(1, int(step))
    if step == 1:
        n = hi - lo + 1
        return max(0, min(100, (iv - lo + 1) * 100 // n))
    if iv < lo:
        return 0
    steps = max(1, (hi - lo) // step + 1)
    idx = max(0, min(steps - 1, round((iv - lo) / step)))
    return max(0, min(100, (idx + 1) * 100 // steps))


def speed_from_pct(pct: Any, lo: int, hi: int, step: int = 1) -> int:
    if hi <= lo:
        return lo
    fp = safe_float(pct)
    p = 0.0 if fp is None else fp
    step = max(1, int(step))
    if step == 1:
        n = hi - lo + 1
        return max(lo, min(hi, lo - 1 + math.ceil(p * n / 100)))
    steps = max(1, (hi - lo) // step + 1)
    idx = max(0, min(steps - 1, math.ceil(p * steps / 100) - 1))
    return max(lo, min(hi, lo + idx * step))


class UniHomeFan(UniHomeEntity, FanEntity):
    _enable_turn_on_off_backwards_compatibility = False
    _speed: tuple[int, int] | None = None
    _speed_step: int = 1
    _preset_role: str | None = None

    async_turn_off = const_role_method("on", False)
    async_oscillate = set_role_arg_method("swing", "oscillating")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        sr = self.desc_opts.get("speed_range")
        if sr and self.has("speed"):
            pr = self.prange("speed")
            raw_step = sr[2] if len(sr) > 2 and sr[2] else (pr[2] if pr and pr[2] else 1)
            sf = safe_float(raw_step)
            step = max(1, int(round(sf))) if sf is not None and sf > 0 else 1
            lo, hi = int(sr[0]), int(sr[1])
            self._speed = (lo, hi) if hi >= lo else None
            self._speed_step = step
        else:
            self._speed = None
            self._speed_step = 1
        # presets: fan level list, else working mode list
        self._preset_role = "fan_level" if self.vlist("fan_level") else ("mode" if self.vlist("mode") else None)
        # TURN_ON / TURN_OFF exist from HA 2024.8; the floor is 2024.7, where turn_on/off need no flag.
        f = FanEntityFeature(0)
        for flag in ("TURN_ON", "TURN_OFF"):
            f |= getattr(FanEntityFeature, flag, FanEntityFeature(0))
        if self._speed:
            f |= FanEntityFeature.SET_SPEED
            steps = max(1, (self._speed[1] - self._speed[0]) // self._speed_step + 1)
            self._attr_speed_count = min(100, steps)
        if self._preset_role:
            f |= FanEntityFeature.PRESET_MODE
        if self.has("swing"):
            f |= FanEntityFeature.OSCILLATE
        self._attr_supported_features = f

    @property
    def is_on(self) -> bool | None:
        return safe_bool(self.pv("on"))

    @property
    def oscillating(self) -> bool | None:
        return safe_bool(self.pv("swing"))

    @property
    def percentage(self) -> int | None:
        if not self._speed:
            return None
        if safe_bool(self.pv("on")) is False:
            return 0
        return pct_from_speed(self.pv("speed"), *self._speed, self._speed_step)

    @property
    def preset_modes(self) -> list[str] | None:
        return self.vlist_descriptions(self._preset_role) if self._preset_role else None

    @property
    def preset_mode(self) -> str | None:
        return self.pv_describe(self._preset_role) if self._preset_role else None

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None,
                            **kwargs: Any) -> None:
        values: dict[str, Any] = {"on": True}
        if percentage is not None and self._speed:
            if percentage == 0:
                await self.async_turn_off()
                return
            values["speed"] = speed_from_pct(percentage, *self._speed, self._speed_step)
        if preset_mode is not None and self._preset_role:
            values[self._preset_role] = self.lookup(self._preset_role, preset_mode)
        await self.async_set_roles(values)

    async def async_set_percentage(self, percentage: int) -> None:
        await self.async_turn_on(percentage=percentage)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_turn_on(preset_mode=preset_mode)


async_setup_entry = make_platform_setup("fan", UniHomeFan, esphome=True)
