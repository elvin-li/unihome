from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components._base import Entity, StrEnum
from homeassistant.helpers.entity import EntityDescription


class BinarySensorDeviceClass(StrEnum):
    CONNECTIVITY = "connectivity"
    DOOR = "door"
    MOTION = "motion"
    OCCUPANCY = "occupancy"
    MOISTURE = "moisture"
    SMOKE = "smoke"
    GAS = "gas"
    SAFETY = "safety"
    BATTERY_CHARGING = "battery_charging"


@dataclass(frozen=True)
class BinarySensorEntityDescription(EntityDescription):
    device_class: BinarySensorDeviceClass | str | None = None


class BinarySensorEntity(Entity):
    _attr_is_on: bool | None = None

    @property
    def is_on(self) -> bool | None:
        return self._attr_is_on
