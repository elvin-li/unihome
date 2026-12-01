"""Fan platform: every feature combination, state mapping and service path."""
from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.unihome import fan as fan_mod
from custom_components.unihome.fan import UniHomeFan, pct_from_speed, speed_from_pct
from homeassistant.components.fan import FanEntityFeature as F

from .conftest import FakeRt, make

ON, SPEED, LEVEL, MODE, SWING = (2, 1), (2, 2), (2, 3), (2, 4), (2, 5)
LEVELS = [(1, "Low"), (2, "Medium"), (3, "High")]
MODES = [(0, "Auto"), (1, "Sleep")]


def full(**kw):
    rt = FakeRt()
    rt.lists[LEVEL] = LEVELS
    rt.lists[MODE] = MODES
    roles = {"on": ON, "speed": SPEED, "fan_level": LEVEL, "mode": MODE, "swing": SWING}
    roles.update(kw.pop("roles", {}))
    return make(UniHomeFan, roles, rt=rt, speed_range=kw.pop("speed_range", (1, 100)), **kw)


# ---------------------------------------------------------------- pure helpers

def test_pct_from_speed_none_and_edges():
    assert pct_from_speed(None, 1, 3) is None
    assert pct_from_speed(1, 1, 3) == 33
    assert pct_from_speed(3, 1, 3) == 100
    assert pct_from_speed(0, 1, 3) == 0          # below range clamps to 0
    assert pct_from_speed(9, 1, 3) == 100        # above range clamps to 100
    assert pct_from_speed("2", 1, 3) == 66       # numeric string from a cloud payload


def test_regression_low_speed_survives_read_back():
    # bug (found by test_speed_pct_round_trip): speed 1 of 1..3 read as 34 %, and writing
    # that 34 % back selected speed 2
    assert speed_from_pct(pct_from_speed(1, 1, 3), 1, 3) == 1
    assert speed_from_pct(pct_from_speed(0, 0, 2), 0, 2) == 0


def test_speed_from_pct_edges():
    assert speed_from_pct(0, 1, 3) == 1          # clamp to lo
    assert speed_from_pct(1, 1, 3) == 1
    assert speed_from_pct(100, 1, 3) == 3
    assert speed_from_pct(150, 1, 3) == 3        # clamp to hi


@given(lo=st.integers(0, 5), width=st.integers(0, 99), data=st.data())
def test_speed_pct_round_trip(lo, width, data):
    hi = lo + width
    speed = data.draw(st.integers(lo, hi))
    pct = pct_from_speed(speed, lo, hi)
    assert 0 < pct <= 100
    assert speed_from_pct(pct, lo, hi) == speed


@given(lo=st.integers(0, 5), width=st.integers(0, 120), pct=st.integers(-10, 200))
def test_speed_from_pct_always_in_range(lo, width, pct):
    hi = lo + width
    assert lo <= speed_from_pct(pct, lo, hi) <= hi


# ---------------------------------------------------------------- features

def test_full_features():
    ent, _ = full()
    assert ent.supported_features == F.TURN_ON | F.TURN_OFF | F.SET_SPEED | F.PRESET_MODE | F.OSCILLATE
    assert ent.speed_count == 100
    assert ent.preset_modes == ["Low", "Medium", "High"]     # fan_level wins over mode


def test_preset_falls_back_to_mode_list():
    rt = FakeRt()
    rt.lists[MODE] = MODES
    ent, _ = make(UniHomeFan, {"on": ON, "fan_level": LEVEL, "mode": MODE}, rt=rt)
    assert ent.supported_features == F.TURN_ON | F.TURN_OFF | F.PRESET_MODE
    assert ent.preset_modes == ["Auto", "Sleep"]


def test_minimal_fan_on_off_only():
    ent, rt = make(UniHomeFan, {"on": ON})
    assert ent.supported_features == F.TURN_ON | F.TURN_OFF
    assert ent.percentage is None
    assert ent.preset_modes is None and ent.preset_mode is None
    assert ent.oscillating is None


def test_speed_range_without_speed_role_is_ignored():
    ent, _ = make(UniHomeFan, {"on": ON}, speed_range=(1, 3))
    assert not ent.supported_features & F.SET_SPEED
    assert ent.percentage is None


# ---------------------------------------------------------------- state mapping

def test_state_mapping():
    ent, rt = full(speed_range=(1, 3))
    assert ent.is_on is None and ent.oscillating is None and ent.preset_mode is None
    rt.values.update({ON: 1, SPEED: 2, LEVEL: 3, SWING: 0})
    assert ent.is_on is True
    assert ent.percentage == 66
    assert ent.preset_mode == "High"
    assert ent.oscillating is False
    rt.values[LEVEL] = 7                           # value outside the list
    assert ent.preset_mode is None
    rt.values[ON] = False
    assert ent.is_on is False
    assert ent.percentage == 0                     # off reads as 0 %
    rt.values[ON] = None
    rt.values[SPEED] = None
    assert ent.percentage is None


# ---------------------------------------------------------------- services

async def test_turn_on_plain_and_with_attributes():
    ent, rt = full(speed_range=(1, 3))
    await ent.async_turn_on()
    assert rt.last == {ON: True}
    await ent.async_turn_on(percentage=50, preset_mode="medium ")
    assert rt.last == {ON: True, SPEED: 2, LEVEL: 2}


async def test_turn_on_zero_percent_turns_off():
    ent, rt = full(speed_range=(1, 3))
    await ent.async_turn_on(percentage=0)
    assert rt.writes == [{ON: False}]


async def test_turn_on_ignores_unsupported_attributes():
    ent, rt = make(UniHomeFan, {"on": ON})
    await ent.async_turn_on(percentage=40, preset_mode="Low")
    assert rt.writes == [{ON: True}]


async def test_bad_preset_raises():
    ent, rt = full()
    with pytest.raises(ValueError):
        await ent.async_set_preset_mode("Turbo")
    assert rt.writes == []


async def test_set_percentage_preset_oscillate_off():
    ent, rt = full(speed_range=(1, 3))
    await ent.async_set_percentage(100)
    assert rt.last == {ON: True, SPEED: 3}
    await ent.async_set_preset_mode("Low")
    assert rt.last == {ON: True, LEVEL: 1}
    await ent.async_oscillate(True)
    assert rt.last == {SWING: True}
    await ent.async_turn_off()
    assert rt.last == {ON: False}


async def test_mode_presets_write_mode_role():
    rt = FakeRt()
    rt.lists[MODE] = MODES
    ent, _ = make(UniHomeFan, {"on": ON, "mode": MODE}, rt=rt)
    await ent.async_set_preset_mode("sleep")
    assert rt.last == {ON: True, MODE: 1}
    rt.values[MODE] = 0
    assert ent.preset_mode == "Auto"


async def test_setup_entry_registers_factory():
    seen = {}

    class Mgr:
        def register(self, platform, add, factory):
            seen.update(platform=platform, factory=factory)

    entry = type("E", (), {"runtime_data": type("R", (), {"manager": Mgr()})()})()
    await fan_mod.async_setup_entry(None, entry, lambda e: None)
    assert seen == {"platform": "fan", "factory": UniHomeFan}
