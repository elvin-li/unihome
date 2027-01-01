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
from collections.abc import Callable
from typing import Any

from unihome.net import mqtt as _n
from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.net.mqtt import (
    CONNACK_REASONS as CONNACK_REASONS,
    ConnectRefused as ConnectRefused,
    Credentials as Credentials,
    MqttError as MqttError,
    topic_matches as topic_matches,
)

# packet types as the type nibble (the fake broker in tests speaks this form), re-exported;
# MAX_PACKET is the 1 MiB cap on one broker packet (cloud pushes are small)
from unihome.net.mqtt_nibble import (
    CONNACK as CONNACK,
    CONNECT as CONNECT,
    DISCONNECT as DISCONNECT,
    MAX_PACKET as MAX_PACKET,
    PINGREQ as PINGREQ,
    PINGRESP as PINGRESP,
    PUBACK as PUBACK,
    PUBCOMP as PUBCOMP,
    PUBLISH as PUBLISH,
    PUBREC as PUBREC,
    PUBREL as PUBREL,
    SUBACK as SUBACK,
    SUBSCRIBE as SUBSCRIBE,
    UNSUBACK as UNSUBACK,
    UNSUBSCRIBE as UNSUBSCRIBE,
    packet as packet,
    read_packet as read_packet,
)

_LOG = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes, int, bool], Any]

_str = _n.mqtt_string
_varint = _n.encode_remaining_length


def encode_connect(client_id: str, username: str | None, password: str | None,
                   keepalive: int, clean: bool, *, version: int = 4) -> bytes:
    return _n.build_connect(client_id, keepalive, username, password, clean=clean, version=version)


def encode_publish(topic: str, payload: bytes, qos: int, retain: bool, pid: int | None,
                   dup: bool = False, *, version: int = 4) -> bytes:
    # a QoS 1/2 publish without an id raises struct.error as a caller error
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
        keepalive: int = 60,
        backoff_min: float = 0.5,
        backoff_max: float = 60.0,
        rng: Callable[[], float] = random.random,
        **kwargs: Any,
    ) -> None:
        ka = float(keepalive)
        super().__init__(
            host,
            port,
            keepalive=keepalive,
            backoff=Backoff(backoff_min, backoff_max, jitter="equal", rng=rng),
            max_packet=MAX_PACKET,
            ping_tick=max(0.05, ka / 4),
            ping_idle=ka * 0.75,
            dead_after=ka * 1.5,
            name="mqtt",
            **kwargs,
        )
        self._tasks: set[asyncio.Task] = set()
        self._cb_async_cache: tuple[Any, bool] | None = None

    # Expose backoff configuration properties on the client.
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
        try:
            await super().stop()
        finally:
            me = asyncio.current_task()
            tasks = [t for t in self._tasks if t is not me]
            self._tasks.clear()
            for t in tasks:
                if not t.done():
                    t.cancel()
            if tasks:
                await finish_cleanup(cancel_tasks(tasks, exclude_current=True))

    async def _subscribe_many(self, subs: dict[str, int]) -> list[int]:
        return await self.subscribe_many(subs)

    def _on_deliver_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.exception("mqtt on_message failed", exc_info=exc)

    def _deliver(self, msg: _n.Publish) -> None:
        cb = self.on_message
        if cb is None:
            return
        cache = self._cb_async_cache
        if cache is None or cache[0] is not cb:
            is_async = inspect.iscoroutinefunction(cb)
            self._cb_async_cache = (cb, is_async)
        else:
            is_async = cache[1]
        coro = None
        try:
            if is_async:
                coro = cb(msg.topic, msg.payload, msg.qos, msg.retain)
                t = asyncio.create_task(coro)
                coro = None
                self._tasks.add(t)
                t.add_done_callback(self._on_deliver_done)
            else:
                cb(msg.topic, msg.payload, msg.qos, msg.retain)
        except Exception:
            if asyncio.iscoroutine(coro):
                coro.close()
            _LOG.exception("mqtt on_message failed")
