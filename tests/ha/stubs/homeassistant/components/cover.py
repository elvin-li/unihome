from homeassistant.components._base import Entity, IntFlag, StrEnum

ATTR_POSITION = "position"


class CoverDeviceClass(StrEnum):
    CURTAIN = "curtain"
    WINDOW = "window"
    SHADE = "shade"
    BLIND = "blind"


class CoverEntityFeature(IntFlag):
    OPEN = 1
    CLOSE = 2
    SET_POSITION = 4
    STOP = 8


class CoverEntity(Entity):
    pass
