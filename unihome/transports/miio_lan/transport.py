"""miio LAN transport: one shared asyncio UDP socket for all configured devices."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import itertools
import json
import logging
import random
import socket
import struct
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.net.backoff import capped_doubling
from unihome.transports.base import NotSupported, Transport, TransportError

from .protocol import (
    HEADER_LEN,
    HELLO,
    PORT,
    Codec,
    FrameError,
    decode_json,
    encode_request,
    parse_hello_reply,
)
from . import push as PU
from .roborock import (
    decode_roborock_status,
    encode_roborock_action,
    encode_roborock_set,
    is_roborock_miio,
)

_LOG = logging.getLogger(__name__)

BATCH = 16                       # MIoT props per packet
HELLO_MAX_AGE = 60.0             # re-handshake after this many idle seconds
METHOD_NOT_FOUND = (-32601, -9999, -10000)
CODE_UNMAPPED = -4004            # prop has no legacy name
CODE_MISSING = -4005             # device answer did not include this prop
EWMA_ALPHA = 0.2
UPLINK_PRUNE_THRESHOLD = 64
UPLINK_DEDUP_MAX = 512


class MiioError(TransportError):
    """Device answered with an error object."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"miio error {code}: {message}")
        self.code = code


@dataclass(eq=False)
class _Dev:
    info: DeviceInfo
    codec: Codec
    addr: tuple[str, int]
    sem: asyncio.Semaphore
    hello_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    hdr_did: int = 0
    dev_stamp: int = 0
    stamp_base: float = 0.0
    last_hello: float | None = None
    ids: Any = None
    fails: int = 0
    online: bool | None = None
    legacy: bool | None = None   # None = unknown, True = use get_prop
    legacy_map: dict[tuple[int, int], str] = field(default_factory=dict)
    legacy_rules: dict[tuple[int, int], Any] = field(default_factory=dict)   # miio2miot (PARITY P1-8)
    parallel_ok: bool = True     # False after a parallel batched get timed out (perf H5)
    # LAN push (P1-4)
    subscribed: bool = False
    sub_ts: int = 0
    wildcard: bool = False
    sub_busy: bool = False
    sub_unsupported: bool = False
    last_seen: float = 0.0
    dead_until: float = 0.0      # cooldown after repeated initial timeouts (non-miio host)
    rpc_fails: int = 0
    rpc_backoff_until: float = 0.0
    rpc_ok: int = 0
    rpc_unsupported: bool = False
    rpc_unsupported_until: float = 0.0
    batch_size: int = BATCH
    is_roborock: bool = False
    ka_task: Any = None
    seen_ev: asyncio.Event = field(default_factory=asyncio.Event)

    def stamp(self, now: float) -> int:
        return self.dev_stamp + int(now - self.stamp_base) + 1


def _loop_time() -> float:
    try:
        return asyncio.get_running_loop().time()
    except RuntimeError:
        return time.monotonic()


def _norm_ip(ip: str | None) -> str | None:
    if not ip:
        return None
    try:
        return str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        return None


def _legacy_map(info: DeviceInfo) -> dict[tuple[int, int], str]:
    raw = info.extra.get("miio_legacy_map") or {}
    out: dict[tuple[int, int], str] = {}
    for k, name in raw.items():
        if isinstance(k, tuple):
            s, p = k
        else:
            s, _, p = str(k).partition(".")
        out[(int(s), int(p))] = str(name)
    return out


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, owner: MiioLanTransport) -> None:
        self.owner = owner

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.owner._on_datagram(data, (addr[0], addr[1]))

    def error_received(self, exc: Exception) -> None:
        _LOG.debug("miio socket error: %s", exc)


class MiioLanTransport(Transport):
    """MIoT over miio LAN.

    Devices come from config: ``DeviceInfo`` with ``ip`` and ``token``.
    Optional ``extra`` keys: ``miio_port`` (default 54321), ``miio_legacy``
    (force legacy ``get_prop``), ``miio_legacy_map`` ({"siid.piid": name}).
    """

    kind = TransportKind.MIIO_LAN

    def __init__(
        self,
        bus: EventBus,
        devices: Iterable[DeviceInfo] = (),
        *,
        bind_host: str = "0.0.0.0",
        timeout: float = 1.0,
        max_timeout: float = 4.0,
        retries: int = 2,
        retry_delay: float = 0.1,
        max_inflight: int = 1,
        offline_after: int = 2,
        subscribe: bool = False,
        client_id: str | int | None = None,
    ) -> None:
        super().__init__(bus)
        self.bind_host = bind_host
        self.timeout = timeout
        self.max_timeout = max_timeout
        self.retries = retries
        self.retry_delay = retry_delay
        self.max_inflight = max(1, max_inflight)
        self.offline_after = max(1, offline_after)
        self._devs: dict[str, _Dev] = {}
        self._by_addr: dict[tuple[str, int], list[_Dev]] = {}
        self._by_did_int: dict[int, _Dev] = {}
        self._ip_missing: dict[int, DeviceInfo] = {}
        self._pending: dict[tuple[tuple[str, int], int], asyncio.Future] = {}
        self._hello_wait: dict[tuple[tuple[str, int], str], asyncio.Future] = {}
        self._udp: asyncio.DatagramTransport | None = None
        self._configured = list(devices)
        # LAN push subscription (backlog P1-4): the subscriber id is the persistent install id
        # when one is given, so devices keep recognising us across restarts
        self.subscribe = bool(subscribe)
        self.subscriber = PU.subscriber_id(client_id)
        self._probe = PU.build_probe(self.subscriber) if self.subscribe else HELLO
        self._seen_uplink: dict[tuple[str, int], float] = {}
        self._last_uplink_prune: float = 0.0
        self._last_rediscover: float = 0.0
        self._tasks: set[asyncio.Task] = set()

    @property
    def supports_push(self) -> bool:
        return self.subscribe

    def has_push(self, did: str) -> bool:
        """Push is live for this device right now (else it still needs polling)."""
        dev = self._devs.get(did)
        return bool(dev is not None and dev.subscribed and dev.online is not False)

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._udp is not None:
            return
        loop = asyncio.get_running_loop()
        self._udp, _ = await loop.create_datagram_endpoint(
            lambda: _Proto(self), local_addr=(self.bind_host, 0))
        for info in self._configured:
            self.add_device(info)
        self._configured.clear()
        self.health.connected = True
        self.health.state = "connected"
        if self.subscribe:
            for dev in self._devs.values():
                self._start_keepalive(dev)
        if self._ip_missing:
            self._spawn(self.rediscover_stale())

    async def stop(self) -> None:
        tasks = [t for t in self._tasks if not t.done()]
        for dev in self._devs.values():
            if dev.ka_task is not None:
                tasks.append(dev.ka_task)
                dev.ka_task = None
            dev.subscribed = False
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        for fut in itertools.chain(self._pending.values(), self._hello_wait.values()):
            if not fut.done():
                fut.set_exception(TransportError("transport stopped"))
        self._pending.clear()
        self._hello_wait.clear()
        self._ip_missing.clear()
        self._seen_uplink.clear()
        self._last_uplink_prune = 0.0
        self.health.connected = False
        self.health.state = "idle"

    @property
    def local_addr(self) -> tuple[str, int] | None:
        return self._udp.get_extra_info("sockname")[:2] if self._udp else None

    # ------------------------------------------------------------ devices
    def add_device(self, info: DeviceInfo) -> bool:
        """Register a configured device. Returns False if ip/token unusable."""
        if self._udp is None:
            self._configured.append(info)
            return True
        if (
            info.did.startswith("blt.")
            or info.parent_did
            or (info.protocol or "").strip().lower() in ("ble", "bt", "mesh", "zigbee", "subdevice")
        ):
            return False
        ip = _norm_ip(info.ip)
        if ip is None:
            if info.token and info.did.isdigit():
                try:
                    Codec(info.token)
                except ValueError:
                    _LOG.warning("miio %s: invalid token (redacted)", info.did)
                    return False
                self._ip_missing[int(info.did)] = info
            return False
        if not info.token:
            return False
        try:
            codec = Codec(info.token)
        except ValueError:
            _LOG.warning("miio %s: invalid token (redacted)", info.did)
            return False
        self.remove_device(info.did)
        addr = (ip, int(info.extra.get("miio_port", PORT)))
        dev = _Dev(info=info, codec=codec, addr=addr,
                   sem=asyncio.Semaphore(self.max_inflight),
                   ids=itertools.count(random.randint(1, 1000)),
                   legacy=True if info.extra.get("miio_legacy") else None,
                   legacy_map=_legacy_map(info),
                   is_roborock=is_roborock_miio(info.model))
        if not dev.legacy_map and not dev.is_roborock:
            # PARITY P1-8: shipped miio -> MIoT map for this model (hass-xiaomi-miot data)
            from unihome.core.customizes.miio2miot import for_model

            mm = for_model(info.model)
            if mm is not None:
                dev.legacy_rules = dict(mm.rules)
                dev.legacy_map = {k: r.prop for k, r in mm.rules.items()}
        self._devs[info.did] = dev
        self._by_addr.setdefault(addr, []).append(dev)
        if info.did.isdigit():
            self._by_did_int[int(info.did)] = dev
        if self.subscribe:
            self._start_keepalive(dev)
        return True

    def remove_device(self, did: str) -> None:
        if did.isdigit():
            self._ip_missing.pop(int(did), None)
        dev = self._devs.pop(did, None)
        if dev is not None:
            if did.isdigit():
                self._by_did_int.pop(int(did), None)
            peers = self._by_addr.get(dev.addr)
            if peers is not None:
                peers[:] = [d for d in peers if d is not dev]
                if not peers:
                    self._by_addr.pop(dev.addr, None)
            if dev.ka_task is not None:
                dev.ka_task.cancel()
                dev.ka_task = None

    def _rehome_dev(self, dev: _Dev, new_addr: tuple[str, int]) -> None:
        """Update device IP/port in-place when its DID answers HELLO from a new DHCP IP."""
        old_addr = dev.addr
        if old_addr == new_addr:
            return
        peers = self._by_addr.get(old_addr)
        if peers is not None:
            peers[:] = [d for d in peers if d is not dev]
            if not peers:
                self._by_addr.pop(old_addr, None)
        dev.addr = new_addr
        dev.info.ip = new_addr[0]
        dev.dead_until = 0.0
        dev.fails = 0
        dev.rpc_unsupported = False
        dev.rpc_unsupported_until = 0.0
        dev.rpc_fails = 0
        dev.rpc_backoff_until = 0.0
        self._by_addr.setdefault(new_addr, []).append(dev)
        _LOG.info("miio %s (%s): re-homed LAN IP %s -> %s", dev.info.did, dev.info.model, old_addr[0], new_addr[0])

    def _broadcast_targets(self, extra_addr: str = "255.255.255.255") -> list[str]:
        """Subnet ``/24`` broadcast addresses for known private IPv4 devices, then ``extra_addr``."""
        targets: list[str] = []
        seen: set[str] = set()
        for d in self._devs.values():
            try:
                addr = ipaddress.ip_address(str(d.addr[0]).strip())
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Address) and addr.is_private and not addr.is_loopback:
                bcast = str(ipaddress.IPv4Network(f"{addr}/24", strict=False).broadcast_address)
                if bcast not in seen:
                    seen.add(bcast)
                    targets.append(bcast)
        if extra_addr and extra_addr not in seen:
            targets.append(extra_addr)
        return targets

    async def rediscover_stale(
        self,
        broadcast_addr: str = "255.255.255.255",
        *,
        min_interval: float = 0.0,
    ) -> int:
        """Broadcast UDP HELLO packets when stale/offline or IP-missing devices need discovery."""
        if self._udp is None:
            return 0
        now = time.monotonic()
        if min_interval > 0.0 and self._last_rediscover > 0.0 and (now - self._last_rediscover) < min_interval:
            return 0
        stale = [d for d in self._devs.values() if d.online is False or d.last_seen == 0.0]
        count = len(stale) + len(self._ip_missing)
        if count == 0:
            return 0
        self._last_rediscover = now
        sock = self._udp.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError, AttributeError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        targets = self._broadcast_targets(broadcast_addr) or ("255.255.255.255",)
        for target in targets:
            with contextlib.suppress(OSError):
                self._udp.sendto(HELLO, (target, PORT))
        return count

    async def list_devices(self) -> list[DeviceInfo]:
        out = []
        for dev in self._devs.values():
            dev.info.online = dev.online
            out.append(dev.info)
        return out

    def can_reach(self, did: str) -> bool:
        if self._udp is None:
            return False
        dev = self._devs.get(did)
        if dev is None:
            return False
        now = time.monotonic()
        if dev.rpc_unsupported:
            if dev.rpc_unsupported_until and now >= dev.rpc_unsupported_until:
                dev.rpc_unsupported = False
                dev.rpc_unsupported_until = 0.0
                dev.rpc_fails = 0
            else:
                return False
        if self.subscribe and (dev.online is False or dev.last_seen == 0.0):
            return False
        if dev.dead_until and now < dev.dead_until:
            return False
        if dev.rpc_backoff_until and now < dev.rpc_backoff_until:
            return False
        return True

    # ------------------------------------------------------------ socket
    def _match_dev(self, addr: tuple[str, int], hdr_did: int | None) -> _Dev | None:
        devs = self._by_addr.get(addr) or ()
        if not devs:
            return None
        if len(devs) == 1:
            return devs[0]
        if hdr_did is not None:
            for d in devs:
                if d.info.did.isdigit() and int(d.info.did) == hdr_did:
                    return d
        return None

    def _on_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) == HEADER_LEN:
            reply = parse_hello_reply(data)
            if reply is None:
                return
            now = _loop_time()
            dev: _Dev | None = None
            if reply.did in self._ip_missing and _norm_ip(addr[0]) is not None:
                pending_info = self._ip_missing.pop(reply.did)
                discovered = replace(pending_info, ip=addr[0])
                if self.add_device(discovered):
                    dev = self._devs.get(discovered.did)
                    if dev is not None:
                        if "miio_port" not in discovered.extra and dev.addr != addr:
                            self._rehome_dev(dev, addr)
                        dev.last_seen = now
                        dev.hdr_did = reply.did
                        dev.dev_stamp = reply.stamp
                        dev.stamp_base = now
                        dev.last_hello = now
                        dev.online = True
                        dev.seen_ev.set()
                        self.bus.publish(DEVICES, (self.kind, [discovered]))
                        self.bus.publish(AVAILABILITY, (discovered.did, True, self.kind))
            else:
                dev = self._match_dev(addr, reply.did)
                if dev is None:
                    cand = self._by_did_int.get(reply.did)
                    if cand is not None and addr != cand.addr:
                        self._rehome_dev(cand, addr)
                        dev = cand
                if dev is not None:
                    dev.last_seen = now
                    dev.seen_ev.set()
            fut = (
                self._hello_wait.get((addr, dev.info.did))
                if dev is not None
                else None
            )
            if fut is not None and not fut.done():
                fut.set_result(reply)
            if self.subscribe and dev is not None:
                self._on_probe_reply(dev, data, reply)
            return
        if len(data) < HEADER_LEN:
            return
        hdr_did = struct.unpack_from(">I", data, 8)[0]
        dev = self._match_dev(addr, hdr_did)
        if dev is None:
            return
        try:
            _did, _stamp, plain = dev.codec.unpack(data)
            msg = decode_json(plain)
        except FrameError as exc:
            _LOG.debug("miio %s: dropped frame (%s)", dev.info.did, exc)
            return
        mid = msg.get("id") if isinstance(msg, dict) else None
        if not isinstance(mid, int) or isinstance(mid, bool):
            return  # ids are ints we chose; anything else is noise or spoofed
        if self.subscribe and PU.is_uplink(msg):
            self._on_uplink(dev, mid, msg)
            return
        dev.last_seen = _loop_time()
        dev.seen_ev.set()
        fut = self._pending.get((addr, mid))
        if fut is not None and not fut.done():
            fut.set_result(msg)

    def _send(self, pkt: bytes, addr: tuple[str, int]) -> None:
        if self._udp is None:
            raise TransportError("transport not started")
        self._udp.sendto(pkt, addr)

    # ------------------------------------------------------------ LAN push (P1-4)
    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _start_keepalive(self, dev: _Dev) -> None:
        if dev.ka_task is None or dev.ka_task.done():
            dev.ka_task = asyncio.get_running_loop().create_task(self._keepalive(dev))

    def _on_probe_reply(self, dev: _Dev, data: bytes, reply: Any) -> None:
        now = _loop_time()
        dev.last_seen = now
        dev.seen_ev.set()
        # keep the stamp fresh for the next request (the device clock moves on)
        dev.hdr_did, dev.dev_stamp, dev.stamp_base = reply.did, reply.stamp, now
        dev.last_hello = now
        st = PU.parse_sub_status(data)
        if st is None:
            return
        dev.wildcard = st.wildcard
        if st.needs_subscribe(dev.sub_ts, dev.subscribed) and not dev.sub_busy and not dev.sub_unsupported:
            if dev.subscribed:
                _LOG.info("miio %s: LAN subscription lapsed, renewing", dev.info.did)
            dev.subscribed = False
            self._spawn(self._subscribe(dev))

    async def _subscribe(self, dev: _Dev) -> bool:
        if dev.sub_busy or dev.sub_unsupported:
            return False
        dev.sub_busy = True
        try:
            ts = int(time.time())
            try:
                res = await self._request(dev, PU.M_SUB, PU.sub_params(self.subscriber, ts), count_error=False)
            except TransportError as exc:
                _LOG.debug("miio %s: subscribe unsupported/failed (%s)", dev.info.did, exc)
                dev.sub_unsupported = True
                return False
            if not PU.sub_ok(res):
                _LOG.debug("miio %s: subscribe refused", dev.info.did)
                dev.sub_unsupported = True
                return False
            dev.subscribed, dev.sub_ts = True, ts
            _LOG.info("miio %s: LAN push subscribed", dev.info.did)
            return True
        finally:
            dev.sub_busy = False

    def _on_uplink(self, dev: _Dev, mid: int, msg: dict) -> None:
        now = _loop_time()
        dev.last_seen = now
        dev.seen_ev.set()
        self._mark(dev, True)
        if (
            len(self._seen_uplink) > UPLINK_PRUNE_THRESHOLD
            or (now - self._last_uplink_prune) >= PU.DUP_WINDOW
        ):
            self._last_uplink_prune = now
            expired = [k for k, t in self._seen_uplink.items() if now - t > PU.DUP_WINDOW]
            for k in expired:
                del self._seen_uplink[k]
        key = (dev.info.did, mid)
        prev_ts = self._seen_uplink.pop(key, None)
        dup = prev_ts is not None and (now - prev_ts) <= PU.DUP_WINDOW
        self._seen_uplink[key] = now
        while len(self._seen_uplink) > UPLINK_DEDUP_MAX:
            del self._seen_uplink[next(iter(self._seen_uplink))]
        try:
            pkt = dev.codec.pack(dev.hdr_did, dev.stamp(now), json.dumps(PU.ack(mid)).encode())
            self._send(pkt, dev.addr)
        except (TransportError, OSError):
            pass
        if dup:
            return
        props, events = PU.parse_uplink(dev.info.did, msg, self.kind)
        for pv in props:
            self.bus.publish(PROP, pv)
        for ev in events:
            self.bus.publish(EVENT, ev)

    async def _keepalive(self, dev: _Dev) -> None:
        """Probe the device; mark it offline (subscription lapsed) after 1 + 3 silent probes."""
        loop = asyncio.get_running_loop()
        interval = PU.KA_MIN / 2
        while True:
            answered = False
            for _ in range(1 + PU.FAST_PINGS):
                before = dev.last_seen
                dev.seen_ev.clear()
                try:
                    self._send(self._probe, dev.addr)
                except (TransportError, OSError):
                    pass
                deadline = loop.time() + PU.FAST_PING
                while dev.last_seen == before:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(dev.seen_ev.wait(), timeout=remaining)
                    if dev.last_seen == before:
                        dev.seen_ev.clear()
                if dev.last_seen != before:
                    answered = True
                    break
            if answered:
                self._mark(dev, True)
                if self._ip_missing and (time.monotonic() - self._last_rediscover) >= 60.0:
                    self._spawn(self.rediscover_stale(min_interval=60.0))
                interval = PU.next_keepalive(interval)
                # uplink traffic also proves liveness: wait from the last packet seen
                while True:
                    wait = dev.last_seen + interval - loop.time()
                    if wait <= 0:
                        break
                    await asyncio.sleep(wait)
            else:
                if dev.subscribed:
                    _LOG.info("miio %s: no keepalive answer; LAN push off until it returns", dev.info.did)
                was_offline = dev.online is False
                dev.subscribed = False
                if dev.last_seen == 0.0:
                    dev.dead_until = max(dev.dead_until, time.monotonic() + 300.0)
                    dev.fails = max(dev.fails, self.offline_after)
                    if not was_offline:
                        dev.online = False
                        self.bus.publish(AVAILABILITY, (dev.info.did, False, self.kind))
                    if (time.monotonic() - self._last_rediscover) >= 30.0:
                        self._spawn(self.rediscover_stale(min_interval=30.0))
                else:
                    dev.fails = max(dev.fails, self.offline_after - 1)
                    if not was_offline:
                        self._mark(dev, False, "keepalive: no answer")
                interval = min(300.0, max(PU.KA_MIN, interval * 2)) if was_offline else PU.KA_MIN
                await asyncio.sleep(interval)

    async def _hello(self, dev: _Dev, timeout: float) -> None:
        async with dev.hello_lock:
            loop = asyncio.get_running_loop()
            if dev.last_hello is not None and loop.time() - dev.last_hello < HELLO_MAX_AGE:
                return
            key = (dev.addr, dev.info.did)
            fut = loop.create_future()
            self._hello_wait[key] = fut
            try:
                t0 = loop.time()
                self._send(self._probe, dev.addr)
                reply = await asyncio.wait_for(fut, timeout)
            finally:
                if self._hello_wait.get(key) is fut:
                    del self._hello_wait[key]
            now = loop.time()
            self._rtt(now - t0)
            dev.hdr_did = reply.did
            dev.dev_stamp = reply.stamp
            dev.stamp_base = now
            dev.last_hello = now

    def _rtt(self, seconds: float) -> None:
        self._record_rtt(seconds * 1000.0, alpha=EWMA_ALPHA, clock=None)

    def _mark(self, dev: _Dev, ok: bool, err: str = "") -> None:
        if ok:
            dev.fails = 0
            dev.dead_until = 0.0
            self.health.last_ok = time.time()
            if dev.rpc_ok > 0:
                self.health.last_error = ""
            if dev.online is not True:
                dev.online = True
                self.bus.publish(AVAILABILITY, (dev.info.did, True, self.kind))
            return
        dev.fails += 1
        self.health.last_error = err
        if dev.fails >= self.offline_after:
            if dev.last_seen == 0.0:
                dev.dead_until = time.monotonic() + 300.0
            if dev.online is not False:
                dev.online = False
                self.bus.publish(AVAILABILITY, (dev.info.did, False, self.kind))
                if self.subscribe and self._udp is not None and (time.monotonic() - self._last_rediscover) >= 60.0:
                    try:
                        loop = asyncio.get_running_loop()
                        t = loop.create_task(self.rediscover_stale(min_interval=60.0))
                        self._tasks.add(t)
                        t.add_done_callback(self._tasks.discard)
                    except RuntimeError:
                        pass

    async def request(self, did: str, method: str, params: Any = None) -> Any:
        """Send one miio RPC and return its ``result``. Retries on timeout."""
        dev = self._devs.get(did)
        if dev is None:
            raise NotSupported(f"miio: unknown device {did}")
        return await self._request(dev, method, [] if params is None else params)

    async def _request(self, dev: _Dev, method: str, params: Any, *, retry: bool = True, count_error: bool = True) -> Any:
        """Send one RPC. With ``retry=False`` (non-idempotent calls such as
        actions) the RPC itself is sent at most once; only the handshake that
        precedes it may be retried, because nothing reached the device then."""
        loop = asyncio.get_running_loop()
        timeout = self.timeout
        last = "timeout"
        quiet_probe = False
        async with dev.sem:
            for attempt in range(self.retries + 1):
                sent = False
                if attempt:
                    if quiet_probe and attempt > 1:
                        break
                    await asyncio.sleep(capped_doubling(self.retry_delay, float("inf"), attempt - 1))
                    dev.last_hello = None  # device may have rebooted: resync stamp
                try:
                    await self._hello(dev, timeout)
                    mid = next(dev.ids) % 2_000_000_000 or 1
                    pkt = dev.codec.pack(dev.hdr_did, dev.stamp(loop.time()),
                                         encode_request(mid, method, params))
                    key = (dev.addr, mid)
                    fut = loop.create_future()
                    self._pending[key] = fut
                    try:
                        t0 = loop.time()
                        sent = True
                        self._send(pkt, dev.addr)
                        msg = await asyncio.wait_for(fut, timeout)
                    finally:
                        self._pending.pop(key, None)
                    if count_error:
                        self._rtt(loop.time() - t0)
                except (TimeoutError, OSError) as exc:
                    last = f"{method}: {type(exc).__name__}"
                    quiet_probe = self.subscribe and count_error and dev.rpc_ok == 0 and dev.last_hello is not None
                    if count_error and not quiet_probe and not self.subscribe:
                        self.health.errors += 1
                    timeout = min(timeout * 2, self.max_timeout)
                    if sent and not retry:
                        break  # the device may have run it already: never resend
                    continue
                dev.rpc_ok += 1
                dev.rpc_fails = 0
                dev.rpc_backoff_until = 0.0
                dev.rpc_unsupported = False
                if count_error:
                    self._mark(dev, True)
                err = msg.get("error")
                if err:
                    if isinstance(err, dict):
                        raise MiioError(int(err.get("code", -1)), str(err.get("message", "")))
                    raise MiioError(-1, str(err))
                return msg.get("result")
        if quiet_probe:
            dev.rpc_fails += 1
            if dev.rpc_fails >= 2:
                dev.rpc_unsupported = True
                dev.rpc_unsupported_until = time.monotonic() + 1800.0
                _LOG.info(
                    "miio %s (%s): answered hello but ignored encrypted RPC; backing off for 30m",
                    dev.info.did, dev.info.model,
                )
        elif count_error:
            if self.subscribe:
                self.health.errors += 1
            dev.rpc_fails += 1
            if dev.rpc_fails >= 3:
                dev.rpc_backoff_until = time.monotonic() + min(
                    1800.0, 120.0 * (2 ** min(4, dev.rpc_fails - 3))
                )
            self._mark(dev, False, last)
        raise TransportError(f"miio {dev.info.did}: no reply ({last})")

    # ------------------------------------------------------------ MIoT
    def _devs_for(self, dids: Iterable[str]) -> dict[str, _Dev]:
        out = {}
        for did in dids:
            dev = self._devs.get(did)
            if dev is None or self._udp is None:
                raise NotSupported(f"miio: cannot reach {did}")
            out[did] = dev
        return out

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        devs = self._devs_for({k.did for k in keys})
        by_dev: dict[str, list[PropKey]] = {}
        for k in keys:
            by_dev.setdefault(k.did, []).append(k)
        parts = await asyncio.gather(*(self._get_dev(devs[d], ks) for d, ks in by_dev.items()))
        found: dict[PropKey, PropValue] = {}
        for part in parts:
            found.update(part)
        return [found[k] for k in keys]

    async def _get_dev(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        """Batched ``get_properties``, 16 props per packet.

        Packets of one call are sent together (perf H5), as many in flight as the
        device's ``max_inflight`` allows; with the default of 1 they go one after
        another as before. The first packet to a device of unknown kind goes alone,
        so a legacy device is detected before more requests reach it. If a parallel
        call fails without an answer (a device that drops packets under load), the
        device is switched to one packet at a time and the call is repeated once.
        """
        uniq = list(dict.fromkeys(keys))
        if dev.legacy:
            if dev.is_roborock:
                return await self._get_roborock(dev, uniq)
            return await self._get_legacy(dev, uniq)
        step = max(1, dev.batch_size)
        chunks = [uniq[i:i + step] for i in range(0, len(uniq), step)]
        out: dict[PropKey, PropValue] = {}
        if dev.legacy is None and len(chunks) > 1:
            first = await self._get_chunk(dev, chunks.pop(0))
            if first is None:
                if dev.is_roborock:
                    return await self._get_roborock(dev, uniq)
                return await self._get_legacy(dev, uniq)
            out.update(first)
        parallel = len(chunks) > 1 and self.max_inflight > 1 and dev.parallel_ok
        if not parallel:
            downsize_retried = False
            tried_step_1 = False
            while chunks:
                chunk = chunks.pop(0)
                try:
                    part = await self._get_chunk(dev, chunk)
                except TransportError:
                    if not downsize_retried and len(chunk) > 1 and dev.last_hello is not None:
                        downsize_retried = True
                        if len(chunk) > 4:
                            new_step = 4
                            dev.batch_size = min(dev.batch_size, 4)
                        else:
                            new_step = 1
                            tried_step_1 = True
                        pending_keys = [k for c in (chunk, *chunks) for k in c]
                        chunks = [pending_keys[i:i + new_step] for i in range(0, len(pending_keys), new_step)]
                        continue
                    raise
                if part is None:
                    if dev.is_roborock:
                        return await self._get_roborock(dev, uniq)
                    return await self._get_legacy(dev, uniq)
                if tried_step_1:
                    dev.batch_size = 1
                out.update(part)
            return out
        try:
            parts = await asyncio.gather(*(self._get_chunk(dev, c) for c in chunks))
        except MiioError:
            raise
        except TransportError:
            _LOG.info("miio %s: parallel get failed, using one packet at a time", dev.info.did)
            dev.parallel_ok = False
            return await self._get_dev(dev, keys)
        for part in parts:
            if part is None:
                if dev.is_roborock:
                    return await self._get_roborock(dev, uniq)
                return await self._get_legacy(dev, uniq)
            out.update(part)
        return out

    async def _get_chunk(self, dev: _Dev, chunk: list[PropKey]) -> dict[PropKey, PropValue] | None:
        """One ``get_properties`` packet; None means the device turned out to be legacy."""
        params = [{"did": dev.info.did, "siid": k.siid, "piid": k.piid} for k in chunk]
        legacy_probe = dev.legacy is None and (bool(dev.legacy_map) or dev.is_roborock)
        try:
            result = await self._request(dev, "get_properties", params, count_error=not legacy_probe)
        except MiioError as exc:
            if exc.code in METHOD_NOT_FOUND and legacy_probe:
                dev.legacy = True
                return None
            raise
        except TransportError:
            if legacy_probe and dev.last_hello is not None:
                dev.legacy = True
                return None
            raise
        if legacy_probe:
            self._mark(dev, True)
        dev.legacy = False
        return self._match(dev, chunk, result, with_value=True)

    def _match(self, dev: _Dev, chunk: list[PropKey], result: Any,
               *, with_value: bool) -> dict[PropKey, PropValue]:
        idx: dict[tuple[int, int], dict] = {}
        for item in result if isinstance(result, list) else ():
            if isinstance(item, dict) and "siid" in item and "piid" in item:
                idx[(int(item["siid"]), int(item["piid"]))] = item
        out = {}
        for k in chunk:
            item = idx.get((k.siid, k.piid))
            if item is None:
                out[k] = PropValue(key=k, value=None, code=CODE_MISSING, source=self.kind)
            else:
                out[k] = PropValue(key=k, value=item.get("value") if with_value else None,
                                   code=int(item.get("code", 0)), source=self.kind)
        return out

    async def _get_legacy(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        out: dict[PropKey, PropValue] = {}
        mapped = [k for k in keys if (k.siid, k.piid) in dev.legacy_map]
        for k in keys:
            if k not in mapped:
                out[k] = PropValue(key=k, value=None, code=CODE_UNMAPPED, source=self.kind)
        for i in range(0, len(mapped), BATCH):
            chunk = mapped[i:i + BATCH]
            names = [dev.legacy_map[(k.siid, k.piid)] for k in chunk]
            result = await self._request(dev, "get_prop", names)
            values = result if isinstance(result, list) else []
            for j, k in enumerate(chunk):
                if j < len(values):
                    rule = dev.legacy_rules.get((k.siid, k.piid))
                    v = rule.decode(values[j]) if rule is not None else values[j]
                    out[k] = PropValue(key=k, value=v, source=self.kind)
                else:
                    out[k] = PropValue(key=k, value=None, code=CODE_MISSING, source=self.kind)
        return out

    async def _get_roborock(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        result = await self._request(dev, "get_status", [])
        status = result[0] if isinstance(result, list) and result else result
        if not isinstance(status, dict):
            return {k: PropValue(key=k, value=None, code=CODE_MISSING, source=self.kind) for k in keys}
        return decode_roborock_status(status, keys, source=self.kind)

    async def _set_roborock(self, dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
        res: list[PropValue] = []
        for v in vals:
            plan = encode_roborock_set(v)
            if plan is None:
                res.append(PropValue(key=v.key, value=v.value, code=CODE_UNMAPPED, source=self.kind))
                continue
            method, params = plan
            try:
                result = await self._request(dev, method, params)
            except TransportError as exc:
                res.append(PropValue(key=v.key, value=v.value, code=getattr(exc, "code", None) or -1, source=self.kind))
                continue
            ok = result == "ok" or (isinstance(result, list) and result[:1] == ["ok"]) or result == 0
            res.append(PropValue(key=v.key, value=v.value, code=0 if ok else -1, source=self.kind))
        return res

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        devs = self._devs_for({v.key.did for v in values})
        by_dev: dict[str, list[PropValue]] = {}
        for v in values:
            by_dev.setdefault(v.key.did, []).append(v)

        async def one(dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
            if dev.legacy:
                if dev.is_roborock:
                    return await self._set_roborock(dev, vals)
                return await self._set_legacy(dev, vals)
            res: list[PropValue] = []
            for i in range(0, len(vals), BATCH):
                chunk = vals[i:i + BATCH]
                params = [{"did": dev.info.did, "siid": v.key.siid, "piid": v.key.piid,
                           "value": v.value} for v in chunk]
                try:
                    result = await self._request(dev, "set_properties", params)
                except MiioError as exc:
                    if exc.code in METHOD_NOT_FOUND and dev.legacy is None and (dev.legacy_rules or dev.is_roborock):
                        dev.legacy = True          # first contact was a write: learn it here
                        return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                    raise
                except TransportError:
                    if dev.legacy is None and (dev.legacy_rules or dev.is_roborock) and dev.last_hello is not None:
                        dev.legacy = True
                        return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                    raise
                got = self._match(dev, [v.key for v in chunk], result, with_value=False)
                for v in chunk:
                    pv = got[v.key]
                    res.append(PropValue(key=v.key, value=v.value, code=pv.code,
                                         source=self.kind))
            return res

        parts = await asyncio.gather(*(one(devs[d], vs) for d, vs in by_dev.items()))
        queue = {d: iter(p) for d, p in zip(by_dev, parts)}
        return [next(queue[v.key.did]) for v in values]

    async def _set_legacy(self, dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
        """Legacy write through the model's miio setter (PARITY P1-8)."""
        plans = []
        for v in vals:
            rule = dev.legacy_rules.get((v.key.siid, v.key.piid))
            plans.append(rule.encode(v.value) if rule is not None else None)
        if not any(plans):
            raise NotSupported(f"miio {dev.info.did}: legacy device, no setter for these properties")
        res: list[PropValue] = []
        for v, plan in zip(vals, plans):
            if plan is None:
                res.append(PropValue(key=v.key, value=v.value, code=CODE_UNMAPPED, source=self.kind))
                continue
            method, params = plan
            try:
                result = await self._request(dev, method, params)
            except TransportError as exc:
                res.append(PropValue(key=v.key, value=v.value, code=getattr(exc, "code", None) or -1,
                                     source=self.kind))
                continue
            ok = result == "ok" or (isinstance(result, list) and result[:1] == ["ok"]) or result == 0
            res.append(PropValue(key=v.key, value=v.value, code=0 if ok else -1, source=self.kind))
        return res

    async def _call_roborock_action(self, dev: _Dev, call: ActionCall) -> dict:
        plan = encode_roborock_action(call)
        if plan is None:
            raise NotSupported(f"miio {call.did}: unsupported roborock action {call.siid}.{call.aiid}")
        method, params = plan
        result = await self._request(dev, method, params, retry=False)
        if isinstance(result, dict):
            return result
        return {"code": 0, "out": result if isinstance(result, list) else []}

    async def call_action(self, call: ActionCall) -> dict:
        dev = self._devs_for([call.did])[call.did]
        if dev.is_roborock and dev.legacy:
            return await self._call_roborock_action(dev, call)
        params = {"did": call.did, "siid": call.siid, "aiid": call.aiid, "in": list(call.params)}
        try:
            result = await self._request(dev, "action", params, retry=False)
        except MiioError as exc:
            if exc.code in METHOD_NOT_FOUND and dev.is_roborock and dev.legacy is None:
                dev.legacy = True
                return await self._call_roborock_action(dev, call)
            raise
        if isinstance(result, dict):
            return result
        return {"code": 0, "out": result if isinstance(result, list) else []}
