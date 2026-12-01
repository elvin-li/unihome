"""Sensor platform."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeSensor(UniHomeEntity, SensorEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        dc = desc.device_class
        try:
            self._attr_device_class = SensorDeviceClass(dc) if dc else None
        except ValueError:
            self._attr_device_class = None
        self._enum = dc == "enum"
        if self._enum:
            self._attr_native_unit_of_measurement = None
        else:
            self._attr_native_unit_of_measurement = desc.unit
            prec = self.desc_opts.get("precision")
            if isinstance(prec, int) and not isinstance(prec, bool) and 0 <= prec <= 6:
                self._attr_suggested_display_precision = prec    # PARITY(xh): P1-6 from the spec step
            sc = self.desc_opts.get("state_class")
            try:
                self._attr_state_class = SensorStateClass(sc) if sc else None
            except ValueError:
                self._attr_state_class = None

    @property
    def options(self) -> Any:  # HA enum options (ENUM device class only)
        if getattr(self, "_enum", False):
            return [d for _, d in self.labels()]
        return None

    @property
    def native_value(self) -> Any:
        v = self.pv()
        if v is None:
            return None
        if self._enum:
            return self.label_of("value", v) or str(v)
        return v


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "sensor", UniHomeSensor)
