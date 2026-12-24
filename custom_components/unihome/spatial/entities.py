"""Discrete Home Assistant entities for Spatial Radar zones and 3D Fall Guardian.

High-frequency 10 Hz coordinates NEVER touch the HA State Machine or SQLite Recorder;
these entities update strictly on discrete boolean/integer transitions.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.helpers.device_registry import DeviceInfo as HaDeviceInfo

from ..const import DOMAIN


def _spatial_device_info(map_id: str, floor_name: str) -> HaDeviceInfo:
    return HaDeviceInfo(
        identifiers={(DOMAIN, f"spatial_map_{map_id}")},
        name=f"UniHome Spatial · {floor_name or map_id}",
        manufacturer="UniHome",
        model="Spatial Radar & Floorplan Engine",
    )


class UniHomeSpatialZoneOccupancySensor(BinarySensorEntity):
    """Discrete zone occupancy binary_sensor backed by Rust spatial-core polygon engine."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _unrecorded_attributes = BinarySensorEntity._unrecorded_attributes | frozenset(
        {"map_group", "zone_id", "area_id", "target_count", "stationary_hold"}
    )

    def __init__(self, entry_id: str, map_id: str, floor_name: str, zone_id: str, zone_name: str, area_id: str = "") -> None:
        self._map_id = map_id
        self._zone_id = zone_id
        self._area_id = area_id
        self._target_count = 0
        self._stationary_hold = False
        self._attr_unique_id = f"{entry_id}_spatial_occ_{map_id}_{zone_id}"
        self._attr_name = f"{zone_name} Occupancy"
        self._attr_is_on = False
        self._attr_available = True
        self._attr_device_info = _spatial_device_info(map_id, floor_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "map_group": self._map_id,
            "zone_id": self._zone_id,
            "area_id": self._area_id,
            "target_count": self._target_count,
            "stationary_hold": self._stationary_hold,
        }

    def apply_delta(
        self,
        occupied: bool,
        target_count: int,
        stationary_hold: bool,
        zone_name: str = "",
        available: bool = True,
    ) -> None:
        changed = (
            self._attr_available != bool(available)
            or self._attr_is_on != bool(occupied)
            or self._target_count != int(target_count)
            or self._stationary_hold != bool(stationary_hold)
        )
        self._attr_available = bool(available)
        self._attr_is_on = bool(occupied)
        self._target_count = int(target_count)
        self._stationary_hold = bool(stationary_hold)
        if zone_name:
            self._attr_name = f"{zone_name} Occupancy"
        if changed and self.hass is not None:
            self.async_write_ha_state()


class UniHomeSpatialZoneCountSensor(SensorEntity):
    """Discrete person-count sensor for a spatial zone or floorplan."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:account-multiple"
    _unrecorded_attributes = SensorEntity._unrecorded_attributes | frozenset(
        {"map_group", "zone_id", "area_id"}
    )

    def __init__(self, entry_id: str, map_id: str, floor_name: str, zone_id: str, zone_name: str, area_id: str = "") -> None:
        self._map_id = map_id
        self._zone_id = zone_id
        self._area_id = area_id
        self._attr_unique_id = f"{entry_id}_spatial_cnt_{map_id}_{zone_id}"
        self._attr_name = f"{zone_name} Target Count"
        self._attr_native_value = 0
        self._attr_available = True
        self._attr_device_info = _spatial_device_info(map_id, floor_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "map_group": self._map_id,
            "zone_id": self._zone_id,
            "area_id": self._area_id,
        }

    def apply_count(self, target_count: int, zone_name: str = "", available: bool = True) -> None:
        cnt = max(0, int(target_count))
        changed = self._attr_available != bool(available) or self._attr_native_value != cnt
        self._attr_available = bool(available)
        self._attr_native_value = cnt
        if zone_name:
            self._attr_name = f"{zone_name} Target Count"
        if changed and self.hass is not None:
            self.async_write_ha_state()


class UniHomeSpatialFallAlertSensor(BinarySensorEntity):
    """3D Fall Guardian alert sensor with furniture-resting immunity & offline protection."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.SAFETY
    _attr_icon = "mdi:account-alert"
    _unrecorded_attributes = BinarySensorEntity._unrecorded_attributes | frozenset(
        {"map_group", "fall_status", "fallen_targets"}
    )

    def __init__(self, entry_id: str, map_id: str, floor_name: str) -> None:
        self._map_id = map_id
        self._status = "normal"
        self._fallen_targets: list[int] = []
        self._attr_unique_id = f"{entry_id}_spatial_fall_{map_id}"
        self._attr_name = "3D Fall Alert"
        self._attr_is_on = False
        self._attr_available = True
        self._attr_device_info = _spatial_device_info(map_id, floor_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "map_group": self._map_id,
            "fall_status": self._status,
            "fallen_targets": list(self._fallen_targets),
        }

    def apply_fall_delta(self, available: bool, is_fallen: bool, status: str, fallen_targets: list[int]) -> None:
        changed = (
            self._attr_available != bool(available)
            or self._attr_is_on != bool(is_fallen)
            or self._status != str(status)
            or self._fallen_targets != list(fallen_targets)
        )
        self._attr_available = bool(available)
        self._attr_is_on = bool(is_fallen)
        self._status = str(status)
        self._fallen_targets = list(fallen_targets)
        if changed and self.hass is not None:
            self.async_write_ha_state()
