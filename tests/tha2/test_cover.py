"""Cover platform: positions, ranges, motor commands, reverse, dead zone, status words."""
from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.unihome import cover as cover_mod
from custom_components.unihome.cover import UniHomeCover, scale_from_ha, scale_to_ha
from homeassistant.components.cover import CoverDeviceClass
from homeassistant.components.cover import CoverEntityFeature as F

from .conftest import FakeRt, make, registered_factory

MOTOR, POS, TARGET, STATUS = (2, 1), (2, 2), (2, 3), (2, 4)
MOTOR_VALUES = {"open": 1, "close": 2, "stop": 0}
STATUSES = [(0, "Stopped"), (1, "Opening"), (2, "Closing"), (3, "Rising"), (4, "Going Down"),
            (5, "Lowering"), (6, "Going up")]


def curtain(roles=None, *, rt=None, **opts):
    rt = rt or FakeRt()
    rt.lists[STATUS] = STATUSES
    roles = {"motor": MOTOR, "position": POS, "target_position": TARGET, "status": STATUS} \
        if roles is None else roles
    opts.setdefault("motor_values", MOTOR_VALUES)
    return make(UniHomeCover, roles, rt=rt, **opts)


# ---------------------------------------------------------------- scaling

def test_scale_to_ha():
    assert scale_to_ha(None, 0, 100) is None
    assert scale_to_ha(5, 10, 10) is None          # empty range
    assert scale_to_ha(5, 10, 0) is None           # inverted range
    assert scale_to_ha(50, 0, 100) == 50
    assert scale_to_ha(-5, 0, 100) == 0
    assert scale_to_ha(120, 0, 100) == 100
    assert scale_to_ha("127", 0, 255) == 50


def test_scale_from_ha_clamps():
    assert scale_from_ha(-10, 0, 255) == 0
    assert scale_from_ha(150, 0, 255) == 255
    assert scale_from_ha(50, 1, 3) == 2


@given(lo=st.integers(0, 50), width=st.integers(100, 1000), pct=st.integers(0, 100))
def test_scale_round_trip(lo, width, pct):
    hi = lo + width                                # at least one device step per percent
    assert scale_to_ha(scale_from_ha(pct, lo, hi), lo, hi) == pct


# ---------------------------------------------------------------- features

def test_features_motor_and_position():
    ent, _ = curtain(device_class=None)
    assert ent.supported_features == F.OPEN | F.CLOSE | F.STOP | F.SET_POSITION


def test_features_position_only():
    ent, _ = make(UniHomeCover, {"target_position": TARGET})
    assert ent.supported_features == F.OPEN | F.CLOSE | F.SET_POSITION


def test_features_partial_motor():
    ent, _ = make(UniHomeCover, {"motor": MOTOR}, motor_values={"open": 1})
    assert ent.supported_features == F.OPEN
    ent, _ = make(UniHomeCover, {"motor": MOTOR}, motor_values={"close": 2, "stop": 0})
    assert ent.supported_features == F.CLOSE | F.STOP


def test_device_class():
    rt = FakeRt()
    from .conftest import INFO, desc
    from unihome.core.entities import Platform

    d = desc(Platform.COVER, {"position": POS})
    d.device_class = "curtain"
    assert UniHomeCover(rt, INFO, d).device_class == CoverDeviceClass.CURTAIN
    d.device_class = "airer"                       # not an HA cover class
    assert UniHomeCover(rt, INFO, d).device_class is None
    d.device_class = None
    assert UniHomeCover(rt, INFO, d).device_class is None


# ---------------------------------------------------------------- state

def test_position_prefers_position_then_target():
    ent, rt = curtain()
    assert ent.current_cover_position is None and ent.is_closed is None
    rt.values.update({POS: 40, TARGET: 90})
    assert ent.current_cover_position == 40
    ent2, rt2 = make(UniHomeCover, {"target_position": TARGET})
    rt2.values[TARGET] = 90
    assert ent2.current_cover_position == 90


def test_position_range_and_closed():
    ent, rt = curtain(position_range=(0, 255))
    rt.values[POS] = 0
    assert ent.current_cover_position == 0 and ent.is_closed is True
    rt.values[POS] = 255
    assert ent.current_cover_position == 100 and ent.is_closed is False


def test_reverse_and_dead_zone():
    ent, rt = curtain()
    rt.view = {"dead_zone": 5, "reverse": False}
    rt.values[POS] = 3
    assert ent.current_cover_position == 0
    rt.values[POS] = 97
    assert ent.current_cover_position == 100
    rt.values[POS] = 50
    assert ent.current_cover_position == 50
    rt.view = {"dead_zone": 0, "reverse": True}
    rt.values[POS] = 30
    assert ent.current_cover_position == 70


@pytest.mark.parametrize(("status", "opening", "closing"), [
    (None, None, None), (0, False, False), (1, True, False), (2, False, True),
    (3, True, False), (4, False, True), (5, False, True), (6, True, False), (42, None, None)])
def test_status_words(status, opening, closing):
    ent, rt = curtain()
    rt.values[STATUS] = status
    assert ent.is_opening is opening
    assert ent.is_closing is closing


def test_status_words_reversed():
    ent, rt = curtain()
    rt.view = {"dead_zone": 0, "reverse": True}
    rt.values[STATUS] = 1                          # device "opening" = HA closing
    assert ent.is_opening is False and ent.is_closing is True


# ---------------------------------------------------------------- services

async def test_motor_commands():
    ent, rt = curtain()
    await ent.async_open_cover()
    await ent.async_close_cover()
    await ent.async_stop_cover()
    assert rt.writes == [{MOTOR: 1}, {MOTOR: 2}, {MOTOR: 0}]


async def test_motor_commands_reversed():
    ent, rt = curtain()
    rt.view = {"dead_zone": 0, "reverse": True}
    await ent.async_open_cover()
    await ent.async_close_cover()
    await ent.async_stop_cover()                   # stop is not swapped
    assert rt.writes == [{MOTOR: 2}, {MOTOR: 1}, {MOTOR: 0}]


async def test_open_close_fall_back_to_target_position():
    ent, rt = make(UniHomeCover, {"target_position": TARGET}, position_range=(0, 200))
    await ent.async_open_cover()
    await ent.async_close_cover()
    await ent.async_stop_cover()                   # no stop command: nothing written
    assert rt.writes == [{TARGET: 200}, {TARGET: 0}]
    rt.view = {"dead_zone": 0, "reverse": True}
    await ent.async_open_cover()
    assert rt.last == {TARGET: 0}


async def test_open_without_any_way_writes_nothing():
    ent, rt = make(UniHomeCover, {"position": POS})
    await ent.async_open_cover()
    await ent.async_close_cover()
    assert rt.writes == []


async def test_set_position():
    ent, rt = curtain(position_range=(0, 255))
    await ent.async_set_cover_position(position=50)
    assert rt.last == {TARGET: 128}
    rt.view = {"dead_zone": 0, "reverse": True}
    await ent.async_set_cover_position(position="20")
    assert rt.last == {TARGET: 204}


async def test_setup_entry_registers_factory():
    assert await registered_factory(cover_mod) == {"platform": "cover", "factory": UniHomeCover}
