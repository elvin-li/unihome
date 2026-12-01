"""A tiny async MQTT 3.1.1 client over ``asyncio`` streams (QoS 0 only).

The rooted gateways run an internal mosquitto on 127.0.0.1:1883 with no auth;
all we need is CONNECT, SUBSCRIBE, PUBLISH and receiving PUBLISH. No third-party
MQTT library is an allowed dependency, so this implements just that subset.

Only the pieces the bridge uses are here: QoS 0, clean session, no retained
message replay handling beyond delivering whatever the broker sends. The bridge
depends on the :class:`MqttClient` Protocol, so tests inject a fake and never
open a socket.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

_LOG = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes], Awaitable[None] | None]

# control packet types (high nibble)
_CONNECT = 0x10
_CONNACK = 0x20
_PUBLISH = 0x30
_SUBSCRIBE = 0x80
_SUBACK = 0x90
_PINGREQ = 0xC0
_PINGRESP = 0xD0
_DISCONNECT = 0xE0

MAX_PACKET = 1 << 20  # 1 MiB: far above any gateway message, bounds buffering


class MqttProtocolError(ConnectionError):
    """Malformed or oversized packet from the broker; the connection is dropped."""


@runtime_checkable
class MqttClient(Protocol):
    """What :class:`~.mqtt_bridge.MqttBridge` needs from an MQTT connection."""

    def on_message(self, handler: MessageHandler) -> None: ...

    async def connect(self) -> None: ...

    async def subscribe(self, topics: list[str]) -> None: ...

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None: ...

    async def disconnect(self) -> None: ...

    # Optional: ``on_close(cb)`` registers a no-arg callback fired once when the
    # connection is lost (not on a deliberate ``disconnect``). The bridge uses it
    # via ``getattr`` so simple fakes need not implement it.


def _encode_remaining_length(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        if n > 0:
            b |= 0x80
        out.append(b)
        if n == 0:
            break
    return bytes(out)


def _encode_string(s: str) -> bytes:
    data = s.encode("utf-8")
    return len(data).to_bytes(2, "big") + data


class AsyncMqttClient:
    """Minimal real MQTT client. One reader task dispatches PUBLISH packets."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        *,
        client_id: str = "unihome-gwroot",
        username: str | None = None,
        password: str | None = None,
        keepalive: int = 30,
    ) -> None:
        self.host = host
        self.port = port
        self.client_id = client_id
        self._username = username
        self._password = password
        self.keepalive = keepalive
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._handler: MessageHandler | None = None
        self._read_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._pid = 0
        self._lock = asyncio.Lock()
        self._close_cb: Callable[[], None] | None = None
        self._closing = False

    def on_message(self, handler: MessageHandler) -> None:
        self._handler = handler

    def on_close(self, cb: Callable[[], None]) -> None:
        """Call ``cb`` once when the broker connection is lost."""
        self._close_cb = cb

    async def connect(self) -> None:
        self._closing = False
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        payload = _encode_string(self.client_id)
        flags = 0x02  # clean session
        if self._username is not None:
            flags |= 0x80
            payload += _encode_string(self._username)
        if self._password is not None:
            flags |= 0x40
            payload += _encode_string(self._password)
        var = _encode_string("MQTT") + bytes((0x04, flags)) + self.keepalive.to_bytes(2, "big")
        await self._send(_CONNECT, var + payload)
        pkt_type, data = await self._read_packet()
        if pkt_type != _CONNACK or len(data) < 2 or data[1] != 0x00:
            raise ConnectionError(f"MQTT CONNECT refused (rc={data[1] if len(data) > 1 else '?'})")
        self._read_task = asyncio.create_task(self._reader_loop())
        if self.keepalive:
            self._ping_task = asyncio.create_task(self._ping_loop())
        _LOG.info("MQTT connected to %s:%s", self.host, self.port)

    async def subscribe(self, topics: list[str]) -> None:
        self._pid = (self._pid + 1) % 0xFFFF or 1
        body = self._pid.to_bytes(2, "big")
        for t in topics:
            body += _encode_string(t) + bytes((0x00,))  # QoS 0
        await self._send(_SUBSCRIBE | 0x02, body)

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        if qos != 0:
            raise ValueError("only QoS 0 is supported")
        body = _encode_string(topic) + payload
        await self._send(_PUBLISH, body)

    async def disconnect(self) -> None:
        self._closing = True
        for task in (self._ping_task, self._read_task):
            if task:
                task.cancel()
        if self._writer is not None:
            try:
                await self._send(_DISCONNECT, b"")
            except Exception:  # pragma: no cover
                pass
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:  # pragma: no cover
                pass
        self._reader = self._writer = None

    # -- internals ---------------------------------------------------------
    async def _send(self, header: int, body: bytes) -> None:
        assert self._writer is not None
        async with self._lock:
            self._writer.write(bytes((header,)) + _encode_remaining_length(len(body)) + body)
            await self._writer.drain()

    async def _read_exact(self, n: int) -> bytes:
        assert self._reader is not None
        data = await self._reader.readexactly(n)
        return data

    async def _read_remaining_length(self) -> int:
        mult = 1
        value = 0
        for _ in range(4):  # MQTT allows at most 4 length bytes
            b = (await self._read_exact(1))[0]
            value += (b & 0x7F) * mult
            if not (b & 0x80):
                return value
            mult *= 128
        raise MqttProtocolError("malformed remaining length")

    async def _read_packet(self) -> tuple[int, bytes]:
        head = (await self._read_exact(1))[0]
        length = await self._read_remaining_length()
        if length > MAX_PACKET:
            raise MqttProtocolError("packet too large")
        body = await self._read_exact(length) if length else b""
        return head, body

    async def _reader_loop(self) -> None:
        try:
            while True:
                head, body = await self._read_packet()
                ptype = head & 0xF0
                if ptype == _PUBLISH:
                    await self._dispatch_publish(head, body)
                elif ptype in (_SUBACK, _PINGRESP, _CONNACK):
                    continue
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, ConnectionError):
            _LOG.warning("MQTT reader loop ended: connection closed")
        except Exception:  # pragma: no cover
            _LOG.exception("MQTT reader loop crashed")
        self._lost()

    def _lost(self) -> None:
        """Tear down after an unexpected close and tell the owner once."""
        if self._closing:
            return
        self._closing = True
        if self._ping_task is not None:
            self._ping_task.cancel()
            self._ping_task = None
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:  # pragma: no cover
                pass
        self._reader = self._writer = None
        cb = self._close_cb
        if cb is not None:
            try:
                cb()
            except Exception:  # pragma: no cover
                _LOG.exception("MQTT on_close callback failed")

    async def _dispatch_publish(self, head: int, body: bytes) -> None:
        qos = (head & 0x06) >> 1
        if len(body) < 2:
            return
        tlen = int.from_bytes(body[:2], "big")
        if 2 + tlen > len(body):
            return  # truncated topic: drop the packet
        topic = body[2 : 2 + tlen].decode("utf-8", "replace")
        offset = 2 + tlen
        if qos > 0:
            offset += 2  # skip packet id (we never ack; broker should use QoS 0)
        payload = body[offset:]
        if self._handler is not None:
            res = self._handler(topic, payload)
            if asyncio.iscoroutine(res):
                await res

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(max(self.keepalive - 5, 5))
                await self._send(_PINGREQ, b"")
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover
            _LOG.debug("MQTT ping loop ended")
