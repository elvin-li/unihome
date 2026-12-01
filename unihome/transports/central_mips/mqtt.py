"""Minimal asyncio MQTT 3.1.1 client for the central hub's LAN broker.

Scope: CONNECT/CONNACK, SUBSCRIBE/SUBACK, UNSUBSCRIBE, PUBLISH QoS 0/1 both
ways (PUBACK sent and awaited), PINGREQ keepalive, DISCONNECT. No QoS 2, no
persistence, no reconnect (the transport owns reconnect policy).

Original code. Wire format follows the OASIS MQTT 3.1.1 standard.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import struct
from collections.abc import Callable

_LOG = logging.getLogger(__name__)

CONNECT, CONNACK, PUBLISH, PUBACK = 0x10, 0x20, 0x30, 0x40
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK = 0x80, 0x90, 0xA0, 0xB0
PINGREQ, PINGRESP, DISCONNECT = 0xC0, 0xD0, 0xE0

MAX_PACKET = 4 * 1024 * 1024  # a device list from a big home fits easily

MessageHandler = Callable[[str, bytes], None]


class MqttError(Exception):
    """Protocol or connection failure."""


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


def packet(header: int, body: bytes) -> bytes:
    return bytes((header,)) + encode_remaining_length(len(body)) + body


def build_connect(client_id: str, keepalive: int, username: str | None = None,
                  password: str | None = None, clean: bool = True) -> bytes:
    flags = 0x02 if clean else 0
    payload = _utf8(client_id)
    if username is not None:
        flags |= 0x80
        payload += _utf8(username)
        if password is not None:
            flags |= 0x40
            payload += _utf8(password)
    var = _utf8("MQTT") + bytes((4, flags)) + struct.pack(">H", keepalive)
    return packet(CONNECT, var + payload)


def build_publish(topic: str, payload: bytes, qos: int = 0, packet_id: int = 0,
                  retain: bool = False) -> bytes:
    if qos not in (0, 1):
        raise ValueError("only QoS 0/1 supported")
    if any(c in topic for c in "+#") or not topic:
        raise ValueError("invalid publish topic")
    header = PUBLISH | (qos << 1) | (1 if retain else 0)
    body = _utf8(topic) + (struct.pack(">H", packet_id) if qos else b"") + payload
    return packet(header, body)


def build_subscribe(packet_id: int, filters: list[tuple[str, int]]) -> bytes:
    body = struct.pack(">H", packet_id)
    for tf, qos in filters:
        if not tf:
            raise ValueError("empty topic filter")
        body += _utf8(tf) + bytes((qos,))
    return packet(SUBSCRIBE | 0x02, body)


def build_unsubscribe(packet_id: int, filters: list[str]) -> bytes:
    body = struct.pack(">H", packet_id) + b"".join(_utf8(f) for f in filters)
    return packet(UNSUBSCRIBE | 0x02, body)


def parse_publish(header: int, body: bytes) -> tuple[str, int, int, bytes]:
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
                 ack_timeout: float = 5.0) -> None:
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
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=ssl_ctx,
                                        server_hostname=host if ssl_ctx else None),
                timeout)
            ssl_obj = self._writer.get_extra_info("ssl_object")
            if ssl_obj is not None:
                self.peer_cert = ssl_obj.getpeercert()
            self._writer.write(build_connect(self.client_id, self.keepalive, username, password))
            await self._writer.drain()
            hdr, body = await asyncio.wait_for(read_packet(self._reader), timeout)
        except (OSError, asyncio.IncompleteReadError, ssl.SSLError, asyncio.TimeoutError) as exc:
            await self._abort()
            raise MqttError(f"connect failed: {type(exc).__name__}") from exc
        if hdr & 0xF0 != CONNACK or len(body) != 2:
            await self._abort()
            raise MqttError(f"unexpected packet 0x{hdr:02x} instead of CONNACK")
        if body[1] != 0:
            await self._abort()
            raise MqttError(f"CONNACK refused rc={body[1]}")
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
        if qos == 0:
            await self._send(build_publish(topic, payload))
            return
        pid = self._pid()
        await self._await_ack(PUBACK, pid, build_publish(topic, payload, qos, pid))

    async def subscribe(self, filters: list[tuple[str, int]]) -> list[int]:
        pid = self._pid()
        body = await self._await_ack(SUBACK, pid, build_subscribe(pid, filters))
        codes = list(body[2:])
        if any(c == 0x80 for c in codes):
            raise MqttError(f"subscribe refused: {codes}")
        return codes

    async def unsubscribe(self, filters: list[str]) -> None:
        pid = self._pid()
        await self._await_ack(UNSUBACK, pid, build_unsubscribe(pid, filters))

    async def _rx_loop(self) -> None:
        exc: BaseException | None = None
        assert self._reader is not None
        try:
            while True:
                hdr, body = await read_packet(self._reader)
                kind = hdr & 0xF0
                if kind == PUBLISH:
                    topic, qos, pid, payload = parse_publish(hdr, body)
                    if qos == 1:
                        await self._send(packet(PUBACK, struct.pack(">H", pid)))
                    if self.on_message is not None:
                        try:
                            self.on_message(topic, payload)
                        except Exception:
                            _LOG.exception("mqtt message handler failed")
                elif kind in (PUBACK, SUBACK, UNSUBACK) and len(body) >= 2:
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
