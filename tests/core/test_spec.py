import asyncio
import json

import pytest

from unihome.core.spec import SpecError, SpecLoader, Urn, parse_spec


def test_urn_parse():
    u = Urn.parse("urn:miot-spec-v2:property:on:00000006:fake:1")
    assert (u.namespace, u.kind, u.name, u.value, u.vendor, u.version) == (
        "miot-spec-v2", "property", "on", "00000006", "fake", 1
    )
    bad = Urn.parse("not-a-urn")
    assert bad.name == "not-a-urn" and bad.kind == ""


def test_parse_light(spec):
    s = spec("light")
    assert s.urn.name == "light" and s.urn.vendor == "fake-light1"
    assert set(s.services) == {1, 2, 3}
    light = s.service("light")
    assert light.siid == 2
    on = s.prop(2, 1)
    assert on.name == "on" and on.format == "bool" and on.writable and on.readable and on.notifiable
    br = s.find_prop("light", "brightness")
    assert br.value_range.min == 1 and br.value_range.max == 100 and br.value_range.step == 1
    assert br.unit == "percentage"
    mode = s.prop(2, 5)
    assert mode.list_value("night") == 1 and mode.list_description(2) == "Reading"
    with pytest.raises(KeyError):
        mode.list_value("party")
    act = s.action(3, 2)
    assert act.name == "brightness-up" and act.in_ == (3,)
    assert s.service(3).action("toggle").aiid == 1
    assert s.prop(9, 9) is None and s.action(9, 9) is None and s.event(2, 1) is None


def test_parse_events(spec):
    s = spec("sensor")
    e = s.event(5, 1)
    assert e.name == "click" and e.arguments == (1,)
    assert s.service("button").event("double-click").eiid == 2


def test_parse_errors():
    with pytest.raises(SpecError):
        parse_spec({"type": "x"})
    with pytest.raises(SpecError):
        parse_spec({"services": [{"iid": "abc"}]})
    with pytest.raises(SpecError):
        parse_spec({"services": [{"iid": 2, "properties": [{"iid": 1, "value-range": ["a", 2]}]}]})


def test_unit_none_and_reversed_range():
    s = parse_spec({"type": "urn:a:device:x:1:m:1", "services": [{"iid": 2, "type": "urn:a:service:s:1:m:1",
        "properties": [{"iid": 1, "type": "urn:a:property:p:1:m:1", "format": "int8",
                        "access": ["read"], "unit": "none", "value-range": [10, -10, 1]}]}]})
    p = s.prop(2, 1)
    assert p.unit is None and p.value_range.min == -10 and p.value_range.max == 10


class FakeFetcher:
    def __init__(self, docs, index=None, fail=False, delay=0.0):
        self.docs = docs
        self.index = index or []
        self.fail = fail
        self.delay = delay
        self.calls = []

    async def fetch_instance(self, urn):
        self.calls.append(("instance", urn))
        await asyncio.sleep(self.delay)
        if self.fail:
            raise OSError("offline")
        return self.docs[urn]

    async def fetch_index(self):
        self.calls.append(("index", None))
        if self.fail:
            raise OSError("offline")
        return self.index


async def test_loader_fetch_cache_and_dedup(tmp_path, doc):
    d = doc("light")
    urn = d["type"]
    f = FakeFetcher({urn: d}, delay=0.01)
    loader = SpecLoader(f, tmp_path)
    a, b = await asyncio.gather(loader.get(urn), loader.get(urn))
    assert a is b and a.urn.raw == urn
    assert f.calls == [("instance", urn)]
    files = list((tmp_path / "instances").glob("*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["type"] == urn

    # fresh loader reads from disk, not the fetcher
    f2 = FakeFetcher({}, fail=True)
    s2 = await SpecLoader(f2, tmp_path).get(urn)
    assert s2.prop(2, 1).name == "on" and f2.calls == []


async def test_loader_errors(tmp_path):
    with pytest.raises(SpecError):
        await SpecLoader(None, tmp_path).get("urn:x")
    f = FakeFetcher({}, fail=True)
    loader = SpecLoader(f, tmp_path)
    with pytest.raises(SpecError):
        await loader.get("urn:x")
    # failure is not cached
    f.fail = False
    f.docs["urn:x"] = {"type": "urn:x", "services": []}
    assert (await loader.get("urn:x")).services == {}


async def test_loader_corrupt_cache_refetches(tmp_path, doc):
    d = doc("plug")
    urn = d["type"]
    loader = SpecLoader(FakeFetcher({urn: d}), tmp_path)
    await loader.get(urn)
    path = next((tmp_path / "instances").glob("*.json"))
    path.write_text("{broken")
    f = FakeFetcher({urn: d})
    assert (await SpecLoader(f, tmp_path).get(urn)).service("switch").siid == 2
    assert f.calls == [("instance", urn)]


async def test_loader_by_model_picks_latest_released(tmp_path, doc):
    d = doc("plug")
    old = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:1"
    index = [
        {"model": "fake.plug.v1", "version": 1, "type": old, "status": "released"},
        {"model": "fake.plug.v1", "version": 2, "type": d["type"], "status": "released"},
        {"model": "fake.plug.v1", "version": 3, "type": "urn:dev:3", "status": "debug"},
    ]
    f = FakeFetcher({d["type"]: d}, index=index)
    loader = SpecLoader(f, tmp_path)
    s = await loader.get_by_model("fake.plug.v1")
    assert s.type == d["type"]
    with pytest.raises(SpecError):
        await loader.get_by_model("fake.unknown")
    assert sum(1 for c in f.calls if c[0] == "index") == 1  # index cached in memory

    # index persisted to disk
    f2 = FakeFetcher({}, fail=True)
    assert await SpecLoader(f2, tmp_path).urn_for_model("fake.plug.v1") == d["type"]
    assert f2.calls == []


async def test_loader_stale_index_used_when_offline(tmp_path):
    (tmp_path / "index.json").write_text(json.dumps(
        {"fetched_at": 0, "instances": [{"model": "m.a.b", "version": 1, "type": "urn:dev:1"}]}
    ))
    f = FakeFetcher({}, fail=True)
    assert await SpecLoader(f, tmp_path).urn_for_model("m.a.b") == "urn:dev:1"
    assert ("index", None) in f.calls


async def test_loader_add_and_resolve(doc):
    loader = SpecLoader(None)
    s = loader.add(doc("ac"), model="fake.ac.v1")
    assert loader.cached(s.type) is s
    assert await loader.resolve(None, "fake.ac.v1") is s
    assert await loader.resolve(s.type, None) is s
    with pytest.raises(SpecError):
        await loader.resolve(None, None)


async def test_loader_bundled_market_catalog_offline():
    loader = SpecLoader(None)
    urn = await loader.urn_for_model("yeelink.light.ceiling1")
    assert urn.startswith("urn:miot-spec-v2:device:light:")

