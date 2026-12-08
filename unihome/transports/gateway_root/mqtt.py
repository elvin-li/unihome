"""MQTT to the rooted gateway's internal broker, on :mod:`unihome.net.mqtt`.

The rooted gateways run an internal mosquitto on 127.0.0.1:1883 with no auth;
the bridge needs CONNECT, SUBSCRIBE, PUBLISH (QoS 0) and incoming PUBLISH. The
bridge depends on the :class:`MqttClient` Protocol, so tests inject a fake and
never open a socket. :class:`AsyncMqttClient` is the real one.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from unihome.net import mqtt as _n

_LOG = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes], Awaitable[None] | None]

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


_encode_remaining_length = _n.encode_remaining_length
_encode_string = _n.mqtt_string


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """(header byte, body), size-capped; a bad packet raises MqttProtocolError."""
    try:
        return await _n.read_packet(reader, MAX_PACKET)
    except _n.MqttError as exc:
        raise MqttProtocolError(str(exc)) from exc


class AsyncMqttClient:
    """Real MQTT client for the gateway broker (QoS 0, clean session)."""

    __slots__ = (
        "_close_cb",
        "_handler",
        "_password",
        "_ping_cb",
        "_s",
        "_username",
        "connect_timeout",
        "host",
        "port",
    )

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        *,
        client_id: str = "unihome-gwroot",
        username: str | None = None,
        password: str | None = None,
        keepalive: int = 30,
        connect_timeout: float = 10.0,
        on_ping: Callable[[float], Any] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self._username = username
        self._password = password
        self.connect_timeout = connect_timeout
        self._handler: MessageHandler | None = None
        self._close_cb: Callable[[], None] | None = None
        self._ping_cb = on_ping
        self._s = _n.MqttSession(
            client_id, keepalive=keepalive, on_message=self._deliver, on_close=self._lost,
            on_ping=self._handle_ping, max_packet=MAX_PACKET,
            ping_tick=max(keepalive - 5, 5),
            dead_after=keepalive * 1.5 if keepalive > 0 else None,
            name="gwroot-mqtt")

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
    def ping_rtt_ms(self) -> float | None:
        """Latest measured MQTT PINGREQ -> PINGRESP RTT in milliseconds."""
        return self._s.ping_rtt_ms

    def on_message(self, handler: MessageHandler) -> None:
        self._handler = handler

    def on_close(self, cb: Callable[[], None]) -> None:
        """Call ``cb`` once when the broker connection is lost."""
        self._close_cb = cb

    def on_ping(self, cb: Callable[[float], Any]) -> None:
        """Register a callback invoked with each measured broker ping RTT (ms)."""
        self._ping_cb = cb

    async def ping(self, timeout: float = 5.0) -> float:
        """Send one MQTT PINGREQ and return the measured RTT (ms)."""
        return await self._s.ping(timeout)

    async def connect(self) -> None:
        # MQTT 3.1.1 allows a password only together with a username
        try:
            await self._s.open(self.host, self.port, timeout=self.connect_timeout,
                               username=self._username, password=self._password)
        except _n.ConnectRefused as exc:
            raise ConnectionError(f"MQTT CONNECT refused (rc={exc.rc})") from None
        except _n.MqttError as exc:
            raise MqttProtocolError(str(exc)) from exc
        _LOG.info("MQTT connected to %s:%s", self.host, self.port)

    async def subscribe(self, topics: list[str]) -> None:
        await self._s.subscribe([(t, 0) for t in topics])

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        if qos != 0:
            raise ValueError("only QoS 0 is supported")
        await self._s.publish(topic, payload, 0)

    async def disconnect(self) -> None:
        await self._s.close()

    # -- internals ---------------------------------------------------------
    def _deliver(self, msg: _n.Publish) -> Awaitable[None] | None:
        if self._handler is None:
            return None
        return self._handler(msg.topic, msg.payload)

    def _handle_ping(self, rtt_ms: float) -> None:
        cb = self._ping_cb
        if cb is not None:
            try:
                cb(rtt_ms)
            except Exception:  # pragma: no cover
                _LOG.exception("MQTT on_ping callback failed")

    def _lost(self, exc: BaseException | None) -> None:
        _LOG.warning("MQTT reader loop ended: %s", type(exc).__name__ if exc else "connection closed")
        cb = self._close_cb
        if cb is not None:
            try:
                cb()
            except Exception:  # pragma: no cover
                _LOG.exception("MQTT on_close callback failed")
