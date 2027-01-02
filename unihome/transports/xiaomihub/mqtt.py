"""xiaomihub link MQTT: one :class:`unihome.net.mqtt.MqttSession` with the link's API.

QoS 0 publish and subscribe; inbound QoS 1 and 2 are acknowledged by the
shared session. ``closed`` is set and ``close_reason`` kept when the link ends,
so the transport can wait on it and reconnect.
"""
from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable

from unihome.net import mqtt as _n
from unihome.net.mqtt import CONNACK_REASONS as CONNACK_TEXT
from unihome.net.mqtt import LINK_ERRORS, MqttError, topic_matches

MAX_PACKET = 256 * 1024

__all__ = [
    "CONNACK_TEXT",
    "LINK_ERRORS",
    "MAX_PACKET",
    "AuthError",
    "MessageHandler",
    "MqttClient",
    "MqttError",
    "build_connect",
    "build_publish",
    "build_subscribe",
    "enc_str",
    "enc_varlen",
    "read_packet",
    "topic_matches",
]


class AuthError(MqttError):
    """Broker refused the credentials (CONNACK 4 or 5)."""


enc_varlen = _n.encode_remaining_length
enc_str = _n.mqtt_string


def build_connect(client_id: str, *, username: str = "", password: str = "", keepalive: int = 30) -> bytes:
    """Empty username means anonymous; a password is only sent with a username."""
    return _n.build_connect(client_id, keepalive, username or None,
                            (password or None) if username else None)


def build_publish(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    return _n.build_publish(topic, payload, 0, 0, retain)


def build_subscribe(pid: int, filters: list[str]) -> bytes:
    return _n.build_subscribe(pid, [(f, 0) for f in filters])


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    hdr, body = await _n.read_packet(reader, MAX_PACKET)
    return hdr >> 4, hdr & 0x0F, body


MessageHandler = Callable[[str, bytes, bool], None]


class MqttClient:
    __slots__ = (
        "_connect_timeout",
        "_pw",
        "_s",
        "_ssl",
        "_user",
        "close_reason",
        "closed",
        "host",
        "on_message",
        "port",
    )

    def __init__(
        self, host: str, port: int, *, client_id: str, username: str = "", password: str = "",
        ssl_ctx: ssl.SSLContext | None = None, keepalive: int = 30,
        connect_timeout: float = 4.0, on_message: MessageHandler | None = None,
        on_ping: Callable[[float], None] | None = None,
    ) -> None:
        self.host, self.port = host, port
        self._user, self._pw = username, password
        self._ssl = ssl_ctx
        self._connect_timeout = connect_timeout
        self.on_message = on_message
        self.closed = asyncio.Event()
        self.close_reason: BaseException | None = None
        self._s = _n.MqttSession(
            client_id, keepalive=keepalive, on_message=self._deliver, on_close=self._ended,
            on_ping=on_ping, ack_timeout=4.0, max_packet=MAX_PACKET, ping_tick=keepalive / 2,
            ping_idle=keepalive * 0.75, dead_after=keepalive * 1.5, name="xhub-mqtt")

    @property
    def is_open(self) -> bool:
        return self._s.connected and not self.closed.is_set()

    @property
    def ping_rtt_ms(self) -> float | None:
        return self._s.ping_rtt_ms

    def _ended(self, reason: BaseException | None) -> None:
        if self.close_reason is None:
            self.close_reason = reason
        self.closed.set()

    def _deliver(self, msg: _n.Publish) -> None:
        if self.on_message is not None:
            self.on_message(msg.topic, msg.payload, msg.retain)

    async def connect(self) -> None:
        user = self._user or None
        pw = (self._pw or None) if user else None
        host = self.host.strip("[]")
        try:
            await self._s.open(host, self.port, ssl=self._ssl,
                               server_hostname=host,
                               timeout=self._connect_timeout, username=user, password=pw)
        except _n.ConnectRefused as exc:
            self._ended(None)
            cls = AuthError if exc.rc in (4, 5) else MqttError
            raise cls(f"CONNACK refused: {CONNACK_TEXT.get(exc.rc, exc.rc)}", code=exc.rc) from None
        except MqttError:
            self._ended(None)
            raise MqttError("no CONNACK") from None
        except LINK_ERRORS as exc:
            self._ended(exc)
            raise MqttError(f"connect failed: {type(exc).__name__}") from exc

    async def subscribe(self, filters: list[str], timeout: float = 4.0) -> None:
        try:
            codes = await self._s.subscribe([(f, 0) for f in filters], timeout)
        except MqttError as exc:
            if "ack timeout" in str(exc):
                raise MqttError("SUBACK timeout") from exc
            raise
        if any(c & 0x80 for c in codes):
            raise MqttError("subscription refused by broker")

    async def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        if not _n.valid_publish_topic(topic) or "\x00" in topic:
            raise ValueError("invalid publish topic")
        if not self.is_open:
            raise MqttError("not connected")
        await self._s.publish(topic, payload, 0, retain=retain)

    async def close(self) -> None:
        try:
            await self._s.close()
        finally:
            self._ended(None)
