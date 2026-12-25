# ruff: noqa: E402, F401, F811, F821, F822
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

from .._split_loader import load_split_part as _load_split_part


import asyncio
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
    SLEEPY_MODEL_TOKENS,
    SLEEPY_URN_TOKENS,
    ZIGBEE_SLEEPY_MODELS,
    is_mains_occupancy_model,
)

from .stack_adapter import kind_str
_load_split_part('_supervisor_part_1', globals())
_load_split_part('_supervisor_part_2', globals())
_load_split_part('_supervisor_part_3', globals())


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
