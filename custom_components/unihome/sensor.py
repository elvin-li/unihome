"""Sensor platform."""
from __future__ import annotations

import datetime as dt
import math
import time
from typing import Any, ClassVar

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.customizes.converters import apply_value_ratio
from unihome.core.values import safe_bool

from ._platform_helpers import make_platform_setup
from .ecosystems.sgcc_sensor import async_setup_sgcc_sensors
from .entity import _PUSH_KINDS, UniHomeEntity, binary_invert_flag, coerce_device_class

try:
    from homeassistant.components.sensor.const import DEVICE_CLASS_UNITS as _HA_DC_UNITS
except Exception:
    _HA_DC_UNITS = {}

_MISSING = object()
_LINK_STAT_COALESCE_S = 5.0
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
            return round(v) if prec == 0 else round(v, prec)
        if dc != "energy" and abs(v) >= 0.01 and abs(v - round(v, 3)) < 2e-5:
            return round(v, 3)
    return v


def _parse_restored_number(
    val: Any,
    *,
    as_float: bool = False,
    prec: int | None = None,
    dc: str | None = None,
) -> float | int | None:
    """Parse a restored numeric state string and clean precision noise."""
    try:
        if as_float:
            parsed: float | int = float(val)
        else:
            s = val if isinstance(val, str) else str(val)
            parsed = float(s) if "." in s or "e" in s.lower() else int(s)
        if isinstance(parsed, float) and not math.isfinite(parsed):
            return None
        return parsed if as_float else _clean_sensor_float(parsed, prec, dc)
    except (ValueError, TypeError, OverflowError):
        return None


class UniHomeSensor(UniHomeEntity, RestoreEntity, SensorEntity):
    __slots__ = (
        "_dc_name",
        "_enum",
        "_last_emitted",
        "_prec",
        "_ratio",
        "_restored",
    )

    _unrecorded_attributes = frozenset({"full_value"})

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: Any = None
        self._last_emitted: Any = _MISSING
        self._prec: int | None = None
        self._dc_name: str | None = None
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
                val = _parse_restored_number(val, prec=self._prec, dc=self._dc_name)
            self._restored = val
        self._last_emitted = (self.available, self.native_value)

    def _is_same_emitted(self) -> bool:
        prev = getattr(self, "_last_emitted", _MISSING)
        if prev is _MISSING:
            return False
        avail = self.available
        nv = self.native_value
        return (
            prev[0] == avail
            and type(prev[1]) is type(nv)
            and (prev[1] is nv or prev[1] == nv)
            and not (isinstance(nv, str) and len(nv) == 255 and nv.endswith("..."))
        )

    def _write_or_coalesce(self, kind: str, prev_snap: tuple[Any, ...] | None) -> None:
        if (
            not self._optimistic
            and kind in ("prop", "avail", "device")
            and self._coalesce_handle is None
            and self._is_same_emitted()
        ):
            return
        super()._write_or_coalesce(kind, prev_snap)

    def _flush_coalesced_write(self) -> None:
        self._coalesce_handle = None
        if getattr(self, "hass", None) is None:
            return
        self._last_write_ts = time.monotonic()
        if self._is_same_emitted():
            return
        self.async_write_ha_state()

    def async_write_ha_state(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        self._last_emitted = (self.available, self.native_value)
        super().async_write_ha_state()

    @property
    def options(self) -> Any:  # HA enum options (ENUM device class only)
        if getattr(self, "_enum", False):
            return self._value_labels_bundle()[1]
        return None

    @property
    def native_value(self) -> Any:
        v = self.pv()
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        if self._enum:
            lbl = self._enum_label_of(v)
            if lbl is None and isinstance(v, bool):
                lbl = self._enum_label_of(int(v))
            if lbl is not None:
                v = lbl
            else:
                s = str(v)
                opts = self._value_labels_bundle()[1]
                if opts and s not in opts:
                    return None
                v = s
        elif (ratio := getattr(self, "_ratio", None)) is not None:
            v = apply_value_ratio(v, ratio)
        if isinstance(v, float) and not math.isfinite(v):
            return None
        v = _clean_sensor_float(v, getattr(self, "_prec", None), getattr(self, "_dc_name", None))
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

    __slots__ = ("_invert", "_off", "_on")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        from .core.display import words

        dc = desc.device_class
        self._invert = binary_invert_flag(desc)
        self._on, self._off = words(dc, getattr(rt, "language", "en"))
        self._attr_device_class = SensorDeviceClass.ENUM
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

    __slots__ = ()
    _unrecorded_attributes = frozenset({"model", "urn", "reason", "hint"})

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, False)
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

    __slots__ = (
        "_last_avail",
        "_last_dt",
        "_last_ts",
        "_last_val",
        "stat",
    )

    _UNITS: ClassVar[dict[str, str]] = {"latency": "ms", "rssi": "dBm"}
    _CLASSES: ClassVar[dict[str, SensorDeviceClass]] = {
        "last_seen": SensorDeviceClass.TIMESTAMP,
        "rssi": SensorDeviceClass.SIGNAL_STRENGTH,
    }

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, False)
        self.stat = self.desc_opts["stat"]
        self._last_val: Any = _MISSING
        self._last_avail: Any = _MISSING
        self._last_ts: Any = _MISSING
        self._last_dt: dt.datetime | None = None
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_native_unit_of_measurement = self._UNITS.get(self.stat)
        self._attr_device_class = self._CLASSES.get(self.stat)
        if self.stat in ("latency", "failed", "rssi"):
            self._attr_state_class = SensorStateClass.MEASUREMENT

    def _flush_coalesced_write(self) -> None:
        self._coalesce_handle = None
        if getattr(self, "hass", None) is None:
            return
        self._last_write_ts = time.monotonic()
        self._last_avail = self.available
        self._last_val = self.native_value
        self.async_write_ha_state()

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if getattr(self, "hass", None) is None or kind not in _PUSH_KINDS:
            return
        if kind == "event" and self.stat != "last_seen":
            return
        avail = self.available
        val = self.native_value
        prev_avail = getattr(self, "_last_avail", _MISSING)
        prev_val = getattr(self, "_last_val", _MISSING)
        if avail == prev_avail and val == prev_val:
            return
        self._last_avail = avail
        self._last_val = val
        if kind == "display" or prev_avail is _MISSING or avail != prev_avail or prev_val is None or val is None:
            self._last_write_ts = time.monotonic()
            self.async_write_ha_state()
            return
        self._schedule_coalesced_write(_LINK_STAT_COALESCE_S)

    @property
    def native_value(self) -> Any:
        stat = getattr(self, "stat", "")
        if not stat:
            return None
        rt, did = self.rt, self.did
        if stat == "last_seen":
            ts = rt.last_seen.get(did)
            if ts is None:
                return None
            if ts == getattr(self, "_last_ts", _MISSING) and self._last_dt is not None:
                return self._last_dt
            res = dt.datetime.fromtimestamp(ts, dt.UTC)
            self._last_ts = ts
            self._last_dt = res
            return res
        if stat == "rssi":
            v = (getattr(rt.hub.device(did), "extra", None) or {}).get("rssi")
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
        if stat in ("path", "latency"):
            if "route" not in getattr(rt, "__dict__", {}):
                router = getattr(getattr(rt, "stack", None), "router", None)
                snap_fn = getattr(router, "snapshot", None)
                if callable(snap_fn):
                    try:
                        route = (snap_fn([did]) or {}).get(did) or {}
                    except Exception:
                        route = {}
                else:
                    route = {}
            else:
                route = rt.route(did)
            if stat == "path":
                return route.get("path")
            v = route.get("p50_ms")
            return round(v, 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
        if "path_metrics" not in getattr(rt, "__dict__", {}):
            router = getattr(getattr(rt, "stack", None), "router", None)
            m_fn = getattr(router, "metrics", None)
            if callable(m_fn):
                try:
                    m = m_fn(did) or {}
                except Exception:
                    m = {}
            else:
                m = {}
        else:
            m = rt.path_metrics(did)
        return sum(int(s.get("error", 0)) + int(s.get("timeout", 0)) for s in m.values() if isinstance(s, dict))


class UniHomeCloudStatSensor(UniHomeEntity, RestoreEntity, SensorEntity):
    """Cloud daily/monthly energy consumption sensor backed by Mi Cloud ``/v2/user/statistics``."""

    __slots__ = (
        "_restored",
        "_stat_attr",
    )

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: float | None = None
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
            self._restored = _parse_restored_number(val, as_float=True)

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind == "cloud_stat":
            if getattr(self, "hass", None) is not None:
                snap = (self.available, self.native_value)
                if snap == self._last_snap:
                    return
                self._last_snap = snap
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


async_setup_entry = make_platform_setup(
    "sensor",
    _factory,
    esphome=True,
    post_setup=async_setup_sgcc_sensors,
)
