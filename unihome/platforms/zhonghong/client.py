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
from unihome.net.engine import cancel_task, cancel_tasks, configure_tcp_socket, finish_cleanup, safe_close_writer
from unihome.net.io_hub import get_io_hub, io_hub_enabled

from . import protocol as P
READ_CHUNK = 1024
UDP_BUS_POLL_EVERY = 30
_ORIG_OPEN_CONNECTION = asyncio.open_connection
class _NativeTcpReader:
    __slots__ = ("_buf", "_closed", "_err", "_ev")

    def __init__(self) -> None:
        self._buf = bytearray()
        self._ev = asyncio.Event()
        self._closed = False
        self._err: BaseException | None = None

    def feed_data(self, data: bytes) -> None:
        if data:
            self._buf.extend(data)
            self._ev.set()

    def feed_eof(self, reason: str = "eof") -> None:
        self._closed = True
        low = str(reason or "").lower()
        if low and low != "eof" and self._err is None:
            self._err = ConnectionResetError(reason)
        self._ev.set()

    async def read(self, n: int = -1) -> bytes:
        while not self._buf:
            if self._err is not None:
                raise self._err
            if self._closed:
                return b""
            self._ev.clear()
            await self._ev.wait()
        if n < 0 or n >= len(self._buf):
            out = bytes(self._buf)
            self._buf.clear()
            return out
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out
class _NativeTcpWriter:
    __slots__ = ("_cid", "_closing", "_hub", "_reader")

    def __init__(self, reader: _NativeTcpReader) -> None:
        self._reader = reader
        self._hub: Any = None
        self._cid: int | None = None
        self._closing = False

    def attach(self, hub: Any, cid: int) -> None:
        self._hub = hub
        self._cid = cid
        if self._closing:
            with contextlib.suppress(Exception):
                hub.close_tcp(cid)

    def write(self, data: bytes) -> None:
        if self._closing or self._hub is None or self._cid is None:
            raise ConnectionError("zhonghong gateway not connected")
        try:
            self._hub.send_tcp(self._cid, data)
        except RuntimeError as exc:
            raise ConnectionResetError(f"zhonghong TCP send failed: {exc}") from exc

    async def drain(self) -> None:
        if self._closing or self._hub is None or self._cid is None:
            raise ConnectionError("zhonghong gateway not connected")

    def is_closing(self) -> bool:
        return self._closing

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        hub, cid = self._hub, self._cid
        self._hub = None
        self._cid = None
        if hub is not None and cid is not None:
            with contextlib.suppress(Exception):
                hub.close_tcp(cid)
        self._reader.feed_eof("eof")

    async def wait_closed(self) -> None:
        return None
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
def _cleanup_future(fut: asyncio.Future[None] | None) -> None:
    if fut is None:
        return
    if not fut.done():
        fut.cancel()
    elif not fut.cancelled():
        with contextlib.suppress(BaseException):
            _ = fut.exception()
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
    _cleanup_future(fut)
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
        self._unit_states: dict[tuple[int, int], P.UnitStatus] = {}
        self._idle_unchanged: int = 0

    def _wake_idle_loop(self) -> None:
        return

    def _after_frames(self) -> None:
        return

    def _on_acks_changed(self) -> None:
        return

    def _reset_idle_backoff(self) -> None:
        self._idle_unchanged = 0
        self._wake_idle_loop()

    def _effective_interval(self, base: float) -> float:
        if not self._unit_states or any(u.on for u in self._unit_states.values()):
            return base
        if self._idle_unchanged < 3:
            return base
        step = min(self._idle_unchanged - 2, 4)
        if base < 0.5:
            idle_cap = max(base, base * 16.0)
        else:
            idle_cap = max(base, 30.0 if base >= 2.0 else 15.0)
        return min(idle_cap, base * (2 ** step))

    def _track_frames_activity(self, frames: list[P.Frame]) -> bool:
        woke = False
        for f in frames:
            if f.function in P.CONTROL_FUNCTIONS:
                if self._idle_unchanged:
                    woke = True
                self._idle_unchanged = 0
            elif f.function == P.FN_STATUS and f.control in (P.ST_ALL, P.ST_SOME, P.ST_ONE):
                statuses = f.statuses()
                if not statuses:
                    continue
                changed = False
                for st in statuses:
                    addr = st.addr
                    if self._unit_states.get(addr) != st:
                        self._unit_states[addr] = st
                        changed = True
                if changed:
                    if self._idle_unchanged:
                        woke = True
                    self._idle_unchanged = 0
                elif f.control == P.ST_ALL:
                    if self._unit_states and all(not u.on for u in self._unit_states.values()):
                        self._idle_unchanged += 1
                    else:
                        if self._idle_unchanged:
                            woke = True
                        self._idle_unchanged = 0
        return woke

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
        try:
            await cancel_task(task)
        finally:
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
            frames0 = self.frames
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
            # A session counts as stable only if the gateway answered; an accept-only
            # (silent) gateway must keep backing off however long each session lasts.
            lasted = self._clock() - t0 if self.frames != frames0 else 0.0
            delay = after_session(self._backoff, lasted,
                                  stable_s=stable_after(self.cfg.backoff_max),
                                  settle_s=self.cfg.backoff_min)
            await asyncio.sleep(delay)

    def _notify_closed(self, err: str, ack_msg: str) -> None:
        was = self.connected
        self.connected = False
        _fail_all_acks(self._acks, err or ack_msg)
        if was or err:
            try:
                self._on_state(False, err or "closed")
            except Exception:
                pass

    def _deliver_frames(self, frames: list[P.Frame]) -> None:
        if self._track_frames_activity(frames):
            self._wake_idle_loop()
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
        self._after_frames()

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
                self._reset_idle_backoff()
            try:
                await asyncio.wait_for(asyncio.shield(fut), self.cfg.ack_timeout)
            except TimeoutError:
                raise TimeoutError("zhonghong gateway did not echo the write") from None
            return max(0.0, (self._clock() - t0) * 1000.0)
        finally:
            if ack_key is not None:
                _discard_ack(self._acks, ack_key, fut)
                self._on_acks_changed()

    async def _send_query(self, frame: bytes) -> None:
        if not self._has_link():
            raise ConnectionError("zhonghong gateway not connected")
        await self._send_command_frame(frame)

    async def query_unit(self, outdoor: int, indoor: int) -> None:
        """One status query for one unit (used only for a unit with no state yet)."""
        await self._send_query(P.query_one(self.active_gateway, outdoor, indoor))

    async def query_faults(self) -> None:
        """Send a V2.37 OEM ASCII fault-code query."""
        await self._send_query(P.query_faults(self.active_gateway))

    async def query_all(self) -> None:
        """Query full status table for all indoor units on the active gateway."""
        await self._send_query(P.query_all(self.active_gateway))

    async def query_bus(self) -> None:
        """Query the bus address inventory on the active gateway."""
        await self._send_query(P.query_bus(self.active_gateway))
class ZhongHongClient(_ZhongHongBaseClient):
    """Async TCP gateway session. Callbacks run on the event loop and must not block.

    ``on_frame(frame)`` gets every checked frame; ``on_state(connected, error)`` fires when
    the first frame of a session arrives and on every disconnect; ``on_rtt(ms)`` after each answered health probe.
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
        self._wake_probe = asyncio.Event()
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
            writer = self._writer
            is_closing = getattr(writer, "is_closing", None)
            if writer is None or (callable(is_closing) and is_closing()):
                raise ConnectionError("zhonghong gateway not connected")
            tx_gap = min(0.08, max(0.0, self.cfg.min_command_gap))
            if self._last_tx_at is not None and tx_gap > 0:
                wait = tx_gap - (self._clock() - self._last_tx_at)
                if wait > 0:
                    await asyncio.sleep(wait)
                    writer = self._writer
                    is_closing = getattr(writer, "is_closing", None)
                    if writer is None or (callable(is_closing) and is_closing()):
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
        reader: Any = None
        writer: Any = None
        use_native = (
            self._open is _ORIG_OPEN_CONNECTION
            and asyncio.open_connection is _ORIG_OPEN_CONNECTION
            and self._clock is time.monotonic
            and io_hub_enabled("tcp")
        )
        if use_native:
            hub = get_io_hub()
            if hub is not None:
                n_reader = _NativeTcpReader()
                n_writer = _NativeTcpWriter(n_reader)
                try:
                    cid = await hub.open_tcp(
                        cfg.host,
                        cfg.port,
                        connect_timeout=cfg.connect_timeout,
                        on_data=n_reader.feed_data,
                        on_closed=n_reader.feed_eof,
                    )
                except NotImplementedError:
                    n_writer.close()
                else:
                    n_writer.attach(hub, cid)
                    reader, writer = n_reader, n_writer
        if reader is None or writer is None:
            reader, writer = await asyncio.wait_for(self._open(cfg.host, cfg.port),
                                                    cfg.connect_timeout)
        self._reader, self._writer = reader, writer
        configure_tcp_socket(writer)
        self.decoder = P.FrameReader(None)
        self.active_gateway = cfg.gateway_addr
        self._got_bus.clear()
        self._got_all.clear()
        self._wake_probe.clear()
        self._rx.clear()
        self._unit_states.clear()
        self._idle_unchanged = 0
        self._last_cmd_ts = None
        self._last_tx_at = None
        now = self._clock()
        self._last_sync_at = now
        self.sessions += 1
        self.probe_failures = 0
        self.last_rx = now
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
            await cancel_tasks((reader_task, probe_task))

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        decoder = self.decoder
        feed = decoder.feed
        resync = decoder.resync
        read = reader.read
        rx = self._rx
        clock = self._clock
        deliver = self._deliver
        stall_timeout = self.cfg.stall_timeout
        try:
            while True:
                if decoder.pending:
                    try:
                        chunk = await asyncio.wait_for(read(READ_CHUNK), stall_timeout)
                    except TimeoutError:
                        deliver(resync())
                        continue
                else:
                    chunk = await read(READ_CHUNK)
                if not chunk:
                    raise ConnectionResetError("gateway closed the connection")
                self.last_rx = clock()
                rx.set()
                deliver(feed(chunk))
        finally:
            self._got_bus.set()
            self._got_all.set()
            rx.set()

    def _deliver(self, frames: list[P.Frame]) -> None:
        if frames:
            if not self.connected and self._writer is not None:
                # Online only once the gateway answers: TCP accept alone proves nothing.
                self.connected = True
                self._on_state(True, "")
            gw = frames[0].gateway
            self.active_gateway = gw
            if self.decoder.gateway is None:
                self.decoder.gateway = gw
            got_bus = self._got_bus
            got_all = self._got_all
            need_bus = not got_bus.is_set()
            need_all = not got_all.is_set()
            clock = self._clock
            fn_status = P.FN_STATUS
            st_bus = P.ST_BUS
            st_all = P.ST_ALL
            for f in frames:
                if f.function == fn_status:
                    if f.control == st_bus:
                        if need_bus:
                            got_bus.set()
                            need_bus = False
                    elif f.control == st_all:
                        if need_all:
                            got_all.set()
                            need_all = False
                        self._last_sync_at = clock()
        self._deliver_frames(frames)

    def _wake_idle_loop(self) -> None:
        self._wake_probe.set()

    async def _probe_loop(self) -> None:
        cfg = self.cfg
        while True:
            self._wake_probe.clear()
            now = self._clock()
            interval = self._effective_interval(cfg.probe_interval)
            since_sync = now - self._last_sync_at
            if since_sync < interval:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake_probe.wait(), interval - since_sync)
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
        writer = self._writer
        is_closing = getattr(writer, "is_closing", None)
        return writer is not None and not (callable(is_closing) and is_closing())

    async def _send_raw(self, data: bytes) -> None:
        writer = self._writer
        is_closing = getattr(writer, "is_closing", None)
        if writer is None or (callable(is_closing) and is_closing()):
            raise ConnectionError("zhonghong gateway not connected")
        writer.write(data)
        try:
            await asyncio.wait_for(writer.drain(), self.cfg.ack_timeout)
        except (TimeoutError, OSError):
            with contextlib.suppress(OSError, RuntimeError):
                writer.close()
            raise

    def stats(self) -> dict[str, Any]:
        return {"sessions": self.sessions, "frames": self.frames, "probes": self.probes,
                "probe_failures": self.probe_failures, "dropped_bytes": self.decoder.dropped,
                "active_gateway": self.active_gateway, "connected": self.connected}
class _UdpProto(asyncio.DatagramProtocol):
    __slots__ = ("_owner", "_transport")

    def __init__(self, owner: ZhongHongUdpClient) -> None:
        self._owner = owner
        self._transport: asyncio.BaseTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if self._transport is None or self._owner._transport is self._transport:
            self._owner._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        if self._transport is None or self._owner._transport is self._transport:
            self._owner._on_udp_error(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if self._transport is not None and self._owner._transport is not self._transport:
            return
        if exc is not None:
            self._owner._on_udp_error(exc)
        elif self._owner._transport is self._transport and self._transport is not None:
            self._owner._on_udp_error(ConnectionResetError("UDP transport closed"))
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
        self._last_bus_dgram: tuple[bytes, int, list[P.Frame]] | None = None
        self._native_hub: Any = None
        self._native_sock_id: int | None = None
        self._native_done_fut: asyncio.Future[None] | None = None
        self._last_native_poll_cfg: tuple[Any, ...] | None = None
        self.dropped_bytes = 0

    def _clear_waiters(self) -> None:
        _cleanup_future(self._rx_waiter)
        _cleanup_future(self._sleep_waiter)
        _cleanup_future(self._native_done_fut)
        self._rx_waiter = None
        self._sleep_waiter = None
        self._native_done_fut = None

    async def _close_with(self, err: str) -> None:
        self._notify_closed(err, "zhonghong UDP session closed")
        self._clear_waiters()
        self._udp_error = None
        self._last_dgram = None
        self._last_bus_dgram = None
        self._last_native_poll_cfg = None
        nhub, sid = self._native_hub, self._native_sock_id
        self._native_hub = None
        self._native_sock_id = None
        if nhub is not None and sid is not None:
            with contextlib.suppress(Exception):
                nhub.close_udp(sid)
        tr, self._transport = self._transport, None
        if tr is not None:
            tr.close()

    def _can_use_native_udp(self, loop: asyncio.AbstractEventLoop) -> bool:
        return (
            self._create_endpoint is None
            and self._clock is time.monotonic
            and io_hub_enabled("udp")
            and "create_datagram_endpoint" not in getattr(loop, "__dict__", {})
        )

    def _sync_native_udp_poll(self) -> None:
        hub = self._native_hub
        sid = self._native_sock_id
        if hub is None or sid is None:
            return
        cfg = self.cfg
        dedup_enabled = (
            not self._awaiting_uid
            and not self._acks
            and (
                any(u.on for u in self._unit_states.values())
                or self._idle_unchanged >= 6
            )
        )
        if self._awaiting_uid or not self._got_frame_flag:
            params: tuple[Any, ...] = (bool(dedup_enabled), None, b"", 0, b"", 1000, 3)
            if params == self._last_native_poll_cfg:
                return
            self._last_native_poll_cfg = params
            with contextlib.suppress(Exception):
                hub.configure_udp_poll(sid, dedup_enabled=bool(dedup_enabled), interval_ms=None)
            return
        interval_ms = int(max(50.0, self._effective_interval(cfg.poll_interval) * 1000.0))
        gw = self.active_gateway
        primary_payload = P.query_all(gw)
        secondary_payload = P.query_bus(gw)
        probe_timeout_ms = int(max(50.0, cfg.probe_timeout * 1000.0))
        max_failures = int(cfg.max_probe_failures)
        params = (
            dedup_enabled,
            interval_ms,
            primary_payload,
            UDP_BUS_POLL_EVERY,
            secondary_payload,
            probe_timeout_ms,
            max_failures,
        )
        if params == self._last_native_poll_cfg:
            return
        self._last_native_poll_cfg = params
        with contextlib.suppress(Exception):
            hub.configure_udp_poll(
                sid,
                dedup_enabled=dedup_enabled,
                interval_ms=interval_ms,
                primary_payload=primary_payload,
                secondary_every=UDP_BUS_POLL_EVERY,
                secondary_payload=secondary_payload,
                probe_timeout_ms=probe_timeout_ms,
                max_failures=max_failures,
            )

    def _after_frames(self) -> None:
        self._sync_native_udp_poll()

    def _on_acks_changed(self) -> None:
        self._sync_native_udp_poll()

    def _on_native_closed(self, reason: str) -> None:
        low = str(reason or "").lower()
        exc: Exception = TimeoutError(reason) if "udp polls" in low else ConnectionResetError(reason)
        self._on_udp_error(exc)
        fut = self._native_done_fut
        if fut is not None and not fut.done():
            fut.set_exception(exc)

    def _sendto(self, data: bytes, *, expect_reply: bool = False) -> float:
        if self._native_hub is not None and self._native_sock_id is not None:
            t0 = self._clock()
            try:
                self._native_hub.send_udp(self._native_sock_id, data, expect_reply=expect_reply)
            except Exception as exc:
                raise ConnectionError(f"zhonghong UDP send failed: {exc}") from exc
            return t0
        tr = self._transport
        if tr is None or tr.is_closing():
            raise ConnectionError("zhonghong gateway not connected")
        t0 = self._clock()
        tr.sendto(data)
        return t0

    async def _send_command_frame(self, data: bytes) -> float:
        if self._native_hub is not None and self._native_sock_id is not None:
            self._sync_native_udp_poll()
            return self._sendto(data, expect_reply=True)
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
            _cleanup_future(fut)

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
            _cleanup_future(fut)

    async def _session(self) -> None:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        opened_native = False
        if self._can_use_native_udp(loop):
            hub = get_io_hub()
            if hub is not None:
                try:
                    sid = hub.open_udp(
                        cfg.host,
                        cfg.port,
                        on_datagram=self._on_datagram,
                        on_closed=self._on_native_closed,
                    )
                except NotImplementedError:
                    opened_native = False
                else:
                    if self._stopped:
                        hub.close_udp(sid)
                        raise ConnectionError("zhonghong UDP session closed")
                    self._native_hub = hub
                    self._native_sock_id = sid
                    opened_native = True
        if not opened_native:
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
        if opened_native:
            self._native_done_fut = loop.create_future()
        self._udp_error = None
        self._got_frame_flag = False
        self._rx_flag = False
        self._awaiting_uid = self.gateway_uid is None
        self._last_cmd_ts = None
        self._last_dgram = None
        self._last_bus_dgram = None
        self._last_native_poll_cfg = None
        self._unit_states.clear()
        self._idle_unchanged = 0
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
        if opened_native and self._native_done_fut is not None:
            self._sync_native_udp_poll()
            fut = self._native_done_fut
            poll_guard = max(0.5, min(5.0, float(cfg.poll_interval)))
            try:
                while not fut.done():
                    if self._udp_error is not None:
                        raise self._udp_error
                    if (
                        self._stopped
                        or self._native_hub is None
                        or getattr(self._native_hub, "_closed", False)
                        or self._native_sock_id is None
                    ):
                        if self._stopped:
                            return
                        raise ConnectionResetError("io_hub closed")
                    try:
                        await asyncio.wait_for(asyncio.shield(fut), timeout=poll_guard)
                    except TimeoutError:
                        continue
                await fut
            finally:
                if self._native_done_fut is fut:
                    _cleanup_future(fut)
            return
        await self._poll_loop()

    def _wake_idle_loop(self) -> None:
        waiter = self._sleep_waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(None)

    async def _poll_loop(self) -> None:
        cfg = self.cfg
        poll_num = 0
        while not self._stopped:
            interval = self._effective_interval(cfg.poll_interval)
            idle = self._clock() - (self.last_rx or 0.0)
            if idle < interval:
                await self._sleep(interval - idle)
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
        frames: list[P.Frame] | None = None
        if self.connected and not self._awaiting_uid and expected_gw is not None:
            cached = self._last_dgram
            cached_bus = self._last_bus_dgram
            if cached is not None and cached[0] == data and cached[1] == expected_gw:
                frames = cached[2]
            elif cached_bus is not None and cached_bus[0] == data and cached_bus[1] == expected_gw:
                frames = cached_bus[2]
        if frames is None:
            frames, uid, dropped = P.decode_datagram(
                data, expected_gw, expect_uid=self._awaiting_uid
            )
            self.dropped_bytes += dropped
            if uid is not None:
                self.gateway_uid = uid
            if not frames:
                return
            if self.connected and not self._awaiting_uid and expected_gw is not None:
                if len(frames) == 1 and frames[0].function == P.FN_STATUS and frames[0].control == P.ST_BUS:
                    self._last_bus_dgram = (data, expected_gw, frames)
                else:
                    self._last_dgram = (data, expected_gw, frames)
        now = self._clock()
        self.last_rx = now
        self.active_gateway = frames[0].gateway
        self.probe_failures = 0
        self._awaiting_uid = False
        if self._native_hub is not None and self._native_sock_id is not None and self.connected:
            with contextlib.suppress(Exception):
                rtt = self._native_hub.udp_rtt_ms(self._native_sock_id)
                if rtt is not None and rtt != self.last_probe_rtt_ms:
                    self.last_probe_rtt_ms = float(rtt)
                    self._on_rtt(self.last_probe_rtt_ms)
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
        if self._native_hub is not None and self._native_sock_id is not None:
            return True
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
