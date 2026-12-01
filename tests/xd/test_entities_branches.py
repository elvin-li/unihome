"""core/entities.py branch coverage: primary rules that give up (and roll back), optional
parts missing, generic platform choices, and the R5 device_tracker rule's guards."""
from __future__ import annotations

from unihome.core.entities import EntityDesc, Platform, build_entities
from unihome.core.spec import parse_spec

V = "fake-x1"


def prop(iid, name, fmt="uint8", access=("read", "write", "notify"), **kw):
    d = {"iid": iid, "type": f"urn:miot-spec-v2:property:{name}:0000{iid:04X}:{V}:1",
         "description": name, "format": fmt, "access": list(access)}
    d.update({k.replace('_', '-'): v for k, v in kw.items()})
    return d


def action(iid, name, ins=()):
    return {"iid": iid, "type": f"urn:miot-spec-v2:action:{name}:0000{iid:04X}:{V}:1",
            "description": name, "in": list(ins), "out": []}


def event(iid, name):
    return {"iid": iid, "type": f"urn:miot-spec-v2:event:{name}:0000{iid:04X}:{V}:1",
            "description": name, "arguments": []}


def svc(iid, name, props=(), actions=(), events=()):
    return {"iid": iid, "type": f"urn:miot-spec-v2:service:{name}:0000{iid:04X}:{V}:1",
            "description": name, "properties": list(props), "actions": list(actions), "events": list(events)}


def build(*services, overrides=None):
    spec = parse_spec({"type": f"urn:miot-spec-v2:device:x:0000A000:{V}:1", "description": "x",
                       "services": list(services)})
    return build_entities(spec, "fake.x", {} if overrides is None else overrides)


def plats(descs):
    return {d.key: d.platform for d in descs}


def test_desc_prop_helper():
    d = EntityDesc(platform=Platform.SENSOR, key="k", name="n", siid=1)
    assert d.prop() is None


def test_primaries_that_give_up_leave_generic_entities():
    descs = build(
        svc(2, "air-conditioner", [prop(1, "fan-level", value_list=[{"value": 1, "description": "Low"}])]),
        svc(3, "fan", [prop(1, "mode", value_list=[{"value": 0, "description": "Auto"}])]),
        svc(4, "curtain", [prop(1, "status", access=("read",))]),
        svc(5, "humidifier", [prop(1, "target-humidity", value_range=[30, 80, 1])]),
        svc(6, "vacuum", [prop(1, "status", access=("read",))]),
        svc(7, "water-heater", [prop(1, "mode", value_list=[{"value": 1, "description": "Eco"}])]),
        svc(8, "arming", [prop(1, "arming-mode", fmt="uint8", value_range=[0, 3, 1])]),
        svc(9, "arming", [prop(1, "arming-mode", value_list=[{"value": 1, "description": "Home"}])]),
    )
    p = plats(descs)
    assert not any(v in (Platform.CLIMATE, Platform.FAN, Platform.COVER, Platform.HUMIDIFIER,
                         Platform.VACUUM, Platform.WATER_HEATER, Platform.ALARM_CONTROL_PANEL)
                   for v in p.values())
    # rolled back properties came back as generic entities
    assert sum(1 for v in p.values() if v in (Platform.SELECT, Platform.NUMBER, Platform.SENSOR)) >= 8


def test_primaries_with_optional_parts_missing():
    descs = build(
        svc(2, "air-conditioner", [prop(1, "on", "bool"), prop(2, "mode", value_list=[{"value": 0, "description": "Cool"}]),
                                   prop(3, "target-temperature", "float", unit="celsius")]),
        svc(3, "fan-control", [prop(1, "fan-level", value_list=[{"value": 1, "description": "L"}]),
                               prop(2, "vertical-swing", "bool")]),
        svc(4, "fan", [prop(1, "on", "bool"), prop(2, "speed-level", "uint8")]),
        svc(5, "humidifier", [prop(1, "on", "bool"), prop(2, "target-humidity", "uint8")]),
        svc(6, "vacuum", [prop(1, "status", access=("read",))], [action(1, "start-sweep")]),
        svc(7, "battery", [prop(1, "battery-level", access=("read",))], [action(1, "start-charge")]),
        svc(8, "water-heater", [prop(1, "on", "bool")]),
        svc(9, "curtain", [prop(1, "motor-control", value_list=[
            {"value": 0, "description": "Pause"}, {"value": 1, "description": "Open"},
            {"value": 2, "description": "Close"}, {"value": 3, "description": "Weird"}])]),
        svc(10, "arming", [prop(1, "arming-mode", value_list=[
            {"value": 0, "description": "Basic Arming"}, {"value": 1, "description": "Away"},
            {"value": 2, "description": "Sleep"}, {"value": 3, "description": "Home"}])]),
    )
    by = {d.platform: d for d in descs if d.primary}
    cl = by[Platform.CLIMATE]
    assert "fan_level" in cl.props and "swing" in cl.props and "temp_range" not in cl.options
    assert "speed_range" not in by[Platform.FAN].options
    assert "humidity_range" not in by[Platform.HUMIDIFIER].options
    assert "dock" in by[Platform.VACUUM].actions and "fan_speeds" not in by[Platform.VACUUM].options
    assert by[Platform.WATER_HEATER].unit == "°C" and "modes" not in by[Platform.WATER_HEATER].options
    assert by[Platform.COVER].options["motor_values"] == {"stop": 0, "open": 1, "close": 2}
    assert by[Platform.ALARM_CONTROL_PANEL].options["arm_states"] == {
        0: "disarmed", 1: "armed_away", 2: "armed_night", 3: "armed_home"}


def test_alarm_without_disarm_is_not_a_panel():
    descs = build(svc(2, "arming", [prop(1, "arming-mode", value_list=[{"value": 1, "description": "Away"}])]))
    assert Platform.ALARM_CONTROL_PANEL not in plats(descs).values()


def test_generic_platform_choices():
    descs = build(svc(2, "misc", [
        prop(1, "status-text", "string", access=("read",), value_list=[{"value": "a", "description": "A"}]),
        prop(2, "note", "string", value_range=[0, 32, 1]),
        prop(3, "wake-time", "uint16", unit="minutes", value_range=[0, 1439, 1]),
        prop(4, "big-time", "uint32", unit="minutes", value_range=[0, 5000, 1]),
        prop(5, "blob", "hex"),
        prop(6, "secret", "hex", access=("write",)),
    ], events=[event(1, "pressed"), event(2, "other")]), overrides={"fake.x": {"exclude": ["e:2:2"]}})
    p = {d.name.split()[-1]: d for d in descs}
    assert p["status-text"].platform is Platform.SENSOR and p["status-text"].device_class == "enum"
    assert p["note"].platform is Platform.TEXT and p["note"].options["max_length"] == 32
    assert p["wake-time"].platform is Platform.TIME
    assert p["big-time"].platform is Platform.NUMBER
    assert p["blob"].platform is Platform.SENSOR
    assert "secret" not in p
    assert [d.key for d in descs if d.platform is Platform.EVENT] == ["event_2_1"]


def test_tracker_guards():
    # longitude missing: no tracker, latitude stays a sensor
    d1 = build(svc(2, "watch", [prop(1, "latitude", "float", access=("read",))]))
    assert Platform.DEVICE_TRACKER not in plats(d1).values()
    # longitude excluded by an override: no tracker either
    d2 = build(svc(2, "watch", [prop(1, "latitude", "float", access=("read",)),
                                prop(2, "longitude", "float", access=("read",))]),
               overrides={"fake.x": {"exclude": ["p:2:2"]}})
    assert Platform.DEVICE_TRACKER not in plats(d2).values()
    # minimal tracker: no accuracy / address roles
    d3 = build(svc(2, "watch", [prop(1, "latitude", "float", access=("read",)),
                                prop(2, "longitude", "float", access=("read",))]))
    t = next(d for d in d3 if d.platform is Platform.DEVICE_TRACKER)
    assert set(t.props) == {"latitude", "longitude"}
