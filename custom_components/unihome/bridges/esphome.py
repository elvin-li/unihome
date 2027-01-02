"""HA entity & device bridge for persistent UniHome ESPHome nodes."""

from __future__ import annotations



import asyncio
import contextlib
import logging
import math
import re
import time
from collections.abc import Callable, Mapping
from functools import partial
from types import SimpleNamespace
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.components.lock import LockEntity, LockEntityFeature
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.components.text import TextEntity, TextMode
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntity, WaterHeaterEntityFeature
from homeassistant.const import ATTR_TEMPERATURE, EntityCategory, STATE_OFF, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from unihome.core.values import safe_float as _finite_float
from unihome.platforms.esphome import (
    EspHomeManager,
    is_fake_ip,
    merge_esphome_specs,
)
from unihome.platforms.esphome.updater import (
    get_esphome_versions,
    ota_update_node,
)

from .. import _util
from .._platform_helpers import alias_legacy_temperature_props, set_temperature_unit
from ..const import DOMAIN
from ..entity import merge_unrecorded_attributes
from .base import ManagedBridge
_ESP_BACKUP_RE = re.compile(r"^(.+?)_esphome_backup(?:_\d+)?$")
_ESP_SUFFIX_RE = re.compile(r"^(.+)_(\d+)$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SPACE_SEP_RE = re.compile(r"[\s_\-]+")
_LEGACY_SUBDEV_TAIL_RE = re.compile(r"@\d+$")
_TAIL_DIGITS_RE = re.compile(r"(\d+)$")
_CO2_RE = re.compile(r"carbon_dioxide|\bco2\b", re.I)
_AQ_MODEL_RE = re.compile(r"bry88ab151k|air[_.\s-]?(?:sensor|monitor)|空气检测", re.I)
_AUX_SWITCH_RE = re.compile(r"adaptive|led|indicator|lock|child|restart|指示灯|童锁|按键锁|采样|key[_ -]?lock|btn[_ -]?lock|button[_ -]?lock", re.I)
_AUX_LIGHT_RE = re.compile(
    r"指示灯|状态灯|背光|按键灯|电源灯|信号灯|提示灯|wifi\s*灯|"
    r"\b(?:indicator|status[_ -]?led|backlight|power[_ -]?led|wifi[_ -]?led|sys(?:tem)?[_ -]?led|btn[_ -]?led|led[_ -]?(?:status|indicator|power|wifi|ring))\b",
    re.I,
)
_PLUG_HINT_RE = re.compile(r"plug|strip|outlet|socket|power[_ -]?strip|powerbar|cmpower|排插|插座|插排|插线板|接线板|拖线板", re.I)
_MAJOR_CTL_PLATFORMS = ("climate", "water_heater", "humidifier", "fan", "cover", "lock", "vacuum", "camera", "media_player")
_UNLOADING_ENTRY_STATES = frozenset({"loaded", "unload_in_progress", "setup_in_progress"})

__all__ = [
    "EspHomeHaBridge",
    "UniHomeEspBinarySensor",
    "UniHomeEspButton",
    "UniHomeEspClimate",
    "UniHomeEspCover",
    "UniHomeEspFan",
    "UniHomeEspLight",
    "UniHomeEspLock",
    "UniHomeEspNumber",
    "UniHomeEspSelect",
    "UniHomeEspSensor",
    "UniHomeEspSwitch",
    "UniHomeEspText",
    "UniHomeEspUpdate",
    "UniHomeEspWaterHeater",
    "async_setup_esphome_entities",
    "esphome_kind_for_info",
    "esphome_unique_id",
    "merge_esphome_specs",
]
_LOG = logging.getLogger(__name__)
_INFO_KIND_MAP: dict[str, tuple[str, str]] = {
    "SensorInfo": ("sensor", "sensor"),
    "TextSensorInfo": ("sensor", "text_sensor"),
    "BinarySensorInfo": ("binary_sensor", "binary_sensor"),
    "SwitchInfo": ("switch", "switch"),
    "NumberInfo": ("number", "number"),
    "ButtonInfo": ("button", "button"),
    "LightInfo": ("light", "light"),
    "SelectInfo": ("select", "select"),
    "ClimateInfo": ("climate", "climate"),
    "CoverInfo": ("cover", "cover"),
    "FanInfo": ("fan", "fan"),
    "LockInfo": ("lock", "lock"),
    "TextInfo": ("text", "text"),
    "WaterHeaterInfo": ("water_heater", "water_heater"),
}
_CLIMATE_INT_TO_HVAC: dict[int, HVACMode] = {
    0: HVACMode.OFF,
    1: HVACMode.HEAT_COOL,
    2: HVACMode.COOL,
    3: HVACMode.HEAT,
    4: HVACMode.FAN_ONLY,
    5: HVACMode.DRY,
    6: HVACMode.AUTO,
}
_CLIMATE_NAME_TO_HVAC: dict[str, HVACMode] = {m.name: m for m in HVACMode}
_HVAC_TO_CLIMATE_INT: dict[HVACMode, int] = {v: k for k, v in _CLIMATE_INT_TO_HVAC.items()}
_CLIMATE_ACTION_MAP: dict[int | str, str] = {
    0: "off",
    "OFF": "off",
    2: "cooling",
    "COOLING": "cooling",
    3: "heating",
    "HEATING": "heating",
    4: "idle",
    "IDLE": "idle",
    5: "drying",
    "DRYING": "drying",
    6: "fan",
    "FAN": "fan",
    7: "defrosting",
    "DEFROSTING": "defrosting",
}
_FAN_MODE_INT_TO_STR: dict[int, str] = {
    0: "on",
    1: "off",
    2: "auto",
    3: "low",
    4: "medium",
    5: "high",
    6: "middle",
    7: "focus",
    8: "diffuse",
    9: "quiet",
}
_FAN_MODE_STR_TO_INT: dict[str, int] = {v: k for k, v in _FAN_MODE_INT_TO_STR.items()}
_SWING_MODE_INT_TO_STR: dict[int, str] = {
    0: "off",
    1: "both",
    2: "vertical",
    3: "horizontal",
}
_SWING_MODE_STR_TO_INT: dict[str, int] = {v: k for k, v in _SWING_MODE_INT_TO_STR.items()}
_PRESET_INT_TO_STR: dict[int, str] = {
    0: "none",
    1: "home",
    2: "away",
    3: "boost",
    4: "comfort",
    5: "eco",
    6: "sleep",
    7: "activity",
}
_PRESET_STR_TO_INT: dict[str, int] = {v: k for k, v in _PRESET_INT_TO_STR.items()}
_WH_MODE_INT_TO_STR: dict[int, str] = {
    0: "off",
    1: "eco",
    2: "electric",
    3: "performance",
    4: "high_demand",
    5: "heat_pump",
    6: "gas",
}
_WH_MODE_STR_TO_INT: dict[str, int] = {v: k for k, v in _WH_MODE_INT_TO_STR.items()}
_STATE_CLASS_INT_MAP: dict[int, str] = {
    1: "measurement",
    2: "total_increasing",
    3: "total",
    4: "measurement_angle",
}
_NUMBER_MODE_INT_MAP: dict[int, NumberMode] = {
    0: NumberMode.AUTO,
    1: NumberMode.BOX,
    2: NumberMode.SLIDER,
}
def esphome_kind_for_info(info: Any) -> tuple[str, str] | None:
    """Return ``(ha_domain, esp_kind)`` for an ESPHome EntityInfo object."""
    return _INFO_KIND_MAP.get(type(info).__name__)
_UPDATE_UNIQUE_ID_KEY = "firmware"
_FIRMWARE_UID_NAME = _UPDATE_UNIQUE_ID_KEY
_LEGACY_SUBDEV_TAIL_RE = re.compile(r"@\d+$")
def esphome_unique_id(
    mac: str,
    esp_kind: str,
    name_or_obj: str,
    *,
    sub_dev_id: int = 0,
    disambiguate_subdev: bool = False,
) -> str:
    """Return canonical HA entity unique_id matching migrated ESPHome entities."""
    clean_mac = str(mac or "").strip().upper()
    base = f"esphome:{clean_mac}:{esp_kind}:{name_or_obj}"
    return f"{base}@{int(sub_dev_id)}" if (disambiguate_subdev and sub_dev_id) else base


def _colliding_subdev_keys(raw_infos: Mapping[Any, Any]) -> set[tuple[str, str]]:
    """Return ``(esp_kind, name)`` pairs shared across distinct sub-device IDs on one node."""
    seen: dict[tuple[str, str], int] = {}
    colliding: set[tuple[str, str]] = set()
    for key, info in raw_infos.items():
        mapping = esphome_kind_for_info(info)
        if mapping is None:
            continue
        _, esp_kind = mapping
        name = str(getattr(info, "name", "") or f"{esp_kind}_{key}")
        sub_id = int(getattr(info, "device_id", 0) or 0)
        pair = (esp_kind, name)
        prev = seen.get(pair)
        if prev is None:
            seen[pair] = sub_id
        elif prev != sub_id:
            colliding.add(pair)
    return colliding
def _coerce_enum(enum_cls: Any, raw: Any) -> Any:
    if enum_cls is None or raw in (None, ""):
        return None
    if isinstance(raw, str):
        try:
            return enum_cls(raw.lower())
        except ValueError:
            try:
                return enum_cls(raw)
            except ValueError:
                return None
    return None
def _coerce_entity_category(raw: Any) -> EntityCategory | None:
    if raw is None or isinstance(raw, bool) or raw == 0:
        return None
    if isinstance(raw, int):
        if raw == 1:
            return EntityCategory.CONFIG
        if raw == 2:
            return EntityCategory.DIAGNOSTIC
        return None
    name = str(getattr(raw, "name", raw) or "").lower()
    if "config" in name:
        return EntityCategory.CONFIG
    if "diagnostic" in name:
        return EntityCategory.DIAGNOSTIC
    return None
def _mireds_to_kelvin(mireds: float | None) -> int | None:
    f = _finite_float(mireds)
    if f is None or f <= 0:
        return None
    return max(1, round(1_000_000.0 / f))
def _kelvin_to_mireds(kelvin: float | None) -> float | None:
    f = _finite_float(kelvin)
    if f is None or f <= 0:
        return None
    return round(1_000_000.0 / f, 2)
def _ratio_to_pct(val: Any) -> int | None:
    f = _finite_float(val)
    if f is None:
        return None
    return max(0, min(100, round(f * 100.0)))
def _esp_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    val = getattr(raw, "value", None)
    return int(val) if isinstance(val, int) and not isinstance(val, bool) else None
def _esp_model_enum(_cls_name: str, code: int) -> int:
    return int(code)
def _map_esp_modes(raw_modes: Any, table: Mapping[int, str]) -> list[str]:
    """Decode ESPHome enum/int mode items using *table* with lowercase name fallback."""
    return [
        table.get(_esp_int(m)) or str(getattr(m, "name", m) or "").lower()
        for m in (raw_modes or ())
    ]
def _collect_esp_modes(
    info: Any,
    builtin_attr: str,
    custom_attr: str,
    table: Mapping[int, str],
) -> tuple[set[str], list[str]]:
    """Return ``(builtin_set, combined_unique_list)`` for climate mode fields."""
    builtin = _map_esp_modes(getattr(info, builtin_attr, None), table)
    custom = [str(m) for m in (getattr(info, custom_attr, None) or ()) if str(m)]
    combined = list(dict.fromkeys([*(m for m in builtin if m), *custom]))
    return {s for s in builtin if s}, combined
def _apply_esp_temp_range(
    entity: Any,
    info: Any,
    *,
    min_attr: str,
    max_attr: str,
    step_attr: str,
    prec_attr: str | None = None,
) -> None:
    """Apply finite min/max temperature bounds, step, and optional display precision."""
    min_t = _finite_float(getattr(info, min_attr, None))
    max_t = _finite_float(getattr(info, max_attr, None))
    step_t = _finite_float(getattr(info, step_attr, None))
    if min_t is not None and max_t is not None and max_t > min_t:
        entity._attr_min_temp = min_t
        entity._attr_max_temp = max_t
    if step_t is not None and step_t > 0:
        entity._attr_target_temperature_step = step_t
    if prec_attr:
        prec_t = _finite_float(getattr(info, prec_attr, None))
        if prec_t is not None and prec_t > 0:
            entity._attr_precision = prec_t
def _mgr_device_info(mgr: Any, node_id: str) -> Mapping[str, Any]:
    nodes = getattr(mgr, "_nodes", None)
    if isinstance(nodes, Mapping):
        rt = nodes.get(node_id)
        return rt.device_info if rt is not None else {}
    return mgr.device_info(node_id)
def _esp_float_prop(attr: str) -> property:
    return property(lambda self: None if (st := self._raw_state()) is None else _finite_float(getattr(st, attr, None)))
def _esp_pct_prop(attr: str) -> property:
    return property(lambda self: None if (st := self._raw_state()) is None else _ratio_to_pct(getattr(st, attr, None)))
def _esp_bool_prop(attr: str = "state", *, valid: bool = False) -> property:
    if valid:
        return property(lambda self: None if (val := self._valid_state()) is None else bool(val))
    return property(
        lambda self: None
        if (st := self._raw_state()) is None or (val := getattr(st, attr, None)) is None
        else bool(val)
    )
def _esp_int_eq_prop(code: int, attr: str = "state") -> property:
    return property(
        lambda self: _esp_int(getattr(st, attr, None)) == code if (st := self._raw_state()) is not None else False
    )


try:
    from unihome.core.native import get_native_core as _esp_get_nc
    _esp_nc = _esp_get_nc()
    _ESP_NATIVE_DEADBAND = getattr(_esp_nc, "deadband_threshold_for_class", None)
    _ESP_NATIVE_SUPPRESS = getattr(_esp_nc, "should_suppress_jitter", None)
except Exception:
    _ESP_NATIVE_DEADBAND = None
    _ESP_NATIVE_SUPPRESS = None
class _EspBaseEntity(Entity):
    """Common device/state/suffix-reclaim base for bridged ESPHome entities."""

    _unrecorded_attributes = getattr(Entity, "_unrecorded_attributes", frozenset())

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        merge_unrecorded_attributes(cls, _EspBaseEntity)

    __slots__ = ("_bridge", "_cached_device_info", "_mac", "_node_id", "_removed")

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str) -> None:
        self._bridge = bridge
        self._node_id = node_id
        self._mac = mac.upper()
        self._removed: bool = False
        self._cached_device_info: DeviceInfo | None = None

    def _can_write_state(self) -> bool:
        if self._removed or self.hass is None or getattr(self, "enabled", True) is False:
            return False
        reg_entry = getattr(self, "registry_entry", None)
        if reg_entry is not None and (
            getattr(reg_entry, "disabled", False) or getattr(reg_entry, "disabled_by", None) is not None
        ):
            return False
        return True

    def add_to_platform_abort(self) -> None:
        self._removed = True
        self._bridge.on_entity_removed(self)
        sup = getattr(super(), "add_to_platform_abort", None)
        if callable(sup):
            sup()

    async def async_added_to_hass(self) -> None:
        self._removed = False
        await super().async_added_to_hass()

    async def async_will_remove_from_hass(self) -> None:
        self._removed = True
        self._bridge.on_entity_removed(self)
        await super().async_will_remove_from_hass()

    @property
    def device_info(self) -> DeviceInfo:
        if self._cached_device_info is None:
            self._cached_device_info = self._bridge.build_device_info(self._node_id, self._mac)
        return self._cached_device_info

    async def _reclaim_on_suffix(self, domain: str | None = None) -> None:
        eid = str(getattr(self, "entity_id", "") or "")
        if _ESP_SUFFIX_RE.match(eid):
            self._bridge.schedule_reclaim_suffixed(domain=domain)
class _UniHomeEspEntity(_EspBaseEntity):
    """Base mixin shared by all bridged ESPHome HA entities."""

    __slots__ = (
        "_key",
        "_last_snap",
        "_sub_dev_id",
    )

    def __init__(
        self,
        bridge: EspHomeHaBridge,
        node_id: str,
        mac: str,
        info: Any,
        esp_kind: str,
    ) -> None:
        super().__init__(bridge, node_id, mac)
        self._key = int(info.key)
        self._last_snap: Any = None
        self._sub_dev_id: int = int(getattr(info, "device_id", 0) or 0)
        object_id = str(getattr(info, "object_id", "") or "").strip()
        self._attr_name = str(getattr(info, "name", "") or f"{esp_kind}_{self._key}")
        if object_id:
            self._attr_suggested_object_id = object_id
        self._attr_unique_id = esphome_unique_id(self._mac, esp_kind, self._attr_name)
        icon = str(getattr(info, "icon", "") or "").strip()
        if icon:
            self._attr_icon = icon
        self._attr_entity_category = _coerce_entity_category(getattr(info, "entity_category", None))
        self._attr_entity_registry_enabled_default = not bool(
            getattr(info, "disabled_by_default", False)
        )

    def _dev_kw(self) -> dict[str, int]:
        """Return the `device_id` kwarg for sub-device entities; empty for the main device."""
        return {"device_id": self._sub_dev_id} if self._sub_dev_id else {}

    async def _send_fixed(self, send_name: str, client_name: str, *args: Any, **kwargs: Any) -> None:
        """Send a fixed-signature command, routing it to the sub-device when the entity has one.

        The manager's `send_switch`/`send_number`/... take no `device_id`, so sub-device
        entities call the aioesphomeapi `*_command` directly through the manager's client
        runner. Main-device entities keep the exact manager call they always made.
        """
        mgr = self._bridge.manager
        if not self._sub_dev_id:
            await getattr(mgr, send_name)(self._node_id, self._key, *args, **kwargs)
            return
        key, dev = self._key, self._sub_dev_id
        await mgr._run_client_cmd(
            self._node_id, lambda c: getattr(c, client_name)(key, *args, device_id=dev, **kwargs)
        )

    def _raw_state(self) -> Any:
        mgr = self._bridge.manager
        nodes = getattr(mgr, "_nodes", None)
        if isinstance(nodes, Mapping):
            rt = nodes.get(self._node_id)
            return rt.raw_states.get(self._key) if rt is not None else None
        raw_fn = getattr(mgr, "raw_state", None)
        if callable(raw_fn):
            return raw_fn(self._node_id, self._key)
        return mgr.raw_states(self._node_id).get(self._key)

    def _valid_state(self) -> Any:
        st = self._raw_state()
        if st is None or bool(getattr(st, "missing_state", False)):
            return None
        return getattr(st, "state", None)

    @property
    def available(self) -> bool:
        if not self._bridge.is_node_connected(self._node_id):
            return False
        st = self._raw_state()
        return not (st is not None and bool(getattr(st, "missing_state", False)))

    def notify_state(self) -> None:
        if not self._can_write_state():
            return
        snap = (self.available, self._raw_state())
        if snap == self._last_snap:
            return
        self._last_snap = snap
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._reclaim_on_suffix()
_ESP_JITTER_WINDOW_S = _util.JITTER_WINDOW_S
_ESP_JITTER_DEADBAND = _util.JITTER_DEADBAND
class UniHomeEspSensor(_UniHomeEspEntity, SensorEntity):
    """Bridged ESPHome numeric or text sensor."""

    __slots__ = ("_dec", "_coalesce_handle", "_skip_throttle", "_last_emit_ts")
    _unrecorded_attributes = getattr(SensorEntity, "_unrecorded_attributes", frozenset()) | frozenset({"full_value"})

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._coalesce_handle: Any = None
        self._last_emit_ts: float = 0.0
        is_text = esp_kind == "text_sensor"
        self._skip_throttle = is_text
        self._dec: int | None = None
        self._attr_device_class = _coerce_enum(SensorDeviceClass, getattr(info, "device_class", None))
        self._attr_force_update = bool(getattr(info, "force_update", False))
        if not is_text:
            unit = str(getattr(info, "unit_of_measurement", "") or "").strip()
            self._attr_native_unit_of_measurement = unit or None
            dec = getattr(info, "accuracy_decimals", None)
            if isinstance(dec, int) and not isinstance(dec, bool) and 0 <= dec <= 6:
                self._attr_suggested_display_precision = dec
                self._dec = dec
            sc = getattr(info, "state_class", None)
            if isinstance(sc, int) and sc in _STATE_CLASS_INT_MAP:
                self._attr_state_class = _coerce_enum(SensorStateClass, _STATE_CLASS_INT_MAP[sc])
            elif sc not in (None, 0, ""):
                self._attr_state_class = _coerce_enum(SensorStateClass, str(getattr(sc, "name", sc)))

    def _cancel_coalesce(self) -> None:
        handle = self._coalesce_handle
        if handle is not None:
            self._coalesce_handle = None
            cancel = getattr(handle, "cancel", None)
            if callable(cancel):
                cancel()

    def _snapshot(self) -> tuple[Any, Any, str | None]:
        avail = self.available
        val = self.native_value
        raw = self._valid_state()
        full = raw if isinstance(raw, str) and len(raw) > 255 else None
        return (avail, val, full)

    def _jitter_deadband(self) -> float | None:
        raw_dc = getattr(self, "_attr_device_class", None)
        dc_key = str(getattr(raw_dc, "value", raw_dc) or "")
        if _ESP_NATIVE_DEADBAND is not None and dc_key:
            return _ESP_NATIVE_DEADBAND(dc_key, 0.0)
        return _ESP_JITTER_DEADBAND.get(dc_key)

    def _within_jitter_deadband(self, prev_val: Any, cur_val: Any) -> bool:
        if self._skip_throttle:
            return False
        if getattr(self, "_attr_state_class", None) != SensorStateClass.MEASUREMENT:
            return False
        last_ts = getattr(self, "_last_emit_ts", 0.0)
        if last_ts <= 0.0:
            return False
        if (
            not isinstance(prev_val, (int, float))
            or isinstance(prev_val, bool)
            or not isinstance(cur_val, (int, float))
            or isinstance(cur_val, bool)
        ):
            return False
        pv_f, cv_f = float(prev_val), float(cur_val)
        if not (math.isfinite(pv_f) and math.isfinite(cv_f)):
            return False
        raw_dc = getattr(self, "_attr_device_class", None)
        dc_key = str(getattr(raw_dc, "value", raw_dc) or "")
        elapsed = time.monotonic() - last_ts
        if _ESP_NATIVE_SUPPRESS is not None and dc_key:
            return bool(_ESP_NATIVE_SUPPRESS(dc_key, pv_f, cv_f, elapsed, _ESP_JITTER_WINDOW_S))
        db = self._jitter_deadband()
        return db is not None and elapsed < _ESP_JITTER_WINDOW_S and abs(cv_f - pv_f) < db

    def _flush_coalesced_write(self) -> None:
        self._coalesce_handle = None
        if not self._can_write_state():
            return
        snap = self._snapshot()
        prev = self._last_snap
        if not bool(getattr(self, "_attr_force_update", False)) and (
            snap == prev
            or (prev is not None and prev[0] == snap[0] and self._within_jitter_deadband(prev[1], snap[1]))
        ):
            return
        self._last_snap = snap
        self._last_emit_ts = time.monotonic()
        self.async_write_ha_state()

    def _schedule_coalesced_write(self) -> None:
        if self._coalesce_handle is not None:
            return
        delay = 15.0 if self._jitter_deadband() is not None else 5.0
        loop = getattr(self.hass, "loop", None)
        if loop is None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
        call_later = getattr(loop, "call_later", None) if loop is not None else None
        if callable(call_later):
            self._coalesce_handle = call_later(delay, self._flush_coalesced_write)
        else:
            self._flush_coalesced_write()

    def notify_state(self) -> None:
        if not self._can_write_state():
            self._cancel_coalesce()
            return
        snap = self._snapshot()
        if bool(getattr(self, "_attr_force_update", False)):
            self._cancel_coalesce()
            self._last_snap = snap
            self._last_emit_ts = time.monotonic()
            self.async_write_ha_state()
            return
        prev = self._last_snap
        if snap == prev or (
            prev is not None and prev[0] == snap[0] and self._within_jitter_deadband(prev[1], snap[1])
        ):
            self._cancel_coalesce()
            return
        if self._skip_throttle or prev is None or prev[0] != snap[0] or prev[1] is None or snap[1] is None:
            self._cancel_coalesce()
            self._last_snap = snap
            self._last_emit_ts = time.monotonic()
            self.async_write_ha_state()
            return
        self._schedule_coalesced_write()

    def add_to_platform_abort(self) -> None:
        self._cancel_coalesce()
        super().add_to_platform_abort()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_coalesce()
        await super().async_will_remove_from_hass()

    @property
    def native_value(self) -> Any:
        val = self._valid_state()
        if val is None:
            return None
        if isinstance(val, float):
            if not math.isfinite(val):
                return None
            if self._dec is not None:
                return round(val, self._dec)
            if abs(val) < 1e9 and not val.is_integer():
                return round(val, 4)
            return val
        if isinstance(val, str) and len(val) > 255:
            return val[:252] + "..."
        return val

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        st = self._raw_state()
        val = getattr(st, "state", None) if st is not None else None
        if isinstance(val, str) and len(val) > 255:
            return {"full_value": val}
        return None
class UniHomeEspBinarySensor(_UniHomeEspEntity, BinarySensorEntity):
    """Bridged ESPHome binary sensor."""

    __slots__ = ()
    is_on = _esp_bool_prop(valid=True)

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_device_class = _coerce_enum(BinarySensorDeviceClass, getattr(info, "device_class", None))
class UniHomeEspSwitch(_UniHomeEspEntity, SwitchEntity):
    """Bridged ESPHome switch."""

    __slots__ = ()
    is_on = _esp_bool_prop(valid=True)

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_device_class = _coerce_enum(SwitchDeviceClass, getattr(info, "device_class", None))
        obj_id = str(getattr(info, "object_id", "") or "").strip()
        is_aux = bool(_AUX_SWITCH_RE.search(f"{obj_id} {self._attr_name}"))
        if self._attr_entity_category is None and is_aux:
            self._attr_entity_category = EntityCategory.CONFIG
        elif self._attr_device_class is None and self._attr_entity_category is None:
            dinfo = _mgr_device_info(bridge.manager, node_id)
            dev_txt = " ".join(
                str(dinfo.get(k) or "")
                for k in ("name", "friendly_name", "model", "project_name")
            )
            if _PLUG_HINT_RE.search(f"{dev_txt} {node_id} {obj_id} {self._attr_name}"):
                self._attr_device_class = SwitchDeviceClass.OUTLET
        self._attr_assumed_state = bool(getattr(info, "assumed_state", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send_fixed("send_switch", "switch_command", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send_fixed("send_switch", "switch_command", False)
class UniHomeEspNumber(_UniHomeEspEntity, NumberEntity):
    """Bridged ESPHome number entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_native_min_value = float(getattr(info, "min_value", 0.0) or 0.0)
        max_v = getattr(info, "max_value", 100.0)
        self._attr_native_max_value = float(100.0 if max_v is None else max_v)
        step = float(getattr(info, "step", 1.0) or 1.0)
        self._attr_native_step = step if step > 0 else 1.0
        unit = str(getattr(info, "unit_of_measurement", "") or "").strip()
        self._attr_native_unit_of_measurement = unit or None
        self._attr_device_class = _coerce_enum(NumberDeviceClass, getattr(info, "device_class", None))
        raw_mode = getattr(info, "mode", 0)
        if isinstance(raw_mode, int) and not isinstance(raw_mode, bool):
            self._attr_mode = _NUMBER_MODE_INT_MAP.get(raw_mode, NumberMode.AUTO)
        else:
            self._attr_mode = _coerce_enum(NumberMode, str(getattr(raw_mode, "name", raw_mode))) or NumberMode.AUTO

    @property
    def native_value(self) -> float | None:
        val = self._valid_state()
        if val is None:
            return None
        fval = float(val)
        return None if not math.isfinite(fval) else fval

    async def async_set_native_value(self, value: float) -> None:
        await self._send_fixed("send_number", "number_command", float(value))
class UniHomeEspButton(_UniHomeEspEntity, ButtonEntity):
    """Bridged ESPHome button entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_device_class = _coerce_enum(ButtonDeviceClass, getattr(info, "device_class", None))

    @property
    def available(self) -> bool:
        return self._bridge.is_node_connected(self._node_id)

    async def async_press(self) -> None:
        await self._send_fixed("send_button", "button_command")
class UniHomeEspSelect(_UniHomeEspEntity, SelectEntity):
    """Bridged ESPHome select entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_options = [str(o) for o in (getattr(info, "options", None) or [])]

    @property
    def current_option(self) -> str | None:
        val = self._valid_state()
        return None if val is None else str(val)

    async def async_select_option(self, option: str) -> None:
        await self._send_fixed("send_select", "select_command", option)
class UniHomeEspLight(_UniHomeEspEntity, LightEntity):
    """Bridged ESPHome light entity."""

    __slots__ = ("_max_mireds", "_min_mireds", "_native_modes")

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        obj_id = str(getattr(info, "object_id", "") or "").strip()
        if self._attr_entity_category is None and _AUX_LIGHT_RE.search(f"{obj_id} {self._attr_name}"):
            self._attr_entity_category = EntityCategory.CONFIG
        raw_modes = list(getattr(info, "supported_color_modes", None) or ())
        self._native_modes: tuple[int, ...] = tuple(
            iv for m in raw_modes if (iv := _esp_int(m)) is not None and iv > 0
        )
        modes = self._map_color_modes(raw_modes)
        self._attr_supported_color_modes = modes
        effects = [str(e) for e in (getattr(info, "effects", None) or []) if str(e)]
        self._attr_effect_list = effects or None
        feat = LightEntityFeature(0)
        if effects:
            feat |= LightEntityFeature.EFFECT
        if modes != {ColorMode.ONOFF}:
            feat |= LightEntityFeature.TRANSITION
        if feat:
            self._attr_supported_features = feat
        raw_min_m = _finite_float(getattr(info, "min_mireds", None))
        raw_max_m = _finite_float(getattr(info, "max_mireds", None))
        self._min_mireds: float | None = raw_min_m if raw_min_m and raw_min_m > 0 else None
        self._max_mireds: float | None = raw_max_m if raw_max_m and raw_max_m > 0 else None
        min_k = _mireds_to_kelvin(self._max_mireds)
        max_k = _mireds_to_kelvin(self._min_mireds)
        if min_k:
            self._attr_min_color_temp_kelvin = min_k
        if max_k:
            self._attr_max_color_temp_kelvin = max_k

    @classmethod
    def _map_color_modes(cls, raw_modes: list[Any]) -> set[ColorMode]:
        out: set[ColorMode] = set()
        for m in raw_modes:
            iv = _esp_int(m)
            if iv is not None and iv > 0 and (iv & 32) and (iv & (8 | 16)):
                out.add(ColorMode.RGB)
                out.add(ColorMode.COLOR_TEMP)
                continue
            cm = cls._map_color_mode_single(m)
            if cm is not None:
                out.add(cm)
        if len(out) > 1:
            out.discard(ColorMode.ONOFF)
            out.discard(ColorMode.BRIGHTNESS)
        if not out:
            out.add(ColorMode.ONOFF)
        return out

    @staticmethod
    def _map_color_mode_single(m: Any) -> ColorMode | None:
        iv = _esp_int(m)
        val = iv if iv is not None else -1
        if val > 0:
            if val & 32:
                return ColorMode.RGB
            if val & (8 | 16):
                return ColorMode.COLOR_TEMP
            if val & 4:
                return ColorMode.WHITE
            if val & 2:
                return ColorMode.BRIGHTNESS
            if val & 1:
                return ColorMode.ONOFF
        name = str(getattr(m, "name", m) or "").upper()
        if "RGB" in name:
            return ColorMode.RGB
        if "COLOR_TEMP" in name or "COLD_WARM" in name:
            return ColorMode.COLOR_TEMP
        if name == "WHITE":
            return ColorMode.WHITE
        if "BRIGHTNESS" in name:
            return ColorMode.BRIGHTNESS
        if "ON_OFF" in name or "ONOFF" in name:
            return ColorMode.ONOFF
        return None

    def _color_temp_to_cold_warm(self, mireds: float) -> tuple[float, float]:
        lo = self._min_mireds or 153.0
        hi = self._max_mireds or 500.0
        if hi <= lo:
            return 1.0, 1.0
        clamped = min(max(mireds, lo), hi)
        ww = (clamped - lo) / (hi - lo)
        cw = 1.0 - ww
        peak = max(cw, ww) or 1.0
        return cw / peak, ww / peak

    is_on = _esp_bool_prop()

    @property
    def color_mode(self) -> ColorMode:
        st = self._raw_state()
        raw_cm = getattr(st, "color_mode", None) if st is not None else None
        if raw_cm is not None:
            cm = self._map_color_mode_single(raw_cm)
            if cm is not None and cm in self._attr_supported_color_modes:
                return cm
        return next(iter(self._attr_supported_color_modes), ColorMode.ONOFF)

    @property
    def brightness(self) -> int | None:
        if self._attr_supported_color_modes == {ColorMode.ONOFF}:
            return None
        st = self._raw_state()
        b = getattr(st, "brightness", None) if st is not None else None
        if b is None or isinstance(b, bool) or (isinstance(b, float) and not math.isfinite(b)):
            return None
        bf = float(b)
        if not math.isfinite(bf):
            return None
        return max(0, min(255, round(bf * 255.0)))

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        st = self._raw_state()
        if st is None:
            return None
        r = getattr(st, "red", None)
        g = getattr(st, "green", None)
        b = getattr(st, "blue", None)
        if r is None or g is None or b is None:
            return None
        try:
            rf, gf, bf = float(r), float(g), float(b)
        except (TypeError, ValueError, OverflowError):
            return None
        if not (math.isfinite(rf) and math.isfinite(gf) and math.isfinite(bf)):
            return None
        return (
            max(0, min(255, round(rf * 255.0))),
            max(0, min(255, round(gf * 255.0))),
            max(0, min(255, round(bf * 255.0))),
        )

    @property
    def color_temp_kelvin(self) -> int | None:
        st = self._raw_state()
        if st is None:
            return None
        k = _mireds_to_kelvin(getattr(st, "color_temperature", None))
        if k is not None:
            return k
        lo, hi = self._min_mireds, self._max_mireds
        if lo is not None and hi is not None and hi > lo:
            cw = _finite_float(getattr(st, "cold_white", None))
            ww = _finite_float(getattr(st, "warm_white", None))
            if cw is not None and ww is not None and (cw + ww) > 0:
                return _mireds_to_kelvin(lo + (ww / (cw + ww)) * (hi - lo))
        return None

    @property
    def effect(self) -> str | None:
        st = self._raw_state()
        eff = getattr(st, "effect", None) if st is not None else None
        return str(eff) if eff else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        cmd: dict[str, Any] = {"state": True}
        target_mode: int | None = None
        if ATTR_BRIGHTNESS in kwargs:
            bri_raw = float(kwargs[ATTR_BRIGHTNESS])
            if math.isfinite(bri_raw):
                cmd["brightness"] = max(0.0, min(1.0, bri_raw / 255.0))
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            rf, gf, bf = float(r) / 255.0, float(g) / 255.0, float(b) / 255.0
            cb = max(rf, gf, bf)
            denom = cb if cb > 0 else 1.0
            cmd["rgb"] = (rf / denom, gf / denom, bf / denom)
            cmd["color_brightness"] = cb
            rgb_modes = [m for m in self._native_modes if m & 32]
            if rgb_modes:
                target_mode = min(rgb_modes, key=int.bit_count)
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            mireds = _kelvin_to_mireds(kwargs[ATTR_COLOR_TEMP_KELVIN])
            if mireds is not None:
                cmd["color_temperature"] = mireds
                ct_modes = [m for m in self._native_modes if m & 8]
                cwww_modes = [m for m in self._native_modes if m & 16]
                if ct_modes:
                    target_mode = min(ct_modes, key=int.bit_count)
                elif cwww_modes:
                    target_mode = min(cwww_modes, key=int.bit_count)
                    cmd["cold_white"], cmd["warm_white"] = self._color_temp_to_cold_warm(mireds)
        if target_mode is not None:
            cmd["color_mode"] = target_mode
        if ATTR_TRANSITION in kwargs:
            tf = _finite_float(kwargs[ATTR_TRANSITION])
            if tf is not None and tf >= 0:
                cmd["transition_length"] = float(tf)
        if ATTR_EFFECT in kwargs:
            cmd["effect"] = str(kwargs[ATTR_EFFECT])
        if self._sub_dev_id:
            cmd["device_id"] = self._sub_dev_id
        await self._bridge.manager.send_light(self._node_id, self._key, **cmd)

    async def async_turn_off(self, **kwargs: Any) -> None:
        cmd: dict[str, Any] = {"state": False}
        if ATTR_TRANSITION in kwargs:
            tf = _finite_float(kwargs[ATTR_TRANSITION])
            if tf is not None and tf >= 0:
                cmd["transition_length"] = float(tf)
        if self._sub_dev_id:
            cmd["device_id"] = self._sub_dev_id
        await self._bridge.manager.send_light(self._node_id, self._key, **cmd)
class UniHomeEspClimate(_UniHomeEspEntity, ClimateEntity):
    """Bridged ESPHome climate entity (including custom external_components)."""

    __slots__ = ("_builtin_fan_modes", "_builtin_presets")

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        raw_unit = str(getattr(getattr(info, "temperature_unit", None), "name", getattr(info, "temperature_unit", "")) or "")
        unit = UnitOfTemperature.FAHRENHEIT if "FAHRENHEIT" in raw_unit.upper() or raw_unit == "1" else UnitOfTemperature.CELSIUS
        set_temperature_unit(self, ClimateEntity, unit)
        _apply_esp_temp_range(
            self,
            info,
            min_attr="visual_min_temperature",
            max_attr="visual_max_temperature",
            step_attr="visual_target_temperature_step",
            prec_attr="visual_current_temperature_step",
        )

        modes: list[HVACMode] = []
        for raw_m in getattr(info, "supported_modes", None) or ():
            hm = _CLIMATE_INT_TO_HVAC.get(_esp_int(raw_m)) or _CLIMATE_NAME_TO_HVAC.get(
                str(getattr(raw_m, "name", raw_m) or "").upper()
            )
            if hm is not None and hm not in modes:
                modes.append(hm)
        if not modes:
            modes = [HVACMode.OFF, HVACMode.HEAT]
        self._attr_hvac_modes = modes

        self._builtin_fan_modes, all_fans = _collect_esp_modes(
            info, "supported_fan_modes", "supported_custom_fan_modes", _FAN_MODE_INT_TO_STR
        )
        self._attr_fan_modes = all_fans or None

        swing_list = _map_esp_modes(getattr(info, "supported_swing_modes", None), _SWING_MODE_INT_TO_STR)
        self._attr_swing_modes = list(dict.fromkeys(s for s in swing_list if s)) or None

        self._builtin_presets, all_presets = _collect_esp_modes(
            info, "supported_presets", "supported_custom_presets", _PRESET_INT_TO_STR
        )
        self._attr_preset_modes = all_presets or None

        min_h = _finite_float(getattr(info, "visual_min_humidity", None))
        max_h = _finite_float(getattr(info, "visual_max_humidity", None))
        if min_h is not None and max_h is not None and max_h > min_h:
            self._attr_min_humidity = min_h
            self._attr_max_humidity = max_h

        flags = int(getattr(info, "feature_flags", 0) or 0)
        two_pt = bool(getattr(info, "supports_two_point_target_temperature", False) or (flags & 2))
        tgt_hum = bool(getattr(info, "supports_target_humidity", False) or (flags & 16))
        feat = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE if two_pt else ClimateEntityFeature.TARGET_TEMPERATURE
        if tgt_hum:
            feat |= ClimateEntityFeature.TARGET_HUMIDITY
        if all_fans:
            feat |= ClimateEntityFeature.FAN_MODE
        if self._attr_swing_modes:
            feat |= ClimateEntityFeature.SWING_MODE
        if all_presets:
            feat |= ClimateEntityFeature.PRESET_MODE
        if HVACMode.OFF in modes:
            feat |= ClimateEntityFeature.TURN_OFF
        if any(m != HVACMode.OFF for m in modes):
            feat |= ClimateEntityFeature.TURN_ON
        self._attr_supported_features = feat

    @property
    def hvac_mode(self) -> HVACMode | None:
        st = self._raw_state()
        if st is None or bool(getattr(st, "missing_state", False)):
            return None
        raw = getattr(st, "mode", None)
        return _CLIMATE_INT_TO_HVAC.get(_esp_int(raw)) or _CLIMATE_NAME_TO_HVAC.get(
            str(getattr(raw, "name", raw) or "").upper()
        )

    @property
    def hvac_action(self) -> Any:
        st = self._raw_state()
        if st is None or bool(getattr(st, "missing_state", False)):
            return None
        raw = getattr(st, "action", None)
        mapped = _CLIMATE_ACTION_MAP.get(_esp_int(raw)) or _CLIMATE_ACTION_MAP.get(
            str(getattr(raw, "name", raw) or "").upper()
        )
        if mapped is None:
            return None
        return _coerce_enum(HVACAction, mapped) or mapped

    native_current_temperature = _esp_float_prop("current_temperature")
    native_target_temperature = _esp_float_prop("target_temperature")
    native_target_temperature_low = _esp_float_prop("target_temperature_low")
    native_target_temperature_high = _esp_float_prop("target_temperature_high")
    current_humidity = _esp_float_prop("current_humidity")
    target_humidity = _esp_float_prop("target_humidity")

    def _mode_with_custom(self, custom_attr: str, raw_attr: str, table: Mapping[int, str]) -> str | None:
        st = self._raw_state()
        if st is None:
            return None
        custom = str(getattr(st, custom_attr, "") or "").strip()
        if custom:
            return custom
        raw = getattr(st, raw_attr, None)
        return table.get(_esp_int(raw))

    @property
    def fan_mode(self) -> str | None:
        return self._mode_with_custom("custom_fan_mode", "fan_mode", _FAN_MODE_INT_TO_STR)

    @property
    def swing_mode(self) -> str | None:
        st = self._raw_state()
        if st is None:
            return None
        raw = getattr(st, "swing_mode", None)
        return _SWING_MODE_INT_TO_STR.get(_esp_int(raw))

    @property
    def preset_mode(self) -> str | None:
        return self._mode_with_custom("custom_preset", "preset", _PRESET_INT_TO_STR)

    def _encode_hvac_mode(self, mode: HVACMode | str) -> Any:
        hm = mode if isinstance(mode, HVACMode) else _CLIMATE_NAME_TO_HVAC.get(str(mode).upper())
        if hm is None:
            hm = _coerce_enum(HVACMode, str(mode).lower())
        code = _HVAC_TO_CLIMATE_INT.get(hm, 0)
        return _esp_model_enum("ClimateMode", code)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._bridge.manager.send_climate(
            self._node_id, self._key, mode=self._encode_hvac_mode(hvac_mode), **self._dev_kw()
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        cmd: dict[str, Any] = {}
        if kwargs.get("hvac_mode") is not None:
            cmd["mode"] = self._encode_hvac_mode(kwargs["hvac_mode"])
        if ATTR_TEMPERATURE in kwargs and kwargs[ATTR_TEMPERATURE] is not None:
            cmd["target_temperature"] = float(kwargs[ATTR_TEMPERATURE])
        if kwargs.get("target_temp_low") is not None:
            cmd["target_temperature_low"] = float(kwargs["target_temp_low"])
        if kwargs.get("target_temp_high") is not None:
            cmd["target_temperature_high"] = float(kwargs["target_temp_high"])
        if cmd:
            await self._bridge.manager.send_climate(self._node_id, self._key, **cmd, **self._dev_kw())

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        low = str(fan_mode).strip().lower()
        if low in self._builtin_fan_modes and low in _FAN_MODE_STR_TO_INT:
            await self._bridge.manager.send_climate(
                self._node_id, self._key, fan_mode=_esp_model_enum("ClimateFanMode", _FAN_MODE_STR_TO_INT[low]), **self._dev_kw()
            )
        else:
            await self._bridge.manager.send_climate(self._node_id, self._key, custom_fan_mode=str(fan_mode), **self._dev_kw())

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        code = _SWING_MODE_STR_TO_INT.get(str(swing_mode).strip().lower(), 0)
        await self._bridge.manager.send_climate(
            self._node_id, self._key, swing_mode=_esp_model_enum("ClimateSwingMode", code), **self._dev_kw()
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        low = str(preset_mode).strip().lower()
        if low in self._builtin_presets and low in _PRESET_STR_TO_INT:
            await self._bridge.manager.send_climate(
                self._node_id, self._key, preset=_esp_model_enum("ClimatePreset", _PRESET_STR_TO_INT[low]), **self._dev_kw()
            )
        else:
            await self._bridge.manager.send_climate(self._node_id, self._key, custom_preset=str(preset_mode), **self._dev_kw())

    async def async_set_humidity(self, humidity: int) -> None:
        await self._bridge.manager.send_climate(self._node_id, self._key, target_humidity=float(humidity), **self._dev_kw())

    async def async_turn_on(self) -> None:
        for cand in (HVACMode.AUTO, HVACMode.HEAT_COOL, HVACMode.HEAT, HVACMode.COOL):
            if cand in self._attr_hvac_modes:
                await self.async_set_hvac_mode(cand)
                return
        non_off = [m for m in self._attr_hvac_modes if m != HVACMode.OFF]
        if non_off:
            await self.async_set_hvac_mode(non_off[0])

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)


alias_legacy_temperature_props(UniHomeEspClimate, ClimateEntity)
class UniHomeEspCover(_UniHomeEspEntity, CoverEntity):
    """Bridged ESPHome cover entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_device_class = _coerce_enum(CoverDeviceClass, getattr(info, "device_class", None))
        self._attr_assumed_state = bool(getattr(info, "assumed_state", False))
        feat = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        if getattr(info, "supports_position", False):
            feat |= CoverEntityFeature.SET_POSITION
        if getattr(info, "supports_stop", True):
            feat |= CoverEntityFeature.STOP
        if getattr(info, "supports_tilt", False):
            feat |= CoverEntityFeature.SET_TILT_POSITION
        self._attr_supported_features = feat

    current_cover_position = _esp_pct_prop("position")
    current_cover_tilt_position = _esp_pct_prop("tilt")
    is_opening = _esp_int_eq_prop(1, "current_operation")
    is_closing = _esp_int_eq_prop(2, "current_operation")

    @property
    def is_closed(self) -> bool | None:
        pos = self.current_cover_position
        return None if pos is None else pos == 0

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_cover(self._node_id, self._key, position=1.0, **self._dev_kw())

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_cover(self._node_id, self._key, position=0.0, **self._dev_kw())

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_cover(self._node_id, self._key, stop=True, **self._dev_kw())

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        pos = _finite_float(kwargs.get(ATTR_POSITION))
        if pos is not None:
            await self._bridge.manager.send_cover(
                self._node_id, self._key, position=max(0.0, min(1.0, pos / 100.0)), **self._dev_kw()
            )

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        tilt = _finite_float(kwargs.get(ATTR_TILT_POSITION))
        if tilt is not None:
            await self._bridge.manager.send_cover(
                self._node_id, self._key, tilt=max(0.0, min(1.0, tilt / 100.0)), **self._dev_kw()
            )
class UniHomeEspFan(_UniHomeEspEntity, FanEntity):
    """Bridged ESPHome fan entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        sc = int(getattr(info, "supported_speed_count", 0) or 0)
        self._attr_speed_count = max(1, sc) if sc > 0 else 100
        presets = [str(p) for p in (getattr(info, "supported_preset_modes", None) or ()) if str(p)]
        self._attr_preset_modes = presets or None
        feat = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if getattr(info, "supports_speed", False):
            feat |= FanEntityFeature.SET_SPEED
        if getattr(info, "supports_oscillation", False):
            feat |= FanEntityFeature.OSCILLATE
        if getattr(info, "supports_direction", False):
            feat |= FanEntityFeature.DIRECTION
        if presets:
            feat |= FanEntityFeature.PRESET_MODE
        self._attr_supported_features = feat

    is_on = _esp_bool_prop()
    oscillating = _esp_bool_prop("oscillating")

    @property
    def percentage(self) -> int | None:
        st = self._raw_state()
        if st is None:
            return None
        if not bool(getattr(st, "state", False)):
            return 0
        lvl = _esp_int(getattr(st, "speed_level", None))
        if lvl is None:
            return None
        return max(0, min(100, round(lvl * 100.0 / float(self._attr_speed_count))))

    @property
    def current_direction(self) -> str | None:
        st = self._raw_state()
        if st is None:
            return None
        d = _esp_int(getattr(st, "direction", None))
        return "reverse" if d == 1 else ("forward" if d == 0 else None)

    @property
    def preset_mode(self) -> str | None:
        st = self._raw_state()
        p = str(getattr(st, "preset_mode", "") or "").strip() if st is not None else ""
        return p or None

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        cmd: dict[str, Any] = {"state": True}
        if percentage is not None:
            if percentage <= 0:
                await self.async_turn_off()
                return
            cmd["speed_level"] = max(1, min(self._attr_speed_count, round(percentage * self._attr_speed_count / 100.0)))
        if preset_mode is not None:
            cmd["preset_mode"] = str(preset_mode)
        await self._bridge.manager.send_fan(self._node_id, self._key, **cmd, **self._dev_kw())

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_fan(self._node_id, self._key, state=False, **self._dev_kw())

    async def async_set_percentage(self, percentage: int) -> None:
        await self.async_turn_on(percentage=percentage)

    async def async_oscillate(self, oscillating: bool) -> None:
        await self._bridge.manager.send_fan(self._node_id, self._key, oscillating=bool(oscillating), **self._dev_kw())

    async def async_set_direction(self, direction: str) -> None:
        code = 1 if str(direction).lower() == "reverse" else 0
        await self._bridge.manager.send_fan(
            self._node_id, self._key, direction=_esp_model_enum("FanDirection", code), **self._dev_kw()
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._bridge.manager.send_fan(self._node_id, self._key, preset_mode=str(preset_mode), **self._dev_kw())
class UniHomeEspLock(_UniHomeEspEntity, LockEntity):
    """Bridged ESPHome lock entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_assumed_state = bool(getattr(info, "assumed_state", False))
        cf = str(getattr(info, "code_format", "") or "").strip()
        if cf:
            self._attr_code_format = cf
        if getattr(info, "supports_open", False):
            self._attr_supported_features = LockEntityFeature.OPEN

    is_jammed = _esp_int_eq_prop(3)
    is_locking = _esp_int_eq_prop(4)
    is_unlocking = _esp_int_eq_prop(5)

    @property
    def is_locked(self) -> bool | None:
        st = self._raw_state()
        code = _esp_int(getattr(st, "state", None)) if st is not None else None
        return True if code == 1 else (False if code == 2 else None)

    async def async_lock(self, **kwargs: Any) -> None:
        await self._send_fixed(
            "send_lock", "lock_command", _esp_model_enum("LockCommand", 1), code=kwargs.get("code")
        )

    async def async_unlock(self, **kwargs: Any) -> None:
        await self._send_fixed(
            "send_lock", "lock_command", _esp_model_enum("LockCommand", 0), code=kwargs.get("code")
        )

    async def async_open(self, **kwargs: Any) -> None:
        await self._send_fixed(
            "send_lock", "lock_command", _esp_model_enum("LockCommand", 2), code=kwargs.get("code")
        )
class UniHomeEspText(_UniHomeEspEntity, TextEntity):
    """Bridged ESPHome text entity."""

    __slots__ = ()

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_native_min = max(0, int(getattr(info, "min_length", 0) or 0))
        max_len = int(getattr(info, "max_length", 255) or 255)
        self._attr_native_max = max(max(1, self._attr_native_min), min(255, max_len))
        pat = str(getattr(info, "pattern", "") or "").strip()
        if pat:
            self._attr_pattern = pat
        raw_mode = getattr(info, "mode", 0)
        self._attr_mode = TextMode.PASSWORD if _esp_int(raw_mode) == 1 else TextMode.TEXT

    @property
    def native_value(self) -> str | None:
        val = self._valid_state()
        return None if val is None else str(val)

    async def async_set_value(self, value: str) -> None:
        await self._send_fixed("send_text", "text_command", str(value)[: self._attr_native_max])
class UniHomeEspWaterHeater(_UniHomeEspEntity, WaterHeaterEntity):
    """Bridged ESPHome water_heater entity."""

    __slots__ = ()
    native_current_temperature = _esp_float_prop("current_temperature")
    native_target_temperature = _esp_float_prop("target_temperature")

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        set_temperature_unit(self, WaterHeaterEntity, UnitOfTemperature.CELSIUS)
        _apply_esp_temp_range(
            self,
            info,
            min_attr="min_temperature",
            max_attr="max_temperature",
            step_attr="target_temperature_step",
        )
        modes = _map_esp_modes(getattr(info, "supported_modes", None), _WH_MODE_INT_TO_STR)
        self._attr_operation_list = list(dict.fromkeys(m for m in modes if m)) or [STATE_OFF, "eco"]
        self._attr_supported_features = (
            WaterHeaterEntityFeature.TARGET_TEMPERATURE
            | WaterHeaterEntityFeature.OPERATION_MODE
            | WaterHeaterEntityFeature.ON_OFF
        )

    @property
    def current_operation(self) -> str | None:
        st = self._raw_state()
        if st is None:
            return None
        code = _esp_int(getattr(st, "mode", None))
        return _WH_MODE_INT_TO_STR.get(code) if code is not None else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        cmd: dict[str, Any] = {}
        if ATTR_TEMPERATURE in kwargs and kwargs[ATTR_TEMPERATURE] is not None:
            cmd["target_temperature"] = float(kwargs[ATTR_TEMPERATURE])
        if kwargs.get("operation_mode") is not None:
            cmd["mode"] = _WH_MODE_STR_TO_INT.get(str(kwargs["operation_mode"]).lower(), 0)
        if cmd:
            await self._bridge.manager.send_water_heater(self._node_id, self._key, **cmd, **self._dev_kw())

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        code = _WH_MODE_STR_TO_INT.get(str(operation_mode).lower(), 0)
        await self._bridge.manager.send_water_heater(self._node_id, self._key, mode=code, **self._dev_kw())

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_water_heater(self._node_id, self._key, on=True, **self._dev_kw())

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_water_heater(self._node_id, self._key, on=False, **self._dev_kw())


alias_legacy_temperature_props(UniHomeEspWaterHeater, WaterHeaterEntity)
class UniHomeEspUpdate(_EspBaseEntity, UpdateEntity):
    """Firmware OTA update entity for an ESPHome node."""

    __slots__ = ()
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_name = "Firmware"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str) -> None:
        super().__init__(bridge, node_id, mac)
        self._attr_unique_id = esphome_unique_id(self._mac, "update", _UPDATE_UNIQUE_ID_KEY)
        self._attr_in_progress = False

    @property
    def supported_features(self) -> UpdateEntityFeature:
        spec = self._bridge.manager.get_spec(self._node_id)
        if spec is not None and spec.yaml_path and spec.yaml_path.lower().endswith((".yaml", ".yml")):
            return UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
        return UpdateEntityFeature(0)

    @property
    def available(self) -> bool:
        return self._bridge.is_node_connected(self._node_id)

    @property
    def installed_version(self) -> str | None:
        dinfo = _mgr_device_info(self._bridge.manager, self._node_id)
        ver = str(dinfo.get("esphome_version") or "").strip()
        return ver or None

    @property
    def latest_version(self) -> str | None:
        cli_ver = str(self._bridge.latest_cli_version or "").strip()
        return cli_ver or self.installed_version

    def notify_state(self) -> None:
        if not self._can_write_state():
            return
        snap = (
            self.available,
            self.installed_version,
            self.latest_version,
            getattr(self, "_attr_in_progress", False),
        )
        if snap == getattr(self, "_last_snap", None):
            return
        self._last_snap = snap
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._reclaim_on_suffix(domain="update")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        spec = self._bridge.manager.get_spec(self._node_id)
        if spec is None or not spec.yaml_path:
            raise HomeAssistantError(f"Missing YAML config for ESPHome node {self._node_id}")
        self._attr_in_progress = True
        self.notify_state()
        try:
            res = await ota_update_node(spec.yaml_path, host=spec.host)
            if not res.get("ok"):
                raise HomeAssistantError(str(res.get("error") or "ESPHome OTA failed"))
            await self._bridge.async_refresh_versions(force=True)
        finally:
            self._attr_in_progress = False
            self.notify_state()
_ENTITY_CLASS_MAP: dict[str, type[_UniHomeEspEntity]] = {
    "sensor": UniHomeEspSensor,
    "binary_sensor": UniHomeEspBinarySensor,
    "switch": UniHomeEspSwitch,
    "number": UniHomeEspNumber,
    "button": UniHomeEspButton,
    "light": UniHomeEspLight,
    "select": UniHomeEspSelect,
    "climate": UniHomeEspClimate,
    "cover": UniHomeEspCover,
    "fan": UniHomeEspFan,
    "lock": UniHomeEspLock,
    "text": UniHomeEspText,
    "water_heater": UniHomeEspWaterHeater,
}
def _norm_esp_token(raw: str) -> str:
    return _NON_ALNUM_RE.sub("_", str(raw or "").strip().lower()).strip("_")
_clean_hex_mac = _util.norm_mac_hex
_entry_name_variants = partial(_util.name_variants, sep="_", include_compact=True)
def _entry_state_str(entry: Any) -> str:
    raw = getattr(entry, "state", None)
    val = getattr(raw, "value", raw)
    return str(val or "").strip().lower()
_has_running_loop = _util.has_running_loop
def _schedule_hass_task(hass: Any, coro_factory: Callable[[], Any]) -> Any:
    create_task = getattr(hass, "async_create_task", None)
    if not callable(create_task) or not _has_running_loop():
        return None
    coro = coro_factory()
    try:
        return create_task(coro)
    except Exception:
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        return None
def _get_config_entry(hass: Any, entry_id: Any) -> Any:
    if not entry_id or hass is None:
        return None
    ce = getattr(hass, "config_entries", None)
    if ce is None:
        return None
    get_fn = getattr(ce, "async_get_entry", None)
    if callable(get_fn):
        entry = get_fn(entry_id)
        if entry is not None:
            return entry
    entries_fn = getattr(ce, "async_entries", None)
    if callable(entries_fn):
        try:
            for cand in entries_fn("esphome") or ():
                if getattr(cand, "entry_id", None) == entry_id:
                    return cand
        except Exception:
            pass
    return None
def _is_official_entry_unloading(hass: Any, entry_id: Any) -> bool:
    entry = _get_config_entry(hass, entry_id)
    if entry is None:
        return False
    return _entry_state_str(entry) in _UNLOADING_ENTRY_STATES
def _is_inactive_official_esphome_entity(ent: Any, active_official_cids: set[Any]) -> bool:
    if getattr(ent, "platform", None) != "esphome":
        return False
    if getattr(ent, "disabled_by", None) is not None:
        return True
    return getattr(ent, "config_entry_id", None) not in active_official_cids
def _can_park_official_esphome_entity(hass: Any, ent: Any, active_official_cids: set[Any]) -> bool:
    if not _is_inactive_official_esphome_entity(ent, active_official_cids):
        return False
    if getattr(ent, "disabled_by", None) is None:
        if _is_official_entry_unloading(hass, getattr(ent, "config_entry_id", None)):
            return False
        eid = str(getattr(ent, "entity_id", "") or "")
        if eid and not _is_eid_available(hass, eid):
            return False
    return True
def _active_official_esphome_cids(hass: Any) -> set[Any]:
    ce = getattr(hass, "config_entries", None)
    entries_fn = getattr(ce, "async_entries", None) if ce is not None else None
    if not callable(entries_fn):
        return set()
    try:
        entries = entries_fn("esphome") or ()
    except Exception:
        return set()
    return {
        getattr(e, "entry_id", None)
        for e in entries
        if getattr(e, "entry_id", None) is not None
        and getattr(e, "disabled_by", None) is None
        and getattr(e, "source", None) != "ignore"
    }
def _is_eid_available(hass: Any, entity_id: str) -> bool:
    states = getattr(hass, "states", None)
    avail_fn = getattr(states, "async_available", None) if states is not None else None
    if callable(avail_fn):
        try:
            return bool(avail_fn(entity_id))
        except Exception:
            return True
    return True
def _looks_like_collision_suffix(eid: str, base_eid: str, suffix: str, *names: Any) -> bool:
    try:
        if int(suffix) < 2:
            return False
    except ValueError:
        return False
    base_tail = base_eid.rsplit(".", 1)[-1]
    for raw in names:
        text = str(raw or "").strip()
        if not text:
            continue
        m_tail = _TAIL_DIGITS_RE.search(text)
        if m_tail and m_tail.group(1) == suffix and not base_tail.endswith(suffix):
            return False
    return True
def _str_aliases(entry: Any) -> list[str]:
    raw = getattr(entry, "aliases", None) if entry is not None else None
    if not raw:
        return []
    items = (
        sorted(a for a in raw if isinstance(a, str))
        if isinstance(raw, (set, frozenset))
        else [a for a in raw if isinstance(a, str)]
    )
    return list(dict.fromkeys(items))
def _copy_missing_metadata(
    upd_fn: Callable[..., Any],
    target_eid: str,
    source_entry: Any,
    target_entry: Any,
    *,
    include_sets: bool = True,
) -> None:
    if source_entry is None or not target_eid:
        return
    kw: dict[str, Any] = {}
    for fld in ("name", "icon", "area_id"):
        val = getattr(source_entry, fld, None)
        cur_val = getattr(target_entry, fld, None) if target_entry is not None else None
        if val and not cur_val:
            kw[fld] = val
    if include_sets:
        src_aliases = _str_aliases(source_entry)
        if src_aliases and not _str_aliases(target_entry):
            kw["aliases"] = src_aliases
        val = getattr(source_entry, "labels", None)
        cur_val = getattr(target_entry, "labels", None) if target_entry is not None else None
        if val and not cur_val:
            kw["labels"] = set(val)
    if kw:
        try:
            upd_fn(target_eid, **kw)
        except Exception as err:
            _LOG.debug("Failed to copy metadata onto %s: %s", target_eid, err)
def _norm_esp_name(raw: str) -> str:
    return _SPACE_SEP_RE.sub("_", str(raw or "").strip().lower()).strip("_")
def _official_esphome_tail_variants(unique_id: str, esp_kind: str) -> set[str]:
    uid = str(unique_id or "").strip()
    if not uid:
        return set()
    kind_low = str(esp_kind or "").strip().lower()
    tails: list[str] = []
    parts = uid.split("/")
    if len(parts) >= 4 and parts[2].strip().lower() == kind_low:
        tails.append("/".join(parts[3:]))
    marker = f"-{kind_low}-"
    low = uid.lower()
    idx = low.find(marker)
    if idx >= 0:
        tails.append(_LEGACY_SUBDEV_TAIL_RE.sub("", uid[idx + len(marker) :]))
    else:
        idx2 = low.find(kind_low)
        if idx2 > 0:
            tails.append(_LEGACY_SUBDEV_TAIL_RE.sub("", uid[idx2 + len(kind_low) :]))
    if not tails:
        return set()
    out: set[str] = set()
    for raw_tail in tails:
        for fn in (_norm_esp_name, _norm_esp_token):
            if tok := fn(raw_tail):
                out.add(tok)
    return out
def _official_entry_matches(
    entry: Any,
    spec_host: str,
    hex_mac: str,
    spec_names: set[str],
) -> bool:
    """Return True when an official HA ``esphome`` entry matches by host, MAC, or name variants."""
    edata = getattr(entry, "data", None) or {}
    ehost = _util.norm_host(edata.get("host") if isinstance(edata, Mapping) else "")
    euid_hex = _clean_hex_mac(str(getattr(entry, "unique_id", "") or ""))
    ename_variants = _entry_name_variants(
        edata.get("device_name") if isinstance(edata, Mapping) else "",
        getattr(entry, "title", ""),
    )
    return (
        bool(spec_host and ehost and ehost == spec_host)
        or bool(hex_mac and euid_hex and euid_hex == hex_mac)
        or bool(spec_names and ename_variants and (spec_names & ename_variants))
    )
def _next_esphome_backup_id(ent_reg: Any, eid: str) -> str:
    domain, _, obj = eid.partition(".")
    base = f"{domain}.{obj}_esphome_backup"
    if _util.get_entity_entry(ent_reg, base) is None:
        return base
    for n in range(2, 1000):
        cand = f"{base}_{n}"
        if _util.get_entity_entry(ent_reg, cand) is None:
            return cand
    return f"{base}_{id(eid)}"
def _remove_hass_state(hass: Any, entity_id: str) -> None:
    if not entity_id or hass is None:
        return
    states = getattr(hass, "states", None)
    rm_fn = getattr(states, "async_remove", None) if states is not None else None
    if callable(rm_fn):
        with contextlib.suppress(Exception):
            rm_fn(entity_id)
def _release_official_esphome_entity(ent_reg: Any, old_eid: str, *, log_ctx: str = "") -> bool:
    """Release an inactive official ESPHome entity ID via ``async_remove`` tombstone.

    Removing the disabled registry entry preserves its ``entity_id``, metadata, and
    disabler in HA Core's ``deleted_entities`` so re-enabling the official entry restores
    the exact ID with zero Recorder history migration conflicts.
    """
    rm_fn = getattr(ent_reg, "async_remove", None)
    if callable(rm_fn):
        try:
            rm_fn(old_eid)
            return True
        except Exception as err:
            _LOG.warning("Failed to release official ESPHome entity %s%s: %s", old_eid, log_ctx, err)
            return False
    upd_fn = getattr(ent_reg, "async_update_entity", None)
    if not callable(upd_fn):
        return False
    parked_id = _next_esphome_backup_id(ent_reg, old_eid)
    try:
        upd_fn(old_eid, new_entity_id=parked_id)
        return True
    except Exception as err:
        _LOG.warning("Failed to park official ESPHome entity %s -> %s: %s", old_eid, parked_id, err)
        return False
def _purge_stale_tombstone(ent_reg: Any, domain: str, uid: str, *, keep_eid: str = "") -> Any:
    """Drop a stale ``deleted_entities`` tombstone for ``(domain, DOMAIN, uid)``."""
    deleted = getattr(ent_reg, "deleted_entities", None)
    key = (domain, DOMAIN, uid)
    if not isinstance(deleted, dict) or key not in deleted:
        return None
    del_eid = str(getattr(deleted[key], "entity_id", "") or "")
    if (keep_eid and del_eid != keep_eid) or (not keep_eid and _ESP_SUFFIX_RE.match(del_eid)):
        return deleted.pop(key, None)
    return None
def _get_or_create_kwargs(
    get_or_create: Callable[..., Any],
    target_eid: str,
    *,
    entry: Any = None,
    original_name: Any = None,
    snapshot: Any = None,
) -> dict[str, Any]:
    """Build compatible keyword arguments for ``EntityRegistry.async_get_or_create``."""
    reg_kw: dict[str, Any] = {}
    if _util.accepts_kw(get_or_create, "suggested_object_id"):
        reg_kw["suggested_object_id"] = target_eid.split(".", 1)[1]
    if original_name is not None and _util.accepts_kw(get_or_create, "original_name"):
        reg_kw["original_name"] = original_name
    if entry is not None and _util.accepts_kw(get_or_create, "config_entry"):
        reg_kw["config_entry"] = entry
    if snapshot is not None:
        for attr_name in (
            "device_id",
            "original_icon",
            "original_device_class",
            "entity_category",
            "disabled_by",
            "hidden_by",
            "supported_features",
            "capabilities",
        ):
            val = getattr(snapshot, attr_name, None)
            if val is not None and _util.accepts_kw(get_or_create, attr_name):
                reg_kw[attr_name] = dict(val) if attr_name == "capabilities" and isinstance(val, Mapping) else val
    return reg_kw
def _snapshot_entry_metadata(entry_obj: Any) -> Any:
    """Capture user-editable metadata fields from a registry entry before removal."""
    if entry_obj is None:
        return None
    raw_opts = getattr(entry_obj, "options", None) or {}
    raw_cats = getattr(entry_obj, "categories", None) or {}
    raw_caps = getattr(entry_obj, "capabilities", None) or {}
    return SimpleNamespace(
        name=getattr(entry_obj, "name", None),
        icon=getattr(entry_obj, "icon", None),
        area_id=getattr(entry_obj, "area_id", None),
        aliases=_str_aliases(entry_obj),
        labels=set(getattr(entry_obj, "labels", None) or ()),
        original_name=getattr(entry_obj, "original_name", None),
        config_entry_id=getattr(entry_obj, "config_entry_id", None),
        device_id=getattr(entry_obj, "device_id", None),
        original_icon=getattr(entry_obj, "original_icon", None),
        original_device_class=getattr(entry_obj, "original_device_class", None),
        entity_category=getattr(entry_obj, "entity_category", None),
        hidden_by=getattr(entry_obj, "hidden_by", None),
        disabled_by=getattr(entry_obj, "disabled_by", None),
        supported_features=getattr(entry_obj, "supported_features", None),
        capabilities=dict(raw_caps) if isinstance(raw_caps, Mapping) else {},
        options={str(k): dict(v) for k, v in raw_opts.items() if isinstance(v, Mapping)},
        categories=dict(raw_cats) if isinstance(raw_cats, Mapping) else {},
    )
def _restore_rebound_entry_state(
    ent_reg: Any,
    upd_fn: Callable[..., Any] | None,
    target_eid: str,
    old_snap: Any,
    cur_entry: Any,
) -> Any:
    """Restore ``hidden_by``, ``disabled_by``, ``categories``, and ``options`` lost on recreate."""
    if old_snap is None or not target_eid:
        return cur_entry
    if callable(upd_fn):
        kw: dict[str, Any] = {}
        for fld in ("hidden_by", "disabled_by"):
            val = getattr(old_snap, fld, None)
            if val is not None and getattr(cur_entry, fld, None) is None:
                kw[fld] = val
        cats = getattr(old_snap, "categories", None) or {}
        if cats and not getattr(cur_entry, "categories", None):
            kw["categories"] = dict(cats)
        if kw:
            try:
                upd_fn(target_eid, **kw)
            except Exception as err:
                _LOG.debug("Failed to restore registry state onto %s: %s", target_eid, err)
                for single_k, single_v in kw.items():
                    with contextlib.suppress(Exception):
                        upd_fn(target_eid, **{single_k: single_v})
            cur_entry = _util.get_entity_entry(ent_reg, target_eid) or cur_entry
    upd_opts = getattr(ent_reg, "async_update_entity_options", None)
    if callable(upd_opts):
        cur_opts = getattr(cur_entry, "options", None) or {}
        for opt_dom, opt_val in (getattr(old_snap, "options", None) or {}).items():
            if isinstance(opt_val, Mapping) and opt_dom not in cur_opts:
                with contextlib.suppress(Exception):
                    upd_opts(target_eid, opt_dom, dict(opt_val))
        cur_entry = _util.get_entity_entry(ent_reg, target_eid) or cur_entry
    return cur_entry
def _rebind_entity_id_clean(
    hass: Any,
    ent_reg: Any,
    upd_fn: Callable[..., Any] | None,
    domain: str,
    uid: str,
    cur_eid: str,
    target_eid: str,
    *,
    entry: Any = None,
    original_name: Any = None,
    is_live: bool = False,
    meta_sources: tuple[Any, ...] = (),
) -> tuple[bool, Any]:
    """Bind ``cur_eid`` to ``target_eid`` without Recorder rename errors when not live."""
    if not cur_eid or not target_eid:
        return False, None
    if cur_eid == target_eid:
        cur_entry = _util.get_entity_entry(ent_reg, cur_eid)
        if callable(upd_fn):
            for src in meta_sources:
                _copy_missing_metadata(upd_fn, cur_eid, src, cur_entry, include_sets=True)
                cur_entry = _util.get_entity_entry(ent_reg, cur_eid) or cur_entry
        return True, cur_entry

    rm_fn = getattr(ent_reg, "async_remove", None)
    get_or_create = getattr(ent_reg, "async_get_or_create", None)
    old_snap: Any = None
    if not is_live and uid and callable(rm_fn) and callable(get_or_create):
        old_snap = _snapshot_entry_metadata(_util.get_entity_entry(ent_reg, cur_eid))
        eff_orig_name = (
            original_name
            if original_name is not None
            else (getattr(old_snap, "original_name", None) if old_snap is not None else None)
        )
        eff_entry = entry
        if eff_entry is None and old_snap is not None and getattr(old_snap, "config_entry_id", None):
            eff_entry = _get_config_entry(hass, old_snap.config_entry_id)
        try:
            rm_fn(cur_eid)
            _remove_hass_state(hass, cur_eid)
            _purge_stale_tombstone(ent_reg, domain, uid, keep_eid=target_eid)
            reg_kw = _get_or_create_kwargs(
                get_or_create, target_eid, entry=eff_entry, original_name=eff_orig_name, snapshot=old_snap
            )
            created = get_or_create(domain, DOMAIN, uid, **reg_kw)
            created_eid = str(getattr(created, "entity_id", "") or "")
            if created_eid == target_eid:
                if callable(upd_fn):
                    all_sources = (*meta_sources, old_snap) if old_snap is not None else meta_sources
                    for src in all_sources:
                        _copy_missing_metadata(upd_fn, target_eid, src, created, include_sets=True)
                        created = _util.get_entity_entry(ent_reg, target_eid) or created
                created = _restore_rebound_entry_state(ent_reg, upd_fn, target_eid, old_snap, created)
                return True, created
            if created_eid:
                cur_eid = created_eid
        except Exception as err:
            _LOG.debug("Clean rebind %s -> %s fell back to update: %s", cur_eid, target_eid, err)

    if not callable(upd_fn):
        return False, None
    try:
        upd_fn(cur_eid, new_entity_id=target_eid)
    except Exception as err:
        _LOG.warning("Failed to rebind UniHome entity %s -> %s: %s", cur_eid, target_eid, err)
        return False, None
    cur_entry = _util.get_entity_entry(ent_reg, target_eid)
    all_sources = (*meta_sources, old_snap) if old_snap is not None else meta_sources
    for src in all_sources:
        _copy_missing_metadata(upd_fn, target_eid, src, cur_entry, include_sets=True)
        cur_entry = _util.get_entity_entry(ent_reg, target_eid) or cur_entry
    cur_entry = _restore_rebound_entry_state(ent_reg, upd_fn, target_eid, old_snap, cur_entry)
    return True, cur_entry
def _collect_official_esphome_entries(
    hass: Any,
    ent_reg: Any,
    mac: str,
    spec: Any,
    *,
    disabled_only: bool,
    extra_names: tuple[Any, ...] = (),
) -> list[Any]:
    ha_entry_id = str(getattr(spec, "ha_entry_id", "") or "").strip() if spec is not None else ""
    spec_host = _util.norm_host(getattr(spec, "host", "")) if spec is not None else ""
    spec_names = _entry_name_variants(
        getattr(spec, "node_id", "") if spec is not None else "",
        getattr(spec, "name", "") if spec is not None else "",
        getattr(spec, "friendly_name", "") if spec is not None else "",
        *extra_names,
    )
    hex_mac = _clean_hex_mac(mac)
    active_official_cids = _active_official_esphome_cids(hass) if disabled_only else set()
    matched_entry_ids: set[str] = {ha_entry_id} if ha_entry_id else set()
    ce = getattr(hass, "config_entries", None)
    entries_fn = getattr(ce, "async_entries", None)
    if callable(entries_fn):
        try:
            esp_entries = entries_fn("esphome") or ()
        except Exception:
            esp_entries = ()
        for entry in esp_entries:
            eid = str(getattr(entry, "entry_id", "") or "").strip()
            if eid and _official_entry_matches(entry, spec_host, hex_mac, spec_names):
                matched_entry_ids.add(eid)
    dev_ids: set[str] = set()
    if hex_mac or matched_entry_ids:
        try:
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(hass)
            entries_for_ce = getattr(dr, "async_entries_for_config_entry", None)
            has_lookup = callable(getattr(dev_reg, "async_get_devices", None)) or callable(
                getattr(dev_reg, "async_get_device", None)
            )
            if callable(entries_for_ce) and (not hex_mac or has_lookup):
                for cid in matched_entry_ids:
                    for dev in entries_for_ce(dev_reg, cid):
                        if did := getattr(dev, "id", None):
                            dev_ids.add(did)
                if hex_mac and has_lookup:
                    colon_mac = ":".join(hex_mac[i : i + 2] for i in range(0, 12, 2))
                    for conns in ({("mac", colon_mac)}, {("bluetooth", colon_mac)}):
                        if (dev := _util.get_device(dev_reg, connections=conns)) is not None and (
                            did := getattr(dev, "id", None)
                        ):
                            dev_ids.add(did)
                    for ident in (
                        ("esphome", hex_mac),
                        ("esphome", colon_mac),
                        ("esphome", colon_mac.upper()),
                    ):
                        if (dev := _util.get_device(dev_reg, identifiers={ident})) is not None and (
                            did := getattr(dev, "id", None)
                        ):
                            dev_ids.add(did)
            else:
                for dev in _util.iter_device_entries(dev_reg):
                    conns = getattr(dev, "connections", None) or ()
                    idents = getattr(dev, "identifiers", None) or ()
                    mac_hit = bool(hex_mac) and any(
                        isinstance(c, (tuple, list))
                        and len(c) >= 2
                        and c[0] == "mac"
                        and _util.norm_mac_hex(str(c[1])) == hex_mac
                        for c in conns
                    )
                    ident_hit = bool(hex_mac) and any(
                        isinstance(i, (tuple, list))
                        and len(i) >= 2
                        and i[0] == "esphome"
                        and _util.norm_mac_hex(str(i[1])) == hex_mac
                        for i in idents
                    )
                    entry_hit = bool(
                        matched_entry_ids
                        and any(cid in matched_entry_ids for cid in _util.device_config_entry_ids(dev))
                    )
                    if mac_hit or ident_hit or entry_hit:
                        did = getattr(dev, "id", None)
                        if did:
                            dev_ids.add(did)
        except Exception:
            pass
    if not matched_entry_ids and not dev_ids:
        return []
    ent_items = getattr(ent_reg, "entities", None)
    if (
        ent_items is not None
        and hasattr(ent_items, "get_entries_for_config_entry_id")
        and hasattr(ent_items, "get_entries_for_device_id")
    ):
        from homeassistant.helpers import entity_registry as er

        seen_eids: set[str] = set()
        candidates: list[Any] = []
        for cid in matched_entry_ids:
            for ent in er.async_entries_for_config_entry(ent_reg, cid):
                eid = str(getattr(ent, "entity_id", "") or "")
                if eid and eid not in seen_eids:
                    seen_eids.add(eid)
                    candidates.append(ent)
        for did in dev_ids:
            for ent in er.async_entries_for_device(ent_reg, did, include_disabled_entities=True):
                eid = str(getattr(ent, "entity_id", "") or "")
                if eid and eid not in seen_eids:
                    seen_eids.add(eid)
                    candidates.append(ent)
    else:
        candidates = list(_util.iter_entity_entries(ent_reg))

    out: list[Any] = []
    for ent in candidates:
        if getattr(ent, "platform", None) != "esphome":
            continue
        if disabled_only and not _is_inactive_official_esphome_entity(ent, active_official_cids):
            continue
        match_entry = bool(matched_entry_ids and getattr(ent, "config_entry_id", None) in matched_entry_ids)
        match_dev = bool(dev_ids and getattr(ent, "device_id", None) in dev_ids)
        if match_entry or match_dev:
            out.append(ent)
    return out




class EspHomeHaBridge(ManagedBridge):
    """Connect `EspHomeManager` state streams to dynamic Home Assistant entities."""
    __slots__ = (
        "_rt",
        "_manager",
        "_adders",
        "_added_uids",
        "_entities_by_key",
        "_entities_by_node",
        "_update_entities",
        "_cleaned_dup_nodes",
        "_latest_cli_version",
        "_reclaim_task",
        "_reclaim_dirty",
        "_handover_tasks",
        "_bg_tasks",
        "_device_info_cache",
        "_unsub_state",
        "_unsub_node",
        "_unsub_entry_changed",
        "__dict__",
        "_startup_reclaimed",
    )
    def __init__(self, runtime: Any) -> None:
        self._rt = runtime
        self._manager: EspHomeManager = runtime.esphome
        self._adders: dict[str, Callable[[list[Entity]], None]] = {}
        self._added_uids: set[str] = set()
        self._entities_by_key: dict[tuple[str, int], _UniHomeEspEntity] = {}
        self._entities_by_node: dict[str, list[Entity]] = {}
        self._update_entities: dict[str, UniHomeEspUpdate] = {}
        self._cleaned_dup_nodes: set[str] = set()
        self._latest_cli_version: str = ""
        self._reclaim_task: Any = None
        self._reclaim_dirty: bool = False
        self._startup_reclaimed: bool = False
        self._handover_tasks: dict[str, Any] = {}
        self._bg_tasks: set[Any] = set()
        self._device_info_cache: dict[tuple[str, str], DeviceInfo] = {}
        self._unsub_state = self._manager.add_state_listener(self._on_state_frame)
        self._unsub_node = self._manager.add_node_listener(self._on_node_state)
        self._unsub_entry_changed = self._subscribe_entry_changed()

    @property
    def bridge_id(self) -> str:
        return "esphome"
    @property
    def is_bridge_running(self) -> bool:
        return self._unsub_state is not None
    def _subscribe_entry_changed(self) -> Callable[[], None] | None:
        hass = getattr(self._rt, "hass", None)
        if hass is None:
            return None
        try:
            from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED
            from homeassistant.helpers.dispatcher import async_dispatcher_connect
        except ImportError:
            return None
        try:
            return async_dispatcher_connect(
                hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._on_config_entry_changed
            )
        except Exception:
            return None
    @callback
    def _on_config_entry_changed(self, _change: Any, entry: Any) -> None:
        if getattr(entry, "domain", None) != "esphome":
            return
        eid = str(getattr(entry, "entry_id", "") or "").strip()
        if not eid:
            return
        is_disabled_or_removed = (
            getattr(entry, "disabled_by", None) is not None
            or getattr(entry, "source", None) == "ignore"
            or str(getattr(_change, "value", _change) or "").lower() in ("remove", "removed")
        )
        any_matched = False
        for node_id in self._manager.node_ids():
            spec = self._manager.get_spec(node_id)
            if spec is None:
                continue
            dinfo = _mgr_device_info(self._manager, node_id)
            spec_hex = _clean_hex_mac(spec.mac or str(dinfo.get("mac_address") or ""))
            spec_host = _util.norm_host(getattr(spec, "host", ""))
            spec_names = _entry_name_variants(
                node_id,
                getattr(spec, "name", ""),
                getattr(spec, "friendly_name", ""),
            )
            matched = (
                str(getattr(spec, "ha_entry_id", "") or "").strip() == eid
                or _official_entry_matches(entry, spec_host, spec_hex, spec_names)
            )
            if matched:
                any_matched = True
                if not getattr(spec, "ha_entry_id", ""):
                    spec.ha_entry_id = eid
                self._cleaned_dup_nodes.discard(node_id)
                if not self._owned_by_active_official_esphome(spec):
                    if hasattr(spec, "official_active"):
                        spec.official_active = False
                    if _entry_state_str(entry) in _UNLOADING_ENTRY_STATES and self._schedule_disable_handover(
                        entry, node_id
                    ):
                        continue
                    self.sync_node_entities(node_id)
                    self._maybe_start_persistent(node_id)
                else:
                    if hasattr(spec, "official_active"):
                        spec.official_active = True
                    self._cancel_disable_handover(node_id)
                    self._cleanup_stale_duplicate_entities(node_id, spec)
                    if self._manager is not None and hasattr(self._manager, "disconnect"):
                        if self.is_node_connected(node_id) or getattr(self._manager, "persistent", False):
                            self._track_bg_task(
                                _schedule_hass_task(
                                    getattr(self._rt, "hass", None),
                                    lambda nid=node_id: self._manager.disconnect(nid),
                                )
                            )
        if is_disabled_or_removed and not any_matched:
            self.reclaim_suffixed_entities()
            if _entry_state_str(entry) in _UNLOADING_ENTRY_STATES:
                self.schedule_reclaim_suffixed()
    def _cancel_disable_handover(self, node_id: str) -> None:
        task = self._handover_tasks.pop(node_id, None)
        if task is not None and not task.done():
            task.cancel()
    def _schedule_disable_handover(self, entry: Any, node_id: str) -> bool:
        hass = getattr(self._rt, "hass", None)
        existing = self._handover_tasks.get(node_id)
        if existing is not None and not existing.done():
            return True
        task = _schedule_hass_task(hass, lambda: self._async_disable_handover(entry, node_id))
        if task is None:
            return False
        self._handover_tasks[node_id] = task

        def _done(_t: Any) -> None:
            if self._handover_tasks.get(node_id) is task:
                self._handover_tasks.pop(node_id, None)

        add_done = getattr(task, "add_done_callback", None)
        if callable(add_done):
            add_done(_done)
        return True
    def _track_bg_task(self, task: Any) -> Any:
        if task is not None:
            self._bg_tasks.add(task)
            add_done = getattr(task, "add_done_callback", None)
            if callable(add_done):
                add_done(self._bg_tasks.discard)
        return task
    def _maybe_start_persistent(self, node_id: str) -> None:
        hass = getattr(self._rt, "hass", None)
        create_task = getattr(hass, "async_create_task", None) if hass is not None else None
        start_p = getattr(self._manager, "start_persistent", None)
        if (
            not self.is_node_connected(node_id)
            and getattr(self._manager, "persistent", False)
            and callable(create_task)
            and callable(start_p)
        ):
            self._track_bg_task(create_task(start_p()))
    async def _async_disable_handover(self, entry: Any, node_id: str) -> None:
        await asyncio.sleep(0)
        for _ in range(200):
            if _entry_state_str(entry) not in _UNLOADING_ENTRY_STATES:
                break
            await asyncio.sleep(0.025)
        await asyncio.sleep(0)
        spec = self._manager.get_spec(node_id)
        if spec is None or self._owned_by_active_official_esphome(spec):
            return
        self.sync_node_entities(node_id, _defer_unloading=False)
        self.reclaim_suffixed_entities()
        self._maybe_start_persistent(node_id)
    def _find_matching_official_entry(self, spec: Any, dinfo: Mapping[str, Any] | None = None) -> Any:
        hass = getattr(self._rt, "hass", None)
        if hass is None or spec is None:
            return None
        ha_entry_id = str(getattr(spec, "ha_entry_id", "") or "").strip()
        if ha_entry_id:
            ent = _get_config_entry(hass, ha_entry_id)
            if ent is not None:
                return ent
        ce = getattr(hass, "config_entries", None)
        entries_fn = getattr(ce, "async_entries", None) if ce is not None else None
        if not callable(entries_fn):
            return None
        spec_host = _util.norm_host(getattr(spec, "host", ""))
        spec_hex = _clean_hex_mac(
            (getattr(spec, "mac", "") or "") or str((dinfo or {}).get("mac_address") or "")
        )
        spec_names = _entry_name_variants(
            getattr(spec, "node_id", ""),
            getattr(spec, "name", ""),
            getattr(spec, "friendly_name", ""),
            (dinfo or {}).get("name", ""),
            (dinfo or {}).get("friendly_name", ""),
        )
        try:
            esp_entries = entries_fn("esphome") or ()
        except Exception:
            return None
        for entry in esp_entries:
            if _official_entry_matches(entry, spec_host, spec_hex, spec_names):
                return entry
        return None
    def _has_unloading_disabled_official_entry(
        self, node_id: str, spec: Any, dinfo: Mapping[str, Any] | None = None
    ) -> bool:
        entry = self._find_matching_official_entry(spec, dinfo)
        if entry is None:
            return False
        if getattr(entry, "disabled_by", None) is None and getattr(entry, "source", None) != "ignore":
            return False
        if _entry_state_str(entry) not in _UNLOADING_ENTRY_STATES:
            return False
        return self._schedule_disable_handover(entry, node_id)
    @staticmethod
    def _suffixed_esphome_entries(
        ent_reg: Any,
        domain: str | None,
        *,
        entry_id: str | None = None,
    ) -> list[tuple[Any, str, str, str]]:
        dom_prefix = f"{domain}." if domain else None
        matches: list[tuple[Any, str, str, str]] = []
        ent_items = getattr(ent_reg, "entities", None)
        if entry_id and ent_items is not None and hasattr(ent_items, "get_entries_for_config_entry_id"):
            from homeassistant.helpers import entity_registry as er

            entries_iter = er.async_entries_for_config_entry(ent_reg, entry_id)
        else:
            entries_iter = _util.iter_entity_entries(ent_reg)
        for ent_entry in entries_iter:
            if getattr(ent_entry, "platform", None) != DOMAIN:
                continue
            uid = str(getattr(ent_entry, "unique_id", "") or "")
            if not uid.startswith("esphome:"):
                continue
            eid = str(getattr(ent_entry, "entity_id", "") or "")
            if dom_prefix and not eid.startswith(dom_prefix):
                continue
            m_num = _ESP_SUFFIX_RE.match(eid)
            if not m_num:
                continue
            base_eid = m_num.group(1)
            raw_uid_name = uid.split(":", 3)[-1] if uid.count(":") >= 3 else ""
            uid_name = _LEGACY_SUBDEV_TAIL_RE.sub("", raw_uid_name)
            if not _looks_like_collision_suffix(
                eid, base_eid, m_num.group(2), uid_name, getattr(ent_entry, "original_name", None)
            ):
                continue
            matches.append((ent_entry, uid, eid, base_eid))
        return matches
    def schedule_reclaim_suffixed(self, domain: str | None = None) -> None:
        hass = getattr(self._rt, "hass", None)
        if hass is None:
            return
        self._reclaim_dirty = True
        existing = self._reclaim_task
        if existing is not None and not existing.done():
            return
        task = _schedule_hass_task(hass, self._async_reclaim_suffixed)
        if task is None:
            return
        self._reclaim_task = task

        def _done(_t: Any) -> None:
            if self._reclaim_task is task:
                self._reclaim_task = None

        add_done = getattr(task, "add_done_callback", None)
        if callable(add_done):
            add_done(_done)
    async def _async_reclaim_suffixed(self) -> None:
        await asyncio.sleep(0)
        self._reclaim_dirty = False
        pending = self._reclaim_suffixed_step()
        for _ in range(25):
            if not self._reclaim_dirty and not pending:
                break
            await asyncio.sleep(0.05)
            self._reclaim_dirty = False
            pending = self._reclaim_suffixed_step()
    @property
    def manager(self) -> EspHomeManager:
        return self._manager
    @property
    def latest_cli_version(self) -> str:
        return self._latest_cli_version
    def is_node_connected(self, node_id: str) -> bool:
        nodes = getattr(self._manager, "_nodes", None)
        if isinstance(nodes, Mapping):
            rec = nodes.get(node_id)
            if rec is None or not getattr(rec, "connected", False):
                return False
            return getattr(rec, "client", None) is not None if hasattr(rec, "client") else True
        is_conn = getattr(self._manager, "is_connected", None)
        if callable(is_conn):
            return bool(is_conn(node_id))
        try:
            snap = self._manager.snapshot_node(node_id)
            return bool(snap.get("connected"))
        except KeyError:
            return False
    def build_device_info(self, node_id: str, mac: str) -> DeviceInfo:
        cache_key = (node_id, mac.upper())
        spec = self._manager.get_spec(node_id)
        dinfo = _mgr_device_info(self._manager, node_id)
        clean_mac = (mac or (spec.mac if spec else "") or str(dinfo.get("mac_address") or "")).strip().upper()
        name = (
            str(dinfo.get("friendly_name") or "").strip()
            or (spec.friendly_name if spec else "")
            or (spec.name if spec else node_id)
        )
        mfr = str(dinfo.get("manufacturer") or "Espressif / ESPHome")
        model = str(dinfo.get("model") or (spec.project if spec else "") or "ESPHome Node")
        bt_mac = str(dinfo.get("bluetooth_mac_address") or "").strip().upper()
        sw = str(dinfo.get("esphome_version") or "").strip()
        host_url = f"http://{_util.format_url_host(spec.host)}" if spec is not None and spec.host and not is_fake_ip(spec.host) else ""
        area = str(dinfo["suggested_area"]) if dinfo.get("suggested_area") else ""
        meta_sig = (clean_mac, name, mfr, model, bt_mac, sw, host_url, area)
        cached = self._device_info_cache.get(cache_key)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == meta_sig:
            return cached[1]
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"esphome:{clean_mac}" if clean_mac else f"esphome:{node_id}")},
            "name": name,
            "manufacturer": mfr,
            "model": model,
        }
        conns: set[tuple[str, str]] = set()
        if len(clean_mac) == 17 and clean_mac.count(":") == 5:
            conns.add(("mac", clean_mac.lower()))
        if len(bt_mac) == 17 and bt_mac.count(":") == 5:
            conns.add(("bluetooth", bt_mac.lower()))
        if conns:
            kw["connections"] = conns
        if sw:
            kw["sw_version"] = sw
        if host_url:
            kw["configuration_url"] = host_url
        if area:
            kw["suggested_area"] = area
        info = DeviceInfo(**kw)
        self._device_info_cache[cache_key] = (meta_sig, info)
        return info
    async def async_refresh_versions(self, force: bool = False) -> None:
        if hasattr(self._rt, "is_esphome_enabled") and not self._rt.is_esphome_enabled():
            return
        try:
            vers = await get_esphome_versions(force=force)
            self._latest_cli_version = str(vers.get("cli_version") or "")
            for ent in list(self._update_entities.values()):
                ent.notify_state()
        except Exception as err:
            _LOG.debug("ESPHome version check failed: %s", err)
    def on_entity_removed(self, ent: Entity) -> None:
        """Detach a removed or integration-disabled HA entity from bridge caches."""
        uid = str(getattr(ent, "unique_id", "") or "")
        if uid:
            self._added_uids.discard(uid)
        node_id = str(getattr(ent, "_node_id", "") or "")
        if node_id:
            if self._update_entities.get(node_id) is ent:
                self._update_entities.pop(node_id, None)
            key = getattr(ent, "_key", None)
            if isinstance(key, int) and not isinstance(key, bool) and self._entities_by_key.get((node_id, key)) is ent:
                self._entities_by_key.pop((node_id, key), None)
            node_ents = self._entities_by_node.get(node_id)
            if node_ents:
                self._entities_by_node[node_id] = [e for e in node_ents if e is not ent]
    def register_platform(self, domain: str, async_add_entities: Callable[[list[Entity]], None]) -> None:
        """Register an entity adder for *domain* and flush any already-known nodes."""
        self._adders[domain] = async_add_entities
        if not self._startup_reclaimed:
            self._startup_reclaimed = True
            self.reclaim_suffixed_entities()
        for node_id in self._manager.node_ids():
            self.sync_node_entities(node_id, only_domain=domain, _reclaim_suffix=False)
    def _owned_by_active_official_esphome(self, spec: Any) -> bool:
        """Return True if an enabled official HA ``esphome`` entry owns this node (avoid duplicate entities)."""
        rt = self._rt
        opt_fn = getattr(rt, "option", None)
        esp_opt = opt_fn("esphome") if callable(opt_fn) else None
        if isinstance(esp_opt, dict) and esp_opt.get("duplicate_active"):
            return False
        ha_entry_id = str(getattr(spec, "ha_entry_id", "") or "").strip() if spec is not None else ""
        if not ha_entry_id:
            return False
        hass = getattr(rt, "hass", None)
        entry = _get_config_entry(hass, ha_entry_id)
        if entry is None:
            return False
        return getattr(entry, "disabled_by", None) is None and getattr(entry, "source", None) != "ignore"

    def _remove_mem_entities(
        self, hass: Any, node_id: str, prefixes: tuple[str, ...]
    ) -> int:
        old_ents = self._entities_by_node.pop(node_id, [])
        old_upd = self._update_entities.pop(node_id, None)
        for key_tup in [kt for kt in self._entities_by_key if kt[0] == node_id]:
            self._entities_by_key.pop(key_tup, None)
        mem_items = list(old_ents)
        if old_upd is not None and old_upd not in mem_items:
            mem_items.append(old_upd)
        for mem_ent in mem_items:
            cancel_fn = getattr(mem_ent, "_cancel_coalesce", None)
            if callable(cancel_fn):
                cancel_fn()
            uid = str(getattr(mem_ent, "unique_id", "") or "")
            if uid:
                self._added_uids.discard(uid)
            eid = str(getattr(mem_ent, "entity_id", "") or "")
            if eid:
                _remove_hass_state(hass, eid)
            if getattr(mem_ent, "hass", None) is not None and callable(getattr(mem_ent, "async_remove", None)):
                _schedule_hass_task(hass, lambda e=mem_ent: e.async_remove())
        if prefixes:
            for uid in [u for u in self._added_uids if u.upper().startswith(prefixes)]:
                self._added_uids.discard(uid)
        return len(mem_items)

    def _cleanup_stale_duplicate_entities(self, node_id: str, spec: Any) -> int:
        """Remove UniHome-owned ``esphome:{MAC}:*`` entities and clear node cache for clean re-enable."""
        if node_id in self._cleaned_dup_nodes:
            return 0
        self._cleaned_dup_nodes.add(node_id)
        hass = getattr(self._rt, "hass", None)
        dinfo = _mgr_device_info(self._manager, node_id)
        mac = ((spec.mac if spec else "") or str(dinfo.get("mac_address") or "") or node_id).strip().upper()
        prefix = f"ESPHOME:{mac}:"
        self._remove_mem_entities(hass, node_id, (prefix,) if mac else ())

        if hass is None or not mac:
            return 0
        unihome_entry_id = str(getattr(getattr(self._rt, "entry", None), "entry_id", "") or "").strip()
        try:
            from homeassistant.helpers import device_registry as dr, entity_registry as er

            ent_reg = er.async_get(hass)
        except Exception:
            return 0

        removed = 0
        ent_items = getattr(ent_reg, "entities", None)
        if unihome_entry_id and ent_items is not None and hasattr(ent_items, "get_entries_for_config_entry_id"):
            entries_iter = er.async_entries_for_config_entry(ent_reg, unihome_entry_id)
        else:
            entries_iter = list(_util.iter_entity_entries(ent_reg))
        for ent in entries_iter:
            raw_uid = str(getattr(ent, "unique_id", "") or "")
            uid = raw_uid.upper()
            if not uid.startswith(prefix):
                continue
            if getattr(ent, "platform", None) == DOMAIN or (
                unihome_entry_id and getattr(ent, "config_entry_id", None) == unihome_entry_id
            ):
                try:
                    eid = str(getattr(ent, "entity_id", "") or "")
                    dom = str(getattr(ent, "domain", "") or eid.partition(".")[0])
                    ent_reg.async_remove(eid)
                    _remove_hass_state(hass, eid)
                    if dom and raw_uid and _ESP_SUFFIX_RE.match(eid):
                        _purge_stale_tombstone(ent_reg, dom, raw_uid)
                    removed += 1
                except Exception:
                    pass

        upd_fn = getattr(ent_reg, "async_update_entity", None)
        if callable(upd_fn):
            for ent in _collect_official_esphome_entries(hass, ent_reg, mac, spec, disabled_only=False):
                cur_eid = str(getattr(ent, "entity_id", "") or "")
                m = _ESP_BACKUP_RE.match(cur_eid)
                if not m:
                    continue
                orig_eid = m.group(1)
                if (
                    orig_eid
                    and cur_eid != orig_eid
                    and _util.get_entity_entry(ent_reg, orig_eid) is None
                    and _is_eid_available(hass, orig_eid)
                ):
                    with contextlib.suppress(Exception):
                        upd_fn(cur_eid, new_entity_id=orig_eid)

        if removed > 0:
            try:
                dev_reg = dr.async_get(hass)
                target_ident = (DOMAIN, f"esphome:{mac}")
                if callable(getattr(dev_reg, "async_get_devices", None)) or callable(
                    getattr(dev_reg, "async_get_device", None)
                ):
                    d = _util.get_device(dev_reg, identifiers={target_ident})
                    cand_devs = [d] if d is not None else []
                else:
                    cand_devs = [
                        d
                        for d in _util.iter_device_entries(dev_reg)
                        if target_ident in (getattr(d, "identifiers", None) or ())
                    ]
                for dev in cand_devs:
                    cfg_entries = set(_util.device_config_entry_ids(dev))
                    if cfg_entries and (not unihome_entry_id or cfg_entries != {unihome_entry_id}):
                        continue
                    rem_ents = er.async_entries_for_device(ent_reg, dev.id, include_disabled_entities=True)
                    if not rem_ents:
                        dev_reg.async_remove_device(dev.id)
            except Exception:
                pass
        return removed
    def cleanup_removed_node(self, node_id: str, spec: Any = None) -> int:
        """Remove UniHome-owned HA entities, states, and empty device for a deleted ESPHome node."""
        self._cleaned_dup_nodes.discard(node_id)
        hass = getattr(self._rt, "hass", None)
        dinfo = _mgr_device_info(self._manager, node_id)
        raw_mac = ((getattr(spec, "mac", "") if spec else "") or str(dinfo.get("mac_address") or "")).strip().upper()
        raw_nid = str(node_id or "").strip()
        key_tokens: list[str] = []
        for tok in (raw_mac, raw_nid.upper()):
            if tok and tok not in key_tokens:
                key_tokens.append(tok)
        prefixes = tuple(f"ESPHOME:{tok}:" for tok in key_tokens)
        mem_count = self._remove_mem_entities(hass, node_id, prefixes)

        if hass is None or not prefixes:
            return mem_count

        unihome_entry_id = str(getattr(getattr(self._rt, "entry", None), "entry_id", "") or "").strip()
        removed = 0
        try:
            from homeassistant.helpers import device_registry as dr, entity_registry as er

            ent_reg = er.async_get(hass)
            ent_items = getattr(ent_reg, "entities", None)
            if unihome_entry_id and ent_items is not None and hasattr(ent_items, "get_entries_for_config_entry_id"):
                entries_iter = list(er.async_entries_for_config_entry(ent_reg, unihome_entry_id))
            else:
                entries_iter = list(_util.iter_entity_entries(ent_reg))
            for ent in entries_iter:
                raw_uid = str(getattr(ent, "unique_id", "") or "")
                if not raw_uid.upper().startswith(prefixes):
                    continue
                if getattr(ent, "platform", None) == DOMAIN or (
                    unihome_entry_id and getattr(ent, "config_entry_id", None) == unihome_entry_id
                ):
                    eid = str(getattr(ent, "entity_id", "") or "")
                    if not eid:
                        continue
                    try:
                        ent_reg.async_remove(eid)
                        _remove_hass_state(hass, eid)
                        removed += 1
                    except Exception:
                        pass

            dev_reg = dr.async_get(hass)
            idents: set[tuple[str, str]] = {(DOMAIN, f"esphome:{tok}") for tok in key_tokens}
            if raw_nid:
                idents.add((DOMAIN, f"esphome:{raw_nid}"))
            cand_devs: list[Any] = []
            seen_dev_ids: set[str] = set()
            if callable(getattr(dev_reg, "async_get_devices", None)) or callable(
                getattr(dev_reg, "async_get_device", None)
            ):
                for ident in idents:
                    d = _util.get_device(dev_reg, identifiers={ident})
                    if d is not None and str(getattr(d, "id", "")) not in seen_dev_ids:
                        seen_dev_ids.add(str(getattr(d, "id", "")))
                        cand_devs.append(d)
            else:
                for d in _util.iter_device_entries(dev_reg):
                    if idents & set(getattr(d, "identifiers", None) or ()):
                        cand_devs.append(d)
            for dev in cand_devs:
                cfg_entries = set(_util.device_config_entry_ids(dev))
                if cfg_entries and (not unihome_entry_id or cfg_entries != {unihome_entry_id}):
                    continue
                for_dev = getattr(er, "async_entries_for_device", None)
                if callable(for_dev):
                    rem_ents = for_dev(ent_reg, dev.id, include_disabled_entities=True)
                else:
                    rem_ents = [
                        e for e in _util.iter_entity_entries(ent_reg) if getattr(e, "device_id", None) == dev.id
                    ]
                if not rem_ents:
                    dev_reg.async_remove_device(dev.id)
        except Exception:
            return mem_count
        return removed or mem_count
    @staticmethod
    def _reclaim_base_entity_id(
        hass: Any,
        ent_reg: Any,
        upd_fn: Callable[..., Any],
        cur_eid: str,
        base_eid: str,
        active_official_cids: set[Any],
        fallback_entry: Any = None,
        *,
        entry: Any = None,
        is_live: bool = False,
    ) -> bool:
        holder = _util.get_entity_entry(ent_reg, base_eid)
        if holder is None:
            if not _is_eid_available(hass, base_eid):
                return False
        elif _can_park_official_esphome_entity(hass, holder, active_official_cids):
            if not _release_official_esphome_entity(ent_reg, base_eid):
                return False
        else:
            return False

        cur_entry = _util.get_entity_entry(ent_reg, cur_eid) or fallback_entry
        meta_src = holder
        if meta_src is None:
            bak = _util.get_entity_entry(ent_reg, f"{base_eid}_esphome_backup")
            if bak is not None and _is_inactive_official_esphome_entity(bak, active_official_cids):
                meta_src = bak
        domain = cur_eid.partition(".")[0]
        uid = str(getattr(cur_entry, "unique_id", "") or "")
        orig_name = getattr(cur_entry, "original_name", None)
        meta_sources = (meta_src,) if meta_src is not None else ()
        ok, _ = _rebind_entity_id_clean(
            hass,
            ent_reg,
            upd_fn,
            domain,
            uid,
            cur_eid,
            base_eid,
            entry=entry,
            original_name=orig_name,
            is_live=is_live,
            meta_sources=meta_sources,
        )
        return ok

    def _reclaim_suffixed_impl(
        self, domain: str | None = None, *, check_pending: bool = False
    ) -> tuple[int, bool]:
        hass = getattr(self._rt, "hass", None)
        if hass is None:
            return 0, False
        try:
            from homeassistant.helpers import entity_registry as er

            ent_reg = er.async_get(hass)
        except Exception:
            return 0, False
        upd_fn = getattr(ent_reg, "async_update_entity", None)
        if not callable(upd_fn):
            return 0, False

        entry_id = str(getattr(getattr(self._rt, "entry", None), "entry_id", "") or "").strip() or None
        suffixed = self._suffixed_esphome_entries(ent_reg, domain, entry_id=entry_id)
        if not suffixed:
            return 0, False
        mem_by_uid: dict[str, list[Any]] = {}
        for node_ents in self._entities_by_node.values():
            for mem_ent in node_ents:
                m_uid = getattr(mem_ent, "unique_id", None)
                if m_uid:
                    mem_by_uid.setdefault(m_uid, []).append(mem_ent)

        active_official_cids = _active_official_esphome_cids(hass)
        entry = getattr(self._rt, "entry", None)
        reclaimed = 0
        pending = False

        for ent_entry, uid, eid, base_eid in suffixed:
            mems = mem_by_uid.get(uid, ())
            is_live = any(getattr(m, "hass", None) is not None for m in mems)
            if not self._reclaim_base_entity_id(
                hass,
                ent_reg,
                upd_fn,
                eid,
                base_eid,
                active_official_cids,
                ent_entry,
                entry=entry,
                is_live=is_live,
            ):
                if check_pending:
                    holder = _util.get_entity_entry(ent_reg, base_eid)
                    if (holder is None and _is_eid_available(hass, base_eid)) or (
                        holder is not None and _is_inactive_official_esphome_entity(holder, active_official_cids)
                    ):
                        pending = True
                continue
            for mem_ent in mems:
                if hasattr(mem_ent, "_last_snap"):
                    mem_ent._last_snap = None
                if getattr(mem_ent, "hass", None) is None:
                    mem_ent.entity_id = base_eid
            reclaimed += 1
        if reclaimed > 0:
            self._push_panel_rows()
        return reclaimed, pending
    def _reclaim_suffixed_step(self, domain: str | None = None) -> bool:
        """Reclaim available suffixed entities and return whether any remain pending."""
        return self._reclaim_suffixed_impl(domain=domain, check_pending=True)[1]
    def reclaim_suffixed_entities(self, domain: str | None = None) -> int:
        """Reclaim numeric collision suffixes (e.g. ``*_2``) for UniHome ESPHome entities."""
        return self._reclaim_suffixed_impl(domain=domain, check_pending=False)[0]
    @staticmethod
    def adopt_official_esphome_area(
        hass: Any,
        mac: str,
        spec: Any = None,
        dinfo: Mapping[str, Any] | None = None,
        *,
        dev_reg: Any = None,
        entry_id: str | None = None,
    ) -> str:
        """Copy ``area_id`` from an unambiguous official ESPHome DeviceEntry onto UniHome's."""
        clean_mac = str(mac or (getattr(spec, "mac", "") if spec is not None else "") or "").strip().upper()
        if hass is None or not clean_mac:
            return ""
        try:
            from homeassistant.helpers import device_registry as dr

            dreg = dev_reg or dr.async_get(hass)
        except Exception:
            return ""
        if not (
            callable(getattr(dreg, "async_get_devices", None))
            or callable(getattr(dreg, "async_get_device", None))
        ):
            return ""
        unihome_dev = _util.get_device(dreg, identifiers={(DOMAIN, f"esphome:{clean_mac}")}, config_entry_id=entry_id)
        if unihome_dev is None or getattr(unihome_dev, "area_id", None):
            return ""
        if entry_id:
            dev_entries = set(_util.device_config_entry_ids(unihome_dev))
            if dev_entries and str(entry_id) not in dev_entries:
                return ""
        mac_set = {_util.norm_mac_colon(m) for m in (clean_mac, (dinfo or {}).get("bluetooth_mac_address") or "") if m}
        mac_set.discard("")
        if not mac_set:
            return ""
        flat_set = {_clean_hex_mac(m) for m in mac_set}

        def _is_official_esphome(cand: Any) -> bool:
            if cand is None or getattr(cand, "id", None) == unihome_dev.id:
                return False
            return any(
                dom.lower() == "esphome"
                for dom, _iv in _util.iter_pairs(getattr(cand, "identifiers", ()) or ())
            )

        matched_areas: set[str] = set()
        for m in mac_set:
            hex_m = _clean_hex_mac(m)
            for ident in (("esphome", hex_m), ("esphome", m.lower()), ("esphome", m.upper())):
                cand = _util.get_device(dreg, identifiers={ident})
                if _is_official_esphome(cand) and (aid := getattr(cand, "area_id", None)):
                    matched_areas.add(str(aid))
            for ckind in ("mac", "bluetooth"):
                with contextlib.suppress(TypeError):
                    cand = _util.get_device(dreg, connections={(ckind, m.lower())})
                    if _is_official_esphome(cand) and (aid := getattr(cand, "area_id", None)):
                        matched_areas.add(str(aid))
        if not matched_areas:
            for cand in _util.iter_device_entries(dreg):
                if not _is_official_esphome(cand):
                    continue
                aid = getattr(cand, "area_id", None)
                if not aid:
                    continue
                c_conns = set(getattr(cand, "connections", ()) or ())
                if not c_conns and isinstance(getattr(cand, "attrs", None), Mapping):
                    c_conns = set(cand.attrs.get("connections") or ())
                if any(
                    str(ck) in ("mac", "bluetooth") and _util.norm_mac_colon(str(cv)) in mac_set
                    for ck, cv in _util.iter_pairs(c_conns)
                ) or any(
                    dom.lower() == "esphome" and _clean_hex_mac(str(iv)) in flat_set
                    for dom, iv in _util.iter_pairs(getattr(cand, "identifiers", ()))
                ):
                    matched_areas.add(str(aid))
        if len(matched_areas) == 1 and callable(getattr(dreg, "async_update_device", None)):
            official_area_id = next(iter(matched_areas))
            dreg.async_update_device(unihome_dev.id, area_id=official_area_id)
            return official_area_id
        return ""
    def _adopt_disabled_official_esphome_entities(
        self,
        node_id: str,
        mac: str,
        spec: Any,
        pending: list[tuple[str, str, Any, Entity | None]],
        dinfo: Mapping[str, Any] | None = None,
        *,
        colliding_subdevs: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    ) -> int:
        """Park disabled official ``esphome`` entity IDs and inherit them onto UniHome entities."""
        hass = getattr(self._rt, "hass", None)
        if hass is None or not pending:
            return 0
        try:
            from homeassistant.helpers import entity_registry as er

            ent_reg = er.async_get(hass)
        except Exception:
            return 0
        get_or_create = getattr(ent_reg, "async_get_or_create", None)
        upd_fn = getattr(ent_reg, "async_update_entity", None)
        get_eid = getattr(ent_reg, "async_get_entity_id", None)
        if not (callable(get_or_create) and callable(upd_fn)):
            return 0
        extra_names = (
            (dinfo or {}).get("name", ""),
            (dinfo or {}).get("friendly_name", ""),
        )
        disabled = _collect_official_esphome_entries(
            hass, ent_reg, mac, spec, disabled_only=True, extra_names=extra_names
        )
        active_official_cids = _active_official_esphome_cids(hass)

        kinds_by_dom: dict[str, set[str]] = {}
        for dom_p, kind_p, _info_p, _ent_p in pending:
            kinds_by_dom.setdefault(dom_p, set()).add(kind_p)

        by_target_eid: dict[str, Any] = {}
        by_uid: dict[tuple[str, str], Any] = {}
        by_tail: dict[tuple[str, str, str], list[Any]] = {}
        by_name: dict[tuple[str, str], list[Any]] = {}
        disabled_obj_by_dom: dict[str, list[tuple[Any, str]]] = {}
        for old in disabled:
            raw_old_eid = str(getattr(old, "entity_id", "") or "")
            dom, _, _obj = raw_old_eid.partition(".")
            if not dom or dom not in kinds_by_dom:
                continue
            m_bak = _ESP_BACKUP_RE.match(raw_old_eid)
            t_eid = m_bak.group(1) if m_bak else raw_old_eid
            if t_eid not in by_target_eid or not m_bak:
                by_target_eid[t_eid] = old
            disabled_obj_by_dom.setdefault(dom, []).append((old, t_eid.split(".", 1)[1]))
            uid = str(getattr(old, "unique_id", "") or "")
            if uid:
                by_uid[(dom, uid.lower())] = old
                for kind_guess in kinds_by_dom[dom]:
                    for tail in _official_esphome_tail_variants(uid, kind_guess):
                        by_tail.setdefault((dom, kind_guess, tail), []).append(old)
            oname = _norm_esp_name(str(getattr(old, "original_name", "") or ""))
            if oname:
                by_name.setdefault((dom, oname), []).append(old)

        hex_mac = _clean_hex_mac(mac)
        colon_mac = ":".join(hex_mac[i : i + 2] for i in range(0, 12, 2)) if len(hex_mac) == 12 else ""
        mac_variants_low = list(
            dict.fromkeys(
                m.lower()
                for m in (hex_mac, colon_mac, str(mac or "").strip().lower())
                if m
            )
        )
        node_slugs = list(
            dict.fromkeys(
                s
                for s in (
                    _norm_esp_token(str((dinfo or {}).get("friendly_name") or "")),
                    _norm_esp_token(str((dinfo or {}).get("name") or "")),
                    _norm_esp_token(str(getattr(spec, "friendly_name", "") or "")),
                    _norm_esp_token(str(getattr(spec, "name", "") or "")),
                    _norm_esp_token(str(node_id or "")),
                )
                if s
            )
        )
        claimed: set[str] = set()
        adopted = 0
        entry = getattr(self._rt, "entry", None)

        for domain, esp_kind, info, ent in pending:
            info_name = str(getattr(info, "name", "") or "")
            info_obj = str(getattr(info, "object_id", "") or "")
            info_key = int(getattr(info, "key", 0) or 0)
            sub_dev_id = int(getattr(info, "device_id", 0) or 0)
            eff_name = info_name or f"{esp_kind}_{info_key}"
            uid = (
                getattr(ent, "unique_id", None)
                if ent is not None
                else esphome_unique_id(
                    mac,
                    esp_kind,
                    eff_name,
                    sub_dev_id=sub_dev_id,
                    disambiguate_subdev=(esp_kind, eff_name) in colliding_subdevs,
                )
            )
            if not uid:
                continue
            existing_eid = get_eid(domain, DOMAIN, uid) if callable(get_eid) else None
            m_num = _ESP_SUFFIX_RE.match(str(existing_eid)) if existing_eid else None
            obj_tok = _norm_esp_token(info_obj)
            name_tok = _norm_esp_name(info_name)
            name_ascii = _norm_esp_token(info_name)

            cand: Any = None
            if m_num is not None:
                hit = by_target_eid.get(m_num.group(1))
                if hit is not None and hit.entity_id not in claimed:
                    cand = hit
            if cand is None:
                kind_low = esp_kind.lower()
                name_low = info_name.lower()
                obj_low = info_obj.lower()
                for m_fmt in mac_variants_low:
                    for cand_uid in (
                        f"{m_fmt}/{sub_dev_id}/{kind_low}/{name_low}" if name_low else "",
                        f"{m_fmt}/{sub_dev_id}/{kind_low}/{obj_low}" if obj_low else "",
                        f"{m_fmt}-{kind_low}-{name_low}" if name_low else "",
                        f"{m_fmt}-{kind_low}-{obj_low}" if obj_low else "",
                        f"{m_fmt}-{info_key}" if info_key else "",
                    ):
                        if cand_uid:
                            hit = by_uid.get((domain, cand_uid))
                            if hit is not None and hit.entity_id not in claimed:
                                cand = hit
                                break
                    if cand is not None:
                        break
            if cand is None:
                tail_keys = [k for k in (name_tok, obj_tok, name_ascii) if k]
                for tk in tail_keys:
                    for old in by_tail.get((domain, esp_kind, tk), ()):
                        if old.entity_id not in claimed:
                            cand = old
                            break
                    if cand is not None:
                        break
            if cand is None:
                direct_toks = [k for k in dict.fromkeys((obj_tok, name_ascii)) if k]
                for tok in direct_toks:
                    for ns in node_slugs:
                        hit = by_target_eid.get(f"{domain}.{ns}_{tok}")
                        if hit is not None and hit.entity_id not in claimed:
                            cand = hit
                            break
                    if cand is not None:
                        break
                    hit = by_target_eid.get(f"{domain}.{tok}")
                    if hit is not None and hit.entity_id not in claimed:
                        cand = hit
                        break
            if cand is None and obj_tok:
                cands = [
                    old
                    for old, t_obj in disabled_obj_by_dom.get(domain, ())
                    if old.entity_id not in claimed
                    and (t_obj == obj_tok or any(t_obj == f"{ns}_{obj_tok}" for ns in node_slugs))
                ]
                if len(cands) == 1:
                    cand = cands[0]
            if cand is None and name_tok:
                cands = [old for old in by_name.get((domain, name_tok), ()) if old.entity_id not in claimed]
                if len(cands) == 1:
                    cand = cands[0]

            if cand is not None:
                raw_old_eid = str(cand.entity_id)
                m_bak = _ESP_BACKUP_RE.match(raw_old_eid)
                already_parked = m_bak is not None
                target_eid = m_bak.group(1) if m_bak else raw_old_eid
                if existing_eid == target_eid:
                    claimed.add(raw_old_eid)
                    continue
                if already_parked:
                    occupant = _util.get_entity_entry(ent_reg, target_eid)
                    if occupant is not None and str(getattr(occupant, "entity_id", "")) != str(existing_eid or ""):
                        if _can_park_official_esphome_entity(hass, occupant, active_official_cids):
                            occ_eid = str(occupant.entity_id)
                            if not _release_official_esphome_entity(ent_reg, occ_eid):
                                continue
                        else:
                            continue
                else:
                    if not _can_park_official_esphome_entity(hass, cand, active_official_cids):
                        continue
                    if not _release_official_esphome_entity(ent_reg, raw_old_eid):
                        continue
                claimed.add(raw_old_eid)

                orig_name = getattr(ent, "name", None) if ent is not None else info_name
                is_live = ent is not None and getattr(ent, "hass", None) is not None
                if existing_eid is not None:
                    cur_eid = str(existing_eid)
                    existing_entry = _util.get_entity_entry(ent_reg, cur_eid)
                else:
                    _purge_stale_tombstone(ent_reg, domain, uid, keep_eid=target_eid)
                    reg_kw = _get_or_create_kwargs(
                        get_or_create, target_eid, entry=entry, original_name=orig_name
                    )
                    created = get_or_create(domain, DOMAIN, uid, **reg_kw)
                    cur_eid = str(getattr(created, "entity_id", "") or "")
                    existing_entry = created

                if cur_eid and cur_eid != target_eid:
                    ok, existing_entry = _rebind_entity_id_clean(
                        hass,
                        ent_reg,
                        upd_fn,
                        domain,
                        uid,
                        cur_eid,
                        target_eid,
                        entry=entry,
                        original_name=orig_name,
                        is_live=is_live,
                        meta_sources=(cand,),
                    )
                    if not ok:
                        continue
                elif cur_eid:
                    _copy_missing_metadata(upd_fn, cur_eid, cand, existing_entry, include_sets=True)
                if ent is not None and getattr(ent, "hass", None) is None:
                    ent.entity_id = target_eid
                adopted += 1
            elif m_num is not None:
                base_eid = m_num.group(1)
                if not _looks_like_collision_suffix(
                    str(existing_eid), base_eid, m_num.group(2), info_name, info_obj
                ):
                    continue
                cur_eid = str(existing_eid)
                existing_entry = _util.get_entity_entry(ent_reg, cur_eid)
                is_live = ent is not None and getattr(ent, "hass", None) is not None
                if not self._reclaim_base_entity_id(
                    hass,
                    ent_reg,
                    upd_fn,
                    cur_eid,
                    base_eid,
                    active_official_cids,
                    existing_entry,
                    entry=entry,
                    is_live=is_live,
                ):
                    continue
                if ent is not None and getattr(ent, "hass", None) is None:
                    ent.entity_id = base_eid
                adopted += 1
            elif existing_eid is None:
                _purge_stale_tombstone(ent_reg, domain, uid)
        return adopted
    def sync_node_entities(
        self,
        node_id: str,
        *,
        only_domain: str | None = None,
        _defer_unloading: bool = True,
        _reclaim_suffix: bool = True,
    ) -> int:
        """Create and register any newly discovered HA entities for *node_id*."""
        spec = self._manager.get_spec(node_id)
        if self._owned_by_active_official_esphome(spec):
            self._cleanup_stale_duplicate_entities(node_id, spec)
            return 0
        dinfo = _mgr_device_info(self._manager, node_id)
        if _defer_unloading and self._has_unloading_disabled_official_entry(node_id, spec, dinfo):
            return 0
        mac = (
            (spec.mac if spec else "")
            or str(dinfo.get("mac_address") or "")
            or node_id
        ).strip().upper()

        to_add: dict[str, list[Entity]] = {}
        pending_adopt: list[tuple[str, str, Any, Entity | None]] = []

        nodes_map = getattr(self._manager, "_nodes", None)
        if isinstance(nodes_map, Mapping):
            has_mac = bool((spec.mac if spec else "") or dinfo.get("mac_address")) if node_id in nodes_map else True
        else:
            try:
                snap = self._manager.snapshot_node(node_id)
                has_mac = bool(snap.get("mac")) if "mac" in snap else True
            except (KeyError, AttributeError):
                has_mac = True

        raw_infos = self._manager.raw_infos(node_id)
        colliding_subdevs = _colliding_subdev_keys(raw_infos)
        parsed_infos: list[tuple[int, Any, str, str, str]] = []
        upd_uid = esphome_unique_id(mac, "update", _UPDATE_UNIQUE_ID_KEY)
        present_uids: set[str] = {upd_uid} if has_mac else set()
        disabled_default_uids: set[str] = set()
        for key, info in raw_infos.items():
            mapping = esphome_kind_for_info(info)
            if mapping is None:
                continue
            domain, esp_kind = mapping
            int_key = int(key)
            name = str(getattr(info, "name", "") or f"{esp_kind}_{key}")
            sub_dev_id = int(getattr(info, "device_id", 0) or 0)
            uid = esphome_unique_id(
                mac,
                esp_kind,
                name,
                sub_dev_id=sub_dev_id,
                disambiguate_subdev=(esp_kind, name) in colliding_subdevs,
            )
            present_uids.add(uid)
            if bool(getattr(info, "disabled_by_default", False)):
                disabled_default_uids.add(uid)
            parsed_infos.append((int_key, info, domain, esp_kind, uid))

        active_uids: set[str] | None = (
            set(present_uids) if (raw_infos and only_domain is None and has_mac) else None
        )

        hass = getattr(getattr(self, "_rt", None), "hass", None)
        entry_id = str(getattr(getattr(getattr(self, "_rt", None), "entry", None), "entry_id", "") or "").strip()
        ent_reg = None
        ce_entries: list[Any] = []
        disabled_in_reg_uids: set[str] = set()
        mac_prefix = f"esphome:{mac}:"
        if raw_infos and hass is not None and entry_id:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import entity_registry as er

                ent_reg = er.async_get(hass)
                ce_entries = _util.entries_for_config_entry(ent_reg, entry_id)
                for reg_entry in ce_entries:
                    ruid = str(getattr(reg_entry, "unique_id", "") or "")
                    if not ruid.startswith(mac_prefix) or ruid not in present_uids:
                        continue
                    if getattr(reg_entry, "hidden_by", None) == er.RegistryEntryHider.INTEGRATION:
                        ent_reg.async_update_entity(reg_entry.entity_id, hidden_by=None)
                    reg_dis = getattr(reg_entry, "disabled_by", None)
                    if (
                        reg_dis == er.RegistryEntryDisabler.INTEGRATION
                        and ruid not in disabled_default_uids
                    ):
                        ent_reg.async_update_entity(reg_entry.entity_id, disabled_by=None)
                        self._added_uids.discard(ruid)
                        for live_ent in list(self._entities_by_node.get(node_id, ())):
                            if str(getattr(live_ent, "unique_id", "") or "") == ruid and (
                                getattr(live_ent, "hass", None) is None or getattr(live_ent, "_removed", False)
                            ):
                                self.on_entity_removed(live_ent)
                    elif reg_dis is not None:
                        disabled_in_reg_uids.add(ruid)

        upd_info = SimpleNamespace(name="Firmware", object_id="firmware", device_id=0, key=0)
        if has_mac and only_domain in (None, "update") and "update" in self._adders:
            existing_upd = self._update_entities.get(node_id)
            if existing_upd is not None and getattr(existing_upd, "_removed", False):
                self.on_entity_removed(existing_upd)
                existing_upd = None
            if existing_upd is None:
                if upd_uid not in disabled_in_reg_uids and upd_uid not in self._added_uids:
                    upd = UniHomeEspUpdate(self, node_id, mac)
                    self._added_uids.add(upd.unique_id)
                    self._update_entities[node_id] = upd
                    self._entities_by_node.setdefault(node_id, []).append(upd)
                    to_add.setdefault("update", []).append(upd)
                    pending_adopt.append(("update", "update", upd_info, upd))
            else:
                pending_adopt.append(("update", "update", upd_info, existing_upd))

        live_by_uid: dict[str, _UniHomeEspEntity] = {
            u: e
            for e in self._entities_by_node.get(node_id, ())
            if isinstance(e, _UniHomeEspEntity)
            and not getattr(e, "_removed", False)
            and (u := str(getattr(e, "unique_id", "") or ""))
        }
        valid_keys: set[int] = set()
        for int_key, info, domain, esp_kind, uid in parsed_infos:
            valid_keys.add(int_key)
            if only_domain is not None and domain != only_domain:
                continue
            existing_ent = self._entities_by_key.get((node_id, int_key))
            if existing_ent is not None and getattr(existing_ent, "_removed", False):
                self.on_entity_removed(existing_ent)
                existing_ent = None
            if existing_ent is not None:
                existing_uid = str(getattr(existing_ent, "unique_id", "") or "")
                if existing_uid != uid:
                    ent_mac = str(getattr(existing_ent, "_mac", "") or "").strip().upper()
                    name = str(getattr(info, "name", "") or f"{esp_kind}_{int_key}")
                    sub_dev_id = int(getattr(info, "device_id", 0) or 0)
                    if (
                        ent_mac != mac
                        and ent_mac == str(node_id or "").strip().upper()
                        and existing_uid
                        == esphome_unique_id(
                            ent_mac,
                            esp_kind,
                            name,
                            sub_dev_id=sub_dev_id,
                            disambiguate_subdev=(esp_kind, name) in colliding_subdevs,
                        )
                    ):
                        existing_ent._mac = mac
                        existing_ent._cached_device_info = None
                        self._added_uids.add(uid)
                        if getattr(existing_ent, "hass", None) is None:
                            self._added_uids.discard(existing_uid)
                            existing_ent._attr_unique_id = uid
                    else:
                        self._entities_by_key.pop((node_id, int_key), None)
                        existing_ent = None
            if existing_ent is None:
                rebound_ent = live_by_uid.get(uid)
                if rebound_ent is not None:
                    old_key = getattr(rebound_ent, "_key", None)
                    if isinstance(old_key, int) and self._entities_by_key.get((node_id, old_key)) is rebound_ent:
                        self._entities_by_key.pop((node_id, old_key), None)
                    cancel_fn = getattr(rebound_ent, "_cancel_coalesce", None)
                    if callable(cancel_fn):
                        cancel_fn()
                    rebound_ent._key = int_key
                    rebound_ent._last_snap = None
                    if hasattr(rebound_ent, "_last_emit_ts"):
                        rebound_ent._last_emit_ts = 0.0
                    self._entities_by_key[(node_id, int_key)] = rebound_ent
                    existing_ent = rebound_ent
            if existing_ent is None and uid in disabled_in_reg_uids:
                continue
            pending_adopt.append((domain, esp_kind, info, existing_ent))
            if existing_ent is not None:
                continue
            if domain not in self._adders:
                continue
            cls = _ENTITY_CLASS_MAP.get(domain)
            if cls is None:
                continue
            if uid in self._added_uids:
                continue
            ent = cls(self, node_id, mac, info, esp_kind)
            if ent.unique_id != uid:
                ent._attr_unique_id = uid
            self._added_uids.add(uid)
            self._entities_by_key[(node_id, int_key)] = ent
            self._entities_by_node.setdefault(node_id, []).append(ent)
            to_add.setdefault(domain, []).append(ent)
            pending_adopt[-1] = (domain, esp_kind, info, ent)

        if raw_infos and only_domain is None:
            for kt in [kt for kt in self._entities_by_key if kt[0] == node_id and kt[1] not in valid_keys]:
                self._entities_by_key.pop(kt, None)

        needs_reclaim = bool(to_add) or any(
            ent is None
            or not (eid := str(getattr(ent, "entity_id", "") or ""))
            or (
                (m_suf := _ESP_SUFFIX_RE.match(eid)) is not None
                and _looks_like_collision_suffix(
                    eid,
                    m_suf.group(1),
                    m_suf.group(2),
                    getattr(info, "name", None),
                    getattr(info, "object_id", None),
                )
            )
            for _dom, _kind, info, ent in pending_adopt
        )
        if pending_adopt and needs_reclaim:
            self._adopt_disabled_official_esphome_entities(
                node_id,
                mac,
                spec,
                pending_adopt,
                dinfo=dinfo,
                colliding_subdevs=colliding_subdevs,
            )
        if _reclaim_suffix and needs_reclaim:
            self.reclaim_suffixed_entities(domain=only_domain)

        added_total = 0
        for domain, ents in to_add.items():
            adder = self._adders.get(domain)
            if adder is not None and ents:
                adder(ents)
                added_total += len(ents)
        if added_total > 0:
            self.schedule_reclaim_suffixed(domain=only_domain)
        if hass is not None and has_mac:
            with contextlib.suppress(Exception):
                self.adopt_official_esphome_area(
                    hass, mac, spec=spec, dinfo=dinfo, entry_id=getattr(self._rt.entry, "entry_id", None)
                )
        if active_uids is not None and ent_reg is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import entity_registry as er

                latest_ce_entries = _util.entries_for_config_entry(ent_reg, entry_id)
                for reg_entry in latest_ce_entries:
                    ruid = str(getattr(reg_entry, "unique_id", "") or "")
                    if not ruid.startswith(mac_prefix):
                        continue
                    disabled_by = getattr(reg_entry, "disabled_by", None)
                    if ruid not in active_uids and disabled_by is None:
                        try:
                            ent_reg.async_update_entity(
                                reg_entry.entity_id,
                                disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                            )
                        except Exception as err:
                            _LOG.debug("Failed to disable stale ESPHome entity %s: %s", reg_entry.entity_id, err)
                            continue
                        for live_ent in list(self._entities_by_node.get(node_id, ())):
                            if str(getattr(live_ent, "unique_id", "") or "") == ruid:
                                if hasattr(live_ent, "_removed"):
                                    live_ent._removed = True
                                self.on_entity_removed(live_ent)
                    elif (
                        ruid in active_uids
                        and ruid not in disabled_default_uids
                        and disabled_by == er.RegistryEntryDisabler.INTEGRATION
                    ):
                        try:
                            ent_reg.async_update_entity(reg_entry.entity_id, disabled_by=None)
                        except Exception as err:
                            _LOG.debug("Failed to re-enable ESPHome entity %s: %s", reg_entry.entity_id, err)
        if added_total > 0:
            self._push_panel_rows(node_id)
        return added_total
    def _on_state_frame(self, node_id: str, key: int, _state: Any) -> None:
        ent = self._entities_by_key.get((node_id, int(key)))
        if ent is not None:
            ent.notify_state()

    def _on_node_state(self, node_id: str, connected: bool) -> None:
        if connected:
            for k in [k for k in self._device_info_cache if k[0] == node_id]:
                self._device_info_cache.pop(k, None)
            for ent in self._entities_by_node.get(node_id, ()):
                if hasattr(ent, "_cached_device_info"):
                    ent._cached_device_info = None
            self.sync_node_entities(node_id)
            sched_reconcile = getattr(self._rt, "schedule_reconcile_esphome_shadows", None)
            if callable(sched_reconcile):
                sched_reconcile()
        for ent in list(self._entities_by_node.get(node_id, ())):
            if hasattr(ent, "notify_state"):
                ent.notify_state()
        self._push_panel_rows(node_id)

    def _push_panel_rows(self, node_id: str | None = None) -> None:
        rt = self._rt
        if rt is None or getattr(rt, "_stopped", False):
            return
        esp_en = getattr(rt, "is_esphome_enabled", None)
        if callable(esp_en) and not esp_en():
            return
        try:
            rows = self.collect_panel_device_rows(
                excluded=getattr(rt, "excluded", frozenset()),
                lang=str(getattr(rt, "language", "zh") or "zh"),
            )
        except Exception:
            return
        if not rows:
            return
        cache = getattr(rt, "_bridged_ha_cache", None)
        home_ov_fn = getattr(rt, "_home_overrides", None)
        home_ov = home_ov_fn() if callable(home_ov_fn) else {}
        target_did = ""
        if node_id:
            spec = self._manager.get_spec(node_id)
            dinfo = _mgr_device_info(self._manager, node_id)
            mac = ((spec.mac if spec else "") or str(dinfo.get("mac_address") or "")).strip().upper()
            target_did = f"esphome:{mac or node_id}"
        pushed: list[dict[str, Any]] = []
        for row in rows:
            did = str(row.get("did") or "")
            if not did:
                continue
            if home_ov and did in home_ov:
                row["home"] = home_ov[did]
            if isinstance(cache, dict):
                cache[did] = row
            if not row.get("excluded") and (not target_did or did == target_did):
                pushed.append(dict(row))
        subs = getattr(rt, "_panel_subs", None)
        push_fn = getattr(rt, "_push_panel_event", None)
        if not subs or not pushed or not callable(push_fn):
            return
        bump_fn = getattr(rt, "bump_devices_rev", None)
        rev = bump_fn() if callable(bump_fn) else 0
        if len(pushed) == 1:
            item = pushed[0]
            if rev:
                item["_rev"] = rev
            push_fn("device", item)
        else:
            push_fn("devices_delta", {"items": pushed, "_rev": rev})

    def _append_panel_entity(
        self,
        nid: str,
        states: Any,
        ent_rows: list[dict[str, Any]],
        seen_row_eids: set[str],
        node_eids: set[str],
        src: Any,
        *,
        seen_row_uids: set[str] | None = None,
        ent_reg: Any = None,
        key_id: str = "",
        default_platform: str = "",
    ) -> bool:
        raw_eid = str(getattr(src, "entity_id", "") or "")
        uid = str(getattr(src, "unique_id", "") or "").strip()
        plat = str(
            getattr(src, "domain", None)
            or getattr(src, "platform_name", None)
            or default_platform
            or (raw_eid.split(".", 1)[0] if "." in raw_eid else "")
            or "sensor"
        ).lower()
        eid = raw_eid
        if uid and ent_reg is not None and callable(getattr(ent_reg, "async_get_entity_id", None)):
            with contextlib.suppress(Exception):
                reg_eid = str(ent_reg.async_get_entity_id(plat, DOMAIN, uid) or "")
                if reg_eid:
                    eid = reg_eid
        if eid and _ESP_BACKUP_RE.match(eid):
            return False
        if seen_row_uids is not None and uid and uid in seen_row_uids:
            return False
        if eid and eid in seen_row_eids:
            return False
        if seen_row_uids is not None and uid:
            seen_row_uids.add(uid)
        if eid:
            seen_row_eids.add(eid)
            node_eids.add(eid)
        st_obj = states.get(eid) if (states is not None and eid) else None
        attrs = getattr(st_obj, "attributes", None) or {}
        if "." in eid:
            plat = eid.split(".", 1)[0].lower()
        raw_ec = getattr(src, "entity_category", None)
        ec = str(getattr(raw_ec, "value", raw_ec) or "").lower()
        dc = str(
            getattr(src, "device_class", None)
            or getattr(src, "original_device_class", None)
            or attrs.get("device_class")
            or ""
        ).lower()
        raw_name = str(
            getattr(src, "name", None)
            or getattr(src, "original_name", None)
            or attrs.get("friendly_name")
            or key_id
            or eid
        ).strip()
        k_name = str(
            key_id
            or getattr(src, "translation_key", None)
            or (eid.split(".", 1)[1] if "." in eid else "")
            or uid
            or raw_name
        )
        unit = str(
            attrs.get("unit_of_measurement")
            or getattr(src, "native_unit_of_measurement", None)
            or getattr(src, "unit_of_measurement", None)
            or ""
        )
        disabled = getattr(src, "disabled_by", None) is not None
        raw_state = getattr(st_obj, "state", None) if st_obj is not None else None
        avail_hit = st_obj is not None and raw_state not in ("unavailable", "unknown", None)
        cur_val: Any = raw_state
        if raw_state is None and hasattr(src, "_key"):
            cur_val = self._manager.node_state(nid, src._key)
        erow: dict[str, Any] = {
            "key": k_name,
            "entity_id": eid,
            "platform": plat,
            "name": raw_name,
            "device_class": dc,
            "entity_category": ec,
            "unit": unit,
            "disabled": disabled,
            "cur_val": cur_val,
        }
        if raw_state is not None:
            erow["state"] = str(raw_state)
        if plat == "number" and "min" in attrs and "max" in attrs:
            erow["vrange"] = [
                float(attrs["min"]),
                float(attrs["max"]),
                float(attrs.get("step") or 1),
            ]
        ent_rows.append(erow)
        return avail_hit
    def collect_panel_device_rows(
        self,
        existing_rows: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
        *,
        excluded: set[str] | frozenset[str] = frozenset(),
        lang: str = "zh",
    ) -> list[dict[str, Any]]:
        """Collect UniHome-bridged ESPHome nodes formatted as main panel ``设备`` rows."""
        del lang
        specs = [
            spec
            for nid in self._manager.node_ids()
            if (spec := self._manager.get_spec(nid)) is not None
        ]
        if not specs:
            return []

        hass = getattr(self._rt, "hass", None)
        states = getattr(hass, "states", None)
        dev_reg = ent_reg = area_reg = None
        area_map: dict[str, str] = {}
        if hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

                dev_reg = dr.async_get(hass)
                ent_reg = er.async_get(hass)
                area_reg = ar.async_get(hass)
                raw_areas = getattr(area_reg, "areas", None)
                if isinstance(raw_areas, Mapping):
                    area_map = {str(aid): str(getattr(a, "name", "") or "") for aid, a in raw_areas.items()}

        seen_dids = {str(r.get("did") or "") for r in existing_rows if r.get("did")}
        seen_macs = {_clean_hex_mac(r.get("mac")) for r in existing_rows if r.get("mac")}
        seen_eids = {
            str(e.get("entity_id"))
            for r in existing_rows
            for e in (r.get("entities") or ())
            if isinstance(e, Mapping) and e.get("entity_id")
        }

        rows: list[dict[str, Any]] = []
        for spec in specs:
            if self._owned_by_active_official_esphome(spec):
                continue
            nid = spec.node_id
            dinfo = _mgr_device_info(self._manager, nid)
            mac = (spec.mac or str(dinfo.get("mac_address") or "")).strip().upper()
            bt_mac = (getattr(spec, "bt_mac", "") or str(dinfo.get("bluetooth_mac_address") or "")).strip().upper()
            hex_mac = _clean_hex_mac(mac)
            hex_bt_mac = _clean_hex_mac(bt_mac) or _clean_hex_mac(_util.esp32_derived_bt_mac(mac))
            did = f"esphome:{mac or nid}"
            if did in seen_dids or (hex_mac and hex_mac in seen_macs) or (hex_bt_mac and hex_bt_mac in seen_macs):
                continue

            unihome_entry_id = str(getattr(getattr(self._rt, "entry", None), "entry_id", "") or "").strip()
            ha_dev = None
            meta_ha_dev = None
            if dev_reg is not None and (
                callable(getattr(dev_reg, "async_get_devices", None))
                or callable(getattr(dev_reg, "async_get_device", None))
            ):
                for ident in (
                    (DOMAIN, f"esphome:{mac}") if mac else None,
                    (DOMAIN, f"esphome:{nid}"),
                    (DOMAIN, f"esphome:{hex_mac}") if hex_mac else None,
                ):
                    if ident is None:
                        continue
                    ha_dev = _util.get_device(dev_reg, identifiers={ident})
                    if ha_dev is not None:
                        meta_ha_dev = ha_dev
                        break
                if ha_dev is None and len(mac) == 17:
                    with contextlib.suppress(TypeError):
                        cand_dev = _util.get_device(dev_reg, connections={("mac", mac.lower())})
                        if cand_dev is not None:
                            meta_ha_dev = cand_dev
                            if any(
                                dom == DOMAIN
                                for dom, _iv in _util.iter_pairs(getattr(cand_dev, "identifiers", ()) or ())
                            ) or (
                                unihome_entry_id
                                and unihome_entry_id in set(_util.device_config_entry_ids(cand_dev))
                            ):
                                ha_dev = cand_dev

            reg_ents: list[Any] = []
            if ent_reg is not None and ha_dev is not None:
                from homeassistant.helpers import entity_registry as er

                for_dev = getattr(er, "async_entries_for_device", None)
                if callable(for_dev):
                    raw_reg_ents = list(for_dev(ent_reg, ha_dev.id, include_disabled_entities=True))
                else:
                    raw_reg_ents = [
                        e
                        for e in _util.iter_entity_entries(ent_reg)
                        if getattr(e, "device_id", None) == ha_dev.id
                    ]
                reg_ents = [
                    e
                    for e in raw_reg_ents
                    if getattr(e, "platform", None) == DOMAIN
                    or (unihome_entry_id and getattr(e, "config_entry_id", None) == unihome_entry_id)
                ]

            ent_rows: list[dict[str, Any]] = []
            node_eids: set[str] = set()
            seen_row_eids: set[str] = set()
            seen_row_uids: set[str] = set()
            any_avail = False

            for er_ent in reg_ents:
                if self._append_panel_entity(
                    nid,
                    states,
                    ent_rows,
                    seen_row_eids,
                    node_eids,
                    er_ent,
                    seen_row_uids=seen_row_uids,
                    ent_reg=ent_reg,
                ):
                    any_avail = True
            for live_ent in self._entities_by_node.get(nid, ()):
                if self._append_panel_entity(
                    nid,
                    states,
                    ent_rows,
                    seen_row_eids,
                    node_eids,
                    live_ent,
                    seen_row_uids=seen_row_uids,
                    ent_reg=ent_reg,
                    key_id=str(getattr(live_ent, "_attr_suggested_object_id", None) or ""),
                ):
                    any_avail = True
            upd_ent = self._update_entities.get(nid)
            if upd_ent is not None and self._append_panel_entity(
                nid,
                states,
                ent_rows,
                seen_row_eids,
                node_eids,
                upd_ent,
                seen_row_uids=seen_row_uids,
                ent_reg=ent_reg,
                key_id="firmware_update",
                default_platform="update",
            ):
                any_avail = True

            if node_eids and (node_eids & seen_eids):
                continue

            user_name = str(getattr(meta_ha_dev, "name_by_user", None) or "").strip() if meta_ha_dev is not None else ""
            disp_name = (
                user_name
                or str(dinfo.get("friendly_name") or "").strip()
                or spec.friendly_name
                or spec.name
                or nid
            )
            area_id = str(getattr(meta_ha_dev, "area_id", "") or "") if meta_ha_dev is not None else ""
            area_obj = (
                area_reg.async_get_area(area_id)
                if (area_id and area_id not in area_map and area_reg is not None and callable(getattr(area_reg, "async_get_area", None)))
                else None
            )
            room = (
                area_map.get(area_id)
                or (str(area_obj.name) if area_obj is not None else "")
                or str(dinfo.get("suggested_area") or "").strip()
            )
            model = str(dinfo.get("model") or spec.project or "ESPHome Node")

            aq_metrics: set[str] = set()
            has_hvac_ctl = False
            prim_co2: dict[str, Any] | None = None
            prim_pm25: dict[str, Any] | None = None
            prim_sens: dict[str, Any] | None = None
            for erow in ent_rows:
                pl = erow["platform"]
                if pl in ("climate", "fan", "humidifier", "water_heater", "vacuum", "lock") and erow["entity_category"] not in ("config", "diagnostic"):
                    has_hvac_ctl = True
                if pl == "sensor":
                    txt = f"{erow['key']} {erow['entity_id']} {erow['name']} {erow['device_class']}".lower()
                    has_co2 = "carbon_dioxide" in txt or bool(_CO2_RE.search(txt))
                    has_pm25 = "pm25" in txt or "pm2_5" in txt or "pm2.5" in txt
                    if has_co2:
                        aq_metrics.add("co2")
                        if prim_co2 is None:
                            prim_co2 = erow
                    if has_pm25:
                        aq_metrics.add("pm25")
                        if prim_pm25 is None:
                            prim_pm25 = erow
                    if "pm10" in txt:
                        aq_metrics.add("pm10")
                    if "pm1" in txt or "pm1_0" in txt:
                        aq_metrics.add("pm1")
                    if "tvoc" in txt or "volatile_organic" in txt:
                        aq_metrics.add("tvoc")
                    if prim_sens is None and not erow["disabled"]:
                        prim_sens = erow

            is_aq = (not has_hvac_ctl) and (
                len(aq_metrics) >= 2
                or bool(_AQ_MODEL_RE.search(f"{model} {disp_name}"))
            )
            dev_type = "sensor"
            if is_aq:
                dev_type = "sensor"
                category = "air_monitor"
                prim = prim_co2 or prim_pm25 or prim_sens
                if prim is not None:
                    prim["primary"] = True
            else:
                ctl_cands = [
                    e
                    for e in ent_rows
                    if e["platform"] in (*_MAJOR_CTL_PLATFORMS, "light", "switch")
                    and e["entity_category"] not in ("config", "diagnostic")
                    and not e["disabled"]
                ]
                major_ctl = next((e for e in ctl_cands if e["platform"] in _MAJOR_CTL_PLATFORMS), None)
                real_relays = [
                    e
                    for e in ctl_cands
                    if e["platform"] == "switch" and not _AUX_SWITCH_RE.search(f"{e['key']} {e['name']}")
                ]
                real_lights = [
                    e
                    for e in ctl_cands
                    if e["platform"] == "light" and not _AUX_LIGHT_RE.search(f"{e['key']} {e['name']}")
                ]
                is_plug = bool(_PLUG_HINT_RE.search(f"{disp_name} {model} {nid}"))
                if major_ctl is not None:
                    dev_type = major_ctl["platform"]
                    major_ctl["primary"] = True
                elif is_plug and real_relays:
                    dev_type = "plug"
                    for r in real_relays:
                        r["primary"] = True
                elif real_lights:
                    dev_type = "light"
                    real_lights[0]["primary"] = True
                elif real_relays:
                    dev_type = "plug" if is_plug else "switch"
                    for r in real_relays:
                        r["primary"] = True
                elif ctl_cands:
                    first_ctl = ctl_cands[0]
                    dev_type = "plug" if (is_plug and first_ctl["platform"] == "switch") else first_ctl["platform"]
                    first_ctl["primary"] = True
                else:
                    sens0 = next(
                        (e for e in ent_rows if e["entity_category"] not in ("config", "diagnostic") and not e["disabled"]),
                        None,
                    )
                    if sens0 is not None:
                        dev_type = sens0["platform"]
                        sens0["primary"] = True
                category = dev_type

            connected = (
                bool(self._manager.is_connected(nid))
                if callable(getattr(self._manager, "is_connected", None))
                else self.is_node_connected(nid)
            )
            online = bool(connected or any_avail)
            seen_dids.add(did)
            if hex_mac:
                seen_macs.add(hex_mac)
            if hex_bt_mac:
                seen_macs.add(hex_bt_mac)
            seen_eids |= node_eids
            rows.append(
                {
                    "did": did,
                    "name": disp_name,
                    "room": room,
                    "home": "",
                    "model": model,
                    "model_name": str(getattr(meta_ha_dev, "manufacturer", None) or dinfo.get("manufacturer") or ""),
                    "fw_version": str(dinfo.get("esphome_version") or ""),
                    "type": dev_type,
                    "category": category,
                    "online": online,
                    "local": True,
                    "protocol": "esphome",
                    "path": "esphome",
                    "kind": "esphome",
                    "ip": spec.host,
                    "mac": mac,
                    "excluded": did in excluded,
                    "entities": ent_rows,
                    "paths": [{"name": "esphome", "kind": "esphome", "available": online, "routable": True}],
                }
            )
        return rows
    def close(self) -> None:
        unsub_state = getattr(self, "_unsub_state", None)
        self._unsub_state = None
        if callable(unsub_state):
            unsub_state()
        unsub_node = getattr(self, "_unsub_node", None)
        self._unsub_node = None
        if callable(unsub_node):
            unsub_node()
        unsub_ce = getattr(self, "_unsub_entry_changed", None)
        self._unsub_entry_changed = None
        if callable(unsub_ce):
            unsub_ce()
        rtask = getattr(self, "_reclaim_task", None)
        self._reclaim_task = None
        if rtask is not None and not rtask.done():
            rtask.cancel()
        for task in list(getattr(self, "_handover_tasks", {}).values()):
            if task is not None and not task.done():
                task.cancel()
        if hasattr(self, "_handover_tasks"):
            self._handover_tasks.clear()
        for task in list(getattr(self, "_bg_tasks", ())):
            if task is not None and not task.done():
                task.cancel()
        if hasattr(self, "_bg_tasks"):
            self._bg_tasks.clear()
        for node_ents in self._entities_by_node.values():
            for ent in node_ents:
                cancel_fn = getattr(ent, "_cancel_coalesce", None)
                if callable(cancel_fn):
                    cancel_fn()
        self._device_info_cache.clear()
        self._adders.clear()
        self._added_uids.clear()
        self._entities_by_key.clear()
        self._entities_by_node.clear()
        self._update_entities.clear()
        self._cleaned_dup_nodes.clear()


async def async_setup_esphome_entities(
    hass: Any,
    entry: Any,
    async_add_entities: Callable[[list[Entity]], None],
    domain: str,
) -> None:
    """Hook called by each HA platform's `async_setup_entry` to bridge ESPHome."""
    entry_id = getattr(entry, "entry_id", None)
    if hass is None or not entry_id:
        return
    rt = getattr(entry, "runtime_data", None) or (getattr(hass, "data", None) or {}).get(DOMAIN, {}).get(entry_id)
    if hasattr(rt, "is_esphome_enabled") and not rt.is_esphome_enabled():
        return
    bridge = getattr(rt, "esphome_bridge", None)
    if bridge is not None:
        bridge.register_platform(domain, async_add_entities)
