from homeassistant.components._base import Entity, StrEnum


class BinarySensorDeviceClass(StrEnum):
    DOOR = "door"
    MOTION = "motion"
    OCCUPANCY = "occupancy"
    MOISTURE = "moisture"
    SMOKE = "smoke"
    GAS = "gas"
    BATTERY_CHARGING = "battery_charging"


class BinarySensorEntity(Entity):
    pass
