import asyncio

import pytest

from unihome.transports.xiaomihub.mqtt import AuthError, MqttClient, MqttError

from .fakes import FakeBroker


async def test_roundtrip_and_retained():
    b = await FakeBroker().start()
    b.inject("t/ret", "hello", retain=True)
    got = []
    c = MqttClient("127.0.0.1", b.port, client_id="c1", on_message=lambda t, p, r: got.append((t, p, r)))
    try:
        await c.connect()
        await c.subscribe(["t/+"])
        await c.publish("t/live", b"x")
        for _ in range(50):
            if len(got) >= 2:
                break
            await asyncio.sleep(0.01)
        assert ("t/ret", b"hello", True) in got and ("t/live", b"x", False) in got
        assert b.client_ids == ["c1"]
        with pytest.raises(ValueError):
            await c.publish("t/+", b"")
    finally:
        await c.close()
        await b.stop()
    assert c.closed.is_set()


async def test_auth_refused():
    b = await FakeBroker(user="u", password="p").start()
    try:
        c = MqttClient("127.0.0.1", b.port, client_id="c", username="u", password="bad")
        with pytest.raises(AuthError):
            await c.connect()
        ok = MqttClient("127.0.0.1", b.port, client_id="c", username="u", password="p")
        await ok.connect()
        await ok.close()
    finally:
        await b.stop()


async def test_connect_refused_is_mqtt_error():
    b = await FakeBroker().start()
    port = b.port
    await b.stop()
    with pytest.raises(MqttError):
        await MqttClient("127.0.0.1", port, client_id="c", connect_timeout=1).connect()


async def test_close_detected_on_peer_drop():
    b = await FakeBroker().start()
    c = MqttClient("127.0.0.1", b.port, client_id="c")
    await c.connect()
    await b.drop_clients()
    await asyncio.wait_for(c.closed.wait(), 2)
    await b.stop()
