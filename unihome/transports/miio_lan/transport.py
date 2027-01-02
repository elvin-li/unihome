"""miio LAN transport: one shared asyncio UDP socket for all configured devices."""
from __future__ import annotations



import asyncio
import contextlib
import contextvars
import ipaddress
import logging
import random
import re
import socket
import struct
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, EVENT, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.codes import ACTION_AMBIGUOUS_CODES, ACTION_UNSUPPORTED_CODES
from unihome.core.device_classify import is_sleepy_device_info
from unihome.core.types import (
    CLIENT_FILLED_ORIGIN,
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.net.backoff import capped_doubling
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.net.jsonwire import dumps_compact
from unihome.transports._common import (
    coerce_int,
    compute_ewma,
    is_strict_int,
    normalize_excluded,
    normalize_ip,
    parse_devices_bus_payload,
)
from unihome.transports.base import AmbiguousTransportError, NotSupported, Transport, TransportError

from .protocol import (
    HEADER_LEN,
    HELLO,
    PORT,
    Codec,
    FrameError,
    decode_json,
    encode_request,
    parse_hello_reply,
    token_bytes,
)
from . import push as PU
from .roborock import (
    decode_roborock_status,
    encode_roborock_action,
    encode_roborock_set,
    is_roborock_miio,
)

_LOG = logging.getLogger(__name__)
_REQUEST_HIGH_PRIO: contextvars.ContextVar[bool] = contextvars.ContextVar("_miio_request_high_prio", default=False)
_norm_ip = normalize_ip
_ACTION_AMBIGUOUS_CODES = ACTION_AMBIGUOUS_CODES
_ACTION_UNSUPPORTED_CODES = ACTION_UNSUPPORTED_CODES

BATCH = 10                       # MIoT props per packet
_SET_BATCH = 6                   # MIoT set_properties props per packet
HELLO_MAX_AGE = 300.0            # re-handshake after this many idle seconds
_WAKE_PROBE_THRESHOLD_S = 0.04   # follow up probe above this to bypass 802.11 DTIM sleep
METHOD_NOT_FOUND = (-32601, -9999, -10000)
CODE_UNMAPPED = -4004            # prop has no legacy name
CODE_MISSING = -4005             # device answer did not include this prop
EWMA_ALPHA = 0.2
UPLINK_PRUNE_THRESHOLD = 64
UPLINK_DEDUP_MAX = 512
_REDISCOVER_BACKOFF = (60.0, 120.0, 300.0, 900.0, 3600.0)
_SUBNET_WAKE_COOLDOWN_S = 4.0
_SUBNET_WAKE_OFFLINE_COOLDOWN_S = 60.0
_REDISCOVER_PLAIN_GRACE_S = 5.0


def _dev_broadcast_addr(dev: _Dev) -> tuple[str, int] | None:
    """Return ``(subnet_bcast_ip, port)`` for a private non-loopback IPv4 device."""
    try:
        addr = ipaddress.ip_address(str(dev.addr[0]).strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv4Address) and addr.is_private and not addr.is_loopback:
        bcast = str(ipaddress.IPv4Network(f"{addr}/24", strict=False).broadcast_address)
        return (bcast, dev.addr[1])
    return None


class _PrioritySlot:
    __slots__ = ("_high", "_sem")

    def __init__(self, sem: _PrioritySemaphore, high: bool) -> None:
        self._sem = sem
        self._high = high

    async def __aenter__(self) -> _PrioritySemaphore:
        await self._sem.acquire(high=self._high)
        return self._sem

    async def __aexit__(self, *exc: Any) -> None:
        self._sem.release()


class _PrioritySemaphore:
    """Two-level semaphore keeping ``max_inflight`` while prioritizing interactive commands."""

    __slots__ = ("_high", "_low", "_value")

    def __init__(self, value: int = 1) -> None:
        if value < 1:
            raise ValueError("Semaphore value must be >= 1")
        self._value = value
        self._high: deque[asyncio.Future[None]] = deque()
        self._low: deque[asyncio.Future[None]] = deque()

    def locked(self) -> bool:
        return self._value <= 0

    def high(self) -> _PrioritySlot:
        return _PrioritySlot(self, True)

    async def acquire(self, *, high: bool = False) -> bool:
        if self._value > 0 and (high or not self._high):
            self._value -= 1
            return True
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        queue = self._high if high else self._low
        queue.append(fut)
        try:
            await fut
            return True
        except BaseException:
            if not fut.done():
                with contextlib.suppress(ValueError):
                    queue.remove(fut)
            elif not fut.cancelled():
                self.release()
            raise

    def release(self) -> None:
        for queue in (self._high, self._low):
            while queue:
                fut = queue.popleft()
                if not fut.done():
                    fut.set_result(None)
                    return
        self._value += 1

    async def __aenter__(self) -> _PrioritySemaphore:
        await self.acquire(high=False)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.release()


class MiioError(TransportError):
    """Device answered with an error object."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"miio error {code}: {message}")
        self.code = code


class _MiioNotSupported(NotSupported, MiioError):
    """Unsupported miio RPC (-32601 without legacy map): satisfies both NotSupported and MiioError."""

    def __init__(self, code: int, message: str) -> None:
        TransportError.__init__(self, message if message.startswith("miio error ") else f"miio error {code}: {message}")
        self.code = code


class _InvalidJsonReplyError(TransportError):
    """Device decrypted cleanly, but its JSON payload was malformed or truncated."""


@dataclass(eq=False, slots=True)
class _Dev:
    info: DeviceInfo
    codec: Codec
    addr: tuple[str, int]
    sem: _PrioritySemaphore
    hello_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    hdr_did: int = 0
    dev_stamp: int = 0
    stamp_base: float = 0.0
    last_hello: float | None = None
    next_id: int = field(default_factory=lambda: random.randint(1, 1000))
    did_int: int | None = None
    fails: int = 0
    online: bool | None = None
    legacy: bool | None = None   # None = unknown, True = use get_prop
    legacy_map: Mapping[tuple[int, int], str] | None = None
    legacy_rules: Mapping[tuple[int, int], Any] | None = None   # miio2miot property rules
    action_rules: Mapping[tuple[int, int], Any] | None = None   # miio2miot action.* rules
    parallel_ok: bool = True     # False after a parallel batched get times out
    # LAN push subscription state
    subscribed: bool = False
    ever_subscribed: bool = False
    uplink_seen: bool = False
    sub_ts: int = 0
    wildcard: bool = False
    sub_busy: bool = False
    sub_unsupported: bool = False
    plain_hellos: int = 0
    sub_retry_after: float = 0.0
    last_seen: float = 0.0
    last_avail_pub: float = 0.0
    dead_until: float = 0.0      # cooldown after repeated initial timeouts (non-miio host)
    rpc_fails: int = 0
    rpc_misses: int = 0
    rpc_backoff_until: float = 0.0
    rpc_ok: int = 0
    rpc_unsupported: bool = False
    rpc_unsupported_until: float = 0.0
    park_logged: bool = False
    batch_size: int = BATCH
    is_roborock: bool = False
    ka_task: Any = None
    map_task: Any = None
    seen_ev: asyncio.Event = field(default_factory=asyncio.Event)
    did_json: str = ""
    rtt_ms_ewma: float | None = None
    rpc_rtt_ms_ewma: float | None = None
    rtt_warm: bool = False
    native_session: Any = None

    def __post_init__(self) -> None:
        if not self.did_json:
            self.did_json = dumps_compact(self.info.did)
        if self.did_int is None:
            self.did_int = _parse_ascii_did(self.info.did)
        if self.native_session is None:
            from unihome.core.native import get_native_core
            self.native_session = get_native_core().NativeMiioSession(
                int(self.did_int or 0) & 0xFFFFFFFFFFFFFFFF,
                int(self.batch_size or 14),
            )

    def stamp(self, now: float) -> int:
        if self.native_session is not None and self.stamp_base > 0.0:
            self.native_session.calibrate_hello(
                int(self.hdr_did or 0) & 0xFFFFFFFFFFFFFFFF,
                int(self.dev_stamp) & 0xFFFFFFFF,
                int(self.stamp_base * 1000.0),
            )
            st = self.native_session.stamp_at(int(now * 1000.0))
            if st is not None:
                return int(st)
        return (self.dev_stamp + int(now - self.stamp_base) + 1) & 0xFFFFFFFF


def _parse_ascii_did(did: str) -> int | None:
    return int(did) if did.isascii() and did.isdigit() else None


@dataclass(eq=False, slots=True)
class _ChildDev:
    info: DeviceInfo
    parent_did: str
    rpc_ok: int = 0
    rpc_fails: int = 0
    rpc_misses: int = 0
    rpc_backoff_until: float = 0.0
    rpc_unsupported: bool = False
    rpc_unsupported_until: float = 0.0
    park_logged: bool = False
    batch_size: int = BATCH
    uplink_seen: bool = False
    hints_applied: bool = False
    did_json: str = ""

    def __post_init__(self) -> None:
        if not self.did_json:
            self.did_json = dumps_compact(self.info.did)


_CORRUPT_ID_RE = re.compile(rb'"id"\s*:\s*(\d+)')
_U64_AT_4 = struct.Struct(">Q")
_CHILD_UNSUPPORTED_GW_PREFIXES = ("lumi.gateway.", "xiaomi.gateway.", "xiaomi.router.", "aqara.gateway.")
_CHILD_UNSUPPORTED_CODES = frozenset((-32601, -10000, -4001, -4004))


def _loop_time() -> float:
    return time.monotonic()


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


class _IoHubMiioDatagramTransport(asyncio.DatagramTransport):
    """DatagramTransport adapter delegating MiIO UDP :54321 I/O to Tokio ``SmartCoreIoHub``."""

    __slots__ = ("__dict__", "_bus_id", "_closing", "_hub", "_sockname")

    def __init__(self, hub: Any, bus_id: int, sockname: tuple[str, int]) -> None:
        super().__init__()
        self._hub = hub
        self._bus_id = bus_id
        self._sockname = sockname
        self._closing = False

    def sendto(self, data: bytes | bytearray | memoryview, addr: tuple[str, int] | None = None) -> None:
        if self._closing or addr is None:
            return
        host, port = str(addr[0]), int(addr[1])
        is_bcast = host == "255.255.255.255" or host.endswith(".255")
        raw = data if type(data) is bytes else bytes(data)
        try:
            self._hub.miio_send_raw(self._bus_id, host, port, raw, is_broadcast=is_bcast)
        except Exception as exc:
            raise OSError(str(exc)) from exc

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._hub.close_miio_bus(self._bus_id)

    def abort(self) -> None:
        self.close()

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name == "sockname":
            return self._sockname
        return default


class _Proto(asyncio.DatagramProtocol):
    __slots__ = ("owner",)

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
        self._children: dict[str, _ChildDev] = {}
        self._configured_children: list[DeviceInfo] = []
        self._pending_children: dict[str, list[DeviceInfo]] = {}
        self._excluded: set[str] = set()
        self._by_addr: dict[tuple[str, int], list[_Dev]] = {}
        self._by_did_int: dict[int, _Dev] = {}
        self._ip_missing: dict[int, DeviceInfo] = {}
        self._pending: dict[tuple[tuple[str, int], int], asyncio.Future] = {}
        self._hello_wait: dict[tuple[tuple[str, int], str], asyncio.Future] = {}
        self._rehome_probes: dict[tuple[str, int], tuple[str, int, float]] = {}
        self._udp: asyncio.DatagramTransport | None = None
        self._native_hub: Any = None
        self._native_bus_id: int | None = None
        self._configured = list(devices)
        # LAN push subscriber id uses the persistent install id when given so devices recognise us across restarts.
        self.subscribe = bool(subscribe)
        self.subscriber = PU.subscriber_id(client_id)
        self._probe = PU.build_probe(self.subscriber) if self.subscribe else HELLO
        self._seen_uplink: dict[tuple[str, int], float] = {}
        self._last_uplink_prune: float = 0.0
        self._last_rediscover: float = 0.0
        self._rediscover_step: int = 0
        self._last_subnet_wake: dict[str, float] = {}
        self._last_subnet_wake_offline: dict[str, float] = {}
        self._inflight_probes: dict[str, asyncio.Task[bool]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsub_devices: Callable[[], None] | None = None
        self._last_op_rtt_ms: dict[str, float] = {}
        self._pushed_key_ts: dict[str, dict[tuple[int, int], float]] = {}
        self._shared_mm_rules: dict[
            str,
            tuple[
                Mapping[tuple[int, int], str] | None,
                Mapping[tuple[int, int], Any] | None,
                Mapping[tuple[int, int], Any] | None,
            ],
        ] = {}

    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest per-device wire RTT (ms) measured for ``did``."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return self.subscribe
    def has_push(self, did: str) -> bool:
        """Push is live for this device right now (else it still needs polling)."""
        dev = self._devs.get(did)
        if dev is not None:
            return bool(dev.subscribed and dev.online is not False)
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            return bool(
                child.uplink_seen
                and parent is not None
                and parent.subscribed
                and parent.online is not False
            )
        return False
    def has_verified_push(self, did: str) -> bool:
        """Return True only when LAN subscription is active AND an uplink push was actually observed."""
        dev = self._devs.get(did)
        if dev is not None:
            return bool(dev.subscribed and dev.uplink_seen and dev.online is not False)
        return self.has_push(did)
    def is_lan_push_unsupported(self, did: str) -> bool:
        """Return True when LAN push probing confirmed *did*'s firmware does not support ``miIO.sub``."""
        if not self.subscribe:
            return False
        dev = self._devs.get(did)
        if dev is not None:
            return bool(
                dev.online is not False
                and not dev.subscribed
                and (dev.sub_unsupported or dev.plain_hellos >= 2)
            )
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            return bool(
                parent is not None
                and parent.online is not False
                and not child.uplink_seen
                and not parent.subscribed
                and (parent.sub_unsupported or parent.plain_hellos >= 2)
            )
        return False
    def lan_push_state(self, did: str) -> str:
        """Return a concise LAN push capability/session state for diagnostics and UI."""
        if not self.subscribe:
            return "disabled"
        dev = self._devs.get(did)
        if dev is not None:
            if dev.online is False:
                return "offline"
            if dev.subscribed and dev.uplink_seen:
                return "active"
            if dev.subscribed:
                return "subscribed"
            if dev.sub_unsupported or dev.plain_hellos >= 2:
                return "unsupported"
            return "probing"
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            if parent is None:
                return "unknown"
            if parent.online is False:
                return "offline"
            if parent.subscribed and child.uplink_seen:
                return "active"
            if parent.subscribed:
                return "subscribed"
            if parent.sub_unsupported or parent.plain_hellos >= 2:
                return "unsupported"
            return "probing"
        return "unknown"
    def _record_pushed_key(self, did: str, siid: int, piid: int, now: float) -> None:
        key_ts = getattr(self, "_pushed_key_ts", None)
        if key_ts is None:
            key_ts = self._pushed_key_ts = {}
        dmap = key_ts.get(did)
        if dmap is None:
            if len(key_ts) >= 4096:
                return
            dmap = key_ts[did] = {}
        if (siid, piid) in dmap or len(dmap) < 128:
            dmap[(siid, piid)] = now
    def _clear_pushed_keys(self, did: str) -> None:
        key_ts = getattr(self, "_pushed_key_ts", None)
        if key_ts is None:
            return
        key_ts.pop(did, None)
        children = getattr(self, "_children", None)
        if children:
            for cdid, child in children.items():
                if child.parent_did == did:
                    key_ts.pop(cdid, None)
    def has_pushed_key(
        self, did: str, siid: int, piid: int, *, max_age_s: float | None = None
    ) -> bool:
        """Return True when LAN push is active and *(siid, piid)* was pushed on uplink."""
        if not self.has_push(did):
            return False
        key_ts = getattr(self, "_pushed_key_ts", None)
        if not key_ts:
            return False
        ts = (key_ts.get(did) or {}).get((siid, piid))
        if ts is None:
            return False
        if max_age_s is not None and (time.monotonic() - ts) > max_age_s:
            return False
        return True
    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._udp is not None:
            return
        from unihome.core.customizes import miio2miot

        if (
            not miio2miot._use_rodata()
            and miio2miot._data.cache_info().currsize == 0
            and any(
                not i.extra.get("miio_legacy_map") and not is_roborock_miio(i.model) and i.model
                for i in self._configured
            )
        ):
            await asyncio.to_thread(miio2miot._data)
        from unihome.net.io_hub import get_io_hub, io_hub_enabled

        loop = asyncio.get_running_loop()
        self._loop = loop
        self._native_hub = None
        self._native_bus_id = None
        if (
            io_hub_enabled("miio_lan")
            and "create_datagram_endpoint" not in getattr(loop, "__dict__", {})
        ):
            hub = get_io_hub()
            if hub is not None:
                try:
                    bid, local_addr = hub.open_miio_bus(
                        self.bind_host,
                        0,
                        subscriber=self.subscriber if self.subscribe else None,
                        on_hello=self._on_native_miio_hello,
                        on_msg=self._on_native_miio_msg,
                        on_raw=self._on_native_miio_raw,
                        on_closed=self._on_native_miio_closed,
                    )
                    self._native_hub = hub
                    self._native_bus_id = bid
                    self._udp = _IoHubMiioDatagramTransport(hub, bid, local_addr)
                except (NotImplementedError, OSError, RuntimeError):
                    self._native_hub = None
                    self._native_bus_id = None
                    self._udp = None
        if self._udp is None:
            self._udp, _ = await loop.create_datagram_endpoint(
                lambda: _Proto(self), local_addr=(self.bind_host, 0))
        if self._unsub_devices is None:
            self._unsub_devices = self.bus.subscribe(DEVICES, self._on_bus_devices)
        for info in self._configured:
            self.add_device(info)
        self._configured.clear()
        for sub in self._configured_children:
            self.add_subdevice(sub)
        self._configured_children.clear()
        self.health.connected = True
        self.health.state = "connected"
        if self.subscribe:
            child_parents = {c.parent_did for c in self._children.values()}
            for idx, dev in enumerate(self._devs.values()):
                delay = 0.0 if dev.info.did in child_parents else min(0.5, idx * 0.02)
                self._start_keepalive(dev, delay=delay)
        if self._ip_missing:
            self._spawn(self.rediscover_stale(min_interval=60.0))
    async def stop(self) -> None:
        await finish_cleanup(self._stop())
    async def _stop(self) -> None:
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        tasks = [t for t in self._tasks if not t.done()]
        tasks.extend(t for t in self._inflight_probes.values() if not t.done())
        self._inflight_probes.clear()
        for dev in self._devs.values():
            if dev.ka_task is not None:
                tasks.append(dev.ka_task)
                dev.ka_task = None
            if dev.map_task is not None:
                tasks.append(dev.map_task)
                dev.map_task = None
            dev.subscribed = False
            dev.uplink_seen = False
            self._clear_pushed_keys(dev.info.did)
        await cancel_tasks(tasks, exclude_current=False)
        self._tasks.clear()
        self._native_hub = None
        self._native_bus_id = None
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        for fut in (*self._pending.values(), *self._hello_wait.values()):
            if not fut.done():
                fut.set_exception(TransportError("transport stopped"))
        self._pending.clear()
        self._hello_wait.clear()
        self._rehome_probes.clear()
        self._ip_missing.clear()
        self._seen_uplink.clear()
        self._last_uplink_prune = 0.0
        self._last_rediscover = 0.0
        self._rediscover_step = 0
        self._last_subnet_wake.clear()
        self._last_subnet_wake_offline.clear()
        self._last_op_rtt_ms.clear()
        self._loop = None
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
        ip = normalize_ip(info.ip)
        did_num = _parse_ascii_did(info.did)
        if ip is None:
            if info.token and did_num is not None:
                try:
                    token_bytes(info.token)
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
        raw_mp = info.extra.get("miio_port", PORT)
        try:
            mp = PORT if isinstance(raw_mp, bool) else int(raw_mp)
        except (TypeError, ValueError, OverflowError):
            mp = PORT
        addr = (ip, mp if 1 <= mp <= 65535 else PORT)
        saved_children: dict[str, _ChildDev] = {}
        saved_pending: list[DeviceInfo] = []
        existing = self._devs.get(info.did)
        if existing is not None:
            if did_num is not None:
                self._ip_missing.pop(did_num, None)
            if existing.codec._token == codec._token:
                if addr != existing.addr and (
                    existing.last_seen == 0.0
                    or existing.online is False
                    or existing.fails > 0
                    or existing.rpc_fails > 0
                    or existing.dead_until > 0.0
                ):
                    self._rehome_dev(existing, addr)
                keep_ip = existing.addr[0]
                existing.info = replace(info, ip=keep_ip)
                if info.extra.get("miio_legacy"):
                    existing.legacy = True
                existing.is_roborock = is_roborock_miio(info.model)
                explicit_map = _legacy_map(info)
                if explicit_map:
                    existing.legacy_map = explicit_map
                if info.model:
                    self._populate_legacy_map(existing)
                else:
                    self._apply_read_hints(existing, None)
                if self.subscribe and info.did not in self._excluded and (
                    existing.ka_task is None or existing.ka_task.done()
                ):
                    self._start_keepalive(existing)
                self._attach_pending_children(info.did)
                self._rediscover_step = 0
                return True
            saved_children = {
                c_did: c for c_did, c in self._children.items() if c.parent_did == info.did
            }
            saved_pending = list(self._pending_children.get(info.did, ()))
            self.remove_device(info.did)
        elif did_num is not None:
            self._ip_missing.pop(did_num, None)
        dev = _Dev(info=info, codec=codec, addr=addr,
                   sem=_PrioritySemaphore(self.max_inflight),
                   legacy=True if info.extra.get("miio_legacy") else None,
                   legacy_map=_legacy_map(info) or None,
                   is_roborock=is_roborock_miio(info.model))
        if info.model:
            self._populate_legacy_map(dev)
        else:
            self._apply_read_hints(dev, None)
        self._devs[info.did] = dev
        self._by_addr.setdefault(addr, []).append(dev)
        if did_num is not None:
            self._by_did_int[did_num] = dev
        self._sync_native_miio_peer(dev)
        if self.subscribe and info.did not in self._excluded:
            self._start_keepalive(dev)
        if saved_children and not (info.model or "").strip().lower().startswith(_CHILD_UNSUPPORTED_GW_PREFIXES):
            for c_did, child in saved_children.items():
                self._children.setdefault(c_did, child)
        if saved_pending:
            self._pending_children.setdefault(info.did, []).extend(saved_pending)
        self._attach_pending_children(info.did)
        self._rediscover_step = 0
        return True
    def _attach_pending_children(self, parent_did: str) -> None:
        for child in self._pending_children.pop(parent_did, ()):
            self.add_subdevice(child)
    def add_subdevice(self, info: DeviceInfo) -> bool:
        """Register a child device reachable over its Wi-Fi gateway's miio MIoT RPC."""
        if self._udp is None:
            self._configured_children.append(info)
            return True
        if (
            not info.parent_did
            or info.did.startswith("blt.")
            or (info.protocol or "").strip().lower() in ("ble", "bt", "mesh")
            or info.did in self._devs
        ):
            return False
        parent = self._devs.get(info.parent_did)
        if parent is None:
            pending = self._pending_children.setdefault(info.parent_did, [])
            if all(existing.did != info.did for existing in pending):
                pending.append(info)
            return False
        if (parent.info.model or "").strip().lower().startswith(_CHILD_UNSUPPORTED_GW_PREFIXES):
            return False
        existing_child = self._children.get(info.did)
        if existing_child is not None and existing_child.parent_did == info.parent_did:
            existing_child.info = info
            existing_child.hints_applied = False
            self._populate_child_hints(existing_child)
            return True
        child = _ChildDev(info=info, parent_did=info.parent_did)
        self._populate_child_hints(child)
        self._children[info.did] = child
        if self.subscribe and parent.info.did not in self._excluded and (
            parent.ka_task is None or parent.ka_task.done()
        ):
            self._start_keepalive(parent, delay=0.0)
        return True
    @staticmethod
    def _apply_mm_rules(
        dev: _Dev,
        mm: Any,
        cache: dict[
            str,
            tuple[
                Mapping[tuple[int, int], str] | None,
                Mapping[tuple[int, int], Any] | None,
                Mapping[tuple[int, int], Any] | None,
            ],
        ] | None = None,
    ) -> None:
        if mm is None:
            return
        model = mm.model
        entry = cache.get(model) if cache is not None and model else None
        if entry is None:
            lrules = MappingProxyType(mm.rules) if mm.rules else None
            lmap = MappingProxyType({k: r.prop for k, r in mm.rules.items()}) if mm.rules else None
            arules = MappingProxyType(mm.actions) if mm.actions else None
            entry = (lmap, lrules, arules)
            if cache is not None and model:
                if len(cache) >= 512:
                    cache.clear()
                cache[model] = entry
        lmap, lrules, arules = entry
        if not dev.legacy_map and not dev.is_roborock and lmap is not None:
            dev.legacy_rules = lrules
            dev.legacy_map = lmap
        if not dev.action_rules and arules is not None:
            dev.action_rules = arules
    @staticmethod
    def _apply_read_hints(target: _Dev | _ChildDev, opts: Mapping[str, Any] | None) -> None:
        extra = getattr(target.info, "extra", None)
        raw_cp = extra.get("chunk_properties") if isinstance(extra, Mapping) else None
        if raw_cp is None and isinstance(opts, Mapping):
            raw_cp = opts.get("chunk_properties")
        prev_batch = target.batch_size
        if raw_cp is not None and not isinstance(raw_cp, bool):
            with contextlib.suppress(TypeError, ValueError):
                cp_val = int(raw_cp)
                if cp_val >= 1:
                    target.batch_size = min(BATCH, cp_val)
        if target.batch_size < prev_batch:
            target.rpc_fails = 0
            target.rpc_backoff_until = 0.0
        if hasattr(target, "parallel_ok"):
            if target.batch_size <= 1:
                target.parallel_ok = False
            elif isinstance(opts, Mapping):
                pu = opts.get("parallel_updates")
                if isinstance(pu, int) and not isinstance(pu, bool) and pu == 1:
                    target.parallel_ok = False
    @staticmethod
    def _resolve_model_bundle(model: str) -> tuple[Any, dict[str, Any]]:
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes.store import load_customizes

        return miio2miot.for_model(model), load_customizes().model_options(model)
    def _populate_child_hints(self, child: _ChildDev) -> None:
        from unihome.core.customizes import store as customizes_store

        self._apply_read_hints(child, None)
        if not child.info.model:
            child.hints_applied = True
            return
        if customizes_store._shipped.cache_info().currsize > 0:
            self._apply_read_hints(child, customizes_store.load_customizes().model_options(child.info.model))
            child.hints_applied = True
    async def _load_child_hints(self, child: _ChildDev) -> None:
        from unihome.core.customizes import store as customizes_store

        if child.info.model:
            if customizes_store._shipped.cache_info().currsize > 0:
                opts = customizes_store.load_customizes().model_options(child.info.model)
            else:
                _, opts = await asyncio.to_thread(self._resolve_model_bundle, child.info.model)
            self._apply_read_hints(child, opts)
        else:
            self._apply_read_hints(child, None)
        child.hints_applied = True
    def _populate_legacy_map(self, dev: _Dev) -> None:
        """Resolve shipped miio2miot mapping & customizes hints; offloads cold JSON load off-loop."""
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes import store as customizes_store

        self._apply_read_hints(dev, None)
        if (
            (miio2miot._use_rodata() or miio2miot._data.cache_info().currsize > 0)
            and (customizes_store._use_rodata() or customizes_store._shipped.cache_info().currsize > 0)
        ):
            mm, opts = self._resolve_model_bundle(dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            mm, opts = self._resolve_model_bundle(dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
            return
        if dev.map_task is None or dev.map_task.done():
            dev.map_task = loop.create_task(self._apply_miio2miot(dev))
    async def _apply_miio2miot(self, dev: _Dev) -> None:
        try:
            mm, opts = await asyncio.to_thread(self._resolve_model_bundle, dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
        finally:
            dev.map_task = None
    async def async_refresh_model_hints(self) -> None:
        """Re-apply per-model read hints and miio2miot maps across active devices."""
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes import store as customizes_store

        self._shared_mm_rules.clear()
        for dev in list(self._devs.values()):
            if dev.info.model:
                if (
                    (miio2miot._use_rodata() or miio2miot._data.cache_info().currsize > 0)
                    and (customizes_store._use_rodata() or customizes_store._shipped.cache_info().currsize > 0)
                ):
                    mm, opts = self._resolve_model_bundle(dev.info.model)
                else:
                    mm, opts = await asyncio.to_thread(self._resolve_model_bundle, dev.info.model)
                explicit_lmap = _legacy_map(dev.info)
                dev.legacy_map = explicit_lmap or None
                if not explicit_lmap:
                    dev.legacy_rules = None
                dev.action_rules = None
                self._apply_mm_rules(dev, mm, self._shared_mm_rules)
                self._apply_read_hints(dev, opts)
            else:
                self._apply_read_hints(dev, None)
        for child in list(self._children.values()):
            await self._load_child_hints(child)
    async def _ensure_legacy_map(self, dev: _Dev) -> None:
        task = dev.map_task
        if task is not None and not task.done():
            await asyncio.shield(task)
    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Stop LAN push probing for excluded DIDs and resume for newly included ones."""
        self._excluded = normalize_excluded(excluded)
        for did, dev in list(self._devs.items()):
            if did in self._excluded:
                dev.subscribed = False
                dev.uplink_seen = False
                self._clear_pushed_keys(did)
                ka, dev.ka_task = dev.ka_task, None
                if ka is not None:
                    if not ka.done():
                        ka.cancel()
                    elif not ka.cancelled():
                        ka.exception()
            elif self.subscribe and self._udp is not None and (dev.ka_task is None or dev.ka_task.done()):
                self._start_keepalive(dev)
        self._refresh_transport_rtt()
    def remove_device(self, did: str) -> None:
        did_num = _parse_ascii_did(did)
        if did_num is not None:
            self._ip_missing.pop(did_num, None)
        self._last_op_rtt_ms.pop(did, None)
        self._clear_pushed_keys(did)
        probe_task = self._inflight_probes.pop(did, None)
        if probe_task is not None and not probe_task.done():
            probe_task.cancel()
        for addr_k in [k for k, v in self._rehome_probes.items() if v[0] == did]:
            del self._rehome_probes[addr_k]
        self._children.pop(did, None)
        self._pending_children.pop(did, None)
        for child_did in [c_did for c_did, c in self._children.items() if c.parent_did == did]:
            del self._children[child_did]
            self._last_op_rtt_ms.pop(child_did, None)
        if self._native_hub is not None and self._native_bus_id is not None:
            self._native_hub.miio_remove_peer(self._native_bus_id, did)
        dev = self._devs.pop(did, None)
        if dev is not None:
            if did_num is not None:
                self._by_did_int.pop(did_num, None)
            peers = self._by_addr.get(dev.addr)
            if peers is not None:
                peers[:] = [d for d in peers if d is not dev]
                if not peers:
                    self._by_addr.pop(dev.addr, None)
                    for pk in [pk for pk in self._pending if pk[0] == dev.addr]:
                        fut = self._pending.pop(pk)
                        if not fut.done():
                            fut.set_exception(NotSupported(f"miio: device {did} removed"))
            hfut = self._hello_wait.pop((dev.addr, did), None)
            if hfut is not None and not hfut.done():
                hfut.set_exception(NotSupported(f"miio: device {did} removed"))
            for uk in [uk for uk in self._seen_uplink if uk[0] == did]:
                del self._seen_uplink[uk]
            if dev.ka_task is not None:
                dev.ka_task.cancel()
                dev.ka_task = None
            if dev.map_task is not None:
                dev.map_task.cancel()
                dev.map_task = None
            self._refresh_transport_rtt()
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
                for pk in [pk for pk in self._pending if pk[0] == old_addr]:
                    fut = self._pending.pop(pk)
                    self._pending.setdefault((new_addr, pk[1]), fut)
        hfut = self._hello_wait.pop((old_addr, dev.info.did), None)
        if hfut is not None and not hfut.done():
            self._hello_wait.setdefault((new_addr, dev.info.did), hfut)
        dev.addr = new_addr
        dev.info.ip = new_addr[0]
        dev.last_hello = None
        dev.dev_stamp = 0
        dev.stamp_base = 0.0
        dev.subscribed = False
        dev.uplink_seen = False
        self._clear_pushed_keys(dev.info.did)
        dev.sub_ts = 0
        dev.sub_unsupported = False
        dev.plain_hellos = 0
        dev.sub_retry_after = 0.0
        dev.dead_until = 0.0
        dev.fails = 0
        dev.rpc_unsupported = False
        dev.rpc_unsupported_until = 0.0
        dev.rpc_fails = 0
        dev.rpc_backoff_until = 0.0
        self._by_addr.setdefault(new_addr, []).append(dev)
        self._sync_native_miio_peer(dev)
        _LOG.info("miio %s (%s): re-homed LAN IP %s -> %s", dev.info.did, dev.info.model, old_addr[0], new_addr[0])
    def _sync_native_miio_peer(self, dev: _Dev) -> None:
        hub = getattr(self, "_native_hub", None)
        bid = getattr(self, "_native_bus_id", None)
        if hub is None or bid is None:
            return
        with contextlib.suppress(Exception):
            hub.miio_upsert_peer(
                bid,
                dev.info.did,
                int(dev.did_int or 0) & 0xFFFFFFFFFFFFFFFF,
                dev.addr[0],
                dev.addr[1],
                dev.codec._token,
                auto_ack_uplink=bool(self.subscribe),
                prop_diff_enabled=True,
            )
    def _on_bus_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        src, infos = parsed
        if src is self.kind:
            return
        for info in infos:
            did = getattr(info, "did", None)
            ip = normalize_ip(getattr(info, "ip", None))
            if not did or ip is None:
                continue
            did_num = _parse_ascii_did(did)
            if did_num is not None and did_num in self._ip_missing:
                pending_info = self._ip_missing[did_num]
                tok = getattr(info, "token", None) or pending_info.token
                self.add_device(replace(pending_info, ip=ip, token=tok))
                continue
            existing = self._devs.get(did)
            if existing is None:
                continue
            extra = getattr(info, "extra", None) or {}
            raw_mp = extra.get("miio_port", existing.addr[1])
            try:
                mp = existing.addr[1] if isinstance(raw_mp, bool) else int(raw_mp)
            except (TypeError, ValueError, OverflowError):
                mp = existing.addr[1]
            port = mp if 1 <= mp <= 65535 else existing.addr[1]
            new_addr = (ip, port)
            if new_addr != existing.addr and (
                existing.last_seen == 0.0
                or existing.online is False
                or existing.fails > 0
                or existing.rpc_fails > 0
                or existing.dead_until > 0.0
            ):
                self._rehome_dev(existing, new_addr)
                if self.subscribe and did not in self._excluded and (
                    existing.ka_task is None or existing.ka_task.done()
                ):
                    self._start_keepalive(existing)
    def _broadcast_targets(
        self, extra_addr: str = "255.255.255.255", *, include_global: bool = True
    ) -> list[str]:
        """Subnet ``/24`` broadcast addresses for known private IPv4 devices, or ``extra_addr`` when none."""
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
        if (
            extra_addr
            and (include_global or not targets or extra_addr != "255.255.255.255")
            and extra_addr not in seen
        ):
            targets.append(extra_addr)
        return targets
    def _rediscover_cooldown(self, min_interval: float) -> float:
        if min_interval <= 0.0:
            return 0.0
        if self._rediscover_step > 0:
            idx = min(self._rediscover_step - 1, len(_REDISCOVER_BACKOFF) - 1)
            return max(min_interval, _REDISCOVER_BACKOFF[idx])
        return min_interval
    def _enable_broadcast(self) -> None:
        if self._udp is None:
            return
        sock = self._udp.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError, AttributeError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    def _maybe_send_subnet_wake(self, dev: _Dev, *, offline_recovery: bool = False) -> bool:
        """Send a rate-limited directed ``/24`` broadcast probe to bypass expired/incomplete ARP."""
        if self._udp is None or (not offline_recovery and dev.last_seen <= 0.0):
            return False
        target = _dev_broadcast_addr(dev)
        if target is None:
            return False
        bcast_ip = target[0]
        now = time.monotonic()
        if offline_recovery:
            last = max(
                self._last_subnet_wake.get(bcast_ip, 0.0),
                self._last_subnet_wake_offline.get(bcast_ip, 0.0),
            )
            if last > 0.0 and (now - last) < _SUBNET_WAKE_OFFLINE_COOLDOWN_S:
                return False
            table = self._last_subnet_wake_offline
        else:
            last = self._last_subnet_wake.get(bcast_ip, 0.0)
            if last > 0.0 and (now - last) < _SUBNET_WAKE_COOLDOWN_S:
                return False
            table = self._last_subnet_wake
        if len(table) >= 64 and bcast_ip not in table:
            table.clear()
        table[bcast_ip] = now
        self._enable_broadcast()
        with contextlib.suppress(TransportError, OSError):
            self._send(self._probe, target)
        return True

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
        if min_interval <= 0.0:
            self._rediscover_step = 0
        else:
            cooldown = self._rediscover_cooldown(min_interval)
            if self._last_rediscover > 0.0 and (now - self._last_rediscover) < cooldown:
                return 0
        stale = [d for d in self._devs.values() if d.online is False or d.last_seen == 0.0]
        count = len(stale) + len(self._ip_missing)
        if count == 0:
            return 0
        self._last_rediscover = now
        if min_interval > 0.0:
            self._rediscover_step = min(self._rediscover_step + 1, len(_REDISCOVER_BACKOFF))
        self._enable_broadcast()
        targets = self._broadcast_targets(broadcast_addr, include_global=False) or ("255.255.255.255",)
        for target in targets:
            with contextlib.suppress(OSError):
                self._udp.sendto(HELLO, (target, PORT))
        return count
    async def list_devices(self) -> list[DeviceInfo]:
        out = []
        for dev in self._devs.values():
            dev.info.online = dev.online
            out.append(dev.info)
        for child in self._children.values():
            parent = self._devs.get(child.parent_did)
            if parent is not None:
                child.info.online = parent.online
                out.append(child.info)
        return out
    @staticmethod
    def _rpc_ready(target: _Dev | _ChildDev, now: float) -> bool:
        if target.rpc_unsupported:
            if target.rpc_unsupported_until and now >= target.rpc_unsupported_until:
                target.rpc_unsupported = False
                target.rpc_unsupported_until = 0.0
                target.rpc_fails = 0
            else:
                return False
        return not (target.rpc_backoff_until and now < target.rpc_backoff_until)
    def has_configured_device(self, did: str) -> bool:
        """Return True when *did* is a configured LAN Wi-Fi device (or child) on this transport."""
        if self._udp is None or did in self._excluded:
            return False
        now = time.monotonic()
        dev = self._devs.get(did)
        if dev is not None:
            if dev.rpc_unsupported and not (dev.rpc_unsupported_until and now >= dev.rpc_unsupported_until):
                return False
            return True
        child = self._children.get(did)
        if child is None:
            return False
        if child.rpc_unsupported and not (child.rpc_unsupported_until and now >= child.rpc_unsupported_until):
            return False
        return child.parent_did in self._devs and child.parent_did not in self._excluded
    def can_reach(self, did: str) -> bool:
        if self._udp is None or did in self._excluded:
            return False
        now = time.monotonic()
        dev = self._devs.get(did)
        if dev is None:
            child = self._children.get(did)
            if child is None or not self._rpc_ready(child, now):
                return False
            return self.can_reach(child.parent_did)
        if not self._rpc_ready(dev, now):
            return False
        if self.subscribe and (dev.online is False or dev.last_seen == 0.0):
            return False
        return not (dev.dead_until and now < dev.dead_until)
    # ------------------------------------------------------------ socket
    def _match_dev(self, addr: tuple[str, int], hdr_did: int | None) -> _Dev | None:
        devs = self._by_addr.get(addr) or ()
        if not devs:
            return None
        if len(devs) == 1:
            return devs[0]
        if hdr_did is not None:
            for d in devs:
                if d.did_int == hdr_did:
                    return d
        return None

    @staticmethod
    def _touch_reply_header(
        dev: _Dev, hdr_did: int, dev_stamp: int, now: float, *, check_rehello: bool = True
    ) -> None:
        need_rehello = False
        if hdr_did:
            if check_rehello and dev.hdr_did and hdr_did != dev.hdr_did:
                dev.last_hello = None
                need_rehello = True
            dev.hdr_did = hdr_did
        if dev_stamp > 0:
            dev.dev_stamp = dev_stamp
            dev.stamp_base = now
            if dev.hdr_did and not need_rehello:
                dev.last_hello = now

    def _on_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        dlen = len(data)
        if dlen == HEADER_LEN:
            reply = parse_hello_reply(data)
            if reply is None:
                return
            now = time.monotonic()
            dev: _Dev | None = None
            if reply.did in self._ip_missing and normalize_ip(addr[0]) is not None:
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
                        dev.last_avail_pub = now
                        dev.seen_ev.set()
                        self.bus.publish(DEVICES, DevicesEvent(self.kind, [discovered], origin=self))
                        if discovered.did not in self._excluded:
                            self.bus.publish(AVAILABILITY, AvailEvent(discovered.did, True, self.kind, origin=self))
            else:
                dev = self._match_dev(addr, reply.did)
                if dev is None:
                    cand = self._by_did_int.get(reply.did)
                    if (
                        cand is not None
                        and addr != cand.addr
                        and (addr[1] == cand.addr[1] or addr[1] == PORT)
                        and (
                            cand.last_seen == 0.0
                            or cand.online is False
                            or cand.fails > 0
                            or cand.rpc_fails > 0
                            or cand.dead_until > 0.0
                        )
                    ):
                        if cand.last_seen == 0.0:
                            self._rehome_dev(cand, addr)
                            dev = cand
                        else:
                            # Already-known device: never re-home on an unauthenticated HELLO alone.
                            self._send_rehome_probe(cand, addr, reply, now)
                            return
                if dev is not None:
                    dev.last_seen = now
                    dev.seen_ev.set()
                    if dev.info.did not in self._excluded:
                        if dev.online is False or (
                            dev.online is None
                            and dev.did_int is not None
                            and reply.did == dev.did_int
                        ):
                            self._mark(dev, True, now=now)
                        elif dev.online is True and (now - dev.last_avail_pub) >= 30.0:
                            dev.last_avail_pub = now
                            self.bus.publish(
                                AVAILABILITY,
                                AvailEvent(dev.info.did, True, self.kind, origin=self),
                            )
            fut = (
                self._hello_wait.get((addr, dev.info.did))
                if dev is not None
                else None
            )
            if fut is not None and not fut.done():
                fut.set_result(reply)
            if self.subscribe and dev is not None:
                self._on_probe_reply(dev, data, reply, now)
            return
        if dlen < HEADER_LEN:
            return
        devs = self._by_addr.get(addr)
        if not devs:
            probe = self._rehome_probes.get(addr)
            if probe is not None:
                self._verify_rehome_probe_reply(data, addr, probe)
            return
        if len(devs) == 1:
            dev = devs[0]
        else:
            dev = self._match_dev(addr, _U64_AT_4.unpack_from(data, 4)[0])
            if dev is None:
                return
        try:
            hdr_did, dev_stamp, plain = dev.codec.unpack(data)
        except FrameError as exc:
            dev.rpc_misses += 1
            if dev.rpc_misses >= 2:
                dev.last_hello = None
            _LOG.debug("miio %s: dropped frame (%s)", dev.info.did, exc)
            return
        try:
            msg = decode_json(plain)
        except FrameError as exc:
            now = time.monotonic()
            self._touch_reply_header(dev, hdr_did, dev_stamp, now, check_rehello=False)
            dev.last_seen = now
            dev.seen_ev.set()
            fut: asyncio.Future[Any] | None = None
            m = _CORRUPT_ID_RE.search(plain)
            if m:
                raw_id = m.group(1)
                if len(raw_id) <= 20:
                    with contextlib.suppress(ValueError):
                        fut = self._pending.get((addr, int(raw_id)))
            if fut is None:
                active = list(dict.fromkeys(
                    f for (p_addr, _), f in self._pending.items()
                    if p_addr == addr and not f.done()
                ))
                if len(active) == 1:
                    fut = active[0]
            if fut is not None and not fut.done():
                fut.set_exception(_InvalidJsonReplyError(f"miio {dev.info.did}: invalid JSON reply ({exc})"))
            _LOG.debug("miio %s: invalid JSON reply (%s)", dev.info.did, exc)
            return
        mid = msg.get("id")
        if type(mid) is not int:
            return  # ids are ints we chose; anything else is noise or spoofed
        now = time.monotonic()
        self._touch_reply_header(dev, hdr_did, dev_stamp, now)
        dev.rpc_misses = 0
        if self.subscribe and PU.is_uplink(msg):
            self._on_uplink(dev, mid, msg, now=now)
            return
        dev.last_seen = now
        dev.seen_ev.set()
        fut = self._pending.get((addr, mid))
        if fut is not None and not fut.done():
            fut.set_result(msg)
    def _send_rehome_probe(self, cand: _Dev, addr: tuple[str, int], reply: Any, now: float) -> None:
        if self._udp is None or normalize_ip(addr[0]) is None:
            return
        existing = self._rehome_probes.get(addr)
        if existing is not None and existing[2] > now:
            return
        if len(self._rehome_probes) >= 64:
            expired = [k for k, v in self._rehome_probes.items() if v[2] <= now]
            for k in expired:
                del self._rehome_probes[k]
            if len(self._rehome_probes) >= 64:
                self._rehome_probes.pop(next(iter(self._rehome_probes)), None)
        probe_mid = random.randint(1, 0x7FFF_FFFF)
        self._rehome_probes[addr] = (cand.info.did, probe_mid, now + 5.0)
        try:
            payload = f'{{"id":{probe_mid},"method":"miIO.info","params":[]}}'.encode()
            pkt = cand.codec.pack(reply.did, reply.stamp + 1, payload)
            self._send(pkt, addr)
        except (TransportError, OSError):
            self._rehome_probes.pop(addr, None)
    def _verify_rehome_probe_reply(
        self,
        data: bytes,
        addr: tuple[str, int],
        probe: tuple[str, int, float],
    ) -> None:
        did, probe_mid, deadline = probe
        now = time.monotonic()
        if now > deadline:
            self._rehome_probes.pop(addr, None)
            return
        cand = self._devs.get(did)
        if cand is None:
            self._rehome_probes.pop(addr, None)
            return
        try:
            hdr_did, dev_stamp, plain = cand.codec.unpack(data)
            msg = decode_json(plain)
        except FrameError:
            return
        if cand.did_int is not None and hdr_did != cand.did_int:
            return
        if type(msg.get("id")) is not int or msg.get("id") != probe_mid:
            return
        self._rehome_probes.pop(addr, None)
        self._rehome_dev(cand, addr)
        cand.hdr_did = hdr_did
        cand.dev_stamp = dev_stamp
        cand.stamp_base = now
        cand.last_hello = now
        cand.last_seen = now
        cand.seen_ev.set()
        if cand.info.did not in self._excluded:
            self._mark(cand, True, now=now)
    def _send(self, pkt: bytes, addr: tuple[str, int]) -> None:
        if self._udp is None:
            raise TransportError("transport not started")
        self._udp.sendto(pkt, addr)
    # ------------------------------------------------------------ LAN push
    def _spawn(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        t = loop.create_task(coro)
        self._tasks.add(t)

        def _on_done(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            if not done.cancelled():
                with contextlib.suppress(BaseException):
                    done.exception()

        t.add_done_callback(_on_done)
    def _start_keepalive(self, dev: _Dev, *, delay: float = 0.0) -> None:
        if dev.ka_task is None or dev.ka_task.done():
            dev.ka_task = asyncio.get_running_loop().create_task(self._keepalive(dev, initial_delay=delay))
    def _on_probe_reply(self, dev: _Dev, data: bytes, reply: Any, now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        dev.last_seen = now
        dev.seen_ev.set()
        # keep the stamp fresh for the next request (the device clock moves on)
        dev.hdr_did, dev.dev_stamp, dev.stamp_base = reply.did, reply.stamp, now
        if reply.did and (not dev.info.did or dev.info.did.startswith(('miio-', 'lan-'))):
            dev.did_json = f'"{reply.did}"'
        dev.last_hello = now
        st = PU.parse_sub_status(data)
        if st is None:
            if self._last_rediscover == 0.0 or (now - self._last_rediscover) > _REDISCOVER_PLAIN_GRACE_S:
                dev.plain_hellos += 1
            return
        dev.plain_hellos = 0
        dev.wildcard = st.wildcard
        if (
            dev.info.did not in self._excluded
            and st.needs_subscribe(dev.sub_ts, dev.subscribed)
            and not dev.sub_busy
            and not dev.sub_unsupported
            and now >= dev.sub_retry_after
        ):
            if dev.subscribed:
                _LOG.debug("miio %s: LAN subscription lapsed, renewing", dev.info.did)
            dev.subscribed = False
            dev.uplink_seen = False
            self._clear_pushed_keys(dev.info.did)
            self._spawn(self._subscribe(dev))
    async def _subscribe(self, dev: _Dev) -> bool:
        if dev.sub_busy or dev.sub_unsupported:
            return False
        dev.sub_busy = True
        try:
            ts = int(time.time())
            try:
                res = await self._request(dev, PU.M_SUB, PU.sub_params(self.subscriber, ts), count_error=False)
            except MiioError as exc:
                _LOG.debug("miio %s: subscribe unsupported (%s)", dev.info.did, exc)
                dev.sub_unsupported = True
                return False
            except TransportError as exc:
                _LOG.debug("miio %s: subscribe temporary failure (%s); retrying later", dev.info.did, exc)
                dev.sub_retry_after = time.monotonic() + 60.0
                return False
            if not PU.sub_ok(res):
                _LOG.debug("miio %s: subscribe refused", dev.info.did)
                dev.sub_unsupported = True
                return False
            dev.subscribed, dev.sub_ts = True, ts
            dev.sub_retry_after = 0.0
            if not dev.ever_subscribed:
                dev.ever_subscribed = True
                _LOG.info("miio %s: LAN push subscribed", dev.info.did)
            else:
                _LOG.debug("miio %s: LAN push subscribed", dev.info.did)
            return True
        finally:
            dev.sub_busy = False
    def _on_native_miio_hello(
        self,
        addr: tuple[str, int],
        _did: int,
        _stamp: int,
        _token_present: bool,
        rtt_ms: float | None,
        raw_header: bytes,
    ) -> None:
        self._on_datagram(raw_header, addr)
        if rtt_ms is not None and rtt_ms >= 0.0:
            dev = self._match_dev(addr, _did)
            if dev is not None:
                dev.rtt_warm = True
                self._rtt(rtt_ms / 1000.0, dev)
    def _on_native_miio_raw(self, addr: tuple[str, int], data: bytes) -> None:
        self._on_datagram(data, addr)
    def _on_native_miio_closed(self, reason: str) -> None:
        if self._udp is not None:
            _LOG.debug("native MiIO UDP bus closed: %s", reason)
    def _on_native_miio_msg(
        self,
        did: str,
        addr: tuple[str, int],
        hdr_did: int,
        dev_stamp: int,
        acked_uplink: bool,
        plain_json: bytes,
    ) -> None:
        dev = self._devs.get(did) or self._match_dev(addr, hdr_did)
        if dev is None:
            return
        if "_on_datagram" in self.__dict__:
            self._on_datagram(dev.codec.pack(hdr_did, dev_stamp, plain_json), addr)
            return
        try:
            msg = decode_json(plain_json)
        except FrameError:
            return
        mid = msg.get("id")
        if type(mid) is not int:
            return
        now = time.monotonic()
        self._touch_reply_header(dev, hdr_did, dev_stamp, now)
        dev.rpc_misses = 0
        if self.subscribe and PU.is_uplink(msg):
            self._on_uplink(dev, mid, msg, now=now, already_acked=acked_uplink, skip_dup_check=acked_uplink)
            return
        dev.last_seen = now
        dev.seen_ev.set()
        fut = self._pending.get((dev.addr, mid)) or self._pending.get((addr, mid))
        if fut is not None and not fut.done():
            fut.set_result(msg)
    def _on_uplink(
        self,
        dev: _Dev,
        mid: int,
        msg: dict,
        now: float | None = None,
        *,
        already_acked: bool = False,
        skip_dup_check: bool = False,
    ) -> None:
        if now is None:
            now = _loop_time()
        dev.last_seen = now
        dev.seen_ev.set()
        excluded = dev.info.did in self._excluded
        if not excluded:
            self._mark(dev, True, now=now)
        dup = False
        if not skip_dup_check:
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
        if not already_acked:
            try:
                pkt = dev.codec.pack(dev.hdr_did, dev.stamp(now), f'{{"id":{mid},"result":{{"code":0}}}}'.encode())
                self._send(pkt, dev.addr)
            except (TransportError, OSError):
                pass
        if dup or excluded:
            return
        props, events = PU.parse_uplink(dev.info.did, msg, self.kind)
        for pv in props:
            if pv.key.did == dev.info.did:
                dev.uplink_seen = True
            if pv.key.did in self._children:
                self._children[pv.key.did].uplink_seen = True
            if pv.code == 0:
                self._record_pushed_key(pv.key.did, pv.key.siid, pv.key.piid, now)
            self.bus.publish(PROP, pv)
        for ev in events:
            if ev.did == dev.info.did:
                dev.uplink_seen = True
            if ev.did in self._children:
                self._children[ev.did].uplink_seen = True
            self.bus.publish(EVENT, ev)
    async def _wait_probe_wake(self, dev: _Dev, limit_s: float) -> float | None:
        """Send one 32-byte probe and return probe RTT in seconds, -1.0 if woken by other traffic, or None on timeout."""
        before = dev.last_seen
        prev_hello = dev.last_hello
        t_probe = time.monotonic()
        dev.seen_ev.clear()
        with contextlib.suppress(TransportError, OSError):
            self._send(self._probe, dev.addr)
        deadline = t_probe + limit_s
        while dev.last_seen == before:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(remaining):
                    await dev.seen_ev.wait()
            if dev.last_seen == before:
                dev.seen_ev.clear()
        if dev.last_seen == before:
            return None
        if dev.last_hello is not None and dev.last_hello != prev_hello:
            rtt_s = dev.last_hello - t_probe
            if 0.0 <= rtt_s < limit_s:
                return rtt_s
        return -1.0
    async def _keepalive(self, dev: _Dev, *, initial_delay: float = 0.0) -> None:
        """Probe the device; mark it offline (subscription lapsed) after 1 + 3 silent probes."""
        if initial_delay > 0.0:
            await asyncio.sleep(initial_delay)
        interval = PU.KA_MIN
        while dev.info.did not in self._excluded:
            answered = False
            attempts = 1 if dev.online is False else (1 + PU.FAST_PINGS)
            for probe_try in range(attempts):
                dtim_idle = probe_try == 0 and dev.last_seen > 0.0 and (time.monotonic() - dev.last_seen) >= 2.0
                if (
                    (dev.last_seen > 0.0 and attempts > 1 and probe_try >= attempts - 2)
                    or dev.online is False
                ):
                    self._maybe_send_subnet_wake(dev, offline_recovery=dev.online is False)
                rtt_s = await self._wait_probe_wake(dev, PU.FAST_PING)
                if rtt_s is not None:
                    if rtt_s >= 0.0:
                        if probe_try == 0 and rtt_s > _WAKE_PROBE_THRESHOLD_S:
                            if dev.rtt_ms_ewma is None or not dev.rtt_warm:
                                warm_s = await self._wait_probe_wake(dev, min(self.timeout, 0.5))
                                if warm_s is not None and warm_s >= 0.0:
                                    if not dev.rtt_warm and warm_s < rtt_s:
                                        dev.rtt_ms_ewma = None
                                    rtt_s = warm_s
                                    dev.rtt_warm = True
                                self._rtt(rtt_s, dev)
                            elif not dtim_idle:
                                self._rtt(rtt_s, dev)
                        else:
                            dev.rtt_warm = True
                            self._rtt(rtt_s, dev)
                    answered = True
                    break
            now = time.monotonic()
            if answered:
                self._mark(dev, True, now=now)
                if self._ip_missing and (now - self._last_rediscover) >= self._rediscover_cooldown(60.0):
                    self._spawn(self.rediscover_stale(min_interval=60.0))
                if dev.sub_unsupported or dev.plain_hellos >= 2:
                    interval = max(300.0, interval)
                else:
                    interval = PU.next_keepalive(interval)
                # uplink traffic also proves liveness: wait from the last packet seen
                while True:
                    wait = dev.last_seen + interval - time.monotonic()
                    if wait <= 0:
                        break
                    await asyncio.sleep(wait)
            else:
                if dev.subscribed:
                    _LOG.debug("miio %s: no keepalive answer; LAN push off until it returns", dev.info.did)
                was_offline = dev.online is False
                dev.subscribed = False
                dev.uplink_seen = False
                self._clear_pushed_keys(dev.info.did)
                if dev.last_seen == 0.0:
                    if not self.subscribe:
                        dev.dead_until = max(dev.dead_until, now + 300.0)
                    dev.fails = max(dev.fails, self.offline_after)
                    if not was_offline:
                        dev.online = False
                    if (now - self._last_rediscover) >= self._rediscover_cooldown(30.0):
                        self._spawn(self.rediscover_stale(min_interval=30.0))
                else:
                    dev.fails = max(dev.fails, self.offline_after - 1)
                    if not was_offline:
                        self._mark(dev, False, "keepalive: no answer", now=now)
                non_sub_host = dev.sub_unsupported or dev.plain_hellos >= 2
                if was_offline:
                    interval = min(300.0, max(PU.KA_MIN, interval * 2))
                elif non_sub_host:
                    interval = 300.0
                else:
                    interval = PU.KA_MIN
                await asyncio.sleep(interval)
    async def _probe_dev(
        self,
        dev: _Dev,
        timeout: float,
        *,
        record_rtt: bool = True,
    ) -> float:
        loop = self._loop or asyncio.get_running_loop()
        key = (dev.addr, dev.info.did)
        fut = loop.create_future()
        self._hello_wait[key] = fut
        try:
            t0 = time.monotonic()
            self._send(self._probe, dev.addr)
            async with asyncio.timeout(timeout):
                reply = await fut
        finally:
            if self._hello_wait.get(key) is fut:
                del self._hello_wait[key]
            if fut.done() and not fut.cancelled():
                fut.exception()
        now = time.monotonic()
        elapsed = now - t0
        dev.hdr_did = reply.did
        dev.dev_stamp = reply.stamp
        dev.stamp_base = now
        dev.last_hello = now
        if record_rtt:
            self._rtt(elapsed, dev)
        return elapsed
    async def _hello(self, dev: _Dev, timeout: float) -> None:
        async with dev.hello_lock:
            if dev.last_hello is not None and time.monotonic() - dev.last_hello < HELLO_MAX_AGE:
                return
            elapsed = await self._probe_dev(dev, timeout, record_rtt=False)
            if not self.subscribe or dev.rtt_ms_ewma is None:
                if elapsed <= _WAKE_PROBE_THRESHOLD_S:
                    dev.rtt_warm = True
                self._rtt(elapsed, dev)
    async def probe_device_now(self, did: str, *, timeout: float = 1.5, attempts: int = 2) -> bool:
        """Send bounded singleflight UDP wake probes to *did* without mutating failure counters."""
        if self._udp is None or did in self._excluded:
            return False
        dev = self._devs.get(did)
        if dev is None:
            return False
        existing = self._inflight_probes.get(did)
        if existing is not None and not existing.done():
            return await asyncio.shield(existing)

        async def _run_probe() -> bool:
            tries = max(1, int(attempts))
            per_try = max(0.2, float(timeout) / tries)
            for i in range(tries):
                if i > 0:
                    await asyncio.sleep(0.25)
                if self._devs.get(did) is not dev:
                    return False
                rtt_s = await self._wait_probe_wake(dev, per_try)
                if self._devs.get(did) is not dev:
                    return False
                if rtt_s is not None:
                    if rtt_s >= 0.0:
                        self._rtt(rtt_s, dev)
                    self._mark(dev, True, now=time.monotonic())
                    return True
            return False

        task = asyncio.create_task(_run_probe())
        self._inflight_probes[did] = task

        def _on_probe_done(done: asyncio.Task[bool]) -> None:
            if self._inflight_probes.get(did) is done:
                self._inflight_probes.pop(did, None)
            if not done.cancelled():
                with contextlib.suppress(BaseException):
                    done.exception()

        task.add_done_callback(_on_probe_done)
        return await asyncio.shield(task)
    async def ping(self, did: str | None = None) -> float:
        """Cheap 32-byte UDP probe; follows up once past DTIM sleep threshold and returns RTT in ms."""
        if self._udp is None:
            raise TransportError("transport not started")
        if did is not None:
            dev, _ = self._resolve_target(did)
        else:
            dev = next(
                (
                    d for d in self._devs.values()
                    if d.info.did not in self._excluded and d.online is not False
                ),
                None,
            ) or next(
                (d for d in self._devs.values() if d.info.did not in self._excluded),
                None,
            )
            if dev is None:
                raise NotSupported("miio: no devices")
        try:
            async with dev.hello_lock:
                elapsed = await self._probe_dev(dev, min(self.timeout, 1.0), record_rtt=False)
                if elapsed > _WAKE_PROBE_THRESHOLD_S:
                    with contextlib.suppress(TimeoutError, OSError):
                        warm_elapsed = await self._probe_dev(dev, min(self.timeout, 0.5), record_rtt=False)
                        if not dev.rtt_warm and warm_elapsed < elapsed:
                            dev.rtt_ms_ewma = None
                        elapsed = warm_elapsed
                dev.rtt_warm = True
                self._rtt(elapsed, dev)
        except (TimeoutError, OSError) as exc:
            raise TransportError(f"miio {dev.info.did}: ping {type(exc).__name__}") from exc
        self._mark(dev, True)
        return elapsed * 1000.0
    def _refresh_transport_rtt(self) -> None:
        """Expose median active device RTT so one sleeping outlier does not skew transport health."""
        samples = [
            d.rtt_ms_ewma
            for did, d in self._devs.items()
            if d.rtt_ms_ewma is not None and did not in self._excluded and d.online is not False
        ]
        if not samples:
            samples = [
                d.rtt_ms_ewma
                for did, d in self._devs.items()
                if d.rtt_ms_ewma is not None and did not in self._excluded
            ]
        if not samples:
            return
        samples.sort()
        mid = len(samples) // 2
        self.health.rtt_ms_ewma = (
            samples[mid] if len(samples) % 2 else (samples[mid - 1] + samples[mid]) * 0.5
        )
    def _rtt(self, seconds: float, dev: _Dev | None = None) -> None:
        ms = max(0.0, float(seconds) * 1000.0)
        if dev is None:
            self._record_rtt(ms, alpha=EWMA_ALPHA, clock=None)
            return
        dev.rtt_ms_ewma = compute_ewma(dev.rtt_ms_ewma, ms, EWMA_ALPHA)
        self._refresh_transport_rtt()
    def _record_rpc_rtt(self, seconds: float, dev: _Dev) -> None:
        """Track RPC roundtrip for adaptive timeouts; isolate UART waits when keepalive probes LAN RTT."""
        ms = max(0.0, float(seconds) * 1000.0)
        dev.rpc_rtt_ms_ewma = compute_ewma(dev.rpc_rtt_ms_ewma, ms, EWMA_ALPHA)
        if not self.subscribe or dev.rtt_ms_ewma is None:
            self._rtt(seconds, dev)
    def _propagate_parent_rtt(self, parent: _Dev, child_did: str) -> None:
        parent_wire_ms = (
            parent.rtt_ms_ewma
            if parent.rtt_ms_ewma is not None
            else self._last_op_rtt_ms.get(parent.info.did)
        )
        if parent_wire_ms is not None:
            self._last_op_rtt_ms[child_did] = parent_wire_ms
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return True only when connected, *did* was seen on LAN, and *did* is not sleepy."""
        if not self.health.connected:
            return False
        dev = self._devs.get(did)
        if dev is None:
            return False
        return dev.last_seen > 0.0 and not is_sleepy_device_info(dev.info)
    def _mark(self, dev: _Dev, ok: bool, err: str = "", *, now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        if ok:
            dev.fails = 0
            dev.dead_until = 0.0
            self.health.last_ok = now   # shared monotonic clock with all transports
            if dev.rpc_ok > 0:
                self.health.last_error = ""
            if dev.online is not True:
                dev.online = True
                dev.last_avail_pub = now
                self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, True, self.kind, origin=self))
                if dev.rtt_ms_ewma is not None:
                    self._refresh_transport_rtt()
            return
        dev.fails += 1
        self.health.last_error = err
        if dev.fails >= self.offline_after:
            if dev.last_seen == 0.0:
                dev.dead_until = now + 300.0
            if dev.online is not False:
                dev.online = False
                if dev.last_seen > 0.0:
                    self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, False, self.kind, origin=self))
                self._refresh_transport_rtt()
                if self._udp is not None and (now - self._last_rediscover) >= self._rediscover_cooldown(60.0):
                    self._spawn(self.rediscover_stale(min_interval=60.0))
    def _detach_pending_keys(
        self,
        pending_keys: list[tuple[tuple[str, int], int]],
        shared_fut: asyncio.Future | None,
    ) -> None:
        for pk in pending_keys:
            if self._pending.get(pk) is shared_fut:
                del self._pending[pk]
        pending_keys.clear()
    async def request(self, did: str, method: str, params: Any = None) -> Any:
        """Send one miio RPC and return its ``result``. Retries on timeout."""
        dev = self._devs.get(did)
        if dev is None:
            raise NotSupported(f"miio: unknown device {did}")
        high_prio = method not in ("get_properties", "get_prop", "get_status", PU.M_SUB)
        return await self._request(dev, method, [] if params is None else params, high_prio=high_prio)

    async def _request(self, dev: _Dev, method: str, params: Any, *, retry: bool = True, count_error: bool = True,
                       get_keys: list[PropKey] | None = None, get_did_json: str | None = None,
                       high_prio: bool = False) -> Any:
        """Send one RPC. With ``retry=False`` (non-idempotent calls such as
        actions) the RPC itself is sent at most once; only the handshake that
        precedes it may be retried, because nothing reached the device then."""
        loop = self._loop or asyncio.get_running_loop()
        budget_schedule = (
            (0.25, 0.5, min(0.8, self.max_timeout))
            if (retry and self.retries > 0 and self.timeout >= 0.8)
            else None
        )
        now0 = time.monotonic()
        dtim_idle = dev.last_seen > 0.0 and (now0 - dev.last_seen) > 2.0
        adaptive = retry and self.retries > 0 and dev.rpc_ok >= 2 and dev.rpc_rtt_ms_ewma is not None
        if budget_schedule is not None:
            if adaptive:
                timeout = min(
                    self.max_timeout,
                    max(0.15, dev.rpc_rtt_ms_ewma * 2.5 / 1000.0),
                )
                if dtim_idle:
                    timeout = max(timeout, min(0.45, self.timeout))
            else:
                timeout = min(0.45, self.timeout) if dtim_idle else budget_schedule[0]
        else:
            timeout = (
                min(self.timeout, max(0.30, dev.rpc_rtt_ms_ewma * 3.5 / 1000.0))
                if adaptive
                else self.timeout
            )
        last = "timeout"
        quiet_probe = False
        ambiguous = False
        any_sent = False
        is_multi_get = method == "get_properties" and (
            (get_keys is not None and len(get_keys) > 1)
            or (isinstance(params, list) and len(params) > 1)
        )
        shared_fut = loop.create_future() if retry else None
        pending_keys: list[tuple[tuple[str, int], int]] = []
        sent_at: dict[int, float] = {}
        use_high = high_prio or _REQUEST_HIGH_PRIO.get()
        try:
            async with (dev.sem.high() if (use_high and hasattr(dev.sem, "high")) else dev.sem):
                for attempt in range(self.retries + 1):
                    sent = False
                    if attempt:
                        if quiet_probe and attempt > 1:
                            break
                        delay = (
                            min(self.retry_delay, 0.03)
                            if (attempt == 1 and retry and dev.rpc_ok >= 2)
                            else capped_doubling(self.retry_delay, float("inf"), attempt - 1)
                        )
                        await asyncio.sleep(delay)
                        if dev.rpc_ok == 0 or dev.rpc_misses >= 2:
                            dev.last_hello = None
                    try:
                        if shared_fut is not None and shared_fut.done():
                            t0 = time.monotonic()
                            msg = shared_fut.result()
                        else:
                            now = time.monotonic()
                            if dev.last_hello is None or (now - dev.last_hello) >= HELLO_MAX_AGE:
                                await self._hello(dev, timeout)
                                now = time.monotonic()
                            mid = dev.next_id
                            dev.next_id = (mid + 1) % 2_000_000_000 or 1
                            if get_keys is not None:
                                did_q = get_did_json if get_did_json is not None else dev.did_json
                                p_json = ",".join(f'{{"did":{did_q},"siid":{k.siid},"piid":{k.piid}}}' for k in get_keys)
                                plain = f'{{"id":{mid},"method":"get_properties","params":[{p_json}]}}'.encode()
                            else:
                                plain = encode_request(mid, method, params)
                            pkt = dev.codec.pack(dev.hdr_did, dev.stamp(now), plain)
                            key = (dev.addr, mid)
                            if shared_fut is not None:
                                self._pending[key] = shared_fut
                                pending_keys.append(key)
                                t0 = time.monotonic()
                                sent_at[mid] = t0
                                self._send(pkt, dev.addr)
                                sent = True
                                any_sent = True
                                async with asyncio.timeout(timeout):
                                    msg = await asyncio.shield(shared_fut)
                            else:
                                fut = loop.create_future()
                                self._pending[key] = fut
                                try:
                                    t0 = time.monotonic()
                                    sent_at[mid] = t0
                                    self._send(pkt, dev.addr)
                                    sent = True
                                    any_sent = True
                                    async with asyncio.timeout(timeout):
                                        msg = await fut
                                except TransportError as exc:
                                    if sent and not retry:
                                        raise AmbiguousTransportError(
                                            f"miio {dev.info.did}: aborted after send ({exc})"
                                        ) from exc
                                    raise
                                finally:
                                    self._pending.pop(key, None)
                                    if fut.done() and not fut.cancelled():
                                        fut.exception()
                        ans_mid = msg.get("id")
                        rpc_elapsed = max(0.0, time.monotonic() - sent_at.get(ans_mid, t0))
                        if count_error:
                            self._record_rpc_rtt(rpc_elapsed, dev)
                            self._last_op_rtt_ms[dev.info.did] = (
                                dev.rtt_ms_ewma
                                if dev.rtt_ms_ewma is not None
                                else rpc_elapsed * 1000.0
                            )
                    except _InvalidJsonReplyError as exc:
                        if is_multi_get:
                            raise
                        dev.rpc_misses += 1
                        last = f"{method}: {type(exc).__name__}"
                        if count_error and not self.subscribe:
                            self._record_error(last, err_type=type(exc).__name__)
                        if sent and not retry:
                            ambiguous = True
                            break
                        if shared_fut is not None:
                            self._detach_pending_keys(pending_keys, shared_fut)
                            shared_fut = loop.create_future()
                        continue
                    except (TimeoutError, OSError) as exc:
                        dev.rpc_misses += 1
                        if sent:
                            last = f"{method}: {type(exc).__name__}"
                        else:
                            kind_name = "HandshakeUnreachable" if isinstance(exc, TimeoutError) else type(exc).__name__
                            last = f"hello: {kind_name}"
                        quiet_probe = self.subscribe and count_error and dev.rpc_ok == 0 and dev.last_hello is not None
                        if count_error and not quiet_probe and not self.subscribe:
                            self._record_error(last, err_type=type(exc).__name__)
                        if budget_schedule is not None:
                            sched_to = budget_schedule[min(attempt + 1, len(budget_schedule) - 1)]
                            timeout = max(sched_to, min(self.max_timeout, timeout * 1.5))
                        else:
                            next_to = min(timeout * 2, self.max_timeout)
                            timeout = max(min(self.timeout, self.max_timeout), next_to) if attempt == 0 else next_to
                        if sent and not retry:
                            ambiguous = True
                            break  # the device may have run it already: never resend
                        if attempt == 0 and retry and self.retries > 0 and dev.last_seen > 0.0 and isinstance(exc, TimeoutError):
                            self._maybe_send_subnet_wake(dev, offline_recovery=False)
                        continue
                    dev.rpc_fails = 0
                    dev.rpc_misses = 0
                    dev.rpc_backoff_until = 0.0
                    if count_error:
                        self._mark(dev, True)
                    err = msg.get("error")
                    if err:
                        if type(err) is dict:
                            raw_code = err.get("code")
                            parsed_code = coerce_int(raw_code)
                            err_code = -1 if parsed_code is None else parsed_code
                            is_child_req = get_did_json is not None or (
                                isinstance(params, list)
                                and bool(params)
                                and isinstance(params[0], dict)
                                and params[0].get("did") not in (None, dev.info.did)
                            ) or (
                                isinstance(params, dict)
                                and params.get("did") not in (None, dev.info.did)
                            )
                            if retry and err_code == -9999 and attempt < self.retries and (dev.legacy is False or is_child_req):
                                dev.next_id = (dev.next_id + 100) % 2_000_000_000 or 1
                                if shared_fut is not None:
                                    self._detach_pending_keys(pending_keys, shared_fut)
                                    shared_fut = loop.create_future()
                                continue
                            raise MiioError(err_code, str(err.get("message", "")))
                        raise MiioError(-1, str(err))
                    dev.rpc_ok += 1
                    dev.rpc_unsupported = False
                    return msg.get("result")
        finally:
            self._detach_pending_keys(pending_keys, shared_fut)
            if shared_fut is not None:
                if shared_fut.done() and not shared_fut.cancelled():
                    with contextlib.suppress(BaseException):
                        _ = shared_fut.exception()
                elif not shared_fut.done():
                    shared_fut.cancel()
        if quiet_probe:
            dev.rpc_fails += 1
            if dev.rpc_fails >= 2:
                dev.rpc_unsupported = True
                dev.rpc_unsupported_until = time.monotonic() + 1800.0
                if not dev.park_logged:
                    dev.park_logged = True
                    _LOG.info(
                        "miio %s (%s): answered hello but ignored encrypted RPC; backing off for 30m",
                        dev.info.did, dev.info.model,
                    )
                else:
                    _LOG.debug(
                        "miio %s (%s): answered hello but ignored encrypted RPC; backing off for 30m",
                        dev.info.did, dev.info.model,
                    )
        elif count_error:
            if self.subscribe:
                self._record_error(last, err_type="TimeoutError" if "Timeout" in last else "OSError")
            dev.rpc_fails += 1
            if dev.rpc_fails >= 3:
                dev.rpc_backoff_until = time.monotonic() + capped_doubling(
                    120.0, 1800.0, dev.rpc_fails - 3
                )
            self._mark(dev, False, last)
        if ambiguous:
            raise AmbiguousTransportError(f"miio {dev.info.did}: no reply ({last})")
        if not any_sent:
            raise TransportError(f"miio {dev.info.did}: handshake unreachable ({last})")
        raise TransportError(f"miio {dev.info.did}: no reply ({last})")
    # ------------------------------------------------------------ MIoT
    def _resolve_target(self, did: str) -> tuple[_Dev, _ChildDev | None]:
        if self._udp is None or did in self._excluded:
            raise NotSupported(f"miio: cannot reach {did}")
        dev = self._devs.get(did)
        if dev is not None:
            return dev, None
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            if parent is not None and child.parent_did not in self._excluded:
                return parent, child
        raise NotSupported(f"miio: cannot reach {did}")
    def _park_child_unsupported(self, child: _ChildDev, parent: _Dev, reason: str) -> NotSupported:
        child.rpc_unsupported = True
        child.rpc_unsupported_until = time.monotonic() + 1800.0
        if not child.park_logged:
            child.park_logged = True
            _LOG.info("miio %s (via %s): child MIoT RPC unsupported (%s); parking for 30m",
                      child.info.did, parent.info.did, reason)
        else:
            _LOG.debug("miio %s (via %s): child MIoT RPC unsupported (%s); parking for 30m",
                       child.info.did, parent.info.did, reason)
        return NotSupported(f"miio {child.info.did}: {reason}")
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        first_did = keys[0].did
        if len(keys) == 1:
            dev, child = self._resolve_target(first_did)
            if child is None:
                return await self._get_dev_list(dev, keys)
            found = await self._get_child(dev, child, keys)
            return [found[keys[0]]]
        single_did = True
        for k in keys:
            if k.did != first_did:
                single_did = False
                break
        if single_did:
            dev, child = self._resolve_target(first_did)
            if child is None:
                return await self._get_dev_list(dev, keys)
            found = await self._get_child(dev, child, keys)
            return [found[k] for k in keys]
        targets = {d: self._resolve_target(d) for d in {k.did for k in keys}}
        by_dev: dict[str, list[PropKey]] = {}
        for k in keys:
            by_dev.setdefault(k.did, []).append(k)
        parts = await asyncio.gather(*(
            (self._get_child(targets[d][0], targets[d][1], ks)
             if targets[d][1] is not None else self._get_dev_list(targets[d][0], ks))
            for d, ks in by_dev.items()
        ))
        found: dict[PropKey, PropValue] = {}
        for part in parts:
            if isinstance(part, dict):
                found.update(part)
            else:
                for pv in part:
                    found[pv.key] = pv
        return [found[k] for k in keys]
    async def _get_child(self, parent: _Dev, child: _ChildDev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        uniq = list(dict.fromkeys(keys))
        if parent.legacy:
            raise self._park_child_unsupported(child, parent, "parent is legacy")
        if not child.hints_applied:
            await self._load_child_hints(child)
        step = max(1, child.batch_size)
        chunks = [uniq[i:i + step] for i in range(0, len(uniq), step)]
        out: dict[PropKey, PropValue] = {}
        downsize_retried = False
        tried_step_1 = False
        target_did = child.info.did
        while chunks:
            chunk = chunks.pop(0)
            try:
                result = await self._request(
                    parent, "get_properties", None, get_keys=chunk, get_did_json=child.did_json,
                )
            except MiioError as exc:
                if exc.code in _CHILD_UNSUPPORTED_CODES:
                    raise self._park_child_unsupported(child, parent, str(exc)) from exc
                raise
            except _InvalidJsonReplyError:
                if not downsize_retried and len(chunk) > 1:
                    _LOG.info(
                        "miio %s (via %s): corrupt JSON on %d-prop get; stepping down to chunk=1",
                        target_did, parent.info.did, len(chunk),
                    )
                    downsize_retried = True
                    tried_step_1 = True
                    child.batch_size = 1
                    pending = [k for c in (chunk, *chunks) for k in c]
                    chunks = [[k] for k in pending]
                    continue
                child.rpc_fails += 1
                if child.rpc_fails >= 3:
                    child.rpc_backoff_until = time.monotonic() + capped_doubling(120.0, 1800.0, child.rpc_fails - 3)
                raise
            except TransportError:
                if not downsize_retried and len(chunk) > 1 and parent.last_hello is not None:
                    downsize_retried = True
                    new_step = 4 if len(chunk) > 4 else 1
                    tried_step_1 = new_step == 1
                    pending = [k for c in (chunk, *chunks) for k in c]
                    chunks = [pending[i:i + new_step] for i in range(0, len(pending), new_step)]
                    continue
                child.rpc_fails += 1
                if child.rpc_fails >= 3:
                    child.rpc_backoff_until = time.monotonic() + capped_doubling(120.0, 1800.0, child.rpc_fails - 3)
                raise
            part = self._match(parent, chunk, result, with_value=True, target_did=target_did)
            if child.rpc_ok == 0 and part and all(pv.code in (-4001, -4004, CODE_MISSING) for pv in part.values()):
                raise self._park_child_unsupported(child, parent, "child returned only missing/unmapped codes")
            if any(pv.code == 0 for pv in part.values()):
                child.rpc_ok += 1
                child.rpc_fails = 0
                child.rpc_backoff_until = 0.0
                child.rpc_unsupported = False
                self._propagate_parent_rtt(parent, target_did)
            if tried_step_1:
                child.batch_size = 1
            out.update(part)
        return out
    async def _get_dev_list(self, dev: _Dev, keys: list[PropKey]) -> list[PropValue]:
        if dev.map_task is not None:
            await self._ensure_legacy_map(dev)
        uniq = keys if len(keys) <= 1 else list(dict.fromkeys(keys))
        if dev.legacy:
            found = await (self._get_roborock(dev, uniq) if dev.is_roborock else self._get_legacy(dev, uniq))
            return [found[k] for k in keys]
        vals = await self._get_dev_miot_list(dev, uniq)
        if vals is None:
            found = await (self._get_roborock(dev, uniq) if dev.is_roborock else self._get_legacy(dev, uniq))
            return [found[k] for k in keys]
        if len(uniq) == len(keys):
            return vals
        by_k = dict(zip(uniq, vals, strict=True))
        return [by_k[k] for k in keys]
    @staticmethod
    def _step_down_json_chunks(dev: _Dev, remaining_chunks: list[list[PropKey]]) -> list[list[PropKey]]:
        dev.parallel_ok = False
        dev.batch_size = 1
        return [[k] for c in remaining_chunks for k in c]
    async def _get_dev_miot_list(self, dev: _Dev, uniq: list[PropKey]) -> list[PropValue] | None:
        """Batched ``get_properties``, 10 props per packet; None means device is legacy."""
        step = max(1, dev.batch_size)
        chunks = [uniq] if len(uniq) <= step else [uniq[i:i + step] for i in range(0, len(uniq), step)]
        out: list[PropValue] = []
        downsize_retried = False
        tried_step_1 = False
        parallel = len(chunks) > 1 and self.max_inflight > 1 and dev.parallel_ok
        ci = 0
        while ci < len(chunks):
            if parallel and dev.legacy is not None and len(chunks) - ci > 1 and not downsize_retried:
                try:
                    parts = await asyncio.gather(*(self._get_chunk_list(dev, c) for c in chunks[ci:]))
                except (MiioError, NotSupported):
                    raise
                except _InvalidJsonReplyError:
                    if any(len(c) > 1 for c in chunks[ci:]):
                        _LOG.info(
                            "miio %s (%s): corrupt JSON on multi-prop get; stepping down to chunk=1",
                            dev.info.did, dev.info.model,
                        )
                        downsize_retried = True
                        parallel = False
                        tried_step_1 = True
                        chunks = self._step_down_json_chunks(dev, chunks[ci:])
                        ci = 0
                        continue
                    raise
                except TransportError:
                    _LOG.info("miio %s: parallel get failed, using one packet at a time", dev.info.did)
                    dev.parallel_ok = False
                    parallel = False
                    continue
                for part in parts:
                    if part is None:
                        return None
                    out.extend(part)
                return out
            chunk = chunks[ci]
            try:
                part = await self._get_chunk_list(dev, chunk)
            except (MiioError, NotSupported):
                raise
            except _InvalidJsonReplyError:
                if not downsize_retried and len(chunk) > 1:
                    _LOG.info(
                        "miio %s (%s): corrupt JSON on %d-prop get; stepping down to chunk=1",
                        dev.info.did, dev.info.model, len(chunk),
                    )
                    downsize_retried = True
                    parallel = False
                    tried_step_1 = True
                    chunks = self._step_down_json_chunks(dev, chunks[ci:])
                    ci = 0
                    continue
                raise
            except TransportError:
                if not downsize_retried and len(chunk) > 1 and dev.last_hello is not None:
                    downsize_retried = True
                    parallel = False
                    if len(chunk) > 4:
                        new_step = 4
                        dev.batch_size = min(dev.batch_size, 4)
                    else:
                        new_step = 1
                        tried_step_1 = True
                    pending_keys = [k for c in chunks[ci:] for k in c]
                    chunks = [pending_keys[i:i + new_step] for i in range(0, len(pending_keys), new_step)]
                    ci = 0
                    continue
                raise
            if part is None:
                return None
            if tried_step_1:
                dev.batch_size = 1
            out.extend(part)
            ci += 1
        return out
    @staticmethod
    def _looks_legacy_unsupported_result(result: Any) -> bool:
        if result is None:
            return True
        if isinstance(result, dict):
            code = result.get("code")
            return type(code) is int and code in METHOD_NOT_FOUND
        if isinstance(result, list) and result:
            if all(isinstance(x, dict) and type(x.get("code")) is int and x.get("code") in METHOD_NOT_FOUND for x in result):
                return True
            if result == ["unknown_method"]:
                return True
        return False
    def _park_dev_unsupported(self, dev: _Dev, code: int, msg: str) -> _MiioNotSupported:
        if dev.rpc_ok == 0 and not dev.legacy_rules and not dev.action_rules:
            dev.rpc_unsupported = True
            dev.rpc_unsupported_until = time.monotonic() + 1800.0
            if not dev.park_logged:
                dev.park_logged = True
                _LOG.info(
                    "miio %s (%s): local MIoT RPC unsupported (%s); parking for 30m",
                    dev.info.did, dev.info.model, code,
                )
        return _MiioNotSupported(code, msg)
    async def _get_chunk_list(self, dev: _Dev, chunk: list[PropKey]) -> list[PropValue] | None:
        """One ``get_properties`` packet; None means the device turned out to be legacy."""
        legacy_probe = dev.legacy is None and (bool(dev.legacy_map) or dev.is_roborock)
        try:
            result = await self._request(dev, "get_properties", None, count_error=not legacy_probe, get_keys=chunk)
        except MiioError as exc:
            if exc.code in METHOD_NOT_FOUND:
                if legacy_probe:
                    dev.legacy = True
                    return None
                if not dev.legacy_map and not dev.is_roborock:
                    raise self._park_dev_unsupported(dev, exc.code, str(exc)) from exc
            raise
        except _InvalidJsonReplyError:
            raise
        except TransportError:
            if legacy_probe and dev.last_hello is not None:
                dev.legacy = True
                return None
            raise
        if legacy_probe and self._looks_legacy_unsupported_result(result):
            dev.legacy = True
            return None
        if legacy_probe:
            self._mark(dev, True)
        dev.legacy = False
        return self._match_list(dev, chunk, result, with_value=True)
    @staticmethod
    def _parse_item_code(item: dict[str, Any]) -> int:
        err = item.get("error")
        if err:
            if isinstance(err, dict):
                val = coerce_int(err.get("code"))
                if val is not None and val != 0:
                    return val
            return -1
        raw_code = item.get("code", 0)
        if raw_code is None:
            return 0
        val = coerce_int(raw_code)
        return -1 if val is None else val
    def _match_list(self, dev: _Dev, chunk: list[PropKey], result: Any,
                    *, with_value: bool, target_did: str | None = None) -> list[PropValue]:
        now = time.monotonic()
        kind = self.kind
        if type(result) is list and len(result) == len(chunk) and target_did is None:
            out: list[PropValue] = []
            in_order = True
            for k, item in zip(chunk, result, strict=True):
                if type(item) is not dict:
                    in_order = False
                    break
                raw_s = item.get("siid")
                raw_p = item.get("piid")
                if type(raw_s) is not int or type(raw_p) is not int or raw_s != k.siid or raw_p != k.piid:
                    in_order = False
                    break
                out.append(PropValue(key=k, value=item.get("value") if with_value else None,
                                     code=self._parse_item_code(item), ts=now, source=kind))
            if in_order:
                return out

        idx: dict[tuple[int, int], dict] = {}
        fallback_code: int | None = None
        if isinstance(result, dict):
            if "siid" in result and "piid" in result:
                siid = coerce_int(result["siid"])
                piid = coerce_int(result["piid"])
                if siid is not None and piid is not None:
                    idx[(siid, piid)] = result
            if result.get("error"):
                fallback_code = self._parse_item_code(result)
            elif "code" in result and result["code"] is not None:
                parsed = self._parse_item_code(result)
                if parsed != 0 or (not with_value and not ("siid" in result and "piid" in result)):
                    fallback_code = parsed
            elif not with_value and not ("siid" in result and "piid" in result):
                fallback_code = 0
        elif isinstance(result, list):
            if not with_value and result in (["ok"], [0]):
                fallback_code = 0
            for item in result:
                if not isinstance(item, dict):
                    continue
                if target_did is not None and "did" in item:
                    item_did = str(item["did"])
                    if item_did != target_did and item_did != dev.info.did:
                        continue
                if "siid" in item and "piid" in item:
                    siid = coerce_int(item["siid"])
                    piid = coerce_int(item["piid"])
                    if siid is not None and piid is not None:
                        idx[(siid, piid)] = item
                elif fallback_code is None:
                    if item.get("error"):
                        fallback_code = self._parse_item_code(item)
                    elif "code" in item and item["code"] is not None:
                        parsed = self._parse_item_code(item)
                        if parsed != 0 or not with_value:
                            fallback_code = parsed
                    elif not with_value:
                        fallback_code = 0
        elif not with_value and (result == "ok" or (type(result) is int and result == 0) or result is True):
            fallback_code = 0
        out = []
        for k in chunk:
            item = idx.get((k.siid, k.piid))
            if item is None:
                code = fallback_code if fallback_code is not None else CODE_MISSING
                out.append(PropValue(key=k, value=None, code=code, ts=now, source=kind))
            else:
                out.append(PropValue(key=k, value=item.get("value") if with_value else None,
                                     code=self._parse_item_code(item), ts=now, source=kind))
        return out
    def _match(self, dev: _Dev, chunk: list[PropKey], result: Any,
               *, with_value: bool, target_did: str | None = None) -> dict[PropKey, PropValue]:
        return dict(zip(chunk, self._match_list(dev, chunk, result, with_value=with_value, target_did=target_did),
                        strict=True))
    async def _get_legacy(self, dev: _Dev, keys: list[PropKey]) -> dict[PropKey, PropValue]:
        out: dict[PropKey, PropValue] = {}
        lmap = dev.legacy_map
        lrules = dev.legacy_rules
        mapped = [k for k in keys if (k.siid, k.piid) in lmap] if lmap else []
        for k in keys:
            if k not in mapped:
                out[k] = PropValue(key=k, value=None, code=CODE_UNMAPPED, source=self.kind)
        for i in range(0, len(mapped), BATCH):
            chunk = mapped[i:i + BATCH]
            names = [lmap[(k.siid, k.piid)] for k in chunk]  # type: ignore[index]
            result = await self._request(dev, "get_prop", names)
            values = result if isinstance(result, list) else []
            for j, k in enumerate(chunk):
                if j < len(values):
                    rule = lrules.get((k.siid, k.piid)) if lrules else None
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
        return await self._write_plans(dev, ((v, encode_roborock_set(v)) for v in vals))

    async def _write_plans(self, dev: _Dev, planned: Iterable[tuple[PropValue, Any]]) -> list[PropValue]:
        """Send each ``(value, (method, params) or None)`` as its own miio call, in order (the
        iterable may compute plans lazily); ``None`` -> unmapped, ``"ok"`` / ``["ok"]`` / ``0`` -> 0."""
        res: list[PropValue] = []
        for v, plan in planned:
            if plan is None:
                res.append(PropValue(key=v.key, value=v.value, code=CODE_UNMAPPED, source=self.kind))
                continue
            method, params = plan
            tok = _REQUEST_HIGH_PRIO.set(True)
            try:
                result = await self._request(dev, method, params)
            except TransportError as exc:
                res.append(PropValue(key=v.key, value=v.value, code=getattr(exc, "code", None) or -1,
                                     source=self.kind))
                continue
            finally:
                _REQUEST_HIGH_PRIO.reset(tok)
            ok = (
                result == "ok"
                or (isinstance(result, list) and result[:1] in (["ok"], [0]))
                or (type(result) is int and result == 0)
                or result is True
                or (
                    isinstance(result, dict)
                    and not result.get("error")
                    and (
                        result.get("code") is None
                        or (type(result.get("code")) is int and is_write_ok(result["code"]))
                    )
                )
            )
            res.append(PropValue(key=v.key, value=v.value, code=0 if ok else -1, source=self.kind))
        return res
    @staticmethod
    def _is_synthetic_rpc_did(did: str | None) -> bool:
        s = (did or "").strip()
        return not s or s == "0" or s.startswith(("miio-", "lan-"))

    async def _resolve_rpc_did(self, dev: _Dev, raw_did: str) -> str:
        if self._is_synthetic_rpc_did(raw_did):
            if not dev.hdr_did:
                await self._hello(dev, self.timeout)
            if dev.hdr_did:
                return str(dev.hdr_did)
        return raw_did

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        nhub = getattr(self, "_native_hub", None)
        nbid = getattr(self, "_native_bus_id", None)
        if nhub is not None and nbid is not None:
            for v in values:
                nhub.miio_invalidate_prop(nbid, v.key.did, v.key.siid, v.key.piid)
        targets = {d: self._resolve_target(d) for d in {v.key.did for v in values}}
        by_dev: dict[str, list[PropValue]] = {}
        for v in values:
            by_dev.setdefault(v.key.did, []).append(v)

        async def one(target: tuple[_Dev, _ChildDev | None], vals: list[PropValue]) -> list[PropValue]:
            dev, child = target
            if child is not None:
                if dev.legacy:
                    raise self._park_child_unsupported(child, dev, "parent is legacy")
                res: list[PropValue] = []
                step = min(max(1, child.batch_size), _SET_BATCH)
                for i in range(0, len(vals), step):
                    chunk = vals[i:i + step]
                    params = [{"did": child.info.did, "siid": v.key.siid, "piid": v.key.piid,
                               "value": v.value} for v in chunk]
                    try:
                        result = await self._request(dev, "set_properties", params, high_prio=True)
                    except MiioError as exc:
                        if exc.code in _CHILD_UNSUPPORTED_CODES:
                            raise self._park_child_unsupported(child, dev, str(exc)) from exc
                        raise
                    self._propagate_parent_rtt(dev, child.info.did)
                    got = self._match(dev, [v.key for v in chunk], result, with_value=False, target_did=child.info.did)
                    for v in chunk:
                        pv = got[v.key]
                        res.append(PropValue(key=v.key, value=v.value,
                                             code=0 if is_write_ok(pv.code) else pv.code,
                                             source=self.kind,
                                             origin=CLIENT_FILLED_ORIGIN))
                return res
            if dev.map_task is not None:
                await self._ensure_legacy_map(dev)
            if dev.legacy:
                if dev.is_roborock:
                    return await self._set_roborock(dev, vals)
                return await self._set_legacy(dev, vals)
            res: list[PropValue] = []
            step = min(max(1, dev.batch_size), _SET_BATCH)
            rpc_did = await self._resolve_rpc_did(dev, dev.info.did)
            for i in range(0, len(vals), step):
                chunk = vals[i:i + step]
                params = [{"did": rpc_did, "siid": v.key.siid, "piid": v.key.piid,
                           "value": v.value} for v in chunk]
                try:
                    result = await self._request(dev, "set_properties", params, high_prio=True)
                except MiioError as exc:
                    if exc.code in METHOD_NOT_FOUND:
                        if dev.legacy is None and (dev.legacy_rules or dev.is_roborock):
                            dev.legacy = True          # first contact was a write: learn it here
                            return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                        if not dev.legacy_map and not dev.is_roborock:
                            raise self._park_dev_unsupported(dev, exc.code, str(exc)) from exc
                    raise
                if i == 0 and dev.legacy is None and (dev.legacy_rules or dev.is_roborock) and self._looks_legacy_unsupported_result(result):
                    dev.legacy = True
                    return await (self._set_roborock(dev, vals) if dev.is_roborock else self._set_legacy(dev, vals))
                got = self._match(dev, [v.key for v in chunk], result, with_value=False)
                for v in chunk:
                    pv = got[v.key]
                    res.append(PropValue(key=v.key, value=v.value,
                                         code=0 if is_write_ok(pv.code) else pv.code,
                                         source=self.kind,
                                         origin=CLIENT_FILLED_ORIGIN))
            return res

        parts = await asyncio.gather(*(one(targets[d], vs) for d, vs in by_dev.items()))
        queue = {d: iter(p) for d, p in zip(by_dev, parts, strict=True)}
        return [next(queue[v.key.did]) for v in values]
    async def _set_legacy(self, dev: _Dev, vals: list[PropValue]) -> list[PropValue]:
        """Legacy write through the model's miio setter (ordering power-on ahead of level/CT)."""
        lrules = dev.legacy_rules
        indexed: list[tuple[int, PropValue, Any]] = []
        for idx, v in enumerate(vals):
            rule = lrules.get((v.key.siid, v.key.piid)) if lrules else None
            indexed.append((idx, v, rule.encode(v.value) if rule is not None else None))
        if not any(p is not None for _, _, p in indexed):
            raise NotSupported(f"miio {dev.info.did}: legacy device, no setter for these properties")
        if len(indexed) > 1 and any(
            p is not None
            and p[0] == "set_power"
            and (isinstance(p[1], (list, tuple)) and p[1][:1] in (["on"], ("on",), [1], (1,), [True], (True,)))
            for _, _, p in indexed[1:]
        ):
            exec_order = sorted(
                indexed,
                key=lambda it: 0
                if (
                    it[2] is not None
                    and it[2][0] == "set_power"
                    and isinstance(it[2][1], (list, tuple))
                    and it[2][1][:1] in (["on"], ("on",), [1], (1,), [True], (True,))
                )
                else 1,
            )
            exec_res = await self._write_plans(dev, ((v, p) for _, v, p in exec_order))
            out: list[PropValue | None] = [None] * len(vals)
            for (orig_idx, _, _), pv_res in zip(exec_order, exec_res, strict=True):
                out[orig_idx] = pv_res
            return [r for r in out if r is not None]
        return await self._write_plans(dev, ((v, p) for _, v, p in indexed))
    async def _exec_mapped_action(
        self, dev: _Dev, call: ActionCall, plan: tuple[str, Any] | None, label: str
    ) -> dict:
        if plan is None:
            raise NotSupported(f"miio {call.did}: unsupported {label} action {call.siid}.{call.aiid}")
        method, params = plan
        try:
            result = await self._request(dev, method, params, retry=False, high_prio=True)
        except MiioError as exc:
            _raise_mapped_action_error(call.did, exc)
        return _normalize_action_result(call.did, result)
    async def _call_roborock_action(self, dev: _Dev, call: ActionCall) -> dict:
        plan = encode_roborock_action(call)
        if plan is None:
            arules = dev.action_rules
            rule = arules.get((call.siid, call.aiid)) if arules else None
            plan = rule.encode(call.params) if rule is not None else None
        return await self._exec_mapped_action(dev, call, plan, "roborock")
    async def _call_legacy_action(self, dev: _Dev, call: ActionCall) -> dict:
        arules = dev.action_rules
        rule = arules.get((call.siid, call.aiid)) if arules else None
        plan = rule.encode(call.params) if rule is not None else None
        return await self._exec_mapped_action(dev, call, plan, "legacy")
    async def _try_fallback_action(self, dev: _Dev, call: ActionCall) -> dict | None:
        if dev.is_roborock:
            dev.legacy = True
            return await self._call_roborock_action(dev, call)
        if dev.action_rules or dev.legacy_rules:
            dev.legacy = True
            return await self._call_legacy_action(dev, call)
        return None
    async def call_action(self, call: ActionCall) -> dict:
        dev, child = self._resolve_target(call.did)
        if child is None and dev.map_task is not None:
            await self._ensure_legacy_map(dev)
        if child is None and dev.legacy:
            if dev.is_roborock:
                return await self._call_roborock_action(dev, call)
            return await self._call_legacy_action(dev, call)
        act_did = await self._resolve_rpc_did(dev, call.did) if child is None else call.did
        params = {"did": act_did, "siid": call.siid, "aiid": call.aiid, "in": list(call.params)}
        try:
            result = await self._request(dev, "action", params, retry=False, high_prio=True)
        except MiioError as exc:
            if child is None and exc.code in METHOD_NOT_FOUND and dev.legacy is None:
                fallback = await self._try_fallback_action(dev, call)
                if fallback is not None:
                    return fallback
            if child is None and exc.code in METHOD_NOT_FOUND and not dev.legacy_map and not dev.is_roborock:
                self._park_dev_unsupported(dev, exc.code, str(exc))
                raise NotSupported(f"miio {call.did}: action unsupported ({exc.code})") from exc
            if child is not None and exc.code in _CHILD_UNSUPPORTED_CODES:
                raise self._park_child_unsupported(child, dev, str(exc)) from exc
            _raise_mapped_action_error(call.did, exc)
        if child is None and dev.legacy is None and self._looks_legacy_unsupported_result(result):
            fallback = await self._try_fallback_action(dev, call)
            if fallback is not None:
                return fallback
        if child is not None and dev.info.did in self._last_op_rtt_ms:
            self._propagate_parent_rtt(dev, child.info.did)
        return _normalize_action_result(call.did, result)


def _raise_mapped_action_error(did: str, exc: MiioError) -> None:
    if exc.code in ACTION_UNSUPPORTED_CODES:
        raise NotSupported(f"miio {did}: action unsupported ({exc.code})") from exc
    if exc.code in ACTION_AMBIGUOUS_CODES:
        raise AmbiguousTransportError(f"miio {did}: action ambiguous ({exc.code})") from exc
    raise exc


def _normalize_action_result(did: str, result: Any) -> dict:
    if isinstance(result, dict):
        code = result.get("code")
        if is_strict_int(code):
            if is_write_ok(code):
                return {**result, "code": 0} if code != 0 else result
            if code in ACTION_UNSUPPORTED_CODES:
                raise NotSupported(f"miio {did}: action unsupported ({code})")
            if code in ACTION_AMBIGUOUS_CODES:
                raise AmbiguousTransportError(f"miio {did}: action ambiguous ({code})")
            raise MiioError(code, str(result.get("message", "")))
        return result
    return {"code": 0, "out": result if isinstance(result, list) else []}
