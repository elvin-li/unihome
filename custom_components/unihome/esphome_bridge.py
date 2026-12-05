"""HA entity & device bridge for persistent UniHome ESPHome nodes."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from typing import Any

from homeassistant.components import button as ha_button
from homeassistant.components import number as ha_number
from homeassistant.components import switch as ha_switch
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from unihome.platforms.esphome import (
    EspHomeManager,
    get_esphome_versions,
    is_fake_ip,
    merge_esphome_specs,
    ota_update_node,
)

from . import _util
from .const import DOMAIN

_ESP_BACKUP_RE = re.compile(r"^(.+?)_esphome_backup(?:_\d+)?$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_NON_HEX_RE = re.compile(r"[^0-9a-f]")
_SPACE_SEP_RE = re.compile(r"[\s_\-]+")
_LEGACY_SUBDEV_TAIL_RE = re.compile(r"@\d+$")

__all__ = [
    "EspHomeHaBridge",
    "UniHomeEspBinarySensor",
    "UniHomeEspButton",
    "UniHomeEspLight",
    "UniHomeEspNumber",
    "UniHomeEspSelect",
    "UniHomeEspSensor",
    "UniHomeEspSwitch",
    "UniHomeEspUpdate",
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
}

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
    """Return ``(ha_domain, esp_kind)`` for an aioesphomeapi EntityInfo object."""
    return _INFO_KIND_MAP.get(type(info).__name__)


def esphome_unique_id(mac: str, esp_kind: str, name_or_obj: str) -> str:
    """Return canonical HA entity unique_id matching migrated ESPHome entities."""
    clean_mac = str(mac or "").strip().upper()
    return f"esphome:{clean_mac}:{esp_kind}:{name_or_obj}"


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
    if raw is None or raw == 0:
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
    if not mireds or mireds <= 0:
        return None
    return max(1, int(round(1_000_000.0 / float(mireds))))


def _kelvin_to_mireds(kelvin: float | None) -> float | None:
    if not kelvin or kelvin <= 0:
        return None
    return round(1_000_000.0 / float(kelvin), 2)


class _UniHomeEspEntity(Entity):
    """Base mixin shared by all bridged ESPHome HA entities."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        bridge: EspHomeHaBridge,
        node_id: str,
        mac: str,
        info: Any,
        esp_kind: str,
    ) -> None:
        self._bridge = bridge
        self._node_id = node_id
        self._mac = mac.upper()
        self._info = info
        self._key = int(info.key)
        self._esp_kind = esp_kind
        self._object_id = str(getattr(info, "object_id", "") or "").strip()
        self._attr_name = str(getattr(info, "name", "") or f"{esp_kind}_{self._key}")
        if self._object_id:
            self._attr_suggested_object_id = self._object_id
        self._attr_unique_id = esphome_unique_id(self._mac, esp_kind, self._attr_name)
        icon = str(getattr(info, "icon", "") or "").strip()
        if icon:
            self._attr_icon = icon
        self._attr_entity_category = _coerce_entity_category(getattr(info, "entity_category", None))
        self._attr_entity_registry_enabled_default = not bool(
            getattr(info, "disabled_by_default", False)
        )

    @property
    def device_info(self) -> DeviceInfo:
        return self._bridge.build_device_info(self._node_id, self._mac)

    def _raw_state(self) -> Any:
        return self._bridge.manager.raw_states(self._node_id).get(self._key)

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
        if st is not None and bool(getattr(st, "missing_state", False)):
            return False
        return True

    def notify_state(self) -> None:
        if self.hass is not None:
            self.async_write_ha_state()


class UniHomeEspSensor(_UniHomeEspEntity, SensorEntity):
    """Bridged ESPHome numeric or text sensor."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        is_text = esp_kind == "text_sensor"
        self._is_text = is_text
        self._attr_device_class = _coerce_enum(SensorDeviceClass, getattr(info, "device_class", None))
        if not is_text:
            unit = str(getattr(info, "unit_of_measurement", "") or "").strip()
            self._attr_native_unit_of_measurement = unit or None
            dec = getattr(info, "accuracy_decimals", None)
            if isinstance(dec, int) and not isinstance(dec, bool) and 0 <= dec <= 6:
                self._attr_suggested_display_precision = dec
            sc = getattr(info, "state_class", None)
            if isinstance(sc, int) and sc in _STATE_CLASS_INT_MAP:
                self._attr_state_class = _coerce_enum(SensorStateClass, _STATE_CLASS_INT_MAP[sc])
            elif sc not in (None, 0, ""):
                self._attr_state_class = _coerce_enum(SensorStateClass, str(getattr(sc, "name", sc)))
            self._attr_force_update = bool(getattr(info, "force_update", False))

    @property
    def native_value(self) -> Any:
        val = self._valid_state()
        if val is None:
            return None
        if isinstance(val, float):
            if math.isnan(val):
                return None
            dec = getattr(self._info, "accuracy_decimals", None)
            if isinstance(dec, int) and not isinstance(dec, bool) and 0 <= dec <= 6:
                return round(val, dec)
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

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_device_class = _coerce_enum(BinarySensorDeviceClass, getattr(info, "device_class", None))

    @property
    def is_on(self) -> bool | None:
        val = self._valid_state()
        return None if val is None else bool(val)


class UniHomeEspSwitch(_UniHomeEspEntity, SwitchEntity):
    """Bridged ESPHome switch."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        dc_cls = getattr(ha_switch, "SwitchDeviceClass", None)
        self._attr_device_class = _coerce_enum(dc_cls, getattr(info, "device_class", None))
        self._attr_assumed_state = bool(getattr(info, "assumed_state", False))

    @property
    def is_on(self) -> bool | None:
        val = self._valid_state()
        return None if val is None else bool(val)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_switch(self._node_id, self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_switch(self._node_id, self._key, False)


class UniHomeEspNumber(_UniHomeEspEntity, NumberEntity):
    """Bridged ESPHome number entity."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_native_min_value = float(getattr(info, "min_value", 0.0) or 0.0)
        max_v = getattr(info, "max_value", 100.0)
        self._attr_native_max_value = float(100.0 if max_v is None else max_v)
        step = float(getattr(info, "step", 1.0) or 1.0)
        self._attr_native_step = step if step > 0 else 1.0
        unit = str(getattr(info, "unit_of_measurement", "") or "").strip()
        self._attr_native_unit_of_measurement = unit or None
        dc_cls = getattr(ha_number, "NumberDeviceClass", None)
        self._attr_device_class = _coerce_enum(dc_cls, getattr(info, "device_class", None))
        raw_mode = getattr(info, "mode", 0)
        if isinstance(raw_mode, int):
            self._attr_mode = _NUMBER_MODE_INT_MAP.get(raw_mode, NumberMode.AUTO)
        else:
            self._attr_mode = _coerce_enum(NumberMode, str(getattr(raw_mode, "name", raw_mode))) or NumberMode.AUTO

    @property
    def native_value(self) -> float | None:
        val = self._valid_state()
        if val is None:
            return None
        fval = float(val)
        return None if math.isnan(fval) else fval

    async def async_set_native_value(self, value: float) -> None:
        await self._bridge.manager.send_number(self._node_id, self._key, float(value))


class UniHomeEspButton(_UniHomeEspEntity, ButtonEntity):
    """Bridged ESPHome button entity."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        dc_cls = getattr(ha_button, "ButtonDeviceClass", None)
        self._attr_device_class = _coerce_enum(dc_cls, getattr(info, "device_class", None))

    @property
    def available(self) -> bool:
        return self._bridge.is_node_connected(self._node_id)

    async def async_press(self) -> None:
        await self._bridge.manager.send_button(self._node_id, self._key)


class UniHomeEspSelect(_UniHomeEspEntity, SelectEntity):
    """Bridged ESPHome select entity."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        self._attr_options = [str(o) for o in (getattr(info, "options", None) or [])]

    @property
    def current_option(self) -> str | None:
        val = self._valid_state()
        return None if val is None else str(val)

    async def async_select_option(self, option: str) -> None:
        await self._bridge.manager.send_select(self._node_id, self._key, option)


class UniHomeEspLight(_UniHomeEspEntity, LightEntity):
    """Bridged ESPHome light entity."""

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str, info: Any, esp_kind: str) -> None:
        super().__init__(bridge, node_id, mac, info, esp_kind)
        modes = self._map_color_modes(getattr(info, "supported_color_modes", None) or [])
        self._attr_supported_color_modes = modes
        effects = [str(e) for e in (getattr(info, "effects", None) or []) if str(e)]
        self._attr_effect_list = effects or None
        if effects:
            self._attr_supported_features = LightEntityFeature.EFFECT
        min_k = _mireds_to_kelvin(getattr(info, "max_mireds", None))
        max_k = _mireds_to_kelvin(getattr(info, "min_mireds", None))
        if min_k:
            self._attr_min_color_temp_kelvin = min_k
        if max_k:
            self._attr_max_color_temp_kelvin = max_k

    @classmethod
    def _map_color_modes(cls, raw_modes: list[Any]) -> set[ColorMode]:
        out: set[ColorMode] = set()
        for m in raw_modes:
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
        val = int(m) if isinstance(m, int) else -1
        name = str(getattr(m, "name", m) or "").upper()
        if val in (35, 39, 47, 51) or "RGB" in name:
            return ColorMode.RGB
        if val in (11, 19) or "COLOR_TEMP" in name:
            return ColorMode.COLOR_TEMP
        if val == 7 or name == "WHITE":
            return ColorMode.WHITE
        if val in (2, 3) or "BRIGHTNESS" in name:
            return ColorMode.BRIGHTNESS
        if val == 1 or "ON_OFF" in name or "ONOFF" in name:
            return ColorMode.ONOFF
        return None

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
    def is_on(self) -> bool | None:
        st = self._raw_state()
        if st is None:
            return None
        val = getattr(st, "state", None)
        return None if val is None else bool(val)

    @property
    def brightness(self) -> int | None:
        if self._attr_supported_color_modes == {ColorMode.ONOFF}:
            return None
        st = self._raw_state()
        b = getattr(st, "brightness", None) if st is not None else None
        if b is None or (isinstance(b, float) and math.isnan(b)):
            return None
        return max(0, min(255, int(round(float(b) * 255.0))))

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
        return (
            max(0, min(255, int(round(float(r) * 255.0)))),
            max(0, min(255, int(round(float(g) * 255.0)))),
            max(0, min(255, int(round(float(b) * 255.0)))),
        )

    @property
    def color_temp_kelvin(self) -> int | None:
        st = self._raw_state()
        ct = getattr(st, "color_temperature", None) if st is not None else None
        return _mireds_to_kelvin(ct)

    @property
    def effect(self) -> str | None:
        st = self._raw_state()
        eff = getattr(st, "effect", None) if st is not None else None
        return str(eff) if eff else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        cmd: dict[str, Any] = {"state": True}
        if ATTR_BRIGHTNESS in kwargs:
            cmd["brightness"] = max(0.0, min(1.0, float(kwargs[ATTR_BRIGHTNESS]) / 255.0))
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            cmd["rgb"] = (float(r) / 255.0, float(g) / 255.0, float(b) / 255.0)
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            mireds = _kelvin_to_mireds(kwargs[ATTR_COLOR_TEMP_KELVIN])
            if mireds is not None:
                cmd["color_temperature"] = mireds
        if ATTR_EFFECT in kwargs:
            cmd["effect"] = str(kwargs[ATTR_EFFECT])
        await self._bridge.manager.send_light(self._node_id, self._key, **cmd)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._bridge.manager.send_light(self._node_id, self._key, state=False)


class UniHomeEspUpdate(UpdateEntity):
    """Firmware OTA update entity for an ESPHome node."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_name = "Firmware"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, bridge: EspHomeHaBridge, node_id: str, mac: str) -> None:
        self._bridge = bridge
        self._node_id = node_id
        self._mac = mac.upper()
        self._attr_unique_id = esphome_unique_id(self._mac, "update", "firmware")
        self._attr_in_progress = False

    @property
    def device_info(self) -> DeviceInfo:
        return self._bridge.build_device_info(self._node_id, self._mac)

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
        dinfo = self._bridge.manager.device_info(self._node_id)
        ver = str(dinfo.get("esphome_version") or "").strip()
        return ver or None

    @property
    def latest_version(self) -> str | None:
        cli_ver = str(self._bridge.latest_cli_version or "").strip()
        return cli_ver or self.installed_version

    def notify_state(self) -> None:
        if self.hass is None:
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
}


def _norm_esp_token(raw: str) -> str:
    return _NON_ALNUM_RE.sub("_", str(raw or "").strip().lower()).strip("_")


def _clean_hex_mac(raw: str) -> str:
    return _NON_HEX_RE.sub("", str(raw or "").lower())


def _norm_esp_name(raw: str) -> str:
    return _SPACE_SEP_RE.sub("_", str(raw or "").strip().lower()).strip("_")


def _official_esphome_tail_variants(unique_id: str, esp_kind: str) -> set[str]:
    uid = str(unique_id or "").strip()
    if not uid:
        return set()
    kind_low = str(esp_kind or "").strip().lower()
    out: set[str] = set()
    parts = uid.split("/")
    if len(parts) >= 4 and parts[2].strip().lower() == kind_low:
        raw_tail = "/".join(parts[3:])
        for fn in (_norm_esp_name, _norm_esp_token):
            tok = fn(raw_tail)
            if tok:
                out.add(tok)
    marker = f"-{kind_low}-"
    low = uid.lower()
    idx = low.find(marker)
    if idx >= 0:
        raw_tail = _LEGACY_SUBDEV_TAIL_RE.sub("", uid[idx + len(marker) :])
        for fn in (_norm_esp_name, _norm_esp_token):
            tok = fn(raw_tail)
            if tok:
                out.add(tok)
    else:
        idx2 = low.find(kind_low)
        if idx2 > 0:
            raw_tail = _LEGACY_SUBDEV_TAIL_RE.sub("", uid[idx2 + len(kind_low) :])
            for fn in (_norm_esp_name, _norm_esp_token):
                tok = fn(raw_tail)
                if tok:
                    out.add(tok)
    return out


def _official_esphome_unique_tail(unique_id: str, esp_kind: str) -> str:
    variants = _official_esphome_tail_variants(unique_id, esp_kind)
    return next(iter(sorted(variants)), "")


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


def _collect_official_esphome_entries(
    hass: Any, ent_reg: Any, mac: str, spec: Any, *, disabled_only: bool
) -> list[Any]:
    ha_entry_id = str(getattr(spec, "ha_entry_id", "") or "").strip() if spec is not None else ""
    spec_host = str(getattr(spec, "host", "") or "").strip() if spec is not None else ""
    hex_mac = _clean_hex_mac(mac)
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
            if not eid:
                continue
            edata = getattr(entry, "data", None) or {}
            ehost = str(edata.get("host") or "").strip() if isinstance(edata, dict) else ""
            euid_hex = _clean_hex_mac(str(getattr(entry, "unique_id", "") or ""))
            if (spec_host and ehost and ehost == spec_host) or (hex_mac and euid_hex and euid_hex == hex_mac):
                matched_entry_ids.add(eid)
    dev_ids: set[str] = set()
    if hex_mac:
        try:
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(hass)
            for dev in _util.iter_device_entries(dev_reg):
                conns = getattr(dev, "connections", None) or ()
                idents = getattr(dev, "identifiers", None) or ()
                mac_hit = any(
                    isinstance(c, (tuple, list)) and len(c) >= 2 and c[0] == "mac" and _clean_hex_mac(str(c[1])) == hex_mac
                    for c in conns
                )
                ident_hit = any(
                    isinstance(i, (tuple, list)) and len(i) >= 2 and i[0] == "esphome" and _clean_hex_mac(str(i[1])) == hex_mac
                    for i in idents
                )
                entry_hit = bool(matched_entry_ids and set(_util.device_config_entry_ids(dev)) & matched_entry_ids)
                if mac_hit or ident_hit or entry_hit:
                    did = getattr(dev, "id", None)
                    if did:
                        dev_ids.add(did)
        except Exception:
            pass
    out: list[Any] = []
    for ent in _util.iter_entity_entries(ent_reg):
        if getattr(ent, "platform", None) != "esphome":
            continue
        if disabled_only and getattr(ent, "disabled_by", None) is None:
            continue
        match_entry = bool(matched_entry_ids and getattr(ent, "config_entry_id", None) in matched_entry_ids)
        match_dev = bool(dev_ids and getattr(ent, "device_id", None) in dev_ids)
        if match_entry or match_dev:
            out.append(ent)
    return out


class EspHomeHaBridge:
    """Connect `EspHomeManager` state streams to dynamic Home Assistant entities."""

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
        self._unsub_state = self._manager.add_state_listener(self._on_state_frame)
        self._unsub_node = self._manager.add_node_listener(self._on_node_state)
        self._unsub_entry_changed = self._subscribe_entry_changed()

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
        edata = getattr(entry, "data", None) or {}
        ehost = str(edata.get("host") or "").strip() if isinstance(edata, dict) else ""
        euid_hex = _clean_hex_mac(str(getattr(entry, "unique_id", "") or ""))
        for node_id in self._manager.node_ids():
            spec = self._manager.get_spec(node_id)
            if spec is None:
                continue
            dinfo = self._manager.device_info(node_id)
            spec_hex = _clean_hex_mac(spec.mac or str(dinfo.get("mac_address") or ""))
            matched = (
                str(getattr(spec, "ha_entry_id", "") or "").strip() == eid
                or (ehost and getattr(spec, "host", "") == ehost)
                or (euid_hex and spec_hex and euid_hex == spec_hex)
            )
            if matched:
                if not getattr(spec, "ha_entry_id", ""):
                    spec.ha_entry_id = eid
                self._cleaned_dup_nodes.discard(node_id)
                if not self._owned_by_active_official_esphome(spec):
                    self.sync_node_entities(node_id)
                    hass = getattr(self._rt, "hass", None)
                    create_task = getattr(hass, "async_create_task", None) if hass is not None else None
                    start_p = getattr(self._manager, "start_persistent", None)
                    if (
                        not self.is_node_connected(node_id)
                        and getattr(self._manager, "persistent", False)
                        and callable(create_task)
                        and callable(start_p)
                    ):
                        create_task(start_p())
                else:
                    self._cleanup_stale_duplicate_entities(node_id, spec)

    @property
    def manager(self) -> EspHomeManager:
        return self._manager

    @property
    def latest_cli_version(self) -> str:
        return self._latest_cli_version

    def is_node_connected(self, node_id: str) -> bool:
        try:
            snap = self._manager.snapshot_node(node_id)
            return bool(snap.get("connected"))
        except KeyError:
            return False

    def build_device_info(self, node_id: str, mac: str) -> DeviceInfo:
        spec = self._manager.get_spec(node_id)
        dinfo = self._manager.device_info(node_id)
        clean_mac = (mac or (spec.mac if spec else "") or str(dinfo.get("mac_address") or "")).strip().upper()
        name = (
            str(dinfo.get("friendly_name") or "").strip()
            or (spec.friendly_name if spec else "")
            or (spec.name if spec else node_id)
        )
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"esphome:{clean_mac}" if clean_mac else f"esphome:{node_id}")},
            "name": name,
            "manufacturer": str(dinfo.get("manufacturer") or "Espressif / ESPHome"),
            "model": str(dinfo.get("model") or (spec.project if spec else "") or "ESPHome Node"),
        }
        if len(clean_mac) == 17 and clean_mac.count(":") == 5:
            kw["connections"] = {("mac", clean_mac.lower())}
        sw = str(dinfo.get("esphome_version") or "").strip()
        if sw:
            kw["sw_version"] = sw
        if spec is not None and spec.host and not is_fake_ip(spec.host):
            kw["configuration_url"] = f"http://{spec.host}"
        if dinfo.get("suggested_area"):
            kw["suggested_area"] = str(dinfo["suggested_area"])
        return DeviceInfo(**kw)

    async def async_refresh_versions(self, force: bool = False) -> None:
        if hasattr(self._rt, "is_esphome_enabled") and not self._rt.is_esphome_enabled():
            return
        try:
            vers = await get_esphome_versions(force=force)
            self._latest_cli_version = str(vers.get("cli_version") or "")
            for ent in self._update_entities.values():
                ent.notify_state()
        except Exception as err:
            _LOG.debug("ESPHome version check failed: %s", err)

    def register_platform(self, domain: str, async_add_entities: Callable[[list[Entity]], None]) -> None:
        """Register an entity adder for *domain* and flush any already-known nodes."""
        self._adders[domain] = async_add_entities
        for node_id in self._manager.node_ids():
            self.sync_node_entities(node_id, only_domain=domain)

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
        ce = getattr(getattr(rt, "hass", None), "config_entries", None)
        if ce is None:
            return False
        entry = None
        get_fn = getattr(ce, "async_get_entry", None)
        if callable(get_fn):
            entry = get_fn(ha_entry_id)
        if entry is None:
            entries_fn = getattr(ce, "async_entries", None)
            if callable(entries_fn):
                for cand in entries_fn("esphome") or ():
                    if getattr(cand, "entry_id", None) == ha_entry_id:
                        entry = cand
                        break
        if entry is None:
            return False
        return getattr(entry, "disabled_by", None) is None and getattr(entry, "source", None) != "ignore"


    def _cleanup_stale_duplicate_entities(self, node_id: str, spec: Any) -> int:
        """Remove stale UniHome-owned ``esphome:{MAC}:*`` entities and restore backed-up official IDs."""
        if node_id in self._cleaned_dup_nodes:
            return 0
        self._cleaned_dup_nodes.add(node_id)
        hass = getattr(self._rt, "hass", None)
        if hass is None:
            return 0
        dinfo = self._manager.device_info(node_id)
        mac = ((spec.mac if spec else "") or str(dinfo.get("mac_address") or "")).strip().upper()
        if not mac:
            return 0
        unihome_entry_id = str(getattr(getattr(self._rt, "entry", None), "entry_id", "") or "").strip()
        try:
            from homeassistant.helpers import device_registry as dr, entity_registry as er

            ent_reg = er.async_get(hass)
        except Exception:
            return 0

        prefix = f"ESPHOME:{mac}:"
        removed = 0
        for ent in list(_util.iter_entity_entries(ent_reg)):
            uid = str(getattr(ent, "unique_id", "") or "").upper()
            if not uid.startswith(prefix):
                continue
            if getattr(ent, "platform", None) == DOMAIN or (
                unihome_entry_id and getattr(ent, "config_entry_id", None) == unihome_entry_id
            ):
                try:
                    ent_reg.async_remove(ent.entity_id)
                    removed += 1
                except Exception:
                    pass

        upd_fn = getattr(ent_reg, "async_update_entity", None)
        if callable(upd_fn):
            for ent in _collect_official_esphome_entries(hass, ent_reg, mac, spec, disabled_only=False):
                m = _ESP_BACKUP_RE.match(str(getattr(ent, "entity_id", "") or ""))
                if not m:
                    continue
                orig_eid = m.group(1)
                if _util.get_entity_entry(ent_reg, orig_eid) is None:
                    try:
                        upd_fn(ent.entity_id, new_entity_id=orig_eid)
                    except Exception:
                        pass

        if removed > 0:
            try:
                dev_reg = dr.async_get(hass)
                target_ident = (DOMAIN, f"esphome:{mac}")
                for dev in list(_util.iter_device_entries(dev_reg)):
                    if target_ident not in (getattr(dev, "identifiers", None) or ()):
                        continue
                    cfg_entries = set(_util.device_config_entry_ids(dev))
                    if cfg_entries and (not unihome_entry_id or cfg_entries != {unihome_entry_id}):
                        continue
                    rem_ents = er.async_entries_for_device(ent_reg, dev.id, include_disabled_entities=True)
                    if not rem_ents:
                        dev_reg.async_remove_device(dev.id)
            except Exception:
                pass
        return removed

    def _adopt_disabled_official_esphome_entities(
        self,
        node_id: str,
        mac: str,
        spec: Any,
        pending: list[tuple[str, str, Any, Entity | None]],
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
        disabled = _collect_official_esphome_entries(hass, ent_reg, mac, spec, disabled_only=True)
        if not disabled:
            return 0

        by_uid: dict[tuple[str, str], Any] = {}
        by_tail: dict[tuple[str, str, str], list[Any]] = {}
        by_name: dict[tuple[str, str], list[Any]] = {}
        for old in disabled:
            eid = str(getattr(old, "entity_id", "") or "")
            dom, _, _obj = eid.partition(".")
            if not dom:
                continue
            uid = str(getattr(old, "unique_id", "") or "")
            if uid:
                by_uid[(dom, uid.lower())] = old
            for kind_guess in ("sensor", "binary_sensor", "switch", "number", "button", "light", "select", "text_sensor"):
                for tail in _official_esphome_tail_variants(uid, kind_guess):
                    by_tail.setdefault((dom, kind_guess, tail), []).append(old)
            oname = _norm_esp_name(str(getattr(old, "original_name", "") or ""))
            if oname:
                by_name.setdefault((dom, oname), []).append(old)

        hex_mac = _clean_hex_mac(mac)
        colon_mac = ":".join(hex_mac[i : i + 2] for i in range(0, 12, 2)) if len(hex_mac) == 12 else ""
        mac_variants = [m for m in dict.fromkeys((hex_mac, colon_mac, str(mac or "").strip().lower())) if m]
        node_slug = _norm_esp_token(
            str(getattr(spec, "name", "") or getattr(spec, "friendly_name", "") or node_id)
        )
        claimed: set[str] = set()
        adopted = 0
        entry = getattr(self._rt, "entry", None)

        for domain, esp_kind, info, ent in pending:
            info_name = str(getattr(info, "name", "") or "")
            info_obj = str(getattr(info, "object_id", "") or "")
            sub_dev_id = getattr(info, "device_id", 0) or 0
            uid = (
                getattr(ent, "unique_id", None)
                if ent is not None
                else esphome_unique_id(mac, esp_kind, info_name or f"{esp_kind}_{int(getattr(info, 'key', 0) or 0)}")
            )
            if not uid:
                continue
            existing_eid = get_eid(domain, DOMAIN, uid) if callable(get_eid) else None
            obj_tok = _norm_esp_token(info_obj)
            name_tok = _norm_esp_name(info_name)
            name_ascii = _norm_esp_token(info_name)

            cand: Any = None
            for m_fmt in mac_variants:
                for cand_uid in (
                    f"{m_fmt}/{sub_dev_id}/{esp_kind}/{info_name}".lower() if info_name else "",
                    f"{m_fmt}-{esp_kind}-{info_name}".lower() if info_name else "",
                    f"{m_fmt}-{esp_kind}-{info_obj}".lower() if info_obj else "",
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
            if cand is None and obj_tok:
                cands = [
                    old
                    for old in disabled
                    if old.entity_id not in claimed
                    and old.entity_id.startswith(f"{domain}.")
                    and (
                        old.entity_id.split(".", 1)[1] == obj_tok
                        or (node_slug and old.entity_id.split(".", 1)[1] == f"{node_slug}_{obj_tok}")
                    )
                ]
                if len(cands) == 1:
                    cand = cands[0]
            if cand is None and name_tok:
                cands = [old for old in by_name.get((domain, name_tok), ()) if old.entity_id not in claimed]
                if len(cands) == 1:
                    cand = cands[0]
            if cand is None:
                continue

            old_eid = str(cand.entity_id)
            if _ESP_BACKUP_RE.match(old_eid):
                continue
            if existing_eid == old_eid:
                claimed.add(old_eid)
                continue
            parked_id = _next_esphome_backup_id(ent_reg, old_eid)
            claimed.add(old_eid)
            try:
                upd_fn(old_eid, new_entity_id=parked_id)
                meta_kw: dict[str, Any] = {}
                if existing_eid is not None:
                    cur_eid = str(existing_eid)
                    existing_entry = _util.get_entity_entry(ent_reg, cur_eid)
                    meta_kw["new_entity_id"] = old_eid
                else:
                    old_obj = old_eid.split(".", 1)[1]
                    reg_kw: dict[str, Any] = {
                        "suggested_object_id": old_obj,
                        "original_name": getattr(ent, "name", None) if ent is not None else info_name,
                    }
                    if entry is not None:
                        reg_kw["config_entry"] = entry
                    created = get_or_create(domain, DOMAIN, uid, **reg_kw)
                    cur_eid = str(getattr(created, "entity_id", "") or "")
                    existing_entry = created
                    if cur_eid and cur_eid != old_eid:
                        meta_kw["new_entity_id"] = old_eid
                for fld in ("name", "icon", "area_id"):
                    val = getattr(cand, fld, None)
                    cur_val = getattr(existing_entry, fld, None) if existing_entry is not None else None
                    if val and not cur_val:
                        meta_kw[fld] = val
                for fld in ("aliases", "labels"):
                    val = getattr(cand, fld, None)
                    cur_val = getattr(existing_entry, fld, None) if existing_entry is not None else None
                    if val and not cur_val:
                        meta_kw[fld] = set(val)
                if meta_kw and cur_eid:
                    upd_fn(cur_eid, **meta_kw)
                if ent is not None and getattr(ent, "hass", None) is None:
                    ent.entity_id = old_eid
                adopted += 1
            except Exception as err:
                _LOG.debug("Failed to adopt official ESPHome entity %s: %s", old_eid, err)
        return adopted

    def sync_node_entities(self, node_id: str, *, only_domain: str | None = None) -> int:
        """Create and register any newly discovered HA entities for *node_id*."""
        spec = self._manager.get_spec(node_id)
        if self._owned_by_active_official_esphome(spec):
            self._cleanup_stale_duplicate_entities(node_id, spec)
            return 0
        dinfo = self._manager.device_info(node_id)
        mac = (
            (spec.mac if spec else "")
            or str(dinfo.get("mac_address") or "")
            or node_id
        ).strip().upper()

        to_add: dict[str, list[Entity]] = {}
        pending_adopt: list[tuple[str, str, Any, Entity | None]] = []

        snap: dict[str, Any] = {}
        try:
            snap = self._manager.snapshot_node(node_id)
        except (KeyError, AttributeError):
            snap = {}
        has_mac = bool(snap.get("mac")) if "mac" in snap else True

        if has_mac and only_domain in (None, "update") and "update" in self._adders and node_id not in self._update_entities:
            upd = UniHomeEspUpdate(self, node_id, mac)
            if upd.unique_id not in self._added_uids:
                self._added_uids.add(upd.unique_id)
                self._update_entities[node_id] = upd
                self._entities_by_node.setdefault(node_id, []).append(upd)
                to_add.setdefault("update", []).append(upd)

        raw_infos = self._manager.raw_infos(node_id)
        for key, info in raw_infos.items():
            mapping = esphome_kind_for_info(info)
            if mapping is None:
                continue
            domain, esp_kind = mapping
            if only_domain is not None and domain != only_domain:
                continue
            name = str(getattr(info, "name", "") or f"{esp_kind}_{key}")
            uid = esphome_unique_id(mac, esp_kind, name)
            existing_ent = self._entities_by_key.get((node_id, int(key)))
            pending_adopt.append((domain, esp_kind, info, existing_ent))
            if domain not in self._adders:
                continue
            cls = _ENTITY_CLASS_MAP.get(domain)
            if cls is None:
                continue
            if uid in self._added_uids:
                continue
            ent = cls(self, node_id, mac, info, esp_kind)
            self._added_uids.add(uid)
            self._entities_by_key[(node_id, int(key))] = ent
            self._entities_by_node.setdefault(node_id, []).append(ent)
            to_add.setdefault(domain, []).append(ent)
            pending_adopt[-1] = (domain, esp_kind, info, ent)

        if pending_adopt:
            self._adopt_disabled_official_esphome_entities(node_id, mac, spec, pending_adopt)

        added_total = 0
        for domain, ents in to_add.items():
            adder = self._adders.get(domain)
            if adder is not None and ents:
                adder(ents)
                added_total += len(ents)
        return added_total

    def _on_state_frame(self, node_id: str, key: int, _state: Any) -> None:
        ent = self._entities_by_key.get((node_id, int(key)))
        if ent is not None:
            ent.notify_state()

    def _on_node_state(self, node_id: str, connected: bool) -> None:
        if connected:
            self.sync_node_entities(node_id)
        for ent in list(self._entities_by_node.get(node_id, ())):
            if hasattr(ent, "notify_state"):
                ent.notify_state()

    def close(self) -> None:
        self._unsub_state()
        self._unsub_node()
        unsub_ce = getattr(self, "_unsub_entry_changed", None)
        self._unsub_entry_changed = None
        if callable(unsub_ce):
            unsub_ce()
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
