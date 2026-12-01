import pytest

from unihome.daemon.entities import (
    EntityError,
    EntitySpec,
    coerce_entity,
    decode_command,
    decode_int,
    encode_state,
)


def test_coerce_dict_normalises_and_validates():
    s = coerce_entity({"component": "select", "object_id": "Fan Speed!", "siid": 2, "piid": 3,
                       "options": {"0": "Off", "1": "Low"}})
    assert s.object_id == "fan_speed" and s.options == {0: "Off", 1: "Low"}
    for bad in ({"component": "sensor", "object_id": "x"},
                {"component": "select", "object_id": "x", "siid": 1, "piid": 1},
                {"component": "button", "object_id": "x", "siid": 1},
                {"component": "sensor", "object_id": "!!!", "siid": 1, "piid": 1},
                {"component": "sensor", "object_id": "x", "siid": 1, "piid": 1, "wat": 1},
                "nope"):
        with pytest.raises(EntityError):
            coerce_entity(bad)


def test_switch_encode_decode_with_custom_values():
    s = EntitySpec("switch", "p", siid=1, piid=1, on_value=1, off_value=0)
    assert encode_state(s, 1) == "ON" and encode_state(s, 0) == "OFF"
    assert decode_command(s, "on") == 1 and decode_command(s, "OFF") == 0
    with pytest.raises(EntityError):
        decode_command(s, "maybe")


def test_number_validation():
    s = EntitySpec("number", "n", siid=1, piid=1, min=0, max=10)
    assert decode_command(s, "5") == 5 and decode_command(s, "2.5") == 2.5
    for bad in ("11", "-1", "nan", "inf", "abc"):
        with pytest.raises(EntityError):
            decode_command(s, bad)


def test_select_and_sensor_encoding():
    s = EntitySpec("select", "m", siid=1, piid=1, options={0: "Off", 1: "Low"})
    assert encode_state(s, 1) == "Low" and encode_state(s, 7) == "7"
    assert decode_command(s, "Low") == 1
    with pytest.raises(EntityError):
        decode_command(s, "High")
    sensor = EntitySpec("sensor", "t", siid=1, piid=1)
    assert encode_state(sensor, 21.0) == "21" and encode_state(sensor, True) == "true"
    assert encode_state(sensor, "x") == "x" and encode_state(sensor, [1, 2]) == "[1,2]"
    with pytest.raises(EntityError):
        decode_command(sensor, "1")


def test_decode_int_bounds():
    assert decode_int(" 42 ", 0, 100) == 42
    with pytest.raises(EntityError):
        decode_int("101", 0, 100)
    with pytest.raises(EntityError):
        decode_int("x", 0, 100)
