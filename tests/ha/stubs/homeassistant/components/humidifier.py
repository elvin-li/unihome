from homeassistant.components._base import Entity, IntFlag, StrEnum


class HumidifierDeviceClass(StrEnum):
    HUMIDIFIER = "humidifier"
    DEHUMIDIFIER = "dehumidifier"


class HumidifierEntityFeature(IntFlag):
    MODES = 1


class HumidifierEntity(Entity):
    pass
