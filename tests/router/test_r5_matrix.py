"""R5 route: one test per routing decision.

Axes: operation (read / write / action), failure type, flapping paths, pins, hedging
on and off, timeouts per path kind. Every failure case runs through both routing loops
(inline when hedging is off, task loop when it is on).
"""
import asyncio
import time

import pytest

from unihome.core.bus import AVAILABILITY
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind as K
from unihome.router import BreakerState, NoRoute, RouterConfig
from unihome.router.config import DEFAULT_TIMEOUT_FLOOR
from unihome.transports.base import NotSupported, TransportError

from .test_router import KEY, mk

OPS = ("read", "write", "action")
ACT = ActionCall("d1", 3, 1)


async def do(r, op, value=1):
    """Run one routed op; return the path kind that answered."""
    if op == "read":
        r._reads.clear()
        (pv,) = await r.get_props([KEY])
        return pv.source
    if op == "write":
        (pv,) = await r.set_props([PropValue(KEY, value)])
        return pv.source
    res = await r.call_action(ACT)
    return K(res["via"])


def calls(t, op):
    name = {"read": "get", "write": "set", "action": "action"}[op]
    return sum(1 for c in t.calls if c[0] == name)


def feed(r, t, op, ms, n=5, did="d1"):
    for _ in range(n):
        r._ostats(r.name_of(t), did, op).add_latency(ms)


# ================================================================ per operation
@pytest.mark.parametrize("op", OPS)
async def test_each_op_follows_its_own_latency(bus, op):
    cfg = RouterConfig(hedge_reads=False, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    feed(r, hub, op, 40.0)
    feed(r, miio, op, 4.0)
    for other in OPS:
        if other != op:
            feed(r, hub, other, 4.0)
            feed(r, miio, other, 40.0)
    assert r.candidates("d1", op) == [miio, hub]
    for other in OPS:
        if other != op:
            assert r.candidates("d1", other) == [hub, miio]
    assert await do(r, op) is K.MIIO_LAN
    assert calls(hub, op) == 0


@pytest.mark.parametrize("op", OPS)
async def test_each_op_records_only_its_own_window(bus, op):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    await do(r, op)
    ops = r.metrics("d1")["xiaomihub"]["ops"]
    assert list(ops) == [op] and ops[op]["ok"] == 1 and ops[op]["samples"] == 1


@pytest.mark.parametrize("op", OPS)
def test_two_x_rule_per_op(bus, op):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    feed(r, hub, op, 20.0)
    feed(r, miio, op, 10.0)                       # exactly 2x: priority wins
    assert r.candidates("d1", op)[0] is hub
    feed(r, miio, op, 9.0, n=10)                  # p50 now 9 ms: more than 2x
    assert r.candidates("d1", op)[0] is miio


def test_faster_path_with_half_open_circuit_not_promoted(bus, clock):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), clock=clock)
    feed(r, hub, "write", 40.0)
    feed(r, miio, "write", 1.0)
    r._breaker(miio, "d1").force_open()
    clock.advance(10)
    assert r._breaker(miio, "d1").state is BreakerState.HALF_OPEN
    assert r.candidates("d1", "write") == [hub, miio]


# ================================================================ per failure type
FAILURES = {
    "transport_error": (TransportError, "error"),
    "unexpected": (RuntimeError, "error"),
    "not_supported": (NotSupported, "unsupported"),
    "transport_timeout_text": (TransportError("miio d1: no reply (get: TimeoutError)"), "error"),
    "router_timeout": ("delay", "timeout"),
}
# does the router try the next path after this failure, per op?
FAILS_OVER = {
    ("action", "router_timeout"): False,
    ("action", "transport_timeout_text"): False,
}


@pytest.mark.parametrize("hedge", [False, True], ids=["inline", "tasks"])
@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("failure", list(FAILURES))
async def test_failure_type_matrix(bus, op, failure, hedge):
    exc, counter = FAILURES[failure]
    cfg = RouterConfig(attempt_timeout=0.03, hedge_reads=hedge, hedge_default_delay=1.0,
                       explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    if exc == "delay":
        hub.delay = 0.5
    else:
        hub.fail = exc
    fails_over = FAILS_OVER.get((op, failure), True)
    if fails_over:
        assert await do(r, op) is K.MIIO_LAN
    else:
        with pytest.raises(TransportError):
            await do(r, op)
        assert calls(miio, op) == 0
    m = r.metrics("d1")["xiaomihub"]
    assert m[counter] == 1 and m["ops"][op][counter] == 1
    br = r._breaker(hub, "d1")
    assert br.state is BreakerState.CLOSED
    assert br._consecutive == (0 if failure == "not_supported" else 1)
    fr = m["ops"][op]["fail_rate"]
    assert fr == (None if failure == "not_supported" else 1.0)


@pytest.mark.parametrize("hedge", [False, True], ids=["inline", "tasks"])
@pytest.mark.parametrize("op", OPS)
async def test_all_paths_fail(bus, op, hedge):
    cfg = RouterConfig(hedge_reads=hedge)
    r, ts = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    for t in ts:
        t.fail = TransportError
    with pytest.raises(TransportError, match="all paths failed"):
        await do(r, op)


@pytest.mark.parametrize("hedge", [False, True], ids=["inline", "tasks"])
@pytest.mark.parametrize("op", OPS)
async def test_all_not_supported(bus, op, hedge):
    cfg = RouterConfig(hedge_reads=hedge)
    r, ts = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    for t in ts:
        t.fail = NotSupported
    with pytest.raises(NotSupported):
        await do(r, op)


@pytest.mark.parametrize("hedge", [False, True], ids=["inline", "tasks"])
@pytest.mark.parametrize("op", OPS)
async def test_every_circuit_open_is_no_route(bus, clock, op, hedge):
    cfg = RouterConfig(hedge_reads=hedge)
    r, ts = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    for t in ts:
        r._breaker(t, "d1").force_open()
    with pytest.raises(NoRoute, match="circuit is open"):
        await do(r, op)
    assert all(t.calls == [] for t in ts)
    assert r.metrics("d1")["xiaomihub"]["ops"][op]["skipped_open"] == 1


async def test_action_timeout_on_hedge_loop_does_not_fail_over(bus):
    # hedge loop with an action is impossible (actions are never hedged); a read with
    # timeout_failover=False through the task loop covers the stop branch
    cfg = RouterConfig(attempt_timeout=0.02)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.5}), (K.MIIO_LAN, {}), config=cfg)
    with pytest.raises(TransportError):
        await r._route("d1", "get_props", lambda tr: tr.get_props([KEY]), hedge=True,
                       timeout_failover=False)
    assert miio.calls == []


# ================================================================ flapping paths
async def test_flapping_path_demoted_without_opening_circuit(bus, clock):
    cfg = RouterConfig(hedge_reads=False, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    for i in range(6):                                   # ok, fail, ok, fail, ...
        hub.fail = TransportError if i % 2 else None
        await do(r, "read")
        clock.advance(1)
    hub.fail = None
    assert r._breaker(hub, "d1").state is BreakerState.CLOSED
    assert r.candidates("d1", "read") == [miio, hub]
    ex = r.explain("d1")["ops"]["read"]["paths"]
    assert ex[1]["name"] == "xiaomihub" and "demoted_failures" in ex[1]["why"]
    assert ex[1]["fail_rate"] == 0.4                     # 6th read already went to miio


async def test_flapping_path_recovers_as_successes_dilute(bus, clock):
    cfg = RouterConfig(hedge_reads=False, explore_every=0, demote_fail_rate=0.3)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    s = r._ostats("xiaomihub", "d1", "read")
    for ok in (False, True, False, True, True):
        s.add_outcome(ok, clock())
    assert r.candidates("d1", "read")[0] is miio          # 2/5 = 40%
    for _ in range(2):
        s.add_outcome(True, clock())
    assert r.candidates("d1", "read")[0] is hub           # 2/7 = 29%


async def test_flapping_availability_drives_circuit(bus, clock):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), clock=clock)
    for online in (False, True, False, True, False):
        bus.publish(AVAILABILITY, ("d1", online, K.XIAOMIHUB))
        first = r.candidates("d1", "write")[0]
        assert first is (hub if online else miio)
    assert r._breaker(hub, "d1").trips == 3
    bus.publish(AVAILABILITY, "garbage")                  # ignored
    bus.publish(AVAILABILITY, ("d1", True, K.CLOUD_HTTP))  # no such path: ignored


async def test_flapping_half_open_probe_doubles_cooldown(bus, clock):
    cfg = RouterConfig(breaker_failures=1, breaker_cooldown=5, breaker_max_cooldown=12,
                       hedge_reads=False, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    hub.fail = TransportError
    await do(r, "read")                                   # trips, cooldown 5
    br = r._breaker(hub, "d1")
    for want in (10, 12, 12):                             # probe fails: 10, then capped 12
        clock.advance(br._cur_cooldown)
        assert br.state is BreakerState.HALF_OPEN
        await do(r, "read")
        assert br.state is BreakerState.OPEN and br._cur_cooldown == want
    hub.fail = None
    clock.advance(12)
    assert await do(r, "read") is K.XIAOMIHUB             # probe ok: closed again
    assert br.state is BreakerState.CLOSED and br._cur_cooldown == 5


async def test_half_open_allows_one_probe_at_a_time(bus, clock):
    cfg = RouterConfig(hedge_reads=False, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    r._breaker(hub, "d1").force_open()
    clock.advance(10)
    a = asyncio.ensure_future(r.call_action(ACT))
    await asyncio.sleep(0.01)
    b = await r.call_action(ActionCall("d1", 3, 2))       # probe busy: skip to miio
    assert b["via"] == "miio_lan"
    assert (await a)["via"] == "xiaomihub"


# ================================================================ pinned paths
@pytest.mark.parametrize("op", OPS)
async def test_pin_beats_faster_push_and_demotion(bus, clock, op):
    from .test_r5_ops import _push_fake
    from .fakes import FakeTransport
    from unihome.router import TransportRouter
    from unihome.core.bus import PROP
    hub = FakeTransport(K.XIAOMIHUB, bus)
    central = _push_fake(K.CENTRAL_MIPS, bus)
    cloud = FakeTransport(K.CLOUD_HTTP, bus)
    r = TransportRouter([hub, central, cloud], bus, config=RouterConfig(explore_every=0),
                        clock=clock)
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    feed(r, central, op, 1.0)
    feed(r, cloud, op, 500.0)
    s = r._ostats("cloud_http", "d1", op)
    for _ in range(5):
        s.add_outcome(False, clock())                    # cloud is demoted too
    r.pin("d1", K.CLOUD_HTTP)
    assert r.candidates("d1", op)[0] is cloud
    assert await do(r, op) is K.CLOUD_HTTP
    ex = r.explain("d1")["ops"][op]["paths"][0]
    assert ex["why"] == ["pinned"]


@pytest.mark.parametrize("op", OPS)
async def test_open_pinned_path_falls_back_but_leads_open_group(bus, clock, op):
    r, (hub, miio, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), (K.CLOUD_HTTP, {}),
                               clock=clock)
    r.pin("d1", "cloud_http")
    for t in (hub, cloud):
        r._breaker(t, "d1").force_open()
    assert r.candidates("d1", op) == [miio, cloud, hub]
    assert await do(r, op) is K.MIIO_LAN


async def test_pin_then_hedge_goes_to_next_local(bus):
    cfg = RouterConfig(hedge_default_delay=0.01, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {"delay": 0.5}), config=cfg)
    r.pin("d1", "miio_lan")
    t0 = time.monotonic()
    assert await do(r, "read") is K.XIAOMIHUB
    assert time.monotonic() - t0 < 0.3


def test_pin_rejects_unreachable_and_unknown(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1"]}))
    with pytest.raises(ValueError):
        r.pin("d2", K.XIAOMIHUB)
    with pytest.raises(ValueError):
        r.pin("d1", "nope")
    assert r.pin("d1", "") is None


# ================================================================ hedging on / off
async def test_hedge_off_waits_for_slow_primary(bus):
    cfg = RouterConfig(hedge_reads=False, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {}), config=cfg)
    assert await do(r, "read") is K.XIAOMIHUB
    assert miio.calls == []


async def test_hedge_on_fires_after_delay_and_wins(bus):
    cfg = RouterConfig(hedge_default_delay=0.01, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.3}), (K.MIIO_LAN, {}), config=cfg)
    assert await do(r, "read") is K.MIIO_LAN
    m = r.metrics("d1")
    assert m["miio_lan"]["hedged"] == 1 and m["miio_lan"]["hedge_wins"] == 1
    assert m["xiaomihub"]["cancelled"] == 1               # loser cancelled, not failed
    assert r._breaker(hub, "d1")._consecutive == 0


async def test_hedge_not_fired_when_primary_is_fast(bus):
    cfg = RouterConfig(hedge_default_delay=0.2, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.01}), (K.MIIO_LAN, {}), config=cfg)
    assert await do(r, "read") is K.XIAOMIHUB
    assert miio.calls == []


async def test_hedge_primary_wins_against_slower_hedge(bus):
    cfg = RouterConfig(hedge_default_delay=0.01, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {"delay": 0.5}), config=cfg)
    assert await do(r, "read") is K.XIAOMIHUB
    assert r.metrics("d1")["miio_lan"]["cancelled"] == 1


async def test_hedge_both_fail(bus):
    cfg = RouterConfig(hedge_default_delay=0.005, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}), (K.MIIO_LAN, {}), config=cfg)
    hub.fail = miio.fail = TransportError
    with pytest.raises(TransportError, match="all paths failed"):
        await do(r, "read")


async def test_hedge_into_open_circuit_skipped(bus, clock):
    cfg = RouterConfig(hedge_default_delay=0.005, explore_every=0)
    r, (hub, miio, gw) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {}),
                            (K.GATEWAY_ROOT, {}), config=cfg, clock=clock)
    r._breaker(gw, "d1").force_open()
    assert await do(r, "read") is K.MIIO_LAN


async def test_hedge_only_open_paths_left(bus, clock):
    cfg = RouterConfig(hedge_default_delay=0.005, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}), (K.MIIO_LAN, {}), config=cfg, clock=clock)
    r._breaker(miio, "d1").force_open()                   # open paths sort last
    assert await do(r, "read") is K.XIAOMIHUB
    assert miio.calls == []


async def test_hedged_not_supported_then_next(bus):
    cfg = RouterConfig(hedge_default_delay=0.005, explore_every=0)
    r, (hub, miio, gw) = mk(bus, (K.XIAOMIHUB, {"delay": 0.2}), (K.GATEWAY_ROOT, {}),
                            (K.MIIO_LAN, {}), config=cfg)
    miio.fail = NotSupported                               # gateway_root is 2nd by priority
    gw.fail = NotSupported
    assert await do(r, "read") is K.XIAOMIHUB


@pytest.mark.parametrize("op", ("write", "action"))
async def test_never_hedge_writes_or_actions(bus, op):
    cfg = RouterConfig(hedge_default_delay=0.001, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}), (K.MIIO_LAN, {}), config=cfg)
    assert await do(r, op) is K.XIAOMIHUB
    assert miio.calls == []


async def test_hedge_delay_clamped_and_per_op(bus):
    cfg = RouterConfig(hedge_min_delay=0.01, hedge_max_delay=0.5)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    assert r._hedge_delay(hub, "d1") == 0.05                  # default before p95
    feed(r, hub, "read", 1.0)
    assert r._hedge_delay(hub, "d1", "read") == 0.01          # clamped up
    feed(r, hub, "read", 9000.0, n=50)
    assert r._hedge_delay(hub, "d1", "read") == 0.5           # clamped down
    feed(r, hub, "write", 100.0)
    assert r._hedge_delay(hub, "d1", "write") == pytest.approx(0.1)


# ================================================================ timeouts per path
@pytest.mark.parametrize("kind", list(DEFAULT_TIMEOUT_FLOOR))
def test_floor_per_kind(bus, kind):
    other = K.CLOUD_HTTP if kind is not K.CLOUD_HTTP else K.XIAOMIHUB
    r, (t, _) = mk(bus, (kind, {}), (other, {}))
    feed(r, t, "read", 1.0, n=20)
    assert r.attempt_timeout(t, "d1", "read", True) == DEFAULT_TIMEOUT_FLOOR[kind]
    feed(r, t, "read", 2000.0, n=200)                     # 4 x 2 s = 8 s > every floor
    assert r.attempt_timeout(t, "d1", "read", True) == 8.0


def test_unknown_kind_floor_defaults_to_one_second():
    assert RouterConfig(timeout_floor_by_kind={}).timeout_floor(K.XIAOMIHUB) == 1.0


def test_cap_per_kind_override(bus):
    cfg = RouterConfig(attempt_timeout_by_kind={K.CLOUD_HTTP: 3.0})
    r, (hub, cloud) = mk(bus, (K.XIAOMIHUB, {}), (K.CLOUD_HTTP, {}), config=cfg)
    for op in OPS:
        assert r.attempt_timeout(cloud, "d1", op) == 3.0
        assert r.attempt_timeout(hub, "d1", op) == 10.0
    feed(r, cloud, "read", 1000.0, n=20)                  # adaptive 4 s, capped at 3 s
    assert r.attempt_timeout(cloud, "d1", "read", True) == 3.0


def test_adaptive_needs_min_samples_and_uses_path_op_window(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1", "d2"]}), (K.MIIO_LAN, {}))
    feed(r, hub, "read", 500.0, n=19)
    assert r.attempt_timeout(hub, "d1", "read", True) == 10.0
    for _ in range(20):
        r._nostats("xiaomihub", "read").add_latency(500.0)
    assert r.attempt_timeout(hub, "d2", "read", True) == 2.0   # (path, op) window


async def test_no_timeout_when_cap_is_none(bus):
    cfg = RouterConfig(attempt_timeout=None, hedge_reads=False)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.02}), config=cfg)
    assert r.attempt_timeout(hub, "d1", "read", True) is None
    assert await do(r, "read") is K.XIAOMIHUB


@pytest.mark.parametrize("op", ("write", "action"))
async def test_slow_write_or_action_not_cut_by_adaptive_timeout(bus, op):
    cfg = RouterConfig(hedge_reads=False, explore_every=0, timeout_floor_by_kind={K.XIAOMIHUB: 0.01})
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    feed(r, hub, op, 0.1, n=30)
    hub.delay = 0.1                                        # far above 4 x p99, below the cap
    assert await do(r, op) is K.XIAOMIHUB


async def test_last_path_read_keeps_cap(bus):
    cfg = RouterConfig(hedge_reads=False, timeout_floor_by_kind={K.XIAOMIHUB: 0.01})
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    feed(r, hub, "read", 0.1, n=30)
    hub.delay = 0.1
    assert await do(r, "read") is K.XIAOMIHUB


async def test_multi_device_read_routes_each_device(bus):
    cfg = RouterConfig(hedge_reads=False)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"reach": ["d1"]}), (K.MIIO_LAN, {"reach": ["d2"]}),
                        config=cfg)
    out = await r.get_props([KEY, PropKey("d2", 2, 1)])
    assert [pv.source for pv in out] == [K.XIAOMIHUB, K.MIIO_LAN]


# ================================================================ hedge only paths with a tail
def _tight(r, t, n=30, ms=2.0):
    for _ in range(n):
        r._ostats(r.name_of(t), "d1", "read").add_latency(ms)


async def test_tight_path_read_inline_without_hedge(bus):
    cfg = RouterConfig(hedge_default_delay=0.001, hedge_min_delay=0.001, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.03}), (K.MIIO_LAN, {}), config=cfg)
    _tight(r, hub)
    assert not r._has_tail(hub, "d1")
    assert r.explain("d1")["ops"]["read"]["paths"][0]["hedge_s"] is None
    assert await do(r, "read") is K.XIAOMIHUB and miio.calls == []
    assert r._has_tail(hub, "d1")                    # the 30 ms read is a tail now


async def test_tailed_path_is_hedged(bus):
    cfg = RouterConfig(hedge_min_delay=0.001, explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.2}), (K.MIIO_LAN, {}), config=cfg)
    _tight(r, hub, n=95)
    for _ in range(5):
        r._ostats("xiaomihub", "d1", "read").add_latency(50.0)   # p99 = 25 x p50
    assert r._has_tail(hub, "d1")
    assert await do(r, "read") is K.MIIO_LAN
    assert r.explain("d1")["ops"]["read"]["paths"][0]["hedge_s"] is not None


async def test_tail_ratio_zero_always_hedges(bus):
    cfg = RouterConfig(hedge_tail_ratio=0, hedge_default_delay=0.005, hedge_min_delay=0.001,
                       explore_every=0)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 0.2}), (K.MIIO_LAN, {}), config=cfg)
    _tight(r, hub)
    assert r._has_tail(hub, "d1")
    assert await do(r, "read") is K.MIIO_LAN


async def test_tight_path_stall_still_cut_by_adaptive_timeout(bus):
    cfg = RouterConfig(explore_every=0, timeout_floor_by_kind={K.XIAOMIHUB: 0.05})
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {"delay": 2.0}), (K.MIIO_LAN, {}), config=cfg)
    _tight(r, hub)
    t0 = time.monotonic()
    assert await do(r, "read") is K.MIIO_LAN
    assert time.monotonic() - t0 < 1.0
    assert r.metrics("d1")["xiaomihub"]["timeout"] == 1


def test_tail_shorter_than_hedge_delay_is_not_a_tail(bus):
    cfg = RouterConfig(hedge_min_delay=0.005)
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}), config=cfg)
    _tight(r, hub, n=95, ms=0.01)
    for _ in range(5):
        r._ostats("xiaomihub", "d1", "read").add_latency(1.0)    # 100 x p50 but 1 ms < 5 ms
    assert not r._has_tail(hub, "d1")
