"""Parity tests for core entity rules, customizes R1/R2, HA platforms, and cloud power stats."""
from __future__ import annotations



import enum
from types import SimpleNamespace

import pytest
from homeassistant.components import climate as ha_climate
from homeassistant.components import cover as ha_cover
from homeassistant.components import humidifier as ha_humidifier
from homeassistant.components import light as ha_light
from homeassistant.components import lock as ha_lock
from homeassistant.components import switch as ha_switch
from homeassistant.components import vacuum as ha_vacuum
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.components.climate import HVACMode
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.light import ColorMode, LightEntityFeature
from homeassistant.components.vacuum import VacuumActivity
from homeassistant.exceptions import HomeAssistantError

from custom_components.unihome.camera import UniHomeCamera
from custom_components.unihome.climate import UniHomeClimate
from custom_components.unihome.cover import UniHomeCover
from custom_components.unihome.entity import EntityManager
from custom_components.unihome.fan import UniHomeFan
from custom_components.unihome.humidifier import UniHomeHumidifier
from custom_components.unihome.light import UniHomeLight
from custom_components.unihome.lock import UniHomeLock
from custom_components.unihome.switch import UniHomeSwitch
from custom_components.unihome.vacuum import UniHomeVacuum
from tests.tha2.conftest import FakeRt, make
from unihome.core import bus as topics
from unihome.core.customizes import Report, build_entities_for_model, load_customizes
from unihome.core.customizes.apply import PROP_LIST_PLATFORM, UNSUPPORTED_PROP_LISTS
from unihome.core.customizes.names import clean_spec_label, match_props
from unihome.core.entities import EntityDesc, Platform, PropRef, build_entities
from unihome.core.hub import Hub
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, TransportKind
from unihome.router import TransportRouter
NS = "miot-spec-v2"
def _p(
    iid: int,
    name: str,
    fmt: str = "uint8",
    access: tuple[str, ...] = ("read", "write", "notify"),
    *,
    ns: str = NS,
    unit: str | None = None,
    rng: list[float] | None = None,
    vlist: list[tuple[int | str, str]] | None = None,
    desc: str | None = None,
) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:property:{name}:0000{iid:04X}:fake:1",
        "format": fmt,
        "access": list(access),
    }
    if desc is not None:
        d["description"] = desc
    else:
        d["description"] = name.replace("-", " ").title()
    if unit is not None:
        d["unit"] = unit
    if rng is not None:
        d["value-range"] = rng
    if vlist is not None:
        d["value-list"] = [{"value": v, "description": t} for v, t in vlist]
    return d
def _a(iid: int, name: str, *, ns: str = NS, ins: tuple[int, ...] = ()) -> dict:
    return {
        "iid": iid,
        "type": f"urn:{ns}:action:{name}:0000{iid:04X}:fake:1",
        "description": name.replace("-", " ").title(),
        "in": list(ins),
        "out": [],
    }
def _e(iid: int, name: str, *, ns: str = NS, args: tuple[int, ...] = (), desc: str | None = None) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:event:{name}:0000{iid:04X}:fake:1",
        "arguments": list(args),
    }
    if desc is not None:
        d["description"] = desc
    return d
def _s(
    iid: int,
    name: str,
    props: list[dict] = (),
    actions: list[dict] = (),
    events: list[dict] = (),
    *,
    ns: str = NS,
    desc: str | None = None,
) -> dict:
    d: dict = {
        "iid": iid,
        "type": f"urn:{ns}:service:{name}:0000{iid:04X}:fake:1",
        "properties": list(props),
        "actions": list(actions),
        "events": list(events),
    }
    if desc is not None:
        d["description"] = desc
    else:
        d["description"] = name.replace("-", " ").title()
    return d
def _by_key(ents: list[EntityDesc]) -> dict[str, EntityDesc]:
    return {e.key: e for e in ents}
# ------------------------------------------------------------------ R1 & R2


def test_r1_curated_vendor_props_enabled_and_prop_lists_supported() -> None:
    for key in ("text_properties", "time_properties", "button_properties"):
        assert key in PROP_LIST_PLATFORM
        assert key not in UNSUPPORTED_PROP_LISTS

    spec = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:vendor-test:1",
        "services": [
            _s(
                2,
                "switch",
                [
                    _p(1, "on", "bool"),
                    _p(2, "vendor-label", "string", ns="xiaomi-spec"),
                    _p(3, "wake-time", "string", ns="xiaomi-spec"),
                    _p(4, "hidden-knob", "uint8", rng=[0, 10, 1], ns="xiaomi-spec"),
                    _p(5, "diag-counter", "uint32", ("read",), rng=[0, 1000, 1], ns="xiaomi-spec"),
                    _p(6, "opt-val", "uint16", ("read",), rng=[0, 500, 1], ns="xiaomi-spec"),
                ],
            ),
            _s(
                3,
                "battery",
                [_p(1, "battery-level", "uint8", ("read", "notify"), unit="percentage", rng=[0, 100, 1], ns="vendor-spec")],
                ns="vendor-spec",
            ),
        ],
    })
    rep = Report(model="")
    ents = _by_key(
        build_entities_for_model(
            spec,
            "vendor.switch.v1",
            user={
                "vendor.switch.v1": {
                    "text_properties": "vendor-label",
                    "time_properties": "wake-time",
                    "diagnostic_entities": "diag-counter",
                },
                "vendor.switch.v1:opt-val": {"unit_of_measurement": "mV"},
            },
            report=rep,
        )
    )
    assert rep.unsupported == {}
    assert ents["text_2_2"].platform is Platform.TEXT and ents["text_2_2"].disabled is False
    assert ents["time_2_3"].platform is Platform.TIME and ents["time_2_3"].disabled is False
    assert ents["number_2_4"].disabled is True
    assert ents["sensor_2_5"].disabled is False
    assert ents["sensor_2_5"].options["entity_category"] == "diagnostic"
    assert ents["sensor_2_6"].disabled is False
    assert ents["sensor_3_1"].disabled is False

    # Explicit ov.disabled still disables even curated entities
    plain = _by_key(build_entities(spec, "vendor.switch.v1", overrides={"vendor.switch.v1": {"disabled": ["switch_2"]}}))
    assert plain["switch_2"].disabled is True
def test_r2_child_lock_outlet_categories_and_standard_urn_in_vendor_svc() -> None:
    plug_spec = parse_spec({
        "type": f"urn:{NS}:device:outlet:0000A002:fake:1",
        "services": [
            _s(2, "outlet", [_p(1, "on", "bool")]),
            _s(3, "physical-controls-locked", [_p(1, "physical-controls-locked", "bool")]),
            _s(
                4,
                "light-extension",
                [
                    _p(1, "default-power-on-state", "uint8", vlist=[(0, "Off"), (1, "On")]),
                    _p(2, "flex-switch", "bool"),
                    _p(3, "hand-pull-control", "bool"),
                    _p(4, "fault", "uint8", ("read",)),
                    _p(5, "filter-life-level", "uint8", ("read",), unit="percentage"),
                    _p(6, "wifi-ssid", "string", ("read",)),
                ],
            ),
            _s(
                7,
                "custom-vendor",
                [_p(1, "secret", "uint8", ("read",))],
                actions=[_a(1, "toggle"), _a(2, "vendor-act", ns="xiaomi-spec")],
                events=[_e(1, "click", args=(1, 1)), _e(2, "vendor-evt", ns="xiaomi-spec")],
                ns="xiaomi-spec",
            ),
        ],
    })
    ents = _by_key(build_entities(plug_spec, "fake.outlet.v1"))
    outlet = ents["switch_2"]
    assert outlet.device_class == "outlet"
    assert outlet.options["device_class"] == "outlet"

    lock_sw = ents["switch_3"]
    assert lock_sw.options["entity_category"] == "config"

    assert ents["select_4_1"].options["entity_category"] == "config"
    assert ents["switch_4_2"].options["entity_category"] == "config"
    assert ents["switch_4_3"].options["entity_category"] == "config"
    assert ents["sensor_4_4"].options["entity_category"] == "diagnostic"
    assert ents["sensor_4_5"].options["entity_category"] == "diagnostic"
    assert ents["sensor_4_6"].options["entity_category"] == "diagnostic"

    # Standard-URN actions/events in vendor service are enabled; vendor-URN ones stay disabled
    assert ents["button_7_1"].disabled is False
    assert ents["button_7_2"].disabled is True
    assert ents["event_7_1"].disabled is False
    assert ents["event_7_1"].options["arguments"] == [1, 1]
    assert ents["event_7_2"].disabled is True
def test_spec_na_fallback_and_co2_step_precision() -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:air-monitor:0000A008:miaomiaoce-co2:1",
        "description": "NA",
        "services": [
            _s(
                2,
                "environment",
                [
                    _p(1, "co2-density", "float", ("read", "notify"), unit="ppm", rng=[0, 5000, 1], desc="NA"),
                    _p(2, "co2", "uint16", ("read", "notify"), unit="ppm", rng=[400, 5000, 100], desc="N/A"),
                ],
                events=[_e(1, "alert", args=(1, 1), desc="NA")],
                desc="N/A",
            )
        ],
    })
    assert spec.description == "air-monitor"
    assert spec.service(2).description == "environment"
    assert spec.prop(2, 1).description == "co2-density"
    assert spec.event(2, 1).description == "alert"
    assert spec.event(2, 1).arguments == (1, 1)

    ents = _by_key(build_entities(spec, "miaomiaoce.airm.co2"))
    assert "precision" not in ents["sensor_2_1"].options
    assert "precision" not in ents["sensor_2_2"].options
# ------------------------------------------------------------------ Platforms


async def test_fan_discrete_levels_mode_presets_and_unknown_values() -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:fan:0000A005:test:1",
        "services": [
            _s(
                2,
                "fan",
                [
                    _p(1, "on", "bool"),
                    _p(2, "fan-level", "uint8", vlist=[(0, "Auto"), (1, "Low"), (2, "Medium"), (3, "High")]),
                    _p(3, "mode", "uint8", vlist=[(0, "Normal"), (1, "Nature")]),
                ],
            )
        ],
    })
    ents = _by_key(build_entities(spec))
    desc = ents["fan_2"]
    assert desc.options["modes"] == ["Normal", "Nature"]
    assert desc.options["preset_modes"] == ["Normal", "Nature"]

    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 2)] = [(0, "Auto"), (1, "Low"), (2, "Medium"), (3, "High")]
    rt.lists[(2, 3)] = [(0, "Normal"), (1, "Nature")]
    fan = UniHomeFan(rt, SimpleNamespace(did="d1", model="test.fan.v1", name="Fan"), desc)

    assert fan.supported_features & FanEntityFeature.SET_SPEED
    assert fan.supported_features & FanEntityFeature.PRESET_MODE
    assert fan.speed_count == 3
    assert fan.preset_modes == ["Normal", "Nature"]

    rt.values.update({(2, 1): True, (2, 2): 2, (2, 3): 1})
    assert fan.percentage == 67
    assert fan.preset_mode == "Nature"

    await fan.async_set_percentage(100)
    assert rt.last == {(2, 1): True, (2, 2): 3}
    await fan.async_set_preset_mode("Normal")
    assert rt.last == {(2, 1): True, (2, 3): 0}

    # Unknown fan_level (#1880) does not raise
    rt.values[(2, 2)] = 999
    assert fan.percentage is None
    rt.values[(2, 2)] = "unexpected"
    assert fan.percentage is None
async def test_vacuum_locate_and_battery_peek_alongside_sensor(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeVacFeat(enum.IntFlag):
        PAUSE = 4
        STOP = 8
        RETURN_HOME = 16
        FAN_SPEED = 32
        LOCATE = 512
        STATE = 4096
        START = 8192

    monkeypatch.setattr(ha_vacuum, "VacuumEntityFeature", _FakeVacFeat)
    import custom_components.unihome.vacuum as vac_mod

    monkeypatch.setattr(vac_mod, "VacuumEntityFeature", _FakeVacFeat)

    spec = parse_spec({
        "type": f"urn:{NS}:device:vacuum:0000A006:test:1",
        "services": [
            _s(
                2,
                "vacuum",
                [
                    _p(1, "status", "uint8", ("read", "notify"), vlist=[(1, "MultiTaskStationWorking"), (2, "WashBreak")]),
                    _p(2, "mode", "uint8", vlist=[(0, "Sweep"), (1, "Mop")]),
                    _p(3, "fan-level", "uint8", vlist=[(0, "Quiet"), (1, "Turbo")]),
                ],
                actions=[_a(1, "start-sweep"), _a(2, "locate")],
            ),
            _s(3, "battery", [_p(1, "battery-level", "uint8", ("read", "notify"), unit="percentage")]),
        ],
    })
    ents = _by_key(build_entities(spec))
    assert "select_2_2" in ents
    assert "sensor_3_1" in ents
    vac_desc = ents["vacuum_2"]
    assert "mode" not in vac_desc.props
    assert vac_desc.props["battery"] == PropRef(3, 1)

    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 1)] = [(1, "MultiTaskStationWorking"), (2, "WashBreak")]
    rt.lists[(2, 3)] = [(0, "Quiet"), (1, "Turbo")]
    vac = UniHomeVacuum(rt, SimpleNamespace(did="v1", model="test.vac.v1", name="Vac"), vac_desc)
    assert vac.supported_features & _FakeVacFeat.LOCATE
    await vac.async_locate()
    assert rt.actions[-1] == (2, 2, ())

    rt.values[(2, 1)] = 1
    assert vac.activity == VacuumActivity.CLEANING
    rt.values[(2, 1)] = 2
    assert vac.activity == VacuumActivity.CLEANING
    rt.values[(3, 1)] = 88
    assert vac.extra_state_attributes == {"battery_level": 88}
async def test_climate_parity_features_and_turn_on_hvac(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeClimFeat(enum.IntFlag):
        TARGET_TEMPERATURE = 1
        TARGET_TEMPERATURE_RANGE = 2
        TARGET_HUMIDITY = 4
        FAN_MODE = 8
        PRESET_MODE = 16
        SWING_MODE = 32
        TURN_OFF = 128
        TURN_ON = 256
        SWING_HORIZONTAL_MODE = 512

    class _FakeHVACAction(enum.StrEnum):
        COOLING = "cooling"
        HEATING = "heating"
        IDLE = "idle"
        OFF = "off"
        DRYING = "drying"
        FAN = "fan"

    import custom_components.unihome.climate as clim_mod

    monkeypatch.setattr(ha_climate, "HVACAction", _FakeHVACAction, raising=False)
    monkeypatch.setattr(clim_mod, "ClimateEntityFeature", _FakeClimFeat)

    spec = parse_spec({
        "type": f"urn:{NS}:device:air-conditioner:0000A004:test:1",
        "services": [
            _s(
                2,
                "air-conditioner",
                [
                    _p(1, "on", "bool"),
                    _p(2, "mode", "uint8", vlist=[(0, "Cool"), (1, "Heat")]),
                    _p(3, "target-temperature", "float", unit="celsius", rng=[16, 30, 0.5]),
                    _p(4, "temperature", "float", ("read", "notify"), unit="celsius"),
                    _p(5, "target-humidity", "uint8", unit="percentage", rng=[30, 80, 1]),
                    _p(6, "fan-level", "uint8", rng=[1, 5, 1]),
                    _p(7, "vertical-swing", "bool"),
                    _p(8, "horizontal-swing", "bool"),
                    _p(9, "preset", "uint8", vlist=[(0, "Normal"), (1, "Eco")]),
                ],
            )
        ],
    })
    ents = _by_key(
        build_entities_for_model(
            spec,
            "suittc.airrtc.wk168",
            user={"suittc.airrtc.wk168": {"turn_on_hvac": "heat"}},
        )
    )
    desc = ents["climate_2"]
    assert "fan_level" in desc.props
    assert desc.options["fan_range"] == (1.0, 5.0, 1.0)
    assert desc.options["turn_on_hvac"] == "heat"

    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 2)] = [(0, "Cool"), (1, "Heat")]
    rt.lists[(2, 9)] = [(0, "Normal"), (1, "Eco")]
    clim = UniHomeClimate(rt, SimpleNamespace(did="c1", model="suittc.airrtc.wk168", name="AC"), desc)

    assert clim.supported_features & _FakeClimFeat.FAN_MODE
    assert clim.supported_features & _FakeClimFeat.PRESET_MODE
    assert clim.supported_features & _FakeClimFeat.TARGET_HUMIDITY
    assert clim.supported_features & _FakeClimFeat.SWING_HORIZONTAL_MODE

    rt.values.update({(2, 1): True, (2, 2): 1, (2, 3): 25.0, (2, 4): 20.0, (2, 5): 50, (2, 8): True, (2, 9): 1})
    assert clim.hvac_action == _FakeHVACAction.HEATING
    assert clim.target_humidity == 50.0
    assert clim.preset_mode == "Eco"
    assert clim.swing_horizontal_mode == "on"

    await clim.async_set_swing_horizontal_mode("off")
    assert rt.last == {(2, 8): False}
    await clim.async_set_humidity(55)
    assert rt.last == {(2, 5): 55}
    await clim.async_set_preset_mode("Normal")
    assert rt.last == {(2, 9): 0}
    await clim.async_turn_on()
    assert rt.last == {(2, 1): True, (2, 2): 1}

    # Changing fan speed preserves OFF power state (#3090)
    rt.values[(2, 1)] = False
    await clim.async_set_fan_mode("3")
    assert rt.last == {(2, 6): 3}
    assert clim.hvac_mode == HVACMode.OFF
async def test_cover_tilt_open_texts_and_dryer_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeCoverFeat(enum.IntFlag):
        OPEN = 1
        CLOSE = 2
        SET_POSITION = 4
        STOP = 8
        SET_TILT_POSITION = 128

    import custom_components.unihome.cover as cov_mod

    monkeypatch.setattr(ha_cover, "ATTR_TILT_POSITION", "tilt_position", raising=False)
    monkeypatch.setattr(cov_mod, "CoverEntityFeature", _FakeCoverFeat)

    spec = parse_spec({
        "type": f"urn:{NS}:device:curtain:0000A00C:test:1",
        "services": [
            _s(
                2,
                "curtain",
                [
                    _p(1, "motor-control", "uint8", ("write",), vlist=[(0, "Pause"), (1, "LEFT"), (2, "RIGHT")]),
                    _p(2, "target-position", "uint8", rng=[0, 100, 1]),
                    _p(3, "current-position", "uint8", ("read", "notify"), rng=[0, 100, 1]),
                    _p(4, "target-tilt-position", "uint8", rng=[0, 180, 1]),
                    _p(5, "current-tilt-position", "uint8", ("read", "notify"), rng=[0, 180, 1]),
                ],
            )
        ],
    })
    ents = _by_key(
        build_entities_for_model(
            spec,
            "dmaker.fan.p33",
            user={"dmaker.fan.p33": {"open_texts": ["LEFT"], "close_texts": ["RIGHT"]}},
        )
    )
    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 1)] = [(0, "Pause"), (1, "LEFT"), (2, "RIGHT")]
    cov = UniHomeCover(rt, SimpleNamespace(did="cov1", model="dmaker.fan.p33", name="Blind"), ents["cover_2"])
    assert cov.supported_features & _FakeCoverFeat.SET_TILT_POSITION
    rt.values[(2, 5)] = 90
    assert cov.current_cover_tilt_position == 50
    await cov.async_open_cover()
    assert rt.last == {(2, 1): 1}
    await cov.async_close_cover()
    assert rt.last == {(2, 1): 2}
    await cov.async_set_cover_tilt_position(tilt_position=50)
    assert rt.last == {(2, 4): 90}

    # Clothes dryer rack with up/down/stop actions
    dryer_spec = parse_spec({
        "type": f"urn:{NS}:device:clothes-dryer:0000A00D:test:1",
        "services": [
            _s(
                2,
                "clothes-dryer",
                [_p(1, "status", "uint8", ("read", "notify"), vlist=[(1, "Ascending"), (2, "Descending")])],
                actions=[_a(1, "up"), _a(2, "down"), _a(3, "stop")],
            )
        ],
    })
    d_ents = _by_key(build_entities(dryer_spec))
    d_rt = FakeRt()
    d_rt.lists[(2, 1)] = [(1, "Ascending"), (2, "Descending")]
    dryer = UniHomeCover(d_rt, SimpleNamespace(did="d1", model="test.dryer.v1", name="Dryer"), d_ents["cover_2"])
    assert dryer.supported_features & (_FakeCoverFeat.OPEN | _FakeCoverFeat.CLOSE | _FakeCoverFeat.STOP)
    await dryer.async_open_cover()
    await dryer.async_close_cover()
    await dryer.async_stop_cover()
    assert d_rt.actions == [(2, 1, ()), (2, 2, ()), (2, 3, ())]
async def test_light_transition_chinese_mode_and_ct_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ha_light, "ATTR_TRANSITION", "transition", raising=False)
    spec = parse_spec({
        "type": f"urn:{NS}:device:light:0000A001:test:1",
        "services": [
            _s(
                2,
                "light",
                [
                    _p(1, "on", "bool"),
                    _p(2, "color-temperature", "uint32", unit="kelvin", rng=[0, 6500, 1]),
                    _p(3, "color", "uint32", rng=[0, 16777215, 1]),
                    _p(4, "mode", "uint8", vlist=[(0, "日光"), (1, "炫彩")]),
                    _p(5, "gradual-duration", "uint16", unit="ms", rng=[0, 5000, 1]),
                ],
            )
        ],
    })
    ents = _by_key(build_entities(spec))
    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 4)] = [(0, "日光"), (1, "炫彩")]
    li = UniHomeLight(rt, SimpleNamespace(did="l1", model="test.light.v1", name="Light"), ents["light_2"])
    assert li.supported_features & LightEntityFeature.TRANSITION
    assert li.min_color_temp_kelvin == 2000

    rt.values[(2, 2)] = 0
    assert li.color_temp_kelvin is None
    rt.values[(2, 4)] = 1
    assert li.color_mode == ColorMode.RGB
    rt.values[(2, 4)] = 0
    assert li.color_mode == ColorMode.COLOR_TEMP

    await li.async_turn_on(transition=1.5)
    assert rt.last == {(2, 5): 1500.0, (2, 1): True}
async def test_switch_humidifier_lock_and_camera_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSwitchDC(enum.StrEnum):
        OUTLET = "outlet"
        SWITCH = "switch"

    class _FakeHumidAct(enum.StrEnum):
        HUMIDIFYING = "humidifying"
        DRYING = "drying"
        IDLE = "idle"
        OFF = "off"

    class _FakeLockFeat(enum.IntFlag):
        OPEN = 1

    monkeypatch.setattr(ha_switch, "SwitchDeviceClass", _FakeSwitchDC, raising=False)
    monkeypatch.setattr(ha_humidifier, "HumidifierAction", _FakeHumidAct, raising=False)
    monkeypatch.setattr(ha_lock, "LockEntityFeature", _FakeLockFeat, raising=False)

    # Switch outlet device_class
    sw_desc = EntityDesc(Platform.SWITCH, "switch_2", "Outlet", 2, props={"on": PropRef(2, 1)}, device_class="outlet", options={"device_class": "outlet"}, primary=True)
    sw = UniHomeSwitch(FakeRt(), SimpleNamespace(did="sw1", model="fake.plug.v1", name="Plug"), sw_desc)
    assert sw.device_class == _FakeSwitchDC.OUTLET

    # HumidifierAction
    hum, hum_rt = make(
        UniHomeHumidifier,
        {"on": (2, 1), "target_humidity": (2, 2), "current_humidity": (2, 3)},
        platform=Platform.HUMIDIFIER,
        humidity_range=(30, 80),
    )
    hum_rt.values.update({(2, 1): True, (2, 2): 60, (2, 3): 45})
    assert hum.action == _FakeHumidAct.HUMIDIFYING
    hum_rt.values[(2, 3)] = 65
    assert hum.action == _FakeHumidAct.IDLE
    hum_rt.values[(2, 1)] = False
    assert hum.action == _FakeHumidAct.OFF

    # Lock: read-only BLE lock + is_jammed
    ro_spec = parse_spec({
        "type": f"urn:{NS}:device:lock:0000A00B:ble-lock:1",
        "services": [
            _s(
                2,
                "lock",
                [
                    _p(1, "locked", "bool", ("read", "notify")),
                    _p(2, "lock-state", "uint8", ("read", "notify"), vlist=[(0, "Locked"), (1, "Jammed")]),
                ],
            )
        ],
    })
    ro_ents = _by_key(build_entities(ro_spec))
    lk_rt = FakeRt()
    lk_rt.hub = SimpleNamespace(spec_for=lambda _did: ro_spec)
    lk_rt.lists[(2, 2)] = [(0, "Locked"), (1, "Jammed")]
    ro_lk = UniHomeLock(lk_rt, SimpleNamespace(did="lk1", model="xiaomi.lock.ble1", name="BLE Lock"), ro_ents["lock_2"])
    assert ro_lk.supported_features == _FakeLockFeat(0)
    lk_rt.values[(2, 2)] = 1
    assert ro_lk.is_jammed is True
    with pytest.raises(HomeAssistantError):
        await ro_lk.async_unlock()

    # Camera: is_streaming returns False when is_on is False
    cam, cam_rt = make(
        UniHomeCamera,
        {"on": (2, 1), "stream_url": (2, 2)},
        platform=Platform.CAMERA,
    )
    assert cam.supported_features == (CameraEntityFeature.ON_OFF | CameraEntityFeature.STREAM)
    cam_rt.values.update({(2, 1): False, (2, 2): "rtsp://127.0.0.1/live"})
    assert cam.is_streaming is False
    cam_rt.values[(2, 1)] = True
    assert cam.is_streaming is True
async def test_cloud_power_cost_generalized_to_any_stat_power_cost_key_model() -> None:
    cz = load_customizes()
    assert cz.model_options("cuco.plug.cp2").get("stat_power_cost_key") == "2.2"
    assert cz.model_options("xiaomi.plug.mcn003").get("stat_power_cost_key") == "3.1"

    bus = topics.EventBus()
    hub = Hub(bus, TransportRouter([], bus), validate=True)
    devs = [
        DeviceInfo(did="cp2", model="cuco.plug.cp2", name="CP2"),
        DeviceInfo(did="mcn", model="xiaomi.plug.mcn003", name="MCN"),
    ]
    hub.merge_devices(TransportKind.XIAOMIHUB, devs)
    stub_spec = parse_spec({
        "type": f"urn:{NS}:device:outlet:0000A002:fake:1",
        "services": [_s(2, "outlet", [_p(1, "on", "bool")])],
    })
    for did in ("cp2", "mcn"):
        hub.set_spec(did, stub_spec)

    rt = SimpleNamespace(
        hass=None,
        entry=SimpleNamespace(options={}),
        hub=hub,
        bus=bus,
        excluded=set(),
        option=lambda _k, default=None: default,
        localize=None,
        apply_display=lambda _did, d: d,
        has_gateway_root=lambda _did: False,
    )

    async def _localize(_did, descs):
        return descs

    rt.localize = _localize
    mgr = EntityManager(rt)

    cp2_descs = {d.key: d for d in await mgr._raw_descriptions("cp2")}
    mcn_descs = {d.key: d for d in await mgr._raw_descriptions("mcn")}
    assert {"power_cost_today", "power_cost_month"} <= set(cp2_descs)
    assert cp2_descs["power_cost_today"].options["stat_key"] == "2.2"
    assert {"power_cost_today", "power_cost_month"} <= set(mcn_descs)
    assert mcn_descs["power_cost_today"].options["stat_key"] == "3.1"


def test_default_entity_category_telemetry_diagnostic_and_readonly_config_guard() -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:light:0000A001:fake:1",
        "services": [
            _s(2, "light", [_p(1, "on", "bool")]),
            _s(
                3,
                "custom-diag",
                [
                    _p(1, "working-time", "uint32", ("read", "notify"), unit="minutes"),
                    _p(2, "on-count", "uint32", ("read", "notify")),
                    _p(3, "remote-list", "string", ("read",)),
                    _p(4, "off-delay-time", "uint16", ("read", "notify"), unit="minutes"),
                    _p(5, "delay-time", "uint16", ("read", "write", "notify"), unit="minutes", rng=[0, 60, 1]),
                ],
                ns="xiaomi-spec",
            ),
        ],
    })
    ents = _by_key(build_entities(spec, "fake.light.v1", hide_non_standard=False))
    assert ents["sensor_3_1"].options.get("entity_category") == "diagnostic"
    assert ents["sensor_3_2"].options.get("entity_category") == "diagnostic"
    assert ents["sensor_3_3"].options.get("entity_category") == "diagnostic"
    # Read-only countdown/delay sensor must NOT receive EntityCategory.CONFIG
    assert ents["sensor_3_4"].options.get("entity_category") is None
    # Writable delay-time config entity receives EntityCategory.CONFIG
    assert ents["number_3_5"].options.get("entity_category") == "config"


def test_indicator_light_config_category_and_enabled() -> None:
    spec = parse_spec({
        "type": f"urn:{NS}:device:outlet:0000A002:fake:1",
        "services": [
            _s(2, "outlet", [_p(1, "on", "bool")]),
            _s(
                4,
                "indicator-light",
                [
                    _p(1, "on", "bool"),
                    _p(2, "brightness", "uint8", rng=[1, 100, 1]),
                    _p(3, "status", "uint8", ("read",)),
                ],
            ),
        ],
    })
    # Primary light via service_platform override gets config category and stays enabled
    light_ents = _by_key(
        build_entities(spec, "fake.plug.v1", overrides={"fake.plug.v1": {"service_platform": {"indicator-light": "light"}}})
    )
    assert light_ents["light_4"].platform is Platform.LIGHT
    assert light_ents["light_4"].options.get("entity_category") == "config"
    assert light_ents["light_4"].disabled is False

    # Generic switch/number fallback also marks writable indicator-light props as config, not read-only ones
    plain_ents = _by_key(build_entities(spec, "fake.plug.v1", overrides={}))
    assert plain_ents["switch_4_1"].options.get("entity_category") == "config"
    assert plain_ents["switch_4_1"].disabled is False
    assert plain_ents["number_4_2"].options.get("entity_category") == "config"
    assert plain_ents["sensor_4_3"].options.get("entity_category") is None

    # Explicit option override is preserved
    custom_ents = _by_key(
        build_entities(
            spec,
            "fake.plug.v1",
            overrides={
                "fake.plug.v1": {
                    "service_platform": {"indicator-light": "light"},
                    "options": {"light_4": {"entity_category": "diagnostic"}},
                }
            },
        )
    )
    assert custom_ents["light_4"].options.get("entity_category") == "diagnostic"


def test_expanded_config_and_readonly_diagnostic_categories() -> None:
    config_names = (
        "screen-on",
        "screen-switch",
        "brightness-switch",
        "light-edit-on",
        "off-flipcover-switch",
        "beep",
        "button-tone",
        "prompt-sound",
        "child-lock",
        "led",
        "led-switch",
    )
    ro_diag_names = (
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
    )
    props = [_p(idx, name, "bool") for idx, name in enumerate(config_names, 1)]
    ro_cfg_start = len(props) + 1
    props.extend(_p(ro_cfg_start + idx, name, "bool", ("read",)) for idx, name in enumerate(config_names))
    ro_diag_start = len(props) + 1
    props.extend(_p(ro_diag_start + idx, name, "uint8", ("read",)) for idx, name in enumerate(ro_diag_names))
    rw_diag_start = len(props) + 1
    props.extend(_p(rw_diag_start + idx, name, "uint8", ("read", "write"), rng=[0, 10, 1]) for idx, name in enumerate(ro_diag_names[:4]))

    spec = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:fake:1",
        "services": [_s(2, "switch", [_p(1, "on", "bool")]), _s(3, "custom-svc", props)],
    })
    ents = _by_key(build_entities(spec, "fake.switch.v1", overrides={}))

    for idx in range(1, len(config_names) + 1):
        assert ents[f"switch_3_{idx}"].options.get("entity_category") == "config"
    for idx in range(len(config_names)):
        assert ents[f"binary_sensor_3_{ro_cfg_start + idx}"].options.get("entity_category") is None
    for idx in range(len(ro_diag_names)):
        assert ents[f"sensor_3_{ro_diag_start + idx}"].options.get("entity_category") == "diagnostic"
    for idx in range(4):
        assert ents[f"number_3_{rw_diag_start + idx}"].options.get("entity_category") is None


def test_diagnostic_events_and_primary_sensing_entities() -> None:
    event_spec = parse_spec({
        "type": f"urn:{NS}:device:sensor:0000A00A:fake:1",
        "services": [
            _s(
                2,
                "occupancy-sensor",
                [
                    _p(1, "occupancy-status", "uint8", ("read", "notify"), vlist=[(0, "No One"), (1, "Has One")]),
                    _p(2, "motion-state", "bool", ("read", "notify")),
                    _p(3, "no-one-duration", "uint16", ("read", "notify"), unit="seconds"),
                ],
                events=[
                    _e(1, "click", args=(1,)),
                    _e(2, "reset"),
                    _e(3, "device-be-reset"),
                    _e(4, "low-battery"),
                ],
            )
        ],
    })
    ents = _by_key(build_entities(event_spec, "fake.occupy.v1", overrides={}))
    assert ents["event_2_1"].options.get("entity_category") is None
    assert ents["event_2_2"].options.get("entity_category") == "diagnostic"
    assert ents["event_2_3"].options.get("entity_category") == "diagnostic"
    assert ents["event_2_4"].options.get("entity_category") == "diagnostic"

    # First sensing binary_sensor becomes primary; subsequent sensing props do not steal primary
    assert ents["binary_sensor_2_1"].primary is True
    assert ents["binary_sensor_2_2"].primary is False
    assert ents["sensor_2_3"].options.get("entity_category") == "diagnostic"

    # Also applies to sensor platform when occupancy-status has >2 enum values
    for sensing_name in (
        "occupancy-status",
        "presence-status",
        "motion-state",
        "contact-state",
        "submersion-state",
        "smoke-status",
        "gas-status",
    ):
        s_spec = parse_spec({
            "type": f"urn:{NS}:device:sensor:0000A00A:fake:1",
            "services": [
                _s(
                    2,
                    "environment",
                    [_p(1, sensing_name, "uint8", ("read", "notify"), vlist=[(0, "None"), (1, "Low"), (2, "High")])],
                )
            ],
        })
        s_ents = _by_key(build_entities(s_spec, "fake.sensor.v1", overrides={}))
        assert s_ents["sensor_2_1"].primary is True

    # If a primary entity already exists on the device, generic sensing stays non-primary
    sw_spec = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:fake:1",
        "services": [
            _s(2, "switch", [_p(1, "on", "bool")]),
            _s(3, "motion-sensor", [_p(1, "motion-state", "bool", ("read", "notify"))]),
        ],
    })
    sw_ents = _by_key(build_entities(sw_spec, "fake.switch.v1", overrides={}))
    assert sw_ents["switch_2"].primary is True
    assert sw_ents["binary_sensor_3_1"].primary is False


def test_clean_spec_label_and_names_wiring() -> None:
    assert clean_spec_label("人体存在（极客版：0无人 1有人）") == "人体存在"
    assert clean_spec_label("指示灯(极客版)") == "指示灯"
    assert clean_spec_label("设备状态，字节[0]:bit0开关 字节[1]:亮度") == "设备状态"
    assert clean_spec_label("设备状态,字节[0]:0x01") == "设备状态"
    assert clean_spec_label("按键配置 字节[0]:0x01") == "按键配置"
    assert clean_spec_label("故障码 BIT0-过温 BIT1-过流") == "故障码"
    assert clean_spec_label("0:无故障 1-11具体故障信息") == "故障信息"
    assert clean_spec_label("无人0有人1-255") == ""
    assert clean_spec_label("存在状态 无人0有人1-255") == "存在状态"
    assert clean_spec_label("调光模式 0：立变；1：渐变") == "调光模式"
    assert clean_spec_label("0：立变；1：渐变") == "立变/渐变"
    assert clean_spec_label("开关（童锁）") == "开关（童锁）"
    assert clean_spec_label("按键(左键)") == "按键(左键)"
    assert clean_spec_label("状态(BIT0)") == "状态"
    assert clean_spec_label("状态(字节0)") == "状态"
    assert clean_spec_label("状态(0:开)") == "状态"
    assert clean_spec_label("状态(1-3)") == "状态"

    # Wired into names._desc: noisy ASCII notes are stripped while short parentheticals remain matchable
    spec = parse_spec({
        "type": f"urn:{NS}:device:switch:0000A003:fake:1",
        "services": [
            _s(
                2,
                "switch",
                [
                    _p(1, "custom-err", "uint8", ("read",), desc="Fault (0:No Fault 1:Error)"),
                    _p(2, "btn", "bool", desc="Key (Left)"),
                ],
            )
        ],
    })
    assert [p.piid for p in match_props(spec, ["fault"])] == [1]
    assert [p.piid for p in match_props(spec, ["key_left_"])] == [2]


async def test_light_mode_labels_use_translation_fallback() -> None:
    from unihome.core.spec_i18n import localize

    spec = parse_spec({
        "type": f"urn:{NS}:device:light:0000A001:test:1",
        "services": [
            _s(
                2,
                "light",
                [
                    _p(1, "on", "bool"),
                    _p(
                        2,
                        "mode",
                        "uint8",
                        vlist=[(0, "Reading"), (1, "Night Light"), (2, "Wake Up"), (3, "CustomGlow")],
                    ),
                ],
            )
        ],
    })
    descs = build_entities(spec, "fake.light.v1")
    # Spec translation overrides fallback for index 0; built-in zh-Hans fills indices 1 and 2; unknown stays raw.
    localized = localize(
        spec,
        descs,
        {"v:2:2:0": "护眼阅读"},
        lang="zh-Hans",
    )
    by = _by_key(localized)
    assert by["light_2"].options["role_value_labels"]["mode"] == {
        0: "护眼阅读",
        1: "夜灯",
        2: "唤醒",
    }

    # zh-Hant fallback uses Traditional Chinese when spec translation is absent.
    localized_hant = localize(spec, descs, {}, lang="zh-Hant")
    by_hant = _by_key(localized_hant)
    assert by_hant["light_2"].options["role_value_labels"]["mode"] == {
        0: "閱讀",
        1: "夜燈",
        2: "喚醒",
    }

    rt = FakeRt()
    rt.hub = SimpleNamespace(spec_for=lambda _did: spec)
    rt.lists[(2, 2)] = [(0, "Reading"), (1, "Night Light"), (2, "Wake Up"), (3, "CustomGlow")]
    li = UniHomeLight(rt, SimpleNamespace(did="l_mode", model="fake.light.v1", name="Light"), by["light_2"])

    assert li.effect_list == ["护眼阅读", "夜灯", "唤醒", "CustomGlow"]
    rt.values[(2, 2)] = 1
    assert li.effect == "夜灯"
    rt.values[(2, 2)] = 3
    assert li.effect == "CustomGlow"

    # async_turn_on(effect=...) accepts both localized display labels and raw English spec descriptions.
    await li.async_turn_on(effect="唤醒")
    assert rt.last[(2, 2)] == 2
    await li.async_turn_on(effect="Reading")
    assert rt.last[(2, 2)] == 0
    await li.async_turn_on(effect="Night Light")
    assert rt.last[(2, 2)] == 1


def test_feature_settings_as_config_and_primary_label_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    from homeassistant.const import EntityCategory

    from custom_components.unihome.core.primary_label import PRIMARY_LABEL, apply_primary_label
    from custom_components.unihome.entity import UniHomeEntity

    desc = EntityDesc(
        Platform.SWITCH,
        "switch_3_1",
        "Auto Feature",
        3,
        props={"on": PropRef(3, 1)},
        options={"settings_group": "feature"},
    )
    rt_off = FakeRt()
    rt_off.option = lambda _k, default=None: {} if _k == "features" else default
    ent_off = UniHomeEntity(rt_off, SimpleNamespace(did="d1", model="m", name="N"), desc)
    assert getattr(ent_off, "_attr_entity_category", None) is None

    rt_on = FakeRt()
    rt_on.option = lambda _k, default=None: {"feature_settings_as_config": True} if _k == "features" else default
    ent_on = UniHomeEntity(rt_on, SimpleNamespace(did="d1", model="m", name="N"), desc)
    assert ent_on._attr_entity_category == EntityCategory.CONFIG

    # apply_primary_label tags registry entry and safely no-ops without registries
    assert apply_primary_label(None, "light.demo") is False

    updated: dict[str, set[str]] = {}
    fake_entry = SimpleNamespace(labels={"existing"})

    class _FakeER:
        def async_get(self, eid):
            return fake_entry if eid == "light.demo" else None

        def async_update_entity(self, eid, *, labels):
            updated[eid] = set(labels)
            fake_entry.labels = set(labels)

    class _FakeLR:
        def __init__(self):
            self.labels = {}

        def async_get_label(self, lid):
            return self.labels.get(lid)

        def async_create(self, name, **_kw):
            obj = SimpleNamespace(label_id=PRIMARY_LABEL, name=name)
            self.labels[PRIMARY_LABEL] = obj
            return obj

    fake_lr = _FakeLR()
    import homeassistant.helpers.entity_registry as er_mod
    import homeassistant.helpers.label_registry as lr_mod

    monkeypatch.setattr(er_mod, "async_get", lambda _h: _FakeER())
    monkeypatch.setattr(lr_mod, "async_get", lambda _h: fake_lr)
    hass_stub = SimpleNamespace(data={})
    assert apply_primary_label(hass_stub, "light.demo") is True
    assert updated["light.demo"] == {"existing", PRIMARY_LABEL}
    assert apply_primary_label(hass_stub, "light.demo") is False
