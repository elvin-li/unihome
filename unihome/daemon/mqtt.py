"""Minimal asyncio MQTT 3.1.1 client (no third-party dependency).

Scope: what the bridge needs. CONNECT (auth, TLS, will), PUBLISH QoS 0/1 with
retain, SUBSCRIBE QoS 0/1 with wildcards, keepalive PINGs, automatic reconnect
with backoff and re-subscription. QoS 2 is not supported.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import ssl
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

_LOG = logging.getLogger(__name__)

CONNECT, CONNACK, PUBLISH, PUBACK = 1, 2, 3, 4
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK = 8, 9, 10, 11
PINGREQ, PINGRESP, DISCONNECT = 12, 13, 14

MAX_PACKET = 1 << 20  # refuse anything above 1 MiB


class MqttError(Exception):
    pass


@dataclass(slots=True)
class Message:
    topic: str
    payload: bytes
    retain: bool = False
    qos: int = 0

    @property
    def text(self) -> str:
        return self.payload.decode("utf-8", "replace")


MessageHandler = Callable[[Message], None | Awaitable[None]]


# ---- wire helpers ---------------------------------------------------------

def encode_len(n: int) -> bytes:
    if not 0 <= n < 268_435_456:
        raise MqttError("packet too large")
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def enc_str(s: str | bytes) -> bytes:
    b = s.encode("utf-8") if isinstance(s, str) else s
    if len(b) > 65535:
        raise MqttError("string too long")
    return struct.pack("!H", len(b)) + b


def packet(ptype: int, flags: int, body: bytes) -> bytes:
    return bytes([(ptype << 4) | flags]) + encode_len(len(body)) + body


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    first = (await reader.readexactly(1))[0]
    mult, length = 1, 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        length += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    else:
        raise MqttError("malformed remaining length")
    if length > MAX_PACKET:
        raise MqttError("packet too large")
    body = await reader.readexactly(length) if length else b""
    return first >> 4, first & 0x0F, body


def parse_publish(flags: int, body: bytes) -> tuple[Message, int | None]:
    (tlen,) = struct.unpack_from("!H", body, 0)
    topic = body[2:2 + tlen].decode("utf-8", "replace")
    pos = 2 + tlen
    qos = (flags >> 1) & 3
    pid = None
    if qos:
        (pid,) = struct.unpack_from("!H", body, pos)
        pos += 2
    return Message(topic, body[pos:], bool(flags & 1), qos), pid


def topic_matches(filt: str, topic: str) -> bool:
    f, t = filt.split("/"), topic.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return True
        if i >= len(t):
            return False
        if part != "+" and part != t[i]:
            return False
    return len(f) == len(t)


# ---- client ---------------------------------------------------------------

class MqttClient:
    def __init__(
        self,
        host: str,
        port: int = 1883,
        *,
        client_id: str = "",
        username: str | None = None,
        password: str | None = None,
        keepalive: int = 30,
        tls: bool = False,
        tls_insecure: bool = False,
        ca_file: str | None = None,
        will_topic: str | None = None,
        will_payload: bytes = b"",
        will_retain: bool = True,
        on_connect: Callable[[], Awaitable[None]] | None = None,
        reconnect_min: float = 1.0,
        reconnect_max: float = 30.0,
    ) -> None:
        self.host, self.port = host, port
        self.client_id = client_id or "unihome"
        self._user, self._pw = username, password
        self.keepalive = keepalive
        self._tls, self._tls_insecure, self._ca = tls, tls_insecure, ca_file
        self._will = (will_topic, will_payload, will_retain)
        self._on_connect = on_connect
        self._rmin, self._rmax = reconnect_min, reconnect_max
        self._handlers: dict[str, list[MessageHandler]] = {}
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._ids = itertools.cycle(range(1, 65536))
        self._acks: dict[int, asyncio.Future[bytes]] = {}
        self._connected = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._write_lock = asyncio.Lock()
        self.reconnects = 0
        self._tasks: set[asyncio.Task] = set()

    # public API
    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def start(self, timeout: float = 10.0) -> None:
        """Start the connection loop and wait for the first successful connect."""
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="mqtt-client")
        try:
            await asyncio.wait_for(self._connected.wait(), timeout)
        except asyncio.TimeoutError:
            _LOG.warning("MQTT not connected after %.0fs; will keep retrying", timeout)

    async def stop(self) -> None:
        """Clean shutdown. A clean DISCONNECT suppresses the will, so callers publish
        their own offline status first."""
        self._stopping = True
        if self._writer is not None:
            with contextlib.suppress(Exception):
                await self._send(packet(DISCONNECT, 0, b""))
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._close()

    def subscribe_handler(self, topic_filter: str, handler: MessageHandler) -> None:
        """Register a handler; the filter is sent to the broker on every (re)connect."""
        self._handlers.setdefault(topic_filter, []).append(handler)

    async def subscribe(self, topic_filter: str, handler: MessageHandler | None = None, qos: int = 0) -> None:
        if handler is not None:
            self.subscribe_handler(topic_filter, handler)
        if self.connected:
            await self._subscribe([topic_filter], qos)

    async def publish(self, topic: str, payload: str | bytes = b"", *, qos: int = 0,
                      retain: bool = False, timeout: float = 5.0) -> bool:
        """Publish. Returns False (never raises) when disconnected or unacknowledged."""
        if not self.connected:
            return False
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        body = enc_str(topic)
        pid = 0
        fut: asyncio.Future[bytes] | None = None
        if qos:
            pid = next(self._ids)
            body += struct.pack("!H", pid)
            fut = asyncio.get_running_loop().create_future()
            self._acks[pid] = fut
        pkt = packet(PUBLISH, (qos << 1) | int(retain), body + data)
        try:
            await self._send(pkt)
            if fut is not None:
                await asyncio.wait_for(fut, timeout)
            return True
        except (OSError, asyncio.TimeoutError, MqttError):
            return False
        finally:
            self._acks.pop(pid, None)

    async def publish_many(self, items: list[tuple[str, str | bytes]], *, retain: bool = False) -> bool:
        """Publish several QoS 0 messages with one write and one drain (perf H4).

        Returns False (never raises) when disconnected or the write failed; then
        none of them can be assumed delivered.
        """
        if not self.connected:
            return False
        if not items:
            return True
        flags = int(retain)
        parts = []
        for topic, payload in items:
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
            parts.append(packet(PUBLISH, flags, enc_str(topic) + data))
        try:
            await self._send(b"".join(parts))
            return True
        except (OSError, MqttError):
            return False

    # internals
    async def _send(self, data: bytes) -> None:
        w = self._writer
        if w is None:
            raise MqttError("not connected")
        async with self._write_lock:
            w.write(data)
            await w.drain()

    def _close(self) -> None:
        self._connected.clear()
        w, self._writer, self._reader = self._writer, None, None
        if w is not None:
            with contextlib.suppress(Exception):
                w.close()
        for fut in self._acks.values():
            if not fut.done():
                fut.cancel()
        self._acks.clear()

    def _ssl(self) -> ssl.SSLContext | None:
        if not self._tls:
            return None
        ctx = ssl.create_default_context(cafile=self._ca)
        if self._tls_insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _connect_packet(self) -> bytes:
        flags = 0x02  # clean session
        body = enc_str("MQTT") + bytes([4])
        payload = enc_str(self.client_id)
        wt, wp, wr = self._will
        if wt:
            flags |= 0x04 | (0x20 if wr else 0)
            payload += enc_str(wt) + enc_str(wp)
        if self._user is not None:
            flags |= 0x80
            payload += enc_str(self._user)
            if self._pw is not None:
                flags |= 0x40
                payload += enc_str(self._pw)
        body += bytes([flags]) + struct.pack("!H", self.keepalive) + payload
        return packet(CONNECT, 0, body)

    async def _run(self) -> None:
        delay = self._rmin
        while not self._stopping:
            try:
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port, ssl=self._ssl()), 10)
                await self._send(self._connect_packet())
                ptype, _, body = await asyncio.wait_for(read_packet(self._reader), 10)
                if ptype != CONNACK or len(body) < 2 or body[1] != 0:
                    code = body[1] if len(body) > 1 else -1
                    raise MqttError(f"CONNACK refused (code {code})")
                delay = self._rmin
                _LOG.info("MQTT connected to %s:%s", self.host, self.port)
                ping = asyncio.create_task(self._pinger())
                reader_task = asyncio.create_task(self._read_loop())
                try:
                    if self._handlers:
                        await self._subscribe(list(self._handlers), 0)
                    self._connected.set()  # only once subscriptions are active
                    if self._on_connect:
                        await self._on_connect()
                    await reader_task
                finally:
                    ping.cancel()
                    reader_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await reader_task
            except asyncio.CancelledError:
                raise
            except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError, MqttError, ssl.SSLError) as exc:
                if not self._stopping:
                    _LOG.warning("MQTT connection lost: %s", exc or type(exc).__name__)
            finally:
                self._close()
            if self._stopping:
                break
            self.reconnects += 1
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._rmax)

    async def _pinger(self) -> None:
        while True:
            await asyncio.sleep(self.keepalive / 2)
            with contextlib.suppress(Exception):
                await self._send(packet(PINGREQ, 0, b""))

    async def _subscribe(self, filters: list[str], qos: int) -> None:
        pid = next(self._ids)
        body = struct.pack("!H", pid) + b"".join(enc_str(f) + bytes([qos]) for f in filters)
        fut = asyncio.get_running_loop().create_future()
        self._acks[pid] = fut
        try:
            await self._send(packet(SUBSCRIBE, 2, body))
            await asyncio.wait_for(fut, 5)
        except asyncio.TimeoutError:
            raise MqttError("SUBACK timeout") from None
        finally:
            self._acks.pop(pid, None)

    async def _read_loop(self) -> None:
        assert self._reader is not None
        while True:
            ptype, flags, body = await read_packet(self._reader)
            if ptype == PUBLISH:
                msg, pid = parse_publish(flags, body)
                if pid is not None:
                    await self._send(packet(PUBACK, 0, struct.pack("!H", pid)))
                self._dispatch(msg)
            elif ptype in (PUBACK, SUBACK, UNSUBACK) and len(body) >= 2:
                (pid,) = struct.unpack_from("!H", body, 0)
                fut = self._acks.get(pid)
                if fut and not fut.done():
                    fut.set_result(body[2:])
            elif ptype == PINGRESP:
                pass

    def _dispatch(self, msg: Message) -> None:
        for filt, handlers in tuple(self._handlers.items()):
            if topic_matches(filt, msg.topic):
                for h in handlers:
                    try:
                        res = h(msg)
                        if asyncio.iscoroutine(res):
                            t = asyncio.get_running_loop().create_task(self._guard(res))
                            self._tasks.add(t)
                            t.add_done_callback(self._tasks.discard)
                    except Exception:
                        _LOG.exception("MQTT handler failed for %s", msg.topic)

    @staticmethod
    async def _guard(coro: Awaitable[None]) -> None:
        try:
            await coro
        except Exception:
            _LOG.exception("MQTT async handler failed")
