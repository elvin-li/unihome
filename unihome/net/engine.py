"""Shared async connection engine primitives for transports and platforms.

Centralizes RTT EWMA smoothing, error accounting, TCP reachability probes,
task cancellation, and exponential-backoff reconnect loops so transports share
identical timing and health semantics.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .backoff import Backoff


def record_rtt(
    health: Any,
    rtt_ms: float,
    *,
    alpha: float = 0.3,
    preserve_existing: bool = False,
    clock: Callable[[], float] | None = time.monotonic,
    update_state: bool = False,
) -> float:
    """Update *health* with an EWMA RTT sample and optional liveness/state flags."""
    ms = max(0.0, float(rtt_ms))
    if not (preserve_existing and health.rtt_ms_ewma is not None):
        old = health.rtt_ms_ewma
        health.rtt_ms_ewma = ms if old is None else (1.0 - alpha) * old + alpha * ms
    if clock is not None:
        health.last_ok = clock()
    if update_state:
        health.connected = True
        health.state = "connected"
    return ms


def record_error(
    health: Any,
    err: BaseException | str,
    *,
    count: bool = True,
    disconnect: bool = False,
) -> None:
    """Record a failure message and optional error counter / disconnect transition."""
    if count:
        health.errors += 1
    msg = err if isinstance(err, str) else (str(err) or type(err).__name__)
    health.last_error = msg[:200]
    if disconnect:
        health.connected = False
        health.state = "error"


async def tcp_probe(host: str, port: int, *, timeout: float = 0.5) -> float | None:
    """Attempt a single non-blocking TCP connect; return RTT in ms or None on failure."""
    t0 = time.monotonic()
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return None
    rtt_ms = (time.monotonic() - t0) * 1000.0
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return rtt_ms


async def cancel_task(task: asyncio.Task[Any] | None) -> None:
    """Cancel *task* if active and await its clean termination."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class ReconnectingRunner:
    """Uniform async supervisor running a connect/session coroutine with backoff."""

    __slots__ = ("_target", "_backoff", "_name", "_on_error", "_stopped", "_task")

    def __init__(
        self,
        target: Callable[[], Awaitable[None]],
        *,
        backoff: Backoff | None = None,
        min_s: float = 1.0,
        max_s: float = 60.0,
        jitter: str = "spread",
        name: str = "reconnect",
        on_error: Callable[[Exception], Awaitable[None] | None] | None = None,
    ) -> None:
        self._target = target
        self._backoff = backoff or Backoff(min_s, max_s, jitter=jitter)
        self._name = name
        self._on_error = on_error
        self._stopped = True
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return not self._stopped and self._task is not None and not self._task.done()

    def reset_backoff(self) -> None:
        self._backoff.reset()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(self._run(), name=self._name)

    async def stop(self) -> None:
        self._stopped = True
        task = self._task
        self._task = None
        await cancel_task(task)

    async def _run(self) -> None:
        while not self._stopped:
            try:
                await self._target()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._on_error is not None:
                    res = self._on_error(exc)
                    if asyncio.iscoroutine(res):
                        await res
            if self._stopped:
                break
            await asyncio.sleep(self._backoff.next())
