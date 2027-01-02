"""Pure unit tests for daemon app, MQTT client, and HTTP API lifecycle cleanup."""
from __future__ import annotations

import asyncio
import signal
from types import SimpleNamespace

import pytest

from unihome.core.bus import EventBus
from unihome.daemon.app import Daemon
from unihome.daemon.config import Config, HttpConfig, MqttConfig
from unihome.daemon.http_api import HttpApi
from unihome.daemon.metrics import Metrics
from unihome.daemon.mqtt import Message, MqttClient
from unihome.net import mqtt as net_mqtt


class _FailingStartHub:
    def __init__(self) -> None:
        self.stopped = 0

    async def start(self) -> None:
        raise RuntimeError("hub boom")

    async def stop(self) -> None:
        self.stopped += 1


@pytest.mark.asyncio
async def test_daemon_start_cleans_up_when_hub_start_fails() -> None:
    hub = _FailingStartHub()

    async def _factory(_cfg: Config):
        return EventBus(), hub

    cfg = Config(http=HttpConfig(enabled=False), mqtt=MqttConfig(enabled=False))
    daemon = Daemon(cfg, stack_factory=_factory)

    with pytest.raises(RuntimeError, match="hub boom"):
        await daemon.start()

    assert hub.stopped == 1
    assert daemon.hub is None
    assert daemon._stopped.is_set()


@pytest.mark.asyncio
async def test_daemon_stop_clears_references_upfront_on_cancel() -> None:
    cfg = Config(http=HttpConfig(enabled=False), mqtt=MqttConfig(enabled=False))
    daemon = Daemon(cfg)

    bridge_stops = 0

    async def _cancel_bridge_stop() -> None:
        nonlocal bridge_stops
        bridge_stops += 1
        raise asyncio.CancelledError

    daemon.bridge = SimpleNamespace(stop=_cancel_bridge_stop)  # type: ignore[assignment]
    daemon.mqtt = SimpleNamespace(stop=lambda: asyncio.sleep(0))  # type: ignore[assignment]
    daemon.http = SimpleNamespace(stop=lambda: asyncio.sleep(0))  # type: ignore[assignment]
    daemon.hub = SimpleNamespace(stop=lambda: asyncio.sleep(0))  # type: ignore[assignment]

    with pytest.raises(asyncio.CancelledError):
        await daemon.stop()

    assert bridge_stops == 1
    assert daemon.bridge is None
    assert daemon.mqtt is None
    assert daemon.http is None
    assert daemon.hub is None
    assert daemon._stopped.is_set()

    # Second stop is a clean no-op and does not double-stop bridge.
    await daemon.stop()
    assert bridge_stops == 1


@pytest.mark.asyncio
async def test_daemon_run_forever_removes_signal_handlers_on_start_error(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()
    added: list[signal.Signals] = []
    removed: list[signal.Signals] = []

    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, _cb: added.append(sig))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: removed.append(sig))

    hub = _FailingStartHub()

    async def _factory(_cfg: Config):
        return EventBus(), hub

    cfg = Config(http=HttpConfig(enabled=False), mqtt=MqttConfig(enabled=False))
    daemon = Daemon(cfg, stack_factory=_factory)

    with pytest.raises(RuntimeError, match="hub boom"):
        await daemon.run_forever()

    assert added == [signal.SIGINT, signal.SIGTERM]
    assert removed == [signal.SIGINT, signal.SIGTERM]
    assert hub.stopped == 1


@pytest.mark.asyncio
async def test_mqtt_client_start_cancel_calls_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MqttClient("127.0.0.1", 1883)
    started = False
    stopped = False

    async def _super_start(self) -> None:
        nonlocal started
        started = True

    async def _super_stop(self) -> None:
        nonlocal stopped
        stopped = True

    async def _block_wait(_timeout: float | None = None) -> None:
        await asyncio.Future()

    monkeypatch.setattr(net_mqtt.MqttClient, "start", _super_start)
    monkeypatch.setattr(net_mqtt.MqttClient, "stop", _super_stop)
    monkeypatch.setattr(client, "wait_connected", _block_wait)

    task = asyncio.create_task(client.start(timeout=5.0))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert started is True
    assert stopped is True


@pytest.mark.asyncio
async def test_mqtt_client_stop_cancels_handler_tasks_even_if_super_stop_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MqttClient("127.0.0.1", 1883)

    async def _bad_super_stop(self) -> None:
        raise RuntimeError("super stop failed")

    monkeypatch.setattr(net_mqtt.MqttClient, "stop", _bad_super_stop)

    pending_task = asyncio.create_task(asyncio.sleep(60))
    client._tasks.add(pending_task)

    with pytest.raises(RuntimeError, match="super stop failed"):
        await client.stop()

    assert pending_task.cancelled()
    assert not client._tasks


@pytest.mark.asyncio
async def test_mqtt_client_invoke_handler_closes_coro_when_create_task_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = MqttClient("127.0.0.1", 1883)

    async def _handler(_msg: Message) -> None:
        await asyncio.sleep(0)

    guard_seen = []

    def _boom_create_task(coro):
        guard_seen.append(coro)
        raise RuntimeError("loop closing")

    loop = asyncio.get_running_loop()
    created_coro = None

    def _wrapped(msg: Message):
        nonlocal created_coro
        created_coro = _handler(msg)
        return created_coro

    with monkeypatch.context() as mp:
        mp.setattr(loop, "create_task", _boom_create_task)
        client._invoke_handler(_wrapped, Message("t", b"p"))
    assert created_coro is not None
    assert created_coro.cr_frame is None
    assert len(guard_seen) == 1
    assert guard_seen[0].cr_frame is None


@pytest.mark.asyncio
async def test_http_api_stop_clears_runner_even_when_cleanup_raises() -> None:
    api = HttpApi(HttpConfig(enabled=True), SimpleNamespace(), Metrics())  # type: ignore[arg-type]
    calls = 0

    async def _bad_cleanup() -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("cleanup boom")

    api._runner = SimpleNamespace(cleanup=_bad_cleanup)

    with pytest.raises(RuntimeError, match="cleanup boom"):
        await api.stop()

    assert api._runner is None
    assert calls == 1

    # Subsequent stop does not re-run cleanup on the stale runner.
    await api.stop()
    assert calls == 1
