"""Tests for TransportRouter cache-miss (-4001) fallthrough across readable paths."""
from __future__ import annotations

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.router import BreakerState, RouterConfig, TransportRouter
from unihome.transports.base import Transport


class _FakeReadTransport(Transport):
    def __init__(self, bus: EventBus, kind: TransportKind, replies: dict[tuple[int, int], tuple[object, int]]):
        self.kind = kind
        super().__init__(bus)
        self._replies = replies
        self.calls: list[list[tuple[int, int]]] = []
        self.health.connected = True

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def list_devices(self):
        return []

    def can_reach(self, did: str) -> bool:
        return True

    async def get_props(self, keys):
        ks = list(keys)
        self.calls.append([(k.siid, k.piid) for k in ks])
        out = []
        for k in ks:
            val, code = self._replies.get((k.siid, k.piid), (None, -4001))
            out.append(PropValue(k, val, code=code, source=self.kind))
        return out

    async def set_props(self, values):
        return []

    async def call_action(self, call):
        return {}


@pytest.mark.asyncio
async def test_all_cache_miss_falls_through_without_tripping_breaker():
    bus = EventBus()
    t0 = _FakeReadTransport(bus, TransportKind.XIAOMIHUB, {(2, 1): (None, -4001), (2, 2): (None, -4001)})
    t1 = _FakeReadTransport(bus, TransportKind.CENTRAL_MIPS, {(2, 1): (True, 0), (2, 2): (75, 0)})
    r = TransportRouter([t0, t1], bus, config=RouterConfig(hedge_reads=False))

    res = await r.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
    assert [(pv.value, pv.code, pv.source) for pv in res] == [
        (True, 0, TransportKind.CENTRAL_MIPS),
        (75, 0, TransportKind.CENTRAL_MIPS),
    ]
    assert t0.calls == [[(2, 1), (2, 2)]]
    assert t1.calls == [[(2, 1), (2, 2)]]
    assert r._breaker(t0, "1001").state is BreakerState.CLOSED


@pytest.mark.asyncio
async def test_partial_cache_miss_fetches_only_missing_keys_in_order():
    bus = EventBus()
    t0 = _FakeReadTransport(bus, TransportKind.XIAOMIHUB, {(2, 1): (False, 0), (2, 2): (None, -4001)})
    t1 = _FakeReadTransport(bus, TransportKind.CENTRAL_MIPS, {(2, 1): (True, 0), (2, 2): (42, 0)})
    r = TransportRouter([t0, t1], bus, config=RouterConfig(hedge_reads=False))

    res = await r.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
    assert [(pv.value, pv.code, pv.source) for pv in res] == [
        (False, 0, TransportKind.XIAOMIHUB),
        (42, 0, TransportKind.CENTRAL_MIPS),
    ]
    assert t1.calls == [[(2, 2)]]


@pytest.mark.asyncio
async def test_definitive_error_and_pinned_path_do_not_fall_through():
    bus = EventBus()
    t0 = _FakeReadTransport(bus, TransportKind.XIAOMIHUB, {(2, 1): (None, -4004)})
    t1 = _FakeReadTransport(bus, TransportKind.CENTRAL_MIPS, {(2, 1): (True, 0)})
    r = TransportRouter([t0, t1], bus, config=RouterConfig(hedge_reads=False))

    res_err = await r.get_props([PropKey("1001", 2, 1)])
    assert res_err[0].code == -4004
    assert t1.calls == []

    t0_pin = _FakeReadTransport(bus, TransportKind.XIAOMIHUB, {(2, 1): (None, -4001)})
    t1_pin = _FakeReadTransport(bus, TransportKind.CENTRAL_MIPS, {(2, 1): (True, 0)})
    r_pin = TransportRouter([t0_pin, t1_pin], bus, config=RouterConfig(hedge_reads=False))
    r_pin.pin("1001", TransportKind.XIAOMIHUB)
    res_pin = await r_pin.get_props([PropKey("1001", 2, 1)])
    assert res_pin[0].code == -4001
    assert t1_pin.calls == []


@pytest.mark.asyncio
async def test_cache_miss_fallthrough_continues_past_intermediate_error_to_cloud() -> None:
    bus = EventBus()
    t0 = _FakeReadTransport(bus, TransportKind.XIAOMIHUB, {(2, 1): (None, -4001)})
    t1 = _FakeReadTransport(bus, TransportKind.MIIO_LAN, {(2, 1): (None, -4004)})
    t2 = _FakeReadTransport(bus, TransportKind.CLOUD_HTTP, {(2, 1): (42, 0)})
    r = TransportRouter([t0, t1, t2], bus, config=RouterConfig(hedge_reads=False))
    res = await r.get_props([PropKey("1001", 2, 1)])
    assert len(res) == 1
    assert res[0].code == 0 and res[0].value == 42 and res[0].source is TransportKind.CLOUD_HTTP
    assert t1.calls == [[(2, 1)]] and t2.calls == [[(2, 1)]]
