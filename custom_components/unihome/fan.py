"""Fan platform: fans and air purifiers."""
from __future__ import annotations

import math
import re
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature

from unihome.core.spec import INT_FORMATS
from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    const_role_method,
    make_platform_setup,
    set_role_arg_method,
)
from .entity import UniHomeEntity, _value_matches, role_ref

_AUTO_LEVEL_RE = re.compile(r"[\s_-]+")

_FORWARD_WORDS = ("forward", "fwd", "normal", "clockwise", "cw", "正转", "顺时针")
_REVERSE_WORDS = ("reverse", "rev", "counter", "anticlockwise", "ccw", "backward", "back", "反转", "逆时针")


def pct_from_speed(v: Any, lo: int, hi: int, step: int = 1) -> int | None:
    # floor here and ceil in speed_from_pct, so a percentage read back maps to the same speed
    fv = safe_float(v)
    if fv is None or hi < lo:
        return None
    iv = round(fv)
    step_f = safe_float(step)
    step = max(1, int(round(step_f))) if step_f is not None else 1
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
    _levels: tuple[tuple[Any, str], ...] = ()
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
            lo_f = safe_float(sr[0]) if len(sr) >= 2 else None
            hi_f = safe_float(sr[1]) if len(sr) >= 2 else None
            if lo_f is not None and hi_f is not None and hi_f >= lo_f:
                self._speed = (int(round(lo_f)), int(round(hi_f)))
                self._speed_step = step
            else:
                self._speed = None
                self._speed_step = 1
        else:
            self._speed = None
            self._speed_step = 1
        fl_vlist = self.vlist("fan_level") if not self._speed and not self.has("speed") else []
        if fl_vlist:
            levels = [
                (val, label)
                for val, label in fl_vlist
                if _AUTO_LEVEL_RE.sub("", str(label)).lower() not in ("auto", "自动")
            ]
            levels.sort(
                key=lambda item: (0, item[0])
                if isinstance(item[0], (int, float)) and not isinstance(item[0], bool)
                else (1, str(item[0]))
            )
            self._levels = tuple(levels)
        else:
            self._levels = ()
        # Presets: fan_level when continuous speed drives percentage, else mode when discrete levels drive speed
        if self._levels:
            self._preset_role = "mode" if self.vlist("mode") else None
        else:
            self._preset_role = "fan_level" if self.vlist("fan_level") else ("mode" if self.vlist("mode") else None)
        f = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if self._speed:
            f |= FanEntityFeature.SET_SPEED
            steps = max(1, (self._speed[1] - self._speed[0]) // self._speed_step + 1)
            self._attr_speed_count = min(100, steps)
        elif self._levels:
            f |= FanEntityFeature.SET_SPEED
            self._attr_speed_count = len(self._levels)
        if self._preset_role:
            f |= FanEntityFeature.PRESET_MODE
        if self.has("swing"):
            f |= FanEntityFeature.OSCILLATE
        if self.has("direction"):
            f |= FanEntityFeature.DIRECTION
        self._attr_supported_features = f

    @property
    def is_on(self) -> bool | None:
        return safe_bool(self.pv("on"))

    @property
    def oscillating(self) -> bool | None:
        return safe_bool(self.pv("swing"))

    @property
    def percentage(self) -> int | None:
        if not self._speed and not self._levels:
            return None
        if safe_bool(self.pv("on")) is False:
            return 0
        if self._speed:
            return pct_from_speed(self.pv("speed"), *self._speed, self._speed_step)
        lv = self.pv("fan_level")
        if lv is None:
            return None
        for idx, (val, _lbl) in enumerate(self._levels):
            if val == lv or _value_matches(val, lv):
                return round(100 * (idx + 1) / len(self._levels))
        return None

    @property
    def current_direction(self) -> str | None:
        if not self.has("direction"):
            return None
        v = self.pv("direction")
        if v is None:
            return None
        if self.vlist("direction"):
            desc = self.describe("direction", v)
            if isinstance(desc, str) and desc.strip():
                low = desc.strip().lower()
                if any(w in low for w in _REVERSE_WORDS):
                    return "reverse"
                if any(w in low for w in _FORWARD_WORDS):
                    return "forward"
            return None
        if isinstance(v, bool):
            return "reverse" if v else "forward"
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if v == 0:
                return "forward"
            if v == 1:
                return "reverse"
            return None
        if isinstance(v, str):
            low = v.strip().lower()
            if low in ("reverse", "rev", "ccw", "backward", "1", "true"):
                return "reverse"
            if low in ("forward", "fwd", "cw", "normal", "0", "false"):
                return "forward"
        return None

    @property
    def preset_modes(self) -> list[str] | None:
        return self.vlist_descriptions(self._preset_role) if self._preset_role else None

    @property
    def preset_mode(self) -> str | None:
        if not self._preset_role:
            return None
        try:
            return self.pv_describe(self._preset_role)
        except (ValueError, TypeError):
            return None

    async def async_set_direction(self, direction: str) -> None:
        if not self.has("direction"):
            return
        want = str(direction).strip().lower()
        vlist = self.vlist("direction")
        if vlist:
            for val, desc in vlist:
                if desc.strip().lower() == want:
                    await self.async_set_roles({"direction": val})
                    return
            if want in ("forward", "reverse"):
                words = _REVERSE_WORDS if want == "reverse" else _FORWARD_WORDS
                for val, desc in vlist:
                    d_low = desc.strip().lower()
                    if any(w in d_low for w in words) and (
                        want == "reverse" or not any(rw in d_low for rw in _REVERSE_WORDS)
                    ):
                        await self.async_set_roles({"direction": val})
                        return
            raise ValueError(f"{direction!r} is not a valid direction")
        if want not in ("forward", "reverse"):
            raise ValueError(f"{direction!r} is not a valid direction")
        spec_for = getattr(getattr(self.rt, "hub", None), "spec_for", None)
        spec = spec_for(self.did) if callable(spec_for) else None
        ref = role_ref(self.desc, "direction")
        prop = spec.prop(*ref) if (spec is not None and ref is not None) else None
        fmt = getattr(prop, "format", None)
        if fmt == "string":
            out: Any = want
        elif fmt in INT_FORMATS:
            out = 1 if want == "reverse" else 0
        else:
            out = want == "reverse"
        await self.async_set_roles({"direction": out})

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None,
                            **kwargs: Any) -> None:
        values: dict[str, Any] = {} if self.desc_opts.get("ignore_fan_switch") else {"on": True}
        if percentage is not None and (self._speed or self._levels):
            if percentage <= 0:
                await self.async_turn_off()
                return
            if self._speed:
                values["speed"] = speed_from_pct(percentage, *self._speed, self._speed_step)
            else:
                idx = max(0, min(len(self._levels) - 1, math.ceil(percentage * len(self._levels) / 100) - 1))
                values["fan_level"] = self._levels[idx][0]
        if preset_mode is not None and self._preset_role:
            values[self._preset_role] = self.lookup(self._preset_role, preset_mode)
        await self.async_set_roles(values)

    async def async_set_percentage(self, percentage: int) -> None:
        await self.async_turn_on(percentage=percentage)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_turn_on(preset_mode=preset_mode)


async_setup_entry = make_platform_setup("fan", UniHomeFan, esphome=True)
