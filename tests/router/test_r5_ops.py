"""R5 route: per-operation learning and failure demotion."""
from unihome.core.types import ActionCall, PropValue, TransportKind as K
from unihome.router import RouterConfig
from unihome.transports.base import TransportError

from .test_router import KEY, KEY2, mk


def _feed(r, t, did, op, ms, n=5):
    name = r.name_of(t)
    for _ in range(n):
        r._ostats(name, did, op).add_latency(ms)


def test_order_is_learned_per_operation(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    _feed(r, hub, "d1", "read", 30.0)
    _feed(r, miio, "d1", "read", 3.0)
    _feed(r, hub, "d1", "write", 2.0)
    _feed(r, miio, "d1", "write", 25.0)
    assert r.candidates("d1", "read") == [miio, hub]
    assert r.candidates("d1", "write") == [hub, miio]
    assert r.candidates("d1") == [miio, hub]            # default op is read


def test_op_latency_falls_back_to_path_op_then_device(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1", "d2"]}), (K.MIIO_LAN, {"reach": ["d1", "d2"]}))
    _feed(r, hub, "d2", "write", 40.0)                 # (path, op) window from another device
    _feed(r, miio, "d2", "write", 4.0)
    for t in (hub, miio):                              # mirror into (path, op) aggregates
        for _ in range(5):
            r._nostats(r.name_of(t), "write").add_latency(40.0 if t is hub else 4.0)
    assert r.candidates("d1", "write") == [miio, hub]
    assert r._latency_src(hub, "d1", "p50", "write")[1] == "path_op"
    assert r._latency_src(hub, "d2", "p50", "write")[1] == "device_op"
    assert r._latency_src(hub, "d1", "p50", "action")[1] == "none"


async def test_attempt_records_per_op(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    await r.get_props([KEY])
    await r.set_props([PropValue(KEY, 1)])
    await r.call_action(ActionCall("d1", 3, 1))
    ops = r.metrics("d1")["xiaomihub"]["ops"]
    assert {op: ops[op]["ok"] for op in ops} == {"read": 1, "write": 1, "action": 1}
    assert ops["read"]["fail_rate"] == 0.0


async def test_flaky_path_demoted_then_recovers(bus, clock):
    cfg = RouterConfig(breaker_failures=100, demote_min_attempts=5, demote_fail_rate=0.3,
                       failure_memory=60.0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    # alternate: fail, ok, fail, ok, fail -> 3/5 failed, never 3 in a row
    for i in range(5):
        hub.fail = TransportError if i % 2 == 0 else None
        await r.get_props([KEY])
    hub.fail = None
    assert r.candidates("d1", "read") == [miio, hub]
    assert r.candidates("d1", "write") == [hub, miio]   # writes have their own record
    n = len(hub.calls)
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN and len(hub.calls) == n
    clock.advance(61)                                  # failures age out
    assert r.candidates("d1", "read") == [hub, miio]


async def test_demoted_path_still_used_when_nothing_else_works(bus, clock):
    cfg = RouterConfig(breaker_failures=100, demote_min_attempts=2)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    hub.fail = TransportError
    for _ in range(2):
        await r.get_props([KEY])
    hub.fail = None
    miio.fail = TransportError
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.XIAOMIHUB


# ---------------------------------------------------------------- push preference
def _push_fake(kind, bus, **kw):
    from .fakes import FakeTransport

    class PushFake(FakeTransport):
        @property
        def supports_push(self):
            return True
    return PushFake(kind, bus, **kw)


def _mk_push(bus, clock, cfg=None):
    from unihome.router import TransportRouter

    from .fakes import FakeTransport
    hub = FakeTransport(K.XIAOMIHUB, bus)               # no push
    central = _push_fake(K.CENTRAL_MIPS, bus)
    return TransportRouter([hub, central], bus, config=cfg or RouterConfig(), clock=clock), hub, central


def test_push_path_preferred_for_reads_only(bus, clock):
    from unihome.core.bus import PROP
    r, hub, central = _mk_push(bus, clock)
    assert r.candidates("d1", "read") == [hub, central]
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    assert r.candidates("d1", "read") == [central, hub]
    assert r.candidates("d1", "write") == [hub, central]
    assert r.push_sources("d1") == [K.CENTRAL_MIPS]
    clock.advance(601)                                  # push went stale
    assert r.candidates("d1", "read") == [hub, central]
    assert r.push_sources("d1") == []


def test_poll_results_are_not_push(bus, clock):
    from unihome.core.bus import PROP
    r, hub, central = _mk_push(bus, clock)
    bus.publish(PROP, PropValue(KEY, 1, source=K.XIAOMIHUB))  # hub has no push: a poll
    assert r.push_sources("d1") == []
    bus.publish(PROP, PropValue(KEY, 1, source=K.BLE))        # not a router path: push
    assert r.push_sources("d1") == [K.BLE]


def test_push_preference_can_be_turned_off(bus, clock):
    from unihome.core.bus import PROP
    r, hub, central = _mk_push(bus, clock, RouterConfig(prefer_push_reads=False))
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    assert r.candidates("d1", "read") == [hub, central]


def test_event_lateness_per_source(bus, clock):
    from unihome.core.bus import EVENT
    from unihome.core.types import Event
    r, hub, central = _mk_push(bus, clock)
    for _ in range(3):
        bus.publish(EVENT, Event("d1", 4, 1, source=K.CENTRAL_MIPS))
        clock.advance(0.2)
        bus.publish(EVENT, Event("d1", 4, 1, source=K.CLOUD_MQTT))
        clock.advance(5)
    ev_c = r._op_stats[("central_mips", "d1", "event")]
    ev_m = r._op_stats[("cloud_mqtt", "d1", "event")]
    assert ev_c.ok == 3 and ev_c.p50() == 0.0
    assert abs(ev_m.p50() - 200.0) < 1e-6
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CENTRAL_MIPS))
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CENTRAL_MIPS))   # same path twice: 2 events
    assert ev_c.p50() == 0.0 and ev_c.ok == 5


async def test_stop_unsubscribes_bus(bus, clock):
    from unihome.core.bus import PROP
    r, hub, central = _mk_push(bus, clock)
    await r.stop()
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    assert r.push_sources("d1") == []


# ---------------------------------------------------------------- actions never fail over on timeout
import pytest  # noqa: E402


@pytest.mark.parametrize("exc", [
    TimeoutError("t"),
    TransportError("miio d1: no reply (call_action: TimeoutError)"),
    TransportError("aqara lan: timeout waiting for write_ack"),
    TransportError("action timed out"),
])
async def test_transport_timeouts_stop_action_failover(bus, exc):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = exc
    with pytest.raises(TransportError):
        await r.call_action(ActionCall("d1", 3, 1))
    assert miio.calls == []


async def test_timeout_in_cause_chain_stops_action_failover(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    try:
        raise TimeoutError()
    except TimeoutError as inner:
        err = TransportError("link: no answer")
        err.__cause__ = inner
    hub.fail = err
    with pytest.raises(TransportError):
        await r.call_action(ActionCall("d1", 3, 1))
    assert miio.calls == []


async def test_refused_action_still_fails_over(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = TransportError("not connected")
    assert (await r.call_action(ActionCall("d1", 3, 1)))["via"] == "miio_lan"


async def test_read_timeout_text_still_fails_over(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    hub.fail = TransportError("get timed out")
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN


# ---------------------------------------------------------------- per-path tuning
import asyncio  # noqa: E402
import time  # noqa: E402


def test_adaptive_read_timeout_from_measured_p99(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    assert r.attempt_timeout(hub, "d1", "read", has_next=True) == 10.0   # not measured yet
    _feed(r, hub, "d1", "read", 50.0, n=20)
    assert r.attempt_timeout(hub, "d1", "read", has_next=True) == 0.75   # floor beats 4 x 50 ms
    _feed(r, hub, "d1", "read", 400.0, n=20)
    assert r.attempt_timeout(hub, "d1", "read", has_next=True) == 1.6    # 4 x p99
    assert r.attempt_timeout(hub, "d1", "read", has_next=False) == 10.0  # last path: full cap
    assert r.attempt_timeout(hub, "d1", "write", has_next=True) == 10.0  # writes keep the cap
    assert r.attempt_timeout(hub, "d1", "action", has_next=True) == 10.0
    _feed(r, hub, "d1", "read", 9000.0, n=40)
    assert r.attempt_timeout(hub, "d1", "read", has_next=True) == 10.0   # never above the cap


def test_timeout_floor_per_kind(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    for t in (hub, miio, cloud):
        _feed(r, t, "d1", "read", 1.0, n=20)
    got = [r.attempt_timeout(t, "d1", "read", True) for t in (hub, miio, cloud)]
    assert got == [0.75, 1.0, 2.0]
    r.config.adaptive_read_timeout = False
    assert r.attempt_timeout(hub, "d1", "read", True) == 10.0


async def test_stalled_read_fails_over_at_adaptive_timeout(bus):
    cfg = RouterConfig(hedge_reads=False, timeout_floor_by_kind={K.GATEWAY_ROOT: 0.05})
    r, (gw, miio) = mk(bus, (K.GATEWAY_ROOT, {}), (K.MIIO_LAN, {}), config=cfg)
    for _ in range(24):                              # 20+ on gw (one read is an exploration)
        await r.get_props([KEY])
    gw.delay = 2.0
    t0 = time.monotonic()
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN
    assert time.monotonic() - t0 < 0.5


async def test_hedging_on_by_default_between_local_paths(bus):
    r, (gw, miio) = mk(bus, (K.GATEWAY_ROOT, {}), (K.MIIO_LAN, {}))
    assert r.config.hedge_reads
    for _ in range(5):
        await r.get_props([KEY])
    gw.delay = 0.5                                   # p95 is ~0 ms -> hedge at the 5 ms floor
    t0 = time.monotonic()
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.MIIO_LAN and time.monotonic() - t0 < 0.3
    assert r.metrics("d1")["miio_lan"]["ops"]["read"]["hedge_wins"] == 1


async def test_no_hedge_into_cloud_by_default(bus):
    r, (hub, cloud) = mk(bus, (K.XIAOMIHUB, {"delay": 0.08}), (K.CLOUD_HTTP, {}))
    (pv,) = await r.get_props([KEY])
    assert pv.source is K.XIAOMIHUB and cloud.calls == []
    r.config.hedge_to_cloud = True
    r.config.hedge_default_delay = 0.01
    r._reads.clear()
    (pv,) = await r.get_props([KEY2])
    assert pv.source is K.CLOUD_HTTP


async def test_timeout_still_applies_when_hedge_skipped(bus):
    cfg = RouterConfig(attempt_timeout=0.05)
    r, (hub, cloud) = mk(bus, (K.XIAOMIHUB, {"delay": 1.0}), (K.CLOUD_HTTP, {}), config=cfg)
    (pv,) = await asyncio.wait_for(r.get_props([KEY]), 0.5)
    assert pv.source is K.CLOUD_HTTP


# ---------------------------------------------------------------- explain
async def test_explain_local_with_reasons(bus):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}))
    for _ in range(3):
        await r.get_props([KEY])
    ex = r.explain("d1")
    assert ex["badge"] == "local" and ex["path"] == "xiaomihub" and ex["pinned"] is None
    assert ex["reason"]["code"] == "local_first"
    assert ex["reason"]["text_zh"].startswith("本地路径")
    rd = ex["ops"]["read"]
    assert rd["order"] == ["xiaomihub", "miio_lan", "cloud_http"]
    row = rd["paths"][0]
    assert row["why"] == ["priority"] and row["latency_from"] == "device_op" and row["samples"] == 3
    assert row["hedge_s"] is not None                   # miio is local: hedge allowed
    assert rd["paths"][1]["hedge_s"] is None            # next is cloud: no hedge
    assert rd["paths"][2]["timeout_from"] == "cap"
    assert "unmeasured" in rd["paths"][1]["why"]
    assert set(ex["ops"]) == {"read", "write", "action", "event"}


def test_explain_faster_and_demoted_and_pinned(bus, clock):
    cfg = RouterConfig(demote_min_attempts=2)
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}),
                               config=cfg, clock=clock)
    _feed(r, hub, "d1", "write", 30.0)
    _feed(r, miio, "d1", "write", 3.0)
    ex = r.explain("d1")
    assert ex["path"] == "miio_lan" and ex["reason"]["code"] == "faster"
    assert "faster" in ex["ops"]["write"]["paths"][0]["why"]
    for t in (hub, miio):
        s = r._ostats(r.name_of(t), "d1", "write")
        s.add_outcome(False, clock())
        s.add_outcome(False, clock())
    ex = r.explain("d1")
    assert ex["badge"] == "cloud" and ex["path"] == "cloud_http"
    assert ex["reason"]["code"] == "cloud_only"
    assert "xiaomihub" in ex["reason"]["text_en"] and "本地" in ex["reason"]["text_zh"]
    assert ex["ops"]["write"]["paths"][1]["fail_rate"] == 1.0
    r.pin("d1", "miio_lan")
    ex = r.explain("d1")
    assert ex["pinned"] == "miio_lan" and ex["reason"]["code"] == "pinned"


def test_explain_circuit_open_and_no_path(bus, clock):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), clock=clock)
    r._breaker(hub, "d1").force_open()
    ex = r.explain("d1")
    assert ex["reason"]["code"] == "all_down"
    assert ex["ops"]["write"]["paths"][0]["circuit"] == "open"
    ex = r.explain("nope")
    assert ex["badge"] is None and ex["reason"]["code"] == "no_path"


def test_explain_push_only_device(bus, clock):
    from unihome.core.bus import EVENT, PROP
    from unihome.core.types import Event
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"reach": []}), clock=clock)
    bus.publish(PROP, PropValue(KEY, 1, source=K.BLE))
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CLOUD_MQTT))
    clock.advance(0.1)
    bus.publish(EVENT, Event("d1", 4, 1, source=K.BLE))
    ex = r.explain("d1")
    assert ex["badge"] == "cloud" and ex["reason"]["code"] == "push_only"
    ev = ex["ops"]["event"]
    assert ev["order"] == ["cloud_mqtt", "ble"]          # cloud delivered it first
    assert ev["sources"][1]["late_p50_ms"] == 100.0
    assert ev["sources"][0]["events"] == 1 and ev["sources"][1]["pushes"] == 2


async def test_snapshot_carries_badge(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    await r.get_props([KEY])
    snap = r.snapshot()["d1"]
    assert snap["badge"] == "local" and snap["reason"]["code"] == "local_first"


def test_timeout_floor_by_instance_name(bus):
    cfg = RouterConfig(timeout_floor_by_name={"miio_lan#2": 0.3})
    r, (hub, m1, m2) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.MIIO_LAN, {}), config=cfg)
    for t in (m1, m2):
        _feed(r, t, "d1", "read", 1.0, n=20)
    assert r.attempt_timeout(m1, "d1", "read", True) == 1.0
    assert r.attempt_timeout(m2, "d1", "read", True) == 0.3


# ---------------------------------------------------------------- exploration
async def test_exploration_measures_unused_local_path(bus):
    cfg = RouterConfig(hedge_reads=False, explore_every=4, min_samples=2)
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {"delay": 0.02}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}),
                               config=cfg)
    for _ in range(8):
        await r.get_props([KEY])
    assert len([c for c in miio.calls if c[0] == "get"]) == 2   # reads 4 and 8
    assert cloud.calls == []                                     # never explores the cloud
    assert r.metrics("d1")["miio_lan"]["ops"]["read"]["explored"] == 2
    assert r.candidates("d1", "read")[0] is miio                 # learned: > 2x faster


async def test_exploration_skips_pinned_and_measured(bus, clock):
    cfg = RouterConfig(hedge_reads=False, explore_every=2, min_samples=1)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    for _ in range(4):
        await r.get_props([KEY])
    assert len(miio.calls) == 1                                  # measured once, then fresh
    clock.advance(301)                                           # stale again
    for _ in range(2):
        await r.get_props([KEY])
    assert len(miio.calls) == 2
    r.pin("d1", K.XIAOMIHUB)
    clock.advance(301)
    for _ in range(4):
        await r.get_props([KEY])
    assert len(miio.calls) == 2
