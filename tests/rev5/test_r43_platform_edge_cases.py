"""Edge-case regression tests for platform entities (r43)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.components.climate import ClimateEntityFeature, HVACMode  # noqa: E402
from homeassistant.components.fan import FanEntityFeature  # noqa: E402
from homeassistant.components.light import ColorMode  # noqa: E402
from homeassistant.components.vacuum import VacuumActivity  # noqa: E402

from custom_components.unihome.climate import UniHomeClimate  # noqa: E402
from custom_components.unihome.event import UniHomeEvent, event_attributes, event_types  # noqa: E402
from custom_components.unihome.fan import UniHomeFan  # noqa: E402
from custom_components.unihome.humidifier import UniHomeHumidifier  # noqa: E402
from custom_components.unihome.light import UniHomeLight  # noqa: E402
from custom_components.unihome.number import UniHomeNumber  # noqa: E402
from custom_components.unihome.sensor import (  # noqa: E402
    UniHomeCloudStatSensor,
    UniHomeLinkStat,
    UniHomeSensor,
    _clean_sensor_float,
)
from custom_components.unihome.vacuum import UniHomeVacuum, activity_word  # noqa: E402
from tests.tha2.conftest import FakeRt, INFO, desc, make  # noqa: E402
from unihome.core.entities import EntityDesc, EventRef, Platform  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import Event, TransportKind  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Light: skip redundant on=True and infer color_mode from mode description
# ---------------------------------------------------------------------------


async def test_light_skips_redundant_on_and_resolves_color_mode_from_mode() -> None:
    on, bri, ct, color, mode = (2, 1), (2, 2), (2, 3), (2, 4), (2, 5)
    rt = FakeRt()
    rt.lists[mode] = [
        (0, "Daylight"),
        (1, "Color"),
        (2, "Night"),
        (3, "Rainbow"),
        (4, "Reading"),
        (5, "Color Temp"),
        (6, "Custom"),
    ]
    ent, _ = make(
        UniHomeLight,
        {"on": on, "brightness": bri, "color_temp": ct, "color": color, "mode": mode},
        rt=rt,
        platform=Platform.LIGHT,
        color_temp_kelvin=(2700, 6500),
    )

    # Turning on from unknown/off includes on=True
    await ent.async_turn_on(brightness=128)
    assert rt.last[on] is True
    assert bri in rt.last

    rt.values[on] = False
    await ent.async_turn_on(color_temp_kelvin=4000)
    assert rt.last == {on: True, ct: 4000}

    # Already on + setting another attribute skips redundant on=True
    rt.values[on] = True
    await ent.async_turn_on(brightness=255)
    assert rt.last == {bri: 100}
    await ent.async_turn_on(rgb_color=(10, 20, 30))
    assert rt.last == {color: (10 << 16) | (20 << 8) | 30}
    await ent.async_turn_on(effect="Night")
    assert rt.last == {mode: 2}

    # Bare turn_on() still sends on=True even when already on
    await ent.async_turn_on()
    assert rt.last == {on: True}

    # color_mode inspects mode description when both RGB and COLOR_TEMP are supported
    rt.values[mode] = 1
    assert ent.color_mode == ColorMode.RGB
    rt.values[mode] = 3
    assert ent.color_mode == ColorMode.RGB
    rt.values[mode] = 0
    assert ent.color_mode == ColorMode.COLOR_TEMP
    rt.values[mode] = 2
    assert ent.color_mode == ColorMode.COLOR_TEMP
    rt.values[mode] = 4
    assert ent.color_mode == ColorMode.COLOR_TEMP
    rt.values[mode] = 5
    assert ent.color_mode == ColorMode.COLOR_TEMP

    # Unrecognized mode falls back to _last_mode
    rt.values[mode] = 6
    assert ent.color_mode == ColorMode.RGB


# ---------------------------------------------------------------------------
# 2. Climate: numeric fan_range + HVACMode.OFF preservation
# ---------------------------------------------------------------------------


async def test_climate_numeric_fan_range_and_off_preservation() -> None:
    on, mode, target, fan_lvl = (2, 1), (2, 2), (2, 3), (2, 6)
    rt = FakeRt()
    rt.lists[mode] = [(0, "Auto"), (1, "Cool"), (2, "Heat")]
    ent, _ = make(
        UniHomeClimate,
        {"on": on, "mode": mode, "target_temperature": target, "fan_level": fan_lvl},
        rt=rt,
        platform=Platform.CLIMATE,
        fan_range=[1, 5, 1],
    )
    assert ent.supported_features & ClimateEntityFeature.FAN_MODE
    assert ent.fan_modes == ["1", "2", "3", "4", "5"]

    rt.values[fan_lvl] = 3
    assert ent.fan_mode == "3"
    rt.values[fan_lvl] = 99
    assert ent.fan_mode is None

    # OFF is preserved across partial mode updates and async_set_fan_mode never turns unit ON
    rt.values[on] = False
    rt.values[mode] = 1
    assert ent.hvac_mode == HVACMode.OFF

    await ent.async_set_fan_mode("4")
    assert rt.last == {fan_lvl: 4}
    assert on not in rt.last
    assert ent.hvac_mode == HVACMode.OFF

    with pytest.raises(ValueError):
        await ent.async_set_fan_mode("9")

    # 2-element fan_range [lo, hi] without explicit step defaults to step=1
    ent2, rt2 = make(
        UniHomeClimate,
        {"on": on, "mode": mode, "fan_level": fan_lvl},
        platform=Platform.CLIMATE,
        fan_range=[10, 30, 10],
    )
    assert ent2.fan_modes == ["10", "20", "30"]
    await ent2.async_set_fan_mode("20")
    assert rt2.last == {fan_lvl: 20}

    # Mode-only OFF (no "on" role) stays OFF across partial updates to other props
    rt3 = FakeRt()
    rt3.lists[mode] = [(0, "Off"), (1, "Cool")]
    ent3, _ = make(
        UniHomeClimate,
        {"mode": mode, "fan_level": fan_lvl},
        rt=rt3,
        platform=Platform.CLIMATE,
        fan_range=[1, 3],
    )
    rt3.values[mode] = 0
    rt3.values[fan_lvl] = 2
    assert ent3.hvac_mode == HVACMode.OFF
    assert ent3.fan_mode == "2"


# ---------------------------------------------------------------------------
# 3. Fan: direction support + hardened percentage/preset_mode
# ---------------------------------------------------------------------------


async def test_fan_direction_and_hardened_fan_level() -> None:
    on, speed, level, direction = (2, 1), (2, 2), (2, 3), (2, 5)
    rt = FakeRt()
    rt.lists[level] = [(1, "Low"), (2, "High")]
    rt.lists[direction] = [(0, "Clockwise"), (1, "Counter-clockwise")]
    ent, _ = make(
        UniHomeFan,
        {"on": on, "speed": speed, "fan_level": level, "direction": direction},
        rt=rt,
        platform=Platform.FAN,
        speed_range=(1, 3),
    )
    assert ent.supported_features & FanEntityFeature.DIRECTION

    rt.values[direction] = 0
    assert ent.current_direction == "forward"
    rt.values[direction] = 1
    assert ent.current_direction == "reverse"

    await ent.async_set_direction("reverse")
    assert rt.last == {direction: 1}
    await ent.async_set_direction("forward")
    assert rt.last == {direction: 0}
    with pytest.raises(ValueError):
        await ent.async_set_direction("sideways")

    # Non-numeric / unknown values never raise ValueError
    rt.values[on] = True
    rt.values[speed] = "Level1"
    assert ent.percentage is None
    rt.values[level] = "Level1"
    assert ent.preset_mode is None
    rt.values[level] = 999
    assert ent.preset_mode is None

    # Direction without value_list (uint8 spec prop)
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:fan:0000A005:test:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:fan:00007808:test:1",
            "properties": [
                {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006:test:1", "format": "bool", "access": ["read", "write"]},
                {"iid": 5, "type": "urn:miot-spec-v2:property:direction:00000099:test:1", "format": "uint8", "access": ["read", "write"]},
            ],
        }],
    })
    rt2 = FakeRt()
    rt2.hub.spec = spec
    ent2, _ = make(UniHomeFan, {"on": on, "direction": direction}, rt=rt2, platform=Platform.FAN)
    rt2.values[direction] = 1
    assert ent2.current_direction == "reverse"
    rt2.values[direction] = 5
    assert ent2.current_direction is None
    await ent2.async_set_direction("forward")
    assert rt2.last == {direction: 0}


# ---------------------------------------------------------------------------
# 4. Vacuum: base-station / mop-washing states + CamelCase splitting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [
        ("washbreak", "cleaning"),
        ("Wash Break", "cleaning"),
        ("WashBreak", "cleaning"),
        ("MultiTaskStationWorking", "cleaning"),
        ("multitaskstationworking", "cleaning"),
        ("StationWorking", "cleaning"),
        ("stationworking", "cleaning"),
        ("Washing", "cleaning"),
        ("Mopping", "cleaning"),
        ("SelfCleaning", "cleaning"),
        ("selfcleaning", "cleaning"),
        ("ExitCharging", "idle"),
        ("GoCharging", "returning"),
        ("CLean Completed", "idle"),
    ],
)
def test_vacuum_station_and_camelcase_states(raw_state: str, expected: str) -> None:
    assert activity_word(raw_state) == expected

    rt = FakeRt()
    rt.lists[(2, 1)] = [(1, raw_state)]
    vac, _ = make(UniHomeVacuum, {"status": (2, 1)}, rt=rt, platform=Platform.VACUUM, actions={"start": (2, 1)})
    rt.values[(2, 1)] = 1
    assert vac.activity == VacuumActivity(expected)


# ---------------------------------------------------------------------------
# 5. Humidifier: enumerated value-list target_humidity
# ---------------------------------------------------------------------------


async def test_humidifier_enumerated_target_humidity() -> None:
    on, target = (2, 1), (2, 2)
    rt = FakeRt()
    rt.lists[target] = [(0, "40%"), (1, "50"), (2, "60 %")]
    hum, _ = make(
        UniHomeHumidifier,
        {"on": on, "target_humidity": target},
        rt=rt,
        platform=Platform.HUMIDIFIER,
    )
    assert hum.min_humidity == 40.0
    assert hum.max_humidity == 60.0

    rt.values[target] = 1
    assert hum.target_humidity == 50.0
    rt.values[target] = 99
    assert hum.target_humidity is None

    await hum.async_set_humidity(47)
    assert rt.last == {target: 1}
    await hum.async_set_humidity(43)
    assert rt.last == {target: 0}
    await hum.async_set_humidity(85)
    assert rt.last == {target: 2}


# ---------------------------------------------------------------------------
# 6. Number: reject NaN/Inf and clamp to bounds
# ---------------------------------------------------------------------------


async def test_number_rejects_non_finite_and_clamps_bounds() -> None:
    num, rt = make(
        UniHomeNumber,
        {"value": (2, 1)},
        platform=Platform.NUMBER,
        min=10,
        max=50,
        step=1,
    )
    for bad in (float("nan"), float("inf"), float("-inf")):
        await num.async_set_native_value(bad)
    assert rt.writes == []

    await num.async_set_native_value(2)
    assert rt.last == {(2, 1): 10}
    await num.async_set_native_value(120)
    assert rt.last == {(2, 1): 50}

    # With value_ratio (native bounds become [0.0, 10.0])
    num_r, rt_r = make(
        UniHomeNumber,
        {"value": (2, 1)},
        platform=Platform.NUMBER,
        min=0,
        max=100,
        step=1,
        value_ratio=0.1,
    )
    await num_r.async_set_native_value(4.5)
    assert rt_r.last == {(2, 1): 45}
    await num_r.async_set_native_value(25.0)
    assert rt_r.last == {(2, 1): 100}
    await num_r.async_set_native_value(-5.0)
    assert rt_r.last == {(2, 1): 0}


# ---------------------------------------------------------------------------
# 7. Sensor: non-numeric string safety across _clean_sensor_float / round / restore
# ---------------------------------------------------------------------------


async def test_sensor_non_numeric_string_safety() -> None:
    assert _clean_sensor_float("N/A", 2, None) == "N/A"
    assert _clean_sensor_float("24.7", 1, "temperature") == "24.7"
    assert _clean_sensor_float(24.700001, None, "temperature") == 24.7

    rt = FakeRt()
    sen = UniHomeSensor(
        rt,
        INFO,
        desc(Platform.SENSOR, {"value": (2, 1)}, state_class="measurement", precision=1),
    )

    for restored_str in ("N/A", "unavailable", "nan", "inf", "bad"):
        sen._restored = None

        async def _fake_restore(val=restored_str) -> str:
            return val

        sen.async_restore_last_value = _fake_restore  # type: ignore[method-assign]
        await sen.async_added_to_hass()
        assert sen.native_value is None

    # Non-string restored value does not raise TypeError
    async def _fake_non_str() -> Any:
        return object()

    sen.async_restore_last_value = _fake_non_str  # type: ignore[method-assign]
    await sen.async_added_to_hass()
    assert sen.native_value is None

    # Valid numeric string restores and cleans properly
    async def _fake_valid() -> str:
        return "24.700001"

    sen.async_restore_last_value = _fake_valid  # type: ignore[method-assign]
    await sen.async_added_to_hass()
    assert sen.native_value == 24.7

    # Cloud stat sensor also handles non-numeric / NaN safely
    cs = UniHomeCloudStatSensor(rt, INFO, desc(Platform.SENSOR, {}, cloud_stat="power_cost_today"))

    async def _bad_cloud() -> str:
        return "nan"

    cs.async_restore_last_value = _bad_cloud  # type: ignore[method-assign]
    await cs.async_added_to_hass()
    assert cs.native_value is None

    # Link stat latency guards non-finite / bool
    rt_link = SimpleNamespace(
        hub=SimpleNamespace(device=lambda _d: SimpleNamespace(extra={"rssi": True}), spec_for=lambda _d: None),
        route=lambda _d: {"p50_ms": float("nan"), "path": "lan"},
        path_metrics=lambda _d: {},
        last_seen={},
        available=lambda _d: True,
        device_info=lambda _i: {},
    )
    lat = UniHomeLinkStat(rt_link, INFO, desc(Platform.SENSOR, {}, diagnostic="link", stat="latency"))
    assert lat.native_value is None
    rssi = UniHomeLinkStat(rt_link, INFO, desc(Platform.SENSOR, {}, diagnostic="link", stat="rssi"))
    assert rssi.native_value is None


# ---------------------------------------------------------------------------
# 8. Event: NA / N/A fallback and colliding argument key preservation
# ---------------------------------------------------------------------------


def test_event_na_fallback_and_collision_preservation() -> None:
    d_na = EntityDesc(
        platform=Platform.EVENT,
        key="event_2_1",
        name="Button",
        siid=2,
        events={"event": EventRef(2, 1)},
        options={"event_type": "N/A", "urn": "urn:miot-spec-v2:event:click:00005007:test:1"},
    )
    assert event_types(d_na) == ["click"]

    d_na_list = EntityDesc(
        platform=Platform.EVENT,
        key="event_2_2",
        name="Motion",
        siid=2,
        events={"event": EventRef(2, 2)},
        options={"event_types": ["NA", "N/A"], "event_type": "NA"},
    )
    assert event_types(d_na_list) == ["event_2_2"]

    ent = UniHomeEvent(FakeRt(), INFO, d_na_list)
    assert ent._attr_event_types == ["event_2_2"]

    # Colliding event argument keys preserve both values with _p{piid} suffix
    ev = Event(
        did="9001",
        siid=2,
        eiid=1,
        args=[
            {"piid": 1, "value": "first"},
            {"piid": 1, "value": "second"},
            {"piid": 2, "value": 99, "source": "knob"},
            {"angle": 30},
            {"angle": 60},
        ],
        source=TransportKind.XIAOMIHUB,
    )
    attrs = event_attributes(ev)
    assert attrs["arg_1"] == "first"
    assert attrs["arg_1_p1"] == "second"
    assert attrs["arg_2"] == 99
    assert attrs["source"] == "xiaomihub"
    assert attrs["source_p2"] == "knob"
    assert attrs["angle"] == 30
    assert attrs["angle_p1"] == 60
