"""Error paths of the five per-transport MQTT adapters over unihome.net.mqtt."""
from __future__ import annotations

import asyncio
import logging
import ssl

import pytest

from unihome.daemon import mqtt as dm
from unihome.net import mqtt as m
from unihome.transports.central_mips import mqtt as cm
from unihome.transports.cloud import mqtt_client as cl
from unihome.transports.gateway_root import mqtt as gm
from unihome.transports.xiaomihub import mqtt as xm

from .broker import Broker
from .test_net_mqtt_edges import Raw, connack, hold, until


@pytest.fixture
async def broker():
    b = await Broker().start()
    yield b
    await b.close()


def _pub(topic: str) -> m.Publish:
    return m.Publish(topic, b"p", 0, False, False, None)


async def refuse_subs(r, w):
    await connack(r, w)
    while True:
        hdr, body = await m.read_packet(r)
        if hdr & 0xF0 == m.SUBSCRIBE:
            w.write(m.packet(m.SUBACK, body[:2] + b"\x80"))
            await w.drain()


async def wrong_first(r, w):
    await m.read_packet(r)
    w.write(m.packet(m.PINGRESP, b""))
    await w.drain()
    await hold(r)


# ------------------------------------------------------------------ cloud
async def test_cloud_knobs_dispatch_and_stop(caplog):
    c = cl.MqttClient("h", client_id="c", backoff_min=0.5, backoff_max=9)
    assert (c.backoff_min, c.backoff_max) == (0.5, 9)
    c._rng = lambda: 1.0
    assert c._rng() == 1.0 and c._backoff(1) == 1.0
    c.on_message = None
    c._deliver(_pub("t"))                          # no handler: nothing happens
    seen = []

    def bad(t, p, q, r):
        seen.append(t)
        raise RuntimeError("x")
    c.on_message = bad
    with caplog.at_level(logging.ERROR):
        c._deliver(_pub("a"))
    assert seen == ["a"] and "on_message failed" in caplog.text
    gate = asyncio.Event()

    async def slow(t, p, q, r):
        await gate.wait()
    c.on_message = slow
    c._deliver(_pub("b"))
    assert len(c._tasks) == 1
    task = next(iter(c._tasks))
    await c.stop()
    await asyncio.sleep(0)
    assert task.cancelled()


async def test_cloud_subscribe_many_alias(broker):
    c = cl.MqttClient("127.0.0.1", broker.port, client_id="c", keepalive=0)
    await c.connect()
    assert await c._subscribe_many({"a": 1}) == [1]
    await c.stop()


# ------------------------------------------------------------------ central
async def test_central_properties_and_refusals():
    c = cm.MqttClient("cid", keepalive=7, version=5)
    assert (c.version, c.client_id, c.keepalive, c.peer_cert) == (5, "cid", 7, None)
    async with Raw(wrong_first) as b:
        with pytest.raises(cm.MqttError, match="instead of CONNACK") as ei:
            await cm.MqttClient("cid", keepalive=0).connect("127.0.0.1", b.port, ssl_ctx=None, timeout=1)
        assert not ei.value.auth
    async with Raw(refuse_subs) as b:
        c = cm.MqttClient("cid", keepalive=0)
        await c.connect("127.0.0.1", b.port, ssl_ctx=None, timeout=1)
        with pytest.raises(cm.MqttError, match="subscribe refused"):
            await c.subscribe([("a", 0)])
        await c.disconnect()


async def test_central_tls_close_before_connack_is_auth():
    """A TLS 1.3 hub that drops the link after the handshake refused our certificate."""
    c = cm.MqttClient("cid", keepalive=0)

    async def fake_open(*a, **k):
        c._s.peer_cert = {"subject": ()}
        raise asyncio.IncompleteReadError(b"", 2)
    c._s.open = fake_open
    with pytest.raises(cm.MqttError, match="certificate refused") as ei:
        await c.connect("127.0.0.1", 1, ssl_ctx=ssl.create_default_context(), timeout=1)
    assert ei.value.auth


# ------------------------------------------------------------------ daemon
async def test_daemon_publish_failures_and_ssl(broker, caplog):
    c = dm.MqttClient("127.0.0.1", broker.port, client_id="d", keepalive=0)
    await c.start(timeout=2)

    async def broken(data):
        raise m.MqttError("send failed")
    c.send = broken
    assert await c.publish("t", "x") is False
    assert await c.publish_many([("t", "x")]) is False
    del c.send
    await c.stop()
    assert dm.MqttClient("h")._make_ssl() is None
    ctx = dm.MqttClient("h", tls=True, tls_insecure=True)._make_ssl()
    assert ctx.verify_mode == ssl.CERT_NONE and not ctx.check_hostname
    assert dm.MqttClient("h", tls=True)._make_ssl().verify_mode == ssl.CERT_REQUIRED

    async def bad(msg):
        raise RuntimeError("async handler")
    with caplog.at_level(logging.ERROR):
        await dm.MqttClient._guard(bad(None))
    assert "async handler failed" in caplog.text


async def test_daemon_handler_errors_are_logged(caplog):
    c = dm.MqttClient("h")
    hits = []

    def sync_bad(msg):
        raise RuntimeError("x")

    async def async_ok(msg):
        hits.append(msg.topic)
    c.subscribe_handler("a/#", sync_bad)
    c.subscribe_handler("a/+", async_ok)
    c.subscribe_handler("b", async_ok)
    with caplog.at_level(logging.ERROR):
        c._deliver(_pub("a/1"))
    await until(lambda: hits)
    assert hits == ["a/1"] and "MQTT handler failed for a/1" in caplog.text


async def test_daemon_unreachable_logs_and_keeps_trying(caplog):
    c = dm.MqttClient("127.0.0.1", 1, client_id="d", reconnect_min=5)
    with caplog.at_level(logging.WARNING):
        await c.start(timeout=0.1)
    assert not c.connected and "will keep retrying" in caplog.text
    await c.stop()


# ------------------------------------------------------------------ gateway
async def test_gateway_properties_refusal_and_protocol_error():
    c = gm.AsyncMqttClient(client_id="g", keepalive=9)
    assert (c.client_id, c.keepalive, c.connected) == ("g", 9, False)
    with pytest.raises(ValueError):
        await c.publish("t", b"", qos=1)
    assert c._deliver(_pub("t")) is None

    async def refuse(r, w):
        await connack(r, w, b"\x00\x05")
    async with Raw(refuse) as b:
        with pytest.raises(ConnectionError, match="rc=5"):
            await gm.AsyncMqttClient("127.0.0.1", b.port, keepalive=0).connect()
    async with Raw(wrong_first) as b:
        with pytest.raises(gm.MqttProtocolError):
            await gm.AsyncMqttClient("127.0.0.1", b.port, keepalive=0).connect()


async def test_gateway_lost_without_callback_and_bad_callback(caplog):
    c = gm.AsyncMqttClient()
    c._lost(None)                           # no on_close registered: just logs
    c.on_close(lambda: (_ for _ in ()).throw(RuntimeError("cb")))
    with caplog.at_level(logging.ERROR):
        c._lost(OSError("x"))
    assert "on_close callback failed" in caplog.text


# ------------------------------------------------------------------ xiaomihub
async def test_xhub_errors():
    async with Raw(wrong_first) as b:
        c = xm.MqttClient("127.0.0.1", b.port, client_id="x", keepalive=0)
        with pytest.raises(xm.MqttError, match="no CONNACK"):
            await c.connect()
        assert c.closed.is_set() and c.close_reason is None and c.ping_rtt_ms is None

    async def refuse(r, w):
        await connack(r, w, b"\x00\x03")
    async with Raw(refuse) as b:
        with pytest.raises(xm.MqttError) as ei:
            await xm.MqttClient("127.0.0.1", b.port, client_id="x", keepalive=0).connect()
        assert not isinstance(ei.value, xm.AuthError) and ei.value.code == 3

    async with Raw(refuse_subs) as b:
        c = xm.MqttClient("127.0.0.1", b.port, client_id="x", keepalive=30)
        await c.connect()
        with pytest.raises(xm.MqttError, match="refused"):
            await c.subscribe(["a"])
        await c.close()
        with pytest.raises(xm.MqttError, match="not connected"):
            await c.publish("t", b"")

    async def silent(r, w):
        await connack(r, w)
        await hold(r)
    async with Raw(silent) as b:
        c = xm.MqttClient("127.0.0.1", b.port, client_id="x", keepalive=30)
        await c.connect()
        with pytest.raises(xm.MqttError, match="SUBACK timeout"):
            await c.subscribe(["a"], timeout=0.05)
        c._s._lost(OSError("x"))
        with pytest.raises(xm.MqttError, match="not connected"):   # re-raised as is
            await c.subscribe(["a"])
        assert isinstance(c.close_reason, OSError)
        await c.close()
