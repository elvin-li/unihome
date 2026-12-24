# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'dispatch' == '__init__' else _il.import_module('.dispatch', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterDispatchMixinSplitMixin2:
    __slots__ = ()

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

        got: dict[PropKey, PropValue] = {}
        first_err: BaseException | None = None
        failed = 0
        fallback_dids: list[str] = []

        groups: dict[int, tuple[Transport, list[tuple[str, tuple[Transport, ...], str]]]] = {}
        for d in dids:
            if self.config.dedup_reads and d in self._reads_by_did:
                fallback_dids.append(d)
                continue
            cands_t, order_t, snames_t = self._get_order_cached(d, "read")
            if not cands_t:
                fallback_dids.append(d)
                continue
            primary = cands_t[0]
            if not getattr(primary, "multi_device_batch", False) or order_t[0][1] is not BreakerState.CLOSED:
                fallback_dids.append(d)
                continue
            if (
                len(cands_t) > 1
                and self.config.explore_every > 0
                and self._pins.get(d) is None
                and (self._read_count.get(d, 0) + 1) % self.config.explore_every == 0
            ):
                fallback_dids.append(d)
                continue
            groups.setdefault(id(primary), (primary, []))[1].append((d, cands_t, snames_t[0]))

        batched_groups: list[tuple[Transport, list[tuple[str, tuple[Transport, ...], str]]]] = []
        for primary, entries in groups.values():
            if len(entries) >= 2:
                batched_groups.append((primary, entries))
            else:
                fallback_dids.append(entries[0][0])

        async def _run_multi_batch(
            t: Transport, entries: list[tuple[str, tuple[Transport, ...], str]]
        ) -> list[str]:
            batch_dids = [d for d, _, _ in entries]
            for d in batch_dids:
                if d in self._open_batch or d in self._last_batch:
                    await self._wait_writes(d)
            sn0 = entries[0][2]
            tbr, _ = self._peek_tbreaker(t, sn0)
            t_probe = False
            if tbr is not None:
                t_ok, t_probe = tbr.acquire_slot()
                if not t_ok:
                    return batch_dids
            group_keys = [k for d in batch_dids for k in by_did[d]]
            to = self.config.timeout_for(t.kind)
            t0 = self._clock()
            try:
                if to is not None:
                    async with asyncio.timeout(to):
                        res = await t.get_props(group_keys)
                else:
                    res = await t.get_props(group_keys)
            except asyncio.CancelledError:
                if tbr is not None:
                    tbr.release(t_probe)
                raise
            except Exception as exc:
                if tbr is not None:
                    tbr.release(t_probe)
                _LOG.debug("multi-DID batch get_props via %s failed (%s); falling back per-DID",
                           self.name_of(t), type(exc).__name__)
                return batch_dids

            now = self._clock()
            ms = (now - t0) * 1000.0
            if tbr is not None:
                tbr.record_success()
            by_res: dict[str, list[PropValue]] = {}
            for pv in res:
                by_res.setdefault(pv.key.did, []).append(pv)

            pop_rtt = self._pop_rtt_fns.get(id(t))
            retry_dids: list[str] = []
            for d, cands_t, sname_d in entries:
                d_keys = list(by_did[d])
                d_out = _align(d_keys, by_res.get(d, ()), t.kind)
                if len(cands_t) > 1 and any(pv.code != 0 for pv in d_out):
                    retry_dids.append(d)
                    continue
                self._touch_did(d)
                rc = self._read_count.get(d, 0) + 1
                self._read_count[d] = rc
                if len(self._read_count) > 65536:
                    self._read_count.clear()
                br = self._breaker(t, d, sname_d)
                recovered = br.state is not BreakerState.CLOSED
                br.record_success()
                if recovered:
                    self._clear_demotion(t, d)
                    self._bump_did(d)
                end_sname = self._end_name(t, sname_d)
                wire_ms = pop_rtt(d) if pop_rtt is not None else None
                did_ms = wire_ms if wire_ms is not None else ms
                is_ram_cache = pop_rtt is not None and wire_ms is None and self._is_push_for(t, d)
                s_path, s_name, s_op, s_nop = self._all_stats(t, d, "read", end_sname)
                s_path.ok += 1
                s_name.ok += 1
                s_op.ok += 1
                s_op.add_outcome(True, now)
                s_nop.ok += 1
                if not is_ram_cache:
                    self._record_route_sample(end_sname, d, "read", did_ms, True)
                    s_path.add_latency(did_ms, now)
                    s_name.add_latency(did_ms, now)
                    s_op.add_latency(did_ms, now)
                    s_nop.add_latency(did_ms, now)
                if self._guards and d in self._guards:
                    for pv in d_out:
                        if pv.code == 0:
                            self._guard_seen(pv, seen_at=t0)
                    g = self._guards.get(d, {}).get(self.name_of(t))
                    if g is not None and not is_ram_cache:
                        self._end_guard(g)
                if self.config.write_noop_window > 0:
                    for pv in d_out:
                        if pv.code == 0:
                            cur = self._confirmed.get(pv.key)
                            pushed = self._push.get((pv.source, d)) if pv.source is not None else None
                            if cur is not None and cur[1] >= t0:
                                continue
                            if pushed is not None and pushed[0] >= t0:
                                continue
                            self._note_confirmed(pv.key, pv.value, pv.source)
                for pv in d_out:
                    got[pv.key] = _clone_pv(pv)
            return retry_dids

        if batched_groups:
            batch_retries = await asyncio.gather(
                *(_run_multi_batch(t, entries) for t, entries in batched_groups)
            )
            for rlist in batch_retries:
                fallback_dids.extend(rlist)

        if fallback_dids:
            res_all = await asyncio.gather(
                *(self._get_did(d, list(by_did[d])) for d in fallback_dids), return_exceptions=True
            )
            for d, r in zip(fallback_dids, res_all, strict=True):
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
            self._active_reads.add(task)

            def _done(t: asyncio.Task, _rk: tuple[str, tuple[PropKey, ...]] = rk, _did: str = did) -> None:
                self._active_reads.discard(t)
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
    @staticmethod
    def _supports_active_mesh_kw(tr: Transport) -> bool:
        if not getattr(tr, "supports_active_mesh_read", False):
            return False
        fn = getattr(tr, "get_props", None)
        if not callable(fn):
            return False
        cls = type(tr)
        if fn is getattr(cls, "get_props", None):
            cached = _ACTIVE_MESH_KW_CACHE.get(cls)
            if cached is not None:
                return cached
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            res = False
        else:
            res = "allow_active_mesh" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        if fn is getattr(cls, "get_props", None):
            _ACTIVE_MESH_KW_CACHE[cls] = res
        return res
    async def _read(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        _ERR_NO_VALUE = -4001
        read_t0 = self._clock()
        is_pinned = self._pins.get(did) is not None
        cands_r, _, _ = self._get_order_cached(did, "read")
        prefer_active_mesh = is_pinned or len(cands_r) <= 1
        res, t = await self._route(
            did,
            "get_props",
            lambda tr: (
                tr.get_props(keys, allow_active_mesh=True)
                if (prefer_active_mesh and self._supports_active_mesh_kw(tr))
                else tr.get_props(keys)
            ),
            hedge=self.config.hedge_reads,
        )
        out = _align(keys, res, t.kind)
        missing = [pv.key for pv in out if pv.code == _ERR_NO_VALUE]
        if missing and not is_pinned and len(self._transports) > 1:
            # Push-only caches (e.g. xiaomihub) return -4001 before any push arrived.
            # Fall through to remaining readable paths without penalizing t's breaker.
            rest = [c for c in cands_r if c is not t] if len(cands_r) > 1 else []
            if rest:
                by_key = {pv.key: pv for pv in out}

                def _merge_sub(raw_res: list[PropValue], src_kind: TransportKind) -> None:
                    for pv in _align(missing, raw_res, src_kind):
                        if pv.code == 0 or by_key[pv.key].code == _ERR_NO_VALUE:
                            by_key[pv.key] = pv

                local_rest = [c for c in rest if not is_cloud(c.kind)]
                cloud_rest = [c for c in rest if is_cloud(c.kind)]

                async def _run_rest_candidates(cands: list[Transport]) -> None:
                    nonlocal missing
                    for nxt in cands:
                        if not missing:
                            break
                        sn_nxt = self.stats_name(nxt)
                        ok_acq, d_probe, t_probe = self._acquire_path(nxt, did, sn_nxt)
                        if not ok_acq:
                            self._bump(nxt, did, "skipped_open", op="read")
                            continue
                        attempt_entered = False
                        try:
                            has_key_fn = getattr(t, "has_pushed_key", None)
                            push_only_fn = getattr(t, "is_push_only_read", None)
                            per_key_unpushed = (
                                bool(missing)
                                and callable(has_key_fn)
                                and callable(push_only_fn)
                                and bool(push_only_fn(did))
                                and any(not has_key_fn(did, k.siid, k.piid) for k in missing)
                            )
                            per_dev_unpushed = (
                                callable(getattr(t, "has_push", None))
                                and not self._is_push_for(t, did)
                                and len(missing) == len(keys)
                            )
                            cloud_miss_probe = (
                                is_cloud(nxt.kind)
                                and not is_cloud(t.kind)
                                and not per_dev_unpushed
                                and not per_key_unpushed
                            )
                            if cloud_miss_probe and self._cloud_miss_held(did):
                                continue            # the local path answered; the cloud was asked lately
                            nxt_idx = rest.index(nxt)
                            has_more = self._has_usable_next(did, rest, nxt_idx + 1)
                            to = self.attempt_timeout(nxt, did, "read", has_more)
                            attempt_entered = True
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
                            _merge_sub(sub_res, nxt.kind)
                            missing = [k for k in missing if by_key[k].code != 0]
                        finally:
                            if not attempt_entered:
                                self._release_path(nxt, did, d_probe, t_probe, sn_nxt)

                if local_rest:
                    await _run_rest_candidates(local_rest)
                can_active_mesh = not prefer_active_mesh and self._supports_active_mesh_kw(t)
                prefer_fn = getattr(t, "prefer_local_active_mesh", None)
                active_before_cloud = bool(
                    can_active_mesh and callable(prefer_fn) and prefer_fn(did)
                )

                async def _try_active_mesh(has_cloud_fallback: bool) -> None:
                    nonlocal missing
                    sn_t = self.stats_name(t)
                    ok_acq, d_probe, t_probe = self._acquire_path(t, did, sn_t)
                    if ok_acq:
                        attempt_entered = False
                        try:
                            to = self.attempt_timeout(t, did, "read", has_cloud_fallback)
                            attempt_entered = True
                            try:
                                sub_res = await self._attempt(
                                    t,
                                    did,
                                    lambda tr, ks=list(missing): tr.get_props(ks, allow_active_mesh=True),
                                    "read",
                                    to,
                                    _sname=sn_t,
                                    _is_probe=d_probe,
                                    _t_probe=t_probe,
                                )
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                _LOG.debug("active mesh read fallback %s via %s failed: %s",
                                           did, self.name_of(t), type(exc).__name__)
                            else:
                                _merge_sub(sub_res, t.kind)
                                missing = [k for k in missing if by_key[k].code != 0]
                        finally:
                            if not attempt_entered:
                                self._release_path(t, did, d_probe, t_probe, sn_t)
                    else:
                        self._bump(t, did, "skipped_open", op="read")

                if missing and active_before_cloud:
                    await _try_active_mesh(bool(cloud_rest))
                if missing and cloud_rest:
                    await _run_rest_candidates(cloud_rest)
                if missing and can_active_mesh and not active_before_cloud:
                    await _try_active_mesh(False)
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
        if self._stopped:
            raise TransportError("router stopped")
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
