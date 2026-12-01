"""Minimal asyncio MQTT 3.1.1 client (reusable by any lane).

* TCP or TLS (pass an ``ssl.SSLContext``)
* QoS 0 and 1 publish/subscribe (inbound QoS 2 is acknowledged so a broker
  never stalls, and delivered once)
* keepalive with PINGREQ and a dead-link timeout
* automatic reconnect with exponential backoff and jitter; subscriptions are
  restored and unacknowledged QoS 1 publishes are resent with DUP set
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
import struct
from collections.abc import Awaitable, Callable
from typing import Any

_LOG = logging.getLogger(__name__)

CONNECT, CONNACK, PUBLISH, PUBACK, PUBREC, PUBREL, PUBCOMP = 1, 2, 3, 4, 5, 6, 7
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PINGREQ, PINGRESP, DISCONNECT = 8, 9, 10, 11, 12, 13, 14

CONNACK_REASONS = {
    1: "unacceptable protocol version",
    2: "identifier rejected",
    3: "server unavailable",
    4: "bad username or password",
    5: "not authorized",
}

MessageHandler = Callable[[str, bytes, int, bool], Any]
Credentials = Callable[[], Awaitable[tuple[str | None, str | None]]]


MAX_PACKET = 1 << 20  # 1 MiB cap on one broker packet (cloud pushes are small)

class MqttError(Exception):
    pass


class ConnectRefused(MqttError):
    def __init__(self, rc: int) -> None:
        super().__init__(f"CONNACK refused: {CONNACK_REASONS.get(rc, rc)}")
        self.rc = rc

    @property
    def auth_failed(self) -> bool:
        return self.rc in (4, 5)


# ---------------------------------------------------------------- wire codec
def _varint(n: int) -> bytes:
    if n < 0 or n > 268_435_455:
        raise MqttError("remaining length out of range")
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _str(s: str | bytes) -> bytes:
    b = s.encode() if isinstance(s, str) else s
    if len(b) > 0xFFFF:
        raise MqttError("string too long")
    return struct.pack("!H", len(b)) + b


def packet(ptype: int, flags: int, body: bytes) -> bytes:
    return bytes([(ptype << 4) | flags]) + _varint(len(body)) + body


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    h = await reader.readexactly(1)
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
    return h[0] >> 4, h[0] & 0x0F, body


def encode_connect(client_id: str, username: str | None, password: str | None,
                   keepalive: int, clean: bool) -> bytes:
    flags = 0x02 if clean else 0
    payload = _str(client_id)
    if username is not None:
        flags |= 0x80
        payload += _str(username)
        if password is not None:
            flags |= 0x40
            payload += _str(password)
    var = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", keepalive)
    return packet(CONNECT, 0, var + payload)


def encode_publish(topic: str, payload: bytes, qos: int, retain: bool, pid: int | None,
                   dup: bool = False) -> bytes:
    flags = (0x08 if dup else 0) | (qos << 1) | (1 if retain else 0)
    body = _str(topic) + (struct.pack("!H", pid) if qos else b"") + payload
    return packet(PUBLISH, flags, body)


def decode_publish(flags: int, body: bytes) -> tuple[str, bytes, int, bool, bool, int | None]:
    """Return (topic, payload, qos, retain, dup, packet_id)."""
    qos = (flags >> 1) & 3
    (tl,) = struct.unpack_from("!H", body, 0)
    topic = body[2:2 + tl].decode()
    pos = 2 + tl
    pid = None
    if qos:
        (pid,) = struct.unpack_from("!H", body, pos)
        pos += 2
    return topic, body[pos:], qos, bool(flags & 1), bool(flags & 8), pid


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


# ---------------------------------------------------------------- client
class MqttClient:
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
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.host, self.port = host, port
        self.client_id = client_id
        self._username, self._password = username, password
        self._credentials = credentials
        self._ssl = ssl
        self._server_hostname = server_hostname
        self.keepalive = keepalive
        self.clean_session = clean_session
        self.on_message = on_message
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.on_auth_failed = on_auth_failed
        self.reconnect = reconnect
        self.backoff_min, self.backoff_max = backoff_min, backoff_max
        self.connect_timeout, self.ack_timeout = connect_timeout, ack_timeout
        self._rng = rng

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._wlock = asyncio.Lock()
        self._connected = asyncio.Event()
        self._stopping = False
        self._run_task: asyncio.Task | None = None
        self._pid = 0
        self._acks: dict[int, asyncio.Future] = {}
        self._inflight: dict[int, tuple[str, bytes, bool]] = {}   # qos1 out, awaiting PUBACK
        self._qos2_in: set[int] = set()
        self._subs: dict[str, int] = {}
        self._tasks: set[asyncio.Task] = set()
        self._last_rx = 0.0
        self._last_tx = 0.0
        self.connects = 0
        self.last_error: str = ""

    # ---- public state ----
    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def wait_connected(self, timeout: float | None = None) -> None:
        await asyncio.wait_for(self._connected.wait(), timeout)

    # ---- lifecycle ----
    async def start(self) -> None:
        """Start the connect/reconnect loop in the background."""
        if self._run_task and not self._run_task.done():
            return
        self._stopping = False
        self._run_task = asyncio.create_task(self._run(), name=f"mqtt:{self.host}")

    async def connect(self) -> None:
        """Start and wait for the first successful connection."""
        await self.start()
        await self.wait_connected(self.connect_timeout + 1)

    async def stop(self) -> None:
        self._stopping = True
        if self._writer is not None and self.connected:
            try:
                await self._send(packet(DISCONNECT, 0, b""))
            except Exception:
                pass
        await self._close_link()
        if self._run_task:
            self._run_task.cancel()
            try:
                await self._run_task
            except (asyncio.CancelledError, Exception):
                pass
            self._run_task = None
        for t in list(self._tasks):
            t.cancel()
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(MqttError("client stopped"))
        self._acks.clear()

    def set_credentials(self, username: str | None, password: str | None) -> None:
        self._username, self._password = username, password

    # ---- operations ----
    def _next_pid(self) -> int:
        for _ in range(0xFFFF):
            self._pid = self._pid % 0xFFFF + 1
            if self._pid not in self._acks and self._pid not in self._inflight:
                return self._pid
        raise MqttError("no free packet id")

    async def _await_ack(self, pid: int, data: bytes) -> Any:
        fut = asyncio.get_running_loop().create_future()
        self._acks[pid] = fut
        try:
            await self._send(data)
            return await asyncio.wait_for(asyncio.shield(fut), self.ack_timeout)
        finally:
            if self._acks.get(pid) is fut and fut.done():
                self._acks.pop(pid, None)

    async def subscribe(self, topic: str, qos: int = 0) -> int | None:
        """Record the subscription (restored on reconnect). Returns granted QoS
        when connected, or None if it will be sent on the next connect."""
        if qos not in (0, 1):
            raise ValueError("qos must be 0 or 1")
        self._subs[topic] = qos
        if not self.connected:
            return None
        res = await self._subscribe_many({topic: qos})
        return res[0]

    async def _subscribe_many(self, subs: dict[str, int]) -> list[int]:
        pid = self._next_pid()
        body = struct.pack("!H", pid) + b"".join(_str(t) + bytes([q]) for t, q in subs.items())
        codes = await self._await_ack(pid, packet(SUBSCRIBE, 0x2, body))
        if any(c == 0x80 for c in codes):
            bad = [t for t, c in zip(subs, codes) if c == 0x80]
            _LOG.warning("broker refused subscription: %s", ", ".join(bad))
        return list(codes)

    async def unsubscribe(self, topic: str) -> None:
        self._subs.pop(topic, None)
        if not self.connected:
            return
        pid = self._next_pid()
        await self._await_ack(pid, packet(UNSUBSCRIBE, 0x2, struct.pack("!H", pid) + _str(topic)))

    async def publish(self, topic: str, payload: bytes | str, qos: int = 0,
                      retain: bool = False) -> None:
        """QoS 0: fire and forget (raises if not connected).
        QoS 1: waits for PUBACK; if the link drops it is resent after reconnect."""
        data = payload.encode() if isinstance(payload, str) else bytes(payload)
        if qos == 0:
            if not self.connected:
                raise MqttError("not connected")
            await self._send(encode_publish(topic, data, 0, retain, None))
            return
        if qos != 1:
            raise ValueError("qos must be 0 or 1")
        pid = self._next_pid()
        self._inflight[pid] = (topic, data, retain)
        fut = asyncio.get_running_loop().create_future()
        self._acks[pid] = fut
        try:
            if self.connected:
                try:
                    await self._send(encode_publish(topic, data, 1, retain, pid))
                except (OSError, MqttError):
                    pass  # resent on reconnect
            await asyncio.wait_for(asyncio.shield(fut), self.ack_timeout)
        finally:
            self._acks.pop(pid, None)
            self._inflight.pop(pid, None)

    # ---- internals ----
    async def _send(self, data: bytes) -> None:
        w = self._writer
        if w is None:
            raise MqttError("not connected")
        async with self._wlock:
            w.write(data)
            await w.drain()
        self._last_tx = asyncio.get_running_loop().time()

    async def _close_link(self) -> None:
        w, self._writer, self._reader = self._writer, None, None
        self._connected.clear()
        if w is not None:
            try:
                w.close()
                await asyncio.wait_for(w.wait_closed(), 2)
            except Exception:
                pass

    def _backoff(self, attempt: int) -> float:
        cap = min(self.backoff_max, self.backoff_min * (2 ** min(attempt, 20)))
        return cap / 2 + self._rng() * cap / 2   # "equal jitter"

    async def _creds(self) -> tuple[str | None, str | None]:
        if self._credentials is not None:
            return await self._credentials()
        return self._username, self._password

    async def _connect_once(self) -> None:
        user, pw = await self._creds()
        kw: dict[str, Any] = {}
        if self._ssl is not None:
            kw["ssl"] = self._ssl
            kw["server_hostname"] = self._server_hostname or self.host
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port, **kw), self.connect_timeout)
        self._reader, self._writer = reader, writer
        try:
            await self._send(encode_connect(self.client_id, user, pw, self.keepalive,
                                            self.clean_session))
            ptype, _, body = await asyncio.wait_for(read_packet(reader), self.connect_timeout)
            if ptype != CONNACK or len(body) < 2:
                raise MqttError("expected CONNACK")
            if body[1] != 0:
                raise ConnectRefused(body[1])
        except BaseException:
            await self._close_link()
            raise
        self._last_rx = asyncio.get_running_loop().time()

    async def _after_connect(self) -> None:
        if self._subs:
            await self._subscribe_many(dict(self._subs))
        for pid, (topic, data, retain) in sorted(self._inflight.items()):
            await self._send(encode_publish(topic, data, 1, retain, pid, dup=True))

    async def _run(self) -> None:
        attempt = 0
        while not self._stopping:
            err: BaseException | None = None
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except ConnectRefused as e:
                err = e
                if e.auth_failed and self.on_auth_failed:
                    await self._call(self.on_auth_failed)
            except (OSError, MqttError, asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
                err = e
            if err is None:
                attempt = 0
                self.connects += 1
                self.last_error = ""
                reader_task = asyncio.create_task(self._reader_loop())
                ping_task = asyncio.create_task(self._ping_loop())
                self._connected.set()
                try:
                    await self._after_connect()
                except Exception as e:  # link broke during restore; reader notices too
                    _LOG.debug("restore after connect failed: %s", type(e).__name__)
                try:
                    if self.on_connect:
                        await self._call(self.on_connect)
                    done, _ = await asyncio.wait({reader_task, ping_task},
                                                 return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if not t.cancelled() and t.exception():
                            err = t.exception()
                finally:
                    # perf H6: also when stop() cancels us here, cancel both link tasks and
                    # retrieve their outcome, so asyncio never logs "exception was never
                    # retrieved" for the reader or the pinger
                    for t in (reader_task, ping_task):
                        t.cancel()
                    await asyncio.gather(reader_task, ping_task, return_exceptions=True)
                await self._close_link()
                self._fail_pending_subacks()
                if self.on_disconnect and not self._stopping:
                    await self._call(self.on_disconnect, err)
            if err is not None:
                self.last_error = type(err).__name__ + (
                    f": {err}" if isinstance(err, MqttError) else "")
            if self._stopping or not self.reconnect:
                break
            delay = self._backoff(attempt)
            attempt += 1
            _LOG.debug("mqtt %s:%s reconnect in %.2fs (%s)", self.host, self.port, delay,
                       self.last_error)
            await asyncio.sleep(delay)

    def _fail_pending_subacks(self) -> None:
        # QoS1 publishes stay pending (they are resent); SUB/UNSUB waiters fail.
        for pid, fut in list(self._acks.items()):
            if pid not in self._inflight and not fut.done():
                fut.set_exception(MqttError("connection lost"))
                self._acks.pop(pid, None)

    async def _call(self, fn: Callable, *args: Any) -> None:
        try:
            r = fn(*args)
            if inspect.isawaitable(r):
                await r
        except Exception:
            _LOG.exception("mqtt callback failed")

    def _deliver(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        cb = self.on_message
        if cb is None:
            return
        try:
            if inspect.iscoroutinefunction(cb):
                t = asyncio.create_task(cb(topic, payload, qos, retain))
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)
            else:
                cb(topic, payload, qos, retain)
        except Exception:
            _LOG.exception("mqtt on_message failed")

    def _resolve(self, pid: int, value: Any) -> None:
        fut = self._acks.get(pid)
        if fut is not None and not fut.done():
            fut.set_result(value)

    async def _reader_loop(self) -> None:
        reader = self._reader
        assert reader is not None
        loop = asyncio.get_running_loop()
        while True:
            ptype, flags, body = await read_packet(reader)
            self._last_rx = loop.time()
            if ptype == PUBLISH:
                topic, payload, qos, retain, _dup, pid = decode_publish(flags, body)
                if qos == 0:
                    self._deliver(topic, payload, 0, retain)
                elif qos == 1:
                    self._deliver(topic, payload, 1, retain)
                    await self._send(packet(PUBACK, 0, struct.pack("!H", pid)))
                else:
                    if pid not in self._qos2_in:
                        self._qos2_in.add(pid)
                        self._deliver(topic, payload, 2, retain)
                    await self._send(packet(PUBREC, 0, struct.pack("!H", pid)))
            elif ptype == PUBREL:
                (pid,) = struct.unpack("!H", body[:2])
                self._qos2_in.discard(pid)
                await self._send(packet(PUBCOMP, 0, body[:2]))
            elif ptype == PUBACK:
                (pid,) = struct.unpack("!H", body[:2])
                self._inflight.pop(pid, None)
                self._resolve(pid, None)
            elif ptype == SUBACK:
                (pid,) = struct.unpack("!H", body[:2])
                self._resolve(pid, list(body[2:]))
            elif ptype == UNSUBACK:
                (pid,) = struct.unpack("!H", body[:2])
                self._resolve(pid, None)
            elif ptype == PINGRESP:
                pass
            else:
                raise MqttError(f"unexpected packet type {ptype}")

    async def _ping_loop(self) -> None:
        if self.keepalive <= 0:
            await asyncio.Event().wait()
        loop = asyncio.get_running_loop()
        ka = float(self.keepalive)
        tick = max(0.05, ka / 4)
        while True:
            await asyncio.sleep(tick)
            now = loop.time()
            if now - self._last_rx > ka * 1.5:
                raise MqttError("keepalive timeout")
            if now - self._last_tx >= ka * 0.75 or now - self._last_rx >= ka * 0.75:
                await self._send(packet(PINGREQ, 0, b""))
