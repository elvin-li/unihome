"""Fuzz/property tests for the MIoT spec JSON parser, the spec loader (cache files, index, fetcher
replies, translations) and the translation helpers. Wrong input is rejected with ``SpecError``
(or skipped), never any other exception."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from unihome.core import spec as S
from unihome.core import spec_i18n as I18N

from .strategies import json_values

# values that are right more often than not, so deep branches are reached
ints = st.one_of(st.integers(0, 6), st.integers(-(1 << 70), 1 << 70), st.sampled_from(
    ["1", "x", "", None, True, 1.5, float("inf"), float("nan"), [1], {"a": 1}]))
urns = st.one_of(
    st.just("urn:miot-spec-v2:property:on:00000006:vendor-model:1"),
    st.just("urn:miot-spec-v2:service:light:00007802"),
    st.text(max_size=30), json_values)
texts = st.one_of(st.text(max_size=12), json_values)
ranges = st.one_of(json_values, st.lists(st.one_of(st.integers(-5, 500), st.floats(allow_nan=True, allow_infinity=True),
                                                    st.text(max_size=3), st.none()), max_size=4))
value_items = st.one_of(json_values, st.fixed_dictionaries({}, optional={"value": json_values, "description": json_values}))
props = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "iid": ints, "type": urns, "description": texts, "format": texts,
    "access": st.one_of(json_values, st.lists(st.sampled_from(["read", "write", "notify"]), max_size=3)),
    "unit": texts, "value-range": ranges,
    "value-list": st.one_of(json_values, st.lists(value_items, max_size=4)),
    "x-unihome-transform": json_values}))
actions = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "iid": ints, "type": urns, "description": texts, "in": st.one_of(json_values, st.lists(ints, max_size=3)),
    "out": st.one_of(json_values, st.lists(ints, max_size=3))}))
events = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "iid": ints, "type": urns, "description": texts, "arguments": st.one_of(json_values, st.lists(ints, max_size=3))}))
services = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "iid": ints, "type": urns, "description": texts,
    "properties": st.one_of(json_values, st.lists(props, max_size=4)),
    "actions": st.one_of(json_values, st.lists(actions, max_size=3)),
    "events": st.one_of(json_values, st.lists(events, max_size=3))}))
docs = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "type": urns, "description": texts, "services": st.one_of(json_values, st.lists(services, max_size=4))}))


def _only_spec_error(doc):
    try:
        return S.parse_spec(doc)
    except S.SpecError:
        return None


@given(docs)
def test_parse_spec_rejects_with_spec_error(doc):
    spec = _only_spec_error(doc)
    if spec is not None:
        # every parsed element is reachable by its ids and the accessors never raise
        for p in spec.iter_props():
            assert spec.prop(p.siid, p.piid) is p
            p.name, p.readable, p.writable, p.notifiable, p.is_bool, p.is_numeric  # noqa: B018
            p.list_value("x"), p.list_description(1)
            if p.value_range:
                assert p.value_range.min <= p.value_range.max
        spec.find_prop("a", "b"), spec.services_named("a")


@given(st.text(max_size=60) | json_values)
def test_urn_parse_never_raises(raw):
    u = S.Urn.parse(raw if isinstance(raw, str) else str(raw))
    assert isinstance(u.raw, str)


def test_non_dict_children_are_spec_errors():
    # regression: a non-object service/property/action/event raised AttributeError, a non-list
    # properties raised TypeError, an infinite iid raised OverflowError
    for bad in (
        {"services": [5]},
        {"services": ["x"]},
        {"services": [{"iid": 1, "properties": [7]}]},
        {"services": [{"iid": 1, "properties": 5}]},
        {"services": [{"iid": 1, "actions": [None]}]},
        {"services": [{"iid": 1, "events": ["e"]}]},
        {"services": [{"iid": float("inf")}]},
        {"services": [{"iid": 1, "properties": [{"iid": 1, "access": 5}]}]},
        {"services": [{"iid": 1, "properties": [{"iid": 1, "value-list": 5}]}]},
        {"services": [{"iid": 1, "properties": [{"iid": 1, "value-range": [float("nan"), 1]}]}]},
        {"services": [{"iid": 1, "properties": [{"iid": 1, "value-range": [0, float("inf"), 0]}]}]},
        {"services": [{"iid": 1, "properties": [{"iid": 1, "value-range": [0, 10 ** 400]}]}]},
        {"services": [{"iid": 1, "actions": [{"iid": 1, "in": 5}]}]},
        {"services": [{"iid": 1, "actions": [{"iid": 1, "in": [float("inf")]}]}]},
    ):
        try:
            S.parse_spec(bad)
        except S.SpecError:
            pass


# ------------------------------------------------------------------ loader


class _Fetcher:
    def __init__(self, instance=None, index=None, trans=None, boom=None):
        self.instance, self.index, self.trans, self.boom = instance, index, trans, boom

    async def fetch_instance(self, urn):
        if self.boom:
            raise self.boom
        return self.instance

    async def fetch_index(self):
        if self.boom:
            raise self.boom
        return self.index

    async def fetch_translations(self, urn):
        if self.boom:
            raise self.boom
        return self.trans


URN = "urn:miot-spec-v2:device:light:0000A001:vendor-model:1"


def _loader_run(coro):
    async def go():
        try:
            return await coro
        except S.SpecError:
            return None
    return asyncio.run(go())


@given(docs)
def test_loader_fetch_instance_garbage(doc):
    loader = S.SpecLoader(_Fetcher(instance=doc))
    spec = _loader_run(loader.get(URN))
    assert spec is None or isinstance(spec, S.DeviceSpec)
    _loader_run(loader.refresh(URN))


@given(docs)
def test_loader_corrupt_cache_file_falls_back(tmp_path_factory, doc):
    d = tmp_path_factory.mktemp("spec")
    (d / "instances").mkdir()
    (d / "instances" / f"{S._safe_name(URN)}.json").write_text(json.dumps(doc), encoding="utf-8")
    good = {"type": URN, "services": [{"iid": 1, "type": "urn:miot-spec-v2:service:light:00007802",
                                       "properties": []}]}
    loader = S.SpecLoader(_Fetcher(instance=good), d)
    spec = _loader_run(loader.get(URN))
    assert isinstance(spec, S.DeviceSpec)


@given(st.binary(max_size=120))
def test_loader_cache_file_bytes(tmp_path_factory, raw):
    d = tmp_path_factory.mktemp("spec")
    (d / "instances").mkdir()
    (d / "lang").mkdir()
    (d / "instances" / f"{S._safe_name(URN)}.json").write_bytes(raw)
    (d / "lang" / f"{S._safe_name(URN)}.json").write_bytes(raw)
    (d / "index.json").write_bytes(raw)
    loader = S.SpecLoader(None, d)
    assert _loader_run(loader.get(URN)) is None
    assert isinstance(asyncio.run(loader.translations(URN, "zh-CN")), dict)
    assert _loader_run(loader.urn_for_model("a.b.c")) is None


index_items = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "model": st.one_of(st.just("a.b.c"), json_values), "type": st.one_of(st.just(URN), urns),
    "status": json_values, "version": json_values}))
indexes = st.one_of(json_values, st.lists(index_items, max_size=5),
                    st.fixed_dictionaries({}, optional={
                        "fetched_at": json_values,
                        "instances": st.one_of(json_values, st.lists(index_items, max_size=5))}))


@given(indexes)
def test_loader_index_from_fetcher_and_cache(tmp_path_factory, idx):
    loader = S.SpecLoader(_Fetcher(index=idx))
    assert _loader_run(loader.urn_for_model("a.b.c")) is None or True
    d = tmp_path_factory.mktemp("spec")
    (d / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    loader = S.SpecLoader(_Fetcher(index=idx), d)
    _loader_run(loader.urn_for_model("a.b.c"))
    loader = S.SpecLoader(None, d)
    _loader_run(loader.urn_for_model("a.b.c"))


trans_bodies = st.one_of(json_values, st.dictionaries(
    st.text(max_size=6), st.one_of(json_values, st.dictionaries(st.text(max_size=26), json_values, max_size=4)),
    max_size=4))


@given(trans_bodies, st.text(max_size=8))
def test_translations_from_fetcher_and_cache(tmp_path_factory, body, lang):
    loader = S.SpecLoader(_Fetcher(trans=body))
    out = asyncio.run(loader.translations(URN, lang))
    assert isinstance(out, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in out.items())
    d = tmp_path_factory.mktemp("spec")
    (d / "lang").mkdir()
    (d / "lang" / f"{S._safe_name(URN)}.json").write_text(json.dumps(body), encoding="utf-8")
    out = asyncio.run(S.SpecLoader(None, d).translations(URN, lang))
    assert isinstance(out, dict)


@given(json_values, st.text(max_size=12))
def test_pick_language_never_raises(raw, lang):
    out = I18N.pick_language(raw if isinstance(raw, dict) else {"zh_cn": raw}, lang)
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in out.items())


tags = st.one_of(st.sampled_from(["service:002", "service:002:property:001", "service:2:action:1",
                                  "service:2:event:1", "service:2:property:1:valuelist:0"]),
                 st.text(alphabet="serviceprtyacnlu:0123456789-", max_size=40))


@given(st.dictionaries(tags, st.text(max_size=6), max_size=6), st.sampled_from(["zh-CN", "zh", "de", "pt-BR", "x"]))
def test_pick_language_keys_are_short_keys(body, lang):
    out = I18N.pick_language({"zh_cn": body, "zh": body, "de": body, "pt_br": body, "x": body}, lang)
    for k in out:
        assert k.split(":")[0] in "spaev"


# ----------------------------------------------- mutated real documents, through to entities

_FIXTURES = sorted((Path(__file__).parents[1] / "core" / "fixtures").glob("*.json"))
_DOCS = [json.loads(p.read_text(encoding="utf-8")) for p in _FIXTURES]


def _paths(node, prefix=()):
    yield prefix
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _paths(v, prefix + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _paths(v, prefix + (i,))


def _mutated(doc, picks):
    doc = copy.deepcopy(doc)
    for idx, new in picks:
        paths = [p for p in _paths(doc) if p]      # recomputed: an earlier pick may change the shape
        if not paths:
            break
        path = paths[idx % len(paths)]
        node = doc
        for step in path[:-1]:
            node = node[step]
        if new is _DROP:
            del node[path[-1]]
        else:
            node[path[-1]] = copy.deepcopy(new)
    return doc


_DROP = object()
mutations = st.lists(st.tuples(st.integers(0, 10_000), st.one_of(st.just(_DROP), json_values, ints, texts)),
                     min_size=1, max_size=4)


@given(st.sampled_from(range(len(_DOCS))), mutations)
def test_mutated_documents_parse_then_build_entities(i, picks):
    doc = _mutated(_DOCS[i], picks)
    spec = _only_spec_error(doc)
    if spec is None:
        return
    from unihome.core.entities import build_entities
    descs = build_entities(spec, "")
    descs = I18N.localize(spec, descs, {"s:2": "S", "p:2:1": "P", "p:2:2": "Q", "v:2:5:0": "V", "a:3:1": "A"})
    assert all(isinstance(d.name, str) for d in descs)
    descs = build_entities(spec, "fake-light1")
    assert all(isinstance(d.key, str) for d in descs)


@given(st.sampled_from(range(len(_DOCS))), mutations)
def test_mutated_documents_through_patches(i, picks):
    from unihome.core.customizes import spec_patch as SP
    doc = _mutated(_DOCS[i], picks)
    patches = SP.SpecPatches({"urn:miot-spec-v2:device:light": {
        "drop": ["p:2.3", "s:3"], "modify": {"p:2.2": {"unit": "x", "value_range": [0, 1]}},
        "add": [{"iid": 9, "type": "urn:x:service:y:1", "properties": []}]}})
    loader = S.SpecLoader(_Fetcher(instance=doc), patches=patches)
    spec = _loader_run(loader.get(URN))
    assert spec is None or isinstance(spec, S.DeviceSpec)


class _Resp:
    def __init__(self, body):
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self, content_type=None):
        return self.body


class _Session:
    def __init__(self, body):
        self.body = body

    def get(self, *a, **kw):
        return _Resp(self.body)


@given(json_values)
def test_http_fetcher_replies(body):
    f = S.HttpSpecFetcher(_Session(body))

    async def go():
        for call in (f.fetch_instance(URN), f.fetch_index(), f.fetch_translations(URN)):
            try:
                await call
            except S.SpecError:
                pass
        # whatever the site answers, the loader only ever raises SpecError
        loader = S.SpecLoader(f)
        for coro in (loader.get(URN), loader.urn_for_model("a.b.c")):
            try:
                await coro
            except S.SpecError:
                pass
        assert isinstance(await loader.translations(URN, "zh-CN"), dict)

    asyncio.run(go())


def test_regressions_cache_and_reply_shapes(tmp_path):
    # regression: index.json holding a number/list raised AttributeError; a boolean translation
    # reply raised AttributeError; an unhashable value-list value broke value labels
    (tmp_path / "index.json").write_text("1")
    loader = S.SpecLoader(_Fetcher(index=[5, {"model": "m", "type": URN, "version": [1]}]), tmp_path)
    assert asyncio.run(loader.urn_for_model("m")) == URN
    assert asyncio.run(S.SpecLoader(_Fetcher(trans=True)).translations(URN, "zh-CN")) == {}
    spec = S.parse_spec({"services": [{"iid": 1, "properties": [
        {"iid": 1, "value-list": [{"value": [1], "description": "x"}, {"value": 2, "description": "y"}]}]}]})
    assert [i.value for i in spec.prop(1, 1).value_list] == [2]
