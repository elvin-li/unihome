"""P1-6: energy and units. Precision from the spec step, W/kW/Wh/kWh spellings normalised,
every energy-capable fixture model gets an energy sensor with state_class total_increasing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from unihome.core.entities import Platform, build_entities, ha_unit, step_precision
from unihome.core.spec import parse_spec
from unihome.core.types import TransportKind

from .conftest import light_info, plug_info

TESTS = Path(__file__).parents[1]
ENERGY_PROPS = {"power-consumption", "electric-quantity"}


def fixture_specs():
    out = []
    for path in sorted(TESTS.glob("*/fixtures/*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            spec = parse_spec(doc)
        except Exception:
            continue
        out.append(pytest.param(spec, id=f"{path.parent.parent.name}/{path.stem}"))
    return out


def _spec(unit, step=0.01, name="power-consumption", fmt="float"):
    return parse_spec({"type": "urn:miot-spec-v2:device:outlet:0000A002:x:1", "services": [
        {"iid": 2, "type": "urn:miot-spec-v2:service:switch:00000002:x:1", "description": "Switch",
         "properties": [{"iid": 1, "type": "urn:miot-spec-v2:property:on:00000001:x:1", "description": "On",
                         "format": "bool", "access": ["read", "write", "notify"]}]},
        {"iid": 3, "type": "urn:miot-spec-v2:service:power-consumption:0000780E:x:1",
         "description": "Power Consumption", "properties": [
             {"iid": 1, "type": f"urn:miot-spec-v2:property:{name}:00000001:x:1", "description": "Energy",
              "format": fmt, "access": ["read", "notify"], **({"unit": unit} if unit is not None else {}),
              "value-range": [0, 100000, step]}]}]})


@pytest.mark.parametrize("raw,want", [("w", "W"), ("W", "W"), ("watt", "W"), ("kw", "kW"), ("kilowatt", "kW"),
                                      ("wh", "Wh"), ("Wh", "Wh"), ("kwh", "kWh"), ("KWH", "kWh"),
                                      ("kWh", "kWh"), ("mWh", "mWh")])
def test_unit_spellings(raw, want):
    assert ha_unit(raw) == want


@pytest.mark.parametrize("step,want", [(1, 0), (0.1, 1), (0.01, 2), (0.001, 3), (None, None), (0.5, 1)])
def test_step_precision(step, want):
    assert step_precision(step) == want


@pytest.mark.parametrize("unit,want", [(None, "kWh"), ("none", "kWh"), ("kwh", "kWh"), ("Wh", "Wh"), ("wh", "Wh")])
def test_energy_sensor_unit_and_class(unit, want):
    ents = {e.key: e for e in build_entities(_spec(unit), "")}
    e = ents["sensor_3_1"]
    assert e.device_class == "energy" and e.unit == want
    assert e.options["state_class"] == "total_increasing" and e.options["precision"] == 2


def test_power_without_unit_is_watt_measurement():
    e = {x.key: x for x in build_entities(_spec(None, step=1, name="electric-power"), "")}["sensor_3_1"]
    assert e.device_class == "power" and e.unit == "W"
    assert e.options["state_class"] == "measurement" and e.options["precision"] == 0


@pytest.mark.parametrize("spec", fixture_specs())
def test_every_energy_capable_fixture_has_an_energy_sensor(spec):
    energy = [p for p in spec.iter_props() if p.name in ENERGY_PROPS and p.is_numeric and p.readable]
    if not energy:
        pytest.skip("no energy property")
    ents = build_entities(spec, "")
    for p in energy:
        hits = [e for e in ents if e.platform is Platform.SENSOR and (e.props.get("value") or None)
                and (e.props["value"].siid, e.props["value"].piid) == (p.siid, p.piid)]
        assert hits, f"{p.siid}.{p.piid} has no sensor"
        e = hits[0]
        assert e.device_class == "energy" and e.unit in {"Wh", "kWh", "mWh"}
        assert e.options["state_class"] == "total_increasing"


async def test_ha_sensor_gets_display_precision(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    ents = harness.entities(entry)
    energy = ents["1002_sensor_3_1"]
    assert energy.device_class == "energy" and energy.state_class == "total_increasing"
    assert energy.native_unit_of_measurement in {"kWh", "Wh"}
    temp = ents["1002_sensor_2_2"]
    assert temp.suggested_display_precision == 1        # step 0.1 in the fixture


@pytest.mark.parametrize("raw,want", [("KW", "kW"), ("kW", "kW"), ("watt-hour", "Wh"), ("KWh", "kWh"),
                                      ("kilowatt-hour", "kWh"), ("mwh", "mWh"), ("MWh", "MWh"),
                                      ("Watt", "W"), ("celsius", "°C")])
def test_unit_spellings_any_case(raw, want):
    assert ha_unit(raw) == want
