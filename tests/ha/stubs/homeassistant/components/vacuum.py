"""Stub for homeassistant.components.vacuum matching HA 2026.12."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components._base import Entity, IntFlag, StrEnum


class VacuumActivity(StrEnum):
    CLEANING = "cleaning"
    DOCKED = "docked"
    IDLE = "idle"
    PAUSED = "paused"
    RETURNING = "returning"
    ERROR = "error"


class VacuumEntityFeature(IntFlag):
    TURN_ON = 1
    TURN_OFF = 2
    PAUSE = 4
    STOP = 8
    RETURN_HOME = 16
    FAN_SPEED = 32
    STATUS = 128
    SEND_COMMAND = 256
    LOCATE = 512
    CLEAN_SPOT = 1024
    MAP = 2048
    STATE = 4096
    START = 8192
    CLEAN_AREA = 16384


class StateVacuumEntity(Entity):
    _attr_activity: VacuumActivity | None = None
    _attr_fan_speed: str | None = None
    _attr_fan_speed_list: list[str] = []

    @property
    def last_seen_segments(self):
        return None

    def async_create_segments_issue(self) -> None:
        return None

    @property
    def activity(self) -> VacuumActivity | None:
        return self._attr_activity

    @property
    def fan_speed(self) -> str | None:
        return self._attr_fan_speed

    @property
    def fan_speed_list(self) -> list[str]:
        return self._attr_fan_speed_list


@dataclass(slots=True)
class Segment:
    id: str
    name: str
    group: str | None = None
