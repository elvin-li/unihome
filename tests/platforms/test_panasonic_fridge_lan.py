"""Regression: Panasonic LAN fridge spec (2,1) is the fridge target temp, not power."""

from __future__ import annotations

import pytest

from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms.panasonic import encode_eoj_command
from unihome.platforms.panasonic.converter import (
    MODEL_AC_LAN,
    MODEL_DEHUMIDIFIER_LAN,
    MODEL_FRIDGE_LAN,
    MODEL_HUMIDIFIER_LAN,
    MODEL_PURIFIER_LAN,
    MODEL_WATER_HEATER_LAN,
    PanasonicConverter,
)

_FRIDGE_EOJ = (0x03, 0xB7, 0x01)


def _dev(model: str) -> DeviceInfo:
    return DeviceInfo(did=f"panasonic:{model}", model=model, name=model)


def _pv(model: str, siid: int, piid: int, value: object) -> PropValue:
    return PropValue(key=PropKey(f"panasonic:{model}", siid, piid), value=value)


def _decoded(model: str, payload: dict) -> dict[tuple[int, int], object]:
    props, _ = PanasonicConverter(model).decode(payload, device=_dev(model))
    return {(p.key.siid, p.key.piid): p.value for p in props}


def test_fridge_encode_target_temps_not_power() -> None:
    conv = PanasonicConverter(MODEL_FRIDGE_LAN)
    dev = _dev(MODEL_FRIDGE_LAN)
    changes = conv.encode_set(dev.did, [_pv(MODEL_FRIDGE_LAN, 2, 1, 5.0)], device=dev)
    assert changes == {"fridge_temp": 5.0}
    pairs = encode_eoj_command(_FRIDGE_EOJ, changes)
    assert all(epc != 0x80 for epc, _ in pairs)
    assert pairs == [(0xE2, b"\x05")]

    changes = conv.encode_set(dev.did, [_pv(MODEL_FRIDGE_LAN, 2, 2, -18.0)], device=dev)
    assert changes == {"freezer_temp": -18.0}


def test_fridge_encode_rejects_bool_for_target_temp() -> None:
    conv = PanasonicConverter(MODEL_FRIDGE_LAN)
    dev = _dev(MODEL_FRIDGE_LAN)
    with pytest.raises((TypeError, ValueError)):
        conv.encode_set(dev.did, [_pv(MODEL_FRIDGE_LAN, 2, 1, True)], device=dev)


def test_fridge_decode_does_not_put_power_into_target_temp() -> None:
    out = _decoded(MODEL_FRIDGE_LAN, {"power": True, "fridge_temp": 4.0, "freezer_temp": -18.0})
    assert (2, 1) not in out
    assert out == {(2, 3): 4.0, (2, 4): -18.0}


@pytest.mark.parametrize(
    "model",
    [MODEL_AC_LAN, MODEL_DEHUMIDIFIER_LAN, MODEL_HUMIDIFIER_LAN, MODEL_PURIFIER_LAN, MODEL_WATER_HEATER_LAN],
)
def test_non_fridge_lan_power_mapping_unchanged(model: str) -> None:
    conv = PanasonicConverter(model)
    dev = _dev(model)
    assert conv.encode_set(dev.did, [_pv(model, 2, 1, True)], device=dev) == {"power": True}
    assert conv.encode_set(dev.did, [_pv(model, 2, 1, False)], device=dev) == {"power": False}
    assert _decoded(model, {"power": True})[(2, 1)] is True
