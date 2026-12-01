"""Fan platform: fans and air purifiers."""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature

from .entity import UniHomeEntity, async_setup_platform_entities


def pct_from_speed(v: Any, lo: int, hi: int) -> int | None:
    # floor here and ceil in speed_from_pct, so a percentage read back maps to the same speed
    if v is None:
        return None
    n = hi - lo + 1
    return max(0, min(100, (int(v) - lo + 1) * 100 // n))


def speed_from_pct(pct: int, lo: int, hi: int) -> int:
    n = hi - lo + 1
    return max(lo, min(hi, lo - 1 + math.ceil(pct * n / 100)))


class UniHomeFan(UniHomeEntity, FanEntity):
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        sr = self.desc_opts.get("speed_range")
        self._speed = (int(sr[0]), int(sr[1])) if sr and self.has("speed") else None
        # presets: fan level list, else working mode list
        self._preset_role = "fan_level" if self.vlist("fan_level") else ("mode" if self.vlist("mode") else None)
        f = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if self._speed:
            f |= FanEntityFeature.SET_SPEED
            self._attr_speed_count = self._speed[1] - self._speed[0] + 1
        if self._preset_role:
            f |= FanEntityFeature.PRESET_MODE
        if self.has("swing"):
            f |= FanEntityFeature.OSCILLATE
        self._attr_supported_features = f

    @property
    def is_on(self) -> bool | None:
        v = self.pv("on")
        return None if v is None else bool(v)

    @property
    def percentage(self) -> int | None:
        if not self._speed:
            return None
        if self.pv("on") is False:
            return 0
        return pct_from_speed(self.pv("speed"), *self._speed)

    @property
    def preset_modes(self) -> list[str] | None:
        return [d for _, d in self.vlist(self._preset_role)] if self._preset_role else None

    @property
    def preset_mode(self) -> str | None:
        if not self._preset_role:
            return None
        v = self.pv(self._preset_role)
        return None if v is None else self.describe(self._preset_role, v)

    @property
    def oscillating(self) -> bool | None:
        v = self.pv("swing")
        return None if v is None else bool(v)

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None,
                            **kwargs: Any) -> None:
        values: dict[str, Any] = {"on": True}
        if percentage is not None and self._speed:
            if percentage == 0:
                await self.async_turn_off()
                return
            values["speed"] = speed_from_pct(percentage, *self._speed)
        if preset_mode is not None and self._preset_role:
            values[self._preset_role] = self.lookup(self._preset_role, preset_mode)
        await self.async_set_roles(values)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({"on": False})

    async def async_set_percentage(self, percentage: int) -> None:
        await self.async_turn_on(percentage=percentage)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_turn_on(preset_mode=preset_mode)

    async def async_oscillate(self, oscillating: bool) -> None:
        await self.async_set_roles({"swing": oscillating})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "fan", UniHomeFan)
