"""Binary sensor platform."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeBinarySensor(UniHomeEntity, BinarySensorEntity):
    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        dc = desc.device_class
        try:
            self._attr_device_class = BinarySensorDeviceClass(dc) if dc else None
        except ValueError:
            self._attr_device_class = None
        # MIoT contact-state is true while the contact is closed; HA "door" is on = open.
        self._invert = bool(self.desc_opts.get("invert", dc == "door"))

    @property
    def is_on(self) -> bool | None:
        v = self.pv()
        if v is None:
            return None
        return (not bool(v)) if self._invert else bool(v)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "binary_sensor", UniHomeBinarySensor)
    from .esphome_bridge import async_setup_esphome_entities

    await async_setup_esphome_entities(hass, entry, async_add_entities, "binary_sensor")
