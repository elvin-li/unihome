from unihome.core.entities import ActionRef, EventRef, Platform, PropRef, build_entities, ha_unit
from unihome.core.spec import parse_spec


def by_key(ents):
    return {e.key: e for e in ents}


def test_light(spec):
    ents = by_key(build_entities(spec("light")))
    li = ents["light_2"]
    assert li.platform is Platform.LIGHT and li.primary
    assert li.props == {
        "on": PropRef(2, 1), "brightness": PropRef(2, 2), "color_temp": PropRef(2, 3),
        "color": PropRef(2, 4), "mode": PropRef(2, 5),
    }
    assert li.options["color_temp_kelvin"] == (2700, 6500)
    assert li.options["effects"] == ["Day", "Night", "Reading"]
    assert ents["select_3_1"].options["values"] == {0: "Off", 1: "On", 2: "Previous"}
    assert ents["switch_3_2"].platform is Platform.SWITCH
    assert ents["button_3_1"].actions == {"press": ActionRef(3, 1)}
    # action with input is not a button; write-only input prop is not an entity
    assert "button_3_2" not in ents and not any(k.endswith("_3_3") for k in ents)
    # device-information is never exposed
    assert not any(e.siid == 1 for e in ents.values())


def test_plug(spec):
    ents = by_key(build_entities(spec("plug")))
    assert ents["switch_2"].props == {"on": PropRef(2, 1)}
    assert ents["sensor_2_2"].device_class == "temperature" and ents["sensor_2_2"].unit == "°C"
    energy = ents["sensor_3_1"]
    assert energy.device_class == "energy" and energy.options["state_class"] == "total_increasing"
    assert ents["sensor_3_2"].device_class == "power" and ents["sensor_3_2"].unit == "W"
    assert ents["switch_4_1"].platform is Platform.SWITCH
    assert ents["switch_5"].primary


def test_climate_pulls_siblings(spec):
    ents = by_key(build_entities(spec("ac")))
    c = ents["climate_2"]
    assert c.props["current_temperature"] == PropRef(4, 1)
    assert c.props["current_humidity"] == PropRef(4, 2)
    assert c.props["fan_level"] == PropRef(3, 1)
    assert c.props["swing"] == PropRef(3, 2)
    assert c.options["temp_range"] == (16, 31, 0.5)
    assert c.options["hvac_modes"][1] == "Cool"
    assert c.options["fan_modes"] == ["Auto", "Low", "Medium", "High"]
    # claimed props are not duplicated as generic entities
    assert set(ents) == {"climate_2", "switch_5_1"}


def test_cover(spec):
    ents = build_entities(spec("curtain"))
    assert len(ents) == 1
    c = ents[0]
    assert c.platform is Platform.COVER and c.device_class == "curtain"
    assert c.options["motor_values"] == {"stop": 0, "open": 1, "close": 2}
    assert set(c.props) == {"motor", "position", "target_position", "status"}


def test_sensor_device(spec):
    ents = by_key(build_entities(spec("sensor")))
    assert ents["sensor_2_1"].device_class == "temperature"
    assert ents["sensor_2_2"].device_class == "humidity" and ents["sensor_2_2"].unit == "%"
    assert ents["sensor_3_1"].device_class == "battery"
    assert ents["binary_sensor_4_1"].device_class == "door"
    ev = ents["event_5_1"]
    assert ev.platform is Platform.EVENT and ev.events == {"event": EventRef(5, 1)}
    assert ev.options == {"event_type": "click", "arguments": [1]}
    assert "event_5_2" in ents
    assert not any(k.endswith("_5_1") and k.startswith("sensor") for k in ents)


def test_vacuum(spec):
    ents = by_key(build_entities(spec("vacuum")))
    v = ents["vacuum_2"]
    assert v.actions == {"start": ActionRef(2, 1), "stop": ActionRef(2, 2), "dock": ActionRef(3, 1)}
    assert v.props["battery"] == PropRef(3, 1)
    assert v.options["fan_speeds"] == ["Silent", "Standard", "Strong"]
    assert set(ents) == {"vacuum_2", "sensor_3_1"}


def test_overrides(spec):
    overrides = {
        "fake.plug.*": {"exclude": ["s:4", "p:2:2"], "names": {"switch_2": "Socket"}},
        "fake.plug.v1": {"prop_platform": {"3:2": "number"}, "disabled": ["sensor_3_1"],
                         "service_platform": {"physical-controls-locked": None},
                         "options": {"switch_2": {"icon": "mdi:power-socket"}}},
        "other.*": {"exclude": ["s:2"]},
    }
    ents = by_key(build_entities(spec("plug"), "fake.plug.v1", overrides))
    assert ents["switch_2"].name == "Socket" and ents["switch_2"].options["icon"] == "mdi:power-socket"
    assert "switch_4_1" not in ents and "sensor_2_2" not in ents
    assert ents["sensor_3_1"].disabled
    assert ents["number_3_2"].platform is Platform.NUMBER
    # primary disabled -> falls back to a generic switch
    assert "switch_5" not in ents and ents["switch_5_1"].platform is Platform.SWITCH
    # no match -> defaults
    assert "switch_4_1" in by_key(build_entities(spec("plug"), "fake.light.v1", overrides))


def test_primary_rollback_and_number():
    # a "light" service without "on" does not become a light; its props go generic
    s = parse_spec({"type": "urn:a:device:light:1:f:1", "services": [{
        "iid": 2, "type": "urn:a:service:light:1:f:1", "description": "Light",
        "properties": [{"iid": 2, "type": "urn:a:property:brightness:1:f:1", "format": "uint8",
                        "access": ["read", "write"], "value-range": [0, 100, 1]}]}]})
    ents = build_entities(s)
    assert [(e.platform, e.key) for e in ents] == [(Platform.NUMBER, "number_2_2")]
    assert ents[0].options == {"min": 0, "max": 100, "step": 1}


def test_duplicate_services_get_distinct_names():
    def sw(i):
        return {"iid": i, "type": "urn:a:service:switch:1:f:1", "description": "Switch",
                "properties": [{"iid": 1, "type": "urn:a:property:on:1:f:1", "format": "bool",
                                "access": ["read", "write"]}]}
    ents = build_entities(parse_spec({"type": "urn:a:device:switch:1:f:1", "services": [sw(2), sw(3)]}))
    assert [e.name for e in ents] == ["Switch 2", "Switch 3"]


def test_ha_unit():
    assert ha_unit("celsius") == "°C" and ha_unit("percentage") == "%"
    assert ha_unit(None) is None and ha_unit("rpm") == "rpm"
