"""P1-3: urn-keyed spec patches (drop / modify / add) loaded at start and on refresh spec,
schema validated, one generated fixture per patched model, applied before customizes."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from unihome.core.customizes.spec_patch import (
    SHIPPED,
    TRANSFORM_KEY,
    SpecPatches,
    apply_transform,
    load_patches,
    urn_base,
    validate,
)
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import DeviceInfo, TransportKind
from unihome.core.values import decode_value

from .conftest import load_doc

SHIPPED_DOC = json.loads(SHIPPED.read_text(encoding="utf-8"))
PATCHES = SHIPPED_DOC["patches"]
DAIKIN = "urn:miot-spec-v2:device:air-conditioner:0000A004:daikin-k5:1"
PLUG_URN = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"


def _doc(**patches) -> dict:
    return {"format": "unihome-spec-patch", "version": 1, "patches": patches}


# ------------------------------------------------------------------ schema


def test_shipped_file_is_valid_and_loads():
    assert validate(SHIPPED_DOC) == []
    p = load_patches()
    assert p.errors == [] and len(p) == len(PATCHES) >= 150
    kinds = {k for e in PATCHES.values() if isinstance(e, dict) for k in e}
    assert {"drop", "modify", "add"} <= kinds
    # no Python expressions travelled with the data
    assert "src_value" not in SHIPPED.read_text(encoding="utf-8")


@pytest.mark.parametrize("entry, needle", [
    ({"drop": ["2.3"]}, "bad drop selector"),
    ({"drop": ["x:1.1"]}, "bad drop selector"),
    ({"modify": {"prop.2.1": {"unit": "W"}}}, "modify key"),
    ({"modify": {"p:2.1": {"colour": "red"}}}, "unknown fields"),
    ({"modify": {"p:2.1": {"format": "uint7"}}}, "unknown format"),
    ({"modify": {"p:2.1": {"access": ["read", "fly"]}}}, "access"),
    ({"modify": {"p:2.1": {"value_range": [5, 1]}}}, "value_range"),
    ({"modify": {"p:2.1": {"transform": {"div": 0}}}}, "transform.div"),
    ({"modify": {"p:2.1": {"transform": {"eval": "src_value"}}}}, "unknown transform"),
    ({"add": [{"iid": "2"}]}, "integer iid"),
    ({"oops": 1}, "unknown keys"),
])
def test_schema_rejects(entry, needle):
    errs = validate(_doc(**{"urn:miot-spec-v2:device:x:0000A000:y:1": entry}))
    assert any(needle in e for e in errs), errs


def test_invalid_user_file_is_skipped_whole(tmp_path):
    good = tmp_path / "good.json"
    bad = tmp_path / "bad.json"
    good.write_text(json.dumps(_doc(**{PLUG_URN: {"drop": ["p:2.2"]}})))
    bad.write_text(json.dumps(_doc(**{PLUG_URN: {"drop": ["nonsense"]}})))
    p = load_patches(good, bad, tmp_path / "missing.json", shipped=False)
    assert p.has(PLUG_URN) and p.patches[PLUG_URN] == {"drop": ["p:2.2"]}
    assert p.errors and all(e.startswith("bad.json") for e in p.errors)


# ------------------------------------------------------------------ one fixture per patched model


def _fixture_for(urn: str) -> dict:
    """Smallest instance document that holds every element the patch names."""
    entries = SpecPatches(PATCHES).entries_for(urn)
    services: dict[int, dict] = {}

    def svc(siid: int) -> dict:
        return services.setdefault(siid, {"iid": siid, "type": f"urn:miot-spec-v2:service:s{siid}:0000780{siid % 10}:fx:1",
                                          "description": f"S{siid}", "properties": [], "actions": [], "events": []})

    kinds = {"p": "properties", "a": "actions", "e": "events"}
    for e in entries:
        for sel in e.get("drop") or ():
            tag, _, rest = sel.partition(":")
            if tag == "s":
                if rest != "*":
                    svc(int(rest))
                continue
            siid, _, iid = rest.partition(".")
            iids = [1, 2] if iid == "*" else [int(iid)]
            for i in iids:
                svc(int(siid))[kinds[tag]].append({"iid": i, "type": f"urn:miot-spec-v2:x:e{i}:00000001:fx:1",
                                                   "description": "x", "format": "uint8", "access": ["read"]})
        for key in (e.get("modify") or {}):
            siid, piid = (int(x) for x in key[2:].split("."))
            props = svc(siid)["properties"]
            if all(p["iid"] != piid for p in props):
                props.append({"iid": piid, "type": f"urn:miot-spec-v2:property:p{piid}:00000001:fx:1",
                              "description": "p", "format": "uint16", "access": ["read", "notify"],
                              "unit": "celsius", "value-range": [0, 1000, 1]})
    return {"type": urn, "description": "fixture", "services": sorted(services.values(), key=lambda s: s["iid"])}


PATCHED = sorted(u for u, e in PATCHES.items() if isinstance(e, dict))
ALIASES = sorted(u for u, e in PATCHES.items() if isinstance(e, str))


@pytest.mark.parametrize("urn", PATCHED)
def test_each_patched_model(urn):
    patches = SpecPatches(PATCHES)
    doc = _fixture_for(urn)
    before = copy.deepcopy(doc)
    out = patches.apply(doc)
    assert doc == before                       # the input (the disk cache copy) stays as fetched
    spec = parse_spec(out)                     # the patched document still parses
    entries = patches.entries_for(urn)
    added = {s["iid"] for e in entries for s in e.get("add") or ()}    # added wins over dropped
    for e in entries:
        for sel in e.get("drop") or ():
            tag, _, rest = sel.partition(":")
            if tag == "s":
                if rest != "*" and int(rest) not in added:
                    assert spec.service(int(rest)) is None, sel
                continue
            siid, _, iid = rest.partition(".")
            if tag == "p" and iid != "*":
                assert spec.prop(int(siid), int(iid)) is None or int(siid) in added, sel
        for key, fields in (e.get("modify") or {}).items():
            siid, piid = (int(x) for x in key[2:].split("."))
            p = spec.prop(siid, piid)
            if p is None:                       # dropped by the same patch
                continue
            if "name" in fields:
                assert p.name == fields["name"]
            if "format" in fields:
                assert p.format == fields["format"]
            if "unit" in fields:
                assert p.unit == fields["unit"]
            if "access" in fields:
                assert set(p.access) == set(fields["access"])
            if "value_range" in fields:
                assert [p.value_range.min, p.value_range.max] == [float(x) for x in fields["value_range"][:2]]
            if "value_list" in fields:
                assert [i.value for i in p.value_list] == [x["value"] for x in fields["value_list"]]
            if "transform" in fields:
                assert p.transform == fields["transform"]
        for sd in e.get("add") or ():
            s = spec.service(sd["iid"])
            assert s is not None
            for pd in sd.get("properties") or ():
                assert spec.prop(sd["iid"], pd["iid"]) is not None


@pytest.mark.parametrize("urn", ALIASES)
def test_each_alias_reaches_a_patch(urn):
    assert SpecPatches(PATCHES).entries_for(urn), urn


def test_version_less_key_matches_every_version_and_exact_key_wins():
    base = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1"
    p = SpecPatches({base: {"modify": {"p:2.2": {"unit": "W"}}},
                     PLUG_URN: {"modify": {"p:2.2": {"unit": "kW"}}}})
    assert urn_base(PLUG_URN) == base
    spec = parse_spec(p.apply(load_doc("plug")))
    assert spec.prop(2, 2).unit == "kW"
    other = load_doc("plug")
    other["type"] = base + ":7"
    assert parse_spec(p.apply(other)).prop(2, 2).unit == "W"


# ------------------------------------------------------------------ transforms


@pytest.mark.parametrize("t, raw, want", [
    ({"div": 100, "round": 2}, 1234, 12.34),
    ({"div": 10, "round": 1}, "215", 21.5),
    ({"mul": -1, "add": 100}, 30, 70),
    ({"mul": 0.83, "round": 0}, 100, 83),
    ({"mul": 6, "div": 1000000, "round": 2}, 1500000, 9.0),
    ({"map": {"COOL": 0, "HEAT": 4}}, "HEAT", 4),
    ({"map": {"LOW": 0}}, "HIGH", "HIGH"),
    ({"not_equal": 1}, 1, False),
    ({"div": 100}, "junk", "junk"),
])
def test_transform(t, raw, want):
    assert apply_transform(t, raw) == want


def test_daikin_value_fix_reaches_decoded_state():
    doc = {"type": DAIKIN, "description": "AC", "services": [{
        "iid": 2, "type": "urn:miot-spec-v2:service:air-conditioner:00007802:daikin-k5:1", "description": "AC",
        "properties": [{"iid": 2, "type": "urn:miot-spec-v2:property:mode:00000008:daikin-k5:1",
                        "description": "Mode", "format": "uint8", "access": ["read", "write", "notify"],
                        "value-list": [{"value": 0, "description": "Cool"}, {"value": 4, "description": "Heat"}]}]}]}
    spec = parse_spec(load_patches().apply(doc))
    p = spec.prop(2, 2)
    assert p.format == "string" and p.transform["map"]["HEAT"] == 4
    assert decode_value(p, "HEAT") == 4 and decode_value(p, "COOL") == 0
    assert TRANSFORM_KEY not in json.dumps(doc)        # input untouched


# ------------------------------------------------------------------ loader: start and refresh


class Fetcher:
    def __init__(self, docs: dict) -> None:
        self.docs = docs
        self.calls = 0

    async def fetch_instance(self, urn):
        self.calls += 1
        return copy.deepcopy(self.docs[urn])

    async def fetch_index(self):
        return []


async def test_loader_patches_fetched_and_cached_documents(tmp_path):
    user = tmp_path / "unihome_spec_patches.json"
    user.write_text(json.dumps(_doc(**{PLUG_URN: {"drop": ["p:2.2"]}})))
    loader = SpecLoader(Fetcher({PLUG_URN: load_doc("plug")}), tmp_path / "cache",
                        patches=load_patches(user))
    spec = await loader.get(PLUG_URN)
    assert spec.prop(2, 2) is None and spec.prop(2, 1) is not None
    cached = json.loads(next((tmp_path / "cache" / "instances").glob("*.json")).read_text())
    assert any(p["iid"] == 2 for s in cached["services"] if s["iid"] == 2 for p in s["properties"])

    # the user edits the file: new patches re-parse from the disk cache without a fetch
    user.write_text(json.dumps(_doc(**{PLUG_URN: {"modify": {"p:2.2": {"unit": "kelvin"}}}})))
    loader.set_patches(load_patches(user))
    spec = await loader.get(PLUG_URN)
    assert spec.prop(2, 2).unit == "kelvin" and loader._fetcher.calls == 1


async def test_refresh_spec_rereads_patch_file(hass, harness, tmp_path):
    from .conftest import plug_info

    user = tmp_path / "unihome_spec_patches.json"
    loader = SpecLoader(Fetcher({PLUG_URN: load_doc("plug")}), None, patches=load_patches(user))
    loader.patch_paths = (str(user),)
    harness.spec_loader = loader
    harness.add(TransportKind.XIAOMIHUB, [plug_info()], state={("1002", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    before = {d.key for d in rt.manager.descs["1002"]}

    def uses_2_2(descs):
        return any((r.siid, r.piid) == (2, 2) for d in descs for r in d.props.values())

    assert uses_2_2(rt.manager.descs["1002"])

    user.write_text(json.dumps(_doc(**{PLUG_URN: {"drop": ["p:2.2"]}})))
    res = await rt.async_refresh_spec(["1002"])
    await hass.async_block_till_done()
    assert res["failed"] == []
    spec = rt.hub.spec_for("1002")
    assert spec.prop(2, 2) is None
    after = {d.key for d in rt.manager.descs["1002"]}
    assert not uses_2_2(rt.manager.descs["1002"]) and after < before                      # the dropped property lost its entity


def test_patches_run_before_customizes():
    """Patching happens at parse time, so the customizes entity builder only ever sees the
    patched spec: a property a patch drops cannot come back as an entity."""
    from unihome.core.customizes import build_entities_for_model

    p = SpecPatches({PLUG_URN: {"drop": ["p:2.2"]}})
    spec = parse_spec(p.apply(load_doc("plug")))
    keys = [d.key for d in build_entities_for_model(spec, "fake.plug.v1")]
    plain = [d.key for d in build_entities_for_model(parse_spec(load_doc("plug")), "fake.plug.v1")]
    assert len(keys) < len(plain)
