"""Tuya Local LAN discovery (UDP 6666/6667), probe, and persistent TCP 6668 client."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
import contextlib
from dataclasses import dataclass, field
import hmac
import logging
import os
import socket
import time
from typing import Any

from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_task, configure_tcp_socket, finish_cleanup, safe_close_writer

from . import converter as C
from . import protocol as P
from .crypto import coerce_local_key, derive_session_key, hmac_sha256

_LOG = logging.getLogger(__name__)
MAX_RECV_BUF = 131072

_EXPECT_NEG_RESP = frozenset({P.SESS_KEY_NEG_RESP})
_EXPECT_NONE: frozenset[int] = frozenset()
_EXPECT_DP_QUERY = frozenset({P.DP_QUERY, P.DP_QUERY_NEW, P.STATUS})
_EXPECT_CONTROL = frozenset({P.CONTROL, P.CONTROL_NEW, P.STATUS})
_EXPECT_HEARTBEAT = frozenset({P.HEART_BEAT})


@dataclass(slots=True)
class TuyaDeviceConfig:
    """Connection and model config for one Tuya Local LAN device."""

    host: str
    device_id: str
    local_key: str
    port: int = P.TUYA_TCP_PORT
    version: str = "3.3"
    model: str = C.MODEL_SWITCH
    name: str = ""
    product_key: str = ""
    connect_timeout: float = 3.0
    read_timeout: float = 3.0
    heartbeat_interval: float = 15.0
    backoff_min: float = 1.0
    backoff_max: float = 60.0
    dp_map: dict[str, str] = field(default_factory=dict)
    temp_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class TuyaDiscoveredDevice:
    """Decoded Tuya UDP 6666/6667 discovery beacon."""

    ip: str
    gw_id: str
    product_key: str = ""
    version: str = "3.3"
    active: int = 2
    raw: dict[str, Any] = field(default_factory=dict)


class _UdpDiscoveryProtocol(asyncio.DatagramProtocol):
    __slots__ = ("_on_beacon",)

    def __init__(self, on_beacon: Callable[[dict[str, Any], tuple[str, int]], None]) -> None:
        self._on_beacon = on_beacon

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            beacon = P.decode_udp_beacon(data)
        except Exception:
            return
        self._on_beacon(beacon, addr)


def _make_udp_listen_socket(bind_host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        with contextlib.suppress(OSError, AttributeError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setblocking(False)
    try:
        sock.bind((bind_host, port))
    except OSError:
        sock.close()
        raise
    return sock


async def async_discover_tuya(
    timeout: float = 1.8,
    *,
    ports: Sequence[int] = (P.TUYA_UDP_PORT, P.TUYA_UDP_ENC_PORT),
    bind_host: str = "0.0.0.0",
    create_datagram_endpoint: Callable[..., Awaitable[tuple[Any, Any]]] | None = None,
) -> list[TuyaDiscoveredDevice]:
    """Listen on UDP 6666 & 6667 for Tuya LAN beacons; binding conflicts are non-fatal."""
    loop = asyncio.get_running_loop()
    found: dict[str, TuyaDiscoveredDevice] = {}

    def _on_beacon(beacon: dict[str, Any], addr: tuple[str, int]) -> None:
        gw_id = str(beacon.get("gwId") or beacon.get("id") or "").strip()
        ip = str(beacon.get("ip") or addr[0] or "").strip()
        if not gw_id and not ip:
            return
        key = gw_id or ip
        ver = P.normalize_version(beacon.get("version") or "3.3")
        raw_active = beacon.get("active", 2)
        try:
            active = int(raw_active)
        except (TypeError, ValueError):
            active = 2
        found[key] = TuyaDiscoveredDevice(
            ip=ip,
            gw_id=gw_id or ip,
            product_key=str(beacon.get("productKey") or ""),
            version=ver,
            active=active,
            raw=dict(beacon),
        )

    transports: list[Any] = []
    try:
        for port in ports:
            proto_factory = lambda: _UdpDiscoveryProtocol(_on_beacon)  # noqa: E731
            try:
                if create_datagram_endpoint is not None:
                    tr, _proto = await create_datagram_endpoint(
                        proto_factory,
                        local_addr=(bind_host, int(port)),
                    )
                else:
                    sock = _make_udp_listen_socket(bind_host, int(port))
                    try:
                        tr, _proto = await loop.create_datagram_endpoint(proto_factory, sock=sock)
                    except BaseException:
                        sock.close()
                        raise
                transports.append(tr)
            except OSError as exc:
                _LOG.debug("tuya UDP discovery bind %s:%s skipped: %s", bind_host, port, exc)

        if transports and timeout > 0:
            await asyncio.sleep(float(timeout))
    finally:
        for tr in transports:
            with contextlib.suppress(Exception):
                tr.close()

    return sorted(found.values(), key=lambda d: (d.ip, d.gw_id))


@dataclass(slots=True)
class _PendingWaiter:
    seqno: int
    cmds: frozenset[int]
    future: asyncio.Future[P.TuyaFrame]


class TuyaLanClient:
    """Async Tuya TCP 6668 client supporting v3.1/v3.3/v3.4/v3.5, push, and heartbeat."""

    __slots__ = (
        "_backoff",
        "_clock",
        "_cmd_lock",
        "_connect_lock",
        "_hb_task",
        "_last_rx_at",
        "_local_key",
        "_nonce_factory",
        "_on_dps",
        "_on_rtt",
        "_on_state",
        "_open_connection",
        "_read_task",
        "_reader",
        "_ready_event",
        "_rx_buf",
        "_seqno",
        "_session_err",
        "_stopped",
        "_supervisor_task",
        "_waiters",
        "_writer",
        "cfg",
        "connected",
        "frames_rx",
        "last_dps",
        "last_rtt_ms",
        "session_key",
        "sessions",
        "version",
    )

    def __init__(
        self,
        cfg: TuyaDeviceConfig,
        *,
        on_dps: Callable[[dict[str, Any], bool], None] | None = None,
        on_state: Callable[[bool, str], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        open_connection: Callable[..., Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]] | None = None,
        nonce_factory: Callable[[int], bytes] | None = None,
    ) -> None:
        self.cfg = cfg
        self.version = P.normalize_version(cfg.version)
        self._local_key = coerce_local_key(cfg.local_key)
        self._on_dps = on_dps or (lambda _dps, _pushed: None)
        self._on_state = on_state or (lambda _conn, _err: None)
        self._on_rtt = on_rtt or (lambda _ms: None)
        self._clock = clock
        self._open_connection = open_connection or asyncio.open_connection
        self._nonce_factory = nonce_factory or os.urandom

        self._backoff = Backoff(cfg.backoff_min, cfg.backoff_max, jitter="spread")
        self._seqno = 0
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._hb_task: asyncio.Task[None] | None = None
        self._supervisor_task: asyncio.Task[None] | None = None
        self._stopped = True
        self._connect_lock = asyncio.Lock()
        self._cmd_lock = asyncio.Lock()
        self._waiters: list[_PendingWaiter] = []
        self._ready_event = asyncio.Event()
        self._rx_buf = bytearray()
        self._last_rx_at: float = 0.0
        self._session_err = ""

        self.connected = False
        self.session_key: bytes | None = None
        self.last_dps: dict[str, Any] = {}
        self.sessions = 0
        self.frames_rx = 0
        self.last_rtt_ms: float | None = None

    def _next_seq(self) -> int:
        self._seqno = (self._seqno % 0xFFFFFFFF) + 1
        return self._seqno

    async def start(self) -> None:
        """Start persistent TCP reconnect loop with heartbeat and push."""
        if not self._stopped:
            return
        self._stopped = False
        self._supervisor_task = asyncio.get_running_loop().create_task(
            self._run(),
            name=f"tuya:{self.cfg.device_id}",
        )

    async def stop(self) -> None:
        """Stop persistent loop and close any open socket cleanly."""
        self._stopped = True
        sup, self._supervisor_task = self._supervisor_task, None
        await finish_cleanup(self._shutdown(sup))

    async def _shutdown(self, sup: asyncio.Task[None] | None) -> None:
        await cancel_task(sup)
        await self.close()

    async def wait_ready(self, timeout: float | None = None) -> bool:
        """Wait until the current session finishes handshake (and initial connect)."""
        if self.connected:
            return True
        wait_for = self.cfg.connect_timeout if timeout is None else float(timeout)
        try:
            await asyncio.wait_for(self._ready_event.wait(), wait_for)
            return self.connected
        except TimeoutError:
            return False

    async def connect(self) -> None:
        """Open a single TCP session and run handshake (plus reader/heartbeat)."""
        async with self._connect_lock:
            if self.connected and self._writer is not None:
                return
            await self._open_session()

    async def close(self) -> None:
        """Close the active TCP connection and cancel reader/heartbeat tasks."""
        await self._teardown_session("")

    async def _run(self) -> None:
        while not self._stopped:
            t0 = self._clock()
            err = ""
            try:
                async with self._connect_lock:
                    if self._stopped:
                        break
                    await self._open_session()
                read_task = self._read_task
                if read_task is not None:
                    # Wait without propagating the reader's own cancellation (e.g. by
                    # the heartbeat-failure path): only cancelling _run itself stops.
                    await asyncio.wait((read_task,))
                    if read_task.cancelled():
                        err = self._session_err
                    elif (rx_exc := read_task.exception()) is not None:
                        raise rx_exc
            except asyncio.CancelledError:
                await self._teardown_session("")
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            await self._teardown_session(err)
            if self._stopped:
                break
            lasted = self._clock() - t0
            delay = after_session(
                self._backoff,
                lasted,
                stable_s=stable_after(self.cfg.backoff_max),
                settle_s=self.cfg.backoff_min,
            )
            await asyncio.sleep(delay)

    async def _open_session(self) -> None:
        self._session_err = ""
        self.session_key = None
        self._ready_event.clear()
        self._rx_buf = bytearray()
        self._last_rx_at: float = 0.0
        reader, writer = await asyncio.wait_for(
            self._open_connection(self.cfg.host, int(self.cfg.port)),
            self.cfg.connect_timeout,
        )
        try:
            configure_tcp_socket(writer)
            self._reader = reader
            self._writer = writer
            loop = asyncio.get_running_loop()
            self._read_task = loop.create_task(
                self._read_loop(reader),
                name=f"tuya-rx:{self.cfg.device_id}",
            )
            if self.version in ("3.4", "3.5"):
                await self._negotiate_session_key()
            self.connected = True
            self.sessions += 1
            self._last_rx_at = self._clock()
            self._ready_event.set()
            self._on_state(True, "")
            if self.cfg.heartbeat_interval > 0:
                self._hb_task = loop.create_task(
                    self._heartbeat_loop(),
                    name=f"tuya-hb:{self.cfg.device_id}",
                )
        except BaseException:
            if self._writer is None:
                await finish_cleanup(safe_close_writer(writer))
            await finish_cleanup(self._teardown_session(""))
            raise

    async def _teardown_session(self, err: str) -> None:
        was = self.connected
        self.connected = False
        self.session_key = None
        self._ready_event.clear()

        hb, self._hb_task = self._hb_task, None
        rd, self._read_task = self._read_task, None
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            # Close now: a cancel at one of the awaits below would otherwise drop the
            # only reference and leave the socket open until garbage collection.
            with contextlib.suppress(Exception):
                writer.close()

        await cancel_task(hb)
        cur = asyncio.current_task()
        if rd is not None and rd is not cur:
            await cancel_task(rd)
        await safe_close_writer(writer)
        self._rx_buf.clear()
        if self._rx_buf.__sizeof__() > 16384:
            self._rx_buf = bytearray()
        self._last_rx_at: float = 0.0
        self._fail_waiters(err or "connection closed")
        if was or err:
            self._on_state(False, err or "connection closed")

    def _fail_waiters(self, msg: str) -> None:
        waiters, self._waiters = self._waiters, []
        for w in waiters:
            if not w.future.done():
                w.future.set_exception(ConnectionError(msg))

    def _resolve_waiters(self, frame: P.TuyaFrame) -> bool:
        waiters = self._waiters
        if not waiters:
            return False
        matched_idx = -1
        fallback_idx = -1
        allow_fallback = frame.seqno == 0
        live: list[_PendingWaiter] = []
        for w in waiters:
            if w.future.done():
                continue
            idx = len(live)
            live.append(w)
            if matched_idx < 0 and (not w.cmds or frame.cmd in w.cmds):
                if w.seqno == frame.seqno:
                    matched_idx = idx
                elif allow_fallback and fallback_idx < 0:
                    fallback_idx = idx
        pick = matched_idx if matched_idx >= 0 else fallback_idx
        if pick < 0:
            self._waiters = live
            return False
        matched = live.pop(pick)
        self._waiters = live
        matched.future.set_result(frame)
        return True

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        buf = self._rx_buf
        eof_err = "connection closed"
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_RECV_BUF:
                    raise P.TuyaProtocolError("receive buffer overflow")
                while buf:
                    try:
                        frame, consumed = P.decode_command_frame(
                            buf,
                            version=self.version,
                            local_key=self._local_key,
                            session_key=self.session_key,
                            has_retcode=True,
                        )
                    except P.IncompleteFrameError:
                        break
                    except P.TuyaProtocolError:
                        if not P.resync_buffer(buf):
                            if not buf and buf.__sizeof__() > 16384:
                                self._rx_buf = buf = bytearray()
                            break
                        continue
                    del buf[:consumed]
                    if not buf and buf.__sizeof__() > 16384:
                        self._rx_buf = buf = bytearray()
                    self.frames_rx += 1
                    self._last_rx_at = self._clock()
                    self._dispatch_frame(frame)
        except BaseException as exc:
            if not isinstance(exc, asyncio.CancelledError):
                eof_err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            raise
        finally:
            self._fail_waiters(eof_err)

    def _dispatch_frame(self, frame: P.TuyaFrame) -> None:
        resolved = self._resolve_waiters(frame)
        is_push = frame.cmd == P.STATUS and not resolved
        if frame.cmd in (P.STATUS, P.DP_QUERY, P.DP_QUERY_NEW, P.CONTROL, P.CONTROL_NEW):
            try:
                dps = P.parse_dps_payload(frame.payload)
            except P.TuyaProtocolError:
                dps = {}
            if dps:
                self.last_dps.update(dps)
                with contextlib.suppress(Exception):
                    self._on_dps(dps, is_push)

    async def _send_and_wait(
        self,
        cmd: int,
        payload: bytes | Mapping[str, Any],
        *,
        expect_cmds: frozenset[int],
        timeout: float | None = None,
        wait_response: bool = True,
    ) -> P.TuyaFrame | None:
        if self._writer is None or self._writer.is_closing():
            raise ConnectionError("Tuya TCP client is not connected")
        loop = asyncio.get_running_loop()
        wait_timeout = self.cfg.read_timeout if timeout is None else float(timeout)
        async with self._cmd_lock:
            if self._writer is None or self._writer.is_closing():
                raise ConnectionError("Tuya TCP client is not connected")
            seqno = self._next_seq()
            wire = P.encode_command_frame(
                self.version,
                seqno,
                cmd,
                payload,
                local_key=self._local_key,
                session_key=self.session_key,
                retcode=None,
            )
            waiter: _PendingWaiter | None = None
            if wait_response:
                fut: asyncio.Future[P.TuyaFrame] = loop.create_future()
                waiter = _PendingWaiter(seqno=seqno, cmds=expect_cmds, future=fut)
                self._waiters.append(waiter)
            t0 = self._clock()
            try:
                self._writer.write(wire)
                await asyncio.wait_for(self._writer.drain(), wait_timeout)
                if not wait_response or waiter is None:
                    return None
                frame = await asyncio.wait_for(waiter.future, wait_timeout)
            finally:
                if waiter is not None:
                    if self._waiters:
                        with contextlib.suppress(ValueError):
                            self._waiters.remove(waiter)
                    if waiter.future.done() and not waiter.future.cancelled():
                        waiter.future.exception()
            rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
            self.last_rtt_ms = rtt_ms
            self._on_rtt(rtt_ms)
            return frame

    async def _negotiate_session_key(self) -> None:
        client_nonce = self._nonce_factory(16)
        if len(client_nonce) != 16:
            raise ValueError("client nonce must be 16 bytes")
        resp_frame = await self._send_and_wait(
            P.SESS_KEY_NEG_START,
            client_nonce,
            expect_cmds=_EXPECT_NEG_RESP,
            timeout=self.cfg.connect_timeout,
            wait_response=True,
        )
        assert resp_frame is not None
        if len(resp_frame.payload) < 48:
            raise P.TuyaProtocolError(
                f"invalid SESS_KEY_NEG_RESP length: {len(resp_frame.payload)}"
            )
        device_nonce = resp_frame.payload[:16]
        client_hmac = resp_frame.payload[16:48]
        expected_hmac = hmac_sha256(self._local_key, client_nonce)
        if not hmac.compare_digest(client_hmac, expected_hmac):
            raise P.TuyaProtocolError("session key negotiation HMAC verification failed")

        self.session_key = derive_session_key(
            self._local_key,
            client_nonce,
            device_nonce,
            version=self.version,
        )
        finish_hmac = hmac_sha256(self._local_key, device_nonce)
        await self._send_and_wait(
            P.SESS_KEY_NEG_FINISH,
            finish_hmac,
            expect_cmds=_EXPECT_NONE,
            wait_response=False,
        )

    async def dp_query(self) -> dict[str, Any]:
        """Query current DP state from the device."""
        if not self.connected:
            raise ConnectionError("Tuya TCP client is not connected")
        cmd, body = P.build_dp_query_payload(self.cfg.device_id, version=self.version)
        frame = await self._send_and_wait(
            cmd,
            body,
            expect_cmds=_EXPECT_DP_QUERY,
            wait_response=True,
        )
        assert frame is not None
        dps = P.parse_dps_payload(frame.payload)
        if dps:
            self.last_dps.update(dps)
        return dps

    async def set_dps(self, dps: Mapping[str, Any]) -> dict[str, Any]:
        """Send a DP control command and await device acknowledgment."""
        if not self.connected:
            raise ConnectionError("Tuya TCP client is not connected")
        cmd, body = P.build_control_payload(self.cfg.device_id, dps, version=self.version)
        frame = await self._send_and_wait(
            cmd,
            body,
            expect_cmds=_EXPECT_CONTROL,
            wait_response=True,
        )
        assert frame is not None
        acked = P.parse_dps_payload(frame.payload)
        if acked:
            self.last_dps.update(acked)
        return acked

    async def heartbeat(self) -> None:
        """Send one HEART_BEAT packet and wait for reply."""
        if not self.connected:
            raise ConnectionError("Tuya TCP client is not connected")
        await self._send_and_wait(
            P.HEART_BEAT,
            b"",
            expect_cmds=_EXPECT_HEARTBEAT,
            wait_response=True,
        )

    async def _heartbeat_loop(self) -> None:
        interval = max(0.2, float(self.cfg.heartbeat_interval))
        while self.connected and not self._stopped:
            idle = self._clock() - self._last_rx_at if self._last_rx_at > 0.0 else interval
            if idle < interval * 0.85:
                await asyncio.sleep(max(0.1, interval - idle))
                continue
            if not self.connected or self._stopped:
                break
            try:
                await self.heartbeat()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                self._session_err = f"heartbeat failed: {err}"
                self.connected = False
                self._ready_event.clear()
                if self._hb_task is asyncio.current_task():
                    self._hb_task = None
                writer, self._writer = self._writer, None
                self._reader = None
                rd, self._read_task = self._read_task, None
                if rd is not None:
                    if not rd.done():
                        rd.cancel()
                    elif not rd.cancelled():
                        rd.exception()
                await safe_close_writer(writer)
                self._fail_waiters(err or "heartbeat failed")
                break
            await asyncio.sleep(interval)


async def probe_tuya_lan(
    host: str,
    device_id: str,
    local_key: str,
    version: str = "3.3",
    port: int = P.TUYA_TCP_PORT,
    timeout: float = 2.5,
    *,
    open_connection: Callable[..., Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]] | None = None,
) -> dict[str, Any]:
    """Probe a Tuya LAN device on TCP 6668 and query its current DPs."""
    ver = P.normalize_version(version)
    cfg = TuyaDeviceConfig(
        host=str(host).strip(),
        device_id=str(device_id).strip(),
        local_key=local_key,
        port=int(port),
        version=ver,
        connect_timeout=float(timeout),
        read_timeout=float(timeout),
        heartbeat_interval=0.0,
    )
    client = TuyaLanClient(cfg, open_connection=open_connection)
    try:
        await client.connect()
        dps = await client.dp_query()
        return {
            "reachable": True,
            "host": cfg.host,
            "port": cfg.port,
            "device_id": cfg.device_id,
            "version": ver,
            "dps": dps,
            "rtt_ms": client.last_rtt_ms,
            "error": "",
        }
    except Exception as exc:
        return {
            "reachable": False,
            "host": cfg.host,
            "port": cfg.port,
            "device_id": cfg.device_id,
            "version": ver,
            "dps": {},
            "rtt_ms": None,
            "error": str(exc) or type(exc).__name__,
        }
    finally:
        await client.close()
