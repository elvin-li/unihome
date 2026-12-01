import asyncio

import pytest

from unihome.daemon.mqtt import MqttClient, topic_matches

from .fake_broker import FakeBroker


@pytest.fixture
async def broker():
    b = FakeBroker()
    await b.start()
    yield b
    await b.stop()


async def until(pred, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < end, "condition not reached"
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("flt,topic,ok", [
    ("a/b", "a/b", True), ("a/+", "a/b", True), ("a/+", "a/b/c", False), ("a/#", "a/b/c", True),
    ("a/#", "a", True), ("+/+/set", "x/y/set", True), ("+/+/set", "x/set", False), ("a/b/c", "a/b", False),
])
def test_topic_matches(flt, topic, ok):
    assert topic_matches(flt, topic) is ok


async def test_connect_auth_pubsub_retain_qos1(broker):
    got = []
    c = MqttClient("127.0.0.1", broker.port, client_id="t1", username="u", password="pw",
                   will_topic="w/status", will_payload=b"offline")
    await c.subscribe("x/+/y", got.append)
    await c.start()
    assert c.connected
    assert broker.connects[0]["user"] == "u" and broker.connects[0]["has_password"]
    assert broker.connects[0]["will_topic"] == "w/status"
    assert await c.publish("x/1/y", "hello", qos=1, retain=True)
    await until(lambda: len(got) == 1)
    assert got[0].text == "hello" and not got[0].retain
    assert broker.retained["x/1/y"] == b"hello"
    assert await c.publish("x/1/y", b"", retain=True)           # clears retained
    await until(lambda: "x/1/y" not in broker.retained)
    await c.stop()


async def test_publish_when_disconnected_returns_false():
    c = MqttClient("127.0.0.1", 1)
    assert await c.publish("a", "b") is False


async def test_auth_refused_keeps_retrying_without_crash():
    b = FakeBroker(require_auth=("u", "good"))
    await b.start()
    try:
        c = MqttClient("127.0.0.1", b.port, username="u", password="bad", reconnect_min=0.02, reconnect_max=0.05)
        await c.start(timeout=0.2)
        assert not c.connected
        await until(lambda: len(b.connects) >= 2)
        await c.stop()
    finally:
        await b.stop()


async def test_reconnect_resubscribes_and_runs_on_connect(broker):
    got, connects = [], []

    async def on_connect():
        connects.append(1)

    c = MqttClient("127.0.0.1", broker.port, reconnect_min=0.02, reconnect_max=0.05, on_connect=on_connect)
    await c.subscribe("t/#", got.append)
    await c.start()
    broker.drop_all()
    await until(lambda: len(connects) == 2 and c.connected)
    broker.inject("t/a", "again")
    await until(lambda: [m.text for m in got] == ["again"])
    assert c.reconnects >= 1
    await c.stop()


async def test_will_published_on_unclean_loss_only(broker):
    watcher = MqttClient("127.0.0.1", broker.port, client_id="w")
    seen = []
    await watcher.subscribe("w/status", seen.append)
    await watcher.start()
    victim = MqttClient("127.0.0.1", broker.port, client_id="v", will_topic="w/status", will_payload=b"offline",
                        reconnect_min=5)
    await victim.start()
    await victim.stop()                       # clean: no will
    await asyncio.sleep(0.1)
    assert seen == []
    victim2 = MqttClient("127.0.0.1", broker.port, client_id="v2", will_topic="w/status",
                         will_payload=b"offline", reconnect_min=5)
    await victim2.start()
    broker.clients[-1].writer.close()          # unclean
    await until(lambda: len(seen) == 1)
    assert seen[0].text == "offline"
    await victim2.stop()
    await watcher.stop()


async def test_async_handler_and_handler_errors_isolated(broker):
    got = []

    def bad(_m):
        raise RuntimeError("boom")

    async def good(m):
        got.append(m.text)

    c = MqttClient("127.0.0.1", broker.port)
    await c.subscribe("z", bad)
    await c.subscribe("z", good)
    await c.start()
    broker.inject("z", "ok")
    await until(lambda: got == ["ok"])
    await c.stop()
