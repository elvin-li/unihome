from __future__ import annotations

import asyncio
import gc
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ble.router_ssh_proxy import RouterBleProxyConfig, RouterBleProxyManager
from unihome.ble.sources import BleakSource, NativeMacosBleSource


@pytest.mark.asyncio
async def test_native_macos_ble_start_cancel_stops_abandoned_scanner() -> None:
    started = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    class _FakeNativeScanner:
        def wakeup_fd(self) -> int:
            return -1

        def drain(self) -> list[Any]:
            return []

        def stop(self) -> None:
            stopped.set()

    def _slow_factory(*, timeout_ms: int) -> _FakeNativeScanner:
        assert timeout_ms >= 100
        started.set()
        release.wait(timeout=2.0)
        return _FakeNativeScanner()

    src = NativeMacosBleSource(SimpleNamespace(), scanner_factory=_slow_factory)
    task = asyncio.create_task(src.start())
    await asyncio.to_thread(started.wait, 2.0)
    assert started.is_set()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    for _ in range(50):
        if stopped.is_set():
            break
        await asyncio.sleep(0.01)

    assert stopped.is_set(), "abandoned native scanner was not stopped after start() cancellation"
    assert src.running is False
    assert src._scanner is None


@pytest.mark.asyncio
async def test_bleak_source_start_rollback_preserves_original_error_and_cancel() -> None:
    seen_devices = {"dev1": object()}

    class _FailingStartAndStopScanner:
        def __init__(self, *, start_exc: BaseException) -> None:
            self._start_exc = start_exc
            self._backend = SimpleNamespace(seen_devices=seen_devices)
            self.stop_calls = 0

        async def start(self) -> None:
            raise self._start_exc

        async def stop(self) -> None:
            self.stop_calls += 1
            raise RuntimeError("stop failed on unstarted scanner")

    # Case 1: regular start failure must not be masked by rollback stop() failure.
    scanner1 = _FailingStartAndStopScanner(start_exc=OSError("bluetooth adapter busy"))
    src1 = BleakSource(SimpleNamespace(), scanner_factory=lambda **_: scanner1)
    with pytest.raises(OSError, match="bluetooth adapter busy"):
        await src1.start()
    assert scanner1.stop_calls == 1
    assert src1._scanner is None
    assert src1.running is False
    assert seen_devices == {}

    # Case 2: CancelledError during start() must not be swallowed by rollback stop() failure.
    seen_devices["dev2"] = object()
    start_entered = asyncio.Event()

    class _HangingStartFailingStopScanner:
        def __init__(self) -> None:
            self._backend = SimpleNamespace(seen_devices=seen_devices)
            self.stop_calls = 0

        async def start(self) -> None:
            start_entered.set()
            await asyncio.Future()

        async def stop(self) -> None:
            self.stop_calls += 1
            raise RuntimeError("stop failed after cancel")

    scanner2 = _HangingStartFailingStopScanner()
    src2 = BleakSource(SimpleNamespace(), scanner_factory=lambda **_: scanner2)
    task = asyncio.create_task(src2.start())
    await asyncio.wait_for(start_entered.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert scanner2.stop_calls == 1
    assert src2._scanner is None
    assert src2.running is False
    assert seen_devices == {}


@pytest.mark.asyncio
async def test_router_ble_proxy_manager_consumes_background_task_exceptions() -> None:
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))
    try:
        mgr = RouterBleProxyManager(lambda _adv, _pid: None)

        done_ev = asyncio.Event()

        async def _boom() -> None:
            try:
                raise RuntimeError("background stop boom")
            finally:
                done_ev.set()

        task = asyncio.create_task(_boom())
        mgr._track_pid_task("router_ble:192.168.31.1", task)
        await asyncio.wait_for(done_ev.wait(), timeout=1.0)
        # Drop references without awaiting `task` and force GC to verify _done retrieved the exception.
        del task
        await asyncio.sleep(0)
        gc.collect()
        await asyncio.sleep(0)

        assert not loop_errors, f"unretrieved background task exception leaked: {loop_errors}"
        assert not mgr._stop_tasks
        assert not mgr._pending_stop_by_pid
    finally:
        loop.set_exception_handler(prev_handler)


@pytest.mark.asyncio
async def test_router_ble_proxy_manager_stop_stops_detached_clients_when_tasks_cancelled() -> None:
    mgr = RouterBleProxyManager(lambda _adv, _pid: None)
    mgr._running = True

    cfg = RouterBleProxyConfig(host="192.168.31.1", proxy_id="router_ble:192.168.31.1").validated()
    stop_calls: list[bool] = []

    class _FakeClient:
        def __init__(self, config: RouterBleProxyConfig) -> None:
            self.config = config

        async def stop(self, *, restore_router: bool = False) -> None:
            stop_calls.append(restore_router)

    fake_cli = _FakeClient(cfg)
    mgr._configs[cfg.effective_id] = cfg
    mgr._clients[cfg.effective_id] = fake_cli  # type: ignore[assignment]

    # Put a blocking previous task on this pid so _stop_after_prev is waiting on `prev`
    # when mgr.stop() cancels all pending _stop_tasks.
    gate = asyncio.Event()

    async def _blocker() -> None:
        await gate.wait()

    prev_task = asyncio.create_task(_blocker())
    mgr._track_pid_task(cfg.effective_id, prev_task)

    # Removing the proxy detaches fake_cli from mgr._clients and schedules _stop_after_prev.
    mgr.set_proxies([])
    assert cfg.effective_id not in mgr._clients
    assert fake_cli in mgr._stopping_clients  # type: ignore[comparison-overlap]

    # Immediately stop the manager before _stop_after_prev can run fake_cli.stop().
    await mgr.stop(restore_router=False)

    assert stop_calls == [False], "detached client was leaked when pending stop task was cancelled"
    assert not mgr._stopping_clients
    assert not mgr._clients
    assert not mgr._stop_tasks
    assert not mgr._pending_stop_by_pid
