"""Clean-room device attribute profiles for Haier local LAN appliances."""

from __future__ import annotations



from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import functools
import re
from typing import Any

from unihome.core.values import safe_bool, safe_float
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_US_RE = re.compile(r"[^a-zA-Z0-9]+")
@dataclass(frozen=True, slots=True)
class HaierAttrSpec:
    """Single Haier appliance attribute mapped to a Home Assistant entity role."""

    key: str
    name: str
    platform: str
    unit: str | None = None
    device_class: str | None = None
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    options: tuple[str, ...] = ()
    writable: bool = False
    cloud_key: str = ""
    value_map: tuple[tuple[str, str], ...] = ()
    int_value: bool = False
    entity_category: str | None = None
    wire_type: str = ""
_CATEGORY_MIOT: dict[str, tuple[str, str, str, str]] = {
    "water_heater": ("water-heater", "0000A02A", "water-heater", "0000783E"),
    "climate": ("air-conditioner", "0000A004", "air-conditioner", "00007818"),
    "cover": ("curtain", "0000A00C", "curtain", "00007810"),
    "washer": ("washer", "0000A01F", "washer", "00007833"),
    "dryer": ("dryer", "0000A020", "dryer", "00007834"),
    "fridge": ("fridge", "0000A00F", "fridge", "00007819"),
    "humidifier": ("humidifier", "0000A00E", "humidifier", "00007816"),
    "dehumidifier": ("dehumidifier", "0000A02D", "dehumidifier", "00007841"),
    "fan": ("fan", "0000A005", "fan", "00007815"),
    "air_purifier": ("air-purifier", "0000A007", "air-purifier", "0000781D"),
    "dishwasher": ("dishwasher", "0000A034", "dishwasher", "0000784D"),
    "range_hood": ("hood", "0000A01B", "hood", "0000782B"),
}
@dataclass(frozen=True, slots=True)
class HaierProfile:
    """Attribute and action map for a Haier LAN + cloud appliance model."""

    model: str
    title: str
    category: str
    attrs: tuple[HaierAttrSpec, ...]
    actions: tuple[tuple[str, str, str], ...] = ()

    @property
    def slug(self) -> str:
        return _SLUG_RE.sub("-", self.model.lower()).strip("-") or "generic"

    @property
    def urn(self) -> str:
        dev_name, dev_code, _, _ = _CATEGORY_MIOT.get(
            self.category, ("water-heater", "0000A02A", "water-heater", "0000783E")
        )
        return f"urn:miot-spec-v2:device:{dev_name}:{dev_code}:haier-{self.slug}:1"
LHPA200_PROFILE = HaierProfile(
    model="LHPA200-1.0HU1",
    title="海尔空气能热水器",
    category="water_heater",
    attrs=(
        HaierAttrSpec("power", "电源开关", "switch", writable=True, cloud_key="onOffStatus"),
        HaierAttrSpec(
            "mode",
            "运行模式",
            "select",
            options=("heat_pump", "dual_heat"),
            writable=True,
            cloud_key="dualHeaterMode",
            value_map=(("false", "heat_pump"), ("true", "dual_heat")),
        ),
        HaierAttrSpec(
            "target_temp",
            "目标温度",
            "number",
            unit="°C",
            device_class="temperature",
            min_value=35.0,
            max_value=75.0,
            step=1.0,
            writable=True,
            cloud_key="targetTemperature",
            int_value=True,
        ),
        HaierAttrSpec(
            "current_temp",
            "当前水温",
            "sensor",
            unit="°C",
            device_class="temperature",
            cloud_key="currentTemperature",
        ),
        HaierAttrSpec(
            "tank_temp",
            "水箱温度",
            "sensor",
            unit="°C",
            device_class="temperature",
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "coil_temp",
            "盘管温度",
            "sensor",
            unit="°C",
            device_class="temperature",
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "ambient_temp",
            "环境温度",
            "sensor",
            unit="°C",
            device_class="temperature",
            entity_category="diagnostic",
        ),
        HaierAttrSpec("heating", "制热状态", "binary_sensor", device_class="heat"),
        HaierAttrSpec("defrost", "化霜状态", "binary_sensor"),
        HaierAttrSpec("power_w", "实时功率", "sensor", unit="W", device_class="power"),
        HaierAttrSpec(
            "energy_kwh",
            "累计用电量",
            "sensor",
            unit="kWh",
            device_class="energy",
            cloud_key="energySaved",
        ),
        HaierAttrSpec("dual_heater", "双源速热", "switch", writable=True, cloud_key="dualHeaterMode", entity_category="config"),
        HaierAttrSpec(
            "odd_hot_water",
            "剩余热水量",
            "sensor",
            unit="L",
            cloud_key="oddHotWater",
        ),
        HaierAttrSpec(
            "work_status",
            "工作状态",
            "sensor",
            options=("保温", "加热"),
            cloud_key="workStatus",
            value_map=(("1", "保温"), ("2", "加热")),
        ),
        # Cloud digital-model reservation, limit, and clock attributes (piids 15..31).
        HaierAttrSpec("resn1_running", "预约1启停", "switch", writable=True, cloud_key="resn1RunningStatus", entity_category="config"),
        HaierAttrSpec(
            "resn1_cycle",
            "预约1循环",
            "switch",
            writable=True,
            cloud_key="resn1CycleStatus",
            entity_category="config",
        ),
        HaierAttrSpec(
            "resn1_hour",
            "预约1小时",
            "number",
            min_value=0.0,
            max_value=23.0,
            step=1.0,
            writable=True,
            cloud_key="resn1TimeHH",
            int_value=True,
        ),
        HaierAttrSpec(
            "resn1_minute",
            "预约1分钟",
            "number",
            min_value=0.0,
            max_value=59.0,
            step=1.0,
            writable=True,
            cloud_key="resn1TimeMM",
            int_value=True,
        ),
        HaierAttrSpec(
            "resn1_temp",
            "预约1温度",
            "number",
            unit="°C",
            device_class="temperature",
            min_value=35.0,
            max_value=75.0,
            step=1.0,
            writable=True,
            cloud_key="resn1Temperature",
            int_value=True,
        ),
        HaierAttrSpec("resn1_result", "预约1执行结果", "binary_sensor", cloud_key="resn1Result"),
        HaierAttrSpec("resn2_running", "预约2启停", "switch", writable=True, cloud_key="resn2RunningStatus", entity_category="config"),
        HaierAttrSpec(
            "resn2_cycle",
            "预约2循环",
            "switch",
            writable=True,
            cloud_key="resn2CycleStatus",
            entity_category="config",
        ),
        HaierAttrSpec(
            "resn2_hour",
            "预约2小时",
            "number",
            min_value=0.0,
            max_value=23.0,
            step=1.0,
            writable=True,
            cloud_key="resn2TimeHH",
            int_value=True,
        ),
        HaierAttrSpec(
            "resn2_minute",
            "预约2分钟",
            "number",
            min_value=0.0,
            max_value=59.0,
            step=1.0,
            writable=True,
            cloud_key="resn2TimeMM",
            int_value=True,
        ),
        HaierAttrSpec(
            "resn2_temp",
            "预约2温度",
            "number",
            unit="°C",
            device_class="temperature",
            min_value=35.0,
            max_value=75.0,
            step=1.0,
            writable=True,
            cloud_key="resn2Temperature",
            int_value=True,
        ),
        HaierAttrSpec("resn2_result", "预约2执行结果", "binary_sensor", cloud_key="resn2Result"),
        HaierAttrSpec(
            "heat_mode_max_temp",
            "速热最高设定温度",
            "sensor",
            options=("80℃", "75℃", "65℃", "55℃"),
            cloud_key="heatModeMaxTemp",
            value_map=(("0", "80℃"), ("1", "75℃"), ("2", "65℃"), ("3", "55℃")),
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "pump_mode_max_temp",
            "热泵最高设定温度",
            "sensor",
            options=("80℃", "75℃", "65℃", "55℃"),
            cloud_key="pumpModeMaxTemp",
            value_map=(("0", "80℃"), ("1", "75℃"), ("2", "65℃"), ("3", "55℃")),
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "pump_state",
            "热泵工作状态",
            "sensor",
            cloud_key="pumpState",
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "resn_supported",
            "预约功能支持",
            "sensor",
            options=("无预约功能", "有预约1功能", "有预约2功能", "有预约1、2功能"),
            cloud_key="resnSupported",
            value_map=(
                ("0", "无预约功能"),
                ("1", "有预约1功能"),
                ("2", "有预约2功能"),
                ("3", "有预约1、2功能"),
            ),
            entity_category="diagnostic",
        ),
        HaierAttrSpec(
            "device_time",
            "当前时间",
            "time",
            writable=True,
            cloud_key="time",
            entity_category="config",
        ),
        HaierAttrSpec(
            "dual_heater_lock",
            "锁定禁止双源速热",
            "switch",
            writable=True,
            entity_category="config",
        ),
    ),
    actions=(("stop_alarm", "停止报警", "stopCurrentAlarm"),),
)
HAIER_PROFILES: dict[str, HaierProfile] = {
    LHPA200_PROFILE.model: LHPA200_PROFILE,
}
_MAX_PROFILE_CACHE = 64
_FALLBACK_PROFILES: dict[str, HaierProfile] = {}
_BY_CLOUD_CACHE: dict[int, tuple[HaierProfile, dict[str, tuple[HaierAttrSpec, ...]]]] = {}
def cloud_attr_index(profile: HaierProfile) -> dict[str, tuple[HaierAttrSpec, ...]]:
    """Return cached ``cloud_key -> tuple[HaierAttrSpec, ...]`` index for *profile*."""
    pid = id(profile)
    cached = _BY_CLOUD_CACHE.get(pid)
    if cached is not None and cached[0] is profile:
        return cached[1]
    grouped: dict[str, list[HaierAttrSpec]] = {}
    for attr in profile.attrs:
        if attr.cloud_key:
            grouped.setdefault(attr.cloud_key, []).append(attr)
    index = {k: tuple(v) for k, v in grouped.items()}
    if len(_BY_CLOUD_CACHE) >= _MAX_PROFILE_CACHE:
        _BY_CLOUD_CACHE.pop(next(iter(_BY_CLOUD_CACHE)))
    _BY_CLOUD_CACHE[pid] = (profile, index)
    return index
@functools.lru_cache(maxsize=64)
def profile_key_index(profile: HaierProfile) -> dict[str, tuple[int, HaierAttrSpec]]:
    """Return cached ``attr_key -> (1-based piid, HaierAttrSpec)`` index for *profile*."""
    return {attr.key: (idx, attr) for idx, attr in enumerate(profile.attrs, 1)}
@functools.lru_cache(maxsize=256)
def _value_map_tables(
    value_map: tuple[tuple[str, str], ...],
) -> tuple[dict[str, str], dict[str, str], bool, bool]:
    vmap = dict(value_map)
    rev = {lbl: code for code, lbl in value_map}
    lower_keys = {k.lower() for k in vmap}
    return vmap, rev, {"true", "false"} <= lower_keys, {"true", "false"} == lower_keys
_MODEL_WASHER_RE = re.compile(
    r"(?:^|[\s_-])(?:xqg|xqb|eg\d|eb\d|hd\d|hb\d|hbd|g100|b100|c1\s*hd|c1\s*hb|c8\b|c9\b|mate)"
)
_MODEL_DRYER_RE = re.compile(r"(?:^|[\s_-])(?:hgs|hg\d|fhg|hbns|fhbns|ehgs|c1\s*hg)")
_MODEL_DISHWASHER_RE = re.compile(
    r"(?:^|[\s_-])(?:wqp|eybw|ewqp|cyzw|czw|eyzw|ezw|yzw|c1\s*(?:wqp|cyzw|zw))"
)
_MODEL_FRIDGE_RE = re.compile(r"(?:^|[\s_-])(?:bcd|bc-|bd-|lc-|jc-|ws\d|c1\s*bcd)")
_MODEL_CLIMATE_RE = re.compile(r"(?:^|[\s_-])(?:kfr|rfc|pkf)")
_MODEL_HOOD_RE = re.compile(r"(?:^|[\s_-])(?:cxw|c1\s*cxw)")
_MODEL_WATER_HEATER_RE = re.compile(r"(?:^|[\s_-])(?:lhpa|ec\d|es\d|jsq|fjsq|kf\d)")
_DEFAULT_TITLES: dict[str, str] = {
    "washer": "海尔/卡萨帝洗衣机",
    "dryer": "海尔/卡萨帝干衣机",
    "dishwasher": "海尔/卡萨帝洗碗机",
    "fridge": "海尔/卡萨帝冰箱",
    "climate": "海尔空调",
    "range_hood": "海尔油烟机",
    "cover": "海尔智能窗帘",
    "water_heater": "海尔热水器",
}
def infer_haier_category_from_model(model: str, title: str = "") -> str | None:
    """Infer an appliance category from a Haier/Casarte model code or title."""
    ml = (model or "").strip().lower()
    tl = (title or "").strip().lower()
    if _MODEL_DISHWASHER_RE.search(ml) or "dish" in ml or "洗碗" in tl:
        return "dishwasher"
    if _MODEL_DRYER_RE.search(ml) or "dryer" in ml or "干衣" in tl or "烘干" in tl:
        if _MODEL_WASHER_RE.search(ml) or "洗烘" in tl or "洗衣" in tl:
            return "washer"
        return "dryer"
    if _MODEL_WASHER_RE.search(ml) or "wash" in ml or "洗衣" in tl:
        return "washer"
    if _MODEL_FRIDGE_RE.search(ml) or "fridge" in ml or "冰箱" in tl or "冷柜" in tl or "酒柜" in tl:
        return "fridge"
    if _MODEL_CLIMATE_RE.search(ml) or "空调" in tl:
        return "climate"
    if _MODEL_HOOD_RE.search(ml) or "hood" in ml or "烟机" in tl:
        return "range_hood"
    if "curtain" in ml or "窗帘" in tl:
        return "cover"
    if _MODEL_WATER_HEATER_RE.search(ml) or "热水" in tl:
        return "water_heater"
    return None
def fallback_profile_for_model(model: str, title: str = "") -> HaierProfile:
    """Build a baseline profile for a non-LHPA200 Haier/Casarte model until full digitalModel loads."""
    m = (model or "").strip()
    cat = infer_haier_category_from_model(m, title)
    if cat in ("washer", "dryer", "dishwasher"):
        attrs: tuple[HaierAttrSpec, ...] = (
            HaierAttrSpec("power", "电源开关", "switch", writable=True, cloud_key="onOffStatus"),
            HaierAttrSpec("work_status", "工作状态", "sensor", cloud_key="machMode"),
            HaierAttrSpec(
                "remain_time",
                "剩余时间",
                "sensor",
                unit="min",
                device_class="duration",
                cloud_key="remainTimeMM",
            ),
            HaierAttrSpec("child_lock", "童锁", "switch", writable=True, cloud_key="lockStatus"),
        )
        eff_cat = cat
    elif cat == "fridge":
        attrs = (
            HaierAttrSpec(
                "fridge_temp",
                "冷藏目标温度",
                "number",
                unit="°C",
                device_class="temperature",
                min_value=1.0,
                max_value=9.0,
                step=1.0,
                writable=True,
                cloud_key="refrigeratorTemperature",
                int_value=True,
            ),
            HaierAttrSpec(
                "freezer_temp",
                "冷冻目标温度",
                "number",
                unit="°C",
                device_class="temperature",
                min_value=-24.0,
                max_value=-15.0,
                step=1.0,
                writable=True,
                cloud_key="freezerTemperature",
                int_value=True,
            ),
            HaierAttrSpec("quick_cool", "速冷", "switch", writable=True, cloud_key="quickCoolMode"),
            HaierAttrSpec("quick_freeze", "速冻", "switch", writable=True, cloud_key="quickFreezeMode"),
        )
        eff_cat = cat
    elif cat == "climate":
        attrs = (
            HaierAttrSpec("power", "电源开关", "switch", writable=True, cloud_key="onOffStatus"),
            HaierAttrSpec(
                "target_temp",
                "目标温度",
                "number",
                unit="°C",
                device_class="temperature",
                min_value=16.0,
                max_value=30.0,
                step=1.0,
                writable=True,
                cloud_key="targetTemperature",
                int_value=True,
            ),
            HaierAttrSpec(
                "current_temp",
                "室内温度",
                "sensor",
                unit="°C",
                device_class="temperature",
                cloud_key="indoorTemperature",
            ),
        )
        eff_cat = cat
    else:
        attrs = (HaierAttrSpec("power", "电源开关", "switch", writable=True, cloud_key="onOffStatus"),)
        eff_cat = cat or "washer"
    resolved_title = title or _DEFAULT_TITLES.get(eff_cat, m or "海尔智能家电")
    if eff_cat == "dishwasher" and "洗衣机" in resolved_title:
        resolved_title = resolved_title.replace("洗衣机", "洗碗机")
    return HaierProfile(model=m, title=resolved_title, category=eff_cat, attrs=attrs)
_SKIP_CLOUD_ATTRS = frozenset({"getAllProperty", "getAllAlarm"})
_PROGRAM_SELECT_CLOUD_KEYS = frozenset(
    {"washProg", "dishWashProg", "partitionWashStatus", "runningMode", "dryCycle"}
)
def is_lhpa200_digital_model(
    raw_attrs: Sequence[Mapping[str, Any]], title: str = ""
) -> bool:
    """Return True only when *raw_attrs* matches an ``LHPA200`` heat-pump water heater."""
    names = {
        str(a.get("name") or "").strip()
        for a in raw_attrs
        if isinstance(a, Mapping) and a.get("name")
    }
    if not names:
        return True
    if "dualHeaterMode" in names:
        return True
    if "heatingMode" in names or "scourTargetTemp" in names:
        return False
    return _detect_category(names, "", title) == "water_heater" and "oddHotWater" in names
def register_profile(profile: HaierProfile) -> HaierProfile:
    """Register *profile* in :data:`HAIER_PROFILES` for model lookup."""
    if profile.model and profile.model != LHPA200_PROFILE.model:
        old_fb = _FALLBACK_PROFILES.pop(profile.model, None)
        if old_fb is not None:
            _BY_CLOUD_CACHE.pop(id(old_fb), None)
        old_reg = HAIER_PROFILES.get(profile.model)
        if old_reg is not None and old_reg is not profile:
            _BY_CLOUD_CACHE.pop(id(old_reg), None)
        HAIER_PROFILES[profile.model] = profile
    return profile
def decode_cloud_value(spec: HaierAttrSpec, raw: Any) -> Any:
    """Decode a raw Haier digital-model string/primitive into *spec*'s normalized HA value."""
    if raw is None:
        return None
    if spec.platform in ("switch", "binary_sensor"):
        b = safe_bool(raw)
        return bool(b) if b is not None else None
    if spec.value_map:
        sraw = str(raw).strip()
        if spec.cloud_key == "heatingMode" and sraw == "0" and spec.options:
            return "整胆加热" if "整胆加热" in spec.options else spec.options[0]
        vmap, _rev, has_bool, _exact_bool = _value_map_tables(spec.value_map)
        if sraw in vmap:
            return vmap[sraw]
        if has_bool:
            b = safe_bool(raw)
            if b is not None:
                return vmap.get("true" if b else "false", sraw)
        return vmap.get(sraw, sraw)
    if spec.platform in ("sensor", "number") and not spec.options:
        fv = safe_float(raw)
        if fv is not None:
            return fv
    return str(raw) if spec.platform in ("select", "time", "sensor") else raw
def _infer_wire_type(raw: Mapping[str, Any]) -> str:
    """Infer Haier cloud ``BatchCmdReq`` wire type from a digital-model attribute definition."""
    vr = raw.get("valueRange")
    vr_map = vr if isinstance(vr, Mapping) else {}
    vtype = str(vr_map.get("type") or "").upper()
    if vtype == "LIST":
        dlist = [x for x in (vr_map.get("dataList") or ()) if isinstance(x, Mapping)]
        values = [it.get("data") for it in dlist]
        if not values:
            return ""
        if all(isinstance(v, bool) for v in values):
            return "bool"
        if all(isinstance(v, str) and v.strip().lower() in ("true", "false") for v in values):
            return "bool_string"
        if all(isinstance(v, int) and not isinstance(v, bool) for v in values):
            return "int"
        if all(isinstance(v, str) and v.strip().lstrip("-").isdigit() for v in values):
            return "int_string"
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            return "float"
        return ""
    if vtype == "STEP":
        step_m = vr_map.get("dataStep") if isinstance(vr_map.get("dataStep"), Mapping) else {}
        dtype = str(step_m.get("dataType") or "").strip().lower()
        if dtype in ("integer", "int"):
            return "int"
        if dtype in ("double", "float"):
            return "float"
        return ""
    if vtype == "BOOLEAN":
        return "bool"
    return ""


def _coerce_wire_type(wire_type: str, value: Any) -> Any:
    """Coerce *value* to the exact JSON wire type declared by the Haier digital model."""
    if wire_type == "bool":
        b = safe_bool(value)
        return bool(b) if b is not None else bool(value)
    if wire_type == "bool_string":
        b = safe_bool(value)
        return "true" if (b if b is not None else bool(value)) else "false"
    if wire_type == "int":
        fv = safe_float(value)
        return round(fv) if fv is not None else value
    if wire_type == "int_string":
        fv = safe_float(value)
        return str(round(fv)) if fv is not None else str(value)
    if wire_type == "float":
        fv = safe_float(value)
        return float(fv) if fv is not None else value
    return value


def encode_cloud_value(spec: HaierAttrSpec, value: Any) -> Any:
    """Encode a normalized UniHome value into the wire format expected by Haier ``BatchCmdReq``."""
    if spec.platform in ("switch", "binary_sensor"):
        b = safe_bool(value)
        bval = bool(b) if b is not None else bool(value)
        if spec.wire_type:
            return _coerce_wire_type(spec.wire_type, bval)
        return bval
    if spec.value_map:
        sval = str(value).strip()
        if spec.cloud_key == "dualHeaterMode" and spec.key == "mode":
            low = sval.lower()
            if low in ("dual_heat", "fast_heat", "performance", "1", "true"):
                return _coerce_wire_type(spec.wire_type, True) if spec.wire_type else True
            if low in ("heat_pump", "normal", "eco", "smart", "0", "false"):
                return _coerce_wire_type(spec.wire_type, False) if spec.wire_type else False
        _vmap, rev, _has_bool, exact_bool = _value_map_tables(spec.value_map)
        mapped = rev.get(sval, sval)
        if spec.wire_type:
            return _coerce_wire_type(spec.wire_type, mapped)
        if exact_bool:
            b = safe_bool(mapped)
            if b is not None:
                return b
        return mapped
    if spec.wire_type and not isinstance(value, bool):
        return _coerce_wire_type(spec.wire_type, value)
    if spec.int_value and not isinstance(value, bool):
        fv = safe_float(value)
        if fv is not None:
            return str(round(fv))
    if spec.platform == "number" and not isinstance(value, bool):
        fv = safe_float(value)
        if fv is not None:
            return str(round(fv)) if float(spec.step or 1.0).is_integer() else str(fv)
    return str(value)
def _camel_to_snake(name: str) -> str:
    s1 = _CAMEL_SPLIT_RE.sub(r"\1_\2", str(name or "").strip())
    return _NON_ALNUM_US_RE.sub("_", s1).strip("_").lower()
_COVER_ATTRS = frozenset({"openDegree", "motorControl", "curtainState"})
_DISHWASHER_ATTRS = frozenset(
    {
        "dishWashProg",
        "rinseAidStatus",
        "rinseAidLackStatus",
        "saltLackStatus",
        "saltStatus",
        "waterHardness",
        "softWaterLevel",
        "autoOpenDoor",
        "autoDoorOpenStatus",
        "upperBasketWash",
        "lowerBasketWash",
        "partitionWashZone",
    }
)
_WASHER_ATTRS = frozenset({"washProg", "partitionWashStatus", "spinSpeed", "washTemp"})
_FRIDGE_ATTRS = frozenset(
    {
        "refrigeratorTemperature",
        "freezerTemperature",
        "freshRoomTemperature",
        "varTempZoneTemperature",
        "quickCoolMode",
        "quickFreezeMode",
        "refrigeratorMode",
    }
)
_AC_WIND_ATTRS = frozenset({"windSpeed", "windSpeedL", "windSpeedR"})
_PURIFIER_ATTRS = frozenset({"pm25", "indoorPM25", "filterLife", "purifyMode"})
_FAN_WIND_ATTRS = frozenset({"windSpeed", "fanSpeed"})

_AC_MODE_LABELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("auto", ("自动", "智能", "auto")),
    ("cool", ("制冷", "冷风", "cool")),
    ("dry", ("除湿", "抽湿", "干燥", "dry", "dehumid")),
    ("heat", ("制热", "暖", "heat", "warm")),
    ("fan_only", ("送风", "通风", "吹风", "fan", "wind", "ventilat")),
    ("off", ("关闭", "关机", "off")),
)

_GAS_DESC_TOKS = ("燃气", "用气", "气量")
_GAS_M3_UNITS = frozenset({"m³", "m3", "立方", "方"})
_ENERGY_DESC_TOKS = ("用电", "耗电", "电能", "电度数", "节电", "能耗")
_ENERGY_KEY_TOKS = ("energy", "powerconsumption", "electricquantity", "electricity")
_VOLUME_DESC_TOKS = ("水量", "容积", "水箱容量", "升")
_VOLUME_KEY_TOKS = ("waterl", "watervolume", "tankcapacity", "hotwater", "usewater")
_MIN_DESC_TOKS = ("分钟", "剩余时间", "时长", "定时", "时间")
_MIN_KEY_TOKS = ("remaintime", "lefttime", "duration")
_SEC_UNITS = frozenset({"s", "sec", "seconds"})
_MIN_UNITS = frozenset({"min", "mins", "minute", "minutes"})
_HR_UNITS = frozenset({"h", "hr", "hour", "hours"})
_PASSTHROUGH_UNITS = frozenset({"W", "kWh", "L", "m³", "min", "s", "h"})


def _detect_category(names: set[str], model: str, title: str) -> str:
    ml = (model or "").lower()
    tl = (title or "").lower()
    if not _COVER_ATTRS.isdisjoint(names):
        return "cover"
    if (
        not _DISHWASHER_ATTRS.isdisjoint(names)
        or _MODEL_DISHWASHER_RE.search(ml)
        or "dish" in ml
        or "洗碗" in tl
    ):
        return "dishwasher"
    if not _WASHER_ATTRS.isdisjoint(names):
        return "washer"
    if "dryCycle" in names or "dryLevel" in names or (
        "dryMode" in names and "targetTemperature" not in names and "operationMode" not in names
    ):
        return "dryer"
    if "runningMode" in names and "targetTemperature" not in names and "operationMode" not in names:
        if "dry" in ml or "干衣" in tl or "烘" in tl:
            return "dryer"
        return "washer"
    if not _FRIDGE_ATTRS.isdisjoint(names):
        return "fridge"
    if "operationMode" in names and (
        not _AC_WIND_ATTRS.isdisjoint(names)
        or ("targetTemperature" in names and "indoorTemperature" in names)
    ):
        return "climate"
    if "targetHumidity" in names or (
        "humidity" in names and "targetTemperature" not in names and "operationMode" not in names
    ) or "dehumidMode" in names:
        return "humidifier"
    if not _PURIFIER_ATTRS.isdisjoint(names) and "targetTemperature" not in names:
        return "air_purifier"
    if "smokeWindSpeed" in names or "hoodLight" in names or (
        "windSpeed" in names and "lightStatus" in names and "operationMode" not in names
    ) or "油烟机" in tl or "hood" in ml:
        return "range_hood"
    if (
        not _FAN_WIND_ATTRS.isdisjoint(names)
        and "targetTemperature" not in names
        and "operationMode" not in names
        and "openDegree" not in names
    ):
        return "fan"
    if "outWaterTemp" in names and "targetTemp" in names:
        return "water_heater"
    if "targetTemperature" in names and "currentTemperature" in names and "heatingMode" in names:
        return "water_heater"
    return infer_haier_category_from_model(model, title) or "water_heater"


def _normalize_ac_mode_label(code: str, desc: str) -> str:
    d = (desc or "").strip().lower()
    for canonical, words in _AC_MODE_LABELS:
        if any(w in d for w in words):
            return canonical
    return (desc or code).strip()


def _infer_unit_and_class(
    ckey: str,
    desc: str,
    step_m: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    low = ckey.lower()
    raw_unit = str(step_m.get("unit") or "").strip()
    raw_unit_low = raw_unit.lower()
    if "温度" in desc or (("temp" in low) and "unit" not in low and "mode" not in low):
        return "°C", "temperature"
    if "湿度" in desc or "humidity" in low:
        return "%", "humidity"
    if low == "opendegree" or "开度" in desc or "position" in low:
        return "%", None
    if "电池" in desc or "battery" in low:
        return "%", "battery"
    if "转速" in desc or "spinspeed" in low or raw_unit_low == "rpm":
        return "rpm", None
    if "gas" in low or any(w in desc for w in _GAS_DESC_TOKS):
        if raw_unit in _GAS_M3_UNITS or "m³" in desc or "立方" in desc:
            return "m³", "gas"
        if ckey.endswith("L") or "升" in desc or raw_unit == "L":
            return "L", "gas"
        return "m³", "gas"
    if any(w in desc for w in _ENERGY_DESC_TOKS) or any(w in low for w in _ENERGY_KEY_TOKS):
        return "kWh", "energy"
    if "功率" in desc or (
        "power" in low
        and "consumption" not in low
        and "saved" not in low
        and "onoff" not in low
        and "status" not in low
    ):
        return "W", "power"
    if any(w in desc for w in _VOLUME_DESC_TOKS) or any(w in low for w in _VOLUME_KEY_TOKS):
        return "L", "volume"
    if (
        ckey.endswith(("SS", "Sec"))
        or "秒" in desc
        or "second" in low
        or raw_unit_low in _SEC_UNITS
    ):
        return "s", "duration"
    if (
        ckey.endswith(("MM", "Min"))
        or any(w in desc for w in _MIN_DESC_TOKS)
        or any(w in low for w in _MIN_KEY_TOKS)
        or raw_unit_low in _MIN_UNITS
    ):
        return "min", "duration"
    if ckey.endswith("HH") or "小时" in desc or raw_unit_low in _HR_UNITS:
        return "h", "duration"
    if raw_unit in ("°C", "℃"):
        return "°C", "temperature"
    if raw_unit == "%":
        return "%", None
    if raw_unit in _PASSTHROUGH_UNITS:
        return raw_unit, None
    return None, None


def profile_from_digital_model(
    model: str,
    title: str,
    raw_attrs: Sequence[Mapping[str, Any]],
    *,
    base: HaierProfile | None = None,
) -> HaierProfile:
    """Synthesize a :class:`HaierProfile` from Haier cloud digital-model attributes."""
    attrs: list[HaierAttrSpec] = list(base.attrs) if base is not None else []
    actions: list[tuple[str, str, str]] = list(base.actions) if base is not None else []
    known_cloud = {a.cloud_key for a in attrs if a.cloud_key} | {act[2] for act in actions if act[2]}
    known_keys = {a.key for a in attrs} | {act[0] for act in actions}

    raw_by_name = {
        str(r.get("name") or "").strip(): r
        for r in raw_attrs
        if isinstance(r, Mapping) and r.get("name")
    }
    raw_names = set(raw_by_name)
    category = base.category if base is not None else _detect_category(raw_names, model, title)
    tgt_raw = raw_by_name.get("targetTemperature")
    scour_raw = raw_by_name.get("scourTargetTemp")
    has_scour_setter = bool(
        category == "water_heater"
        and isinstance(scour_raw, Mapping)
        and scour_raw.get("writable")
        and not (isinstance(tgt_raw, Mapping) and tgt_raw.get("writable"))
    )

    for raw in raw_attrs:
        if not isinstance(raw, Mapping):
            continue
        ckey = str(raw.get("name") or "").strip()
        if not ckey or ckey in _SKIP_CLOUD_ATTRS or ckey in known_cloud:
            continue
        desc = str(raw.get("desc") or ckey).strip()
        writable = bool(raw.get("writable"))
        readable = bool(raw.get("readable", True))
        vr = raw.get("valueRange")
        vr_map = vr if isinstance(vr, Mapping) else {}
        vtype = str(vr_map.get("type") or "").upper()
        wtype = _infer_wire_type(raw)
        key = "reported_target_temp" if (has_scour_setter and ckey == "targetTemperature") else (_camel_to_snake(ckey) or ckey.lower())
        if key in known_keys:
            key = f"{key}_dm"

        if vtype == "LIST":
            dlist = [x for x in (vr_map.get("dataList") or ()) if isinstance(x, Mapping)]
            is_bool = len(dlist) in (1, 2) and {
                str(dlist[i].get("data")).lower() for i in range(len(dlist))
            } <= {"true", "false"}
            if writable and is_bool and (len(dlist) == 1 or not readable):
                actions.append((key, desc, ckey))
                known_cloud.add(ckey)
                known_keys.add(key)
                continue
            if not readable and not writable:
                known_cloud.add(ckey)
                known_keys.add(key)
                continue
            if is_bool and len(dlist) == 2:
                plat = "switch" if writable else "binary_sensor"
                attrs.append(
                    HaierAttrSpec(key, desc, plat, writable=writable, cloud_key=ckey, wire_type=wtype)
                )
            else:
                raw_pairs = [
                    (str(it.get("data", "")), str(it.get("desc") or it.get("data", "")))
                    for it in dlist
                ]
                if category == "climate" and ckey == "operationMode":
                    seen_lbl: set[str] = set()
                    norm_pairs: list[tuple[str, str]] = []
                    for code, lbl in raw_pairs:
                        nlbl = _normalize_ac_mode_label(code, lbl)
                        if nlbl in seen_lbl:
                            nlbl = f"{nlbl}_{code}"
                        seen_lbl.add(nlbl)
                        norm_pairs.append((code, nlbl))
                    pairs = tuple(norm_pairs)
                else:
                    pairs = tuple(raw_pairs)
                if category == "water_heater" and ckey == "heatingMode":
                    filtered = [lbl for code, lbl in pairs if code != "0"]
                    opts = tuple(filtered) if filtered else tuple(lbl for _, lbl in pairs)
                else:
                    opts = tuple(lbl for _, lbl in pairs)
                plat = "select" if writable else "sensor"
                attrs.append(
                    HaierAttrSpec(
                        key,
                        desc,
                        plat,
                        options=opts,
                        writable=writable,
                        cloud_key=ckey,
                        value_map=pairs,
                        wire_type=wtype,
                    )
                )
                if (
                    not writable
                    and readable
                    and len(pairs) > 1
                    and ckey in _PROGRAM_SELECT_CLOUD_KEYS
                ):
                    sel_key = f"{key}_sel"
                    if sel_key not in known_keys:
                        attrs.append(
                            HaierAttrSpec(
                                sel_key,
                                f"{desc}选择",
                                "select",
                                options=opts,
                                writable=True,
                                cloud_key=ckey,
                                value_map=pairs,
                                wire_type=wtype,
                            )
                        )
                        known_keys.add(sel_key)
        elif vtype == "STEP":
            step_m = vr_map.get("dataStep") if isinstance(vr_map.get("dataStep"), Mapping) else {}
            mn = safe_float(step_m.get("minValue"))
            mx = safe_float(step_m.get("maxValue"))
            st = safe_float(step_m.get("step")) or 1.0
            dtype = str(step_m.get("dataType") or "").lower()
            is_int = "int" in dtype
            unit, dc = _infer_unit_and_class(ckey, desc, step_m)
            if writable and readable:
                attrs.append(
                    HaierAttrSpec(
                        key,
                        desc,
                        "number",
                        unit=unit,
                        device_class=dc,
                        min_value=mn,
                        max_value=mx,
                        step=st,
                        writable=True,
                        cloud_key=ckey,
                        int_value=is_int,
                        wire_type=wtype,
                    )
                )
            elif readable:
                attrs.append(
                    HaierAttrSpec(
                        key,
                        desc,
                        "sensor",
                        unit=unit,
                        device_class=dc,
                        cloud_key=ckey,
                        entity_category="diagnostic" if (has_scour_setter and ckey == "targetTemperature") else None,
                    )
                )
        elif vtype == "TIME" and writable:
            attrs.append(HaierAttrSpec(key, desc, "time", writable=True, cloud_key=ckey))
        elif vtype == "BOOLEAN":
            if not readable and not writable:
                known_cloud.add(ckey)
                known_keys.add(key)
                continue
            plat = "switch" if writable else "binary_sensor"
            attrs.append(
                HaierAttrSpec(key, desc, plat, writable=writable, cloud_key=ckey, wire_type="bool")
            )
        known_cloud.add(ckey)
        known_keys.add(key)

    raw_title = str(title or (base.title if base else model))
    if category == "dishwasher" and "洗衣机" in raw_title:
        raw_title = raw_title.replace("洗衣机", "洗碗机")
    if category == "dishwasher" and "海尔/卡萨帝洗碗机" not in raw_title and (model or "").strip():
        if raw_title == (model or "").strip():
            raw_title = _DEFAULT_TITLES.get("dishwasher", raw_title)
    return HaierProfile(
        model=model,
        title=raw_title,
        category=category,
        attrs=tuple(attrs),
        actions=tuple(actions),
    )


def profile_for(model: str) -> HaierProfile:
    """Return registered digital-model profile, model-inferred baseline profile, or LHPA200 default."""
    m = (model or "").strip()
    if not m or m == LHPA200_PROFILE.model:
        return LHPA200_PROFILE
    registered = HAIER_PROFILES.get(m)
    if registered is not None:
        return registered
    fb = _FALLBACK_PROFILES.get(m)
    if fb is None:
        fb = fallback_profile_for_model(m)
        if len(_FALLBACK_PROFILES) >= _MAX_PROFILE_CACHE:
            _FALLBACK_PROFILES.pop(next(iter(_FALLBACK_PROFILES)))
        _FALLBACK_PROFILES[m] = fb
    return fb


def profile_descriptors(model: str) -> list[dict[str, Any]]:
    """Return JSON-serializable entity descriptors for *model*."""
    prof = profile_for(model)
    return [
        {
            "key": a.key,
            "name": a.name,
            "platform": a.platform,
            "unit": a.unit,
            "device_class": a.device_class,
            "writable": a.writable,
            "options": list(a.options),
            "min": a.min_value,
            "max": a.max_value,
            "step": a.step,
            "entity_category": a.entity_category,
        }
        for a in prof.attrs
    ]


_POWER_MIOT_KEYS: frozenset[str] = frozenset({
    "power",
    "on",
    "on_off",
    "on_off_status",
    "power_status",
    "power_switch",
})

_MIOT_PROP_MAP: dict[str, tuple[str, str]] = {
    "power": ("on", "00000006"),
    "on": ("on", "00000006"),
    "on_off": ("on", "00000006"),
    "on_off_status": ("on", "00000006"),
    "power_status": ("on", "00000006"),
    "power_switch": ("on", "00000006"),
    "mode": ("mode", "00000008"),
    "operation_mode": ("mode", "00000008"),
    "heating_mode": ("mode", "00000008"),
    "target_temp": ("target-temperature", "00000021"),
    "target_temperature": ("target-temperature", "00000021"),
    "scour_target_temp": ("target-temperature", "00000021"),
    "current_temp": ("temperature", "00000020"),
    "current_temperature": ("temperature", "00000020"),
    "indoor_temp": ("temperature", "00000020"),
    "indoor_temperature": ("temperature", "00000020"),
    "out_water_temp": ("temperature", "00000020"),
    "outdoor_temperature": ("outdoor-temperature", "00000020"),
    "fan_level": ("fan-level", "00000016"),
    "wind_speed": ("fan-level", "00000016"),
    "wind_speed_l": ("fan-level", "00000016"),
    "fan_speed": ("fan-level", "00000016"),
    "speed": ("speed-level", "0000001B"),
    "swing": ("vertical-swing", "00000032"),
    "vertical_swing": ("vertical-swing", "00000032"),
    "wind_direction_vertical": ("vertical-swing", "00000032"),
    "wind_direction_vertical_l": ("vertical-swing", "00000032"),
    "horizontal_swing": ("horizontal-swing", "00000033"),
    "wind_direction_horizontal": ("horizontal-swing", "00000033"),
    "wind_direction_horizontal_l": ("horizontal-swing", "00000033"),
    "oscillating": ("oscillating", "00000034"),
    "target_position": ("target-position", "00000041"),
    "open_degree": ("target-position", "00000041"),
    "current_position": ("current-position", "0000003A"),
    "motor_control": ("motor-control", "00000040"),
    "status": ("status", "00000007"),
    "work_status": ("status", "00000007"),
    "left_time": ("left-time", "0000003C"),
    "remain_time": ("left-time", "0000003C"),
    "remain_time_mm": ("left-time", "0000003C"),
    "target_humidity": ("target-humidity", "00000022"),
    "current_humidity": ("relative-humidity", "00000007"),
    "relative_humidity": ("relative-humidity", "00000007"),
    "humidity": ("relative-humidity", "00000007"),
    "child_lock": ("physical-controls-locked", "0000001D"),
    "child_lock_status": ("physical-controls-locked", "0000001D"),
    "power_w": ("electric-power", "00000090"),
    "energy_kwh": ("power-consumption", "00000091"),
    "device_time": ("device-time", "0000101F"),
}

_UNIT_TO_MIOT: dict[str, str] = {
    "°C": "celsius",
    "°F": "fahrenheit",
    "%": "percentage",
    "W": "watt",
    "kW": "kw",
    "Wh": "wh",
    "kWh": "kwh",
    "L": "L",
    "m³": "m³",
    "min": "minutes",
    "s": "seconds",
    "h": "hours",
    "rpm": "rpm",
}


def profile_spec_doc(model_or_profile: str | HaierProfile) -> dict[str, Any]:
    """Synthesize a valid MIoT v2 instance spec document for *model_or_profile*."""
    prof = model_or_profile if isinstance(model_or_profile, HaierProfile) else profile_for(model_or_profile)
    slug = prof.slug
    _, _, svc_name, svc_code = _CATEGORY_MIOT.get(
        prof.category, ("water-heater", "0000A02A", "water-heater", "0000783E")
    )
    used_prop_names: set[str] = set()
    has_primary_target = any(a.key in ("target_temp", "target_temperature") for a in prof.attrs)
    props: list[dict[str, Any]] = []
    for idx, attr in enumerate(prof.attrs):
        if attr.key == "scour_target_temp" and has_primary_target:
            prop_name, prop_code = attr.key.replace("_", "-"), f"{0x00001000 + idx:08X}"
        elif attr.key in _POWER_MIOT_KEYS and attr.platform != "switch":
            prop_name, prop_code = attr.key.replace("_", "-"), f"{0x00001000 + idx:08X}"
        else:
            prop_name, prop_code = _MIOT_PROP_MAP.get(
                attr.key, (attr.key.replace("_", "-"), f"{0x00001000 + idx:08X}")
            )
        if prop_name in used_prop_names:
            prop_name = attr.key.replace("_", "-")
            prop_code = f"{0x00001000 + idx:08X}"
        if attr.platform == "time" and not prop_name.endswith("-time"):
            prop_name = f"{prop_name}-time"
        used_prop_names.add(prop_name)
        if attr.platform in ("switch", "binary_sensor"):
            fmt = "bool"
        elif attr.platform in ("select", "time") or (attr.platform == "sensor" and attr.options):
            fmt = "string"
        elif attr.platform in ("sensor", "number"):
            fmt = "float"
        else:
            fmt = "string"
        pdoc: dict[str, Any] = {
            "iid": idx + 1,
            "type": f"urn:miot-spec-v2:property:{prop_name}:{prop_code}:haier-{slug}:1",
            "description": attr.name,
            "format": fmt,
            "access": ["read", "write", "notify"] if attr.writable else ["read", "notify"],
        }
        if attr.unit:
            pdoc["unit"] = _UNIT_TO_MIOT.get(attr.unit, attr.unit)
        if attr.min_value is not None and attr.max_value is not None:
            step = attr.step if attr.step is not None else 1.0
            pdoc["value-range"] = [float(attr.min_value), float(attr.max_value), float(step)]
        if attr.options:
            pdoc["value-list"] = [{"value": opt, "description": opt} for opt in attr.options]
        if attr.entity_category:
            pdoc["x-unihome-entity-category"] = attr.entity_category
        props.append(pdoc)
    actions = [
        {
            "iid": idx + 1,
            "type": f"urn:miot-spec-v2:action:{akey.replace('_', '-')}:{0x00002801 + idx:08X}:haier-{slug}:1",
            "description": aname,
            "in": [],
            "out": [],
        }
        for idx, (akey, aname, _ck) in enumerate(prof.actions)
    ]
    return {
        "type": prof.urn,
        "description": prof.title,
        "services": [
            {
                "iid": 1,
                "type": f"urn:miot-spec-v2:service:device-information:00007801:haier-{slug}:1",
                "description": "Device Information",
                "properties": [],
            },
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:{svc_name}:{svc_code}:haier-{slug}:1",
                "description": prof.title,
                "properties": props,
                **({"actions": actions} if actions else {}),
            },
        ],
    }
