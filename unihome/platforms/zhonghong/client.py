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
from collections import deque
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import time
from typing import Any

from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_task, configure_tcp_socket, finish_cleanup, safe_close_writer

from . import protocol as P

READ_CHUNK = 1024
_BUF_SHRINK_THRESHOLD = 256
UDP_BUS_POLL_EVERY = 30


@dataclass(slots=True)
class ZhongHongConfig:
    host: str
    port: int = P.DEFAULT_PORT
    gateway_addr: int = P.DEFAULT_GATEWAY_ADDR
    transport: str = "tcp"              # "udp" (port 43708) or "tcp" (port 9999)
    name: str = ""
    key: str = ""                       # stable id used in device ids; default host_gw
    connect_timeout: float = 5.0
    probe_interval: float = 3.0         # TCP: idle seconds before a health probe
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


_AckKey = bytes


def _ack_key_from_frame(f: P.Frame) -> bytes | None:
    if f._raw is not None and len(f._raw) == 7:
        return bytes(f._raw[1:6])
    if f.count == 1 and len(f.payload) == 2:
        return bytes((f.function, f.control, f.count, f.payload[0], f.payload[1]))
    return None


class _AckMap(dict[bytes, deque[asyncio.Future[None]]]):
    """ACK map keyed gateway-agnostically by ``bytes(frame[1:6])``."""

    def __contains__(self, key: object) -> bool:
        if isinstance(key, tuple) and len(key) == 5:
            _gw, fn, ctl, cnt, payload = key
            if isinstance(payload, (bytes, bytearray)) and len(payload) == 2:
                key = bytes((fn, ctl, cnt, payload[0], payload[1]))
        return super().__contains__(key)


def _pop_ack(acks: dict[_AckKey, deque[asyncio.Future[None]]], key: _AckKey) -> None:
    queue = acks.get(key)
    while queue:
        fut = queue.popleft()
        if not queue:
            acks.pop(key, None)
        if not fut.done():
            fut.set_result(None)
            return
    acks.pop(key, None)


def _discard_ack(
    acks: dict[_AckKey, deque[asyncio.Future[None]]],
    key: _AckKey,
    fut: asyncio.Future[None],
) -> None:
    queue = acks.get(key)
    if queue is not None:
        with contextlib.suppress(ValueError):
            queue.remove(fut)
        if not queue:
            acks.pop(key, None)
    if fut.done() and not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()
    elif not fut.done():
        fut.cancel()


def _fail_all_acks(acks: dict[_AckKey, deque[asyncio.Future[None]]], msg: str) -> None:
    for queue in acks.values():
        for fut in queue:
            if not fut.done():
                fut.set_exception(ConnectionError(msg))
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()
    acks.clear()


class _ZhongHongBaseClient:
    """Shared session lifecycle, paced command queue, and ack handling for TCP/UDP clients."""

    _task_prefix = "zhonghong"

    def __init__(self, cfg: ZhongHongConfig, *,
                 on_frame: Callable[[P.Frame], None],
                 on_state: Callable[[bool, str], None] | None = None,
                 on_rtt: Callable[[float], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self._on_frame = on_frame
        self._on_state = on_state or (lambda _c, _e: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max, jitter="spread")
        self._task: asyncio.Task[None] | None = None
        self._stopped = True
        self._cmd_lock = asyncio.Lock()
        self._last_cmd_ts: float | None = None
        self._acks: dict[_AckKey, deque[asyncio.Future[None]]] = _AckMap()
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

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._task = asyncio.get_running_loop().create_task(
            self._run(), name=f"{self._task_prefix}:{self.cfg.gateway_key}")

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        await finish_cleanup(self._shutdown(task))

    async def _shutdown(self, task: asyncio.Task[None] | None) -> None:
        await cancel_task(task)
        await self._close_with("")

    async def _session(self) -> None:
        raise NotImplementedError

    async def _close_with(self, err: str) -> None:
        raise NotImplementedError

    def _has_link(self) -> bool:
        raise NotImplementedError

    async def _send_raw(self, data: bytes) -> None:
        raise NotImplementedError

    async def _send_command_frame(self, data: bytes) -> float:
        t0 = self._clock()
        await self._send_raw(data)
        return t0

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                await self._session()
            except asyncio.CancelledError:
                await self._close_with("")
                raise
            except Exception as exc:     # every failure ends the session; retry below
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._close_with(err)
            if self._stopped:
                break
            lasted = self._clock() - t0
            delay = after_session(self._backoff, lasted,
                                  stable_s=stable_after(self.cfg.backoff_max),
                                  settle_s=self.cfg.backoff_min)
            await asyncio.sleep(delay)

    def _notify_closed(self, err: str, ack_msg: str) -> None:
        was = self.connected
        self.connected = False
        if was:
            self._on_state(False, err or "closed")
        elif err:
            self._on_state(False, err)
        _fail_all_acks(self._acks, err or ack_msg)

    def _deliver_frames(self, frames: list[P.Frame]) -> None:
        for f in frames:
            self.frames += 1
            if self._acks and f.function in P.CONTROL_FUNCTIONS:
                ack_key = _ack_key_from_frame(f)
                if ack_key is not None:
                    _pop_ack(self._acks, ack_key)
            try:
                self._on_frame(f)
            except Exception:            # a consumer bug must not kill the socket
                continue

    async def send_command(self, function: int, value: int, outdoor: int, indoor: int) -> float:
        """Write one value (paced by min_command_gap) and await its 7-byte echo."""
        if not self.connected or not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        ack_key: _AckKey | None = None
        try:
            async with self._cmd_lock:
                if self._last_cmd_ts is not None and self.cfg.min_command_gap > 0:
                    gap = self.cfg.min_command_gap - (self._clock() - self._last_cmd_ts)
                    if gap > 0:
                        await asyncio.sleep(gap)
                if not self.connected or not self._has_link():
                    raise ConnectionError("zhonghong gateway not connected")
                frame = P.command(self.active_gateway, function, value, outdoor, indoor)
                ack_key = bytes(frame[1:6])
                self._acks.setdefault(ack_key, deque()).append(fut)
                t0 = await self._send_command_frame(frame)
                self._last_cmd_ts = self._clock()
            try:
                await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
            except TimeoutError:
                raise TimeoutError("zhonghong gateway did not echo the write") from None
            return max(0.0, (self._clock() - t0) * 1000.0)
        finally:
            if ack_key is not None:
                _discard_ack(self._acks, ack_key, fut)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        """One status query for one unit (used only for a unit with no state yet)."""
        if not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        await self._send_command_frame(P.query_one(self.active_gateway, outdoor, indoor))

    async def query_faults(self) -> None:
        """Send a V2.37 OEM ASCII fault-code query."""
        if not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        await self._send_command_frame(P.query_faults(self.active_gateway))

    async def query_all(self) -> None:
        """Query full status table for all indoor units on the active gateway."""
        if not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        await self._send_command_frame(P.query_all(self.active_gateway))

    async def query_bus(self) -> None:
        """Query the bus address inventory on the active gateway."""
        if not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        await self._send_command_frame(P.query_bus(self.active_gateway))


class ZhongHongClient(_ZhongHongBaseClient):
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
        super().__init__(cfg, on_frame=on_frame, on_state=on_state, on_rtt=on_rtt, clock=clock)
        self._open = open_connection or asyncio.open_connection
        self._write_lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._got_bus = asyncio.Event()
        self._got_all = asyncio.Event()
        self._last_sync_at: float = 0.0
        self._last_tx_at: float | None = None
        self.decoder = P.FrameReader(None)

    # -------------------------------------------------------------- session loop

    async def _close_with(self, err: str) -> None:
        self._notify_closed(err, "zhonghong gateway connection closed")
        self._last_tx_at = None
        writer, self._writer = self._writer, None
        self._reader = None
        await safe_close_writer(writer)

    async def _write(self, data: bytes, *, clear_rx: bool = False) -> float:
        async with self._write_lock:
            if self._writer is None:
                raise ConnectionError("zhonghong gateway not connected")
            tx_gap = min(0.08, max(0.0, self.cfg.min_command_gap))
            if self._last_tx_at is not None and tx_gap > 0:
                wait = tx_gap - (self._clock() - self._last_tx_at)
                if wait > 0:
                    await asyncio.sleep(wait)
            if self._writer is None:
                raise ConnectionError("zhonghong gateway not connected")
            if clear_rx:
                self._rx.clear()
            t0 = self._clock()
            await self._send_raw(data)
            self._last_tx_at = self._clock()
            return t0

    async def _send_command_frame(self, data: bytes) -> float:
        return await self._write(data)

    async def _session(self) -> None:
        cfg = self.cfg
        reader, writer = await asyncio.wait_for(self._open(cfg.host, cfg.port),
                                                cfg.connect_timeout)
        self._reader, self._writer = reader, writer
        configure_tcp_socket(writer)
        self.decoder = P.FrameReader(None)
        self.active_gateway = cfg.gateway_addr
        self._got_frame.clear()
        self._got_bus.clear()
        self._got_all.clear()
        self._rx.clear()
        self._last_cmd_ts = None
        self._last_tx_at = None
        now = self._clock()
        self._last_sync_at = now
        self.sessions += 1
        self.probe_failures = 0
        self.last_rx = now
        self.connected = True
        self._on_state(True, "")
        reader_task = asyncio.ensure_future(self._read_loop(reader))
        probe_task: asyncio.Task[None] | None = None
        try:
            async def _await_event_or_eof(event: asyncio.Event, budget: float) -> None:
                if reader_task.done():
                    exc = reader_task.exception()
                    raise exc if exc is not None else ConnectionError("zhonghong session ended")
                if event.is_set() or budget <= 0:
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), budget)
                if reader_task.done():
                    exc = reader_task.exception()
                    raise exc if exc is not None else ConnectionError("zhonghong session ended")

            await self._write(P.query_bus(self.active_gateway))
            await _await_event_or_eof(self._got_bus, min(2.5, cfg.connect_timeout * 0.45))
            if not reader_task.done():
                self._last_sync_at = self._clock()
                await self._write(P.query_all(self.active_gateway))
                if not self._got_all.is_set():
                    await _await_event_or_eof(self._got_all, min(1.5, cfg.connect_timeout * 0.25))
                    if (
                        not self._got_bus.is_set()
                        and not self._got_all.is_set()
                        and not reader_task.done()
                    ):
                        alt = 0 if self.active_gateway != 0 else 1
                        await self._write(P.query_bus(alt))
                        await _await_event_or_eof(self._got_bus, min(1.0, cfg.connect_timeout * 0.15))
                        if not self._got_all.is_set() and not reader_task.done():
                            self._last_sync_at = self._clock()
                            await self._write(P.query_all(alt))
            probe_task = asyncio.ensure_future(self._probe_loop())
            done, _ = await asyncio.wait({reader_task, probe_task},
                                         return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc
            raise ConnectionError("zhonghong session ended")
        finally:
            await cancel_task(reader_task)
            await cancel_task(probe_task)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        try:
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
        finally:
            self._got_bus.set()
            self._got_all.set()
            self._got_frame.set()
            self._rx.set()

    def _deliver(self, frames: list[P.Frame]) -> None:
        if frames:
            gw = frames[0].gateway
            self.active_gateway = gw
            if self.decoder.gateway is None:
                self.decoder.gateway = gw
            self._got_frame.set()
            for f in frames:
                if f.function == P.FN_STATUS:
                    if f.control == P.ST_BUS:
                        self._got_bus.set()
                    elif f.control == P.ST_ALL:
                        self._got_all.set()
                        self._last_sync_at = self._clock()
        self._deliver_frames(frames)

    async def _probe_loop(self) -> None:
        cfg = self.cfg
        while True:
            now = self._clock()
            since_sync = now - self._last_sync_at
            if since_sync < cfg.probe_interval:
                await asyncio.sleep(cfg.probe_interval - since_sync)
                continue
            if self._last_cmd_ts is not None:
                cmd_quiet = 0.35 - (now - self._last_cmd_ts)
                if cmd_quiet > 0:
                    await asyncio.sleep(cmd_quiet)
                    continue
            sent = self._clock()
            self._last_sync_at = sent
            self.probes += 1
            await self._write(P.query_all(self.active_gateway), clear_rx=True)
            try:
                await asyncio.wait_for(self._rx.wait(), cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"no answer to {self.probe_failures} health probes") from None
                continue
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    # -------------------------------------------------------------- sending

    def _has_link(self) -> bool:
        return self._writer is not None

    async def _send_raw(self, data: bytes) -> None:
        writer = self._writer
        if writer is None:
            raise ConnectionError("zhonghong gateway not connected")
        writer.write(data)
        await asyncio.wait_for(writer.drain(), self.cfg.ack_timeout)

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


class ZhongHongUdpClient(_ZhongHongBaseClient):
    """Async connected-UDP gateway session (default port 43708).

    Marks ``connected = True`` only after a valid frame arrives from the gateway, learns
    the gateway's real address byte (e.g. ``0`` on B17), syncs ``query_all`` every
    ``poll_interval`` seconds, and accepts unsolicited UDP frames immediately.
    """

    _task_prefix = "zhonghong-udp"

    def __init__(self, cfg: ZhongHongConfig, *,
                 on_frame: Callable[[P.Frame], None],
                 on_state: Callable[[bool, str], None] | None = None,
                 on_rtt: Callable[[float], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 create_endpoint: Callable[..., Any] | None = None) -> None:
        super().__init__(cfg, on_frame=on_frame, on_state=on_state, on_rtt=on_rtt, clock=clock)
        self._create_endpoint = create_endpoint
        self._transport: asyncio.DatagramTransport | None = None
        self._rx_waiter: asyncio.Future[None] | None = None
        self._sleep_waiter: asyncio.Future[None] | None = None
        self._udp_error: Exception | None = None
        self._rx_flag = False
        self._got_frame_flag = False
        self._awaiting_uid = True
        self._probe_sent_at: float | None = None
        self._last_dgram: tuple[bytes, int, list[P.Frame]] | None = None
        self.dropped_bytes = 0

    def _clear_waiters(self) -> None:
        for waiter in (self._rx_waiter, self._sleep_waiter):
            if waiter is None:
                continue
            if not waiter.done():
                waiter.cancel()
            elif not waiter.cancelled():
                with contextlib.suppress(BaseException):
                    _ = waiter.exception()
        self._rx_waiter = None
        self._sleep_waiter = None

    async def _close_with(self, err: str) -> None:
        self._notify_closed(err, "zhonghong UDP session closed")
        self._clear_waiters()
        self._udp_error = None
        self._last_dgram = None
        tr, self._transport = self._transport, None
        if tr is not None:
            tr.close()

    def _sendto(self, data: bytes) -> float:
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError("zhonghong gateway not connected")
        t0 = self._clock()
        tr.sendto(data)
        return t0

    async def _send_command_frame(self, data: bytes) -> float:
        return self._sendto(data)

    async def _wait_rx(self, timeout: float, *, handshake: bool = False) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        if self._got_frame_flag if handshake else self._rx_flag:
            return
        fut = asyncio.get_running_loop().create_future()
        self._rx_waiter = fut
        try:
            async with asyncio.timeout(timeout):
                await fut
        finally:
            if self._rx_waiter is fut:
                self._rx_waiter = None
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()

    async def _sleep(self, delay: float) -> None:
        if self._udp_error is not None:
            raise self._udp_error
        if delay <= 0:
            return
        fut = asyncio.get_running_loop().create_future()
        self._sleep_waiter = fut
        try:
            async with asyncio.timeout(delay):
                await fut
        except TimeoutError:
            return
        finally:
            if self._sleep_waiter is fut:
                self._sleep_waiter = None
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                with contextlib.suppress(BaseException):
                    _ = fut.exception()

    async def _session(self) -> None:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        create = self._create_endpoint or loop.create_datagram_endpoint
        async with asyncio.timeout(cfg.connect_timeout):
            tr, _ = await create(
                lambda: _UdpProto(self), remote_addr=(cfg.host, cfg.port)
            )
        if self._stopped:
            tr.close()
            raise ConnectionError("zhonghong UDP session closed")
        self._transport = tr
        self._clear_waiters()
        self._udp_error = None
        self._got_frame_flag = False
        self._rx_flag = False
        self._awaiting_uid = self.gateway_uid is None
        self._last_cmd_ts = None
        self._last_dgram = None
        self.active_gateway = cfg.gateway_addr

        primary = cfg.gateway_addr
        candidates = [primary, *(alt for alt in (0, 1, 2) if alt != primary)]
        deadline = self._clock() + cfg.connect_timeout
        round_idx = 0
        while not self._got_frame_flag:
            rem = deadline - self._clock()
            if rem <= 0:
                raise TimeoutError("no UDP reply from zhonghong gateway")
            self._probe_sent_at = self._clock()
            if self.gateway_uid is None:
                self._sendto(P.query_gateway_id())
            targets = (primary,) if round_idx == 0 else candidates
            for gw in targets:
                self._sendto(P.query_bus(gw))
                self._sendto(P.query_all(gw))
            wait_s = min(0.35 if round_idx == 0 else 0.5, rem)
            round_idx += 1
            with contextlib.suppress(TimeoutError):
                await self._wait_rx(wait_s, handshake=True)
        self._awaiting_uid = False
        await self._poll_loop()

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        poll_num = 0
        while not self._stopped:
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < cfg.poll_interval:
                await self._sleep(cfg.poll_interval - idle)
                continue
            poll_num += 1
            sent = self._clock()
            self.probes += 1
            self._rx_flag = False
            if poll_num % UDP_BUS_POLL_EVERY == 0:
                self._sendto(P.query_bus(self.active_gateway))
            self._sendto(P.query_all(self.active_gateway))
            try:
                await self._wait_rx(cfg.probe_timeout)
            except TimeoutError:
                self.probe_failures += 1
                if self.probe_failures >= cfg.max_probe_failures:
                    raise TimeoutError(
                        f"no answer to {self.probe_failures} UDP polls"
                    ) from None
                continue
            self.probe_failures = 0
            self.last_probe_rtt_ms = max(0.0, (self._clock() - sent) * 1000.0)
            self._on_rtt(self.last_probe_rtt_ms)

    def _on_datagram(self, data: bytes) -> None:
        expected_gw = self.active_gateway if self.connected else None
        cached = self._last_dgram
        if (
            self.connected
            and not self._awaiting_uid
            and expected_gw is not None
            and cached is not None
            and cached[0] == data
            and cached[1] == expected_gw
        ):
            frames = cached[2]
        else:
            frames, uid, dropped = P.decode_datagram(
                data, expected_gw, expect_uid=self._awaiting_uid
            )
            self.dropped_bytes += dropped
            if uid is not None:
                self.gateway_uid = uid
            if not frames:
                return
            if self.connected and not self._awaiting_uid and expected_gw is not None:
                self._last_dgram = (data, expected_gw, frames)
        now = self._clock()
        self.last_rx = now
        self.active_gateway = frames[0].gateway
        self.probe_failures = 0
        self._awaiting_uid = False
        if not self.connected:
            self.sessions += 1
            self.connected = True
            self._on_state(True, "")
            if self._probe_sent_at is not None:
                self.last_probe_rtt_ms = max(0.0, (now - self._probe_sent_at) * 1000.0)
                self._on_rtt(self.last_probe_rtt_ms)
        self._got_frame_flag = True
        self._rx_flag = True
        if self._rx_waiter is not None and not self._rx_waiter.done():
            self._rx_waiter.set_result(None)
        self._deliver_frames(frames)

    def _on_udp_error(self, exc: Exception) -> None:
        if self._udp_error is None:
            self._udp_error = exc
        for waiter in (self._rx_waiter, self._sleep_waiter):
            if waiter is not None and not waiter.done():
                waiter.set_exception(exc)

    # -------------------------------------------------------------- sending

    def _has_link(self) -> bool:
        tr = self._transport
        return tr is not None and not tr.is_closing()

    async def _send_raw(self, data: bytes) -> None:
        self._sendto(data)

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
