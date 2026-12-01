"""Fuzz/property tests for the spec patches loader: schema validation, file loading, applying a
patch to a spec document and the value transforms. A bad patch file is skipped as a whole with
its errors kept, never raised; a valid patch never breaks a spec document."""
from __future__ import annotations

import copy
import json
import math

from hypothesis import given
from hypothesis import strategies as st

from unihome.core import spec as S
from unihome.core.customizes import spec_patch as SP

from .strategies import json_values
from .test_spec_fuzz import _DOCS, _mutated, mutations

URN = "urn:miot-spec-v2:device:light:0000A001:fake-light1:1"
selectors = st.one_of(st.sampled_from(["s:1", "s:*", "p:2.3", "p:2.*", "e:2.1", "a:3.*", "p:*.1"]),
                      st.text(max_size=8), json_values)
formats = st.one_of(st.sampled_from(sorted(SP._FORMATS)), json_values)
numbers = st.one_of(st.integers(-5, 500), st.floats(allow_nan=True, allow_infinity=True), json_values)
transforms = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    k: numbers for k in ("mul", "div", "add", "round")}),
    st.fixed_dictionaries({"map": st.dictionaries(st.text(max_size=3), json_values, max_size=3)}),
    st.fixed_dictionaries({"not_equal": json_values}))
fields = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "name": st.one_of(st.sampled_from(["brightness", "ac-mode", "Bad Name"]), json_values),
    "format": formats,
    "access": st.one_of(json_values, st.lists(st.sampled_from(["read", "write", "notify", "x"]), max_size=3)),
    "unit": json_values,
    "value_range": st.one_of(json_values, st.lists(numbers, min_size=2, max_size=3)),
    "value_list": st.one_of(json_values, st.lists(st.one_of(json_values, st.fixed_dictionaries(
        {"value": json_values, "description": st.text(max_size=4)})), max_size=3)),
    "icon": json_values, "transform": transforms}))
sd_docs = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "iid": st.one_of(st.integers(0, 9), json_values), "type": st.one_of(st.just("urn:x:service:y:1"), json_values),
    "properties": st.one_of(json_values, st.lists(st.one_of(json_values, st.fixed_dictionaries({}, optional={
        "iid": st.one_of(st.integers(0, 9), json_values), "type": st.one_of(st.just("urn:x:property:z:1"), json_values),
        "format": json_values})), max_size=3)),
    "actions": json_values, "events": json_values}))
entries = st.one_of(json_values, st.text(max_size=30), st.sampled_from([URN, SP.urn_base(URN)]), st.fixed_dictionaries({}, optional={
    "drop": st.one_of(json_values, st.lists(selectors, max_size=4)),
    "modify": st.one_of(json_values, st.dictionaries(
        st.one_of(st.sampled_from(["p:2.1", "p:2.2", "p:2.3", "p:9.9"]), st.text(max_size=6)), fields, max_size=3)),
    "add": st.one_of(json_values, st.lists(sd_docs, max_size=3)), "note": json_values,
    "extra": json_values}))
patch_maps = st.dictionaries(st.one_of(st.just(SP.urn_base(URN)), st.just(URN), st.text(max_size=12)),
                             entries, max_size=4)
documents = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "format": st.one_of(st.just(SP.FORMAT_TAG), json_values), "version": st.one_of(st.just(1), json_values),
    "patches": st.one_of(patch_maps, json_values)}))


@given(documents)
def test_validate_never_raises(doc):
    errs = SP.validate(doc)
    assert isinstance(errs, list) and all(isinstance(e, str) for e in errs)


def _apply_ok(patches, doc):
    out = patches.apply(doc)
    if isinstance(doc, dict) and isinstance(out, dict):
        try:
            S.parse_spec(out)
        except S.SpecError:
            pass
    return out


@given(documents, st.sampled_from(range(len(_DOCS))), mutations)
def test_valid_documents_apply_cleanly(doc, i, picks):
    if SP.validate(doc):
        return
    # the loader only accepts a document that validates; whatever it holds must apply safely
    patches = SP.SpecPatches(doc["patches"])
    base = _mutated(_DOCS[i], picks)
    base["type"] = URN
    before = copy.deepcopy(base)
    _apply_ok(patches, base)
    assert base == before                          # the input document is never changed
    patches.has(URN), patches.entries_for("x"), len(patches)    # noqa: B018


@given(patch_maps, st.sampled_from(range(len(_DOCS))), mutations)
def test_apply_with_unvalidated_patches_never_raises_spec_loader(patch_map, i, picks):
    # a SpecPatches can be built straight from a dict (tests, set_patches); the loader must still
    # never lose the device's spec because of it
    base = _mutated(_DOCS[i], picks)
    base["type"] = URN
    loader = S.SpecLoader(None, patches=SP.SpecPatches(patch_map))
    try:
        loader.add(base)
    except S.SpecError:
        pass


@given(st.one_of(transforms, st.none()), json_values)
def test_apply_transform_never_raises(t, value):
    SP.apply_transform(t if isinstance(t, dict) or t is None else {"mul": t}, value)


@given(st.fixed_dictionaries({}, optional={"mul": numbers, "div": numbers, "add": numbers, "round": numbers}),
       st.one_of(st.integers(-(1 << 70), 1 << 70), st.floats(allow_nan=True, allow_infinity=True), st.text(max_size=5)))
def test_arithmetic_transform_returns_number_or_input(t, v):
    out = SP.apply_transform(t, v)
    assert out is v or isinstance(out, (int, float)) or out == v or (isinstance(out, float) and math.isnan(out))


@given(st.binary(max_size=200))
def test_load_patches_from_file_bytes(tmp_path_factory, raw):
    d = _shared_dir(tmp_path_factory)
    f = d / "raw.json"
    f.write_bytes(raw)
    got = SP.load_patches(f, d / "missing.json", d, shipped=False)
    assert isinstance(got, SP.SpecPatches) and len(got) >= 0
    assert all(isinstance(e, str) for e in got.errors)


_SHIPPED_CACHE: SP.SpecPatches | None = None
_SHARED_DIR = None


def _shared_dir(tmp_path_factory):
    global _SHARED_DIR
    if _SHARED_DIR is None:
        _SHARED_DIR = tmp_path_factory.mktemp("patch")
    return _SHARED_DIR


@given(documents)
def test_load_patches_from_json_files(tmp_path_factory, doc):
    global _SHIPPED_CACHE
    if _SHIPPED_CACHE is None:
        _SHIPPED_CACHE = SP.load_patches()
    d = _shared_dir(tmp_path_factory)
    f = d / "p.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    got = SP.load_patches(f, shipped=False)
    if SP.validate(doc):
        assert got.errors and len(got.errors) <= 20
    else:
        assert not got.errors
    for urn in list(got.patches)[:5]:
        got.entries_for(urn)


def test_apply_transform_rejects_sequence_amplification_and_huge_round(tmp_path):
    # Regression for the ~100 GB fuzz OOM: int * str / int * list must never execute,
    # and extreme round digits or oversized patch files must be rejected safely.
    big = 1 << 40
    assert SP.apply_transform({"mul": "a"}, big) == big
    assert SP.apply_transform({"mul": [1]}, big) == big
    assert SP.apply_transform({"div": "a"}, big) == big
    assert SP.apply_transform({"add": "x"}, big) == big
    assert SP.apply_transform({"mul": True}, big) == big
    assert SP.apply_transform({"round": 10**12}, 1.5) == 1.5
    assert SP.apply_transform({"round": -10**12}, 1.5) == 1.5
    assert SP.apply_transform({"round": True}, 1.5) == 1.5
    assert SP.apply_transform({"map": [1, 2]}, 1) == 1
    assert SP.apply_transform({"map": {"1": "one"}}, [1]) == [1]
    assert SP.validate({"format": SP.FORMAT_TAG, "version": 1, "patches": {
        URN: {"modify": {"p:2.1": {"transform": {"round": 100}}}}}})
    # oversized file skipped without reading into memory
    big_file = tmp_path / "huge.json"
    with big_file.open("wb") as fh:
        fh.seek(SP.MAX_PATCH_BYTES + 1)
        fh.write(b"\x00")
    got = SP.load_patches(big_file, shipped=False)
    assert len(got) == 0 and got.errors


VALID = {"drop": ["p:2.3", "s:3", "e:2.*", "a:3.1"],
         "modify": {"p:2.1": {"name": "power", "unit": None, "transform": {"mul": 2, "round": 1}},
                    "p:2.2": {"value_range": [0, 100, 1], "access": ["read"], "icon": "mdi:x"},
                    "p:2.5": {"value_list": [{"value": 1, "description": "A"}], "format": "uint8"}},
         "add": [{"iid": 2, "type": "urn:x:service:light:1", "properties": [
                     {"iid": 20, "type": "urn:x:property:extra:1", "format": "bool"}]},
                 {"iid": 9, "type": "urn:x:service:y:1"}]}


def test_valid_patch_fixture_validates():
    assert SP.validate({"format": SP.FORMAT_TAG, "version": 1, "patches": {URN: VALID}}) == []


@given(st.sampled_from(range(len(_DOCS))), mutations)
def test_apply_valid_patch_to_garbage_documents(i, picks):
    # regression: a spec document with a non-object service/property raised AttributeError
    base = _mutated(_DOCS[i], picks)
    base["type"] = URN
    before = copy.deepcopy(base)
    out = SP.SpecPatches({URN: VALID}).apply(base)
    assert base == before and isinstance(out, dict)


@given(json_values)
def test_apply_to_arbitrary_values(value):
    patches = SP.SpecPatches({URN: VALID})
    out = patches.apply(value)
    if not isinstance(value, dict):
        assert out is value
    out = patches.apply({"type": URN, "services": value})
    assert isinstance(out, dict)


@given(patch_maps, st.sampled_from(range(len(_DOCS))), mutations)
def test_apply_never_raises_even_for_unvalidated_patches(patch_map, i, picks):
    base = _mutated(_DOCS[i], picks)
    base["type"] = URN
    out = SP.SpecPatches(patch_map).apply(base)
    assert isinstance(out, dict)
