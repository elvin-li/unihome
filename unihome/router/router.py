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
import logging
import math
import time
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus
from unihome.core.codes import ACTION_AMBIGUOUS_CODES, ACTION_UNSUPPORTED_CODES, UNSUPPORTED_CODES
from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind, is_write_ok
from unihome.transports.base import (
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
_ACTION_UNSUPPORTED_CODES = ACTION_UNSUPPORTED_CODES
_AMBIGUOUS_ACTION_CODES = ACTION_AMBIGUOUS_CODES

#: Operations the router learns separately. ``event`` is observed on the bus, never routed.
OPS = ("read", "write", "action", "event")
_OP_OF = {"get_props": "read", "set_props": "write", "call_action": "action"}
_ALL_KINDS = tuple(TransportKind)
_ORDER_OPS = ("read", "write", "action")
_INF = float("inf")
_UNSET = object()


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


class TransportRouter:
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
        self._name_stats: dict[str, PathStats] = {}
        self._op_stats: dict[tuple[str, str, str], PathStats] = {}    # (name, did, op)
        self._nop_stats: dict[tuple[str, str], PathStats] = {}        # (name, op)
        self._all_stats_c: dict[tuple[str, str, str], tuple[PathStats, PathStats, PathStats, PathStats]] = {}
        self._reads: dict[tuple[str, tuple[PropKey, ...]], asyncio.Task] = {}
        self._reads_by_did: dict[str, set[tuple[str, tuple[PropKey, ...]]]] = {}
        self._read_waiters: dict[asyncio.Task, int] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._open_batch: dict[str, _WriteBatch] = {}   # accepting writes
        self._last_batch: dict[str, _WriteBatch] = {}   # tail of the per-did chain
        self._pins: dict[str, str] = {}                 # did -> pinned path name
        self._read_count: dict[str, int] = {}           # did -> routed reads (exploration)
        self._cloud_miss: dict[str, float] = {}         # did -> cloud miss hold deadline
        self._push: dict[tuple[Any, str], tuple[float, int]] = {}  # (name | kind, did) -> (last, n)
        self._recent_events: dict[tuple[str, int, int], tuple[float, set]] = {}
        self._guards: dict[str, dict[str, _WriteGuard]] = {}         # did -> path -> guard
        # path -> token -> (t0, threshold, did, device was healthy on the path at t0)
        self._inflight: dict[str, dict[int, tuple[float, float, str, bool]]] = {}
        # path -> did -> (cut timestamp, device healthy on this path at attempt start)
        self._stall: dict[str, dict[str, tuple[float, bool]]] = {}
        self._stall_memo: dict[str, tuple[bool, set[str]]] | None = None
        self._confirmed: dict[PropKey, tuple[Any, float, TransportKind | None]] = {}
        self._tracked_dids: OrderedDict[str, None] = OrderedDict()
        self._last_touched_did: str | None = None
        self._seq = 0
        self.resent_writes = 0                         # writes re-sent by the ordering guard
        unsubs = [bus.subscribe(AVAILABILITY, self._on_availability),
                  bus.subscribe(PROP, self._on_prop),
                  bus.subscribe(EVENT, self._on_event)]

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
        res = await asyncio.gather(*(t.start() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res, strict=False):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to start: %s", self.name_of(t), type(r).__name__)

    async def stop(self) -> None:
        # cancel guard timers first so they do not enqueue new writes during shutdown
        for gs in self._guards.values():
            for g in gs.values():
                if g.handle is not None:
                    g.handle.cancel()
                    g.handle = None
        for b in list(self._open_batch.values()):
            self._kick(b)
        pending = [b.done for b in self._last_batch.values() if not b.done.done()]
        read_tasks = [t for t in self._reads.values() if not t.done()]
        bg_tasks = [t for t in self._bg_tasks if not t.done()]
        self._reads.clear()
        self._reads_by_did.clear()
        self._read_waiters.clear()
        self._bg_tasks.clear()
        for rt in read_tasks:
            rt.cancel()
        for bt in bg_tasks:
            bt.cancel()
        try:
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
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
            self._order_cache.clear()
            self._did_gen.clear()
            self._unsub()
        res = await asyncio.gather(*(t.stop() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res, strict=False):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to stop: %s", self.name_of(t), type(r).__name__)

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
        for k in self._breakers_by_did.pop(did, ()):
            self._breakers.pop(k, None)
        for k in [k for k in self._path_stats if k[1] == did]:
            del self._path_stats[k]
        for k in [k for k in self._op_stats if k[1] == did]:
            del self._op_stats[k]
        for k in [k for k in self._all_stats_c if k[1] == did]:
            del self._all_stats_c[k]
        for kind in _ALL_KINDS:
            self._push.pop((kind, did), None)
        for t in self._transports:
            self._push.pop((self._names[id(t)], did), None)
        for k in [k for k in self._recent_events if k[0] == did]:
            del self._recent_events[k]
        for k in [k for k in self._confirmed if k.did == did]:
            del self._confirmed[k]
        rks = self._reads_by_did.pop(did, None)
        if rks:
            for rk in rks:
                task = self._reads.pop(rk, None)
                if task is not None:
                    self._read_waiters.pop(task, None)
                    if not task.done():
                        task.cancel()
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
            if not marks:
                del self._stall[path]
        open_b = self._open_batch.pop(did, None)
        last_b = self._last_batch.pop(did, None)
        seen_batches: list[_WriteBatch] = []
        for head in (open_b, last_b):
            cur = head
            while cur is not None:
                if cur not in seen_batches:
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
            for k in self._breakers_by_did.pop(did, ()):
                self._breakers.pop(k, None)
        for k in [k for k in self._path_stats if k[1] in evict]:
            del self._path_stats[k]
        for k in [k for k in self._op_stats if k[1] in evict]:
            del self._op_stats[k]
        for k in [k for k in self._all_stats_c if k[1] in evict]:
            del self._all_stats_c[k]
        for did in evict:
            for kind in _ALL_KINDS:
                self._push.pop((kind, did), None)
            for t in self._transports:
                self._push.pop((self._names[id(t)], did), None)
        for k in [k for k in self._recent_events if k[0] in evict]:
            del self._recent_events[k]
        for k in [k for k in self._confirmed if k.did in evict]:
            del self._confirmed[k]
        for path, marks in list(self._stall.items()):
            for did in evict:
                marks.pop(did, None)
            if not marks:
                del self._stall[path]

    def _prune_path_stats(self) -> None:
        if len(self._name_stats) <= 512 and len(self._nop_stats) <= 1024:
            return
        active = {self.stats_name(t) for t in self._transports}
        active.update(self.name_of(t) for t in self._transports)
        deleted = False
        if len(self._name_stats) > 512:
            for k in [k for k in self._name_stats if k not in active]:
                del self._name_stats[k]
                deleted = True
                if len(self._name_stats) <= 256:
                    break
        if len(self._nop_stats) > 1024:
            for k in [k for k in self._nop_stats if k[0] not in active]:
                del self._nop_stats[k]
                deleted = True
                if len(self._nop_stats) <= 512:
                    break
        if deleted:
            self._stats_create_gen += 1
            self._all_stats_c.clear()

    def _breaker(self, t: Transport, did: str, _sname: str | None = None) -> CircuitBreaker:
        sn = _sname if _sname is not None else self.stats_name(t)
        k = (sn, did)
        b = self._breakers.get(k)
        if b is None:
            c = self.config
            b = CircuitBreaker(
                c.breaker_failures, c.breaker_cooldown, c.breaker_max_cooldown,
                self._clock, jitter=c.breaker_jitter,
            )
            self._breakers[k] = b
            self._breakers_by_did.setdefault(did, set()).add(k)
            self._bump_did(did)
            self._touch_did(did)
        return b

    def _tbreaker(self, t: Transport, _sname: str | None = None) -> CircuitBreaker | None:
        c = self.config
        if c.transport_breaker_failures <= 0:
            return None
        sn = _sname if _sname is not None else self.stats_name(t)
        b = self._transport_breakers.get(sn)
        if b is None:
            b = CircuitBreaker(
                c.transport_breaker_failures, c.breaker_cooldown, c.breaker_max_cooldown,
                self._clock, jitter=c.breaker_jitter,
            )
            self._transport_breakers[sn] = b
            self._tbr_gen += 1
        return b

    def _peek_breaker(
        self, t: Transport, did: str, _sname: str | None = None
    ) -> tuple[CircuitBreaker | None, BreakerState]:
        sn = _sname if _sname is not None else self.stats_name(t)
        br = self._breakers.get((sn, did))
        return (br, br.state) if br is not None else (None, BreakerState.CLOSED)

    def _peek_tbreaker(
        self, t: Transport, _sname: str | None = None
    ) -> tuple[CircuitBreaker | None, BreakerState]:
        if self.config.transport_breaker_failures <= 0:
            return None, BreakerState.CLOSED
        sn = _sname if _sname is not None else self.stats_name(t)
        tbr = self._transport_breakers.get(sn)
        return (tbr, tbr.state) if tbr is not None else (None, BreakerState.CLOSED)

    @staticmethod
    def _combine_states(bs: BreakerState, ts: BreakerState) -> BreakerState:
        if bs is BreakerState.OPEN or ts is BreakerState.OPEN:
            return BreakerState.OPEN
        if bs is BreakerState.HALF_OPEN or ts is BreakerState.HALF_OPEN:
            return BreakerState.HALF_OPEN
        return bs

    @staticmethod
    def _eff_state(br: CircuitBreaker | None, tbr: CircuitBreaker | None) -> BreakerState:
        bs = br.state if br is not None else BreakerState.CLOSED
        if bs is BreakerState.OPEN:
            return BreakerState.OPEN
        if tbr is not None:
            ts = tbr.state
            if ts is BreakerState.OPEN:
                return BreakerState.OPEN
            if bs is BreakerState.HALF_OPEN or ts is BreakerState.HALF_OPEN:
                return BreakerState.HALF_OPEN
        return bs

    def _acquire_path(self, t: Transport, did: str, _sname: str | None = None) -> tuple[bool, bool, bool]:
        sn = _sname if _sname is not None else self.stats_name(t)
        tbr, _ = self._peek_tbreaker(t, sn)
        t_probe = False
        if tbr is not None:
            t_ok, t_probe = tbr.acquire_slot()
            if not t_ok:
                return False, False, False
        br, _ = self._peek_breaker(t, did, sn)
        d_probe = False
        if br is not None:
            d_ok, d_probe = br.acquire_slot()
            if not d_ok:
                if tbr is not None:
                    tbr.release(t_probe)
                return False, False, False
        return True, d_probe, t_probe

    def _release_path(self, t: Transport, did: str, d_probe: bool, t_probe: bool,
                      _sname: str | None = None) -> None:
        if not d_probe and not t_probe:
            return
        sn = _sname if _sname is not None else self.stats_name(t)
        if d_probe:
            br = self._breakers.get((sn, did))
            if br is not None:
                br.release(True)
        if t_probe:
            tbr = self._transport_breakers.get(sn)
            if tbr is not None:
                tbr.release(True)

    def _stats(self, name: str | Transport, did: str) -> PathStats:
        sn = name if isinstance(name, str) else self.stats_name(name)
        k = (sn, did)
        s = self._path_stats.get(k)
        if s is None:
            s = self._path_stats[k] = PathStats(
                window=self.config.latency_window, fast_window=0, outcomes_window=0, track_ewma=False
            )
            self._stats_create_gen += 1
            if "@" in sn:
                self._multi_channels.setdefault(sn.partition("@")[0], set()).add(sn)
            self._touch_did(did)
        return s

    def _nstats(self, n: str | Transport) -> PathStats:
        if not isinstance(n, str):
            n = self.stats_name(n)
        s = self._name_stats.get(n)
        if s is None:
            s = self._name_stats[n] = PathStats(
                window=self.config.latency_window, fast_window=0, outcomes_window=0, track_ewma=False
            )
            self._stats_create_gen += 1
            self._prune_path_stats()
        return s

    def _ostats(self, name: str, did: str, op: str) -> PathStats:
        k = (name, did, op)
        s = self._op_stats.get(k)
        if s is None:
            s = self._op_stats[k] = PathStats(
                window=self.config.latency_window, fast_window=0, track_ewma=False
            )
            self._stats_create_gen += 1
            self._touch_did(did)
        return s

    def _nostats(self, name: str, op: str) -> PathStats:
        k = (name, op)
        s = self._nop_stats.get(k)
        if s is None:
            s = self._nop_stats[k] = PathStats(
                window=self.config.latency_window, fast_window=0, outcomes_window=0, track_ewma=False
            )
            self._stats_create_gen += 1
            self._prune_path_stats()
        return s

    def _all_stats(self, t: Transport, did: str, op: str | None,
                   name: str | None = None) -> tuple[PathStats, ...]:
        n = name or self.stats_name(t)
        if op is None:
            return self._stats(n, did), self._nstats(n)
        ck = (n, did, op)
        cached = self._all_stats_c.get(ck)
        if cached is not None:
            return cached
        res = (self._stats(n, did), self._nstats(n), self._ostats(n, did, op), self._nostats(n, op))
        if len(self._all_stats_c) >= 4096:
            self._all_stats_c.clear()
        self._all_stats_c[ck] = res
        return res

    def _bump(self, t: Transport, did: str, counter: str, n: int = 1, op: str | None = None) -> None:
        for s in self._all_stats(t, did, op):
            setattr(s, counter, getattr(s, counter) + n)

    @staticmethod
    def _ps_pct(ps: PathStats, which: str) -> float | None:
        if which == "p50":
            return ps.p50()
        if which == "p95":
            return ps.p95()
        if which == "p99":
            return ps.p99()
        return getattr(ps, which)()

    def _transport_rtt(self, t: Transport) -> float | None:
        rtt = t.health.rtt_ms_ewma
        if rtt is None:
            return None
        stale_s = self.config.rtt_stale_s
        if stale_s > 0.0:
            ts = getattr(t.health, "last_rtt_mono", 0.0)
            if ts > 0.0 and (time.monotonic() - ts) > stale_s:
                return None
        return rtt

    @staticmethod
    def _quant_rtt(rtt: float | None) -> float | None:
        return None if rtt is None else round(rtt, 1)

    def _latency(self, t: Transport, did: str, which: str = "p50", op: str | None = None,
                 _sname: str | None = None) -> float | None:
        """Measured latency (ms) of ``t`` for ``did``: the most specific window with enough
        samples wins: (path, device, op), (path, op), (path, device), path, then the
        transport's own RTT estimate (p50 only)."""
        return self._latency_src(t, did, which, op, _sname)[0]

    def _latency_src(self, t: Transport, did: str, which: str = "p50",
                     op: str | None = None, _sname: str | None = None) -> tuple[float | None, str]:
        ms = self.config.min_samples
        n = _sname if _sname is not None else self.stats_name(t)
        if op is not None:
            ps = self._op_stats.get((n, did, op))
            if ps is not None and len(ps.lat_ms) >= ms:
                return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "device_op"
            ps = self._nop_stats.get((n, op))
            if ps is not None and len(ps.lat_ms) >= ms:
                return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "path_op"
        ps = self._path_stats.get((n, did))
        if ps is not None and len(ps.lat_ms) >= ms:
            return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "device"
        ps = self._name_stats.get(n)
        if ps is not None and len(ps.lat_ms) >= ms:
            return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "path"
        if which == "p50":
            rtt = self._transport_rtt(t)
            if rtt is not None:
                return rtt, "transport_rtt"
        return None, "none"

    def _fail_rate(self, t: Transport, did: str, op: str, _sname: str | None = None) -> float | None:
        ps = self._op_stats.get((_sname if _sname is not None else self.stats_name(t), did, op))
        if ps is None:
            return None
        c = self.config
        return ps.fail_rate(self._clock(), c.failure_memory, c.demote_min_attempts)

    def _demoted(self, t: Transport, did: str, op: str, _sname: str | None = None) -> bool:
        sn = _sname if _sname is not None else self.stats_name(t)
        ps = self._op_stats.get((sn, did, op))
        if ps is None or ps.last_fail is None or \
                self._clock() - ps.last_fail > self.config.failure_memory:
            return False                     # cheap common case: no recent failure
        fr = ps.fail_rate(self._clock(), self.config.failure_memory, self.config.demote_min_attempts)
        return fr is not None and fr >= self.config.demote_fail_rate

    def _priority(self, t: Transport) -> int:
        """Instance override, then ``config.transport_priority[name]``, then the kind's priority."""
        p = self._prio.get(id(t))
        if p is not None:
            return p
        by_name = self.config.transport_priority.get(self._names.get(id(t), ""))
        if by_name is not None:
            return by_name
        return self.config.priority.get(t.kind, 1000)

    # ------------------------------------------------------------ ordering
    def _latency_with_ps(
        self, t: Transport, did: str, op: str, sn: str
    ) -> tuple[float | None, PathStats | None, tuple[PathStats, ...]]:
        ms = self.config.min_samples
        upper: list[PathStats] = []
        ps = self._op_stats.get((sn, did, op))
        if ps is not None:
            if len(ps.lat_ms) >= ms:
                return ps.p50(), ps, ()
            upper.append(ps)
        ps = self._nop_stats.get((sn, op))
        if ps is not None:
            if len(ps.lat_ms) >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        ps = self._path_stats.get((sn, did))
        if ps is not None:
            if len(ps.lat_ms) >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        ps = self._name_stats.get(sn)
        if ps is not None:
            if len(ps.lat_ms) >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        rtt = self._transport_rtt(t)
        return (rtt, None, tuple(upper)) if rtt is not None else (None, None, tuple(upper))

    def _get_order_cached(
        self, did: str, op: str
    ) -> tuple[tuple[Transport, ...], tuple[tuple[Transport, BreakerState], ...], tuple[str, ...]]:
        t_sorted = self._t_sorted
        if not t_sorted:
            return (), (), ()
        if len(t_sorted) == 1:
            _, t0, _, _, _ = t_sorted[0]
            if not self._reaches(t0, did):
                return (), (), ()
            sn0 = self.stats_name(t0)
            _, br_st = self._peek_breaker(t0, did, sn0)
            _, tst = self._peek_tbreaker(t0, sn0)
            st = self._combine_states(br_st, tst)
            return (t0,), ((t0, st),), (sn0,)

        mask = 0
        standby_mask = 0
        hit_count = 0
        hit_entry = None
        for entry in t_sorted:
            bit, t, tname, _, _ = entry
            try:
                if t.can_reach(did):
                    mask |= bit
                    if self._is_standby(t, did):
                        standby_mask |= bit
                    hit_count += 1
                    hit_entry = entry
            except Exception:
                _LOG.warning("can_reach failed on %s", tname, exc_info=True)
        if mask == 0:
            return (), (), ()
        if hit_count == 1:
            _, t0, tname0, _, _ = hit_entry  # type: ignore[misc]
            ch0 = self.channel_of(t0)
            sn0 = f"{tname0}@{ch0}" if ch0 is not None else tname0
            _, br_st = self._peek_breaker(t0, did, sn0)
            _, tst = self._peek_tbreaker(t0, sn0)
            st0 = self._combine_states(br_st, tst)
            return (t0,), ((t0, st0),), (sn0,)
        cache_mask = mask | (standby_mask << 32)

        now: float | None = None
        can_cache = True
        if self._stall:
            can_cache = False
        elif self._inflight:
            now = self._clock()
            if now >= self._inflight_min_deadline:
                min_dl = _INF
                for fl in self._inflight.values():
                    for t0_in, th_in, _, _ in fl.values():
                        dl = t0_in + th_in
                        if dl < min_dl:
                            min_dl = dl
                self._inflight_min_deadline = min_dl
                if now >= min_dl:
                    can_cache = False

        c = self.config
        cfg_sig = (
            c.faster_ratio,
            c.min_samples,
            c.prefer_push_reads,
            c.push_fresh_s,
            c.demote_fail_rate,
            c.demote_min_attempts,
            c.failure_memory,
            c.transport_breaker_failures,
            c.rtt_stale_s,
        )
        did_gen = self._did_gen.get(did, 0)

        if can_cache:
            entry = self._order_cache.get((did, op))
            if entry is not None and (
                entry.topo_gen == self._topo_gen
                and entry.did_gen == did_gen
                and entry.stats_gen == self._stats_create_gen
                and entry.tbr_gen == self._tbr_gen
                and entry.reach_mask == cache_mask
                and entry.cfg_sig == cfg_sig
            ):
                if entry.valid_until != _INF:
                    if now is None:
                        now = self._clock()
                    if now > entry.valid_until:
                        entry = None
                if entry is not None:
                    min_samples = c.min_samples
                    lat_matters = entry.lat_matters
                    valid = True
                    for ck in entry.checks:
                        if ck.br is not None and ck.br.state is not ck.st:
                            valid = False
                            break
                        if ck.tbr is not None and ck.tbr.state is not ck.tst:
                            valid = False
                            break
                        try:
                            ch = getattr(ck.t, "channel", None)
                        except Exception:
                            ch = None
                        if (ch if isinstance(ch, str) and ch else None) != ck.ch:
                            valid = False
                            break
                        ops = ck.op_ps
                        if ops is not None and ops.gen != ck.op_gen:
                            valid = False
                            break
                        if lat_matters:
                            if ck.lat_ps is None and self._quant_rtt(self._transport_rtt(ck.t)) != ck.rtt:
                                valid = False
                                break
                            for ups in ck.upper_ps:
                                if len(ups.lat_ms) >= min_samples:
                                    valid = False
                                    break
                            if not valid:
                                break
                            lps = ck.lat_ps
                            if lps is not None:
                                srt = lps._sorted
                                if srt is not None and len(srt) == ck.lat_samples:
                                    cur_p50 = srt[ck.lat_p50_idx]
                                else:
                                    if len(lps.lat_ms) < min_samples:
                                        valid = False
                                        break
                                    cur_p50 = lps.p50()
                                    if cur_p50 is None:
                                        valid = False
                                        break
                                if ck.lat_exact:
                                    if cur_p50 != ck.lat_lo:
                                        valid = False
                                        break
                                elif not (ck.lat_lo < cur_p50 < ck.lat_hi):
                                    valid = False
                                    break
                        if ck.push_exp is not None and self._is_push_for(ck.t, did) != ck.push_exp:
                            valid = False
                            break
                    if valid:
                        return entry.cands, entry.order, entry.snames

        return self._build_order_entry(
            did, op, mask, cache_mask, t_sorted, cfg_sig, did_gen, can_cache, now
        )

    def _build_order_entry(
        self,
        did: str,
        op: str,
        mask: int,
        cache_mask: int,
        t_sorted: tuple[tuple[int, Transport, str, bool, TransportKind], ...],
        cfg_sig: tuple[Any, ...],
        did_gen: int,
        can_cache: bool,
        now: float | None,
    ) -> tuple[tuple[Transport, ...], tuple[tuple[Transport, BreakerState], ...], tuple[str, ...]]:
        c = self.config
        if now is None:
            now = self._clock()
        reach_meta: list[tuple[Transport, str, bool, TransportKind, CircuitBreaker | None, BreakerState, CircuitBreaker | None, BreakerState, str | None, str]] = []
        sts: dict[int, BreakerState] = {}
        snames: dict[int, str] = {}
        for bit, t, tname, cloud, kind in t_sorted:
            if not (mask & bit):
                continue
            tid = id(t)
            ch = self.channel_of(t)
            sname = f"{tname}@{ch}" if ch is not None else tname
            br, br_st = self._peek_breaker(t, did, sname)
            tbr, tst = self._peek_tbreaker(t, sname)
            st = self._combine_states(br_st, tst)
            sts[tid] = st
            snames[tid] = sname
            reach_meta.append((t, tname, cloud, kind, br, br_st, tbr, tst, ch, sname))

        pin = self._pins.get(did)
        pinned: list[Transport] = []
        local_pushy: list[Transport] = []
        local_usable: list[Transport] = []
        local_standby: list[Transport] = []
        cloud_pushy: list[Transport] = []
        cloud_usable: list[Transport] = []
        demoted: list[Transport] = []
        stalled: list[Transport] = []
        guarded: list[Transport] = []
        blocked: list[Transport] = []
        guards = self._guards.get(did) if op == "write" else None
        check_stall = not can_cache
        is_read = op == "read"
        ratio = c.faster_ratio
        prefer_push = c.prefer_push_reads
        push_fresh_s = c.push_fresh_s
        fail_mem = c.failure_memory
        demote_min = c.demote_min_attempts
        demote_rate = c.demote_fail_rate
        valid_until = _INF

        op_ps_map: dict[int, PathStats | None] = {}
        push_exp_map: dict[int, bool | None] = {}
        lat_info_map: dict[int, tuple[float | None, PathStats | None, tuple[PathStats, ...]]] = {}

        for t, tname, cloud, _kind, _br, _br_st, _tbr, _tst, _ch, sname in reach_meta:
            tid = id(t)
            st = sts[tid]
            ops = self._op_stats.get((sname, did, op))
            op_ps_map[tid] = ops
            is_dem = False
            if ops is not None and ops.last_fail is not None and now - ops.last_fail <= fail_mem:
                exp_fail = ops.last_fail + fail_mem
                if exp_fail < valid_until:
                    valid_until = exp_fail
                fr = ops.fail_rate(now, fail_mem, demote_min)
                is_dem = fr is not None and fr >= demote_rate

            push_exp: bool | None = None
            is_pf = False
            if is_read and prefer_push and st is BreakerState.CLOSED:
                seen = self._get_push(t, did, tname)
                if seen is not None and now - seen[0] <= push_fresh_s:
                    exp_push = seen[0] + push_fresh_s
                    if exp_push < valid_until:
                        valid_until = exp_push
                    push_exp = self._is_push_for(t, did)
                    is_pf = push_exp
            push_exp_map[tid] = push_exp

            if st is BreakerState.OPEN:
                if pin is not None and tname == pin:
                    blocked.insert(0, t)
                else:
                    blocked.append(t)
            elif pin is not None and tname == pin:
                pinned.append(t)
            elif guards and tname in guards:
                guarded.append(t)
            elif check_stall and self._stalled(t, did):
                stalled.append(t)
            elif is_dem:
                demoted.append(t)
            elif not cloud and self._is_standby(t, did):
                local_standby.append(t)
            elif is_pf:
                if not cloud:
                    lt_info = self._latency_with_ps(t, did, op, sname)
                    lat_info_map[tid] = lt_info
                    lt = lt_info[0]
                    faster_usable = False
                    if lt is not None and local_usable:
                        for u in local_usable:
                            uid = id(u)
                            lu_info = lat_info_map.get(uid)
                            if lu_info is None:
                                lu_info = lat_info_map[uid] = self._latency_with_ps(
                                    u, did, op, snames[uid]
                                )
                            lu = lu_info[0]
                            if lu is not None and lu * ratio < lt:
                                faster_usable = True
                                break
                    if faster_usable:
                        local_usable.append(t)
                    else:
                        local_pushy.append(t)
                else:
                    cloud_pushy.append(t)
            else:
                (cloud_usable if cloud else local_usable).append(t)

        out: list[Transport] = []
        if pinned:
            out.extend(pinned)
        for grp in (local_pushy, local_usable, local_standby, cloud_pushy, cloud_usable, demoted, stalled):
            if len(grp) == 1:
                out.append(grp[0])
            elif grp:
                lat_vals: dict[int, float | None] = {}
                for g in grp:
                    gid = id(g)
                    info = lat_info_map.get(gid)
                    if info is None:
                        info = lat_info_map[gid] = self._latency_with_ps(g, did, op, snames[gid])
                    lat_vals[gid] = info[0]
                self._append_by_latency(out, grp, did, op, sts, snames, None, _lat_cache=lat_vals)
        if guarded:
            out.extend(guarded)
        if blocked:
            out.extend(blocked)

        cands_t = tuple(out)
        order_t = tuple((t, sts[id(t)]) for t in out)
        snames_t = tuple(snames[id(t)] for t in out)

        if can_cache:
            comp_sets: list[list[Transport]] = []
            if len(local_pushy) + len(local_usable) >= 2:
                comp_sets.append([*local_pushy, *local_usable])
            for grp in (local_standby, cloud_pushy, cloud_usable, demoted, stalled):
                if len(grp) >= 2:
                    comp_sets.append(grp)
            lat_matters = bool(comp_sets)
            compared_ids: set[int] = set()
            bounds: dict[int, tuple[float, float, bool]] = {}
            for peers in comp_sets:
                for p in peers:
                    pid = id(p)
                    compared_ids.add(pid)
                    if pid not in lat_info_map:
                        lat_info_map[pid] = self._latency_with_ps(p, did, op, snames[pid])
                for p in peers:
                    pid = id(p)
                    pv = lat_info_map[pid][0]
                    if pv is None:
                        continue
                    lo, hi, exact = -_INF, _INF, False
                    for u in peers:
                        if u is p:
                            continue
                        uv = lat_info_map[id(u)][0]
                        if uv is None:
                            continue
                        b1 = uv * ratio
                        if pv == b1:
                            lo = hi = pv
                            exact = True
                            break
                        if pv > b1:
                            if b1 > lo:
                                lo = b1
                        elif b1 < hi:
                            hi = b1
                        if ratio > 0:
                            b2 = uv / ratio
                            if pv == b2:
                                lo = hi = pv
                                exact = True
                                break
                            if pv > b2:
                                if b2 > lo:
                                    lo = b2
                            elif b2 < hi:
                                hi = b2
                    bounds[pid] = (lo, hi, exact)

            checks: list[_OrderCheck] = []
            for t, _tname, _cloud, _kind, br, br_st, tbr, tst, ch, _sname in reach_meta:
                tid = id(t)
                ops = op_ps_map[tid]
                linfo = lat_info_map.get(tid) if lat_matters else None
                lps = linfo[1] if linfo is not None else None
                upper = linfo[2] if linfo is not None else ()
                lo, hi, exact = bounds.get(tid, (-_INF, _INF, False)) if lat_matters else (-_INF, _INF, False)
                lps_used = lps if tid in bounds else None
                if lps_used is not None and lps_used._sorted is not None:
                    l_samples = len(lps_used._sorted)
                    l_idx = max(1, math.ceil(0.5 * l_samples)) - 1
                else:
                    l_samples = 0
                    l_idx = 0
                checks.append(
                    _OrderCheck(
                        t=t,
                        br=br,
                        st=br_st,
                        tbr=tbr,
                        tst=tst,
                        ch=ch,
                        rtt=self._quant_rtt(self._transport_rtt(t)) if (lat_matters and lps_used is None) else None,
                        op_ps=ops,
                        op_gen=ops.gen if ops is not None else 0,
                        lat_ps=lps_used,
                        lat_samples=l_samples,
                        lat_p50_idx=l_idx,
                        lat_lo=lo,
                        lat_hi=hi,
                        lat_exact=exact,
                        upper_ps=upper if tid in compared_ids else (),
                        push_exp=push_exp_map[tid],
                    )
                )
            max_entries = max(1024, c.max_tracked_devices * 3) if c.max_tracked_devices > 0 else 0
            if max_entries and len(self._order_cache) >= max_entries:
                for k_old in list(self._order_cache)[: max(1, max_entries // 8)]:
                    del self._order_cache[k_old]
            self._order_cache[(did, op)] = _OrderEntry(
                topo_gen=self._topo_gen,
                did_gen=did_gen,
                stats_gen=self._stats_create_gen,
                tbr_gen=self._tbr_gen,
                cfg_sig=cfg_sig,
                reach_mask=cache_mask,
                valid_until=valid_until,
                cands=cands_t,
                order=order_t,
                snames=snames_t,
                checks=tuple(checks),
                lat_matters=lat_matters,
            )
        return cands_t, order_t, snames_t

    def candidates(self, did: str, op: str = "read") -> list[Transport]:
        """Ordered paths for ``did`` and ``op`` (read / write / action).

        Pinned path first (unless its circuit is open), then healthy local paths before
        healthy cloud paths (each ordered by push freshness on reads, then priority with the
        2x latency rule on the op's own latency), then demoted/stalled/guarded paths, then
        open circuits.
        """
        transports = self._transports
        if not transports:
            return []
        if len(transports) == 1:
            t0 = transports[0]
            return [t0] if self._reaches(t0, did) else []
        cands, _, _ = self._get_order_cached(did, op)
        return list(cands)

    def _compute_reach_meta(
        self, did: str
    ) -> list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]]:
        t_sorted = self._t_sorted
        if not t_sorted:
            return []
        out: list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]] = []
        for _bit, t, tname, cloud, kind in t_sorted:
            if not self._reaches(t, did):
                continue
            tid = id(t)
            ch = self.channel_of(t)
            sn = f"{tname}@{ch}" if ch is not None else tname
            _, br_st = self._peek_breaker(t, did, sn)
            _, tst = self._peek_tbreaker(t, sn)
            st = self._combine_states(br_st, tst)
            standby = self._is_standby(t, did)
            out.append((t, tid, tname, cloud, kind, ch, sn, st, standby))
        return out

    def _order(
        self,
        did: str,
        op: str,
        why: dict[int, list[str]] | None,
        *,
        _reach_meta: list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]] | None = None,
    ) -> list[tuple[Transport, BreakerState]]:
        if why is None:
            _, order, _ = self._get_order_cached(did, op)
            return list(order)
        if _reach_meta is None:
            _reach_meta = self._compute_reach_meta(did)
        if not _reach_meta:
            return []

        sts: dict[int, BreakerState] = {}
        snames: dict[int, str] = {}
        standby_map: dict[int, bool] = {}
        for _t, tid, _tname, _cloud, _kind, _ch, sn, st, standby in _reach_meta:
            sts[tid] = st
            snames[tid] = sn
            standby_map[tid] = standby
        pin = self._pins.get(did)
        pinned: list[Transport] = []
        local_pushy: list[Transport] = []
        local_usable: list[Transport] = []
        local_standby: list[Transport] = []
        cloud_pushy: list[Transport] = []
        cloud_usable: list[Transport] = []
        demoted: list[Transport] = []
        stalled: list[Transport] = []
        guarded: list[Transport] = []
        blocked: list[Transport] = []
        guards = self._guards.get(did) if op == "write" else None
        check_stall = bool(self._stall or self._inflight)
        is_read = op == "read"
        ratio = self.config.faster_ratio
        for t, tid, tname, cloud, _kind, _ch, sname, st, standby in _reach_meta:
            if st is BreakerState.OPEN:
                (blocked.insert(0, t) if pin is not None and tname == pin
                 else blocked.append(t))
                why[tid].append("circuit_open")
            elif pin is not None and tname == pin:
                pinned.append(t)
                why[tid].append("pinned")
            elif guards and tname in guards:
                guarded.append(t)               # writes skip it (``_route``); shown last
                why[tid].append("write_guard")
            elif check_stall and self._stalled(t, did):
                stalled.append(t)
                why[tid].append("stalled")
            elif self._demoted(t, did, op, sname):
                demoted.append(t)
                why[tid].append("demoted_failures")
            elif not cloud and standby:
                local_standby.append(t)
                why[tid].append("standby")
            elif is_read and st is BreakerState.CLOSED and self._push_fresh(t, did, tname):
                lt = self._latency(t, did, "p50", op, sname) if not cloud else None
                faster_usable = (
                    not cloud
                    and lt is not None
                    and bool(local_usable)
                    and any(
                        (lu := self._latency(u, did, "p50", op, snames[id(u)])) is not None
                        and lu * ratio < lt
                        for u in local_usable
                    )
                )
                if faster_usable:
                    local_usable.append(t)
                else:
                    (cloud_pushy if cloud else local_pushy).append(t)
                    why[tid].append("push_fresh")
            else:
                (cloud_usable if cloud else local_usable).append(t)

        out: list[Transport] = []
        if pinned:
            out.extend(pinned)
        for grp in (local_pushy, local_usable, local_standby, cloud_pushy, cloud_usable, demoted, stalled):
            if len(grp) == 1:
                out.append(grp[0])
            elif grp:
                self._append_by_latency(out, grp, did, op, sts, snames, why)
        if guarded:
            out.extend(guarded)
        if blocked:
            out.extend(blocked)
        return [(t, sts[id(t)]) for t in out]

    def _stall_state(self, t: Transport) -> tuple[bool, set[str]]:
        name = self.stats_name(t)
        memo = self._stall_memo
        if memo is not None:
            hit = memo.get(name)
            if hit is not None:
                return hit
        now = self._clock()
        healthy: set[str] = set()
        stalled_dids: set[str] = set()
        marks = self._stall.get(name)
        if marks:
            hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
            for d, (ts, ok) in list(marks.items()):
                if now - ts > hold:
                    del marks[d]
                    continue
                stalled_dids.add(d)
                if ok:
                    healthy.add(d)
            if not marks:
                del self._stall[name]
        fl = self._inflight.get(name)
        if fl:
            for t0, th, d, ok in fl.values():
                if now - t0 > th:
                    stalled_dids.add(d)
                    if ok:
                        healthy.add(d)
        res = (len(healthy) >= max(1, self.config.stall_min_devices), stalled_dids)
        if memo is not None:
            memo[name] = res
        return res

    def _stalled(self, t: Transport, did: str) -> bool:
        """True while ``t`` is stalled for ``did``: an attempt for ``did`` itself is pending
        past its adaptive timeout or was cut there, or that holds for at least
        ``stall_min_devices`` devices that were healthy on ``t`` when their attempt started
        (a hung hub), until ``t`` completes an attempt or the cut is older than its cap.

        One device going quiet on a path that reaches many devices directly (miio LAN)
        therefore never pushes that path back for the others."""
        hub_stalled, stalled_dids = self._stall_state(t)
        return hub_stalled or did in stalled_dids

    def _append_by_latency(self, out: list[Transport], group: list[Transport], did: str, op: str,
                           sts: dict[int, BreakerState], snames: dict[int, str] | None,
                           why: dict[int, list[str]] | None,
                           *, _lat_cache: dict[int, float | None] | None = None) -> None:
        ratio = self.config.faster_ratio
        cloud_map = self._cloud
        if len(group) == 2:
            a, b = group[0], group[1]
            ida, idb = id(a), id(b)
            if _lat_cache is not None:
                la = _lat_cache[ida]
                lb = _lat_cache[idb]
            else:
                la = self._latency(a, did, "p50", op, snames[ida] if snames is not None else None)
                lb = self._latency(b, did, "p50", op, snames[idb] if snames is not None else None)
            b_cloud = cloud_map.get(idb, is_cloud(b.kind))
            a_cloud = cloud_map.get(ida, is_cloud(a.kind))
            if (
                la is not None
                and lb is not None
                and sts[idb] is BreakerState.CLOSED
                and not (b_cloud and not a_cloud)
                and lb * ratio < la
            ):
                if why is not None:
                    why[idb].append("faster")
                out.append(b)
                out.append(a)
            else:
                out.append(a)
                out.append(b)
            return
        lat = _lat_cache if _lat_cache is not None else {
            id(t): self._latency(t, did, "p50", op, snames[id(t)] if snames is not None else None)
            for t in group
        }
        remaining = list(group)
        while len(remaining) > 1:
            best = remaining[0]
            rb = lat[id(best)]
            saw_local = not cloud_map.get(id(best), is_cloud(best.kind))
            for c in remaining[1:]:
                cid = id(c)
                rc = lat[cid]
                c_cloud = cloud_map.get(cid, is_cloud(c.kind))
                if not c_cloud:
                    saw_local = True
                if (rb is not None and rc is not None and sts[cid] is BreakerState.CLOSED
                        and not (c_cloud and saw_local)
                        and rc * ratio < rb):
                    best, rb = c, rc
            if why is not None and best is not remaining[0]:
                why[id(best)].append("faster")
            out.append(best)
            remaining.remove(best)
        out.extend(remaining)

    def _by_latency(self, group: list[Transport], did: str, op: str,
                    sts: dict[int, BreakerState], why: dict[int, list[str]] | None) -> list[Transport]:
        """Priority order; a later path moves ahead only when its circuit is closed and its
        measured latency for ``op`` is more than ``faster_ratio`` lower. A cloud path never
        overtakes any preceding local path on latency."""
        if len(group) < 2:
            return list(group)
        out: list[Transport] = []
        self._append_by_latency(out, group, did, op, sts, None, why)
        return out

    @staticmethod
    def _is_standby(t: Transport, did: str) -> bool:
        fn = getattr(t, "is_standby_for", None)
        if callable(fn):
            try:
                return bool(fn(did))
            except Exception:
                return False
        return False

    def _get_push(self, t: Transport, did: str, _name: str | None = None) -> tuple[float, int] | None:
        n = _name if _name is not None else self._names[id(t)]
        hit = self._push.get((n, did))
        if hit is not None:
            return hit
        if self._is_standby(t, did):
            return None
        same_kind = self._by_kind.get(t.kind, ())
        if len(same_kind) > 1:
            for ot in same_kind:
                if ot is not t and (self._names[id(ot)], did) in self._push:
                    return None
        return self._push.get((t.kind, did))

    def _push_fresh(self, t: Transport, did: str, _name: str | None = None) -> bool:
        c = self.config
        if not c.prefer_push_reads:
            return False
        seen = self._get_push(t, did, _name)
        if seen is None or self._clock() - seen[0] > c.push_fresh_s:
            return False
        return self._is_push_for(t, did)

    def _is_push(self, t: Transport) -> bool:
        try:
            return bool(t.supports_push)
        except Exception:
            return False

    def _is_push_for(self, t: Transport, did: str) -> bool:
        has_push = getattr(t, "has_push", None)
        if callable(has_push):
            try:
                return bool(has_push(did))
            except Exception:
                return False
        return self._is_push(t)

    def _is_push_source(self, kind: TransportKind) -> bool:
        """True for a bus source that pushes: a push-capable transport of that kind, or a
        source that is not a router path at all (BLE adapter, cloud push)."""
        ts = self._by_kind.get(kind)
        if not ts:
            return True
        return any(self._is_push(t) for t in ts)

    def _is_push_source_for(self, kind: TransportKind, did: str) -> bool:
        """Per-device push capability check for bus publications from ``kind``."""
        ts = self._by_kind.get(kind)
        if not ts:
            return True
        found_reach = False
        for t in ts:
            if self._reaches(t, did):
                found_reach = True
                if self._is_push_for(t, did):
                    return True
        if found_reach:
            return False
        return any(self._is_push(t) for t in ts)

    def push_sources(self, did: str) -> list[TransportKind]:
        """Kinds that pushed state or events for ``did`` within ``push_fresh_s``, newest first.
        A poller can skip a device that has one. Sync, I/O-free."""
        if not self._push:
            return []
        now = self._clock()
        fresh_s = self.config.push_fresh_s
        fresh: list[tuple[float, TransportKind]] = []
        for k in _ALL_KINDS:
            hit = self._push.get((k, did))
            if hit is not None and now - hit[0] <= fresh_s and self._is_push_source_for(k, did):
                fresh.append((hit[0], k))
        if len(fresh) <= 1:
            return [fresh[0][1]] if fresh else []
        fresh.sort(key=lambda x: -x[0])
        return [k for _, k in fresh]

    def _reaches(self, t: Transport, did: str) -> bool:
        try:
            return bool(t.can_reach(did))
        except Exception:
            _LOG.warning("can_reach failed on %s", self.name_of(t), exc_info=True)
            return False

    def _explore(self, did: str, cands: Sequence[Transport]) -> Sequence[Transport]:
        n = self._read_count.get(did, 0) + 1
        self._read_count[did] = n
        if len(self._read_count) > 65536:
            self._read_count.clear()
        if n % self.config.explore_every or self._pins.get(did) is not None:
            return cands
        now = self._clock()
        c = self.config
        if c.explore_skip_push_p50_ms > 0 and cands:
            primary = cands[0]
            if not is_cloud(primary.kind):
                sn_prim = self.stats_name(primary)
                br, br_st = self._peek_breaker(primary, did, sn_prim)
                _, tst = self._peek_tbreaker(primary, sn_prim)
                if (
                    self._combine_states(br_st, tst) is BreakerState.CLOSED
                    and (br is None or br.consecutive_failures == 0)
                    and not self._demoted(primary, did, "read", sn_prim)
                    and self._push_fresh(primary, did)
                ):
                    ps_prim = self._op_stats.get((sn_prim, did, "read"))
                    no_recent_err = (
                        ps_prim is None
                        or ps_prim.last_fail is None
                        or (now - ps_prim.last_fail) > c.failure_memory
                    )
                    p50 = self._latency(primary, did, "p50", "read", sn_prim)
                    if no_recent_err and p50 is not None and p50 <= c.explore_skip_push_p50_ms:
                        prim_prio = self._priority(primary)
                        higher_stale = any(
                            not is_cloud(t.kind)
                            and not self._is_standby(t, did)
                            and self._priority(t) < prim_prio
                            and self._combine_states(
                                self._peek_breaker(t, did)[1],
                                self._peek_tbreaker(t)[1],
                            ) is not BreakerState.OPEN
                            and not self._demoted(t, did, "read")
                            and (
                                (ps_t := self._op_stats.get((self.stats_name(t), did, "read"))) is None
                                or ps_t.last_ok is None
                                or now - ps_t.last_ok > c.explore_stale_s
                            )
                            for t in cands[1:]
                        )
                        if not higher_stale:
                            return cands
        for i, t in enumerate(cands[1:], 1):
            sn_t = self.stats_name(t)
            _, br_st = self._peek_breaker(t, did, sn_t)
            _, tst = self._peek_tbreaker(t, sn_t)
            st_t = self._combine_states(br_st, tst)
            if is_cloud(t.kind) or st_t is BreakerState.OPEN or self._demoted(t, did, "read", sn_t) or self._is_standby(t, did):
                continue
            ps = self._op_stats.get((sn_t, did, "read"))
            if (
                st_t is BreakerState.HALF_OPEN
                or ps is None
                or ps.samples < self.config.min_samples
                or ps.last_ok is None
                or now - ps.last_ok > self.config.explore_stale_s
            ):
                self._bump(t, did, "explored", op="read")
                return [t, *cands[:i], *cands[i + 1:]]
        return cands

    def _has_tail(self, t: Transport, did: str, *, _sname: str | None = None) -> bool:
        """False only when ``t``'s reads for ``did`` (or path-wide reads) are measured and
        their p99 is within ``hedge_tail_ratio`` x p50 or within the hedge delay."""
        c = self.config
        if c.hedge_tail_ratio <= 0:
            return True
        sname = _sname if _sname is not None else self.stats_name(t)
        ps = self._op_stats.get((sname, did, "read"))
        if ps is None or ps.samples < c.timeout_min_samples:
            ps = self._nop_stats.get((sname, "read"))
        if ps is None or ps.samples < c.timeout_min_samples:
            return True
        p50, p99 = ps.p50() or 0.0, ps.p99() or 0.0
        # a tail that never outlasts the hedge delay would never fire a hedge either
        return p99 > c.hedge_tail_ratio * p50 and p99 > self._hedge_delay(t, did, _sname=sname) * 1000.0

    def _may_hedge(self, t: Transport, did: str | None = None) -> bool:
        if did is not None and self._is_standby(t, did):
            return False
        return self.config.hedge_to_cloud or not is_cloud(t.kind)

    def _hedge_delay(self, t: Transport, did: str, op: str = "read", *, _sname: str | None = None) -> float:
        c = self.config
        p95 = self._latency(t, did, "p95", op, _sname=_sname)
        d = c.hedge_default_delay if p95 is None else p95 / 1000.0
        return min(max(d, c.hedge_min_delay), c.hedge_max_delay)

    # ------------------------------------------------------------ one attempt
    def attempt_timeout(self, t: Transport, did: str, op: str = "read",
                        has_next: bool = False) -> float | None:
        """Timeout (s) for one attempt on ``t``. Reads with a path left to fail over to use
        the adaptive timeout once ``timeout_min_samples`` reads are measured; everything
        else uses the configured cap."""
        return self._timeout_src(t, did, op, has_next)[0]

    def _timeout_src(self, t: Transport, did: str, op: str,
                     has_next: bool, _sname: str | None = None) -> tuple[float | None, str]:
        cap = self.config.timeout_for(t.kind)
        if not has_next:
            return cap, "cap"
        adaptive = self._adaptive(t, did, op, _sname)
        if adaptive is None or (cap is not None and cap <= adaptive):
            return cap, "cap"
        return adaptive, "measured"

    def _adaptive(self, t: Transport, did: str, op: str, _sname: str | None = None) -> float | None:
        """Measured timeout (s) for a read or write on ``t``, uncapped, or None while the op
        has fewer than ``timeout_min_samples`` samples (device window, then path window),
        for actions, or when turned off."""
        c = self.config
        if op == "read":
            if not c.adaptive_read_timeout:
                return None
            floor = c.timeout_floor(t.kind, self._names[id(t)])
        elif op == "write":
            if not c.adaptive_write_timeout:
                return None
            floor = max(c.write_timeout_floor, c.timeout_floor(t.kind, self._names[id(t)]))
        else:
            return None
        n = _sname if _sname is not None else self.stats_name(t)
        for ps in (self._op_stats.get((n, did, op)), self._nop_stats.get((n, op))):
            if ps is not None and ps.samples >= c.timeout_min_samples:
                return max(floor, (ps.p99() or 0.0) * c.timeout_p99_mult / 1000.0)
        return None

    def _stall_threshold(
        self, t: Transport, did: str, op: str, _sname: str | None = None
    ) -> float | None:
        a = self._adaptive(t, did, op, _sname)
        if a is None:
            return None
        cap = self.config.timeout_for(t.kind)
        return a if cap is None else min(a, cap)

    def _timeout_and_th(
        self, t: Transport, did: str, op: str, has_next: bool, sname: str
    ) -> tuple[float | None, float | None]:
        cap = self.config.timeout_for(t.kind)
        adaptive = self._adaptive(t, did, op, sname)
        if adaptive is None:
            return cap, None
        th = adaptive if cap is None else min(adaptive, cap)
        to = th if has_next else cap
        return to, th

    async def _attempt(self, t: Transport, did: str, fn: Callable[[Transport], Awaitable[T]],
                       op: str = "read", timeout: float | str | None = "cap",
                       *, _sname: str | None = None, _th: Any = _UNSET,
                       _is_probe: bool = True, _t_probe: bool = False,
                       _released: list[bool] | None = None) -> T:
        self._touch_did(did)
        if timeout == "cap":
            timeout = self.config.timeout_for(t.kind)
        sname = _sname if _sname is not None else self.stats_name(t)
        name = self._names[id(t)]
        br = self._breaker(t, did, sname)
        tbr, _ = self._peek_tbreaker(t, sname)
        inflight_key = sname
        t0 = self._clock()
        th = self._stall_threshold(t, did, op, sname) if _th is _UNSET else _th
        tok = 0
        healthy = False
        if th is not None:
            # a device that already failed on this path does not count toward a path stall
            healthy = br.state is BreakerState.CLOSED and br.consecutive_failures == 0
            self._seq += 1
            tok = self._seq
            self._inflight.setdefault(inflight_key, {})[tok] = (t0, th, did, healthy)
            dl = t0 + th
            if dl < self._inflight_min_deadline:
                self._inflight_min_deadline = dl
        try:
            if timeout is not None:
                async with asyncio.timeout(timeout):
                    res = await fn(t)
            else:
                res = await fn(t)
        except (NotSupported, DeviceOffline):
            # no verdict on the path: it cannot serve this device (unsupported, or the device
            # is offline). Neither failure rate, circuit nor demotion may see it.
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            self._bump(t, did, "unsupported", op=op)
            raise
        except asyncio.CancelledError:
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            raise
        except TimeoutError as e:
            self._failed(
                t, did, op, br, "timeout", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            if th is not None:                       # cut at (or past) its threshold
                marks = self._stall.setdefault(inflight_key, {})
                marks[did] = (self._clock(), healthy)
                self._bump_did(did)
                if len(marks) > 4096:
                    now_s = self._clock()
                    hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
                    for d_old in [d_old for d_old, (ts_old, _) in marks.items() if now_s - ts_old > hold]:
                        del marks[d_old]
            raise _AttemptTimeout(f"{name} timed out") from e
        except TransportError:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            raise
        except Exception as e:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            _LOG.warning("unexpected %s from %s", type(e).__name__, name)
            raise TransportError(f"{name}: {type(e).__name__}") from e
        finally:
            if tok:
                fl = self._inflight.get(inflight_key)
                if fl is not None:
                    fl.pop(tok, None)
                    if not fl:
                        del self._inflight[inflight_key]
                        if not self._inflight:
                            self._inflight_min_deadline = _INF
        now = self._clock()
        ms = (now - t0) * 1000.0
        pop_rtt = self._pop_rtt_fns.get(id(t))
        wire_ms: float | None = None
        if pop_rtt is not None:
            wire_ms = pop_rtt(did)
            if wire_ms is not None:
                ms = wire_ms
        is_read_op = op in ("read", "get_props")
        is_ram_cache_read = (
            is_read_op
            and pop_rtt is not None
            and wire_ms is None
            and self._is_push_for(t, did)
        )
        is_cache_hit = is_ram_cache_read or (
            is_read_op
            and pop_rtt is None
            and t.kind in (TransportKind.XIAOMIHUB, TransportKind.GATEWAY_ROOT, TransportKind.BLE)
            and self._is_push_for(t, did)
        )
        recovered = br.state is not BreakerState.CLOSED
        br.record_success()
        if tbr is not None:
            tbr.record_success()
        if recovered:
            self._clear_demotion(t, did)
            self._bump_did(did)
        if self._stall:
            marks = self._stall.get(inflight_key)
            if marks:
                marks.pop(did, None)
                self._bump_did(did)
                if not marks:
                    del self._stall[inflight_key]
                else:
                    for d_rem, (ts_rem, ok_rem) in marks.items():
                        if ok_rem:
                            marks[d_rem] = (ts_rem, False)
        if self._guards:
            g = self._guards.get(did, {}).get(name)
            if g is not None:
                if not is_cache_hit:
                    if op in ("read", "get_props") and isinstance(res, Iterable):
                        for pv in res:
                            if isinstance(pv, PropValue) and pv.code == 0:
                                self._guard_seen(pv, seen_at=t0)
                    self._end_guard(g)                 # live wire op answers again
        sname = self._end_name(t, sname)
        cached_stats = self._all_stats_c.get((sname, did, op))
        if cached_stats is not None:
            s_path, s_name, s_op, s_nop = cached_stats
        else:
            s_path, s_name, s_op, s_nop = self._all_stats(t, did, op, sname)
        s_path.ok += 1
        s_name.ok += 1
        s_op.ok += 1
        s_op.add_outcome(True, now)
        s_nop.ok += 1
        if not is_ram_cache_read:
            s_path.add_latency(ms, now)
            s_name.add_latency(ms, now)
            s_op.add_latency(ms, now)
            s_nop.add_latency(ms, now)
        return res

    def _clear_demotion(self, t: Transport, did: str) -> None:
        """Drop pre-outage failure outcomes once an open/half-open circuit recovers."""
        prefix = self.name_of(t)
        for (sn, d, _), ps in self._op_stats.items():
            if d == did and (sn == prefix or sn.startswith(prefix + "@")):
                ps.outcomes.clear()
                ps.last_fail = None
                ps.gen += 1
        self._bump_did(did)

    def _end_name(self, t: Transport, start: str) -> str:
        """Stats key for a finished attempt: the channel that answered (a transport may switch
        channel inside one call), or the one it started on if it has none now."""
        ch = self.channel_of(t)
        return f"{self._names[id(t)]}@{ch}" if ch is not None else start

    def _failed(self, t: Transport, did: str, op: str, br: CircuitBreaker, counter: str,
                start: str | None = None, *, tbr: CircuitBreaker | None = None) -> None:
        br.record_failure()
        if tbr is not None:
            tbr.record_failure()
        self._bump_did(did)
        sname = self._end_name(t, start or self.stats_name(t))
        s_path, s_name, s_op, s_nop = self._all_stats(t, did, op, sname)
        if counter == "timeout":
            s_path.timeout += 1
            s_name.timeout += 1
            s_op.timeout += 1
            s_nop.timeout += 1
        elif counter == "error":
            s_path.error += 1
            s_name.error += 1
            s_op.error += 1
            s_nop.error += 1
        else:
            for s in (s_path, s_name, s_op, s_nop):
                setattr(s, counter, getattr(s, counter) + 1)
        s_op.add_outcome(False, self._clock())

    def _retrieve_bg(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def _has_usable_next(
        self,
        did: str,
        cands: Sequence[Transport],
        start: int = 0,
        snames: Sequence[str] | None = None,
    ) -> bool:
        n = len(cands)
        for j in range(start, n):
            cj = cands[j]
            snj = snames[j] if snames is not None else self.stats_name(cj)
            if self._combine_states(
                self._peek_breaker(cj, did, snj)[1],
                self._peek_tbreaker(cj, snj)[1],
            ) is not BreakerState.OPEN:
                return True
        return False

    # ------------------------------------------------------------ routing loop
    async def _route(
        self,
        did: str,
        op: str,
        fn: Callable[[Transport], Awaitable[T]],
        *,
        hedge: bool = False,
        timeout_failover: bool = True,
        cuts: list[tuple[Transport, float]] | None = None,
    ) -> tuple[T, Transport]:
        kind_op = _OP_OF.get(op, "read")
        cands_t, _, snames_t = self._get_order_cached(did, kind_op)
        if not cands_t:
            raise NoRoute(f"{op} {did}: no transport can reach it")
        cands: Sequence[Transport] = cands_t
        if kind_op == "write" and len(cands_t) > 1 and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands if self.name_of(t) not in gs]
                if kept:                              # ordering guard: skip the cut path
                    cands = kept
        if kind_op == "read" and len(cands) > 1 and self.config.explore_every > 0:
            cands = self._explore(did, cands)
        n_cands = len(cands)
        use_snames = cands is cands_t
        if n_cands <= 1 or not timeout_failover:
            hedge = False
        if hedge:
            can_hedge = False
            for idx in range(1, n_cands):
                ht = cands[idx]
                if self._may_hedge(ht, did):
                    hsn = snames_t[idx] if use_snames else self.stats_name(ht)
                    if self._combine_states(
                        self._peek_breaker(ht, did, hsn)[1],
                        self._peek_tbreaker(ht, hsn)[1],
                    ) is not BreakerState.OPEN:
                        can_hedge = True
                        break
            first_has_tail = (
                self._has_tail(cands[0], did, _sname=(snames_t[0] if use_snames else None))
                if can_hedge else False
            )
            if not can_hedge or not first_has_tail:
                hedge = False                # nothing to hedge into / no tail: cheap path
        if not hedge:
            # Without hedging only one attempt runs at a time, so await it inline
            # instead of paying for a task and asyncio.wait per attempt (and avoid closure allocs).
            qi = 0
            skipped = 0
            errors_fast: list[tuple[Transport, BaseException]] | None = None
            while qi < n_cands:
                idx_used = qi
                t = cands[qi]
                qi += 1
                sname = snames_t[idx_used] if use_snames else self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if not ok_acq:
                    skipped += 1
                    self._bump(t, did, "skipped_open", op=kind_op)
                    continue
                try:
                    adaptive = self._adaptive(t, did, kind_op, sname)
                    if adaptive is None:
                        to = self.config.timeout_for(t.kind)
                        th = None
                    else:
                        cap = self.config.timeout_for(t.kind)
                        th = adaptive if cap is None else min(adaptive, cap)
                        has_next = qi < n_cands and self._has_usable_next(
                            did, cands, qi, snames_t if use_snames else None
                        )
                        to = th if has_next else cap
                    return await self._attempt(
                        t, did, fn, kind_op, to, _sname=sname, _th=th,
                        _is_probe=d_probe, _t_probe=t_probe,
                    ), t
                except asyncio.CancelledError:
                    self._bump(t, did, "cancelled", op=kind_op)
                    raise
                except NotSupported:
                    continue
                except Exception as exc:
                    if errors_fast is None:
                        errors_fast = []
                    errors_fast.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if cuts is not None and _is_timeout(exc):
                        cuts.append((t, self._clock()))
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        break
            return self._route_failed(op, did, errors_fast or [], skipped, timeout_failover=timeout_failover)

        remaining = list(cands)
        errors: list[tuple[Transport, BaseException]] = []
        skipped = 0

        def next_path() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            while remaining:
                t = remaining.pop(0)
                sname = self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if ok_acq:
                    return t, d_probe, t_probe, sname
                skipped += 1
                self._bump(t, did, "skipped_open", op=kind_op)
            return None

        def peek_hedge() -> Transport | None:
            for cand in remaining:
                if self._may_hedge(cand, did):
                    csn = self.stats_name(cand)
                    if self._combine_states(
                        self._peek_breaker(cand, did, csn)[1],
                        self._peek_tbreaker(cand, csn)[1],
                    ) is not BreakerState.OPEN:
                        return cand
            return None

        def pop_hedge() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            i = 0
            while i < len(remaining):
                cand = remaining[i]
                if not self._may_hedge(cand, did):
                    i += 1
                    continue
                remaining.pop(i)
                sname = self.stats_name(cand)
                ok_acq, d_probe, t_probe = self._acquire_path(cand, did, sname)
                if ok_acq:
                    return cand, d_probe, t_probe, sname
                skipped += 1
                self._bump(cand, did, "skipped_open", op=kind_op)
            return None

        running: dict[asyncio.Task, tuple[Transport, bool, bool, bool, list[bool], float, str]] = {}

        def launch(t: Transport, is_hedge: bool, d_probe: bool, t_probe: bool, sname: str) -> None:
            to, th = self._timeout_and_th(
                t, did, kind_op, self._has_usable_next(did, remaining), sname
            )
            released = [False]
            launch_t0 = self._clock()

            async def _run_attempt() -> T:
                return await self._attempt(
                    t, did, fn, kind_op, to, _sname=sname, _th=th,
                    _is_probe=d_probe, _t_probe=t_probe, _released=released,
                )

            task = asyncio.ensure_future(_run_attempt())
            running[task] = (t, is_hedge, d_probe, t_probe, released, launch_t0, sname)

        first = next_path()
        cur_has_tail = False
        if first is not None:
            cur_has_tail = (
                first_has_tail
                if first[0] is cands[0]
                else self._has_tail(first[0], did, _sname=first[3])
            )
            launch(first[0], False, first[1], first[2], first[3])
        winner_found = False
        try:
            while running:
                done: set[asyncio.Task]
                if hedge and len(running) == 1 and cur_has_tail and peek_hedge() is not None:
                    (only_t, _, _, _, _, _, only_sname), = running.values()
                    done, _ = await asyncio.wait(
                        running,
                        timeout=self._hedge_delay(only_t, did, kind_op, _sname=only_sname),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        hp = pop_hedge()
                        if hp is not None:
                            h, d_p, t_p, h_sname = hp
                            self._bump(h, did, "hedged", op=kind_op)
                            launch(h, True, d_p, t_p, h_sname)
                        continue
                else:
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                stop_failover = False
                for task in done:
                    t, is_hedge, _, _, _, _, _ = running.pop(task)
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is None:
                        winner_found = True
                        if is_hedge:
                            self._bump(t, did, "hedge_wins", op=kind_op)
                            now_win = self._clock()
                            for lt, l_is_hedge, _, _, _, l_t0, l_sname in running.values():
                                if not l_is_hedge:
                                    lose_ms = max(0.0, (now_win - l_t0) * 1000.0)
                                    for st_obj in self._all_stats(lt, did, kind_op, l_sname):
                                        st_obj.add_latency(lose_ms, now_win)
                        return task.result(), t
                    if isinstance(exc, NotSupported):
                        continue
                    errors.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        stop_failover = True
                if stop_failover and not running:
                    break
                if not running and not stop_failover:
                    nxt = next_path()
                    if nxt is not None:
                        cur_has_tail = self._has_tail(nxt[0], did, _sname=nxt[3])
                        launch(nxt[0], False, nxt[1], nxt[2], nxt[3])
        finally:
            to_wait: list[asyncio.Task] = []
            for task, (t, _, d_p, t_p, released, _, l_sname) in running.items():
                if not task.done():
                    if not released[0]:
                        released[0] = True
                        self._release_path(t, did, d_p, t_p, l_sname)
                    task.cancel()
                    to_wait.append(task)
                    self._bump(t, did, "cancelled", op=kind_op)
                elif not task.cancelled():
                    task.exception()
            if to_wait:
                if winner_found:
                    for ltask in to_wait:
                        if len(self._bg_tasks) < 512:
                            self._bg_tasks.add(ltask)
                        ltask.add_done_callback(self._retrieve_bg)
                else:
                    await asyncio.gather(*to_wait, return_exceptions=True)

        return self._route_failed(op, did, errors, skipped, timeout_failover=timeout_failover)

    def _route_failed(
        self,
        op: str,
        did: str,
        errors: list[tuple[Transport, BaseException]],
        skipped: int,
        *,
        timeout_failover: bool = True,
    ) -> Any:
        if errors:
            detail = ", ".join(f"{self.name_of(t)}: {type(e).__name__}" for t, e in errors)
            last = errors[-1][1]
            if not timeout_failover and (_is_ambiguous(last) or _is_timeout(last)):
                raise AmbiguousTransportError(f"{op} {did}: outcome unknown ({detail})") from last
            raise TransportError(f"{op} {did}: all paths failed ({detail})") from last
        if skipped:
            raise NoRoute(f"{op} {did}: every usable circuit is open")
        raise NotSupported(f"{op} {did}: no transport supports it")

    # ------------------------------------------------------------ reads
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not isinstance(keys, list):
            keys = list(keys)
        if not keys:
            return []
        if len(keys) == 1:
            return await self._get_did(keys[0].did, keys)
        d0 = keys[0].did
        if len(keys) == 2 and keys[1].did == d0:
            if keys[0] != keys[1]:
                return await self._get_did(d0, keys)
            res = await self._get_did(d0, [keys[0]])
            pv0 = res[0]
            return [pv0, _clone_pv(pv0)]
        if all(k.did == d0 for k in keys):
            uniq = list(dict.fromkeys(keys))
            res = await self._get_did(d0, uniq)
            if len(uniq) == len(keys):
                return res
            got0 = {pv.key: pv for pv in res}
            return [_clone_pv(got0[k]) for k in keys]
        by_did: dict[str, dict[PropKey, None]] = {}
        for k in keys:
            by_did.setdefault(k.did, {})[k] = None
        dids = list(by_did)
        res_all = await asyncio.gather(
            *(self._get_did(d, list(by_did[d])) for d in dids), return_exceptions=True
        )
        got: dict[PropKey, PropValue] = {}
        first_err: BaseException | None = None
        failed = 0
        for d, r in zip(dids, res_all, strict=True):
            if isinstance(r, BaseException):
                if isinstance(r, asyncio.CancelledError):
                    raise r
                failed += 1
                first_err = first_err or r
                for k in by_did[d]:
                    got[k] = PropValue(key=k, value=None, code=ROUTER_ERROR)
            else:
                for pv in r:
                    got[pv.key] = pv
        if first_err is not None and failed == len(dids):
            raise first_err
        if len(got) == len(keys):
            return [got[k] for k in keys]
        seen_k: set[PropKey] = set()
        out_multi: list[PropValue] = []
        for k in keys:
            pv = got[k]
            if k in seen_k:
                out_multi.append(_clone_pv(pv))
            else:
                seen_k.add(k)
                out_multi.append(pv)
        return out_multi

    def _cloud_miss_held(self, did: str) -> bool:
        """True when a cache-miss fall-through is inside its hold/backoff window."""
        gap = self.config.cloud_miss_gap_s
        if gap <= 0:
            return False
        until = self._cloud_miss.get(did)
        return until is not None and self._clock() < until

    def read_batch_size(self, did: str, default: int) -> int:
        """Keys per ``get_props`` call for a full read of ``did``: the first path's own
        ``read_batch`` (cloud sends them all in one call), else ``default``."""
        cands = self.candidates(did, "read")
        n = getattr(cands[0], "read_batch", None) if cands else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else default

    async def _get_did(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        if did in self._open_batch or did in self._last_batch:
            await self._wait_writes(did)
        if not self.config.dedup_reads:
            res = await self._read(did, keys)
            return [_clone_pv(res[0])] if len(res) == 1 else [_clone_pv(pv) for pv in res]
        rk = (did, tuple(keys))
        task = self._reads.get(rk)
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(self._read(did, keys))
            self._reads[rk] = task
            self._reads_by_did.setdefault(did, set()).add(rk)
            self._read_waiters[task] = 0

            def _done(t: asyncio.Task, _rk: tuple[str, tuple[PropKey, ...]] = rk, _did: str = did) -> None:
                if self._reads.get(_rk) is t:
                    del self._reads[_rk]
                    rks = self._reads_by_did.get(_did)
                    if rks is not None:
                        rks.discard(_rk)
                        if not rks:
                            del self._reads_by_did[_did]
                self._read_waiters.pop(t, None)
                if not t.cancelled():
                    t.exception()  # mark retrieved
            task.add_done_callback(_done)
        self._read_waiters[task] = self._read_waiters.get(task, 0) + 1
        try:
            res = await asyncio.shield(task)
        finally:
            cur = self._read_waiters.get(task)
            if cur is not None:
                left = cur - 1
                if left > 0:
                    self._read_waiters[task] = left
                else:
                    self._read_waiters.pop(task, None)
                    if self._reads.get(rk) is task:
                        del self._reads[rk]
                        rks = self._reads_by_did.get(did)
                        if rks is not None:
                            rks.discard(rk)
                            if not rks:
                                del self._reads_by_did[did]
                    if not task.done():
                        task.cancel()
        return [_clone_pv(res[0])] if len(res) == 1 else [_clone_pv(pv) for pv in res]

    async def _read(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        _ERR_NO_VALUE = -4001
        read_t0 = self._clock()
        res, t = await self._route(did, "get_props", lambda tr: tr.get_props(keys),
                                   hedge=self.config.hedge_reads)
        out = _align(keys, res, t.kind)
        missing = [pv.key for pv in out if pv.code == _ERR_NO_VALUE]
        if missing and self._pins.get(did) is None and len(self._transports) > 1:
            # Push-only caches (e.g. xiaomihub) return -4001 before any push arrived.
            # Fall through to remaining readable paths without penalizing t's breaker.
            cands_r, _, _ = self._get_order_cached(did, "read")
            rest = [c for c in cands_r if c is not t] if len(cands_r) > 1 else []
            if rest:
                by_key = {pv.key: pv for pv in out}
                for i, nxt in enumerate(rest):
                    if not missing:
                        break
                    sn_nxt = self.stats_name(nxt)
                    ok_acq, d_probe, t_probe = self._acquire_path(nxt, did, sn_nxt)
                    if not ok_acq:
                        self._bump(nxt, did, "skipped_open", op="read")
                        continue
                    cloud_miss_probe = is_cloud(nxt.kind) and not is_cloud(t.kind)
                    if cloud_miss_probe and self._cloud_miss_held(did):
                        self._release_path(nxt, did, d_probe, t_probe, sn_nxt)
                        continue            # the local path answered; the cloud was asked lately
                    has_more = self._has_usable_next(did, rest, i + 1)
                    to = self.attempt_timeout(nxt, did, "read", has_more)
                    try:
                        sub_res = await self._attempt(
                            nxt, did, lambda tr, ks=list(missing): tr.get_props(ks), "read", to,
                            _sname=sn_nxt, _is_probe=d_probe, _t_probe=t_probe,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if cloud_miss_probe and self.config.cloud_miss_gap_s > 0:
                            self._cloud_miss[did] = self._clock() + min(15.0, self.config.cloud_miss_gap_s)
                        _LOG.debug("cache-miss fallthrough %s via %s failed: %s",
                                   did, self.name_of(nxt), type(exc).__name__)
                        continue
                    if cloud_miss_probe and self.config.cloud_miss_gap_s > 0:
                        self._cloud_miss[did] = self._clock() + self.config.cloud_miss_gap_s
                    for pv in _align(missing, sub_res, nxt.kind):
                        if pv.code == 0 or by_key[pv.key].code == _ERR_NO_VALUE:
                            by_key[pv.key] = pv
                    missing = [k for k in missing if by_key[k].code != 0]
                out = [by_key[k] for k in keys]
        if self._guards and did in self._guards:
            for pv in out:
                if pv.code == 0:
                    self._guard_seen(pv, seen_at=read_t0)
        if self.config.write_noop_window > 0:
            for pv in out:
                if pv.code == 0:
                    cur = self._confirmed.get(pv.key)
                    pushed = self._push.get((pv.source, did)) if pv.source is not None else None
                    if cur is not None and cur[1] >= read_t0:
                        continue
                    if pushed is not None and pushed[0] >= read_t0:
                        continue
                    self._note_confirmed(pv.key, pv.value, pv.source)
        return out

    # ------------------------------------------------------------ writes
    async def set_props(self, values: Iterable[PropValue], *, force: bool = False) -> list[PropValue]:
        if not isinstance(values, list):
            values = list(values)
        if not values:
            return []
        if len(values) == 1:
            return await self._enqueue_write(values[0].key.did, values, force=force)
        d0 = values[0].key.did
        if all(v.key.did == d0 for v in values):
            return await self._enqueue_write(d0, values, force=force)
        by_did: dict[str, list[int]] = {}
        for i, v in enumerate(values):
            by_did.setdefault(v.key.did, []).append(i)
        dids = list(by_did)
        # enqueue synchronously so a later read/action on the device sees the batch
        futs = [self._enqueue_write(d, [values[i] for i in by_did[d]], force=force) for d in dids]
        res = await asyncio.gather(*futs, return_exceptions=True)
        out: list[PropValue | None] = [None] * len(values)
        failed = 0
        first_err: BaseException | None = None
        for d, r in zip(dids, res, strict=True):
            idxs = by_did[d]
            if isinstance(r, BaseException):
                if isinstance(r, asyncio.CancelledError):
                    raise r
                failed += 1
                first_err = first_err or r
                for i in idxs:
                    out[i] = PropValue(key=values[i].key, value=values[i].value, code=ROUTER_ERROR)
            else:
                for i, pv in zip(idxs, r, strict=False):
                    out[i] = pv
        if failed == len(dids) and first_err is not None:
            raise first_err
        return out  # type: ignore[return-value]

    def _enqueue_write(self, did: str, vals: list[PropValue], *, force: bool = False) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        if force and self._confirmed:
            for v in vals:
                self._confirmed.pop(v.key, None)
        b = self._open_batch.get(did)
        if b is None:
            last = self._last_batch.get(did)
            if (
                not force
                and self.config.dedup_writes
                and self.config.coalesce_window > 0
                and last is not None
                and last.closed
                and not last.done.done()
                and last.inflight_sent is not None
                and all(
                    v.key in last.inflight_sent and _same_val(last.inflight_sent[v.key], v.value)
                    for v in vals
                )
            ):
                fut: asyncio.Future = loop.create_future()
                last.extra_waiters.append((vals, fut))
                return fut
            b = _WriteBatch(did=did, done=loop.create_future(), prev=last, force=force)
            self._open_batch[did] = b
            self._last_batch[did] = b
            w = self.config.coalesce_window
            if w > 0 and not self.config.coalesce_leading_edge:
                b.handle = loop.call_later(w, self._kick, b)
            else:
                self._kick(b)
        elif force:
            b.force = True
        fut = loop.create_future()
        b.items.append((vals, fut))
        return fut

    def _kick(self, b: _WriteBatch) -> None:
        """Start the flush task now (timer expiry, read barrier or stop)."""
        if b.handle is not None:
            b.handle.cancel()
            b.handle = None
        if b.task is None:
            b.task = asyncio.get_running_loop().create_task(self._flush(b))

    async def _flush(self, b: _WriteBatch) -> None:
        try:
            if b.prev is not None and not b.prev.done.done():
                await asyncio.shield(b.prev.done)   # serialise writes per device
            b.closed = True
            if self._open_batch.get(b.did) is b:
                del self._open_batch[b.did]
            items = [(v, f) for v, f in b.items if not f.done()]
            if not items:
                for _, f in b.extra_waiters:
                    if not f.done():
                        f.cancel()
                return
            if len(items) == 1 and len(items[0][0]) == 1:
                v0 = items[0][0][0]
                merged = {v0.key: v0}
                send = items[0][0]
            else:
                merged = {}
                for vals, _ in items:
                    for v in vals:
                        merged[v.key] = v
                send = list(merged.values())
            by_key: dict[PropKey, PropValue] = {}
            to_send = send
            win = self.config.write_noop_window
            if win > 0 and not b.force and not (self._guards and b.did in self._guards):
                now = self._clock()
                remaining: list[PropValue] = []
                for v in send:
                    rec = self._confirmed.get(v.key)
                    if rec is not None and (now - rec[1]) <= win and _same_val(rec[0], v.value):
                        by_key[v.key] = PropValue(key=v.key, value=v.value, code=0, source=rec[2])
                    else:
                        remaining.append(v)
                to_send = remaining

            if to_send:
                b.inflight_sent = {v.key: v.value for v in to_send}
                cuts: list[tuple[Transport, float]] = []
                sent_at = self._clock()
                try:
                    routed_by_key, landed_batches = await self._route_write(b.did, to_send, cuts=cuts)
                except BaseException as e:  # incl. CancelledError
                    for v in to_send:
                        self._confirmed.pop(v.key, None)
                    waiters = items if not b.extra_waiters else (*items, *b.extra_waiters)
                    for _, f in waiters:
                        if not f.done():
                            if isinstance(e, asyncio.CancelledError):
                                f.cancel()
                            else:
                                f.set_exception(e)
                    if not isinstance(e, Exception):
                        raise
                    return
                by_key.update(routed_by_key)
                if cuts or (self._guards and b.did in self._guards):
                    for t_used, t_send, t_res in landed_batches:
                        self._guard_landed(b.did, t_send, t_res, t_used, cuts, sent_at)
                if win > 0:
                    for v in to_send:
                        pv = by_key.get(v.key)
                        if not cuts and pv is not None and pv.code == 0:
                            self._note_confirmed(v.key, v.value, pv.source)
                        else:
                            self._confirmed.pop(v.key, None)
                elif cuts:
                    for v in to_send:
                        self._confirmed.pop(v.key, None)

            waiters = items if not b.extra_waiters else (*items, *b.extra_waiters)
            for vals, f in waiters:
                if f.done():
                    continue
                out = []
                for v in vals:
                    r = by_key.get(v.key)
                    val = (
                        r.value
                        if (
                            r is not None
                            and r.code == 0
                            and r.value is not None
                            and v.key in merged
                            and _same_val(merged[v.key].value, v.value)
                        )
                        else v.value
                    )
                    out.append(PropValue(key=v.key, value=val,
                                         code=r.code if r is not None else ROUTER_ERROR,
                                         source=r.source if r is not None else None))
                f.set_result(out)
        except BaseException as e:
            waiters_all = b.items if not b.extra_waiters else (*b.items, *b.extra_waiters)
            for _, f in waiters_all:
                if not f.done():
                    if isinstance(e, asyncio.CancelledError):
                        f.cancel()
                    else:
                        f.set_exception(e)
            if not isinstance(e, Exception):
                raise
        finally:
            b.inflight_sent = None
            # reads started before this write must not be shared afterwards
            rks = self._reads_by_did.pop(b.did, None)
            if rks:
                for rk in rks:
                    self._reads.pop(rk, None)
            if self._last_batch.get(b.did) is b:
                del self._last_batch[b.did]
            if not b.done.done():
                b.done.set_result(None)

    async def _route_write(
        self,
        did: str,
        send: list[PropValue],
        *,
        cuts: list[tuple[Transport, float]],
    ) -> tuple[dict[PropKey, PropValue], list[tuple[Transport, list[PropValue], list[PropValue]]]]:
        cands_t, _, snames_t = self._get_order_cached(did, "write")
        if not cands_t:
            raise NoRoute(f"set_props {did}: no transport can reach it")
        cands: Sequence[Transport] = cands_t
        use_snames = True
        if len(cands_t) > 1 and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands_t if self.name_of(t) not in gs]
                if kept:
                    cands = kept
                    use_snames = False
        n_cands = len(cands)
        qi = 0
        pending: list[PropValue] = send
        landed: dict[PropKey, PropValue] = {}
        failed_pvs: dict[PropKey, PropValue] | None = None
        landed_batches: list[tuple[Transport, list[PropValue], list[PropValue]]] = []
        errors: list[tuple[Transport, BaseException]] | None = None
        skipped = 0

        while qi < n_cands and pending:
            idx_used = qi
            t = cands[qi]
            qi += 1
            sn_t = snames_t[idx_used] if use_snames else self.stats_name(t)
            ok_acq, d_probe, t_probe = self._acquire_path(t, did, sn_t)
            if not ok_acq:
                skipped += 1
                self._bump(t, did, "skipped_open", op="write")
                continue
            batch = list(pending) if pending is send else pending
            attempt_pvs: dict[PropKey, PropValue] | None = None

            async def _attempt_write(tr: Transport, *, _batch: list[PropValue] = batch) -> list[PropValue]:
                nonlocal attempt_pvs
                raw_res = await tr.set_props(_batch)
                raw = raw_res if isinstance(raw_res, list) else list(raw_res)
                if len(_batch) == 1 and len(raw) == 1 and raw[0].key == _batch[0].key:
                    v = _batch[0]
                    pv = raw[0]
                    if is_write_ok(pv.code):
                        return raw
                    attempt_pvs = {
                        v.key: PropValue(
                            key=v.key,
                            value=pv.value if pv.value is not None else v.value,
                            code=pv.code,
                            source=pv.source or tr.kind,
                        )
                    }
                    codes = [pv.code]
                else:
                    by_k = {pv.key: pv for pv in raw}
                    ok_n = 0
                    codes = []
                    for v in _batch:
                        pv = by_k.get(v.key)
                        if pv is not None:
                            if is_write_ok(pv.code):
                                ok_n += 1
                            else:
                                codes.append(pv.code)
                    if ok_n > 0:
                        return raw
                    attempt_pvs = {}
                    for v in _batch:
                        pv = by_k.get(v.key)
                        if pv is not None:
                            attempt_pvs[v.key] = PropValue(
                                key=v.key,
                                value=pv.value if pv.value is not None else v.value,
                                code=pv.code,
                                source=pv.source or tr.kind,
                            )
                if codes and all(c in _UNSUPPORTED_CODES for c in codes):
                    raise NotSupported(f"{self.name_of(tr)}: write unsupported ({codes[0]})")
                # Only the cloud: its "offline" is about the device. A hub or LAN path that
                # reports it may itself be the broken leg, so those still count as failures.
                if is_cloud(tr.kind) and codes and all(c in DEVICE_OFFLINE_CODES for c in codes):
                    raise DeviceOffline(
                        f"{self.name_of(tr)}: device offline ({codes[0]})",
                        code=codes[0],
                    )
                bad_code = codes[0] if codes else ROUTER_ERROR
                raise TransportError(f"{self.name_of(tr)}: write failed (code {bad_code})")

            try:
                has_next = qi < n_cands and self._has_usable_next(
                    did, cands, qi, snames_t if use_snames else None
                )
                to, th = self._timeout_and_th(t, did, "write", has_next, sn_t)
                res = await self._attempt(
                    t, did, _attempt_write, "write", to,
                    _sname=sn_t, _th=th, _is_probe=d_probe, _t_probe=t_probe,
                )
            except asyncio.CancelledError:
                self._bump(t, did, "cancelled", op="write")
                raise
            except NotSupported:
                if attempt_pvs:
                    if failed_pvs is None:
                        failed_pvs = {}
                    for v in batch:
                        if v.key in attempt_pvs:
                            failed_pvs[v.key] = attempt_pvs[v.key]
                continue
            except Exception as exc:
                if errors is None:
                    errors = []
                errors.append((t, exc))
                _LOG.debug("set_props %s via %s failed: %s", did, self.name_of(t), type(exc).__name__)
                if attempt_pvs:
                    if failed_pvs is None:
                        failed_pvs = {}
                    for v in batch:
                        if v.key in attempt_pvs and v.key not in failed_pvs:
                            failed_pvs[v.key] = attempt_pvs[v.key]
                if _is_timeout(exc):
                    cuts.append((t, self._clock()))
                continue

            if len(batch) == 1 and len(res) == 1 and res[0].key == batch[0].key:
                v = batch[0]
                pv = res[0]
                norm = PropValue(
                    key=v.key,
                    value=pv.value if pv.value is not None else v.value,
                    code=pv.code,
                    source=pv.source or t.kind,
                )
                landed[v.key] = norm
                landed_batches.append((t, [v], [norm]))
                pending = []
                continue
            by_k = {pv.key: pv for pv in res}
            t_send: list[PropValue] = []
            t_res: list[PropValue] = []
            next_pending: list[PropValue] = []
            for v in batch:
                pv = by_k.get(v.key)
                if pv is not None and is_write_ok(pv.code):
                    norm = PropValue(key=v.key, value=pv.value if pv.value is not None else v.value,
                                     code=pv.code, source=pv.source or t.kind)
                    landed[v.key] = norm
                    t_send.append(v)
                    t_res.append(norm)
                else:
                    if failed_pvs is None:
                        failed_pvs = {}
                    failed_pvs[v.key] = PropValue(
                        key=v.key,
                        value=v.value,
                        code=pv.code if pv is not None else ROUTER_ERROR,
                        source=(pv.source if pv is not None and pv.source else t.kind),
                    )
                    next_pending.append(v)
            if t_res:
                landed_batches.append((t, t_send, t_res))
            pending = next_pending

        if pending:
            if not landed:
                if not failed_pvs or errors:
                    self._route_failed("set_props", did, errors or [], skipped)
                # Every path returned an explicit per-prop rejection (e.g. -4003) without transport errors.
                return {v.key: failed_pvs[v.key] for v in send}, []
            for v in pending:
                landed[v.key] = (failed_pvs.get(v.key) if failed_pvs is not None else None) or PropValue(
                    key=v.key, value=v.value, code=ROUTER_ERROR
                )
        return landed, landed_batches

    async def _wait_writes(self, did: str) -> None:
        b = self._open_batch.get(did)
        if b is not None:
            self._kick(b)
        last = self._last_batch.get(did)
        if last is not None and not last.done.done():
            await asyncio.shield(last.done)

    # ------------------------------------------------------------ ordering guard
    def _guard_landed(self, did: str, send: list[PropValue], res: list[PropValue],
                      t: Transport, cuts: list[tuple[Transport, float]], sent_at: float) -> None:
        """Bookkeeping after a write for ``did`` (routed at ``sent_at``) landed on ``t``."""
        now = self._clock()
        ok = {pv.key for pv in res if is_write_ok(pv.code)}
        gs = self._guards.get(did)
        if gs:
            for g in gs.values():
                if now > g.until:
                    continue
                for v in send:
                    if v.key in g.cut and v.key in ok:
                        g.newest[v.key] = (v.value, sent_at)   # reports from here count
        for ct, ts in cuts:
            if ct is t:
                continue
            name = self.name_of(ct)
            until = ts + (self.config.timeout_for(ct.kind) or _NO_CAP_HOLD)
            gs = self._guards.setdefault(did, {})
            g = gs.get(name)
            if g is None:
                g = gs[name] = _WriteGuard(did=did, path=name, until=until,
                                           cut={v.key: v.value for v in send})
                self._bump_did(did)
            else:
                g.until = max(g.until, until)
                g.cut.update({v.key: v.value for v in send})
                for v in send:
                    g.newest.pop(v.key, None)
            if g.handle is not None:
                g.handle.cancel()
            g.handle = asyncio.get_running_loop().call_later(
                max(0.0, g.until - self._clock()), self._end_guard, g)

    def _guard_seen(self, pv: PropValue, *, seen_at: float | None = None) -> None:
        gs = self._guards.get(pv.key.did)
        if not gs:
            return
        now = self._clock() if seen_at is None else seen_at
        for g in gs.values():
            if pv.key in g.cut:
                g.seen[pv.key] = (pv.value, now)

    def _end_guard(self, g: _WriteGuard) -> None:
        """Lift the guard; re-send the newest values the cut write could have clobbered."""
        gs = self._guards.get(g.did)
        if gs is None or gs.get(g.path) is not g:
            return
        del gs[g.path]
        if not gs:
            del self._guards[g.did]
        self._bump_did(g.did)
        if g.handle is not None:
            g.handle.cancel()
            g.handle = None
        resend: list[PropValue] = []
        for k, (val, ts) in g.newest.items():
            old = g.cut.get(k)
            if _same_val(val, old):
                continue                     # a late landing writes the same value
            seen = g.seen.get(k)
            if seen is not None and seen[1] >= ts and not _same_val(seen[0], old):
                continue                     # device already shows newest, or a physical change
            resend.append(PropValue(key=k, value=val))
        if not resend:
            return
        self.resent_writes += 1
        _LOG.debug("re-sending %d value(s) to %s after a cut write on %s", len(resend), g.did, g.path)
        fut = self._enqueue_write(g.did, resend, force=True)
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())

    # ------------------------------------------------------------ actions
    async def call_action(self, call: ActionCall) -> dict:
        if call.did in self._open_batch or call.did in self._last_batch:
            await self._wait_writes(call.did)

        async def _call(tr: Transport) -> dict:
            try:
                res = await tr.call_action(call)
            except (NotSupported, AmbiguousTransportError):
                raise
            except TimeoutError as exc:
                raise AmbiguousTransportError(f"{self.name_of(tr)}: action timed out") from exc
            except TransportError as exc:
                code = getattr(exc, "code", None)
                if isinstance(code, int) and not isinstance(code, bool):
                    if code in _ACTION_UNSUPPORTED_CODES:
                        raise NotSupported(f"{self.name_of(tr)}: action unsupported ({code})") from exc
                    if code in _AMBIGUOUS_ACTION_CODES:
                        raise AmbiguousTransportError(
                            f"{self.name_of(tr)}: action ambiguous ({code})"
                        ) from exc
                raise
            if not isinstance(res, dict):
                raise TransportError(f"{self.name_of(tr)}: invalid action reply")
            code = _action_error_code(res)
            if code is not None:
                if code in _ACTION_UNSUPPORTED_CODES:
                    raise NotSupported(f"{self.name_of(tr)}: action unsupported ({code})")
                if code in _AMBIGUOUS_ACTION_CODES:
                    raise AmbiguousTransportError(f"{self.name_of(tr)}: action ambiguous ({code})")
                raise TransportError(f"{self.name_of(tr)}: action failed (code {code})")
            return res

        res, _ = await self._route(
            call.did, "call_action", _call, timeout_failover=False)
        return res

    # ------------------------------------------------------------ push signals
    def _matches_origin(self, t: Transport, origin: Any) -> bool:
        if t is origin:
            return True
        if getattr(t, "bridge", None) is origin or getattr(t, "_bridge", None) is origin:
            return True
        if isinstance(origin, str) and origin:
            iid = getattr(getattr(t, "health", None), "instance_id", "")
            if iid and iid == origin:
                return True
            if self.name_of(t) == origin:
                return True
        return False

    def _on_availability(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        for t in self._by_kind.get(source, ()):
            if origin is not None and not self._matches_origin(t, origin):
                continue
            sn = self.stats_name(t)
            base_n = self._names[id(t)]
            if online:
                tbr = self._transport_breakers.get(sn)
                if tbr is not None:
                    tbr.record_success()
                recovered_any = False
                for k in list(self._breakers_by_did.get(did, ())):
                    bn = k[0]
                    if bn == base_n or bn.startswith(base_n + "@"):
                        br = self._breakers.get(k)
                        if br is None:
                            continue
                        if br.state is not BreakerState.CLOSED:
                            recovered_any = True
                        br.record_success()
                if recovered_any:
                    self._clear_demotion(t, did)
                    self._bump_did(did)
            else:
                self._breaker(t, did, sn).force_open()
                self._bump_did(did)

    def _seen_push(self, kind: Any, did: Any, *, origin: Any = None) -> float | None:
        if (type(kind) is not TransportKind and not isinstance(kind, TransportKind)) or type(did) is not str:
            return None
        ts_of_kind = self._by_kind.get(kind, ())
        matched_names: list[str] | None = None
        extra_name: str | None = None
        if len(ts_of_kind) == 1:
            t = ts_of_kind[0]
            reaches = self._reaches(t, did)
            if reaches:
                push_for = self._is_push_for(t, did)
                if not push_for:
                    return None
                if origin is None or self._matches_origin(t, origin):
                    extra_name = self._names[id(t)]
            else:
                if not self._is_push(t):
                    return None
                if origin is None or self._matches_origin(t, origin):
                    extra_name = self._names[id(t)]
        elif ts_of_kind:
            found_reach = False
            push_reach = False
            push_any = False
            matched_list: list[str] = []
            fallback_list: list[str] = []
            for t in ts_of_kind:
                reaches = self._reaches(t, did)
                if reaches:
                    found_reach = True
                    push_for = self._is_push_for(t, did)
                    if push_for:
                        push_reach = True
                else:
                    push_for = False
                is_p = push_for if reaches else self._is_push(t)
                if is_p:
                    push_any = True
                if origin is not None:
                    if self._matches_origin(t, origin):
                        matched_list.append(self._names[id(t)])
                elif reaches and push_for:
                    matched_list.append(self._names[id(t)])
                elif is_p:
                    fallback_list.append(self._names[id(t)])
            if found_reach:
                if not push_reach:
                    return None
            elif not push_any:
                return None
            matched_names = matched_list or fallback_list

        now = self._clock()
        fresh_s = self.config.push_fresh_s
        push = self._push
        k = (kind, did)
        prev = push.get(k)
        push[k] = (now, (prev[1] if prev else 0) + 1)
        bumped = prev is None or now - prev[0] > fresh_s
        if extra_name is not None:
            k2 = (extra_name, did)
            prev2 = push.get(k2)
            push[k2] = (now, (prev2[1] if prev2 else 0) + 1)
            if prev2 is None or now - prev2[0] > fresh_s:
                bumped = True
        elif matched_names:
            for key_src in matched_names:
                k2 = (key_src, did)
                prev2 = push.get(k2)
                push[k2] = (now, (prev2[1] if prev2 else 0) + 1)
                if prev2 is None or now - prev2[0] > fresh_s:
                    bumped = True
        if bumped:
            self._bump_did(did)
        rks = self._reads_by_did.pop(did, None)
        if rks:
            for rk in rks:
                self._reads.pop(rk, None)
        self._touch_did(did)
        if len(push) > 65536:          # bound memory: drop the oldest half
            for key, _ in sorted(push.items(), key=lambda kv: kv[1][0])[:32768]:
                del push[key]
        return now

    def _note_confirmed(self, key: PropKey, value: Any, source: TransportKind | None) -> None:
        now = self._clock()
        confirmed = self._confirmed
        confirmed[key] = (value, now, source)
        if len(confirmed) > 65536:
            win = self.config.write_noop_window
            if win > 0:
                cut = now - win
                for k in [k for k, v in confirmed.items() if v[1] < cut]:
                    del confirmed[k]
            if len(confirmed) > 65536:
                drop_n = len(confirmed) // 2
                for k, _ in sorted(confirmed.items(), key=lambda kv: kv[1][1])[:drop_n]:
                    del confirmed[k]

    def _on_prop(self, pv: Any) -> None:
        if type(pv) is PropValue or isinstance(pv, PropValue):
            src = pv.source
            origin = getattr(pv, "origin", None)
            pushed_at = self._seen_push(src, pv.key.did, origin=origin) if src is not None else None
            if pv.code == 0:
                if self._guards:
                    self._guard_seen(pv)
                if self.config.write_noop_window > 0 and pushed_at is not None:
                    self._note_confirmed(pv.key, pv.value, src)

    def _on_event(self, ev: Any) -> None:
        if not isinstance(ev, Event):
            return
        now = self._seen_push(ev.source, ev.did, origin=getattr(ev, "origin", None))
        if now is None:
            return
        # lateness of this path against the first path that delivered the same event
        key = (ev.did, ev.siid, ev.eiid)
        rec = self._recent_events.get(key)
        late = 0.0
        if rec is not None and now - rec[0] <= self.config.event_dup_window:
            if ev.source in rec[1]:
                rec = None                   # same path again: a new event
            else:
                rec[1].add(ev.source)
                late = (now - rec[0]) * 1000.0
        else:
            rec = None
        if rec is None:
            self._recent_events[key] = (now, {ev.source})
            if len(self._recent_events) > 4096:
                cut = now - self.config.event_dup_window
                for k2 in [k2 for k2, v in self._recent_events.items() if v[0] < cut]:
                    del self._recent_events[k2]
                if len(self._recent_events) > 4096:
                    drop_n = len(self._recent_events) // 2
                    for k2, _ in sorted(self._recent_events.items(), key=lambda kv: kv[1][0])[:drop_n]:
                        del self._recent_events[k2]
        s = self._ostats(ev.source.value, ev.did, "event")
        s.ok += 1
        s.add_latency(late)

    # ------------------------------------------------------------ web panel
    def path_summary(self, t: Transport, did: str, name: str | None = None) -> tuple[float | None, bool]:
        """Fast ``(p50_ms, is_circuit_open)`` lookup for one transport on ``did`` without building
        full per-op snapshots."""
        sname = name if name else self.stats_name(t)
        ps = self._path_stats.get((sname, did))
        br = self._breakers.get((sname, did))
        tbr = self._transport_breakers.get(sname)
        is_open = (br is not None and br.state is BreakerState.OPEN) or (
            tbr is not None and tbr.state is BreakerState.OPEN
        )
        return (ps.p50() if ps is not None else None), is_open

    def _event_sources(self, did: str, now: float) -> list[dict[str, Any]]:
        if not self._push:
            return []
        fresh_s = self.config.push_fresh_s
        sources = []
        for k in _ALL_KINDS:
            hit = self._push.get((k, did))
            if hit is None:
                continue
            ts, n = hit
            es = self._op_stats.get((k.value, did, "event"))
            sources.append({
                "name": k.value, "kind": k.value, "local": not is_cloud(k), "pushes": n,
                "events": es.ok if es else 0,
                "late_p50_ms": _r(es.p50()) if es else None,
                "late_p95_ms": _r(es.p95()) if es else None,
                "last_age_s": round(now - ts, 1),
                "fresh": now - ts <= fresh_s,
            })
        if len(sources) > 1:
            sources.sort(key=lambda r: (not r["fresh"], r["late_p50_ms"] if r["late_p50_ms"] is not None
                                        else 1e18, r["last_age_s"]))
        return sources

    def _snapshot_one(self, did: str, custom_explain: bool) -> dict[str, Any]:
        if custom_explain:
            cands = self.candidates(did)
            best = cands[0] if cands else None
            sname_b = self.stats_name(best) if best else None
            ps = self._path_stats.get((sname_b, did)) if sname_b else None
            br = self._breakers.get((sname_b, did)) if sname_b else None
            p50_val = ps.p50() if ps is not None else None
            if p50_val is None and best is not None:
                p50_val = self._transport_rtt(best)
            row = {
                "path": self.name_of(best) if best else None,
                "kind": best.kind.value if best else None,
                "channel": self.channel_of(best) if best else None,
                "p50_ms": p50_val,
                "p95_ms": ps.p95() if ps else None,
                "circuit": (br.state.value if br else BreakerState.CLOSED.value) if best else None,
                "fallbacks": [self.name_of(t) for t in cands[1:]],
                "pinned": self._pins.get(did),
            }
            ex = self.explain(did)
            row["badge"] = ex["badge"]
            row["reason"] = ex["reason"]
            return row

        reach_meta = self._compute_reach_meta(did)
        meta_by_tid = {m[1]: m for m in reach_meta}
        read_why: dict[int, list[str]] = defaultdict(list)
        read_order = self._order(did, "read", read_why, _reach_meta=reach_meta)
        best = read_order[0][0] if read_order else None
        if best is not None:
            _, _tid_b, best_name, _cloud_b, _kind_b, best_ch, best_sname, _st_b, _sb_b = meta_by_tid[id(best)]
            ps = self._path_stats.get((best_sname, did))
            br = self._breakers.get((best_sname, did))
            p50_val = ps.p50() if ps is not None else None
            if p50_val is None:
                p50_val = self._transport_rtt(best)
            row = {
                "path": best_name,
                "kind": best.kind.value,
                "channel": best_ch,
                "p50_ms": p50_val,
                "p95_ms": ps.p95() if ps is not None else None,
                "circuit": br.state.value if br is not None else BreakerState.CLOSED.value,
                "fallbacks": [meta_by_tid[id(t)][2] for t, _ in read_order[1:]],
                "pinned": self._pins.get(did),
            }
        else:
            best_name = None
            row = {
                "path": None,
                "kind": None,
                "channel": None,
                "p50_ms": None,
                "p95_ms": None,
                "circuit": None,
                "fallbacks": [],
                "pinned": self._pins.get(did),
            }
        if read_order:
            write_why: dict[int, list[str]] = defaultdict(list)
            write_order = self._order(did, "write", write_why, _reach_meta=reach_meta)
            if write_order:
                op_used, chosen_order, chosen_why = "write", write_order, write_why
            else:
                op_used, chosen_order, chosen_why = "read", read_order, read_why
            t0, _ = chosen_order[0]
            _, tid0, t0_name, t0_cloud, t0_kind, _ch0, t0_sname, _st0, _sb0 = meta_by_tid[id(t0)]
            codes0 = list(chosen_why[tid0])
            p50_0, src0 = self._latency_src(t0, did, "p50", op_used, t0_sname)
            if not codes0:
                codes0.append("priority")
            if src0 == "none":
                codes0.append("unmeasured")
            if (
                op_used == "write"
                and best_name == t0_name
                and "push_fresh" in read_why[id(best)]
            ):
                codes0.append("push_fresh")
            main_local = not t0_cloud
            rmain = {
                "name": t0_name,
                "kind": t0_kind.value,
                "local": main_local,
                "why": codes0,
                "p50_ms": _r(p50_0),
            }
            if main_local:
                rest_paths: list[dict[str, Any]] = []
            else:
                rest_paths = [
                    {
                        "name": meta_by_tid[id(tr)][2],
                        "local": not meta_by_tid[id(tr)][3],
                        "why": chosen_why[id(tr)],
                    }
                    for tr, _ in chosen_order[1:]
                ]
            row["badge"] = "local" if main_local else "cloud"
            row["reason"] = _reason(op_used, rmain, {op_used: {"paths": [rmain, *rest_paths]}})
            return row

        sources = self._event_sources(did, self._clock())
        if sources:
            s0 = sources[0]
            row["badge"] = "local" if s0["local"] else "cloud"
            row["reason"] = _reason("event", s0, {"event": {"sources": sources}})
        else:
            row["badge"] = None
            row["reason"] = _reason("no_path", None, None)
        return row

    def snapshot(self, dids: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
        """Per device: the path the router would use now and its latency.

        ``dids`` defaults to every device the router has routed so far.
        ``{did: {"path": name | None, "kind": str | None, "p50_ms", "p95_ms",
        "circuit": "closed"|"open"|"half_open"|None, "fallbacks": [names],
        "pinned": name | None, "badge": "local"|"cloud"|None, "reason": {...}}}``
        (``badge`` / ``reason`` as in ``explain``). Pinned devices are always included.
        Sync and I/O-free, safe to call from a web handler.
        """
        if dids is None:
            seen: dict[str, None] = {}
            for _, d in self._path_stats:
                seen.setdefault(d, None)
            for _, d in self._breakers:
                seen.setdefault(d, None)
            for d in self._pins:
                seen.setdefault(d, None)
            dids = seen
        custom_explain = "explain" in self.__dict__ or type(self).explain is not TransportRouter.explain
        prev_memo = self._stall_memo
        self._stall_memo = {}
        try:
            return {did: self._snapshot_one(did, custom_explain) for did in dids}
        finally:
            self._stall_memo = prev_memo

    # ------------------------------------------------------------ explain
    def explain(self, did: str) -> dict[str, Any]:
        """Why the router picks what it picks for ``did``, per operation. For the panel badge.

        Returns::

            {"did", "pinned", "badge": "local" | "cloud" | None,
             "path", "kind",            # first path for writes (control), else read, else push
             "reason": {"code", "text_en", "text_zh"},
             "ops": {"read" | "write" | "action": {"order": [name], "paths": [row]},
                     "event": {"order": [name], "sources": [source row]}}}

        A path row has ``name kind local rank circuit why p50_ms p95_ms latency_from
        samples fail_rate timeout_s timeout_from hedge_s push``. ``why`` codes: ``pinned``,
        ``push_fresh``, ``faster`` (moved ahead by the 2x rule), ``demoted_failures``,
        ``stalled`` (attempt pending past its adaptive timeout), ``write_guard`` (writes skip
        it after a cut write), ``circuit_open``, ``priority`` (kept its place), ``unmeasured``. A source row has
        ``name kind local events late_p50_ms late_p95_ms last_age_s``. Sync, I/O-free.
        """
        c = self.config
        now = self._clock()
        reach_meta = self._compute_reach_meta(did)
        meta_by_tid = {m[1]: m for m in reach_meta}
        ops: dict[str, Any] = {}
        for op in ("read", "write", "action"):
            why: dict[int, list[str]] = defaultdict(list)
            order = self._order(did, op, why, _reach_meta=reach_meta)
            rows = []
            for rank, (t, st) in enumerate(order):
                _, tid, tname, cloud, kind, ch, sname, _st, _sb = meta_by_tid[id(t)]
                codes = why[tid]
                p50, src = self._latency_src(t, did, "p50", op, sname)
                if not codes:
                    codes.append("priority")
                if src == "none":
                    codes.append("unmeasured")
                has_next = rank + 1 < len(order) and order[rank + 1][1] is not BreakerState.OPEN
                to, to_src = self._timeout_src(t, did, op, has_next, sname)
                hedge = (self._hedge_delay(t, did, op, _sname=sname)
                         if op == "read" and c.hedge_reads and has_next
                         and self._may_hedge(order[rank + 1][0], did) and self._has_tail(t, did, _sname=sname)
                         else None)
                fr = self._fail_rate(t, did, op, sname)
                ps = self._op_stats.get((sname, did, op))
                rows.append({
                    "name": tname, "kind": kind.value, "channel": ch,
                    "local": not cloud,
                    "rank": rank, "circuit": st.value, "why": list(codes),
                    "p50_ms": _r(p50), "p95_ms": _r(self._latency(t, did, "p95", op, sname)),
                    "latency_from": src, "samples": ps.samples if ps else 0,
                    "fail_rate": None if fr is None else round(fr, 3),
                    "timeout_s": None if to is None else round(to, 3), "timeout_from": to_src,
                    "hedge_s": None if hedge is None else round(hedge, 4),
                    "push": self._push_fresh(t, did, tname) if op == "read" else self._is_push_for(t, did),
                })
            ops[op] = {"order": [r["name"] for r in rows], "paths": rows}
        sources = self._event_sources(did, now)
        ops["event"] = {"order": [r["name"] for r in sources], "sources": sources}

        main, op_used = None, None
        for op in ("write", "read"):
            if ops[op]["paths"]:
                main, op_used = ops[op]["paths"][0], op
                break
        if main is None and sources:
            main, op_used = sources[0], "event"
        out: dict[str, Any] = {"did": did, "pinned": self._pins.get(did), "ops": ops,
                               "badge": None, "path": None, "kind": None,
                               "reason": _reason("no_path", None, None)}
        if main is not None:
            rmain = main
            rd = ops["read"]["paths"]
            if op_used == "write" and rd and rd[0]["name"] == main["name"] and "push_fresh" in rd[0]["why"]:
                # same path serves state by push: say so (writes never rank by push)
                rmain = {**main, "why": [*main["why"], "push_fresh"]}
            out.update(badge="local" if main["local"] else "cloud", path=main["name"], kind=main["kind"],
                       reason=_reason(op_used, rmain, ops))
        return out

    # ------------------------------------------------------------ metrics
    def export_latency_seeds(
        self,
        max_devices: int = 1024,
        *,
        include_ops: bool = False,
        include_saved_at: bool = False,
    ) -> dict[str, Any]:
        """Export per-device, per-path p50 latency seeds (ms) for warm-start persistence.

        When ``include_ops`` is True, exports per-op maps ``{sname: {op: ms}}``;
        when ``include_saved_at`` is True, wraps the result with ``{"saved_at": ..., "seeds": ...}``.
        """
        if max_devices <= 0:
            return {}
        if include_ops:
            by_did_ops: dict[str, dict[str, dict[str, float]]] = {}
            for (sname, did, op), ps in self._op_stats.items():
                if not did or not sname or op not in _ORDER_OPS or ps.samples < 1:
                    continue
                p50 = ps.p50()
                if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                    continue
                by_did_ops.setdefault(did, {}).setdefault(sname, {})[op] = max(0.01, round(float(p50), 2))
            for (sname, did), ps in self._path_stats.items():
                if not did or not sname or ps.samples < 1:
                    continue
                if sname in by_did_ops.get(did, {}):
                    continue
                p50 = ps.p50()
                if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                    continue
                by_did_ops.setdefault(did, {}).setdefault(sname, {})["read"] = max(0.01, round(float(p50), 2))
            if not by_did_ops:
                return {}
            out_ops: dict[str, dict[str, dict[str, float]]] = {}
            for did in reversed(self._tracked_dids):
                paths = by_did_ops.pop(did, None)
                if paths:
                    out_ops[did] = paths
                    if len(out_ops) >= max_devices:
                        break
            if len(out_ops) < max_devices:
                for did, paths in reversed(list(by_did_ops.items())):
                    out_ops[did] = paths
                    if len(out_ops) >= max_devices:
                        break
            return {"saved_at": time.time(), "seeds": out_ops} if include_saved_at else out_ops

        by_did: dict[str, dict[str, float]] = {}
        for (sname, did), ps in self._path_stats.items():
            if not did or not sname or ps.samples < 1:
                continue
            p50 = ps.p50()
            if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                continue
            by_did.setdefault(did, {})[sname] = max(0.01, round(float(p50), 2))
        if not by_did:
            return {}
        out: dict[str, dict[str, float]] = {}
        for did in reversed(self._tracked_dids):
            paths = by_did.pop(did, None)
            if paths:
                out[did] = paths
                if len(out) >= max_devices:
                    return {"saved_at": time.time(), "seeds": out} if include_saved_at else out
        for did, paths in reversed(list(by_did.items())):
            out[did] = paths
            if len(out) >= max_devices:
                break
        return {"saved_at": time.time(), "seeds": out} if include_saved_at else out

    @staticmethod
    def _seed_expired(saved_at: Any, max_age_s: float | None, now_wall: float) -> bool:
        if max_age_s is None or max_age_s <= 0 or saved_at is None:
            return False
        if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
            return False
        ts = float(saved_at)
        return not math.isfinite(ts) or (now_wall - ts) > max_age_s

    def seed_latencies(
        self,
        seeds: Mapping[str, Any],
        *,
        max_age_s: float | None = 86400.0 * 7,
    ) -> int:
        """Warm-seed per-device / per-op latency windows without inflating ``ok`` counters."""
        if not isinstance(seeds, Mapping):
            return 0
        now_wall = time.time()
        if "seeds" in seeds and isinstance(seeds.get("seeds"), Mapping):
            if self._seed_expired(seeds.get("saved_at"), max_age_s, now_wall):
                return 0
            seeds = seeds["seeds"]
        max_dids = self.config.max_tracked_devices if self.config.max_tracked_devices > 0 else 8192
        n_samples = max(1, min(int(self.config.min_samples), 3))
        seeded_pairs = 0
        seeded_dids = 0
        for did, by_path in seeds.items():
            if seeded_dids >= max_dids:
                break
            if not isinstance(did, str) or not did or not isinstance(by_path, Mapping):
                continue
            if self._seed_expired(by_path.get("saved_at"), max_age_s, now_wall):
                continue
            did_seeded = False
            for sname, ms_val in by_path.items():
                if not isinstance(sname, str) or not sname or sname == "saved_at":
                    continue
                if isinstance(ms_val, Mapping):
                    if self._seed_expired(ms_val.get("saved_at"), max_age_s, now_wall):
                        continue
                    op_map = ms_val.get("ops") if isinstance(ms_val.get("ops"), Mapping) else ms_val
                    path_seeded = False
                    for op_name, op_ms in op_map.items():
                        if op_name not in _ORDER_OPS:
                            continue
                        if isinstance(op_ms, bool) or not isinstance(op_ms, (int, float)):
                            continue
                        ms = float(op_ms)
                        if not math.isfinite(ms) or ms <= 0.0 or ms > 5000.0:
                            continue
                        cur_op = self._op_stats.get((sname, did, op_name))
                        if cur_op is not None and cur_op.samples > 0:
                            continue
                        ops = self._ostats(sname, did, op_name)
                        for _ in range(n_samples):
                            ops.add_latency(ms)
                        if op_name == "read":
                            cur = self._path_stats.get((sname, did))
                            if cur is None or cur.samples == 0:
                                ps = self._stats(sname, did)
                                for _ in range(n_samples):
                                    ps.add_latency(ms)
                        seeded_pairs += 1
                        path_seeded = True
                        did_seeded = True
                    if not path_seeded:
                        continue
                    continue
                if isinstance(ms_val, bool) or not isinstance(ms_val, (int, float)):
                    continue
                ms = float(ms_val)
                if not math.isfinite(ms) or ms <= 0.0 or ms > 5000.0:
                    continue
                cur = self._path_stats.get((sname, did))
                if cur is not None and cur.samples > 0:
                    continue
                cur_op = self._op_stats.get((sname, did, "read"))
                if cur_op is not None and cur_op.samples > 0:
                    continue
                ps = self._stats(sname, did)
                ops = self._ostats(sname, did, "read")
                for _ in range(n_samples):
                    ps.add_latency(ms)
                    ops.add_latency(ms)
                seeded_pairs += 1
                did_seeded = True
            if did_seeded:
                seeded_dids += 1
        return seeded_pairs

    def metrics(self, did: str | None = None) -> dict[str, Any]:
        """Per-path counters and p50/p95 latency (ms).

        Without ``did``: aggregated per transport path name. With ``did``: that
        device's paths, including circuit state and ``ops`` (per operation counters,
        latency and recent ``fail_rate``). A multi-channel path (see ``stats_name``) shows
        its current channel's numbers, ``channel``, and every channel it has used under
        ``channels`` (same shape, keyed by channel).
        """
        c = self.config
        if did is None:
            open_by_name: dict[str, int] = defaultdict(int)
            for (bn, _), b in self._breakers.items():
                if b.state is not BreakerState.CLOSED:
                    open_by_name[bn.partition("@")[0]] += 1
            chans_by_name: dict[str, dict[str, Any]] = defaultdict(dict)
            for k, v in self._name_stats.items():
                if "@" in k:
                    base_n, _, ch = k.partition("@")
                    chans_by_name[base_n][ch] = v.snapshot()
            out: dict[str, Any] = {}
            for t in self._transports:
                n = self.name_of(t)
                s = self._name_stats.get(self.stats_name(t))
                snap = s.snapshot() if s is not None else dict(_ZERO_PATH_SNAPSHOT)
                snap["open_circuits"] = open_by_name.get(n, 0)
                chans = chans_by_name.get(n, {})
                if chans or self.channel_of(t) is not None:
                    snap["channel"] = self.channel_of(t)
                    snap["channels"] = chans
                out[n] = snap
            return out
        now = self._clock()
        dev: dict[str, Any] = {}
        for t in self._transports:
            n = self.name_of(t)
            sname = self.stats_name(t)
            b = self._breakers.get((sname, did)) or self._breakers.get((n, did))
            seen_ch = self._multi_channels.get(n)
            chans = sorted(ch for ch in seen_ch if (ch, did) in self._path_stats) if seen_ch else []
            s = self._path_stats.get((sname, did))
            if s is None and b is None and not chans:
                continue

            def one(name: str, s: PathStats | None) -> dict[str, Any]:
                snap = s.snapshot() if s is not None else dict(_ZERO_PATH_SNAPSHOT)
                ops: dict[str, Any] = {}
                for op in OPS:
                    os_ = self._op_stats.get((name, did, op))
                    if os_ is not None:
                        o = os_.snapshot()
                        o["fail_rate"] = os_.fail_rate(now, c.failure_memory, 1)
                        ops[op] = o
                snap["ops"] = ops
                return snap

            snap = one(sname, s)
            snap["circuit"] = (b.state.value if b else BreakerState.CLOSED.value)
            if chans or self.channel_of(t) is not None:
                snap["channel"] = self.channel_of(t)
                snap["channels"] = {k.partition("@")[2]: one(k, self._path_stats.get((k, did))) for k in chans}
            dev[n] = snap
        return dev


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
