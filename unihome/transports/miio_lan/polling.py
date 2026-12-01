"""Adaptive polling for devices without push.

Each device is polled with one batched get. The interval drops to ``min_interval``
when a value changes (or after ``poke``) and grows by ``factor`` while values
stay the same, up to ``max_interval``. Changed values are published on the bus.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

from unihome.core.bus import PROP
from unihome.core.types import PropKey
from unihome.transports.base import Transport, TransportError

_LOG = logging.getLogger(__name__)


class AdaptivePoller:
    def __init__(
        self,
        transport: Transport,
        *,
        min_interval: float = 5.0,
        max_interval: float = 120.0,
        factor: float = 1.5,
    ) -> None:
        self.transport = transport
        self.min_interval = min_interval
        self.max_interval = max_interval
        self.factor = factor
        self._keys: dict[str, list[PropKey]] = {}
        self._interval: dict[str, float] = {}
        self._last: dict[PropKey, object] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def interval(self, did: str) -> float | None:
        return self._interval.get(did)

    def watch(self, did: str, keys: Iterable[PropKey]) -> None:
        self._keys[did] = list(dict.fromkeys(keys))
        self._interval[did] = self.min_interval
        self._wake.setdefault(did, asyncio.Event())
        if did not in self._tasks:
            self._tasks[did] = asyncio.get_running_loop().create_task(self._run(did))

    def unwatch(self, did: str) -> None:
        task = self._tasks.pop(did, None)
        if task:
            task.cancel()
        self._keys.pop(did, None)
        self._interval.pop(did, None)
        self._wake.pop(did, None)

    def poke(self, did: str) -> None:
        """Poll soon, e.g. right after a set; resets the interval."""
        if did in self._interval:
            self._interval[did] = self.min_interval
            self._wake[did].set()

    async def poll_once(self, did: str) -> bool:
        """One poll. Returns True if any value changed. Publishes changes."""
        keys = self._keys.get(did) or []
        if not keys:
            return False
        changed = False
        for pv in await self.transport.get_props(keys):
            if pv.code != 0:
                continue
            if pv.key not in self._last or self._last[pv.key] != pv.value:
                self._last[pv.key] = pv.value
                changed = True
                self.transport.bus.publish(PROP, pv)
        cur = self._interval.get(did, self.min_interval)
        self._interval[did] = self.min_interval if changed else min(cur * self.factor,
                                                                      self.max_interval)
        return changed

    async def _run(self, did: str) -> None:
        while did in self._keys:
            try:
                await self.poll_once(did)
            except TransportError as exc:
                _LOG.debug("poll %s failed: %s", did, exc)
                self._interval[did] = min(self._interval.get(did, self.min_interval)
                                          * self.factor, self.max_interval)
            wake = self._wake.get(did)
            if wake is None:
                return
            try:
                await asyncio.wait_for(wake.wait(), self._interval.get(did, self.min_interval))
            except TimeoutError:
                pass
            wake.clear()

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for did in list(self._tasks):
            self.unwatch(did)
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
