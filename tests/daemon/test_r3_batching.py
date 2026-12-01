"""perf H4: prop pushes are queued and written in batches by one flusher task."""
import asyncio

from unihome.core.types import PropKey
from unihome.daemon.demo import SENSOR
from unihome.daemon.mqtt import MqttClient

from .conftest import until

BASE = "unihome/t"
TOPIC = f"{BASE}/demo_sensor/temperature/state"


async def test_publish_many_one_write(broker):
    c = MqttClient("127.0.0.1", broker.port, client_id="pm")
    await c.start()
    writes = []
    real = c._send

    async def spy(data):
        writes.append(len(data))
        await real(data)

    c._send = spy
    assert await c.publish_many([("a/1", "x"), ("a/2", b"y"), ("a/3", "")], retain=True)
    assert len(writes) == 1
    await until(lambda: broker.retained.get("a/2") == b"y")
    assert broker.retained["a/1"] == b"x" and "a/3" not in broker.retained
    assert await c.publish_many([]) is True
    await c.stop()
    assert await c.publish_many([("a/1", "z")]) is False


async def test_burst_is_batched_last_value_wins_no_task_per_prop(daemon, broker):
    await until(lambda: TOPIC in broker.retained)
    br = daemon.bridge
    calls = []
    real = br.mqtt.publish_many

    async def spy(items, **kw):
        calls.append(len(items))
        return await real(items, **kw)

    br.mqtt.publish_many = spy
    n0 = len(broker.messages(TOPIC))
    for i in range(2000):
        daemon.hub.push(PropKey(SENSOR, 2, 1), 30.0 + i % 7)
    daemon.hub.push(PropKey(SENSOR, 2, 1), 99.0)
    assert len(br._bg) == 0                       # nothing spawned per prop
    assert len(br._pending) <= 4                  # one entry per topic, not per prop
    await until(lambda: broker.retained[TOPIC] == b"99")
    assert len(broker.messages(TOPIC)) == n0 + 1  # the burst collapsed to the latest value
    assert sum(calls) <= 4 and len(calls) == 1
    assert br._last[TOPIC] == "99"


async def test_batch_failure_rolls_back_and_recovers(daemon, broker):
    await until(lambda: TOPIC in broker.retained)
    br = daemon.bridge
    before = br._last.get(TOPIC)
    real = br.mqtt.publish_many

    async def fail(items, **kw):
        return False

    br.mqtt.publish_many = fail
    daemon.hub.push(PropKey(SENSOR, 2, 1), 55.0)
    await asyncio.sleep(0.05)
    assert br._last.get(TOPIC) == before
    br.mqtt.publish_many = real
    daemon.hub.push(PropKey(SENSOR, 2, 1), 55.0)  # same value again is not deduped away
    await until(lambda: broker.retained[TOPIC] == b"55")


async def test_echo_supersedes_queued_push(daemon, broker):
    await until(lambda: TOPIC in broker.retained)
    br = daemon.bridge
    gate = asyncio.Event()
    real = br.mqtt.publish_many

    async def slow(items, **kw):
        await gate.wait()
        return await real(items, **kw)

    br.mqtt.publish_many = slow
    daemon.hub.push(PropKey(SENSOR, 2, 1), 41.0)  # in flight
    await asyncio.sleep(0.01)
    daemon.hub.push(PropKey(SENSOR, 2, 1), 42.0)  # queued behind it
    echo = asyncio.ensure_future(br._pub_state(TOPIC, "43"))   # newer echo drops the queued 42
    await asyncio.sleep(0.01)
    assert TOPIC not in br._pending and not echo.done()       # waits behind the in-flight 41
    gate.set()
    await asyncio.wait_for(echo, 2)
    br.mqtt.publish_many = real
    assert TOPIC not in br._pending
    await until(lambda: broker.retained[TOPIC] == b"43")   # the echo lands after 41, not before
    assert br._last[TOPIC] == "43"
    assert [m for m in broker.messages(TOPIC)][-2:] == [b"41", b"43"]
