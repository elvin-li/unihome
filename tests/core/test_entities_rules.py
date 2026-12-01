"""R2 spec rules: customizes wiring, new platforms, classes/units, vendor elements hidden."""
from __future__ import annotations

from unihome.core import entities as E
from unihome.core.entities import Platform, build_entities, sensor_class
from unihome.core.spec import parse_spec

NS = "miot-spec-v2"


def prop(iid, name, fmt="uint8", access=("read",), unit=None, rng=None, vlist=None, ns=NS, desc=None):
    d = {"iid": iid, "type": f"urn:{ns}:property:{name}:0000{iid:04d}:fake:1",
         "description": desc or name.replace("-", " ").title(), "format": fmt, "access": list(access)}
    if unit:
        d["unit"] = unit
    if rng:
        d["value-range"] = list(rng)
    if vlist:
        d["value-list"] = [{"value": v, "description": t} for v, t in vlist]
    return d


def svc(iid, name, props=(), actions=(), events=(), ns=NS):
    return {"iid": iid, "type": f"urn:{ns}:service:{name}:0000{iid:04d}:fake:1",
            "description": name.replace("-", " ").title(), "properties": list(props),
            "actions": list(actions), "events": list(events)}


def dev(*services, kind="outlet"):
    return parse_spec({"type": f"urn:{NS}:device:{kind}:00000001:fake-x:1", "services": list(services)})


def keyed(ents):
    return {e.key: e for e in ents}


# ---------------------------------------------------------------- customizes

def test_hub_default_call_applies_customizes():
    s = dev(svc(2, "switch", [prop(1, "on", "bool", ("read", "write", "notify"))]),
            svc(4, "indicator-light", [prop(1, "on", "bool", ("read", "write"))]))
    plain = keyed(build_entities(s, "fake.plug.v1", {}))
    custom = keyed(build_entities(s, "fake.plug.v1"))
    assert "switch_4_1" in plain and "light_4" not in plain
    # shipped miot data turns an indicator light into a light entity
    assert "light_4" in custom


def test_customizes_can_be_disabled_and_hand_overrides_win(monkeypatch):
    s = dev(svc(2, "switch", [prop(1, "on", "bool", ("read", "write"))]),
            svc(4, "indicator-light", [prop(1, "on", "bool", ("read", "write"))]))
    assert "light_4" not in keyed(build_entities(s, "fake.plug.v1", customizes=False))
    monkeypatch.setitem(E.MODEL_OVERRIDES, "fake.plug.v1", {"exclude": ["s:4"]})
    ents = keyed(build_entities(s, "fake.plug.v1"))
    assert "light_4" not in ents and "switch_4_1" not in ents


def test_broken_customizes_fall_back_to_spec_rules(monkeypatch):
    import unihome.core.customizes.apply as apply

    def boom(*a, **k):
        raise RuntimeError("bad data")

    monkeypatch.setattr(apply, "build_entities_for_model", boom)
    s = dev(svc(2, "switch", [prop(1, "on", "bool", ("read", "write"))]))
    assert "switch_2" in keyed(build_entities(s, "fake.plug.v1"))


# ---------------------------------------------------------------- new platforms

def test_water_heater_primary():
    s = dev(svc(2, "water-heater", [
        prop(1, "on", "bool", ("read", "write")),
        prop(2, "target-temperature", "uint8", ("read", "write"), "celsius", (30, 75, 1)),
        prop(3, "temperature", "uint8", ("read", "notify"), "celsius", (0, 100, 1)),
        prop(4, "mode", "uint8", ("read", "write"), vlist=[(0, "Normal"), (1, "Eco")]),
    ]), kind="water-heater")
    wh = keyed(build_entities(s))["water_heater_2"]
    assert wh.platform is Platform.WATER_HEATER and wh.primary
    assert set(wh.props) == {"on", "target_temperature", "current_temperature", "mode"}
    assert wh.options["temp_range"] == (30, 75, 1) and wh.options["modes"] == ["Normal", "Eco"]
    assert wh.unit == "°C"


def test_alarm_control_panel_from_arming_mode():
    s = dev(svc(3, "arming", [prop(1, "arming-mode", "uint8", ("read", "write", "notify"), vlist=[
        (0, "basic arming"), (1, "home arming"), (2, "away arming"), (3, "sleep arming")])]),
        kind="gateway")
    acp = keyed(build_entities(s))["alarm_control_panel_3"]
    assert acp.platform is Platform.ALARM_CONTROL_PANEL
    assert acp.options["arm_states"] == {0: "disarmed", 1: "armed_home", 2: "armed_away", 3: "armed_night"}


def test_arming_without_disarm_state_falls_back_to_select():
    s = dev(svc(3, "arming", [prop(1, "arming-mode", "uint8", ("read", "write"),
                                   vlist=[(1, "home"), (2, "away")])]))
    ents = keyed(build_entities(s))
    assert "alarm_control_panel_3" not in ents and ents["select_3_1"].platform is Platform.SELECT


def test_text_and_time_entities():
    s = dev(svc(2, "screen", [
        prop(1, "display-text", "string", ("read", "write")),
        prop(2, "start-time", "string", ("read", "write")),
        prop(3, "end-time", "uint16", ("read", "write"), "minutes", (0, 1439, 1)),
        prop(4, "status-text", "string", ("read",)),
    ]))
    ents = keyed(build_entities(s))
    assert ents["text_2_1"].platform is Platform.TEXT
    assert ents["time_2_2"].options["time_format"] == "hhmm"
    assert ents["time_2_3"].options["time_format"] == "minutes"
    assert ents["sensor_2_4"].platform is Platform.SENSOR


def test_notify_for_string_input_actions_only():
    s = dev(svc(5, "intelligent-speaker", [
        prop(1, "text-content", "string", ("write",)),
        prop(2, "silent-execution", "bool", ("write",)),
    ], actions=[
        {"iid": 1, "type": f"urn:{NS}:action:play-text:00000001:fake:1", "description": "Play Text",
         "in": [1], "out": []},
        {"iid": 2, "type": f"urn:{NS}:action:execute-text-directive:00000002:fake:1",
         "description": "Execute", "in": [1, 2], "out": []},
        {"iid": 3, "type": f"urn:{NS}:action:wake-up:00000003:fake:1", "description": "Wake Up",
         "in": [], "out": []},
    ]), kind="speaker")
    ents = keyed(build_entities(s))
    n = ents["notify_5_1"]
    assert n.platform is Platform.NOTIFY and n.actions["notify"].aiid == 1 and n.options["inputs"] == [1]
    assert "notify_5_2" not in ents          # mixed input: service call only
    assert ents["button_5_3"].platform is Platform.BUTTON
    assert not any(k.startswith(("text_5_", "switch_5_")) for k in ents)   # inputs are not entities


# ---------------------------------------------------------------- classes, units

def test_sensor_classes_units_and_state_classes():
    s = dev(svc(3, "environment", [
        prop(1, "pm1-density", "uint16", unit="μg/m3", rng=(0, 1000, 1)),
        prop(2, "co-density", "float", unit="ppm", rng=(0, 1000, 0.1)),
        prop(3, "signal-strength", "int8", unit="dBm", rng=(-127, 0, 1)),
        prop(4, "electric-quantity", "float", unit="kWh", rng=(0, 99999, 0.01)),
        prop(5, "temperature", "float", unit="percentage", rng=(0, 100, 1)),   # unit disagrees
    ]), svc(4, "sensor", [prop(1, "door-state", "bool", ("read", "notify")),
                          prop(2, "fault", "bool", ("read",))]))
    ents = keyed(build_entities(s))
    assert ents["sensor_3_1"].device_class == "pm1" and ents["sensor_3_1"].unit == "µg/m³"
    assert ents["sensor_3_2"].device_class == "carbon_monoxide"
    assert ents["sensor_3_3"].device_class == "signal_strength"
    assert ents["sensor_3_4"].device_class == "energy"
    assert ents["sensor_3_4"].options["state_class"] == "total_increasing"
    assert ents["sensor_3_5"].device_class is None
    assert ents["sensor_3_1"].options["state_class"] == "measurement"
    assert ents["binary_sensor_4_1"].device_class == "door"
    assert ents["binary_sensor_4_2"].device_class == "problem"


def test_sensor_class_unit_check():
    assert sensor_class("temperature", "°C") == "temperature"
    assert sensor_class("temperature", None) == "temperature"
    assert sensor_class("temperature", "%") is None
    assert sensor_class("unknown-thing", "%") is None


# ---------------------------------------------------------------- vendor elements

def test_vendor_elements_start_disabled():
    s = dev(svc(2, "switch", [prop(1, "on", "bool", ("read", "write")),
                              prop(9, "debug-level", "uint8", ("read", "write"), rng=(0, 9, 1), ns="xiaomi-spec")]),
            svc(7, "private", [prop(1, "counter", "uint32", rng=(0, 9999, 1))], actions=[
                {"iid": 1, "type": "urn:xiaomi-spec:action:reset:00000001:fake:1", "description": "Reset",
                 "in": [], "out": []}], ns="vendor-spec"))
    ents = keyed(build_entities(s))
    assert ents["switch_2"].disabled is False
    assert ents["number_2_9"].disabled is True
    assert ents["sensor_7_1"].disabled is True and ents["button_7_1"].disabled is True
    shown = keyed(build_entities(s, hide_non_standard=False))
    assert not shown["number_2_9"].disabled and not shown["sensor_7_1"].disabled
