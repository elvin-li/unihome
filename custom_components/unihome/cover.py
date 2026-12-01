"""Cover platform: curtains, window openers, airers."""
from __future__ import annotations

from typing import Any

from homeassistant.components.cover import ATTR_POSITION, CoverDeviceClass, CoverEntity, CoverEntityFeature

from .entity import UniHomeEntity, async_setup_platform_entities


def scale_to_ha(v: Any, lo: float, hi: float) -> int | None:
    if v is None:
        return None
    if hi <= lo:
        return None
    return max(0, min(100, round((float(v) - lo) * 100 / (hi - lo))))


def scale_from_ha(p: int, lo: float, hi: float) -> int:
    return int(round(lo + max(0, min(100, p)) * (hi - lo) / 100))


class UniHomeCover(UniHomeEntity, CoverEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        try:
            self._attr_device_class = CoverDeviceClass(desc.device_class) if desc.device_class else None
        except ValueError:
            self._attr_device_class = None
        self._motor: dict[str, Any] = dict(o.get("motor_values") or {})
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
    def current_cover_position(self) -> int | None:
        v = self.pv("position") if self.has("position") else self.pv("target_position")
        return scale_to_ha(v, *self._range)

    @property
    def is_closed(self) -> bool | None:
        p = self.current_cover_position
        return None if p is None else p == 0

    def _status_word(self) -> str:
        v = self.pv("status")
        return (self.describe("status", v) or "").lower() if v is not None else ""

    @property
    def is_opening(self) -> bool | None:
        s = self._status_word()
        return any(w in s for w in ("opening", "rising", "going up")) if s else None

    @property
    def is_closing(self) -> bool | None:
        s = self._status_word()
        return any(w in s for w in ("closing", "lowering", "going down")) if s else None

    async def _move(self, cmd: str, fallback_pos: int) -> None:
        if cmd in self._motor:
            await self.async_set_roles({"motor": self._motor[cmd]})
        elif self.has("target_position"):
            await self.async_set_roles({"target_position": scale_from_ha(fallback_pos, *self._range)})

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._move("open", 100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._move("close", 0)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        if "stop" in self._motor:
            await self.async_set_roles({"motor": self._motor["stop"]})

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self.async_set_roles({"target_position": scale_from_ha(kwargs[ATTR_POSITION], *self._range)})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "cover", UniHomeCover)
