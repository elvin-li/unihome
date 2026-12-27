"""Cover platform: curtains, window openers, airers."""
from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from homeassistant.components.cover import CoverDeviceClass, CoverEntity, CoverEntityFeature

try:
    from homeassistant.components.cover import CoverServiceArgument as _CSA

    ATTR_POSITION = _CSA.POSITION
    ATTR_TILT_POSITION = _CSA.TILT_POSITION
except ImportError:
    from homeassistant.components.cover import ATTR_POSITION, ATTR_TILT_POSITION
from homeassistant.core import callback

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


@lru_cache(maxsize=256)
def _motor_word_re(word: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z]){re.escape(word)}(?![a-z])")


def _find_motor_cmd(vlist: list[tuple[Any, str]], texts: list[str]) -> Any | None:
    """Resolve the first motor value-list item matching any text in *texts*."""
    if not vlist or not texts:
        return None
    for t in texts:
        want = str(t).strip().lower()
        for val, desc in vlist:
            if desc.strip().lower() == want:
                return val
    for t in texts:
        pat = _motor_word_re(str(t).strip().lower())
        for val, desc in vlist:
            if pat.search(desc.strip().lower()):
                return val
    return None


class UniHomeCover(UniHomeEntity, CoverEntity):
    __slots__ = (
        "_cur_range",
        "_cur_tilt_range",
        "_deviated",
        "_motor",
        "_motor_reverse",
        "_pos_map",
        "_pos_reverse",
        "_range",
        "_target2current",
        "_tilt_range",
        "_view_cache",
    )

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_device_class = coerce_device_class(CoverDeviceClass, desc.device_class)
        self._motor = dict(o.get("motor_values") or {})
        motor_vlist = self.vlist("motor") if self.has("motor") else []
        if motor_vlist:
            for role, opt_key in (("open", "open_texts"), ("close", "close_texts")):
                texts = o.get(opt_key)
                if isinstance(texts, (list, tuple)) and texts:
                    found = _find_motor_cmd(motor_vlist, list(texts))
                    if found is not None:
                        self._motor[role] = found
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
        dev_f = safe_float(o.get("deviated_position"))
        self._deviated = int(dev_f) if dev_f is not None else 0
        pr = o.get("position_range")
        p0 = safe_float(pr[0]) if isinstance(pr, (list, tuple)) and len(pr) >= 2 else None
        p1 = safe_float(pr[1]) if isinstance(pr, (list, tuple)) and len(pr) >= 2 else None
        self._range = (p0, p1) if p0 is not None and p1 is not None else (0.0, 100.0)
        pr_pos = self.prange("position")
        self._cur_range = (pr_pos[0], pr_pos[1]) if pr_pos and pr_pos[1] > pr_pos[0] else self._range
        tr = o.get("tilt_range")
        t0 = safe_float(tr[0]) if isinstance(tr, (list, tuple)) and len(tr) >= 2 else None
        t1 = safe_float(tr[1]) if isinstance(tr, (list, tuple)) and len(tr) >= 2 else None
        self._tilt_range = (t0, t1) if t0 is not None and t1 is not None else (0.0, 100.0)
        pr_tilt = self.prange("tilt_position")
        self._cur_tilt_range = (pr_tilt[0], pr_tilt[1]) if pr_tilt and pr_tilt[1] > pr_tilt[0] else self._tilt_range
        f = CoverEntityFeature(0)
        if "open" in self._motor or self.has_action("open"):
            f |= CoverEntityFeature.OPEN
        if "close" in self._motor or self.has_action("close"):
            f |= CoverEntityFeature.CLOSE
        if "stop" in self._motor or self.has_action("stop"):
            f |= CoverEntityFeature.STOP
        if self.has("target_position"):
            f |= CoverEntityFeature.SET_POSITION | CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        if self.has("target_tilt_position"):
            f |= CoverEntityFeature.SET_TILT_POSITION
        self._attr_supported_features = f
        self._view_cache: dict[str, Any] | None = None

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind == "display":
            self._view_cache = None
        super()._on_push(kind, payload)

    @property
    def _view(self) -> dict[str, Any]:
        if getattr(getattr(self, "rt", None), "entry", None) is None:
            return self.rt.display(self.unique_id, "cover") or {}
        cached = getattr(self, "_view_cache", None)
        if cached is None:
            cached = self._view_cache = self.rt.display(self.unique_id, "cover") or {}
        return cached

    def _position_with_view(self, view: Mapping[str, Any]) -> int | None:
        use_target = (self._target2current and self.has("target_position")) or not self.has("position")
        v = self.pv("target_position") if use_target else self.pv("position")
        fv = safe_float(v)
        if fv is None:
            return None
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
    def current_cover_position(self) -> int | None:
        return self._position_with_view(self._view)

    @property
    def current_cover_tilt_position(self) -> int | None:
        use_target = not self.has("tilt_position")
        if use_target and not self.has("target_tilt_position"):
            return None
        v = self.pv("target_tilt_position") if use_target else self.pv("tilt_position")
        fv = safe_float(v)
        if fv is None:
            return None
        rng = self._tilt_range if use_target else self._cur_tilt_range
        return scale_to_ha(fv, *rng)

    @property
    def is_closed(self) -> bool | None:
        view = self._view
        rev = bool(self._pos_reverse) ^ bool(view.get("reverse"))
        s = self._status_word()
        if s:
            if "closed" in s:
                return not rev
            if "opened" in s or s == "open":
                return rev
            if any(w in s for w in ("lower limit", "lowest", "floor", "bottom")):
                return not rev
            if any(w in s for w in ("upper limit", "highest", "ceiling", "top")):
                return rev
        p = self._position_with_view(view)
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
            return any(w in s for w in ("opening", "rising", "going up", "ascending"))
        return any(
            w in s for w in ("closing", "lowering", "going down", "falling", "dropping", "declining", "descending")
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
        elif self.has_action(motor_cmd):
            await self.async_run_action(motor_cmd)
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
        elif self.has_action("stop"):
            await self.async_run_action("stop")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        fv = safe_float(kwargs.get(ATTR_POSITION))
        if fv is None:
            return
        pos_rev = bool(self._pos_reverse) ^ bool(self._view.get("reverse"))
        pos = cover_target(round(fv), pos_rev)
        await self.async_set_roles({"target_position": scale_from_ha(pos, *self._range)})

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        fv = safe_float(kwargs.get(ATTR_TILT_POSITION))
        if fv is None or not self.has("target_tilt_position"):
            return
        await self.async_set_roles({"target_tilt_position": scale_from_ha(round(fv), *self._tilt_range)})


async_setup_entry = make_platform_setup("cover", UniHomeCover, esphome=True)
