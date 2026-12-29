"""xg3 9d98b3a time-period converters (GiotTimePatternConv, AqaraDNDTimeConv)."""
from __future__ import annotations

import pytest

from unihome.transports.gateway_root.converters import semantics
from unihome.transports.gateway_root.converters.catalog import Conv

GIOT = Conv("GiotTimePatternConv", "night_light_time", "text", "3.p.16")
DND = Conv("AqaraDNDTimeConv", "led_dnd_time", "text", "6.p.3")

# 23:59-10:44 -> bytes (low to high): 23, 59, 10, 44
DND_RAW = 23 | 59 << 8 | 10 << 16 | 44 << 24


@pytest.mark.parametrize(("raw", "text"), [
    (23591044, "23:59-10:44"),
    (5300700, "05:30-07:00"),  # upstream 6958c08: leading zero lost in the int
    (0, "00:00-00:00"),
    (1, "00:00-00:01"),
])
def test_giot_decode_pads_leading_zeros(raw, text):
    assert semantics.decode(GIOT, raw) == {"night_light_time": text}


@pytest.mark.parametrize("raw", ["05300700", None, True, 1.5, -1, 123456789])
def test_giot_decode_rejects_bad_values(raw):
    assert semantics.decode(GIOT, raw) == {}


@pytest.mark.parametrize(("text", "raw"), [
    ("23:59-10:44", 23591044),
    ("05:30-07:00", 5300700),
    ("00:00-00:00", 0),
])
def test_giot_encode(text, raw):
    assert semantics.encode(GIOT, text) == raw
    assert semantics.decode(GIOT, raw) == {"night_light_time": text}


def test_dnd_decode_and_encode():
    assert semantics.decode(DND, DND_RAW) == {"led_dnd_time": "23:59-10:44"}
    assert semantics.encode(DND, "23:59-10:44") == DND_RAW
    assert semantics.decode(DND, 0) == {"led_dnd_time": "00:00-00:00"}
    raw = semantics.encode(DND, "09:05-07:00")
    assert raw == 9 | 5 << 8 | 7 << 16 | 0 << 24
    assert semantics.decode(DND, raw) == {"led_dnd_time": "09:05-07:00"}


@pytest.mark.parametrize("raw", ["x", None, True, -1, 1 << 32, 2.0])
def test_dnd_decode_rejects_bad_values(raw):
    assert semantics.decode(DND, raw) == {}


@pytest.mark.parametrize("text", [
    "24:00-10:00", "23:60-10:00", "3:00-10:00", "23:00-10:0", "2300-1000",
    "23:00 - 10:00", "23:00-10:00\n", "", None, 23591044,
])
@pytest.mark.parametrize("conv", [GIOT, DND])
def test_encode_rejects_invalid_pattern(conv, text):
    # Invalid input is returned unchanged, like every other converter in encode().
    assert semantics.encode(conv, text) == text
