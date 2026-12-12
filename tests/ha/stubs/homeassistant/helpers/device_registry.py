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
    config_entries: set = field(default_factory=set)
    connections: set = field(default_factory=set)
    name: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    via_device_id: str | None = None
    attrs: dict = field(default_factory=dict)


@dataclass
class DeviceRegistry:
    devices: dict = field(default_factory=dict)

    def async_get(self, device_id: str) -> DeviceEntry | None:
        return self.devices.get(device_id)

    def async_get_device(
        self,
        identifiers: set | None = None,
        connections: set | None = None,
    ) -> DeviceEntry | None:
        id_set = set(identifiers) if identifiers else set()
        conn_set = set(connections) if connections else set()
        for d in self.devices.values():
            if id_set and (d.identifiers & id_set):
                return d
            if conn_set:
                d_conns = set(getattr(d, "connections", ()) or ()) | set(d.attrs.get("connections") or ())
                if d_conns & conn_set:
                    return d
        return None

    def async_get_or_create(self, *, identifiers: set | None = None, config_entry_id: str | None = None,
                            connections: set | None = None,
                            via_device_id: str | None = None, via_device: tuple | None = None,
                            **kw: Any) -> DeviceEntry:
        d = self.async_get_device(identifiers=identifiers, connections=connections)
        if d is None:
            d = DeviceEntry(
                id=f"dev{len(self.devices) + 1}",
                identifiers=set(identifiers or ()),
                connections=set(connections or ()),
            )
            self.devices[d.id] = d
        if config_entry_id:
            d.config_entries.add(config_entry_id)
        if connections:
            d.connections.update(connections)
        for k in ("name", "model", "manufacturer"):
            if kw.get(k) is not None:
                setattr(d, k, kw[k])
        if via_device_id is not None:
            d.via_device_id = via_device_id
        elif via_device is not None:
            parent = self.async_get_device({via_device})
            d.via_device_id = parent.id if parent else None
        d.attrs.update(kw)
        return d

    def async_update_device(self, device_id: str, **kw: Any) -> None:
        for k, v in kw.items():
            setattr(self.devices[device_id], k, v)

    def async_remove_device(self, device_id: str) -> None:
        self.devices.pop(device_id, None)


def async_get(hass: Any) -> DeviceRegistry:
    return hass.data.setdefault("_device_registry", DeviceRegistry())
