"""build_entities_for_model / resolve_overrides with user customizes on invented specs."""
from tests.entities import specs
from unihome.core.customizes import Report, build_entities_for_model, load_customizes, resolve_overrides
from unihome.core.customizes.names import match_actions, match_props
from unihome.core.entities import Platform


def by_key(ents):
    return {e.key: e for e in ents}


def test_empty_model_equals_core_builder():
    from unihome.core.entities import build_entities
    s = specs.generic()
    assert [e.key for e in build_entities_for_model(s, "")] == [e.key for e in build_entities(s, "")]


def test_user_forces_platforms_and_reports():
    s = specs.generic()
    rep = Report(model="")
    ents = build_entities_for_model(
        s, "acme.gadget.v1",
        user={"acme.gadget.v1": {
            "sensor_properties": "voltage,level",
            "switch_properties": "flag",
            "number_properties": "level, nonexistent_thing",
        }},
        report=rep,
    )
    plat = {e.key: e.platform for e in ents}
    assert plat["sensor_2_3"] is Platform.SENSOR
    assert plat["switch_2_4"] is Platform.SWITCH
    assert plat["number_2_2"] is Platform.NUMBER
    assert rep.matched and len(rep.forced) >= 4


def test_exclude_property_and_entity_options():
    s = specs.generic()
    ents = build_entities_for_model(
        s, "acme.gadget.v1",
        user={
            "acme.gadget.v1": {"sensor_properties": "voltage,secret_counter", "exclude_miot_properties": "secret_counter"},
            "acme.gadget.v1:voltage": {"unit_of_measurement": "V", "device_class": "voltage", "value_ratio": 0.001},
        },
    )
    keys = by_key(ents)
    assert "sensor_2_5" not in keys
    v = keys["sensor_2_3"]
    assert v.unit == "V" and v.device_class == "voltage" and v.options["value_ratio"] == 0.001


def test_glob_user_key_and_entity_category():
    s = specs.generic()
    ents = build_entities_for_model(
        s, "acme.gadget.v1",
        user={"acme.gadget.*": {"sensor_properties": "level", "diagnostic_entities": "level"}},
    )
    e = by_key(ents)["sensor_2_2"]
    assert e.options.get("entity_category") == "diagnostic"


def test_button_actions_added_once():
    s = specs.generic()
    ents = build_entities_for_model(s, "acme.gadget.v1", user={"acme.gadget.v1": {"button_actions": "reset,reset"}})
    resets = [e for e in ents if e.platform is Platform.BUTTON and e.actions["press"].aiid == 1]
    assert len(resets) == 1  # the core builder already makes it; the customization adds no duplicate


def test_resolve_overrides_keyed_by_model():
    s = specs.generic()
    ov, rep = resolve_overrides(s, "acme.gadget.v1", load_customizes({"acme.gadget.v1": {"exclude_miot_properties": "level"}}))
    assert "acme.gadget.v1" in ov and "p:2:2" in ov["acme.gadget.v1"]["exclude"]
    assert rep.excluded == ["p:2:2"]


def test_unknown_names_do_not_raise():
    s = specs.generic()
    rep = Report(model="")
    build_entities_for_model(s, "acme.gadget.v1", user={"acme.gadget.v1": {"sensor_properties": "no_such_prop"}}, report=rep)
    assert any("no_such_prop" in u for u in rep.unmatched)


def test_shipped_data_does_not_break_any_fixture(fixture_spec):
    cz = load_customizes()
    models = cz.known_models()
    assert len(models) > 300
    for name in ("ac", "curtain", "light", "plug", "sensor", "vacuum"):
        s = fixture_spec(name)
        for model in models[::25]:  # sample across the table
            ents = build_entities_for_model(s, model, customizes=cz)
            assert len({e.key for e in ents}) == len(ents)


def test_shipped_model_option_applies():
    # zhimi.airpurifier.za2 carries light brightness options; must resolve without error on a plain light spec
    s = specs.generic()
    rep = Report(model="")
    build_entities_for_model(s, "zhimi.airpurifier.za2", report=rep)
    assert rep.matched


def test_name_matching_forms():
    s = specs.generic()
    assert [p.piid for p in match_props(s, ["gadget.level"])] == [2]
    assert [p.piid for p in match_props(s, ["gadget-2.level-2"])] == [2]
    assert {(p.siid, p.piid) for p in match_props(s, ["*_level"])} == {(2, 6), (3, 1)}
    assert [a.aiid for a in match_actions(s, ["calibrate"])] == [2]
