from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AreaEntry:
    id: str
    name: str


@dataclass
class AreaRegistry:
    areas: dict = field(default_factory=dict)

    def async_get_or_create(self, name: str) -> AreaEntry:
        for a in self.areas.values():
            if a.name == name:
                return a
        a = AreaEntry(id=name.lower().replace(" ", "_"), name=name)
        self.areas[a.id] = a
        return a


def async_get(hass: Any) -> AreaRegistry:
    return hass.data.setdefault("_area_registry", AreaRegistry())
