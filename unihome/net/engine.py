"""Shared async connection engine primitives for transports and platforms.

Centralizes RTT EWMA smoothing, error accounting, TCP reachability probes,
task cancellation, and exponential-backoff reconnect loops so transports share
identical timing and health semantics.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import math
import os
import re
import socket
import stat
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from typing import Any, TypeVar

from .backoff import Backoff
from .pathlog import warn_path

_T = TypeVar("_T")


def chunked(items: Iterable[_T], size: int) -> Iterator[list[_T]]:
    """Yield consecutive lists of at most ``max(1, size)`` items."""
    step = max(1, int(size))
    buf: list[_T] = []
    for item in items:
        buf.append(item)
        if len(buf) >= step:
            yield buf
            buf = []
    if buf:
        yield buf


async def read_bounded_response(resp: Any, max_bytes: int) -> bytes | None:
    """Read an HTTP response body across all chunks up to ``max_bytes + 1`` bytes.

    Uses ``content.iter_chunked`` on real ``aiohttp.StreamReader`` instances so
    multi-chunk Unix/TCP/TLS streams are read completely to EOF while still aborting
    immediately once ``max_bytes`` is exceeded; falls back to single-call ``content.read``
    or ``resp.read`` for lightweight test doubles.
    """
    content = getattr(resp, "content", None)
    iter_chunked = getattr(content, "iter_chunked", None)
    if callable(iter_chunked):
        buf = bytearray()
        chunk_sz = max(1, min(65536, max_bytes + 1))
        async for chunk in iter_chunked(chunk_sz):
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return bytes(buf)
        return bytes(buf)
    read_content = getattr(content, "read", None)
    if callable(read_content):
        data = await read_content(max_bytes + 1)
        if isinstance(data, (bytes, bytearray)) and data:
            return bytes(data)
        text_fn = getattr(resp, "text", None)
        if callable(text_fn):
            txt = await text_fn()
            if isinstance(txt, str) and txt:
                return txt.encode("utf-8")[: max_bytes + 1]
        return bytes(data) if isinstance(data, (bytes, bytearray)) else None
    read_resp = getattr(resp, "read", None)
    if callable(read_resp):
        data = await read_resp()
        if isinstance(data, (bytes, bytearray)) and data:
            return bytes(data)
    text_fn = getattr(resp, "text", None)
    if callable(text_fn):
        txt = await text_fn()
        if isinstance(txt, str) and txt:
            return txt.encode("utf-8")[: max_bytes + 1]
    return None


def record_connected(
    health: Any,
    *,
    state: str = "connected",
    clock: Callable[[], float] | None = time.monotonic,
) -> None:
    """Mark *health* connected with cleared error and optional ``last_ok`` timestamp."""
    health.connected = True
    health.state = state
    health.last_error = ""
    if clock is not None:
        health.last_ok = clock()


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
    if isinstance(rtt_ms, bool):
        return 0.0
    raw = float(rtt_ms)
    if not math.isfinite(raw):
        return 0.0
    ms = max(0.0, raw)
    mono: float | None = None
    if not (preserve_existing and health.rtt_ms_ewma is not None):
        old = health.rtt_ms_ewma
        health.rtt_ms_ewma = ms if old is None else (1.0 - alpha) * old + alpha * ms
        mono = time.monotonic()
        try:
            health.last_rtt_mono = mono
        except AttributeError:
            pass
    if clock is not None:
        health.last_ok = mono if (mono is not None and clock is time.monotonic) else clock()
    if update_state:
        health.connected = True
        health.state = "connected"
    return ms


def clamp_rtt_spike(
    cur: float | None,
    rtt_ms: float,
    spike_pending: bool,
    *,
    trigger_mult: float = 5.0,
    trigger_floor_ms: float = 50.0,
    cap_mult: float = 2.5,
    cap_floor_ms: float = 25.0,
) -> tuple[float, bool]:
    """Dampen a single isolated RTT spike while letting sustained latency shifts through."""
    raw = float("nan") if isinstance(rtt_ms, bool) else float(rtt_ms)
    if not math.isfinite(raw):
        cur_ok = cur is not None and not isinstance(cur, bool) and math.isfinite(cur)
        return (float(cur) if cur_ok else 0.0), False
    ms = max(0.0, raw)
    if cur is not None and ms > max(cur * trigger_mult, trigger_floor_ms) and not spike_pending:
        return min(ms, max(cur * cap_mult, cap_floor_ms)), True
    return ms, False


_TYPE_NAME = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception|Refused|Reset|Timeout)\b")


def _error_type(err: BaseException | str, explicit: str | None) -> str:
    """The exception class, or for free text the first class-like name in it ("link lost:
    ConnectionResetError" -> ConnectionResetError), a timeout phrase, else "error"."""
    if explicit:
        return explicit
    if isinstance(err, BaseException):
        return type(err).__name__
    m = _TYPE_NAME.search(err or "")
    if m:
        return m.group(0)
    low = (err or "").lower()
    return "TimeoutError" if ("timeout" in low or "timed out" in low) else "error"


def record_error(
    health: Any,
    err: BaseException | str,
    *,
    count: bool = True,
    disconnect: bool = False,
    err_type: str | None = None,
) -> None:
    """Record a failure message and optional error counter / disconnect transition.

    ``last_error_type`` (the exception class, or ``err_type``) stays until the next error, so
    a panel can say what the errors were after the path recovered. The first error of each
    path per ``pathlog.WINDOW_S`` is logged at debug level with the type and a short redacted reason."""
    if count:
        health.errors += 1
    msg = err if isinstance(err, str) else (str(err) or type(err).__name__)
    health.last_error = msg[:200]
    etype = _error_type(err, err_type)
    health.last_error_type = etype
    if disconnect:
        health.connected = False
        health.state = "error"
    warn_path(health, "error", etype, msg)


def configure_tcp_socket(writer: asyncio.StreamWriter) -> None:
    """Enable TCP_NODELAY and SO_KEEPALIVE (with keepalive probes) on *writer*'s underlying socket (best effort)."""
    get_info = getattr(writer, "get_extra_info", None)
    sock = get_info("socket") if callable(get_info) else None
    if sock is None:
        return
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    idle_opt = getattr(socket, "TCP_KEEPIDLE", None) or getattr(socket, "TCP_KEEPALIVE", None)
    if idle_opt is not None:
        with contextlib.suppress(OSError, AttributeError):
            sock.setsockopt(socket.IPPROTO_TCP, idle_opt, 30)
    for opt_name, val in (("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            with contextlib.suppress(OSError, AttributeError):
                sock.setsockopt(socket.IPPROTO_TCP, opt, val)


def writer_needs_drain(writer: asyncio.StreamWriter) -> bool:
    """Return True when *writer* requires ``await writer.drain()`` (pressured, closing, or mock)."""
    reader = getattr(writer, "_reader", None)
    if reader is not None and reader.exception() is not None:
        return True
    proto = getattr(writer, "_protocol", None)
    if proto is not None and (
        getattr(proto, "_connection_lost", False) or getattr(proto, "_paused", False)
    ):
        return True
    transport = getattr(writer, "transport", None)
    if transport is None or transport.is_closing():
        return True
    get_buf = getattr(transport, "get_write_buffer_size", None)
    get_limits = getattr(transport, "get_write_buffer_limits", None)
    if not callable(get_buf) or not callable(get_limits):
        return True
    _low, high = get_limits()
    return high <= 0 or get_buf() >= high


async def safe_close_writer(writer: asyncio.StreamWriter | None, *, timeout: float = 1.0) -> None:
    """Close an ``asyncio.StreamWriter`` and wait for close, ignoring transport errors."""
    if writer is None:
        return
    with contextlib.suppress(Exception):
        writer.close()
    with contextlib.suppress(Exception):
        async with asyncio.timeout(timeout):
            await writer.wait_closed()


async def tcp_probe(host: str, port: int, *, timeout: float = 0.5) -> float | None:
    """Attempt a single non-blocking TCP connect; return RTT in ms or None on failure."""
    t0 = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            _reader, writer = await asyncio.open_connection(host, port)
    except (OSError, TimeoutError, RuntimeError):
        return None
    rtt_ms = (time.monotonic() - t0) * 1000.0
    await safe_close_writer(writer)
    return rtt_ms


async def cancel_task(task: asyncio.Task[Any] | None) -> None:
    """Cancel *task* if active and await its clean termination."""
    if task is None or task is asyncio.current_task():
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        cur = asyncio.current_task()
        if cur is not None and cur.cancelling():
            raise
    except Exception:
        pass


def spawn_bg_task(
    tasks: set[asyncio.Task[Any]],
    coro: Any,
    *,
    name: str = "",
    log: Any = None,
    label: str = "",
) -> asyncio.Task[Any] | None:
    """Schedule *coro* on the running loop, track it in *tasks*, and retrieve any exception."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        close_fn = getattr(coro, "close", None)
        if callable(close_fn):
            close_fn()
        return None
    task = loop.create_task(coro, name=name or None)
    tasks.add(task)

    def _done(t: asyncio.Task[Any]) -> None:
        tasks.discard(t)
        if not t.cancelled():
            try:
                exc = t.exception()
            except BaseException:
                return
            if exc is not None and log is not None:
                log.debug("%s failed: %s", label or name or "bg_task", exc)

    task.add_done_callback(_done)
    return task


async def cancel_tasks(
    tasks: Iterable[asyncio.Task[Any] | None],
    *,
    exclude_current: bool = True,
) -> None:
    """Cancel all active tasks in *tasks* and await their termination cleanly."""
    me = asyncio.current_task() if exclude_current else None
    pending: list[asyncio.Task[Any]] = []
    for task in tasks:
        if task is None or task is me:
            continue
        if not task.done():
            task.cancel()
        pending.append(task)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


_CLEANUPS: set[asyncio.Future[Any]] = set()


def _retrieve(fut: asyncio.Future[Any]) -> None:
    _CLEANUPS.discard(fut)
    if not fut.cancelled():
        fut.exception()          # mark it retrieved: the caller may be gone


async def finish_cleanup(aw: Awaitable[_T], *, grace: float = 10.0) -> _T:
    """Await a clean-up (a ``stop()`` / ``close()`` body) that one cancellation cannot cut short.

    A ``stop()`` that swaps an attribute to None and then awaits the old object's close leaks
    that object (its socket, tasks, subprocess) when it is cancelled at that await: nothing
    references it any more. Here the clean-up runs in its own task; when the caller is
    cancelled it still waits up to ``grace`` seconds for the clean-up to end (a second
    cancellation stops waiting), then re-raises ``CancelledError``. The clean-up finishes in
    the background either way."""
    fut = asyncio.ensure_future(aw)
    if not fut.done():
        _CLEANUPS.add(fut)
    fut.add_done_callback(_retrieve)
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.done():
            await asyncio.wait({fut}, timeout=grace)
        raise


async def kill_process(proc: Any, *, terminate_timeout: float = 1.5) -> None:
    """Terminate (then kill if needed) a subprocess and await its exit."""
    if proc is None:
        return
    if getattr(proc, "returncode", None) is None:
        term = getattr(proc, "terminate", None)
        if terminate_timeout > 0 and callable(term):
            with contextlib.suppress(ProcessLookupError, OSError):
                term()
            try:
                await asyncio.wait_for(proc.wait(), terminate_timeout)
                return
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    kill_fn = getattr(proc, "kill", None)
                    if getattr(proc, "returncode", None) is None and callable(kill_fn):
                        with contextlib.suppress(ProcessLookupError, OSError):
                            kill_fn()
                    raise
        kill_fn = getattr(proc, "kill", None)
        if callable(kill_fn):
            with contextlib.suppress(ProcessLookupError, OSError):
                kill_fn()
    wait_fn = getattr(proc, "wait", None)
    if callable(wait_fn):
        with contextlib.suppress(Exception):
            await wait_fn()


_HOSTNAME_RE = re.compile(
    r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)


async def maybe_await(value: Any) -> Any:
    """Await *value* if awaitable, otherwise return it directly."""
    if value is not None and inspect.isawaitable(value):
        return await value
    return value


def unix_socket_present(path: str) -> bool:
    """Return True when *path* exists and is a Unix domain socket."""
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


_ZONE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _parse_ip_literal(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    addr = ipaddress.ip_address(value)
    scope = getattr(addr, "scope_id", None)
    if scope is not None and not _ZONE_ID_RE.fullmatch(scope):
        raise ValueError("bad IPv6 zone ID")
    return addr


def format_host_port(host: str, port: int) -> str:
    """Format ``host:port`` while bracketing bare IPv6 literals."""
    h = str(host or "").strip()
    return f"[{h}]:{port}" if ":" in h and not h.startswith("[") else f"{h}:{port}"


def validate_host(host: str) -> str:
    """Accept an IPv4/IPv6 literal (with optional brackets) or plain hostname; reject option injection."""
    if not isinstance(host, str):
        raise ValueError("bad host")
    raw = host.strip()
    if not raw or raw.startswith("-"):
        raise ValueError("bad host")
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1]
        try:
            addr = _parse_ip_literal(inner)
        except ValueError as exc:
            raise ValueError("bad bracketed IPv6 host") from exc
        if addr.version != 6:
            raise ValueError("bracketed host must be IPv6")
        return str(addr)
    try:
        return str(_parse_ip_literal(raw))
    except ValueError:
        pass
    if not _HOSTNAME_RE.fullmatch(raw):
        raise ValueError("bad host: expected an IP literal or hostname")
    return raw


class ReconnectingRunner:
    """Uniform async supervisor running a connect/session coroutine with backoff."""

    __slots__ = ("_backoff", "_name", "_on_error", "_stopped", "_target", "_task")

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
        if self.running:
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
                    with contextlib.suppress(Exception):
                        await maybe_await(self._on_error(exc))
            if self._stopped:
                break
            await asyncio.sleep(self._backoff.next())
