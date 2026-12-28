"""A virtual-time asyncio loop for soak tests: hours of simulated time in seconds of real time.

``VirtualLoop.time()`` is a counter that jumps straight to the next timer whenever nothing is
ready, so ``asyncio.sleep(3600)`` returns at once. ``time.monotonic`` follows it (patched by
``run``); ``time.time`` follows it too, plus ``wall_offset`` so a test can jump the wall clock.
Loopback I/O still works: before skipping ahead the loop polls its sockets for ``io_grace``
real seconds when it has any registered besides its own wake-up pipe.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

_real_monotonic = time.monotonic
_real_time = time.time


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self, *, io_grace: float = 0.0005) -> None:
        super().__init__()
        self.vt = 1000.0
        self.wall_offset = 0.0
        self.io_grace = io_grace
        self.iterations = 0          # selector polls: a busy loop shows up here
        self.skips = 0               # times the clock jumped to the next timer
        self.exec_pending = 0        # executor jobs running: they take no virtual time
        sel = self._selector
        real_select = sel.select

        def select(timeout: float | None = None):
            self.iterations += 1
            events = real_select(0)
            if events:
                return events
            if timeout is not None and timeout <= 0:
                return events
            if self.exec_pending:               # a thread is working: wait for it in real time
                return real_select(0.05)
            if len(sel.get_map()) > 1:          # sockets besides the self-pipe: let I/O land
                events = real_select(self.io_grace if timeout is None else min(timeout, self.io_grace))
                if events:
                    return events
            if timeout is None:
                # nothing scheduled and nothing ready: nothing can ever wake us but I/O
                return real_select(0.05)
            self.vt += timeout
            self.skips += 1
            return []

        sel.select = select

    def time(self) -> float:
        return self.vt

    def run_in_executor(self, executor, func, *args):
        fut = super().run_in_executor(executor, func, *args)
        self.exec_pending += 1

        def done(_f) -> None:
            self.exec_pending -= 1

        fut.add_done_callback(done)
        return fut

    def advance(self, seconds: float) -> None:
        self.vt += seconds

    def jump_wall(self, seconds: float) -> None:
        """Move the wall clock (``time.time``) only; monotonic time is untouched."""
        self.wall_offset += seconds

    # helpers for leak checks
    def pending_timers(self) -> int:
        return sum(1 for h in self._scheduled if not h.cancelled())

    def live_tasks(self) -> list[asyncio.Task]:
        return [t for t in asyncio.all_tasks(self) if not t.done()]


def _is_macos_syslog_fd(fd: int) -> bool:
    import socket as _sock

    s = None
    try:
        s = _sock.socket(fileno=fd)
        peer = s.getpeername()
        return isinstance(peer, str) and peer.endswith("/var/run/syslog")
    except OSError:
        return False
    finally:
        if s is not None:
            s.detach()


def open_fd_set(limit: int = 4096) -> set[int]:
    out = set()
    for fd in range(limit):
        try:
            os.fstat(fd)
        except OSError:
            continue
        if _is_macos_syslog_fd(fd):
            continue
        out.add(fd)
    return out


def open_fds() -> int:
    return len(open_fd_set())


def run(main: Callable[[VirtualLoop], Awaitable[Any]], *, monkeypatch: Any, io_grace: float = 0.0005) -> Any:
    """Run ``main(loop)`` on a fresh :class:`VirtualLoop` with ``time.monotonic`` and
    ``time.time`` following the loop's clock. Returns its result."""
    loop = VirtualLoop(io_grace=io_grace)
    base_wall = _real_time()
    start_vt = loop.vt
    monkeypatch.setattr(time, "monotonic", lambda: loop.vt)
    monkeypatch.setattr(time, "time", lambda: base_wall + (loop.vt - start_vt) + loop.wall_offset)
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(main(loop))
    finally:
        with contextlib.suppress(Exception):
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
        asyncio.set_event_loop(None)
        loop.close()
        monkeypatch.setattr(time, "monotonic", _real_monotonic)
        monkeypatch.setattr(time, "time", _real_time)
