"""Media player platform: speakers, TVs and anything with a play-control service."""
from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)

from .entity import UniHomeEntity, async_setup_platform_entities

F = MediaPlayerEntityFeature


class UniHomeMediaPlayer(UniHomeEntity, MediaPlayerEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        f = F(0)
        for role, flag in (("play", F.PLAY), ("pause", F.PAUSE), ("next", F.NEXT_TRACK),
                           ("previous", F.PREVIOUS_TRACK), ("power_on", F.TURN_ON),
                           ("power_off", F.TURN_OFF)):
            if self.has_action(role):
                f |= flag
        if self.has("volume"):
            f |= F.VOLUME_SET
        if self.has("mute"):
            f |= F.VOLUME_MUTE
        self._attr_supported_features = f
        model = (info.model or "").lower()
        self._attr_device_class = (MediaPlayerDeviceClass.TV if ".tv." in model or "television" in model
                                   else MediaPlayerDeviceClass.SPEAKER)

    def _vol_range(self) -> tuple[float, float]:
        r = self.prange("volume")
        return (r[0], r[1]) if r and r[1] > r[0] else (0.0, 100.0)

    @property
    def state(self) -> MediaPlayerState | None:
        if not self.available:
            return None
        v = self.pv("playing_state")
        if v is not None:
            d = (self.describe("playing_state", v) or str(v)).lower()
            if "pause" in d:
                return MediaPlayerState.PAUSED
            if "play" in d:
                return MediaPlayerState.PLAYING
            return MediaPlayerState.IDLE
        return MediaPlayerState.ON

    @property
    def volume_level(self) -> float | None:
        v = self.pv("volume")
        if v is None:
            return None
        lo, hi = self._vol_range()
        return max(0.0, min(1.0, (float(v) - lo) / (hi - lo)))

    @property
    def is_volume_muted(self) -> bool | None:
        v = self.pv("mute")
        return None if v is None else bool(v)

    async def async_set_volume_level(self, volume: float) -> None:
        lo, hi = self._vol_range()
        await self.async_set_roles({"volume": int(round(lo + max(0.0, min(1.0, volume)) * (hi - lo)))})

    async def async_mute_volume(self, mute: bool) -> None:
        await self.async_set_roles({"mute": bool(mute)})

    async def async_media_play(self) -> None:
        await self.async_run_action("play")

    async def async_media_pause(self) -> None:
        await self.async_run_action("pause")

    async def async_media_next_track(self) -> None:
        await self.async_run_action("next")

    async def async_media_previous_track(self) -> None:
        await self.async_run_action("previous")

    async def async_turn_on(self) -> None:
        await self.async_run_action("power_on")

    async def async_turn_off(self) -> None:
        await self.async_run_action("power_off")


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "media_player", UniHomeMediaPlayer)
