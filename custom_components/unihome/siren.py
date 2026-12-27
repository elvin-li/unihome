"""Siren platform: MIoT audible/visual alarms with optional tone, volume, and duration."""
from __future__ import annotations

from typing import Any

from homeassistant.components.siren import SirenEntity, SirenEntityFeature

try:
    from homeassistant.components.siren import SirenServiceArgument as _SSA

    ATTR_DURATION = _SSA.DURATION
    ATTR_TONE = _SSA.TONE
    ATTR_VOLUME_LEVEL = _SSA.VOLUME_LEVEL
except ImportError:
    from homeassistant.components.siren import ATTR_DURATION, ATTR_TONE, ATTR_VOLUME_LEVEL
from homeassistant.const import STATE_ON
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import linear_scale, make_platform_setup
from .entity import UniHomeEntity


class UniHomeSiren(UniHomeEntity, RestoreEntity, SirenEntity):
    """MIoT primary siren / audible-visual alarm entity."""

    __slots__ = ("_dur_range", "_restored", "_tones", "_vol_range")

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        opts = self.desc_opts
        self._restored: bool | None = None
        tones = list(opts.get("available_tones") or ())
        self._tones = tones or None
        if self._tones:
            self._attr_available_tones = self._tones
        vr = opts.get("volume_range")
        v0 = safe_float(vr[0]) if isinstance(vr, (list, tuple)) and len(vr) >= 2 else None
        v1 = safe_float(vr[1]) if isinstance(vr, (list, tuple)) and len(vr) >= 2 else None
        self._vol_range: tuple[float, float] = (v0, v1) if v0 is not None and v1 is not None else (0.0, 100.0)
        dr = opts.get("duration_range")
        d0 = safe_float(dr[0]) if isinstance(dr, (list, tuple)) and len(dr) >= 2 else None
        d1 = safe_float(dr[1]) if isinstance(dr, (list, tuple)) and len(dr) >= 2 else None
        self._dur_range: tuple[float, float] | None = (d0, d1) if d0 is not None and d1 is not None else None

        features = SirenEntityFeature(0)
        if self.has("on") or self.has_action("turn_on"):
            features |= SirenEntityFeature.TURN_ON
        if self.has("on") or self.has_action("turn_off"):
            features |= SirenEntityFeature.TURN_OFF
        if self.has("tone") and self._tones:
            features |= SirenEntityFeature.TONES
        if self.has("volume"):
            features |= SirenEntityFeature.VOLUME_SET
        if self.has("duration"):
            features |= SirenEntityFeature.DURATION
        self._attr_supported_features = features

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.has("on"):
            val = await self.async_restore_last_value("on")
            if val is not None:
                self._restored = val == STATE_ON

    @property
    def is_on(self) -> bool | None:
        if not self.has("on"):
            return self._restored
        v = safe_bool(self.pv("on"))
        if v is None:
            return self._restored
        self._restored = None
        return v

    async def async_turn_on(self, **kwargs: Any) -> None:
        writes: dict[str, Any] = {}
        if ATTR_TONE in kwargs and self.has("tone"):
            tone_arg = kwargs[ATTR_TONE]
            try:
                writes["tone"] = self.lookup("tone", str(tone_arg))
            except Exception:
                writes["tone"] = tone_arg
        if ATTR_VOLUME_LEVEL in kwargs and self.has("volume"):
            lvl = safe_float(kwargs[ATTR_VOLUME_LEVEL])
            if lvl is not None:
                lo, hi = self._vol_range
                scaled = linear_scale(lvl, 0.0, 1.0, float(lo), float(hi))
                if scaled is not None:
                    writes["volume"] = round(scaled)
        if ATTR_DURATION in kwargs and self.has("duration"):
            dur = safe_float(kwargs[ATTR_DURATION])
            if dur is not None:
                if self._dur_range is not None:
                    d_lo, d_hi = self._dur_range
                    dur = max(float(d_lo), min(float(d_hi), dur))
                writes["duration"] = round(dur)
        if self.has("on"):
            writes["on"] = True
        if writes:
            await self.async_set_roles(writes)
        if self.has_action("turn_on") and not self.has("on"):
            await self.async_run_action("turn_on")
        self._restored = True
        if getattr(self, "hass", None) is not None and not self.has("on"):
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        if self.has("on"):
            await self.async_set_roles({"on": False})
        elif self.has_action("turn_off"):
            await self.async_run_action("turn_off")
        self._restored = False
        if getattr(self, "hass", None) is not None and not self.has("on"):
            self.async_write_ha_state()


async_setup_entry = make_platform_setup("siren", UniHomeSiren)
