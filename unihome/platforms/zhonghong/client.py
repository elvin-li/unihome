"""ZhongHong VRF gateway sessions over UDP (port 43708) or persistent TCP (port 9999).

ZhongHong gateways expose two local binary channels sharing the exact same frame layout:

* **UDP 43708** (``ZhongHongUdpClient``): active on every Keil-EWEB firmware, including
  local-only builds where TCP 9999 is disabled. Handshakes with ``0xB0`` (16-byte UID),
  ``query_bus`` and ``query_all`` (auto-adapting to gateway address ``0`` or ``1``), syncs
  all units with one 7-byte ``query_all`` datagram every ``poll_interval`` seconds
  (<1 ms RTT on LAN), and accepts unsolicited datagrams at any time.
* **TCP 9999** (``ZhongHongClient``): one persistent socket per gateway; asks for the bus
  list and all statuses once, then relies on pushes plus an idle ``probe_interval`` probe.

Both clients pace consecutive control writes by ``min_command_gap`` (100 ms) so multi-field
climate updates never overrun the gateway's 4800 bps indoor-unit bus queue, and back off
reconnects with :class:`unihome.net.backoff.Backoff`.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_task, configure_tcp_socket, finish_cleanup, safe_close_writer

from . import protocol as P

READ_CHUNK = 4096


@dataclass(slots=True)
class ZhongHongConfig:
    host: str
    port: int = P.DEFAULT_PORT
    gateway_addr: int = P.DEFAULT_GATEWAY_ADDR
    transport: str = "tcp"              # "udp" (port 43708) or "tcp" (port 9999)
    name: str = ""
    key: str = ""                       # stable id used in device ids; default host_gw
    connect_timeout: float = 5.0
    probe_interval: float = 60.0        # TCP: idle seconds before a health probe
    poll_interval: float = 1.0          # UDP: status-of-all sync interval (s)
    probe_timeout: float = 10.0         # wait for any frame after a probe/poll
    max_probe_failures: int = 3
    ack_timeout: float = 3.0            # wait for the echo of a write
    stall_timeout: float = 2.0          # TCP: a half frame idle this long is skipped
    min_command_gap: float = 0.1        # minimum spacing between consecutive VRF writes (s)
    backoff_min: float = 1.0
    backoff_max: float = 60.0

    @property
    def gateway_key(self) -> str:
        return self.key or f"{self.host}_{self.gateway_addr}"


class ZhongHongClient:
    """Async TCP gateway session. Callbacks run on the event loop and must not block.

    ``on_frame(frame)`` gets every checked frame; ``on_state(connected, error)`` fires on
    every connect and disconnect; ``on_rtt(ms)`` after each answered health probe.
    """

    def __init__(self, cfg: ZhongHongConfig, *,
                 on_frame: Callable[[P.Frame], None],
                 on_state: Callable[[bool, str], None] | None = None,
                 on_rtt: Callable[[float], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 open_connection: Callable[..., Any] | None = None) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._open = open_connection or asyncio.open_connection
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max, jitter="spread")
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = True
        self._send_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._acks: dict[bytes, asyncio.Future[None]] = {}
        self._got_frame = asyncio.Event()
        self._rx = asyncio.Event()
        self.connected = False
        self.active_gateway = cfg.gateway_addr
        self.gateway_uid: str | None = None
        self.last_rx: float | None = None
        self.sessions = 0
        self.frames = 0
        self.probes = 0
        self.probe_failures = 0
        self.last_probe_rtt_ms: float | None = None
        self.decoder = P.FrameReader(None)

    # -------------------------------------------------------------- lifecycle

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"zhonghong:{self.cfg.gateway_key}")

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        await cancel_task(task)
        await self._close_with("")

    # -------------------------------------------------------------- session loop

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:     # every failure ends the session; we retry below
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            lasted = self._clock() - t0
            delay = after_session(self._backoff, lasted,
                                  stable_s=stable_after(self.cfg.backoff_max),
                                  settle_s=self.cfg.backoff_min)
            await asyncio.sleep(delay)

    async def _close_with(self, err: str) -> None:
        was = self.connected
        self.connected = False
        if was:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        writer, self._writer = self._writer, None
        self._reader = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(ConnectionError(err or "zhonghong gateway connection closed"))
        self._acks.clear()
        await safe_close_writer(writer)

    async def _session(self) -> None:
        cfg = self.cfg
        reader, writer = await asyncio.wait_for(self._open(cfg.host, cfg.port),
                                                cfg.connect_timeout)
        self._reader, self._writer = reader, writer
        configure_tcp_socket(writer)
        self.decoder = P.FrameReader(None)
        self.active_gateway = cfg.gateway_addr
        self._got_frame.clear()
        self._last_cmd_ts = None
        self.sessions += 1
        self.probe_failures = 0
        self.last_rx = self._clock()
        self.connected = True
        self._on_state(True, "")
        await self._write(P.query_bus(self.active_gateway))
        await self._write(P.query_all(self.active_gateway))
        reader_task = asyncio.ensure_future(self._read_loop(reader))
        probe_task: asyncio.Task[None] | None = None
        wait_frame = asyncio.ensure_future(self._got_frame.wait())
        first_wait = min(0.4, cfg.connect_timeout * 0.5)
        try:
            done, _ = await asyncio.wait(
                {reader_task, wait_frame},
                timeout=first_wait,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if reader_task in done:
                exc = reader_task.exception()
                if exc is not None:
                    raise exc
                raise ConnectionError("zhonghong session ended")
            if not done:
                alt = 0 if self.active_gateway != 0 else 1
                await self._write(P.query_bus(alt))
                await self._write(P.query_all(alt))
            wait_frame.cancel()
            with contextlib.suppress(BaseException):
                await wait_frame
            probe_task = asyncio.ensure_future(self._probe_loop())
            done, _ = await asyncio.wait({reader_task, probe_task},
                                         return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc
            raise ConnectionError("zhonghong session ended")
        finally:
            if not wait_frame.done():
                wait_frame.cancel()
            with contextlib.suppress(BaseException):
                await wait_frame
            await cancel_task(reader_task)
            await cancel_task(probe_task)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            if self.decoder.pending:
                try:
                    chunk = await asyncio.wait_for(reader.read(READ_CHUNK), self.cfg.stall_timeout)
                except TimeoutError:
                    self._deliver(self.decoder.resync())
                    continue
            else:
                chunk = await reader.read(READ_CHUNK)
            if not chunk:
                raise ConnectionResetError("gateway closed the connection")
            self.last_rx = self._clock()
            self._rx.set()
            self._deliver(self.decoder.feed(chunk))

    def _deliver(self, frames: list[P.Frame]) -> None:
        if frames:
            self.active_gateway = frames[0].gateway
            self._got_frame.set()
        for f in frames:
            self.frames += 1
            if f.function in P.CONTROL_FUNCTIONS:
                fut = self._acks.pop(f.raw, None)
                if fut is not None and not fut.done():
                    fut.set_result(None)
            try:
                self._on_frame(f)
            except Exception:            # a consumer bug must not kill the socket
                continue

    async def _probe_loop(self) -> None:
        cfg = self.cfg
        while True:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.probe_interval:
                await asyncio.sleep(cfg.probe_interval - idle)
                continue
            sent = self._clock()
            self.probes += 1
            self._rx.clear()
            await self._write(P.query_all(self.active_gateway))
            try:
                await asyncio.wait_for(self._rx.wait(), cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"no answer to {self.probe_failures} health probes") from None
                continue                 # last_rx is still old: the next probe goes at once
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    # -------------------------------------------------------------- sending

    async def _write(self, data: bytes, *, pace: bool = False) -> float:
        writer = self._writer
        if writer is None:
            raise ConnectionError("zhonghong gateway not connected")
        async with self._send_lock:
            if pace and self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                if gap > 0:
                    await asyncio.sleep(gap)
            t0 = self._clock()
            writer.write(data)
            await asyncio.wait_for(writer.drain(), self.cfg.ack_timeout)
            if pace:
                self._last_cmd_ts = self._clock()
            return t0

    async def send_command(self, function: int, value: int, outdoor: int, indoor: int) -> float:
        """Write one value and wait for the gateway's echo. Returns the round trip in ms.

        Raises ``ConnectionError`` when not connected and ``TimeoutError`` when no echo came.
        """
        if not self.connected or self._writer is None:
            raise ConnectionError("zhonghong gateway not connected")
        frame = P.command(self.active_gateway, function, value, outdoor, indoor)
        loop = asyncio.get_running_loop()
        fut = self._acks.get(frame)
        if fut is None or fut.done():
            fut = loop.create_future()
            self._acks[frame] = fut
        t0 = await self._write(frame, pace=True)
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
        except TimeoutError:
            if self._acks.get(frame) is fut:
                del self._acks[frame]
            with contextlib.suppress(asyncio.InvalidStateError):
                fut.cancel()
            raise TimeoutError("zhonghong gateway did not echo the write") from None
        return max(0.0, (self._clock() - t0) * 1000.0)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        """One status query for one unit (used only for a unit with no state yet)."""
        await self._write(P.query_one(self.active_gateway, outdoor, indoor))

    def stats(self) -> dict[str, Any]:
        return {"sessions": self.sessions, "frames": self.frames, "probes": self.probes,
                "probe_failures": self.probe_failures, "dropped_bytes": self.decoder.dropped,
                "active_gateway": self.active_gateway, "connected": self.connected}


class _UdpProto(asyncio.DatagramProtocol):
    __slots__ = ("_owner",)

    def __init__(self, owner: ZhongHongUdpClient) -> None:
        self._owner = owner

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self._owner._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        self._owner._on_udp_error(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if exc is not None:
            self._owner._on_udp_error(exc)


class ZhongHongUdpClient:
    """Async connected-UDP gateway session (default port 43708).

    Marks ``connected = True`` only after a valid frame arrives from the gateway, learns
    the gateway's real address byte (e.g. ``0`` on B17), syncs ``query_all`` every
    ``poll_interval`` seconds, and accepts unsolicited UDP frames immediately.
    """

    def __init__(self, cfg: ZhongHongConfig, *,
                 on_frame: Callable[[P.Frame], None],
                 on_state: Callable[[bool, str], None] | None = None,
                 on_rtt: Callable[[float], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 create_endpoint: Callable[..., Any] | None = None) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._create_endpoint = create_endpoint
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max, jitter="spread")
        self._transport: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task[None] | None = None
        self._fatal: asyncio.Future[None] | None = None
        self._stopped = True
        self._send_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._acks: dict[bytes, asyncio.Future[None]] = {}
        self._got_frame = asyncio.Event()
        self._rx = asyncio.Event()
        self.connected = False
        self.active_gateway = cfg.gateway_addr
        self.gateway_uid: str | None = None
        self.last_rx: float | None = None
        self.sessions = 0
        self.frames = 0
        self.probes = 0
        self.probe_failures = 0
        self.dropped_bytes = 0
        self.last_probe_rtt_ms: float | None = None

    # -------------------------------------------------------------- lifecycle

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"zhonghong-udp:{self.cfg.gateway_key}")

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        await cancel_task(task)
        await self._close_with("")

    # -------------------------------------------------------------- session loop

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            lasted = self._clock() - t0
            delay = after_session(self._backoff, lasted,
                                  stable_s=stable_after(self.cfg.backoff_max),
                                  settle_s=self.cfg.backoff_min)
            await asyncio.sleep(delay)

    async def _close_with(self, err: str) -> None:
        was = self.connected
        self.connected = False
        if was:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        tr, self._transport = self._transport, None
        if self._fatal is not None:
            if self._fatal.done() and not self._fatal.cancelled():
                with contextlib.suppress(BaseException):
                    _ = self._fatal.exception()
            self._fatal = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(ConnectionError(err or "zhonghong UDP session closed"))
        self._acks.clear()
        if tr is not None:
            tr.close()

    async def _await_with_fatal(self, coro: Any, timeout: float | None = None) -> None:
        fatal = self._fatal
        task = asyncio.ensure_future(coro)
        wait_set: set[asyncio.Future[Any]] = {task}
        if fatal is not None:
            wait_set.add(fatal)
        try:
            done, _ = await asyncio.wait(
                wait_set, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                raise TimeoutError
            if fatal is not None and fatal in done:
                exc = fatal.exception()
                if exc is not None:
                    raise exc
                raise ConnectionError("zhonghong UDP endpoint closed")
            await task
        finally:
            if not task.done():
                await cancel_task(task)

    async def _session(self) -> None:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        create = self._create_endpoint or loop.create_datagram_endpoint
        tr, _ = await asyncio.wait_for(
            create(lambda: _UdpProto(self), remote_addr=(cfg.host, cfg.port)),
            cfg.connect_timeout,
        )
        self._transport = tr
        self._fatal = loop.create_future()
        self._got_frame.clear()
        self._rx.clear()
        self._last_cmd_ts = None
        self.active_gateway = cfg.gateway_addr

        # Handshake: verify gateway reachability and auto-detect its address byte (0 vs 1).
        t0 = self._clock()
        await self._send(P.query_gateway_id())
        await self._send(P.query_bus(self.active_gateway))
        await self._send(P.query_all(self.active_gateway))
        first_wait = min(0.4, cfg.connect_timeout * 0.5)
        try:
            await self._await_with_fatal(self._got_frame.wait(), first_wait)
        except TimeoutError:
            alt = 0 if self.active_gateway != 0 else 1
            await self._send(P.query_bus(alt))
            await self._send(P.query_all(alt))
            rem = max(0.05, cfg.connect_timeout - (self._clock() - t0))
            try:
                await self._await_with_fatal(self._got_frame.wait(), rem)
            except TimeoutError:
                raise TimeoutError("no UDP reply from zhonghong gateway") from None
        self.last_probe_rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._on_rtt(self.last_probe_rtt_ms)
        await self._poll_loop()

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        while True:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.poll_interval:
                await self._await_with_fatal(asyncio.sleep(cfg.poll_interval - idle))
                continue
            sent = self._clock()
            self.probes += 1
            self._rx.clear()
            await self._send(P.query_all(self.active_gateway))
            try:
                await self._await_with_fatal(self._rx.wait(), cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"no answer to {self.probe_failures} UDP polls") from None
                continue
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    def _on_datagram(self, data: bytes) -> None:
        frames, uid, dropped = P.decode_datagram(data, None)
        self.dropped_bytes += dropped
        if uid is not None:
            self.gateway_uid = uid
        if not frames:
            return
        self.last_rx = self._clock()
        self.active_gateway = frames[0].gateway
        if not self.connected:
            self.sessions += 1
            self.probe_failures = 0
            self.connected = True
            self._on_state(True, "")
        self._got_frame.set()
        self._rx.set()
        for f in frames:
            self.frames += 1
            if f.function in P.CONTROL_FUNCTIONS:
                fut = self._acks.pop(f.raw, None)
                if fut is not None and not fut.done():
                    fut.set_result(None)
            try:
                self._on_frame(f)
            except Exception:
                continue

    def _on_udp_error(self, exc: Exception) -> None:
        if self._fatal is not None and not self._fatal.done():
            self._fatal.set_exception(exc)

    # -------------------------------------------------------------- sending

    async def _send(self, data: bytes, *, pace: bool = False) -> float:
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError("zhonghong gateway not connected")
        async with self._send_lock:
            if pace and self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                if gap > 0:
                    await asyncio.sleep(gap)
            t0 = self._clock()
            tr.sendto(data)
            if pace:
                self._last_cmd_ts = self._clock()
            return t0

    async def send_command(self, function: int, value: int, outdoor: int, indoor: int) -> float:
        """Send one UDP control datagram and wait for the gateway's 7-byte echo."""
        if not self.connected or self._transport is None:
            raise ConnectionError("zhonghong gateway not connected")
        frame = P.command(self.active_gateway, function, value, outdoor, indoor)
        loop = asyncio.get_running_loop()
        fut = self._acks.get(frame)
        if fut is None or fut.done():
            fut = loop.create_future()
            self._acks[frame] = fut
        t0 = await self._send(frame, pace=True)
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
        except TimeoutError:
            if self._acks.get(frame) is fut:
                del self._acks[frame]
            with contextlib.suppress(asyncio.InvalidStateError):
                fut.cancel()
            raise TimeoutError("zhonghong gateway did not echo the write") from None
        return max(0.0, (self._clock() - t0) * 1000.0)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        await self._send(P.query_one(self.active_gateway, outdoor, indoor))

    def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "sessions": self.sessions,
            "frames": self.frames,
            "probes": self.probes,
            "probe_failures": self.probe_failures,
            "dropped_bytes": self.dropped_bytes,
            "active_gateway": self.active_gateway,
            "connected": self.connected,
        }
        if self.gateway_uid:
            out["gateway_uid"] = self.gateway_uid
        return out
