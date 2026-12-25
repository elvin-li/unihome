# ruff: noqa: E402, F401, F811, F821, F822
"""miio LAN transport: one shared asyncio UDP socket for all configured devices."""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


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
        if self.did_int is None and self.info.did.isdigit():
            self.did_int = int(self.info.did)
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
        return self.dev_stamp + int(now - self.stamp_base) + 1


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

    __slots__ = ("_bus_id", "_closing", "_hub", "_sockname")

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


_load_split_part('_transport_miiolantransport_1_1', globals())
_load_split_part('_transport_miiolantransport_2_2', globals())
_load_split_part('_transport_miiolantransport_3_3', globals())
_load_split_part('_transport_miiolantransport_4_4', globals())
class MiioLanTransport(_MiioLanTransportSplitMixin1, _MiioLanTransportSplitMixin2, _MiioLanTransportSplitMixin3, _MiioLanTransportSplitMixin4, Transport):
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
