"""Regression tests for Lane 3: real MIoT spec shapes across HA platforms, entities, and converters."""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.components.climate import ClimateEntityFeature, HVACMode  # noqa: E402
from homeassistant.components.cover import CoverEntityFeature  # noqa: E402
from homeassistant.components.fan import FanEntityFeature  # noqa: E402
from homeassistant.components.light import ColorMode  # noqa: E402
from homeassistant.components.vacuum import VacuumActivity, VacuumEntityFeature  # noqa: E402
from homeassistant.const import STATE_OFF  # noqa: E402

from custom_components.unihome.alarm_control_panel import UniHomeAlarm  # noqa: E402
from custom_components.unihome.camera import UniHomeCamera  # noqa: E402
from custom_components.unihome.climate import UniHomeClimate, hvac_for  # noqa: E402
from custom_components.unihome.cover import UniHomeCover, scale_to_ha  # noqa: E402
from custom_components.unihome.fan import UniHomeFan, pct_from_speed, speed_from_pct  # noqa: E402
from custom_components.unihome.humidifier import UniHomeHumidifier  # noqa: E402
from custom_components.unihome.light import UniHomeLight, int_to_rgb, rgb_to_int  # noqa: E402
from custom_components.unihome.lock import UniHomeLock  # noqa: E402
from custom_components.unihome.media_player import UniHomeMediaPlayer  # noqa: E402
from custom_components.unihome.number import UniHomeNumber  # noqa: E402
from custom_components.unihome.select import UniHomeSelect  # noqa: E402
from custom_components.unihome.sensor import UniHomeBinaryText, UniHomeSensor  # noqa: E402
from custom_components.unihome.switch import UniHomeSwitch  # noqa: E402
from custom_components.unihome.vacuum import UniHomeVacuum, activity_word  # noqa: E402
from custom_components.unihome.water_heater import UniHomeWaterHeater  # noqa: E402
from tests.tha2.conftest import FakeRt, make  # noqa: E402
from unihome.core.customizes.converters import (  # noqa: E402
    ClimateConverter,
    CoverConverter,
    FanConverter,
    HumidifierConverter,
    MediaPlayerConverter,
    VacuumConverter,
    Write,
    converter_for,
)
from unihome.core.entities import Platform, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo  # noqa: E402
from unihome.core.values import SpecValueError, coerce_value, decode_value  # noqa: E402

NS = "miot-spec-v2"


def _prop(
    iid: int,
    name: str,
    fmt: str = "uint8",
    access: tuple[str, ...] = ("read", "write", "notify"),
    *,
    unit: str | None = None,
    rng: tuple[float, float, float] | None = None,
    vlist: list[tuple[Any, str]] | None = None,
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "iid": iid,
        "type": f"urn:{NS}:property:{name}:{iid:08x}:test:1",
        "description": name.replace("-", " ").title(),
        "format": fmt,
        "access": list(access),
    }
    if unit is not None:
        d["unit"] = unit
    if rng is not None:
        d["value-range"] = list(rng)
    if vlist is not None:
        d["value-list"] = [{"value": v, "description": t} for v, t in vlist]
    return d


def _act(iid: int, name: str, ins: tuple[int, ...] = ()) -> dict[str, Any]:
    return {
        "iid": iid,
        "type": f"urn:{NS}:action:{name}:{iid:08x}:test:1",
        "description": name.replace("-", " ").title(),
        "in": list(ins),
        "out": [],
    }


def _svc(iid: int, name: str, props: list[dict[str, Any]], actions: list[dict[str, Any]] = ()) -> dict[str, Any]:
    return {
        "iid": iid,
        "type": f"urn:{NS}:service:{name}:{iid:08x}:test:1",
        "description": name.replace("-", " ").title(),
        "properties": list(props),
        "actions": list(actions),
        "events": [],
    }


def _dev(kind: str, model_tag: str, *services: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": f"urn:{NS}:device:{kind}:0000A000:{model_tag}:1",
        "description": kind.title(),
        "services": list(services),
    }


class _SpecRt(FakeRt):
    """FakeRt wired with a real DeviceSpec for spec_for / value_list lookups."""

    def __init__(self, spec: Any) -> None:
        super().__init__()
        self.hub = type("Hub", (), {"spec_for": lambda _s, _did: spec})()
        for svc in spec.services.values():
            for p in svc.properties.values():
                if p.value_list:
                    self.lists[(svc.siid, p.piid)] = [(i.value, i.description) for i in p.value_list]


def _ha_from_spec(spec_doc: dict[str, Any], model: str, cls_map: dict[Platform, type[Any]]):
    spec = parse_spec(spec_doc)
    ents = build_entities(spec, model)
    rt = _SpecRt(spec)
    info = DeviceInfo(did="d1", model=model, name=model, urn=spec_doc["type"])
    objs = {}
    for e in ents:
        cls = cls_map.get(e.platform)
        if cls is not None:
            objs[e.key] = cls(rt, info, e)
    return spec, ents, objs, rt


# ---------------------------------------------------------------------------
# 1. Cover: motor-control value-list, RO current-position, status, float/str
# ---------------------------------------------------------------------------


def test_cover_motor_value_list_and_jog_priority():
    # Matches lumi.curtain.acn002 + shuffled OpenJog/Drop/Rise variants
    doc = _dev(
        "curtain",
        "lumi-acn002",
        _svc(
            2,
            "curtain",
            [
                _prop(
                    2,
                    "motor-control",
                    "uint8",
                    ("write",),
                    vlist=[(3, "CloseJog"), (4, "OpenJog"), (0, "Pause"), (1, "Close"), (2, "Open")],
                ),
                _prop(4, "target-position", "uint8", ("read", "write", "notify"), rng=(0, 100, 1)),
                _prop(5, "current-position", "uint8", ("read", "notify"), rng=(0, 100, 1)),
                _prop(
                    6,
                    "status",
                    "uint8",
                    ("read", "notify"),
                    vlist=[(0, "Declining"), (1, "Rising"), (2, "Pause"), (3, "Blocked")],
                ),
            ],
        ),
    )
    spec, ents, objs, rt = _ha_from_spec(doc, "lumi.curtain.acn002", {Platform.COVER: UniHomeCover})
    cov_desc = next(e for e in ents if e.platform is Platform.COVER)
    assert cov_desc.options["motor_values"] == {"stop": 0, "close": 1, "open": 2}

    cov = objs["cover_2"]
    rt.values[(2, 6)] = 0  # Declining
    assert cov.is_closing is True and cov.is_opening is False
    rt.values[(2, 6)] = 1  # Rising
    assert cov.is_opening is True and cov.is_closing is False

    # Stringified and float current-position reports
    rt.values[(2, 5)] = "42.6"
    assert cov.current_cover_position == 43
    rt.values[(2, 5)] = 25.0
    assert cov.current_cover_position == 25

    # Display reverse & dead_zone
    rt.view = {"reverse": True, "dead_zone": 5}
    rt.values[(2, 5)] = "97.0"  # reversed -> 3 -> within dead_zone 5 -> 0
    assert cov.current_cover_position == 0 and cov.is_closed is True
    rt.values[(2, 6)] = 0  # Declining reversed -> opening
    assert cov.is_opening is True and cov.is_closing is False

    # Unexpected/corrupt values do not raise
    for bad in ("bad", "", float("nan"), [], {}):
        rt.values[(2, 5)] = bad
        assert cov.current_cover_position is None


def test_cover_drop_readonly_position_range_and_fan_motor_controller():
    # Airer with Drop/Rise and read-only current-position 0..255 (no target-position)
    airer_doc = _dev(
        "airer",
        "test-airer",
        _svc(
            2,
            "airer",
            [
                _prop(1, "motor-control", "uint8", ("write",), vlist=[(0, "Pause"), (1, "Rise"), (2, "Drop")]),
                _prop(2, "current-position", "uint8", ("read", "notify"), rng=(0, 255, 1)),
                _prop(3, "status", "uint8", ("read", "notify"), vlist=[(0, "Idle"), (1, "Rising"), (2, "Dropping")]),
            ],
        ),
    )
    spec, ents, objs, rt = _ha_from_spec(airer_doc, "test.airer.x1", {Platform.COVER: UniHomeCover})
    cov_desc = next(e for e in ents if e.platform is Platform.COVER)
    assert cov_desc.options["motor_values"] == {"stop": 0, "open": 1, "close": 2}
    assert cov_desc.options["position_range"] == (0.0, 255.0)
    cov = objs["cover_2"]
    assert not (cov.supported_features & CoverEntityFeature.SET_POSITION)
    rt.values[(2, 2)] = "127.5"
    # Airers default to position_reverse=True: raw 50% -> HA 50%, Dropping -> opening
    assert cov.current_cover_position == 50
    rt.values[(2, 3)] = 2  # Dropping
    assert cov.is_opening is True

    # Non-reversed shade/curtain: Dropping -> is_closing
    rt.view = {"reverse": True, "dead_zone": 0}  # cancels airer's position_reverse
    assert cov.is_closing is True
    rt.view = {"reverse": False, "dead_zone": 0}

    # CoverConverter also handles Drop/Declining and float/stringified numbers safely
    conv = converter_for(cov_desc, spec)
    assert isinstance(conv, CoverConverter)
    assert conv.close() == [Write(2, 1, 2)]
    assert conv.open() == [Write(2, 1, 1)]
    assert conv.decode({(2, 2): "42.6", (2, 3): 2})["is_opening"] is True
    assert conv.decode({(2, 2): "bad"})["position"] is None

    # Fan head motor-controller (dmaker.fan.02 shape: NONE/LEFT/RIGHT) must not create broken cover
    fan_doc = _dev(
        "fan",
        "dmaker-02",
        _svc(2, "fan", [_prop(1, "on", "bool")]),
        _svc(6, "motor-controller", [_prop(1, "motor-control", "uint8", ("write",), vlist=[(0, "NONE"), (1, "LEFT"), (2, "RIGHT")])]),
    )
    fan_ents = build_entities(parse_spec(fan_doc), "dmaker.fan.02")
    assert not any(e.platform is Platform.COVER for e in fan_ents)
    assert any(e.platform is Platform.SELECT and e.key == "select_6_1" for e in fan_ents)


# ---------------------------------------------------------------------------
# 2. Climate / Bath Heater / Fan / Humidifier / Water Heater
# ---------------------------------------------------------------------------


def test_bath_heater_off_synthesis_and_int_str_mode_lookup():
    # Matches yeelink.bhf_light.v5 & aupu.bhf_light.360t3s (ptc-bath-heater without `on` prop)
    doc = _dev(
        "bath-heater",
        "bhf-test",
        _svc(2, "light", [_prop(1, "on", "bool")]),
        _svc(
            3,
            "ptc-bath-heater",
            [
                _prop(
                    1,
                    "mode",
                    "uint8",
                    ("read", "write", "notify"),
                    vlist=[(1, "Dry"), (2, "Defog"), (4, "Quick Heat"), (5, "Idle"), (6, "None")],
                ),
                _prop(5, "target-temperature", "uint8", ("read", "write", "notify"), unit="celsius", rng=(25, 45, 1)),
                _prop(6, "temperature", "uint8", ("read", "notify"), unit="celsius", rng=(0, 50, 1)),
            ],
        ),
        _svc(5, "fan-control", [_prop(2, "fan-level", "uint8", ("read", "write", "notify"), rng=(1, 5, 1))]),
    )
    spec, ents, objs, rt = _ha_from_spec(
        doc, "test.bhf.v1", {Platform.CLIMATE: UniHomeClimate, Platform.NUMBER: UniHomeNumber}
    )
    # Numeric fan-level (no value-list) was released to number_5_2 instead of hidden
    assert "number_5_2" in objs
    clim = objs["climate_3"]
    assert HVACMode.OFF in clim.hvac_modes
    assert clim.supported_features & (ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF)

    # Mode 5 (Idle) or stringified "5" resolves to HVACMode.OFF
    rt.values[(3, 1)] = 5
    assert clim.hvac_mode == HVACMode.OFF
    rt.values[(3, 1)] = "4"  # int/str mismatch in mode lookup
    assert clim.hvac_mode == HVACMode.HEAT

    # Turning off sets mode to Idle (5) when `on` prop does not exist
    assert hvac_for("Idle") == HVACMode.OFF
    assert hvac_for("Sleep") is None

    # ClimateConverter also handles Idle/str mode and unhashable [] without crashing
    c_desc = next(e for e in ents if e.platform is Platform.CLIMATE)
    conv = converter_for(c_desc, spec)
    assert isinstance(conv, ClimateConverter)
    assert conv.decode({(3, 1): "5"})["hvac_mode"] == "off"
    assert conv.decode({(3, 1): []})["hvac_mode"] is None


async def test_climate_off_synthesis_on_zero_and_bath_heater_write():
    doc = _dev(
        "bath-heater",
        "bhf-write",
        _svc(
            3,
            "ptc-bath-heater",
            [
                _prop(1, "mode", "uint8", ("read", "write"), vlist=[(0, "Idle"), (1, "Heat"), (2, "Fan")]),
                _prop(2, "target-temperature", "uint8", ("read", "write"), unit="celsius", rng=(25, 45, 1)),
            ],
        ),
    )
    _, _, objs, rt = _ha_from_spec(doc, "test.bhf.v2", {Platform.CLIMATE: UniHomeClimate})
    clim = objs["climate_3"]
    await clim.async_set_hvac_mode(HVACMode.OFF)
    assert rt.last == {(3, 1): 0}
    await clim.async_turn_on()
    assert rt.last == {(3, 1): 1}

    # Separate `on` prop with int 0 or "false"/"0" must report HVACMode.OFF
    ac, rt2 = make(UniHomeClimate, {"on": (2, 1), "mode": (2, 2)}, platform=Platform.CLIMATE)
    rt2.lists[(2, 2)] = [(0, "Cool"), (1, "Heat")]
    for off_val in (False, 0, "0", "false"):
        rt2.values[(2, 1)] = off_val
        rt2.values[(2, 2)] = 1
        assert ac.hvac_mode == HVACMode.OFF


async def test_fan_step_zero_inverted_range_and_stepless_fan_level():
    # Step=0, inverted range, float/stringified speeds do not crash
    assert pct_from_speed("42.5", 1, 100, 0) == 42
    assert pct_from_speed("bad", 1, 100, 1) is None
    assert pct_from_speed(5, 10, 5, 1) is None
    assert speed_from_pct(50, 10, 5, 0) == 10

    # Fan with numeric fan-level (1..100, no value-list) promotes to speed
    doc = _dev(
        "fan",
        "stepless",
        _svc(2, "fan", [_prop(1, "on", "bool"), _prop(2, "fan-level", "uint8", ("read", "write"), rng=(1, 100, 1))]),
    )
    spec, ents, objs, rt = _ha_from_spec(doc, "test.fan.stepless", {Platform.FAN: UniHomeFan})
    fan = objs["fan_2"]
    assert fan.supported_features & FanEntityFeature.SET_SPEED
    rt.values.update({(2, 1): 0, (2, 2): "50"})
    assert fan.is_on is False
    assert fan.percentage == 0
    rt.values[(2, 1)] = "1"
    assert fan.is_on is True
    assert fan.percentage == 50

    conv = converter_for(next(e for e in ents if e.platform is Platform.FAN), spec)
    assert isinstance(conv, FanConverter)
    assert conv.decode({(2, 1): "0", (2, 2): "bad"})["is_on"] is False


async def test_humidifier_ratio_and_water_heater_off_synthesis():
    # Humidifier with target_humidity_ratio (e.g. 2.0 or 9.0909)
    hum, rt_h = make(
        UniHomeHumidifier,
        {"on": (2, 1), "target_humidity": (2, 2), "current_humidity": (2, 3), "mode": (2, 4)},
        humidity_range=(3, 8),
        target_humidity_ratio=10,
    )
    assert (hum.min_humidity, hum.max_humidity) == (30.0, 80.0)
    rt_h.values.update({(2, 1): "0", (2, 2): "5", (2, 3): "45.5"})
    assert hum.is_on is False
    assert hum.target_humidity == 50.0
    assert hum.current_humidity == 45.5
    await hum.async_set_humidity(60.0)
    assert rt_h.last == {(2, 2): 6}

    # Water heater with on=0/"false" and mode-only Off
    wh, rt_w = make(UniHomeWaterHeater, {"on": (2, 1), "target_temperature": (2, 2)})
    rt_w.values[(2, 1)] = 0
    assert wh.current_operation == STATE_OFF
    rt_w.values[(2, 1)] = "false"
    assert wh.current_operation == STATE_OFF

    wh_no_on, rt_wn = make(UniHomeWaterHeater, {"mode": (2, 4), "target_temperature": (2, 2)})
    rt_wn.lists[(2, 4)] = [(0, "Off"), (1, "Eco")]
    await wh_no_on.async_set_operation_mode(STATE_OFF)
    assert rt_wn.last == {(2, 4): 0}


# ---------------------------------------------------------------------------
# 3. Vacuum, Light, Lock, Media Player, Camera, Number, Values
# ---------------------------------------------------------------------------


async def test_vacuum_real_specs_and_writable_status():
    # Status word refinements (Roborock "Back Sweeping", Zhimi "Clean Complete Gocharging", "Exit Charging", "Off")
    assert activity_word("Back Sweeping") == "cleaning"
    assert activity_word("Clean Complete Gocharging") == "returning"
    assert activity_word("Exit Charging") == "idle"
    assert activity_word("CLean Completed") == "idle"
    assert activity_word("Off") == "idle"
    assert activity_word("Dormant") == "idle"

    # Roborock-style vacuum: suction speeds in `mode`, no pause action
    robo_doc = _dev(
        "vacuum",
        "roborock-a08",
        _svc(
            2,
            "vacuum",
            [
                _prop(1, "status", "uint8", ("read", "notify"), vlist=[(2, "Off"), (15, "Back Sweeping")]),
                _prop(2, "mode", "uint8", ("read", "write"), vlist=[(101, "Silent"), (102, "Basic"), (103, "Strong")]),
            ],
            actions=[_act(1, "start-sweep"), _act(2, "stop-sweeping")],
        ),
        _svc(3, "battery", [_prop(1, "battery-level", "uint8", ("read", "notify"))], actions=[_act(1, "start-charge")]),
    )
    spec_r, ents_r, objs_r, rt_r = _ha_from_spec(robo_doc, "roborock.vacuum.a08", {Platform.VACUUM: UniHomeVacuum})
    vac_r = objs_r["vacuum_2"]
    assert vac_r.supported_features & VacuumEntityFeature.FAN_SPEED
    assert vac_r.fan_speed_list == ["Silent", "Basic", "Strong"]
    rt_r.values[(2, 1)] = 15
    assert vac_r.activity == VacuumActivity.CLEANING
    await vac_r.async_pause()  # falls back to stop action when pause action missing
    assert rt_r.actions[-1] == (2, 2, ())

    # VacuumConverter matches same status words
    conv = converter_for(next(e for e in ents_r if e.platform is Platform.VACUUM), spec_r)
    assert isinstance(conv, VacuumConverter)
    assert conv.decode({(2, 1): 15})["state"] == "cleaning"

    # Writable status vacuum with no start/stop/pause/dock actions
    w_doc = _dev(
        "vacuum",
        "writable-vac",
        _svc(
            2,
            "vacuum",
            [
                _prop(
                    1,
                    "status",
                    "uint8",
                    ("read", "write", "notify"),
                    vlist=[(0, "Idle"), (1, "Sweeping"), (2, "Paused"), (3, "Go Charging")],
                )
            ],
        ),
    )
    _, _, objs_w, rt_w = _ha_from_spec(w_doc, "test.vacuum.writable", {Platform.VACUUM: UniHomeVacuum})
    vac_w = objs_w["vacuum_2"]
    assert vac_w.supported_features & (
        VacuumEntityFeature.START | VacuumEntityFeature.STOP | VacuumEntityFeature.PAUSE | VacuumEntityFeature.RETURN_HOME
    )
    await vac_w.async_start()
    await vac_w.async_pause()
    await vac_w.async_return_to_base()
    await vac_w.async_stop()
    assert rt_w.writes == [{(2, 1): 1}, {(2, 1): 2}, {(2, 1): 3}, {(2, 1): 0}]


async def test_light_kelvin_mired_percent_rgb_and_numeric_mode():
    # 1) Percentage color temperature (0..100%) must NOT produce 1,000,000 K
    pct_doc = _dev(
        "light",
        "pct-ct",
        _svc(
            2,
            "light",
            [
                _prop(1, "on", "bool"),
                _prop(2, "brightness", "uint8", rng=(1, 100, 1)),
                _prop(3, "color-temperature", "uint8", unit="percentage", rng=(0, 100, 1)),
                _prop(4, "mode", "uint8", rng=(0, 4, 1)),  # numeric mode without value-list -> number
            ],
        ),
    )
    _, ents_p, objs_p, rt_p = _ha_from_spec(
        pct_doc, "test.light.pct", {Platform.LIGHT: UniHomeLight, Platform.NUMBER: UniHomeNumber}
    )
    assert "number_2_4" in objs_p  # philips.light.bceil-style numeric mode not swallowed
    li_p = objs_p["light_2"]
    assert (li_p.min_color_temp_kelvin, li_p.max_color_temp_kelvin) == (2700, 6500)
    rt_p.values[(2, 3)] = 50
    assert li_p.color_temp_kelvin == 4600
    await li_p.async_turn_on(color_temp_kelvin=4600)
    assert rt_p.last[(2, 3)] == 50

    # 2) Wide Kelvin range (1000..10000 K) + RGB unpacking/packing
    wide_doc = _dev(
        "light",
        "wide-k",
        _svc(
            2,
            "light",
            [
                _prop(1, "on", "bool"),
                _prop(2, "color-temperature", "uint32", unit="kelvin", rng=(1000, 10000, 1)),
                _prop(3, "color", "uint32", unit="rgb", rng=(0, 16777215, 1)),
            ],
        ),
    )
    _, _, objs_w, rt_w = _ha_from_spec(wide_doc, "actek.light.400", {Platform.LIGHT: UniHomeLight})
    li_w = objs_w["light_2"]
    assert (li_w.min_color_temp_kelvin, li_w.max_color_temp_kelvin) == (1000, 10000)
    assert li_w.supported_color_modes == {ColorMode.COLOR_TEMP, ColorMode.RGB}
    rt_w.values[(2, 2)] = "9500.4"
    assert li_w.color_temp_kelvin == 9500
    assert int_to_rgb("#FF8000") == (255, 128, 0)
    assert int_to_rgb(-1) is None
    assert int_to_rgb(True) is None
    assert rgb_to_int((255, 128, 0)) == 0xFF8000


def test_unexpected_pv_values_never_crash_any_platform():
    weird_vals: list[Any] = [None, "bad", "", "-5", "42", "42.5", -1, 0, 1, 999999, float("nan"), float("inf"), False, True, [], {}]

    clim, rt_c = make(UniHomeClimate, {"on": (2, 1), "mode": (2, 2), "target_temperature": (2, 3), "current_temperature": (2, 4), "current_humidity": (2, 5), "fan_level": (2, 6), "swing": (2, 7)}, platform=Platform.CLIMATE)
    rt_c.lists[(2, 2)] = [(0, "Auto"), (1, "Cool")]
    rt_c.lists[(2, 6)] = [(1, "Low"), (2, "High")]

    cov, rt_cov = make(UniHomeCover, {"motor": (2, 1), "position": (2, 2), "target_position": (2, 3), "status": (2, 4)}, platform=Platform.COVER, motor_values={"open": 1, "close": 2, "stop": 0}, cover_position_mapping={0: 0, 1: 100})
    fan, rt_fan = make(UniHomeFan, {"on": (2, 1), "speed": (2, 2), "fan_level": (2, 3), "swing": (2, 4)}, platform=Platform.FAN, speed_range=(1, 100))
    hum, rt_hum = make(UniHomeHumidifier, {"on": (2, 1), "target_humidity": (2, 2), "current_humidity": (2, 3), "mode": (2, 4)}, platform=Platform.HUMIDIFIER, humidity_range=(30, 80))
    wh, rt_wh = make(UniHomeWaterHeater, {"on": (2, 1), "target_temperature": (2, 2), "current_temperature": (2, 3), "mode": (2, 4)}, platform=Platform.WATER_HEATER)
    li, rt_li = make(UniHomeLight, {"on": (2, 1), "brightness": (2, 2), "color_temp": (2, 3), "color": (2, 4), "mode": (2, 5)}, platform=Platform.LIGHT)
    mp, rt_mp = make(UniHomeMediaPlayer, {"volume": (2, 1), "mute": (2, 2), "playing_state": (2, 3)}, platform=Platform.MEDIA_PLAYER)
    cam, rt_cam = make(UniHomeCamera, {"on": (2, 1), "motion_detection": (2, 2), "recording_mode": (2, 3), "stream_url": (2, 4)}, platform=Platform.CAMERA)
    num, rt_num = make(UniHomeNumber, {"value": (2, 1)}, platform=Platform.NUMBER, min=0, max=100, step=0)
    sel, rt_sel = make(UniHomeSelect, {"value": (2, 1)}, platform=Platform.SELECT, values={0: "A", 1: "B"})
    lck, rt_lck = make(UniHomeLock, {"locked": (2, 1), "state": (2, 2)}, platform=Platform.LOCK)
    sw, rt_sw = make(UniHomeSwitch, {"on": (2, 1)}, platform=Platform.SWITCH)
    sen, rt_sen = make(UniHomeSensor, {"value": (2, 1)}, platform=Platform.SENSOR, state_class="measurement")
    btxt, rt_bt = make(UniHomeBinaryText, {"value": (2, 1)}, platform=Platform.SENSOR)
    acp, rt_acp = make(UniHomeAlarm, {"mode": (2, 1), "trigger": (2, 2)}, platform=Platform.ALARM_CONTROL_PANEL, arm_states={0: "disarmed", 1: "armed_away"})
    vac, rt_vac = make(UniHomeVacuum, {"status": (2, 1), "fan_level": (2, 2), "battery": (3, 1)}, platform=Platform.VACUUM, actions={"start": (2, 1)})

    entities = [
        (clim, rt_c, ("hvac_mode", "native_target_temperature", "native_current_temperature", "current_humidity", "fan_mode", "swing_mode")),
        (cov, rt_cov, ("current_cover_position", "is_closed", "is_opening", "is_closing")),
        (fan, rt_fan, ("is_on", "percentage", "preset_mode", "oscillating")),
        (hum, rt_hum, ("is_on", "target_humidity", "current_humidity", "mode")),
        (wh, rt_wh, ("current_operation", "native_target_temperature", "native_current_temperature")),
        (li, rt_li, ("is_on", "brightness", "color_temp_kelvin", "rgb_color", "effect")),
        (mp, rt_mp, ("state", "volume_level", "is_volume_muted")),
        (cam, rt_cam, ("is_on", "motion_detection_enabled", "is_recording", "is_streaming", "extra_state_attributes")),
        (num, rt_num, ("native_value",)),
        (sel, rt_sel, ("current_option",)),
        (lck, rt_lck, ("is_locked",)),
        (sw, rt_sw, ("is_on",)),
        (sen, rt_sen, ("native_value",)),
        (btxt, rt_bt, ("native_value",)),
        (acp, rt_acp, ("alarm_state",)),
        (vac, rt_vac, ("activity", "fan_speed", "extra_state_attributes")),
    ]

    for wv in weird_vals:
        for ent, rt, attrs in entities:
            for r in ent.desc.props.values():
                rt.values[(r.siid, r.piid)] = wv
            for attr in attrs:
                val = getattr(ent, attr)
                if isinstance(val, float):
                    assert math.isfinite(val)

    # Core values.py decode_value never raises even on huge ints / NaN
    spec = parse_spec(_dev("light", "overflow", _svc(2, "light", [_prop(1, "on", "bool"), _prop(2, "brightness", "uint64", rng=(0, 100, 1))])))
    assert decode_value(spec.prop(2, 2), 10**400) == 10**400
    with pytest.raises(SpecValueError):
        coerce_value(spec.prop(2, 2), float("nan"))
    assert scale_to_ha(float("nan"), 0, 100) is None

    # HumidifierConverter and MediaPlayerConverter tolerate NaN / bad strings safely
    hum_spec = parse_spec(_dev("humidifier", "hum", _svc(2, "humidifier", [_prop(1, "on", "bool"), _prop(2, "target-humidity", "uint8", rng=(30, 80, 1))])))
    h_conv = converter_for(next(e for e in build_entities(hum_spec, "x.hum.1") if e.platform is Platform.HUMIDIFIER), hum_spec)
    assert isinstance(h_conv, HumidifierConverter)
    assert h_conv.decode({(2, 1): "0", (2, 2): float("nan")}) == {
        "is_on": False,
        "target_humidity": None,
        "current_humidity": None,
        "mode": None,
    }
    mp_spec = parse_spec(_dev("speaker", "spk", _svc(2, "speaker", [_prop(1, "volume", "uint8", rng=(0, 100, 1)), _prop(2, "mute", "bool")])))
    m_conv = converter_for(next(e for e in build_entities(mp_spec, "x.spk.1") if e.platform is Platform.MEDIA_PLAYER), mp_spec)
    assert isinstance(m_conv, MediaPlayerConverter)
    assert m_conv.decode({(2, 1): float("nan"), (2, 2): "false"}) == {
        "state": None,
        "volume_level": None,
        "is_muted": False,
    }
