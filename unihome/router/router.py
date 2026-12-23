# ruff: noqa: E402, F401, F811, F821, F822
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

from unihome._split_loader import load_split_part as _load_split_part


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


_load_split_part('_router_transportrouter_1_1', globals())
class TransportRouter(_TransportRouterSplitMixin1, RouterHealthStatsMixin,
    RouterOrderingMixin,
    RouterDispatchMixin,
    RouterDiagnosticsMixin,):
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



bind_router_module(
    _sys.modules[__name__],
    RouterHealthStatsMixin,
    RouterOrderingMixin,
    RouterDispatchMixin,
    RouterDiagnosticsMixin,
)
