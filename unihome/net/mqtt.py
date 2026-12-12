"""The one asyncio MQTT client of UniHome (3.1.1, and 5.0 with empty property sets).

Every transport that speaks MQTT builds on this module:

* wire codec: packet builders, parsers and a size-capped ``read_packet``;
* :class:`MqttSession`: one TCP or TLS link. QoS 0/1/2 out and in, inbound QoS 2
  delivered once per packet id, keepalive pings with optional dead-link
  detection, a packet size cap, will message, clean shutdown;
* :class:`MqttClient`: a reconnecting client on top of a session. Subscriptions
  are restored, unacknowledged QoS 1 publishes are resent with DUP, credentials
  can come from an async provider, and retry delays come from
  :class:`unihome.net.backoff.Backoff`.

Original code; wire format follows the OASIS MQTT 3.1.1 and 5.0 standards.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import ssl as _ssl
import struct
from collections.abc import Awaitable, Callable, Collection, Iterable
from typing import Any, NamedTuple

from .backoff import Backoff
from .engine import cancel_tasks, chunked, configure_tcp_socket, finish_cleanup, safe_close_writer

_LOG = logging.getLogger(__name__)

# control packet header bytes (type in the high nibble, flags zero)
CONNECT, CONNACK, PUBLISH, PUBACK = 0x10, 0x20, 0x30, 0x40
PUBREC, PUBREL, PUBCOMP = 0x50, 0x60, 0x70
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK = 0x80, 0x90, 0xA0, 0xB0
PINGREQ, PINGRESP, DISCONNECT = 0xC0, 0xD0, 0xE0

MAX_PACKET = 1 << 20          # default inbound cap; sessions pick their own
MAX_REMAINING = 268_435_455   # largest value of a 4-byte remaining length
NO_PROPS = b"\x00"            # empty MQTT 5 property block
_B1 = tuple(bytes((i,)) for i in range(128))
_U16 = struct.Struct(">H")
_ACK_STRUCT = struct.Struct(">BBH")
_PINGREQ_PKT = bytes((PINGREQ, 0))
_DISCONNECT_PKT = bytes((DISCONNECT, 0))

CONNACK_REASONS = {
    1: "unacceptable protocol version",
    2: "identifier rejected",
    3: "server unavailable",
    4: "bad username or password",
    5: "not authorized",
}
AUTH_RC_311 = frozenset({4, 5})
AUTH_RC_5 = frozenset({0x84, 0x85, 0x86, 0x87, 0x8C})
RC_QUOTA_EXCEEDED = 0x97

# TLS alerts a server sends when it does not accept the client certificate
_AUTH_ALERTS = ("CERTIFICATE_EXPIRED", "BAD_CERTIFICATE", "UNKNOWN_CA", "CERTIFICATE_REVOKED",
                "CERTIFICATE_UNKNOWN", "UNSUPPORTED_CERTIFICATE", "CERTIFICATE_REQUIRED",
                "ACCESS_DENIED", "HANDSHAKE_FAILURE")

# exceptions that mean "the link is gone"
LINK_ERRORS: tuple[type[BaseException], ...] = (
    OSError, asyncio.IncompleteReadError, TimeoutError, _ssl.SSLError)


class MqttError(Exception):
    """Protocol or connection failure.

    ``auth`` is True when the broker refused our identity, ``code`` carries the
    CONNACK return / reason code when there is one.
    """

    def __init__(self, msg: str = "", *, auth: bool = False, code: int | None = None) -> None:
        super().__init__(msg)
        self.auth = auth
        self.code = code


class MqttEncodeError(MqttError, ValueError):
    """A value does not fit the wire format (length or string too long)."""


class ConnectRefused(MqttError):
    """CONNACK with a non-zero return code."""

    def __init__(self, rc: int, version: int = 4) -> None:
        text = CONNACK_REASONS.get(rc, rc) if version == 4 else f"0x{rc:02x}"
        auth = rc in (AUTH_RC_5 if version == 5 else AUTH_RC_311)
        super().__init__(f"CONNACK refused: {text}", auth=auth, code=rc)
        self.rc = rc

    @property
    def auth_failed(self) -> bool:
        return self.auth


def is_auth_tls_error(exc: BaseException) -> bool:
    """True for a TLS alert saying the server refused our client certificate."""
    if not isinstance(exc, _ssl.SSLError):
        return False
    text = f"{getattr(exc, 'reason', '') or ''} {exc}".upper()
    return any(a in text for a in _AUTH_ALERTS)


# ------------------------------------------------------------------ codec
def encode_remaining_length(n: int) -> bytes:
    if n < 0 or n > MAX_REMAINING:
        raise MqttEncodeError("remaining length out of range")
    if n < 128:
        return _B1[n]
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def decode_varint(buf: bytes, off: int) -> tuple[int, int]:
    """(value, new offset) of a variable byte integer inside ``buf``."""
    mult, val = 1, 0
    for _ in range(4):
        if off >= len(buf):
            raise MqttError("short varint")
        b = buf[off]
        off += 1
        val += (b & 0x7F) * mult
        if not b & 0x80:
            return val, off
        mult *= 128
    raise MqttError("bad varint")


def skip_props(buf: bytes, off: int) -> int:
    """Skip an MQTT 5 property block; returns the offset after it."""
    n, off = decode_varint(buf, off)
    if off + n > len(buf):
        raise MqttError("short properties")
    return off + n


def mqtt_string(s: str | bytes) -> bytes:
    raw = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    if len(raw) > 0xFFFF:
        raise MqttEncodeError("string too long")
    return _U16.pack(len(raw)) + raw


def packet(header: int, body: bytes) -> bytes:
    return bytes((header,)) + encode_remaining_length(len(body)) + body


class Will(NamedTuple):
    topic: str
    payload: bytes = b""
    retain: bool = False
    qos: int = 0


def build_connect(client_id: str, keepalive: int, username: str | None = None,
                  password: str | None = None, *, clean: bool = True, version: int = 4,
                  will: Will | None = None) -> bytes:
    flags = 0x02 if clean else 0
    payload = mqtt_string(client_id)
    if will is not None and will.topic:
        flags |= 0x04 | (will.qos << 3) | (0x20 if will.retain else 0)
        payload += (NO_PROPS if version == 5 else b"") + mqtt_string(will.topic) + mqtt_string(will.payload)
    if username is not None:
        flags |= 0x80
        payload += mqtt_string(username)
        if password is not None:
            flags |= 0x40
            payload += mqtt_string(password)
    var = mqtt_string("MQTT") + bytes((version, flags)) + _U16.pack(keepalive)
    if version == 5:
        var += NO_PROPS
    return packet(CONNECT, var + payload)


def build_publish(topic: str, payload: bytes, qos: int = 0, packet_id: int = 0,
                  retain: bool = False, *, dup: bool = False, version: int = 4,
                  check_topic: bool = False) -> bytes:
    if qos not in (0, 1, 2):
        raise ValueError("QoS must be 0, 1 or 2")
    if check_topic and not valid_publish_topic(topic):
        raise ValueError("invalid publish topic")
    topic_b = topic.encode() if isinstance(topic, str) else bytes(topic)
    tlen = len(topic_b)
    if tlen > 0xFFFF:
        raise MqttEncodeError("string too long")
    header = PUBLISH | (0x08 if dup else 0) | (qos << 1) | (1 if retain else 0)
    rem_len = 2 + tlen + (2 if qos else 0) + (1 if version == 5 else 0) + len(payload)
    rl = _B1[rem_len] if rem_len < 128 else encode_remaining_length(rem_len)
    parts = [bytes((header,)), rl, _U16.pack(tlen), topic_b]
    if qos:
        parts.append(_U16.pack(packet_id))
    if version == 5:
        parts.append(NO_PROPS)
    if payload:
        parts.append(payload)
    return b"".join(parts)


def valid_publish_topic(topic: str) -> bool:
    """Not empty and no wildcard (central hub paths accept any topic matching this rule)."""
    return bool(topic) and "+" not in topic and "#" not in topic


def build_ack(kind: int, packet_id: int) -> bytes:
    """PUBACK / PUBREC / PUBREL / PUBCOMP with success (same bytes in 3.1.1 and 5)."""
    return _ACK_STRUCT.pack(kind | (0x02 if kind == PUBREL else 0), 2, packet_id)


def build_subscribe(packet_id: int, filters: list[tuple[str, int]], version: int = 4) -> bytes:
    parts = [_U16.pack(packet_id)]
    if version == 5:
        parts.append(NO_PROPS)
    for tf, qos in filters:
        if not tf:
            raise ValueError("empty topic filter")
        parts.append(mqtt_string(tf))
        parts.append(bytes((qos,)))
    return packet(SUBSCRIBE | 0x02, b"".join(parts))


def build_unsubscribe(packet_id: int, filters: list[str], version: int = 4) -> bytes:
    body = (_U16.pack(packet_id) + (NO_PROPS if version == 5 else b"")
            + b"".join(mqtt_string(f) for f in filters))
    return packet(UNSUBSCRIBE | 0x02, body)


def ack_codes(body: bytes, version: int = 4) -> list[int]:
    """Reason / return codes of a SUBACK or UNSUBACK body."""
    off = 2
    if version == 5:
        off = skip_props(body, off)
    return list(body[off:])


def ack_reason(body: bytes) -> int:
    """Reason code of a PUBACK/PUBREC/PUBREL/PUBCOMP body (0 when omitted)."""
    return body[2] if len(body) > 2 else 0


_FIXED_CONNACK_PROPS: dict[int, tuple[str, int]] = {
    **dict.fromkeys((0x24, 0x25, 0x28, 0x29, 0x2A), (">B", 1)),
    **dict.fromkeys((0x13, 0x21, 0x22), (">H", 2)),
    **dict.fromkeys((0x11, 0x27), (">I", 4)),
}
_UTF8_CONNACK_PROPS = frozenset({0x12, 0x15, 0x1A, 0x1C, 0x1F})


def _read_u16_slice(buf: bytes, idx: int) -> tuple[bytes, int] | None:
    if idx + 2 > len(buf):
        return None
    end = idx + 2 + _U16.unpack_from(buf, idx)[0]
    return (buf[idx + 2 : end], end) if end <= len(buf) else None


def parse_connack_props(body: bytes, version: int = 4) -> dict[int, Any]:
    """Decode MQTT 5 CONNACK properties safely; returns ``{prop_id: value}``."""
    if version != 5 or len(body) <= 2:
        return {}
    try:
        plen, off = decode_varint(body, 2)
    except MqttError:
        return {}
    props = body[off : min(len(body), off + plen)]
    out: dict[int, Any] = {}
    i = 0
    while i < len(props):
        pid = props[i]
        i += 1
        if pid in _FIXED_CONNACK_PROPS:
            fmt, width = _FIXED_CONNACK_PROPS[pid]
            if i + width > len(props):
                break
            out[pid] = struct.unpack_from(fmt, props, i)[0]
            i += width
        elif pid in _UTF8_CONNACK_PROPS or pid == 0x16:
            part = _read_u16_slice(props, i)
            if part is None:
                break
            raw, i = part
            out[pid] = raw.decode("utf-8", "replace") if pid in _UTF8_CONNACK_PROPS else raw
        elif pid == 0x26:  # User property: key + value UTF-8 pair
            key_part = _read_u16_slice(props, i)
            val_part = _read_u16_slice(props, key_part[1]) if key_part is not None else None
            if val_part is None:
                break
            i = val_part[1]
        else:
            break
    return out


class Publish(NamedTuple):
    topic: str
    payload: bytes
    qos: int
    retain: bool
    dup: bool
    packet_id: int | None


def parse_publish(header: int, body: bytes, version: int = 4) -> Publish:
    """Decode a PUBLISH; raises MqttError on a truncated packet."""
    blen = len(body)
    if blen < 2:
        raise MqttError("short PUBLISH")
    tlen = _U16.unpack_from(body, 0)[0]
    idx = 2 + tlen
    if blen < idx:
        raise MqttError("short PUBLISH topic")
    topic = body[2:idx].decode("utf-8", "replace")
    qos = (header >> 1) & 0x03
    if qos == 3:
        raise MqttError("bad PUBLISH QoS 3")
    pid = None
    if qos:
        if blen < idx + 2:
            raise MqttError("short PUBLISH id")
        pid = _U16.unpack_from(body, idx)[0]
        idx += 2
    if version == 5:
        if idx >= blen:
            raise MqttError("short properties")
        if body[idx] == 0:
            idx += 1
        else:
            idx = skip_props(body, idx)
    return Publish(topic, body[idx:], qos, bool(header & 1), bool(header & 8), pid)


async def read_packet(reader: asyncio.StreamReader,
                      max_size: int = MAX_PACKET) -> tuple[int, bytes]:
    """(header byte, body). The size is checked before the body is read."""
    buf = getattr(reader, "_buffer", None)
    if (
        type(buf) is bytearray
        and getattr(reader, "_exception", None) is None
        and not getattr(reader, "_paused", False)
    ):
        blen = len(buf)
        if blen >= 2:
            b = buf[1]
            if not (b & 0x80):
                length = b
                off = 2
            else:
                length = b & 0x7F
                mult = 128
                off = 2
                for _ in range(3):
                    if off >= blen:
                        off = -1
                        break
                    b = buf[off]
                    off += 1
                    length += (b & 0x7F) * mult
                    if not (b & 0x80):
                        break
                    mult *= 128
                else:
                    raise MqttError("malformed remaining length")
            if off > 0:
                if length > max_size:
                    raise MqttError("packet too large")
                end = off + length
                if blen >= end:
                    hdr = buf[0]
                    body = bytes(buf[off:end]) if length else b""
                    del buf[:end]
                    if not buf and buf.__sizeof__() > 65536:
                        reader._buffer = bytearray()  # type: ignore[attr-defined]
                    return hdr, body
    head = await reader.readexactly(2)       # header + first length byte in one read
    b = head[1]
    length = b & 0x7F
    if b & 0x80:
        mult = 128
        for _ in range(3):
            b = (await reader.readexactly(1))[0]
            length += (b & 0x7F) * mult
            if not b & 0x80:
                break
            mult *= 128
        else:
            raise MqttError("malformed remaining length")
    if length > max_size:
        raise MqttError("packet too large")
    body = await reader.readexactly(length) if length else b""
    buf = getattr(reader, "_buffer", None)
    if isinstance(buf, bytearray) and not buf and buf.__sizeof__() > 65536:
        reader._buffer = bytearray()  # type: ignore[attr-defined]
    return head[0], body


def topic_matches(flt: str, topic: str) -> bool:
    if flt == "#":
        return True
    if "+" not in flt and "#" not in flt:
        return flt == topic
    fp, tp = flt.split("/"), topic.split("/")
    for i, part in enumerate(fp):
        if part == "#":
            return True
        if i >= len(tp):
            return False
        if part != "+" and part != tp[i]:
            return False
    return len(fp) == len(tp)


def _alloc_free_pid(current: int, is_busy: Callable[[int], bool]) -> int:
    pid = current
    for _ in range(0xFFFF):
        pid = pid % 0xFFFF + 1
        if not is_busy(pid):
            return pid
    raise MqttError("no free packet id")


async def call_maybe_async(
    fn: Callable[..., Any],
    *args: Any,
    debug_only: bool = False,
    err_msg: str = "mqtt callback failed",
) -> None:
    """Call a hook that may be sync or async; log and swallow its errors."""
    try:
        r = fn(*args)
        if r is not None and inspect.isawaitable(r):
            await r
    except Exception:
        if debug_only:
            _LOG.debug(err_msg)
        else:
            _LOG.exception(err_msg)


# ---------------------------------------------------------------- session
MessageHandler = Callable[[Publish], Any]


def _cleanup_transport_fds(writer: asyncio.StreamWriter | None) -> None:
    """Detach registered reader/writer FDs if both socket FD and event loop are still open."""
    if writer is None:
        return
    sock = None
    with contextlib.suppress(Exception):
        sock = writer.get_extra_info("socket")
    if sock is None:
        return
    fileno_fn = getattr(sock, "fileno", None)
    if not callable(fileno_fn):
        return
    try:
        fd = fileno_fn()
    except (OSError, ValueError, AttributeError):
        return
    if not isinstance(fd, int) or fd < 0:
        return
    loop = getattr(writer, "_loop", None)
    if loop is None:
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
    if loop is None:
        return
    try:
        if loop.is_closed():
            return
        loop.remove_reader(fd)
        loop.remove_writer(fd)
    except (OSError, ValueError, RuntimeError):
        pass


class MqttSession:
    """One MQTT link.

    ``on_message(Publish)`` runs inside the reader. A plain function must not
    block; if it returns an awaitable, the reader awaits it before reading on.
    ``on_close(exc)`` is called once when the link drops by itself (not after
    :meth:`close`). Pings: every ``ping_tick`` seconds a PINGREQ is sent, or,
    with ``ping_idle`` set, only when nothing was sent or received for that
    long; with ``dead_after`` set, the link is closed when nothing was received
    for that long.
    """

    def __init__(self, client_id: str, *, keepalive: int = 30, version: int = 4,
                 clean: bool = True, will: Will | None = None,
                 on_message: MessageHandler | None = None,
                 on_close: Callable[[BaseException | None], Any] | None = None,
                 ack_timeout: float = 5.0, max_packet: int = MAX_PACKET,
                 ping_tick: float | None = None, ping_idle: float | None = None,
                 dead_after: float | None = None,
                 write_timeout: float = 5.0,
                 pid_alloc: Callable[[Callable[[int], bool]], int] | None = None,
                 on_ack: Callable[[int, int, bytes], bool] | None = None,
                 on_ping: Callable[[float], Any] | None = None,
                 name: str = "mqtt") -> None:
        if version not in (4, 5):
            raise ValueError("MQTT version must be 4 (3.1.1) or 5")
        self.client_id, self.keepalive, self.version = client_id, keepalive, version
        self.clean, self.will = clean, will
        self.on_message, self.on_close = on_message, on_close
        self.ack_timeout, self.max_packet = ack_timeout, max_packet
        self.write_timeout = max(0.1, float(write_timeout))
        self.ping_tick = (
            ping_tick if ping_tick is not None
            else (max(1.0, keepalive / 2) if keepalive > 0 else 0.0)
        )
        self.ping_idle = ping_idle
        if dead_after is not None:
            self.dead_after: float | None = dead_after
        elif keepalive > 0:
            self.dead_after = keepalive * 1.5
        else:
            self.dead_after = None
        self.name = name
        self._pid_alloc = pid_alloc
        self._on_ack = on_ack
        self._on_ping = on_ping
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._rx_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._pending: dict[tuple[int, int], asyncio.Future] = {}
        self._busy_pids: set[int] = set()
        self._ping_wait: asyncio.Future[float] | None = None
        self._rx_qos2: set[int] = set()
        self._next_id = 0
        self._closed = True
        self._wlock = asyncio.Lock()
        self.peer_cert: dict | None = None
        self.peer_cert_der: bytes | None = None
        self.close_reason: BaseException | None = None
        self.last_rx = 0.0
        self.last_tx = 0.0
        self.ping_rtt_ms: float | None = None
        self._ping_sent: float | None = None
        self._ping_busy = 0.0           # reader time spent in handlers while a ping is out
        self.receive_maximum: int = 65535
        self._pub_sem: asyncio.Semaphore | None = None

    # -- state
    @property
    def connected(self) -> bool:
        return not self._closed

    def pid_busy(self, pid: int) -> bool:
        return pid in self._busy_pids

    def next_pid(self) -> int:
        """A packet id not in flight. With ``pid_alloc`` the owner hands out ids, so one
        counter covers both its publishes and this session's subscribes (MQTT wants every
        in-flight id unique, whatever the packet type)."""
        if self._pid_alloc is not None:
            return self._pid_alloc(self.pid_busy)
        self._next_id = _alloc_free_pid(self._next_id, self.pid_busy)
        return self._next_id

    # -- open / close
    async def open(self, host: str, port: int, *, ssl: _ssl.SSLContext | None = None,
                   server_hostname: str | None = None, timeout: float = 5.0,
                   username: str | None = None, password: str | None = None,
                   expected_peer_sha256: str | Collection[str] | None = None) -> None:
        """Connect and wait for CONNACK.

        Link failures are raised as they come (OSError, TimeoutError, SSLError,
        IncompleteReadError); a refusal raises :class:`ConnectRefused`; a wrong
        first packet raises :class:`MqttError`. Nothing is left open on failure.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        self.peer_cert = None
        self.peer_cert_der = None

        try:
            async with asyncio.timeout_at(deadline):
                self.reader, self.writer = await asyncio.open_connection(
                    host, port, ssl=ssl, server_hostname=server_hostname if ssl else None,
                )
                configure_tcp_socket(self.writer)
                ssl_obj = self.writer.get_extra_info("ssl_object")
                if ssl_obj is not None:
                    self.peer_cert = ssl_obj.getpeercert()
                    self.peer_cert_der = ssl_obj.getpeercert(binary_form=True)
                    if expected_peer_sha256:
                        import hashlib

                        allowed = (
                            {expected_peer_sha256.lower()}
                            if isinstance(expected_peer_sha256, str)
                            else {p.lower() for p in expected_peer_sha256 if p}
                        )
                        actual = (
                            hashlib.sha256(self.peer_cert_der).hexdigest().lower()
                            if self.peer_cert_der
                            else ""
                        )
                        if not actual or actual not in allowed:
                            raise _ssl.SSLCertVerificationError(1, "pinned peer certificate fingerprint mismatch")
                self.writer.write(build_connect(self.client_id, self.keepalive, username, password,
                                                clean=self.clean, version=self.version, will=self.will))
                await self.writer.drain()
                self.last_tx = loop.time()
                hdr, body = await read_packet(self.reader, self.max_packet)
            if hdr & 0xF0 != CONNACK or len(body) < 2 or (self.version == 4 and len(body) != 2):
                raise MqttError(f"unexpected packet 0x{hdr:02x} instead of CONNACK")
            if body[1] != 0:
                raise ConnectRefused(body[1], self.version)
            props = parse_connack_props(body, self.version)
            rmax = props.get(0x21)
            rmax_val = (
                rmax if isinstance(rmax, int) and not isinstance(rmax, bool) and rmax > 0 else 65535
            )
            self.receive_maximum = rmax_val
            self._pub_sem = asyncio.Semaphore(rmax_val) if rmax_val < 65535 else None
        except BaseException:
            await self._teardown()
            raise
        self.last_rx = loop.time()
        self._closed = False
        self.close_reason = None
        self._rx_task = asyncio.create_task(self._rx_loop(), name=f"{self.name}-rx")
        if self.keepalive > 0 and self.ping_tick > 0:
            self._ping_task = asyncio.create_task(self._ping_loop(), name=f"{self.name}-ping")

    async def close(self, *, send_disconnect: bool = True) -> None:
        """Deliberate shutdown: DISCONNECT (best effort), then tear down. No on_close.
        A cancelled caller still gets the socket and tasks torn down."""
        await finish_cleanup(self._close(send_disconnect))

    async def _close(self, send_disconnect: bool) -> None:
        if not self._closed and send_disconnect:
            with contextlib.suppress(TimeoutError, MqttError):
                async with asyncio.timeout(1.0):
                    await self.send(_DISCONNECT_PKT)
        self._closed = True
        await self._teardown()

    async def _teardown(self) -> None:
        self._closed = True
        await cancel_tasks((self._ping_task, self._rx_task))
        self._ping_task = self._rx_task = None
        self._fail_pending(None)
        self._rx_qos2.clear()
        w, self.writer, self.reader = self.writer, None, None
        if w is not None:
            loop = getattr(w, "_loop", None)
            if loop is not None and getattr(loop, "is_closed", lambda: False)():
                with contextlib.suppress(Exception):
                    w.close()
                return
            await safe_close_writer(w, timeout=1.0)
            _cleanup_transport_fds(w)

    def _lost(self, exc: BaseException | None) -> None:
        """The link died under us: fail waiters, stop pinging, tell the owner once."""
        if self._closed:
            return
        self._closed = True
        self.close_reason = exc
        self._fail_pending(exc)
        me = asyncio.current_task()
        for t in (self._ping_task, self._rx_task):
            if t is not None and not t.done() and t is not me:
                t.cancel()
        w = self.writer
        if w is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - transport already gone
                w.close()
            _cleanup_transport_fds(w)
        if self.on_close is not None:
            try:
                self.on_close(exc)
            except Exception:
                _LOG.exception("mqtt close handler failed")

    def _fail_pending(self, exc: BaseException | None) -> None:
        why = type(exc).__name__ if exc else "closed"
        err = MqttError(f"connection lost: {why}")
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()
        self._busy_pids.clear()
        pw, self._ping_wait = self._ping_wait, None
        if pw is not None and not pw.done():
            pw.set_exception(err)

    # -- sending
    async def send(self, data: bytes, *, on_write: Callable[[], None] | None = None) -> None:
        """Write one packet. ``on_write`` runs inside the write lock, right before the bytes
        go out, so a timing taken there leaves out the wait for the lock."""
        if self._closed or self.writer is None:
            raise MqttError("not connected")
        async with self._wlock:
            try:
                if on_write is not None:
                    on_write()
                self.writer.write(data)
                async with asyncio.timeout(self.write_timeout):
                    await self.writer.drain()
            except (OSError, RuntimeError, TimeoutError) as exc:
                self._lost(exc)
                raise MqttError(f"send failed: {type(exc).__name__}") from exc
        self.last_tx = asyncio.get_running_loop().time()

    async def request(self, kind: int, pid: int, data: bytes,
                      timeout: float | None = None) -> bytes:
        """Send ``data`` and wait for the ack of type ``kind`` with ``pid``."""
        fut = asyncio.get_running_loop().create_future()
        self._pending[(kind, pid)] = fut
        self._busy_pids.add(pid)
        try:
            await self.send(data)
            async with asyncio.timeout(self.ack_timeout if timeout is None else timeout):
                return await fut
        except TimeoutError as exc:
            raise MqttError(f"ack timeout for packet {pid}") from exc
        finally:
            self._pending.pop((kind, pid), None)
            self._busy_pids.discard(pid)

    async def _publish_once(self, topic: str, payload: bytes, qos: int, retain: bool,
                            version: int, check_topic: bool) -> int:
        pid = self.next_pid()
        data = build_publish(topic, payload, qos, pid, retain, version=version,
                             check_topic=check_topic)
        if qos == 1:
            body = await self.request(PUBACK, pid, data)
            return ack_reason(body)
        body = await self.request(PUBREC, pid, data)
        rc = ack_reason(body)
        if rc < 0x80:
            await self.request(PUBCOMP, pid, build_ack(PUBREL, pid))
        return rc

    async def publish(self, topic: str, payload: bytes, qos: int = 0, *, retain: bool = False,
                      check_topic: bool = False) -> None:
        v = self.version
        if qos == 0:
            await self.send(build_publish(topic, payload, 0, 0, retain, version=v,
                                          check_topic=check_topic))
            return
        delays = (0.05, 0.15, 0.35)
        for attempt in range(len(delays) + 1):
            sem = self._pub_sem
            if sem is not None:
                async with sem:
                    rc = await self._publish_once(topic, payload, qos, retain, v, check_topic)
            else:
                rc = await self._publish_once(topic, payload, qos, retain, v, check_topic)
            if rc < 0x80:
                return
            if rc == RC_QUOTA_EXCEEDED and attempt < len(delays):
                await asyncio.sleep(delays[attempt])
                continue
            raise MqttError(f"publish refused rc=0x{rc:02x}", code=rc)

    async def subscribe(self, filters: list[tuple[str, int]],
                        timeout: float | None = None) -> list[int]:
        """Returns the granted codes (0x80 and above mean refused; caller decides)."""
        pid = self.next_pid()
        body = await self.request(SUBACK, pid, build_subscribe(pid, filters, self.version), timeout)
        return ack_codes(body, self.version)

    async def ping(self, timeout: float = 5.0) -> float:
        """Send an MQTT PINGREQ and return measured link RTT in milliseconds."""
        if self._closed or self.writer is None:
            raise MqttError("not connected")
        loop = asyncio.get_running_loop()
        if self._ping_wait is not None and not self._ping_wait.done():
            async with asyncio.timeout(timeout):
                return await asyncio.shield(self._ping_wait)
        fut: asyncio.Future[float] = loop.create_future()
        self._ping_wait = fut
        try:
            await self.send(_PINGREQ_PKT, on_write=self._stamp_ping)
            async with asyncio.timeout(timeout):
                return await fut
        finally:
            if self._ping_wait is fut:
                self._ping_wait = None

    async def unsubscribe(self, filters: list[str]) -> None:
        pid = self.next_pid()
        await self.request(UNSUBACK, pid, build_unsubscribe(pid, filters, self.version))

    # -- receiving
    async def _rx_loop(self) -> None:
        exc: BaseException | None = None
        reader = self.reader
        assert reader is not None
        loop = asyncio.get_running_loop()
        proc_start = loop.time()
        try:
            while True:
                ping_sent = self._ping_sent
                read_start = loop.time() if ping_sent is not None else 0.0
                hdr, body = await read_packet(reader, self.max_packet)
                self.last_rx = loop.time()
                if self._ping_sent is not None and ping_sent is not None:
                    # time this task spent in the previous packet's handlers after the ping
                    # went out: the reply could not be read before that was done
                    self._ping_busy += max(0.0, read_start - max(proc_start, self._ping_sent))
                proc_start = self.last_rx
                kind = hdr & 0xF0
                if kind == PUBLISH:
                    try:
                        msg = parse_publish(hdr, body, self.version)
                    except MqttError as e:
                        _LOG.debug("dropping malformed PUBLISH: %s", e)
                        continue
                    if msg.qos and not await self._ack_inbound(msg):
                        continue
                    if self.on_message is not None:
                        await call_maybe_async(
                            self.on_message, msg, err_msg="mqtt message handler failed"
                        )
                elif kind == PUBREL and len(body) >= 2:
                    pid = _U16.unpack_from(body, 0)[0]
                    self._rx_qos2.discard(pid)
                    await self.send(build_ack(PUBCOMP, pid))
                elif kind in (PUBACK, PUBREC, PUBCOMP, SUBACK, UNSUBACK) and len(body) >= 2:
                    pid = _U16.unpack_from(body, 0)[0]
                    if self._on_ack is not None and self._on_ack(kind, pid, body):
                        continue
                    fut = self._pending.get((kind, pid))
                    if fut is not None and not fut.done():
                        fut.set_result(body)
                elif kind == PINGRESP:
                    if self._ping_sent is not None:
                        rtt = max(0.0, (loop.time() - self._ping_sent - self._ping_busy) * 1000.0)
                        self.ping_rtt_ms = rtt if self.ping_rtt_ms is None else 0.7 * self.ping_rtt_ms + 0.3 * rtt
                        self._ping_sent = None
                        pw, self._ping_wait = self._ping_wait, None
                        if pw is not None and not pw.done():
                            pw.set_result(rtt)
                        if self._on_ping is not None:
                            await call_maybe_async(
                                self._on_ping, rtt, debug_only=True, err_msg="mqtt ping callback failed"
                            )
                    elif self._ping_wait is not None and not self._ping_wait.done():
                        pw, self._ping_wait = self._ping_wait, None
                        pw.set_result(self.ping_rtt_ms or 0.0)
                elif kind == DISCONNECT:
                    rc = body[0] if body else 0
                    auth = self.version == 5 and rc in AUTH_RC_5
                    raise MqttError(f"broker disconnect rc=0x{rc:02x}", auth=auth, code=rc)
                else:
                    _LOG.debug("ignoring mqtt packet 0x%02x", hdr)
        except asyncio.CancelledError:
            raise
        except (*LINK_ERRORS, MqttError) as e:
            exc = e
        self._lost(exc)

    async def _ack_inbound(self, msg: Publish) -> bool:
        """Acknowledge an inbound QoS 1/2 PUBLISH; False for a QoS 2 resend already delivered."""
        if msg.qos == 1:
            await self.send(build_ack(PUBACK, msg.packet_id))
            return True
        fresh = msg.packet_id not in self._rx_qos2   # a resend before PUBREL is a duplicate
        self._rx_qos2.add(msg.packet_id)
        await self.send(build_ack(PUBREC, msg.packet_id))
        return fresh

    def _stamp_ping(self) -> None:
        """Start the RTT clock for a PINGREQ as it is written (not while it waits for the
        write lock behind a large publish)."""
        self._ping_sent = asyncio.get_running_loop().time()
        self._ping_busy = 0.0

    async def _ping_loop(self) -> None:
        if self.keepalive <= 0 or self.ping_tick <= 0:
            return
        loop = asyncio.get_running_loop()
        try:
            while not self._closed:
                await asyncio.sleep(self.ping_tick)
                now = loop.time()
                if self.dead_after is not None and self.dead_after > 0 and now - self.last_rx > self.dead_after:
                    raise MqttError("keepalive timeout")
                idle = self.ping_idle
                if idle is None or now - self.last_tx >= idle or now - self.last_rx >= idle:
                    await self.send(_PINGREQ_PKT, on_write=self._stamp_ping)
        except asyncio.CancelledError:
            raise
        except (MqttError, OSError) as exc:
            self._lost(exc)


# ------------------------------------------------------- reconnecting client
Credentials = Callable[[], Awaitable[tuple[str | None, str | None]]]


class MqttClient:
    """Keeps one session up: connect, restore, wait for loss, back off, repeat.

    ``on_message(Publish)`` is called from the reader (see :class:`MqttSession`).
    ``ready_after_restore`` decides whether :attr:`connected` turns true before or
    after subscriptions are restored and QoS 1 publishes resent.
    """

    def __init__(self, host: str, port: int = 1883, *, client_id: str,
                 username: str | None = None, password: str | None = None,
                 credentials: Credentials | None = None,
                 ssl: _ssl.SSLContext | None = None, server_hostname: str | None = None,
                 keepalive: int = 60, clean_session: bool = True, will: Will | None = None,
                 on_message: MessageHandler | None = None,
                 on_connect: Callable[[], Any] | None = None,
                 on_disconnect: Callable[[BaseException | None], Any] | None = None,
                 on_auth_failed: Callable[[], Any] | None = None,
                 on_ping: Callable[[float], Any] | None = None,
                 reconnect: bool = True, backoff: Backoff | None = None,
                 connect_timeout: float = 10.0, ack_timeout: float = 10.0,
                 max_packet: int = MAX_PACKET, ready_after_restore: bool = False,
                 ping_tick: float | None = None, ping_idle: float | None = None,
                 dead_after: float | None = None, name: str = "mqtt",
                 version: int = 4, subscribe_chunk: int = 32,
                 stable_after: float = 15.0) -> None:
        self.host, self.port = host, port
        self.client_id = client_id
        self._username, self._password = username, password
        self._credentials = credentials
        self._ssl = ssl
        self._server_hostname = server_hostname
        self.keepalive = keepalive
        self.clean_session = clean_session
        self.will = will
        self.on_message = on_message
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.on_auth_failed = on_auth_failed
        self.on_ping = on_ping
        self.reconnect = reconnect
        self.backoff = backoff or Backoff(0.5, 60.0, jitter="equal")
        self.connect_timeout, self.ack_timeout = connect_timeout, ack_timeout
        self.max_packet = max_packet
        self.ready_after_restore = ready_after_restore
        self._ping = (ping_tick, ping_idle, dead_after)
        self.name = name
        self.version = version
        self.subscribe_chunk = max(1, int(subscribe_chunk))
        self.stable_after = max(0.0, float(stable_after))
        self.session: MqttSession | None = None
        self._connected = asyncio.Event()
        self._stopping = False
        self._run_task: asyncio.Task | None = None
        self._connect_task: asyncio.Task[None] | None = None
        self._pid = 0
        self._acks: dict[int, asyncio.Future] = {}        # QoS 1 publishes awaiting PUBACK
        self._inflight: dict[int, tuple[str, bytes, bool]] = {}
        self._subs: dict[str, int] = {}
        self.connects = 0
        self.reconnects = 0
        self.last_error: str = ""
        self.last_exception: BaseException | None = None

    @property
    def ssl(self) -> Any:
        return self._ssl

    @ssl.setter
    def ssl(self, value: Any) -> None:
        self._ssl = value

    # ---- state
    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def wait_connected(self, timeout: float | None = None) -> None:
        async with asyncio.timeout(timeout):
            await self._connected.wait()

    def set_credentials(self, username: str | None, password: str | None) -> None:
        self._username, self._password = username, password

    # ---- lifecycle
    async def start(self) -> None:
        """Start the connect/reconnect loop in the background."""
        if self._run_task and not self._run_task.done():
            return
        self._stopping = False
        self._run_task = asyncio.create_task(self._run(), name=f"{self.name}:{self.host}")

    async def stop(self) -> None:
        await finish_cleanup(self._stop())

    async def _stop(self) -> None:
        self._stopping = True
        s = self.session
        if s is not None:
            await s.close(send_disconnect=self.connected)
        self._connected.clear()
        await cancel_tasks((self._connect_task, self._run_task), exclude_current=False)
        self._connect_task = None
        self._run_task = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(MqttError("client stopped"))
        self._acks.clear()
        self._inflight.clear()

    # ---- operations
    def _next_pid(self, busy: Callable[[int], bool] | None = None) -> int:
        if busy is None and self.session is not None:
            busy = self.session.pid_busy
        self._pid = _alloc_free_pid(
            self._pid,
            lambda pid: pid in self._acks or pid in self._inflight or (busy is not None and busy(pid)),
        )
        return self._pid

    async def send(self, data: bytes) -> None:
        s = self.session
        if s is None or not s.connected:
            raise MqttError("not connected")
        await s.send(data)

    def add_subscription(self, topic: str, qos: int = 0) -> None:
        """Remember a filter; it is sent on every (re)connect."""
        self._subs[topic] = qos

    async def subscribe(self, topic: str, qos: int = 0) -> int | None:
        """Record the subscription (restored on reconnect). Returns the granted QoS
        when connected, or None if it will be sent on the next connect."""
        if qos not in (0, 1):
            raise ValueError("qos must be 0 or 1")
        self._subs[topic] = qos
        if not self.connected:
            return None
        res = await self.subscribe_many({topic: qos})
        return res[0]

    async def subscribe_many(self, subs: dict[str, int], timeout: float | None = None) -> list[int]:
        s = self.session
        if s is None:
            raise MqttError("not connected")
        items = list(subs.items())
        if not items:
            return []
        to = self.ack_timeout if timeout is None else timeout
        codes: list[int] = []
        for batch in chunked(items, self.subscribe_chunk):
            part = await s.subscribe(batch, to)
            codes.extend(part)
            if any(c == 0x80 for c in part):
                bad = [t for (t, _), c in zip(batch, part, strict=False) if c == 0x80]
                _LOG.warning("broker refused subscription: %s", ", ".join(bad))
        return codes

    async def unsubscribe(self, topic: str) -> None:
        await self.unsubscribe_many([topic])

    async def unsubscribe_many(self, topics: Iterable[str]) -> None:
        topic_list = [t for t in dict.fromkeys(topics) if t]
        for t in topic_list:
            self._subs.pop(t, None)
        if not topic_list or not self.connected or self.session is None:
            return
        for batch in chunked(topic_list, self.subscribe_chunk):
            await self.session.unsubscribe(batch)

    async def publish(self, topic: str, payload: bytes | str, qos: int = 0,
                      retain: bool = False, timeout: float | None = None) -> None:
        """QoS 0: fire and forget (raises if not connected).
        QoS 1: waits for PUBACK; if the link drops it is resent after reconnect."""
        data = payload.encode() if isinstance(payload, str) else bytes(payload)
        if qos == 0:
            if not self.connected:
                raise MqttError("not connected")
            await self.send(build_publish(topic, data, 0, 0, retain, version=self.version))
            return
        if qos != 1:
            raise ValueError("qos must be 0 or 1")
        pid = self._next_pid()
        self._inflight[pid] = (topic, data, retain)
        fut = asyncio.get_running_loop().create_future()
        self._acks[pid] = fut
        try:
            if self.connected:
                with contextlib.suppress(OSError, MqttError):  # resent on reconnect
                    await self.send(build_publish(topic, data, 1, pid, retain, version=self.version))
            async with asyncio.timeout(self.ack_timeout if timeout is None else timeout):
                await asyncio.shield(fut)
        finally:
            self._acks.pop(pid, None)
            self._inflight.pop(pid, None)

    # ---- internals
    def _on_ack(self, kind: int, pid: int, body: bytes) -> bool:
        if kind != PUBACK or pid not in self._inflight:
            return False
        self._inflight.pop(pid, None)
        fut = self._acks.get(pid)
        if fut is not None and not fut.done():
            fut.set_result(None)
        return True

    def _deliver(self, msg: Publish) -> Any:
        cb = self.on_message
        return cb(msg) if cb is not None else None

    def _new_session(self) -> MqttSession:
        tick, idle, dead = self._ping
        return MqttSession(
            self.client_id, keepalive=self.keepalive, version=self.version, clean=self.clean_session,
            will=self.will, on_message=self._deliver, on_ping=self.on_ping,
            ack_timeout=self.ack_timeout, max_packet=self.max_packet, ping_tick=tick,
            ping_idle=idle, dead_after=dead, pid_alloc=self._next_pid, on_ack=self._on_ack,
            name=self.name)

    async def _creds(self) -> tuple[str | None, str | None]:
        if self._credentials is not None:
            return await self._credentials()
        return self._username, self._password

    async def _connect_once(self) -> None:
        """Open a single MQTT session, coalescing concurrent connect/reconnect attempts."""
        if self._connect_task is not None and not self._connect_task.done():
            await asyncio.shield(self._connect_task)
            return
        task = asyncio.create_task(self._do_connect_once(), name=f"{self.name}-connect")
        self._connect_task = task
        try:
            await task
        finally:
            if self._connect_task is task:
                self._connect_task = None

    async def _do_connect_once(self) -> None:
        if self._stopping:
            raise MqttError("client stopping")
        if self.session is not None:
            if self.session.connected:
                return
            await self.session.close(send_disconnect=False)
            self.session = None
        user, pw = await self._creds()
        s = self._new_session()
        await s.open(self.host, self.port, ssl=self._ssl,
                     server_hostname=self._server_hostname or self.host,
                     timeout=self.connect_timeout, username=user, password=pw)
        if self._stopping:
            await s.close(send_disconnect=False)
            raise MqttError("client stopping")
        self.session = s

    async def _after_connect(self) -> None:
        """Restore subscriptions, then resend unacknowledged QoS 1 publishes with DUP."""
        if self._subs:
            await self.subscribe_many(dict(self._subs))
        for pid, (topic, data, retain) in sorted(self._inflight.items()):
            await self.send(build_publish(topic, data, 1, pid, retain, dup=True, version=self.version))

    async def _run(self) -> None:
        while not self._stopping:
            err: BaseException | None = None
            connect_err = False
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except ConnectRefused as e:
                err = e
                connect_err = True
                if e.auth_failed and self.on_auth_failed:
                    await call_maybe_async(self.on_auth_failed)
            except (*LINK_ERRORS, MqttError) as e:
                err = e
                connect_err = True
            except Exception as e:
                # Not a link error: a credentials provider, a hook or a library raised
                # something unexpected. The loop must outlive it, or the client stays down
                # for good with nothing retrying. Retry with the same backoff.
                _LOG.debug("mqtt %s:%s: unexpected %s while connecting; retrying",
                             self.host, self.port, type(e).__name__)
                err = e
                connect_err = True
            if err is None:
                err = await self._serve()
            if err is not None:
                self.last_exception = err
                self.last_error = type(err).__name__ + (
                    f": {err}" if isinstance(err, MqttError) else "")
                if connect_err and self.on_disconnect:
                    await call_maybe_async(self.on_disconnect, err)
            if self._stopping or not self.reconnect:
                break
            self.reconnects += 1
            delay = self.backoff.next()
            _LOG.debug("mqtt %s:%s reconnect in %.2fs (%s)", self.host, self.port, delay,
                       self.last_error)
            await asyncio.sleep(delay)

    async def _serve(self) -> BaseException | None:
        """Run one connected period; returns why it ended."""
        s = self.session
        assert s is not None
        loop = asyncio.get_running_loop()
        restore_ok = False
        connected_at: float | None = None
        self.connects += 1
        self.last_error = ""
        lost = loop.create_future()
        s.on_close = lambda exc: lost.done() or lost.set_result(exc)
        if not s.connected and not lost.done():
            lost.set_result(s.close_reason)
        err: BaseException | None = None
        try:
            if not self.ready_after_restore:
                self._connected.set()
            try:
                await self._after_connect()
            except Exception as e:  # link broke during restore; the reader notices too
                if self.ready_after_restore:
                    raise
                _LOG.debug("restore after connect failed: %s", type(e).__name__)
            else:
                restore_ok = True
                connected_at = loop.time()
            self._connected.set()
            if self.on_connect:
                await call_maybe_async(self.on_connect)
            err = await lost
        except asyncio.CancelledError:
            raise
        except (*LINK_ERRORS, MqttError) as e:
            err = e
        finally:
            self._connected.clear()
            if restore_ok and connected_at is not None and (loop.time() - connected_at) >= self.stable_after:
                self.backoff.reset()
            await s.close(send_disconnect=False)
            if self.session is s:
                self.session = None
        if isinstance(err, MqttError) and err.auth and self.on_auth_failed:
            await call_maybe_async(self.on_auth_failed)
        if self.on_disconnect and not self._stopping:
            await call_maybe_async(self.on_disconnect, err)
        return err
