"""Shared bounded LRU + generation-guarded still image cache for video subsystems."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable


class StillImageCache:
    """Bounded in-memory still cache with positive/negative TTLs and inflight deduplication."""

    def __init__(
        self,
        *,
        ttl_s: float,
        neg_ttl_s: float,
        max_entries: int,
        max_bytes: int | Callable[[], int],
    ) -> None:
        self.ttl_s = float(ttl_s)
        self.neg_ttl_s = float(neg_ttl_s)
        self.max_entries = int(max_entries)
        self._max_bytes: int | Callable[[], int] = max_bytes if callable(max_bytes) else int(max_bytes)
        self.cache: OrderedDict[str, tuple[bytes | None, float]] = OrderedDict()
        self.total_bytes: int = 0
        self.inflight: dict[str, asyncio.Task[bytes | None]] = {}
        self.tasks: set[asyncio.Task[bytes | None]] = set()
        self.gen: dict[str, int] = {}
        self._max_gen_entries: int = max(256, self.max_entries * 4)

    @property
    def max_bytes(self) -> int:
        return int(self._max_bytes()) if callable(self._max_bytes) else int(self._max_bytes)

    @max_bytes.setter
    def max_bytes(self, value: int | Callable[[], int]) -> None:
        self._max_bytes = value if callable(value) else int(value)

    def prune(self, now: float) -> None:
        """Drop expired positive and negative cache entries."""
        for key, (val, ts) in list(self.cache.items()):
            ttl = self.ttl_s if val is not None else self.neg_ttl_s
            if (now - ts) >= ttl:
                self.cache.pop(key, None)
                if val is not None:
                    self.total_bytes = max(0, self.total_bytes - len(val))

    def get(self, key: str, now: float) -> tuple[bool, bytes | None]:
        """Return ``(hit, data)`` after pruning expired entries, refreshing LRU position on hit."""
        self.prune(now)
        cached = self.cache.get(key)
        if cached is None:
            return False, None
        self.cache.move_to_end(key)
        return True, cached[0]

    def drop(self, key: str) -> None:
        """Remove *key* from the cache and adjust byte accounting."""
        popped = self.cache.pop(key, None)
        if popped is not None and popped[0] is not None:
            self.total_bytes = max(0, self.total_bytes - len(popped[0]))

    def put(
        self,
        key: str,
        data: bytes | None,
        now: float,
        *,
        reject_empty: bool = False,
    ) -> None:
        """Store *data* (or negative ``None`` marker) under *key*, evicting oldest entries as needed."""
        self.prune(now)
        self.drop(key)
        if self.max_entries <= 0:
            return
        if data is not None and ((reject_empty and len(data) <= 0) or len(data) > self.max_bytes):
            return
        data_len = len(data) if data is not None else 0
        while self.cache and (
            len(self.cache) >= self.max_entries
            or (data_len > 0 and self.total_bytes + data_len > self.max_bytes)
        ):
            _, (evicted, _) = self.cache.popitem(last=False)
            if evicted is not None:
                self.total_bytes = max(0, self.total_bytes - len(evicted))
        self.cache[key] = (data, now)
        self.total_bytes += data_len

    def current_gen(self, key: str) -> int:
        return self.gen.get(key, 0)

    def bump_gen(self, key: str) -> int:
        nxt = self.gen.get(key, 0) + 1
        self.gen[key] = nxt
        if len(self.gen) > self._max_gen_entries:
            target = self._max_gen_entries // 2
            for stale in list(self.gen):
                if stale != key and stale not in self.cache and stale not in self.inflight:
                    self.gen.pop(stale, None)
                    if len(self.gen) <= target:
                        break
        return nxt

    def is_gen_current(self, key: str, gen: int | None) -> bool:
        return gen is None or self.gen.get(key, 0) == gen

    def invalidate(self, key: str, *, cancel_inflight: bool = False) -> None:
        """Bump generation, drop cached data, and detach (optionally cancel) any inflight task."""
        self.bump_gen(key)
        self.drop(key)
        task = self.inflight.pop(key, None)
        if task is not None:
            if cancel_inflight and not task.done():
                task.cancel()
            elif task.done() and not task.cancelled():
                task.exception()

    def cancel_inflight_only(self, key: str) -> bool:
        """Abort an active inflight fetch without evicting any already-cached still bytes."""
        task = self.inflight.pop(key, None)
        if task is not None:
            if not task.done():
                self.bump_gen(key)
                task.cancel()
                return True
            if not task.cancelled():
                task.exception()
        return False

    def clear_entries(self) -> None:
        """Clear cached stills without mutating generations or inflight tasks."""
        self.cache.clear()
        self.total_bytes = 0

    def clear(self, *, bump_gen: bool = True, clear_inflight: bool = True) -> None:
        """Invalidate all keys and clear cached stills."""
        if bump_gen:
            for key in set(self.gen) | set(self.cache) | set(self.inflight):
                self.bump_gen(key)
        self.clear_entries()
        if clear_inflight:
            self.inflight.clear()

    def track_task(self, key: str, task: asyncio.Task[bytes | None]) -> None:
        """Register *task* as inflight for *key* and ensure cleanup + exception retrieval."""
        self.inflight[key] = task
        self.tasks.add(task)

        def _cleanup(done_task: asyncio.Task[bytes | None]) -> None:
            self.tasks.discard(done_task)
            if self.inflight.get(key) is done_task:
                self.inflight.pop(key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup)

    def drain_tasks(self) -> list[asyncio.Task[bytes | None]]:
        """Cancel and return all tracked still tasks."""
        pending: list[asyncio.Task[bytes | None]] = []
        for task in (*self.inflight.values(), *self.tasks):
            if not task.done():
                task.cancel()
            pending.append(task)
        self.inflight.clear()
        self.tasks.clear()
        return list(dict.fromkeys(pending))
