from homeassistant.components._base import Entity, StrEnum


class TextMode(StrEnum):
    TEXT = "text"
    PASSWORD = "password"


class TextEntity(Entity):
    pass
