import asyncio
import time

import pytest

from unihome.core.bus import AVAILABILITY
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind as K
from unihome.router import (ROUTER_ERROR, BreakerState, CircuitBreaker, NoRoute, RouterConfig,
                            TransportRouter, percentile)
from unihome.transports.base import NotSupported, TransportError

from .fakes import FakeTransport

KEY = PropKey("d1", 2, 1)
KEY2 = PropKey("d1", 2, 2)


def mk(bus, *specs, config=None, clock=time.monotonic):
    ts = [FakeTransport(k, bus, **kw) for k, kw in specs]
    return TransportRouter(ts, bus, config=config or RouterConfig(), clock=clock), ts


# ---------------------------------------------------------------- ordering
def test_priority_order(bus):
    r, (cloud, miio, hub) = mk(bus, (K.CLOUD_HTTP, {}), (K.MIIO_LAN, {}), (K.XIAOMIHUB, {}))
    assert [t.kind for t in r.candidates("d1")] == [K.XIAOMIHUB, K.MIIO_LAN, K.CLOUD_HTTP]


def test_only_reachable(bus):
    r, (a, b) = mk(bus, (K.XIAOMIHUB, {"reach": ["x"]}), (K.MIIO_LAN, {}))
    assert r.candidates("d1") == [b]
    assert r.candidates("zz") == []


def test_lower_priority_wins_only_if_more_than_2x_faster(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.health.rtt_ms_ewma = 30.0
    miio.health.rtt_ms_ewma = 20.0          # 1.5x faster: keep priority
    assert r.candidates("d1")[0] is hub
    miio.health.rtt_ms_ewma = 15.0          # exactly 2x: not more than 2x
    assert r.candidates("d1")[0] is hub
    miio.health.rtt_ms_ewma = 10.0          # 3x faster
    assert r.candidates("d1") == [miio, hub]


def test_faster_but_unhealthy_not_promoted(bus, clock):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), clock=clock)
    hub.health.rtt_ms_ewma = 30.0
    miio.health.rtt_ms_ewma = 5.0
    br = r._breaker(miio, "d1")
    br.force_open()
    clock.advance(10)                       # half-open: usable but not healthy
    assert br.state is BreakerState.HALF_OPEN
    assert r.candidates("d1") == [hub, miio]


async def test_measured_latency_reorders(bus):
    cfg = RouterConfig(min_samples=3, hedge_reads=False)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.04}), (K.MIIO_LAN, {"delay": 0.0}), config=cfg)
    for _ in range(3):
        await r.get_props([KEY])
    assert r.candidates("d1")[0] is hub     # miio has no samples yet
    hub.fail = TransportError
    for _ in range(2):                      # 2 failures < threshold 3: still closed
        await r.get_props([KEY])
    hub.fail = None
    # R5: reads are ranked on the read window first, so feed that one too
    for s in (r._stats(miio, "d1"), r._nstats(miio), r._ostats("miio_lan", "d1", "read")):
        for _ in range(3):
            s.add_latency(1.0)
    assert r.candidates("d1")[0] is miio


# ---------------------------------------------------------------- failover
async def test_failover_on_transport_error(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = TransportError
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN and pv.value == "miio_lan:1"
    assert r.metrics()["xiaomihub"]["error"] == 1
    assert r.metrics()["miio_lan"]["ok"] == 1


async def test_not_supported_skipped_silently(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = NotSupported
    for _ in range(5):
        (pv,) = await r.get_props([KEY])
        assert pv.source is K.MIIO_LAN
    assert r._breaker(hub, "d1").state is BreakerState.CLOSED
    assert r.metrics()["xiaomihub"]["unsupported"] == 5


async def test_all_not_supported_raises_not_supported(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    hub.fail = NotSupported
    with pytest.raises(NotSupported):
        await r.get_props([KEY])


async def test_no_route(bus):
    r, _ = mk(bus, (K.XIAOMIHUB, {"reach": []}))
    with pytest.raises(NoRoute):
        await r.get_props([KEY])


async def test_all_fail_raises_transport_error(bus):
    r, ts = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    for t in ts:
        t.fail = TransportError
    with pytest.raises(TransportError, match="all paths failed"):
        await r.get_props([KEY])


async def test_unexpected_exception_wrapped_and_fails_over(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = RuntimeError
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN


async def test_timeout_fails_over_for_reads(bus):
    cfg = RouterConfig(attempt_timeout=0.02)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.5}), (K.MIIO_LAN, {}), config=cfg)
    t0 = time.monotonic()
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN
    assert time.monotonic() - t0 < 0.3
    assert r.metrics()["xiaomihub"]["timeout"] == 1


async def test_action_no_failover_on_timeout_by_default(bus):
    cfg = RouterConfig(attempt_timeout=0.02)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.5}), (K.MIIO_LAN, {}), config=cfg)
    with pytest.raises(TransportError):
        await r.call_action(ActionCall("d1", 3, 1))
    assert miio.calls == []


async def test_action_never_fails_over_on_timeout(bus):
    # R5: the old opt-in failover_actions_on_timeout is gone; a timed-out action may have run
    assert "failover_actions_on_timeout" not in RouterConfig.__dataclass_fields__
    cfg = RouterConfig(attempt_timeout=0.02, hedge_reads=True)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.5}), (K.MIIO_LAN, {}), config=cfg)
    with pytest.raises(TransportError):
        await r.call_action(ActionCall("d1", 3, 1))
    assert miio.calls == []


async def test_action_failover_on_error(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = TransportError
    assert (await r.call_action(ActionCall("d1", 3, 1)))["via"] == "miio_lan"


# ---------------------------------------------------------------- circuit breaker
async def test_breaker_opens_skips_and_half_open_probe(bus, clock):
    cfg = RouterConfig(breaker_failures=3, breaker_cooldown=5.0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    hub.fail = TransportError
    for _ in range(3):
        await r.get_props([KEY])
    assert r._breaker(hub, "d1").state is BreakerState.OPEN
    n = len(hub.calls)
    await r.get_props([KEY])
    assert len(hub.calls) == n                      # skipped while open
    assert r.candidates("d1") == [miio, hub]        # open circuits go last
    clock.advance(5.0)
    hub.fail = None
    (pv,) = await r.get_props([KEY])                # half-open probe
    assert pv.source is K.XIAOMIHUB
    assert r._breaker(hub, "d1").state is BreakerState.CLOSED


async def test_failed_probe_doubles_cooldown(bus, clock):
    cfg = RouterConfig(breaker_failures=1, breaker_cooldown=5.0, breaker_max_cooldown=12.0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    hub.fail = TransportError
    await r.get_props([KEY])
    br = r._breaker(hub, "d1")
    clock.advance(5.0)
    await r.get_props([KEY])                        # probe fails
    assert br.state is BreakerState.OPEN
    clock.advance(9.9)
    assert br.state is BreakerState.OPEN            # cooldown now 10
    clock.advance(0.1)
    assert br.state is BreakerState.HALF_OPEN
    await r.get_props([KEY])
    clock.advance(11.9)
    assert br.state is BreakerState.OPEN            # capped at 12
    clock.advance(0.1)
    assert br.state is BreakerState.HALF_OPEN


def test_half_open_allows_one_probe(clock):
    b = CircuitBreaker(1, 1.0, 10.0, clock)
    b.record_failure()
    assert not b.acquire()
    clock.advance(1.0)
    assert b.acquire()
    assert not b.acquire()
    b.release()
    assert b.acquire()
    b.record_success()
    assert b.acquire() and b.acquire()


async def test_breaker_is_per_device(bus, clock):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1", "d2"]}),
                        (K.MIIO_LAN, {"reach": ["d1", "d2"]}), clock=clock)
    hub.fail = TransportError
    for _ in range(3):
        await r.get_props([KEY])
    hub.fail = None
    (pv,) = await r.get_props([PropKey("d2", 2, 1)])
    assert pv.source is K.XIAOMIHUB


async def test_all_circuits_open_no_route(bus, clock):
    cfg = RouterConfig(breaker_failures=1)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg, clock=clock)
    hub.fail = TransportError
    with pytest.raises(TransportError):
        await r.get_props([KEY])
    with pytest.raises(NoRoute):
        await r.get_props([KEY])
    assert r.metrics()["xiaomihub"]["skipped_open"] == 1


async def test_availability_push_drives_breaker(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    bus.publish(AVAILABILITY, ("d1", False, K.XIAOMIHUB))
    assert r._breaker(hub, "d1").state is BreakerState.OPEN
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN
    bus.publish(AVAILABILITY, ("d1", True, K.XIAOMIHUB))
    assert r._breaker(hub, "d1").state is BreakerState.CLOSED
    bus.publish(AVAILABILITY, "garbage")            # ignored


# ---------------------------------------------------------------- hedging
async def test_hedged_read_fires_second_path(bus):
    cfg = RouterConfig(hedge_reads=True, hedge_default_delay=0.02)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.3}), (K.MIIO_LAN, {"delay": 0.01}), config=cfg)
    t0 = time.monotonic()
    (pv,) = await r.get_props([KEY])
    dt = time.monotonic() - t0
    assert pv.source is K.MIIO_LAN
    assert dt < 0.15
    m = r.metrics()
    assert m["miio_lan"]["hedged"] == 1 and m["miio_lan"]["hedge_wins"] == 1
    assert m["xiaomihub"]["cancelled"] == 1
    assert r._breaker(hub, "d1").state is BreakerState.CLOSED   # loser not penalised


async def test_hedge_not_fired_when_primary_fast(bus):
    cfg = RouterConfig(hedge_reads=True, hedge_default_delay=0.05)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.001}), (K.MIIO_LAN, {}), config=cfg)
    for _ in range(3):
        (pv,) = await r.get_props([KEY])
        assert pv.source is K.XIAOMIHUB
    assert miio.calls == []


async def test_hedge_delay_uses_p95(bus):
    cfg = RouterConfig(hedge_reads=True, hedge_min_delay=0.001, hedge_max_delay=2.0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    for v in (10, 20, 30, 40, 200):
        r._stats(hub, "d1").add_latency(v)
    assert r._hedge_delay(hub, "d1") == pytest.approx(0.2)


async def test_hedge_primary_fails_then_secondary(bus):
    cfg = RouterConfig(hedge_reads=True, hedge_default_delay=0.5)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    hub.fail = TransportError
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN


async def test_writes_never_hedged(bus):
    cfg = RouterConfig(hedge_reads=True, hedge_default_delay=0.005)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {}), config=cfg)
    await r.set_props([PropValue(KEY, True)])
    assert miio.calls == []


# ---------------------------------------------------------------- coalescing / dedup
async def test_write_coalescing_merges_within_window(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    a, b = await asyncio.gather(
        r.set_props([PropValue(KEY, 1)]),
        r.set_props([PropValue(KEY, 2), PropValue(KEY2, "x")]),
    )
    sets = [c for c in hub.calls if c[0] == "set"]
    assert len(sets) == 1
    sent = sets[0][1]
    assert [(v.key, v.value) for v in sent] == [(KEY, 2), (KEY2, "x")]   # last wins
    assert [(p.key, p.value, p.code) for p in a] == [(KEY, 1, 0)]
    assert [(p.key, p.value, p.code) for p in b] == [(KEY, 2, 0), (KEY2, "x", 0)]
    assert a[0].source is K.XIAOMIHUB


async def test_writes_after_window_are_separate_and_ordered(bus):
    cfg = RouterConfig(coalesce_window=0.005)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}), config=cfg)
    t1 = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.015)                       # first batch in flight
    t2 = asyncio.ensure_future(r.set_props([PropValue(KEY, 2)]))
    await asyncio.gather(t1, t2)
    sets = [c[1][0].value for c in hub.calls if c[0] == "set"]
    assert sets == [1, 2]
    assert hub.store[KEY] == 2


async def test_coalescing_disabled_window_zero(bus):
    cfg = RouterConfig(coalesce_window=0)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    await r.set_props([PropValue(KEY, 1)])
    await r.set_props([PropValue(KEY, 2)])
    assert len([c for c in hub.calls if c[0] == "set"]) == 2


async def test_write_failure_propagates_to_all_callers(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    hub.fail = TransportError
    res = await asyncio.gather(r.set_props([PropValue(KEY, 1)]),
                               r.set_props([PropValue(KEY, 2)]), return_exceptions=True)
    assert all(isinstance(x, TransportError) for x in res)


async def test_write_failover(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = TransportError
    (pv,) = await r.set_props([PropValue(KEY, 7)])
    assert pv.code == 0 and pv.source is K.MIIO_LAN and miio.store[KEY] == 7


async def test_read_dedup_shares_inflight(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.02}))
    a, b = await asyncio.gather(r.get_props([KEY, KEY2]), r.get_props([KEY, KEY2]))
    assert len([c for c in hub.calls if c[0] == "get"]) == 1
    assert [p.value for p in a] == [p.value for p in b]
    assert a[0] is not b[0]                          # callers get their own copies


async def test_read_dedup_different_keys_not_shared(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.01}))
    await asyncio.gather(r.get_props([KEY]), r.get_props([KEY2]))
    assert len([c for c in hub.calls if c[0] == "get"]) == 2


async def test_read_dedup_survives_one_caller_cancel(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}))
    t1 = asyncio.ensure_future(r.get_props([KEY]))
    t2 = asyncio.ensure_future(r.get_props([KEY]))
    await asyncio.sleep(0.005)
    t1.cancel()
    (pv,) = await t2
    assert pv.value == "xiaomihub:1"


async def test_read_waits_for_pending_write(bus):
    cfg = RouterConfig(coalesce_window=0.2)          # long window: read must kick it
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    w = asyncio.ensure_future(r.set_props([PropValue(KEY, "new")]))
    await asyncio.sleep(0)
    t0 = time.monotonic()
    (pv,) = await r.get_props([KEY])
    assert pv.value == "new"
    assert time.monotonic() - t0 < 0.1
    await w
    assert [c[0] for c in hub.calls] == ["set", "get"]


async def test_action_waits_for_pending_write(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    w = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0)
    await r.call_action(ActionCall("d1", 3, 1))
    await w
    assert [c[0] for c in hub.calls] == ["set", "action"]


# ---------------------------------------------------------------- multi-device
async def test_multi_device_partial_failure(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1"]}))
    k2 = PropKey("d2", 2, 1)
    res = await r.get_props([KEY, k2, KEY2])
    assert [p.key for p in res] == [KEY, k2, KEY2]
    assert res[0].code == 0 and res[1].code == ROUTER_ERROR and res[2].code == 0
    w = await r.set_props([PropValue(k2, 1), PropValue(KEY, 2)])
    assert [p.code for p in w] == [ROUTER_ERROR, 0]


async def test_multi_device_all_fail_raises(bus):
    r, _ = mk(bus, (K.XIAOMIHUB, {"reach": []}))
    with pytest.raises(NoRoute):
        await r.get_props([KEY, PropKey("d2", 1, 1)])
    with pytest.raises(NoRoute):
        await r.set_props([PropValue(KEY, 1)])


async def test_empty_inputs(bus):
    r, _ = mk(bus, (K.XIAOMIHUB, {}))
    assert await r.get_props([]) == []
    assert await r.set_props([]) == []


async def test_duplicate_keys_in_get(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    res = await r.get_props([KEY, KEY])
    assert len(res) == 2 and hub.calls[0][1] == [KEY]


# ---------------------------------------------------------------- metrics / snapshot / lifecycle
def test_percentile():
    assert percentile([], 50) is None
    s = [float(x) for x in range(1, 101)]
    assert percentile(s, 50) == 50 and percentile(s, 95) == 95 and percentile(s, 100) == 100
    assert percentile([7.0], 95) == 7.0


async def test_metrics_latency(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.01}))
    for _ in range(4):
        await r.get_props([KEY])
    m = r.metrics()["xiaomihub"]
    assert m["ok"] == 4 and m["samples"] == 4
    assert 5 <= m["p50_ms"] <= m["p95_ms"] < 200
    dev = r.metrics("d1")["xiaomihub"]
    assert dev["ok"] == 4 and dev["circuit"] == "closed"


async def test_snapshot_for_web_panel(bus, clock):
    cfg = RouterConfig(breaker_failures=1)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1", "d2"]}), (K.MIIO_LAN, {"reach": ["d1"]}),
                        config=cfg, clock=clock)
    await r.get_props([KEY])
    hub.fail = TransportError
    await r.get_props([KEY])               # hub fails -> open, miio serves
    snap = r.snapshot()
    assert snap["d1"]["path"] == "miio_lan" and snap["d1"]["kind"] == "miio_lan"
    assert snap["d1"]["fallbacks"] == ["xiaomihub"]
    assert snap["d1"]["circuit"] == "closed"
    assert snap["d1"]["p50_ms"] is not None
    s2 = r.snapshot(["d2", "nope"])
    assert s2["d2"]["path"] == "xiaomihub" and s2["d2"]["p50_ms"] is None
    assert s2["nope"]["path"] is None and s2["nope"]["fallbacks"] == []


async def test_duplicate_kinds_named(bus):
    r, (a, b) = mk(bus, (K.GATEWAY_ROOT, {}), (K.GATEWAY_ROOT, {}))
    assert [r.name_of(t) for t in r.candidates("d1")] == ["gateway_root", "gateway_root#2"]
    a.fail = TransportError
    (pv,) = await r.get_props([KEY])
    assert r.metrics()["gateway_root#2"]["ok"] == 1


async def test_start_stop_flushes_writes(bus):
    cfg = RouterConfig(coalesce_window=10.0)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    await r.start()
    assert hub.started
    w = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0)
    await asyncio.wait_for(r.stop(), 1.0)
    assert (await w)[0].code == 0 and hub.stopped


def test_config_defaults():
    c = RouterConfig()
    assert c.faster_ratio == 2.0 and c.coalesce_window == 0.005
    assert c.priority[K.XIAOMIHUB] == 10 and c.priority[K.CLOUD_HTTP] == 80
    assert c.timeout_for(K.MIIO_LAN) == 10.0


# ---------------------------------------------------------------- pin (panel path_set)
def test_pin_by_kind_name_and_unpin(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    hub.health.rtt_ms_ewma = 5.0
    cloud.health.rtt_ms_ewma = 500.0       # much slower, still goes first when pinned
    assert r.pin("d1", K.CLOUD_HTTP) == "cloud_http"
    assert r.candidates("d1")[0] is cloud
    assert r.pinned("d1") == "cloud_http"
    assert r.pin("d1", "miio_lan") == "miio_lan"
    assert r.candidates("d1") == [miio, hub, cloud]
    assert r.pin("d1", None) is None and r.pinned("d1") is None
    assert r.candidates("d1")[0] is hub


def test_pin_duplicate_path_name(bus):
    r, (a, b) = mk(bus, (K.GATEWAY_ROOT, {}), (K.GATEWAY_ROOT, {}))
    assert r.pin("d1", "gateway_root#2") == "gateway_root#2"
    assert r.candidates("d1") == [b, a]
    assert r.pin("d1", K.GATEWAY_ROOT) == "gateway_root"   # kind -> first of that kind
    assert r.candidates("d1") == [a, b]


def test_pin_rejects_unknown_or_unreachable(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {"reach": ["x"]}))
    with pytest.raises(ValueError):
        r.pin("d1", K.MIIO_LAN)
    with pytest.raises(ValueError):
        r.pin("d1", "nope")
    assert r.pinned("d1") is None


async def test_pinned_open_circuit_falls_back(bus, clock):
    cfg = RouterConfig(breaker_failures=1)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    r.pin("d1", K.MIIO_LAN)
    miio.fail = TransportError
    (pv,) = await r.get_props([KEY])       # miio fails over to hub, circuit opens
    assert pv.source is K.XIAOMIHUB
    assert r.candidates("d1") == [hub, miio]
    miio.fail = None
    clock.advance(1000)                    # half-open: the pin applies again
    assert r.candidates("d1")[0] is miio
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN


def test_snapshot_reports_pinned(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1", "d2"]}), (K.MIIO_LAN, {}))
    r.pin("d1", "miio_lan")
    snap = r.snapshot()                    # pinned devices are listed without traffic
    assert snap["d1"]["pinned"] == "miio_lan" and snap["d1"]["path"] == "miio_lan"
    assert snap["d1"]["fallbacks"] == ["xiaomihub"]
    assert r.snapshot(["d2"])["d2"]["pinned"] is None

# ---------------------------------------------------------------- R3: leading-edge writes
async def test_leading_edge_first_write_has_no_timer(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    # Structural check, no wall time: record every timer the loop is asked for while writing.
    loop = asyncio.get_running_loop()
    real = loop.call_later
    timers = []
    loop.call_later = lambda *a, **k: timers.append(a) or real(*a, **k)
    try:
        w = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
        await w
        assert [a for a in timers if getattr(a[1], "__name__", "") == "_kick"] == []
        for i in range(50):
            await r.set_props([PropValue(KEY, i)])
    finally:
        loop.call_later = real
    assert [a for a in timers if getattr(a[1], "__name__", "") == "_kick"] == []
    assert len([c for c in hub.calls if c[0] == "set"]) == 51
    assert "d1" not in r._last_batch                  # nothing left queued behind the writes


async def test_leading_edge_merges_writes_behind_inflight(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}))
    t1 = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.01)                        # first write in flight
    t2 = asyncio.ensure_future(r.set_props([PropValue(KEY, 2)]))
    await asyncio.sleep(0.005)
    t3 = asyncio.ensure_future(r.set_props([PropValue(KEY, 3), PropValue(KEY2, "y")]))
    a, b, c = await asyncio.gather(t1, t2, t3)
    sets = [[(v.key, v.value) for v in x[1]] for x in hub.calls if x[0] == "set"]
    assert sets == [[(KEY, 1)], [(KEY, 3), (KEY2, "y")]]
    assert b[0].code == 0 and c[1].code == 0


async def test_timer_mode_still_available(bus):
    cfg = RouterConfig(coalesce_leading_edge=False, coalesce_window=0.05)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    t1 = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.01)
    t2 = asyncio.ensure_future(r.set_props([PropValue(KEY, 2)]))
    await asyncio.gather(t1, t2)
    assert len([c for c in hub.calls if c[0] == "set"]) == 1


def test_pathstats_sort_cache_invalidated_on_new_sample():
    from unihome.router import PathStats
    s = PathStats(window=4)
    for v in (5.0, 1.0, 3.0):
        s.add_latency(v)
    assert s.p50() == 3.0 and s.p95() == 5.0
    assert s._sorted == [1.0, 3.0, 5.0]
    s.add_latency(0.5)
    assert s._sorted is None
    assert s.p50() == 1.0
    s.add_latency(0.1)                               # window 4 drops the 5.0
    assert s.p95() == 3.0 and s.p50() == 0.5
    assert s.snapshot()["samples"] == 4


async def test_inline_route_cancel_counts_and_releases_probe(bus):
    clock = FakeClockLocal()
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), clock=clock)
    br = r._breaker(hub, "d1")
    br.force_open()
    clock.t += 3600                                  # cooldown over: half-open, one probe
    task = asyncio.ensure_future(r.call_action(ActionCall("d1", 3, 1)))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.metrics("d1")["xiaomihub"]["cancelled"] == 1
    assert br.acquire()                              # probe slot was released


async def test_inline_route_fails_over_in_order(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    hub.fail = NotSupported
    miio.fail = TransportError
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.CLOUD_HTTP
    assert [len(t.calls) for t in (hub, miio, cloud)] == [1, 1, 1]
    cloud.fail = TransportError
    with pytest.raises(TransportError, match="all paths failed"):
        await r.get_props([KEY])


def test_cloud_never_overtakes_healthy_local_on_latency(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    hub.health.rtt_ms_ewma = 200.0
    miio.health.rtt_ms_ewma = 200.0
    cloud.health.rtt_ms_ewma = 20.0                 # 10x lower than local, still stays fallback
    for op in ("read", "write", "action"):
        assert [t.kind for t in r.candidates("d1", op)] == [K.XIAOMIHUB, K.MIIO_LAN, K.CLOUD_HTTP]
    miio.health.rtt_ms_ewma = 20.0                  # faster local path still overtakes local
    assert [t.kind for t in r.candidates("d1", "write")] == [K.MIIO_LAN, K.XIAOMIHUB, K.CLOUD_HTTP]
    r.pin("d1", K.CLOUD_HTTP)                       # explicit pin still wins
    assert r.candidates("d1", "write")[0] is cloud


class FakeClockLocal:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t
