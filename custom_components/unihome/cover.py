"""Cover platform: curtains, window openers, airers."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.cover import ATTR_POSITION, CoverDeviceClass, CoverEntity, CoverEntityFeature

from unihome.core.values import safe_float

from ._platform_helpers import linear_scale, make_platform_setup
from .core.display import cover_position, cover_target
from .entity import UniHomeEntity, coerce_device_class


def scale_to_ha(v: Any, lo: float, hi: float) -> int | None:
    fv = safe_float(v)
    if fv is None:
        return None
    scaled = linear_scale(fv, lo, hi, 0.0, 100.0)
    return None if scaled is None else round(scaled)


def scale_from_ha(p: int, lo: float, hi: float) -> int:
    scaled = linear_scale(p, 0.0, 100.0, lo, hi)
    assert scaled is not None
    return round(scaled)


class UniHomeCover(UniHomeEntity, CoverEntity):
    _motor: dict[str, Any] = {}
    _range: tuple[float, float] = (0.0, 100.0)
    _cur_range: tuple[float, float] = (0.0, 100.0)
    _motor_reverse: bool = False
    _pos_reverse: bool = False
    _pos_map: dict[int, Any] = {}
    _target2current: bool = False
    _deviated: int = 0

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_device_class = coerce_device_class(CoverDeviceClass, desc.device_class)
        self._motor = dict(o.get("motor_values") or {})
        self._motor_reverse = bool(o.get("motor_reverse"))
        self._pos_reverse = bool(o.get("position_reverse"))
        raw_map = o.get("cover_position_mapping") or {}
        pos_map: dict[int, Any] = {}
        if isinstance(raw_map, Mapping):
            for k, mv in raw_map.items():
                kf = safe_float(k)
                if kf is not None and kf.is_integer():
                    pos_map[int(kf)] = mv
        self._pos_map = pos_map
        self._target2current = bool(o.get("target2current_position"))
        dev = o.get("deviated_position")
        self._deviated = int(dev) if isinstance(dev, (int, float)) and not isinstance(dev, bool) else 0
        pr = o.get("position_range") or (0, 100)
        self._range = (float(pr[0]), float(pr[1]))
        pr_pos = self.prange("position")
        self._cur_range = (pr_pos[0], pr_pos[1]) if pr_pos and pr_pos[1] > pr_pos[0] else self._range
        f = CoverEntityFeature(0)
        if "open" in self._motor:
            f |= CoverEntityFeature.OPEN
        if "close" in self._motor:
            f |= CoverEntityFeature.CLOSE
        if "stop" in self._motor:
            f |= CoverEntityFeature.STOP
        if self.has("target_position"):
            f |= CoverEntityFeature.SET_POSITION | CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        self._attr_supported_features = f

    @property
    def _view(self) -> dict[str, Any]:
        return self.rt.display(self.unique_id, "cover") or {}

    @property
    def current_cover_position(self) -> int | None:
        use_target = (self._target2current and self.has("target_position")) or not self.has("position")
        v = self.pv("target_position") if use_target else self.pv("position")
        fv = safe_float(v)
        if fv is None:
            return None
        view = self._view
        rev = bool(self._pos_reverse) ^ bool(view.get("reverse"))
        dz = safe_float(view.get("dead_zone"))
        dead = max(0, int(dz) if dz is not None else 0, self._deviated)
        if not use_target and self._pos_map and fv.is_integer():
            iv = int(fv)
            if iv in self._pos_map:
                mf = safe_float(self._pos_map[iv])
                if mf is not None:
                    ha_pos = max(0, min(100, round(mf)))
                    return cover_position(ha_pos, dead, rev)
        rng = self._range if use_target else self._cur_range
        return cover_position(scale_to_ha(fv, *rng), dead, rev)

    @property
    def is_closed(self) -> bool | None:
        rev = bool(self._pos_reverse) ^ bool(self._view.get("reverse"))
        s = self._status_word()
        if s:
            if "closed" in s:
                return not rev
            if "opened" in s or s == "open":
                return rev
            if any(w in s for w in ("lower limit", "lowest", "floor")):
                return not rev
            if any(w in s for w in ("upper limit", "highest", "ceiling")):
                return rev
        p = self.current_cover_position
        return None if p is None else p == 0

    def _status_word(self) -> str:
        v = self.pv("status")
        return (self.describe("status", v) or "").lower() if v is not None else ""

    def _moving(self, opening: bool) -> bool | None:
        s = self._status_word()
        if not s:
            return None
        if bool(self._pos_reverse) ^ bool(self._view.get("reverse")):
            opening = not opening
        if opening:
            return any(w in s for w in ("opening", "rising", "going up"))
        return any(
            w in s for w in ("closing", "lowering", "going down", "falling", "dropping", "declining")
        ) or s == "down"

    @property
    def is_opening(self) -> bool | None:
        return self._moving(True)

    @property
    def is_closing(self) -> bool | None:
        return self._moving(False)

    async def _move(self, cmd: str, fallback_pos: int) -> None:
        view_rev = bool(self._view.get("reverse"))
        motor_rev = bool(self._motor_reverse) ^ view_rev
        pos_rev = bool(self._pos_reverse) ^ view_rev
        motor_cmd = {"open": "close", "close": "open"}.get(cmd, cmd) if motor_rev else cmd
        if motor_cmd in self._motor:
            await self.async_set_roles({"motor": self._motor[motor_cmd]})
        elif self.has("target_position"):
            pos = (100 - fallback_pos) if pos_rev else fallback_pos
            await self.async_set_roles({"target_position": scale_from_ha(pos, *self._range)})

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._move("open", 100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._move("close", 0)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        if "stop" in self._motor:
            await self.async_set_roles({"motor": self._motor["stop"]})

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        fv = safe_float(kwargs.get(ATTR_POSITION))
        if fv is None:
            return
        pos_rev = bool(self._pos_reverse) ^ bool(self._view.get("reverse"))
        pos = cover_target(round(fv), pos_rev)
        await self.async_set_roles({"target_position": scale_from_ha(pos, *self._range)})


async_setup_entry = make_platform_setup("cover", UniHomeCover, esphome=True)
