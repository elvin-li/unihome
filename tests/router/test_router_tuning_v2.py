"""Tests for router tuning v2, transport resilience, and gateway/cloud integrations."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportHealth, TransportKind
from unihome.net.engine import record_rtt
from unihome.router import TransportRouter
from unihome.router.breaker import CircuitBreaker
from unihome.router.config import DEFAULT_TIMEOUT_FLOOR, RouterConfig
from unihome.router.metrics import PathStats, percentile
from unihome.router.router import _WriteGuard
from unihome.transports.base import Transport, TransportError
from unihome.transports.cloud.account import _is_ble
from unihome.transports.cloud.api import CloudApi
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.gateway_root.converters import catalog as gw_catalog
from unihome.transports.gateway_root.converters import semantics as gw_sem
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport
from unihome.transports.xiaomihub.link import codec as link_codec
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


class _FakeTransport(Transport):
    def __init__(
        self,
        bus: EventBus,
        kind: TransportKind,
        *,
        name: str | None = None,
        rtt_ms: float | None = 10.0,
        last_rtt_mono: float | None = None,
        push: bool = False,
    ) -> None:
        self.kind = kind
        super().__init__(bus)
        self._name = name or kind.value
        self.health = TransportHealth(kind=kind, connected=True, rtt_ms_ewma=rtt_ms)
        if last_rtt_mono is not None:
            self.health.last_rtt_mono = last_rtt_mono
        elif rtt_ms is not None:
            self.health.last_rtt_mono = time.monotonic()
        self._push = push
        self.reachable: set[str] = {"d1"}
        self.get_calls = 0
        self.set_calls = 0
        self.on_get: Any = None
        self.on_set: Any = None

    @property
    def supports_push(self) -> bool:
        return self._push

    async def start(self) -> None:
        self.health.connected = True

    async def stop(self) -> None:
        self.health.connected = False

    def can_reach(self, did: str) -> bool:
        return did in self.reachable

    async def list_devices(self) -> list[DeviceInfo]:
        return []

    async def get_props(self, keys) -> list[PropValue]:
        self.get_calls += 1
        keys = list(keys)
        if self.on_get is not None:
            res = self.on_get(keys)
            if asyncio.iscoroutine(res):
                return await res
            return res
        return [PropValue(key=k, value=1, code=0, source=self.kind) for k in keys]

    async def set_props(self, values) -> list[PropValue]:
        self.set_calls += 1
        values = list(values)
        if self.on_set is not None:
            res = self.on_set(values)
            if asyncio.iscoroutine(res):
                return await res
            return res
        return [PropValue(key=v.key, value=v.value, code=0, source=self.kind) for v in values]

    async def call_action(self, call) -> dict:
        return {"code": 0}


def test_esphome_mesh_kind_priority_and_floor() -> None:
    assert TransportKind.ESPHOME_MESH.value == "esphome_mesh"
    assert DEFAULT_TIMEOUT_FLOOR[TransportKind.ESPHOME_MESH] == 1.5
    health = TransportHealth(kind=TransportKind.ESPHOME_MESH)
    assert health.last_rtt_mono == 0.0
    record_rtt(health, 12.5)
    assert health.rtt_ms_ewma == 12.5
    assert health.last_rtt_mono > 0.0


def test_breaker_force_open_preserves_escalated_cooldown_and_probe_slot() -> None:
    t = 100.0
    cb = CircuitBreaker(2, 10.0, 80.0, lambda: t)
    cb.record_failure()
    cb.record_failure()
    assert cb.state == "open"
    t = 111.0
    assert cb.state == "half_open"
    cb.record_failure()
    assert cb._cur_cooldown == 20.0
    cb.force_open()
    assert cb._cur_cooldown == 20.0
    t = 135.0
    ok1, probe1 = cb.acquire_slot()
    ok2, probe2 = cb.acquire_slot()
    assert (ok1, probe1) == (True, True)
    assert (ok2, probe2) == (False, False)
    cb.release(probe1)
    cb.record_success()
    assert cb.state == "closed"


def test_breaker_monotonic_jitter_bounds() -> None:
    cb = CircuitBreaker(1, 20.0, 100.0, time.monotonic)
    cb.record_failure()
    rem = cb._open_wait
    assert 15.0 <= rem <= 25.0


def test_path_stats_fast_window_decayed_ewma_and_gen() -> None:
    now = 1000.0
    ps = PathStats()
    gen0 = ps.gen
    ps.add_latency(10.0, now)
    ps.add_latency(20.0, now + 1.0)
    ps.add_latency(100.0, now + 120.0)
    assert ps.fast_p50() == pytest.approx(20.0)
    decayed = ps.decayed_ewma()
    assert decayed is not None and decayed > 20.0
    ps.add_outcome(False, now + 120.0)
    assert ps.gen > gen0


async def test_router_order_cache_stability_and_seed_ttl() -> None:
    bus = EventBus()
    a = _FakeTransport(bus, TransportKind.MIIO_LAN, rtt_ms=10.0)
    b = _FakeTransport(bus, TransportKind.CLOUD_HTTP, rtt_ms=50.0)
    router = TransportRouter([a, b], bus, config=RouterConfig(rtt_stale_s=300.0))

    order1 = router._order("d1", "get", None)
    ck1 = router._order_cache[("d1", "get")]
    # Minor RTT jitter within quantization bucket reuses cached order object.
    a.health.rtt_ms_ewma = 10.2
    order2 = router._order("d1", "get", None)
    assert order1 == order2
    assert router._order_cache[("d1", "get")] is ck1

    router.seed_latencies({
        "saved_at": time.time(),
        "seeds": {"d1": {"miio_lan": {"read": 8.0}}},
    })
    exported_ops = router.export_latency_seeds(include_ops=True, include_saved_at=True)
    assert "saved_at" in exported_ops
    assert exported_ops["seeds"]["d1"]["miio_lan"]["read"] == pytest.approx(8.0)

    # Expired saved_at payload is ignored.
    router2 = TransportRouter([a, b], bus)
    router2.seed_latencies({"saved_at": time.time() - 999999.0, "seeds": {"d1": {"miio_lan": 5.0}}})
    assert router2.export_latency_seeds() == {}


async def test_router_stale_rtt_and_transport_burst_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.router import router as router_mod

    now = 1000.0
    monkeypatch.setattr(router_mod.time, "monotonic", lambda: now)
    bus = EventBus()
    stale_t = _FakeTransport(
        bus, TransportKind.MIIO_LAN, rtt_ms=2.0, last_rtt_mono=now - 400.0,
    )
    fresh_t = _FakeTransport(
        bus, TransportKind.CLOUD_HTTP, rtt_ms=25.0, last_rtt_mono=now,
    )
    router = TransportRouter(
        [stale_t, fresh_t],
        bus,
        config=RouterConfig(rtt_stale_s=300.0, transport_breaker_failures=3, breaker_cooldown=10.0),
    )
    assert router._transport_rtt(stale_t) is None
    assert router._transport_rtt(fresh_t) == 25.0

    # 3 consecutive failures across distinct DIDs trip transport-level burst breaker.
    def _fail(_keys):
        raise TransportError("boom")

    stale_t.reachable = {"d1", "d2", "d3"}
    fresh_t.reachable = {"d1", "d2", "d3"}
    stale_t.on_get = _fail
    for did in ("d1", "d2", "d3"):
        await router.get_props([PropKey(did, 2, 1)])
    tbr = router._transport_breakers[router.stats_name(stale_t)]
    assert tbr.state == "open"


async def test_router_hedging_penalizes_cancelled_primary_and_detaches_loser() -> None:
    bus = EventBus()
    primary_gate = asyncio.Event()
    primary = _FakeTransport(bus, TransportKind.GATEWAY_ROOT, rtt_ms=5.0)
    backup = _FakeTransport(bus, TransportKind.MIIO_LAN, rtt_ms=10.0)

    async def _slow_primary(keys):
        await primary_gate.wait()
        return [PropValue(key=k, value=1, code=0, source=TransportKind.GATEWAY_ROOT) for k in keys]

    primary.on_get = _slow_primary
    router = TransportRouter(
        [primary, backup],
        bus,
        config=RouterConfig(
            hedge_reads=True,
            hedge_default_delay=0.01,
            hedge_tail_ratio=0.0,
        ),
    )
    # Prime tail samples so hedging activates immediately.
    ps = router._ostats("gateway_root", "d1", "read")
    now = time.monotonic()
    for ms in (5.0, 6.0, 7.0, 20.0):
        ps.add_latency(ms, now)
        ps.add_outcome(True, now)
        ps.ok += 1

    res = await router.get_props([PropKey("d1", 2, 1)])
    assert res and res[0].source is TransportKind.MIIO_LAN
    assert ps.samples == 5
    assert ps.cancelled == 1
    # Winning return does not wait for cancelled primary task cleanup.
    assert len(router._bg_tasks) <= 1
    primary_gate.set()
    if router._bg_tasks:
        await asyncio.gather(*tuple(router._bg_tasks), return_exceptions=True)


async def test_router_write_guard_and_cloud_miss_held() -> None:
    bus = EventBus()
    push_t = _FakeTransport(bus, TransportKind.XIAOMIHUB, rtt_ms=5.0, push=True)
    live_t = _FakeTransport(bus, TransportKind.MIIO_LAN, rtt_ms=10.0)
    router = TransportRouter([push_t], bus)
    router._guards.setdefault("d1", {})["xiaomihub"] = _WriteGuard(
        "d1", "xiaomihub", time.monotonic() + 30.0, {PropKey("d1", 2, 1): True},
    )
    # Push-cache read must NOT lift the write guard.
    await router.get_props([PropKey("d1", 2, 1)])
    assert "xiaomihub" in router._guards.get("d1", {})
    # Live wire read lifts the write guard for the target transport.
    r_live = TransportRouter([live_t], bus)
    r_live._guards.setdefault("d1", {})["miio_lan"] = _WriteGuard(
        "d1", "miio_lan", time.monotonic() + 30.0, {PropKey("d1", 2, 1): True},
    )
    await r_live.get_props([PropKey("d1", 2, 1)])
    assert "miio_lan" not in r_live._guards.get("d1", {})

    # Cloud miss hold applies short 15s backoff when cloud fails.
    def _cloud_fail(_keys):
        raise TransportError("cloud down")

    cloud = _FakeTransport(bus, TransportKind.CLOUD_HTTP, rtt_ms=50.0)
    cloud.on_get = _cloud_fail
    lan = _FakeTransport(bus, TransportKind.XIAOMIHUB, rtt_ms=5.0, push=True)
    lan.on_get = lambda keys: [PropValue(key=k, value=None, code=-4001, source=TransportKind.XIAOMIHUB) for k in keys]
    r2 = TransportRouter([lan, cloud], bus, config=RouterConfig(cloud_miss_gap_s=60.0))
    await r2.get_props([PropKey("d1", 2, 1)])
    held_until = r2._cloud_miss.get("d1", 0.0)
    assert 0.0 < (held_until - time.monotonic()) <= 16.0


async def test_router_get_did_cancels_when_all_waiters_cancel() -> None:
    bus = EventBus()
    started = asyncio.Event()
    cancelled = asyncio.Event()
    lan = _FakeTransport(bus, TransportKind.MIIO_LAN)

    async def _blocking_get(keys):
        started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return []

    lan.on_get = _blocking_get
    router = TransportRouter([lan], bus)
    t1 = asyncio.create_task(router.get_props([PropKey("d1", 2, 1)]))
    t2 = asyncio.create_task(router.get_props([PropKey("d1", 2, 1)]))
    await started.wait()
    t1.cancel()
    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    with pytest.raises(asyncio.CancelledError):
        await t2
    await asyncio.wait_for(cancelled.wait(), timeout=1.0)


async def test_gwroot_collect_ignores_foreign_source_and_curated_configs() -> None:
    class _FakeMqtt:
        def __init__(self) -> None:
            self.connected = False
            self.published: list[tuple[str, bytes]] = []
            self._msg_cb = None

        def on_message(self, cb) -> None:
            self._msg_cb = cb

        def on_close(self, cb) -> None:
            pass

        async def connect(self) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def subscribe(self, _topics) -> None:
            pass

        async def publish(self, topic: str, payload: bytes) -> None:
            self.published.append((topic, payload))

    bus = EventBus()
    mqtt = _FakeMqtt()
    dev = DeviceInfo(did="lumi.sw1", model="lumi.switch.b2lacn02")
    tr = GatewayRootTransport(
        bus,
        GatewayRootConfig(get_timeout=0.05, devices=[dev]),
        mqtt_client=mqtt,
    )
    await tr.start()
    fut, unsub = tr._start_collect({("lumi.sw1", 2, 1)}, 0.05)
    try:
        # Foreign-source PropValue must not resolve gateway_root's collector.
        bus.publish(busmod.PROP, PropValue(PropKey("lumi.sw1", 2, 1), True, 0, source=TransportKind.CLOUD_HTTP))
        await asyncio.sleep(0)
        assert not fut.done()
        bus.publish(busmod.PROP, PropValue(PropKey("lumi.sw1", 2, 1), True, 0, source=TransportKind.GATEWAY_ROOT))
        await asyncio.sleep(0)
        assert fut.done()
    finally:
        unsub()
        await tr.stop()

    # Curated config attributes are enabled by default while ('sensor', 'action') stays disabled.
    _, flex_disabled = gw_sem._entity_opts(
        gw_catalog.Conv("BaseConv", "flex_switch", "switch", "2.p.2", entity={"category": "config", "enabled": False})
    )
    _, action_disabled = gw_sem._entity_opts(
        gw_catalog.Conv("BaseConv", "action", "sensor", None, entity={"enabled": False})
    )
    assert flex_disabled is False
    assert action_disabled is True

    # Catalog includes supplemental clean-room entries and indexed by_mi.
    cat = gw_catalog.load()
    assert cat.lookup(23985) is not None
    assert cat.lookup("yeeloc.etool.m09") is not None
    assert cat.lookup("xiaomi.switch.w3") is not None
    assert cat.lookup(8179) is not None


async def test_cloud_api_blemesh_and_permanent_prop_error_cache() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class _DummyApi(CloudApi):
        style = "oauth"
        path_prop_get = "/miotspec/prop/get"
        path_prop_set = "/miotspec/prop/set"
        path_action = "/miotspec/action"

        async def _call(self, path: str, payload: dict[str, Any]) -> Any:
            calls.append((path, payload))
            if path == self.path_prop_get:
                return {"code": 0, "result": [{"did": "10", "siid": 2, "piid": 1, "code": -4004}]}
            return {"code": 0, "result": {"ok": True}}

        async def device_list(self) -> list[DeviceInfo]:
            return []

    api = _DummyApi()
    res1 = await api.prop_get([PropKey("10", 2, 1)], TransportKind.CLOUD_HTTP)
    assert res1[0].code == -4004
    # No datasource=2 retry for permanent -4004 and cached on second call.
    assert len(calls) == 1
    res2 = await api.prop_get([PropKey("10", 2, 1)], TransportKind.CLOUD_HTTP)
    assert res2[0].code == -4004
    assert len(calls) == 1

    await api.blemesh_ctl_info("10")
    await api.blemesh_query_dev(["10"])
    await api.blemesh_query_model("xiaomi.light.mesh")
    await api.ble_mesh_keys(["10"])
    paths = [p for p, _ in calls]
    assert "/v2/blemesh/ctl_info" in paths
    assert "/v2/blemesh/query_dev" in paths
    assert "/v2/blemesh/query_model" in paths
    assert "/v2/blemesh/get_dev_mesh_ctl_info" in paths
    assert _is_ble(DeviceInfo(did="999", model="m", protocol="ble_mesh")) is True
    assert _is_ble(DeviceInfo(did="999", model="m", protocol="mesh")) is True


async def test_cloud_http_three_failures_threshold_and_mqtt_watched() -> None:
    clock_now = 100.0

    class _FailApi(CloudApi):
        style = "oauth"
        path_prop_get = "/miotspec/prop/get"
        path_prop_set = "/miotspec/prop/set"
        path_action = "/miotspec/action"
        fail_next = False

        async def _call(self, path: str, payload: dict[str, Any]) -> Any:
            if self.fail_next:
                raise TransportError("transient")
            return {"code": 0, "result": []}

        async def device_list(self) -> list[DeviceInfo]:
            return [DeviceInfo(did="d1", model="m")]

    api = _FailApi()
    bus = EventBus()
    http = CloudHttpTransport(bus, api, clock=lambda: clock_now)
    await http.start()
    assert http.health.connected is True

    api.fail_next = True
    for i in range(2):
        clock_now += 1.0
        with pytest.raises(TransportError):
            await http.get_props([PropKey("d1", 2, 1)])
        assert http.health.connected is True, f"flipped on failure {i + 1}"
    clock_now += 1.0
    with pytest.raises(TransportError):
        await http.get_props([PropKey("d1", 2, 1)])
    assert http.health.connected is False
    await http.stop()

    class _FailSubClient:
        def __init__(self, *args, **kwargs) -> None:
            self.connected = True
            self.ssl = None

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        def add_subscription(self, _t: str, qos: int = 0) -> None:
            pass

        async def subscribe_many(self, _subs: dict[str, int]) -> None:
            raise ConnectionError("broker refused sub")

    class _DummyOAuth:
        client_id = "cid"
        endpoints = CloudEndpoints.for_region("cn").with_overrides(mqtt_tls=False)

    mqtt_t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_FailSubClient)  # type: ignore[arg-type]
    await mqtt_t.start()
    await mqtt_t.watch(["1001"])
    assert "1001" not in mqtt_t.watched
    await mqtt_t.stop()


def test_link_early_push_replay_helper() -> None:
    bus = EventBus()
    tr = LinkedXiaomiHubTransport(bus)
    tr._set_devices([[1, "lumi.sw1", "lumi.switch", "Switch", True]])
    tr._buffering_pushes = True
    tr._on_push(link_codec.C_EVENT if hasattr(link_codec, "C_EVENT") else link_codec.PROPS, [[1, 2, 1, True]])
    assert len(tr._early_pushes) == 1


def test_event_bus_snapshot_tuple_unsubscribe_during_publish() -> None:
    bus = EventBus()
    seen: list[str] = []
    handles: list[Any] = []

    def h1(val: str) -> None:
        seen.append(f"h1:{val}")
        handles[0]()
        handles[0]()  # idempotent repeat unsubscribe
        handles[1]()  # remove a later subscriber during active publish

    def h2(val: str) -> None:
        seen.append(f"h2:{val}")

    def h3(val: str) -> None:
        seen.append(f"h3:{val}")

    handles.append(bus.subscribe("t", h1))
    handles.append(bus.subscribe("t", h2))
    u3 = bus.subscribe("t", h3)
    u3_dup = bus.subscribe("t", h3)

    snap0 = bus._subs["t"]
    assert isinstance(snap0, tuple)
    assert len(snap0) == 4

    bus.publish("t", "one")
    assert seen == ["h1:one", "h2:one", "h3:one", "h3:one"]

    snap1 = bus._subs["t"]
    assert isinstance(snap1, tuple)
    assert snap1 is not snap0
    assert snap1 == (h3, h3)

    seen.clear()
    bus.publish("t", "two")
    assert seen == ["h3:two", "h3:two"]
    assert bus._subs["t"] is snap1

    u3()
    u3()  # repeat call must not remove u3_dup's subscription
    seen.clear()
    bus.publish("t", "three")
    assert seen == ["h3:three"]

    u3_dup()
    assert "t" not in bus._subs


@pytest.mark.parametrize("n", [1, 2, 5, 20])
def test_path_stats_cached_percentile_consistency(n: int) -> None:
    samples = [float(((i * 7 + 3) % 19) + 1) for i in range(n)]
    ps = PathStats(window=max(10, n), fast_window=16)
    for i, ms in enumerate(samples):
        ps.add_latency(ms, 100.0 + i)

    raw = list(ps.lat_ms)
    assert ps.p50() == percentile(raw, 50)
    assert ps.p95() == percentile(raw, 95)
    assert ps.p99() == percentile(raw, 99)
    assert ps.fast_p50() == percentile(list(ps.fast_ms), 50)

    cached = ps._sorted
    assert cached == sorted(raw)
    assert ps.p50() == percentile(raw, 50)
    assert ps.p95() == percentile(raw, 95)
    assert ps.p99() == percentile(raw, 99)
    assert ps._sorted is cached

    # Appending another sample keeps cached sorted list consistent with a fresh sort.
    ps.add_latency(0.5, 200.0)
    raw2 = list(ps.lat_ms)
    assert ps._sorted == sorted(raw2)
    assert ps.p50() == percentile(raw2, 50)
    assert ps.p95() == percentile(raw2, 95)
    assert ps.p99() == percentile(raw2, 99)
    assert ps.fast_p50() == percentile(list(ps.fast_ms), 50)
