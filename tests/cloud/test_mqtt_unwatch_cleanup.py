"""Regression tests for CloudMqttTransport.unwatch and _schedule_watch cleanup."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.regions import CloudEndpoints


class _DummyOAuth:
    client_id = "cid"
    device_id = "ha.testdev"
    endpoints = CloudEndpoints("cn", "127.0.0.1", "127.0.0.1", 1883, False)

    async def access_token(self, **_kw: Any) -> str:
        return "tok"


class _DummyClient:
    def __init__(self, *_a: Any, **_kw: Any) -> None:
        self.connected = True
        self._subs: dict[str, int] = {}

    def add_subscription(self, topic: str, qos: int = 1) -> None:
        self._subs[topic] = qos

    async def subscribe_many(self, topics_map: dict[str, int]) -> list[int]:
        self._subs.update(topics_map)
        return [0] * len(topics_map)

    async def unsubscribe_many(self, topic_list: list[str]) -> None:
        for t in topic_list:
            self._subs.pop(t, None)

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


@pytest.mark.asyncio
async def test_unwatch_clears_availability_and_model_state() -> None:
    bus = EventBus()
    avail_events: list[Any] = []
    bus.subscribe(topics.AVAILABILITY, avail_events.append)

    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_DummyClient)  # type: ignore[arg-type]
    t.health.connected = True
    t._device_models["1001"] = "xiaomi.light.test"
    await t.watch(["1001"])
    t._state("1001", {"event": "online"})
    assert t.is_device_confirmed_online("1001") is True

    await t.unwatch("1001")

    assert t.is_device_confirmed_online("1001") is False
    assert "1001" not in t._online_dids
    assert "1001" not in t._device_models
    assert "1001" not in t._confirmed_online_dids

    # Disconnecting after unwatch must NOT emit a bogus offline AvailEvent for 1001
    avail_events.clear()
    t._on_disconnect(None)
    assert avail_events == []


@pytest.mark.asyncio
async def test_unwatch_clears_explicit_offline_state() -> None:
    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_DummyClient)  # type: ignore[arg-type]
    t.health.connected = True
    await t.watch(["1002"])
    t._state("1002", {"event": "offline"})
    assert t.is_device_offline_authoritative("1002") is True

    await t.unwatch("1002")
    assert t.is_device_offline_authoritative("1002") is False
    assert "1002" not in t._explicit_offline_dids


@pytest.mark.asyncio
async def test_schedule_watch_clears_pending_on_prestart_cancel() -> None:
    bus = EventBus()
    t = CloudMqttTransport(bus, _DummyOAuth(), client_factory=_DummyClient)  # type: ignore[arg-type]
    t._stopped = False
    t._known_dids.add("2001")

    t._schedule_watch(["2001"])
    assert "2001" in t._pending_watch
    assert len(t._watch_tasks) == 1
    task = next(iter(t._watch_tasks))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert "2001" not in t._pending_watch
