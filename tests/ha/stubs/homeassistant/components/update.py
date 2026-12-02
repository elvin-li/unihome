from homeassistant.components._base import Entity, IntFlag, StrEnum


class UpdateDeviceClass(StrEnum):
    FIRMWARE = "firmware"


class UpdateEntityFeature(IntFlag):
    INSTALL = 1
    SPECIFIC_VERSION = 2
    PROGRESS = 4
    BACKUP = 8
    RELEASE_NOTES = 16


class UpdateEntity(Entity):
    pass
