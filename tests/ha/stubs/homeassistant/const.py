from enum import Enum

ATTR_TEMPERATURE = "temperature"
PERCENTAGE = "%"


class StrEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


class UnitOfTemperature(StrEnum):
    CELSIUS = "°C"
    FAHRENHEIT = "°F"
    KELVIN = "K"


class Platform(StrEnum):
    SWITCH = "switch"
    LIGHT = "light"

STATE_OFF = "off"
STATE_ON = "on"


class EntityCategory(StrEnum):
    CONFIG = "config"
    DIAGNOSTIC = "diagnostic"
