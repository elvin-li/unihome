# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'dispatch' == '__init__' else _il.import_module('.dispatch', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterDispatchMixinSplitMixin1:
    __slots__ = ()

    async def _attempt(self, t: Transport, did: str, fn: Callable[[Transport], Awaitable[T]],
                       op: str = "read", timeout: float | str | None = "cap",
                       *, _sname: str | None = None, _th: Any = _UNSET,
                       _is_probe: bool = True, _t_probe: bool = False,
                       _released: list[bool] | None = None) -> T:
        self._touch_did(did)
        if timeout == "cap":
            timeout = self.config.timeout_for(t.kind)
        sname = _sname if _sname is not None else self.stats_name(t)
        name = self._names[id(t)]
        br = self._breaker(t, did, sname)
        tbr, _ = self._peek_tbreaker(t, sname)
        inflight_key = sname
        t0 = self._clock()
        th = self._stall_threshold(t, did, op, sname) if _th is _UNSET else _th
        tok = 0
        healthy = False
        if th is not None:
            # a device that already failed on this path does not count toward a path stall
            healthy = br.state is BreakerState.CLOSED and br.consecutive_failures == 0
            self._seq += 1
            tok = self._seq
            self._inflight.setdefault(inflight_key, {})[tok] = (t0, th, did, healthy)
            dl = t0 + th
            if dl < self._inflight_min_deadline:
                self._inflight_min_deadline = dl
        try:
            if timeout is not None:
                async with asyncio.timeout(timeout):
                    res = await fn(t)
            else:
                res = await fn(t)
        except (NotSupported, DeviceOffline):
            # no verdict on the path: it cannot serve this device (unsupported, or the device
            # is offline). Neither failure rate, circuit nor demotion may see it.
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            self._bump(t, did, "unsupported", op=op)
            raise
        except asyncio.CancelledError:
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            raise
        except TimeoutError as e:
            self._failed(
                t, did, op, br, "timeout", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            if th is not None:                       # cut at (or past) its threshold
                marks = self._stall.setdefault(inflight_key, {})
                ts_now = self._clock()
                marks[did] = (ts_now, healthy)
                if healthy:
                    self._stall_healthy.setdefault(inflight_key, set()).add(did)
                else:
                    hset = self._stall_healthy.get(inflight_key)
                    if hset is not None:
                        hset.discard(did)
                        if not hset:
                            del self._stall_healthy[inflight_key]
                hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
                dl_stall = ts_now + hold
                if dl_stall < self._stall_min_expiry:
                    self._stall_min_expiry = dl_stall
                self._bump_did(did)
                if len(marks) > 4096:
                    hset = self._stall_healthy.get(inflight_key)
                    for d_old in [d_old for d_old, (ts_old, _) in marks.items() if ts_now - ts_old > hold]:
                        del marks[d_old]
                        if hset is not None:
                            hset.discard(d_old)
                    if hset is not None and not hset:
                        del self._stall_healthy[inflight_key]
                    if not marks:
                        del self._stall[inflight_key]
                        self._stall_healthy.pop(inflight_key, None)
                        if not self._stall:
                            self._stall_min_expiry = _INF
            raise _AttemptTimeout(f"{name} timed out") from e
        except TransportError:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            raise
        except Exception as e:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            _LOG.warning("unexpected %s from %s", type(e).__name__, name)
            raise TransportError(f"{name}: {type(e).__name__}") from e
        finally:
            if tok:
                fl = self._inflight.get(inflight_key)
                if fl is not None:
                    fl.pop(tok, None)
                    if not fl:
                        del self._inflight[inflight_key]
                        if not self._inflight:
                            self._inflight_min_deadline = _INF
        now = self._clock()
        ms = (now - t0) * 1000.0
        pop_rtt = self._pop_rtt_fns.get(id(t))
        wire_ms: float | None = None
        if pop_rtt is not None:
            wire_ms = pop_rtt(did)
            if wire_ms is not None:
                ms = wire_ms
        is_read_op = op in ("read", "get_props")
        is_ram_cache_read = (
            is_read_op
            and pop_rtt is not None
            and wire_ms is None
            and self._is_push_for(t, did)
        )
        is_cache_hit = is_ram_cache_read or (
            is_read_op
            and pop_rtt is None
            and t.kind in (TransportKind.XIAOMIHUB, TransportKind.GATEWAY_ROOT, TransportKind.BLE)
            and self._is_push_for(t, did)
        )
        recovered = br.state is not BreakerState.CLOSED
        br.record_success()
        if tbr is not None:
            tbr.record_success()
        if recovered:
            self._clear_demotion(t, did)
            self._bump_did(did)
        if self._stall:
            marks = self._stall.get(inflight_key)
            if marks:
                marks.pop(did, None)
                hset = self._stall_healthy.pop(inflight_key, None)
                self._bump_did(did)
                if not marks:
                    del self._stall[inflight_key]
                    if not self._stall:
                        self._stall_min_expiry = _INF
                elif hset:
                    for d_rem in hset:
                        prev_m = marks.get(d_rem)
                        if prev_m is not None and prev_m[1]:
                            marks[d_rem] = (prev_m[0], False)
                else:
                    for d_rem, prev_m in list(marks.items()):
                        if prev_m[1]:
                            marks[d_rem] = (prev_m[0], False)
        if self._guards:
            g = self._guards.get(did, {}).get(name)
            if g is not None:
                if not is_cache_hit:
                    if op in ("read", "get_props") and isinstance(res, Iterable):
                        for pv in res:
                            if isinstance(pv, PropValue) and pv.code == 0:
                                self._guard_seen(pv, seen_at=t0)
                    self._end_guard(g)                 # live wire op answers again
        sname = self._end_name(t, sname)
        cached_stats = self._all_stats_c.get((sname, did, op))
        if cached_stats is not None:
            s_path, s_name, s_op, s_nop = cached_stats
        else:
            s_path, s_name, s_op, s_nop = self._all_stats(t, did, op, sname)
        s_path.ok += 1
        s_name.ok += 1
        s_op.ok += 1
        s_op.add_outcome(True, now)
        s_nop.ok += 1
        if not is_ram_cache_read:
            self._record_route_sample(sname, did, op, ms, True)
            s_path.add_latency(ms, now)
            s_name.add_latency(ms, now)
            s_op.add_latency(ms, now)
            s_nop.add_latency(ms, now)
        return res
    def _retrieve_bg(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            task.exception()
    def _has_usable_next(
        self,
        did: str,
        cands: Sequence[Transport],
        start: int = 0,
        snames: Sequence[str] | None = None,
    ) -> bool:
        n = len(cands)
        for j in range(start, n):
            cj = cands[j]
            snj = snames[j] if snames is not None else self.stats_name(cj)
            if self._combine_states(
                self._peek_breaker(cj, did, snj)[1],
                self._peek_tbreaker(cj, snj)[1],
            ) is not BreakerState.OPEN:
                return True
        return False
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
        cands_t, _, snames_t = self._get_order_cached(did, kind_op)
        if not cands_t:
            raise NoRoute(f"{op} {did}: no transport can reach it")
        cands: Sequence[Transport] = cands_t
        if kind_op == "write" and len(cands_t) > 1 and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands if self.name_of(t) not in gs]
                if kept:                              # ordering guard: skip the cut path
                    cands = kept
        if kind_op == "read" and len(cands) > 1 and self.config.explore_every > 0:
            cands = self._explore(did, cands)
        n_cands = len(cands)
        use_snames = cands is cands_t
        if n_cands <= 1 or not timeout_failover or not self._hedge_allowed_for(cands[0], did):
            hedge = False
        if hedge:
            can_hedge = False
            for idx in range(1, n_cands):
                ht = cands[idx]
                if self._may_hedge(ht, did):
                    hsn = snames_t[idx] if use_snames else self.stats_name(ht)
                    if self._combine_states(
                        self._peek_breaker(ht, did, hsn)[1],
                        self._peek_tbreaker(ht, hsn)[1],
                    ) is not BreakerState.OPEN:
                        can_hedge = True
                        break
            first_has_tail = (
                self._has_tail(cands[0], did, _sname=(snames_t[0] if use_snames else None))
                if can_hedge else False
            )
            if not can_hedge or not first_has_tail:
                hedge = False                # nothing to hedge into / no tail: cheap path
        if not hedge:
            # Without hedging only one attempt runs at a time, so await it inline
            # instead of paying for a task and asyncio.wait per attempt (and avoid closure allocs).
            qi = 0
            skipped = 0
            errors_fast: list[tuple[Transport, BaseException]] | None = None
            while qi < n_cands:
                idx_used = qi
                t = cands[qi]
                qi += 1
                sname = snames_t[idx_used] if use_snames else self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if not ok_acq:
                    skipped += 1
                    self._bump(t, did, "skipped_open", op=kind_op)
                    continue
                attempt_entered = False
                try:
                    adaptive = self._adaptive(t, did, kind_op, sname)
                    if adaptive is None:
                        to = self.config.timeout_for(t.kind)
                        th = None
                    else:
                        cap = self.config.timeout_for(t.kind)
                        th = adaptive if cap is None else min(adaptive, cap)
                        has_next = qi < n_cands and self._has_usable_next(
                            did, cands, qi, snames_t if use_snames else None
                        )
                        to = th if has_next else cap
                    attempt_entered = True
                    return await self._attempt(
                        t, did, fn, kind_op, to, _sname=sname, _th=th,
                        _is_probe=d_probe, _t_probe=t_probe,
                    ), t
                except asyncio.CancelledError:
                    self._bump(t, did, "cancelled", op=kind_op)
                    raise
                except NotSupported:
                    continue
                except Exception as exc:
                    if errors_fast is None:
                        errors_fast = []
                    errors_fast.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if cuts is not None and _is_timeout(exc):
                        cuts.append((t, self._clock()))
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        break
                finally:
                    if not attempt_entered:
                        self._release_path(t, did, d_probe, t_probe, sname)
            return self._route_failed(op, did, errors_fast or [], skipped, timeout_failover=timeout_failover)

        remaining = list(cands)
        errors: list[tuple[Transport, BaseException]] = []
        skipped = 0

        def next_path() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            while remaining:
                t = remaining.pop(0)
                sname = self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if ok_acq:
                    return t, d_probe, t_probe, sname
                skipped += 1
                self._bump(t, did, "skipped_open", op=kind_op)
            return None

        def peek_hedge() -> Transport | None:
            for cand in remaining:
                if self._may_hedge(cand, did):
                    csn = self.stats_name(cand)
                    if self._combine_states(
                        self._peek_breaker(cand, did, csn)[1],
                        self._peek_tbreaker(cand, csn)[1],
                    ) is not BreakerState.OPEN:
                        return cand
            return None

        def pop_hedge() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            i = 0
            while i < len(remaining):
                cand = remaining[i]
                if not self._may_hedge(cand, did):
                    i += 1
                    continue
                remaining.pop(i)
                sname = self.stats_name(cand)
                ok_acq, d_probe, t_probe = self._acquire_path(cand, did, sname)
                if ok_acq:
                    return cand, d_probe, t_probe, sname
                skipped += 1
                self._bump(cand, did, "skipped_open", op=kind_op)
            return None

        running: dict[asyncio.Task, tuple[Transport, bool, bool, bool, list[bool], float, str]] = {}

        def launch(t: Transport, is_hedge: bool, d_probe: bool, t_probe: bool, sname: str) -> None:
            entered = False
            try:
                to, th = self._timeout_and_th(
                    t, did, kind_op, self._has_usable_next(did, remaining), sname
                )
                released = [False]
                launch_t0 = self._clock()

                async def _run_attempt() -> T:
                    return await self._attempt(
                        t, did, fn, kind_op, to, _sname=sname, _th=th,
                        _is_probe=d_probe, _t_probe=t_probe, _released=released,
                    )

                task = asyncio.ensure_future(_run_attempt())
                running[task] = (t, is_hedge, d_probe, t_probe, released, launch_t0, sname)
                entered = True
            finally:
                if not entered:
                    self._release_path(t, did, d_probe, t_probe, sname)

        first = next_path()
        cur_has_tail = False
        if first is not None:
            launched = False
            try:
                cur_has_tail = (
                    first_has_tail
                    if first[0] is cands[0]
                    else self._has_tail(first[0], did, _sname=first[3])
                )
                launched = True
                launch(first[0], False, first[1], first[2], first[3])
            finally:
                if not launched:
                    self._release_path(first[0], did, first[1], first[2], first[3])
        winner_found = False
        try:
            while running:
                done: set[asyncio.Task]
                if (
                    hedge
                    and len(running) == 1
                    and len(self._bg_tasks) < 512
                    and cur_has_tail
                    and self._hedge_allowed_for(next(iter(running.values()))[0], did)
                    and peek_hedge() is not None
                ):
                    (only_t, _, _, _, _, _, only_sname), = running.values()
                    done, _ = await asyncio.wait(
                        running,
                        timeout=self._hedge_delay(only_t, did, kind_op, _sname=only_sname),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        hp = pop_hedge()
                        if hp is not None:
                            h, d_p, t_p, h_sname = hp
                            launched = False
                            try:
                                self._bump(h, did, "hedged", op=kind_op)
                                launched = True
                                launch(h, True, d_p, t_p, h_sname)
                            finally:
                                if not launched:
                                    self._release_path(h, did, d_p, t_p, h_sname)
                        continue
                else:
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                stop_failover = False
                for task in done:
                    t, is_hedge, _, _, _, _, _ = running.pop(task)
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is None:
                        winner_found = True
                        if is_hedge:
                            self._bump(t, did, "hedge_wins", op=kind_op)
                            now_win = self._clock()
                            for lt, l_is_hedge, _, _, _, l_t0, l_sname in running.values():
                                if not l_is_hedge:
                                    lose_ms = max(0.0, (now_win - l_t0) * 1000.0)
                                    for st_obj in self._all_stats(lt, did, kind_op, l_sname):
                                        st_obj.add_latency(lose_ms, now_win)
                                    self._record_route_sample(l_sname, did, kind_op, lose_ms, False)
                        return task.result(), t
                    if isinstance(exc, NotSupported):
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
                        launched = False
                        try:
                            cur_has_tail = self._has_tail(nxt[0], did, _sname=nxt[3])
                            launched = True
                            launch(nxt[0], False, nxt[1], nxt[2], nxt[3])
                        finally:
                            if not launched:
                                self._release_path(nxt[0], did, nxt[1], nxt[2], nxt[3])
        finally:
            to_wait: list[asyncio.Task] = []
            for task, (t, _, d_p, t_p, released, _, l_sname) in running.items():
                if not task.done():
                    if not released[0]:
                        released[0] = True
                        self._release_path(t, did, d_p, t_p, l_sname)
                    task.cancel()
                    to_wait.append(task)
                    self._bump(t, did, "cancelled", op=kind_op)
                elif not task.cancelled():
                    task.exception()
            if to_wait:
                if winner_found:
                    for ltask in to_wait:
                        self._bg_tasks.add(ltask)
                        ltask.add_done_callback(self._retrieve_bg)
                else:
                    await asyncio.gather(*to_wait, return_exceptions=True)

        return self._route_failed(op, did, errors, skipped, timeout_failover=timeout_failover)
    def _route_failed(
        self,
        op: str,
        did: str,
        errors: list[tuple[Transport, BaseException]],
        skipped: int,
        *,
        timeout_failover: bool = True,
    ) -> Any:
        if errors:
            detail = ", ".join(f"{self.name_of(t)}: {type(e).__name__}" for t, e in errors)
            last = errors[-1][1]
            if not timeout_failover and (_is_ambiguous(last) or _is_timeout(last)):
                raise AmbiguousTransportError(f"{op} {did}: outcome unknown ({detail})") from last
            raise TransportError(f"{op} {did}: all paths failed ({detail})") from last
        if skipped:
            raise NoRoute(f"{op} {did}: every usable circuit is open")
        raise NotSupported(f"{op} {did}: no transport supports it")
