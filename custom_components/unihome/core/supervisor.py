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
import collections
import contextlib
import logging
import statistics
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .stack_adapter import kind_str

_LOG = logging.getLogger(__name__)
_LOCAL_DIRECT_KINDS = frozenset({"miio_lan", "central_mips", "gateway_root", "xiaomihub"})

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
CROSS_PATH_WINDOW_S = 1.0       # same event over a second path within this window = duplicate
SOURCE_TS_KEYS = ("timestamp", "ts", "time", "source_ts")

CENTRAL_DOWN_GRACE_S = 60.0     # central hub must be gone this long before an issue shows

ISSUE_LOGIN = "login_expired"
ISSUE_CENTRAL = "central_unreachable"
ISSUE_CERT = "cert_renewal_failed"
ISSUE_ESPHOME_CONFLICT = "esphome_ble_conflict"


# ---------------------------------------------------------------------- paths

class PathWatch:
    """Edge detector over ``transport.health.connected``, one record per transport instance."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._up: dict[int, bool] = {}
        self._down_seen: dict[int, float] = {}       # last tick that saw the instance down
        self._down_since: dict[int, float] = {}      # first tick of the current outage
        self._kind_of: dict[int, str] = {}
        self._ever_up: set[int] = set()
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

    def __init__(self, rt: Any, clock: Callable[[], float] = time.monotonic) -> None:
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
        self._stopped = False
        self._next_silence = clock() + SILENCE_CHECK_S
        self.reads = 0
        self.skipped = 0
        self._sem = asyncio.Semaphore(READ_CONCURRENCY)

    def forget(self, did: str) -> None:
        """Drop per-DID read and push-gap state when a device is excluded or removed."""
        self.last_read.pop(did, None)
        self._last_push.pop(did, None)
        self._gaps.pop(did, None)
        self._pending.discard(did)
        self._pending_boot.discard(did)
        self.boot_read.pop(did, None)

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
        gap = self.usual_gap(did)
        if gap is None:
            return SILENCE_NO_HISTORY_S
        return max(SILENCE_MIN_S, SILENCE_FACTOR * gap)

    # -- scheduling

    def _eligible(self, did: str, *, boot: bool = False, now: float | None = None,
                  count_skip: bool = True) -> bool:
        clk = self.clock() if now is None else now
        if boot:
            seen = self.boot_read.get(did)
            if seen is not None and clk - seen < READ_MIN_GAP_S:
                return False
        info = self.rt.hub.device(did)
        if info is None or did in self.rt.excluded or (
            info.online is False and not did.startswith(("blt.", "proxy."))
        ):
            return False
        if self.rt.hub.spec_for(did) is None:
            return False
        if not self.due(did):
            if count_skip:
                self.skipped += 1
            return False
        return True

    def request(self, dids: Iterable[str], delay: float = RECONNECT_READ_DELAY_S, *,
                boot: bool = False) -> None:
        """Queue one read per device. ``boot``: a path's first connect, which a recent
        initial read already covers."""
        if self._stopped:
            return
        (self._pending_boot if boot else self._pending).update(dids)
        if (self._pending or self._pending_boot) and self._handle is None:
            self._handle = self.rt.hass.loop.call_later(delay, self._fire)

    def request_many(self, dids: Iterable[str], delay: float = RECONNECT_READ_DELAY_S, *,
                     boot: bool = False) -> None:
        """Schedule staggered per-device reads at ``delay + idx * 0.05`` seconds."""
        if self._stopped:
            return
        loop = getattr(getattr(self.rt, "hass", None), "loop", None)
        if loop is None:
            self.request(dids, delay=delay, boot=boot)
            return
        pending = self._pending_boot if boot else self._pending
        now = self.clock()
        idx = 0
        for did in dids:
            if not self._eligible(did, boot=boot, now=now, count_skip=True):
                continue
            pending.add(did)
            when = max(0.0, float(delay)) + idx * 0.05
            idx += 1
            handle_box: list[asyncio.TimerHandle | None] = [None]

            def _fire_one(
                d: str = did,
                is_boot: bool = boot,
                box: list[asyncio.TimerHandle | None] = handle_box,
            ) -> None:
                h = box[0]
                if h is not None:
                    self._stagger_handles.discard(h)
                (self._pending_boot if is_boot else self._pending).discard(d)
                if self._stopped:
                    return
                if not self._eligible(d, boot=is_boot, count_skip=True):
                    return
                self.last_read[d] = self.clock()
                self.rt._spawn(self._read(d))

            h = loop.call_later(when, _fire_one)
            handle_box[0] = h
            self._stagger_handles.add(h)

    def _fire(self) -> None:
        self._handle = None
        if self._stopped:
            return
        # pick the devices here, so a batch that turns out empty (a path's boot connect right
        # after the initial reads) costs no task and no extra loop wakeups
        todo = self._take()
        if todo:
            self.rt._spawn(self._read_all(todo))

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
        todo = self._take()
        await self._read_all(todo)
        return len(todo)

    async def _read_all(self, todo: list[str]) -> None:
        if todo:
            await asyncio.gather(*(self._read(d) for d in todo))

    def _take(self) -> list[str]:
        """Empty the queue; the devices that are due for a read (marked as read now)."""
        for h in self._stagger_handles:
            h.cancel()
        self._stagger_handles.clear()
        if not self._pending and not self._pending_boot:
            return []
        boot = self._pending_boot - self._pending
        dids = sorted(self._pending | self._pending_boot)
        self._pending, self._pending_boot = set(), set()
        now = self.clock()
        todo = []
        for did in dids:
            if not self._eligible(did, boot=(did in boot), now=now, count_skip=True):
                continue
            self.last_read[did] = now
            todo.append(did)
        return todo

    async def _read(self, did: str) -> None:
        async with self._sem:
            self.reads += 1
            try:
                await self.rt.hub.refresh(did)
            except Exception as e:
                _LOG.debug("re-read of %s failed: %s", did, type(e).__name__)
            self.rt._notify(did, "prop", None)

    def check_silence(self, push_dids: Iterable[str]) -> list[str]:
        """Devices on a push path quiet for longer than their limit; queued for one read."""
        now = self.clock()
        if now < self._next_silence:
            return []
        self._next_silence = now + SILENCE_CHECK_S
        push_list = list(push_dids)
        push_set = set(push_list)
        hub_devs = getattr(getattr(self.rt, "hub", None), "devices", None)
        excluded = getattr(self.rt, "excluded", ()) or ()
        if isinstance(hub_devs, Mapping) and hub_devs:
            stale = [
                d
                for d in (set(self._last_push) | set(self._gaps) | set(self.last_read) | set(self.boot_read))
                if d not in push_set and (d not in hub_devs or d in excluded)
            ]
            for d in stale:
                self.forget(d)
        quiet = []
        for did in push_list:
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
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        for h in self._stagger_handles:
            h.cancel()
        self._stagger_handles.clear()


# ---------------------------------------------------------------------- events

def source_timestamp(ev: Any) -> Any:
    """A timestamp the device or hub put into the event, if any."""
    for a in getattr(ev, "args", None) or ():
        if isinstance(a, dict):
            for k in SOURCE_TS_KEYS:
                v = a.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return v
    return None


def _freeze_val(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str, bytes)):
        return v
    if isinstance(v, dict):
        try:
            return tuple(sorted((k, _freeze_val(val)) for k, val in v.items()))
        except TypeError:
            return tuple((str(k), _freeze_val(val)) for k, val in v.items())
    if isinstance(v, (list, tuple)):
        return tuple(_freeze_val(x) for x in v)
    if isinstance(v, set):
        return frozenset(_freeze_val(x) for x in v)
    return repr(v)


def _args_sig(ev: Any) -> Any:
    args = getattr(ev, "args", None)
    if not args:
        return ()
    try:
        return tuple(sorted(_freeze_val(a) for a in args))
    except TypeError:
        return tuple(_freeze_val(a) for a in args)


class EventGate:
    """Decides whether a bus event is new, dropping reconnect replays and cross-path duplicates.

    Drops an event whose ``(did, siid, eiid, timestamp)`` has already been admitted (using the
    source timestamp when present, otherwise the transport timestamp), an event stamped before
    its path kind's replay bound, or a duplicate args signature from another path within
    ``CROSS_PATH_WINDOW_S``."""

    def __init__(self, watch: PathWatch, clock: Callable[[], float] = time.monotonic) -> None:
        self.watch = watch
        self.clock = clock
        self._seen: collections.OrderedDict[tuple, float] = collections.OrderedDict()
        self._recent: collections.OrderedDict[tuple, tuple[str, float]] = collections.OrderedDict()
        self.dropped = collections.Counter()

    def admit(self, ev: Any) -> bool:
        now = self.clock()
        src = kind_str(ev.source) if getattr(ev, "source", None) is not None else ""
        ts = getattr(ev, "ts", None)
        bound = self.watch.replay_bound(src) if src else None
        if bound is not None and isinstance(ts, (int, float)) and ts < bound:
            self.dropped["replay"] += 1
            return False
        sts = source_timestamp(ev)
        ident = (ev.did, ev.siid, ev.eiid, sts if sts is not None else (src, ts))
        if ident in self._seen:
            self.dropped["duplicate"] += 1
            return False
        sig = (ev.did, ev.siid, ev.eiid, _args_sig(ev))
        prev = self._recent.get(sig)
        if prev is not None and prev[0] != src and now - prev[1] < CROSS_PATH_WINDOW_S:
            self.dropped["other_path"] += 1
            return False
        self._recent[sig] = (src, now)
        self._recent.move_to_end(sig)
        self._seen[ident] = now
        self._trim(now)
        return True

    def _trim(self, now: float) -> None:
        while self._seen and (len(self._seen) > EVENT_KEEP
                              or now - next(iter(self._seen.values())) > EVENT_TTL_S):
            self._seen.popitem(last=False)
        cut = now - CROSS_PATH_WINDOW_S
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
        try:
            from homeassistant.helpers import issue_registry as ir
        except ImportError:
            return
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
        try:
            from homeassistant.helpers import issue_registry as ir
        except ImportError:
            return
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

    def __init__(self, rt: Any, domain: str, clock: Callable[[], float] = time.monotonic) -> None:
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
            and not getattr(reads, "_stagger_handles", None)
        )
        self._quiet = self._quiet + 1 if quiet else 0
        if self._quiet < CALM_AFTER:
            return TICK_S
        return min(CALM_TICK_S, max(TICK_S, reads._next_silence - self.clock()))

    def wake(self) -> None:
        """Something changed (a device, its availability, a device list): look again within
        ``TICK_S``. A no-op while the fast interval runs or before start."""
        self._quiet = 0
        h = self._handle
        if h is None or self._stopped or self._due - self.clock() <= TICK_S:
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
        elif central:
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
        dids = []
        for did in self.rt.hub.devices:
            if did in excluded:
                continue
            try:
                if t.can_reach(did):
                    dids.append(did)
            except Exception:
                continue
        if not boot:
            _LOG.info("%s is back: re-reading %d device(s)", kind_str(t.kind), len(dids))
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
                self.reads.request_many(upgrade_dids, boot=False)
            if regular_dids:
                self.reads.request_many(regular_dids, boot=boot)
            return
        self.reads.request_many(dids, boot=boot)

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
