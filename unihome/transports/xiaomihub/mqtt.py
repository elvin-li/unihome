"""Minimal asyncio MQTT 3.1.1 client (QoS 0 publish, QoS 0 subscribe).

Only what the xiaomihub link needs. Inbound QoS 1 is acknowledged, inbound
QoS 2 is dropped (we never subscribe above QoS 0, so brokers do not send it).
"""
from __future__ import annotations

import asyncio
import logging
import ssl
import struct
import time
from collections.abc import Callable

_LOG = logging.getLogger(__name__)

MAX_PACKET = 256 * 1024
CONNACK_TEXT = {
    1: "unacceptable protocol version", 2: "identifier rejected",
    3: "server unavailable", 4: "bad username or password", 5: "not authorized",
}


class MqttError(Exception):
    def __init__(self, msg: str, *, code: int | None = None) -> None:
        super().__init__(msg)
        self.code = code


class AuthError(MqttError):
    """Broker refused the credentials (CONNACK 4 or 5)."""


def enc_varlen(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def enc_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


def build_connect(client_id: str, *, username: str = "", password: str = "", keepalive: int = 30) -> bytes:
    flags = 0x02
    payload = enc_str(client_id)
    if username:
        flags |= 0x80
        payload += enc_str(username)
        if password:
            flags |= 0x40
            pw = password.encode("utf-8")
            payload += struct.pack(">H", len(pw)) + pw
    body = b"\x00\x04MQTT\x04" + bytes([flags]) + struct.pack(">H", keepalive) + payload
    return b"\x10" + enc_varlen(len(body)) + body


def build_publish(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    body = enc_str(topic) + payload
    return bytes([0x31 if retain else 0x30]) + enc_varlen(len(body)) + body


def build_subscribe(pid: int, filters: list[str]) -> bytes:
    body = struct.pack(">H", pid) + b"".join(enc_str(f) + b"\x00" for f in filters)
    return b"\x82" + enc_varlen(len(body)) + body


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    first = (await reader.readexactly(1))[0]
    mult, n = 1, 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        n += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    else:
        raise MqttError("malformed remaining length")
    if n > MAX_PACKET:
        raise MqttError("packet too large")
    body = await reader.readexactly(n) if n else b""
    return first >> 4, first & 0x0F, body


def topic_matches(flt: str, topic: str) -> bool:
    f, t = flt.split("/"), topic.split("/")
    for i, seg in enumerate(f):
        if seg == "#":
            return True
        if i >= len(t) or (seg != "+" and seg != t[i]):
            return False
    return len(f) == len(t)


MessageHandler = Callable[[str, bytes, bool], None]


class MqttClient:
    def __init__(
        self, host: str, port: int, *, client_id: str, username: str = "", password: str = "",
        ssl_ctx: ssl.SSLContext | None = None, keepalive: int = 30,
        connect_timeout: float = 4.0, on_message: MessageHandler | None = None,
    ) -> None:
        self.host, self.port = host, port
        self._client_id, self._user, self._pw = client_id, username, password
        self._ssl, self._keepalive = ssl_ctx, keepalive
        self._connect_timeout = connect_timeout
        self.on_message = on_message
        self.closed = asyncio.Event()
        self.close_reason: BaseException | None = None
        self.ping_rtt_ms: float | None = None
        self._r: asyncio.StreamReader | None = None
        self._w: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []
        self._pid = 0
        self._subacks: dict[int, asyncio.Future] = {}
        self._ping_sent: float | None = None
        self._last_rx = time.monotonic()

    @property
    def is_open(self) -> bool:
        return self._w is not None and not self.closed.is_set()

    async def connect(self) -> None:
        try:
            self._r, self._w = await asyncio.wait_for(
                asyncio.open_connection(
                    self.host, self.port, ssl=self._ssl,
                    server_hostname=self.host.strip("[]") if self._ssl else None,
                ),
                self._connect_timeout,
            )
            self._w.write(build_connect(self._client_id, username=self._user,
                                        password=self._pw, keepalive=self._keepalive))
            await self._w.drain()
            ptype, _, body = await asyncio.wait_for(read_packet(self._r), self._connect_timeout)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ssl.SSLError) as exc:
            await self._shutdown(exc)
            raise MqttError(f"connect failed: {type(exc).__name__}") from exc
        if ptype != 2 or len(body) < 2:
            await self._shutdown(None)
            raise MqttError("no CONNACK")
        rc = body[1]
        if rc != 0:
            await self._shutdown(None)
            cls = AuthError if rc in (4, 5) else MqttError
            raise cls(f"CONNACK refused: {CONNACK_TEXT.get(rc, rc)}", code=rc)
        self._last_rx = time.monotonic()
        self._tasks = [asyncio.create_task(self._read_loop(), name="xhub-mqtt-rx"),
                       asyncio.create_task(self._ping_loop(), name="xhub-mqtt-ping")]

    async def subscribe(self, filters: list[str], timeout: float = 4.0) -> None:
        self._pid = self._pid % 0xFFFF + 1
        pid = self._pid
        fut = asyncio.get_running_loop().create_future()
        self._subacks[pid] = fut
        try:
            await self._send(build_subscribe(pid, filters))
            codes = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            raise MqttError("SUBACK timeout") from exc
        finally:
            self._subacks.pop(pid, None)
        if any(c & 0x80 for c in codes):
            raise MqttError("subscription refused by broker")

    async def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        if not topic or "+" in topic or "#" in topic or "\x00" in topic:
            raise ValueError("invalid publish topic")
        await self._send(build_publish(topic, payload, retain=retain))

    async def close(self) -> None:
        if self._w is not None and not self.closed.is_set():
            try:
                self._w.write(b"\xe0\x00")
                await asyncio.wait_for(self._w.drain(), 1.0)
            except (OSError, asyncio.TimeoutError):
                pass
        await self._shutdown(None)

    async def _send(self, data: bytes) -> None:
        if not self.is_open:
            raise MqttError("not connected")
        try:
            self._w.write(data)
            await self._w.drain()
        except (OSError, ConnectionError) as exc:
            await self._shutdown(exc)
            raise MqttError("send failed") from exc

    async def _shutdown(self, reason: BaseException | None) -> None:
        if self.close_reason is None:
            self.close_reason = reason
        self.closed.set()
        me = asyncio.current_task()
        for t in self._tasks:
            if t is not me:
                t.cancel()
        self._tasks = []
        for fut in self._subacks.values():
            if not fut.done():
                fut.set_exception(MqttError("connection closed"))
        w, self._w = self._w, None
        if w is not None:
            w.close()
            try:
                await asyncio.wait_for(w.wait_closed(), 1.0)
            except (OSError, asyncio.TimeoutError, ssl.SSLError):
                pass

    async def _read_loop(self) -> None:
        assert self._r is not None
        try:
            while True:
                ptype, flags, body = await read_packet(self._r)
                self._last_rx = time.monotonic()
                if ptype == 3:
                    self._on_publish(flags, body)
                elif ptype == 9 and len(body) >= 3:
                    fut = self._subacks.get(struct.unpack_from(">H", body)[0])
                    if fut and not fut.done():
                        fut.set_result(list(body[2:]))
                elif ptype == 13 and self._ping_sent is not None:
                    rtt = (time.monotonic() - self._ping_sent) * 1000
                    self.ping_rtt_ms = rtt if self.ping_rtt_ms is None else 0.7 * self.ping_rtt_ms + 0.3 * rtt
                    self._ping_sent = None
        except asyncio.CancelledError:
            raise
        except (OSError, asyncio.IncompleteReadError, MqttError, ssl.SSLError) as exc:
            await self._shutdown(exc)

    def _on_publish(self, flags: int, body: bytes) -> None:
        qos, retain = (flags >> 1) & 3, bool(flags & 1)
        if len(body) < 2:
            return
        tlen = struct.unpack_from(">H", body)[0]
        if 2 + tlen > len(body):
            return
        topic = body[2:2 + tlen].decode("utf-8", "replace")
        rest = body[2 + tlen:]
        if qos == 2:
            return
        if qos == 1:
            if len(rest) < 2:
                return
            if self._w is not None:
                self._w.write(b"\x40\x02" + rest[:2])
            rest = rest[2:]
        if self.on_message is not None:
            try:
                self.on_message(topic, rest, retain)
            except Exception:
                _LOG.exception("mqtt message handler failed")

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._keepalive / 2)
                if time.monotonic() - self._last_rx > self._keepalive * 1.5:
                    raise MqttError("keepalive timeout")
                self._ping_sent = time.monotonic()
                await self._send(b"\xc0\x00")
        except asyncio.CancelledError:
            raise
        except (MqttError, OSError) as exc:
            await self._shutdown(exc)
