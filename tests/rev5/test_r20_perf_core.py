"""R20 Lane 1 tests: TransportRouter order cache invalidation, local-first invariant,
Hub push/merge fast paths, and SpecLoader/Urn/normalization caching.
"""
from __future__ import annotations

import time

from tests.router.fakes import FakeTransport
from unihome.core.bus import AVAILABILITY, PROP, EventBus
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, Urn, _norm, _safe_name, parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind as K
from unihome.router import BreakerState, RouterConfig, TransportRouter
from unihome.transports.base import TransportError


class _PushFake(FakeTransport):
    def __init__(self, kind: K, bus: EventBus, **kw) -> None:
        super().__init__(kind, bus, **kw)
        self.channel: str | None = None
        self._push_on = True

    @property
    def supports_push(self) -> bool:
        return self._push_on


def _seed(router: TransportRouter, t: FakeTransport, did: str, ms: float, n: int = 5) -> None:
    sname = router.stats_name(t)
    ps_dev = router._stats(sname, did)
    for _ in range(n):
        ps_dev.add_latency(ms)
    for op in ("read", "write", "action"):
        ps = router._ostats(sname, did, op)
        for _ in range(n):
            ps.add_latency(ms)


def test_router_order_cache_hits_and_invalidates_across_transitions() -> None:
    bus = EventBus()
    now = [1000.0]
    cfg = RouterConfig(
        min_samples=2,
        demote_min_attempts=2,
        demote_fail_rate=0.5,
        failure_memory=30.0,
        push_fresh_s=60.0,
        breaker_failures=2,
        breaker_cooldown=10.0,
        faster_ratio=2.0,
    )
    xh = _PushFake(K.XIAOMIHUB, bus, reach=["d1"])
    miio = _PushFake(K.MIIO_LAN, bus, reach=["d1"])
    miio._push_on = False
    cloud = _PushFake(K.CLOUD_HTTP, bus, reach=["d1"])
    r = TransportRouter([cloud, miio, xh], bus, config=cfg, clock=lambda: now[0])

    # Warm cache via candidates(); repeated call hits exact cached tuple without rebuild
    assert r.candidates("d1", "read") == [xh, miio, cloud]
    entry1 = r._order_cache[("d1", "read")]
    assert r.candidates("d1", "read") == [xh, miio, cloud]
    assert r._order_cache[("d1", "read")] is entry1

    # 1) Pin & unpin invalidate immediately
    r.pin("d1", "cloud_http")
    assert r.candidates("d1", "read") == [cloud, xh, miio]
    assert r._order_cache[("d1", "read")] is not entry1
    r.pin("d1", None)
    assert r.candidates("d1", "read") == [xh, miio, cloud]

    # 2) Circuit open -> cooldown -> half-open -> availability online -> closed
    r._breaker(xh, "d1").force_open()
    assert r.candidates("d1", "read") == [miio, cloud, xh]
    now[0] += 10.0
    assert r._breaker(xh, "d1").state is BreakerState.HALF_OPEN
    assert r.candidates("d1", "read") == [xh, miio, cloud]

    bus.publish(AVAILABILITY, ("d1", False, K.XIAOMIHUB))
    assert r.candidates("d1", "read") == [miio, cloud, xh]
    bus.publish(AVAILABILITY, ("d1", True, K.XIAOMIHUB))
    assert r.candidates("d1", "read") == [xh, miio, cloud]

    # 3) Health RTT & channel change invalidate cleanly
    miio.health.rtt_ms_ewma = 2.0
    xh.health.rtt_ms_ewma = 50.0
    assert r.candidates("d1", "read") == [miio, xh, cloud]
    xh.health.rtt_ms_ewma = None
    miio.health.rtt_ms_ewma = None
    _seed(r, xh, "d1", 40.0, n=5)
    _seed(r, miio, "d1", 5.0, n=5)
    assert r.candidates("d1", "read") == [miio, xh, cloud]
    xh.channel = "link-unix"
    assert r.stats_name(xh) == "xiaomihub@link-unix"
    assert r.candidates("d1", "read") == [xh, miio, cloud]  # new channel unmeasured, priority wins
    xh.channel = None

    # 4) Latency seeding within safe bounds hits cache; crossing faster_ratio rebuilds
    assert r.candidates("d1", "read") == [miio, xh, cloud]
    entry_fast = r._order_cache[("d1", "read")]
    # Small jitter on miio (6 ms < 40/2 = 20 ms) keeps cached entry intact
    r._ostats(r.stats_name(miio), "d1", "read").add_latency(6.0)
    assert r.candidates("d1", "read") == [miio, xh, cloud]
    assert r._order_cache[("d1", "read")] is entry_fast

    # 5) Demotion & failure_memory expiry invalidate cleanly
    miio_op = r._ostats(r.stats_name(miio), "d1", "read")
    miio_op.add_outcome(False, now[0])
    miio_op.add_outcome(False, now[0])
    assert r.candidates("d1", "read") == [xh, cloud, miio]
    now[0] += 31.0
    assert r.candidates("d1", "read") == [miio, xh, cloud]

    # 6) Dynamic reachability change invalidates cleanly
    miio.reach.remove("d1")
    assert r.candidates("d1", "read") == [xh, cloud]
    miio.reach.add("d1")
    assert r.candidates("d1", "read") == [miio, xh, cloud]

    # 7) Push freshness & push_fresh_s expiry invalidate cleanly
    bus.publish(PROP, PropValue(PropKey("d1", 2, 1), True, ts=now[0], source=K.XIAOMIHUB))
    assert r.candidates("d1", "read") == [xh, miio, cloud]  # fresh push promotes xh
    now[0] += 61.0
    # After push_fresh_s expires, cache rebuilds cleanly and miio reclaims fastest local
    assert r.candidates("d1", "read") == [miio, xh, cloud]
    assert [r.name_of(t) for t in r.candidates("d1", "read")] == r.explain("d1")["ops"]["read"]["order"]

    # 8) path_summary remains consistent with explain/candidates
    p50, is_open = r.path_summary(xh, "d1")
    assert p50 == 40.0 and is_open is False

    # 9) forget_device cleans cache entries
    r.forget_device("d1")
    assert ("d1", "read") not in r._order_cache


def test_router_local_first_invariant_holds_with_warm_cache() -> None:
    bus = EventBus()
    now = [500.0]
    cfg = RouterConfig(min_samples=2, faster_ratio=2.0, push_fresh_s=60.0)
    local = _PushFake(K.MIIO_LAN, bus, reach=["d1"])
    local._push_on = False
    cloud = _PushFake(K.CLOUD_HTTP, bus, reach=["d1"])
    r = TransportRouter([cloud, local], bus, config=cfg, clock=lambda: now[0])

    _seed(r, local, "d1", 200.0, n=5)
    _seed(r, cloud, "d1", 5.0, n=5)
    r.set_priority(cloud, 1)
    bus.publish(PROP, PropValue(PropKey("d1", 2, 1), 1, ts=now[0], source=K.CLOUD_HTTP))

    for op in ("read", "write", "action"):
        assert r.candidates("d1", op) == [local, cloud]
        # Repeat call hits cache and preserves local-first
        assert r.candidates("d1", op) == [local, cloud]
    assert r.explain("d1")["badge"] == "local"

    # Only when local circuit opens does cloud move ahead
    r._breaker(local, "d1").force_open()
    assert r.candidates("d1", "read") == [cloud, local]
    assert r.explain("d1")["badge"] == "cloud"


async def test_router_route_steady_state_and_failover() -> None:
    bus = EventBus()
    cfg = RouterConfig(breaker_failures=2, hedge_reads=False, explore_every=0)
    t1 = FakeTransport(K.XIAOMIHUB, bus, reach=["d1"])
    t2 = FakeTransport(K.CLOUD_HTTP, bus, reach=["d1"])
    r = TransportRouter([t1, t2], bus, config=cfg)

    for _ in range(3):
        r._reads.clear()
        (pv,) = await r.get_props([PropKey("d1", 2, 1)])
        assert pv.source is K.XIAOMIHUB
    assert ("d1", "read") in r._order_cache

    t1.fail = TransportError("down")
    for _ in range(2):
        r._reads.clear()
        (pv,) = await r.get_props([PropKey("d1", 2, 1)])
        assert pv.source is K.CLOUD_HTTP
    assert r._breaker(t1, "d1").state is BreakerState.OPEN
    assert r.candidates("d1", "read") == [t2, t1]


async def test_hub_fast_paths_push_merge_and_ble_bridge() -> None:
    class _DummyRouter:
        def __init__(self) -> None:
            self.writes: list[list[PropValue]] = []

        async def get_props(self, keys):
            return [PropValue(key=k, value=55, code=0, source=K.XIAOMIHUB) for k in keys]

        async def set_props(self, values):
            vals = list(values)
            self.writes.append(vals)
            return [PropValue(key=v.key, value=v.value, code=0, source=K.MIIO_LAN) for v in vals]

        async def call_action(self, call):
            return {"code": 0}

    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:sensor:0000A001:fake-s:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:environment:0000780A:fake-s:1",
            "properties": [
                {"iid": 1, "type": "urn:miot-spec-v2:property:temperature:00000020:fake-s:1",
                 "format": "float", "access": ["read", "notify"]},
                {"iid": 2, "type": "urn:miot-spec-v2:property:brightness:0000000D:fake-s:1",
                 "format": "uint8", "access": ["read", "write", "notify"], "value-range": [0, 100, 1]},
            ],
        }],
    })
    loader = SpecLoader(None)
    loader.add(spec, model="fake.sensor.v1")
    bus = EventBus()
    router = _DummyRouter()
    hub = Hub(bus, router, spec_loader=loader)
    hub.start()
    try:
        changes: list[tuple[str, bool]] = []
        hub.on_device(lambda info, is_new: changes.append((info.did, is_new)))
        hub.merge_devices(K.CLOUD_HTTP, [
            DeviceInfo(did="s1", model="fake.sensor.v1", name="Sensor", ip="10.0.0.9", online=True),
        ])
        hub.merge_devices(K.MIIO_LAN, [
            DeviceInfo(did="s1", model="xiaomi.ble.123", name="ble device", ip="10.0.0.2", online=True),
        ])
        dev = hub.device("s1")
        assert dev is not None
        assert dev.ip == "10.0.0.2"
        assert dev.model == "fake.sensor.v1"  # placeholder did not overwrite real model
        assert dev.name == "Sensor"           # placeholder did not overwrite real name
        assert changes == [("s1", True), ("s1", False)]

        # Second identical merge emits no listener event
        hub.merge_devices(K.MIIO_LAN, [DeviceInfo(did="s1", model="", ip="10.0.0.2", online=True)])
        assert len(changes) == 2

        await hub.ensure_spec("s1")
        assert hub.spec_for("s1") is spec

        # Virtual BLE sensor push (siid=90, piid=1 -> temperature) still bridges
        t0 = time.monotonic() - 10.0
        bus.publish(PROP, PropValue(PropKey("s1", 90, 1), 23.5, code=0, ts=t0, source=K.BLE))
        assert hub.cached_value("s1", 2, 1) == 23.5

        # Repeated identical value & out-of-order timestamp
        bus.publish(PROP, PropValue(PropKey("s1", 2, 2), 40, code=0, ts=t0 + 1.0, source=K.XIAOMIHUB))
        bus.publish(PROP, PropValue(PropKey("s1", 2, 2), 40, code=0, ts=t0 + 2.0, source=K.XIAOMIHUB))
        bus.publish(PROP, PropValue(PropKey("s1", 2, 2), 99, code=0, ts=t0 + 0.5, source=K.XIAOMIHUB))
        assert hub.cached_value("s1", 2, 2) == 40

        # Write timestamp suppresses immediate stale read overwrite
        await hub.set("s1", 2, 2, 75)
        assert hub.cached_value("s1", 2, 2) == 75
        await hub.get_props([PropKey("s1", 2, 2)])
        assert hub.cached_value("s1", 2, 2) == 75  # _write_ts blocked stale 55 read
    finally:
        hub.stop()


async def test_spec_loader_urn_and_norm_caching() -> None:
    u_str = "urn:miot-spec-v2:property:on:00000006:fake:1"
    u1 = Urn.parse(u_str)
    u2 = Urn.parse(u_str)
    assert u1 is u2
    assert Urn.parse("") is Urn.parse(None)  # type: ignore[arg-type]
    assert Urn.parse("plain").name == "plain"

    assert _norm("  Cool_Mode - High\t") == "coolmodehigh"
    assert _norm("Mode\u00a0One") == "modeone"
    assert _safe_name(u_str) == _safe_name(u_str)

    doc = {
        "type": "urn:miot-spec-v2:device:switch:0000A003:fake-sw:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:switch:0000780C:fake-sw:1",
            "properties": [{
                "iid": 1,
                "type": u_str,
                "format": "bool",
                "access": ["read", "write", "notify"],
            }],
        }],
    }
    loader = SpecLoader(None)
    spec = loader.add(doc, model="fake.switch.v1")
    assert await loader.get(spec.type) is spec
    assert await loader.get_by_model("fake.switch.v1") is spec
    assert await loader.resolve(None, "fake.switch.v1") is spec
    assert await loader.resolve(spec.type, None) is spec
    assert await loader.translations(spec.type, "en-US") == {}

    loader.set_patches(None)
    assert loader.cached(spec.type) is None
