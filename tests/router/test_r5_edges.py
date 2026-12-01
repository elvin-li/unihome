"""R5 route: edge cases (bad transports, cancellation, bounded memory, explain corners)."""
import asyncio
import logging

import pytest

from unihome.core.bus import EVENT, PROP
from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind as K
from unihome.router import BreakerState, CircuitBreaker, RouterConfig, TransportRouter

from .fakes import FakeTransport
from .test_r5_ops import _push_fake
from .test_router import KEY, KEY2, mk


# ---------------------------------------------------------------- setup / lifecycle
def test_set_priority_and_transports(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    assert r.transports == [hub, miio]
    r.set_priority(miio, 1)
    assert r.candidates("d1") == [miio, hub]
    r.set_priority(miio, None)
    assert r.candidates("d1") == [hub, miio]


def test_kind_without_priority_goes_last(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}),
                        config=RouterConfig(priority={K.MIIO_LAN: 5}))
    assert r._priority(hub) == 1000 and r.candidates("d1") == [miio, hub]


class _Broken(FakeTransport):
    async def start(self):
        raise OSError("no socket")

    async def stop(self):
        raise OSError("already gone")

    def can_reach(self, did):
        raise RuntimeError("bad reach")

    @property
    def supports_push(self):
        raise RuntimeError("bad flag")


async def test_broken_transport_is_contained(bus, caplog):
    bad = _Broken(K.XIAOMIHUB, bus)
    good = FakeTransport(K.MIIO_LAN, bus)
    r = TransportRouter([bad, good], bus)
    with caplog.at_level(logging.WARNING, logger="unihome.router"):
        await r.start()
        assert r.candidates("d1") == [good]
        assert r._is_push(bad) is False
        await r.stop()
    text = caplog.text
    assert "failed to start" in text and "failed to stop" in text and "can_reach failed" in text
    assert "no socket" not in text                  # only the exception type is logged


# ---------------------------------------------------------------- internals with defaults
async def test_attempt_default_timeout_and_unscoped_stats(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}))
    await r._attempt(hub, "d1", lambda tr: tr.get_props([KEY]))
    r._bump(hub, "d1", "explored")                  # no op: device + path windows only
    assert r.metrics("d1")["xiaomihub"]["explored"] == 1
    assert r.metrics("d1")["xiaomihub"]["ops"]["read"]["explored"] == 0
    assert r._latency(hub, "d1") is None            # below min_samples, no rtt
    hub.health.rtt_ms_ewma = 7.0
    assert r._latency_src(hub, "d1") == (7.0, "transport_rtt")


async def test_align_fills_missing_keys(bus):
    class Short(FakeTransport):
        async def get_props(self, keys):
            keys = list(keys)
            return [PropValue(key=keys[0], value=1)]
    r = TransportRouter([Short(K.XIAOMIHUB, bus)], bus)
    a, b = await r.get_props([KEY, KEY2])
    assert a.code == 0 and b.code == -1 and b.source is K.XIAOMIHUB


async def test_dedup_off_sends_every_read(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.01}), config=RouterConfig(dedup_reads=False))
    await asyncio.gather(r.get_props([KEY]), r.get_props([KEY]))
    assert len(hub.calls) == 2


# ---------------------------------------------------------------- cancellation
async def test_cancelled_shared_read_propagates(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.2}))
    caller = asyncio.ensure_future(r.get_props([KEY]))
    await asyncio.sleep(0.01)
    (shared,) = r._reads.values()
    shared.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert r._reads == {}


async def test_write_drops_reads_started_before_it(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.1}))
    rd = asyncio.ensure_future(r.get_props([KEY]))
    await asyncio.sleep(0.01)
    hub.delay = 0.01
    await r.set_props([PropValue(KEY, 5)])
    assert r._reads == {}                           # stale read no longer shared
    (pv,) = await rd                                # still completes for its caller
    assert pv.code == 0


async def test_cancelled_flush_cancels_writers(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.2}))
    w = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.01)
    r._last_batch["d1"].task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await w


async def test_writer_cancelled_while_write_in_flight(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}))
    first = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.01)
    a = asyncio.ensure_future(r.set_props([PropValue(KEY, 2)]))
    b = asyncio.ensure_future(r.set_props([PropValue(KEY2, 3)]))
    await asyncio.sleep(0.07)                       # a+b batch now in flight
    a.cancel()
    await first
    (pv,) = await b
    assert pv.code == 0
    with pytest.raises(asyncio.CancelledError):
        await a


async def test_failed_write_skips_cancelled_writer(bus):
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {"delay": 0.05}))
    first = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0.01)
    a = asyncio.ensure_future(r.set_props([PropValue(KEY, 2)]))
    b = asyncio.ensure_future(r.set_props([PropValue(KEY2, 3)]))
    await asyncio.sleep(0.06)
    hub.fail = __import__("unihome.transports.base", fromlist=["TransportError"]).TransportError
    a.cancel()
    await first
    with pytest.raises(Exception, match="all paths failed"):
        await b


async def test_batch_with_only_cancelled_writers_sends_nothing(bus):
    cfg = RouterConfig(coalesce_leading_edge=False, coalesce_window=0.02)
    r, (hub,) = mk(bus, (K.XIAOMIHUB, {}), config=cfg)
    w = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.sleep(0)
    w.cancel()
    await asyncio.sleep(0.05)
    assert hub.calls == [] and r._last_batch == {}


async def test_hedge_loop_cleans_up_tasks_that_finished_together(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}),
                        config=RouterConfig(hedge_default_delay=0.005, explore_every=0))
    gate = asyncio.Event()

    async def fn(t):
        await gate.wait()
        return t.kind

    route = asyncio.ensure_future(r._route("d1", "get_props", fn, hedge=True))
    await asyncio.sleep(0.03)                       # hedge launched, both waiting
    gate.set()
    res, t = await route
    assert res is t.kind


# ---------------------------------------------------------------- bounded memory
async def test_read_counter_is_bounded(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}))
    r._read_count.update({f"x{i}": 1 for i in range(65537)})
    await r.get_props([KEY])
    assert len(r._read_count) == 0


def test_push_table_is_bounded(bus, clock):
    r, hub, central = _push_pair(bus, clock)
    for i in range(65537):
        r._push[(K.CENTRAL_MIPS, f"x{i}")] = (0.0, 1)
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    assert len(r._push) == 65538 - 32768
    assert r.push_sources("d1") == [K.CENTRAL_MIPS]


def test_recent_events_table_is_bounded(bus, clock):
    r, hub, central = _push_pair(bus, clock)
    for i in range(4097):
        r._recent_events[(f"x{i}", 1, 1)] = (0.0, {K.CENTRAL_MIPS})
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CENTRAL_MIPS))
    assert list(r._recent_events) == [("d1", 4, 1)]


# ---------------------------------------------------------------- push signals
def _push_pair(bus, clock):
    hub = FakeTransport(K.XIAOMIHUB, bus)
    central = _push_fake(K.CENTRAL_MIPS, bus)
    return TransportRouter([hub, central], bus, clock=clock), hub, central


def test_bus_payloads_that_are_not_pushes_are_ignored(bus, clock):
    r, hub, central = _push_pair(bus, clock)
    bus.publish(PROP, "junk")
    bus.publish(PROP, PropValue(KEY, 1))                      # no source
    bus.publish(EVENT, "junk")
    bus.publish(EVENT, Event("d1", 4, 1))                     # no source
    bus.publish(EVENT, Event("d1", 4, 1, source=K.XIAOMIHUB))  # path without push
    assert r._push == {} and r._op_stats == {}


def test_event_after_dup_window_is_a_new_first_arrival(bus, clock):
    r, hub, central = _push_pair(bus, clock)
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CENTRAL_MIPS))
    clock.advance(5)
    bus.publish(EVENT, Event("d1", 4, 1, source=K.CLOUD_MQTT))
    assert r._op_stats[("cloud_mqtt", "d1", "event")].p50() == 0.0


# ---------------------------------------------------------------- exploration corners
async def test_exploration_skips_cloud_open_and_demoted(bus, clock):
    cfg = RouterConfig(hedge_reads=False, explore_every=1, demote_min_attempts=1)
    r = TransportRouter([], bus, config=cfg, clock=clock)
    hub, cloud, gw, miio = (FakeTransport(k, bus) for k in
                            (K.XIAOMIHUB, K.CLOUD_HTTP, K.GATEWAY_ROOT, K.MIIO_LAN))
    r.add_transport(hub)
    r.add_transport(cloud, priority=11)
    r.add_transport(gw)
    r.add_transport(miio)
    r._ostats("gateway_root", "d1", "read").add_outcome(False, clock())   # demoted
    await r.get_props([KEY])
    assert len(miio.calls) == 1 and cloud.calls == [] and gw.calls == []
    r._breaker(miio, "d1").force_open()
    r._reads.clear()
    await r.get_props([KEY2])                       # nothing explorable: normal order
    assert len(hub.calls) == 1


# ---------------------------------------------------------------- explain / metrics corners
def test_explain_push_reason_and_other_device_sources(bus, clock):
    r, hub, central = _push_pair(bus, clock)
    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    bus.publish(PROP, PropValue(PropKey("d2", 2, 1), 1, source=K.CENTRAL_MIPS))
    r.set_priority(central, 1)                      # central leads writes too
    ex = r.explain("d1")
    assert ex["path"] == "central_mips" and ex["reason"]["code"] == "push"
    assert [s["name"] for s in ex["ops"]["event"]["sources"]] == ["central_mips"]


def test_explain_fallback_reason(bus, clock):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {}),
                        config=RouterConfig(demote_min_attempts=1), clock=clock)
    for t in (hub, miio):
        r._ostats(r.name_of(t), "d1", "write").add_outcome(False, clock())
    ex = r.explain("d1")
    assert ex["reason"]["code"] == "fallback" and ex["badge"] == "local"


async def test_metrics_for_device_skips_unused_paths(bus):
    r, (hub, miio) = mk(bus, (K.XIAOMIHUB, {}), (K.MIIO_LAN, {"reach": ["d2"]}))
    await r.call_action(ActionCall("d1", 3, 1))
    assert list(r.metrics("d1")) == ["xiaomihub"]


# ---------------------------------------------------------------- breaker corners
def test_breaker_corners(clock):
    b = CircuitBreaker(failures=1, cooldown=5, max_cooldown=60, clock=clock)
    assert b.healthy
    b.record_failure()
    assert b.state is BreakerState.OPEN and not b.healthy
    b.record_failure()                               # failure while open: no extra trip
    b.force_open()                                   # already open: no extra trip
    assert b.trips == 1
