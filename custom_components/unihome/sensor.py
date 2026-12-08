"""Sensor platform."""
from __future__ import annotations

import math
from typing import Any, ClassVar

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool

from .entity import UniHomeEntity, async_setup_platform_entities, coerce_device_class
from .ecosystems.sgcc_sensor import async_setup_sgcc_sensors

try:
    from homeassistant.components.sensor.const import DEVICE_CLASS_UNITS as _HA_DC_UNITS
except Exception:
    _HA_DC_UNITS = {}

_MISSING = object()
_HA_UNIT_REWRITES: dict[str, str] = {
    "ug/m3": "μg/m³",
    "ug/m³": "μg/m³",
    "μg/m3": "μg/m³",
    "mg/m3": "mg/m³",
    "m3/h": "m³/h",
}
_HA_SENSOR_DEFAULT_UNITS: dict[str, str] = {
    "pm1": "μg/m³",
    "pm25": "μg/m³",
    "pm10": "μg/m³",
    "pm4": "μg/m³",
    "volatile_organic_compounds": "μg/m³",
    "volatile_organic_compounds_parts": "ppb",
    "carbon_dioxide": "ppm",
    "carbon_monoxide": "ppm",
    "temperature": "°C",
    "humidity": "%",
    "moisture": "%",
    "battery": "%",
    "illuminance": "lx",
    "power": "W",
    "energy": "kWh",
    "current": "A",
    "voltage": "V",
    "pressure": "Pa",
    "atmospheric_pressure": "Pa",
    "signal_strength": "dBm",
    "sound_pressure": "dB",
    "volume_flow_rate": "L/min",
    "duration": "s",
    "frequency": "Hz",
}


def _normalize_ha_sensor_unit(dc: str | None, unit: str | None) -> tuple[str | None, str | None]:
    """Normalize micro sign and assign canonical HA units when missing on a typed sensor."""
    if isinstance(unit, str):
        u = unit.strip().replace("\u00b5", "\u03bc")
        unit = None if not u or u.lower() == "none" else _HA_UNIT_REWRITES.get(u.lower(), u)
    if dc == "volatile_organic_compounds" and unit in ("ppb", "ppm"):
        dc = "volatile_organic_compounds_parts"
    if dc and unit is None and dc in _HA_SENSOR_DEFAULT_UNITS:
        unit = _HA_SENSOR_DEFAULT_UNITS[dc]
    return dc, unit


def _clean_sensor_float(v: Any, prec: int | None, dc: str | None) -> Any:
    """Round declared step precision and snap IEEE-754 float32 noise (e.g. 24.700001 -> 24.7)."""
    if isinstance(v, float) and not isinstance(v, bool) and math.isfinite(v):
        if isinstance(prec, int) and not isinstance(prec, bool) and prec >= 0:
            return int(round(v)) if prec == 0 else round(v, prec)
        if dc != "energy" and abs(v) >= 0.01 and abs(v - round(v, 3)) < 2e-5:
            return round(v, 3)
    return v


class UniHomeSensor(UniHomeEntity, RestoreEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"full_value"})
    _restored: Any = None
    _enum: bool = False
    _ratio: float | None = None
    _prec: int | None = None
    _dc_name: str | None = None

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        dc = desc.device_class
        self._enum = dc == "enum"
        raw_ratio = self.desc_opts.get("value_ratio")
        self._ratio = (
            float(raw_ratio)
            if isinstance(raw_ratio, (int, float)) and not isinstance(raw_ratio, bool) and raw_ratio != 0
            else None
        )
        if self._enum:
            self._attr_device_class = coerce_device_class(SensorDeviceClass, dc)
            self._attr_native_unit_of_measurement = None
            self._attr_state_class = None
        else:
            dc, unit = _normalize_ha_sensor_unit(dc, desc.unit)
            ha_dc = coerce_device_class(SensorDeviceClass, dc)
            if ha_dc is not None and _HA_DC_UNITS and ha_dc in _HA_DC_UNITS:
                allowed = {str(x) if x is not None else None for x in _HA_DC_UNITS[ha_dc]}
                if unit not in allowed:
                    ha_dc = None
            self._attr_device_class = ha_dc
            self._attr_native_unit_of_measurement = unit
            prec = self.desc_opts.get("precision")
            valid_prec = isinstance(prec, int) and not isinstance(prec, bool) and 0 <= prec <= 6
            self._prec = prec if valid_prec else None
            self._dc_name = dc
            if valid_prec:
                self._attr_suggested_display_precision = prec    # derived from the spec step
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
                    s = val if isinstance(val, str) else str(val)
                    parsed: float | int | None = (
                        float(s) if "." in s or "e" in s.lower() else int(s)
                    )
                    if isinstance(parsed, float) and not math.isfinite(parsed):
                        parsed = None
                    val = (
                        _clean_sensor_float(parsed, self._prec, self._dc_name)
                        if parsed is not None
                        else None
                    )
                except (ValueError, TypeError, OverflowError):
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
            if lbl is None and isinstance(v, bool):
                lbl = self.label_of("value", int(v))
            if lbl is not None:
                v = lbl
            else:
                s = str(v)
                opts = self.options
                if opts and s not in opts:
                    return None
                v = s
        elif self._ratio is not None:
            from unihome.core.customizes.converters import apply_value_ratio

            v = apply_value_ratio(v, self._ratio)
        if isinstance(v, float) and not math.isfinite(v):
            return None
        v = _clean_sensor_float(v, self._prec, self._dc_name)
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
        from .core.display import words

        dc = desc.device_class
        base_inv = bool(self.desc_opts.get("invert", dc == "door"))
        self._invert = (not base_inv) if self.desc_opts.get("reverse_state") else base_inv
        self._on, self._off = words(dc, getattr(rt, "language", "en"))
        self._attr_device_class = SensorDeviceClass("enum")
        self._attr_options = [self._on, self._off]

    @property
    def native_value(self) -> Any:
        b = safe_bool(self.pv())
        if b is None:
            return None
        on = (not b) if self._invert else b
        return self._on if on else self._off


class UniHomeSpecMissing(UniHomeEntity, SensorEntity):
    """Diagnostic: why this device has no spec, with what a bug report needs."""

    _unrecorded_attributes = frozenset({"model", "urn", "reason", "hint"})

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
    """Diagnostic link statistics showing how this device is reached by the router and bus."""

    _UNITS: ClassVar[dict[str, str]] = {"latency": "ms", "rssi": "dBm"}
    _CLASSES: ClassVar[dict[str, SensorDeviceClass]] = {
        "last_seen": SensorDeviceClass.TIMESTAMP,
        "rssi": SensorDeviceClass.SIGNAL_STRENGTH,
    }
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
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
        route = rt.route(did)
        if self.stat == "path":
            return route.get("path")
        if self.stat == "latency":
            v = route.get("p50_ms")
            return round(v, 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
        m = rt.path_metrics(did)
        return sum(int(s.get("error", 0)) + int(s.get("timeout", 0)) for s in m.values() if isinstance(s, dict))


class UniHomeCloudStatSensor(UniHomeEntity, RestoreEntity, SensorEntity):
    """Cloud daily/monthly energy consumption sensor backed by Mi Cloud ``/v2/user/statistics``."""

    _restored: float | None = None
    _stat_attr: str = ""

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._stat_attr = str(self.desc_opts.get("cloud_stat") or "power_cost_today")
        self._attr_device_class = coerce_device_class(SensorDeviceClass, desc.device_class or "energy")
        self._attr_native_unit_of_measurement = desc.unit or "kWh"
        sc = self.desc_opts.get("state_class") or "total_increasing"
        self._attr_state_class = coerce_device_class(SensorStateClass, sc)
        reg_fn = getattr(rt, "register_cloud_stat", None)
        if callable(reg_fn):
            reg_fn(
                info.did,
                str(self.desc_opts.get("stat_key") or "prop.5.1"),
                str(self.desc_opts.get("stat_type") or "stat_day_v3"),
                float(self.desc_opts.get("value_ratio") or 0.001),
            )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self.async_restore_last_value()
        if val is not None:
            try:
                f = float(val)
                self._restored = f if math.isfinite(f) else None
            except (ValueError, TypeError, OverflowError):
                self._restored = None

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind == "cloud_stat":
            if getattr(self, "hass", None) is not None:
                self._last_snap = (self.available, self.native_value)
                self.async_write_ha_state()
            return
        super()._on_push(kind, payload)

    @property
    def native_value(self) -> float | None:
        fn = getattr(self.rt, "cloud_stat_value", None)
        v = fn(self.did, self._stat_attr) if callable(fn) else None
        if v is None:
            return self._restored
        self._restored = None
        return v


def _factory(rt, info, desc, use_device_name=False):
    opts = getattr(desc, "options", None) or {}
    if opts.get("cloud_stat"):
        return UniHomeCloudStatSensor(rt, info, desc, use_device_name)
    if opts.get("diagnostic") == "link":
        return UniHomeLinkStat(rt, info, desc)
    if opts.get("diagnostic") == "spec_missing":
        return UniHomeSpecMissing(rt, info, desc)
    if opts.get("binary_text"):
        return UniHomeBinaryText(rt, info, desc, use_device_name)
    return UniHomeSensor(rt, info, desc, use_device_name)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "sensor", _factory, esphome=True)
    await async_setup_sgcc_sensors(hass, entry, async_add_entities)
