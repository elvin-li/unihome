from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def DeviceInfo(**kw: Any) -> dict[str, Any]:  # TypedDict in HA
    return dict(kw)


@dataclass
class DeviceEntry:
    id: str
    identifiers: set
    area_id: str | None = None


@dataclass
class DeviceRegistry:
    devices: dict = field(default_factory=dict)

    def async_get_device(self, identifiers: set) -> DeviceEntry | None:
        for d in self.devices.values():
            if d.identifiers & identifiers:
                return d
        return None

    def async_get_or_create(self, identifiers: set) -> DeviceEntry:
        d = self.async_get_device(identifiers)
        if d is None:
            d = DeviceEntry(id=f"dev{len(self.devices) + 1}", identifiers=set(identifiers))
            self.devices[d.id] = d
        return d

    def async_update_device(self, device_id: str, **kw: Any) -> None:
        for k, v in kw.items():
            setattr(self.devices[device_id], k, v)


def async_get(hass: Any) -> DeviceRegistry:
    return hass.data.setdefault("_device_registry", DeviceRegistry())
