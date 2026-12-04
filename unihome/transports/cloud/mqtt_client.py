"""Cloud MQTT client: :class:`unihome.net.mqtt.MqttClient` with the cloud defaults.

* TCP or TLS (pass an ``ssl.SSLContext``)
* QoS 0 and 1 publish/subscribe; inbound QoS 2 is acknowledged and delivered once
* keepalive with PINGREQ and a dead-link timeout (1.5 x keepalive)
* automatic reconnect with exponential backoff and equal jitter; subscriptions
  are restored and unacknowledged QoS 1 publishes are resent with DUP set
* credentials may come from an async provider, called before every connect,
  so a refreshed access token is picked up on reconnect

``on_message(topic, payload, qos, retain)`` may be a plain function (called in
the reader, must not block) or a coroutine function (run as its own task).
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import random
import ssl as _ssl
from collections.abc import Callable
from typing import Any

from unihome.net import mqtt as _n
from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_tasks
from unihome.net.mqtt import (  # noqa: F401  (re-exported)
    CONNACK_REASONS, ConnectRefused, Credentials, MqttError, mqtt_string as _str, topic_matches,
)

# packet types as the type nibble (the fake broker in tests speaks this form), re-exported;
# MAX_PACKET is the 1 MiB cap on one broker packet (cloud pushes are small)
from unihome.net.mqtt_nibble import (  # noqa: F401
    CONNACK, CONNECT, DISCONNECT, MAX_PACKET, PINGREQ, PINGRESP, PUBACK, PUBCOMP, PUBLISH, PUBREC,
    PUBREL, SUBACK, SUBSCRIBE, UNSUBACK, UNSUBSCRIBE, packet, read_packet,
)

_LOG = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes, int, bool], Any]

_varint = _n.encode_remaining_length


def encode_connect(client_id: str, username: str | None, password: str | None,
                   keepalive: int, clean: bool, *, version: int = 4) -> bytes:
    return _n.build_connect(client_id, keepalive, username, password, clean=clean, version=version)


def encode_publish(topic: str, payload: bytes, qos: int, retain: bool, pid: int | None,
                   dup: bool = False, *, version: int = 4) -> bytes:
    # a QoS 1/2 publish without an id is a caller error (struct.error), as it always was
    return _n.build_publish(topic, payload, qos, pid if qos else 0, retain, dup=dup, version=version)


def decode_publish(flags: int, body: bytes, version: int = 4) -> tuple[str, bytes, int, bool, bool, int | None]:
    """Return (topic, payload, qos, retain, dup, packet_id)."""
    m = _n.parse_publish(PUBLISH << 4 | flags, body, version=version)
    return m.topic, m.payload, m.qos, m.retain, m.dup, m.packet_id


class MqttClient(_n.MqttClient):
    def __init__(
        self,
        host: str,
        port: int = 1883,
        *,
        client_id: str,
        username: str | None = None,
        password: str | None = None,
        credentials: Credentials | None = None,
        ssl: _ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        keepalive: int = 60,
        clean_session: bool = True,
        on_message: MessageHandler | None = None,
        on_connect: Callable[[], Any] | None = None,
        on_disconnect: Callable[[BaseException | None], Any] | None = None,
        on_auth_failed: Callable[[], Any] | None = None,
        reconnect: bool = True,
        backoff_min: float = 0.5,
        backoff_max: float = 60.0,
        connect_timeout: float = 10.0,
        ack_timeout: float = 10.0,
        subscribe_chunk: int = 32,
        stable_after: float = 15.0,
        version: int = 4,
        rng: Callable[[], float] = random.random,
    ) -> None:
        ka = float(keepalive)
        super().__init__(
            host, port, client_id=client_id, username=username, password=password,
            credentials=credentials, ssl=ssl, server_hostname=server_hostname,
            keepalive=keepalive, clean_session=clean_session, on_message=on_message,
            on_connect=on_connect, on_disconnect=on_disconnect, on_auth_failed=on_auth_failed,
            reconnect=reconnect, backoff=Backoff(backoff_min, backoff_max, jitter="equal", rng=rng),
            connect_timeout=connect_timeout, ack_timeout=ack_timeout, max_packet=MAX_PACKET,
            ping_tick=max(0.05, ka / 4), ping_idle=ka * 0.75, dead_after=ka * 1.5, name="mqtt",
            version=version, subscribe_chunk=subscribe_chunk, stable_after=stable_after)
        self._tasks: set[asyncio.Task] = set()

    # the tests (and older callers) set the backoff knobs through these names
    @property
    def backoff_min(self) -> float:
        return self.backoff.min_s

    @property
    def backoff_max(self) -> float:
        return self.backoff.max_s

    @property
    def _rng(self) -> Callable[[], float]:
        return self.backoff.rng

    @_rng.setter
    def _rng(self, fn: Callable[[], float]) -> None:
        self.backoff.rng = fn

    def _backoff(self, attempt: int) -> float:
        return self.backoff.delay(attempt)

    async def connect(self) -> None:
        """Start and wait for the first successful connection."""
        await self.start()
        try:
            await self.wait_connected(self.connect_timeout + 1)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        await super().stop()
        tasks = list(self._tasks)
        self._tasks.clear()
        await cancel_tasks(tasks, exclude_current=False)

    async def _subscribe_many(self, subs: dict[str, int]) -> list[int]:
        return await self.subscribe_many(subs)

    def _deliver(self, msg: _n.Publish) -> None:
        cb = self.on_message
        if cb is None:
            return
        try:
            if inspect.iscoroutinefunction(cb):
                t = asyncio.create_task(cb(msg.topic, msg.payload, msg.qos, msg.retain))
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
            else:
                cb(msg.topic, msg.payload, msg.qos, msg.retain)
        except Exception:
            _LOG.exception("mqtt on_message failed")
