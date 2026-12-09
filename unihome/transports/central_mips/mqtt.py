"""MQTT for the central hub's LAN broker, on top of :mod:`unihome.net.mqtt`.

The central hub's broker is driven with MQTT 5, clean start, QoS 2 (see
docs/central-protocol.md). This module keeps the names the central transport
and its tests use; the codec and the link live in the shared module. No
reconnect here: the transport owns that.
"""
from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable
from typing import Any

from unihome.net import mqtt as _n
from unihome.net.mqtt import (  # noqa: F401  (re-exported for the transport and tests)
    CONNACK, CONNECT, DISCONNECT, LINK_ERRORS, NO_PROPS, PINGREQ, PINGRESP, PUBACK, PUBCOMP,
    PUBLISH, PUBREC, PUBREL, SUBACK, SUBSCRIBE, UNSUBACK, UNSUBSCRIBE, MqttError, ack_reason,
    build_ack, build_subscribe, build_unsubscribe, decode_varint, encode_remaining_length,
    is_auth_tls_error, packet, skip_props, topic_matches,
)

MAX_PACKET = 4 * 1024 * 1024  # a device list from a big home fits easily

MessageHandler = Callable[[str, bytes], None]


def build_connect(client_id: str, keepalive: int, username: str | None = None,
                  password: str | None = None, clean: bool = True, version: int = 4) -> bytes:
    return _n.build_connect(client_id, keepalive, username, password, clean=clean, version=version)


def build_publish(topic: str, payload: bytes, qos: int = 0, packet_id: int = 0,
                  retain: bool = False, version: int = 4) -> bytes:
    return _n.build_publish(topic, payload, qos, packet_id, retain, version=version, check_topic=True)


def ack_codes(kind: int, body: bytes, version: int = 4) -> list[int]:
    """Reason / return codes of a SUBACK or UNSUBACK body."""
    return _n.ack_codes(body, version)


def parse_publish(header: int, body: bytes, version: int = 4) -> tuple[str, int, int, bytes]:
    """Return (topic, qos, packet_id, payload); packet_id is 0 for QoS 0."""
    m = _n.parse_publish(header, body, version)
    return m.topic, m.qos, m.packet_id or 0, m.payload


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    return await _n.read_packet(reader, MAX_PACKET)


class MqttClient:
    """One connection. ``on_message(topic, payload)`` is called synchronously
    from the reader task; ``on_close(exc)`` once when the link drops."""

    def __init__(self, client_id: str, *, keepalive: int = 30,
                 on_message: MessageHandler | None = None,
                 on_close: Callable[[BaseException | None], None] | None = None,
                 on_ping: Callable[[float], None] | None = None,
                 ping_tick: float | None = None,
                 ack_timeout: float = 5.0, version: int = 4) -> None:
        self.on_message = on_message
        self._s = _n.MqttSession(
            client_id, keepalive=keepalive, version=version, on_message=self._deliver,
            on_close=lambda exc: self.on_close(exc) if self.on_close else None,
            on_ping=on_ping, ping_tick=ping_tick,
            dead_after=keepalive * 1.5 if keepalive > 0 else None,
            ack_timeout=ack_timeout, max_packet=MAX_PACKET, name="mips-mqtt")
        self.on_close = on_close

    @property
    def version(self) -> int:
        return self._s.version

    @property
    def client_id(self) -> str:
        return self._s.client_id

    @property
    def keepalive(self) -> int:
        return self._s.keepalive

    @property
    def connected(self) -> bool:
        return self._s.connected

    @property
    def peer_cert(self) -> dict | None:
        return self._s.peer_cert

    @property
    def peer_cert_der(self) -> bytes | None:
        return self._s.peer_cert_der

    @property
    def ping_rtt_ms(self) -> float | None:
        return self._s.ping_rtt_ms

    @property
    def receive_maximum(self) -> int:
        return self._s.receive_maximum

    async def ping(self, timeout: float = 5.0) -> float:
        return await self._s.ping(timeout)

    def _deliver(self, msg: _n.Publish) -> None:
        if self.on_message is not None:
            self.on_message(msg.topic, msg.payload)

    async def connect(self, host: str, port: int, *, ssl_ctx: ssl.SSLContext | None,
                      timeout: float = 5.0, username: str | None = None,
                      password: str | None = None,
                      expected_peer_sha256: Any = None) -> None:
        try:
            await self._s.open(host, port, ssl=ssl_ctx, server_hostname=host, timeout=timeout,
                               username=username, password=password,
                               expected_peer_sha256=expected_peer_sha256)
        except _n.ConnectRefused as exc:
            raise MqttError(f"CONNACK refused rc={exc.rc}", auth=exc.auth, code=exc.rc) from None
        except MqttError:
            raise
        except (*LINK_ERRORS, RuntimeError) as exc:
            # TLS 1.3 servers check the client cert after the handshake: a refused cert then
            # shows up as an alert on the first read or as the link closing before CONNACK.
            tls_up = ssl_ctx is not None and (self._s.peer_cert is not None or self._s.peer_cert_der is not None)
            # the hub may close with a TCP reset instead of a clean EOF after its alert
            closed = isinstance(exc, (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError))
            auth = is_auth_tls_error(exc) or (tls_up and closed)
            raise MqttError(f"connect failed: {type(exc).__name__}{' (certificate refused)' if auth else ''}",
                            auth=auth) from exc

    async def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        await self._s.publish(topic, payload, qos, check_topic=True)

    async def subscribe(self, filters: list[tuple[str, int]]) -> list[int]:
        codes = await self._s.subscribe(filters)
        if any(c >= 0x80 for c in codes):
            raise MqttError(f"subscribe refused: {codes}")
        return codes

    async def unsubscribe(self, filters: list[str]) -> None:
        await self._s.unsubscribe(filters)

    async def disconnect(self) -> None:
        await self._s.close()
