"""Map a MIoT device spec to platform-neutral entity descriptions.

Each service that matches a known device class becomes one *primary* entity
(light, climate, cover, ...) that claims the properties/actions it uses. What is
left over becomes generic entities: sensor / binary_sensor for read-only
properties, switch / number / select for writable ones, button for actions
without input and event for events.

Front ends (HA integration, daemon MQTT discovery) turn these descriptions into
their own objects; nothing here depends on them.
"""
from __future__ import annotations



import enum
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.scale_s400 import S400_SENSOR_DEFS, S400_VIRTUAL_SIID, is_s400_model

from unihome.core.spec import (
    _CENTIWATT_COMMENT_TOKENS,
    INT_FORMATS,
    DeviceSpec,
    SpecAction,
    SpecEvent,
    SpecProperty,
    SpecService,
    is_centiwatt_comment_prop,
)

try:
    _nc_ent = get_native_core()
    _NATIVE_NORMALIZE_HA_UNIT = getattr(_nc_ent, "normalize_ha_unit_py", None)
    _NATIVE_STEP_PRECISION = getattr(_nc_ent, "step_precision_py", None)
except NativeKernelUnavailableError:
    _NATIVE_NORMALIZE_HA_UNIT = None
    _NATIVE_STEP_PRECISION = None
_LOG = logging.getLogger(__name__)
class Platform(str, enum.Enum):
    SWITCH = "switch"
    LIGHT = "light"
    CLIMATE = "climate"
    FAN = "fan"
    COVER = "cover"
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    NUMBER = "number"
    SELECT = "select"
    BUTTON = "button"
    LOCK = "lock"
    VACUUM = "vacuum"
    HUMIDIFIER = "humidifier"
    MEDIA_PLAYER = "media_player"
    EVENT = "event"
    WATER_HEATER = "water_heater"
    TEXT = "text"
    TIME = "time"
    NOTIFY = "notify"
    ALARM_CONTROL_PANEL = "alarm_control_panel"
    DEVICE_TRACKER = "device_tracker"
    REMOTE = "remote"
    CAMERA = "camera"
    IMAGE = "image"
    SIREN = "siren"
    VALVE = "valve"
    UPDATE = "update"
@dataclass(frozen=True, slots=True)
class PropRef:
    siid: int
    piid: int
@dataclass(frozen=True, slots=True)
class ActionRef:
    siid: int
    aiid: int
@dataclass(frozen=True, slots=True)
class EventRef:
    siid: int
    eiid: int
@dataclass(slots=True)
class EntityDesc:
    """One entity. ``props`` / ``actions`` map a role name to a spec element.

    Roles used by primary platforms:

    * light: on, brightness, color_temp, color, mode, transition
    * switch: on
    * climate: on, mode, target_temperature, current_temperature,
      current_humidity, target_humidity, fan_level, swing, swing_horizontal, preset
    * fan: on, fan_level, speed, mode, swing, direction
    * cover: motor, position, target_position, status, tilt_position, target_tilt_position
    * humidifier: on, target_humidity, current_humidity, mode
    * vacuum: status, battery, fan_level; actions start, stop, pause, dock, locate
    * lock: state, locked; actions lock, unlock
    * media_player: volume, mute, playing_state; actions play, pause, next,
      previous, power_on, power_off
    * water_heater: on, target_temperature, current_temperature, mode
    * alarm_control_panel: mode (arming mode); options["arm_states"] maps value -> HA state
    * generic (sensor, binary_sensor, number, select, switch, text, time): value
    * button: press   * event: event
    * notify: action "notify" with options["inputs"] (string piids, in order)
    * device_tracker: latitude, longitude, accuracy, address; options["coord_type"]
    * camera: on, motion_detection, night_shot, recording_mode, battery_level,
      stream_url, image_url
    """

    platform: Platform
    key: str                       # unique within the device
    name: str
    siid: int
    props: dict[str, PropRef] = field(default_factory=dict)
    actions: dict[str, ActionRef] = field(default_factory=dict)
    events: dict[str, EventRef] = field(default_factory=dict)
    device_class: str | None = None
    unit: str | None = None
    options: dict[str, Any] = field(default_factory=dict)  # platform specific
    primary: bool = False
    disabled: bool = False

    def prop(self, role: str = "value") -> PropRef | None:
        return self.props.get(role)
# ------------------------------------------------------------ name tables

_PRIMARY_SERVICES: dict[str, Platform] = {
    "light": Platform.LIGHT,
    "switch": Platform.SWITCH,
    "outlet": Platform.SWITCH,
    "air-conditioner": Platform.CLIMATE,
    "thermostat": Platform.CLIMATE,
    "heater": Platform.CLIMATE,
    "ptc-bath-heater": Platform.CLIMATE,
    "electric-blanket": Platform.CLIMATE,
    "towel-rack": Platform.CLIMATE,
    "fan": Platform.FAN,
    "ceiling-fan": Platform.FAN,
    "air-purifier": Platform.FAN,
    "air-fresh": Platform.FAN,
    "hood": Platform.FAN,
    "curtain": Platform.COVER,
    "window-opener": Platform.COVER,
    "airer": Platform.COVER,
    "clothes-dryer": Platform.COVER,
    "motor-controller": Platform.COVER,
    "humidifier": Platform.HUMIDIFIER,
    "dehumidifier": Platform.HUMIDIFIER,
    "vacuum": Platform.VACUUM,
    "sweep": Platform.VACUUM,
    "mopping-machine": Platform.VACUUM,
    "lock": Platform.LOCK,
    "physical-controls-locked": Platform.SWITCH,
    "speaker": Platform.MEDIA_PLAYER,
    "television": Platform.MEDIA_PLAYER,
    "play-control": Platform.MEDIA_PLAYER,
    "water-heater": Platform.WATER_HEATER,
    "kettle": Platform.WATER_HEATER,
    "arming": Platform.ALARM_CONTROL_PANEL,
    "siren": Platform.SIREN,
    "audible-visual-alarm": Platform.SIREN,
    "valve": Platform.VALVE,
    "electronic-valve": Platform.VALVE,
    "water-valve": Platform.VALVE,
    "gas-valve": Platform.VALVE,
    "water-faucet": Platform.VALVE,
    "ota": Platform.UPDATE,
    "firmware-upgrade": Platform.UPDATE,
}
# services whose content is never exposed
_SKIP_SERVICES = {"device-information", "virtual-service"}
_INTERNAL_CAMERA_SERVICES = frozenset({"p2p-stream"})
_CAMERA_COMPACT_SERVICES = frozenset({"video-doorbell", "camera-control"})
_PET_FEED_ACTIONS = frozenset({"pet-food-out", "pet-food-out-left", "pet-food-out-right"})
_RAW_STEP_SENSORS = frozenset({"co2-density", "co2"})
_CONFIG_PROPS = frozenset({
    "default-power-on-state",
    "power-on-state",
    "default-state",
    "default",
    "flex-switch",
    "wireless-switch",
    "inteligent-switch",
    "intelligent-switch",
    "jog",
    "inching",
    "interlock",
    "switch-mode",
    "button-mode",
    "quick-mode",
    "fast-mode",
    "indicator-light",
    "alarm",
    "physical-controls-locked",
    "physical-control-locked",
    "motor-reverse",
    "sensitivity",
    "no-one-determine-time",
    "off-delay-time",
    "delay-time",
    "delaytime",
    "no-disturb",
    "device-time",
    "screen-on",
    "screen-switch",
    "auto-screen-on",
    "auto-screen-time",
    "brightness-switch",
    "light-edit-on",
    "off-flipcover-switch",
    "beep",
    "buzzer",
    "button-tone",
    "prompt-sound",
    "child-lock",
    "led",
    "led-switch",
    "remote-switch",
    "remote-add",
    "reboot",
    "restart",
    "auto-keep-warm",
    "keep-warm",
    "pot-lift-memory",
    "boiling-point",
    "winter-mode",
    "silence-on-demand",
    "extra-dry",
    "hygiene-plus",
    "intensiv-zone",
    "start-in-relative",
    "fade-time",
    "sleep-aid-mode",
    "wake-up-mode",
    "delay",
    "focus-mode",
    "holiday-mode",
    "vacation-mode",
})
_CONFIG_PREFIXES = (
    "hand-pull",
    "reset-",
    "keep-warm-",
    "fade-",
    "gradient-",
    "auto-screen-",
    "feed-",
    "feeding-",
    "reservation-",
)
_READONLY_DIAGNOSTIC_PROPS = frozenset({
    "wdr-mode",
    "wide-dynamic-range",
    "wide-dynamic-range-mode",
    "image-distortion-correction",
    "distortion-correction",
    "night-shot",
    "detection-sensitivity",
    "has-someone-duration",
    "no-one-duration",
    "ble-switch-mode",
    "switch-sensor-mode",
    "bind-timestamp",
    "self-check-result",
    "today-feeded-num",
})
_DIAGNOSTIC_EVENTS = frozenset({"reset", "device-be-reset", "low-battery"})
_PRIMARY_SENSING_PROPS = frozenset({
    "occupancy-status",
    "presence-status",
    "motion-state",
    "contact-state",
    "submersion-state",
    "smoke-status",
    "gas-status",
})
_PRIMARY_ON_SERVICES = frozenset({
    "dishwasher",
    "washer",
    "dryer",
    "fridge",
    "hood",
    "oven",
    "microwave-oven",
})
_DIAGNOSTIC_PROPS = frozenset({
    "fault",
    "error-code",
    "voltage",
    "electric-current",
    "rssi",
    "signal-strength",
    "wifi-ssid",
    "ip-address",
    "working-time",
    "work-time",
    "lamp-work-time",
    "on-time",
    "run-time",
    "running-time",
    "uptime",
    "on-count",
    "switch-count",
    "turn-on-count",
    "power-on-count",
    "power-on-times",
    "boot-count",
    "cycle-count",
    "use-count",
    "remote-list",
    "remote-control-list",
    "ble-remote-list",
    "mac-list",
    "bound-remote",
    "bound-remotes",
    "mac-address",
    "bssid",
    "firmware-version",
    "mcu-version",
    "connectivity",
    "remote-control-active",
    "remote-start-allowed",
})
_DIAGNOSTIC_SUFFIXES = (
    "-life-level",
    "-left-time",
    "-used-time",
    "-work-time",
    "-working-time",
    "-run-time",
    "-on-time",
    "-on-count",
    "-switch-count",
    "-boot-count",
    "-cycle-count",
    "-times",
    "-remote-list",
    "-mac-list",
)
def _norm_dash(s: str) -> str:
    if not s:
        return ""
    if "_" in s:
        s = s.replace("_", "-")
    return s if s.islower() else s.lower()
def _default_entity_category(
    svc: SpecService, p: SpecProperty, *, p_norm: str | None = None
) -> str | None:
    """Return built-in default HA entity_category (config/diagnostic) for generic properties."""
    explicit_cat = str(getattr(p, "entity_category", None) or "").strip().lower()
    if explicit_cat in ("config", "diagnostic"):
        return explicit_cat
    if p_norm is None:
        p_norm = _norm_dash(p.name)
    s_norm = _norm_dash(svc.name)
    if p_norm in _DIAGNOSTIC_PROPS or (not p.writable and p_norm.endswith(_DIAGNOSTIC_SUFFIXES)):
        return "diagnostic"
    if not p.writable and p_norm in _READONLY_DIAGNOSTIC_PROPS:
        return "diagnostic"
    if p.writable and (
        p_norm in _CONFIG_PROPS
        or p_norm.startswith(_CONFIG_PREFIXES)
        or s_norm in ("indicator-light", "delay", "focus-mode")
    ):
        return "config"
    return None
_NOISE_TEXT_RE = re.compile(
    r"bitmask|位掩码|字节\s*\[?\d|byte\s*\[?\d|预留|1-4类型|5-8类型|"
    r"debug[-_]?level|废弃|deprecated|配网时间戳|异常卡片|今日不再提醒|"
    r"auth[-_]or[-_]not|recipe[-_]?(?:id|command)|remote[-_]del|"
    r"\bremote[-_][a-h]$|-(?:ltype|htype)$|raw[-_]cmd|"
    r"遥控(?:cmd|指令|[1-8]$|1-4类型|5-8类型)|删除遥控|遥控获取|"
    r"模式[1-4]配置|自定义模式[1-4]|助眠自定义参数|唤醒自定义参数|yeelight-scene|"
    r"智能场景(?:亮度|色温|开/关|开或切换)|上报状态获取|获取所有菜谱|"
    r"联动水浸卫士|是否授权|默认展示模式序号|是否全天开启|"
    r"充满断电持续时间和|灯光模式列表|食谱id|食谱指令|参数重置|"
    r"待机超过\d+天为|^自定义功能$",
    re.I,
)
_INTERNAL_REGISTER_PROP_RE = re.compile(
    r"^(?:iv|remoter?-[a-h]|remoteadr[a-z]|panel-mac-[a-z]|cmd-(?:request|response)|argument-[a-e])$|"
    r"-(?:ltype|htype)$",
    re.I,
)
_DEVICE_SETTING_BUTTON_RE = re.compile(
    r"\b(?:reset|reboot|restart|calibrate|calibration|factory|restore)\b|"
    r"重置|复位|重启|校准|恢复出厂|滤芯复位",
    re.I,
)
_DEVICE_SETTING_RE = re.compile(
    r"default[-_]?power|power[-_]?on[-_]?state|power[-_]?memory|^default(?:-state)?$|"
    r"indicator[-_]?light|\bled(?:[-_]switch)?\b|child[-_]?lock|physical[-_]?controls?[-_]?locked|"
    r"flex[-_]?switch|wireless[-_]?switch|intel+igent[-_]?switch|inching|\bjog\b|interlock|"
    r"switch[-_]?mode|button[-_]?mode|motor[-_]?reverse|\bbeep\b|buzzer|button[-_]?tone|"
    r"prompt[-_]?sound|screen[-_]?(?:on|switch)|auto[-_]?screen|device[-_]?time|"
    r"remote[-_]?(?:switch|add)|brightness[-_]?switch",
    re.I,
)
_FEATURE_SETTING_RE = re.compile(
    r"delay[-_]?time|delaytime|off[-_]?delay|no[-_]?disturb|\bdnd\b|sensitivity|"
    r"no[-_]?one[-_]?determine|quick[-_]?mode|fast[-_]?mode|fade[-_]|gradient|"
    r"night[-_]?light|sleep[-_]?config|wake[-_]?config|auto[-_]?keep[-_]?warm|"
    r"keep[-_]?warm|pot[-_]?lift|flipcover|boiling[-_]?point|winter[-_]?mode|"
    r"feed[-_]|feeding[-_]|pump[-_]?flux|silence[-_]?on[-_]?demand|extra[-_]?dry|"
    r"hygiene[-_]?plus|intensiv[-_]?zone|reservation[-_]",
    re.I,
)
def classify_settings_group(
    svc_name: str,
    prop_name: str,
    desc: str,
    platform: Platform,
    *,
    writable: bool = False,
    value_range: Any = None,
    value_list: Sequence[Any] = (),
    unit: str | None = None,
    disabled: bool = False,
    entity_category: str | None = None,
    _check_button_re: bool = True,
) -> str | None:
    """Classify an actionable entity into ``'device'``, ``'feature'``, or ``'noise'``."""
    if platform in (Platform.EVENT, Platform.DEVICE_TRACKER):
        return None
    if platform in (Platform.SENSOR, Platform.BINARY_SENSOR):
        if not disabled:
            return None
        d_strip = (desc or "").strip()
        if d_strip == "自定义功能":
            return "noise"
        s_norm = _norm_dash(svc_name)
        p_norm = _norm_dash(prop_name)
        if _NOISE_TEXT_RE.search(f"{s_norm} {p_norm} {d_strip}"):
            return "noise"
        return None

    s_norm = _norm_dash(svc_name)
    p_norm = _norm_dash(prop_name)
    txt = f"{s_norm} {p_norm} {desc or ''}"

    if disabled:
        if (
            value_range is not None
            and not unit
            and (
                getattr(value_range, "max", 0) >= 2147483647
                or getattr(value_range, "min", 0) <= -2147483647
            )
        ):
            return "noise"
        if _NOISE_TEXT_RE.search(txt):
            return "noise"
        if platform is Platform.NOTIFY and "speaker" not in s_norm and "ai" not in s_norm:
            return "noise"
        if len(value_list) == 1 and "toggle" in p_norm:
            return "noise"

    if getattr(platform, "value", str(platform)) == "update":
        return "device"
    if _check_button_re and platform is Platform.BUTTON and _DEVICE_SETTING_BUTTON_RE.search(txt):
        return "device"
    if (
        s_norm == "indicator-light"
        or _DEVICE_SETTING_RE.search(p_norm)
        or (p_norm == "alarm" and entity_category == "config" and writable)
    ):
        return "device"
    if entity_category == "config" or _FEATURE_SETTING_RE.search(p_norm):
        return "feature"
    return None
# sensor device classes by property name
_SENSOR_CLASS: dict[str, str] = {
    "temperature": "temperature",
    "indoor-temperature": "temperature",
    "outdoor-temperature": "temperature",
    "water-temperature": "temperature",
    "ambient-temp": "temperature",
    "ambient-temperature": "temperature",
    "environment-temperature": "temperature",
    "tank-temp": "temperature",
    "tank-temperature": "temperature",
    "coil-temp": "temperature",
    "coil-temperature": "temperature",
    "inlet-temperature": "temperature",
    "outlet-temperature": "temperature",
    "relative-humidity": "humidity",
    "humidity": "humidity",
    "pm1": "pm1",
    "pm1-density": "pm1",
    "pm2.5-density": "pm25",
    "pm2.5": "pm25",
    "pm10-density": "pm10",
    "pm10": "pm10",
    "co2-density": "carbon_dioxide",
    "co2": "carbon_dioxide",
    "co-density": "carbon_monoxide",
    "tvoc-density": "volatile_organic_compounds",
    "hcho-density": "volatile_organic_compounds",
    "battery-level": "battery",
    "ble-battery-level": "battery",
    "illumination": "illuminance",
    "electric-power": "power",
    "power": "power",
    "power-consumption": "energy",
    "electric-quantity": "energy",
    "electric-current": "current",
    "voltage": "voltage",
    "atmospheric-pressure": "pressure",
    "signal-strength": "signal_strength",
    "rssi": "signal_strength",
    "noise-decibel": "sound_pressure",
    "water-flow": "volume_flow_rate",
    "odd-hot-water": "volume_storage",
    "remaining-hot-water": "volume_storage",
    "hot-water-volume": "volume_storage",
    "program-finish-time": "timestamp",
    "body-distance": "distance",
    "detection-distance": "distance",
    "target-distance": "distance",
    "approach-distance": "distance",
}
# value units that must agree with a device class, else the class is dropped
_CLASS_UNITS: dict[str, frozenset[str]] = {
    "temperature": frozenset({"°C", "°F", "K"}),
    "humidity": frozenset({"%"}),
    "battery": frozenset({"%"}),
    "illuminance": frozenset({"lx"}),
    "power": frozenset({"W", "kW"}),
    "energy": frozenset({"mWh", "Wh", "kWh"}),
    "current": frozenset({"A", "mA"}),
    "voltage": frozenset({"V", "mV"}),
    "pressure": frozenset({"Pa", "kPa", "hPa", "bar", "mbar"}),
    "pm1": frozenset({"µg/m³"}),
    "pm25": frozenset({"µg/m³"}),
    "pm10": frozenset({"µg/m³"}),
    "carbon_dioxide": frozenset({"ppm"}),
    "carbon_monoxide": frozenset({"ppm"}),
    "volatile_organic_compounds": frozenset({"µg/m³"}),
    "signal_strength": frozenset({"dB", "dBm"}),
    "sound_pressure": frozenset({"dB"}),
    "volume_flow_rate": frozenset({"L/min", "m³/h"}),
    "volume_storage": frozenset({"L", "mL", "m³", "gal", "fl. oz.", "ft³", "CCF", "MCF"}),
    "distance": frozenset({"m", "cm", "mm", "km"}),
}
# unit HA needs for a class when the spec has none (power-consumption without a unit is kWh)
_DEFAULT_CLASS_UNIT: dict[str, str] = {"energy": "kWh", "power": "W"}
# Physical measurement device_classes eligible for HA long-term statistics (`state_class="measurement"`).
_MEASUREMENT_DEVICE_CLASSES = frozenset({
    "temperature",
    "humidity",
    "power",
    "voltage",
    "current",
    "illuminance",
    "pm1",
    "pm25",
    "pm10",
    "carbon_dioxide",
    "carbon_monoxide",
    "volatile_organic_compounds",
    "volatile_organic_compounds_parts",
    "battery",
    "pressure",
    "sound_pressure",
    "volume_flow_rate",
    "volume_storage",
})
_MEASUREMENT_PROP_NAMES = frozenset({"tds-in", "tds-out", "tds", "filter-life-level"})
_INTERNAL_TEMP_RE = re.compile(r"\b(?:chip|mcu|pcb|cpu|soc|board|driver)\b|芯片|主板|驱动板", re.I)
# counters that only go up
_TOTAL_INCREASING = frozenset({"power-consumption", "electric-quantity", "filter-used-time"})
_BINARY_CLASS: dict[str, str] = {
    "contact-state": "door",
    "door-state": "door",
    "window-state": "window",
    "motion-state": "motion",
    "occupancy-status": "occupancy",
    "presence-status": "presence",
    "submersion-state": "moisture",
    "water-leak": "moisture",
    "smoke-status": "smoke",
    "gas-status": "gas",
    "charging-state": "battery_charging",
    "low-battery": "battery",
    "fault": "problem",
    "tamper-alarm": "tamper",
    "vibration-state": "vibration",
    "co-status": "carbon_monoxide",
    "connectivity": "connectivity",
    "remote-control-active": "running",
}
_UNIT_MAP = {
    "celsius": "°C",
    "fahrenheit": "°F",
    "kelvin": "K",
    "percentage": "%",
    "lux": "lx",
    "mWh": "mWh",
    "mwh": "mWh",
    "ampere": "A",
    "volt": "V",
    "mA": "mA",
    "mV": "mV",
    "pascal": "Pa",
    "kPa": "kPa",
    "hPa": "hPa",
    "hours": "h",
    "minutes": "min",
    "seconds": "s",
    "ms": "ms",
    "days": "d",
    "μg/m3": "µg/m³",
    "ug/m3": "µg/m³",
    "ppm": "ppm",
    "ppb": "ppb",
    "mg/m3": "mg/m³",
    "arcdegrees": "°",
    "rgb": None,
    "none": None,
    "dB": "dB",
    "dBm": "dBm",
    "metre": "m",
    "meter": "m",
    "metres": "m",
    "meters": "m",
    "centimetre": "cm",
    "centimeter": "cm",
    "millimetre": "mm",
    "millimeter": "mm",
    "cm": "cm",
    "mm": "mm",
    "km": "km",
    "kg": "kg",
    "kilogram": "kg",
    "g": "g",
    "gram": "g",
    "L": "L",
    "liter": "L",
    "mL": "mL",
    "L/min": "L/min",
    "m3/h": "m³/h",
    "rpm": "rpm",
}


# Power and energy: specs write these in any letter case (w, KW, KWh, watt-hour ...).
# Matched without case, so "MWh" (mega) is not among them and "mWh" stays exact above.
_POWER_ENERGY = {
    "w": "W", "watt": "W",
    "kw": "kW", "kilowatt": "kW",
    "wh": "Wh", "watt-hour": "Wh",
    "kwh": "kWh", "kilowatt-hour": "kWh",
}


_HA_UNIT_CACHE: dict[str, str | None] = {**_UNIT_MAP}


def ha_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    hit = _HA_UNIT_CACHE.get(unit, _HA_UNIT_MISS)
    if hit is not _HA_UNIT_MISS:
        return hit  # type: ignore[return-value]
    res = (
        _NATIVE_NORMALIZE_HA_UNIT(unit)
        if _NATIVE_NORMALIZE_HA_UNIT is not None
        else (_POWER_ENERGY.get(unit.lower()) or _UNIT_MAP.get(unit, unit))
    )
    if len(_HA_UNIT_CACHE) < 512:
        _HA_UNIT_CACHE[unit] = res
    return res


_HA_UNIT_MISS = object()


def step_precision(step: float | None) -> int | None:
    """Decimal places of a value-range step: 0.1 -> 1, 0.01 -> 2, 1 -> 0."""
    if not step:
        return None
    if type(step) is int or (isinstance(step, float) and step.is_integer()):
        return 0
    if _NATIVE_STEP_PRECISION is not None:
        return _NATIVE_STEP_PRECISION(float(step))
    text = f"{float(step):.6f}".rstrip("0").rstrip(".")
    dot = text.find(".")
    return len(text) - dot - 1 if dot >= 0 else 0


def sensor_class(name: str, unit: str | None) -> str | None:
    """HA sensor device class for a property name, only when its unit agrees."""
    dc = _SENSOR_CLASS.get(name)
    if dc is None:
        return None
    allowed = _CLASS_UNITS.get(dc)
    if allowed is not None and unit is not None and unit not in allowed:
        return None
    return dc


STANDARD_NAMESPACES = frozenset({"miot-spec-v2", "miot-spec"})


def is_standard(urn: Any) -> bool:
    """True for elements defined by the public MIoT spec, False for vendor extensions.

    Vendor elements (``urn:<vendor>-spec:...``) are often undocumented debug knobs, so
    their generic entities start disabled (the user can enable them in HA)."""
    ns = getattr(urn, "namespace", "") or ""
    return not ns or ns in STANDARD_NAMESPACES


# --------------------------------------------------------------- overrides

# Per-model overrides. Keys are model names or fnmatch patterns; all matching
# entries apply in order of increasing specificity (exact match last). Fields:
#   exclude:            ["p:2:3", "a:5:1", "e:7:1", "s:4"]  -> drop element / service
#   service_platform:   {siid_or_name: platform or None}    -> force/disable primary
#   prop_platform:      {"siid:piid": platform}             -> generic platform
#   names:              {entity key: name}
#   disabled:           [entity key]
#   options:            {entity key: {...}}                 -> merged into options
Overrides = Mapping[str, Mapping[str, Any]]

MODEL_OVERRIDES: dict[str, dict[str, Any]] = {}


def _matching_overrides(model: str, overrides: Overrides) -> list[Mapping[str, Any]]:
    if not overrides or not model:
        return []
    from unihome.core.customizes.names import pattern_specificity

    hits: list[tuple[int, Mapping[str, Any]]] = []
    for pat, ov in overrides.items():
        spec_score = pattern_specificity(pat, model)
        if spec_score is not None:
            hits.append((spec_score, ov))
    hits.sort(key=lambda t: t[0])
    return [ov for _, ov in hits]


@dataclass(slots=True)
class _Merged:
    exclude: set[str] = field(default_factory=set)
    service_platform: dict[str, Platform | None] = field(default_factory=dict)
    prop_platform: dict[str, Platform] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    disabled: set[str] = field(default_factory=set)
    options: dict[str, dict[str, Any]] = field(default_factory=dict)


def _merge(ovs: Iterable[Mapping[str, Any]]) -> _Merged:
    m = _Merged()
    for ov in ovs:
        m.exclude.update(ov.get("exclude", ()))
        for k, v in (ov.get("service_platform") or {}).items():
            m.service_platform[str(k)] = Platform(v) if v else None
        for k, v in (ov.get("prop_platform") or {}).items():
            m.prop_platform[str(k)] = Platform(v)
        m.names.update(ov.get("names") or {})
        m.disabled.update(ov.get("disabled", ()))
        for k, v in (ov.get("options") or {}).items():
            m.options.setdefault(k, {}).update(v)
    return m


# ----------------------------------------------------------------- builder


_COVER_OPEN_WORDS = ("open", "up", "rise", "raise", "ascend")
_COVER_CLOSE_WORDS = ("close", "down", "lower", "drop", "fall", "descend")
_COVER_STOP_WORDS = ("pause", "stop")
_COVER_EXACT = (
    ("open", _COVER_OPEN_WORDS),
    ("close", _COVER_CLOSE_WORDS),
    ("stop", _COVER_STOP_WORDS),
)


_MEDIA_ACTION_ROLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("play", ("play",)),
    ("pause", ("pause",)),
    ("next", ("next",)),
    ("previous", ("previous",)),
    ("power_on", ("turn-on",)),
    ("power_off", ("turn-off",)),
)
_MEDIA_FALLBACK_ROLES = ("play", "pause", "next", "previous")
_TIME_SKIP_TOKENS = (
    "delay-time",
    "delaytime",
    "left-time",
    "duration",
    "countdown",
    "auto-screen-time",
    "working-time",
    "work-time",
    "used-time",
)
_CAMERA_ROLE_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("on", ("on", "switch-status")),
    ("motion_detection", ("motion-detection",)),
    ("night_shot", ("night-shot",)),
    ("recording_mode", ("recording-mode",)),
    ("battery_level", ("battery-level",)),
    ("cloud_video_id", ("cloud-video-id", "video-id")),
    ("stream_url", ("stream-url", "rtsp-url", "live-stream-url", "hls-url", "stream-address")),
    ("image_url", ("image-url", "snapshot-url", "picture-url", "thumb-url")),
)
_CAMERA_SIGNAL_ROLES = (
    "motion_detection",
    "recording_mode",
    "battery_level",
    "cloud_video_id",
    "stream_url",
    "image_url",
)


def _has_centiwatt_desc(desc: str | None) -> bool:
    if not desc:
        return False
    low = desc.lower()
    return any(tok in low for tok in _CENTIWATT_COMMENT_TOKENS)


@dataclass(frozen=True, slots=True)
class _MultiBtnEventPlan:
    """Per-button event plan synthesized from a multi-button value_list event argument."""

    arg_piid: int
    button_indices: tuple[int, ...]
    event_types: tuple[str, ...]
    value_map: dict[int, tuple[int, str]]


_ORDINAL_BUTTON_WORDS: dict[str, int] = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
    "eleventh": 11, "11th": 11,
    "twelfth": 12, "12th": 12,
}

_MULTI_BTN_ORDINAL_RE = re.compile(
    r"^\s*(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|"
    r"1st|2nd|3rd|[4-9]th|1[0-2]th)\s+(?:button|key|switch)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_MULTI_BTN_NUMBER_RE = re.compile(
    r"^\s*(?:button|key|switch)\s*#?\s*(\d{1,2})\s+(.+?)\s*$",
    re.IGNORECASE,
)
_ZH_BTN_WORDS: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
}
_MULTI_BTN_ZH_RE = re.compile(
    r"^\s*(?:第\s*)?(?:按键|键|开关)?\s*(1[0-2]|[1-9]|十一|十二|[一二三四五六七八九十])\s*(?:号)?(?:按键|键|开关)?\s*[-_:\s]*\s*(长按松开|长按释放|单击|双击|三击|长按|按压|松开|旋转)\s*$"
)
_MULTI_BTN_ACTION_MAP: tuple[tuple[str, str], ...] = (
    ("长按松开", "long_press_release"),
    ("长按释放", "long_press_release"),
    ("双击", "double_click"),
    ("三击", "triple_click"),
    ("长按", "long_press"),
    ("单击", "click"),
    ("按压", "click"),
    ("松开", "release"),
    ("旋转", "rotate"),
    ("long press release", "long_press_release"),
    ("long-press release", "long_press_release"),
    ("long_press_release", "long_press_release"),
    ("long click release", "long_press_release"),
    ("long_click_release", "long_press_release"),
    ("double click", "double_click"),
    ("double-click", "double_click"),
    ("double_click", "double_click"),
    ("double press", "double_click"),
    ("triple click", "triple_click"),
    ("triple-click", "triple_click"),
    ("triple_click", "triple_click"),
    ("long press", "long_press"),
    ("long-press", "long_press"),
    ("long_press", "long_press"),
    ("long click", "long_press"),
    ("long_click", "long_press"),
    ("single click", "click"),
    ("single-click", "click"),
    ("single_click", "click"),
    ("single press", "click"),
    ("click", "click"),
    ("press", "click"),
    ("release", "release"),
    ("rotate", "rotate"),
)


def _norm_multi_btn_action(raw: str) -> str | None:
    low = re.sub(r"\s+", " ", raw.strip().lower())
    for needle, canonical in _MULTI_BTN_ACTION_MAP:
        if low == needle:
            return canonical
    return None


def _parse_multi_button_event(svc: SpecService, e: SpecEvent) -> _MultiBtnEventPlan | None:
    """Detect multi-button BLE event arguments (e.g. zerone.remote.lywx8 siid=2 eiid=1097).

    Returns a plan mapping integer argument values to ``(button_index, event_type)`` when
    an event argument's ``value_list`` describes actions across at least 2 distinct buttons.
    """
    if not e.arguments:
        return None
    if svc.name not in (
        "customized-service-for-ble",
        "switch-sensor",
        "switch-sensor-for-ble",
        "remote-control",
    ) and not svc.name.startswith("switch-sensor"):
        return None
    for arg_piid in e.arguments:
        prop = svc.properties.get(arg_piid)
        if prop is None or not prop.value_list:
            continue
        value_map: dict[int, tuple[int, str]] = {}
        btn_set: set[int] = set()
        etype_order: list[str] = []
        for item in prop.value_list:
            if isinstance(item, tuple) and len(item) == 2:
                val, desc = item
            else:
                val = getattr(item, "value", None)
                desc = getattr(item, "description", None)
            if not isinstance(val, int) or isinstance(val, bool) or not isinstance(desc, str):
                continue
            m = _MULTI_BTN_ORDINAL_RE.match(desc)
            if m:
                btn_idx = _ORDINAL_BUTTON_WORDS.get(m.group(1).lower())
                action_raw = m.group(2)
            else:
                m2 = _MULTI_BTN_NUMBER_RE.match(desc)
                if m2:
                    btn_idx = int(m2.group(1))
                    action_raw = m2.group(2)
                else:
                    m3 = _MULTI_BTN_ZH_RE.match(desc)
                    if not m3:
                        continue
                    tok = m3.group(1)
                    btn_idx = int(tok) if tok.isascii() and tok.isdigit() else _ZH_BTN_WORDS.get(tok)
                    action_raw = m3.group(2)
            if btn_idx is None or btn_idx < 1:
                continue
            etype = _norm_multi_btn_action(action_raw)
            if etype is None:
                continue
            value_map[val] = (btn_idx, etype)
            btn_set.add(btn_idx)
            if etype not in etype_order:
                etype_order.append(etype)
        if len(btn_set) >= 2 and value_map and etype_order:
            return _MultiBtnEventPlan(
                arg_piid=arg_piid,
                button_indices=tuple(sorted(btn_set)),
                event_types=tuple(etype_order),
                value_map=value_map,
            )
    return None


class _Builder:
    __slots__ = (
        "_has_primary",
        "_name_count",
        "entities",
        "hide_non_standard",
        "model",
        "ov",
        "spec",
        "used_actions",
        "used_props",
    )
    def __init__(
        self,
        spec: DeviceSpec,
        ov: _Merged,
        hide_non_standard: bool = True,
        model: str = "",
    ) -> None:
        self.spec = spec
        self.ov = ov
        self.hide_non_standard = hide_non_standard
        self.model = model
        self.used_props: set[tuple[int, int]] = set()
        self.used_actions: set[tuple[int, int]] = set()
        self.entities: list[EntityDesc] = []
        self._has_primary = False
        self._name_count: dict[str, int] = {}
        for s in spec.services.values():
            self._name_count[s.name] = self._name_count.get(s.name, 0) + 1

    def _is_skipped_service(self, svc: SpecService) -> bool:
        if svc.name == "virtual-service" and (
            getattr(self.spec.urn, "name", "") == "gateway"
            or self.model.startswith("xiaomi.gateway.")
            or _is_central_virtual_service(svc)
        ):
            return False
        return svc.name in _SKIP_SERVICES
    def excluded_service(self, svc: SpecService) -> bool:
        return self._is_skipped_service(svc) or f"s:{svc.siid}" in self.ov.exclude
    def ok_prop(self, p: SpecProperty) -> bool:
        return (p.siid, p.piid) not in self.used_props and f"p:{p.siid}:{p.piid}" not in self.ov.exclude
    def ok_action(self, a: SpecAction) -> bool:
        return (a.siid, a.aiid) not in self.used_actions and f"a:{a.siid}:{a.aiid}" not in self.ov.exclude
    def ok_event(self, e: SpecEvent) -> bool:
        return f"e:{e.siid}:{e.eiid}" not in self.ov.exclude
    def svc_label(self, svc: SpecService) -> str:
        label = svc.description or svc.name
        if self._name_count.get(svc.name, 0) > 1:
            label = f"{label} {svc.siid}"
        return label
    def _prefixed_item_label(self, svc: SpecService, raw_label: str) -> str:
        """Build a clean display label without redundant camera service or CJK overlap prefixes."""
        label = (raw_label or "").strip()
        if self._is_skipped_service(svc) or len(self.spec.services) <= 1:
            return label
        if (
            svc.name in _CAMERA_COMPACT_SERVICES
            and self._name_count.get(svc.name, 0) <= 1
            and len(label) >= 2
            and label.lower() not in ("on", "status", "mode", "开关", "状态", "模式")
        ):
            return label
        slabel = self.svc_label(svc)
        if not slabel or slabel.lower() in label.lower():
            return label
        for k in range(min(len(slabel), len(label)), 1, -1):
            if slabel.endswith(label[:k]) and any("\u4e00" <= ch <= "\u9fff" for ch in label[:k]):
                return f"{slabel}{label[k:]}".strip()
        return f"{slabel} {label}".strip()
    def take(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecProperty | None:
        for n in names:
            p = svc.prop(n)
            if p and self.ok_prop(p):
                ent.props[role] = PropRef(p.siid, p.piid)
                self.used_props.add((p.siid, p.piid))
                return p
        return None
    def take_action(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecAction | None:
        for n in names:
            a = svc.action(n)
            if a and self.ok_action(a):
                ent.actions[role] = ActionRef(a.siid, a.aiid)
                self.used_actions.add((a.siid, a.aiid))
                return a
        return None
    def take_sibling(
        self, ent: EntityDesc, role: str, service_names: Iterable[str], *names: str
    ) -> SpecProperty | None:
        for sname in service_names:
            for svc in self.spec.services_named(sname):
                if not self.excluded_service(svc):
                    p = self.take(svc, ent, role, *names)
                    if p is not None:
                        return p
        return None
    def add(self, ent: EntityDesc) -> None:
        ent.name = self.ov.names.get(ent.key, ent.name)
        if ent.key in self.ov.disabled:
            ent.disabled = True
        if ent.key in self.ov.options:
            ent.options.update(self.ov.options[ent.key])
        if ent.primary:
            self._has_primary = True
        self.entities.append(ent)
    # -- primary

    def primary_platform(self, svc: SpecService) -> Platform | None:
        for k in (str(svc.siid), svc.name):
            if k in self.ov.service_platform:
                return self.ov.service_platform[k]
        if self.hide_non_standard and str(getattr(svc.urn, "namespace", "") or "").endswith("-spec"):
            return None
        return _PRIMARY_SERVICES.get(svc.name)
    def build_primary(self, svc: SpecService, platform: Platform) -> None:
        fn = _PRIMARY_BUILDERS.get(platform)
        if fn is None:
            return
        ent = EntityDesc(
            platform=platform,
            key=f"{platform.value}_{svc.siid}",
            name=self.svc_label(svc),
            siid=svc.siid,
            primary=True,
        )
        if not fn(self, svc, ent):
            # roll back claimed elements
            for r in ent.props.values():
                self.used_props.discard((r.siid, r.piid))
            for r in ent.actions.values():
                self.used_actions.discard((r.siid, r.aiid))
            return
        self.add(ent)
    def _p_switch(self, svc: SpecService, ent: EntityDesc) -> bool:
        p = self.take(svc, ent, "on", "on", "switch-status", "physical-controls-locked")
        if p is None or not (p.writable or p.readable or p.notifiable):
            return False
        if not is_standard(svc.urn) and not p.is_bool:
            return False
        if svc.name in ("physical-controls-locked", "indicator-light") or p.name == "physical-controls-locked":
            ent.options.setdefault("entity_category", "config")
        elif svc.name == "outlet" or (
            svc.name == "switch" and self.spec.urn.name in ("outlet", "plug", "power-strip")
        ):
            ent.device_class = "outlet"
            ent.options["device_class"] = "outlet"
        return True
    def _p_light(self, svc: SpecService, ent: EntityDesc) -> bool:
        on = self.take(svc, ent, "on", "on")
        if on is None or not (on.writable or on.readable or on.notifiable):
            return False
        if svc.name == "indicator-light" or self.spec.urn.name in (
            "occupancy-sensor", "motion-sensor", "presence-sensor", "sensor"
        ):
            ent.options.setdefault("entity_category", "config")
            ent.options.setdefault("settings_group", "device")
        b = self.take(svc, ent, "brightness", "brightness")
        if b and b.value_range:
            ent.options["brightness_range"] = (b.value_range.min, b.value_range.max)
        ct = self.take(svc, ent, "color_temp", "color-temperature")
        if ct and ct.value_range:
            ent.options["color_temp_kelvin"] = (ct.value_range.min, ct.value_range.max)
        if ct and ct.unit:
            ent.options["color_temp_unit"] = ct.unit
        if self.take(svc, ent, "color", "color"):
            ent.options["color_mode_rgb"] = True
        m_prop = svc.prop("mode")
        if m_prop and self.ok_prop(m_prop) and m_prop.value_list:
            self.take(svc, ent, "mode", "mode")
            ent.options["effects"] = [i.description for i in m_prop.value_list]
        self.take(svc, ent, "transition", "gradual-duration", "transition-time", "transition", "fade-time")
        return True
    def _p_climate(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "on", "on")
        mode = self.take(svc, ent, "mode", "mode")
        tt = self.take(svc, ent, "target_temperature", "target-temperature")
        if not (tt or ("on" in ent.props and mode)):
            return False
        if tt and tt.value_range:
            ent.options["temp_range"] = (tt.value_range.min, tt.value_range.max, tt.value_range.step)
            ent.unit = ha_unit(tt.unit) or "°C"
        if mode and mode.value_list:
            ent.options["hvac_modes"] = [i.description for i in mode.value_list]
        self.take(svc, ent, "current_temperature", "temperature", "indoor-temperature")
        if "current_temperature" not in ent.props:
            self.take_sibling(ent, "current_temperature", ("environment", "temperature-humidity-sensor"),
                              "temperature", "indoor-temperature")
        self.take_sibling(ent, "current_humidity", ("environment",), "relative-humidity")
        th = self.take(svc, ent, "target_humidity", "target-humidity")
        if th and th.value_range:
            ent.options["humidity_range"] = (th.value_range.min, th.value_range.max)
        pr = self.take(svc, ent, "preset", "preset", "heat-level")
        if pr and pr.value_list:
            ent.options["preset_modes"] = [i.description for i in pr.value_list]
        fl = self.take(svc, ent, "fan_level", "fan-level") or self.take_sibling(
            ent, "fan_level", ("fan-control",), "fan-level"
        )
        if fl and fl.value_list:
            ent.options["fan_modes"] = [i.description for i in fl.value_list]
        elif fl is not None:
            if fl.value_range and fl.writable:
                ent.options["fan_range"] = (fl.value_range.min, fl.value_range.max, fl.value_range.step)
                r = ent.props.get("fan_level")
                if r is not None:
                    self.used_props.discard((r.siid, r.piid))
            else:
                # Release listless/non-writable fan-level so it exposes a generic entity
                r = ent.props.pop("fan_level", None)
                if r is not None:
                    self.used_props.discard((r.siid, r.piid))
        if not self.take(svc, ent, "swing", "vertical-swing", "horizontal-swing"):
            self.take_sibling(ent, "swing", ("fan-control",), "vertical-swing", "horizontal-swing")
        if "swing" in ent.props:
            sw_r = ent.props["swing"]
            sw_p = self.spec.prop(sw_r.siid, sw_r.piid)
            if (sw_p is None or sw_p.name != "horizontal-swing") and not self.take(
                svc, ent, "swing_horizontal", "horizontal-swing"
            ):
                self.take_sibling(ent, "swing_horizontal", ("fan-control",), "horizontal-swing")
        return True
    def _p_fan(self, svc: SpecService, ent: EntityDesc) -> bool:
        if not self.take(svc, ent, "on", "on"):
            return False
        sp = self.take(svc, ent, "speed", "speed-level", "stepless-fan-level")
        fl = self.take(svc, ent, "fan_level", "fan-level")
        if fl is None and sp is None and svc.name == "hood":
            fl = self.take_sibling(ent, "fan_level", ("fan-control",), "fan-level")
        if fl and fl.value_list:
            if sp is not None:
                ent.options["preset_modes"] = [i.description for i in fl.value_list]
            else:
                ent.options["fan_levels"] = [(i.value, i.description) for i in fl.value_list]
        elif fl and fl.value_range and sp is None and fl.writable:
            ent.props["speed"] = ent.props.pop("fan_level")
            sp = fl
        if sp and sp.value_range:
            ent.options["speed_range"] = (sp.value_range.min, sp.value_range.max)
        m = self.take(svc, ent, "mode", "mode")
        if m and m.value_list:
            ent.options["modes"] = [i.description for i in m.value_list]
            if "preset_modes" not in ent.options:
                ent.options["preset_modes"] = [i.description for i in m.value_list]
        self.take(svc, ent, "swing", "horizontal-swing", "oscillating")
        for n in ("fan-direction", "direction"):
            dp = svc.prop(n)
            if dp and dp.writable and self.ok_prop(dp):
                ent.props["direction"] = PropRef(dp.siid, dp.piid)
                self.used_props.add((dp.siid, dp.piid))
                break
        return True
    def _p_cover(self, svc: SpecService, ent: EntityDesc) -> bool:
        motor = self.take(svc, ent, "motor", "motor-control")
        pos = self.take(svc, ent, "target_position", "target-position")
        cur = self.take(svc, ent, "position", "current-position")
        tilt_pos = self.take(
            svc, ent, "tilt_position", "current-tilt-position", "tilt-position", "tilt-angle", "angle"
        )
        tilt_target = self.take(
            svc, ent, "target_tilt_position", "target-tilt-position", "target-tilt-angle", "target-angle"
        )
        cmds: dict[str, Any] = {}
        if motor and motor.value_list:
            norm_items = [(item.value, item.description.strip().lower()) for item in motor.value_list]
            for val, d in norm_items:
                for role, words in _COVER_EXACT:
                    if d in words:
                        cmds.setdefault(role, val)
            if len(cmds) < 3:
                for val, d in norm_items:
                    if "jog" in d:
                        continue
                    if any(w in d for w in _COVER_OPEN_WORDS):
                        cmds.setdefault("open", val)
                    elif any(w in d for w in _COVER_CLOSE_WORDS):
                        cmds.setdefault("close", val)
                    elif any(w in d for w in _COVER_STOP_WORDS):
                        cmds.setdefault("stop", val)
            ent.options["motor_values"] = cmds
        if svc.name in ("airer", "clothes-dryer"):
            if "open" not in cmds:
                self.take_action(svc, ent, "open", "up", "open", "rise")
            if "close" not in cmds:
                self.take_action(svc, ent, "close", "down", "close", "lower")
            if "stop" not in cmds:
                self.take_action(svc, ent, "stop", "stop", "pause")
        if not (motor or pos or tilt_target or ent.actions):
            return False
        if svc.name == "motor-controller" and not cmds and not pos and not tilt_target:
            return False
        if pos and pos.value_range:
            ent.options["position_range"] = (pos.value_range.min, pos.value_range.max)
        elif cur and cur.value_range:
            ent.options["position_range"] = (cur.value_range.min, cur.value_range.max)
        if tilt_target and tilt_target.value_range:
            ent.options["tilt_range"] = (tilt_target.value_range.min, tilt_target.value_range.max)
        elif tilt_pos and tilt_pos.value_range:
            ent.options["tilt_range"] = (tilt_pos.value_range.min, tilt_pos.value_range.max)
        self.take(svc, ent, "status", "status")
        ent.device_class = {
            "curtain": "curtain",
            "window-opener": "window",
            "airer": "shade",
            "clothes-dryer": "shade",
        }.get(svc.name)
        return True
    def _p_humidifier(self, svc: SpecService, ent: EntityDesc) -> bool:
        if not self.take(svc, ent, "on", "on"):
            return False
        th = self.take(svc, ent, "target_humidity", "target-humidity")
        if th and th.value_range:
            ent.options["humidity_range"] = (th.value_range.min, th.value_range.max)
        m = self.take(svc, ent, "mode", "mode", "fan-level")
        if m and m.value_list:
            ent.options["modes"] = [i.description for i in m.value_list]
        self.take(svc, ent, "current_humidity", "relative-humidity")
        if "current_humidity" not in ent.props:
            self.take_sibling(ent, "current_humidity", ("environment",), "relative-humidity")
        ent.device_class = svc.name
        return True
    def _p_vacuum(self, svc: SpecService, ent: EntityDesc) -> bool:
        st = self.take(svc, ent, "status", "status")
        start = self.take_action(
            svc, ent, "start",
            "start-sweep", "start-clean", "start-sweep-mop", "start-only-sweep", "start-mop",
        )
        if not start and not (st and st.writable):
            return False
        self.take_action(svc, ent, "stop", "stop-sweeping", "stop-clean", "stop-sweep", "stop-working")
        self.take_action(svc, ent, "pause", "pause-sweeping", "pause", "pause-clean")
        self.take_action(svc, ent, "dock", "start-charge", "stop-and-gocharge")
        if "dock" not in ent.actions:
            for b in self.spec.services_named("battery"):
                self.take_action(b, ent, "dock", "start-charge")
        p_fan = self._peek_prop(svc, "fan-level")
        p_suc = self._peek_prop(svc, "suction-level")
        fan_order = (
            ("suction-level", "fan-level")
            if (
                p_fan is not None
                and p_suc is not None
                and len(p_fan.value_list or ()) <= 2
                and len(p_suc.value_list or ()) > len(p_fan.value_list or ())
            )
            else ("fan-level", "suction-level")
        )
        fl = self.take(svc, ent, "fan_level", *fan_order) or self.take_sibling(
            ent, "fan_level", ("sweep",), "suction-level", "suction-state", "fan-level"
        )
        if not fl:
            m_prop = svc.prop("mode")
            if m_prop and self.ok_prop(m_prop) and m_prop.writable and m_prop.value_list:
                descs = " ".join(i.description.lower() for i in m_prop.value_list)
                if any(k in descs for k in ("silent", "slient", "quiet", "basic", "strong", "turbo", "full speed", "gentle")):
                    fl = self.take(svc, ent, "fan_level", "mode")
        if fl and fl.value_list:
            ent.options["fan_speeds"] = [i.description for i in fl.value_list]
        self.take_action(svc, ent, "locate", "locate", "identify", "find-me", "find-device")
        if "locate" not in ent.actions:
            for s in self.spec.services_named("identify"):
                if not self.excluded_service(s) and self.take_action(s, ent, "locate", "identify", "locate", "find-me"):
                    break
        for b in self.spec.services_named("battery"):
            if not self.excluded_service(b):
                bp = self._peek_prop(b, "battery-level")
                if bp is not None:
                    ent.props["battery"] = PropRef(bp.siid, bp.piid)
                    break
        return True
    def _p_lock(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "state", "lock-state", "status")
        self.take(svc, ent, "locked", "locked", "lock")
        self.take_action(svc, ent, "lock", "lock")
        self.take_action(svc, ent, "unlock", "unlock", "open")
        return bool(ent.props or ent.actions)
    def _p_media_player(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "volume", "volume")
        self.take(svc, ent, "mute", "mute")
        self.take(svc, ent, "playing_state", "playing-state")
        for role, names in _MEDIA_ACTION_ROLES:
            self.take_action(svc, ent, role, *names)
        if not (ent.props or ent.actions):
            return False
        for sname in ("speaker", "play-control"):
            for s in self.spec.services_named(sname):
                if s.siid != svc.siid and not self.excluded_service(s):
                    self.take(s, ent, "volume", "volume")
                    self.take(s, ent, "mute", "mute")
                    self.take(s, ent, "playing_state", "playing-state")
                    for role in _MEDIA_FALLBACK_ROLES:
                        self.take_action(s, ent, role, role)
        return True
    def _ref_prop(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecProperty | None:
        p = self._peek_prop(svc, *names)
        if p is not None:
            ent.props[role] = PropRef(p.siid, p.piid)
        return p
    def _ref_action(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecAction | None:
        for n in names:
            a = svc.action(n)
            if a is not None and self.ok_action(a):
                ent.actions[role] = ActionRef(a.siid, a.aiid)
                return a
        return None
    def _p_kettle(self, svc: SpecService, ent: EntityDesc) -> bool:
        tt = self._peek_prop(svc, "target-temperature")
        if tt is None:
            return False
        if not any(
            self._peek_prop(svc, name) is not None
            for name in ("auto-keep-warm", "keep-warm-temperature", "heat-mode", "boil-mode")
        ):
            return False
        # Reference properties/actions without claiming them so generic sensors,
        # numbers, switches, selects, and buttons remain available.
        ent.props["target_temperature"] = PropRef(tt.siid, tt.piid)
        for role, names in (
            ("current_temperature", ("temperature", "water-temperature")),
            ("status", ("status",)),
            ("auto_keep_warm", ("auto-keep-warm",)),
            ("keep_warm_temperature", ("keep-warm-temperature",)),
            ("keep_warm_time", ("keep-warm-time",)),
            ("target_mode", ("target-mode",)),
            ("heat_mode", ("heat-mode",)),
            ("boil_mode", ("boil-mode",)),
            ("stop_work", ("stop-work",)),
        ):
            self._ref_prop(svc, ent, role, *names)
        self._ref_action(svc, ent, "stop_work", "stop-work")
        if tt.value_range:
            ent.options["temp_range"] = (tt.value_range.min, tt.value_range.max, tt.value_range.step)
        ent.unit = ha_unit(tt.unit) or "°C"
        ent.options["kettle"] = True
        return True
    def _p_water_heater(self, svc: SpecService, ent: EntityDesc) -> bool:
        if svc.name == "kettle":
            return self._p_kettle(svc, ent)
        self.take(svc, ent, "on", "on")
        tt = self.take(svc, ent, "target_temperature", "target-temperature")
        if not (tt or "on" in ent.props):
            return False
        if tt and tt.value_range:
            ent.options["temp_range"] = (tt.value_range.min, tt.value_range.max, tt.value_range.step)
        ent.unit = ha_unit(tt.unit if tt else None) or "°C"
        self.take(svc, ent, "current_temperature", "temperature", "water-temperature")
        m = self.take(svc, ent, "mode", "mode")
        if m and m.value_list:
            ent.options["modes"] = [i.description for i in m.value_list]
        return True
    def _p_alarm_control_panel(self, svc: SpecService, ent: EntityDesc) -> bool:
        m = self.take(svc, ent, "mode", "arming-mode", "mode")
        if m is None or not m.value_list:
            if m is not None:
                self.used_props.discard((m.siid, m.piid))
                ent.props.pop("mode", None)
            return False
        states: dict[Any, str] = {}
        for item in m.value_list:
            d = f"{item.description} {item.value}".lower()
            if "home" in d or "stay" in d:
                states[item.value] = "armed_home"
            elif "away" in d:
                states[item.value] = "armed_away"
            elif "sleep" in d or "night" in d:
                states[item.value] = "armed_night"
            elif "basic" in d or "disarm" in d or "off" in d:
                states[item.value] = "disarmed"
        if "disarmed" not in states.values():
            return False
        ent.options["arm_states"] = states
        return True
    def _p_siren(self, svc: SpecService, ent: EntityDesc) -> bool:
        on = self.take(svc, ent, "on", "on", "alarm", "siren-on")
        vol_p = self.take(svc, ent, "volume", "volume", "alarm-volume")
        tone_p = self.take(svc, ent, "tone", "tone", "ringtone", "alarm-ringtone", "sound")
        dur_p = self.take(svc, ent, "duration", "duration", "alarm-time", "alarm-duration")
        self.take_action(svc, ent, "turn_on", "start-alarm", "turn-on", "ring")
        self.take_action(svc, ent, "turn_off", "stop-alarm", "turn-off", "mute")
        if on is None and "turn_on" not in ent.actions:
            return False
        if tone_p and tone_p.value_list:
            ent.options["available_tones"] = [i.description for i in tone_p.value_list]
        if vol_p and vol_p.value_range:
            ent.options["volume_range"] = (vol_p.value_range.min, vol_p.value_range.max)
        if dur_p and dur_p.value_range:
            ent.options["duration_range"] = (dur_p.value_range.min, dur_p.value_range.max)
        return True
    def _p_valve(self, svc: SpecService, ent: EntityDesc) -> bool:
        on = self.take(svc, ent, "on", "on", "switch-status", "valve-switch")
        motor = self.take(svc, ent, "motor", "motor-control")
        pos = self.take(svc, ent, "target_position", "target-position", "target-valve-position")
        cur = self.take(svc, ent, "position", "current-position", "valve-position")
        self.take_action(svc, ent, "open", "open", "open-valve")
        self.take_action(svc, ent, "close", "close", "close-valve")
        self.take_action(svc, ent, "stop", "stop", "pause")
        if not (on or motor or pos or cur or ent.actions):
            return False
        if motor and motor.value_list:
            cmds: dict[str, Any] = {}
            for item in motor.value_list:
                d = item.description.strip().lower()
                if any(w in d for w in _COVER_OPEN_WORDS):
                    cmds.setdefault("open", item.value)
                elif any(w in d for w in _COVER_CLOSE_WORDS):
                    cmds.setdefault("close", item.value)
                elif any(w in d for w in _COVER_STOP_WORDS):
                    cmds.setdefault("stop", item.value)
            if cmds:
                ent.options["motor_values"] = cmds
        if pos and pos.value_range:
            ent.options["position_range"] = (pos.value_range.min, pos.value_range.max)
        if cur and cur.value_range:
            ent.options["current_position_range"] = (cur.value_range.min, cur.value_range.max)
            ent.options.setdefault("position_range", (cur.value_range.min, cur.value_range.max))
        ent.options["reports_position"] = bool(pos or cur)
        self.take(svc, ent, "status", "status")
        hint = f"{svc.name} {getattr(self.spec.urn, 'name', '')}".lower()
        ent.device_class = "gas" if "gas" in hint else "water"
        return True
    def _p_update(self, svc: SpecService, ent: EntityDesc) -> bool:
        cur_v = self.take(svc, ent, "installed_version", "firmware-version", "current-version", "version")
        lat_v = self.take(svc, ent, "latest_version", "latest-firmware-version", "target-version", "new-version")
        prog = self.take(svc, ent, "progress", "upgrade-progress", "ota-progress", "progress")
        st = self.take(svc, ent, "in_progress", "ota-status", "upgrade-state", "status")
        self.take(svc, ent, "release_summary", "release-notes", "changelog", "firmware-description")
        act = self.take_action(svc, ent, "install", "start-upgrade", "upgrade", "ota-upgrade", "install")
        if not (lat_v or prog or act or (cur_v and st)):
            return False
        ent.primary = False
        ent.options.setdefault("entity_category", "config")
        return True

    def generic_prop(self, svc: SpecService, p: SpecProperty) -> None:
        forced = self.ov.prop_platform.get(f"{p.siid}:{p.piid}")
        platform = forced or self._generic_platform(p)
        if platform is None:
            return
        label = self._prefixed_item_label(svc, p.description or p.name)
        ent = EntityDesc(
            platform=platform,
            key=f"{platform.value}_{p.siid}_{p.piid}",
            name=label,
            siid=p.siid,
            props={"value": PropRef(p.siid, p.piid)},
            unit=ha_unit(p.unit),
        )
        p_norm = _norm_dash(p.name)
        default_cat = _default_entity_category(svc, p, p_norm=p_norm)
        if platform is Platform.SENSOR:
            if p.name in ("download-speed", "upload-speed") and not ent.unit:
                ent.unit = "B/s"
            elif p.name == "body-distance" and not ent.unit:
                ent.unit = "m"
            ent.device_class = sensor_class(p.name, ent.unit)
            if p.value_list:
                ent.device_class = "enum"
                ent.options["values"] = {i.value: i.description for i in p.value_list}
            elif p.is_numeric:
                if ent.unit is None and ent.device_class in _DEFAULT_CLASS_UNIT:
                    ent.unit = _DEFAULT_CLASS_UNIT[ent.device_class]
                if p.name in _TOTAL_INCREASING or ent.device_class in ("energy", "water", "gas"):
                    ent.options["state_class"] = "total_increasing"
                elif (
                    (
                        ent.device_class in _MEASUREMENT_DEVICE_CLASSES
                        and not (
                            default_cat == "diagnostic"
                            and ent.device_class not in ("voltage", "current", "battery", "temperature")
                        )
                        and not _INTERNAL_TEMP_RE.search(f"{p_norm} {p.description or ''}")
                    )
                    or p_norm in _MEASUREMENT_PROP_NAMES
                ):
                    ent.options["state_class"] = "measurement"
                step = p.value_range.step if p.value_range else None
                raw_step = p.name in _RAW_STEP_SENSORS and step is not None and step >= 1
                prec = None if raw_step else step_precision(step)
                if prec is not None:
                    ent.options["precision"] = prec
                if (
                    (p.name == "electric-power" or ent.device_class == "power")
                    and (p.unit or "").lower() in ("w", "watt", "")
                    and p.format != "float"
                    and p.transform is None
                    and "value_ratio" not in ent.options
                    and str(self.model or "").strip().lower() != "cuco.plug.v3"
                    and (
                        (
                            p.value_range is not None
                            and p.value_range.min >= 0
                            and p.value_range.max >= 100000
                            and (p.value_range.step is None or p.value_range.step >= 1)
                        )
                        or _has_centiwatt_desc(p.description)
                        or is_centiwatt_comment_prop(self.spec.urn.raw, p.siid, p.piid)
                    )
                ):
                    ent.options["value_ratio"] = 0.01
                    ent.options["precision"] = 2
        elif platform is Platform.BINARY_SENSOR:
            ent.device_class = _BINARY_CLASS.get(p.name)
        elif platform is Platform.TEXT:
            if p.value_range:
                ent.options["max_length"] = int(p.value_range.max)
        elif platform is Platform.TIME:
            ent.options["time_format"] = self._time_format(p) or ("minutes" if p.is_numeric else "hhmm")
        elif platform is Platform.SELECT:
            ent.options["values"] = {i.value: i.description for i in p.value_list}
        elif platform is Platform.NUMBER and p.value_range:
            r = p.value_range
            if (
                svc.name == "power-protect"
                and p.name == "power-value"
                and p.format != "float"
                and p.transform is None
                and r.min == 0
                and r.max == 163840000
                and (p.unit or "").lower() in ("", "none", "w", "watt")
            ):
                ent.unit = "W"
                ent.device_class = "power"
                ent.options.update(
                    min=r.min,
                    max=r.max,
                    step=65536,
                    value_ratio=1.0 / 65536.0,
                    precision=0,
                )
            else:
                ent.options.update(min=r.min, max=r.max, step=r.step or 1)
        if not self._has_primary and (
            (platform in (Platform.BINARY_SENSOR, Platform.SENSOR) and p_norm in _PRIMARY_SENSING_PROPS)
            or (
                platform is Platform.SWITCH
                and p_norm == "on"
                and default_cat is None
                and svc.name in _PRIMARY_ON_SERVICES
            )
        ):
            ent.primary = True
        if default_cat is not None:
            ent.options.setdefault("entity_category", default_cat)
        s_norm = _norm_dash(svc.name)
        if self.hide_non_standard and (
            not (is_standard(p.urn) and is_standard(svc.urn))
            or s_norm == "iv"
            or _INTERNAL_REGISTER_PROP_RE.search(p_norm) is not None
        ):
            ent.disabled = True
        sg = classify_settings_group(
            svc.name,
            p.name,
            p.description or "",
            platform,
            writable=bool(p.writable),
            value_range=p.value_range,
            value_list=p.value_list,
            unit=ent.unit,
            disabled=bool(ent.disabled),
            entity_category=ent.options.get("entity_category"),
        )
        if sg is not None:
            ent.options.setdefault("settings_group", sg)
        self.used_props.add((p.siid, p.piid))
        self.add(ent)
    @staticmethod
    def _default_action_params(svc: SpecService, a: SpecAction) -> list[Any]:
        """Build default parameter values for auto-exposed actions that declare scalar inputs."""
        params: list[Any] = []
        for piid in a.in_:
            p = svc.properties.get(piid)
            if p is None:
                params.append(1)
            elif p.value_list:
                params.append(p.value_list[0].value)
            elif p.value_range:
                lo, hi = p.value_range.min, p.value_range.max
                val = 1 if lo <= 1 <= hi else lo
                params.append(round(val) if p.format in INT_FORMATS else val)
            elif p.is_bool:
                params.append(True)
            elif p.is_numeric:
                params.append(1)
            else:
                params.append("")
        return params
    def notify_inputs(self, svc: SpecService, a: SpecAction) -> list[int] | None:
        """piids of an action whose inputs are all strings (play-text, execute-text ...)."""
        out = []
        for piid in a.in_:
            p = svc.properties.get(piid)
            if p is None or p.format != "string" or p.value_list:
                return None
            out.append(piid)
        return out or None
    @staticmethod
    def _time_format(p: SpecProperty) -> str | None:
        """``hhmm`` for "HH:MM" strings, ``minutes`` for minute-of-day numbers."""
        if not p.name.endswith("-time") or p.value_list:
            return None
        p_norm = _norm_dash(p.name)
        if any(k in p_norm for k in _TIME_SKIP_TOKENS):
            return None
        if p.format == "string":
            return "hhmm"
        if p.is_numeric and p.unit == "minutes" and p.value_range and p.value_range.max < 1440:
            return "minutes"
        return None
    @classmethod
    def _generic_platform(cls, p: SpecProperty) -> Platform | None:
        if p.writable:
            if p.is_bool:
                return Platform.SWITCH
            if cls._time_format(p):
                return Platform.TIME
            if p.value_list:
                return Platform.SELECT
            if p.is_numeric and p.value_range:
                return Platform.NUMBER
            if p.format == "string":
                return Platform.TEXT
            if p.readable:
                return Platform.SENSOR
            return None  # write-only, no shape (e.g. action input)
        if p.readable or p.notifiable:
            if p.is_bool:
                return Platform.BINARY_SENSOR
            # Read-only uint8 occupancy/contact/submersion props with exactly 2 distinct labels
            # (e.g. linp.sensor_occupy.es2: 0=No One, 1..255=Has One) are binary sensors.
            if p.name in _BINARY_CLASS and p.value_list:
                labels = {item.description.strip().lower() for item in p.value_list if item.description}
                if len(labels) == 2:
                    return Platform.BINARY_SENSOR
            return Platform.SENSOR
        return None
    def tracker(self, svc: SpecService) -> None:
        """Build a device_tracker entity for any service exposing latitude and longitude."""
        lat, lon = svc.prop("latitude"), svc.prop("longitude")
        if lat is None or lon is None or not self.ok_prop(lat) or not self.ok_prop(lon):
            return
        ent = EntityDesc(platform=Platform.DEVICE_TRACKER, key=f"tracker_{svc.siid}",
                         name=self.svc_label(svc), siid=svc.siid)
        self.take(svc, ent, "latitude", "latitude")
        self.take(svc, ent, "longitude", "longitude")
        self.take(svc, ent, "accuracy", "location-accuracy", "accuracy", "radius")
        self.take(svc, ent, "address", "current-address", "address")
        self.add(ent)
    def _peek_prop(self, svc: SpecService, *names: str) -> SpecProperty | None:
        for n in names:
            p = svc.prop(n)
            if p is not None and self.ok_prop(p):
                return p
        return None
    def camera(self, svc: SpecService) -> None:
        """Build a non-exclusive camera entity for camera-control, video-doorbell, or p2p-stream services."""
        forced: Platform | None = None
        has_override = False
        for k in (str(svc.siid), svc.name):
            if k in self.ov.service_platform:
                forced = self.ov.service_platform[k]
                has_override = True
                break
        if has_override and forced is not Platform.CAMERA:
            return
        if not has_override:
            if svc.name == "p2p-stream":
                if self.spec.services_named("camera-control") or self.spec.services_named("video-doorbell"):
                    return
            elif svc.name not in ("camera-control", "video-doorbell"):
                return

        props: dict[str, PropRef] = {}
        for role, names in _CAMERA_ROLE_MAP:
            p = self._peek_prop(svc, *names)
            if p is not None:
                props[role] = PropRef(p.siid, p.piid)
        if "battery_level" not in props:
            for b in self.spec.services_named("battery"):
                if not self.excluded_service(b):
                    bp = self._peek_prop(b, "battery-level")
                    if bp is not None:
                        props["battery_level"] = PropRef(bp.siid, bp.piid)
                        break

        actions: dict[str, ActionRef] = {}
        for aname in ("snapshot", "start-p2p", "start-p2p-stream", "stop-stream"):
            act = svc.action(aname)
            if act is not None and self.ok_action(act):
                actions[aname.replace("-", "_")] = ActionRef(act.siid, act.aiid)
        if svc.name != "p2p-stream":
            for p2p_svc in self.spec.services_named("p2p-stream"):
                if self.excluded_service(p2p_svc):
                    continue
                for aname in ("start-p2p-stream", "stop-stream", "start-p2p"):
                    akey = aname.replace("-", "_")
                    if akey in actions:
                        continue
                    act = p2p_svc.action(aname)
                    if act is not None and self.ok_action(act):
                        actions[akey] = ActionRef(act.siid, act.aiid)

        has_camera_signal = (
            has_override
            or (svc.name in ("video-doorbell", "p2p-stream") and bool(props or actions))
            or any(r in props for r in _CAMERA_SIGNAL_ROLES)
            or bool(actions)
        )
        if not has_camera_signal:
            return

        self.add(
            EntityDesc(
                platform=Platform.CAMERA,
                key=f"camera_{svc.siid}",
                name=self.svc_label(svc),
                siid=svc.siid,
                props=props,
                actions=actions,
                primary=True,
            )
        )
    def build(self) -> list[EntityDesc]:
        is_router_dev = getattr(self.spec.urn, "name", "") == "router"
        services = [s for s in self.spec.services.values() if not self.excluded_service(s)]
        for svc in services:
            pf = self.primary_platform(svc)
            if pf is not None and pf is not Platform.CAMERA:
                self.build_primary(svc, pf)
        for svc in services:
            self.tracker(svc)
        for svc in services:
            self.camera(svc)
        # props only used as action input are not entities
        action_inputs = {
            (a.siid, piid)
            for s in services
            for a in s.actions.values()
            for piid in a.in_
        }
        dev_name = (self.spec.urn.name or "").lower()
        dev_is_feeder = "feeder" in dev_name or "pet" in dev_name
        for svc in services:
            if svc.name in _INTERNAL_CAMERA_SERVICES:
                continue
            multi_btn_plans: dict[int, _MultiBtnEventPlan] = {}
            for e in svc.events.values():
                if not self.ok_event(e):
                    continue
                plan = _parse_multi_button_event(svc, e)
                if plan is not None:
                    multi_btn_plans[e.eiid] = plan
            if multi_btn_plans and svc.name == "customized-service-for-ble":
                # Suppress raw uint32 sensor(s) mirroring the customized button event service.
                for p in svc.properties.values():
                    if (
                        p.format == "uint32"
                        and not p.writable
                        and (p.name.startswith("customized-property") or p.name.startswith("customized-argument"))
                    ):
                        self.used_props.add((p.siid, p.piid))
            if svc.name != "virtual-service":
                for p in svc.properties.values():
                    if not self.ok_prop(p):
                        continue
                    if (p.siid, p.piid) in action_inputs and not p.readable:
                        continue
                    if is_router_dev and p.name in ("connected-device-list", "connect-device-ids", "device-inactive-config"):
                        continue
                    self.generic_prop(svc, p)
            svc_low = svc.name.lower()
            is_feeder = dev_is_feeder or "feeder" in svc_low or "pet" in svc_low
            for a in svc.actions.values():
                if not self.ok_action(a):
                    continue
                name = self._prefixed_item_label(svc, a.description or a.name)
                hidden = self.hide_non_standard and not is_standard(a.urn)
                is_pet_feed = is_feeder and a.name in _PET_FEED_ACTIONS
                if a.in_:
                    inputs = self.notify_inputs(svc, a)
                    if inputs is not None:
                        self.used_actions.add((a.siid, a.aiid))
                        n_opts: dict[str, Any] = {"inputs": inputs}
                        n_sg = classify_settings_group(
                            svc.name, a.name, a.description or "", Platform.NOTIFY, disabled=hidden
                        )
                        if n_sg is not None:
                            n_opts["settings_group"] = n_sg
                        self.add(EntityDesc(
                            platform=Platform.NOTIFY,
                            key=f"notify_{a.siid}_{a.aiid}",
                            name=name,
                            siid=a.siid,
                            actions={"notify": ActionRef(a.siid, a.aiid)},
                            options=n_opts,
                            disabled=hidden,
                        ))
                        continue
                    if not is_pet_feed:
                        continue   # structured input: reachable through the call_action service
                self.used_actions.add((a.siid, a.aiid))
                opts = {"params": self._default_action_params(svc, a)} if (is_pet_feed and a.in_) else {}
                b_disabled = False if is_pet_feed else hidden
                a_desc = a.description or ""
                if _DEVICE_SETTING_BUTTON_RE.search(f"{svc.name} {a.name} {a_desc}"):
                    opts["entity_category"] = "config"
                    opts["settings_group"] = "device"
                else:
                    b_sg = classify_settings_group(
                        svc.name,
                        a.name,
                        a_desc,
                        Platform.BUTTON,
                        disabled=b_disabled,
                        entity_category=opts.get("entity_category"),
                        _check_button_re=("_" in svc.name or "_" in a.name),
                    )
                    if b_sg is not None:
                        opts["settings_group"] = b_sg
                self.add(EntityDesc(
                    platform=Platform.BUTTON,
                    key=f"button_{a.siid}_{a.aiid}",
                    name=name,
                    siid=a.siid,
                    actions={"press": ActionRef(a.siid, a.aiid)},
                    options=opts,
                    disabled=b_disabled,
                ))
            mirror_props = [
                [svc.siid, p.piid]
                for p in svc.properties.values()
                if p.format == "uint32" and not p.writable and p.name.startswith("customized-property")
            ]
            for e in svc.events.values():
                if not self.ok_event(e):
                    continue
                plan = multi_btn_plans.get(e.eiid)
                if plan is not None:
                    for btn_idx in plan.button_indices:
                        val_map = {
                            str(val): etype
                            for val, (b_idx, etype) in plan.value_map.items()
                            if b_idx == btn_idx
                        }
                        ev_opts: dict[str, Any] = {
                            "event_types": list(plan.event_types),
                            "type_arg": plan.arg_piid,
                            "value_map": val_map,
                            "button_index": btn_idx,
                            "device_class": "button",
                            "arguments": list(e.arguments),
                        }
                        if mirror_props:
                            ev_opts["source_props"] = [list(r) for r in mirror_props]
                        self.add(EntityDesc(
                            platform=Platform.EVENT,
                            key=f"button_{btn_idx}",
                            name=f"Button {btn_idx}",
                            siid=e.siid,
                            events={"event": EventRef(e.siid, e.eiid)},
                            device_class="button",
                            options=ev_opts,
                            primary=(btn_idx == plan.button_indices[0] and not self._has_primary),
                            disabled=False,
                        ))
                    continue
                ev_opts = {"event_type": e.name, "arguments": list(e.arguments)}
                if _norm_dash(e.name) in _DIAGNOSTIC_EVENTS:
                    ev_opts["entity_category"] = "diagnostic"
                self.add(EntityDesc(
                    platform=Platform.EVENT,
                    key=f"event_{e.siid}_{e.eiid}",
                    name=self._prefixed_item_label(svc, e.description or e.name),
                    siid=e.siid,
                    events={"event": EventRef(e.siid, e.eiid)},
                    options=ev_opts,
                    disabled=self.hide_non_standard and not is_standard(e.urn),
                ))
        return self.entities


_PRIMARY_BUILDERS = {
    Platform.SWITCH: _Builder._p_switch,
    Platform.LIGHT: _Builder._p_light,
    Platform.CLIMATE: _Builder._p_climate,
    Platform.FAN: _Builder._p_fan,
    Platform.COVER: _Builder._p_cover,
    Platform.HUMIDIFIER: _Builder._p_humidifier,
    Platform.VACUUM: _Builder._p_vacuum,
    Platform.LOCK: _Builder._p_lock,
    Platform.MEDIA_PLAYER: _Builder._p_media_player,
    Platform.WATER_HEATER: _Builder._p_water_heater,
    Platform.ALARM_CONTROL_PANEL: _Builder._p_alarm_control_panel,
    Platform.SIREN: _Builder._p_siren,
    Platform.VALVE: _Builder._p_valve,
    Platform.UPDATE: _Builder._p_update,
}


IR_REMOTE_MODELS: tuple[str, ...] = (
    "chuangmi.remote.",
    "chuangmi.ir.",
    "xiaomi.ir.",
    "miir.",
)


def is_ir_remote_model(model: str) -> bool:
    """True for universal IR blasters / miio IR hubs that speak ``miIO.ir_play`` / ``ir_learn``."""
    return (model or "").strip().lower().startswith(IR_REMOTE_MODELS)


def ir_remote_desc(name: str = "IR Remote") -> EntityDesc:
    """Synthetic ``remote`` entity description for a miio IR blaster hub."""
    return EntityDesc(
        platform=Platform.REMOTE,
        key="ir_remote",
        name=name or "IR Remote",
        siid=0,
        primary=True,
        options={"ir_remote": True},
    )


def _is_central_virtual_service(svc: SpecService) -> bool:
    """True for standard MIoT Central Hub virtual-service (000078E0 / emit-virtual-event)."""
    if svc.name != "virtual-service":
        return False
    if str(getattr(svc.urn, "value", "") or "").upper() == "000078E0":
        return True
    return any(a.name == "emit-virtual-event" for a in svc.actions.values())


def _is_router_device(spec: DeviceSpec, model: str) -> bool:
    ml = (model or "").lower()
    return getattr(spec.urn, "name", "") == "router" or ".router." in ml or "minet" in ml


def _apply_router_defaults(spec: DeviceSpec, model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Demote router indicator lights, noisy events, and diagnostic stats while keeping central virtual events active."""
    if not _is_router_device(spec, model):
        return ents
    for ent in ents:
        svc = spec.services.get(ent.siid)
        if svc is not None and _is_central_virtual_service(svc):
            continue
        is_indicator = bool(svc and svc.name == "indicator-light") or ent.options.get("entity_category") == "config"
        if ent.platform is Platform.LIGHT and is_indicator:
            ent.primary = False
            ent.disabled = True
        elif ent.platform is Platform.EVENT:
            ent.disabled = True
            ent.options.setdefault("entity_category", "diagnostic")
        elif ent.platform is Platform.SENSOR:
            ent.options.setdefault("entity_category", "diagnostic")
    return ents


def _finalize_entities(spec: DeviceSpec, model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Apply router defaults and reconcile ``settings_group`` after customizes overrides."""
    ents = _apply_router_defaults(spec, model, ents)
    for ent in ents:
        cur_sg = ent.options.get("settings_group")
        if cur_sg == "noise" and not ent.disabled:
            ent.options.pop("settings_group", None)
            cur_sg = None
        if cur_sg is not None or ent.primary:
            continue
        if ent.platform in (Platform.EVENT, Platform.DEVICE_TRACKER):
            continue
        if ent.platform in (Platform.SENSOR, Platform.BINARY_SENSOR) and not ent.disabled:
            continue
        svc = spec.services.get(ent.siid)
        svc_name = svc.name if svc is not None else ""
        ref = ent.props.get("value") or ent.props.get("on")
        prop = svc.properties.get(ref.piid) if (svc is not None and ref is not None) else None
        prop_name = prop.name if prop is not None else ent.key
        desc = (prop.description if prop is not None else "") or ent.name
        sg = classify_settings_group(
            svc_name,
            prop_name,
            desc,
            ent.platform,
            writable=bool(prop.writable) if prop is not None else ent.platform is Platform.BUTTON,
            value_range=prop.value_range if prop is not None else None,
            value_list=prop.value_list if prop is not None else (),
            unit=ent.unit,
            disabled=bool(ent.disabled),
            entity_category=ent.options.get("entity_category"),
        )
        if sg is not None:
            ent.options["settings_group"] = sg
    return ents


def _append_s400_entities(model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Append virtual S400 body composition scale sensors without duplicating existing ones."""
    if not is_s400_model(model):
        return ents
    existing_keys = {e.key for e in ents}
    existing_refs = {(r.siid, r.piid) for e in ents for r in e.props.values()}
    has_primary = any(e.primary for e in ents)
    for piid, name, unit, dc, sc, prec in S400_SENSOR_DEFS:
        key = f"sensor_{S400_VIRTUAL_SIID}_{piid}"
        ref = (S400_VIRTUAL_SIID, piid)
        if key in existing_keys or ref in existing_refs:
            continue
        is_primary = (piid == 31) and not has_primary
        if is_primary:
            has_primary = True
        ents.append(EntityDesc(
            platform=Platform.SENSOR,
            key=key,
            name=name,
            siid=S400_VIRTUAL_SIID,
            props={"value": PropRef(S400_VIRTUAL_SIID, piid)},
            device_class=dc,
            unit=unit,
            options={"state_class": sc, "precision": prec},
            primary=is_primary,
        ))
    return ents


def build_entities(
    spec: DeviceSpec,
    model: str = "",
    overrides: Overrides | None = None,
    *,
    customizes: bool = True,
    hide_non_standard: bool = True,
) -> list[EntityDesc]:
    """Return entity descriptions for one device.

    With ``overrides=None`` (what :class:`unihome.core.hub.Hub` passes by default) and a known
    ``model``, the per-model customizations in :mod:`unihome.core.customizes` are applied on
    top of the spec rules. Hand written :data:`MODEL_OVERRIDES` for the model take precedence
    over the customizations. Explicit ``overrides`` (a mapping, may be empty) run the spec
    rules with exactly those overrides and nothing else.

    ``hide_non_standard`` disables (but still describes) generic entities whose element or
    service comes from a vendor namespace instead of ``miot-spec-v2``.
    """
    if overrides is None:
        hand = _matching_overrides(model, MODEL_OVERRIDES) if (model and MODEL_OVERRIDES) else []
        if model and customizes and not hand:
            ents = _with_customizes(spec, model)
            if ents is not None:
                if not hide_non_standard:
                    for e in ents:
                        e.disabled = False
                    return _append_s400_entities(model, _finalize_entities(spec, model, ents))
                return _append_s400_entities(model, ents)
        ents = _Builder(spec, _merge(hand), hide_non_standard, model).build()
        ents = _finalize_entities(spec, model, ents) if _is_router_device(spec, model) else ents
        return _append_s400_entities(model, ents)
    ovs = _matching_overrides(model, overrides) if (model and overrides) else []
    ents = _Builder(spec, _merge(ovs), hide_non_standard, model).build()
    ents = _finalize_entities(spec, model, ents) if _is_router_device(spec, model) else ents
    return _append_s400_entities(model, ents)


def _with_customizes(spec: DeviceSpec, model: str) -> list[EntityDesc] | None:
    """Spec rules plus the shipped per-model data; ``None`` when that data is unusable."""
    try:
        from unihome.core.customizes.apply import build_entities_for_model
    except ImportError:
        return None
    try:
        return build_entities_for_model(spec, model)
    except Exception:  # bad data must never cost the user the device
        _LOG.exception("customizations failed for %s; using plain spec rules", model)
        return None
