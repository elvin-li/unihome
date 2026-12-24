# ruff: noqa: E402, F401, F811, F821, F822
"""The one asyncio MQTT client of UniHome (3.1.1, and 5.0 with empty property sets).

Every transport that speaks MQTT builds on this module:

* wire codec: packet builders, parsers and a size-capped ``read_packet``;
* :class:`MqttSession`: one TCP or TLS link. QoS 0/1/2 out and in, inbound QoS 2
  delivered once per packet id, keepalive pings with optional dead-link
  detection, a packet size cap, will message, clean shutdown;
* :class:`MqttClient`: a reconnecting client on top of a session. Subscriptions
  are restored, unacknowledged QoS 1 publishes are resent with DUP, credentials
  can come from an async provider, and retry delays come from
  :class:`unihome.net.backoff.Backoff`.

Original code; wire format follows the OASIS MQTT 3.1.1 and 5.0 standards.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import hashlib
import inspect
import logging
import ssl as _ssl
import struct
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Collection, Iterable
from typing import Any, Literal, NamedTuple

from .backoff import Backoff
from .io_hub import get_io_hub, io_hub_enabled
from unihome.core.native import get_native_core

_NATIVE_MQTT_STATE_CLS = getattr(get_native_core(), "NativeMqttSessionState", None)
_MAX_NATIVE_RX_QUEUE = 4096
_MAX_NATIVE_PRE_OPEN_QUEUE = 1024
from .engine import (
    cancel_tasks,
    chunked,
    configure_tcp_socket,
    finish_cleanup,
    safe_close_writer,
    writer_needs_drain,
)
_load_split_part('_mqtt_part_3', globals())


_load_split_part('_mqtt_mqttsession_1_1', globals())
_load_split_part('_mqtt_mqttsession_2_2', globals())
class MqttSession(_MqttSessionSplitMixin1, _MqttSessionSplitMixin2):
    """One MQTT link.

    ``on_message(Publish)`` runs inside the reader. A plain function must not
    block; if it returns an awaitable, the reader awaits it before reading on.
    ``on_close(exc)`` is called once when the link drops by itself (not after
    :meth:`close`). Pings: every ``ping_tick`` seconds a PINGREQ is sent, or,
    with ``ping_idle`` set, only when nothing was sent or received for that
    long; with ``dead_after`` set, the link is closed when nothing was received
    for that long.
    """
    def __init__(self, client_id: str, *, keepalive: int = 30, version: int = 4,
                 clean: bool = True, will: Will | None = None,
                 on_message: MessageHandler | None = None,
                 on_close: Callable[[BaseException | None], Any] | None = None,
                 ack_timeout: float = 5.0, max_packet: int = MAX_PACKET,
                 ping_tick: float | None = None, ping_idle: float | None = None,
                 dead_after: float | None = None,
                 write_timeout: float = 5.0,
                 pid_alloc: Callable[[Callable[[int], bool]], int] | None = None,
                 on_ack: Callable[[int, int, bytes], bool] | None = None,
                 on_ping: Callable[[float], Any] | None = None,
                 name: str = "mqtt") -> None:
        if version not in (4, 5):
            raise ValueError("MQTT version must be 4 (3.1.1) or 5")
        self.client_id, self.keepalive, self.version = client_id, keepalive, version
        self.clean, self.will = clean, will
        self.on_message, self.on_close = on_message, on_close
        self.ack_timeout, self.max_packet = ack_timeout, max_packet
        self.write_timeout = max(0.1, float(write_timeout))
        self.ping_tick = (
            ping_tick if ping_tick is not None
            else (max(1.0, keepalive / 2) if keepalive > 0 else 0.0)
        )
        self.ping_idle = ping_idle
        if dead_after is not None:
            self.dead_after: float | None = dead_after
        elif keepalive > 0:
            self.dead_after = keepalive * 1.5
        else:
            self.dead_after = None
        self.name = name
        self._pid_alloc = pid_alloc
        self._on_ack = on_ack
        self._on_ping = on_ping
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._native_hub: Any = None
        self._native_cid: int | None = None
        self._native_conn_fut: asyncio.Future[tuple[int, int, bytes]] | None = None
        self._native_pre_open_queue: deque[tuple[int, int, str | None, int | None, bytes, bytes]] = deque()
        self._native_rx_q: deque[
            tuple[int, int, str | None, int | None, bytes, bytes] | tuple[Literal["await"], Awaitable[Any]]
        ] = deque()
        self._native_rx_task: asyncio.Task[None] | None = None
        self._native_open_done: bool = False
        self._native_early_closed_reason: str | None = None
        self._native_keepalive_active: bool = False
        self._rx_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._ack_task: asyncio.Task | None = None
        self._ack_queue: deque[bytes] = deque()
        self._ack_space: asyncio.Event | None = None
        self._pending: dict[tuple[int, int], asyncio.Future] = {}
        self._busy_pids: set[int] = set()
        self._ping_wait: asyncio.Future[float] | None = None
        self._rx_qos2: dict[int, None] = {}
        self._native_state: Any = (
            _NATIVE_MQTT_STATE_CLS(65535, 4096) if _NATIVE_MQTT_STATE_CLS is not None else None
        )
        self._next_id = 0
        self._closed = True
        self._wlock = asyncio.Lock()
        self.peer_cert: dict | None = None
        self.peer_cert_der: bytes | None = None
        self.close_reason: BaseException | None = None
        self.last_rx = 0.0
        self.last_tx = 0.0
        self.ping_rtt_ms: float | None = None
        self._ping_sent: float | None = None
        self._ping_busy = 0.0           # reader time spent in handlers while a ping is out
        self.receive_maximum: int = 65535
        self._pub_sem: asyncio.Semaphore | None = None


# ------------------------------------------------------- reconnecting client
Credentials = Callable[[], Awaitable[tuple[str | None, str | None]]]


class MqttClient:
    """Keeps one session up: connect, restore, wait for loss, back off, repeat.

    ``on_message(Publish)`` is called from the reader (see :class:`MqttSession`).
    ``ready_after_restore`` decides whether :attr:`connected` turns true before or
    after subscriptions are restored and QoS 1 publishes resent.
    """

    def __init__(self, host: str, port: int = 1883, *, client_id: str,
                 username: str | None = None, password: str | None = None,
                 credentials: Credentials | None = None,
                 ssl: _ssl.SSLContext | None = None, server_hostname: str | None = None,
                 keepalive: int = 60, clean_session: bool = True, will: Will | None = None,
                 on_message: MessageHandler | None = None,
                 on_connect: Callable[[], Any] | None = None,
                 on_disconnect: Callable[[BaseException | None], Any] | None = None,
                 on_auth_failed: Callable[[], Any] | None = None,
                 on_ping: Callable[[float], Any] | None = None,
                 reconnect: bool = True, backoff: Backoff | None = None,
                 connect_timeout: float = 10.0, ack_timeout: float = 10.0,
                 max_packet: int = MAX_PACKET, ready_after_restore: bool = False,
                 ping_tick: float | None = None, ping_idle: float | None = None,
                 dead_after: float | None = None, name: str = "mqtt",
                 version: int = 4, subscribe_chunk: int = 32,
                 stable_after: float = 15.0) -> None:
        self.host, self.port = host, port
        self.client_id = client_id
        self._username, self._password = username, password
        self._credentials = credentials
        self._ssl = ssl
        self._server_hostname = server_hostname
        self.keepalive = keepalive
        self.clean_session = clean_session
        self.will = will
        self.on_message = on_message
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.on_auth_failed = on_auth_failed
        self.on_ping = on_ping
        self.reconnect = reconnect
        self.backoff = backoff or Backoff(0.5, 60.0, jitter="equal")
        self.connect_timeout, self.ack_timeout = connect_timeout, ack_timeout
        self.max_packet = max_packet
        self.ready_after_restore = ready_after_restore
        self._ping = (ping_tick, ping_idle, dead_after)
        self.name = name
        self.version = version
        self.subscribe_chunk = max(1, int(subscribe_chunk))
        self.stable_after = max(0.0, float(stable_after))
        self.session: MqttSession | None = None
        self._native_tls: str | None = None
        self._ssl_factory: Callable[[], Awaitable[_ssl.SSLContext]] | None = None
        self._cached_default_ssl: _ssl.SSLContext | None = None
        self._connected = asyncio.Event()
        self._stopping = False
        self._run_task: asyncio.Task | None = None
        self._connect_task: asyncio.Task[None] | None = None
        self._pid = 0
        self._acks: dict[int, asyncio.Future] = {}        # QoS 1 publishes awaiting PUBACK
        self._inflight: dict[int, tuple[str, bytes, bool]] = {}
        self._subs: dict[str, int] = {}
        self.last_restore_results: dict[str, int] | None = None
        self.connects = 0
        self.reconnects = 0
        self.last_error: str = ""
        self.last_exception: BaseException | None = None

    @property
    def ssl(self) -> Any:
        return self._ssl

    @ssl.setter
    def ssl(self, value: Any) -> None:
        self._ssl = value

    # ---- state
    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def wait_connected(self, timeout: float | None = None) -> None:
        async with asyncio.timeout(timeout):
            await self._connected.wait()

    def set_credentials(self, username: str | None, password: str | None) -> None:
        self._username, self._password = username, password

    # ---- lifecycle
    async def start(self) -> None:
        """Start the connect/reconnect loop in the background."""
        if self._run_task and not self._run_task.done():
            return
        self._stopping = False
        self._run_task = asyncio.create_task(self._run(), name=f"{self.name}:{self.host}")

    async def stop(self) -> None:
        await finish_cleanup(self._stop())

    async def _stop(self) -> None:
        self._stopping = True
        s = self.session
        if s is not None:
            await s.close(send_disconnect=self.connected)
        self._connected.clear()
        await cancel_tasks((self._connect_task, self._run_task), exclude_current=False)
        self._connect_task = None
        self._run_task = None
        for fut in self._acks.values():
            if not fut.done():
                fut.set_exception(MqttError("client stopped"))
        self._acks.clear()
        self._inflight.clear()
        self.last_restore_results = None

    # ---- operations
    def _next_pid(self, busy: Callable[[int], bool] | None = None) -> int:
        if busy is None and self.session is not None:
            busy = self.session.pid_busy
        self._pid = _alloc_free_pid(
            self._pid,
            lambda pid: pid in self._acks or pid in self._inflight or (busy is not None and busy(pid)),
        )
        return self._pid

    async def send(self, data: bytes) -> None:
        s = self.session
        if s is None or not s.connected:
            raise MqttError("not connected")
        await s.send(data)

    def add_subscription(self, topic: str, qos: int = 0) -> None:
        """Remember a filter; it is sent on every (re)connect."""
        self._subs[topic] = qos

    async def subscribe(self, topic: str, qos: int = 0) -> int | None:
        """Record the subscription (restored on reconnect). Returns the granted QoS
        when connected, or None if it will be sent on the next connect."""
        if qos not in (0, 1):
            raise ValueError("qos must be 0 or 1")
        self._subs[topic] = qos
        if not self.connected:
            return None
        res = await self.subscribe_many({topic: qos})
        return res[0]

    async def subscribe_many(self, subs: dict[str, int], timeout: float | None = None) -> list[int]:
        s = self.session
        if s is None:
            raise MqttError("not connected")
        items = list(subs.items())
        if not items:
            return []
        to = self.ack_timeout if timeout is None else timeout
        codes: list[int] = []
        for batch in chunked(items, self.subscribe_chunk):
            part = await s.subscribe(batch, to)
            codes.extend(part)
            if any(c >= 0x80 for c in part):
                bad = [t for (t, _), c in zip(batch, part, strict=False) if c >= 0x80]
                _LOG.warning("broker refused subscription: %s", ", ".join(bad))
        return codes

    async def unsubscribe(self, topic: str) -> None:
        await self.unsubscribe_many([topic])

    async def unsubscribe_many(self, topics: Iterable[str]) -> None:
        topic_list = [t for t in dict.fromkeys(topics) if t]
        for t in topic_list:
            self._subs.pop(t, None)
        if not topic_list or not self.connected or self.session is None:
            return
        for batch in chunked(topic_list, self.subscribe_chunk):
            await self.session.unsubscribe(batch)

    async def publish(self, topic: str, payload: bytes | str, qos: int = 0,
                      retain: bool = False, timeout: float | None = None) -> None:
        """QoS 0: fire and forget (raises if not connected).
        QoS 1: waits for PUBACK; if the link drops it is resent after reconnect."""
        data = payload.encode() if isinstance(payload, str) else bytes(payload)
        if qos == 0:
            if not self.connected:
                raise MqttError("not connected")
            await self.send(build_publish(topic, data, 0, 0, retain, version=self.version))
            return
        if qos != 1:
            raise ValueError("qos must be 0 or 1")
        pid = self._next_pid()
        pkt = build_publish(topic, data, 1, pid, retain, version=self.version)
        self._inflight[pid] = (topic, data, retain)
        fut = asyncio.get_running_loop().create_future()
        self._acks[pid] = fut
        try:
            if self.connected:
                with contextlib.suppress(OSError, MqttError):  # resent on reconnect
                    await self.send(pkt)
            async with asyncio.timeout(self.ack_timeout if timeout is None else timeout):
                await asyncio.shield(fut)
        finally:
            self._acks.pop(pid, None)
            self._inflight.pop(pid, None)

    # ---- internals
    def _on_ack(self, kind: int, pid: int, body: bytes) -> bool:
        if kind != PUBACK or pid not in self._inflight:
            return False
        self._inflight.pop(pid, None)
        fut = self._acks.get(pid)
        if fut is not None and not fut.done():
            rc = ack_reason(body)
            if rc >= 0x80:
                fut.set_exception(MqttError(f"publish refused rc=0x{rc:02x}", code=rc))
            else:
                fut.set_result(None)
        return True

    def _deliver(self, msg: Publish) -> Any:
        cb = self.on_message
        return cb(msg) if cb is not None else None

    def _new_session(self) -> MqttSession:
        tick, idle, dead = self._ping
        return MqttSession(
            self.client_id, keepalive=self.keepalive, version=self.version, clean=self.clean_session,
            will=self.will, on_message=self._deliver, on_ping=self.on_ping,
            ack_timeout=self.ack_timeout, max_packet=self.max_packet, ping_tick=tick,
            ping_idle=idle, dead_after=dead, pid_alloc=self._next_pid, on_ack=self._on_ack,
            name=self.name)

    async def _creds(self) -> tuple[str | None, str | None]:
        if self._credentials is not None:
            return await self._credentials()
        return self._username, self._password

    async def _connect_once(self) -> None:
        """Open a single MQTT session, coalescing concurrent connect/reconnect attempts."""
        if self._connect_task is not None and not self._connect_task.done():
            await asyncio.shield(self._connect_task)
            return
        task = asyncio.create_task(self._do_connect_once(), name=f"{self.name}-connect")
        self._connect_task = task
        try:
            await task
        finally:
            if self._connect_task is task:
                self._connect_task = None

    async def _resolve_default_ssl(self) -> _ssl.SSLContext:
        if self._cached_default_ssl is None:
            assert self._ssl_factory is not None
            self._cached_default_ssl = await self._ssl_factory()
        return self._cached_default_ssl

    async def _do_connect_once(self) -> None:
        if self._stopping:
            raise MqttError("client stopping")
        if self.session is not None:
            if self.session.connected:
                return
            await self.session.close(send_disconnect=False)
            self.session = None
        user, pw = await self._creds()
        s = self._new_session()
        await s.open(
            self.host,
            self.port,
            ssl=self._ssl,
            server_hostname=self._server_hostname or self.host,
            timeout=self.connect_timeout,
            username=user,
            password=pw,
            native_tls=self._native_tls if self._ssl is None else None,
            ssl_factory=self._resolve_default_ssl if self._ssl is None and self._ssl_factory is not None else None,
        )
        if self._stopping:
            await s.close(send_disconnect=False)
            raise MqttError("client stopping")
        self.session = s

    async def _after_connect(self) -> None:
        """Restore subscriptions, then resend unacknowledged QoS 1 publishes with DUP."""
        self.last_restore_results = None
        if self._subs:
            restored: dict[str, int] = {}
            for _ in range(16):
                sent = {t: q for t, q in self._subs.items() if t not in restored}
                if not sent:
                    break
                codes = await self.subscribe_many(sent)
                if isinstance(codes, (list, tuple)):
                    for idx, t in enumerate(sent):
                        restored[t] = (
                            codes[idx]
                            if idx < len(codes) and isinstance(codes[idx], int)
                            else 0x80
                        )
                else:
                    for t in sent:
                        restored[t] = 0x80
            self.last_restore_results = restored
        for pid, (topic, data, retain) in sorted(self._inflight.items()):
            await self.send(build_publish(topic, data, 1, pid, retain, dup=True, version=self.version))

    async def _run(self) -> None:
        while not self._stopping:
            err: BaseException | None = None
            connect_err = False
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except ConnectRefused as e:
                err = e
                connect_err = True
                if e.auth_failed and self.on_auth_failed:
                    await call_maybe_async(self.on_auth_failed)
            except (*LINK_ERRORS, MqttError) as e:
                err = e
                connect_err = True
            except Exception as e:
                # Not a link error: a credentials provider, a hook or a library raised
                # something unexpected. The loop must outlive it, or the client stays down
                # for good with nothing retrying. Retry with the same backoff.
                _LOG.debug("mqtt %s:%s: unexpected %s while connecting; retrying",
                             self.host, self.port, type(e).__name__)
                err = e
                connect_err = True
            if err is None:
                try:
                    err = await self._serve()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    _LOG.debug(
                        "mqtt %s:%s: unexpected %s during session; retrying",
                        self.host,
                        self.port,
                        type(e).__name__,
                    )
                    err = e
            if err is not None:
                self.last_exception = err
                self.last_error = type(err).__name__ + (
                    f": {err}" if isinstance(err, MqttError) else "")
                if connect_err and self.on_disconnect:
                    await call_maybe_async(self.on_disconnect, err)
            if self._stopping or not self.reconnect:
                break
            self.reconnects += 1
            delay = self.backoff.next()
            _LOG.debug("mqtt %s:%s reconnect in %.2fs (%s)", self.host, self.port, delay,
                       self.last_error)
            await asyncio.sleep(delay)

    async def _serve(self) -> BaseException | None:
        """Run one connected period; returns why it ended."""
        s = self.session
        assert s is not None
        loop = asyncio.get_running_loop()
        restore_ok = False
        connected_at: float | None = None
        self.connects += 1
        self.last_error = ""
        lost = loop.create_future()
        s.on_close = lambda exc: lost.done() or lost.set_result(exc)
        if not s.connected and not lost.done():
            lost.set_result(s.close_reason)
        err: BaseException | None = None
        try:
            if not self.ready_after_restore:
                self._connected.set()
            try:
                await self._after_connect()
            except Exception as e:  # link broke during restore; the reader notices too
                if self.ready_after_restore:
                    raise
                if self._subs:
                    self.last_restore_results = dict.fromkeys(self._subs, 0x80)
                _LOG.debug("restore after connect failed: %s", type(e).__name__)
            else:
                restore_ok = True
                connected_at = loop.time()
            self._connected.set()
            if self.on_connect:
                await call_maybe_async(self.on_connect)
            err = await lost
        except asyncio.CancelledError:
            raise
        except (*LINK_ERRORS, MqttError) as e:
            err = e
        except Exception as e:
            _LOG.debug("mqtt %s:%s: unexpected %s while serving", self.host, self.port, type(e).__name__)
            err = e
        finally:
            self._connected.clear()
            if restore_ok and connected_at is not None and (loop.time() - connected_at) >= self.stable_after:
                self.backoff.reset()
            await s.close(send_disconnect=False)
            if self.session is s:
                self.session = None
        if isinstance(err, MqttError) and err.auth and self.on_auth_failed:
            await call_maybe_async(self.on_auth_failed)
        if self.on_disconnect and not self._stopping:
            await call_maybe_async(self.on_disconnect, err)
        return err
