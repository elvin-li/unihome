"""P1-3 branch coverage: every schema error, merge/alias edge, transform guard and loader path."""
from __future__ import annotations

import json

import pytest

from unihome.core.customizes import spec_patch as sp
from unihome.core.customizes.spec_patch import SpecPatches, apply_transform, load_patches, validate

U = "urn:miot-spec-v2:device:x:0000A000:y:1"


def doc(**patches):
    return {"format": "unihome-spec-patch", "version": 1, "patches": patches}


def one(entry):
    return validate(doc(**{U: entry}))


def test_document_level_errors():
    assert validate([]) == ["document is not an object"]
    errs = validate({"format": "x", "version": 2, "patches": []})
    assert any("format must" in e for e in errs) and any("version must" in e for e in errs)
    assert errs[-1] == "patches must be an object"
    assert validate(doc(**{"nope": {}})) == ["'nope': key is not an urn"]
    assert validate(doc(**{U: U})) == [f"{U}: alias must name another urn"]
    assert validate(doc(**{U: "x"})) == [f"{U}: alias must name another urn"]
    assert validate(doc(**{U: 5})) == [f"{U}: entry must be an object or an alias urn"]
    assert validate(doc(**{U: "urn:miot-spec-v2:device:z:0:z:1"})) == []      # alias to an unknown urn is allowed


@pytest.mark.parametrize("entry, needle", [
    ({"drop": [5]}, "bad drop selector"),
    ({"modify": ["p:2.1"]}, "modify must be an object"),
    ({"modify": {"p:2.1": {}}}, "non-empty object"),
    ({"modify": {"p:2.1": "x"}}, "non-empty object"),
    ({"modify": {"p:2.1": {"name": "Has Space"}}}, "lower-case spec name"),
    ({"modify": {"p:2.1": {"unit": 5}}}, "unit must be text or null"),
    ({"modify": {"p:2.1": {"value_range": [1, "2"]}}}, "value_range"),
    ({"modify": {"p:2.1": {"value_range": [1]}}}, "value_range"),
    ({"modify": {"p:2.1": {"value_list": []}}}, "value_list"),
    ({"modify": {"p:2.1": {"value_list": [{"value": 1}]}}}, "value_list"),
    ({"modify": {"p:2.1": {"transform": {}}}}, "non-empty object"),
    ({"modify": {"p:2.1": {"transform": "div"}}}, "non-empty object"),
    ({"modify": {"p:2.1": {"transform": {"map": {}}}}}, "transform.map"),
    ({"modify": {"p:2.1": {"transform": {"round": 1.5}}}}, "transform.round"),
    ({"modify": {"p:2.1": {"transform": {"mul": float("nan")}}}}, "transform.mul"),
    ({"modify": {"p:2.1": {"transform": {"add": True}}}}, "transform.add"),
    ({"add": {"iid": 2}}, "add must be a list"),
    ({"add": [{"iid": 2, "type": "t", "properties": [{"iid": "1"}]}]}, "properties[0]"),
])
def test_entry_errors(entry, needle):
    errs = one(entry)
    assert any(needle in e for e in errs), errs


def test_valid_shapes_pass():
    assert one({"note": "x", "drop": ["s:*", "p:2.*", "e:3.1", "a:4.2"],
                "modify": {"p:2.1": {"unit": None, "value_range": [0, 10], "icon": "mdi:x",
                                     "transform": {"not_equal": 1}, "access": ["read"]}},
                "add": [{"iid": 9, "type": "t"}]}) == []


def test_alias_chain_loop_and_depth():
    a, b = U, "urn:miot-spec-v2:device:x:0000A000:y:2"
    p = SpecPatches({a: b, b: a})                 # loop: nothing applies, no hang
    assert p.entries_for(a) == []
    chain = {f"urn:x:{i}": f"urn:x:{i + 1}" for i in range(10)}
    chain["urn:x:10"] = {"drop": ["s:2"]}
    assert SpecPatches(chain).entries_for("urn:x:0") == []      # deeper than 5 hops
    assert SpecPatches({"urn:x:1": "urn:x:2"}).entries_for("urn:x:1") == []   # dangling alias


def test_apply_passthrough_and_merge():
    p = SpecPatches({U: {"add": [{"iid": 2, "type": "s", "properties": [{"iid": 1, "type": "new"}],
                                  "actions": []}],
                         "modify": {"p:2.1": {"name": "on"}, "p:7.7": {"unit": "W"}, "x:1": {}}}})
    assert p.apply("not a doc") == "not a doc"
    other = {"type": "urn:other", "services": []}
    assert p.apply(other) is other
    out = p.apply({"type": U, "services": [
        "junk", {"iid": 2, "type": "s", "properties": [{"iid": 1, "type": "old"}, {"iid": 3, "type": "keep"}]}]})
    props = out["services"][0]["properties"]
    assert [d["iid"] for d in props] == [1, 3]
    assert props[0]["type"] == "urn:miot-spec-v2:property:on:00000000"    # short type -> rebuilt urn
    assert len(out["services"]) == 1


def test_drop_ignores_unknown_selectors_and_empty_lists():
    services = [{"iid": 2, "properties": [], "actions": [{"iid": 1}]}]
    assert sp._drop(services, ["garbage"]) is services
    assert sp._drop(services, ["a:2.1"])[0]["actions"] == []


def test_modify_value_list_and_range_replace_each_other():
    pd = {"iid": 1, "type": "urn:miot-spec-v2:property:mode:0:x:1", "value-range": [0, 1, 1], "unit": "W"}
    services = [{"iid": 2, "properties": [pd]}]
    sp._modify(services, {"p:2.1": {"value_list": [{"value": 1, "description": "A"}], "unit": None,
                                    "format": "uint8", "icon": "mdi:a"}})
    assert "value-range" not in pd and "unit" not in pd and pd["format"] == "uint8" and pd[sp.ICON_KEY] == "mdi:a"
    sp._modify(services, {"p:2.1": {"value_range": [0, 5]}})
    assert "value-list" not in pd and pd["value-range"] == [0, 5]
    sp._modify(services, {})


@pytest.mark.parametrize("t, raw, want", [
    (None, 5, 5), ({"div": 10}, None, None), ({"map": {"1": "a"}}, 1, "a"),
    ({"add": 1}, True, 2.0), ({"round": 0}, 2.6, 3), ({"div": 0}, 3, 3), ({"mul": 2}, [1], [1]),
])
def test_transform_guards(t, raw, want):
    assert apply_transform(t, raw) == want


def test_loader_skips_unreadable_and_keeps_order(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(doc(**{U: {"drop": ["s:2"]}})))
    b.write_text(json.dumps(doc(**{U: {"drop": ["s:3"]}})))
    p = load_patches(None, bad, a, b, shipped=False)
    assert p.patches[U] == {"drop": ["s:3"]}                    # later file wins
    assert p.errors == ["bad.json: unreadable (JSONDecodeError)"]
    assert len(load_patches(shipped=False)) == 0 and not SpecPatches().has(U)


def test_loader_survives_a_broken_patch_object(caplog):
    from unihome.core.spec import SpecLoader

    from .conftest import load_doc

    class Broken:
        def apply(self, doc):
            raise RuntimeError("bad patch")

    loader = SpecLoader(None, None, patches=Broken())
    spec = loader.add(load_doc("plug"))
    assert spec.prop(2, 1) is not None and "spec patch for" in caplog.text


def test_transform_on_spec_property_survives_decode():
    from unihome.core.spec import parse_spec
    from unihome.core.values import decode_value

    d = {"type": U, "services": [{"iid": 2, "type": "s", "properties": [
        {"iid": 1, "type": "urn:miot-spec-v2:property:t:0:x:1", "format": "uint16", "access": ["read"],
         sp.TRANSFORM_KEY: {"div": 10, "round": 1}},
        {"iid": 2, "type": "urn:miot-spec-v2:property:t:0:x:1", "format": "uint16", "access": ["read"],
         sp.TRANSFORM_KEY: "not a dict"}]}]}
    spec = parse_spec(d)
    assert decode_value(spec.prop(2, 1), "215") == 21.5
    assert spec.prop(2, 2).transform is None and decode_value(spec.prop(2, 2), 7) == 7
