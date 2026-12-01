import pytest

from unihome.core.values import (
    SpecValueError,
    check_readable,
    check_writable,
    coerce_action_params,
    coerce_value,
    decode_value,
)


@pytest.fixture
def light(spec):
    return spec("light")


@pytest.mark.parametrize("raw,want", [(True, True), (0, False), ("on", True), ("OFF", False), ("true", True)])
def test_bool(light, raw, want):
    assert coerce_value(light.prop(2, 1), raw) is want


@pytest.mark.parametrize("raw", ["maybe", 2, None, [1]])
def test_bool_bad(light, raw):
    with pytest.raises(SpecValueError):
        coerce_value(light.prop(2, 1), raw)


def test_int_range_and_types(light):
    br = light.prop(2, 2)
    assert coerce_value(br, 50) == 50
    assert coerce_value(br, 50.0) == 50 and isinstance(coerce_value(br, 50.0), int)
    assert coerce_value(br, "75") == 75
    for bad in (0, 101, 50.5, "x", float("nan")):
        with pytest.raises(SpecValueError):
            coerce_value(br, bad)
    assert coerce_value(br, 0, clamp=True) == 1
    assert coerce_value(br, 250, clamp=True) == 100
    assert coerce_value(br, 50.6, clamp=True) == 51


def test_int_step():
    from unihome.core.spec import parse_spec

    s = parse_spec({"services": [{"iid": 2, "properties": [
        {"iid": 1, "type": "urn:a:property:x:1:f:1", "format": "uint8", "access": ["write"],
         "value-range": [10, 50, 5]},
        {"iid": 2, "type": "urn:a:property:y:1:f:1", "format": "int8", "access": ["write"]},
    ]}]})
    p = s.prop(2, 1)
    assert coerce_value(p, 25) == 25
    with pytest.raises(SpecValueError):
        coerce_value(p, 27)
    assert coerce_value(p, 27, clamp=True) == 25
    assert coerce_value(p, 28, clamp=True) == 30
    q = s.prop(2, 2)
    with pytest.raises(SpecValueError):
        coerce_value(q, 200)
    assert coerce_value(q, 200, clamp=True) == 127


def test_float_snaps_to_step(spec):
    tt = spec("ac").prop(2, 3)
    assert coerce_value(tt, 24) == 24.0
    assert coerce_value(tt, "24.4") == 24.5
    assert coerce_value(tt, 24.2) == 24.0
    with pytest.raises(SpecValueError):
        coerce_value(tt, 40)
    assert coerce_value(tt, 40, clamp=True) == 31.0


def test_value_list(light):
    mode = light.prop(2, 5)
    assert coerce_value(mode, 1) == 1
    assert coerce_value(mode, "Night") == 1
    assert coerce_value(mode, "reading") == 2
    assert coerce_value(mode, "2") == 2
    assert coerce_value(mode, 1.0) == 1
    for bad in (7, "Party", 1.5):
        with pytest.raises(SpecValueError):
            coerce_value(mode, bad)


def test_string_and_access(light, spec):
    manu = light.prop(1, 1)
    assert coerce_value(manu, 12) == "12"
    with pytest.raises(SpecValueError):
        check_writable(manu)
    check_readable(manu)
    motor = spec("curtain").prop(2, 1)
    check_writable(motor)
    with pytest.raises(SpecValueError):
        check_readable(motor)


def test_action_params(light):
    a = light.action(3, 2)
    assert coerce_action_params(light, a, ["10"]) == (10,)
    with pytest.raises(SpecValueError):
        coerce_action_params(light, a, [])
    with pytest.raises(SpecValueError):
        coerce_action_params(light, a, [99])
    assert coerce_action_params(light, a, [99], clamp=True) == (50,)
    assert coerce_action_params(light, light.action(3, 1), ()) == ()


def test_decode_is_lenient(light, spec):
    assert decode_value(light.prop(2, 1), 1) is True
    assert decode_value(light.prop(2, 2), "40") == 40
    assert decode_value(light.prop(2, 2), "junk") == "junk"
    assert decode_value(spec("ac").prop(4, 1), "21.5") == 21.5
    assert decode_value(light.prop(1, 1), "fake") == "fake"
