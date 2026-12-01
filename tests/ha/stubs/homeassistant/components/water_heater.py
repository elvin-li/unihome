from homeassistant.components._base import Entity, IntFlag

STATE_ECO = "eco"


class WaterHeaterEntityFeature(IntFlag):
    TARGET_TEMPERATURE = 1
    OPERATION_MODE = 2
    AWAY_MODE = 4
    ON_OFF = 8


class WaterHeaterEntity(Entity):
    pass
