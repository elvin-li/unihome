"""Climate platform: modes, temperature ranges, fan levels, swing, on/off."""
from __future__ import annotations

import pytest

from custom_components.unihome import climate as climate_mod
from custom_components.unihome.climate import SWING_OFF, SWING_ON, UniHomeClimate, hvac_for
from homeassistant.components.climate import ClimateEntityFeature as F
from homeassistant.components.climate import HVACMode as M
from homeassistant.const import UnitOfTemperature

from .conftest import FakeRt, make

ON, MODE, TARGET, CUR, HUM, LEVEL, SWING = (2, 1), (2, 2), (2, 3), (2, 4), (2, 5), (2, 6), (2, 7)
MODES = [(0, "Auto"), (1, "Cool"), (2, "Warm"), (3, "Dehumidify"), (4, "Ventilate"), (5, "Heat"),
         (6, "Sleep")]
LEVELS = [(0, "Auto"), (1, "Low"), (2, "High")]
ALL = {"on": ON, "mode": MODE, "target_temperature": TARGET, "current_temperature": CUR,
       "current_humidity": HUM, "fan_level": LEVEL, "swing": SWING}


def ac(roles=None, **kw):
    rt = FakeRt()
    rt.lists[MODE] = kw.pop("modes", MODES)
    rt.lists[LEVEL] = LEVELS
    return make(UniHomeClimate, ALL if roles is None else roles, rt=rt, **kw)


@pytest.mark.parametrize(("text", "mode"), [
    ("Auto", M.AUTO), ("COOL", M.COOL), ("heat", M.HEAT), ("Warm wind", M.HEAT),
    ("Dry", M.DRY), ("dehumidify", M.DRY), ("Fan", M.FAN_ONLY), ("Wind", M.FAN_ONLY),
    ("ventilation", M.FAN_ONLY), ("Sleep", None), ("", None)])
def test_hvac_for(text, mode):
    assert hvac_for(text) == mode


def test_full_features_and_modes():
    ent, _ = ac(unit="°C", temp_range=(16, 30, 0.5))
    assert ent.supported_features == (F.TARGET_TEMPERATURE | F.FAN_MODE | F.SWING_MODE
                                      | F.TURN_ON | F.TURN_OFF)
    assert ent.temperature_unit == UnitOfTemperature.CELSIUS
    assert (ent.min_temp, ent.max_temp, ent.target_temperature_step) == (16.0, 30.0, 0.5)
    # first match wins: "Heat" (5) does not replace "Warm" (2); "Sleep" maps to nothing
    assert ent._mode_map == {M.AUTO: 0, M.COOL: 1, M.HEAT: 2, M.DRY: 3, M.FAN_ONLY: 4}
    assert ent.hvac_modes == [M.OFF, M.AUTO, M.COOL, M.HEAT, M.DRY, M.FAN_ONLY]
    assert ent.swing_modes == [SWING_ON, SWING_OFF]
    assert ent.fan_modes == ["Auto", "Low", "High"]


def test_fahrenheit_and_range_without_step():
    ent, _ = ac(unit="°F", temp_range=(60, 86))
    assert ent.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert (ent.min_temp, ent.max_temp) == (60.0, 86.0)
    assert "_attr_target_temperature_step" not in vars(ent)
    ent0, _ = ac(temp_range=(16, 30, 0))           # zero step means "no step"
    assert "_attr_target_temperature_step" not in vars(ent0)


def test_minimal_thermostat_reads_only():
    ent, rt = make(UniHomeClimate, {"current_temperature": CUR})
    assert ent.supported_features == F(0)
    assert ent.hvac_modes == [M.AUTO]               # no mode list -> a single auto mode
    assert ent.hvac_mode == M.AUTO
    assert ent.fan_modes is None and ent.fan_mode is None and ent.swing_mode is None
    assert ent.target_temperature is None and ent.current_temperature is None
    assert ent.current_humidity is None
    rt.values[CUR] = 21
    assert ent.current_temperature == 21.0


def test_fan_level_role_without_list_has_no_fan_mode():
    ent, _ = make(UniHomeClimate, {"fan_level": LEVEL})
    assert not ent.supported_features & F.FAN_MODE


def test_hvac_mode_mapping():
    ent, rt = ac()
    assert ent.hvac_mode is None                    # on unknown, mode unknown
    rt.values[ON] = False
    assert ent.hvac_mode == M.OFF
    rt.values.update({ON: True, MODE: 1})
    assert ent.hvac_mode == M.COOL
    rt.values[MODE] = 6                             # "Sleep" has no HVAC mode -> first non-off
    assert ent.hvac_mode == M.AUTO
    rt.values.update({ON: None, MODE: 3})           # mode known even while on is unknown
    assert ent.hvac_mode == M.DRY
    rt.values[MODE] = 99
    assert ent.hvac_mode is None


def test_hvac_mode_without_on_role():
    roles = {k: v for k, v in ALL.items() if k != "on"}
    ent, rt = ac(roles)
    assert M.OFF not in ent.hvac_modes
    assert not ent.supported_features & F.TURN_ON
    assert ent.hvac_mode == M.AUTO                  # nothing known -> first mode
    rt.values[MODE] = 2
    assert ent.hvac_mode == M.HEAT


def test_hvac_mode_only_off_left():
    # an on/off-only device whose mode list matches nothing: modes [off, auto]
    ent, rt = ac({"on": ON, "mode": MODE}, modes=[(0, "Sleep")])
    assert ent.hvac_modes == [M.OFF, M.AUTO]
    rt.values[ON] = True
    assert ent.hvac_mode == M.AUTO


def test_state_values():
    ent, rt = ac()
    rt.values.update({TARGET: 24, CUR: "22.5", HUM: 40, LEVEL: 2, SWING: 1})
    assert ent.target_temperature == 24.0
    assert ent.current_temperature == 22.5
    assert ent.current_humidity == 40.0
    assert ent.fan_mode == "High"
    assert ent.swing_mode == SWING_ON
    rt.values[SWING] = False
    assert ent.swing_mode == SWING_OFF
    rt.values[LEVEL] = 9
    assert ent.fan_mode is None


async def test_set_hvac_mode():
    ent, rt = ac()
    await ent.async_set_hvac_mode(M.OFF)
    assert rt.last == {ON: False}
    await ent.async_set_hvac_mode(M.COOL)
    assert rt.last == {ON: True, MODE: 1}
    await ent.async_set_hvac_mode(M.HEAT_COOL)      # not offered: just turn on
    assert rt.last == {ON: True}


async def test_set_temperature_paths():
    ent, rt = ac()
    await ent.async_set_temperature(target_temp_low=18)   # nothing we can write
    assert rt.writes == []
    await ent.async_set_temperature(temperature=23.5)
    assert rt.writes == [{TARGET: 23.5}]
    await ent.async_set_temperature(temperature=20, hvac_mode=M.HEAT)
    assert rt.writes[-2:] == [{ON: True, MODE: 2}, {TARGET: 20}]
    await ent.async_set_temperature(temperature=21, hvac_mode=None)
    assert rt.last == {TARGET: 21}


async def test_fan_swing_on_off_services():
    ent, rt = ac()
    await ent.async_set_fan_mode("low")
    assert rt.last == {LEVEL: 1}
    with pytest.raises(ValueError):
        await ent.async_set_fan_mode("Turbo")
    await ent.async_set_swing_mode(SWING_ON)
    assert rt.last == {SWING: True}
    await ent.async_set_swing_mode(SWING_OFF)
    assert rt.last == {SWING: False}
    await ent.async_turn_on()
    assert rt.last == {ON: True}
    await ent.async_turn_off()
    assert rt.last == {ON: False}


async def test_writes_to_missing_roles_are_dropped():
    ent, rt = make(UniHomeClimate, {"current_temperature": CUR})
    await ent.async_turn_on()
    await ent.async_set_swing_mode(SWING_ON)
    assert rt.writes == []


async def test_setup_entry_registers_factory():
    seen = {}

    class Mgr:
        def register(self, platform, add, factory):
            seen.update(platform=platform, factory=factory)

    entry = type("E", (), {"runtime_data": type("R", (), {"manager": Mgr()})()})()
    await climate_mod.async_setup_entry(None, entry, lambda e: None)
    assert seen == {"platform": "climate", "factory": UniHomeClimate}
