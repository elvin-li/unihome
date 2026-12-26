"""Authoritative ecosystem device mapping rules derived from HA Core 2026.12 & Matter 1.4."""

from __future__ import annotations



from collections.abc import Iterable, Mapping
import re
from typing import TYPE_CHECKING, Any

from unihome.platforms.matter_bridge import EntitySnapshot, map_entity_to_matter
from unihome.platforms.matter_bridge.mapper import _COLOR_MODES

from ..._util import safe_int as _safe_int

if TYPE_CHECKING:
    from .engine import EntityRecord
# Exact HA Core homekit/type_sensors.py binary_sensor -> (Service, Characteristic) map
HOMEKIT_BINARY_SENSOR_SERVICES: dict[str, tuple[str, str]] = {
    "co": ("CarbonMonoxideSensor", "CarbonMonoxideDetected"),
    "carbon_monoxide": ("CarbonMonoxideSensor", "CarbonMonoxideDetected"),
    "gas": ("CarbonMonoxideSensor", "CarbonMonoxideDetected"),
    "smoke": ("SmokeSensor", "SmokeDetected"),
    "moisture": ("LeakSensor", "LeakDetected"),
    "door": ("ContactSensor", "ContactSensorState"),
    "window": ("ContactSensor", "ContactSensorState"),
    "opening": ("ContactSensor", "ContactSensorState"),
    "garage_door": ("ContactSensor", "ContactSensorState"),
    "motion": ("MotionSensor", "MotionDetected"),
    "occupancy": ("OccupancySensor", "OccupancyDetected"),
}
# Exact HA Core homekit/accessories.py supported sensor device_classes
HOMEKIT_SUPPORTED_SENSOR_CLASSES: frozenset[str] = frozenset({
    "temperature",
    "humidity",
    "pm25",
    "pm10",
    "nitrogen_dioxide",
    "volatile_organic_compounds",
    "ozone",
    "sulphur_dioxide",
    "gas",
    "carbon_monoxide",
    "carbon_dioxide",
    "illuminance",
})
# Exact HA Core google_assistant/const.py + trait.py supported sensor/binary_sensor classes
GOOGLE_SUPPORTED_SENSOR_CLASSES: frozenset[str] = frozenset({
    "temperature",
    "humidity",
    "aqi",
    "carbon_monoxide",
    "carbon_dioxide",
    "pm25",
    "pm10",
    "volatile_organic_compounds",
})
GOOGLE_SUPPORTED_BINARY_CLASSES: frozenset[str] = frozenset({
    "door",
    "window",
    "opening",
    "garage_door",
    "lock",
    "smoke",
    "carbon_monoxide",
    "moisture",
})
MATTER_SUPPORTED_SENSOR_CLASSES: frozenset[str] = frozenset({
    "temperature",
    "humidity",
    "illuminance",
    "pressure",
    "atmospheric_pressure",
    "pm25",
    "pm10",
    "carbon_dioxide",
    "carbon_monoxide",
    "volatile_organic_compounds",
    "volatile_organic_compounds_parts",
    "nitrogen_dioxide",
    "ozone",
    "sulphur_dioxide",
    "aqi",
    "power",
    "energy",
    "voltage",
    "current",
    "battery",
    "volume_flow_rate",
})
MATTER_SUPPORTED_BINARY_CLASSES: frozenset[str] = frozenset({
    "door",
    "window",
    "opening",
    "garage_door",
    "motion",
    "occupancy",
    "presence",
    "moisture",
    "smoke",
    "carbon_monoxide",
    "gas",
    "rain",
    "cold",
    "doorbell",
})
SAFETY_BINARY_CLASSES_BY_TARGET: dict[str, frozenset[str]] = {
    "homekit": frozenset({"smoke", "gas", "moisture", "door", "window", "opening", "garage_door", "carbon_monoxide"}),
    "google_assistant": frozenset({"smoke", "moisture", "door", "window", "opening", "garage_door", "carbon_monoxide"}),
    "matter_bridge": frozenset({"smoke", "gas", "moisture", "door", "window", "opening", "garage_door", "carbon_monoxide", "rain", "cold"}),
}
CLIMATE_SENSOR_CLASSES_BY_TARGET: dict[str, frozenset[str]] = {
    "homekit": frozenset({"temperature", "humidity", "pm25", "pm10", "carbon_dioxide", "volatile_organic_compounds", "nitrogen_dioxide", "ozone", "sulphur_dioxide", "illuminance"}),
    "google_assistant": frozenset({"temperature", "humidity", "aqi", "pm25", "pm10", "carbon_dioxide", "volatile_organic_compounds"}),
    "matter_bridge": frozenset({"temperature", "humidity", "pm25", "pm10", "carbon_dioxide", "aqi", "volatile_organic_compounds", "volatile_organic_compounds_parts", "nitrogen_dioxide", "ozone", "sulphur_dioxide", "illuminance", "pressure", "atmospheric_pressure"}),
}
_GOOGLE_DOMAIN_TYPES: dict[str, str] = {
    "alarm_control_panel": "SECURITYSYSTEM",
    "binary_sensor": "SENSOR",
    "button": "SCENE",
    "camera": "CAMERA",
    "climate": "THERMOSTAT",
    "cover": "BLINDS",
    "fan": "FAN",
    "group": "SWITCH",
    "humidifier": "HUMIDIFIER",
    "input_boolean": "SWITCH",
    "input_button": "SCENE",
    "input_select": "SENSOR",
    "lawn_mower": "MOWER",
    "light": "LIGHT",
    "lock": "LOCK",
    "media_player": "SETTOP",
    "scene": "SCENE",
    "script": "SCENE",
    "select": "SENSOR",
    "sensor": "SENSOR",
    "switch": "SWITCH",
    "vacuum": "VACUUM",
    "valve": "VALVE",
    "water_heater": "WATERHEATER",
}
_GOOGLE_DEVICE_CLASS_TYPES: dict[tuple[str, str], str] = {
    ("binary_sensor", "door"): "DOOR",
    ("binary_sensor", "lock"): "SENSOR",
    ("binary_sensor", "opening"): "SENSOR",
    ("binary_sensor", "window"): "WINDOW",
    ("binary_sensor", "garage_door"): "GARAGE",
    ("binary_sensor", "smoke"): "SMOKE_DETECTOR",
    ("binary_sensor", "carbon_monoxide"): "CARBON_MONOXIDE_DETECTOR",
    ("binary_sensor", "co"): "CARBON_MONOXIDE_DETECTOR",
    ("cover", "awning"): "AWNING",
    ("cover", "curtain"): "CURTAIN",
    ("cover", "door"): "DOOR",
    ("cover", "garage"): "GARAGE",
    ("cover", "gate"): "GATE",
    ("cover", "shutter"): "SHUTTER",
    ("cover", "window"): "WINDOW",
    ("event", "doorbell"): "DOORBELL",
    ("humidifier", "dehumidifier"): "DEHUMIDIFIER",
    ("humidifier", "humidifier"): "HUMIDIFIER",
    ("media_player", "receiver"): "AUDIO_VIDEO_RECEIVER",
    ("media_player", "speaker"): "SPEAKER",
    ("media_player", "tv"): "TV",
    ("media_player", "projector"): "TV",
    ("sensor", "aqi"): "SENSOR",
    ("sensor", "humidity"): "SENSOR",
    ("sensor", "temperature"): "SENSOR",
    ("switch", "outlet"): "OUTLET",
    ("switch", "switch"): "SWITCH",
}
PLUG_HINT_RE = re.compile(
    r"plug|outlet|socket|power[_ -]?strip|powerbar|cmpower|排插|插座|插排|插线板|接线板|拖线板|总开关|电源",
    re.I,
)
_AIR_PURIFIER_RE = re.compile(r"air[_ -]?purifier|airpurifier|airfresh|空气净化器|空净|新风机?", re.I)
_VALVE_SWITCH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sprinkler|喷淋|灌溉", re.I), "sprinkler"),
    (re.compile(r"shower|花洒|淋浴", re.I), "shower"),
    (re.compile(r"faucet|水龙头", re.I), "faucet"),
    (re.compile(r"水阀|电磁阀|阀门|\bvalve\b", re.I), "valve"),
)
_DEHUMIDIFIER_HINT_RE = re.compile(r"除湿|dehum|derh", re.I)
_CURTAIN_HINT_RE = re.compile(r"窗帘|curtain|drape", re.I)
_GARAGE_HINT_RE = re.compile(r"车库|garage", re.I)
_GATE_HINT_RE = re.compile(r"大门|庭院门|\bgate\b", re.I)
_SPEAKER_HINT_RE = re.compile(r"homepod|音箱|speaker|nest\s*(?:hub|mini|audio)", re.I)
_TV_HINT_RE = re.compile(r"电视|\btv\b|projector|投影", re.I)
_PUMP_HINT_RE = re.compile(r"\bpump\b|循环泵|水泵", re.I)
_FILTER_LIFE_RE = re.compile(r"filter.*life|滤芯.*(?:寿命|剩余)", re.I)
_FILTER_IND_RE = re.compile(r"filter|滤芯", re.I)
_OBSTRUCTION_RE = re.compile(r"obstruction|障碍|遇阻", re.I)
_ACTIVATE_ONLY_DOMAINS = frozenset({"button", "input_button", "scene", "script"})
_MEDIA_ACTIVE_FEATURES = 0x5189  # TURN_ON | TURN_OFF | PLAY | PAUSE | STOP | VOLUME_MUTE
_HOMEKIT_ATTACHABLE_SENSOR_CLASSES = frozenset({"battery"})
_HOMEKIT_ATTACHABLE_BINARY_CLASSES = frozenset({"battery_charging"})
_APPLIANCE_SEMANTIC_RULES: tuple[tuple[re.Pattern[str], str, str, list[str], str], ...] = (
    (re.compile(r"洗碗机|dishwasher|sjs\d", re.I), "dishwasher", "DISHWASHER", ["OnOff", "StartStop", "RunCycle"], "0x0075 Dishwasher"),
    (re.compile(r"烘干机|干衣机|dryer", re.I), "dryer", "DRYER", ["OnOff", "StartStop", "RunCycle"], "0x007C LaundryDryer"),
    (re.compile(r"洗衣机|washer|minij\.washer", re.I), "washer", "WASHER", ["OnOff", "StartStop", "RunCycle"], "0x0073 LaundryWasher"),
    (re.compile(r"冰箱|fridge|refrigerator", re.I), "refrigerator", "REFRIGERATOR", ["TemperatureControl", "Modes"], "0x0070 Refrigerator"),
    (re.compile(r"养生壶|电水壶|水壶|kettle|health[_ -]?pot", re.I), "kettle", "KETTLE", ["OnOff", "TemperatureControl", "Modes"], "0x0078 Cooktop"),
    (re.compile(r"电饭煲|电压力锅|multicooker|cooker", re.I), "cooker", "MULTICOOKER", ["OnOff", "StartStop", "Modes"], "0x0078 Cooktop"),
    (re.compile(r"烤箱|蒸烤|oven", re.I), "oven", "OVEN", ["OnOff", "TemperatureControl", "StartStop"], "0x007B Oven"),
    (re.compile(r"微波炉|microwave", re.I), "microwave", "MICROWAVE", ["OnOff", "StartStop", "Timer"], "0x0079 MicrowaveOven"),
    (re.compile(r"油烟机|吸油烟机|hood", re.I), "range_hood", "HOOD", ["OnOff", "FanSpeed"], "0x007A ExtractorHood"),
    (re.compile(r"咖啡机|coffee", re.I), "coffee_maker", "COFFEE_MAKER", ["OnOff", "StartStop"], "0x0078 Cooktop"),
    (re.compile(r"净水器|饮水机|waterpuri", re.I), "water_purifier", "WATERPURIFIER", ["OnOff", "Modes"], "0x0042 WaterValve"),
    (re.compile(r"洗地机|擦地机|scrubber", re.I), "floor_scrubber", "MOP", ["OnOff", "StartStop", "Dock"], "0x0074 RoboticVacuumCleaner"),
    (re.compile(r"鱼缸|aquarium|fish[_ -]?tank", re.I), "aquarium", "AQUARIUM", ["OnOff", "TemperatureControl"], "0x0303 Pump"),
)
_FUTURE_SENSOR_MAP: dict[str, tuple[str, str, list[str], str]] = {
    "temperature": ("temperature_sensor", "SENSOR", ["TemperatureControl"], "0x0302 TemperatureSensor"),
    "humidity": ("humidity_sensor", "SENSOR", ["HumiditySetting"], "0x0307 HumiditySensor"),
    "pm25": ("air_quality_sensor", "AIR_FRESHENER", ["SensorState"], "0x002C AirQualitySensor"),
    "pm10": ("air_quality_sensor", "AIR_FRESHENER", ["SensorState"], "0x002C AirQualitySensor"),
    "pm1": ("air_quality_sensor", "AIR_QUALITY_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "aqi": ("air_quality_sensor", "AIR_QUALITY_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "carbon_dioxide": ("co2_sensor", "SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "carbon_monoxide": ("co_sensor", "SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "volatile_organic_compounds": ("voc_sensor", "SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "volatile_organic_compounds_parts": ("voc_sensor", "VOC_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "nitrogen_dioxide": ("no2_sensor", "AIR_QUALITY_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "ozone": ("ozone_sensor", "AIR_QUALITY_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "sulphur_dioxide": ("so2_sensor", "AIR_QUALITY_SENSOR", ["SensorState"], "0x002C AirQualitySensor"),
    "illuminance": ("illuminance_sensor", "LIGHT_SENSOR", ["SensorState"], "0x0106 LightSensor"),
    "pressure": ("pressure_sensor", "PRESSURE_SENSOR", ["SensorState"], "0x0305 PressureSensor"),
    "atmospheric_pressure": ("pressure_sensor", "PRESSURE_SENSOR", ["SensorState"], "0x0305 PressureSensor"),
    "power": ("power_sensor", "ENERGY_SENSOR", ["EnergyStorage"], "0x0510 ElectricalSensor"),
    "energy": ("energy_sensor", "ENERGY_SENSOR", ["EnergyStorage"], "0x0510 ElectricalSensor"),
    "voltage": ("voltage_sensor", "ENERGY_SENSOR", ["SensorState"], "0x0510 ElectricalSensor"),
    "current": ("current_sensor", "ENERGY_SENSOR", ["SensorState"], "0x0510 ElectricalSensor"),
    "battery": ("battery_sensor", "BATTERY_SENSOR", ["EnergyStorage"], "0x0011 PowerSource"),
    "volume_flow_rate": ("flow_sensor", "FLOW_SENSOR", ["SensorState"], "0x0306 FlowSensor"),
}
_FUTURE_BINARY_MAP: dict[str, tuple[str, str, list[str], str]] = {
    "door": ("door_sensor", "DOOR", ["OpenClose"], "0x0015 ContactSensor"),
    "window": ("window_sensor", "WINDOW", ["OpenClose"], "0x0015 ContactSensor"),
    "opening": ("opening_sensor", "SENSOR", ["OpenClose"], "0x0015 ContactSensor"),
    "garage_door": ("garage_sensor", "GARAGE", ["OpenClose"], "0x0015 ContactSensor"),
    "lock": ("lock_sensor", "SENSOR", ["OpenClose"], "0x0015 ContactSensor"),
    "smoke": ("smoke_sensor", "SMOKE_DETECTOR", ["SensorState"], "0x0076 SmokeCOAlarm"),
    "carbon_monoxide": ("co_sensor", "CARBON_MONOXIDE_DETECTOR", ["SensorState"], "0x0076 SmokeCOAlarm"),
    "co": ("co_sensor", "CARBON_MONOXIDE_DETECTOR", ["SensorState"], "0x0076 SmokeCOAlarm"),
    "gas": ("gas_sensor", "GAS_SENSOR", ["SensorState"], "0x0076 SmokeCOAlarm"),
    "moisture": ("leak_sensor", "SENSOR", ["SensorState"], "0x0043 WaterLeakDetector"),
    "motion": ("motion_sensor", "MOTION_SENSOR", ["ObjectDetection"], "0x0107 OccupancySensor"),
    "occupancy": ("occupancy_sensor", "OCCUPANCY_SENSOR", ["ObjectDetection"], "0x0107 OccupancySensor"),
    "presence": ("presence_sensor", "OCCUPANCY_SENSOR", ["ObjectDetection"], "0x0107 OccupancySensor"),
    "rain": ("rain_sensor", "RAIN_SENSOR", ["SensorState"], "0x0044 RainSensor"),
    "cold": ("freeze_sensor", "FREEZE_SENSOR", ["SensorState"], "0x0041 WaterFreezeDetector"),
    "doorbell": ("doorbell_sensor", "DOORBELL", ["ObjectDetection"], "0x0148 Doorbell"),
    "battery_charging": ("battery_charging_sensor", "BATTERY_SENSOR", ["EnergyStorage"], "0x0011 PowerSource"),
}
def _merged_attrs(rec: EntityRecord) -> dict[str, Any]:
    merged: dict[str, Any] = dict(rec.capabilities) if isinstance(rec.capabilities, dict) or rec.capabilities else {}
    if rec.attributes:
        merged.update(rec.attributes)
    return merged
def _text_blob(rec: EntityRecord) -> str:
    return f"{rec.entity_id} {rec.name} {rec.raw_name} {rec.device_name} {rec.model}"
def _infer_fan_config_type(rec: EntityRecord) -> str:
    if _AIR_PURIFIER_RE.search(_text_blob(rec)):
        return "air_purifier"
    return "fan"
def _infer_switch_config_type(rec: EntityRecord) -> str:
    txt = _text_blob(rec)
    if rec.device_class == "outlet" or PLUG_HINT_RE.search(txt):
        return "outlet"
    for pat, vtype in _VALVE_SWITCH_PATTERNS:
        if pat.search(txt):
            return vtype
    return "switch"
def discover_homekit_linked_sensors(
    primary: EntityRecord,
    cluster_members: Iterable[EntityRecord],
) -> dict[str, str]:
    """Find HA HomeKit ``CONF_LINKED_*`` companion entities inside the same device cluster."""
    linked: dict[str, str] = {}
    members = [
        m
        for m in cluster_members
        if m.entity_id != primary.entity_id and not m.disabled_by and not m.hidden_by
    ]
    if not members:
        return linked

    def _pick(domain: str, *, dc: str = "", name_re: re.Pattern[str] | None = None, allow_diag: bool = False) -> str:
        for m in sorted(members, key=lambda r: r.entity_id):
            if m.domain != domain:
                continue
            if not allow_diag and m.entity_category in ("config", "diagnostic"):
                continue
            if dc and m.device_class == dc:
                return m.entity_id
            if name_re is not None and name_re.search(f"{m.entity_id} {m.name} {m.raw_name}"):
                return m.entity_id
        return ""

    if bat := _pick("sensor", dc="battery", allow_diag=True):
        linked["linked_battery_sensor"] = bat
    if chg := _pick("binary_sensor", dc="battery_charging", allow_diag=True):
        linked["linked_battery_charging_sensor"] = chg

    if primary.domain == "humidifier":
        if hum := _pick("sensor", dc="humidity"):
            linked["linked_humidity_sensor"] = hum
    elif primary.domain == "fan" and _infer_fan_config_type(primary) == "air_purifier":
        if pm25 := _pick("sensor", dc="pm25"):
            linked["linked_pm25_sensor"] = pm25
        if hum := _pick("sensor", dc="humidity"):
            linked["linked_humidity_sensor"] = hum
        if temp := _pick("sensor", dc="temperature"):
            linked["linked_temperature_sensor"] = temp
        if flife := _pick("sensor", name_re=_FILTER_LIFE_RE, allow_diag=True):
            linked["linked_filter_life_level_sensor"] = flife
        if find := _pick("binary_sensor", name_re=_FILTER_IND_RE, allow_diag=True):
            linked["linked_filter_change_indication_binary_sensor"] = find
    elif primary.domain == "cover":
        if obs := _pick("binary_sensor", name_re=_OBSTRUCTION_RE):
            linked["linked_obstruction_sensor"] = obs
    elif primary.domain == "camera":
        if mot := (_pick("binary_sensor", dc="motion") or _pick("binary_sensor", dc="occupancy")):
            linked["linked_motion_sensor"] = mot
        if db := (_pick("binary_sensor", dc="doorbell") or _pick("event", dc="doorbell")):
            linked["linked_doorbell_sensor"] = db
    elif primary.domain == "lock":
        if db := (_pick("binary_sensor", dc="doorbell") or _pick("event", dc="doorbell")):
            linked["linked_doorbell_sensor"] = db

    return linked
def resolve_semantic_profile(rec: EntityRecord) -> dict[str, Any]:
    """Return canonical category, subtype, and future Google/Matter schema hints."""
    dom = rec.domain
    dc = rec.device_class
    attrs = _merged_attrs(rec)
    txt = _text_blob(rec)
    hk_attach_only = False

    if dom == "light":
        modes = {str(m).lower() for m in (attrs.get("supported_color_modes") or ()) if m is not None}
        if modes & _COLOR_MODES:
            st, fmt = "color_light", "0x010D ExtendedColorLight"
        elif "color_temp" in modes:
            st, fmt = "color_temp_light", "0x010C ColorTemperatureLight"
        elif "brightness" in modes:
            st, fmt = "dimmable_light", "0x0101 DimmableLight"
        else:
            st, fmt = "onoff_light", "0x0100 OnOffLight"
        cat, fgg, ftraits = "lighting", "LIGHT", ["OnOff", "Brightness", "ColorSetting"]
    elif dom == "climate":
        cat, st, fgg, ftraits, fmt = (
            "hvac",
            "ac_unit",
            "AC_UNIT",
            ["OnOff", "TemperatureSetting", "FanSpeed", "Modes"],
            "0x0072 RoomAirConditioner",
        )
    elif dom == "fan":
        if _infer_fan_config_type(rec) == "air_purifier":
            cat, st, fgg, ftraits, fmt = "air_treatment", "air_purifier", "AIRPURIFIER", ["OnOff", "FanSpeed", "Modes"], "0x002D AirPurifier"
        else:
            cat, st, fgg, ftraits, fmt = "air_treatment", "fan", "FAN", ["OnOff", "FanSpeed", "Modes"], "0x002B Fan"
    elif dom == "humidifier":
        if dc == "dehumidifier" or _DEHUMIDIFIER_HINT_RE.search(txt):
            cat, st, fgg, ftraits, fmt = "air_treatment", "dehumidifier", "DEHUMIDIFIER", ["OnOff", "HumiditySetting", "Modes"], "0x002D AirPurifier"
        else:
            cat, st, fgg, ftraits, fmt = "air_treatment", "humidifier", "HUMIDIFIER", ["OnOff", "HumiditySetting", "Modes"], "0x002D AirPurifier"
    elif dom == "water_heater":
        cat, st, fgg, ftraits, fmt = "water_heater", "water_heater", "WATERHEATER", ["OnOff", "TemperatureControl", "Modes"], "0x050F WaterHeater"
    elif dom == "vacuum":
        cat, st, fgg, ftraits, fmt = "cleaning", "vacuum", "VACUUM", ["StartStop", "Dock", "Locator", "Modes"], "0x0074 RoboticVacuumCleaner"
    elif dom == "lawn_mower":
        cat, st, fgg, ftraits, fmt = "cleaning", "lawn_mower", "MOWER", ["StartStop", "Dock"], "0x0074 RoboticVacuumCleaner"
    elif dom == "cover":
        c_dc = dc or ("curtain" if _CURTAIN_HINT_RE.search(txt) else ("garage" if _GARAGE_HINT_RE.search(txt) else ("gate" if _GATE_HINT_RE.search(txt) else "curtain")))
        g_map = {"garage": "GARAGE", "gate": "GATE", "window": "WINDOW", "door": "DOOR", "shutter": "SHUTTER", "awning": "AWNING"}
        cat, st, fgg, ftraits, fmt = "closure", c_dc, g_map.get(c_dc, "CURTAIN"), ["OpenClose", "StartStop"], "0x0202 WindowCovering"
    elif dom == "valve":
        cat, st, fgg, ftraits, fmt = "valve", "valve", "VALVE", ["OpenClose"], "0x0042 WaterValve"
    elif dom == "lock":
        cat, st, fgg, ftraits, fmt = "security", "lock", "LOCK", ["LockUnlock"], "0x000A DoorLock"
    elif dom == "alarm_control_panel":
        cat, st, fgg, ftraits, fmt = "security", "alarm_control_panel", "SECURITYSYSTEM", ["ArmDisArm"], "0x000A DoorLock"
    elif dom == "camera":
        cat, st, fgg, ftraits, fmt = "camera", "camera", "CAMERA", ["CameraStream", "ObjectDetection"], "0x0142 Camera"
    elif dom == "event" and dc == "doorbell":
        cat, st, fgg, ftraits, fmt = "camera", "doorbell", "DOORBELL", ["ObjectDetection"], "0x0148 Doorbell"
    elif dom == "media_player":
        m_dc = dc or ("speaker" if _SPEAKER_HINT_RE.search(txt) else ("tv" if _TV_HINT_RE.search(txt) else "settop"))
        m_g = {"tv": "TV", "projector": "TV", "speaker": "SPEAKER", "receiver": "AUDIO_VIDEO_RECEIVER"}.get(m_dc, "SETTOP")
        m_mt = "0x0028 BasicVideoPlayer" if m_dc in ("tv", "projector") else "0x0022 Speaker"
        cat, st, fgg, ftraits, fmt = "media", m_dc, m_g, ["OnOff", "Volume", "TransportControl", "MediaState", "InputSelector"], m_mt
    elif dom == "remote":
        cat, st, fgg, ftraits, fmt = "media", "remote", "REMOTECONTROL", ["OnOff", "InputSelector"], "0x002A VideoRemoteControl"
    elif dom == "switch":
        sw_t = _infer_switch_config_type(rec)
        if sw_t == "outlet":
            cat, st, fgg, ftraits, fmt = "outlet", "outlet", "OUTLET", ["OnOff"], "0x010A OnOffPluginUnit"
        elif sw_t in ("valve", "faucet", "sprinkler", "shower"):
            g_v = {"sprinkler": "SPRINKLER", "shower": "SHOWER", "faucet": "FAUCET"}.get(sw_t, "VALVE")
            m_v = "0x0040 IrrigationSystem" if sw_t == "sprinkler" else "0x0042 WaterValve"
            cat, st, fgg, ftraits, fmt = "valve", sw_t, g_v, ["OpenClose", "OnOff"], m_v
        elif _PUMP_HINT_RE.search(txt):
            cat, st, fgg, ftraits, fmt = "valve", "pump", "WATER_PUMP", ["OnOff"], "0x0303 Pump"
        else:
            app_hit = None
            for pat, s_t, fg, ft, fm in _APPLIANCE_SEMANTIC_RULES:
                if pat.search(txt):
                    app_hit = (s_t, fg, ft, fm)
                    break
            if app_hit is not None:
                st, fgg, ftraits, fmt = app_hit
                cat = "cleaning" if st == "floor_scrubber" else "appliance"
                hk_attach_only = True
            elif dc == "switch":
                cat, st, fgg, ftraits, fmt = "switch", "wall_switch", "SWITCH", ["OnOff"], "0x010F MountedOnOffControl"
            else:
                cat, st, fgg, ftraits, fmt = "switch", "switch", "SWITCH", ["OnOff"], "0x010A OnOffPluginUnit"
    elif dom == "sensor":
        cat = "sensor"
        app_hit = next((r for r in _APPLIANCE_SEMANTIC_RULES if r[0].search(txt)), None)
        if app_hit is not None and not _AIR_PURIFIER_RE.search(txt) and dc in ("temperature", ""):
            st, fgg, ftraits, fmt = f"{app_hit[1]}_sensor", app_hit[2], app_hit[3], app_hit[4]
            hk_attach_only = True
        elif dc in _FUTURE_SENSOR_MAP:
            st, fgg, ftraits, fmt = _FUTURE_SENSOR_MAP[dc]
            hk_attach_only = dc in _HOMEKIT_ATTACHABLE_SENSOR_CLASSES
        else:
            st, fgg, ftraits, fmt = f"{dc or 'generic'}_sensor", "SENSOR", ["SensorState"], ""
    elif dom == "binary_sensor":
        cat = "sensor"
        if dc in _FUTURE_BINARY_MAP:
            st, fgg, ftraits, fmt = _FUTURE_BINARY_MAP[dc]
            hk_attach_only = dc in _HOMEKIT_ATTACHABLE_BINARY_CLASSES
        else:
            st, fgg, ftraits, fmt = f"{dc or 'generic'}_binary_sensor", "SENSOR", ["SensorState"], ""
    elif dom in _ACTIVATE_ONLY_DOMAINS or dom == "automation":
        cat, st, fgg, ftraits, fmt = "scene", dom, "SCENE", ["Scene"], "0x000F GenericSwitch"
    elif dom in ("select", "input_select", "input_boolean", "group"):
        cat, st, fgg, ftraits, fmt = "switch", dom, ("SWITCH" if dom in ("input_boolean", "group") else "SENSOR"), ["Modes"], "0x0027 ModeSelect"
    else:
        cat, st, fgg, ftraits, fmt = "other", dom, "", [], ""

    return {
        "category": cat,
        "semantic_type": st,
        "homekit_attachable_only": hk_attach_only,
        "future_google_type": fgg,
        "future_google_traits": list(ftraits),
        "future_matter_type": fmt,
    }
def _climate_uses_heater_cooler(rec: EntityRecord) -> bool:
    attrs = _merged_attrs(rec)
    sf = _safe_int(attrs.get("supported_features"), 0)
    if sf & 4:  # ClimateEntityFeature.TARGET_HUMIDITY
        return False
    fan_modes = [str(m).strip().lower() for m in (attrs.get("fan_modes") or ()) if str(m).strip()]
    speeds = [m for m in fan_modes if m not in ("auto", "circulate", "off")]
    has_fan = bool(sf & 8) and len(speeds) >= 2
    swing_modes = [str(m).strip().lower() for m in (attrs.get("swing_modes") or ()) if str(m).strip()]
    has_swing = bool(sf & 32) and ("off" in swing_modes) and any(m != "off" for m in swing_modes)
    return has_fan or has_swing
def resolve_homekit_mapping(
    rec: EntityRecord,
    cluster_members: Iterable[EntityRecord] = (),
) -> dict[str, Any]:
    """Resolve exact HomeKit accessory type, HAP service, linked sensors, and coverage."""
    dom = rec.domain
    attrs = _merged_attrs(rec)
    dc = rec.device_class
    sf_present = "supported_features" in attrs and attrs.get("supported_features") is not None
    sf = _safe_int(attrs.get("supported_features"), 0)
    linked = discover_homekit_linked_sensors(rec, cluster_members)

    supported = True
    unsupported_reason = ""
    accessory_type = ""
    hap_service = ""
    config_type = ""
    needs_accessory_mode = False
    natively_covered: set[str] = set()
    device_class_fix = ""

    if dom == "climate":
        if _climate_uses_heater_cooler(rec):
            accessory_type, hap_service, config_type = "HeaterCooler", "HeaterCooler", "heater_cooler"
        else:
            accessory_type, hap_service, config_type = "Thermostat", "Thermostat", "thermostat"
        natively_covered.add("temperature")
        if attrs.get("current_humidity") is not None or (sf & 4):
            natively_covered.add("humidity")
    elif dom == "fan":
        config_type = _infer_fan_config_type(rec)
        if config_type == "air_purifier":
            accessory_type, hap_service = "AirPurifier", "AirPurifier"
            if "linked_pm25_sensor" in linked:
                natively_covered.add("pm25")
            if "linked_humidity_sensor" in linked:
                natively_covered.add("humidity")
            if "linked_temperature_sensor" in linked:
                natively_covered.add("temperature")
        else:
            accessory_type, hap_service = "Fan", "Fanv2"
    elif dom == "humidifier":
        accessory_type, hap_service = "HumidifierDehumidifier", "HumidifierDehumidifier"
        if dc != "dehumidifier" and _DEHUMIDIFIER_HINT_RE.search(_text_blob(rec)):
            device_class_fix = "dehumidifier"
        if attrs.get("current_humidity") is not None or "linked_humidity_sensor" in linked:
            natively_covered.add("humidity")
    elif dom == "switch":
        config_type = _infer_switch_config_type(rec)
        if config_type == "outlet":
            accessory_type, hap_service = "Outlet", "Outlet"
            if dc != "outlet":
                device_class_fix = "outlet"
        elif config_type in ("valve", "faucet", "sprinkler", "shower"):
            accessory_type, hap_service = "ValveSwitch", "Valve"
        else:
            accessory_type, hap_service = "Switch", "Switch"
    elif dom == "light":
        accessory_type, hap_service = "Light", "Lightbulb"
    elif dom == "cover":
        if sf_present and sf == 0:
            supported = False
            unsupported_reason = "cover_missing_features"
        elif dc in ("garage", "garage_door", "gate") and (not sf_present or (sf & 3)):
            accessory_type, hap_service = "GarageDoorOpener", "GarageDoorOpener"
        elif dc == "window" and (not sf_present or (sf & 4)):
            accessory_type, hap_service = "Window", "Window"
        elif dc == "door" and (not sf_present or (sf & 4)):
            accessory_type, hap_service = "Door", "Door"
        elif not sf_present or (sf & 4):
            accessory_type, hap_service = "WindowCovering", "WindowCovering"
        elif sf & 3:
            accessory_type, hap_service = "WindowCoveringBasic", "WindowCovering"
        elif sf & 128:
            accessory_type, hap_service = "WindowCovering", "WindowCovering"
        else:
            supported = False
            unsupported_reason = "cover_missing_features"
        if not dc:
            txt = _text_blob(rec)
            if _CURTAIN_HINT_RE.search(txt):
                device_class_fix = "curtain"
            elif _GARAGE_HINT_RE.search(txt):
                device_class_fix = "garage"
    elif dom == "valve":
        accessory_type, hap_service = "Valve", "Valve"
    elif dom == "vacuum":
        if sf_present and sf > 0 and not (sf & 0x2000):
            supported = False
            unsupported_reason = "vacuum_missing_start_feature"
        else:
            accessory_type, hap_service = "Vacuum", "Switch"
    elif dom == "lawn_mower":
        accessory_type, hap_service = "LawnMower", "Switch"
    elif dom == "lock":
        accessory_type, hap_service, needs_accessory_mode = "Lock", "LockMechanism", True
    elif dom == "alarm_control_panel":
        accessory_type, hap_service = "SecuritySystem", "SecuritySystem"
    elif dom == "water_heater":
        accessory_type, hap_service = "WaterHeater", "Thermostat"
        natively_covered.add("temperature")
    elif dom == "camera":
        accessory_type, hap_service, needs_accessory_mode = "Camera", "CameraRTPStreamManagement", True
        if "linked_motion_sensor" in linked:
            natively_covered.update(("motion", "occupancy"))
    elif dom == "media_player":
        if dc == "receiver":
            accessory_type, hap_service, needs_accessory_mode = "ReceiverMediaPlayer", "Television", True
        elif dc in ("tv", "projector"):
            accessory_type, hap_service, needs_accessory_mode = "TelevisionMediaPlayer", "Television", True
        elif sf_present and not (sf & _MEDIA_ACTIVE_FEATURES):
            supported = False
            unsupported_reason = "media_player_no_supported_features"
        else:
            accessory_type, hap_service = "MediaPlayer", "Switch"
    elif dom == "remote":
        if sf & 4:
            accessory_type, hap_service, needs_accessory_mode = "ActivityRemote", "Television", True
        else:
            accessory_type, hap_service = "Switch", "Switch"
    elif dom in _ACTIVATE_ONLY_DOMAINS or dom in ("automation",):
        accessory_type, hap_service = "Switch", "Switch"
    elif dom in ("select", "input_select"):
        accessory_type, hap_service = "SelectSwitch", "Switch"
    elif dom in ("input_boolean",):
        accessory_type, hap_service = "Switch", "Switch"
    elif dom in ("person", "device_tracker"):
        accessory_type, hap_service = "BinarySensor", "OccupancySensor"
    elif dom == "binary_sensor":
        info = HOMEKIT_BINARY_SENSOR_SERVICES.get(dc)
        if info is None:
            supported = False
            unsupported_reason = f"unsupported_homekit_binary_class:{dc or 'none'}"
        else:
            accessory_type, hap_service = "BinarySensor", info[0]
    elif dom == "sensor":
        unit = str(attrs.get("unit_of_measurement") or "").strip()
        if dc == "temperature" or unit in ("°C", "°F"):
            accessory_type, hap_service = "TemperatureSensor", "TemperatureSensor"
        elif dc == "humidity" and (not unit or unit == "%"):
            accessory_type, hap_service = "HumiditySensor", "HumiditySensor"
        elif dc == "illuminance" or unit == "lx":
            accessory_type, hap_service = "LightSensor", "LightSensor"
        elif dc in HOMEKIT_SUPPORTED_SENSOR_CLASSES:
            accessory_type, hap_service = f"{dc.title().replace('_', '')}Sensor", "AirQualitySensor"
            if dc == "pm25":
                accessory_type = "PM25Sensor"
            elif dc == "pm10":
                accessory_type = "PM10Sensor"
            elif dc == "carbon_dioxide":
                accessory_type, hap_service = "CarbonDioxideSensor", "CarbonDioxideSensor"
            elif dc == "carbon_monoxide":
                accessory_type, hap_service = "CarbonMonoxideSensor", "CarbonMonoxideSensor"
            elif dc == "gas":
                accessory_type, hap_service = "AirQualitySensor", "AirQualitySensor"
        else:
            supported = False
            unsupported_reason = f"unsupported_homekit_sensor_class:{dc or 'none'}"
    else:
        supported = False
        unsupported_reason = f"unsupported_homekit_domain:{dom}"

    display = accessory_type if not supported or not hap_service or hap_service == accessory_type else f"{accessory_type} ({hap_service})"
    if not supported:
        display = unsupported_reason

    return {
        "supported": supported,
        "unsupported_reason": unsupported_reason,
        "accessory_type": accessory_type,
        "hap_service": hap_service,
        "config_type": config_type,
        "needs_accessory_mode": needs_accessory_mode,
        "linked_sensors": linked,
        "natively_covered_sensor_classes": sorted(natively_covered),
        "display_label": display,
        "device_class_fix": device_class_fix,
        "semantic_profile": resolve_semantic_profile(rec),
    }


def resolve_google_mapping(rec: EntityRecord) -> dict[str, Any]:
    """Resolve Google Assistant / Gemini Home device type, supported traits, and class fixes."""
    dom = rec.domain
    dc = rec.device_class
    attrs = _merged_attrs(rec)
    sf_present = "supported_features" in attrs and attrs.get("supported_features") is not None
    sf = _safe_int(attrs.get("supported_features"), 0)
    supported = dom in _GOOGLE_DOMAIN_TYPES or (dom == "event" and dc == "doorbell")
    unsupported_reason = "" if supported else f"unsupported_google_domain:{dom}"
    gtype = _GOOGLE_DEVICE_CLASS_TYPES.get((dom, dc)) or _GOOGLE_DOMAIN_TYPES.get(dom, "")
    traits: list[str] = []
    device_class_fix = ""

    if dom == "event":
        if dc == "doorbell":
            gtype = "DOORBELL"
            traits = ["ObjectDetection"]
        else:
            supported = False
            unsupported_reason = f"unsupported_google_event_class:{dc or 'none'}"
    elif dom == "sensor":
        if dc not in GOOGLE_SUPPORTED_SENSOR_CLASSES:
            supported = False
            unsupported_reason = f"unsupported_google_sensor_class:{dc or 'none'}"
        elif dc == "temperature":
            traits = ["TemperatureControl"]
        elif dc == "humidity":
            traits = ["HumiditySetting"]
        else:
            traits = ["SensorState"]
    elif dom == "binary_sensor":
        if dc not in GOOGLE_SUPPORTED_BINARY_CLASSES:
            supported = False
            unsupported_reason = f"unsupported_google_binary_class:{dc or 'none'}"
        else:
            if dc in ("door", "window", "opening", "garage_door", "lock"):
                traits.append("OpenClose")
            if dc in ("smoke", "carbon_monoxide", "co", "moisture"):
                traits.append("SensorState")
    elif dom == "switch":
        traits = ["OnOff"]
        if PLUG_HINT_RE.search(_text_blob(rec)):
            gtype = "OUTLET"
            if dc != "outlet":
                device_class_fix = "outlet"
    elif dom == "light":
        traits = ["OnOff"]
        modes = {str(m).lower() for m in (attrs.get("supported_color_modes") or ()) if m is not None}
        if modes - {"onoff"}:
            traits.append("Brightness")
        if modes & {"color_temp", "hs", "rgb", "rgbw", "rgbww", "xy"}:
            traits.append("ColorSetting")
    elif dom == "climate":
        traits = ["OnOff", "TemperatureSetting"]
        if attrs.get("fan_modes"):
            traits.append("FanSpeed")
    elif dom == "fan":
        traits = ["OnOff", "FanSpeed"]
    elif dom == "humidifier":
        traits = ["OnOff", "HumiditySetting", "Modes"]
        if dc != "dehumidifier" and _DEHUMIDIFIER_HINT_RE.search(_text_blob(rec)):
            device_class_fix = "dehumidifier"
    elif dom in ("cover", "valve"):
        traits = ["OpenClose", "StartStop"] if dom == "cover" else ["OpenClose"]
        if dom == "cover" and not dc:
            txt = _text_blob(rec)
            if _CURTAIN_HINT_RE.search(txt):
                device_class_fix = "curtain"
            elif _GARAGE_HINT_RE.search(txt):
                device_class_fix = "garage"
            elif _GATE_HINT_RE.search(txt):
                device_class_fix = "gate"
    elif dom == "water_heater":
        traits = ["OnOff", "TemperatureControl", "Modes"]
    elif dom == "vacuum":
        traits = ["StartStop", "Dock"]
        if sf & 512:  # VacuumEntityFeature.LOCATE
            traits.append("Locator")
    elif dom == "lock":
        traits = ["LockUnlock"]
    elif dom == "alarm_control_panel":
        traits = ["ArmDisArm"]
    elif dom == "camera":
        if sf_present and not (sf & 2):  # CameraEntityFeature.STREAM
            supported = False
            unsupported_reason = "camera_missing_stream_feature"
        else:
            traits = ["CameraStream"]
    elif dom == "media_player":
        traits = ["OnOff", "Volume", "TransportControl", "MediaState"]
        if not dc:
            txt = _text_blob(rec)
            if _SPEAKER_HINT_RE.search(txt):
                device_class_fix = "speaker"
            elif _TV_HINT_RE.search(txt):
                device_class_fix = "tv"
    elif dom in _ACTIVATE_ONLY_DOMAINS:
        traits = ["Scene"]
    elif dom in ("select", "input_select"):
        traits = ["Modes"]

    requires_pin_2fa = dom in ("lock", "alarm_control_panel")
    display = gtype if supported else unsupported_reason
    return {
        "supported": supported,
        "unsupported_reason": unsupported_reason,
        "google_type": gtype,
        "traits": traits,
        "requires_pin_2fa": requires_pin_2fa,
        "display_label": display,
        "device_class_fix": device_class_fix,
        "semantic_profile": resolve_semantic_profile(rec),
    }


def resolve_matter_mapping(rec: EntityRecord) -> dict[str, Any]:
    """Resolve Matter 1.4 device type & clusters via ``unihome.platforms.matter_bridge``."""
    dc = rec.device_class
    attrs = _merged_attrs(rec)
    device_class_fix = ""
    if rec.domain == "switch" and PLUG_HINT_RE.search(_text_blob(rec)) and dc != "outlet":
        device_class_fix = "outlet"
    elif rec.domain == "media_player" and not dc and _TV_HINT_RE.search(_text_blob(rec)):
        device_class_fix = "tv"

    snap = EntitySnapshot.from_mapping({
        "entity_id": rec.entity_id,
        "domain": rec.domain,
        "name": rec.clean_name or rec.name,
        "state": "on",
        "device_class": dc,
        "device_id": rec.device_id,
        "area_id": rec.area_id,
        "attributes": attrs,
    })
    spec = map_entity_to_matter(snap)
    profile = resolve_semantic_profile(rec)
    if spec is None:
        return {
            "supported": False,
            "unsupported_reason": f"unsupported_matter:{rec.domain}:{dc or 'none'}",
            "device_type_hex": "",
            "device_type_name": "",
            "clusters": [],
            "google_trait_hint": "",
            "display_label": f"unsupported_matter:{rec.domain}",
            "device_class_fix": device_class_fix,
            "semantic_profile": profile,
        }
    hex_id = f"0x{spec.device_type:04X}"
    return {
        "supported": True,
        "unsupported_reason": "",
        "device_type_hex": hex_id,
        "device_type_name": spec.device_type_name,
        "clusters": list(spec.clusters),
        "google_trait_hint": spec.google_trait_hint,
        "display_label": f"{hex_id} {spec.device_type_name}",
        "device_class_fix": device_class_fix,
        "semantic_profile": profile,
    }


def resolve_ecosystem_mapping(
    rec: EntityRecord,
    cluster_members: Iterable[EntityRecord],
    target: str,
) -> dict[str, Any]:
    """Dispatch authoritative mapping rule resolution for *target*."""
    tkey = str(target or "homekit").strip().lower()
    if tkey == "google_assistant":
        return resolve_google_mapping(rec)
    if tkey == "matter_bridge":
        return resolve_matter_mapping(rec)
    return resolve_homekit_mapping(rec, cluster_members)


def apply_user_overrides(
    base_eids: Iterable[str],
    records: Mapping[str, EntityRecord],
    overrides: Mapping[str, Any] | None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Merge per-entity user overrides while rejecting unknown or registry-blocked entities."""
    selected = set(base_eids)
    rejected: list[dict[str, str]] = []
    if not isinstance(overrides, Mapping):
        return sorted(selected), rejected
    from .engine import is_blocked_by_registry

    for eid, raw_val in overrides.items():
        seid = str(eid or "").strip()
        if not seid:
            continue
        want = bool(raw_val.get("include") if isinstance(raw_val, Mapping) else raw_val)
        if not want:
            selected.discard(seid)
            continue
        rec = records.get(seid)
        if rec is None:
            rejected.append({"entity_id": seid, "reason": "unknown_entity"})
            continue
        blk = is_blocked_by_registry(rec)
        if blk is not None:
            rejected.append({"entity_id": seid, "reason": blk})
            continue
        selected.add(seid)
    return sorted(selected), rejected
