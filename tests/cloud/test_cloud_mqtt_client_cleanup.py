"""Pure unit tests for cloud MqttClient self-stop and coroutine cleanup."""
from __future__ import annotations

import asyncio

import pytest

from unihome.net import mqtt as net_mqtt
from unihome.transports.cloud.mqtt_client import MqttClient


@pytest.mark.asyncio
async def test_cloud_mqtt_stop_inside_on_message_does_not_deadlock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = asyncio.Event()
    sibling_cancelled = False

    async def _noop_super_stop(self) -> None:
        return None

    monkeypatch.setattr(net_mqtt.MqttClient, "stop", _noop_super_stop)

    client: MqttClient

    async def _on_msg(_topic: str, _payload: bytes, _qos: int, _retain: bool) -> None:
        await asyncio.wait_for(client.stop(), timeout=1.0)
        done.set()

    client = MqttClient("127.0.0.1", 1883, client_id="test-cid", on_message=_on_msg)

    async def _sibling() -> None:
        nonlocal sibling_cancelled
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            sibling_cancelled = True
            raise

    sibling_task = asyncio.create_task(_sibling())
    client._tasks.add(sibling_task)
    await asyncio.sleep(0)

    client._deliver(net_mqtt.Publish(topic="t", payload=b"p", qos=0, retain=False, dup=False, packet_id=None))
    await asyncio.wait_for(done.wait(), timeout=1.0)

    assert sibling_task.cancelled()
    assert sibling_cancelled is True
    assert not client._tasks


@pytest.mark.asyncio
async def test_cloud_mqtt_deliver_closes_coro_when_create_task_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = []

    async def _on_msg(_topic: str, _payload: bytes, _qos: int, _retain: bool) -> None:
        await asyncio.sleep(0)

    client = MqttClient("127.0.0.1", 1883, client_id="test-cid", on_message=_on_msg)

    def _boom_create_task(coro):
        created.append(coro)
        raise RuntimeError("loop closing")

    with monkeypatch.context() as mp:
        mp.setattr(asyncio, "create_task", _boom_create_task)
        client._deliver(net_mqtt.Publish(topic="t", payload=b"p", qos=0, retain=False, dup=False, packet_id=None))

    assert len(created) == 1
    assert created[0].cr_frame is None
