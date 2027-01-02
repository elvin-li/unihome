"""Daemon MQTT client: :class:`unihome.net.mqtt.MqttClient` with the bridge's API.

What the bridge needs: CONNECT (auth, TLS, will), PUBLISH QoS 0/1 with retain,
SUBSCRIBE with wildcards and per-filter handlers, keepalive PINGs, automatic
reconnect with backoff and re-subscription. ``publish`` never raises; it
returns False when the message could not be sent or was not acknowledged.
"""
from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from unihome.net import mqtt as _n
from unihome.net.backoff import Backoff
from unihome.net.mqtt import MqttError as MqttError, topic_matches as topic_matches

# packet types as the type nibble (the fake broker in tests speaks this form), re-exported
from unihome.net.mqtt_nibble import (  # noqa: F401
    CONNACK, CONNECT, DISCONNECT, MAX_PACKET, PINGREQ, PINGRESP, PUBACK, PUBLISH, SUBACK, SUBSCRIBE,
    UNSUBACK, UNSUBSCRIBE, packet, read_packet,
)

_LOG = logging.getLogger(__name__)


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

encode_len = _n.encode_remaining_length
enc_str = _n.mqtt_string


def parse_publish(flags: int, body: bytes) -> tuple[Message, int | None]:
    m = _n.parse_publish(PUBLISH << 4 | flags, body)
    return Message(m.topic, m.payload, m.retain, m.qos), m.packet_id


class MqttClient(_n.MqttClient):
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
        will = _n.Will(will_topic, will_payload, will_retain) if will_topic else None
        super().__init__(
            host, port, client_id=client_id or "unihome", username=username, password=password,
            keepalive=keepalive, will=will, on_connect=on_connect,
            backoff=Backoff(reconnect_min, reconnect_max), connect_timeout=10.0, ack_timeout=5.0,
            max_packet=MAX_PACKET, ready_after_restore=True, ping_tick=keepalive / 2,
            name="mqtt-client")
        self._tls, self._tls_insecure, self._ca = tls, tls_insecure, ca_file
        self._cached_ssl: ssl.SSLContext | None = None
        self._handlers: dict[str, list[MessageHandler]] = {}
        self._exact_handlers: dict[str, list[MessageHandler]] = {}
        self._wild_handlers: list[tuple[str, list[MessageHandler]]] = []
        self._wild_tuple: tuple[tuple[str, list[MessageHandler]], ...] = ()
        self._tasks: set[asyncio.Task] = set()

    # ---- lifecycle
    async def start(self, timeout: float = 10.0) -> None:
        """Start the connection loop and wait for the first successful connect."""
        await super().start()
        try:
            await self.wait_connected(timeout)
        except TimeoutError:
            _LOG.warning("MQTT not connected after %.0fs; will keep retrying", timeout)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        """Clean shutdown. A clean DISCONNECT suppresses the will, so callers publish
        their own offline status first."""
        try:
            await super().stop()
        finally:
            pending = [t for t in self._tasks if not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            self._tasks.clear()

    # ---- subscriptions
    def subscribe_handler(self, topic_filter: str, handler: MessageHandler) -> None:
        """Register a handler; the filter is sent to the broker on every (re)connect."""
        lst = self._handlers.get(topic_filter)
        if lst is None:
            lst = self._handlers[topic_filter] = []
            if "+" in topic_filter or "#" in topic_filter:
                self._wild_handlers.append((topic_filter, lst))
                self._wild_tuple = tuple(self._wild_handlers)
            else:
                self._exact_handlers[topic_filter] = lst
        if handler not in lst:
            lst.append(handler)
        self.add_subscription(topic_filter, 0)

    async def subscribe(self, topic_filter: str, handler: MessageHandler | None = None,
                        qos: int = 0) -> None:
        if handler is not None:
            self.subscribe_handler(topic_filter, handler)
        if self.connected:
            await self.subscribe_many({topic_filter: qos})

    # ---- publishing
    async def publish(self, topic: str, payload: str | bytes = b"", *, qos: int = 0,
                      retain: bool = False, timeout: float = 5.0) -> bool:
        """Publish. Returns False (never raises) when disconnected or unacknowledged."""
        if not self.connected:
            return False
        try:
            if qos:
                await super().publish(topic, payload, 1, retain, timeout=timeout)
            else:
                data = payload.encode("utf-8") if isinstance(payload, str) else payload
                await self._send(_n.build_publish(topic, data, 0, 0, retain))
            return True
        except (TimeoutError, OSError, MqttError):
            return False

    async def publish_many(self, items: list[tuple[str, str | bytes]], *, retain: bool = False) -> bool:
        """Publish several QoS 0 messages with one write and one drain.

        Returns False (never raises) when disconnected or the write failed; then
        none of them can be assumed delivered.
        """
        if not self.connected:
            return False
        if not items:
            return True
        parts = []
        for topic, payload in items:
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
            parts.append(_n.build_publish(topic, data, 0, 0, retain))
        try:
            await self._send(b"".join(parts))
            return True
        except (OSError, MqttError):
            return False

    # ---- internals
    async def _send(self, data: bytes) -> None:
        await self.send(data)

    def _make_ssl(self) -> ssl.SSLContext | None:
        if not self._tls:
            return None
        ctx = ssl.create_default_context(cafile=self._ca)
        if self._tls_insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def _connect_once(self) -> None:
        if self._tls and self._cached_ssl is None:
            self._cached_ssl = await asyncio.to_thread(self._make_ssl)
        self._ssl = self._cached_ssl if self._tls else None
        await super()._connect_once()
        _LOG.info("MQTT connected to %s:%s", self.host, self.port)

    def _on_task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def _invoke_handler(self, handler: MessageHandler, msg: Message) -> None:
        res = None
        guard = None
        try:
            res = handler(msg)
            if asyncio.iscoroutine(res):
                guard = self._guard(res)
                t = asyncio.get_running_loop().create_task(guard)
                res = None
                guard = None
                self._tasks.add(t)
                t.add_done_callback(self._on_task_done)
        except Exception:
            if asyncio.iscoroutine(guard):
                guard.close()
            if asyncio.iscoroutine(res):
                res.close()
            _LOG.exception("MQTT handler failed for %s", msg.topic)

    def _deliver(self, m: _n.Publish) -> None:
        msg = Message(m.topic, m.payload, m.retain, m.qos)
        exact = self._exact_handlers.get(m.topic)
        if exact:
            for h in tuple(exact):
                self._invoke_handler(h, msg)
        for filt, handlers in self._wild_tuple:
            if topic_matches(filt, m.topic):
                for h in tuple(handlers):
                    self._invoke_handler(h, msg)

    @staticmethod
    async def _guard(coro: Awaitable[None]) -> None:
        try:
            await coro
        except Exception:
            _LOG.exception("MQTT async handler failed")
