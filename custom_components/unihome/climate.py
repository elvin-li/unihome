"""Climate platform: air conditioners, heaters, thermostats."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import (
    alias_legacy_temperature_props,
    make_platform_setup,
)
from .entity import UniHomeEntity, _value_matches, first_keyword

_CELSIUS_UNITS = frozenset({str(UnitOfTemperature.CELSIUS), "°C", "℃", "C"})
_FAHRENHEIT_UNITS = frozenset({str(UnitOfTemperature.FAHRENHEIT), "°F", "℉", "F"})

_KEYWORDS: tuple[tuple[tuple[str, ...], HVACMode], ...] = (
    (("auto",), HVACMode.AUTO),
    (("cool",), HVACMode.COOL),
    (("heat", "warm"), HVACMode.HEAT),
    (("dry", "dehumid"), HVACMode.DRY),
    (("fan", "wind", "ventilat"), HVACMode.FAN_ONLY),
)
SWING_ON, SWING_OFF = "on", "off"
_OFF_RE = re.compile(r"^(?:off|idle|stop|power ?off|shut ?down|关闭|关机|关|待机|空闲|停止)$")


def hvac_for(description: str) -> HVACMode | None:
    if _OFF_RE.match(description.strip().lower()):
        return HVACMode.OFF
    return first_keyword(description, _KEYWORDS)


def _build_fan_range(raw: Any) -> tuple[tuple[int | float, str], ...]:
    """Expand a numeric ``[lo, hi, step?]`` fan_range into ``(raw_value, label)`` pairs."""
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return ()
    lo = safe_float(raw[0])
    hi = safe_float(raw[1])
    step_raw = safe_float(raw[2]) if len(raw) > 2 else None
    if lo is None or hi is None or hi < lo:
        return ()
    step = step_raw if (step_raw is not None and step_raw > 0) else 1.0
    items: list[tuple[int | float, str]] = []
    idx = 0
    while idx < 500:
        v = lo + idx * step
        if v > hi + 1e-9:
            break
        if abs(v - round(v)) < 1e-6:
            rv: int | float = int(round(v))
            lbl = str(rv)
        else:
            rv = round(v, 4)
            lbl = f"{rv:g}"
        items.append((rv, lbl))
        idx += 1
    return tuple(items)


class UniHomeClimate(UniHomeEntity, ClimateEntity):
    _enable_turn_on_off_backwards_compatibility = False
    _mode_map: dict[HVACMode, Any] = {}
    _attr_hvac_modes: list[HVACMode] = []
    _swing_vlist: bool = False
    _fan_range_items: tuple[tuple[int | float, str], ...] = ()

    _UNSET_TEMP = object()

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        self._temp_sensor_id: str = ""
        self._unsub_temp_sensor: Callable[[], None] | None = None
        self._last_bound_temp: Any = self._UNSET_TEMP
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(ClimateEntity, desc, with_step=True)
        # HVAC mode -> MIoT mode value (first match wins)
        self._mode_map = {}
        for v, d in self.vlist("mode"):
            m = hvac_for(d)
            if m is not None and m not in self._mode_map:
                self._mode_map[m] = v
        has_off = self.has("on") or HVACMode.OFF in self._mode_map
        modes = [HVACMode.OFF] if has_off else []
        modes += [m for m in self._mode_map if m != HVACMode.OFF] or [HVACMode.AUTO]
        self._attr_hvac_modes = modes
        f = ClimateEntityFeature(0)
        if self.has("target_temperature"):
            f |= ClimateEntityFeature.TARGET_TEMPERATURE
        has_fan_vlist = bool(self.vlist("fan_level"))
        self._fan_range_items = (
            () if has_fan_vlist else _build_fan_range(self.desc_opts.get("fan_range"))
        )
        if self.has("fan_level") and (has_fan_vlist or self._fan_range_items):
            f |= ClimateEntityFeature.FAN_MODE
        self._swing_vlist = bool(self.vlist("swing"))
        if self.has("swing"):
            f |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = (
                self.vlist_descriptions("swing") if self._swing_vlist else [SWING_ON, SWING_OFF]
            )
        if has_off:
            f |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        self._attr_supported_features = f

    def _bound_temp_sensor(self) -> str:
        rt = getattr(self, "rt", None)
        display_fn = getattr(rt, "display", None)
        if not callable(display_fn):
            return ""
        try:
            opts = display_fn(self.unique_id, "climate")
        except Exception:
            return ""
        return str((opts or {}).get("temp_sensor") or "").strip().lower()

    def _native_unit(self) -> str:
        unit = getattr(self, "_attr_native_temperature_unit", None) or getattr(self, "_attr_temperature_unit", None)
        return str(unit or UnitOfTemperature.CELSIUS)

    @property
    def native_target_temperature(self) -> float | None:
        return safe_float(self.pv("target_temperature"))

    @property
    def current_humidity(self) -> float | None:
        return safe_float(self.pv("current_humidity"))

    @property
    def native_current_temperature(self) -> float | None:
        bound = self._bound_temp_sensor()
        hass = getattr(self, "hass", None)
        states = getattr(hass, "states", None) if hass is not None else None
        if bound and states is not None:
            st = states.get(bound)
            raw = getattr(st, "state", None) if st is not None else None
            if raw not in (None, "", "unknown", "unavailable"):
                val = safe_float(raw)
                if val is not None:
                    attrs = getattr(st, "attributes", None) or {}
                    src_unit = str(attrs.get("unit_of_measurement") or "").strip()
                    dst_unit = self._native_unit()
                    if src_unit in _FAHRENHEIT_UNITS and dst_unit in _CELSIUS_UNITS:
                        val = round((val - 32.0) * 5.0 / 9.0, 2)
                    elif src_unit in _CELSIUS_UNITS and dst_unit in _FAHRENHEIT_UNITS:
                        val = round(val * 9.0 / 5.0 + 32.0, 2)
                    return val
        return safe_float(self.pv("current_temperature"))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._sync_temp_sensor_listener()

    async def async_will_remove_from_hass(self) -> None:
        self._unsub_temp_sensor_listener()
        sup = getattr(super(), "async_will_remove_from_hass", None)
        if callable(sup):
            await sup()

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind == "display":
            self._sync_temp_sensor_listener()
        super()._on_push(kind, payload)

    def _unsub_temp_sensor_listener(self) -> None:
        unsub = self._unsub_temp_sensor
        self._unsub_temp_sensor = None
        self._temp_sensor_id = ""
        self._last_bound_temp = self._UNSET_TEMP
        if callable(unsub):
            unsub()

    def _sync_temp_sensor_listener(self) -> None:
        bound = self._bound_temp_sensor()
        if bound == self._temp_sensor_id and (not bound or self._unsub_temp_sensor is not None):
            return
        self._unsub_temp_sensor_listener()
        hass = getattr(self, "hass", None)
        if not bound or hass is None:
            return
        try:
            from homeassistant.helpers.event import async_track_state_change_event
        except (ImportError, AttributeError):
            return
        try:
            self._unsub_temp_sensor = async_track_state_change_event(hass, [bound], self._on_bound_temp_change)
            self._temp_sensor_id = bound
            self._last_bound_temp = self.native_current_temperature
        except Exception:
            self._unsub_temp_sensor = None
            self._temp_sensor_id = ""

    @callback
    def _on_bound_temp_change(self, event: Any) -> None:
        cur = self.native_current_temperature
        if cur == self._last_bound_temp:
            return
        self._last_bound_temp = cur
        self.async_write_ha_state()

    @property
    def hvac_mode(self) -> HVACMode | None:
        on_b = safe_bool(self.pv("on")) if self.has("on") else None
        if on_b is False:
            return HVACMode.OFF
        v = self.pv("mode")
        if v is not None:
            for m, mv in self._mode_map.items():
                if _value_matches(mv, v):
                    return m
        if self.has("on") and on_b is None:
            return None
        if not self._attr_hvac_modes:
            return None
        return next((m for m in self._attr_hvac_modes if m != HVACMode.OFF), None)

    @property
    def fan_modes(self) -> list[str] | None:
        vlist = self.vlist_descriptions("fan_level")
        if vlist:
            return vlist
        if self._fan_range_items:
            return [lbl for _, lbl in self._fan_range_items]
        return None

    @property
    def fan_mode(self) -> str | None:
        if self.vlist("fan_level"):
            return self.pv_describe("fan_level")
        if self._fan_range_items:
            fv = safe_float(self.pv("fan_level"))
            if fv is None:
                return None
            for rv, lbl in self._fan_range_items:
                if abs(float(rv) - fv) < 1e-6:
                    return lbl
        return None

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if self.vlist("fan_level"):
            await self.async_set_roles({"fan_level": self.lookup("fan_level", fan_mode)})
            return
        if self._fan_range_items:
            want = str(fan_mode).strip().lower()
            for rv, lbl in self._fan_range_items:
                if lbl.lower() == want:
                    await self.async_set_roles({"fan_level": rv})
                    return
            wf = safe_float(fan_mode)
            if wf is not None:
                for rv, _lbl in self._fan_range_items:
                    if abs(float(rv) - wf) < 1e-6:
                        await self.async_set_roles({"fan_level": rv})
                        return
            raise ValueError(f"{fan_mode!r} is not a valid option")
        await self.async_set_roles({"fan_level": self.lookup("fan_level", fan_mode)})

    @property
    def swing_mode(self) -> str | None:
        if self._swing_vlist:
            return self.pv_describe("swing")
        b = safe_bool(self.pv("swing"))
        return None if b is None else (SWING_ON if b else SWING_OFF)

    async def async_turn_on(self) -> None:
        if self.has("on"):
            await self.async_set_roles({"on": True})
            return
        for m, mv in self._mode_map.items():
            if m != HVACMode.OFF:
                await self.async_set_roles({"mode": mv})
                return

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            if self.has("on"):
                await self.async_set_roles({"on": False})
            elif HVACMode.OFF in self._mode_map:
                await self.async_set_roles({"mode": self._mode_map[HVACMode.OFF]})
            return
        values: dict[str, Any] = {"on": True} if self.has("on") else {}
        if hvac_mode in self._mode_map:
            values["mode"] = self._mode_map[hvac_mode]
        await self.async_set_roles(values)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            if kwargs.get("hvac_mode"):
                await self.async_set_hvac_mode(kwargs["hvac_mode"])
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if self._swing_vlist:
            await self.async_set_roles({"swing": self.lookup("swing", swing_mode)})
        else:
            await self.async_set_roles({"swing": swing_mode == SWING_ON})


alias_legacy_temperature_props(UniHomeClimate, ClimateEntity)

async_setup_entry = make_platform_setup("climate", UniHomeClimate, esphome=True)
