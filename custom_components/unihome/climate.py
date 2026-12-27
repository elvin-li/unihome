"""Climate platform: air conditioners, heaters, thermostats."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any, ClassVar

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback

from unihome.core.device_classify import VRF_SLOW_SYNC_MODEL_PREFIXES
from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import alias_legacy_temperature_props, make_platform_setup
from .entity import UniHomeEntity, _value_matches, first_keyword

_CELSIUS_UNITS = frozenset({str(UnitOfTemperature.CELSIUS), "°C", "℃", "C"})
_FAHRENHEIT_UNITS = frozenset({str(UnitOfTemperature.FAHRENHEIT), "°F", "℉", "F"})

_KEYWORDS: tuple[tuple[tuple[str, ...], HVACMode], ...] = (
    (("auto", "自动", "智能"), HVACMode.AUTO),
    (("cool", "制冷"), HVACMode.COOL),
    (("heat", "warm", "制热", "取暖", "供暖", "暖风"), HVACMode.HEAT),
    (("dry", "dehumid", "defog", "demist", "除湿", "干燥", "除雾"), HVACMode.DRY),
    (("fan", "wind", "ventilat", "送风", "吹风", "换气", "通风"), HVACMode.FAN_ONLY),
)
SWING_ON, SWING_OFF = "on", "off"
_OFF_RE = re.compile(r"^(?:off|idle|stop|power ?off|shut ?down|关闭|关机|关|待机|空闲|停止)$")
_PLACEHOLDER_MODE_RE = re.compile(r"^(?:other|unknown|none|null|undefined|n/?a|其他|其它|未知|无)$", re.IGNORECASE)
_LOG = logging.getLogger(__name__)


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
            rv: int | float = round(v)
            lbl = str(rv)
        else:
            rv = round(v, 4)
            lbl = f"{rv:g}"
        items.append((rv, lbl))
        idx += 1
    return tuple(items)


class UniHomeClimate(UniHomeEntity, ClimateEntity):
    __slots__ = (
        "_fan_range_items",
        "_has_fan_vlist",
        "_known_mode_vals",
        "_last_bound_temp",
        "_mode_map",
        "_mode_val_to_hvac",
        "_swing_h_vlist",
        "_swing_vlist",
        "_temp_sensor_id",
        "_unsub_temp_sensor",
    )

    _attr_hvac_modes: ClassVar[list[HVACMode]] = []

    _UNSET_TEMP = object()

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        self._temp_sensor_id: str = ""
        self._unsub_temp_sensor: Callable[[], None] | None = None
        self._last_bound_temp: Any = self._UNSET_TEMP
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(ClimateEntity, desc, with_step=True)
        # HVAC mode -> MIoT mode value (first match wins for writes; all matching values map on read)
        self._mode_map = {}
        mode_vlist = self.vlist("mode")
        self._known_mode_vals = tuple(
            v for v, d in mode_vlist if not _PLACEHOLDER_MODE_RE.match(str(d).strip())
        )
        val_to_hvac: list[tuple[Any, HVACMode]] = []
        for v, d in mode_vlist:
            m = hvac_for(d)
            if m is not None:
                val_to_hvac.append((v, m))
                if m not in self._mode_map:
                    self._mode_map[m] = v
        self._mode_val_to_hvac = tuple(val_to_hvac)
        has_off = self.has("on") or HVACMode.OFF in self._mode_map
        modes = [HVACMode.OFF] if has_off else []
        modes += [m for m in self._mode_map if m != HVACMode.OFF] or [HVACMode.AUTO]
        self._attr_hvac_modes = modes
        f = ClimateEntityFeature(0)
        if self.has("target_temperature"):
            f |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self.has("target_humidity"):
            f |= ClimateEntityFeature.TARGET_HUMIDITY
            hr = self.desc_opts.get("humidity_range") or self.prange("target_humidity")
            if isinstance(hr, (list, tuple)) and len(hr) >= 2:
                hlo, hhi = safe_float(hr[0]), safe_float(hr[1])
                if hlo is not None and hhi is not None:
                    self._attr_min_humidity = hlo
                    self._attr_max_humidity = hhi
        if self.has("preset") and self.vlist("preset"):
            f |= ClimateEntityFeature.PRESET_MODE
            self._attr_preset_modes = self.vlist_descriptions("preset")
        fan_vlist = self.vlist("fan_level")
        has_fan_vlist = bool(fan_vlist)
        self._has_fan_vlist = has_fan_vlist
        self._fan_range_items = (
            () if has_fan_vlist else _build_fan_range(self.desc_opts.get("fan_range"))
        )
        if self.has("fan_level") and (has_fan_vlist or self._fan_range_items):
            f |= ClimateEntityFeature.FAN_MODE
        if has_fan_vlist:
            self._attr_fan_modes = [d for _, d in fan_vlist]
        elif self._fan_range_items:
            self._attr_fan_modes = [lbl for _, lbl in self._fan_range_items]
        self._swing_vlist = bool(self.vlist("swing"))
        if self.has("swing"):
            f |= ClimateEntityFeature.SWING_MODE
            self._attr_swing_modes = (
                self.vlist_descriptions("swing") if self._swing_vlist else [SWING_ON, SWING_OFF]
            )
        self._swing_h_vlist = bool(self.vlist("swing_horizontal"))
        if self.has("swing_horizontal"):
            f |= ClimateEntityFeature.SWING_HORIZONTAL_MODE
            self._attr_swing_horizontal_modes = (
                self.vlist_descriptions("swing_horizontal") if self._swing_h_vlist else [SWING_ON, SWING_OFF]
            )
        if has_off:
            f |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        self._attr_supported_features = f
        self._temp_sensor_id = self._bound_temp_sensor()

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
        unit = getattr(self, "_attr_native_temperature_unit", None)
        return str(unit or UnitOfTemperature.CELSIUS)

    @property
    def native_target_temperature(self) -> float | None:
        return safe_float(self.pv("target_temperature"))

    @property
    def current_humidity(self) -> float | None:
        return safe_float(self.pv("current_humidity"))

    @property
    def target_humidity(self) -> float | None:
        return safe_float(self.pv("target_humidity"))

    @property
    def preset_mode(self) -> str | None:
        return self.pv_describe("preset") if self.has("preset") else None

    @property
    def hvac_action(self) -> HVACAction | None:
        mode = self.hvac_mode
        if mode is None:
            return None
        if mode == HVACMode.OFF:
            return HVACAction.OFF
        if mode == HVACMode.DRY:
            return HVACAction.DRYING
        if mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        cur = self.native_current_temperature
        tgt = self.native_target_temperature
        if mode == HVACMode.COOL:
            return HVACAction.IDLE if (cur is not None and tgt is not None and cur <= tgt) else HVACAction.COOLING
        if mode == HVACMode.HEAT:
            return HVACAction.IDLE if (cur is not None and tgt is not None and cur >= tgt) else HVACAction.HEATING
        if cur is not None and tgt is not None:
            if cur > tgt:
                return HVACAction.COOLING
            if cur < tgt:
                return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def native_current_temperature(self) -> float | None:
        if getattr(getattr(self, "rt", None), "entry", None) is not None:
            bound = getattr(self, "_temp_sensor_id", "")
        else:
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
        await super().async_will_remove_from_hass()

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
            self._temp_sensor_id = bound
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
        self._safe_write_ha_state()

    @property
    def hvac_mode(self) -> HVACMode | None:
        on_b = safe_bool(self.pv("on")) if self.has("on") else None
        if on_b is False:
            return HVACMode.OFF
        v = self.pv("mode")
        if v is not None:
            for mv, m in getattr(self, "_mode_val_to_hvac", ()):
                if _value_matches(mv, v):
                    return m
        known_vals = getattr(self, "_known_mode_vals", ())
        valid_preset = v is not None and (not known_vals or any(_value_matches(kv, v) for kv in known_vals))
        if (
            (self.has("on") and on_b is None)
            or (HVACMode.OFF in self._mode_map and not valid_preset)
        ):
            return None
        if not self._attr_hvac_modes:
            return None
        return next((m for m in self._attr_hvac_modes if m != HVACMode.OFF), None)

    @property
    def fan_mode(self) -> str | None:
        if self._has_fan_vlist:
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
        if self._has_fan_vlist:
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

    @property
    def swing_horizontal_mode(self) -> str | None:
        if not self.has("swing_horizontal"):
            return None
        if self._swing_h_vlist:
            return self.pv_describe("swing_horizontal")
        b = safe_bool(self.pv("swing_horizontal"))
        return None if b is None else (SWING_ON if b else SWING_OFF)

    def _turn_on_mode_value(self) -> Any | None:
        want = self.desc_opts.get("turn_on_hvac")
        if not want or not self.has("mode"):
            return None
        want_str = str(want).strip()
        hm = hvac_for(want_str)
        if hm is not None and hm in self._mode_map:
            return self._mode_map[hm]
        for val, desc in self.vlist("mode"):
            if want_str.lower() in desc.strip().lower():
                return val
        return None

    async def async_turn_on(self) -> None:
        mv = self._turn_on_mode_value()
        if self.has("on"):
            values: dict[str, Any] = {"on": True}
            if mv is not None:
                values["mode"] = mv
            await self.async_set_roles(values)
            return
        if mv is not None:
            await self.async_set_roles({"mode": mv})
            return
        for m, val in self._mode_map.items():
            if m != HVACMode.OFF:
                await self.async_set_roles({"mode": val})
                return

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    def _needs_mode_commit_temp(self) -> bool:
        if bool(self.desc_opts.get("mode_commit_temp")):
            return True
        model = str(getattr(self.info, "model", "") or "").strip().lower()
        return model.startswith(VRF_SLOW_SYNC_MODEL_PREFIXES)

    async def _async_set_hvac_mode(self, hvac_mode: HVACMode, *, commit_temp: bool = True) -> None:
        if hvac_mode == HVACMode.OFF:
            if self.has("on"):
                await self.async_set_roles({"on": False})
            elif HVACMode.OFF in self._mode_map:
                await self.async_set_roles({"mode": self._mode_map[HVACMode.OFF]})
            return
        if self._needs_mode_commit_temp():
            if self.has("on") and safe_bool(self.pv("on")) is not True:
                await self.async_set_roles({"on": True})
            if hvac_mode in self._mode_map:
                await self.async_set_roles({"mode": self._mode_map[hvac_mode]})
            if commit_temp and self.has("target_temperature"):
                cur_temp = self.native_target_temperature
                if cur_temp is not None:
                    try:
                        await self.async_set_roles({"target_temperature": cur_temp})
                    except Exception as err:
                        _LOG.debug(
                            "%s follow-up target_temperature commit after mode=%s failed: %s",
                            self.did,
                            hvac_mode,
                            err,
                        )
            return
        values: dict[str, Any] = {"on": True} if self.has("on") else {}
        if hvac_mode in self._mode_map:
            values["mode"] = self._mode_map[hvac_mode]
        await self.async_set_roles(values)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._async_set_hvac_mode(hvac_mode, commit_temp=True)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            if kwargs.get("hvac_mode"):
                await self._async_set_hvac_mode(kwargs["hvac_mode"], commit_temp=False)
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if self._swing_vlist:
            await self.async_set_roles({"swing": self.lookup("swing", swing_mode)})
        else:
            await self.async_set_roles({"swing": swing_mode == SWING_ON})

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        if self._swing_h_vlist:
            await self.async_set_roles({"swing_horizontal": self.lookup("swing_horizontal", swing_horizontal_mode)})
        else:
            await self.async_set_roles({"swing_horizontal": swing_horizontal_mode == SWING_ON})

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_set_roles({"preset": self.lookup("preset", preset_mode)})

    async def async_set_humidity(self, humidity: int) -> None:
        await self.async_set_roles({"target_humidity": humidity})


alias_legacy_temperature_props(UniHomeClimate, ClimateEntity)


async_setup_entry = make_platform_setup("climate", UniHomeClimate, esphome=True)
