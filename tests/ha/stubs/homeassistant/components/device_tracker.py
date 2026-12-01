from homeassistant.components._base import Entity, StrEnum


class SourceType(StrEnum):
    GPS = "gps"
    ROUTER = "router"
    BLUETOOTH = "bluetooth"
    BLUETOOTH_LE = "bluetooth_le"


class TrackerEntity(Entity):
    pass
