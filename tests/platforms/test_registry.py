from __future__ import annotations

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.platforms import (
    DeviceCatalog,
    DeviceModel,
    DiscoveredHub,
    DiscoveryContext,
    Platform,
    PlatformError,
    PlatformRegistry,
    TransportSpec,
    build_platform_transports,
    default_registry,
)
from unihome.transports.base import Transport


class DummyTransport(Transport):
    kind = TransportKind.CLOUD_HTTP

    def __init__(self, bus, opts):
        super().__init__(bus)
        self.opts = dict(opts)

    async def start(self): ...
    async def stop(self): ...
    async def list_devices(self): return []
    def can_reach(self, did): return False
    async def get_props(self, keys): return []
    async def set_props(self, values): return []
    async def call_action(self, call): return {}


class Disc:
    def __init__(self, name, active, hubs):
        self.name, self.active, self.hubs = name, active, hubs

    async def discover(self, ctx):
        return list(self.hubs)


class Toy(Platform):
    name = "toy"
    title = "Toy"

    def __init__(self, models=None, disc=()):
        self._models = models
        self._disc = disc

    def transports(self):
        return (TransportSpec("net", TransportKind.CLOUD_HTTP,
                              lambda bus, o, p: DummyTransport(bus, o), requires=("host",)),
                TransportSpec("boom", TransportKind.CLOUD_HTTP, self._boom, priority=5))

    def _boom(self, bus, o, p):
        raise RuntimeError("factory failed")

    def catalog(self):
        return DeviceCatalog(self._models if self._models is not None else
                             [DeviceModel("toy.hub.v1", "Toy hub", role="hub", transports=("net",),
                                          aliases=("toy.hub.v1b",), family="H1")])

    def discovery(self):
        return self._disc


def test_register_lookup_and_describe():
    reg = PlatformRegistry()
    reg.register(Toy)
    assert reg.names() == ["toy"]
    p, m = reg.for_model("TOY.HUB.V1B")
    assert p.name == "toy" and m.model == "toy.hub.v1"
    assert reg.for_model("nope") is None
    d = reg.describe()["platforms"][0]
    assert d["transports"][0]["kind"] == "cloud_http"
    with pytest.raises(PlatformError):
        reg.register(Toy())


def test_register_validates_catalog_refs():
    reg = PlatformRegistry()
    with pytest.raises(PlatformError, match="unknown transports"):
        reg.register(Toy(models=[DeviceModel("x", "x", transports=("missing",))]))
    with pytest.raises(PlatformError, match="unknown converter"):
        reg.register(Toy(models=[DeviceModel("x", "x", converter="nope")]))


def test_catalog_duplicate_ids_rejected():
    with pytest.raises(ValueError):
        DeviceCatalog([DeviceModel("a", "a"), DeviceModel("b", "b", aliases=("A",))])


class _EP:
    def __init__(self, name, obj=None, exc=None):
        self.name, self._obj, self._exc = name, obj, exc

    def load(self):
        if self._exc:
            raise self._exc
        return self._obj


def test_entry_points_load_and_isolate_failures():
    reg = PlatformRegistry()
    eps = [_EP("toy", Toy), _EP("broken", exc=ImportError("nope")), _EP("junk", obj=42)]
    loaded = reg.load_entry_points(entry_points=lambda group: eps)
    assert loaded == ["toy"]
    assert set(reg.errors) == {"broken", "junk"}


def test_default_registry_has_aqara_and_skips_duplicate_entry_point():
    from unihome.platforms.aqara import AqaraPlatform
    reg = default_registry(entry_points=lambda group: [_EP("aqara", AqaraPlatform)])
    assert set(reg.names()) == {
        "aqara",
        "broadlink",
        "daikin",
        "gree",
        "haier",
        "homeconnect",
        "hue",
        "midea",
        "shelly",
        "tplink",
        "tuya",
        "wiz",
        "yeelight",
        "zhonghong",
    }
    assert not reg.errors


def test_builtin_bad_ref_reported():
    reg = PlatformRegistry()
    assert reg.load_builtins(["unihome.platforms.nothere:platform"]) == []
    assert "unihome.platforms.nothere:platform" in reg.errors


def test_builder_builds_skips_and_reports():
    reg = PlatformRegistry()
    reg.register(Toy())
    rep = build_platform_transports(reg, {
        "toy": {"transports": {"net": [{"host": "h1"}, {"host": "h2", "priority": 7},
                                       {"enabled": False}, {}],
                               "boom": {}, "ghost": {}}},
        "other": {"transports": {}},
        "off": {"enabled": False},
    }, EventBus())
    assert [b.transport.opts["host"] for b in rep.transports] == ["h1", "h2"]
    assert [b.priority for b in rep.transports] == [80, 7]
    assert any("missing host" in s for s in rep.skipped)
    assert any("disabled" in s for s in rep.skipped)
    assert any("boom" in e and "factory failed" in e for e in rep.errors)
    assert any("ghost" in e for e in rep.errors)
    assert any("other: unknown platform" in e for e in rep.errors)


async def test_platform_discover_merges_and_gates_active():
    h1 = DiscoveredHub("toy", "10.99.0.1", did="d1", transports=("net",), source="a")
    h1b = DiscoveredHub("toy", "10.99.0.1", did="d1", model="toy.hub.v1", transports=("lan",),
                        properties={"x": 1})
    h2 = DiscoveredHub("toy", "10.99.0.2", source="active")
    p = Toy(disc=(Disc("a", False, [h1]), Disc("b", False, [h1b]), Disc("c", True, [h2])))
    hubs = await p.discover(DiscoveryContext())
    assert len(hubs) == 1
    assert hubs[0].transports == ("net", "lan") and hubs[0].model == "toy.hub.v1"
    hubs = await p.discover(DiscoveryContext(allow_active=True))
    assert {h.host for h in hubs} == {"10.99.0.1", "10.99.0.2"}


def test_device_info_repr_has_no_token():
    assert "secret" not in repr(DeviceInfo(did="x", model="m", token="secret"))
