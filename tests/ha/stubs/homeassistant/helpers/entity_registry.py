"""Stand-in for homeassistant.helpers.entity_registry (only what the integration uses)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class RegistryEntry:
    entity_id: str
    unique_id: str
    platform: str
    config_entry_id: str | None = None
    name: str | None = None

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


class EntityRegistry:
    def __init__(self) -> None:
        self.entities: dict[str, RegistryEntry] = {}

    def async_get_or_create(self, domain: str, platform: str, unique_id: str, *,
                            config_entry: Any = None, suggested_object_id: str | None = None) -> RegistryEntry:
        eid = self.async_get_entity_id(domain, platform, unique_id)
        if eid is not None:
            return self.entities[eid]
        eid = f"{domain}.{suggested_object_id or unique_id}"
        e = RegistryEntry(eid, unique_id, platform, getattr(config_entry, "entry_id", None))
        self.entities[eid] = e
        return e

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> str | None:
        for e in self.entities.values():
            if e.domain == domain and e.platform == platform and e.unique_id == unique_id:
                return e.entity_id
        return None

    def async_update_entity(self, entity_id: str, *, new_unique_id: str | None = None, **kw: Any) -> RegistryEntry:
        e = self.entities[entity_id]
        if new_unique_id is not None:
            if self.async_get_entity_id(e.domain, e.platform, new_unique_id) is not None:
                raise ValueError("unique id taken")
            e.unique_id = new_unique_id
        for k, v in kw.items():
            setattr(e, k, v)
        return e


def async_get(hass: Any) -> EntityRegistry:
    return hass.data.setdefault("_entity_registry", EntityRegistry())


def async_entries_for_config_entry(registry: EntityRegistry, config_entry_id: str) -> list[RegistryEntry]:
    return [e for e in registry.entities.values() if e.config_entry_id == config_entry_id]


async def async_migrate_entries(hass: Any, config_entry_id: str, entry_callback) -> None:
    reg = async_get(hass)
    for e in list(async_entries_for_config_entry(reg, config_entry_id)):
        updates = entry_callback(e)
        if updates is not None:
            reg.async_update_entity(e.entity_id, **updates)
