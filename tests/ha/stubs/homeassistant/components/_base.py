from enum import Enum, IntFlag

from homeassistant.helpers.entity import Entity


class StrEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


__all__ = ["Entity", "StrEnum", "IntFlag"]
