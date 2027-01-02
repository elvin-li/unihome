"""Keeps HA's view of the devices honest while paths come and go.

Every router path notifies the supervisor when its health changes (``Transport.on_health_change``):
a drop is recorded the moment it happens and a look at all paths follows on the next loop turn.
With every path able to notify, the only timer left is the one-minute silence check and, while
an active central hub is down, its grace deadline: an idle home needs no periodic health look.
A path that cannot notify (a duck-typed stand-in) is polled via ``TICK_S`` and ``CALM_TICK_S``
once every path stays up and no read is queued; any device, availability, or device-list event
restores the fast interval at once. From what it sees:

* :class:`PathWatch` notices a path that came back and remembers when it was last seen down;
* :class:`ReadScheduler` re-reads devices after a reconnect and devices that went quiet for
  far longer than usual, never more than once a minute per device;
* :class:`EventGate` drops events a path replays after it reconnects, and the same event
  arriving twice over two paths;
* :class:`IssueTracker` raises and clears HA repair issues, with a grace period for flaps.

Nothing here sends anything by itself except :meth:`ReadScheduler.flush`, which goes through
``hub.refresh`` like any other read.
"""
from __future__ import annotations



import asyncio
import math
import collections
import contextlib
import logging
import statistics
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from unihome.core.customizes.hints import device_hints
from unihome.core.device_classify import (
    CONTINUOUS_SENSOR_SERVICES,
    MAINS_ACTUATOR_SERVICES as _MAINS_ACTUATOR_SERVICES,
    SLEEPY_MODEL_TOKENS,
    SLEEPY_URN_TOKENS,
    ZIGBEE_SLEEPY_MODELS,
    extract_telemetry_sensor_keys,
    is_mains_mesh_device,
    is_mains_occupancy_model,
    spec_has_battery,
)

from .stack_adapter import kind_str
_LOG = logging.getLogger(__name__)
_LOCAL_DIRECT_KINDS = frozenset({"miio_lan", "central_mips", "gateway_root", "xiaomihub"})
_SLEEPY_PROTOCOLS = frozenset({"ble", "bt"})
_SLEEPY_MODEL_TOKENS = SLEEPY_MODEL_TOKENS
_SLEEPY_URN_TOKENS = SLEEPY_URN_TOKENS
_SLEEPY_SPEC_SERVICES = frozenset({
    "lock", "video-doorbell", "doorbell", "magnet-sensor", "motion-sensor",
    "water-leak", "water-leak-sensor", "submersion-sensor", "smoke-sensor",
    "temperature-humidity-sensor",
})
_ZIGBEE_SLEEPY_MODELS = ZIGBEE_SLEEPY_MODELS
_ZIGBEE_SLEEPY_URNS = (":lock:", ":video-doorbell:", ":doorbell:", ":cateye:")
_ZIGBEE_SLEEPY_SVCS = frozenset({"lock", "video-doorbell", "doorbell"})
def is_sleepy_or_passive_device(info: Any, spec: Any = None, hints: Any = None) -> bool:
    """Return True if *info* is a sleepy/passive device that must not be wake-polled."""
    if hints is not None and bool(getattr(hints, "unreadable", False)):
        return True
    if info is None:
        return False
    did = str(getattr(info, "did", "") or "")
    model = str(getattr(info, "model", "") or "").strip()
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    mains_occ = is_mains_occupancy_model(model)
    spec_arg = spec if (spec is not None and hasattr(spec, "services")) else None
    if did.startswith("blt.") and not is_mains_mesh_device(info, spec_arg):
        return True
    extra = getattr(info, "extra", None)
    if isinstance(extra, Mapping) and (extra.get("sleepy") or extra.get("battery_powered") or extra.get("passive")):
        return True
    if hints is None and model:
        allow_io = True
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            allow_io = False
        with contextlib.suppress(Exception):
            try:
                hints = device_hints(spec_arg, model, allow_io=allow_io)
            except TypeError:
                hints = device_hints(spec_arg, model)
        if hints is not None and bool(getattr(hints, "unreadable", False)):
            return True
    services = getattr(spec, "services", None)
    svc_names = (
        {str(getattr(svc, "name", "") or "").lower() for svc in services.values()}
        if isinstance(services, Mapping)
        else set()
    )
    if svc_names & _MAINS_ACTUATOR_SERVICES:
        return False
    if proto in _SLEEPY_PROTOCOLS:
        return True
    has_battery = spec_has_battery(spec)
    if mains_occ or (bool(svc_names & CONTINUOUS_SENSOR_SERVICES) and not has_battery and proto in ("mesh", "ble_mesh", "wifi", "zigbee")):
        return False
    model_low = model.lower()
    urn_low = str(
        getattr(info, "urn", "") or getattr(getattr(spec, "urn", None), "raw", "") or ""
    ).strip().lower()
    if proto == "zigbee":
        # Gateway-cached Zigbee sensors report via powered gateway RAM; only locks/doorbells are wake-guarded.
        if (
            model_low.startswith("lock.")
            or any(tok in model_low for tok in _ZIGBEE_SLEEPY_MODELS)
            or any(tok in urn_low for tok in _ZIGBEE_SLEEPY_URNS)
            or bool(svc_names & _ZIGBEE_SLEEPY_SVCS)
        ):
            return True
        return False
    if model_low.startswith("lock.") or any(tok in model_low for tok in _SLEEPY_MODEL_TOKENS):
        return True
    if any(tok in urn_low for tok in _SLEEPY_URN_TOKENS):
        return True
    if svc_names & _SLEEPY_SPEC_SERVICES:
        return True
    if "battery" in svc_names and proto != "cloud" and "camera-control" not in svc_names:
        return True
    return False
TICK_S = 1.0                    # path health look for paths that cannot notify (and after wake())
CALM_TICK_S = 5.0               # ... while every path stays up and nothing is queued
CALM_AFTER = 5                  # consecutive quiet looks before the slow interval starts
RECONNECT_READ_DELAY_S = 0.5    # gather devices of a path that came back, then read (< 2 s)
READ_MIN_GAP_S = 60.0           # at most one extra read per device per minute
SILENCE_FACTOR = 3.0            # silent for 3x the usual report gap ...
SILENCE_MIN_S = 300.0           # ... but at least 5 minutes
SILENCE_NO_HISTORY_S = 3600.0   # devices that reported too rarely to have a usual gap
SILENCE_CHECK_S = 60.0
REPORT_MERGE_S = 1.0            # pushes closer than this belong to one report
GAP_SAMPLES = 16
MIN_GAP_SAMPLES = 3
READ_CONCURRENCY = 8
_MAX_TRACKED_DIDS = 4096
EVENT_KEEP = 1024               # remembered event identities
EVENT_TTL_S = 3600.0
CROSS_PATH_WINDOW_S = 2.5       # identified event over a second path = duplicate
UNIDENTIFIED_CROSS_PATH_WINDOW_S = 0.35  # semantic-only fallback: radio twins, not real rapid presses
SOURCE_TS_KEYS = ("timestamp", "ts", "time", "source_ts")
_SOURCE_TS_KEY_SET = frozenset(SOURCE_TS_KEYS)
CENTRAL_DOWN_GRACE_S = 60.0     # central hub must be gone this long before an issue shows
ISSUE_LOGIN = "login_expired"
ISSUE_CENTRAL = "central_unreachable"
ISSUE_CERT = "cert_renewal_failed"
ISSUE_ESPHOME_CONFLICT = "esphome_ble_conflict"
# ---------------------------------------------------------------------- paths

def _default_clock() -> float:
    return time.monotonic()
class PathWatch:
    """Edge detector over ``transport.health.connected``, one record per transport instance."""

    def __init__(self, clock: Callable[[], float] = _default_clock) -> None:
        self.clock = clock
        self._up: dict[int, bool] = {}
        self._down_seen: dict[int, float] = {}       # last tick that saw the instance down
        self._down_since: dict[int, float] = {}      # first tick of the current outage
        self._kind_of: dict[int, str] = {}
        self._ever_up: set[int] = set()
        self._refs: dict[int, Any] = {}              # pin instance lifetime until forget()
        self.reconnects: dict[str, int] = collections.Counter()
        # kind -> last tick at which every instance of that kind is down
        self.kind_down_seen: dict[str, float] = {}

    def observe(self, transports: Iterable[tuple[str, Any]]) -> list[tuple[Any, bool]]:
        """Record one look at every path.

        Returns ``(transport, first)`` for each path that is up now after being down at the last
        look; ``first`` is true on the path's initial boot connect."""
        now = self.clock()
        back: list[tuple[Any, bool]] = []
        kinds_up: dict[str, bool] = {}
        for _name, t in transports:
            key = id(t)
            self._refs[key] = t
            kind = kind_str(getattr(t, "kind", "?"))
            self._kind_of[key] = kind
            up = bool(getattr(getattr(t, "health", None), "connected", False))
            kinds_up[kind] = kinds_up.get(kind, False) or up
            prev = self._up.get(key)
            self._up[key] = up
            if not up:
                self._down_seen[key] = now
                self._down_since.setdefault(key, now)
                continue
            self._down_since.pop(key, None)
            first = key not in self._ever_up
            self._ever_up.add(key)
            if prev is False:
                if not first:
                    self.reconnects[kind] += 1
                back.append((t, first))
        for kind, up in kinds_up.items():
            if not up:
                self.kind_down_seen[kind] = now
        return back

    def note(self, t: Any) -> None:
        """A path reported a change of ``health.connected`` (push, between looks).

        A drop is recorded at once, so short outages between looks still count and the next
        :meth:`observe` reports the path as back. When the last instance of a kind comes back,
        the replay bound advances to that moment."""
        key = id(t)
        self._refs[key] = t
        now = self.clock()
        kind = kind_str(getattr(t, "kind", "?"))
        self._kind_of[key] = kind
        up = bool(getattr(getattr(t, "health", None), "connected", False))
        if up:
            if self._up.get(key) is False:
                self._down_seen[key] = now
                if self._kind_all_down(kind):
                    self.kind_down_seen[kind] = now
            return
        # The outage clock (``down_for``) starts on the look scheduled for the next loop turn.
        self._up[key] = False
        self._down_seen[key] = now
        if self._kind_all_down(kind):
            self.kind_down_seen[kind] = now

    def _kind_all_down(self, kind: str) -> bool:
        return not any(self._up.get(k) for k, kd in self._kind_of.items() if kd == kind)

    def forget(self, t: Any) -> None:
        """Drop the records of a path that left the router (rescan, rebuild)."""
        key = id(t)
        self._up.pop(key, None)
        self._down_seen.pop(key, None)
        self._down_since.pop(key, None)
        self._kind_of.pop(key, None)
        self._refs.pop(key, None)
        self._ever_up.discard(key)

    def down_since(self, t: Any) -> float | None:
        """Clock value the current outage of ``t`` started at, or ``None`` when it is up."""
        return self._down_since.get(id(t))

    def all_up(self) -> bool:
        """True when the last look found every path up (also with no path at all)."""
        return all(self._up.values())

    def down_for(self, t: Any) -> float:
        """Seconds the instance has been seen down without a break (0 when up)."""
        since = self._down_since.get(id(t))
        return 0.0 if since is None else max(0.0, self.clock() - since)

    def replay_bound(self, kind: str) -> float | None:
        """Events of ``kind`` stamped before this moment predate its last reconnect."""
        return self.kind_down_seen.get(kind)
# ---------------------------------------------------------------------- reads

class ReadScheduler:
    """Extra reads: after a path reconnects and for devices that went silent."""

    def __init__(self, rt: Any, clock: Callable[[], float] = _default_clock) -> None:
        self.rt = rt
        self.clock = clock
        self.last_read: dict[str, float] = {}
        self._last_push: dict[str, float] = {}
        self._gaps: dict[str, collections.deque[float]] = {}
        self._pending: set[str] = set()
        self._pending_boot: set[str] = set()
        self.boot_read: dict[str, float] = {}      # last successful initial read
        self._handle: asyncio.TimerHandle | None = None
        self._stagger_handles: set[asyncio.TimerHandle] = set()
        self._deadlines: dict[str, tuple[float, int]] = {}  # did -> (due_at, priority: 0=urgent, 1=staggered)
        self._synced_pending_sizes: tuple[int, int] = (0, 0)
        self._armed_due: float | None = None
        try:
            from ..native import get_native_core

            _ps_cls = getattr(get_native_core(), "NativePollScheduler", None)
            self._native_sched: Any = _ps_cls(_MAX_TRACKED_DIDS) if callable(_ps_cls) else None
        except Exception:
            self._native_sched = None
        self._urgent_q: collections.deque[str] = collections.deque()
        self._stagger_q: collections.deque[str] = collections.deque()
        self._queued_ready: set[str] = set()
        self._ready_gen: dict[str, int] = {}
        self._did_gen: dict[str, int] = {}
        self._workers: set[asyncio.Task[None]] = set()
        self._cancelling_workers: set[asyncio.Task[None]] = set()
        self._stopped = False
        self._next_silence = clock() + SILENCE_CHECK_S
        self.reads = 0
        self.skipped = 0
        self._sem = asyncio.Semaphore(READ_CONCURRENCY)

    def _bump_gen(self, did: str) -> None:
        if did not in self._did_gen and len(self._did_gen) >= _MAX_TRACKED_DIDS:
            self._did_gen.pop(next(iter(self._did_gen)), None)
        self._did_gen[did] = self._did_gen.get(did, 0) + 1

    def _remove_from_ready(self, did: str) -> None:
        self._queued_ready.discard(did)
        self._ready_gen.pop(did, None)
        for q in (self._urgent_q, self._stagger_q):
            while True:
                try:
                    q.remove(did)
                except ValueError:
                    break

    def forget(self, did: str) -> None:
        """Drop per-DID read and push-gap state when a device is excluded or removed."""
        self.last_read.pop(did, None)
        self._last_push.pop(did, None)
        self._gaps.pop(did, None)
        self._pending.discard(did)
        self._pending_boot.discard(did)
        self._deadlines.pop(did, None)
        self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))
        if self._native_sched is not None:
            self._native_sched.forget(did)
        self.boot_read.pop(did, None)
        self._remove_from_ready(did)
        self._bump_gen(did)
        if not self._deadlines and self._handle is not None:
            self._handle.cancel()
            self._handle = None
            self._armed_due = None

    # -- input

    def note_push(self, did: str) -> None:
        now = self.clock()
        last = self._last_push.get(did)
        if last is not None and now - last < REPORT_MERGE_S:
            self._last_push[did] = now
            return
        if last is not None:
            self._gaps.setdefault(did, collections.deque(maxlen=GAP_SAMPLES)).append(now - last)
        elif len(self._last_push) >= _MAX_TRACKED_DIDS:
            oldest = next(iter(self._last_push))
            self._last_push.pop(oldest, None)
            self._gaps.pop(oldest, None)
        self._last_push[did] = now

    def usual_gap(self, did: str) -> float | None:
        gaps = self._gaps.get(did)
        if not gaps or len(gaps) < MIN_GAP_SAMPLES:
            return None
        return statistics.median(gaps)

    def silence_limit(self, did: str) -> float:
        hub = getattr(self.rt, "hub", None)
        dev_fn = getattr(hub, "device", None)
        spec_fn = getattr(hub, "spec_for", None)
        info = dev_fn(did) if callable(dev_fn) else None
        proto = str(getattr(info, "protocol", "") or "").strip().lower() if info is not None else ""
        if proto in ("mesh", "ble_mesh"):
            spec = spec_fn(did) if callable(spec_fn) else None
            if not extract_telemetry_sensor_keys(did, spec):
                gap_m = self.usual_gap(did)
                return max(SILENCE_NO_HISTORY_S, SILENCE_FACTOR * gap_m) if gap_m is not None else SILENCE_NO_HISTORY_S
        gap = self.usual_gap(did)
        if gap is None:
            return SILENCE_NO_HISTORY_S
        return max(SILENCE_MIN_S, SILENCE_FACTOR * gap)

    # -- scheduling

    def _eligible(self, did: str, *, boot: bool = False, now: float | None = None,
                  count_skip: bool = True, _sleepy_checked: bool = False) -> bool:
        clk = self.clock() if now is None else now
        if boot:
            seen = self.boot_read.get(did)
            if seen is not None and clk - seen < READ_MIN_GAP_S:
                return False
        info = self.rt.hub.device(did)
        if info is None or did in self.rt.excluded:
            return False
        spec = self.rt.hub.spec_for(did)
        if spec is None:
            return False
        if not _sleepy_checked and is_sleepy_or_passive_device(info, spec):
            return False
        if info.online is False and not did.startswith("proxy."):
            return False
        if not self.due(did):
            if count_skip:
                self.skipped += 1
            return False
        return True

    @staticmethod
    def _to_sched_us(ts_s: float) -> int:
        if isinstance(ts_s, bool):
            return 0
        try:
            scaled = float(ts_s) * 1_000_000.0
        except (TypeError, ValueError, OverflowError):
            return 0
        if not math.isfinite(scaled) or scaled <= 0.0:
            return 0
        return round(scaled)

    def _reconcile_direct_mutations(self, now: float, *, full: bool = False) -> None:
        """Sync direct external test mutations on ``_pending`` / ``_pending_boot`` into ``_deadlines``."""
        cur_sizes = (len(self._pending), len(self._pending_boot))
        if (
            not full
            and cur_sizes == self._synced_pending_sizes
            and bool(self._deadlines) == bool(cur_sizes[0] or cur_sizes[1])
        ):
            return
        active = self._pending | self._pending_boot
        ns = self._native_sched
        for did in list(self._deadlines):
            if did not in active:
                self._deadlines.pop(did, None)
                if ns is not None:
                    ns.forget(did)
        for did in active:
            if did not in self._deadlines:
                self._deadlines[did] = (now, 0)
                if ns is not None:
                    ns.reschedule_exact(did, self._to_sched_us(now), 0)
        self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))

    def _arm_timer(self, now: float) -> None:
        loop = getattr(getattr(self.rt, "hass", None), "loop", None)
        if loop is None:
            return
        if not self._deadlines:
            if self._handle is not None:
                self._handle.cancel()
                self._handle = None
            self._armed_due = None
            return
        ns = self._native_sched
        nxt_us = ns.next_due_ms() if ns is not None and len(ns) == len(self._deadlines) else None
        earliest = (nxt_us / 1_000_000.0) if nxt_us is not None else min(meta[0] for meta in self._deadlines.values())
        if self._handle is not None and self._armed_due is not None and self._armed_due <= earliest + 1e-6:
            return
        if self._handle is not None:
            self._handle.cancel()
        self._armed_due = earliest
        self._handle = loop.call_later(max(0.0, earliest - now), self._fire)

    def request(self, dids: Iterable[str], delay: float = RECONNECT_READ_DELAY_S, *,
                boot: bool = False) -> None:
        """Queue one read per device. ``boot``: a path's first connect, which a recent
        initial read already covers."""
        if self._stopped:
            return
        now = self.clock()
        self._reconcile_direct_mutations(now)
        due_at = now + max(0.0, float(delay))
        due_us = self._to_sched_us(due_at)
        ns = self._native_sched
        target = self._pending_boot if boot else self._pending
        for did in dids:
            target.add(did)
            prev = self._deadlines.get(did)
            eff = min(prev[0], due_at) if prev is not None else due_at
            self._deadlines[did] = (eff, 0)
            if ns is not None:
                ns.schedule(did, min(self._to_sched_us(eff), due_us), 0)
        self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))
        self._arm_timer(now)

    def request_many(self, dids: Iterable[str], delay: float = RECONNECT_READ_DELAY_S, *,
                     boot: bool = False, _sleepy_checked: bool = False) -> None:
        """Schedule staggered per-device reads at ``delay + idx * 0.05`` seconds with a single timer."""
        if self._stopped:
            return
        loop = getattr(getattr(self.rt, "hass", None), "loop", None)
        if loop is None:
            self.request(dids, delay=delay, boot=boot)
            return
        now = self.clock()
        self._reconcile_direct_mutations(now)
        base = now + max(0.0, float(delay))
        target = self._pending_boot if boot else self._pending
        ns = self._native_sched
        seen: set[str] = set()
        eligible_batch: list[str] = []
        idx = 0
        for did in dids:
            if did in seen:
                continue
            seen.add(did)
            if not self._eligible(did, boot=boot, now=now, count_skip=True, _sleepy_checked=_sleepy_checked):
                continue
            when_at = base + idx * 0.05
            idx += 1
            target.add(did)
            eligible_batch.append(did)
            prev = self._deadlines.get(did)
            if prev is not None:
                self._deadlines[did] = (min(prev[0], when_at), min(prev[1], 1))
            else:
                self._deadlines[did] = (when_at, 1)
        if ns is not None and eligible_batch:
            ns.schedule_staggered(eligible_batch, self._to_sched_us(base), 50_000, 1)
        self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))
        if self._deadlines:
            self._arm_timer(now)

    def _enqueue_due(self, items: list[tuple[str, int]]) -> None:
        for did, prio in items:
            if did in self._queued_ready:
                self._ready_gen[did] = self._did_gen.get(did, 0)
                if prio == 0:
                    with contextlib.suppress(ValueError):
                        self._stagger_q.remove(did)
                        self._urgent_q.append(did)
                continue
            self._queued_ready.add(did)
            self._ready_gen[did] = self._did_gen.get(did, 0)
            (self._urgent_q if prio == 0 else self._stagger_q).append(did)

    def _on_worker_done(self, task: asyncio.Task[Any]) -> None:
        self._workers.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("read scheduler worker failed: %s", type(exc).__name__)

    def _on_cancelling_worker_done(self, task: asyncio.Task[Any]) -> None:
        self._cancelling_workers.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("read scheduler cancelling worker failed: %s", type(exc).__name__)

    def _ensure_workers(self) -> None:
        for t in list(self._workers):
            if t.done():
                self._workers.discard(t)
        ready_n = len(self._urgent_q) + len(self._stagger_q)
        want = min(READ_CONCURRENCY, ready_n) - len(self._workers)
        for _ in range(max(0, want)):
            t = self.rt._spawn(self._worker_loop())
            if isinstance(t, asyncio.Task):
                self._workers.add(t)
                t.add_done_callback(self._on_worker_done)

    async def _worker_loop(self, *, ignore_stopped: bool = False) -> None:
        while (ignore_stopped or not self._stopped) and (self._urgent_q or self._stagger_q):
            did = self._urgent_q.popleft() if self._urgent_q else self._stagger_q.popleft()
            self._queued_ready.discard(did)
            gen = self._ready_gen.pop(did, self._did_gen.get(did, 0))
            if (
                self._did_gen.get(did, 0) != gen
                or did in (getattr(self.rt, "excluded", ()) or ())
            ):
                continue
            await self._read(did, gen=gen, ignore_stopped=ignore_stopped)

    def _fire(self) -> None:
        self._handle = None
        self._armed_due = None
        if self._stopped:
            return
        due = self._take_due(force_all=False)
        if self._deadlines:
            self._arm_timer(self.clock())
        if due:
            self._enqueue_due(due)
            self._ensure_workers()

    def has_only_cloud_state(self, did: str) -> bool:
        """Return True when every cached OK value for *did* came from ``cloud_http``."""
        hub = getattr(self.rt, "hub", None)
        state = getattr(hub, "_state", None)
        if not isinstance(state, Mapping):
            return False
        dmap = getattr(hub, "_did_values", None)
        if isinstance(dmap, Mapping):
            pairs = dmap.get(did)
            if not pairs:
                return False
            seen = False
            state_get = state.get
            for siid, piid in pairs:
                pv = state_get((did, siid, piid))
                if pv is None or getattr(pv, "code", 0) != 0:
                    continue
                seen = True
                src = getattr(pv, "source", "")
                if src != "cloud_http" and (type(src) is str or kind_str(src) != "cloud_http"):
                    return False
            return seen
        seen = False
        for k, pv in state.items():
            if getattr(k, "did", None) != did or getattr(pv, "code", 0) != 0:
                continue
            seen = True
            src = getattr(pv, "source", "")
            if src != "cloud_http" and (type(src) is str or kind_str(src) != "cloud_http"):
                return False
        return seen

    def mark_read(self, did: str) -> None:
        self.boot_read[did] = self.clock()

    def due(self, did: str) -> bool:
        last = self.last_read.get(did)
        return last is None or self.clock() - last >= READ_MIN_GAP_S

    async def flush(self) -> int:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._armed_due = None
        due = self._take_due(force_all=True)
        if due:
            self._enqueue_due(due)
        total_ready = len(self._urgent_q) + len(self._stagger_q)
        if total_ready:
            slots = min(READ_CONCURRENCY, total_ready)
            await asyncio.gather(*(self._worker_loop(ignore_stopped=True) for _ in range(slots)))
        if self._workers:
            await asyncio.gather(*tuple(self._workers), return_exceptions=True)
        return len(due)

    def _take_due(self, *, force_all: bool = False) -> list[tuple[str, int]]:
        """Extract due entries ordered by priority (urgent first), then deadline."""
        now = self.clock()
        self._reconcile_direct_mutations(now, full=True)
        if not self._deadlines:
            return []
        ns = self._native_sched
        if not force_all and ns is not None and len(ns) == len(self._deadlines):
            popped = ns.pop_due(self._to_sched_us(now) + 1, len(self._deadlines) + 8)
            if not popped:
                return []
            todo_native: list[tuple[str, int]] = []
            for did, prio in popped:
                self._deadlines.pop(did, None)
                is_boot = (did in self._pending_boot) and (did not in self._pending)
                self._pending.discard(did)
                self._pending_boot.discard(did)
                if not self._eligible(did, boot=is_boot, now=now, count_skip=True):
                    continue
                self.last_read[did] = now
                todo_native.append((did, int(prio)))
            self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))
            return todo_native
        due_items = [
            (meta[1], meta[0], did)
            for did, meta in self._deadlines.items()
            if force_all or meta[0] <= now + 1e-6
        ]
        if not due_items:
            return []
        due_items.sort()
        todo: list[tuple[str, int]] = []
        for prio, _due_at, did in due_items:
            self._deadlines.pop(did, None)
            if ns is not None:
                ns.forget(did)
            is_boot = (did in self._pending_boot) and (did not in self._pending)
            self._pending.discard(did)
            self._pending_boot.discard(did)
            if not self._eligible(did, boot=is_boot, now=now, count_skip=True):
                continue
            self.last_read[did] = now
            todo.append((did, prio))
        self._synced_pending_sizes = (len(self._pending), len(self._pending_boot))
        return todo

    async def _read(
        self, did: str, *, gen: int | None = None, ignore_stopped: bool = False
    ) -> None:
        async with self._sem:
            if (
                (not ignore_stopped and self._stopped)
                or (gen is not None and self._did_gen.get(did, 0) != gen)
                or did in (getattr(self.rt, "excluded", ()) or ())
            ):
                return
            self.reads += 1
            try:
                await self.rt.hub.refresh(did)
            except Exception as e:
                _LOG.debug("re-read of %s failed: %s", did, type(e).__name__)
            try:
                self.rt._notify(did, "prop", None)
            except Exception as e:
                _LOG.debug("re-read notify of %s failed: %s", did, type(e).__name__)

    def check_silence(self, push_dids: Iterable[str]) -> list[str]:
        """Devices on a push path quiet for longer than their limit; queued for one read."""
        now = self.clock()
        if now < self._next_silence:
            return []
        self._next_silence = now + SILENCE_CHECK_S
        push_list = list(push_dids)
        push_set = set(push_list)
        hub = getattr(self.rt, "hub", None)
        hub_devs = getattr(hub, "devices", None)
        excluded = getattr(self.rt, "excluded", ()) or ()
        if isinstance(hub_devs, Mapping) and hub_devs:
            stale = [
                d
                for d in (set(self._last_push) | set(self._gaps) | set(self.last_read) | set(self.boot_read))
                if d not in push_set and (d not in hub_devs or d in excluded)
            ]
            for d in stale:
                self.forget(d)
        dev_fn = getattr(hub, "device", None)
        spec_fn = getattr(hub, "spec_for", None)
        quiet = []
        for did in push_list:
            info = dev_fn(did) if callable(dev_fn) else None
            spec = spec_fn(did) if callable(spec_fn) else None
            if info is not None and is_sleepy_or_passive_device(info, spec):
                continue
            heard = max(self._last_push.get(did, -1.0), self.last_read.get(did, -1.0),
                        self.boot_read.get(did, -1.0))
            if heard < 0:
                continue          # never heard and never read: the initial read covers it
            if now - heard >= self.silence_limit(did):
                quiet.append(did)
        if quiet:
            self.request(quiet, delay=0.0)
        return quiet

    def cancel(self) -> None:
        self._stopped = True
        self._pending.clear()
        self._pending_boot.clear()
        self._deadlines.clear()
        self._urgent_q.clear()
        self._stagger_q.clear()
        self._queued_ready.clear()
        self._ready_gen.clear()
        for did in list(self._did_gen):
            self._did_gen[did] += 1
        self._armed_due = None
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        for h in self._stagger_handles:
            h.cancel()
        self._stagger_handles.clear()
        for w in tuple(self._workers):
            if isinstance(w, asyncio.Task) and not w.done():
                self._cancelling_workers.add(w)
                w.add_done_callback(self._on_cancelling_worker_done)
            cancel = getattr(w, "cancel", None)
            if callable(cancel):
                cancel()
        self._workers.clear()

    async def async_stop(self, timeout: float = 2.0) -> None:
        """Cancel pending reads and await active/cancelling worker tasks up to *timeout* seconds."""
        self.cancel()
        pending = [w for w in tuple(self._cancelling_workers) if not w.done()]
        if not pending:
            return
        done, still_pending = await asyncio.wait(pending, timeout=max(0.0, float(timeout)))
        for t in done:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                t.result()
        if still_pending:
            _LOG.debug("%d ReadScheduler worker(s) did not finish within %.2fs", len(still_pending), timeout)
# ---------------------------------------------------------------------- events

def source_timestamp(ev: Any) -> Any:
    """A timestamp the device or hub put into the event, if any."""
    for a in getattr(ev, "args", None) or ():
        if isinstance(a, dict):
            for k in SOURCE_TS_KEYS:
                v = a.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    return v
    return None
def _normalize_event_action(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return {
        "click": "single",
        "double_click": "double",
        "long_press": "long",
    }.get(value, value)

def _unwrap_arg_val(v: Any) -> Any:
    if isinstance(v, (list, tuple)) and len(v) == 1:
        return v[0]
    return v
def _freeze_val(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str, bytes)):
        return v
    if isinstance(v, dict):
        items = [(k, _freeze_val(val)) for k, val in v.items() if k not in _SOURCE_TS_KEY_SET]
        try:
            return tuple(sorted(items))
        except TypeError:
            return tuple((str(k), val) for k, val in items)
    if isinstance(v, (list, tuple)):
        return tuple(_freeze_val(x) for x in v)
    if isinstance(v, set):
        return frozenset(_freeze_val(x) for x in v)
    return repr(v)
def _args_sig(ev: Any) -> Any:
    args = getattr(ev, "args", None)
    if not args:
        return ()
    if isinstance(args, (list, tuple)):
        can_extract_vals = True
        keyed_vals: list[tuple[int, int, Any]] = []
        for idx, item in enumerate(args):
            if isinstance(item, dict):
                if "value" in item:
                    piid = item.get("piid")
                    order = piid if isinstance(piid, int) and not isinstance(piid, bool) else (1_000_000 + idx)
                    keyed_vals.append((order, idx, _freeze_val(_unwrap_arg_val(item["value"]))))
                else:
                    action = item.get("button_action", item.get("action"))
                    if not isinstance(action, str):
                        can_extract_vals = False
                        break
                    keyed_vals.append(
                        (1_000_000 + idx, idx, _normalize_event_action(action))
                    )
            elif item is None or isinstance(item, (bool, int, float, str, bytes)):
                keyed_vals.append((1_000_000 + idx, idx, item))
            else:
                can_extract_vals = False
                break
        if can_extract_vals and keyed_vals:
            keyed_vals.sort(key=lambda t: (t[0], t[1]))
            return tuple(v for _, _, v in keyed_vals)
    frozen = [f for a in args if (f := _freeze_val(a)) != ()]
    if not frozen:
        return ()
    try:
        return tuple(sorted(frozen))
    except TypeError:
        return tuple(frozen)
def _event_source_tag(ev: Any, src: str) -> str:
    orig = getattr(ev, "origin", None)
    if isinstance(orig, str) and orig:
        return f"{src}@{orig}" if src else orig
    return src
_NATIVE_EVENT_GATE_CLS: Any = False
def _get_native_event_gate_cls() -> Any:
    global _NATIVE_EVENT_GATE_CLS
    if _NATIVE_EVENT_GATE_CLS is False:
        try:
            from ..native import get_native_core

            _NATIVE_EVENT_GATE_CLS = getattr(get_native_core(), "NativeEventGate", None)
        except Exception:
            _NATIVE_EVENT_GATE_CLS = None
        if not callable(_NATIVE_EVENT_GATE_CLS):
            _NATIVE_EVENT_GATE_CLS = None
    return _NATIVE_EVENT_GATE_CLS
class _NativeGateCapView:
    """Zero-RAM bounded size proxy exposing Rust `NativeEventGate` ring occupancy to soak diagnostics."""

    __slots__ = ("_len_fn", "_clear_fn")

    def __init__(self, len_fn: Callable[[], int], clear_fn: Callable[[], None]) -> None:
        self._len_fn = len_fn
        self._clear_fn = clear_fn

    def __len__(self) -> int:
        return int(self._len_fn())

    def __bool__(self) -> bool:
        return int(self._len_fn()) > 0

    def clear(self) -> None:
        self._clear_fn()
class EventGate:
    """Decides whether a bus event is new via Rust `NativeEventGate`, dropping replays and cross-path duplicates."""

    def __init__(self, watch: PathWatch, clock: Callable[[], float] = _default_clock) -> None:
        self.watch = watch
        self.clock = clock
        self.dropped = collections.Counter()
        self._base_recent: collections.OrderedDict[
            tuple[Any, Any, Any], tuple[str, float, bool, Any]
        ] = collections.OrderedDict()
        # Source timestamps/counters remain meaningful across reconnects, unlike
        # Event.ts which is the fresh local receive time. Keep a bounded high-water
        # mark so a retained event cannot become new after the short identity cache
        # expires.
        self._source_watermarks: collections.OrderedDict[tuple[Any, Any, Any], float] = (
            collections.OrderedDict()
        )
        gate_cls = _get_native_event_gate_cls()
        self._native_gate = (
            gate_cls(EVENT_KEEP, EVENT_TTL_S, CROSS_PATH_WINDOW_S)
            if gate_cls is not None
            else None
        )
        if self._native_gate is not None:
            def _clear_all() -> None:
                self._native_gate.clear()
                self._base_recent.clear()
                self._source_watermarks.clear()

            self._seen: Any = _NativeGateCapView(self._native_gate.seen_len, _clear_all)
            self._recent: Any = _NativeGateCapView(self._native_gate.recent_len, _clear_all)
        else:
            self._seen = collections.OrderedDict()
            self._recent = collections.OrderedDict()

    def _record_base_recent(
        self,
        base_key: tuple[Any, Any, Any],
        src_tag: str,
        now: float,
        is_empty: bool,
        arg_sig: Any,
    ) -> None:
        self._base_recent[base_key] = (src_tag, now, is_empty, arg_sig)
        self._base_recent.move_to_end(base_key)
        cut = now - CROSS_PATH_WINDOW_S
        while self._base_recent and (
            len(self._base_recent) > EVENT_KEEP or next(iter(self._base_recent.values()))[1] < cut
        ):
            self._base_recent.popitem(last=False)

    def _record_source_watermark(self, base_key: tuple[Any, Any, Any], source_stamp: float) -> None:
        self._source_watermarks[base_key] = source_stamp
        self._source_watermarks.move_to_end(base_key)
        while len(self._source_watermarks) > EVENT_KEEP:
            self._source_watermarks.popitem(last=False)

    def admit(self, ev: Any) -> bool:
        now = float(self.clock())
        src = kind_str(ev.source) if getattr(ev, "source", None) is not None else ""
        src_tag = _event_source_tag(ev, src)
        raw_ts = getattr(ev, "ts", None)
        ts_num = (
            float(raw_ts)
            if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) and math.isfinite(raw_ts)
            else None
        )
        bound = self.watch.replay_bound(src) if src else None
        sts = source_timestamp(ev)
        base_key = (ev.did, ev.siid, ev.eiid)
        source_stamp = (
            float(sts)
            if isinstance(sts, (int, float)) and not isinstance(sts, bool) and math.isfinite(sts)
            else None
        )
        previous_source_stamp = self._source_watermarks.get(base_key)
        if (
            source_stamp is not None
            and previous_source_stamp is not None
            and source_stamp <= previous_source_stamp
        ):
            self.dropped["replay"] += 1
            return False
        asig = _args_sig(ev)
        bprev = self._base_recent.get(base_key)
        semantic_window = (
            UNIDENTIFIED_CROSS_PATH_WINDOW_S
            if source_stamp is None
            and asig
            and all(isinstance(value, str) for value in asig)
            else CROSS_PATH_WINDOW_S
        )
        ng = self._native_gate
        if ng is not None:
            if bound is not None and ts_num is not None and ts_num < bound:
                self.dropped["replay"] += 1
                return False
            if (
                bprev is not None
                and bprev[0] != src_tag
                and (now - bprev[1]) < semantic_window
                and (not asig or bprev[2] or bprev[3] == asig)
            ):
                self.dropped["other_path"] += 1
                return False
            ident_tail = repr(sts) if sts is not None else f"{src_tag}:{raw_ts!r}"
            ident_key = f"{ev.did}|{ev.siid}|{ev.eiid}|{ident_tail}"
            sig_key = (
                f"{ev.did}|{ev.siid}|{ev.eiid}|{asig!r}"
                if source_stamp is not None
                else f"{ev.did}|{ev.siid}|{ev.eiid}|unidentified:{src_tag}:{now!r}"
            )
            verdict = ng.admit(now, src_tag, ident_key, sig_key, ts_num, float(bound) if bound is not None else None)
            if verdict == 0:
                self._record_base_recent(base_key, src_tag, now, not bool(asig), asig)
                if source_stamp is not None:
                    self._record_source_watermark(base_key, source_stamp)
                return True
            if verdict == 1:
                self.dropped["replay"] += 1
            elif verdict == 2:
                self.dropped["duplicate"] += 1
            else:
                self.dropped["other_path"] += 1
            return False

        if bound is not None and ts_num is not None and ts_num < bound:
            self.dropped["replay"] += 1
            return False
        ident = (ev.did, ev.siid, ev.eiid, sts if sts is not None else (src_tag, raw_ts))
        if ident in self._seen:
            self.dropped["duplicate"] += 1
            return False
        if (
            bprev is not None
            and bprev[0] != src_tag
            and (now - bprev[1]) < semantic_window
            and (not asig or bprev[2] or bprev[3] == asig)
        ):
            self.dropped["other_path"] += 1
            return False
        sig = (ev.did, ev.siid, ev.eiid, asig)
        prev = self._recent.get(sig)
        if prev is not None and prev[0] != src_tag and now - prev[1] < semantic_window:
            self.dropped["other_path"] += 1
            return False
        self._recent[sig] = (src_tag, now)
        self._recent.move_to_end(sig)
        self._seen[ident] = now
        self._record_base_recent(base_key, src_tag, now, not bool(asig), asig)
        if source_stamp is not None:
            self._record_source_watermark(base_key, source_stamp)
        self._trim(now)
        return True

    def _trim(self, now: float) -> None:
        if self._native_gate is not None:
            return
        cut = now - CROSS_PATH_WINDOW_S
        while self._seen and (len(self._seen) > EVENT_KEEP
                              or now - next(iter(self._seen.values())) > EVENT_TTL_S):
            self._seen.popitem(last=False)
        while self._recent and (len(self._recent) > EVENT_KEEP
                                or next(iter(self._recent.values()))[1] < cut):
            self._recent.popitem(last=False)
# ---------------------------------------------------------------------- repair issues

class IssueTracker:
    """HA repair issues that delete themselves when the cause clears."""

    def __init__(self, hass: Any, domain: str) -> None:
        self.hass = hass
        self.domain = domain
        self.active: dict[str, dict[str, str]] = {}
        self._cleared: set[str] = set()

    def raise_issue(self, issue_id: str, placeholders: dict[str, str] | None = None,
                    severity: str = "error") -> None:
        ph = dict(placeholders or {})
        self._cleared.discard(issue_id)
        if self.active.get(issue_id) == ph:
            return
        from homeassistant.helpers import issue_registry as ir

        self.active[issue_id] = ph
        ir.async_create_issue(
            self.hass, self.domain, issue_id, is_fixable=False, is_persistent=False,
            severity=getattr(ir.IssueSeverity, severity.upper(), ir.IssueSeverity.ERROR),
            translation_key=issue_id, translation_placeholders=ph or None)

    def clear(self, issue_id: str) -> None:
        was_active = self.active.pop(issue_id, None) is not None
        if not was_active and issue_id in self._cleared:
            return
        self._cleared.add(issue_id)
        from homeassistant.helpers import issue_registry as ir

        ir.async_delete_issue(self.hass, self.domain, issue_id)

    def clear_all(self) -> None:
        for issue_id in list(self.active):
            self.clear(issue_id)
def cert_renewal_error(t: Any) -> str:
    """Why the central hub client cert could not be renewed, or ``""``.

    Read from what the central transport exposes: ``cert_renew_error`` (text) or
    ``health.state == "cert_error"``."""
    err = getattr(t, "cert_renew_error", None)
    if isinstance(err, str) and err:
        return err[:200]
    if str(getattr(getattr(t, "health", None), "state", "") or "") == "cert_error":
        return str(getattr(t.health, "last_error", "") or "certificate error")[:200]
    return ""


class Supervisor:
    """Owns the timer and wires the parts above into the runtime."""

    def __init__(self, rt: Any, domain: str, clock: Callable[[], float] = _default_clock) -> None:
        self.rt = rt
        self.clock = clock
        self.watch = PathWatch(clock)
        self.reads = ReadScheduler(rt, clock)
        self.events = EventGate(self.watch, clock)
        self.issues = IssueTracker(rt.hass, domain)
        self._handle: asyncio.TimerHandle | None = None
        self._due: float = 0.0                # clock() the pending tick is due at
        self._quiet = 0                       # consecutive looks with every path up and nothing queued
        self._stopped = False
        self.cert_error: str = ""             # set by report_cert_renewal()
        # id(transport) -> (transport, unsubscribe or None when the path cannot notify)
        self._subs: dict[int, tuple[Any, Callable[[], None] | None]] = {}
        self._path_ids: tuple[int, ...] = ()
        self._polled = True                   # some path cannot notify: keep the polling timer
        self._look_handle: asyncio.Handle | None = None
        self._loop_thread = threading.get_ident()
        self.looks = 0                        # looks at all paths (timer or health change)
        self._central_notice_active = False

    def _central_notice_id(self) -> str:
        entry_id = str(getattr(getattr(self.rt, "entry", None), "entry_id", "") or "")
        return f"{self.issues.domain}_{ISSUE_CENTRAL}_{entry_id}" if entry_id else f"{self.issues.domain}_{ISSUE_CENTRAL}"

    def _show_central_notice(self, down_count: int) -> None:
        if self._central_notice_active:
            return
        hass = getattr(self.rt, "hass", None)
        if hass is None or not hasattr(hass, "data"):
            return
        try:
            from homeassistant.components import persistent_notification as pn

            lang = str(getattr(self.rt, "language", "") or "").lower()
            if lang.startswith("zh"):
                title = "UniHome 中枢离线提醒"
                msg = f"检测到 {down_count} 个小米硬件中枢已离线超过 1 分钟，设备已自动切换其他可用通道；中枢恢复在线后此通知将自动清除。"
            else:
                title = "Xiaomi central hub unreachable"
                msg = (
                    f"{down_count} Xiaomi central hub(s) unreachable for over 1 minute. "
                    "UniHome is using fallback paths; this notice dismisses automatically on reconnect."
                )
            pn.async_create(hass, msg, title=title, notification_id=self._central_notice_id())
            self._central_notice_active = True
        except Exception:
            pass

    def _dismiss_central_notice(self) -> None:
        if not self._central_notice_active:
            return
        self._central_notice_active = False
        hass = getattr(self.rt, "hass", None)
        if hass is None or not hasattr(hass, "data"):
            return
        try:
            from homeassistant.components import persistent_notification as pn

            pn.async_dismiss(hass, self._central_notice_id())
        except Exception:
            pass

    def start(self) -> None:
        self._stopped = False
        self.reads._stopped = False
        self._loop_thread = threading.get_ident()      # start() runs on the HA loop
        self.tick()

    def stop(self) -> None:
        self._stopped = True
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        if self._look_handle is not None:
            self._look_handle.cancel()
            self._look_handle = None
        for _t, unsub in self._subs.values():
            if unsub is not None:
                with contextlib.suppress(Exception):
                    unsub()
        self._subs.clear()
        self._path_ids = ()
        self._polled = True
        self.reads.cancel()
        self._dismiss_central_notice()

    async def async_stop(self, timeout: float = 2.0) -> None:
        """Stop timers/subscriptions and await active ReadScheduler workers up to *timeout* seconds."""
        self.stop()
        await self.reads.async_stop(timeout=timeout)

    # -- health-change subscriptions

    def _sync_paths(self, paths: list[tuple[str, Any]]) -> None:
        """Subscribe to paths that joined the router, drop the ones that left."""
        path_ids = tuple(id(t) for _, t in paths)
        if path_ids == self._path_ids:
            return
        self._path_ids = path_ids
        current: dict[int, Any] = {id(t): t for _, t in paths}
        for key in [k for k in self._subs if k not in current]:
            t, unsub = self._subs.pop(key)
            self.watch.forget(t)
            if unsub is not None:
                with contextlib.suppress(Exception):
                    unsub()
        polled = False
        for key, t in current.items():
            if key not in self._subs:
                unsub = None
                sub = getattr(t, "on_health_change", None)
                if callable(sub):
                    try:
                        unsub = sub(self._on_health)
                    except Exception:
                        unsub = None
                self._subs[key] = (t, unsub if callable(unsub) else None)
            if self._subs[key][1] is None:
                polled = True
        self._polled = polled

    def _on_health(self, t: Any, field: str) -> None:
        """``Transport.on_health_change`` callback: note a connect/drop now, look soon."""
        if self._stopped:
            return
        if threading.get_ident() != self._loop_thread:   # written from another thread: hop over
            with contextlib.suppress(RuntimeError):
                self.rt.hass.loop.call_soon_threadsafe(self._on_health, t, field)
            return
        if field in ("connected", "health"):
            self.watch.note(t)
        hook = getattr(self.rt, "_on_path_health", None)
        if callable(hook):
            try:
                hook(t)
            except Exception:
                _LOG.debug("path health hook failed", exc_info=True)
        self.look_soon()

    def look_soon(self) -> None:
        """Look at every path on the next loop turn (one look for a burst of changes)."""
        if self._stopped or self._look_handle is not None:
            return
        self._look_handle = self.rt.hass.loop.call_soon(self._look)

    def _look(self) -> None:
        self._look_handle = None
        if self._stopped:
            return
        try:
            self._tick()
        except Exception:
            _LOG.exception("supervisor tick failed")
        if self._stopped or self._polled:
            return                           # the polling timer keeps its own rhythm
        if self._handle is not None:
            self._handle.cancel()
        self._schedule(self._event_delay())

    def _event_delay(self) -> float:
        """Next deadline when every path notifies: the silence check, or the moment a down
        active central hub passes its grace period."""
        now = self.clock()
        due = self.reads._next_silence
        if self.watch._down_since:
            for t in self._active_central(self.rt._router_transports()):
                since = self.watch.down_since(t)
                if since is not None and since + CENTRAL_DOWN_GRACE_S > now:
                    due = min(due, since + CENTRAL_DOWN_GRACE_S)
        return max(0.0, due - now)

    def tick(self) -> None:
        self._handle = None
        if self._stopped:
            return
        try:
            self._tick()
        except Exception:
            _LOG.exception("supervisor tick failed")
        if not self._stopped:
            self._schedule(self._next_delay())

    def _schedule(self, delay: float) -> None:
        self._due = self.clock() + delay
        self._handle = self.rt.hass.loop.call_later(delay, self.tick)

    def _next_delay(self) -> float:
        """``TICK_S`` unless the home has been quiet: every path up for ``CALM_AFTER`` looks and
        no read queued. Then the slow interval, but never past the silence check's deadline.
        When every path notifies its health changes: only the deadlines (:meth:`_event_delay`)."""
        if not self._polled:
            self._quiet = 0
            return self._event_delay()
        reads = self.reads
        quiet = (
            self.watch.all_up()
            and not reads._pending
            and not reads._pending_boot
        )
        self._quiet = self._quiet + 1 if quiet else 0
        if self._quiet < CALM_AFTER:
            return TICK_S
        return min(CALM_TICK_S, max(TICK_S, reads._next_silence - self.clock()))

    def wake(self) -> None:
        """Something changed (a device, its availability, a device list): look again within
        ``TICK_S``. A no-op while the fast interval runs, before start, or in calm event-driven
        mode when transport paths have not changed."""
        h = self._handle
        if h is None or self._stopped:
            return
        if not self._polled:
            cur_path_ids = tuple(id(t) for _, t in self.rt._router_transports())
            if cur_path_ids == self._path_ids:
                return
        self._quiet = 0
        if self._due - self.clock() <= TICK_S:
            return
        h.cancel()
        self._schedule(TICK_S)

    @staticmethod
    def _central(paths: list[tuple[str, Any]]) -> list[Any]:
        return [t for _, t in paths if kind_str(getattr(t, "kind", "")) == "central_mips"]

    @staticmethod
    def _active_central_from(central: Iterable[Any]) -> list[Any]:
        return [
            t for t in central
            if not getattr(t, "idle_hub", False)
            and str(getattr(getattr(t, "health", None), "state", "") or "") not in ("disabled", "waiting_certs")
        ]

    def _active_central(self, paths: list[tuple[str, Any]]) -> list[Any]:
        return self._active_central_from(self._central(paths))

    def _tick(self) -> None:
        rt = self.rt
        paths = rt._router_transports()
        self.looks += 1
        self._sync_paths(paths)
        for t, first in self.watch.observe(paths):
            self.on_path_back(t, boot=first)
        central: list[Any] = []
        conflicts_set: set[str] = set()
        push_kinds: set[str] = set()
        for _, t in paths:
            k = kind_str(getattr(t, "kind", ""))
            if k == "central_mips":
                central.append(t)
            elif k == "esphome_mesh":
                for c in getattr(getattr(t, "pool", None), "subscription_conflicts", None) or ():
                    if c:
                        conflicts_set.add(str(c))
            if getattr(t, "supports_push", False):
                push_kinds.add(k)
        active_central = self._active_central_from(central) if central else []
        if active_central:
            down = [t for t in active_central if self.watch.down_for(t) >= CENTRAL_DOWN_GRACE_S]
            if down and len(down) == len(active_central):
                self.issues.raise_issue(ISSUE_CENTRAL, {"count": str(len(down))})
                self._show_central_notice(len(down))
            else:
                self.issues.clear(ISSUE_CENTRAL)
                self._dismiss_central_notice()
        else:
            self.issues.clear(ISSUE_CENTRAL)
            self._dismiss_central_notice()
        cert = self.cert_error or next((e for e in (cert_renewal_error(t) for t in central) if e), "")
        if cert:
            self.issues.raise_issue(ISSUE_CERT, {"error": cert})
        else:
            self.issues.clear(ISSUE_CERT)
        if conflicts_set:
            self.issues.raise_issue(
                ISSUE_ESPHOME_CONFLICT,
                {"proxies": ", ".join(sorted(conflicts_set))},
                severity="warning",
            )
        else:
            self.issues.clear(ISSUE_ESPHOME_CONFLICT)
        if self.clock() >= self.reads._next_silence:
            self.reads.check_silence(self._push_dids_for_kinds(push_kinds))

    def _push_dids(self, paths: list[tuple[str, Any]]) -> list[str]:
        return self._push_dids_for_kinds({kind_str(t.kind) for _, t in paths if getattr(t, "supports_push", False)})

    def _push_dids_for_kinds(self, push: set[str]) -> list[str]:
        if not push:
            return []
        excluded = getattr(self.rt, "excluded", ())
        sources_fn = self.rt.hub.sources
        out = []
        for did in self.rt.hub.devices:
            if did in excluded:
                continue
            for s in sources_fn(did):
                if kind_str(s) in push:
                    out.append(did)
                    break
        return out

    def on_path_back(self, t: Any, *, boot: bool = False) -> None:
        excluded = getattr(self.rt, "excluded", ())
        hub = self.rt.hub
        hub_devs = getattr(hub, "devices", None) or {}
        dev_fn = getattr(hub, "device", None)
        spec_fn = getattr(hub, "spec_for", None)
        dids: list[str] = []
        any_can_reach = False
        for did in hub_devs:
            if did in excluded:
                continue
            try:
                if not t.can_reach(did):
                    continue
            except Exception:
                continue
            any_can_reach = True
            info = dev_fn(did) if callable(dev_fn) else hub_devs.get(did)
            spec = spec_fn(did) if callable(spec_fn) else None
            if info is not None and is_sleepy_or_passive_device(info, spec):
                continue
            dids.append(did)
        if not any_can_reach and (callable(getattr(t, "push_dids", None)) or hasattr(t, "_watched")):
            push_fn = getattr(t, "push_dids", None)
            try:
                watched = set(push_fn()) if callable(push_fn) else set(getattr(t, "_watched", ()) or ())
            except Exception:
                watched = set()
            for did in hub_devs:
                if did in excluded or did not in watched:
                    continue
                info = dev_fn(did) if callable(dev_fn) else hub_devs.get(did)
                spec = spec_fn(did) if callable(spec_fn) else None
                if info is not None and is_sleepy_or_passive_device(info, spec):
                    continue
                dids.append(did)
        if not boot:
            _LOG.info("%s is back: re-reading %d device(s)", kind_str(t.kind), len(dids))
        if not dids:
            return
        if kind_str(getattr(t, "kind", "")) in _LOCAL_DIRECT_KINDS:
            upgrade_dids: list[str] = []
            regular_dids: list[str] = []
            for d in dids:
                if self.reads.has_only_cloud_state(d):
                    upgrade_dids.append(d)
                else:
                    regular_dids.append(d)
            if upgrade_dids:
                for d in upgrade_dids:
                    self.reads.last_read.pop(d, None)
                    self.reads.boot_read.pop(d, None)
                self.reads.request_many(upgrade_dids, boot=False, _sleepy_checked=True)
            if regular_dids:
                self.reads.request_many(regular_dids, boot=boot, _sleepy_checked=True)
            return
        self.reads.request_many(dids, boot=boot, _sleepy_checked=True)

    def report_cert_renewal(self, ok: bool, reason: str = "") -> None:
        self.cert_error = "" if ok else (reason or "renewal failed")[:200]
        if ok:
            self.issues.clear(ISSUE_CERT)
        else:
            self.issues.raise_issue(ISSUE_CERT, {"error": self.cert_error})

    def stats(self) -> dict[str, Any]:
        return {"reconnects": dict(self.watch.reconnects), "extra_reads": self.reads.reads,
                "reads_skipped": self.reads.skipped, "events_dropped": dict(self.events.dropped),
                "issues": sorted(self.issues.active)}
