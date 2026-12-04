"""Shared constants and registry snapshot types of the migration assistant."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ._common import pick_attrs, str_pairs


SUPPORTED_SOURCES: tuple[str, ...] = (
    "xiaomi_home",
    "xiaomi_miot",
    "xiaomi_miio",
    "xiaomi_ble",
    "aqara_gateway",
    "xiaomi_gateway3",
)
TARGET_DOMAIN = "unihome"

_MAC_STRIP_RE = re.compile(r"[^0-9a-fA-F]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_MIGRATED_BACKUP_SUFFIX_RE = re.compile(r"(?:_migrated_backup(?:_\d+)?)+$")

# Canonical semantic attribute groups for heuristic attribute matching
_ATTR_CANON: dict[str, str] = {
    "temperature": "temperature",
    "temp": "temperature",
    "indoor_temperature": "temperature",
    "humidity": "humidity",
    "relative_humidity": "humidity",
    "battery": "battery",
    "battery_level": "battery",
    "illuminance": "illuminance",
    "illumination": "illuminance",
    "lux": "illuminance",
    "motion": "motion",
    "occupancy": "occupancy",
    "presence": "occupancy",
    "no_one_determine_time": "no_one_determine_time",
    "contact": "door",
    "door": "door",
    "window": "window",
    "opening": "door",
    "moisture": "moisture",
    "water_leak": "moisture",
    "flood": "moisture",
    "smoke": "smoke",
    "gas": "gas",
    "power": "power",
    "electric_power": "power",
    "energy": "energy",
    "power_consumption": "energy",
    "voltage": "voltage",
    "current": "current",
    "pressure": "pressure",
    "co2": "carbon_dioxide",
    "co2_density": "carbon_dioxide",
    "pm25": "pm25",
    "pm2_5": "pm25",
    "pm2_5_density": "pm25",
    "pm10": "pm10",
    "tvoc": "volatile_organic_compounds",
    "formaldehyde": "formaldehyde",
    "hcho": "formaldehyde",
    "rssi": "signal_strength",
    "signal_strength": "signal_strength",
    "indicator_light": "indicator_light",
    "led": "indicator_light",
    "buzzer": "buzzer",
    "child_lock": "child_lock",
    "physical_controls_locked": "child_lock",
    "switch": "switch",
    "on": "switch",
    "light": "light",
    "fan": "fan",
    "climate": "climate",
    "thermostat": "climate",
    "cover": "cover",
    "curtain": "cover",
    "vacuum": "vacuum",
    "lock": "lock",
    "humidifier": "humidifier",
    "ir_remote": "ir_remote",
    "remote": "ir_remote",
}

_DEVICE_SCALAR_FIELDS = ("area_id", "name", "name_by_user", "model", "manufacturer", "disabled_by")
_ENTITY_SCALAR_FIELDS = (
    "registry_id",
    "config_entry_id",
    "device_id",
    "name",
    "original_name",
    "icon",
    "original_icon",
    "area_id",
    "disabled_by",
    "hidden_by",
)
_ENTITY_STORAGE_EXTRA = ("device_class", "original_device_class", "entity_category")
_BUCKET_FIELDS = (
    "entries_by_id",
    "source_entries",
    "target_entries",
    "devices_by_id",
    "source_devices",
    "target_devices",
    "all_entities_by_id",
    "source_entities",
    "target_entities",
)


@dataclass(slots=True)
class DeviceSnapshot:
    id: str
    identifiers: list[tuple[str, str]] = field(default_factory=list)
    connections: list[tuple[str, str]] = field(default_factory=list)
    config_entries: list[str] = field(default_factory=list)
    area_id: str | None = None
    name: str | None = None
    name_by_user: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    labels: list[str] = field(default_factory=list)
    disabled_by: str | None = None
    extra_dids: list[str] = field(default_factory=list)
    extra_macs: list[str] = field(default_factory=list)

    def primary_domain(self) -> str:
        for dom, _ in self.identifiers:
            if dom:
                return dom
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "identifiers": [list(pair) for pair in self.identifiers],
            "connections": [list(pair) for pair in self.connections],
            "config_entries": list(self.config_entries),
            **pick_attrs(self, _DEVICE_SCALAR_FIELDS),
            "labels": sorted(set(self.labels)),
        }

    @classmethod
    def from_storage_row(cls, raw: Mapping[str, Any]) -> DeviceSnapshot:
        return cls(
            id=str(raw.get("id") or ""),
            identifiers=str_pairs(raw.get("identifiers")),
            connections=str_pairs(raw.get("connections")),
            config_entries=[str(x) for x in (raw.get("config_entries") or [])],
            labels=[str(x) for x in (raw.get("labels") or [])],
            **{k: raw.get(k) for k in _DEVICE_SCALAR_FIELDS},
        )


@dataclass(slots=True)
class EntitySnapshot:
    entity_id: str
    unique_id: str
    platform: str
    registry_id: str | None = None
    config_entry_id: str | None = None
    device_id: str | None = None
    name: str | None = None
    original_name: str | None = None
    icon: str | None = None
    original_icon: str | None = None
    area_id: str | None = None
    labels: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    disabled_by: str | None = None
    hidden_by: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    device_class: str | None = None
    original_device_class: str | None = None
    entity_category: str | None = None
    claimed_props: list[tuple[int, int]] = field(default_factory=list)
    claimed_actions: list[tuple[int, int]] = field(default_factory=list)
    claimed_events: list[tuple[int, int]] = field(default_factory=list)
    siid: int | None = None

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]

    def to_dict(self) -> dict[str, Any]:
        out = pick_attrs(self, ("entity_id", "unique_id", "platform", *_ENTITY_SCALAR_FIELDS))
        out["labels"] = sorted(set(self.labels))
        out["aliases"] = sorted(set(self.aliases))
        out["options"] = json.loads(json.dumps(self.options or {}))
        return out

    @classmethod
    def from_storage_row(cls, raw: Mapping[str, Any]) -> EntitySnapshot:
        scalars = {k: raw.get(k) for k in (*_ENTITY_SCALAR_FIELDS[1:], *_ENTITY_STORAGE_EXTRA)}
        return cls(
            entity_id=str(raw.get("entity_id") or ""),
            unique_id=str(raw.get("unique_id") or ""),
            platform=str(raw.get("platform") or ""),
            registry_id=str(raw["id"]) if raw.get("id") else None,
            labels=[str(x) for x in (raw.get("labels") or [])],
            aliases=[str(x) for x in (raw.get("aliases") or [])],
            options=dict(raw.get("options") or {}),
            **scalars,
        )


@dataclass(slots=True)
class ConfigEntrySnapshot:
    entry_id: str
    domain: str
    title: str = ""
    disabled_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return pick_attrs(self, ("entry_id", "domain", "title", "disabled_by"))

    @classmethod
    def from_storage_row(cls, raw: Mapping[str, Any]) -> ConfigEntrySnapshot:
        return cls(
            entry_id=str(raw.get("entry_id") or ""),
            domain=str(raw.get("domain") or ""),
            title=str(raw.get("title") or ""),
            disabled_by=raw.get("disabled_by"),
        )


def normalize_mac(value: str | None) -> str | None:
    """Return lowercase 12-hex MAC address or ``None`` if not a valid MAC."""
    if not value:
        return None
    cleaned = _MAC_STRIP_RE.sub("", str(value)).lower()
    if len(cleaned) == 12 and all(c in "0123456789abcdef" for c in cleaned):
        return cleaned
    return None


def _normalize_text(value: str | None) -> str:
    return _NON_ALNUM_RE.sub(" ", (value or "").strip().lower()).strip()


def _canon_attr(attr: str | None) -> str:
    if not attr:
        return ""
    norm = _NON_ALNUM_RE.sub("_", attr.strip().lower()).strip("_")
    return _ATTR_CANON.get(norm, norm)


def strip_migrated_backup_suffix(entity_id: str) -> str:
    """Strip trailing ``_migrated_backup`` (or ``_migrated_backup_N``) suffixes."""
    return _MIGRATED_BACKUP_SUFFIX_RE.sub("", str(entity_id or ""))


def is_parked_backup_entity_id(entity_id: str) -> bool:
    """Return True if ``entity_id`` is already a parked ``*_migrated_backup`` entity."""
    return bool(_MIGRATED_BACKUP_SUFFIX_RE.search(str(entity_id or "")))


@dataclass(slots=True)
class SnapshotBuckets:
    """Registry snapshots sorted into source / UniHome sides (live and offline scans share it)."""

    active_sources: frozenset[str]
    entries_by_id: dict[str, ConfigEntrySnapshot] = field(default_factory=dict)
    source_entries: list[ConfigEntrySnapshot] = field(default_factory=list)
    target_entries: list[ConfigEntrySnapshot] = field(default_factory=list)
    devices_by_id: dict[str, DeviceSnapshot] = field(default_factory=dict)
    source_devices: list[DeviceSnapshot] = field(default_factory=list)
    target_devices: list[DeviceSnapshot] = field(default_factory=list)
    all_entities_by_id: dict[str, EntitySnapshot] = field(default_factory=dict)
    source_entities: list[EntitySnapshot] = field(default_factory=list)
    target_entities: list[EntitySnapshot] = field(default_factory=list)

    def add_entry(self, snap: ConfigEntrySnapshot) -> None:
        self.entries_by_id[snap.entry_id] = snap
        if snap.domain in self.active_sources:
            self.source_entries.append(snap)
        elif snap.domain == TARGET_DOMAIN:
            self.target_entries.append(snap)

    def add_device(self, snap: DeviceSnapshot) -> None:
        """Add after every config entry: a device's side follows its identifiers and entries."""
        self.devices_by_id[snap.id] = snap
        domains = {dom for dom, _ in snap.identifiers}
        domains |= {
            self.entries_by_id[cid].domain for cid in snap.config_entries if cid in self.entries_by_id
        }
        if domains & self.active_sources:
            self.source_devices.append(snap)
        if TARGET_DOMAIN in domains:
            self.target_devices.append(snap)

    def add_entity(self, snap: EntitySnapshot) -> None:
        self.all_entities_by_id[snap.entity_id] = snap
        if snap.platform in self.active_sources:
            self.source_entities.append(snap)
        elif snap.platform == TARGET_DOMAIN:
            self.target_entities.append(snap)

    def as_dict(self) -> dict[str, Any]:
        return pick_attrs(self, _BUCKET_FIELDS)
