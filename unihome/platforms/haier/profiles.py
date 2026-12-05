"""Clean-room device attribute profiles for Haier local LAN appliances."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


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


@dataclass(frozen=True, slots=True)
class HaierProfile:
    """Attribute map for a Haier LAN device model."""

    model: str
    title: str
    category: str
    attrs: tuple[HaierAttrSpec, ...]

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
        HaierAttrSpec("power", "电源开关", "switch", writable=True),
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
        ),
        HaierAttrSpec("current_temp", "当前水温", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("tank_temp", "水箱温度", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("coil_temp", "盘管温度", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("ambient_temp", "环境温度", "sensor", unit="°C", device_class="temperature"),
        HaierAttrSpec("heating", "制热状态", "binary_sensor", device_class="heat"),
        HaierAttrSpec("defrost", "化霜状态", "binary_sensor"),
        HaierAttrSpec("power_w", "实时功率", "sensor", unit="W", device_class="power"),
        HaierAttrSpec("energy_kwh", "累计用电量", "sensor", unit="kWh", device_class="energy"),
        HaierAttrSpec("dual_heater", "双源速热", "switch", writable=True),
        HaierAttrSpec("odd_hot_water", "剩余热水量", "sensor", unit="L"),
        HaierAttrSpec("work_status", "工作状态", "sensor", options=("保温", "加热")),
    ),
)

HAIER_PROFILES: dict[str, HaierProfile] = {
    LHPA200_PROFILE.model: LHPA200_PROFILE,
}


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
        elif attr.platform == "select" or (attr.platform == "sensor" and attr.options):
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
            },
        ],
    }
