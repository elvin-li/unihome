"""Shared fakes for gwroot tests. No network, no real device."""
from __future__ import annotations

import asyncio
import json

import pytest

from unihome.core.bus import EventBus
from unihome.transports.gateway_root.shell import ShellResult


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


class FakeMqttClient:
    """In-memory MqttClient: records publishes, feeds messages to the handler."""

    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []
        self.subscribed: list[str] = []
        self.connected = False
        self._handler = None

    def on_message(self, handler) -> None:
        self._handler = handler

    async def connect(self) -> None:
        self.connected = True

    async def subscribe(self, topics: list[str]) -> None:
        self.subscribed.extend(topics)

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        self.published.append((topic, payload))

    async def disconnect(self) -> None:
        self.connected = False

    async def feed(self, topic: str, payload) -> None:
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode()
        elif isinstance(payload, str):
            payload = payload.encode()
        res = self._handler(topic, payload)
        if asyncio.iscoroutine(res):
            await res

    def last_json(self) -> dict:
        return json.loads(self.published[-1][1])


class FakeRunner:
    """ShellRunner that records commands and returns canned results."""

    def __init__(self, results: dict[str, ShellResult] | None = None,
                 default: ShellResult | None = None) -> None:
        self.results = results or {}
        self.default = default or ShellResult(stdout="ok", exit_code=0)
        self.connected = False
        self.closed = False
        self.ran: list[str] = []

    async def connect(self) -> None:
        self.connected = True

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult:
        self.ran.append(command)
        return self.results.get(command, self.default)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_mqtt() -> FakeMqttClient:
    return FakeMqttClient()
