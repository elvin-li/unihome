"""Shared helpers: percentile stats, loopback-only socket guard, RSS, timing loops."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import platform
import socket
import statistics
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any


# --------------------------------------------------------------------- safety
def _check_addr(addr: Any) -> None:
    if isinstance(addr, tuple) and addr:
        host = addr[0]
        if isinstance(host, bytes):
            host = host.decode()
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise AssertionError(f"bench must not resolve/connect to names: {host!r}") from None
        if not ip.is_loopback:
            raise AssertionError(f"bench must not touch non-loopback address {host}")


@contextlib.contextmanager
def loopback_only() -> Iterator[None]:
    """Make every outgoing connect/send to a non-loopback address raise.

    Covers TCP connect and UDP sendto. Hard safety rule: benches never reach the
    home LAN (192.168.1.0/24), the production hub or any device.
    """
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_sendto = socket.socket.sendto

    def connect(self, addr):
        _check_addr(addr)
        return real_connect(self, addr)

    def connect_ex(self, addr):
        _check_addr(addr)
        return real_connect_ex(self, addr)

    def sendto(self, data, *args):
        if args:
            _check_addr(args[-1])
        return real_sendto(self, data, *args)

    socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto = connect, connect_ex, sendto
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto = (
            real_connect, real_connect_ex, real_sendto)


# ---------------------------------------------------------------------- stats
def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return float("nan")
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def summarize(samples_ms: list[float]) -> dict[str, float]:
    s = sorted(samples_ms)
    if not s:
        return {"n": 0}
    return {
        "n": len(s),
        "min": round(s[0], 4),
        "p50": round(percentile(s, 0.50), 4),
        "p90": round(percentile(s, 0.90), 4),
        "p99": round(percentile(s, 0.99), 4),
        "max": round(s[-1], 4),
        "mean": round(statistics.fmean(s), 4),
    }


async def measure(fn: Callable[[], Awaitable[Any]], n: int, warmup: int = 20) -> list[float]:
    """Run ``fn`` sequentially, return per-call wall time in ms (after warmup)."""
    for _ in range(warmup):
        await fn()
    out: list[float] = []
    pc = time.perf_counter
    for _ in range(n):
        t0 = pc()
        await fn()
        out.append((pc() - t0) * 1000.0)
    return out


async def measure_concurrent(fn: Callable[[], Awaitable[Any]], n: int, width: int) -> dict[str, float]:
    """``n`` calls with ``width`` in flight. Returns throughput and latency summary."""
    lat: list[float] = []
    sem = asyncio.Semaphore(width)
    pc = time.perf_counter

    async def one() -> None:
        async with sem:
            t0 = pc()
            await fn()
            lat.append((pc() - t0) * 1000.0)

    t0 = pc()
    await asyncio.gather(*(one() for _ in range(n)))
    wall = pc() - t0
    res = summarize(lat)
    res["per_s"] = round(n / wall, 1)
    return res


async def until(pred: Callable[[], bool], timeout: float = 5.0, step: float = 0.002) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(step)
    return pred()


# --------------------------------------------------------------------- memory
def rss_mb(pid: int | None = None) -> float:
    """Current resident set size of a process in MiB (stdlib only, no ``ps``).

    Linux: /proc/<pid>/statm. macOS: ``proc_pidinfo(PROC_PIDTASKINFO)`` through ctypes.
    """
    pid = pid or os.getpid()
    if sys.platform.startswith("linux"):
        with open(f"/proc/{pid}/statm") as f:
            return round(int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576.0, 1)
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util

        lib = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
        buf = ctypes.create_string_buffer(256)
        n = lib.proc_pidinfo(pid, 4, 0, buf, 256)   # PROC_PIDTASKINFO -> struct proc_taskinfo
        if n >= 16:
            resident = int.from_bytes(buf.raw[8:16], "little")  # pti_resident_size
            return round(resident / 1048576.0, 1)
    return peak_rss_mb()


def peak_rss_mb() -> float:
    import resource
    v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(v / (1024.0 * 1024.0) if sys.platform == "darwin" else v / 1024.0, 1)


# ---------------------------------------------------------------- loop probes
@dataclass
class LoopLag:
    """Samples event loop scheduling lag: how late a 1 ms timer fires."""
    interval: float = 0.001
    samples: list[float] = field(default_factory=list)
    _task: asyncio.Task | None = None

    async def _run(self) -> None:
        pc = time.perf_counter
        while True:
            t0 = pc()
            await asyncio.sleep(self.interval)
            self.samples.append(max(0.0, (pc() - t0 - self.interval) * 1000.0))

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._run())

    async def stop(self) -> dict[str, float]:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        return summarize(self.samples)


def env_info() -> dict[str, str]:
    la = os.getloadavg()
    return {"python": platform.python_version(), "platform": platform.platform(),
            "machine": platform.machine(), "cpus": str(os.cpu_count()),
            "loadavg_at_start": ", ".join(f"{x:.1f}" for x in la)}


async def idle_probe(seconds: float = 1.0) -> dict[str, float]:
    """Loop iterations per second and CPU ms while nothing is asked of the process.

    Counts ``BaseEventLoop._run_once`` calls (one per loop wakeup). A fake peer living in
    the same loop is included, so treat the number as an upper bound for the transport.
    """
    loop = asyncio.get_running_loop()
    real = loop._run_once  # type: ignore[attr-defined]
    n = {"v": 0}

    def counted() -> None:
        n["v"] += 1
        real()

    loop._run_once = counted  # type: ignore[attr-defined]
    c0, w0 = time.process_time(), time.perf_counter()
    try:
        await asyncio.sleep(seconds)
    finally:
        loop._run_once = real  # type: ignore[attr-defined]
    wall = time.perf_counter() - w0
    return {"loop_wakeups_per_s": round((n["v"] - 2) / wall, 1),
            "cpu_ms": round((time.process_time() - c0) * 1000, 2), "seconds": round(wall, 2)}


def best_of(runs: list[Any], key: str = "") -> Any:
    """Merge repeated runs of the same bench into the least-disturbed result.

    On a shared machine neighbours can only slow samples down, so the best run is closest to
    the code's own cost. A latency summary (dict with ``p50``/``p99``) is taken whole from the
    run with the lowest p50; ``*_us``/``*_ms`` numbers take the minimum, ``*per_s`` the
    maximum; anything else comes from the first run.
    """
    first = runs[0]
    if isinstance(first, dict):
        if "p50" in first and "p99" in first:
            return min(runs, key=lambda r: r["p50"])
        return {k: best_of([r[k] for r in runs if k in r], k) for k in first}
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        if key == "per_s" or key.endswith("_per_s"):
            return max(runs)
        if key.endswith(("_us", "_ms")) or "_us_" in key or key == "start_ms":
            return min(runs)
    return first
