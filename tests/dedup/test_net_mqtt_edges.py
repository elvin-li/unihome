"""unihome.net.mqtt: error paths and edge cases (loopback brokers only)."""
from __future__ import annotations

import asyncio
import logging
import struct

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


class Raw:
    """Broker driven by a test coroutine ``handler(reader, writer)``."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.server = None
        self.port = 0

    async def __aenter__(self) -> Raw:
        self.server = await asyncio.start_server(self._conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _conn(self, r, w) -> None:
        try:
            await self.handler(r, w)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            w.close()

    async def __aexit__(self, *exc) -> None:
        self.server.close()
        await self.server.wait_closed()


async def connack(r, w, body=b"\x00\x00") -> None:
    await m.read_packet(r)
    w.write(m.packet(m.CONNACK, body))
    await w.drain()


async def hold(r) -> None:
    while True:
        await m.read_packet(r)


@pytest.fixture
async def broker():
    b = await Broker().start()
    yield b
    await b.close()


# ------------------------------------------------------------------ session
def test_session_rejects_bad_version_and_runs_out_of_ids():
    with pytest.raises(ValueError):
        m.MqttSession("x", version=3)
    s = m.MqttSession("x")
    assert s.next_pid() == 1 and not s.pid_busy(1)
    s.pid_busy = lambda p: True            # every id in flight
    with pytest.raises(m.MqttError):
        s.next_pid()
    s.pid_busy = lambda p: p != 77
    assert s.next_pid() == 77


async def test_open_wrong_first_packet_and_bad_connack():
    async def suback(r, w):
        await connack(r, w, body=b"\x00\x01\x00")      # 3 bytes: not a 3.1.1 CONNACK
        await hold(r)
    async with Raw(suback) as b:
        s = m.MqttSession("x", keepalive=0)
        with pytest.raises(m.MqttError, match="instead of CONNACK"):
            await s.open("127.0.0.1", b.port)
        assert not s.connected and s.writer is None

    async def wrong(r, w):
        await m.read_packet(r)
        w.write(m.packet(m.SUBACK, b"\x00\x01\x00"))
        await w.drain()
        await hold(r)
    async with Raw(wrong) as b:
        with pytest.raises(m.MqttError):
            await m.MqttSession("x", keepalive=0).open("127.0.0.1", b.port)


async def test_v5_refusal_codes():
    async def refuse(r, w):
        await connack(r, w, body=b"\x00\x87\x00")
    async with Raw(refuse) as b:
        with pytest.raises(m.ConnectRefused) as ei:
            await m.MqttSession("x", keepalive=0, version=5).open("127.0.0.1", b.port)
    assert ei.value.auth and ei.value.code == 0x87 and "0x87" in str(ei.value)


class BadWriter:
    def __init__(self, write_exc=None, wait_exc=None) -> None:
        self.write_exc, self.wait_exc, self.closed = write_exc, wait_exc, False

    def write(self, data):
        if self.write_exc:
            raise self.write_exc

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        if self.wait_exc:
            raise self.wait_exc


async def test_send_failure_marks_lost_and_close_swallows_it():
    closed = []
    s = m.MqttSession("x", keepalive=0, on_close=closed.append)
    s._closed, s.writer = False, BadWriter(write_exc=OSError("gone"), wait_exc=OSError("x"))
    with pytest.raises(m.MqttError, match="send failed"):
        await s.send(b"x")
    assert not s.connected and isinstance(closed[0], OSError)
    s._lost(None)                      # already closed: nothing more happens
    assert len(closed) == 1
    s._closed = False                  # close() while the writer is broken
    await s.close()
    assert s.writer is None


async def test_on_close_handler_error_is_logged(caplog):
    def bad(exc):
        raise RuntimeError("boom")
    s = m.MqttSession("x", keepalive=0, on_close=bad)
    s._closed, s.writer = False, BadWriter()
    with caplog.at_level(logging.ERROR):
        s._lost(None)
    assert "close handler failed" in caplog.text


async def test_request_timeout_and_pending_failed_on_loss():
    async def silent(r, w):
        await connack(r, w)
        await hold(r)
    async with Raw(silent) as b:
        s = m.MqttSession("x", keepalive=0, ack_timeout=0.05)
        await s.open("127.0.0.1", b.port)
        with pytest.raises(m.MqttError, match="ack timeout"):
            await s.subscribe([("a", 0)])
        fut = asyncio.ensure_future(s.request(m.SUBACK, 9, m.build_subscribe(9, [("a", 0)]), timeout=5))
        await until(lambda: s._pending)
        s._lost(OSError("x"))
        with pytest.raises(m.MqttError, match="connection lost: OSError"):
            await fut
        await s.close()


async def test_publish_refused_by_reason_code():
    async def refusing(r, w):
        await connack(r, w, body=b"\x00\x00\x00")
        while True:
            hdr, body = await m.read_packet(r)
            if hdr & 0xF0 == m.PUBLISH:
                msg = m.parse_publish(hdr, body, 5)
                kind = m.PUBACK if msg.qos == 1 else m.PUBREC
                w.write(m.packet(kind, struct.pack(">H", msg.packet_id) + b"\x87"))
                await w.drain()
    async with Raw(refusing) as b:
        s = m.MqttSession("x", keepalive=0, version=5)
        await s.open("127.0.0.1", b.port)
        for qos in (1, 2):
            with pytest.raises(m.MqttError, match="refused rc=0x87"):
                await s.publish("t", b"x", qos)
        await s.close()


async def test_receive_loop_odd_packets(caplog):
    got = []

    def handler(msg):
        got.append(msg.topic)
        if msg.topic == "boom":
            raise RuntimeError("bad handler")

    async def script(r, w):
        await connack(r, w)
        w.write(m.build_publish("boom", b""))
        w.write(m.build_publish("ok", b""))
        w.write(m.build_ack(m.PUBACK, 99))           # nobody waits for it
        w.write(m.packet(0xF0, b""))                  # AUTH: ignored in 3.1.1
        w.write(bytes((m.PINGRESP, 0)))               # no ping was sent
        w.write(m.packet(m.DISCONNECT, b"\x8e"))
        await w.drain()
        await hold(r)
    async with Raw(script) as b:
        closed = []
        s = m.MqttSession("x", keepalive=0, on_message=handler, on_close=closed.append)
        with caplog.at_level(logging.DEBUG, logger="unihome.net.mqtt"):
            await s.open("127.0.0.1", b.port)
            await until(lambda: closed)
        assert got == ["boom", "ok"] and "message handler failed" in caplog.text
        assert "ignoring mqtt packet 0xf0" in caplog.text
        assert isinstance(closed[0], m.MqttError) and "0x8e" in str(closed[0])
        await s.close()


async def test_receive_without_handler_and_ping_loop_exit():
    async def script(r, w):
        await connack(r, w)
        w.write(m.build_publish("a", b"1"))
        w.write(m.build_publish("a", b"2", 1, 5))
        await w.drain()
        await hold(r)
    async with Raw(script) as b:
        s = m.MqttSession("x", keepalive=1, ping_tick=0.01, ping_idle=100)
        await s.open("127.0.0.1", b.port)
        await asyncio.sleep(0.05)
        assert s.connected
        task = s._ping_task
        s._closed = True                 # the loop notices on its next tick and returns
        await asyncio.wait_for(task, 1)
        await s.close()


async def test_call_maybe_async_logs(caplog):
    async def bad():
        raise RuntimeError("x")
    with caplog.at_level(logging.ERROR):
        await m.call_maybe_async(bad)
    assert "callback failed" in caplog.text


# ------------------------------------------------------------------ client
async def test_client_start_twice_and_stop_fails_waiters():
    c = m.MqttClient("127.0.0.1", 1, client_id="c", keepalive=0, backoff=Backoff(5, 5),
                     connect_timeout=0.2)
    c.set_credentials("u", "p")
    assert c._creds is not None
    await c.start()
    task = c._run_task
    await c.start()
    assert c._run_task is task
    pub = asyncio.ensure_future(c.publish("t", b"x", 1, timeout=5))
    await until(lambda: c._acks)
    await c.stop()
    with pytest.raises(m.MqttError, match="client stopped"):
        await pub


def test_client_pid_allocation():
    c = m.MqttClient("h", client_id="c")
    loop = asyncio.new_event_loop()
    try:
        c._acks = {1: loop.create_future()}
        c._inflight = {2: ("t", b"", False)}
        assert c._next_pid(busy=lambda p: p == 3) == 4
        c._acks = {p: loop.create_future() for p in range(1, 0x10000)}
        with pytest.raises(m.MqttError):
            c._next_pid()
    finally:
        loop.close()


async def test_client_not_connected_paths():
    c = m.MqttClient("h", client_id="c")
    with pytest.raises(m.MqttError):
        await c.send(b"x")
    with pytest.raises(ValueError):
        await c.subscribe("a", 2)
    assert await c.subscribe("a", 1) is None and c._subs == {"a": 1}
    with pytest.raises(m.MqttError):
        await c.subscribe_many({"a": 0})
    await c.unsubscribe("a")
    assert c._subs == {}
    with pytest.raises(m.MqttError):
        await c.publish("t", b"x")
    with pytest.raises(ValueError):
        await c.publish("t", b"x", 2)


async def test_client_refused_subscription_and_send_failure(broker, caplog):
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c", keepalive=0, ack_timeout=2)
    await c.start()
    await c.wait_connected(2)
    real = broker._client  # noqa: F841 - keep the broker as is; patch the session reply instead
    s = c.session

    async def refused(filters, timeout=None):
        return [0x80, 1]
    s.subscribe = refused
    with caplog.at_level(logging.WARNING):
        assert await c.subscribe_many({"x": 0, "y": 1}) == [0x80, 1]
    assert "refused subscription: x" in caplog.text

    async def broken(data):
        raise m.MqttError("send failed")
    c.send = broken
    with pytest.raises(asyncio.TimeoutError):
        await c.publish("q", b"x", 1, timeout=0.05)    # kept for resend, not raised
    await c.stop()


async def test_client_on_ack_ignores_unknown_and_done():
    c = m.MqttClient("h", client_id="c")
    assert c._on_ack(m.SUBACK, 1, b"") is False
    assert c._on_ack(m.PUBACK, 1, b"") is False
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    fut.set_result(None)
    c._inflight[3], c._acks[3] = ("t", b"", False), fut
    assert c._on_ack(m.PUBACK, 3, b"") is True and 3 not in c._inflight
    c._inflight[4] = ("t", b"", False)
    assert c._on_ack(m.PUBACK, 4, b"") is True        # no waiter left
    assert c._deliver(m.Publish("t", b"", 0, False, False, None)) is None


async def test_client_cancelled_while_connecting():
    async def mute(r, w):
        await hold(r)                    # never answers CONNECT
    async with Raw(mute) as b:
        c = m.MqttClient("127.0.0.1", b.port, client_id="c", keepalive=0, connect_timeout=5)
        await c.start()
        await asyncio.sleep(0.05)
        await c.stop()
        assert c._run_task is None and not c.connected


async def test_client_no_reconnect_stops_after_first_loss(broker):
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c", keepalive=0, reconnect=False)
    await c.start()
    await c.wait_connected(2)
    broker.kick()
    await asyncio.wait_for(c._run_task, 2)
    assert c.connects == 1 and c.reconnects == 0 and c.last_error
    await c.stop()


@pytest.mark.parametrize("ready_after", [False, True])
async def test_client_restore_failure(broker, ready_after, caplog):
    downs = []
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c", keepalive=0,
                     ready_after_restore=ready_after, backoff=Backoff(5, 5),
                     on_disconnect=downs.append)
    calls = []

    async def restore():
        calls.append(1)
        raise m.MqttError("restore broke")
    c._after_connect = restore
    with caplog.at_level(logging.DEBUG, logger="unihome.net.mqtt"):
        await c.start()
        if ready_after:
            await until(lambda: downs)
            assert isinstance(downs[0], m.MqttError) and not c.connected
        else:
            await c.wait_connected(2)
            assert "restore after connect failed" in caplog.text
    await c.stop()


async def test_client_session_ends_without_reason(broker):
    c = m.MqttClient("127.0.0.1", broker.port, client_id="c", keepalive=0, backoff=Backoff(5, 5))
    await c.start()
    await c.wait_connected(2)
    c.session._lost(None)                 # a loss with no exception attached
    await until(lambda: not c.connected)
    assert c.last_error == ""
    await c.stop()
