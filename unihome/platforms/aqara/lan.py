"""Lumi LAN protocol (UDP 9898) transport for hubs that offer it.

Protocol facts (public Aqara/lumi "LAN communication protocol" document):

* Hubs multicast ``heartbeat`` (with a rolling 16-char ``token``) and ``report``
  frames to 224.0.0.50:9898. Commands go unicast to ``hub:9898``.
* ``get_id_list`` (v1) / ``discovery`` (v2) list sub-device sids; ``read`` returns a
  ``read_ack`` (``read_rsp`` in v2) with the device's attributes.
* ``write`` needs ``key`` = hex(AES-128-CBC(key=hub LAN password, iv=fixed, token)).
* ``whois`` to 224.0.0.50:4321 is answered by ``iam`` (used only by active discovery).

The LAN password is a secret: it is only held in memory, never logged or put in
``repr``/errors. Sockets are injected via :class:`LanSocket`, so tests never open one.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import ipaddress
import logging
import math
import random
import socket
import struct
import time
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.net import jsonwire as _jsonwire
from unihome.core.native import get_native_core
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.jsonwire import dumps_bytes, dumps_compact, loads_object
from unihome.transports.base import NotSupported, Transport, TransportError

from .converters import LAN_CONVERTER, LumiLanConverter, lan_attrs, lan_did, lan_sid

_LOG = logging.getLogger(__name__)

LAN_PORT = 9898
MULTICAST_GROUP = "224.0.0.50"
WHOIS_PORT = 4321
_IV = bytes.fromhex("17996d093d28ddb3ba695a2e6f58562e")
MAX_DEVICES = 512
MAX_LAN_ATTRS = 64
MAX_CACHE_ENTRIES = 8192
#: Sub-device liveness. Lumi mains-powered sub-devices heartbeat about every
#: 10 min, battery sensors about every 60 min; a device silent for 3 periods
#: is marked offline. The check rides on the hub heartbeat (~10 s), at most
#: once per ``STALE_CHECK_S``, plus the slow supervisor tick below.
MAINS_STALE_S = 1800.0
BATTERY_STALE_S = 10800.0
STALE_CHECK_S = 60.0
#: Background ``_list_sids`` retry backoff (seconds) and supervisor tick.
LIST_RETRY_MIN_S = 2.0
LIST_RETRY_MAX_S = 300.0
SUPERVISE_TICK_S = 300.0

Addr = tuple[str, int]
LanHandler = Callable[[dict[str, Any], Addr], None]

#: The router has no Aqara kind yet (see docs/contract-requests/platforms.md);
#: LAN UDP is closest to miio LAN in latency and priority.
LAN_KIND = TransportKind.MIIO_LAN


@functools.lru_cache(maxsize=16)
def lan_key(password: str, token: str) -> str:
    """Write key for the current heartbeat token via Rust ``unihome_core``."""
    return get_native_core().aqara_lan_key(password.encode("ascii"), token.encode("ascii"))


def encode(msg: Mapping[str, Any]) -> bytes:
    return dumps_bytes(msg)


def decode(data: bytes) -> dict[str, Any] | None:
    return loads_object(data)


class LanSocket(Protocol):
    def on_message(self, handler: LanHandler) -> None: ...

    async def open(self) -> None: ...

    async def send(self, msg: Mapping[str, Any], addr: Addr) -> None: ...

    async def close(self) -> None: ...


class _Proto(asyncio.DatagramProtocol):
    __slots__ = ("_transport", "owner")

    def __init__(self, owner: Any) -> None:
        self.owner = owner
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if isinstance(transport, asyncio.DatagramTransport):
            self._transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        msg = decode(data)
        if msg is not None:
            try:
                self.owner._dispatch_datagram(msg, (addr[0], addr[1]))
            except Exception as exc:
                _LOG.debug("aqara lan datagram handler failed: %s", exc)

    def error_received(self, exc: Exception) -> None:
        _LOG.debug("aqara lan socket error: %s", exc)

    def connection_lost(self, exc: Exception | None) -> None:
        self.owner._on_transport_lost(self._transport)
        if exc is not None:
            _LOG.debug("aqara lan socket closed: %s", exc)


async def _open_udp_transport(
    owner: Any, bind_host: str, port: int, *, join_multicast: bool
) -> asyncio.DatagramTransport:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind((bind_host, port))
        if join_multicast:
            mreq = struct.pack("4s4s", socket.inet_aton(MULTICAST_GROUP), socket.inet_aton("0.0.0.0"))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(owner), sock=sock)
        return transport
    except BaseException:
        sock.close()
        raise


class _SharedUdpPort:
    """Process-local shared UDP socket multiplexing multiple hubs on the same port."""

    __slots__ = ("_key", "_listeners", "_lock", "_pool", "_transport", "bind_host", "join_multicast", "port")

    def __init__(
        self,
        pool: dict[tuple[str, int, bool], _SharedUdpPort],
        key: tuple[str, int, bool],
        bind_host: str,
        port: int,
        join_multicast: bool,
    ) -> None:
        self._pool = pool
        self._key = key
        self.bind_host = bind_host
        self.port = port
        self.join_multicast = join_multicast
        self._lock = asyncio.Lock()
        self._listeners: list[UdpLanSocket] = []
        self._transport: asyncio.DatagramTransport | None = None

    def _dispatch_datagram(self, msg: dict[str, Any], addr: Addr) -> None:
        for listener in tuple(self._listeners):
            if listener._peer_host is not None and addr[0] != listener._peer_host:
                continue
            listener._dispatch_datagram(msg, addr)

    def _on_transport_lost(self, transport: asyncio.DatagramTransport | None) -> None:
        if transport is not None and self._transport is transport:
            self._transport = None
            for listener in tuple(self._listeners):
                if listener._transport is transport:
                    listener._transport = None

    async def acquire(self, listener: UdpLanSocket) -> asyncio.DatagramTransport:
        async with self._lock:
            try:
                if self._transport is None or self._transport.is_closing():
                    self._transport = await _open_udp_transport(
                        self, self.bind_host, self.port, join_multicast=self.join_multicast
                    )
                if listener not in self._listeners:
                    self._listeners.append(listener)
                return self._transport
            except BaseException:
                if listener in self._listeners:
                    self._listeners.remove(listener)
                if not self._listeners and self._pool.get(self._key) is self:
                    self._pool.pop(self._key, None)
                raise

    async def release(self, listener: UdpLanSocket) -> None:
        async with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)
            if not self._listeners:
                if self._pool.get(self._key) is self:
                    self._pool.pop(self._key, None)
                if self._transport is not None:
                    self._transport.close()
                    self._transport = None


_SHARED_UDP_PORTS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, int, bool], _SharedUdpPort]
] = weakref.WeakKeyDictionary()


class UdpLanSocket:
    """Real socket: bound to ``bind:9898`` and joined to the multicast group (receive only)."""

    __slots__ = ("_peer_host", "_shared", "_transport", "bind_host", "handler", "join_multicast", "port")

    def __init__(
        self,
        bind_host: str = "0.0.0.0",
        port: int = LAN_PORT,
        *,
        join_multicast: bool = True,
        peer_host: str | None = None,
    ) -> None:
        self.bind_host = bind_host
        self.port = port
        self.join_multicast = join_multicast
        self._peer_host = peer_host
        self.handler: LanHandler | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._shared: _SharedUdpPort | None = None

    def _dispatch_datagram(self, msg: dict[str, Any], addr: Addr) -> None:
        if self.handler is not None:
            self.handler(msg, addr)

    def _on_transport_lost(self, transport: asyncio.DatagramTransport | None) -> None:
        if transport is not None and self._transport is transport:
            self._transport = None

    def on_message(self, handler: LanHandler) -> None:
        self.handler = handler

    async def open(self) -> None:
        await self.close()
        if self.port != 0:
            loop = asyncio.get_running_loop()
            pool = _SHARED_UDP_PORTS.setdefault(loop, {})
            key = (self.bind_host, self.port, self.join_multicast)
            shared = pool.get(key)
            if shared is None:
                shared = _SharedUdpPort(pool, key, self.bind_host, self.port, self.join_multicast)
                pool[key] = shared
            self._shared = shared
            try:
                self._transport = await shared.acquire(self)
            except BaseException:
                self._shared = None
                if (
                    not shared._listeners
                    and not shared._lock.locked()
                    and pool.get(key) is shared
                ):
                    pool.pop(key, None)
                raise
            return
        self._transport = await _open_udp_transport(
            self, self.bind_host, self.port, join_multicast=self.join_multicast
        )

    async def send(self, msg: Mapping[str, Any], addr: Addr) -> None:
        if self._transport is None:
            raise TransportError("LAN socket not open")
        self._transport.sendto(encode(msg), addr)

    async def close(self) -> None:
        shared = self._shared
        self._shared = None
        if shared is not None:
            self._transport = None
            await shared.release(self)
            return
        if self._transport is not None:
            self._transport.close()
            self._transport = None


@dataclass(slots=True)
class AqaraLanConfig:
    host: str = ""
    port: int = LAN_PORT
    password: str | None = field(default=None, repr=False)   # LAN key; secret
    proto: str = "1"                       # "1" (get_id_list/read_ack) or "2" (discovery/read_rsp)
    hub_model: str = ""
    timeout: float = 2.0
    read_on_start: bool = True

    def __repr__(self) -> str:  # never show the password
        return f"AqaraLanConfig(host={self.host!r}, port={self.port}, proto={self.proto!r})"


class AqaraLanTransport(Transport):
    kind = LAN_KIND

    def __init__(self, bus: EventBus, config: AqaraLanConfig, *,
                 converter: LumiLanConverter | None = None,
                 sock: LanSocket | None = None) -> None:
        super().__init__(bus)
        if not config.host:
            raise ValueError("aqara lan transport needs a host")
        self.config = config
        self.converter = converter or LAN_CONVERTER
        # Socket-level peer filter only for an IP literal; a hostname is filtered here by IP once
        # resolved, or by known sid until then (a hostname never equals ``addr[0]``).
        self.sock: LanSocket = sock or UdpLanSocket(peer_host=_ip_literal(config.host))
        self.devices: dict[str, DeviceInfo] = {}
        self.cache: dict[tuple[str, int, int], PropValue] = {}
        self.hub_sid: str | None = None
        self.token: str | None = None
        self._waiters: dict[tuple[str, str], list[asyncio.Future]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._started = False
        self._ready = False
        self._listed = False
        self._peer_ip: str | None = _ip_literal(config.host)
        self._last_seen: dict[str, float] = {}
        self._next_stale_check = 0.0
        self._clock: Callable[[], float] = time.monotonic

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        if self._started:
            await self.stop()
        self.sock.on_message(self._on_message)
        self.health.state = "connecting"
        await self.sock.open()
        self._started = True
        self._listed = False
        try:
            listed = await self._bootstrap()
        except BaseException as exc:
            self._started = False
            for futs in self._waiters.values():
                for f in futs:
                    if not f.done():
                        f.cancel()
            self._waiters.clear()
            bg = list(self._bg_tasks)
            self._bg_tasks.clear()
            for t in bg:
                t.cancel()
            try:
                if bg:
                    await asyncio.gather(*bg, return_exceptions=True)
            finally:
                try:
                    await self.sock.close()
                finally:
                    if not isinstance(exc, asyncio.CancelledError):
                        self.health.state = "error"
            raise
        from unihome.net.engine import spawn_bg_task

        if listed:
            self._mark_listed()
        else:
            # Hub not answering yet (cold boot, Wi-Fi not up, DNS not ready):
            # keep the socket open so heartbeats/reports still register devices,
            # and keep retrying the device list in the background.
            self.health.connected = False
            self.health.state = "connecting"
            self.bus.publish(DEVICES, DevicesEvent(self.kind, list(self.devices.values()), origin=self))
            self._ready = True
        spawn_bg_task(self._bg_tasks, self._supervise(), name="aqara-lan-supervise")

    def _mark_listed(self) -> None:
        self._listed = True
        self.health.connected = True
        self.health.state = "connected"
        self.bus.publish(DEVICES, DevicesEvent(self.kind, list(self.devices.values()), origin=self))
        self._ready = True

    async def _supervise(self) -> None:
        """Retry the device list with jittered backoff, then run the slow liveness tick."""
        delay = LIST_RETRY_MIN_S
        while self._started and not self._listed:
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            if not self._started:
                return
            try:
                ok = await self._bootstrap()
            except TransportError:
                ok = False
            if ok and self._started:
                self._mark_listed()
                break
            delay = min(delay * 2, LIST_RETRY_MAX_S)
        while self._started:
            await asyncio.sleep(SUPERVISE_TICK_S * random.uniform(0.8, 1.2))
            if not self._started:
                return
            if _ip_literal(self.config.host) is None:
                # Follow DHCP moves of a hostname-configured hub; keep the last IP on failure.
                with contextlib.suppress(TransportError):
                    await self._resolve_peer()
            self._expire_stale(self._clock())

    async def _resolve_peer(self) -> None:
        """Resolve ``config.host`` to an IPv4 address off the event loop."""
        host = self.config.host
        ip = _ip_literal(host)
        if ip is None:
            loop = asyncio.get_running_loop()
            _to = float(self.config.timeout)
            budget = min(2.0, _to) if math.isfinite(_to) and _to > 0 else 2.0
            try:
                # A broken resolver can retry for tens of seconds; never hold up start() on it.
                async with asyncio.timeout(budget):
                    infos = await loop.getaddrinfo(
                        host, self.config.port, family=socket.AF_INET, type=socket.SOCK_DGRAM
                    )
            except TimeoutError:
                self._record_error("timeout resolving hub host")
                raise TransportError("aqara lan: timeout resolving hub host") from None
            except OSError as exc:
                self._record_error(exc)
                raise TransportError(f"aqara lan: cannot resolve hub host: {exc}") from exc
            if not infos:
                self._record_error("no address for hub host")
                raise TransportError("aqara lan: no address for hub host")
            ip = str(infos[0][4][0])
        self._peer_ip = ip
        if isinstance(self.sock, UdpLanSocket):
            self.sock._peer_host = ip

    async def _bootstrap(self) -> bool:
        """Resolve the hub, list sub-devices and read them. ``False`` on a hub/DNS failure."""
        try:
            await self._resolve_peer()
            sids = await self._list_sids()
        except TransportError as exc:
            _LOG.debug("aqara lan: device list not available yet: %s", exc)
            return False
        if self.config.read_on_start and sids:
            sem = asyncio.Semaphore(8)

            async def _read_initial(sid: str) -> None:
                async with sem:
                    if not self._started:
                        return
                    try:
                        await self._read(sid)
                    except TransportError:
                        _LOG.debug("aqara lan: no read reply for %s", sid)

            from unihome.net.engine import spawn_bg_task

            tasks = [
                t
                for sid in sids
                if (t := spawn_bg_task(self._bg_tasks, _read_initial(sid))) is not None
            ]
            if tasks:
                _to = float(self.config.timeout)
                budget = min(0.8, max(0.05, _to)) if math.isfinite(_to) else 0.8
                await asyncio.wait(tasks, timeout=budget)
        return True

    async def stop(self) -> None:
        self._started = False
        self._ready = False
        self._listed = False
        for futs in self._waiters.values():
            for f in futs:
                if not f.done():
                    f.cancel()
        self._waiters.clear()
        bg = list(self._bg_tasks)
        self._bg_tasks.clear()
        for t in bg:
            t.cancel()
        try:
            if bg:
                await asyncio.gather(*bg, return_exceptions=True)
        finally:
            try:
                await self.sock.close()
            finally:
                self.health.connected = False
                self.health.state = "idle"

    # -- discovery ---------------------------------------------------------
    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices.values())

    def can_reach(self, did: str) -> bool:
        return did in self.devices

    # -- control -----------------------------------------------------------
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        self._require()
        for did in dict.fromkeys(k.did for k in keys):
            if did in self.devices:
                with contextlib.suppress(TransportError):
                    await self._read(lan_sid(did))
        out = []
        for k in keys:
            pv = self.cache.get((k.did, k.siid, k.piid))
            out.append(pv if pv is not None else PropValue(key=k, value=None, code=-1, source=self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        self._require()
        if not self.config.password:
            raise NotSupported("aqara lan: no LAN password configured; read-only")
        if not self.token:
            raise TransportError("aqara lan: no heartbeat token yet")
        try:
            key = lan_key(self.config.password, self.token)
        except ValueError as exc:
            raise NotSupported(f"aqara lan: {exc}") from exc
        by_did: dict[str, list[PropValue]] = {}
        for v in values:
            by_did.setdefault(v.key.did, []).append(v)
        out: dict[tuple[str, int, int], PropValue] = {}

        async def _write_did(did: str, vs: list[PropValue]) -> None:
            dev = self.devices.get(did)
            msg = self.converter.encode_set(did, vs, device=dev)
            if self.config.proto == "2":
                frame = {"cmd": "write", "sid": msg["sid"], "key": key, "params": msg["params"]}
            else:
                data = dict(msg["data"])
                data["key"] = key
                frame = {"cmd": "write", "sid": msg["sid"], "data": dumps_compact(data)}
                if "model" in msg:
                    frame["model"] = msg["model"]
            ack_cmd = "write_rsp" if self.config.proto == "2" else "write_ack"
            reply = await self._request(frame, ack_cmd, msg["sid"])
            attrs = lan_attrs(reply)
            err = attrs.get("error") or reply.get("error")
            decoded_props, _ = (
                self.converter.decode(reply, device=dev, attrs=attrs) if not err else ([], [])
            )
            decoded_by_key = {(p.key.did, p.key.siid, p.key.piid): p for p in decoded_props}
            for v in vs:
                tup = (v.key.did, v.key.siid, v.key.piid)
                if err:
                    out[tup] = PropValue(key=v.key, value=v.value, code=-1, source=self.kind)
                else:
                    pv = decoded_by_key.get(tup)
                    if pv is None:
                        pv = PropValue(key=v.key, value=v.value, code=0, source=self.kind)
                        if tup in self.cache or len(self.cache) < MAX_CACHE_ENTRIES:
                            self.cache[tup] = pv
                    out[tup] = pv

        if len(by_did) == 1:
            did, vs = next(iter(by_did.items()))
            await _write_did(did, vs)
        else:
            outcomes = await asyncio.gather(
                *(_write_did(did, vs) for did, vs in by_did.items()),
                return_exceptions=True,
            )
            for err in outcomes:
                if isinstance(err, BaseException):
                    raise err
        return [out[(v.key.did, v.key.siid, v.key.piid)] for v in values]

    async def call_action(self, call: ActionCall) -> dict:
        raise NotSupported("aqara lan has no actions")

    @property
    def supports_push(self) -> bool:
        return True

    def has_push(self, did: str) -> bool:
        return bool(self._started and self.can_reach(did))

    # -- internals ---------------------------------------------------------
    def _require(self) -> None:
        if not self._started:
            raise TransportError("aqara lan transport not started")

    @property
    def _addr(self) -> Addr:
        if self._peer_ip is None:
            raise TransportError("aqara lan: hub host not resolved yet")
        return (self._peer_ip, self.config.port)

    async def _list_sids(self) -> list[str]:
        if self.config.proto == "2":
            reply = await self._request({"cmd": "discovery"}, "discovery_rsp", None)
            sids = []
            for item in reply.get("dev_list") or []:
                if isinstance(item, Mapping) and isinstance(item.get("sid"), str):
                    if self._register(item["sid"], item.get("model")) is not None:
                        sids.append(item["sid"])
        else:
            reply = await self._request({"cmd": "get_id_list"}, "get_id_list_ack", None)
            data = reply.get("data")
            if isinstance(data, str):
                try:
                    data = _jsonwire.loads(data)
                except ValueError:
                    data = []
            sids = []
            for s in data or []:
                if isinstance(s, str) and self._register(s, None) is not None:
                    sids.append(s)
        if isinstance(reply.get("sid"), str):
            self.hub_sid = reply["sid"]
        if isinstance(reply.get("token"), str):
            self.token = reply["token"]
        return sids

    async def _read(self, sid: str) -> dict[str, Any]:
        ack = "read_rsp" if self.config.proto == "2" else "read_ack"
        return await self._request({"cmd": "read", "sid": sid}, ack, sid)

    async def _request(self, msg: Mapping[str, Any], ack: str, sid: str | None) -> dict[str, Any]:
        key = (ack, sid or "*")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(key, []).append(fut)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        try:
            addr = self._addr
            try:
                await self.sock.send(msg, addr)
            except OSError as exc:
                self._record_error(exc)
                raise TransportError(f"aqara lan: send failed: {exc}") from exc
            reply = await asyncio.wait_for(fut, self.config.timeout)
        except TimeoutError:
            self._record_error(f"timeout waiting for {ack}")
            raise TransportError(f"aqara lan: timeout waiting for {ack}") from None
        finally:
            lst = self._waiters.get(key)
            if lst and fut in lst:
                lst.remove(fut)
                if not lst:
                    self._waiters.pop(key, None)
        self._record_rtt((loop.time() - t0) * 1000, alpha=0.2, clock=loop.time)
        return reply

    def _register(self, sid: str, short_model: Any) -> DeviceInfo | None:
        did = lan_did(sid)
        dev = self.devices.get(did)
        full = self.converter.model_of({"model": short_model}, dev) if short_model else ""
        if dev is None:
            if len(self.devices) >= MAX_DEVICES:
                return None
            dev = DeviceInfo(did=did, model=full, parent_did=lan_did(self.hub_sid) if self.hub_sid else None,
                             protocol="zigbee", online=None, extra={"lan_sid": sid})
            self.devices[did] = dev
            if self._ready:
                self.bus.publish(DEVICES, DevicesEvent(self.kind, [dev], origin=self))
        elif full and not dev.model:
            dev.model = full
            if self._ready:
                self.bus.publish(DEVICES, DevicesEvent(self.kind, [dev], origin=self))
        return dev

    def _on_message(self, msg: dict[str, Any], addr: Addr) -> None:
        # Only trust frames from our hub (multicast is shared by every hub on the LAN).
        cmd = msg.get("cmd")
        sid = msg.get("sid") if isinstance(msg.get("sid"), str) else None
        if self._peer_ip is None:
            # Hub host not resolved yet: accept only our hub's and known sub-devices' sids.
            if sid is None or not (sid == self.hub_sid or lan_did(sid) in self.devices):
                return
        elif addr[0] != self._peer_ip:
            return
        # Only the hub's own heartbeat carries a token; sub-device heartbeats do not.
        if cmd == "heartbeat" and isinstance(msg.get("token"), str):
            if self.hub_sid is None and sid:
                self.hub_sid = sid
            if sid is None or sid == self.hub_sid:
                self.token = msg["token"]
                now = self._clock()
                if now >= self._next_stale_check:
                    self._next_stale_check = now + STALE_CHECK_S
                    self._expire_stale(now)
        cmd_s = str(cmd)
        waiter_keys = ((cmd_s, sid), (cmd_s, "*")) if sid else ((cmd_s, "*"),)
        for key in waiter_keys:
            for fut in self._waiters.get(key, ()):
                if not fut.done():
                    fut.set_result(msg)
        if sid and sid != self.hub_sid and cmd in ("report", "read_ack", "read_rsp", "heartbeat",
                                                  "write_ack", "write_rsp"):
            try:
                self._ingest(sid, msg)
            except Exception as exc:
                _LOG.debug("aqara lan ingest failed for %s: %s", sid, exc)

    def _ingest(self, sid: str, msg: dict[str, Any]) -> None:
        dev = self._register(sid, msg.get("model"))
        if dev is None:
            return
        attrs = lan_attrs(msg)
        attrs.pop("key", None)
        if attrs:
            stored = dev.extra.setdefault("lan_attrs", {})
            for k, v in attrs.items():
                if k in stored or len(stored) < MAX_LAN_ATTRS:
                    stored[k] = v
        props, events = self.converter.decode(msg, device=dev, attrs=attrs)
        self._last_seen[dev.did] = self._clock()
        if dev.online is not True:
            dev.online = True
            self.bus.publish(AVAILABILITY, AvailEvent(dev.did, True, self.kind, origin=self))
        for pv in props:
            ckey = (pv.key.did, pv.key.siid, pv.key.piid)
            prev = self.cache.get(ckey)
            if prev is None and len(self.cache) >= MAX_CACHE_ENTRIES:
                continue
            self.cache[ckey] = pv
            if prev is None or prev.value != pv.value or type(prev.value) is not type(pv.value):
                self.bus.publish(PROP, pv)
        for ev in events:
            self.bus.publish(EVENT, ev)

    def _expire_stale(self, now: float) -> None:
        """Mark sub-devices offline that have been silent for several heartbeat periods."""
        for did, seen in tuple(self._last_seen.items()):
            dev = self.devices.get(did)
            if dev is None:
                self._last_seen.pop(did, None)
                continue
            if dev.online is not True:
                continue
            limit = BATTERY_STALE_S if _is_battery(dev) else MAINS_STALE_S
            if now - seen > limit:
                dev.online = False
                self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))


def _ip_literal(host: str) -> str | None:
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        return None


def _is_battery(dev: DeviceInfo) -> bool:
    # Battery sub-devices report ``voltage``; mains ones (plugs, wall switches) do not.
    attrs = dev.extra.get("lan_attrs")
    if isinstance(attrs, Mapping) and "voltage" in attrs:
        return True
    model = dev.model or ""
    return model.startswith(("lumi.sensor_", "lumi.weather"))
