"""P213: TCP link reports online only after a frame, backoff, and coalesced write readback."""
from __future__ import annotations

import asyncio

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.zhonghong import ZhongHongTransport
from unihome.platforms.zhonghong import converter as C
from unihome.platforms.zhonghong import protocol as P
from unihome.platforms.zhonghong.client import ZhongHongClient

from .fake_gateway import FakeGateway, FakeUnit
from .test_transport import DID11, DID12, Rec, cfg, until


class _SilentWriter:
    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self._closing = False

    def write(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        self._closing = True

    async def wait_closed(self) -> None:
        return None

    def get_extra_info(self, name: str, default=None):
        return default


async def test_tcp_accept_without_any_frame_is_not_reported_connected() -> None:
    states: list[bool] = []
    readers: list[asyncio.StreamReader] = []

    async def open_silent(host, port):
        r = asyncio.StreamReader()
        readers.append(r)
        return r, _SilentWriter()

    client = ZhongHongClient(
        cfg(1, probe_interval=0.05, probe_timeout=0.05, max_probe_failures=2,
            connect_timeout=0.2, backoff_min=0.01, backoff_max=0.02),
        on_frame=lambda f: None, on_state=lambda c, e: states.append(c),
        open_connection=open_silent,
    )
    await client.start()
    try:
        await until(lambda: client.sessions >= 2, timeout=3.0)
        assert client.connected is False
        assert True not in states
        # the first valid frame turns the link online
        await until(lambda: len(readers) >= 3 and client.sessions >= 3, timeout=3.0)
        readers[-1].feed_data(P.build(1, P.FN_STATUS, P.ST_ALL, 1, FakeUnit(1, 1).record()))
        await until(lambda: True in states, timeout=1.0)
    finally:
        await client.stop()


async def test_half_dead_gateway_units_go_offline_after_grace() -> None:
    gw = await FakeGateway([FakeUnit(1, 1, on=1), FakeUnit(1, 2)]).start()
    bus = EventBus()
    rec = Rec(bus)
    t = ZhongHongTransport(bus, cfg(gw.port, probe_interval=0.05, probe_timeout=0.05,
                                    max_probe_failures=2, connect_timeout=0.3,
                                    backoff_min=0.01, backoff_max=0.02),
                           offline_grace=0.3)
    await t.start()
    try:
        await until(lambda: len(t._units) == 2 and all(u.online for u in t._units.values()))
        gw.answer_queries = False                   # TCP accepts, application is silent
        await gw.drop()
        await until(lambda: (DID11, False) in {(a[0], a[1]) for a in rec.avail}, timeout=4.0)
        assert gw.connections >= 2                  # it did reconnect meanwhile
        assert not t.client.connected and not t.health.connected
    finally:
        await t.stop()
        await gw.stop()


def _client_with_sessions(frames_per_session: int) -> tuple[ZhongHongClient, list[int]]:
    now = [0.0]
    attempts: list[int] = []
    client = ZhongHongClient(cfg(1, backoff_min=0.001, backoff_max=60.0),
                             on_frame=lambda f: None, clock=lambda: now[0])

    async def long_session() -> None:
        attempts.append(client._backoff.attempt)
        if len(attempts) >= 4:
            client._stopped = True
        client.frames += frames_per_session
        now[0] += 100.0                             # far beyond stable_after()
        raise ConnectionError("silent")

    client._session = long_session                  # type: ignore[method-assign]
    return client, attempts


async def test_long_frameless_sessions_do_not_reset_backoff() -> None:
    client, attempts = _client_with_sessions(0)
    client._backoff.max_s = 0.004                   # keep the real sleeps tiny
    client._stopped = False
    await client._run()
    assert attempts == [0, 1, 2, 3]


async def test_long_session_with_frames_still_resets_backoff() -> None:
    client, attempts = _client_with_sessions(1)
    client._backoff.attempt = 5
    client._stopped = False
    await client._run()
    assert attempts == [5, 0, 0, 0]


async def _readback_transport(gw: FakeGateway):
    gw.apply_writes = False
    gw.push_on_write = False
    bus = EventBus()
    t = ZhongHongTransport(bus, cfg(gw.port, min_command_gap=0.02),
                           confirm_window=5.0, readback_delays=(0.3, 0.6))
    await t.start()
    await until(lambda: len(t._units) == 2 and all(u.values for u in t._units.values()))
    return t


async def test_scene_write_to_many_units_coalesces_readback() -> None:
    gw = await FakeGateway([FakeUnit(1, 1, on=1), FakeUnit(1, 2, on=1)]).start()
    t = await _readback_transport(gw)
    try:
        base_all = len(gw.requests(P.FN_STATUS, P.ST_ALL))
        base_one = len(gw.requests(P.FN_STATUS, P.ST_ONE))
        await asyncio.gather(
            t.set_props([PropValue(PropKey(DID11, *C.ON), False)]),
            t.set_props([PropValue(PropKey(DID12, *C.ON), False)]),
        )
        await asyncio.sleep(1.2)
        assert len(gw.requests(P.FN_STATUS, P.ST_ALL)) - base_all == 2
        assert len(gw.requests(P.FN_STATUS, P.ST_ONE)) - base_one == 0
    finally:
        await t.stop()
        await gw.stop()


async def test_single_unit_write_keeps_unit_and_full_readback() -> None:
    gw = await FakeGateway([FakeUnit(1, 1, on=1), FakeUnit(1, 2, on=1)]).start()
    t = await _readback_transport(gw)
    try:
        base_all = len(gw.requests(P.FN_STATUS, P.ST_ALL))
        await t.set_props([PropValue(PropKey(DID12, *C.ON), False)])
        await asyncio.sleep(1.2)
        ones = gw.requests(P.FN_STATUS, P.ST_ONE)
        assert [(r[4], r[5]) for r in ones] == [(1, 2), (1, 2)]
        assert len(gw.requests(P.FN_STATUS, P.ST_ALL)) - base_all == 2
        assert t._readback_task is None
    finally:
        await t.stop()
        await gw.stop()


async def test_confirmed_write_stops_readback() -> None:
    gw = await FakeGateway([FakeUnit(1, 1, on=1), FakeUnit(1, 2, on=1)]).start()
    bus = EventBus()
    t = ZhongHongTransport(bus, cfg(gw.port), readback_delays=(0.3, 0.6))
    await t.start()
    try:
        await until(lambda: len(t._units) == 2 and all(u.values for u in t._units.values()))
        base_all = len(gw.requests(P.FN_STATUS, P.ST_ALL))
        await t.set_props([PropValue(PropKey(DID11, *C.ON), False)])
        await until(lambda: not t._units[(1, 1)].pending)
        await asyncio.sleep(0.8)
        assert len(gw.requests(P.FN_STATUS, P.ST_ALL)) == base_all
        assert t._readback_task is None and not t._readback_addrs
    finally:
        await t.stop()
        await gw.stop()
