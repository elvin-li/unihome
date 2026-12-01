from homeassistant.components._base import Entity, IntFlag


class NotifyEntityFeature(IntFlag):
    TITLE = 1


class NotifyEntity(Entity):
    pass
