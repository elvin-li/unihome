# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'ordering' == '__init__' else _il.import_module('.ordering', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterOrderingMixinSplitMixin1:
    __slots__ = ()

    # ------------------------------------------------------------ ordering
    def _latency_with_ps(
        self, t: Transport, did: str, op: str, sn: str
    ) -> tuple[float | None, PathStats | None, tuple[PathStats, ...]]:
        ms = self.config.min_samples
        upper: list[PathStats] = []
        ps = self._op_stats.get((sn, did, op))
        if ps is not None:
            if ps.samples >= ms:
                return ps.p50(), ps, ()
            upper.append(ps)
        ps = self._nop_stats.get((sn, op))
        if ps is not None:
            if ps.samples >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        ps = self._path_stats.get((sn, did))
        if ps is not None:
            if ps.samples >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        ps = self._name_stats.get(sn)
        if ps is not None:
            if ps.samples >= ms:
                return ps.p50(), ps, tuple(upper)
            upper.append(ps)
        rtt = self._transport_rtt(t)
        return (rtt, None, tuple(upper)) if rtt is not None else (None, None, tuple(upper))
    def _get_order_cached(
        self, did: str, op: str
    ) -> tuple[tuple[Transport, ...], tuple[tuple[Transport, BreakerState], ...], tuple[str, ...]]:
        t_sorted = self._t_sorted
        if not t_sorted:
            return (), (), ()
        if len(t_sorted) == 1:
            _, t0, _, _, _ = t_sorted[0]
            if not self._reaches(t0, did):
                return (), (), ()
            sn0 = self.stats_name(t0)
            _, br_st = self._peek_breaker(t0, did, sn0)
            _, tst = self._peek_tbreaker(t0, sn0)
            st = self._combine_states(br_st, tst)
            return (t0,), ((t0, st),), (sn0,)

        mask = 0
        standby_mask = 0
        hit_count = 0
        hit_entry = None
        for entry in t_sorted:
            bit, t, tname, _, _ = entry
            try:
                if t.can_reach(did):
                    mask |= bit
                    if self._is_standby(t, did):
                        standby_mask |= bit
                    hit_count += 1
                    hit_entry = entry
            except Exception:
                _LOG.warning("can_reach failed on %s", tname, exc_info=True)
        if mask == 0:
            return (), (), ()
        if hit_count == 1:
            _, t0, tname0, _, _ = hit_entry  # type: ignore[misc]
            ch0 = self.channel_of(t0)
            sn0 = f"{tname0}@{ch0}" if ch0 is not None else tname0
            _, br_st = self._peek_breaker(t0, did, sn0)
            _, tst = self._peek_tbreaker(t0, sn0)
            st0 = self._combine_states(br_st, tst)
            return (t0,), ((t0, st0),), (sn0,)
        cache_mask = mask | (standby_mask << 32)

        now: float | None = None
        can_cache = True
        if self._stall:
            now = self._clock()
            if self._prune_stall(now):
                can_cache = False
        if can_cache and self._inflight:
            if now is None:
                now = self._clock()
            if now >= self._inflight_min_deadline:
                min_dl = _INF
                for fl in self._inflight.values():
                    for t0_in, th_in, _, _ in fl.values():
                        dl = t0_in + th_in
                        if dl < min_dl:
                            min_dl = dl
                self._inflight_min_deadline = min_dl
                if now >= min_dl:
                    can_cache = False

        c = self.config
        cfg_sig = (
            c.faster_ratio,
            c.min_samples,
            c.prefer_push_reads,
            c.push_fresh_s,
            c.demote_fail_rate,
            c.demote_min_attempts,
            c.failure_memory,
            c.transport_breaker_failures,
            c.rtt_stale_s,
        )
        did_gen = self._did_gen.get(did, 0)

        if can_cache:
            entry = self._order_cache.get((did, op))
            if entry is not None and (
                entry.topo_gen == self._topo_gen
                and entry.did_gen == did_gen
                and entry.stats_gen == self._stats_create_gen
                and entry.tbr_gen == self._tbr_gen
                and entry.reach_mask == cache_mask
                and entry.cfg_sig == cfg_sig
            ):
                if entry.valid_until != _INF:
                    if now is None:
                        now = self._clock()
                    if now > entry.valid_until:
                        entry = None
                if entry is not None:
                    min_samples = c.min_samples
                    lat_matters = entry.lat_matters
                    valid = True
                    for ck in entry.checks:
                        if ck.br is not None and ck.br.state is not ck.st:
                            valid = False
                            break
                        if ck.tbr is not None and ck.tbr.state is not ck.tst:
                            valid = False
                            break
                        try:
                            ch = getattr(ck.t, "channel", None)
                        except Exception:
                            ch = None
                        if (ch if isinstance(ch, str) and ch else None) != ck.ch:
                            valid = False
                            break
                        ops = ck.op_ps
                        if ops is not None and ops.gen != ck.op_gen:
                            valid = False
                            break
                        if lat_matters:
                            if ck.lat_ps is None and self._quant_rtt(self._transport_rtt(ck.t)) != ck.rtt:
                                valid = False
                                break
                            for ups in ck.upper_ps:
                                if ups.samples >= min_samples:
                                    valid = False
                                    break
                            if not valid:
                                break
                            lps = ck.lat_ps
                            if lps is not None:
                                srt = lps._sorted
                                if srt is not None and len(srt) == ck.lat_samples:
                                    cur_p50 = srt[ck.lat_p50_idx]
                                else:
                                    if lps.samples < min_samples:
                                        valid = False
                                        break
                                    cur_p50 = lps.p50()
                                    if cur_p50 is None:
                                        valid = False
                                        break
                                if ck.lat_exact:
                                    if cur_p50 != ck.lat_lo:
                                        valid = False
                                        break
                                elif not (ck.lat_lo < cur_p50 < ck.lat_hi):
                                    valid = False
                                    break
                        if ck.push_exp is not None and self._is_push_for(ck.t, did) != ck.push_exp:
                            valid = False
                            break
                    if valid:
                        return entry.cands, entry.order, entry.snames

        return self._build_order_entry(
            did, op, mask, cache_mask, t_sorted, cfg_sig, did_gen, can_cache, now
        )
    def _build_order_entry(
        self,
        did: str,
        op: str,
        mask: int,
        cache_mask: int,
        t_sorted: tuple[tuple[int, Transport, str, bool, TransportKind], ...],
        cfg_sig: tuple[Any, ...],
        did_gen: int,
        can_cache: bool,
        now: float | None,
    ) -> tuple[tuple[Transport, ...], tuple[tuple[Transport, BreakerState], ...], tuple[str, ...]]:
        c = self.config
        if now is None:
            now = self._clock()
        reach_meta: list[tuple[Transport, str, bool, TransportKind, CircuitBreaker | None, BreakerState, CircuitBreaker | None, BreakerState, str | None, str]] = []
        sts: dict[int, BreakerState] = {}
        snames: dict[int, str] = {}
        for bit, t, tname, cloud, kind in t_sorted:
            if not (mask & bit):
                continue
            tid = id(t)
            ch = self.channel_of(t)
            sname = f"{tname}@{ch}" if ch is not None else tname
            br, br_st = self._peek_breaker(t, did, sname)
            tbr, tst = self._peek_tbreaker(t, sname)
            st = self._combine_states(br_st, tst)
            sts[tid] = st
            snames[tid] = sname
            reach_meta.append((t, tname, cloud, kind, br, br_st, tbr, tst, ch, sname))

        pin = self._pins.get(did)
        pinned: list[Transport] = []
        local_pushy: list[Transport] = []
        local_usable: list[Transport] = []
        local_standby: list[Transport] = []
        cloud_pushy: list[Transport] = []
        cloud_usable: list[Transport] = []
        demoted: list[Transport] = []
        stalled: list[Transport] = []
        guarded: list[Transport] = []
        blocked: list[Transport] = []
        guards = self._guards.get(did) if op == "write" else None
        check_stall = not can_cache
        is_read = op == "read"
        ratio = c.faster_ratio
        prefer_push = c.prefer_push_reads
        push_fresh_s = c.push_fresh_s
        fail_mem = c.failure_memory
        demote_min = c.demote_min_attempts
        demote_rate = c.demote_fail_rate
        valid_until = _INF

        op_ps_map: dict[int, PathStats | None] = {}
        push_exp_map: dict[int, bool | None] = {}
        lat_info_map: dict[int, tuple[float | None, PathStats | None, tuple[PathStats, ...]]] = {}

        for t, tname, cloud, _kind, _br, _br_st, _tbr, _tst, _ch, sname in reach_meta:
            tid = id(t)
            st = sts[tid]
            ops = self._op_stats.get((sname, did, op))
            op_ps_map[tid] = ops
            is_dem = False
            if ops is not None and ops.last_fail is not None and now - ops.last_fail <= fail_mem:
                exp_fail = ops.last_fail + fail_mem
                if exp_fail < valid_until:
                    valid_until = exp_fail
                fr = ops.fail_rate(now, fail_mem, demote_min)
                is_dem = fr is not None and fr >= demote_rate

            push_exp: bool | None = None
            is_pf = False
            if is_read and prefer_push and st is BreakerState.CLOSED:
                seen = self._get_push(t, did, tname)
                if seen is not None and now - seen[0] <= push_fresh_s:
                    exp_push = seen[0] + push_fresh_s
                    if exp_push < valid_until:
                        valid_until = exp_push
                    push_exp = self._is_push_for(t, did)
                    is_pf = push_exp
            push_exp_map[tid] = push_exp

            if st is BreakerState.OPEN:
                if pin is not None and tname == pin:
                    blocked.insert(0, t)
                else:
                    blocked.append(t)
            elif pin is not None and tname == pin:
                pinned.append(t)
            elif guards and tname in guards:
                guarded.append(t)
            elif check_stall and self._stalled(t, did):
                stalled.append(t)
            elif is_dem:
                demoted.append(t)
            elif not cloud and self._is_standby(t, did):
                local_standby.append(t)
            elif is_pf:
                if not cloud:
                    lt_info = self._latency_with_ps(t, did, op, sname)
                    lat_info_map[tid] = lt_info
                    lt = lt_info[0]
                    faster_usable = False
                    if lt is not None and local_usable:
                        for u in local_usable:
                            uid = id(u)
                            lu_info = lat_info_map.get(uid)
                            if lu_info is None:
                                lu_info = lat_info_map[uid] = self._latency_with_ps(
                                    u, did, op, snames[uid]
                                )
                            lu = lu_info[0]
                            if lu is not None and lu * ratio < lt:
                                faster_usable = True
                                break
                    if faster_usable:
                        local_usable.append(t)
                    else:
                        local_pushy.append(t)
                else:
                    cloud_pushy.append(t)
            else:
                (cloud_usable if cloud else local_usable).append(t)

        out: list[Transport] = []
        if pinned:
            out.extend(pinned)
        for grp in (local_pushy, local_usable, local_standby, cloud_pushy, cloud_usable, demoted, stalled):
            if len(grp) == 1:
                out.append(grp[0])
            elif grp:
                lat_vals: dict[int, float | None] = {}
                for g in grp:
                    gid = id(g)
                    info = lat_info_map.get(gid)
                    if info is None:
                        info = lat_info_map[gid] = self._latency_with_ps(g, did, op, snames[gid])
                    lat_vals[gid] = info[0]
                self._append_by_latency(out, grp, did, op, sts, snames, None, _lat_cache=lat_vals)
        if guarded:
            out.extend(guarded)
        if blocked:
            out.extend(blocked)

        cands_t = tuple(out)
        order_t = tuple((t, sts[id(t)]) for t in out)
        snames_t = tuple(snames[id(t)] for t in out)

        if can_cache:
            comp_sets: list[list[Transport]] = []
            if len(local_pushy) + len(local_usable) >= 2:
                comp_sets.append([*local_pushy, *local_usable])
            for grp in (local_standby, cloud_pushy, cloud_usable, demoted, stalled):
                if len(grp) >= 2:
                    comp_sets.append(grp)
            lat_matters = bool(comp_sets)
            compared_ids: set[int] = set()
            bounds: dict[int, tuple[float, float, bool]] = {}
            for peers in comp_sets:
                for p in peers:
                    pid = id(p)
                    compared_ids.add(pid)
                    if pid not in lat_info_map:
                        lat_info_map[pid] = self._latency_with_ps(p, did, op, snames[pid])
                for p in peers:
                    pid = id(p)
                    pv = lat_info_map[pid][0]
                    if pv is None:
                        continue
                    lo, hi, exact = -_INF, _INF, False
                    for u in peers:
                        if u is p:
                            continue
                        uv = lat_info_map[id(u)][0]
                        if uv is None:
                            continue
                        b1 = uv * ratio
                        if pv == b1:
                            lo = hi = pv
                            exact = True
                            break
                        if pv > b1:
                            if b1 > lo:
                                lo = b1
                        elif b1 < hi:
                            hi = b1
                        if ratio > 0:
                            b2 = uv / ratio
                            if pv == b2:
                                lo = hi = pv
                                exact = True
                                break
                            if pv > b2:
                                if b2 > lo:
                                    lo = b2
                            elif b2 < hi:
                                hi = b2
                    bounds[pid] = (lo, hi, exact)

            checks: list[_OrderCheck] = []
            for t, _tname, _cloud, _kind, br, br_st, tbr, tst, ch, _sname in reach_meta:
                tid = id(t)
                ops = op_ps_map[tid]
                linfo = lat_info_map.get(tid) if lat_matters else None
                lps = linfo[1] if linfo is not None else None
                upper = linfo[2] if linfo is not None else ()
                lo, hi, exact = bounds.get(tid, (-_INF, _INF, False)) if lat_matters else (-_INF, _INF, False)
                lps_used = lps if tid in bounds else None
                if lps_used is not None and lps_used._sorted is not None:
                    l_samples = len(lps_used._sorted)
                    l_idx = max(1, math.ceil(0.5 * l_samples)) - 1
                else:
                    l_samples = 0
                    l_idx = 0
                checks.append(
                    _OrderCheck(
                        t=t,
                        br=br,
                        st=br_st,
                        tbr=tbr,
                        tst=tst,
                        ch=ch,
                        rtt=self._quant_rtt(self._transport_rtt(t)) if (lat_matters and lps_used is None) else None,
                        op_ps=ops,
                        op_gen=ops.gen if ops is not None else 0,
                        lat_ps=lps_used,
                        lat_samples=l_samples,
                        lat_p50_idx=l_idx,
                        lat_lo=lo,
                        lat_hi=hi,
                        lat_exact=exact,
                        upper_ps=upper if tid in compared_ids else (),
                        push_exp=push_exp_map[tid],
                    )
                )
            max_entries = max(1024, c.max_tracked_devices * 3) if c.max_tracked_devices > 0 else 0
            if max_entries and len(self._order_cache) >= max_entries:
                for k_old in list(self._order_cache)[: max(1, max_entries // 8)]:
                    del self._order_cache[k_old]
            self._order_cache[(did, op)] = _OrderEntry(
                topo_gen=self._topo_gen,
                did_gen=did_gen,
                stats_gen=self._stats_create_gen,
                tbr_gen=self._tbr_gen,
                cfg_sig=cfg_sig,
                reach_mask=cache_mask,
                valid_until=valid_until,
                cands=cands_t,
                order=order_t,
                snames=snames_t,
                checks=tuple(checks),
                lat_matters=lat_matters,
            )
        return cands_t, order_t, snames_t
    def candidates(self, did: str, op: str = "read") -> list[Transport]:
        """Ordered paths for ``did`` and ``op`` (read / write / action).

        Pinned path first (unless its circuit is open), then healthy local paths before
        healthy cloud paths (each ordered by push freshness on reads, then priority with the
        2x latency rule on the op's own latency), then demoted/stalled/guarded paths, then
        open circuits.
        """
        transports = self._transports
        if not transports:
            return []
        if len(transports) == 1:
            t0 = transports[0]
            return [t0] if self._reaches(t0, did) else []
        cands, _, _ = self._get_order_cached(did, op)
        return list(cands)
    def _compute_reach_meta(
        self, did: str
    ) -> list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]]:
        t_sorted = self._t_sorted
        if not t_sorted:
            return []
        out: list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]] = []
        for _bit, t, tname, cloud, kind in t_sorted:
            if not self._reaches(t, did):
                continue
            tid = id(t)
            ch = self.channel_of(t)
            sn = f"{tname}@{ch}" if ch is not None else tname
            _, br_st = self._peek_breaker(t, did, sn)
            _, tst = self._peek_tbreaker(t, sn)
            st = self._combine_states(br_st, tst)
            standby = self._is_standby(t, did)
            out.append((t, tid, tname, cloud, kind, ch, sn, st, standby))
        return out
    def _order(
        self,
        did: str,
        op: str,
        why: dict[int, list[str]] | None,
        *,
        _reach_meta: list[tuple[Transport, int, str, bool, TransportKind, str | None, str, BreakerState, bool]] | None = None,
    ) -> list[tuple[Transport, BreakerState]]:
        if why is None:
            _, order, _ = self._get_order_cached(did, op)
            return list(order)
        if _reach_meta is None:
            _reach_meta = self._compute_reach_meta(did)
        if not _reach_meta:
            return []

        sts: dict[int, BreakerState] = {}
        snames: dict[int, str] = {}
        standby_map: dict[int, bool] = {}
        for _t, tid, _tname, _cloud, _kind, _ch, sn, st, standby in _reach_meta:
            sts[tid] = st
            snames[tid] = sn
            standby_map[tid] = standby
        pin = self._pins.get(did)
        pinned: list[Transport] = []
        local_pushy: list[Transport] = []
        local_usable: list[Transport] = []
        local_standby: list[Transport] = []
        cloud_pushy: list[Transport] = []
        cloud_usable: list[Transport] = []
        demoted: list[Transport] = []
        stalled: list[Transport] = []
        guarded: list[Transport] = []
        blocked: list[Transport] = []
        guards = self._guards.get(did) if op == "write" else None
        if self._stall:
            self._prune_stall(self._clock())
        check_stall = bool(self._stall or self._inflight)
        is_read = op == "read"
        ratio = self.config.faster_ratio
        for t, tid, tname, cloud, _kind, _ch, sname, st, standby in _reach_meta:
            if st is BreakerState.OPEN:
                (blocked.insert(0, t) if pin is not None and tname == pin
                 else blocked.append(t))
                why[tid].append("circuit_open")
            elif pin is not None and tname == pin:
                pinned.append(t)
                why[tid].append("pinned")
            elif guards and tname in guards:
                guarded.append(t)               # writes skip it (``_route``); shown last
                why[tid].append("write_guard")
            elif check_stall and self._stalled(t, did):
                stalled.append(t)
                why[tid].append("stalled")
            elif self._demoted(t, did, op, sname):
                demoted.append(t)
                why[tid].append("demoted_failures")
            elif not cloud and standby:
                local_standby.append(t)
                why[tid].append("standby")
            elif is_read and st is BreakerState.CLOSED and self._push_fresh(t, did, tname):
                lt = self._latency(t, did, "p50", op, sname) if not cloud else None
                faster_usable = (
                    not cloud
                    and lt is not None
                    and bool(local_usable)
                    and any(
                        (lu := self._latency(u, did, "p50", op, snames[id(u)])) is not None
                        and lu * ratio < lt
                        for u in local_usable
                    )
                )
                if faster_usable:
                    local_usable.append(t)
                else:
                    (cloud_pushy if cloud else local_pushy).append(t)
                    why[tid].append("push_fresh")
            else:
                (cloud_usable if cloud else local_usable).append(t)

        out: list[Transport] = []
        if pinned:
            out.extend(pinned)
        for grp in (local_pushy, local_usable, local_standby, cloud_pushy, cloud_usable, demoted, stalled):
            if len(grp) == 1:
                out.append(grp[0])
            elif grp:
                self._append_by_latency(out, grp, did, op, sts, snames, why)
        if guarded:
            out.extend(guarded)
        if blocked:
            out.extend(blocked)
        return [(t, sts[id(t)]) for t in out]
    def _hold_for_path(self, path: str) -> float:
        base = path.split("@", 1)[0].split("#", 1)[0]
        kind = _KIND_BY_VALUE.get(base)
        if kind is None:
            return _NO_CAP_HOLD
        return self.config.timeout_for(kind) or _NO_CAP_HOLD
    def _prune_stall(self, now: float) -> bool:
        if not self._stall:
            self._stall_healthy.clear()
            self._stall_min_expiry = _INF
            return False
        if self._stall_min_expiry != _INF and now < self._stall_min_expiry:
            return True
        min_exp = _INF
        for path, marks in list(self._stall.items()):
            hold = self._hold_for_path(path)
            hset = self._stall_healthy.get(path)
            for d, (ts, _ok) in list(marks.items()):
                exp = ts + hold
                if now > exp:
                    del marks[d]
                    if hset is not None:
                        hset.discard(d)
                elif exp < min_exp:
                    min_exp = exp
            if hset is not None and not hset:
                del self._stall_healthy[path]
            if not marks:
                del self._stall[path]
                self._stall_healthy.pop(path, None)
        self._stall_min_expiry = min_exp
        return bool(self._stall)
