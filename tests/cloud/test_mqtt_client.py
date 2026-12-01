import asyncio

import pytest

from unihome.transports.cloud.mqtt_client import (
    ConnectRefused, MqttClient, MqttError, _varint, topic_matches,
)
from tests.cloud.fakes import FakeBroker


def client(broker, **kw):
    kw.setdefault("backoff_min", 0.02)
    kw.setdefault("backoff_max", 0.1)
    kw.setdefault("ack_timeout", 2)
    return MqttClient("127.0.0.1", broker.port, client_id="unihome-test", **kw)


def test_codec_helpers():
    assert _varint(0) == b"\x00" and _varint(127) == b"\x7f"
    assert _varint(128) == b"\x80\x01" and _varint(16383) == b"\xff\x7f"
    assert topic_matches("a/+/c", "a/b/c") and topic_matches("a/#", "a/b/c")
    assert not topic_matches("a/+", "a/b/c") and not topic_matches("a/b", "a")


async def test_connect_subscribe_publish_qos0_qos1(broker):
    got = []
    c = client(broker, username="u", password="fake-pw", on_message=lambda *a: got.append(a))
    await c.connect()
    assert broker.connects[0] == {"level": 4, "keepalive": 60, "client_id": "unihome-test",
                                  "clean": True, "username": "u", "password": "fake-pw"}
    assert await c.subscribe("dev/+/x", qos=1) == 1
    await broker.publish("dev/1/x", b"hello", qos=1)
    await c.publish("dev/2/x", "loop", qos=1)   # broker echoes to subscribers
    await c.publish("other", b"zero", qos=0)
    for _ in range(50):
        if len(got) >= 2 and broker.clients[0]["acks"] and len(broker.received) >= 2:
            break
        await asyncio.sleep(0.02)
    assert ("dev/1/x", b"hello", 1, False) in got and ("dev/2/x", b"loop", 0, False) in got
    assert broker.clients[0]["acks"] == [1]          # we PUBACKed the broker's QoS1
    assert ("other", b"zero", 0, False) in broker.received
    await c.unsubscribe("dev/+/x")
    assert "dev/+/x" not in broker.clients[0]["subs"]
    await c.stop()
    assert not c.connected


async def test_async_handler_runs_as_task(broker):
    got = asyncio.Queue()

    async def h(topic, payload, qos, retain):
        await got.put(payload)
    c = client(broker, on_message=h)
    await c.connect()
    await c.subscribe("t")
    await broker.publish("t", b"a")
    assert await asyncio.wait_for(got.get(), 2) == b"a"
    await c.stop()


async def test_publish_qos0_when_disconnected_raises(broker):
    c = client(broker)
    with pytest.raises(MqttError):
        await c.publish("t", b"x")


async def _reconnect_resubscribes(broker):
    # R3 fix2: the old version polled for "connects == 2 and the broker has the sub", which is
    # true as soon as the broker handles SUBSCRIBE, before the client gets SUBACK and calls
    # on_connect, so events could still be ["up", "down"] (about 1 run in 3 under load).
    # Wait for the second on_connect itself instead.
    events = []
    second_up = asyncio.Event()

    def up():
        events.append("up")
        if events.count("up") == 2:
            second_up.set()

    c = client(broker, on_connect=up, on_disconnect=lambda e: events.append("down"))
    await c.connect()
    await c.subscribe("keep/#")
    broker.drop_all()
    await asyncio.wait_for(second_up.wait(), 5)
    assert c.connects == 2 and events[:3] == ["up", "down", "up"]
    assert broker.clients and "keep/#" in broker.clients[0]["subs"]
    await c.stop()


async def test_reconnect_resubscribes(broker):
    await _reconnect_resubscribes(broker)


async def test_reconnect_resubscribes_with_slow_restore(broker, monkeypatch):
    """The window that made the old test flaky, widened on purpose: still passes."""
    from unihome.transports.cloud import mqtt_client as m
    orig = m.MqttClient._after_connect

    async def slow(self):
        await orig(self)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(m.MqttClient, "_after_connect", slow)
    await _reconnect_resubscribes(broker)


async def test_qos1_resent_with_dup_after_drop(broker):
    c = client(broker)
    await c.connect()
    broker.drop_puback_once = True
    await asyncio.wait_for(c.publish("q", b"once", qos=1), 3)
    assert [r for r in broker.received if r[0] == "q"] == [("q", b"once", 1, False), ("q", b"once", 1, True)]
    await c.stop()


async def test_keepalive_ping_and_dead_link(broker):
    c = client(broker, keepalive=1)
    await c.connect()
    await asyncio.sleep(1.0)
    assert broker.pings >= 1 and c.connects == 1
    broker.ignore_ping = True
    for _ in range(150):
        if c.connects >= 2:
            break
        await asyncio.sleep(0.02)
    assert c.connects >= 2  # timed out, reconnected
    await c.stop()


async def test_auth_refused_calls_hook_and_uses_fresh_credentials():
    b = await FakeBroker(username="u", password="fake-good").start()
    calls, fails = [], []

    async def creds():
        calls.append(1)
        return "u", ("fake-bad" if len(calls) == 1 else "fake-good")
    c = MqttClient("127.0.0.1", b.port, client_id="x", credentials=creds,
                   on_auth_failed=lambda: fails.append(1), backoff_min=0.01, backoff_max=0.05)
    await c.connect()
    assert len(calls) == 2 and fails == [1] and c.connected
    await c.stop()
    await b.close()


async def test_backoff_jitter_bounds():
    c = MqttClient("127.0.0.1", 1, client_id="x", backoff_min=1, backoff_max=8, rng=lambda: 1.0)
    assert [c._backoff(i) for i in range(5)] == [1, 2, 4, 8, 8]
    c._rng = lambda: 0.0
    assert c._backoff(3) == 4


async def test_connect_error_retries_until_broker_up():
    b = FakeBroker()
    # reserve a port, then close it so the first connects fail
    srv = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    srv.close()
    await srv.wait_closed()
    c = MqttClient("127.0.0.1", port, client_id="x", backoff_min=0.02, backoff_max=0.05)
    await c.start()
    await asyncio.sleep(0.15)
    assert not c.connected and c.last_error
    b.server = await asyncio.start_server(b._handle, "127.0.0.1", port)
    b.port = port
    await c.wait_connected(2)
    await c.stop()
    await b.close()


def test_connect_refused_flags():
    assert ConnectRefused(4).auth_failed and not ConnectRefused(3).auth_failed


async def test_stop_leaves_no_unretrieved_task_exceptions(broker):
    """perf H6: reader/pinger outcomes are retrieved even when stop() cancels _run."""
    import gc
    loop = asyncio.get_running_loop()
    seen = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: seen.append(ctx.get("message")))
    try:
        for keepalive in (1, 60):
            c = client(broker, keepalive=keepalive)
            await c.connect()
            await c.subscribe("t/#")
            await asyncio.sleep(0.3 if keepalive == 1 else 0)
            await c.stop()
            await asyncio.sleep(0.05)
            gc.collect()
            await asyncio.sleep(0)
        assert not [m for m in seen if m and "never retrieved" in m], seen
    finally:
        loop.set_exception_handler(old)
