"""TransportRouter: pick the best healthy path per device and per operation, fail over.

Semantics callers can rely on:

* Candidates for a device are the transports whose ``can_reach(did)`` is true,
  ordered local-first then by priority (``DEFAULT_PRIORITY`` unless overridden), separately
  for each operation (read / write / action). A lower-priority path is moved ahead only when
  its circuit is closed and its measured latency for that operation is more than
  ``faster_ratio`` (2x) lower; unless explicitly pinned, a cloud path never overtakes a
  healthy, non-demoted local path via latency, priority or push freshness. Latency comes
  from the most specific window with ``min_samples``: (path, device, op), (path, op),
  (path, device), path.
* Reads go first to healthy local paths that pushed state for the device within
  ``push_fresh_s`` (and among cloud fallbacks, push-fresh cloud before other cloud).
  A path whose recent attempts for (device, op) fail ``demote_fail_rate`` or more goes
  after the working paths until the failures are ``failure_memory`` seconds old.
  Every ``explore_every``-th read tries an unmeasured or stale local path first.
* Reads with another path left time out at max(kind floor, 4 x measured p99) and are
  hedged into the next local path at the first path's measured p95. Writes with another
  path left time out at max(1.5 s, kind floor, 4 x measured write p99) once 20 writes are
  measured (per device, else per path), never above the cap. Actions use the cap. Writes
  and actions are never hedged.
* Ordering guard: when a write times out on path A and then lands on path B, later writes
  for that device skip A until A answers for the device again or A's cap window (cut time
  + cap) has passed. A cut write can still land late on A; if a newer write changed the
  same keys inside the window, the newest values are re-sent once when the window ends,
  unless a push or read seen after the newer write reports the newest value or a third
  value (a physical change). A report of the cut value itself (the late landing) does not
  stop the re-send.
* Stall signal: when a device's attempt on a measured path is pending past its adaptive
  timeout, or was cut there, the path goes after the working and demoted paths for that
  device; once ``stall_min_devices`` (2) devices that were healthy on the path are stuck, it
  goes last for every device. This lasts until the path completes an attempt or the cut is
  older than its cap, so a hung hub costs two short stalls rather than one per device, and
  one quiet device on a direct LAN path never pushes that path back for the others.
* ``explain(did)`` returns the order per op and why, plus a local/cloud badge.
* ``NotSupported`` skips a path silently. Any other ``TransportError``, a
  timeout or an unexpected exception counts against the path's circuit breaker
  and the next path is tried. ``call_action`` never fails over after a
  timeout (the router's own, a ``TimeoutError`` in the cause chain, or a transport
  error that says it timed out) or an ``AmbiguousTransportError`` (such as a
  mid-flight disconnect), since the action may already have run.
* Paths with an open circuit are skipped; after the cooldown one real request
  is let through as the half-open probe.
* ``get_props`` / ``set_props`` accept keys for several devices. Each device is
  routed independently. If every device fails, the first error is raised;
  otherwise failed devices come back with ``code == ROUTER_ERROR``.
* ``set_props`` to one device are coalesced on the leading edge: the first
  write goes out at once (same loop turn writes join it); writes that arrive
  while it is in flight are merged (last value per key wins) and sent as one
  transport call when it finishes. With ``coalesce_leading_edge=False`` the
  first write waits ``coalesce_window`` instead. Writes to one device are
  serialised. Reads and actions on a device wait for its pending writes.
* Identical in-flight ``get_props`` for a device share one transport call.
* ``pin(did, kind_or_name)`` puts one path first for a device while its circuit
  is not open, regardless of latency; ``pin(did, None)`` returns the device to
  automatic choice. An open pinned path falls back to normal order.
"""
from __future__ import annotations



import asyncio
import dataclasses
import inspect  # noqa: F401
import logging
import math  # noqa: F401
import sys as _sys
import time
from collections import OrderedDict, defaultdict  # noqa: F401
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence  # noqa: F401
from dataclasses import dataclass, field
from typing import Any, TypeVar

from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus
from unihome.core.codes import (
    ACTION_AMBIGUOUS_CODES,
    ACTION_UNSUPPORTED_CODES,
    CLOUD_UNSUPPORTED_CODES,
    UNSUPPORTED_CODES,
)
from unihome.core.native import get_native_core
from unihome.core.types import (  # noqa: F401
    CLIENT_FILLED_ORIGIN,
    SUPERSEDED_WRITE_ORIGIN,
    ActionCall,
    Event,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.net.engine import finish_cleanup
from unihome.transports.base import (  # noqa: F401
    DEVICE_OFFLINE_CODES, AmbiguousTransportError, DeviceOffline, NotSupported, Transport, TransportError,
)

from .breaker import BreakerState, CircuitBreaker
from .config import RouterConfig, is_cloud
from .metrics import PathStats

_LOG = logging.getLogger(__name__)

T = TypeVar("T")

ROUTER_ERROR = -1  # PropValue.code for a prop the router could not get/set
_NO_CAP_HOLD = 10.0  # guard / stall hold (s) for a path without a timeout cap
# MIoT error codes indicating this path cannot support/map the target vs unreachable/timeout.
_UNSUPPORTED_CODES = UNSUPPORTED_CODES
_CLOUD_UNSUPPORTED_CODES = CLOUD_UNSUPPORTED_CODES
_ACTION_UNSUPPORTED_CODES = ACTION_UNSUPPORTED_CODES
_AMBIGUOUS_ACTION_CODES = ACTION_AMBIGUOUS_CODES

#: Operations the router learns separately. ``event`` is observed on the bus, never routed.
OPS = ("read", "write", "action", "event")
_OP_OF = {"get_props": "read", "set_props": "write", "call_action": "action"}
_ALL_KINDS = tuple(TransportKind)
_KIND_BY_VALUE = {k.value: k for k in _ALL_KINDS}
_ORDER_OPS = ("read", "write", "action")
_OP_CODES = {"read": 0, "write": 1, "action": 2, "event": 3}
_ROUTE_LATENCY_TABLE_CLS = get_native_core().RouteLatencyTable
_ACTIVE_MESH_KW_CACHE: dict[type, bool] = {}
_INF = float("inf")


def _noop() -> None:
    return None


@dataclass(slots=True)
class _OrderCheck:
    t: Transport
    br: CircuitBreaker | None
    st: BreakerState
    tbr: CircuitBreaker | None
    tst: BreakerState
    ch: str | None
    rtt: float | None
    op_ps: PathStats | None
    op_gen: int
    lat_ps: PathStats | None
    lat_samples: int
    lat_p50_idx: int
    lat_lo: float
    lat_hi: float
    lat_exact: bool
    upper_ps: tuple[PathStats, ...]
    push_exp: bool | None


@dataclass(slots=True)
class _OrderEntry:
    topo_gen: int
    did_gen: int
    stats_gen: int
    tbr_gen: int
    cfg_sig: tuple[Any, ...]
    reach_mask: int
    valid_until: float
    cands: tuple[Transport, ...]
    order: tuple[tuple[Transport, BreakerState], ...]
    snames: tuple[str, ...]
    checks: tuple[_OrderCheck, ...]
    lat_matters: bool


class NoRoute(TransportError):
    """No usable path: nothing can reach the device or every circuit is open."""


class _AttemptTimeout(TransportError):
    pass


@dataclass(eq=False, slots=True)
class _WriteGuard:
    """Ordering guard for one (device, path) after a write was cut on that path."""
    did: str
    path: str
    until: float                                   # end of the cap window (router clock)
    cut: dict[PropKey, Any]                        # values of the write that was cut
    newest: dict[PropKey, tuple[Any, float]] = field(default_factory=dict)  # landed later
    seen: dict[PropKey, tuple[Any, float]] = field(default_factory=dict)    # push / read
    handle: asyncio.TimerHandle | None = None


@dataclass(eq=False, slots=True)
class _WriteBatch:
    did: str
    done: asyncio.Future
    prev: _WriteBatch | None = None
    items: list[tuple[list[PropValue], asyncio.Future]] = field(default_factory=list)
    handle: asyncio.TimerHandle | None = None
    task: asyncio.Task | None = None
    closed: bool = False
    force: bool = False
    inflight_sent: dict[PropKey, Any] | None = None
    extra_waiters: list[tuple[list[PropValue], asyncio.Future]] = field(default_factory=list)


_ZERO_PATH_SNAPSHOT: dict[str, Any] = {
    "ok": 0, "error": 0, "timeout": 0, "unsupported": 0, "skipped_open": 0,
    "hedged": 0, "hedge_wins": 0, "cancelled": 0, "explored": 0, "samples": 0,
    "p50_ms": None, "p95_ms": None,
}


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 3)


_KIND_ZH = {
    "xiaomihub": "本地网关", "gateway_root": "网关直连", "central_mips": "中枢网关",
    "esphome_mesh": "ESPHome 网关", "miio_lan": "局域网", "ble": "蓝牙",
    "cloud_mqtt": "云端推送", "cloud_http": "云端",
}


def _reason(op: str | None, main: dict[str, Any] | None, ops: dict[str, Any] | None) -> dict[str, str]:
    """One short line for the badge tooltip, in English and Chinese."""
    if main is None or ops is None:
        return {"code": "no_path", "text_en": "No path can reach this device right now.",
                "text_zh": "目前没有可用的连接路径。"}
    name = main["name"]
    zh = _KIND_ZH.get(main["kind"], main["kind"])
    if op == "event":
        return {"code": "push_only", "text_en": f"Push only, via {name}.",
                "text_zh": f"仅接收推送,来自{zh}。"}
    why = main.get("why") or []
    rest = list(ops[op]["paths"][1:])
    lat = main.get("p50_ms")
    lat_en = f", {lat:g} ms typical" if lat is not None else ""
    lat_zh = f",通常 {lat:g} 毫秒" if lat is not None else ""
    if "pinned" in why:
        code, en, z = "pinned", f"Pinned to {name} by the user", f"已手动固定为{zh}"
    elif "circuit_open" in why:
        code, en, z = "all_down", f"Every path is failing; next try {name}", f"所有路径都失败,下次尝试{zh}"
    elif "demoted_failures" in why:
        code, en, z = "fallback", f"{name}; better paths failed recently", f"{zh}(更优路径近期失败)"
    elif main["local"] and "faster" in why:
        code, en, z = "faster", f"{name} is the fastest measured", f"{zh}实测最快"
    elif main["local"] and "push_fresh" in why:
        code, en, z = "push", f"{name} pushes state for this device", f"{zh}实时推送状态"
    elif main["local"]:
        code, en, z = "local_first", f"Local path {name}", f"本地路径{zh}"
    else:
        code, en, z = "cloud_only", f"No local path works, using {name}", f"没有可用的本地路径,使用{zh}"
    down = [
        p["name"] for p in rest
        if p["local"] and set(p["why"]) & {"circuit_open", "demoted_failures", "stalled"}
    ]
    if not main["local"] and down:
        en += f" (local {', '.join(down)} failing)"
        z += f"(本地 {', '.join(down)} 故障)"
    return {"code": code, "text_en": en + lat_en + ".", "text_zh": z + lat_zh + "。"}


def _iter_exc_chain(exc: BaseException) -> Iterable[BaseException]:
    """Walk ``__cause__`` and ``__context__`` up to depth 8 without revisiting nodes."""
    stack: list[tuple[BaseException, int]] = [(exc, 0)]
    seen: set[int] = set()
    while stack:
        e, depth = stack.pop()
        eid = id(e)
        if eid in seen or depth >= 8:
            continue
        seen.add(eid)
        yield e
        if e.__context__ is not None and id(e.__context__) not in seen:
            stack.append((e.__context__, depth + 1))
        if e.__cause__ is not None and id(e.__cause__) not in seen:
            stack.append((e.__cause__, depth + 1))


def _is_timeout(exc: BaseException) -> bool:
    """True when ``exc`` means "no answer in time" rather than "refused": the router's own
    timeout, a ``TimeoutError`` anywhere in the cause chain, or a transport error whose text
    says it timed out (miio "no reply (...TimeoutError)", aqara "timeout waiting ...")."""
    for e in _iter_exc_chain(exc):
        if isinstance(e, (_AttemptTimeout, TimeoutError)):
            return True
        msg = str(e).lower()
        if "timeout" in msg or "timed out" in msg:
            return True
    return False


def _is_ambiguous(exc: BaseException) -> bool:
    """True when ``exc`` has ``AmbiguousTransportError`` in its cause/context chain,
    meaning the request may already have been sent before a mid-flight disconnect."""
    return any(isinstance(e, AmbiguousTransportError) for e in _iter_exc_chain(exc))


def _clone_pv(pv: PropValue) -> PropValue:
    if type(pv) is PropValue:
        return PropValue(key=pv.key, value=pv.value, code=pv.code, ts=pv.ts, source=pv.source)
    return dataclasses.replace(pv)


def _same_val(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _action_error_code(res: dict[str, Any]) -> int | None:
    """Return non-OK MIoT error code from a direct or wrapped action dict/list, else None."""
    code = res.get("code")
    if isinstance(code, int) and not isinstance(code, bool) and not is_write_ok(code):
        return code
    for wrapper in ("error", "result"):
        sub = res.get(wrapper)
        if isinstance(sub, dict):
            sub_code = sub.get("code")
            if isinstance(sub_code, int) and not isinstance(sub_code, bool) and not is_write_ok(sub_code):
                return sub_code
        elif isinstance(sub, list):
            for item in sub:
                if isinstance(item, dict):
                    item_code = item.get("code")
                    if isinstance(item_code, int) and not isinstance(item_code, bool) and not is_write_ok(item_code):
                        return item_code
    return None


def _align(keys: list[PropKey], res: Iterable[PropValue], kind: TransportKind) -> list[PropValue]:
    if isinstance(res, list):
        n = len(keys)
        if len(res) == n:
            if n == 1:
                pv = res[0]
                if pv.key == keys[0]:
                    if pv.source is None:
                        pv.source = kind
                    return [pv]
            else:
                aligned = True
                for k, pv in zip(keys, res, strict=True):
                    if pv.key != k:
                        aligned = False
                        break
                if aligned:
                    for pv in res:
                        if pv.source is None:
                            pv.source = kind
                    return list(res)
    by_key = {pv.key: pv for pv in res}
    out = []
    for k in keys:
        pv = by_key.get(k)
        if pv is None:
            pv = PropValue(key=k, value=None, code=ROUTER_ERROR)
        if pv.source is None:
            pv.source = kind
        out.append(pv)
    return out


from .domains import (  # noqa: E402, F401
    RouterDiagnosticsMixin,
    RouterDispatchMixin,
    RouterHealthStatsMixin,
    RouterOrderingMixin,
    _UNSET,
    bind_router_module,
)


class TransportRouter(RouterHealthStatsMixin, RouterOrderingMixin, RouterDispatchMixin, RouterDiagnosticsMixin):
    def __init__(
        self,
        transports: Iterable[Transport],
        bus: EventBus,
        *,
        config: RouterConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bus = bus
        self.config = config or RouterConfig()
        self._clock = clock
        self._transports: list[Transport] = []
        self._names: dict[int, str] = {}
        self._idx: dict[int, int] = {}
        self._cloud: dict[int, bool] = {}
        self._prio: dict[int, int] = {}       # per-instance priority (add_transport(priority=))
        self._pop_rtt_fns: dict[int, Callable[[str], float | None] | None] = {}
        self._topo_gen: int = 0
        self._stats_create_gen: int = 0
        self._tbr_gen: int = 0
        self._did_gen: dict[str, int] = {}
        self._order_cache: dict[tuple[str, str], _OrderEntry] = {}
        self._t_sorted: tuple[tuple[int, Transport, str, bool, TransportKind], ...] = ()
        self._by_kind: dict[TransportKind, tuple[Transport, ...]] = {}
        self._inflight_min_deadline: float = _INF
        self._multi_channels: dict[str, set[str]] = {}
        for t in transports:
            self.add_transport(t)
        self._breakers: dict[tuple[str, str], CircuitBreaker] = {}
        self._breakers_by_did: dict[str, set[tuple[str, str]]] = {}
        self._transport_breakers: dict[str, CircuitBreaker] = {}
        self._path_stats: dict[tuple[str, str], PathStats] = {}
        self._path_stats_by_did: dict[str, set[tuple[str, str]]] = {}
        self._name_stats: dict[str, PathStats] = {}
        self._op_stats: dict[tuple[str, str, str], PathStats] = {}    # (name, did, op)
        self._op_stats_by_did: dict[str, set[tuple[str, str, str]]] = {}
        self._nop_stats: dict[tuple[str, str], PathStats] = {}        # (name, op)
        self._all_stats_c: dict[tuple[str, str, str], tuple[PathStats, PathStats, PathStats, PathStats]] = {}
        self._all_stats_by_did: dict[str, set[tuple[str, str, str]]] = {}
        self._latency_table = _ROUTE_LATENCY_TABLE_CLS(4096)
        self._ps_latency_table = _ROUTE_LATENCY_TABLE_CLS(4096)
        self._reads: dict[tuple[str, tuple[PropKey, ...]], asyncio.Task] = {}
        self._reads_by_did: dict[str, set[tuple[str, tuple[PropKey, ...]]]] = {}
        self._read_waiters: dict[asyncio.Task, int] = {}
        self._active_reads: set[asyncio.Task] = set()
        self._bg_tasks: set[asyncio.Task] = set()
        self._open_batch: dict[str, _WriteBatch] = {}   # accepting writes
        self._last_batch: dict[str, _WriteBatch] = {}   # tail of the per-did chain
        self._pins: dict[str, str] = {}                 # did -> pinned path name
        self._read_count: dict[str, int] = {}           # did -> routed reads (exploration)
        self._cloud_miss: dict[str, float] = {}         # did -> cloud miss hold deadline
        self._push: dict[tuple[Any, str], tuple[float, int]] = {}  # (name | kind, did) -> (last, n)
        self._last_push_did: dict[str, float] = {}      # did -> latest push timestamp (O(1) lookup)
        self._recent_events: dict[tuple[str, int, int], tuple[float, set]] = {}
        self._recent_events_by_did: dict[str, set[tuple[str, int, int]]] = {}
        self._recent_events_known: int = 0
        self._guards: dict[str, dict[str, _WriteGuard]] = {}         # did -> path -> guard
        # path -> token -> (t0, threshold, did, device was healthy on the path at t0)
        self._inflight: dict[str, dict[int, tuple[float, float, str, bool]]] = {}
        # path -> did -> (cut timestamp, device healthy on this path at attempt start)
        self._stall: dict[str, dict[str, tuple[float, bool]]] = {}
        self._stall_healthy: dict[str, set[str]] = {}
        self._stall_min_expiry: float = _INF
        self._stall_memo: dict[str, tuple[bool, set[str]]] | None = None
        self._confirmed: dict[PropKey, tuple[Any, float, TransportKind | None]] = {}
        self._confirmed_by_did: dict[str, set[PropKey]] = {}
        self._tracked_dids: OrderedDict[str, None] = OrderedDict()
        self._last_touched_did: str | None = None
        self._seq = 0
        from unihome.core.native import get_native_core
        self._native_order_engine = get_native_core().NativeRouteOrderEngine(4096)
        self._stopped = False
        self.resent_writes = 0                         # writes re-sent by the ordering guard
        self._unsub: Callable[[], None] = _noop
        self._subscribe_bus()

    def _subscribe_bus(self) -> None:
        if self._unsub is not _noop:
            return
        bus = self.bus
        unsubs = (
            bus.subscribe(AVAILABILITY, self._on_availability),
            bus.subscribe(PROP, self._on_prop),
            bus.subscribe(EVENT, self._on_event),
        )

        def _unsub_all() -> None:
            for u in unsubs:
                u()

        self._unsub = _unsub_all
    # ------------------------------------------------------------ setup
    def _rebuild_t_sorted(self) -> None:
        self._topo_gen += 1
        by_kind: dict[TransportKind, list[Transport]] = {}
        items = []
        for i, t in enumerate(self._transports):
            tid = id(t)
            cloud = self._cloud[tid]
            items.append((
                (1 << i, t, self._names[tid], cloud, t.kind),
                (cloud, self._priority(t), i),
            ))
            by_kind.setdefault(t.kind, []).append(t)
        items.sort(key=lambda pair: pair[1])
        self._t_sorted = tuple(entry for entry, _ in items)
        self._by_kind = {k: tuple(v) for k, v in by_kind.items()}
    def _bump_did(self, did: str) -> None:
        self._did_gen[did] = self._did_gen.get(did, 0) + 1
    def add_transport(self, t: Transport, *, priority: int | None = None) -> None:
        """Add a path. ``priority`` overrides the kind's priority for this instance only."""
        base = t.kind.value
        n = sum(1 for x in self._transports if x.kind == t.kind)
        tid = id(t)
        self._names[tid] = base if n == 0 else f"{base}#{n + 1}"
        self._idx[tid] = len(self._transports)
        self._cloud[tid] = is_cloud(t.kind)
        pop_fn = getattr(t, "pop_op_rtt_ms", None)
        self._pop_rtt_fns[tid] = pop_fn if callable(pop_fn) else None
        self._transports.append(t)
        if priority is not None:
            self._prio[tid] = int(priority)
        self._rebuild_t_sorted()
    def set_priority(self, t: Transport, priority: int | None) -> None:
        """Change (or with None, drop) the per-instance priority of a path already added."""
        if priority is None:
            self._prio.pop(id(t), None)
        else:
            self._prio[id(t)] = int(priority)
        self._rebuild_t_sorted()
    @property
    def transports(self) -> list[Transport]:
        return list(self._transports)
    def name_of(self, t: Transport) -> str:
        return self._names[id(t)]
    @staticmethod
    def channel_of(t: Transport) -> str | None:
        """The channel a multi-channel path uses right now (``t.channel``, e.g. xiaomihub
        ``link-unix`` / ``link-tcp`` / ``mqtt``), or None. Sync, I/O-free."""
        try:
            ch = getattr(t, "channel", None)
        except Exception:
            return None
        return ch if isinstance(ch, str) and ch else None
    def stats_name(self, t: Transport) -> str:
        """Key of the latency / failure windows: the path name, plus ``@channel`` while a
        multi-channel path reports one, so link and MQTT of one xiaomihub learn apart.
        Pins, priorities and circuit breakers stay per path (``name_of``)."""
        n = self._names[id(t)]
        try:
            ch = getattr(t, "channel", None)
        except Exception:
            return n
        return f"{n}@{ch}" if isinstance(ch, str) and ch else n
    def _resolve_path(self, did: str, which: TransportKind | str) -> Transport:
        reach = [t for t in self._transports if self._reaches(t, did)]
        if isinstance(which, TransportKind):
            hits = [t for t in reach if t.kind is which]
        else:
            hits = [t for t in reach if self.name_of(t) == which]
            if not hits:
                hits = [t for t in reach if t.kind.value == which]
        if not hits:
            label = which.value if isinstance(which, TransportKind) else which
            raise ValueError(f"no path {label!r} can reach {did}")
        return hits[0]
    def pin(self, did: str, which: TransportKind | str | None) -> str | None:
        """Pin ``did`` to one path, or unpin it with ``None``.

        ``which`` is a ``TransportKind``, a kind value (``"miio_lan"``) or a
        path name from ``name_of`` (``"miio_lan#2"``). The path must reach the
        device now, else ``ValueError``. Returns the pinned path name, or None.
        Sync and I/O-free.
        """
        if which is None or which == "":
            if self._pins.pop(did, None) is not None:
                self._bump_did(did)
            return None
        name = self.name_of(self._resolve_path(did, which))
        if self._pins.get(did) != name:
            self._pins[did] = name
            self._bump_did(did)
        return name
    def pinned(self, did: str) -> str | None:
        return self._pins.get(did)
    async def start(self) -> None:
        self._stopped = False
        self._subscribe_bus()
        res = await asyncio.gather(*(t.start() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res, strict=False):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to start: %s", self.name_of(t), type(r).__name__)
    async def stop(self) -> None:
        self._stopped = True
        await finish_cleanup(self._stop_impl())
    async def _stop_impl(self) -> None:
        # cancel guard timers first so they do not enqueue new writes during shutdown
        for gs in self._guards.values():
            for g in gs.values():
                if g.handle is not None:
                    g.handle.cancel()
                    g.handle = None
        for b in list(self._open_batch.values()):
            self._kick(b)
        pending = [b.done for b in self._last_batch.values() if not b.done.done()]
        read_tasks = [t for t in self._active_reads if not t.done()]
        bg_tasks = [t for t in self._bg_tasks if not t.done()]
        self._reads.clear()
        self._reads_by_did.clear()
        self._read_waiters.clear()
        self._active_reads.clear()
        self._bg_tasks.clear()
        for rt in read_tasks:
            rt.cancel()
        for bt in bg_tasks:
            bt.cancel()
        try:
            try:
                if pending:
                    async with asyncio.timeout(1.5):
                        await asyncio.gather(*pending, return_exceptions=True)
            except TimeoutError:
                _LOG.warning("router pending batch flush timed out during stop")
            write_tasks: list[asyncio.Task[Any]] = []
            seen_batches: set[_WriteBatch] = set()
            for mapping in (self._open_batch, self._last_batch):
                for head in list(mapping.values()):
                    cur: _WriteBatch | None = head
                    while cur is not None and cur not in seen_batches:
                        seen_batches.add(cur)
                        cur = cur.prev
                mapping.clear()
            for b in seen_batches:
                b.prev = None
                b.inflight_sent = None
                if b.handle is not None:
                    b.handle.cancel()
                    b.handle = None
                if b.task is not None and not b.task.done():
                    b.task.cancel()
                    write_tasks.append(b.task)
                else:
                    for _, f in b.items:
                        if not f.done():
                            f.cancel()
                    for _, f in b.extra_waiters:
                        if not f.done():
                            f.cancel()
                    if not b.done.done():
                        b.done.set_result(None)
            try:
                if write_tasks:
                    await asyncio.gather(*write_tasks, return_exceptions=True)
                if read_tasks:
                    await asyncio.gather(*read_tasks, return_exceptions=True)
                if bg_tasks:
                    await asyncio.gather(*bg_tasks, return_exceptions=True)
            finally:
                for gs in self._guards.values():
                    for g in gs.values():
                        if g.handle is not None:
                            g.handle.cancel()
                            g.handle = None
                self._guards.clear()
                self._confirmed.clear()
                self._confirmed_by_did.clear()
                self._order_cache.clear()
                self._did_gen.clear()
                unsub, self._unsub = self._unsub, _noop
                unsub()
        finally:
            res = await asyncio.gather(*(t.stop() for t in self._transports), return_exceptions=True)
            for t, r in zip(self._transports, res, strict=False):
                if isinstance(r, BaseException):
                    _LOG.warning("transport %s failed to stop: %s", self.name_of(t), type(r).__name__)
    def _drop_did_indexed(self, did: str) -> None:
        for k in self._breakers_by_did.pop(did, ()):
            self._breakers.pop(k, None)
        for k in self._path_stats_by_did.pop(did, ()):
            self._path_stats.pop(k, None)
        for k in self._op_stats_by_did.pop(did, ()):
            self._op_stats.pop(k, None)
        for k in self._all_stats_by_did.pop(did, ()):
            self._all_stats_c.pop(k, None)
        for k in self._recent_events_by_did.pop(did, ()):
            if self._recent_events.pop(k, None) is not None:
                self._recent_events_known -= 1
        if len(self._recent_events) != self._recent_events_known:
            for k in [k for k in self._recent_events if k[0] == did]:
                del self._recent_events[k]
            self._recent_events_known = len(self._recent_events)
        for k in self._confirmed_by_did.pop(did, ()):
            self._confirmed.pop(k, None)
    def forget_device(self, did: str) -> None:
        """Drop all per-device state, caches, guards, and pending timers/tasks for ``did``."""
        if self._last_touched_did == did:
            self._last_touched_did = None
        self._tracked_dids.pop(did, None)
        self._did_gen.pop(did, None)
        for op in _ORDER_OPS:
            self._order_cache.pop((did, op), None)
        self._pins.pop(did, None)
        self._read_count.pop(did, None)
        self._cloud_miss.pop(did, None)
        self._drop_did_indexed(did)
        for kind in _ALL_KINDS:
            self._push.pop((kind, did), None)
        self._last_push_did.pop(did, None)
        for t in self._transports:
            self._push.pop((self._names[id(t)], did), None)
        rks = self._reads_by_did.pop(did, None)
        if rks:
            for rk in rks:
                task = self._reads.pop(rk, None)
                if task is not None:
                    self._read_waiters.pop(task, None)
                    if not task.done():
                        task.cancel()
                    elif not task.cancelled():
                        task.exception()
        gs = self._guards.pop(did, None)
        if gs:
            for g in gs.values():
                if g.handle is not None:
                    g.handle.cancel()
                    g.handle = None
        for path, fl in list(self._inflight.items()):
            for tok in [tok for tok, entry in fl.items() if entry[2] == did]:
                del fl[tok]
            if not fl:
                del self._inflight[path]
        if not self._inflight:
            self._inflight_min_deadline = _INF
        for path, marks in list(self._stall.items()):
            marks.pop(did, None)
            hset = self._stall_healthy.get(path)
            if hset is not None:
                hset.discard(did)
                if not hset:
                    del self._stall_healthy[path]
            if not marks:
                del self._stall[path]
                self._stall_healthy.pop(path, None)
        if not self._stall:
            self._stall_min_expiry = _INF
        open_b = self._open_batch.pop(did, None)
        last_b = self._last_batch.pop(did, None)
        seen_batches: list[_WriteBatch] = []
        seen_ids: set[int] = set()
        for head in (open_b, last_b):
            cur = head
            while cur is not None:
                cid = id(cur)
                if cid in seen_ids:
                    break
                seen_ids.add(cid)
                seen_batches.append(cur)
                cur = cur.prev
        for b in seen_batches:
            b.prev = None
            b.inflight_sent = None
            if b.handle is not None:
                b.handle.cancel()
                b.handle = None
            if b.task is not None and not b.task.done():
                b.task.cancel()
            for _, f in b.items:
                if not f.done():
                    f.cancel()
            for _, f in b.extra_waiters:
                if not f.done():
                    f.cancel()
            if not b.done.done():
                b.done.set_result(None)
    # ------------------------------------------------------------ state helpers
    def _touch_did(self, did: str) -> None:
        if did == self._last_touched_did:
            return
        limit = self.config.max_tracked_devices
        if limit <= 0:
            return
        tracked = self._tracked_dids
        if did in tracked:
            tracked.move_to_end(did)
            self._last_touched_did = did
            return
        tracked[did] = None
        self._last_touched_did = did
        if len(tracked) > limit:
            self._prune_tracked_devices(limit)
    def _prune_tracked_devices(self, limit: int) -> None:
        protected: set[str] = set(self._pins)
        protected.update(self._open_batch)
        protected.update(self._last_batch)
        protected.update(self._guards)
        protected.update(self._reads_by_did)
        for fl in self._inflight.values():
            for entry in fl.values():
                protected.add(entry[2])

        target = max(1, limit // 8)
        evict: set[str] = set()
        for did in list(self._tracked_dids):
            if len(evict) >= target and len(self._tracked_dids) - len(evict) <= limit:
                break
            if did in protected:
                continue
            evict.add(did)
        if not evict:
            return
        if self._last_touched_did in evict:
            self._last_touched_did = None
        for did in evict:
            self._tracked_dids.pop(did, None)
            self._did_gen.pop(did, None)
            for op in _ORDER_OPS:
                self._order_cache.pop((did, op), None)
            self._read_count.pop(did, None)
            self._cloud_miss.pop(did, None)
        for did in evict:
            self._drop_did_indexed(did)
            self._last_push_did.pop(did, None)
            for kind in _ALL_KINDS:
                self._push.pop((kind, did), None)
            for t in self._transports:
                self._push.pop((self._names[id(t)], did), None)
        for path, marks in list(self._stall.items()):
            hset = self._stall_healthy.get(path)
            for did in evict:
                marks.pop(did, None)
                if hset is not None:
                    hset.discard(did)
            if hset is not None and not hset:
                del self._stall_healthy[path]
            if not marks:
                del self._stall[path]
                self._stall_healthy.pop(path, None)
        if not self._stall:
            self._stall_min_expiry = _INF



bind_router_module(
    _sys.modules[__name__],
    RouterHealthStatsMixin,
    RouterOrderingMixin,
    RouterDispatchMixin,
    RouterDiagnosticsMixin,
)
