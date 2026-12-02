"""Tests for unified connection engine primitives in unihome.net.engine."""
from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from unihome.net import (
    Backoff,
    ReconnectingRunner,
    cancel_task,
    record_error,
    record_rtt,
    tcp_probe,
)


def test_record_rtt_and_error() -> None:
    health = SimpleNamespace(
        connected=False,
        rtt_ms_ewma=None,
        errors=0,
        last_error="",
        last_ok=None,
        state="idle",
    )
    record_rtt(health, 10.0, alpha=0.5, clock=lambda: 100.0, update_state=True)
    assert health.rtt_ms_ewma == 10.0
    assert health.last_ok == 100.0
    assert health.connected is True
    assert health.state == "connected"

    # preserve_existing=True does not overwrite populated EWMA
    record_rtt(health, 500.0, preserve_existing=True, clock=lambda: 105.0)
    assert health.rtt_ms_ewma == 10.0
    assert health.last_ok == 105.0

    # Normal smoothing
    record_rtt(health, 20.0, alpha=0.5, clock=lambda: 110.0)
    assert health.rtt_ms_ewma == 15.0

    record_error(health, RuntimeError("boom"), count=True, disconnect=True)
    assert health.errors == 1
    assert health.last_error == "boom"
    assert health.connected is False
    assert health.state == "error"


@pytest.mark.asyncio
async def test_tcp_probe_and_cancel_task() -> None:
    async def _close_conn(_r, w) -> None:
        w.close()
        with contextlib.suppress(Exception):
            await w.wait_closed()

    srv = await asyncio.start_server(_close_conn, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        rtt = await tcp_probe("127.0.0.1", port, timeout=1.0)
        assert rtt is not None and rtt >= 0.0
    finally:
        srv.close()
        await asyncio.wait_for(srv.wait_closed(), timeout=2.0)

    assert await tcp_probe("127.0.0.1", port, timeout=0.2) is None

    t = asyncio.get_running_loop().create_task(asyncio.sleep(10))
    await cancel_task(t)
    assert t.cancelled() or t.done()


@pytest.mark.asyncio
async def test_reconnecting_runner_recovers_and_stops() -> None:
    attempts = 0
    errors: list[str] = []
    ready = asyncio.Event()

    async def session() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("transient")
        runner.reset_backoff()
        ready.set()
        await asyncio.sleep(5)

    runner = ReconnectingRunner(
        session,
        backoff=Backoff(0.02, 0.05, jitter="none"),
        on_error=lambda e: errors.append(str(e)),
    )
    await runner.start()
    await asyncio.wait_for(ready.wait(), timeout=1.0)
    assert attempts == 2
    assert errors == ["transient"]
    assert runner.running is True
    await runner.stop()
    assert runner.running is False
