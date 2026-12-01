import pytest

from tests.entities import specs
from unihome.core.customizes import (
    Call,
    ClimateConverter,
    CoverConverter,
    FanConverter,
    HumidifierConverter,
    MediaPlayerConverter,
    VacuumConverter,
    Write,
    build_entities_for_model,
    camera_info,
    converter_for,
    water_purifier_summary,
)
from unihome.core.customizes.converters import (
    apply_value_ratio,
    clamp_step,
    hvac_mode_from_text,
    list_find,
    scale,
    vacuum_state_from_text,
)
from unihome.core.entities import Platform


def primary(spec, model="x", platform=None, **kw):
    ents = build_entities_for_model(spec, model, **kw)
    ent = next(e for e in ents if e.primary and (platform is None or e.platform is platform))
    return ent, converter_for(ent, spec)


# ---------------------------------------------------------------- helpers

@pytest.mark.parametrize("text,want", [
    ("Cool", "cool"), ("制冷", "cool"), ("Heat", "heat"), ("Auto", "auto"), ("Dry", "dry"),
    ("Dehumidify", "dry"), ("Fan", "fan_only"), ("送风", "fan_only"), ("Off", "off"),
    ("Heat Cool", "heat_cool"), ("???", None),
])
def test_hvac_mode_from_text(text, want):
    assert hvac_mode_from_text(text) == want


@pytest.mark.parametrize("text,want", [
    ("Sweeping", "cleaning"), ("Charging", "docked"), ("Paused", "paused"), ("Go Charging", "returning"),
    ("Idle", "idle"), ("Error", "error"), ("zzz", None),
])
def test_vacuum_state_text(text, want):
    assert vacuum_state_from_text(text) == want


def test_numeric_helpers():
    assert scale(5, (0, 10), (0, 100)) == 50
    assert scale(1, (3, 3), (7, 9)) == 7
    assert clamp_step(17.3, 16, 31, 0.5) == 17.5
    assert clamp_step(99, 16, 31, 1) == 31
    assert apply_value_ratio(12000, 0.001) == 12
    assert apply_value_ratio(True, 0.5) is True
    assert apply_value_ratio("x", 0.5) == "x"
    assert apply_value_ratio(5, None) == 5


def test_list_find_exact_then_word():
    p = specs.fan_levels().prop(2, 3)
    assert list_find(p, "nature") == 1
    assert list_find(p, "NORMAL") == 0
    assert list_find(p, "nothing") is None
    assert list_find(None, "x") is None


# ---------------------------------------------------------------- climate

def test_ac_with_switch(fixture_spec):
    s = fixture_spec("ac")
    ent, c = primary(s)
    assert isinstance(c, ClimateConverter)
    assert c.hvac_modes == ["off", "auto", "cool", "dry", "heat", "fan_only"]
    assert c.set_hvac_mode("off") == [Write(2, 1, False)]
    # the AC must be switched on before the mode is accepted
    assert c.set_hvac_mode("cool") == [Write(2, 1, True), Write(2, 2, 1)]
    assert c.set_hvac_mode("fan_only") == [Write(2, 1, True), Write(2, 2, 4)]
    assert c.set_hvac_mode("heat_cool") == []


def test_ac_decode(fixture_spec):
    s = fixture_spec("ac")
    _, c = primary(s)
    st = c.decode({(2, 1): True, (2, 2): 3, (2, 3): 22.5, (4, 1): 24.1, (4, 2): 40, (3, 1): 2, (3, 2): True})
    assert st == {"hvac_mode": "heat", "target_temperature": 22.5, "current_temperature": 24.1,
                  "current_humidity": 40, "fan_mode": "Medium", "swing_mode": "on"}
    assert c.decode({(2, 1): False, (2, 2): 3})["hvac_mode"] == "off"
    assert c.decode({})["hvac_mode"] is None


def test_ac_set_temperature_and_fan(fixture_spec):
    _, c = primary(fixture_spec("ac"))
    assert c.set_temperature(40) == [Write(2, 3, 31.0)]
    assert c.set_temperature(20.26) == [Write(2, 3, 20.5)]
    assert c.set_fan_mode("High") == [Write(3, 1, 3)]
    assert c.set_fan_mode("Turbo") == []
    assert c.set_swing(False) == [Write(3, 2, False)]


def test_ac_off_is_a_mode_value():
    s = specs.ac_no_switch()
    _, c = primary(s)
    assert c.has_off_item and c.hvac_modes[0] == "off"
    assert c.set_hvac_mode("off") == [Write(2, 1, 0)]
    assert c.set_hvac_mode("heat") == [Write(2, 1, 2)]
    assert c.decode({(2, 1): 0})["hvac_mode"] == "off"
    assert c.decode({(2, 1): 1})["hvac_mode"] == "cool"
    # integer target temperature property gets an int
    assert c.set_temperature(21.6) == [Write(2, 2, 22)]


def test_heater_without_mode_property():
    s = specs.heater()
    _, c = primary(s)
    assert c.hvac_modes == ["off", "heat"]
    assert c.decode({(2, 1): True})["hvac_mode"] == "heat"
    assert c.decode({(2, 1): False})["hvac_mode"] == "off"
    assert c.set_hvac_mode("heat") == [Write(2, 1, True)]
    assert c.set_hvac_mode("cool") == []
    assert c.turn_off() == [Write(2, 1, False)]


def test_turn_on_hvac_option(fixture_spec):
    s = fixture_spec("ac")
    _, c = primary(s, user={"x": {"turn_on_hvac": "cool"}})
    assert c.turn_on() == [Write(2, 1, True), Write(2, 2, 1)]


# ---------------------------------------------------------------- fan

def test_fan_levels_to_percentage():
    s = specs.fan_levels()
    _, c = primary(s)
    assert isinstance(c, FanConverter) and c.speed_count == 4
    assert c.preset_modes == ["Normal", "Nature"]
    assert c.decode({(2, 1): True, (2, 2): 2, (2, 3): 1, (2, 4): True}) == {
        "is_on": True, "percentage": 50, "preset_mode": "Nature", "oscillating": True}
    assert c.decode({(2, 1): False, (2, 2): 2})["percentage"] == 0
    assert c.set_percentage(100) == [Write(2, 1, True), Write(2, 2, 4)]
    assert c.set_percentage(30) == [Write(2, 1, True), Write(2, 2, 2)]
    assert c.set_percentage(1) == [Write(2, 1, True), Write(2, 2, 1)]
    assert c.set_percentage(0) == [Write(2, 1, False)]
    assert c.set_preset_mode("Nature") == [Write(2, 3, 1)]
    assert c.set_preset_mode("bogus") == []
    assert c.oscillate(True) == [Write(2, 4, True)]


def test_fan_stepless_percentage_roundtrip():
    s = specs.fan_stepless()
    _, c = primary(s)
    assert c.speed_count == 100
    for pct in (1, 25, 50, 99, 100):
        (_, w) = c.set_percentage(pct)
        assert c.decode({(2, 1): True, (2, 2): w.value})["percentage"] == pct


def test_fan_ignore_switch_option():
    _, c = primary(specs.fan_levels(), user={"x": {"ignore_fan_switch": True}})
    assert c.turn_on() == [] and c.turn_off() == []
    assert c.set_percentage(50) == [Write(2, 2, 2)]


# ---------------------------------------------------------------- cover

def test_curtain_basic(fixture_spec):
    s = fixture_spec("curtain")
    _, c = primary(s)
    assert isinstance(c, CoverConverter) and c.supports_position and c.supports_stop
    assert c.open() == [Write(2, 1, 1)]
    assert c.close() == [Write(2, 1, 2)]
    assert c.stop() == [Write(2, 1, 0)]
    assert c.set_position(40) == [Write(2, 3, 40)]
    assert c.set_position(500) == [Write(2, 3, 100)]
    st = c.decode({(2, 2): 40, (2, 3): 60, (2, 4): 1})
    assert st["position"] == 40 and st["is_opening"] and st["is_closed"] is False
    assert c.decode({(2, 2): 0})["is_closed"] is True
    assert c.decode({(2, 2): 100})["position"] == 100


def test_curtain_motor_reverse(fixture_spec):
    s = fixture_spec("curtain")
    _, c = primary(s, user={"x": {"motor_reverse": True}})
    assert c.open() == [Write(2, 1, 2)]
    assert c.close() == [Write(2, 1, 1)]


def test_curtain_position_reverse(fixture_spec):
    s = fixture_spec("curtain")
    _, c = primary(s, user={"x": {"position_reverse": True}})
    assert c.set_position(10) == [Write(2, 3, 90)]
    assert c.decode({(2, 2): 90, (2, 3): 90})["position"] == 10


def test_curtain_position_mapping_and_deviation(fixture_spec):
    s = fixture_spec("curtain")
    _, c = primary(s, user={"x": {"cover_position_mapping": {"0": 0, "1": 50, "2": 100}, "deviated_position": 0}})
    assert c.decode({(2, 2): 1})["position"] == 50
    assert c.decode({(2, 2): 2})["position"] == 100


def test_curtain_target_only_uses_target_as_current():
    s = specs.curtain_target_only()
    _, c = primary(s)
    assert c.target2current
    assert c.decode({(2, 2): 30})["position"] == 30


def test_curtain_disable_target_position(fixture_spec):
    s = fixture_spec("curtain")
    ent, c = primary(s, user={"x": {"disable_target_position": True}})
    assert not c.supports_position
    assert c.open() == [Write(2, 1, 1)]
    assert c.set_position(10) == []


def test_airer_is_reversed_by_default():
    s = specs.airer()
    ent, c = primary(s)
    assert ent.options["position_reverse"] is True
    assert c.is_airer
    assert c.open() == [Write(2, 1, 1)]  # "Up"
    assert c.close() == [Write(2, 1, 2)]  # "Down"
    assert c.stop() == [Write(2, 1, 0)]
    assert c.set_position(100) == [Write(2, 3, 0)]


# ---------------------------------------------------------------- vacuum

def test_vacuum(fixture_spec):
    s = fixture_spec("vacuum")
    ent, c = primary(s)
    assert isinstance(c, VacuumConverter)
    assert c.start() == [Call(2, 1)]
    assert c.stop() == [Call(2, 2)]
    assert c.pause() == [Call(2, 2)]  # no pause action: falls back to stop
    assert c.return_to_base() == [Call(3, 1)]
    assert c.set_fan_speed("strong") == [Write(2, 2, 2)]
    assert c.set_fan_speed("warp") == []
    st = c.decode({(2, 1): 5, (2, 2): 1, (3, 1): 88})
    assert st["state"] == "docked" and st["battery"] == 88 and st["fan_speed"] == "Standard"
    assert st["fan_speed_list"] == ["Silent", "Standard", "Strong"]
    assert c.decode({(2, 1): 1})["state"] == "cleaning"
    assert c.decode({})["state"] is None


# ---------------------------------------------------------------- media player

def test_speaker():
    s = specs.speaker()
    ent, c = primary(s)
    assert isinstance(c, MediaPlayerConverter)
    assert c.play() == [Call(3, 1)] and c.pause() == [Call(3, 2)]
    assert c.next_track() == [Call(3, 3)] and c.previous_track() == [Call(3, 4)]
    assert c.set_volume(0.5) == [Write(2, 1, 50)]
    assert c.set_volume(7) == [Write(2, 1, 100)]
    assert c.mute(True) == [Write(2, 2, True)]
    assert c.turn_on() == []
    assert c.decode({(2, 1): 25, (2, 2): False, (3, 1): 1}) == {
        "state": "playing", "volume_level": 0.25, "is_muted": False}
    assert c.decode({(3, 1): 2})["state"] == "paused"
    assert c.decode({(3, 1): 3})["state"] == "idle"


# ---------------------------------------------------------------- humidifier

def test_humidifier():
    s = specs.humidifier()
    _, c = primary(s)
    assert isinstance(c, HumidifierConverter)
    assert (c.min_humidity, c.max_humidity) == (30, 80)
    assert c.set_humidity(60) == [Write(2, 2, 60)]
    assert c.set_humidity(5) == [Write(2, 2, 30)]
    assert c.set_humidity(99) == [Write(2, 2, 80)]
    assert c.set_mode("sleep") == [Write(2, 3, 1)]
    assert c.decode({(2, 1): True, (2, 2): 50, (2, 3): 2, (3, 1): 41}) == {
        "is_on": True, "target_humidity": 50, "current_humidity": 41, "mode": "Strong"}


def test_humidifier_ratio():
    # spec reports 0..60 in units of 1/0.8
    s = specs.humidifier()
    _, c = primary(s, user={"x": {"target_humidity_ratio": 2}})
    assert c.ratio == 2.0
    assert c.decode({(2, 2): 30})["target_humidity"] == 60
    assert (c.min_humidity, c.max_humidity) == (60, 160)
    assert c.set_humidity(100) == [Write(2, 2, 50)]
    assert c.set_humidity(1000) == [Write(2, 2, 80)]


# ---------------------------------------------------------------- other

def test_no_converter_for_plain_entities(fixture_spec):
    s = fixture_spec("plug")
    ents = build_entities_for_model(s, "x")
    assert all(converter_for(e, s) is None for e in ents)
    # the indicator-light service becomes a config light (global converter), the plug itself a switch
    assert {e.key: e.platform for e in ents if e.primary} == {
        "switch_2": Platform.SWITCH, "light_4": Platform.LIGHT, "switch_5": Platform.SWITCH}
    assert next(e for e in ents if e.key == "light_4").options["entity_category"] == "config"


def test_water_purifier_summary():
    s = specs.water_purifier()
    out = water_purifier_summary(s, {(2, 1): 1, (2, 2): 1, (3, 1): 120, (3, 2): 8, (4, 1): 67})
    assert out.status == "Purifying" and out.fault == "Leak"
    assert out.tds_in == 120 and out.tds_out == 8
    assert list(out.filters.values()) == [67.0]
    empty = water_purifier_summary(s, {})
    assert empty.status is None and empty.filters == {}


def test_camera_info():
    info = camera_info(specs.camera())
    assert info is not None and info.siid == 2
    assert (info.switch.siid, info.switch.piid) == (2, 1)
    assert info.image_rollover.piid == 2 and info.night_shot.piid == 3 and info.motion_detection.piid == 4
    assert info.wdr_mode is None and info.battery.siid == 3
    assert "snapshot" in info.actions
    assert camera_info(specs.heater()) is None
