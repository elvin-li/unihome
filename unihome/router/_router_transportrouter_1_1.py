# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'router' == '__init__' else _il.import_module('.router', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TransportRouterSplitMixin1:
    __slots__ = ()

    def _subscribe_bus(self) -> None:
        if self._unsub is not _noop:
            return
        bus = self.bus
        unsubs = (
            bus.subscribe(AVAILABILITY, self._on_availability),
            bus.subscribe(PROP, self._on_prop),
            bus.subscribe(EVENT, self._on_event),
        )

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
        self._stopped = False
        self._subscribe_bus()
        res = await asyncio.gather(*(t.start() for t in self._transports), return_exceptions=True)
        for t, r in zip(self._transports, res, strict=False):
            if isinstance(r, BaseException):
                _LOG.warning("transport %s failed to start: %s", self.name_of(t), type(r).__name__)
    async def stop(self) -> None:
        self._stopped = True
        await finish_cleanup(self._stop_impl())
    async def _stop_impl(self) -> None:
        # cancel guard timers first so they do not enqueue new writes during shutdown
        for gs in self._guards.values():
            for g in gs.values():
                if g.handle is not None:
                    g.handle.cancel()
                    g.handle = None
        for b in list(self._open_batch.values()):
            self._kick(b)
        pending = [b.done for b in self._last_batch.values() if not b.done.done()]
        read_tasks = [t for t in self._active_reads if not t.done()]
        bg_tasks = [t for t in self._bg_tasks if not t.done()]
        self._reads.clear()
        self._reads_by_did.clear()
        self._read_waiters.clear()
        self._active_reads.clear()
        self._bg_tasks.clear()
        for rt in read_tasks:
            rt.cancel()
        for bt in bg_tasks:
            bt.cancel()
        try:
            try:
                if pending:
                    async with asyncio.timeout(1.5):
                        await asyncio.gather(*pending, return_exceptions=True)
            except TimeoutError:
                _LOG.warning("router pending batch flush timed out during stop")
            write_tasks: list[asyncio.Task[Any]] = []
            seen_batches: set[_WriteBatch] = set()
            for mapping in (self._open_batch, self._last_batch):
                for head in list(mapping.values()):
                    cur: _WriteBatch | None = head
                    while cur is not None and cur not in seen_batches:
                        seen_batches.add(cur)
                        cur = cur.prev
                mapping.clear()
            for b in seen_batches:
                b.prev = None
                b.inflight_sent = None
                if b.handle is not None:
                    b.handle.cancel()
                    b.handle = None
                if b.task is not None and not b.task.done():
                    b.task.cancel()
                    write_tasks.append(b.task)
                else:
                    for _, f in b.items:
                        if not f.done():
                            f.cancel()
                    for _, f in b.extra_waiters:
                        if not f.done():
                            f.cancel()
                    if not b.done.done():
                        b.done.set_result(None)
            try:
                if write_tasks:
                    await asyncio.gather(*write_tasks, return_exceptions=True)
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
                self._confirmed_by_did.clear()
                self._order_cache.clear()
                self._did_gen.clear()
                unsub, self._unsub = self._unsub, _noop
                unsub()
        finally:
            res = await asyncio.gather(*(t.stop() for t in self._transports), return_exceptions=True)
            for t, r in zip(self._transports, res, strict=False):
                if isinstance(r, BaseException):
                    _LOG.warning("transport %s failed to stop: %s", self.name_of(t), type(r).__name__)
    def _drop_did_indexed(self, did: str) -> None:
        for k in self._breakers_by_did.pop(did, ()):
            self._breakers.pop(k, None)
        for k in self._path_stats_by_did.pop(did, ()):
            self._path_stats.pop(k, None)
        for k in self._op_stats_by_did.pop(did, ()):
            self._op_stats.pop(k, None)
        for k in self._all_stats_by_did.pop(did, ()):
            self._all_stats_c.pop(k, None)
        for k in self._recent_events_by_did.pop(did, ()):
            if self._recent_events.pop(k, None) is not None:
                self._recent_events_known -= 1
        if len(self._recent_events) != self._recent_events_known:
            for k in [k for k in self._recent_events if k[0] == did]:
                del self._recent_events[k]
            self._recent_events_known = len(self._recent_events)
        for k in self._confirmed_by_did.pop(did, ()):
            self._confirmed.pop(k, None)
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
        self._drop_did_indexed(did)
        for kind in _ALL_KINDS:
            self._push.pop((kind, did), None)
        self._last_push_did.pop(did, None)
        for t in self._transports:
            self._push.pop((self._names[id(t)], did), None)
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
            hset = self._stall_healthy.get(path)
            if hset is not None:
                hset.discard(did)
                if not hset:
                    del self._stall_healthy[path]
            if not marks:
                del self._stall[path]
                self._stall_healthy.pop(path, None)
        if not self._stall:
            self._stall_min_expiry = _INF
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
            self._drop_did_indexed(did)
            self._last_push_did.pop(did, None)
            for kind in _ALL_KINDS:
                self._push.pop((kind, did), None)
            for t in self._transports:
                self._push.pop((self._names[id(t)], did), None)
        for path, marks in list(self._stall.items()):
            hset = self._stall_healthy.get(path)
            for did in evict:
                marks.pop(did, None)
                if hset is not None:
                    hset.discard(did)
            if hset is not None and not hset:
                del self._stall_healthy[path]
            if not marks:
                del self._stall[path]
                self._stall_healthy.pop(path, None)
        if not self._stall:
            self._stall_min_expiry = _INF
