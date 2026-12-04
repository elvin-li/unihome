"""Cover platform: curtains, window openers, airers."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.cover import ATTR_POSITION, CoverDeviceClass, CoverEntity, CoverEntityFeature

from ._platform_helpers import linear_scale, make_platform_setup
from .display import cover_position, cover_target
from .entity import UniHomeEntity, coerce_device_class


def scale_to_ha(v: Any, lo: float, hi: float) -> int | None:
    scaled = linear_scale(v, lo, hi, 0.0, 100.0)
    return None if scaled is None else round(scaled)


def scale_from_ha(p: int, lo: float, hi: float) -> int:
    scaled = linear_scale(p, 0.0, 100.0, lo, hi)
    assert scaled is not None
    return round(scaled)


class UniHomeCover(UniHomeEntity, CoverEntity):
    _motor: dict[str, Any] = {}
    _range: tuple[float, float] = (0.0, 100.0)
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
        self._pos_map = {int(k): v for k, v in raw_map.items()} if isinstance(raw_map, Mapping) else {}
        self._target2current = bool(o.get("target2current_position"))
        dev = o.get("deviated_position")
        self._deviated = int(dev) if isinstance(dev, (int, float)) and not isinstance(dev, bool) else 0
        pr = o.get("position_range") or (0, 100)
        self._range = (float(pr[0]), float(pr[1]))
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
        return self.rt.display(self.unique_id, "cover")

    @property
    def current_cover_position(self) -> int | None:
        use_target = self._target2current or not self.has("position")
        v = self.pv("target_position") if use_target else self.pv("position")
        if v is None:
            return None
        view = self._view
        rev = bool(self._pos_reverse) ^ bool(view["reverse"])
        dead = max(int(view.get("dead_zone") or 0), self._deviated)
        if not use_target and self._pos_map:
            try:
                iv = int(v)
            except (TypeError, ValueError):
                iv = None
            if iv is not None and iv in self._pos_map:
                ha_pos = max(0, min(100, round(float(self._pos_map[iv]))))
                return cover_position(ha_pos, dead, rev)
        return cover_position(scale_to_ha(v, *self._range), dead, rev)

    @property
    def is_closed(self) -> bool | None:
        rev = bool(self._pos_reverse) ^ bool(self._view["reverse"])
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
        if bool(self._pos_reverse) ^ bool(self._view["reverse"]):
            opening = not opening
        words = ("opening", "rising", "going up") if opening else ("closing", "lowering", "going down")
        return any(w in s for w in words)

    @property
    def is_opening(self) -> bool | None:
        return self._moving(True)

    @property
    def is_closing(self) -> bool | None:
        return self._moving(False)

    async def _move(self, cmd: str, fallback_pos: int) -> None:
        view_rev = bool(self._view["reverse"])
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
        pos_rev = bool(self._pos_reverse) ^ bool(self._view["reverse"])
        pos = cover_target(int(kwargs[ATTR_POSITION]), pos_rev)
        await self.async_set_roles({"target_position": scale_from_ha(pos, *self._range)})


async_setup_entry = make_platform_setup("cover", UniHomeCover)
