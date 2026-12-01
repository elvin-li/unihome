from homeassistant.components._base import Entity, IntFlag, StrEnum


class AlarmControlPanelState(StrEnum):
    DISARMED = "disarmed"
    ARMED_HOME = "armed_home"
    ARMED_AWAY = "armed_away"
    ARMED_NIGHT = "armed_night"
    TRIGGERED = "triggered"


class AlarmControlPanelEntityFeature(IntFlag):
    ARM_HOME = 1
    ARM_AWAY = 2
    ARM_NIGHT = 4
    TRIGGER = 8


class AlarmControlPanelEntity(Entity):
    pass
