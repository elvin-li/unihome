"""unihome.net.mqtt: the one shared MQTT client."""
from __future__ import annotations

import asyncio

import pytest

from unihome.net import mqtt as m
from unihome.net.backoff import Backoff

from .broker import Broker


async def until(cond, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


@pytest.fixture
async def broker():
    b = await Broker().start()
    yield b
    await b.close()


def test_codec_roundtrip_and_caps():
    assert m.encode_remaining_length(128) == b"\x80\x01"
    with pytest.raises(ValueError):
        m.encode_remaining_length(m.MAX_REMAINING + 1)
    with pytest.raises(m.MqttError):
        m.mqtt_string("x" * 70000)
    pkt = m.build_publish("a/b", b"x", 1, 7, True, dup=True)
    assert pkt[0] == 0x3B
    msg = m.parse_publish(pkt[0], pkt[2:])
    assert msg == m.Publish("a/b", b"x", 1, True, True, 7)
    v5 = m.build_publish("a", b"p", 2, 3, version=5)
    assert m.parse_publish(v5[0], v5[2:], 5).payload == b"p"
    with pytest.raises(ValueError):
        m.build_publish("a/#", b"", check_topic=True)
    c = m.build_connect("id", 30, "u", "p", will=m.Will("s", b"off", True, 1))
    assert c[9] == 0x02 | 0x04 | 0x08 | 0x20 | 0x80 | 0x40
    assert m.topic_matches("a/+/c", "a/b/c") and not m.topic_matches("a/b", "a/b/c")
    with pytest.raises(m.MqttError):
        m.parse_publish(0x30, b"\x00\x09ab")


async def test_read_packet_checks_size_before_body():
    r = asyncio.StreamReader()
    r.feed_data(b"\x30" + m.encode_remaining_length(101))
    with pytest.raises(m.MqttError):
        await asyncio.wait_for(m.read_packet(r, 100), 1)
    r = asyncio.StreamReader()
    r.feed_data(b"\x30\xff\xff\xff\xff\x01")
    with pytest.raises(m.MqttError):
        await asyncio.wait_for(m.read_packet(r), 1)


def test_connect_refused_flags_auth():
    assert m.ConnectRefused(5).auth_failed and not m.ConnectRefused(3).auth_failed
    assert m.ConnectRefused(0x87, 5).auth and m.ConnectRefused(0x87, 5).code == 0x87


async def test_session_qos_0_1_2_and_inbound_dedupe(broker):
    got: list[m.Publish] = []
    s = m.MqttSession("s1", keepalive=0, on_message=got.append)
    await s.open("127.0.0.1", broker.port)
    assert s.connected
    await s.publish("t/0", b"a")
    await s.publish("t/1", b"b", 1)
    await s.publish("t/2", b"c", 2)
    assert [(p.topic, p.qos) for p in broker.published] == [("t/0", 0), ("t/1", 1), ("t/2", 2)]
    assert await s.subscribe([("x/#", 1)]) == [1]
    await broker.push("x/y", b"1", qos=2, pid=5)
    await broker.push("x/y", b"1", qos=2, pid=5)      # resend before PUBREL: not delivered again
    await broker.push("x/z", b"2", qos=1, pid=6)
    await until(lambda: len(got) == 2)
    assert [(g.topic, g.qos) for g in got] == [("x/y", 2), ("x/z", 1)]
    await s.unsubscribe(["x/#"])
    await s.close()
    assert not s.connected


async def test_session_async_handler_is_awaited_in_order(broker):
    seen = []

    async def h(msg):
        await asyncio.sleep(0)
        seen.append(msg.payload)
    s = m.MqttSession("s2", keepalive=0, on_message=h)
    await s.open("127.0.0.1", broker.port)
    for i in range(5):
        await broker.push("a", str(i).encode())
    await until(lambda: len(seen) == 5)
    assert seen == [b"0", b"1", b"2", b"3", b"4"]
    await s.close()


async def test_session_on_close_once_and_pending_fail(broker):
    closed = []
    s = m.MqttSession("s3", keepalive=0, on_close=closed.append)
    await s.open("127.0.0.1", broker.port)
    broker.kick()
    await until(lambda: closed)
    assert len(closed) == 1 and not s.connected
    with pytest.raises(m.MqttError):
        await s.publish("a", b"x")
    await s.close()
    assert len(closed) == 1


async def test_session_dead_link_and_ping_rtt(broker):
    closed = []
    s = m.MqttSession("s4", keepalive=1, ping_tick=0.1, dead_after=0.5, on_close=closed.append)
    await s.open("127.0.0.1", broker.port)
    await until(lambda: s.ping_rtt_ms is not None)
    broker.answer_ping = False
    await until(lambda: closed, timeout=3)
    assert isinstance(closed[0], m.MqttError) and "keepalive" in str(closed[0])
    await s.close()


async def test_session_refused_and_unreachable(broker):
    broker.refuse_rc = 5
    s = m.MqttSession("s5", keepalive=0)
    with pytest.raises(m.ConnectRefused) as ei:
        await s.open("127.0.0.1", broker.port)
    assert ei.value.auth_failed and not s.connected
    with pytest.raises(OSError):
        await m.MqttSession("s6").open("127.0.0.1", 1, timeout=1)


async def test_client_reconnects_restores_subs_and_resends_qos1(broker):
    got = []
    ups, downs = [], []
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c1", keepalive=0,
                     on_message=got.append, on_connect=lambda: ups.append(1),
                     on_disconnect=downs.append, backoff=Backoff(0.01, 0.05), ack_timeout=3)
    await c.start()
    await c.wait_connected(2)
    assert await c.subscribe("s/#", 1) == 1
    broker.drop_puback_once = True
    await c.publish("q", b"once", qos=1)
    assert [(p.topic, p.dup) for p in broker.published if p.topic == "q"] == [("q", False), ("q", True)]
    await until(lambda: len(ups) == 2)
    assert broker.subs[-1] == [("s/#", 1)] and c.connects == 2 and c.reconnects == 1 and downs
    await broker.push("s/1", b"v")
    await until(lambda: got)
    await c.stop()
    assert not c.connected


async def test_client_auth_failure_hook_and_credentials():
    b = await Broker().start()
    b.refuse_rc = 4
    fails, calls = [], []

    async def creds():
        calls.append(1)
        if len(calls) > 1:
            b.refuse_rc = 0
        return "u", "fake"
    c = m.MqttClient("127.0.0.1", b.port, client_id="c2", credentials=creds, keepalive=0,
                     on_auth_failed=lambda: fails.append(1), backoff=Backoff(0.01, 0.02))
    await c.start()
    await c.wait_connected(2)
    assert fails == [1] and len(calls) == 2 and "ConnectRefused" in (c.last_exception.__class__.__name__)
    await c.stop()
    await b.close()


async def test_client_ready_after_restore(broker):
    seen_subs = []

    def on_connect():
        seen_subs.append(len(broker.subs))
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c3", keepalive=0,
                     ready_after_restore=True, on_connect=on_connect)
    c.add_subscription("a/#")
    await c.start()
    await c.wait_connected(2)
    assert broker.subs == [[("a/#", 0)]] and seen_subs == [1]
    await c.stop()


def test_backoff_styles():
    assert [Backoff(1, 8).delay(i) for i in range(5)] == [1, 2, 4, 8, 8]
    eq = Backoff(1, 8, jitter="equal", rng=lambda: 0.0)
    assert eq.delay(3) == 4
    sp = Backoff(1, 8, jitter="spread", spread=0.2, rng=lambda: 1.0)
    assert sp.delay(0) == pytest.approx(1.2)
    b = Backoff(0.5, 2)
    assert [b.next(), b.next(), b.next(), b.next()] == [0.5, 1, 2, 2]
    b.reset()
    assert b.next() == 0.5
    with pytest.raises(ValueError):
        Backoff(1, 2, jitter="bogus")


def test_backoff_current_failed_reset():
    b = Backoff(1, 4, jitter="spread", spread=0.2, rng=lambda: 0.5)   # 0.5 -> factor 1.0
    assert b.current() == 1 and b.current() == 1
    b.failed()
    b.failed()
    b.failed()
    assert b.current() == 4
    b.reset()
    assert b.current() == 1


async def test_subscribe_many_chunks_large_batches(broker):
    c = m.MqttClient("127.0.0.1", broker.port, client_id="chunk-c", keepalive=0, subscribe_chunk=16)
    await c.start()
    await c.wait_connected(2)
    try:
        subs = {f"d/{i}/p": 1 for i in range(50)}
        codes = await c.subscribe_many(subs)
        assert len(codes) == 50 and all(code == 1 for code in codes)
        assert [len(batch) for batch in broker.subs] == [16, 16, 16, 2]
    finally:
        await c.stop()


async def test_immediate_drop_after_connect_does_not_reset_backoff():
    async def kick_on_sub(r, w):
        try:
            while True:
                hdr, body = await m.read_packet(r)
                kind = hdr & 0xF0
                if kind == m.CONNECT:
                    w.write(m.packet(m.CONNACK, b"\x00\x00"))
                    await w.drain()
                elif kind == m.SUBSCRIBE:
                    w.close()
                    return
        except (asyncio.IncompleteReadError, ConnectionError, m.MqttError):
            pass

    srv = await asyncio.start_server(kick_on_sub, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    c = m.MqttClient(
        "127.0.0.1", port, client_id="drop-c", keepalive=0,
        backoff=Backoff(0.02, 0.2, jitter="none"), stable_after=5.0,
    )
    c.add_subscription("device/1/state/#", qos=1)
    try:
        await c.start()
        await until(lambda: c.reconnects >= 3, timeout=3.0)
        assert c.backoff.attempt >= 3
    finally:
        await c.stop()
        srv.close()
        await srv.wait_closed()


def test_parse_connack_props_receive_maximum():
    assert m.parse_connack_props(bytes.fromhex("00000622000a210014"), 5) == {0x22: 10, 0x21: 20}
    assert m.parse_connack_props(bytes.fromhex("00000622000a210014"), 4) == {}
    assert m.parse_connack_props(b"\x00\x00", 5) == {}
    assert m.parse_connack_props(b"\x00\x00\x05\x21", 5) == {}


async def test_session_v5_receive_maximum_and_quota_retry():
    import struct

    active = 0
    peak = 0
    calls = 0
    refuse_count = 2

    async def serve(r, w):
        nonlocal active, peak, calls
        try:
            while True:
                hdr, body = await m.read_packet(r)
                kind = hdr & 0xF0
                if kind == m.CONNECT:
                    w.write(m.packet(m.CONNACK, bytes.fromhex("000003210002")))
                elif kind == m.PUBLISH:
                    msg = m.parse_publish(hdr, body, 5)
                    calls += 1
                    active += 1
                    peak = max(peak, active)
                    await asyncio.sleep(0.01)
                    assert msg.packet_id is not None
                    if calls <= refuse_count:
                        active -= 1
                        w.write(m.packet(m.PUBREC, struct.pack(">HB", msg.packet_id, m.RC_QUOTA_EXCEEDED)))
                    else:
                        w.write(m.build_ack(m.PUBREC, msg.packet_id))
                elif kind == m.PUBREL:
                    pid = struct.unpack(">H", body[:2])[0]
                    active = max(0, active - 1)
                    w.write(m.build_ack(m.PUBCOMP, pid))
                elif kind == m.DISCONNECT:
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, m.MqttError):
            pass
        finally:
            w.close()

    srv = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    s = m.MqttSession("v5-test", keepalive=0, version=5)
    try:
        await s.open("127.0.0.1", port)
        assert s.receive_maximum == 2
        await asyncio.gather(*(s.publish("t/q2", b"x", qos=2) for _ in range(6)))
        assert peak <= 2
        assert calls == 8  # 2 initial 0x97 refusals + 6 successful publishes

        refuse_count = calls + 10
        with pytest.raises(m.MqttError, match="rc=0x97") as err:
            await s.publish("t/q2", b"x", qos=2)
        assert err.value.code == m.RC_QUOTA_EXCEEDED
    finally:
        await s.close()
        srv.close()
        await srv.wait_closed()
