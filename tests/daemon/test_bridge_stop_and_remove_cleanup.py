"""Regression tests for MqttBridge command guard after stop() and _remove_device cleanup."""
from __future__ import annotations

import asyncio

import pytest

from unihome.core.bus import EventBus
from unihome.daemon.bridge import MqttBridge
from unihome.daemon.config import Config
from unihome.daemon.demo import LAMP, DemoHub
from unihome.daemon.mqtt import Message


class _FakeMqtt:
    def __init__(self) -> None:
        self.published: list[tuple[str, object]] = []
        self.handlers: list[tuple[str, object]] = []

    def subscribe_handler(self, flt: str, handler) -> None:
        self.handlers.append((flt, handler))

    async def publish(self, topic: str, payload=b"", **kw) -> bool:
        self.published.append((topic, payload))
        return True


@pytest.mark.asyncio
async def test_on_command_ignored_after_stop_and_before_attach() -> None:
    bus = EventBus()
    hub = DemoHub(bus)
    mqtt = _FakeMqtt()
    bridge = MqttBridge(Config(), bus, hub, mqtt=mqtt)
    await bridge.sync()

    topic = f"unihome/unihome/{LAMP.replace('.', '_')}/light/set"
    # Before attach(): _started is False, so command must not spawn a worker or queue.
    bridge._on_command(Message(topic=topic, payload=b"ON"))
    assert bridge._cmd_queues == {}
    assert bridge._cmd_workers == {}

    # After attach() and stop(): _started is False again, so late commands must be ignored.
    bridge.attach()
    await bridge.stop()
    bridge._on_command(Message(topic=topic, payload=b"OFF"))
    await asyncio.sleep(0)
    assert bridge._cmd_queues == {}
    assert bridge._cmd_workers == {}


@pytest.mark.asyncio
async def test_remove_device_clears_drop_warn_at() -> None:
    bus = EventBus()
    hub = DemoHub(bus)
    mqtt = _FakeMqtt()
    bridge = MqttBridge(Config(), bus, hub, mqtt=mqtt)
    bridge.attach()
    await bridge.sync()

    bridge._drop_warn_at[LAMP] = 123.45
    await bridge._remove_device(LAMP)
    assert LAMP not in bridge._drop_warn_at
    await bridge.stop()
