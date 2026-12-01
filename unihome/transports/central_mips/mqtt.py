"""Minimal asyncio MQTT client (3.1.1 and 5.0) for the central hub's LAN broker.

Scope: CONNECT/CONNACK, SUBSCRIBE/SUBACK, UNSUBSCRIBE, PUBLISH QoS 0/1/2 both
ways (PUBACK / PUBREC-PUBREL-PUBCOMP sent and awaited), PINGREQ keepalive,
DISCONNECT. MQTT 5 is spoken with empty property sets; properties the broker
sends are skipped. No persistence, no reconnect (the transport owns that).

The central hub's broker is driven with MQTT 5, clean start, QoS 2 (see
docs/central-protocol.md). Original code; wire format follows the OASIS
MQTT 3.1.1 and 5.0 standards.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import struct
from collections.abc import Callable

_LOG = logging.getLogger(__name__)

CONNECT, CONNACK, PUBLISH, PUBACK = 0x10, 0x20, 0x30, 0x40
PUBREC, PUBREL, PUBCOMP = 0x50, 0x60, 0x70
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK = 0x80, 0x90, 0xA0, 0xB0
PINGREQ, PINGRESP, DISCONNECT = 0xC0, 0xD0, 0xE0

MAX_PACKET = 4 * 1024 * 1024  # a device list from a big home fits easily

MessageHandler = Callable[[str, bytes], None]


class MqttError(Exception):
    """Protocol or connection failure. ``auth`` is True when the broker refused our
    identity (TLS alert about our certificate, or CONNACK not-authorised)."""

    def __init__(self, msg: str = "", *, auth: bool = False) -> None:
        super().__init__(msg)
        self.auth = auth


# TLS alerts a server sends when it does not accept the client certificate
_AUTH_ALERTS = ("CERTIFICATE_EXPIRED", "BAD_CERTIFICATE", "UNKNOWN_CA", "CERTIFICATE_REVOKED",
                "CERTIFICATE_UNKNOWN", "UNSUPPORTED_CERTIFICATE", "CERTIFICATE_REQUIRED",
                "ACCESS_DENIED", "HANDSHAKE_FAILURE")
# CONNACK return / reason codes meaning "who you are is not accepted"
_AUTH_RC = {4: 4, 5: 5}            # 3.1.1: bad user/password, not authorised
_AUTH_RC5 = {0x84, 0x85, 0x86, 0x87, 0x8C}  # 5.0: client id invalid, bad auth, not authorised


def is_auth_tls_error(exc: BaseException) -> bool:
    if not isinstance(exc, ssl.SSLError):
        return False
    text = f"{getattr(exc, 'reason', '') or ''} {exc}".upper()
    return any(a in text for a in _AUTH_ALERTS)


def _utf8(s: str) -> bytes:
    raw = s.encode("utf-8")
    if len(raw) > 0xFFFF:
        raise ValueError("MQTT string too long")
    return struct.pack(">H", len(raw)) + raw


def encode_remaining_length(n: int) -> bytes:
    if n < 0 or n > 268_435_455:
        raise ValueError("remaining length out of range")
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def decode_varint(buf: bytes, off: int) -> tuple[int, int]:
    """(value, new offset) of an MQTT variable byte integer inside `buf`."""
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


NO_PROPS = b"\x00"


def packet(header: int, body: bytes) -> bytes:
    return bytes((header,)) + encode_remaining_length(len(body)) + body


def build_connect(client_id: str, keepalive: int, username: str | None = None,
                  password: str | None = None, clean: bool = True, version: int = 4) -> bytes:
    flags = 0x02 if clean else 0
    payload = _utf8(client_id)
    if username is not None:
        flags |= 0x80
        payload += _utf8(username)
        if password is not None:
            flags |= 0x40
            payload += _utf8(password)
    var = _utf8("MQTT") + bytes((version, flags)) + struct.pack(">H", keepalive)
    if version == 5:
        var += NO_PROPS
    return packet(CONNECT, var + payload)


def build_publish(topic: str, payload: bytes, qos: int = 0, packet_id: int = 0,
                  retain: bool = False, version: int = 4) -> bytes:
    if qos not in (0, 1, 2):
        raise ValueError("QoS must be 0, 1 or 2")
    if any(c in topic for c in "+#") or not topic:
        raise ValueError("invalid publish topic")
    header = PUBLISH | (qos << 1) | (1 if retain else 0)
    body = _utf8(topic) + (struct.pack(">H", packet_id) if qos else b"")
    if version == 5:
        body += NO_PROPS
    return packet(header, body + payload)


def build_ack(kind: int, packet_id: int) -> bytes:
    """PUBACK / PUBREC / PUBREL / PUBCOMP with success (same bytes in 3.1.1 and 5)."""
    return packet(kind | (0x02 if kind == PUBREL else 0), struct.pack(">H", packet_id))


def build_subscribe(packet_id: int, filters: list[tuple[str, int]], version: int = 4) -> bytes:
    body = struct.pack(">H", packet_id) + (NO_PROPS if version == 5 else b"")
    for tf, qos in filters:
        if not tf:
            raise ValueError("empty topic filter")
        body += _utf8(tf) + bytes((qos,))
    return packet(SUBSCRIBE | 0x02, body)


def build_unsubscribe(packet_id: int, filters: list[str], version: int = 4) -> bytes:
    body = (struct.pack(">H", packet_id) + (NO_PROPS if version == 5 else b"")
            + b"".join(_utf8(f) for f in filters))
    return packet(UNSUBSCRIBE | 0x02, body)


def ack_codes(kind: int, body: bytes, version: int = 4) -> list[int]:
    """Reason / return codes of a SUBACK or UNSUBACK body."""
    off = 2
    if version == 5:
        off = skip_props(body, off)
    return list(body[off:])


def ack_reason(body: bytes) -> int:
    """Reason code of a PUBACK/PUBREC/PUBREL/PUBCOMP body (0 when omitted)."""
    return body[2] if len(body) > 2 else 0


def parse_publish(header: int, body: bytes, version: int = 4) -> tuple[str, int, int, bytes]:
    """Return (topic, qos, packet_id, payload)."""
    if len(body) < 2:
        raise MqttError("short PUBLISH")
    tlen = struct.unpack(">H", body[:2])[0]
    idx = 2 + tlen
    if len(body) < idx:
        raise MqttError("short PUBLISH topic")
    topic = body[2:idx].decode("utf-8", "replace")
    qos = (header >> 1) & 0x03
    pid = 0
    if qos:
        if len(body) < idx + 2:
            raise MqttError("short PUBLISH id")
        pid = struct.unpack(">H", body[idx:idx + 2])[0]
        idx += 2
    if version == 5:
        idx = skip_props(body, idx)
    return topic, qos, pid, body[idx:]


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    first = await reader.readexactly(1)
    mult, length = 1, 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        length += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    else:
        raise MqttError("bad remaining length")
    if length > MAX_PACKET:
        raise MqttError("packet too large")
    body = await reader.readexactly(length) if length else b""
    return first[0], body


def topic_matches(flt: str, topic: str) -> bool:
    fp, tp = flt.split("/"), topic.split("/")
    for i, part in enumerate(fp):
        if part == "#":
            return True
        if i >= len(tp):
            return False
        if part != "+" and part != tp[i]:
            return False
    return len(fp) == len(tp)


class MqttClient:
    """One connection. `on_message(topic, payload)` is called synchronously
    from the reader task; `on_close(exc)` once when the link drops."""

    def __init__(self, client_id: str, *, keepalive: int = 30,
                 on_message: MessageHandler | None = None,
                 on_close: Callable[[BaseException | None], None] | None = None,
                 ack_timeout: float = 5.0, version: int = 4) -> None:
        if version not in (4, 5):
            raise ValueError("MQTT version must be 4 (3.1.1) or 5")
        self.version = version
        self.client_id = client_id
        self.keepalive = keepalive
        self.on_message = on_message
        self.on_close = on_close
        self.ack_timeout = ack_timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._rx_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._pending: dict[tuple[int, int], asyncio.Future] = {}
        self._rx_qos2: set[int] = set()  # inbound QoS 2 ids delivered, PUBREL not yet seen
        self._next_id = 0
        self._closed = True
        self._wlock = asyncio.Lock()
        self.peer_cert: dict | None = None

    @property
    def connected(self) -> bool:
        return not self._closed

    def _pid(self) -> int:
        for _ in range(0xFFFF):
            self._next_id = self._next_id % 0xFFFF + 1
            if not any(k[1] == self._next_id for k in self._pending):
                return self._next_id
        raise MqttError("no free packet id")

    async def connect(self, host: str, port: int, *, ssl_ctx: ssl.SSLContext | None,
                      timeout: float = 5.0, username: str | None = None,
                      password: str | None = None) -> None:
        tls_up = False
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=ssl_ctx,
                                        server_hostname=host if ssl_ctx else None),
                timeout)
            tls_up = ssl_ctx is not None
            ssl_obj = self._writer.get_extra_info("ssl_object")
            if ssl_obj is not None:
                self.peer_cert = ssl_obj.getpeercert()
            self._writer.write(build_connect(self.client_id, self.keepalive, username, password,
                                             version=self.version))
            await self._writer.drain()
            hdr, body = await asyncio.wait_for(read_packet(self._reader), timeout)
        except (OSError, asyncio.IncompleteReadError, ssl.SSLError, asyncio.TimeoutError) as exc:
            await self._abort()
            # TLS 1.3 servers check the client cert after the handshake: a refused cert then
            # shows up as an alert on the first read or as the link closing before CONNACK.
            auth = is_auth_tls_error(exc) or (
                ssl_ctx is not None and tls_up and isinstance(exc, asyncio.IncompleteReadError))
            raise MqttError(f"connect failed: {type(exc).__name__}{' (certificate refused)' if auth else ''}",
                            auth=auth) from exc
        if hdr & 0xF0 != CONNACK or len(body) < 2 or (self.version == 4 and len(body) != 2):
            await self._abort()
            raise MqttError(f"unexpected packet 0x{hdr:02x} instead of CONNACK")
        if body[1] != 0:
            await self._abort()
            auth = body[1] in (_AUTH_RC5 if self.version == 5 else _AUTH_RC)
            raise MqttError(f"CONNACK refused rc={body[1]}", auth=auth)
        self._closed = False
        self._rx_task = asyncio.create_task(self._rx_loop(), name="mips-mqtt-rx")
        if self.keepalive:
            self._ping_task = asyncio.create_task(self._ping_loop(), name="mips-mqtt-ping")

    async def _send(self, data: bytes) -> None:
        if self._closed or self._writer is None:
            raise MqttError("not connected")
        async with self._wlock:
            try:
                self._writer.write(data)
                await self._writer.drain()
            except (OSError, RuntimeError) as exc:
                raise MqttError(f"send failed: {type(exc).__name__}") from exc

    async def _await_ack(self, kind: int, pid: int, data: bytes):
        fut = asyncio.get_running_loop().create_future()
        self._pending[(kind, pid)] = fut
        try:
            await self._send(data)
            return await asyncio.wait_for(fut, self.ack_timeout)
        except asyncio.TimeoutError as exc:
            raise MqttError(f"ack timeout for packet {pid}") from exc
        finally:
            self._pending.pop((kind, pid), None)

    async def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        v = self.version
        if qos == 0:
            await self._send(build_publish(topic, payload, version=v))
            return
        pid = self._pid()
        if qos == 1:
            body = await self._await_ack(PUBACK, pid, build_publish(topic, payload, 1, pid, version=v))
            if ack_reason(body) >= 0x80:
                raise MqttError(f"publish refused rc=0x{ack_reason(body):02x}")
            return
        body = await self._await_ack(PUBREC, pid, build_publish(topic, payload, 2, pid, version=v))
        if ack_reason(body) >= 0x80:
            raise MqttError(f"publish refused rc=0x{ack_reason(body):02x}")
        await self._await_ack(PUBCOMP, pid, build_ack(PUBREL, pid))

    async def subscribe(self, filters: list[tuple[str, int]]) -> list[int]:
        pid = self._pid()
        body = await self._await_ack(SUBACK, pid, build_subscribe(pid, filters, self.version))
        codes = ack_codes(SUBACK, body, self.version)
        if any(c >= 0x80 for c in codes):
            raise MqttError(f"subscribe refused: {codes}")
        return codes

    async def unsubscribe(self, filters: list[str]) -> None:
        pid = self._pid()
        await self._await_ack(UNSUBACK, pid, build_unsubscribe(pid, filters, self.version))

    async def _rx_loop(self) -> None:
        exc: BaseException | None = None
        assert self._reader is not None
        try:
            while True:
                hdr, body = await read_packet(self._reader)
                kind = hdr & 0xF0
                if kind == PUBLISH:
                    topic, qos, pid, payload = parse_publish(hdr, body, self.version)
                    deliver = True
                    if qos == 1:
                        await self._send(build_ack(PUBACK, pid))
                    elif qos == 2:
                        # deliver once per id; a resend before PUBREL is a duplicate
                        deliver = pid not in self._rx_qos2
                        self._rx_qos2.add(pid)
                        await self._send(build_ack(PUBREC, pid))
                    if deliver and self.on_message is not None:
                        try:
                            self.on_message(topic, payload)
                        except Exception:
                            _LOG.exception("mqtt message handler failed")
                elif kind == PUBREL and len(body) >= 2:
                    pid = struct.unpack(">H", body[:2])[0]
                    self._rx_qos2.discard(pid)
                    await self._send(build_ack(PUBCOMP, pid))
                elif kind == DISCONNECT:
                    raise MqttError(f"broker disconnect rc=0x{body[0] if body else 0:02x}")
                elif kind in (PUBACK, PUBREC, PUBCOMP, SUBACK, UNSUBACK) and len(body) >= 2:
                    pid = struct.unpack(">H", body[:2])[0]
                    fut = self._pending.get((kind, pid))
                    if fut is not None and not fut.done():
                        fut.set_result(body)
                elif kind == PINGRESP:
                    pass
                else:
                    _LOG.debug("ignoring mqtt packet 0x%02x", hdr)
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, OSError, MqttError, ssl.SSLError) as e:
            exc = e
        finally:
            if not self._closed:
                self._closed = True
                self._fail_pending(exc)
                if self._ping_task:
                    self._ping_task.cancel()
                if self.on_close is not None:
                    try:
                        self.on_close(exc)
                    except Exception:
                        _LOG.exception("mqtt close handler failed")

    async def _ping_loop(self) -> None:
        interval = max(1.0, self.keepalive * 0.5)
        try:
            while not self._closed:
                await asyncio.sleep(interval)
                await self._send(bytes((PINGREQ, 0)))
        except (MqttError, asyncio.CancelledError):
            pass

    def _fail_pending(self, exc: BaseException | None) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(MqttError(f"connection lost: {type(exc).__name__ if exc else 'closed'}"))
        self._pending.clear()

    async def disconnect(self) -> None:
        if not self._closed:
            try:
                await self._send(bytes((DISCONNECT, 0)))
            except MqttError:
                pass
        self._closed = True
        await self._abort()

    async def _abort(self) -> None:
        self._closed = True
        for t in (self._ping_task, self._rx_task):
            if t is not None and not t.done() and t is not asyncio.current_task():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._fail_pending(None)
        if self._writer is not None:
            try:
                self._writer.close()
                await asyncio.wait_for(self._writer.wait_closed(), 1.0)
            except (OSError, asyncio.TimeoutError, ssl.SSLError, RuntimeError):
                pass
        self._writer = self._reader = None
