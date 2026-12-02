"""Keeps HA's view of the devices honest while paths come and go.

One small timer (``TICK_S``) watches every router path's health. From what it sees:

* :class:`PathWatch` notices a path that came back and remembers when it was last seen down;
* :class:`ReadScheduler` re-reads devices after a reconnect and devices that went quiet for
  far longer than usual, never more than once a minute per device (P0-2);
* :class:`EventGate` drops events a path replays after it reconnects, and the same event
  arriving twice over two paths (P0-3);
* :class:`IssueTracker` raises and clears HA repair issues, with a grace period for flaps (P0-6).

Nothing here sends anything by itself except :meth:`ReadScheduler.flush`, which goes through
``hub.refresh`` like any other read.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import statistics
import time
from collections.abc import Callable, Iterable
from typing import Any

from .stack_adapter import kind_str

_LOG = logging.getLogger(__name__)

TICK_S = 1.0                    # path health check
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

EVENT_KEEP = 1024               # remembered event identities
EVENT_TTL_S = 3600.0
CROSS_PATH_WINDOW_S = 1.0       # same event over a second path within this window = duplicate
SOURCE_TS_KEYS = ("timestamp", "ts", "time", "source_ts")

CENTRAL_DOWN_GRACE_S = 60.0     # central hub must be gone this long before an issue shows

ISSUE_LOGIN = "login_expired"
ISSUE_CENTRAL = "central_unreachable"
ISSUE_CERT = "cert_renewal_failed"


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
        # kind -> last tick at which *every* instance of that kind was down
        self.kind_down_seen: dict[str, float] = {}

    def observe(self, transports: Iterable[tuple[str, Any]]) -> list[tuple[Any, bool]]:
        """Record one look at every path.

        Returns ``(transport, first)`` for each path that is up now and was down at the last
        look; ``first`` is true when the path had never been up before (its boot connect)."""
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
        self._next_silence = clock() + SILENCE_CHECK_S
        self.reads = 0
        self.skipped = 0
        self._sem = asyncio.Semaphore(READ_CONCURRENCY)

    # -- input

    def note_push(self, did: str) -> None:
        now = self.clock()
        last = self._last_push.get(did)
        if last is not None and now - last < REPORT_MERGE_S:
            self._last_push[did] = now
            return
        if last is not None:
            self._gaps.setdefault(did, collections.deque(maxlen=GAP_SAMPLES)).append(now - last)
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

    def request(self, dids: Iterable[str], delay: float = RECONNECT_READ_DELAY_S, *,
                boot: bool = False) -> None:
        """Queue one read per device. ``boot``: a path's first connect, which a recent
        initial read already covers."""
        (self._pending_boot if boot else self._pending).update(dids)
        if (self._pending or self._pending_boot) and self._handle is None:
            self._handle = self.rt.hass.loop.call_later(delay, self._fire)

    def _fire(self) -> None:
        self._handle = None
        # pick the devices here, so a batch that turns out empty (a path's boot connect right
        # after the initial reads) costs no task and no extra loop wakeups
        todo = self._take()
        if todo:
            self.rt._spawn(self._read_all(todo))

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
        boot = self._pending_boot - self._pending
        dids = sorted(self._pending | self._pending_boot)
        self._pending, self._pending_boot = set(), set()
        todo = []
        for did in dids:
            seen = self.boot_read.get(did)
            if did in boot and seen is not None and self.clock() - seen < READ_MIN_GAP_S:
                continue
            info = self.rt.hub.device(did)
            if info is None or did in self.rt.excluded or info.online is False:
                continue
            if self.rt.hub.spec_for(did) is None:
                continue
            if not self.due(did):
                self.skipped += 1
                continue
            self.last_read[did] = self.clock()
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
        quiet = []
        for did in push_dids:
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
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None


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


def _args_sig(ev: Any) -> str:
    try:
        return repr(sorted((sorted(a.items()) if isinstance(a, dict) else a) for a in ev.args or ()))
    except Exception:
        return repr(getattr(ev, "args", None))


class EventGate:
    """Decides whether a bus event is new.

    A hub resends old events after a reconnect (backlog P0-3); this gate drops the replays.

    Dropped: an event whose (did, siid, eiid, timestamp) was already let through, where the
    timestamp is the source's own one when it sends one, else the transport's stamp; an event
    stamped before its path was last seen down (a replay after reconnect); and the same event
    (same args) from a second path within ``CROSS_PATH_WINDOW_S``."""

    def __init__(self, watch: PathWatch, clock: Callable[[], float] = time.monotonic) -> None:
        self.watch = watch
        self.clock = clock
        self._seen: collections.OrderedDict[tuple, float] = collections.OrderedDict()
        self._recent: dict[tuple, tuple[str, float]] = {}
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
        self._seen[ident] = now
        self._trim(now)
        return True

    def _trim(self, now: float) -> None:
        while self._seen and (len(self._seen) > EVENT_KEEP
                              or now - next(iter(self._seen.values())) > EVENT_TTL_S):
            self._seen.popitem(last=False)
        if len(self._recent) > EVENT_KEEP:
            cut = now - CROSS_PATH_WINDOW_S
            self._recent = {k: v for k, v in self._recent.items() if v[1] >= cut}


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
        self.cert_error: str = ""             # set by report_cert_renewal()

    def start(self) -> None:
        self.tick()

    def stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self.reads.cancel()

    def tick(self) -> None:
        self._handle = None
        try:
            self._tick()
        except Exception:
            _LOG.exception("supervisor tick failed")
        self._handle = self.rt.hass.loop.call_later(TICK_S, self.tick)

    def _tick(self) -> None:
        rt = self.rt
        paths = rt._router_transports()
        for t, first in self.watch.observe(paths):
            self.on_path_back(t, boot=first)
        central = [t for _, t in paths if kind_str(getattr(t, "kind", "")) == "central_mips"]
        active_central = [
            t for t in central
            if not getattr(t, "idle_hub", False)
            and str(getattr(getattr(t, "health", None), "state", "") or "") not in ("disabled", "waiting_certs")
        ]
        if active_central:
            down = [t for t in active_central if self.watch.down_for(t) >= CENTRAL_DOWN_GRACE_S]
            if down and len(down) == len(active_central):
                self.issues.raise_issue(ISSUE_CENTRAL, {"count": str(len(down))})
            elif not down:
                self.issues.clear(ISSUE_CENTRAL)
        elif central:
            self.issues.clear(ISSUE_CENTRAL)
        cert = self.cert_error or next((e for e in (cert_renewal_error(t) for t in central) if e), "")
        if cert:
            self.issues.raise_issue(ISSUE_CERT, {"error": cert})
        else:
            self.issues.clear(ISSUE_CERT)
        self.reads.check_silence(self._push_dids(paths))

    def _push_dids(self, paths: list[tuple[str, Any]]) -> list[str]:
        push = {kind_str(t.kind) for _, t in paths if getattr(t, "supports_push", False)}
        out = []
        for did in self.rt.hub.devices:
            if {kind_str(s) for s in self.rt.hub.sources(did)} & push:
                out.append(did)
        return out

    def on_path_back(self, t: Any, *, boot: bool = False) -> None:
        dids = []
        for did in self.rt.hub.devices:
            try:
                if t.can_reach(did):
                    dids.append(did)
            except Exception:
                continue
        if not boot:
            _LOG.info("%s is back: re-reading %d device(s)", kind_str(t.kind), len(dids))
        self.reads.request(dids, boot=boot)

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
