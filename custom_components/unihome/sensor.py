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


class UniHomeBinaryText(UniHomeEntity, SensorEntity):
    """A binary sensor shown as a word ("Open" / "Closed"), panel option ``binary: text``."""

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        from .display import words

        dc = desc.device_class
        self._invert = bool(self.desc_opts.get("invert", dc == "door"))
        self._on, self._off = words(dc, getattr(rt, "language", "en"))
        self._attr_device_class = SensorDeviceClass("enum")
        self._attr_options = [self._on, self._off]

    @property
    def native_value(self) -> Any:
        v = self.pv()
        if v is None:
            return None
        on = (not bool(v)) if self._invert else bool(v)
        return self._on if on else self._off


class UniHomeSpecMissing(UniHomeEntity, SensorEntity):
    """Diagnostic: why this device has no spec, with what a bug report needs."""

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, False)
        from homeassistant.const import EntityCategory

        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = "mdi:file-question-outline"

    @property
    def native_value(self) -> Any:
        return "missing" if self.rt.hub.spec_for(self.did) is None else "ok"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.rt.hub.device(self.did)
        return {
            "model": getattr(info, "model", None),
            "urn": getattr(info, "urn", None) or None,
            "reason": (getattr(self.rt.hub, "spec_errors", None) or {}).get(self.did, "no spec"),
            "hint": "Press Refresh spec in the UniHome panel, or report the model and urn.",
        }


def _factory(rt, info, desc, use_device_name=False):
    if (getattr(desc, "options", None) or {}).get("diagnostic") == "spec_missing":
        return UniHomeSpecMissing(rt, info, desc)
    if (getattr(desc, "options", None) or {}).get("binary_text"):
        return UniHomeBinaryText(rt, info, desc, use_device_name)
    return UniHomeSensor(rt, info, desc, use_device_name)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "sensor", _factory)
