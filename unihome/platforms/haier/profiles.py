"""Clean-room device attribute profiles for Haier local LAN appliances."""

from __future__ import annotations

from dataclasses import dataclass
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
