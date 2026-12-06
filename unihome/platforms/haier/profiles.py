"""Clean-room device attribute profiles for Haier local LAN appliances."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any

from unihome.core.values import safe_bool, safe_float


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
        return re.sub(r"[^a-z0-9]+", "-", self.model.lower()).strip("-") or "generic"

    @property
    def urn(self) -> str:
        return f"urn:miot-spec-v2:device:water-heater:0000A02A:haier-{self.slug}:1"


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
            options=("eco", "smart", "fast_heat", "vacation"),
            writable=True,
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
        HaierAttrSpec("tank_temp", "水箱温度", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("coil_temp", "盘管温度", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("ambient_temp", "环境温度", "sensor", unit="°C", device_class="temperature"),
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
        HaierAttrSpec("dual_heater", "双源速热", "switch", writable=True, cloud_key="dualHeaterMode"),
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
        HaierAttrSpec("resn1_running", "预约1启停", "switch", writable=True, cloud_key="resn1RunningStatus"),
        HaierAttrSpec("resn1_cycle", "预约1循环", "switch", writable=True, cloud_key="resn1CycleStatus"),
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
        HaierAttrSpec("resn2_running", "预约2启停", "switch", writable=True, cloud_key="resn2RunningStatus"),
        HaierAttrSpec("resn2_cycle", "预约2循环", "switch", writable=True, cloud_key="resn2CycleStatus"),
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
        ),
        HaierAttrSpec(
            "pump_mode_max_temp",
            "热泵最高设定温度",
            "sensor",
            options=("80℃", "75℃", "65℃", "55℃"),
            cloud_key="pumpModeMaxTemp",
            value_map=(("0", "80℃"), ("1", "75℃"), ("2", "65℃"), ("3", "55℃")),
        ),
        HaierAttrSpec("pump_state", "热泵工作状态", "sensor", cloud_key="pumpState"),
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
        ),
        HaierAttrSpec("device_time", "当前时间", "time", writable=True, cloud_key="time"),
    ),
    actions=(("stop_alarm", "停止报警", "stopCurrentAlarm"),),
)

HAIER_PROFILES: dict[str, HaierProfile] = {
    LHPA200_PROFILE.model: LHPA200_PROFILE,
}

_SKIP_CLOUD_ATTRS = frozenset({"getAllProperty", "getAllAlarm"})


def decode_cloud_value(spec: HaierAttrSpec, raw: Any) -> Any:
    """Decode a raw Haier digital-model string/primitive into *spec*'s normalized HA value."""
    if raw is None:
        return None
    if spec.platform in ("switch", "binary_sensor"):
        b = safe_bool(raw)
        return bool(b) if b is not None else None
    if spec.value_map:
        sraw = str(raw).strip()
        return dict(spec.value_map).get(sraw, sraw)
    if spec.platform in ("sensor", "number") and not spec.options:
        fv = safe_float(raw)
        if fv is not None:
            return fv
    return str(raw) if spec.platform in ("select", "time", "sensor") else raw


def encode_cloud_value(spec: HaierAttrSpec, value: Any) -> Any:
    """Encode a normalized UniHome value into the wire format expected by Haier ``BatchCmdReq``."""
    if spec.platform in ("switch", "binary_sensor"):
        return bool(value)
    if spec.value_map:
        sval = str(value).strip()
        rev = {lbl: code for code, lbl in spec.value_map}
        return rev.get(sval, sval)
    if spec.int_value and not isinstance(value, bool):
        fv = safe_float(value)
        if fv is not None:
            return str(int(round(fv)))
    if spec.platform == "number" and not isinstance(value, bool):
        fv = safe_float(value)
        if fv is not None:
            return str(int(round(fv))) if float(spec.step or 1.0).is_integer() else str(fv)
    return str(value)


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or "").strip())
    return re.sub(r"[^a-zA-Z0-9]+", "_", s1).strip("_").lower()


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
        key = _camel_to_snake(ckey) or ckey.lower()
        if key in known_keys:
            key = f"{key}_dm"

        if vtype == "LIST":
            dlist = [x for x in (vr_map.get("dataList") or ()) if isinstance(x, Mapping)]
            if (
                writable
                and len(dlist) == 1
                and str(dlist[0].get("data")).lower() in ("true", "false")
            ):
                actions.append((key, desc, ckey))
                known_cloud.add(ckey)
                known_keys.add(key)
                continue
            is_bool = len(dlist) == 2 and {
                str(dlist[0].get("data")).lower(),
                str(dlist[1].get("data")).lower(),
            } <= {"true", "false"}
            if is_bool:
                plat = "switch" if writable else "binary_sensor"
                attrs.append(HaierAttrSpec(key, desc, plat, writable=writable, cloud_key=ckey))
            else:
                pairs = tuple(
                    (str(it.get("data", "")), str(it.get("desc") or it.get("data", "")))
                    for it in dlist
                )
                opts = tuple(lbl for _, lbl in pairs)
                plat = "select" if writable else "sensor"
                attrs.append(
                    HaierAttrSpec(
                        key, desc, plat, options=opts, writable=writable, cloud_key=ckey, value_map=pairs
                    )
                )
        elif vtype == "STEP":
            step_m = vr_map.get("dataStep") if isinstance(vr_map.get("dataStep"), Mapping) else {}
            mn = safe_float(step_m.get("minValue"))
            mx = safe_float(step_m.get("maxValue"))
            st = safe_float(step_m.get("step")) or 1.0
            dtype = str(step_m.get("dataType") or "").lower()
            is_int = "int" in dtype
            is_temp = "温度" in desc
            unit = "°C" if is_temp else None
            dc = "temperature" if is_temp else None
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
                    )
                )
            elif readable:
                attrs.append(
                    HaierAttrSpec(key, desc, "sensor", unit=unit, device_class=dc, cloud_key=ckey)
                )
        elif vtype == "TIME" and writable:
            attrs.append(HaierAttrSpec(key, desc, "time", writable=True, cloud_key=ckey))
        known_cloud.add(ckey)
        known_keys.add(key)

    return HaierProfile(
        model=model,
        title=title or (base.title if base else model),
        category=base.category if base else "water_heater",
        attrs=tuple(attrs),
        actions=tuple(actions),
    )


def profile_for(model: str) -> HaierProfile:
    """Return matching profile or default heat-pump water heater profile."""
    return HAIER_PROFILES.get(model, LHPA200_PROFILE)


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
        }
        for a in prof.attrs
    ]


_MIOT_PROP_MAP: dict[str, tuple[str, str]] = {
    "power": ("on", "00000006"),
    "mode": ("mode", "00000008"),
    "target_temp": ("target-temperature", "00000021"),
    "current_temp": ("temperature", "00000020"),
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
}


def profile_spec_doc(model_or_profile: str | HaierProfile) -> dict[str, Any]:
    """Synthesize a valid MIoT v2 instance spec document for *model_or_profile*."""
    prof = model_or_profile if isinstance(model_or_profile, HaierProfile) else profile_for(model_or_profile)
    slug = prof.slug
    props: list[dict[str, Any]] = []
    for idx, attr in enumerate(prof.attrs):
        prop_name, prop_code = _MIOT_PROP_MAP.get(
            attr.key, (attr.key.replace("_", "-"), f"{0x00001000 + idx:08X}")
        )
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
                "type": f"urn:miot-spec-v2:service:water-heater:0000783E:haier-{slug}:1",
                "description": prof.title,
                "properties": props,
                **({"actions": actions} if actions else {}),
            },
        ],
    }
