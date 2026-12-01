from homeassistant.components._base import Entity, IntFlag, StrEnum


class VacuumActivity(StrEnum):
    CLEANING = "cleaning"
    DOCKED = "docked"
    IDLE = "idle"
    PAUSED = "paused"
    RETURNING = "returning"
    ERROR = "error"


class VacuumEntityFeature(IntFlag):
    PAUSE = 4
    STOP = 8
    RETURN_HOME = 16
    FAN_SPEED = 32
    BATTERY = 64
    STATE = 4096
    START = 8192


class StateVacuumEntity(Entity):
    pass
