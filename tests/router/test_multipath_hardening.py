"""Tests for multipath hardening: silent blackhole prevention, write dedup/no-op guard,
smart exploration skip, forget_device cleanup, and transport normalization."""
from __future__ import annotations

import asyncio
import math

import pytest

from unihome.core.bus import PROP, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind as K
from unihome.router import BreakerState, PathStats, RouterConfig, TransportRouter
from unihome.transports.base import AmbiguousTransportError, NotSupported, TransportError
from unihome.transports.gateway_root.mqtt_bridge import (
    GatewayRootConfig,
    GatewayRootTransport,
)
from unihome.transports.miio_lan.transport import MiioLanTransport

from tests.gwroot.conftest import FakeMqttClient
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice

from .fakes import FakeTransport

DID = "d1"
KEY = PropKey(DID, 2, 1)
KEY2 = PropKey(DID, 2, 2)
ACT = ActionCall(DID, 3, 1)


class _CodeWriteTransport(FakeTransport):
    def __init__(self, kind: K, bus: EventBus, codes: dict[tuple[int, int], int], **kw) -> None:
        super().__init__(kind, bus, **kw)
        self._codes = dict(codes)

    async def set_props(self, values):
        values = list(values)
        await self._maybe("set", values)
        out = []
        for v in values:
            c = self._codes.get((v.key.siid, v.key.piid), 0)
            if c in (0, 1):
                self.store[v.key] = v.value
            out.append(PropValue(key=v.key, value=v.value, code=c, source=self.kind))
        return out


class _DictActionTransport(FakeTransport):
    def __init__(self, kind: K, bus: EventBus, reply: dict, **kw) -> None:
        super().__init__(kind, bus, **kw)
        self._reply = dict(reply)

    async def call_action(self, call: ActionCall) -> dict:
        await self._maybe("action", call)
        return dict(self._reply)


class _PushLocal(FakeTransport):
    def __init__(self, kind: K, bus: EventBus, *, push: bool = True, **kw) -> None:
        super().__init__(kind, bus, **kw)
        self._push_on = push

    @property
    def supports_push(self) -> bool:
        return self._push_on


# ------------------------------------------------------------------ Requirement 1: Zero blackholes
@pytest.mark.parametrize("code", [-4003, -4004, -32601, -4001])
async def test_set_props_unsupported_codes_failover_without_tripping_breaker(bus, code):
    prim = _CodeWriteTransport(K.XIAOMIHUB, bus, {(2, 1): code})
    backup = FakeTransport(K.CENTRAL_MIPS, bus)
    r = TransportRouter([prim, backup], bus, config=RouterConfig(breaker_failures=1))

    (pv,) = await r.set_props([PropValue(KEY, True)])
    assert pv.code == 0 and pv.source is K.CENTRAL_MIPS
    assert backup.store[KEY] is True
    assert r._breaker(prim, DID).state is BreakerState.CLOSED
    assert r.metrics(DID)["xiaomihub"]["unsupported"] == 1


@pytest.mark.parametrize("code", [-10006, -704042011, -704083036, -704001])
async def test_set_props_path_fail_codes_failover_and_count_failure(bus, code):
    prim = _CodeWriteTransport(K.CENTRAL_MIPS, bus, {(2, 1): code})
    backup = FakeTransport(K.CLOUD_HTTP, bus)
    r = TransportRouter([prim, backup], bus, config=RouterConfig(breaker_failures=1))

    (pv,) = await r.set_props([PropValue(KEY, 42)])
    assert pv.code == 0 and pv.source is K.CLOUD_HTTP
    assert backup.store[KEY] == 42
    assert r._breaker(prim, DID).state is BreakerState.OPEN
    assert r.metrics(DID)["central_mips"]["error"] == 1


async def test_set_props_partial_failure_retries_only_failed_items(bus):
    prim = _CodeWriteTransport(K.XIAOMIHUB, bus, {(2, 1): 0, (2, 2): -4004})
    backup = FakeTransport(K.MIIO_LAN, bus)
    r = TransportRouter([prim, backup], bus)

    res = await r.set_props([PropValue(KEY, True), PropValue(KEY2, 75)])
    assert [(pv.key, pv.code, pv.source) for pv in res] == [
        (KEY, 0, K.XIAOMIHUB),
        (KEY2, 0, K.MIIO_LAN),
    ]
    assert prim.store == {KEY: True}
    assert backup.store == {KEY2: 75}
    assert [v.key for v in backup.calls[0][1]] == [KEY2]


async def test_set_props_single_path_unsupported_vs_path_fail(bus):
    ro = _CodeWriteTransport(K.XIAOMIHUB, bus, {(2, 1): -4003})
    r_ro = TransportRouter([ro], bus)
    (pv,) = await r_ro.set_props([PropValue(KEY, True)])
    assert pv.code == -4003

    dead = _CodeWriteTransport(K.CENTRAL_MIPS, bus, {(2, 1): -704042011})
    r_dead = TransportRouter([dead], bus)
    with pytest.raises(TransportError):
        await r_dead.set_props([PropValue(KEY, True)])


@pytest.mark.parametrize(
    "reply,expect_breaker_open",
    [
        ({"did": DID, "code": -4003}, False),
        ({"did": DID, "code": -4004}, False),
        ({"code": -32601}, False),
        ({"code": -4001}, False),
        ({"did": DID, "code": -704042011}, False),
        ({"result": {"code": -704083036}}, False),
        ({"error": {"code": -4005, "message": "invalid param"}}, True),
    ],
)
async def test_call_action_error_dicts_failover(bus, reply, expect_breaker_open):
    prim = _DictActionTransport(K.CENTRAL_MIPS, bus, reply)
    backup = FakeTransport(K.CLOUD_HTTP, bus)
    r = TransportRouter([prim, backup], bus, config=RouterConfig(breaker_failures=1))

    res = await r.call_action(ACT)
    assert res["via"] == "cloud_http"
    assert (r._breaker(prim, DID).state is BreakerState.OPEN) is expect_breaker_open


async def test_call_action_ambiguous_hub_timeout_stops_failover(bus):
    prim = _DictActionTransport(K.CENTRAL_MIPS, bus, {"error": {"code": -10006, "message": "hub timeout"}})
    backup = FakeTransport(K.CLOUD_HTTP, bus)
    r = TransportRouter([prim, backup], bus, config=RouterConfig(breaker_failures=1))

    with pytest.raises(AmbiguousTransportError):
        await r.call_action(ACT)
    assert backup.calls == []
    assert r._breaker(prim, DID).state is BreakerState.OPEN


async def test_call_action_async_code_1_accepted(bus):
    prim = _DictActionTransport(K.CENTRAL_MIPS, bus, {"code": 1, "out": ["queued"]})
    backup = FakeTransport(K.CLOUD_HTTP, bus)
    r = TransportRouter([prim, backup], bus)
    res = await r.call_action(ACT)
    assert res["code"] == 1
    assert backup.calls == []


async def test_gateway_root_timeout_fails_over_and_error_not_cached(bus):
    client = FakeMqttClient()
    cfg = GatewayRootConfig(
        devices=[DeviceInfo(did="lumi.1", model="lumi.switch", protocol="zigbee")],
        set_timeout=0.05,
        get_timeout=0.05,
    )
    gw = GatewayRootTransport(bus, cfg, mqtt_client=client)
    backup = FakeTransport(K.CLOUD_HTTP, bus, reach=("lumi.1",))
    await gw.start()
    try:
        # Error response on write_rsp must NOT poison bridge cache.
        await client.feed(
            "zigbee/send",
            {"cmd": "write_rsp", "did": "lumi.1", "mi_spec": [{"siid": 2, "piid": 1, "code": -4003}]},
        )
        assert ("lumi.1", 2, 1) not in gw.bridge.cache

        r = TransportRouter([gw, backup], bus)
        (pv,) = await r.set_props([PropValue(PropKey("lumi.1", 2, 1), True)])
        assert pv.code == 0 and pv.source is K.CLOUD_HTTP
        assert backup.store[PropKey("lumi.1", 2, 1)] is True
    finally:
        await gw.stop()


async def test_miio_lan_dict_errors_normalized_for_router_failover(bus):
    class DictErrDevice(FakeDevice):
        def handle(self, method, params):
            if method == "set_properties":
                return {"result": {"did": "123456", "code": -704042011}}
            if method == "action":
                return {"result": {"did": "123456", "code": -4003}}
            return super().handle(method, params)

    dev = await DictErrDevice.create(did=123456)
    info = DeviceInfo(
        did="123456",
        model="fake.miot.v1",
        token=FAKE_TOKEN,
        ip="127.0.0.1",
        extra={"miio_port": dev.port},
    )
    miio = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=0.2, retries=0)
    backup = FakeTransport(K.CLOUD_HTTP, bus, reach=("123456",))
    await miio.start()
    try:
        # Direct call_action raises NotSupported for -4003 dict
        with pytest.raises(NotSupported):
            await miio.call_action(ActionCall("123456", 3, 1))
        # Direct set_props surfaces -704042011 rather than CODE_MISSING (-4005)
        direct_set = await miio.set_props([PropValue(PropKey("123456", 2, 1), True)])
        assert direct_set[0].code == -704042011
        # Routed through TransportRouter, both fail over to backup
        r = TransportRouter([miio, backup], bus)
        (w_pv,) = await r.set_props([PropValue(PropKey("123456", 2, 1), True)])
        assert w_pv.code == 0 and w_pv.source is K.CLOUD_HTTP
        act = await r.call_action(ActionCall("123456", 3, 1))
        assert act["via"] == "cloud_http"
    finally:
        await miio.stop()
        dev.close()


async def test_miio_lan_remove_device_cleans_waiters_and_uplink(bus):
    dev = await FakeDevice.create(did=5555)
    info = DeviceInfo(
        did="5555",
        model="fake.miot.v1",
        token=FAKE_TOKEN,
        ip="127.0.0.1",
        extra={"miio_port": dev.port},
    )
    miio = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=1.0, retries=0)
    await miio.start()
    try:
        loop = asyncio.get_running_loop()
        addr = miio._devs["5555"].addr
        hfut = loop.create_future()
        pfut = loop.create_future()
        miio._hello_wait[(addr, "5555")] = hfut
        miio._pending[(addr, 99)] = pfut
        miio._seen_uplink[("5555", 1)] = 10.0

        miio.remove_device("5555")
        assert ("5555", 1) not in miio._seen_uplink
        assert hfut.done() and isinstance(hfut.exception(), NotSupported)
        assert pfut.done() and isinstance(pfut.exception(), NotSupported)
    finally:
        await miio.stop()
        dev.close()


# ------------------------------------------------------------------ Requirement 2: Dedup & No-Op guard
async def test_inflight_identical_set_props_coalesced_to_single_transport_call(bus):
    t = FakeTransport(K.XIAOMIHUB, bus, delay=0.04)
    r = TransportRouter([t], bus)

    t1 = asyncio.ensure_future(r.set_props([PropValue(KEY, 55)]))
    await asyncio.sleep(0.01)  # t1 actively in flight
    t2 = asyncio.ensure_future(r.set_props([PropValue(KEY, 55)]))
    t3 = asyncio.ensure_future(r.set_props([PropValue(KEY, 55)]))

    res1, res2, res3 = await asyncio.gather(t1, t2, t3)
    sets = [c for c in t.calls if c[0] == "set"]
    assert len(sets) == 1
    assert all(res[0].code == 0 and res[0].value == 55 for res in (res1, res2, res3))


async def test_inflight_bool_int_mismatch_and_toggle_not_coalesced(bus):
    t = FakeTransport(K.XIAOMIHUB, bus, delay=0.03)
    r = TransportRouter([t], bus)

    # First write True; while in-flight, send False then True (genuine toggle)
    t1 = asyncio.ensure_future(r.set_props([PropValue(KEY, True)]))
    await asyncio.sleep(0.005)
    t2 = asyncio.ensure_future(r.set_props([PropValue(KEY, False)]))
    t3 = asyncio.ensure_future(r.set_props([PropValue(KEY, True)]))
    await asyncio.gather(t1, t2, t3)
    sets = [c[1][0].value for c in t.calls if c[0] == "set"]
    assert sets == [True, True]

    # bool True vs int 1 must NOT be treated as identical
    t.calls.clear()
    a1 = asyncio.ensure_future(r.set_props([PropValue(KEY, True)]))
    await asyncio.sleep(0.005)
    a2 = asyncio.ensure_future(r.set_props([PropValue(KEY, 1)]))
    await asyncio.gather(a1, a2)
    sets2 = [c[1][0].value for c in t.calls if c[0] == "set"]
    assert len(sets2) == 2 and type(sets2[0]) is bool and type(sets2[1]) is int


async def test_write_noop_guard_skips_fresh_confirmed_but_preserves_toggles_and_force(bus, clock):
    t = _PushLocal(K.CENTRAL_MIPS, bus, push=True)
    cfg = RouterConfig(write_noop_window=5.0, explore_every=0)
    r = TransportRouter([t], bus, config=cfg, clock=clock)

    # Push confirms KEY = True
    bus.publish(PROP, PropValue(KEY, True, source=K.CENTRAL_MIPS))
    (pv,) = await r.set_props([PropValue(KEY, True)])
    assert pv.code == 0 and t.calls == []  # safe no-op fastpath

    # force=True bypasses no-op guard
    (pv_f,) = await r.set_props([PropValue(KEY, True)], force=True)
    assert pv_f.code == 0 and len(t.calls) == 1

    # Genuine toggle True -> False -> True always runs
    await r.set_props([PropValue(KEY, False)])
    await r.set_props([PropValue(KEY, True)])
    assert [c[1][0].value for c in t.calls] == [True, False, True]

    # Expired window sends again
    clock.advance(6.0)
    await r.set_props([PropValue(KEY, True)])
    assert len(t.calls) == 4


# ------------------------------------------------------------------ Requirement 3: Smart explore & cleanup
async def test_explore_skips_healthy_fast_local_push_and_resumes_on_degradation(bus, clock):
    prim = _PushLocal(K.CENTRAL_MIPS, bus, push=True)
    backup = FakeTransport(K.MIIO_LAN, bus)
    cfg = RouterConfig(hedge_reads=False, explore_every=2, min_samples=2, explore_skip_push_p50_ms=15.0)
    r = TransportRouter([prim, backup], bus, config=cfg, clock=clock)

    # Seed fast local push p50 = 4ms and fresh push
    bus.publish(PROP, PropValue(KEY, True, source=K.CENTRAL_MIPS))
    for _ in range(3):
        r._ostats("central_mips", DID, "read").add_latency(4.0)

    for _ in range(6):
        r._reads.clear()
        (pv,) = await r.get_props([KEY])
        assert pv.source is K.CENTRAL_MIPS
    assert backup.calls == []  # zero wasteful secondary probes

    # Now primary p50 degrades past 15ms -> exploration resumes
    for _ in range(12):
        r._ostats("central_mips", DID, "read").add_latency(40.0)
    for _ in range(2):
        r._reads.clear()
        await r.get_props([KEY])
    assert len(backup.calls) == 1


async def test_forget_device_cleans_all_per_device_state_and_timers(bus, clock):
    t1 = _PushLocal(K.CENTRAL_MIPS, bus, push=True, reach=("d1", "d2"))
    t2 = FakeTransport(K.MIIO_LAN, bus, reach=("d1", "d2"))
    cfg = RouterConfig(coalesce_leading_edge=False, coalesce_window=10.0, write_noop_window=5.0)
    r = TransportRouter([t1, t2], bus, config=cfg, clock=clock)

    bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
    bus.publish(PROP, PropValue(PropKey("d2", 2, 1), 2, source=K.CENTRAL_MIPS))
    await r.get_props([KEY, PropKey("d2", 2, 1)])
    r.pin("d1", K.CENTRAL_MIPS)
    r._stall["central_mips"] = {"d1": (clock(), True), "d2": (clock(), True)}
    r._inflight["central_mips"] = {1: (clock(), 1.0, "d1", True), 2: (clock(), 1.0, "d2", True)}
    r._recent_events[("d1", 4, 1)] = (clock(), {K.CENTRAL_MIPS})
    r._guards["d1"] = {}  # simulate guard entry
    loop = asyncio.get_running_loop()
    pending_w = asyncio.ensure_future(r.set_props([PropValue(KEY, 9)]))
    await asyncio.sleep(0)
    assert "d1" in r._open_batch and r._open_batch["d1"].handle is not None

    r.forget_device("d1")
    with pytest.raises(asyncio.CancelledError):
        await pending_w

    assert "d1" not in r._pins
    assert "d1" not in r._read_count
    assert "d1" not in r._open_batch and "d1" not in r._last_batch
    assert "d1" not in r._guards
    assert not any(k[1] == "d1" for k in r._breakers)
    assert not any(k[1] == "d1" for k in r._path_stats)
    assert not any(k[1] == "d1" for k in r._op_stats)
    assert not any(k[1] == "d1" for k in r._push)
    assert not any(k[0] == "d1" for k in r._recent_events)
    assert not any(k.did == "d1" for k in r._confirmed)
    assert list(r._stall["central_mips"]) == ["d2"]
    assert [v[2] for v in r._inflight["central_mips"].values()] == ["d2"]
    # d2 and path-wide aggregates remain intact
    assert ("central_mips", "d2") in r._breakers
    assert "central_mips" in r._name_stats
    assert loop is asyncio.get_running_loop()


def test_pathstats_bounds_and_nonfinite_guard():
    ps = PathStats(window=4, outcomes_window=3)
    ps.add_latency(float("nan"))
    ps.add_latency(float("inf"))
    ps.add_latency(-5.0)
    assert list(ps.lat_ms) == [0.0]
    for v in (10.0, 20.0, 30.0, 40.0):
        ps.add_latency(v)
    assert len(ps.lat_ms) == 4 and ps.p50() == 20.0
    for i in range(5):
        ps.add_outcome(i % 2 == 0, float(i))
    assert len(ps.outcomes) == 3
    ps.clear()
    assert ps.samples == 0 and len(ps.outcomes) == 0 and ps.ok == 0 and not math.isnan(0.0)
