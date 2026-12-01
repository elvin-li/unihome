"""Light platform: brightness ranges, colour temperature, RGB, effects, colour modes."""
from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.unihome import light as light_mod
from custom_components.unihome.light import (
    UniHomeLight,
    from_ha_brightness,
    int_to_rgb,
    rgb_to_int,
    to_ha_brightness,
)
from homeassistant.components.light import ColorMode, LightEntityFeature

from .conftest import FakeRt, make, registered_factory

ON, BRI, CT, COLOR, MODE = (2, 1), (2, 2), (2, 3), (2, 4), (2, 5)
EFFECTS = [(0, "Reading"), (1, "Night")]
ALL = {"on": ON, "brightness": BRI, "color_temp": CT, "color": COLOR, "mode": MODE}


def lamp(roles=None, **opts):
    rt = FakeRt()
    rt.lists[MODE] = EFFECTS
    return make(UniHomeLight, ALL if roles is None else roles, rt=rt, **opts)


# ---------------------------------------------------------------- conversions

def test_brightness_conversions():
    assert to_ha_brightness(None, 1, 100) is None
    assert to_ha_brightness(5, 10, 10) == 255          # degenerate range reads as full
    assert to_ha_brightness(1, 1, 100) == 1
    assert to_ha_brightness(100, 1, 100) == 255
    assert to_ha_brightness(500, 1, 100) == 255
    assert to_ha_brightness(-5, 1, 100) == 1
    assert from_ha_brightness(128, 10, 10) == 10
    assert from_ha_brightness(0, 1, 100) == 1          # clamps 0 to HA minimum 1
    assert from_ha_brightness(999, 1, 100) == 100
    assert from_ha_brightness(255, 0, 255) == 255


@given(lo=st.integers(0, 10), width=st.integers(1, 254), data=st.data())
def test_device_brightness_round_trip(lo, width, data):
    hi = lo + width
    v = data.draw(st.integers(lo, hi))
    b = to_ha_brightness(v, lo, hi)
    assert 1 <= b <= 255
    assert from_ha_brightness(b, lo, hi) == v


@given(lo=st.integers(0, 10), width=st.integers(1, 1000), b=st.integers(-50, 400))
def test_from_ha_brightness_in_range(lo, width, b):
    assert lo <= from_ha_brightness(b, lo, lo + width) <= lo + width


def test_rgb_conversions():
    assert int_to_rgb(None) is None
    assert int_to_rgb("not a number") is None
    assert int_to_rgb(0xFF8000) == (255, 128, 0)
    assert int_to_rgb("65280") == (0, 255, 0)
    assert rgb_to_int((300, -4, 16)) == 0xFF0010


@given(st.tuples(st.integers(0, 255), st.integers(0, 255), st.integers(0, 255)))
def test_rgb_round_trip(rgb):
    assert int_to_rgb(rgb_to_int(rgb)) == rgb


# ---------------------------------------------------------------- features / colour modes

def test_full_light():
    ent, _ = lamp(color_temp_kelvin=(3000, 5700), brightness_range=(1, 255))
    assert ent.supported_color_modes == {ColorMode.RGB, ColorMode.COLOR_TEMP}
    assert ent.color_mode == ColorMode.COLOR_TEMP       # colour temperature preferred at start
    assert (ent.min_color_temp_kelvin, ent.max_color_temp_kelvin) == (3000, 5700)
    assert ent.supported_features == LightEntityFeature.EFFECT
    assert ent.effect_list == ["Reading", "Night"]


def test_default_color_temp_range():
    ent, _ = lamp({"on": ON, "color_temp": CT})
    assert (ent.min_color_temp_kelvin, ent.max_color_temp_kelvin) == (2700, 6500)


@pytest.mark.parametrize(("roles", "modes", "mode"), [
    ({"on": ON}, {ColorMode.ONOFF}, ColorMode.ONOFF),
    ({"on": ON, "brightness": BRI}, {ColorMode.BRIGHTNESS}, ColorMode.BRIGHTNESS),
    ({"on": ON, "color": COLOR}, {ColorMode.RGB}, ColorMode.RGB),
])
def test_color_modes(roles, modes, mode):
    ent, _ = make(UniHomeLight, roles)
    assert ent.supported_color_modes == modes
    assert ent.color_mode == mode


def test_mode_role_without_list_is_no_effect():
    ent, _ = make(UniHomeLight, {"on": ON, "mode": MODE})
    assert "_attr_supported_features" not in vars(ent)
    assert ent.effect_list is None


# ---------------------------------------------------------------- state

def test_state_mapping():
    ent, rt = lamp()
    assert ent.is_on is None and ent.brightness is None and ent.color_temp_kelvin is None
    assert ent.rgb_color is None and ent.effect is None
    rt.values.update({ON: 1, BRI: 100, CT: "4000", COLOR: 0x0000FF, MODE: 1})
    assert ent.is_on is True
    assert ent.brightness == 255
    assert ent.color_temp_kelvin == 4000
    assert ent.rgb_color == (0, 0, 255)
    assert ent.effect == "Night"
    rt.values[MODE] = 7
    assert ent.effect is None


def test_reads_for_missing_roles():
    ent, rt = make(UniHomeLight, {"on": ON})
    rt.values[ON] = 0
    assert ent.is_on is False
    assert ent.brightness is None and ent.rgb_color is None


# ---------------------------------------------------------------- services

async def test_turn_on_every_attribute():
    ent, rt = lamp(color_temp_kelvin=(3000, 5700))
    await ent.async_turn_on()
    assert rt.last == {ON: True}
    await ent.async_turn_on(brightness=255, color_temp_kelvin=9000, effect="night")
    assert rt.last == {ON: True, BRI: 100, CT: 5700, MODE: 1}
    assert ent.color_mode == ColorMode.COLOR_TEMP
    await ent.async_turn_on(color_temp_kelvin=1000)
    assert rt.last == {ON: True, CT: 3000}
    await ent.async_turn_on(rgb_color=(255, 0, 0))
    assert rt.last == {ON: True, COLOR: 0xFF0000}
    assert ent.color_mode == ColorMode.RGB
    await ent.async_turn_on(color_temp_kelvin="4500")
    assert rt.last == {ON: True, CT: 4500}
    assert ent.color_mode == ColorMode.COLOR_TEMP


async def test_turn_on_ignores_unsupported_attributes():
    ent, rt = make(UniHomeLight, {"on": ON})
    await ent.async_turn_on(brightness=10, color_temp_kelvin=4000, rgb_color=(1, 2, 3), effect="x")
    assert rt.writes == [{ON: True}]
    assert ent.color_mode == ColorMode.ONOFF


async def test_bad_effect_raises():
    ent, rt = lamp()
    with pytest.raises(ValueError):
        await ent.async_turn_on(effect="Disco")
    assert rt.writes == []


async def test_turn_off():
    ent, rt = lamp()
    await ent.async_turn_off(transition=2)
    assert rt.writes == [{ON: False}]


async def test_setup_entry_registers_factory():
    assert await registered_factory(light_mod) == {"platform": "light", "factory": UniHomeLight}
