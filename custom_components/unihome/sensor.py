"""Sensor platform."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity

from .entity import UniHomeEntity, async_setup_platform_entities, coerce_device_class
from .sgcc_sensor import async_setup_sgcc_sensors

_MISSING = object()


class UniHomeSensor(UniHomeEntity, RestoreEntity, SensorEntity):
    _restored: Any = None
    _enum: bool = False
    _ratio: float | None = None

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        dc = desc.device_class
        self._attr_device_class = coerce_device_class(SensorDeviceClass, dc)
        self._enum = dc == "enum"
        raw_ratio = self.desc_opts.get("value_ratio")
        self._ratio = (
            float(raw_ratio)
            if isinstance(raw_ratio, (int, float)) and not isinstance(raw_ratio, bool) and raw_ratio != 0
            else None
        )
        if self._enum:
            self._attr_native_unit_of_measurement = None
            self._attr_state_class = None
        else:
            self._attr_native_unit_of_measurement = desc.unit
            prec = self.desc_opts.get("precision")
            if isinstance(prec, int) and not isinstance(prec, bool) and 0 <= prec <= 6:
                self._attr_suggested_display_precision = prec    # Backlog P1-6: from the spec step
            if dc in ("date", "timestamp"):
                self._attr_state_class = None
            else:
                sc = self.desc_opts.get("state_class")
                self._attr_state_class = coerce_device_class(SensorStateClass, sc)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val: Any = await self.async_restore_last_value()
        if val is not None:
            if getattr(self, "_attr_state_class", None) is not None:
                try:
                    val = float(val) if "." in val else int(val)
                except ValueError:
                    val = None
            self._restored = val

    @property
    def options(self) -> Any:  # HA enum options (ENUM device class only)
        if getattr(self, "_enum", False):
            return [d for _, d in self.labels()]
        return None

    @property
    def native_value(self) -> Any:
        v = self.pv()
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        if self._enum:
            lbl = self.label_of("value", v)
            if lbl is not None:
                v = lbl
            elif isinstance(v, bool):
                lbl = self.label_of("value", int(v))
                if lbl is not None:
                    v = lbl
                else:
                    s = str(v)
                    opts = self.options
                    if opts and s not in opts:
                        return None
                    v = s
            else:
                s = str(v)
                opts = self.options
                if opts and s not in opts:
                    return None
                v = s
        elif self._ratio is not None:
            from unihome.core.customizes.converters import apply_value_ratio

            v = apply_value_ratio(v, self._ratio)
        if isinstance(v, str) and len(v) > 255:
            return v[:252] + "..."
        return v

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        v = self.pv()
        if isinstance(v, str) and len(v) > 255:
            return {"full_value": v}
        return None


class UniHomeBinaryText(UniHomeEntity, SensorEntity):
    """A binary sensor shown as a word ("Open" / "Closed"), panel option ``binary: text``."""

    _invert: bool = False
    _on: str = "On"
    _off: str = "Off"

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        from .display import words

        dc = desc.device_class
        base_inv = bool(self.desc_opts.get("invert", dc == "door"))
        self._invert = (not base_inv) if self.desc_opts.get("reverse_state") else base_inv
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


class UniHomeLinkStat(UniHomeEntity, SensorEntity):
    """PARITY P1-7 link statistics: how this device is reached, from the router and the bus."""

    _UNITS = {"latency": "ms", "rssi": "dBm"}
    _CLASSES = {"last_seen": SensorDeviceClass.TIMESTAMP, "rssi": SensorDeviceClass.SIGNAL_STRENGTH}
    stat: str = ""
    _last_val: Any = _MISSING

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, False)
        from homeassistant.const import EntityCategory

        self.stat = self.desc_opts["stat"]
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_native_unit_of_measurement = self._UNITS.get(self.stat)
        self._attr_device_class = self._CLASSES.get(self.stat)
        if self.stat in ("latency", "failed", "rssi"):
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if getattr(self, "hass", None) is None:
            return
        cur = (self.available, self.native_value)
        if cur == self._last_val:
            return
        self._last_val = cur
        self.async_write_ha_state()

    @property
    def native_value(self) -> Any:
        if not self.stat:
            return None
        rt, did = self.rt, self.did
        if self.stat == "last_seen":
            ts = rt.last_seen.get(did)
            if ts is None:
                return None
            import datetime as _dt

            return _dt.datetime.fromtimestamp(ts, _dt.UTC)
        if self.stat == "rssi":
            v = (getattr(rt.hub.device(did), "extra", None) or {}).get("rssi")
            return v if isinstance(v, (int, float)) else None
        route = rt.route(did)
        if self.stat == "path":
            return route.get("path")
        if self.stat == "latency":
            v = route.get("p50_ms")
            return round(v, 1) if isinstance(v, (int, float)) else None
        m = rt.path_metrics(did)
        return sum(int(s.get("error", 0)) + int(s.get("timeout", 0)) for s in m.values() if isinstance(s, dict))


def _factory(rt, info, desc, use_device_name=False):
    if (getattr(desc, "options", None) or {}).get("diagnostic") == "link":
        return UniHomeLinkStat(rt, info, desc)
    if (getattr(desc, "options", None) or {}).get("diagnostic") == "spec_missing":
        return UniHomeSpecMissing(rt, info, desc)
    if (getattr(desc, "options", None) or {}).get("binary_text"):
        return UniHomeBinaryText(rt, info, desc, use_device_name)
    return UniHomeSensor(rt, info, desc, use_device_name)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "sensor", _factory, esphome=True)
    await async_setup_sgcc_sensors(hass, entry, async_add_entities)
