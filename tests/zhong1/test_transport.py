"""ZhongHong transport against a loopback fake gateway (127.0.0.1 only, hand-written frames)."""
from __future__ import annotations

import asyncio
import time

import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.spec import SpecLoader
from unihome.core.types import PropKey, PropValue
from unihome.platforms.zhonghong import URN, ZhongHongConfig, ZhongHongTransport
from unihome.platforms.zhonghong import converter as C
from unihome.platforms.zhonghong import protocol as P
from unihome.platforms.zhonghong.transport import CODE_NO_DATA, CODE_NO_ECHO
from unihome.transports.base import NotSupported, TransportError

from .fake_gateway import FakeGateway, FakeUdpGateway, FakeUnit, bus_frame, status_frame


async def until(cond, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


class Rec:
    def __init__(self, bus: EventBus) -> None:
        self.props: list[PropValue] = []
        self.devices: list = []
        self.avail: list = []
        bus.subscribe(PROP, self.props.append)
        bus.subscribe(DEVICES, lambda p: self.devices.extend(p[1]))
        bus.subscribe(AVAILABILITY, self.avail.append)

    def last(self, did: str, prop: tuple[int, int]):
        for pv in reversed(self.props):
            if pv.key == PropKey(did, *prop):
                return pv.value
        return "missing"

    def values(self, did: str, prop: tuple[int, int]) -> list:
        return [pv.value for pv in self.props if pv.key == PropKey(did, *prop)]


def cfg(port: int, **kw) -> ZhongHongConfig:
    base = dict(host="127.0.0.1", port=port, gateway_addr=1, probe_interval=30.0,
                probe_timeout=0.3, ack_timeout=0.5, backoff_min=0.05, backoff_max=0.2,
                connect_timeout=1.0)
    base.update(kw)
    return ZhongHongConfig(**base)


@pytest.fixture
async def gw():
    fake = await FakeGateway([FakeUnit(1, 1, on=1, target=22, mode=0x08, fan=0x02, room=19),
                              FakeUnit(1, 2, on=0, target=26, mode=0x01, fan=0x04, room=28)]).start()
    yield fake
    await fake.stop()


async def started(gw: FakeGateway, **kw):
    bus = EventBus()
    rec = Rec(bus)
    loader = kw.pop("spec_loader", None)
    t = ZhongHongTransport(bus, cfg(gw.port, **{k: v for k, v in kw.items()
                                                if k in ZhongHongConfig.__dataclass_fields__}),
                           spec_loader=loader,
                           **{k: v for k, v in kw.items()
                              if k not in ZhongHongConfig.__dataclass_fields__})
    await t.start()
    await until(lambda: len(t._units) == 2 and all(u.values for u in t._units.values()))
    return t, bus, rec


DID11 = C.make_did("127.0.0.1_1", 1, 1)
DID12 = C.make_did("127.0.0.1_1", 1, 2)


async def test_connect_lists_units_and_publishes_state_on_one_socket(gw) -> None:
    loader = SpecLoader(None)
    t, _bus, rec = await started(gw, spec_loader=loader)
    try:
        assert loader.cached(URN) is not None
        assert {d.did for d in rec.devices} == {DID11, DID12}
        assert all(d.model == C.MODEL and d.urn == URN for d in rec.devices)
        assert rec.last(DID11, C.ON) is True and rec.last(DID11, C.TARGET) == 22
        assert rec.last(DID11, C.MODE) == 0x08 and rec.last(DID11, C.FAN) == 0x02
        assert rec.last(DID12, C.ROOM) == 28.0 and rec.last(DID12, C.ON) is False
        assert t.health.connected and t.health.state == "connected"
        assert t.health.instance_id == f"zhonghong:127.0.0.1:{gw.port}"
        assert t.supports_push and t.can_reach(DID11) and not t.can_reach("zhonghong:x:9-9")
        assert gw.connections == 1 and gw.max_live == 1
        # on connect: one bus list and one status-of-all query, nothing per unit
        assert [r[2] for r in gw.received] == [P.ST_BUS, P.ST_ALL]
        assert {d.did for d in await t.list_devices()} == {DID11, DID12}
        assert (DID11, True) in {(a[0], a[1]) for a in rec.avail}
    finally:
        await t.stop()
    assert t.health.state == "disabled" and not t.health.connected


async def test_push_updates_state_without_any_polling(gw) -> None:
    t, _bus, rec = await started(gw)
    try:
        sent = len(gw.received)
        await gw.push_unit((1, 2), on=1, mode=0x02, room=27)
        await until(lambda: rec.last(DID12, C.ON) is True)
        assert rec.last(DID12, C.MODE) == 0x02 and rec.last(DID12, C.ROOM) == 27.0
        await asyncio.sleep(0.2)
        assert len(gw.received) == sent            # pushes needed no request
        # an unchanged repeat push publishes nothing new
        n = len(rec.props)
        await gw.push_unit((1, 2))
        await asyncio.sleep(0.1)
        assert len(rec.props) == n
    finally:
        await t.stop()


async def test_unit_first_seen_in_a_push_is_added(gw) -> None:
    t, _bus, rec = await started(gw)
    try:
        # Phantom unit absent from ST_BUS is rejected once bus inventory is known.
        await gw.push(status_frame(1, P.ST_ONE, [FakeUnit(9, 9, on=1, room=21)]))
        await asyncio.sleep(0.05)
        phantom_did = C.make_did("127.0.0.1_1", 9, 9)
        assert not t.can_reach(phantom_did)

        # Real newly added unit present in ST_BUS + ST_ONE is discovered cleanly.
        gw.units[(2, 5)] = FakeUnit(2, 5, on=1, room=21)
        await gw.push(bus_frame(1, list(gw.units.values())))
        await gw.push(status_frame(1, P.ST_ONE, [FakeUnit(2, 5, on=1, room=21)]))
        did = C.make_did("127.0.0.1_1", 2, 5)
        await until(lambda: any(d.did == did for d in rec.devices))
        assert rec.last(did, C.ROOM) == 21.0 and t.can_reach(did)
    finally:
        await t.stop()


async def test_optimistic_write_is_confirmed_by_echo_and_push(gw) -> None:
    t, _bus, rec = await started(gw)
    try:
        res = await t.set_props([PropValue(PropKey(DID12, *C.ON), True),
                                 PropValue(PropKey(DID12, *C.TARGET), 23.4)])
        assert [r.code for r in res] == [0, 0] and [r.value for r in res] == [True, 23]
        assert gw.requests(P.FN_POWER) == [P.command(1, P.FN_POWER, 1, 1, 2)]
        assert gw.requests(P.FN_TARGET) == [P.command(1, P.FN_TARGET, 23, 1, 2)]
        await until(lambda: not t._units[(1, 2)].pending)
        # published optimistically, then never flickered back to the old value
        seen = rec.values(DID12, C.ON)
        assert seen[0] is False and False not in seen[seen.index(True):]
        assert t.health.rtt_ms_ewma is not None
        assert (await t.get_props([PropKey(DID12, *C.TARGET)]))[0].value == 23
    finally:
        await t.stop()


async def test_stale_push_keeps_fresh_write_then_real_value_wins(gw) -> None:
    gw.apply_writes = False                       # the unit ignores the write
    t, _bus, rec = await started(gw, confirm_window=0.3)
    try:
        res = await t.set_props([PropValue(PropKey(DID12, *C.MODE), 0x08)])
        assert res[0].code == 0
        await asyncio.sleep(0.05)
        assert rec.last(DID12, C.MODE) == 0x08     # stale push did not undo it
        await until(lambda: rec.last(DID12, C.MODE) == 0x01, timeout=2.0)
        assert not t._units[(1, 2)].pending
    finally:
        await t.stop()


async def test_write_without_echo_reverts_and_reports(gw) -> None:
    gw.echo = False
    gw.push_on_write = False
    t, _bus, rec = await started(gw)
    try:
        res = await t.set_props([PropValue(PropKey(DID11, *C.FAN), 0x01)])
        assert res[0].code == CODE_NO_ECHO
        assert rec.values(DID11, C.FAN)[-2:] == [0x01, 0x02]   # optimistic, then reverted
        assert t.health.errors == 1 and t.health.last_error_type == "TimeoutError"
        assert not t._units[(1, 1)].pending
    finally:
        await t.stop()


async def test_bad_writes_and_unknown_units(gw) -> None:
    t, _bus, _rec = await started(gw)
    try:
        with pytest.raises(TransportError):
            await t.set_props([PropValue(PropKey(DID11, *C.MODE), 3)])
        with pytest.raises(TransportError):
            await t.set_props([PropValue(PropKey(DID11, *C.ROOM), 20)])
        with pytest.raises(NotSupported):
            await t.set_props([PropValue(PropKey("zhonghong:x:9-9", 2, 1), True)])
        with pytest.raises(NotSupported):
            await t.get_props([PropKey("zhonghong:x:9-9", 2, 1)])
        with pytest.raises(NotSupported):
            await t.call_action(object.__new__(type("A", (), {"siid": 1, "aiid": 1})))
        assert gw.requests(P.FN_MODE) == []
        res = await t.get_props([PropKey(DID11, 9, 9), PropKey(DID11, *C.ROOM)])
        assert res[0].code == CODE_NO_DATA and res[1].value == 19.0
        assert await t.ping() >= 0.0
        with pytest.raises(NotSupported):
            await t.ping("zhonghong:x:9-9")
    finally:
        await t.stop()


async def test_idle_probe_keeps_link_and_silence_reconnects(gw) -> None:
    t, _bus, _rec = await started(gw, probe_interval=0.15, probe_timeout=0.1,
                                  max_probe_failures=2)
    try:
        await until(lambda: t.client.probes >= 2)
        assert t.client.sessions == 1 and t.client.probe_failures == 0
        assert t.client.last_probe_rtt_ms is not None and t.health.rtt_ms_ewma is not None
        gw.answer_queries = False
        await until(lambda: t.client.sessions >= 2, timeout=4.0)
        assert t.health.errors >= 1 and t.health.last_error_type == "TimeoutError"
        assert gw.max_live == 1                     # never two sockets at once
        gw.answer_queries = True
        await until(lambda: t.client.connected and t.health.connected, timeout=3.0)
    finally:
        await t.stop()


async def test_gateway_drop_reconnects_with_backoff_and_marks_offline(gw) -> None:
    t, _bus, rec = await started(gw, offline_grace=0.2)
    try:
        port = gw.port
        await gw.stop()                             # gateway gone
        await until(lambda: not t.client.connected)
        assert not t.health.connected and t.health.state == "error"
        with pytest.raises(TransportError):
            await t.get_props([PropKey(DID11, *C.ON)])
        with pytest.raises(TransportError):
            await t.set_props([PropValue(PropKey(DID11, *C.ON), False)])
        await until(lambda: (DID11, False) in {(a[0], a[1]) for a in rec.avail}, timeout=2.0)
        await asyncio.sleep(0.6)
        attempts = t.health.errors
        assert 2 <= attempts <= 20                   # bounded backoff, no busy loop
        # gateway comes back on the same port
        back = FakeGateway(list(gw.units.values()))
        back._server = await asyncio.start_server(back._client, "127.0.0.1", port)
        back.port = port
        try:
            await until(lambda: t.client.connected, timeout=3.0)
            await until(lambda: [a[1] for a in rec.avail if a[0] == DID11][-1] is True)
            assert t.health.connected
        finally:
            await t.stop()
            await back.stop()
    finally:
        await t.stop()


async def test_short_drop_inside_grace_does_not_flap_availability(gw) -> None:
    t, _bus, rec = await started(gw, offline_grace=5.0)
    try:
        await gw.drop()
        await until(lambda: t.client.sessions >= 2 and t.client.connected, timeout=3.0)
        assert all(a[1] for a in rec.avail)
    finally:
        await t.stop()


async def test_stop_leaves_no_tasks_and_closes_socket(gw) -> None:
    before = {x for x in asyncio.all_tasks() if not x.done()}
    t, _bus, _rec = await started(gw)
    await t.set_props([PropValue(PropKey(DID11, *C.ON), False)])
    await t.stop()
    await until(lambda: gw.live == 0)
    left = {x for x in asyncio.all_tasks() if not x.done()} - before
    assert left == set()
    assert all(u.timer is None for u in t._units.values())
    await t.stop()                                  # idempotent


async def test_predeclared_units_exist_before_the_gateway_answers() -> None:
    bus = EventBus()
    rec = Rec(bus)
    t = ZhongHongTransport(bus, cfg(1, connect_timeout=0.2), units=[(3, 1, "客厅")])
    await t.start()
    try:
        assert [(d.did, d.name) for d in rec.devices] == [(C.make_did("127.0.0.1_1", 3, 1), "客厅")]
        assert t.health.state in ("connecting", "error")
    finally:
        await t.stop()


# ------------------------------------------------------------------ UDP 43708 transport

def udp_cfg(port: int, **kw) -> ZhongHongConfig:
    base = dict(
        host="127.0.0.1",
        port=port,
        gateway_addr=0,
        transport="udp",
        poll_interval=0.15,
        probe_timeout=0.15,
        ack_timeout=0.5,
        backoff_min=0.05,
        backoff_max=0.2,
        connect_timeout=0.6,
    )
    base.update(kw)
    return ZhongHongConfig(**base)


async def test_udp_session_learns_gw0_syncs_units_and_writes_auto_fan() -> None:
    fake = await FakeUdpGateway(
        [
            FakeUnit(1, 1, on=0, target=25, mode=0x02, fan=0x04, room=26),
            FakeUnit(1, 6, on=0, target=26, mode=0x01, fan=0x04, room=26, online=2),
        ],
        gw=0,
        strict_gw=True,
    ).start()
    bus = EventBus()
    rec = Rec(bus)
    # Start with gateway_addr=1: handshake auto-discovers real gateway_addr=0 on retry!
    t = ZhongHongTransport(bus, udp_cfg(fake.port, gateway_addr=1, min_command_gap=0.08))
    did11 = C.make_did("127.0.0.1_1", 1, 1)
    did16 = C.make_did("127.0.0.1_1", 1, 6)
    await t.start()
    try:
        await until(lambda: t.client.connected and len(t._units) == 2)
        snap = t.snapshot()
        assert snap["transport"] == "udp" and snap["active_gateway"] == 0
        assert snap["gateway_uid"] == "0102030405060708090A0B0C0D0E0F10"
        # Unit 1-6 had bus online=2 first, then status frame marked it online; push bus offline:
        fake.units[(1, 6)].online = 2
        if fake._transport and fake.last_peer:
            from .fake_gateway import bus_frame

            fake._transport.sendto(bus_frame(0, list(fake.units.values())), fake.last_peer)
        await until(lambda: (did16, False) in {(a[0], a[1]) for a in rec.avail})

        # Write power ON + mode Auto (0x00) + fan Auto (0x00) + target 32C on 1-1:
        res = await t.set_props([
            PropValue(PropKey(did11, *C.ON), True),
            PropValue(PropKey(did11, *C.MODE), 0x00),
            PropValue(PropKey(did11, *C.FAN), 0x00),
            PropValue(PropKey(did11, *C.TARGET), 32),
        ])
        assert [r.code for r in res] == [0, 0, 0, 0]
        assert (fake.units[(1, 1)].on, fake.units[(1, 1)].mode, fake.units[(1, 1)].fan,
                fake.units[(1, 1)].target) == (1, 0x00, 0x00, 32)
        # All 4 commands used learned gateway byte 0x00 and respected min_command_gap:
        cmd_times = [
            ts for req, ts in zip(fake.received, fake.received_at)
            if len(req) == 7 and req[1] in P.CONTROL_FUNCTIONS
        ]
        assert len(cmd_times) == 4
        assert all(
            b - a >= 0.06 for a, b in zip(cmd_times, cmd_times[1:])
        )
        # Next UDP poll confirms state and clears pending:
        await until(lambda: not t._units[(1, 1)].pending)
        assert rec.last(did11, C.FAN) == 0x00 and rec.last(did11, C.TARGET) == 32
    finally:
        await t.stop()
        await fake.stop()


async def test_udp_silence_reconnects_and_stop_leaves_no_tasks() -> None:
    before = {x for x in asyncio.all_tasks() if not x.done()}
    fake = await FakeUdpGateway([FakeUnit(1, 1, on=1, target=24, mode=0x01, fan=0x06)]).start()
    bus = EventBus()
    rec = Rec(bus)
    t = ZhongHongTransport(
        bus,
        udp_cfg(fake.port, poll_interval=0.08, probe_timeout=0.08, max_probe_failures=2),
        offline_grace=0.15,
    )
    did11 = C.make_did("127.0.0.1_0", 1, 1)
    await t.start()
    try:
        await until(lambda: t.client.connected and rec.last(did11, C.FAN) == 0x06)
        fake.answer_queries = False
        await until(lambda: not t.client.connected, timeout=2.0)
        await until(lambda: (did11, False) in {(a[0], a[1]) for a in rec.avail}, timeout=2.0)
        fake.answer_queries = True
        await until(lambda: t.client.connected and t.client.sessions >= 2, timeout=2.0)
        await until(lambda: [a[1] for a in rec.avail if a[0] == did11][-1] is True)
    finally:
        await t.stop()
        await fake.stop()
    left = {x for x in asyncio.all_tasks() if not x.done()} - before
    assert left == set()


async def test_fault_query_and_concurrent_identical_ack_fifo(gw: FakeGateway) -> None:
    t, _bus, rec = await started(gw)
    try:
        gw.units[(1, 1)].fault_code = "J5"
        await gw.push_unit((1, 1), error=12)
        await until(lambda: t._units[(1, 1)].fault_text == "J5")
        assert t._units[(1, 1)].info.extra.get("fault_code") == "J5"
        assert t.snapshot()["unit_faults"] == {"1-1": "J5"}
        assert rec.last(DID11, C.FAULT) == 12

        await gw.push_unit((1, 1), error=0)
        await until(lambda: t._units[(1, 1)].fault_text is None)
        assert "fault_code" not in t._units[(1, 1)].info.extra

        # Concurrent identical writes reuse FIFO ack queue cleanly
        res1, res2 = await asyncio.gather(
            t.client.send_command(P.FN_POWER, 1, 1, 2),
            t.client.send_command(P.FN_POWER, 1, 1, 2),
        )
        assert res1 >= 0.0 and res2 >= 0.0
    finally:
        await t.stop()


async def test_tcp_strict_single_frame_delayed_rs485_gateway() -> None:
    """Strict single-frame TCP gateway with 0.48s RS485 bus delay connects and discovers units."""
    from .fake_gateway import bus_frame

    writes_seen: list[bytes] = []
    unit = FakeUnit(1, 1, on=1, target=25, mode=0x01, fan=0x04, room=26)
    bus_bytes = bus_frame(1, [unit])
    status_bytes = status_frame(1, P.ST_ALL, [unit])

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                writes_seen.append(chunk)
                if len(chunk) != 7:
                    continue
                if chunk == P.query_bus(1):
                    await asyncio.sleep(0.48)
                    writer.write(bus_bytes)
                    await writer.drain()
                elif chunk == P.query_all(1):
                    await asyncio.sleep(0.10)
                    writer.write(status_bytes)
                    await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    bus = EventBus()
    rec = Rec(bus)
    t = ZhongHongTransport(bus, cfg(port, gateway_addr=1, connect_timeout=2.0))
    did11 = C.make_did("127.0.0.1_1", 1, 1)
    await t.start()
    try:
        await until(lambda: t.client.connected and rec.last(did11, C.TARGET) == 25, timeout=2.5)
        assert writes_seen and all(len(w) == 7 for w in writes_seen)
    finally:
        await t.stop()
        server.close()
        await server.wait_closed()


async def test_dropped_bus_reply_recovers_newly_added_unit_on_status_queries() -> None:
    """Dropping one ST_BUS reply must still discover a newly added unit on subsequent status queries."""
    fake = await FakeGateway(
        [
            FakeUnit(1, 1, on=1, target=22, mode=0x08, fan=0x02, room=19),
            FakeUnit(1, 2, on=0, target=26, mode=0x01, fan=0x04, room=28),
        ]
    ).start()
    bus = EventBus()
    rec = Rec(bus)
    t = ZhongHongTransport(bus, cfg(fake.port, probe_interval=0.05, probe_timeout=0.5))
    await t.start()
    try:
        await until(lambda: len(t._units) == 2 and all(u.values for u in t._units.values()))
        # Add unit (1, 3) and drop the next ST_BUS reply so the gateway misses one bus list answer.
        fake.units[(1, 3)] = FakeUnit(1, 3, on=1, target=24, mode=0x02, fan=0x04, room=25)
        drop_next_bus = True
        orig_handle = fake._handle

        async def handle_drop_once(req: bytes, writer: asyncio.StreamWriter) -> None:
            nonlocal drop_next_bus
            if drop_next_bus and req[1] == P.FN_STATUS and req[2] == P.ST_BUS:
                drop_next_bus = False
                return
            await orig_handle(req, writer)

        fake._handle = handle_drop_once  # type: ignore[method-assign]
        did13 = C.make_did("127.0.0.1_1", 1, 3)
        await until(lambda: t.can_reach(did13) and rec.last(did13, C.ROOM) == 25.0, timeout=2.0)
        assert any(d.did == did13 for d in rec.devices)
        assert len(fake.requests(P.FN_STATUS, P.ST_ALL)) <= 12
    finally:
        await t.stop()
        await fake.stop()

    # Same recovery over UDP when a newly added unit appears after a dropped ST_BUS answer
    fake_udp = await FakeUdpGateway(
        [FakeUnit(1, 1, on=1, target=24, mode=0x01, fan=0x04, room=24)],
        gw=0,
    ).start()
    bus_u = EventBus()
    rec_u = Rec(bus_u)
    tu = ZhongHongTransport(bus_u, udp_cfg(fake_udp.port, poll_interval=0.05, probe_timeout=0.5))
    await tu.start()
    try:
        did_u11 = C.make_did("127.0.0.1_0", 1, 1)
        await until(lambda: tu.can_reach(did_u11) and rec_u.last(did_u11, C.ROOM) == 24.0)
        fake_udp.units[(1, 4)] = FakeUnit(1, 4, on=1, target=23, mode=0x08, fan=0x02, room=22)
        drop_next_udp_bus = True
        orig_udp = fake_udp._on_datagram

        def udp_drop_once(req: bytes, addr: tuple[str, int]) -> None:
            nonlocal drop_next_udp_bus
            if drop_next_udp_bus and len(req) == 7 and req[1] == P.FN_STATUS and req[2] == P.ST_BUS:
                drop_next_udp_bus = False
                fake_udp.received.append(req)
                return
            orig_udp(req, addr)

        fake_udp._on_datagram = udp_drop_once  # type: ignore[method-assign]
        did_u14 = C.make_did("127.0.0.1_0", 1, 4)
        await until(lambda: tu.can_reach(did_u14) and rec_u.last(did_u14, C.ROOM) == 22.0, timeout=2.0)
        assert any(d.did == did_u14 for d in rec_u.devices)
    finally:
        await tu.stop()
        await fake_udp.stop()
