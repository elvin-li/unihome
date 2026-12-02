"""TransportRouter: pick the best healthy path per device and per operation, fail over.

Semantics callers can rely on:

* Candidates for a device are the transports whose ``can_reach(did)`` is true,
  ordered by priority (``DEFAULT_PRIORITY`` unless overridden), separately for each
  operation (read / write / action). A lower-priority path is moved ahead only when its
  circuit is closed and its measured latency for that operation is more than
  ``faster_ratio`` (2x) lower. Latency comes from the most specific window with
  ``min_samples``: (path, device, op), (path, op), (path, device), path.
* Reads go first to paths that pushed state for the device within ``push_fresh_s``.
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
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus
from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind, is_write_ok
from unihome.transports.base import AmbiguousTransportError, NotSupported, Transport, TransportError

from .breaker import BreakerState, CircuitBreaker
from .config import RouterConfig, is_cloud
from .metrics import PathStats

_LOG = logging.getLogger(__name__)

T = TypeVar("T")

ROUTER_ERROR = -1  # PropValue.code for a prop the router could not get/set
_NO_CAP_HOLD = 10.0  # guard / stall hold (s) for a path without a timeout cap

#: Operations the router learns separately. ``event`` is observed on the bus, never routed.
OPS = ("read", "write", "action", "event")
_OP_OF = {"get_props": "read", "set_props": "write", "call_action": "action"}


class NoRoute(TransportError):
    """No usable path: nothing can reach the device or every circuit is open."""


class _AttemptTimeout(TransportError):
    pass


@dataclass(eq=False)
class _WriteGuard:
    """Ordering guard for one (device, path) after a write was cut on that path."""
    did: str
    path: str
    until: float                                   # end of the cap window (router clock)
    cut: dict[PropKey, Any]                        # values of the write that was cut
    newest: dict[PropKey, tuple[Any, float]] = field(default_factory=dict)  # landed later
    seen: dict[PropKey, tuple[Any, float]] = field(default_factory=dict)    # push / read
    handle: asyncio.TimerHandle | None = None


@dataclass(eq=False)
class _WriteBatch:
    did: str
    done: asyncio.Future
    prev: _WriteBatch | None = None
    items: list[tuple[list[PropValue], asyncio.Future]] = field(default_factory=list)
    handle: asyncio.TimerHandle | None = None
    task: asyncio.Task | None = None
    closed: bool = False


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
        self._prio: dict[int, int] = {}       # per-instance priority (add_transport(priority=))
        for t in transports:
            self.add_transport(t)
        self._breakers: dict[tuple[str, str], CircuitBreaker] = {}
        self._path_stats: dict[tuple[str, str], PathStats] = {}
        self._name_stats: dict[str, PathStats] = {}
        self._op_stats: dict[tuple[str, str, str], PathStats] = {}    # (name, did, op)
        self._nop_stats: dict[tuple[str, str], PathStats] = {}        # (name, op)
        self._reads: dict[tuple[str, tuple[PropKey, ...]], asyncio.Task] = {}
        self._open_batch: dict[str, _WriteBatch] = {}   # accepting writes
        self._last_batch: dict[str, _WriteBatch] = {}   # tail of the per-did chain
        self._pins: dict[str, str] = {}                 # did -> pinned path name
        self._read_count: dict[str, int] = {}           # did -> routed reads (exploration)
        self._push: dict[tuple[TransportKind, str], tuple[float, int]] = {}  # (kind, did) -> (last, n)
        self._recent_events: dict[tuple[str, int, int], tuple[float, set]] = {}
        self._guards: dict[str, dict[str, _WriteGuard]] = {}         # did -> path -> guard
        # path -> token -> (t0, threshold, did, device was healthy on the path at t0)
        self._inflight: dict[str, dict[int, tuple[float, float, str, bool]]] = {}
        # path -> did -> (time an attempt was cut, device was healthy on the path before it)
        self._stall: dict[str, dict[str, tuple[float, bool]]] = {}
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
    def add_transport(self, t: Transport, *, priority: int | None = None) -> None:
        """Add a path. ``priority`` overrides the kind's priority for this instance only."""
        base = t.kind.value
        n = sum(1 for x in self._transports if x.kind == t.kind)
        self._names[id(t)] = base if n == 0 else f"{base}#{n + 1}"
        self._transports.append(t)
        if priority is not None:
            self._prio[id(t)] = int(priority)

    def set_priority(self, t: Transport, priority: int | None) -> None:
        """Change (or with None, drop) the per-instance priority of a path already added."""
        if priority is None:
            self._prio.pop(id(t), None)
        else:
            self._prio[id(t)] = int(priority)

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
        ch = self.channel_of(t)
        return n if ch is None else f"{n}@{ch}"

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
            self._pins.pop(did, None)
            return None
        name = self.name_of(self._resolve_path(did, which))
        self._pins[did] = name
        return name

    def pinned(self, did: str) -> str | None:
        return self._pins.get(did)

    async def start(self) -> None:
        res = await asyncio.gather(*(t.start() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to start: %s", self.name_of(t), type(r).__name__)

    async def stop(self) -> None:
        # push out pending writes, then stop transports
        for b in list(self._open_batch.values()):
            self._kick(b)
        pending = [b.done for b in self._last_batch.values() if not b.done.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for gs in self._guards.values():
            for g in gs.values():
                if g.handle is not None:
                    g.handle.cancel()
        self._guards.clear()
        self._unsub()
        res = await asyncio.gather(*(t.stop() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to stop: %s", self.name_of(t), type(r).__name__)

    # ------------------------------------------------------------ state helpers
    def _breaker(self, t: Transport, did: str) -> CircuitBreaker:
        k = (self.name_of(t), did)
        b = self._breakers.get(k)
        if b is None:
            c = self.config
            b = CircuitBreaker(c.breaker_failures, c.breaker_cooldown, c.breaker_max_cooldown, self._clock)
            self._breakers[k] = b
        return b

    def _stats(self, name: str | Transport, did: str) -> PathStats:
        k = (name if isinstance(name, str) else self.stats_name(name), did)
        s = self._path_stats.get(k)
        if s is None:
            s = self._path_stats[k] = PathStats(window=self.config.latency_window)
        return s

    def _nstats(self, n: str | Transport) -> PathStats:
        if not isinstance(n, str):
            n = self.stats_name(n)
        s = self._name_stats.get(n)
        if s is None:
            s = self._name_stats[n] = PathStats(window=self.config.latency_window)
        return s

    def _ostats(self, name: str, did: str, op: str) -> PathStats:
        k = (name, did, op)
        s = self._op_stats.get(k)
        if s is None:
            s = self._op_stats[k] = PathStats(window=self.config.latency_window)
        return s

    def _nostats(self, name: str, op: str) -> PathStats:
        k = (name, op)
        s = self._nop_stats.get(k)
        if s is None:
            s = self._nop_stats[k] = PathStats(window=self.config.latency_window)
        return s

    def _all_stats(self, t: Transport, did: str, op: str | None,
                   name: str | None = None) -> tuple[PathStats, ...]:
        n = name or self.stats_name(t)
        if op is None:
            return self._stats(n, did), self._nstats(n)
        return self._stats(n, did), self._nstats(n), self._ostats(n, did, op), self._nostats(n, op)

    def _bump(self, t: Transport, did: str, counter: str, n: int = 1, op: str | None = None) -> None:
        for s in self._all_stats(t, did, op):
            setattr(s, counter, getattr(s, counter) + n)

    def _latency(self, t: Transport, did: str, which: str = "p50", op: str | None = None) -> float | None:
        """Measured latency (ms) of ``t`` for ``did``: the most specific window with enough
        samples wins: (path, device, op), (path, op), (path, device), path, then the
        transport's own RTT estimate (p50 only)."""
        return self._latency_src(t, did, which, op)[0]

    def _latency_src(self, t: Transport, did: str, which: str = "p50",
                     op: str | None = None) -> tuple[float | None, str]:
        ms = self.config.min_samples
        n = self.stats_name(t)
        chain: list[tuple[PathStats | None, str]] = []
        if op is not None:
            chain.append((self._op_stats.get((n, did, op)), "device_op"))
            chain.append((self._nop_stats.get((n, op)), "path_op"))
        chain.append((self._path_stats.get((n, did)), "device"))
        chain.append((self._name_stats.get(n), "path"))
        for ps, src in chain:
            if ps is not None and ps.samples >= ms:
                return getattr(ps, which)(), src
        if which == "p50" and t.health.rtt_ms_ewma is not None:
            return t.health.rtt_ms_ewma, "transport_rtt"
        return None, "none"

    def _fail_rate(self, t: Transport, did: str, op: str) -> float | None:
        ps = self._op_stats.get((self.stats_name(t), did, op))
        if ps is None:
            return None
        c = self.config
        return ps.fail_rate(self._clock(), c.failure_memory, c.demote_min_attempts)

    def _demoted(self, t: Transport, did: str, op: str) -> bool:
        ps = self._op_stats.get((self.stats_name(t), did, op))
        if ps is None or ps.last_fail is None or \
                self._clock() - ps.last_fail > self.config.failure_memory:
            return False                     # cheap common case: no recent failure
        fr = self._fail_rate(t, did, op)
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
    def candidates(self, did: str, op: str = "read") -> list[Transport]:
        """Ordered paths for ``did`` and ``op`` (read / write / action).

        Pinned path first (unless its circuit is open), then working paths by priority
        with the 2x latency rule on the op's own latency, then demoted paths (recent
        failure rate >= ``demote_fail_rate``), then open circuits.
        """
        return [t for t, _ in self._order(did, op, None)]

    def _order(self, did: str, op: str,
               why: dict[int, list[str]] | None) -> list[tuple[Transport, BreakerState]]:
        reach = [t for t in self._transports if self._reaches(t, did)]
        if not reach:
            return []
        if len(reach) == 1 and why is None:
            t = reach[0]
            return [(t, self._breaker(t, did).state)]
        idx = {id(t): i for i, t in enumerate(self._transports)}
        reach.sort(key=lambda t: (self._priority(t), idx[id(t)]))

        sts = {id(t): self._breaker(t, did).state for t in reach}
        pin = self._pins.get(did)
        pinned: list[Transport] = []
        pushy: list[Transport] = []
        usable: list[Transport] = []
        demoted: list[Transport] = []
        stalled: list[Transport] = []
        guarded: list[Transport] = []
        blocked: list[Transport] = []
        guards = self._guards.get(did) if op == "write" else None
        check_stall = bool(self._stall or self._inflight)
        for t in reach:
            st = sts[id(t)]
            if st is BreakerState.OPEN:
                (blocked.insert(0, t) if pin is not None and self.name_of(t) == pin
                 else blocked.append(t))
                if why is not None:
                    why[id(t)].append("circuit_open")
            elif pin is not None and self.name_of(t) == pin:
                pinned.append(t)
                if why is not None:
                    why[id(t)].append("pinned")
            elif op == "read" and self._push_fresh(t, did):
                pushy.append(t)
                if why is not None:
                    why[id(t)].append("push_fresh")
            elif guards and self.name_of(t) in guards:
                guarded.append(t)               # writes skip it (``_route``); shown last
                if why is not None:
                    why[id(t)].append("write_guard")
            elif check_stall and self._stalled(t, did):
                stalled.append(t)
                if why is not None:
                    why[id(t)].append("stalled")
            elif self._demoted(t, did, op):
                demoted.append(t)
                if why is not None:
                    why[id(t)].append("demoted_failures")
            else:
                usable.append(t)

        ordered = pinned + self._by_latency(pushy, did, op, sts, why) \
            + self._by_latency(usable, did, op, sts, why) \
            + self._by_latency(demoted, did, op, sts, why) \
            + self._by_latency(stalled, did, op, sts, why) + guarded
        return [(t, sts[id(t)]) for t in ordered + blocked]

    def _stalled(self, t: Transport, did: str) -> bool:
        """True while ``t`` is stalled for ``did``: an attempt for ``did`` itself is pending
        past its adaptive timeout or was cut there, or that holds for at least
        ``stall_min_devices`` devices that were healthy on ``t`` when their attempt started
        (a hung hub), until ``t`` completes an attempt or the cut is older than its cap.

        One device going quiet on a path that reaches many devices directly (miio LAN)
        therefore never pushes that path back for the others."""
        name = self.name_of(t)
        now = self._clock()
        healthy: set[str] = set()
        marks = self._stall.get(name)
        if marks:
            hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
            for d, (ts, ok) in list(marks.items()):
                if now - ts > hold:
                    del marks[d]
                    continue
                if d == did:
                    return True
                if ok:
                    healthy.add(d)
            if not marks:
                del self._stall[name]
        fl = self._inflight.get(name)
        if fl:
            for t0, th, d, ok in fl.values():
                if now - t0 > th:
                    if d == did:
                        return True
                    if ok:
                        healthy.add(d)
        return len(healthy) >= max(1, self.config.stall_min_devices)

    def _by_latency(self, group: list[Transport], did: str, op: str,
                    sts: dict[int, BreakerState], why: dict[int, list[str]] | None) -> list[Transport]:
        """Priority order; a later path moves ahead only when its circuit is closed and its
        measured latency for ``op`` is more than ``faster_ratio`` lower. A lower-priority
        cloud path never overtakes a healthy local path on latency alone."""
        if len(group) < 2:
            return list(group)
        ratio = self.config.faster_ratio
        lat = {id(t): self._latency(t, did, "p50", op) for t in group}
        ordered: list[Transport] = []
        remaining = list(group)
        while len(remaining) > 1:
            best = remaining[0]
            rb = lat[id(best)]
            for c in remaining[1:]:
                rc = lat[id(c)]
                if (rb is not None and rc is not None and sts[id(c)] is BreakerState.CLOSED
                        and not (is_cloud(c.kind) and not is_cloud(best.kind))
                        and rc * ratio < rb):
                    best, rb = c, rc
            if why is not None and best is not remaining[0]:
                why[id(best)].append("faster")
            ordered.append(best)
            remaining.remove(best)
        return ordered + remaining

    def _push_fresh(self, t: Transport, did: str) -> bool:
        c = self.config
        if not c.prefer_push_reads:
            return False
        seen = self._push.get((t.kind, did))
        if seen is None or self._clock() - seen[0] > c.push_fresh_s:
            return False
        return self._is_push(t)

    def _is_push(self, t: Transport) -> bool:
        try:
            return bool(t.supports_push)
        except Exception:
            return False

    def _is_push_source(self, kind: TransportKind) -> bool:
        """True for a bus source that pushes: a push-capable transport of that kind, or a
        source that is not a router path at all (BLE adapter, cloud push)."""
        same = [t for t in self._transports if t.kind is kind]
        return not same or any(self._is_push(t) for t in same)

    def push_sources(self, did: str) -> list[TransportKind]:
        """Kinds that pushed state or events for ``did`` within ``push_fresh_s``, newest first.
        A poller can skip a device that has one. Sync, I/O-free."""
        now = self._clock()
        fresh = [(ts, k) for (k, d), (ts, _) in self._push.items()
                 if d == did and now - ts <= self.config.push_fresh_s]
        return [k for _, k in sorted(fresh, key=lambda x: -x[0])]

    def _reaches(self, t: Transport, did: str) -> bool:
        try:
            return bool(t.can_reach(did))
        except Exception:
            _LOG.warning("can_reach failed on %s", self.name_of(t), exc_info=True)
            return False

    def _explore(self, did: str, cands: list[Transport]) -> list[Transport]:
        n = self._read_count.get(did, 0) + 1
        self._read_count[did] = n
        if len(self._read_count) > 65536:
            self._read_count.clear()
        if n % self.config.explore_every or self._pins.get(did) is not None:
            return cands
        now = self._clock()
        for i, t in enumerate(cands[1:], 1):
            if is_cloud(t.kind) or self._breaker(t, did).state is not BreakerState.CLOSED \
                    or self._demoted(t, did, "read"):
                continue
            ps = self._op_stats.get((self.stats_name(t), did, "read"))
            if ps is None or ps.samples < self.config.min_samples or ps.last_ok is None \
                    or now - ps.last_ok > self.config.explore_stale_s:
                self._bump(t, did, "explored", op="read")
                return [t] + cands[:i] + cands[i + 1:]
        return cands

    def _has_tail(self, t: Transport, did: str) -> bool:
        """False only when ``t``'s reads for ``did`` are measured and their p99 is within
        ``hedge_tail_ratio`` x p50 or within the hedge delay (a hedge could not fire)."""
        c = self.config
        if c.hedge_tail_ratio <= 0:
            return True
        ps = self._op_stats.get((self.name_of(t), did, "read"))
        if ps is None or ps.samples < c.timeout_min_samples:
            return True
        p50, p99 = ps.p50() or 0.0, ps.p99() or 0.0
        # a tail that never outlasts the hedge delay would never fire a hedge either
        return p99 > c.hedge_tail_ratio * p50 and p99 > self._hedge_delay(t, did) * 1000.0

    def _may_hedge(self, t: Transport) -> bool:
        return self.config.hedge_to_cloud or not is_cloud(t.kind)

    def _hedge_delay(self, t: Transport, did: str, op: str = "read") -> float:
        c = self.config
        p95 = self._latency(t, did, "p95", op)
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
                     has_next: bool) -> tuple[float | None, str]:
        cap = self.config.timeout_for(t.kind)
        if not has_next:
            return cap, "cap"
        adaptive = self._adaptive(t, did, op)
        if adaptive is None or (cap is not None and cap <= adaptive):
            return cap, "cap"
        return adaptive, "measured"

    def _adaptive(self, t: Transport, did: str, op: str) -> float | None:
        """Measured timeout (s) for a read or write on ``t``, uncapped, or None while the op
        has fewer than ``timeout_min_samples`` samples (device window, then path window),
        for actions, or when turned off."""
        c = self.config
        if op == "read":
            if not c.adaptive_read_timeout:
                return None
            floor = c.timeout_floor(t.kind, self.name_of(t))
        elif op == "write":
            if not c.adaptive_write_timeout:
                return None
            floor = max(c.write_timeout_floor, c.timeout_floor(t.kind, self.name_of(t)))
        else:
            return None
        n = self.stats_name(t)
        for ps in (self._op_stats.get((n, did, op)), self._nop_stats.get((n, op))):
            if ps is not None and ps.samples >= c.timeout_min_samples:
                return max(floor, (ps.p99() or 0.0) * c.timeout_p99_mult / 1000.0)
        return None

    def _stall_threshold(self, t: Transport, did: str, op: str) -> float | None:
        a = self._adaptive(t, did, op)
        if a is None:
            return None
        cap = self.config.timeout_for(t.kind)
        return a if cap is None else min(a, cap)

    async def _attempt(self, t: Transport, did: str, fn: Callable[[Transport], Awaitable[T]],
                       op: str = "read", timeout: float | None | str = "cap") -> T:
        br = self._breaker(t, did)
        if timeout == "cap":
            timeout = self.config.timeout_for(t.kind)
        sname = self.stats_name(t)
        name = self.name_of(t)
        t0 = self._clock()
        th = self._stall_threshold(t, did, op)
        tok = 0
        healthy = False
        if th is not None:
            # a device that already failed on this path does not count toward a path stall
            healthy = br.state is BreakerState.CLOSED and br.consecutive_failures == 0
            self._seq += 1
            tok = self._seq
            self._inflight.setdefault(name, {})[tok] = (t0, th, did, healthy)
        try:
            if timeout is not None:
                res = await asyncio.wait_for(fn(t), timeout)
            else:
                res = await fn(t)
        except NotSupported:
            br.release()
            self._bump(t, did, "unsupported", op=op)
            raise
        except asyncio.CancelledError:
            br.release()
            raise
        except TimeoutError as e:
            self._failed(t, did, op, br, "timeout", sname)
            if th is not None:                       # cut at (or past) its threshold
                self._stall.setdefault(name, {})[did] = (self._clock(), healthy)
            raise _AttemptTimeout(f"{self.name_of(t)} timed out") from e
        except TransportError:
            self._failed(t, did, op, br, "error", sname)
            raise
        except Exception as e:
            self._failed(t, did, op, br, "error", sname)
            _LOG.warning("unexpected %s from %s", type(e).__name__, self.name_of(t))
            raise TransportError(f"{self.name_of(t)}: {type(e).__name__}") from e
        finally:
            if tok:
                fl = self._inflight.get(name)
                if fl is not None:
                    fl.pop(tok, None)
                    if not fl:
                        del self._inflight[name]
        now = self._clock()
        ms = (now - t0) * 1000.0
        br.record_success()
        if self._stall:
            self._stall.pop(name, None)
        if self._guards:
            g = self._guards.get(did, {}).get(name)
            if g is not None:
                self._end_guard(g)                 # the cut path answers again
        sname = self._end_name(t, sname)
        for s in self._all_stats(t, did, op, sname):
            s.ok += 1
            s.add_latency(ms)
        self._ostats(sname, did, op).add_outcome(True, now)
        return res

    def _end_name(self, t: Transport, start: str) -> str:
        """Stats key for a finished attempt: the channel that answered (a transport may switch
        channel inside one call), or the one it started on if it has none now."""
        return self.stats_name(t) if self.channel_of(t) is not None else start

    def _failed(self, t: Transport, did: str, op: str, br: CircuitBreaker, counter: str,
                start: str | None = None) -> None:
        br.record_failure()
        sname = self._end_name(t, start or self.stats_name(t))
        for s in self._all_stats(t, did, op, sname):
            setattr(s, counter, getattr(s, counter) + 1)
        self._ostats(sname, did, op).add_outcome(False, self._clock())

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
        cands = self.candidates(did, kind_op)
        if not cands:
            raise NoRoute(f"{op} {did}: no transport can reach it")
        if kind_op == "write" and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands if self.name_of(t) not in gs]
                if kept:                              # ordering guard: skip the cut path
                    cands = kept
        if kind_op == "read" and len(cands) > 1 and self.config.explore_every > 0:
            cands = self._explore(did, cands)
        queue = list(cands)
        errors: list[tuple[Transport, BaseException]] = []
        unsupported = 0
        skipped = 0

        def next_path() -> Transport | None:
            nonlocal skipped
            while queue:
                t = queue.pop(0)
                if self._breaker(t, did).acquire():
                    return t
                skipped += 1
                self._bump(t, did, "skipped_open", op=kind_op)
            return None

        if hedge and (not any(self._may_hedge(t) for t in cands[1:])
                      or not self._has_tail(cands[0], did)):
            hedge = False                    # nothing to hedge into / no tail: cheap path
        if not hedge:
            # perf H3: without hedging only one attempt runs at a time, so await it inline
            # instead of paying for a task and asyncio.wait per attempt
            while True:
                t = next_path()
                if t is None:
                    break
                try:
                    to = self.attempt_timeout(t, did, kind_op, bool(queue))
                    return await self._attempt(t, did, fn, kind_op, to), t
                except asyncio.CancelledError:
                    self._bump(t, did, "cancelled", op=kind_op)
                    raise
                except NotSupported:
                    unsupported += 1
                    continue
                except Exception as exc:
                    errors.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if cuts is not None and _is_timeout(exc):
                        cuts.append((t, self._clock()))
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        break
            return self._route_failed(op, did, errors, skipped)

        running: dict[asyncio.Task, tuple[Transport, bool]] = {}

        def launch(t: Transport, is_hedge: bool) -> None:
            to = self.attempt_timeout(t, did, kind_op, bool(queue))
            task = asyncio.ensure_future(self._attempt(t, did, fn, kind_op, to))
            running[task] = (t, is_hedge)

        first = next_path()
        if first is not None:
            launch(first, False)
        try:
            while running:
                done: set[asyncio.Task]
                if hedge and len(running) == 1 and queue and self._may_hedge(queue[0]):
                    (only_t, _), = running.values()
                    done, _ = await asyncio.wait(running, timeout=self._hedge_delay(only_t, did, kind_op),
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if not done:
                        h = next_path()
                        if h is not None:
                            self._bump(h, did, "hedged", op=kind_op)
                            launch(h, True)
                        continue
                else:
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                stop_failover = False
                for task in done:
                    t, is_hedge = running.pop(task)
                    exc = task.exception()
                    if exc is None:
                        if is_hedge:
                            self._bump(t, did, "hedge_wins", op=kind_op)
                        return task.result(), t
                    if isinstance(exc, NotSupported):
                        unsupported += 1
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
                        launch(nxt, False)
        finally:
            for task, (t, _) in running.items():
                if not task.done():
                    task.cancel()
                    self._bump(t, did, "cancelled", op=kind_op)

        return self._route_failed(op, did, errors, skipped)

    def _route_failed(self, op: str, did: str, errors: list[tuple[Transport, BaseException]],
                      skipped: int) -> Any:
        if errors:
            detail = ", ".join(f"{self.name_of(t)}: {type(e).__name__}" for t, e in errors)
            raise TransportError(f"{op} {did}: all paths failed ({detail})") from errors[-1][1]
        if skipped:
            raise NoRoute(f"{op} {did}: every usable circuit is open")
        raise NotSupported(f"{op} {did}: no transport supports it")

    # ------------------------------------------------------------ reads
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        by_did: dict[str, list[PropKey]] = {}
        for k in keys:
            lst = by_did.setdefault(k.did, [])
            if k not in lst:
                lst.append(k)
        dids = list(by_did)
        res = await asyncio.gather(*(self._get_did(d, by_did[d]) for d in dids), return_exceptions=True)
        got: dict[PropKey, PropValue] = {}
        first_err: BaseException | None = None
        failed = 0
        for d, r in zip(dids, res):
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
        return [dataclasses.replace(got[k]) for k in keys]

    async def _get_did(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        await self._wait_writes(did)
        if not self.config.dedup_reads:
            return await self._read(did, keys)
        rk = (did, tuple(keys))
        task = self._reads.get(rk)
        if task is None:
            task = asyncio.ensure_future(self._read(did, keys))
            self._reads[rk] = task

            def _done(t: asyncio.Task, rk=rk) -> None:
                if self._reads.get(rk) is t:
                    del self._reads[rk]
                if not t.cancelled():
                    t.exception()  # mark retrieved
            task.add_done_callback(_done)
        res = await asyncio.shield(task)
        return [dataclasses.replace(pv) for pv in res]

    async def _read(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        _ERR_NO_VALUE = -4001
        res, t = await self._route(did, "get_props", lambda tr: tr.get_props(keys),
                                   hedge=self.config.hedge_reads)
        out = _align(keys, res, t.kind)
        missing = [pv.key for pv in out if pv.code == _ERR_NO_VALUE]
        if missing and self._pins.get(did) is None:
            # Push-only caches (e.g. xiaomihub) return -4001 before any push arrived.
            # Fall through to remaining readable paths without penalizing t's breaker.
            rest = [c for c in self.candidates(did, "read") if c is not t]
            by_key = {pv.key: pv for pv in out}
            for i, nxt in enumerate(rest):
                if not missing:
                    break
                if not self._breaker(nxt, did).acquire():
                    continue
                to = self.attempt_timeout(nxt, did, "read", i + 1 < len(rest))
                try:
                    sub_res = await self._attempt(
                        nxt, did, lambda tr, ks=list(missing): tr.get_props(ks), "read", to,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _LOG.debug("cache-miss fallthrough %s via %s failed: %s",
                               did, self.name_of(nxt), type(exc).__name__)
                    continue
                for pv in _align(missing, sub_res, nxt.kind):
                    if pv.code != _ERR_NO_VALUE:
                        by_key[pv.key] = pv
                missing = [k for k in missing if by_key[k].code == _ERR_NO_VALUE]
            out = [by_key[k] for k in keys]
        if self._guards and did in self._guards:
            for pv in out:
                if pv.code == 0:
                    self._guard_seen(pv)
        return out

    # ------------------------------------------------------------ writes
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        by_did: dict[str, list[int]] = {}
        for i, v in enumerate(values):
            by_did.setdefault(v.key.did, []).append(i)
        dids = list(by_did)
        # enqueue synchronously so a later read/action on the device sees the batch
        futs = [self._enqueue_write(d, [values[i] for i in by_did[d]]) for d in dids]
        res = await asyncio.gather(*futs, return_exceptions=True)
        out: list[PropValue | None] = [None] * len(values)
        failed = 0
        first_err: BaseException | None = None
        for d, r in zip(dids, res):
            idxs = by_did[d]
            if isinstance(r, BaseException):
                if isinstance(r, asyncio.CancelledError):
                    raise r
                failed += 1
                first_err = first_err or r
                for i in idxs:
                    out[i] = PropValue(key=values[i].key, value=values[i].value, code=ROUTER_ERROR)
            else:
                for i, pv in zip(idxs, r):
                    out[i] = pv
        if failed == len(dids) and first_err is not None:
            raise first_err
        return out  # type: ignore[return-value]

    def _enqueue_write(self, did: str, vals: list[PropValue]) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        b = self._open_batch.get(did)
        if b is None:
            b = _WriteBatch(did=did, done=loop.create_future(), prev=self._last_batch.get(did))
            self._open_batch[did] = b
            self._last_batch[did] = b
            w = self.config.coalesce_window
            if w > 0 and not self.config.coalesce_leading_edge:
                b.handle = loop.call_later(w, self._kick, b)
            else:
                self._kick(b)
        fut: asyncio.Future = loop.create_future()
        b.items.append((vals, fut))
        return fut

    def _kick(self, b: _WriteBatch) -> None:
        """Start the flush task now (timer expiry, read barrier or stop)."""
        if b.handle is not None:
            b.handle.cancel()
            b.handle = None
        if b.task is None:
            b.task = asyncio.ensure_future(self._flush(b))

    async def _flush(self, b: _WriteBatch) -> None:
        try:
            if b.prev is not None and not b.prev.done.done():
                await asyncio.shield(b.prev.done)   # serialise writes per device
            b.closed = True
            if self._open_batch.get(b.did) is b:
                del self._open_batch[b.did]
            items = [(v, f) for v, f in b.items if not f.done()]
            if not items:
                return
            merged: dict[PropKey, PropValue] = {}
            for vals, _ in items:
                for v in vals:
                    merged[v.key] = v
            send = list(merged.values())
            cuts: list[tuple[Transport, float]] = []
            sent_at = self._clock()
            try:
                res, t = await self._route(b.did, "set_props", lambda tr: tr.set_props(send),
                                           cuts=cuts)
            except BaseException as e:  # incl. CancelledError (R1 R1)
                for _, f in items:
                    if not f.done():
                        if isinstance(e, asyncio.CancelledError):
                            f.cancel()
                        else:
                            f.set_exception(e)
                if not isinstance(e, Exception):
                    raise
                return
            self._guard_landed(b.did, send, res, t, cuts, sent_at)
            by_key = {pv.key: pv for pv in res}
            for vals, f in items:
                if f.done():
                    continue
                out = []
                for v in vals:
                    r = by_key.get(v.key)
                    out.append(PropValue(key=v.key, value=v.value,
                                         code=r.code if r is not None else ROUTER_ERROR,
                                         source=(r.source if r is not None and r.source else t.kind)))
                f.set_result(out)
        finally:
            # reads started before this write must not be shared afterwards
            for rk in [rk for rk in self._reads if rk[0] == b.did]:
                del self._reads[rk]
            if self._last_batch.get(b.did) is b:
                del self._last_batch[b.did]
            if not b.done.done():
                b.done.set_result(None)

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
            else:
                g.until = max(g.until, until)
                g.cut.update({v.key: v.value for v in send})
                for v in send:
                    g.newest.pop(v.key, None)
            if g.handle is not None:
                g.handle.cancel()
            g.handle = asyncio.get_running_loop().call_later(
                max(0.0, g.until - self._clock()), self._end_guard, g)

    def _guard_seen(self, pv: PropValue) -> None:
        gs = self._guards.get(pv.key.did)
        if not gs:
            return
        now = self._clock()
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
        if g.handle is not None:
            g.handle.cancel()
            g.handle = None
        resend: list[PropValue] = []
        for k, (val, ts) in g.newest.items():
            old = g.cut.get(k)
            if val == old:
                continue                     # a late landing writes the same value
            seen = g.seen.get(k)
            if seen is not None and seen[1] >= ts and seen[0] != old:
                continue                     # device already shows newest, or a physical change
            resend.append(PropValue(key=k, value=val))
        if not resend:
            return
        self.resent_writes += 1
        _LOG.debug("re-sending %d value(s) to %s after a cut write on %s", len(resend), g.did, g.path)
        fut = self._enqueue_write(g.did, resend)
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())

    # ------------------------------------------------------------ actions
    async def call_action(self, call: ActionCall) -> dict:
        await self._wait_writes(call.did)
        res, _ = await self._route(
            call.did, "call_action", lambda tr: tr.call_action(call), timeout_failover=False)
        return res

    # ------------------------------------------------------------ push signals
    def _on_availability(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        for t in self._transports:
            if t.kind != source:
                continue
            br = self._breaker(t, did)
            if online:
                br.record_success()
            else:
                br.force_open()

    def _seen_push(self, kind: Any, did: Any) -> float | None:
        if not isinstance(kind, TransportKind) or not isinstance(did, str):
            return None
        if not self._is_push_source(kind):
            return None                      # e.g. a miio poller publishing what it read
        now = self._clock()
        k = (kind, did)
        prev = self._push.get(k)
        self._push[k] = (now, (prev[1] if prev else 0) + 1)
        if len(self._push) > 65536:          # bound memory: drop the oldest half
            for key, _ in sorted(self._push.items(), key=lambda kv: kv[1][0])[:32768]:
                del self._push[key]
        return now

    def _on_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue):
            self._seen_push(pv.source, pv.key.did)
            if self._guards and pv.code == 0:
                self._guard_seen(pv)

    def _on_event(self, ev: Any) -> None:
        if not isinstance(ev, Event):
            return
        now = self._seen_push(ev.source, ev.did)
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
        s = self._ostats(ev.source.value, ev.did, "event")
        s.ok += 1
        s.add_latency(late)

    # ------------------------------------------------------------ web panel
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
            for _, d in list(self._path_stats) + list(self._breakers):
                seen.setdefault(d, None)
            for d in self._pins:
                seen.setdefault(d, None)
            dids = seen
        out: dict[str, dict[str, Any]] = {}
        for did in dids:
            cands = self.candidates(did)
            best = cands[0] if cands else None
            ps = self._path_stats.get((self.stats_name(best), did)) if best else None
            br = self._breakers.get((self.name_of(best), did)) if best else None
            out[did] = {
                "path": self.name_of(best) if best else None,
                "kind": best.kind.value if best else None,
                "channel": self.channel_of(best) if best else None,
                "p50_ms": ps.p50() if ps else (best.health.rtt_ms_ewma if best else None),
                "p95_ms": ps.p95() if ps else None,
                "circuit": (br.state.value if br else BreakerState.CLOSED.value) if best else None,
                "fallbacks": [self.name_of(t) for t in cands[1:]],
                "pinned": self._pins.get(did),
            }
            ex = self.explain(did)
            out[did]["badge"] = ex["badge"]
            out[did]["reason"] = ex["reason"]
        return out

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
        ops: dict[str, Any] = {}
        for op in ("read", "write", "action"):
            why: dict[int, list[str]] = defaultdict(list)
            order = self._order(did, op, why)
            rows = []
            for rank, (t, st) in enumerate(order):
                codes = why[id(t)]
                p50, src = self._latency_src(t, did, "p50", op)
                if not codes:
                    codes.append("priority")
                if src == "none":
                    codes.append("unmeasured")
                has_next = rank < len(order) - 1
                to, to_src = self._timeout_src(t, did, op, has_next)
                hedge = (self._hedge_delay(t, did, op)
                         if op == "read" and c.hedge_reads and has_next
                         and self._may_hedge(order[rank + 1][0]) and self._has_tail(t, did)
                         else None)
                fr = self._fail_rate(t, did, op)
                ps = self._op_stats.get((self.stats_name(t), did, op))
                rows.append({
                    "name": self.name_of(t), "kind": t.kind.value, "channel": self.channel_of(t),
                    "local": not is_cloud(t.kind),
                    "rank": rank, "circuit": st.value, "why": list(codes),
                    "p50_ms": _r(p50), "p95_ms": _r(self._latency(t, did, "p95", op)),
                    "latency_from": src, "samples": ps.samples if ps else 0,
                    "fail_rate": None if fr is None else round(fr, 3),
                    "timeout_s": None if to is None else round(to, 3), "timeout_from": to_src,
                    "hedge_s": None if hedge is None else round(hedge, 4),
                    "push": self._push_fresh(t, did) if op == "read" else self._is_push(t),
                })
            ops[op] = {"order": [r["name"] for r in rows], "paths": rows}
        sources = []
        for (k, d), (ts, n) in self._push.items():
            if d != did:
                continue
            es = self._op_stats.get((k.value, did, "event"))
            sources.append({
                "name": k.value, "kind": k.value, "local": not is_cloud(k), "pushes": n,
                "events": es.ok if es else 0,
                "late_p50_ms": _r(es.p50()) if es else None,
                "late_p95_ms": _r(es.p95()) if es else None,
                "last_age_s": round(now - ts, 1),
                "fresh": now - ts <= c.push_fresh_s,
            })
        sources.sort(key=lambda r: (not r["fresh"], r["late_p50_ms"] if r["late_p50_ms"] is not None
                                    else 1e18, r["last_age_s"]))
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
            out: dict[str, Any] = {}
            for t in self._transports:
                n = self.name_of(t)
                s = self._name_stats.get(self.stats_name(t)) or PathStats(window=1)
                snap = s.snapshot()
                snap["open_circuits"] = sum(
                    1 for (bn, _), b in self._breakers.items()
                    if bn == n and b.state is not BreakerState.CLOSED)
                chans = {k.partition("@")[2]: v.snapshot() for k, v in self._name_stats.items()
                         if k.startswith(n + "@")}
                if chans or self.channel_of(t) is not None:
                    snap["channel"] = self.channel_of(t)
                    snap["channels"] = chans
                out[n] = snap
            return out
        now = self._clock()
        dev: dict[str, Any] = {}
        for t in self._transports:
            n = self.name_of(t)
            b = self._breakers.get((n, did))
            chans = sorted({k[0] for k in self._path_stats if k[1] == did and k[0].startswith(n + "@")})
            sname = self.stats_name(t)
            s = self._path_stats.get((sname, did))
            if s is None and b is None and not chans:
                continue

            def one(name: str, s: PathStats | None) -> dict[str, Any]:
                snap = (s or PathStats(window=1)).snapshot()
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


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 3)


_KIND_ZH = {
    "xiaomihub": "本地网关", "gateway_root": "网关直连", "central_mips": "中枢网关",
    "miio_lan": "局域网", "ble": "蓝牙", "cloud_mqtt": "云端推送", "cloud_http": "云端",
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
    rest = [p for p in ops[op]["paths"][1:]]
    lat = main.get("p50_ms")
    lat_en = f", {lat:g} ms typical" if lat is not None else ""
    lat_zh = f",通常 {lat:g} 毫秒" if lat is not None else ""
    if "pinned" in why:
        code, en, z = "pinned", f"Pinned to {name} by the user", f"已手动固定为{zh}"
    elif "circuit_open" in why:
        code, en, z = "all_down", f"Every path is failing; next try {name}", f"所有路径都失败,下次尝试{zh}"
    elif "demoted_failures" in why:
        code, en, z = "fallback", f"{name}; better paths failed recently", f"{zh}(更优路径近期失败)"
    elif "faster" in why:
        code, en, z = "faster", f"{name} is the fastest measured", f"{zh}实测最快"
    elif "push_fresh" in why:
        code, en, z = "push", f"{name} pushes state for this device", f"{zh}实时推送状态"
    elif main["local"]:
        code, en, z = "local_first", f"Local path {name}", f"本地路径{zh}"
    else:
        code, en, z = "cloud_only", f"No local path works, using {name}", f"没有可用的本地路径,使用{zh}"
    down = [p["name"] for p in rest if p["local"] and set(p["why"]) & {"circuit_open", "demoted_failures"}]
    if not main["local"] and down:
        en += f" (local {', '.join(down)} failing)"
        z += f"(本地 {', '.join(down)} 故障)"
    return {"code": code, "text_en": en + lat_en + ".", "text_zh": z + lat_zh + "。"}


def _is_timeout(exc: BaseException) -> bool:
    """True when ``exc`` means "no answer in time" rather than "refused": the router's own
    timeout, a ``TimeoutError`` anywhere in the cause chain, or a transport error whose text
    says it timed out (miio "no reply (...TimeoutError)", aqara "timeout waiting ...")."""
    seen = 0
    e: BaseException | None = exc
    while e is not None and seen < 8:
        if isinstance(e, (_AttemptTimeout, TimeoutError)):
            return True
        msg = str(e).lower()
        if "timeout" in msg or "timed out" in msg:
            return True
        e = e.__cause__ or e.__context__
        seen += 1
    return False


def _is_ambiguous(exc: BaseException) -> bool:
    """True when ``exc`` has ``AmbiguousTransportError`` in its cause/context chain,
    meaning the request may already have been sent before a mid-flight disconnect."""
    seen = 0
    e: BaseException | None = exc
    while e is not None and seen < 8:
        if isinstance(e, AmbiguousTransportError):
            return True
        e = e.__cause__ or e.__context__
        seen += 1
    return False


def _align(keys: list[PropKey], res: Iterable[PropValue], kind: TransportKind) -> list[PropValue]:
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
