import asyncio
import time

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub, HubError
from unihome.core.spec import SpecLoader
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind as TK
from unihome.core.values import SpecValueError

FAKE_TOKEN = "00112233445566778899aabbccddeeff"  # obviously fake


class FakeRouter:
    def __init__(self):
        self.store: dict[PropKey, object] = {}
        self.gets: list[list[PropKey]] = []
        self.sets: list[list[PropValue]] = []
        self.actions: list[ActionCall] = []
        self.fail_keys: set[PropKey] = set()

    async def get_props(self, keys):
        keys = list(keys)
        self.gets.append(keys)
        await asyncio.sleep(0)
        return [
            PropValue(key=k, value=self.store.get(k), code=-704 if k in self.fail_keys else 0,
                      source=TK.MIIO_LAN)
            for k in keys
        ]

    async def set_props(self, values):
        values = list(values)
        self.sets.append(values)
        out = []
        for v in values:
            if v.key in self.fail_keys:
                out.append(PropValue(key=v.key, value=v.value, code=-4004))
            else:
                self.store[v.key] = v.value
                out.append(PropValue(key=v.key, value=v.value, code=0, source=TK.MIIO_LAN))
        return out

    async def call_action(self, call):
        self.actions.append(call)
        return {"code": 0, "out": []}


@pytest.fixture
def setup(doc):
    bus = EventBus()
    router = FakeRouter()
    loader = SpecLoader(None)
    loader.add(doc("light"), model="fake.light.v1")
    loader.add(doc("ac"), model="fake.ac.v1")
    hub = Hub(bus, router, spec_loader=loader)
    hub.start()
    yield bus, router, hub
    hub.stop()


def publish_devices(bus, source, *infos):
    bus.publish(topics.DEVICES, (source, list(infos)))


def test_merge_by_did_keeps_best_fields(setup):
    bus, _, hub = setup
    seen = []
    hub.on_device(lambda info, new: seen.append((info.did, new)))
    publish_devices(bus, TK.CLOUD_HTTP, DeviceInfo(did="1", model="fake.light.v1", name="Desk",
                    token=FAKE_TOKEN, ip="10.0.0.9", online=True, extra={"room": "Study"}))
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="", ip="10.0.0.5"))
    publish_devices(bus, TK.CLOUD_HTTP, DeviceInfo(did="1", model="fake.light.v1", ip="10.0.0.9"))
    publish_devices(bus, TK.GATEWAY_ROOT, DeviceInfo(did="2", model="fake.sensor", parent_did="gw1"))
    d = hub.device("1")
    assert d.ip == "10.0.0.5"          # local source outranks cloud
    assert d.token == FAKE_TOKEN       # only cloud had it
    assert d.name == "Desk" and d.model == "fake.light.v1" and d.extra == {"room": "Study"}
    assert d.online is True
    assert hub.sources("1") == {TK.CLOUD_HTTP, TK.MIIO_LAN}
    assert [c.did for c in hub.children("gw1")] == ["2"]
    assert seen[0] == ("1", True) and ("1", False) in seen and ("2", True) in seen
    # third publish changed nothing -> no extra callback
    assert seen.count(("1", False)) == 1
    assert FAKE_TOKEN not in repr(d)


def test_availability_any_source(setup):
    bus, _, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="m"))
    bus.publish(topics.AVAILABILITY, ("1", True, TK.CLOUD_MQTT))
    bus.publish(topics.AVAILABILITY, ("1", False, TK.MIIO_LAN))
    assert hub.device("1").online is True
    bus.publish(topics.AVAILABILITY, ("1", False, TK.CLOUD_MQTT))
    assert hub.device("1").online is False
    bus.publish(topics.AVAILABILITY, ("unknown", True, TK.CLOUD_MQTT))  # ignored
    assert hub.device("unknown") is None


async def test_push_cache_order_and_decode(setup):
    bus, _, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="fake.light.v1"))
    await hub.ensure_spec("1")
    k = PropKey("1", 2, 2)
    t = time.monotonic()
    bus.publish(topics.PROP, PropValue(key=k, value="40", ts=t))
    assert hub.cached(k).value == 40
    bus.publish(topics.PROP, PropValue(key=k, value=10, ts=t - 1))  # stale
    assert hub.cached(k).value == 40
    bus.publish(topics.PROP, PropValue(key=k, value=55, code=-1, ts=t + 1))  # error
    assert hub.cached(k).value == 40
    bus.publish(topics.PROP, PropValue(key=PropKey("1", 2, 1), value=1, ts=t))
    assert hub.state("1") == {(2, 2): 40, (2, 1): True}


async def test_get_uses_router_and_cache(setup):
    bus, router, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="fake.light.v1"))
    k = PropKey("1", 2, 2)
    router.store[k] = 30
    assert await hub.get("1", 2, 2) == 30
    assert len(router.gets) == 1
    assert await hub.get("1", 2, 2, max_age=60) == 30
    assert len(router.gets) == 1  # served from cache
    router.fail_keys.add(k)
    with pytest.raises(HubError):
        await hub.get("1", 2, 2)
    # unreadable prop is rejected before the router
    with pytest.raises(SpecValueError):
        await hub.get("1", 3, 3)


async def test_set_validates_and_updates_cache(setup):
    bus, router, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="fake.light.v1"))
    res = await hub.set_props("1", {(2, 1): "on", (2, 5): "Night", (2, 2): 101}, clamp=True)
    assert [r.code for r in res] == [0, 0, 0]
    assert [v.value for v in router.sets[0]] == [True, 1, 100]
    assert hub.state("1") == {(2, 1): True, (2, 5): 1, (2, 2): 100}
    with pytest.raises(SpecValueError):
        await hub.set("1", 2, 2, 500)
    with pytest.raises(SpecValueError):
        await hub.set("1", 1, 1, "x")       # read-only
    with pytest.raises(SpecValueError):
        await hub.set("1", 9, 9, 1)         # not in spec
    assert len(router.sets) == 1
    router.fail_keys.add(PropKey("1", 2, 1))
    with pytest.raises(HubError):
        await hub.set("1", 2, 1, False)
    assert hub.state("1")[(2, 1)] is True   # failed write did not touch cache


async def test_set_without_spec_passes_through(setup):
    bus, router, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="9", model="no.spec.model"))
    await hub.set("9", 2, 1, "raw")
    assert router.sets[0][0].value == "raw"


async def test_action(setup):
    bus, router, hub = setup
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="fake.light.v1"))
    assert (await hub.action("1", 3, 2, ["5"]))["code"] == 0
    assert router.actions[0] == ActionCall(did="1", siid=3, aiid=2, params=(5,))
    with pytest.raises(SpecValueError):
        await hub.action("1", 3, 2, [])
    with pytest.raises(SpecValueError):
        await hub.action("1", 7, 1)


async def test_entities_and_refresh(setup):
    bus, router, hub = setup
    publish_devices(bus, TK.CLOUD_HTTP, DeviceInfo(did="ac", model="fake.ac.v1"))
    ents = await hub.entities("ac")
    assert {e.key for e in ents} == {"climate_2", "switch_5_1"}
    assert hub.device("ac").urn.endswith("fake-ac1:1")
    router.store[PropKey("ac", 4, 1)] = 22.5
    res = await hub.refresh("ac", concurrency_keys=3)
    assert len(res) == 10 and all(r.code == 0 for r in res)
    assert all(len(g) <= 3 for g in router.gets)
    assert hub.state("ac")[(4, 1)] == 22.5
    assert await hub.entities("nope") == []


async def test_urn_change_drops_spec(setup, doc):
    bus, _, hub = setup
    publish_devices(bus, TK.CLOUD_HTTP, DeviceInfo(did="1", model="fake.light.v1"))
    s1 = await hub.ensure_spec("1")
    hub.specs.add(doc("ac"))
    publish_devices(bus, TK.CLOUD_HTTP, DeviceInfo(did="1", model="fake.light.v1", urn=doc("ac")["type"]))
    s2 = await hub.ensure_spec("1")
    assert s1 is not s2 and s2.urn.name == "air-conditioner"


async def test_stop_unsubscribes(doc):
    bus = EventBus()
    async with Hub(bus, FakeRouter()) as hub:
        publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="1", model="m"))
    publish_devices(bus, TK.MIIO_LAN, DeviceInfo(did="2", model="m"))
    assert set(hub.devices) == {"1"}
