"""Stand-in for homeassistant.helpers.entity_registry (only what the integration uses)."""
from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


class RegistryEntryDisabler(enum.StrEnum):
    USER = "user"
    INTEGRATION = "integration"
    DEVICE = "device"
    CONFIG_ENTRY = "config_entry"


class RegistryEntryHider(enum.StrEnum):
    USER = "user"
    INTEGRATION = "integration"


@dataclass
class RegistryEntry:
    entity_id: str
    unique_id: str
    platform: str
    config_entry_id: str | None = None
    name: str | None = None
    device_id: str | None = None
    area_id: str | None = None
    original_name: str | None = None
    icon: str | None = None
    original_icon: str | None = None
    disabled_by: RegistryEntryDisabler | str | None = None
    hidden_by: RegistryEntryHider | str | None = None
    aliases: set[str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)
    options: dict[str, Any] = field(default_factory=dict)
    entity_category: Any | None = None
    device_class: str | None = None
    original_device_class: str | None = None

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


class EntityRegistry:
    def __init__(self) -> None:
        self.entities: dict[str, RegistryEntry] = {}
        self.deleted_entities: dict[tuple[str, str, str], RegistryEntry] = {}

    def async_get(self, entity_id: str) -> RegistryEntry | None:
        return self.entities.get(entity_id)

    def async_get_or_create(
        self,
        domain: str,
        platform: str,
        unique_id: str,
        *,
        config_entry: Any = None,
        suggested_object_id: str | None = None,
        device_id: str | None = None,
        original_name: str | None = None,
        original_icon: str | None = None,
        disabled_by: RegistryEntryDisabler | str | None = None,
        hidden_by: RegistryEntryHider | str | None = None,
        original_device_class: str | None = None,
        entity_category: Any | None = None,
    ) -> RegistryEntry:
        eid = self.async_get_entity_id(domain, platform, unique_id)
        if eid is not None:
            return self.entities[eid]
        deleted = self.deleted_entities.pop((domain, platform, unique_id), None)
        if deleted is not None:
            target_eid = (
                deleted.entity_id
                if deleted.entity_id not in self.entities
                else f"{domain}.{suggested_object_id or unique_id}"
            )
            eff_disabled = deleted.disabled_by if disabled_by is None else disabled_by
            if eff_disabled in (RegistryEntryDisabler.CONFIG_ENTRY, RegistryEntryDisabler.DEVICE, None):
                ce_disabled = getattr(config_entry, "disabled_by", None) if config_entry is not None else None
                eff_disabled = RegistryEntryDisabler.CONFIG_ENTRY if ce_disabled is not None else None
            e = RegistryEntry(
                target_eid,
                unique_id,
                platform,
                getattr(config_entry, "entry_id", deleted.config_entry_id),
                name=deleted.name,
                device_id=device_id if device_id is not None else deleted.device_id,
                area_id=deleted.area_id,
                original_name=original_name if original_name is not None else deleted.original_name,
                icon=deleted.icon,
                original_icon=original_icon if original_icon is not None else deleted.original_icon,
                disabled_by=eff_disabled,
                hidden_by=deleted.hidden_by if hidden_by is None else hidden_by,
                aliases=set(deleted.aliases),
                labels=set(deleted.labels),
                options=dict(deleted.options),
                entity_category=entity_category if entity_category is not None else deleted.entity_category,
                device_class=deleted.device_class,
                original_device_class=(
                    original_device_class if original_device_class is not None else deleted.original_device_class
                ),
            )
            self.entities[target_eid] = e
            return e
        eid = f"{domain}.{suggested_object_id or unique_id}"
        e = RegistryEntry(
            eid,
            unique_id,
            platform,
            getattr(config_entry, "entry_id", None),
            device_id=device_id,
            original_name=original_name,
            original_icon=original_icon,
            disabled_by=disabled_by,
            hidden_by=hidden_by,
            original_device_class=original_device_class,
            entity_category=entity_category,
        )
        self.entities[eid] = e
        return e

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> str | None:
        for e in self.entities.values():
            if e.domain == domain and e.platform == platform and e.unique_id == unique_id:
                return e.entity_id
        return None

    def async_update_entity(
        self,
        entity_id: str,
        *,
        new_entity_id: str | None = None,
        new_unique_id: str | None = None,
        **kw: Any,
    ) -> RegistryEntry:
        e = self.entities[entity_id]
        if new_unique_id is not None and new_unique_id != e.unique_id:
            if self.async_get_entity_id(e.domain, e.platform, new_unique_id) is not None:
                raise ValueError("unique id taken")
            e.unique_id = new_unique_id
        if new_entity_id is not None and new_entity_id != entity_id:
            if new_entity_id.split(".", 1)[0] != e.domain:
                raise ValueError("cannot change entity domain")
            if new_entity_id in self.entities:
                raise ValueError(f"entity_id already registered: {new_entity_id}")
            del self.entities[entity_id]
            e.entity_id = new_entity_id
            self.entities[new_entity_id] = e
        for k, v in kw.items():
            if k in ("aliases", "labels"):
                setattr(e, k, set(v) if isinstance(v, Iterable) and not isinstance(v, (str, bytes)) else set())
            else:
                setattr(e, k, v)
        return e

    def async_update_entity_options(
        self,
        entity_id: str,
        domain: str,
        options: Mapping[str, Any] | None,
    ) -> RegistryEntry:
        e = self.entities[entity_id]
        merged = dict(e.options or {})
        if options is None:
            merged.pop(domain, None)
        else:
            merged[domain] = dict(options)
        e.options = merged
        return e

    def async_remove(self, entity_id: str) -> None:
        entry = self.entities.pop(entity_id, None)
        if entry is not None:
            self.deleted_entities[(entry.domain, entry.platform, entry.unique_id)] = entry


def async_get(hass: Any) -> EntityRegistry:
    return hass.data.setdefault("_entity_registry", EntityRegistry())


def async_entries_for_config_entry(registry: EntityRegistry, config_entry_id: str) -> list[RegistryEntry]:
    return [e for e in registry.entities.values() if e.config_entry_id == config_entry_id]


def async_entries_for_device(
    registry: EntityRegistry,
    device_id: str,
    include_disabled_entities: bool = False,
) -> list[RegistryEntry]:
    return [
        e
        for e in registry.entities.values()
        if e.device_id == device_id and (include_disabled_entities or e.disabled_by is None)
    ]


async def async_migrate_entries(hass: Any, config_entry_id: str, entry_callback) -> None:
    reg = async_get(hass)
    for e in list(async_entries_for_config_entry(reg, config_entry_id)):
        updates = entry_callback(e)
        if updates is not None:
            reg.async_update_entity(e.entity_id, **updates)
