"""Vacuum platform."""
from __future__ import annotations

from typing import Any

from homeassistant.components import vacuum as ha_vacuum
from homeassistant.components.vacuum import StateVacuumEntity, VacuumEntityFeature

from .entity import UniHomeEntity, async_setup_platform_entities

# HA >= 2025.1 uses VacuumActivity + ``activity``; older releases use string ``state``.
VacuumActivity = getattr(ha_vacuum, "VacuumActivity", None)

_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("error", "fault", "abnormal"), "error"),
    (("go charging", "returning", "go home", "back"), "returning"),
    (("charging", "charged", "dock", "full"), "docked"),
    (("pause",), "paused"),
    (("sweep", "clean", "mop", "working", "busy"), "cleaning"),
    (("idle", "sleep", "standby", "wait"), "idle"),
)


def activity_word(description: str) -> str | None:
    d = description.lower()
    for words, act in _WORDS:
        if any(w in d for w in words):
            return act
    return None


class UniHomeVacuum(UniHomeEntity, StateVacuumEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        f = VacuumEntityFeature.STATE | VacuumEntityFeature.START
        if self.has_action("stop"):
            f |= VacuumEntityFeature.STOP
        if self.has_action("pause"):
            f |= VacuumEntityFeature.PAUSE
        if self.has_action("dock"):
            f |= VacuumEntityFeature.RETURN_HOME
        if self.vlist("fan_level"):
            f |= VacuumEntityFeature.FAN_SPEED
        self._attr_supported_features = f

    def _word(self) -> str | None:
        v = self.pv("status")
        if v is None:
            return None
        return activity_word(self.describe("status", v) or "")

    if VacuumActivity is not None:
        @property
        def activity(self) -> Any:
            w = self._word()
            return VacuumActivity(w) if w else None
    else:  # pragma: no cover - old HA
        @property
        def state(self) -> str | None:
            return self._word()

    @property
    def fan_speed_list(self) -> list[str]:
        return [d for _, d in self.vlist("fan_level")]

    @property
    def fan_speed(self) -> str | None:
        v = self.pv("fan_level")
        return None if v is None else self.describe("fan_level", v)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        b = self.pv("battery")
        return {"battery_level": b} if b is not None else None

    async def async_start(self) -> None:
        await self.async_run_action("start")

    async def async_stop(self, **kwargs: Any) -> None:
        await self.async_run_action("stop")

    async def async_pause(self) -> None:
        await self.async_run_action("pause")

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self.async_run_action("dock")

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        await self.async_set_roles({"fan_level": self.lookup("fan_level", fan_speed)})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "vacuum", UniHomeVacuum)
