"""Adaptive polling for devices without push.

Each device is polled with one batched get. The interval drops to ``min_interval``
when a value changes (or after ``poke``) and grows by ``factor`` while values
stay the same, up to ``max_interval``. Changed values are published on the bus.

Devices with push are not polled: the transport's own ``has_push(did)`` (miio LAN
subscription) or another source in ``push_sources(did)`` (usually
``TransportRouter.push_sources``) that pushed state recently. Such a device is checked again
every ``max_interval`` and polled as soon as its push lapses. The poller's own kind is ignored
in ``push_sources``: the values it publishes itself must not count as push. ``poke`` still
polls once.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import random
from collections.abc import Callable, Iterable

from unihome.core.bus import PROP
from unihome.core.types import PropKey
from unihome.transports.base import Transport, TransportError

_LOG = logging.getLogger(__name__)


class AdaptivePoller:
    """Adaptive per-device poller that skips devices with active push."""

    __slots__ = (
        "_forced",
        "_interval",
        "_keys",
        "_last",
        "_parent_sems",
        "_sem",
        "_tasks",
        "_wake",
        "factor",
        "max_interval",
        "min_interval",
        "push_sources",
        "skipped",
        "transport",
    )

    def __init__(
        self,
        transport: Transport,
        *,
        min_interval: float = 5.0,
        max_interval: float = 120.0,
        factor: float = 1.5,
        push_sources: Callable[[str], Iterable[object]] | None = None,
    ) -> None:
        self.transport = transport
        self.push_sources = push_sources
        self.min_interval = min_interval
        self.max_interval = max_interval
        self.factor = factor
        self._keys: dict[str, list[PropKey]] = {}
        self._interval: dict[str, float] = {}
        self._last: dict[PropKey, object] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._forced: set[str] = set()
        self._sem = asyncio.Semaphore(8)
        self._parent_sems: dict[str, asyncio.Semaphore] = {}
        self.skipped = 0            # polls skipped because the device pushes

    def pushed(self, did: str) -> bool:
        """True while ``did`` has live push, so a poll is not needed. Sync, I/O-free."""
        has = getattr(self.transport, "has_push", None)
        try:
            if callable(has) and has(did):
                return True
            if self.push_sources is None:
                return False
            own = self.transport.kind
            return any(k != own for k in self.push_sources(did))
        except Exception:
            _LOG.debug("push check for %s failed", did, exc_info=True)
            return False

    def interval(self, did: str) -> float | None:
        return self._interval.get(did)

    def watch(self, did: str, keys: Iterable[PropKey]) -> None:
        self._keys[did] = list(dict.fromkeys(keys))
        self._interval[did] = self.min_interval
        self._wake.setdefault(did, asyncio.Event())
        task = self._tasks.get(did)
        if task is None or task.done():
            self._tasks[did] = asyncio.get_running_loop().create_task(self._run(did))

    def unwatch(self, did: str) -> None:
        task = self._tasks.pop(did, None)
        if task:
            def _consume_exc(done: asyncio.Task) -> None:
                if not done.cancelled():
                    with contextlib.suppress(BaseException):
                        done.exception()

            task.add_done_callback(_consume_exc)
            task.cancel()
        self._keys.pop(did, None)
        self._interval.pop(did, None)
        self._wake.pop(did, None)
        self._forced.discard(did)
        for k in [k for k in self._last if k.did == did]:
            del self._last[k]

    def poke(self, did: str) -> None:
        """Poll soon, e.g. right after a set; resets the interval."""
        if did in self._interval:
            self._interval[did] = self.min_interval
            self._forced.add(did)
            self._wake[did].set()

    async def poll_once(self, did: str) -> bool:
        """One poll. Returns True if any value changed. Publishes changes."""
        self._forced.discard(did)
        keys = self._keys.get(did) or []
        if not keys:
            return False
        changed = False
        parent_did: str | None = None
        parent_lookup = getattr(self.transport, "parent_did_for", None)
        if callable(parent_lookup):
            parent_did = parent_lookup(did)
        elif isinstance(getattr(self.transport, "_child_parent", None), dict):
            parent_did = self.transport._child_parent.get(did)
        if parent_did:
            psem = self._parent_sems.get(parent_did)
            if psem is None:
                while len(self._parent_sems) >= 128:
                    self._parent_sems.pop(next(iter(self._parent_sems)), None)
                psem = self._parent_sems.setdefault(parent_did, asyncio.Semaphore(2))
            async with self._sem, psem:
                pvs = await self.transport.get_props(keys)
        else:
            async with self._sem:
                pvs = await self.transport.get_props(keys)
        if did not in self._keys:
            return False
        for pv in pvs:
            if pv.code != 0:
                continue
            if pv.key not in self._last:
                val_changed = True
            else:
                prev = self._last[pv.key]
                cur_v = pv.value
                if isinstance(prev, float) and isinstance(cur_v, float) and math.isnan(prev) and math.isnan(cur_v):
                    val_changed = False
                else:
                    val_changed = prev != cur_v
            if val_changed:
                self._last[pv.key] = pv.value
                changed = True
                self.transport.bus.publish(PROP, pv)
        if did not in self._forced:
            cur = self._interval.get(did, self.min_interval)
            nxt = self.min_interval if changed else min(cur * self.factor, self.max_interval)
            self._interval[did] = nxt if math.isfinite(nxt) and nxt >= 0 else self.max_interval
        else:
            self._interval[did] = self.min_interval
        return changed

    async def _run(self, did: str) -> None:
        me = asyncio.current_task()
        try:
            wake = self._wake.get(did)
            if wake is None:
                return
            if self.min_interval >= 0.5:
                stagger = random.uniform(0.0, min(self.min_interval, 5.0))
                if stagger > 0:
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(stagger):
                            await wake.wait()
                    wake.clear()
                    if did not in self._keys:
                        return
            can_reach = getattr(self.transport, "can_reach", None)
            while did in self._keys:
                try:
                    if callable(can_reach) and not can_reach(did):
                        self._forced.discard(did)
                        self._interval[did] = self.max_interval
                    elif did in self._forced or not self.pushed(did):
                        self._forced.discard(did)
                        await self.poll_once(did)
                    else:
                        self.skipped += 1
                        self._interval[did] = self.max_interval
                except TransportError as exc:
                    _LOG.debug("poll %s failed: %s", did, exc)
                    if did not in self._forced:
                        self._interval[did] = min(self._interval.get(did, self.min_interval)
                                                  * self.factor, self.max_interval)
                    else:
                        self._interval[did] = self.min_interval
                wake = self._wake.get(did)
                if wake is None:
                    return
                delay = self._interval.get(did, self.min_interval)
                if not math.isfinite(delay) or delay < 0:
                    delay = self.max_interval if math.isfinite(self.max_interval) and self.max_interval >= 0 else 30.0
                if self.min_interval >= 0.5:
                    delay = delay * (0.9 + 0.2 * random.random())
                if not math.isfinite(delay):
                    delay = 30.0
                elif delay >= 30.0:
                    delay = float(round(delay))
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(delay):
                        await wake.wait()
                wake.clear()
        finally:
            if me is not None and self._tasks.get(did) is me:
                self._tasks.pop(did, None)

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for did in list(self._tasks):
            self.unwatch(did)
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
