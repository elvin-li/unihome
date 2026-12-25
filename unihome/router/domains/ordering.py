"""Candidate ordering, local-first priority, stall detection, push freshness, and hedging."""
from __future__ import annotations



import math
from collections.abc import Sequence
from typing import Any

from unihome.core.types import TransportKind
from unihome.transports.base import Transport

from ..breaker import BreakerState, CircuitBreaker
from ..config import is_cloud
from ..metrics import PathStats
from ..router import (
    _ALL_KINDS,
    _INF,
    _KIND_BY_VALUE,
    _LOG,
    _NO_CAP_HOLD,
    _OrderCheck,
    _OrderEntry,
)


class RouterOrderingMixin:
    """Route candidate ordering, push-freshness tracking, exploration, and adaptive timeouts."""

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

    def _stall_state(self, t: Transport) -> tuple[bool, set[str]]:
        name = self.stats_name(t)
        memo = self._stall_memo
        if memo is not None:
            hit = memo.get(name)
            if hit is not None:
                return hit
        now = self._clock()
        healthy: set[str] = set()
        stalled_dids: set[str] = set()
        marks = self._stall.get(name)
        if marks:
            hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
            hset = self._stall_healthy.get(name)
            for d, (ts, ok) in list(marks.items()):
                if now - ts > hold:
                    del marks[d]
                    if hset is not None:
                        hset.discard(d)
                    continue
                stalled_dids.add(d)
                if ok:
                    healthy.add(d)
            if hset is not None and not hset:
                del self._stall_healthy[name]
            if not marks:
                del self._stall[name]
                self._stall_healthy.pop(name, None)
                if not self._stall:
                    self._stall_min_expiry = _INF
        fl = self._inflight.get(name)
        if fl:
            for t0, th, d, ok in fl.values():
                if now - t0 > th:
                    stalled_dids.add(d)
                    if ok:
                        healthy.add(d)
        res = (len(healthy) >= max(1, self.config.stall_min_devices), stalled_dids)
        if memo is not None:
            memo[name] = res
        return res
    def _stalled(self, t: Transport, did: str) -> bool:
        """True while ``t`` is stalled for ``did``: an attempt for ``did`` itself is pending
        past its adaptive timeout or was cut there, or that holds for at least
        ``stall_min_devices`` devices that were healthy on ``t`` when their attempt started
        (a hung hub), until ``t`` completes an attempt or the cut is older than its cap.

        One device going quiet on a path that reaches many devices directly (miio LAN)
        therefore never pushes that path back for the others."""
        hub_stalled, stalled_dids = self._stall_state(t)
        return hub_stalled or did in stalled_dids
    def _append_by_latency(self, out: list[Transport], group: list[Transport], did: str, op: str,
                           sts: dict[int, BreakerState], snames: dict[int, str] | None,
                           why: dict[int, list[str]] | None,
                           *, _lat_cache: dict[int, float | None] | None = None) -> None:
        ratio = self.config.faster_ratio
        cloud_map = self._cloud
        if len(group) == 2:
            a, b = group[0], group[1]
            ida, idb = id(a), id(b)
            if _lat_cache is not None:
                la = _lat_cache[ida]
                lb = _lat_cache[idb]
            else:
                la = self._latency(a, did, "p50", op, snames[ida] if snames is not None else None)
                lb = self._latency(b, did, "p50", op, snames[idb] if snames is not None else None)
            b_cloud = cloud_map.get(idb, is_cloud(b.kind))
            a_cloud = cloud_map.get(ida, is_cloud(a.kind))
            if (
                la is not None
                and lb is not None
                and sts[idb] is BreakerState.CLOSED
                and not (b_cloud and not a_cloud)
                and lb * ratio < la
            ):
                if why is not None:
                    why[idb].append("faster")
                out.append(b)
                out.append(a)
            else:
                out.append(a)
                out.append(b)
            return
        lat = _lat_cache if _lat_cache is not None else {
            id(t): self._latency(t, did, "p50", op, snames[id(t)] if snames is not None else None)
            for t in group
        }
        remaining = list(group)
        used = [False] * len(remaining)
        rem_count = len(remaining)
        while rem_count > 1:
            best_idx = -1
            for idx, item in enumerate(remaining):
                if not used[idx]:
                    best_idx = idx
                    best = item
                    break
            first_idx = best_idx
            rb = lat[id(best)]
            saw_local = not cloud_map.get(id(best), is_cloud(best.kind))
            for idx in range(first_idx + 1, len(remaining)):
                if used[idx]:
                    continue
                c = remaining[idx]
                cid = id(c)
                rc = lat[cid]
                c_cloud = cloud_map.get(cid, is_cloud(c.kind))
                if not c_cloud:
                    saw_local = True
                if (rb is not None and rc is not None and sts[cid] is BreakerState.CLOSED
                        and not (c_cloud and saw_local)
                        and rc * ratio < rb):
                    best_idx, best, rb = idx, c, rc
            if why is not None and best_idx != first_idx:
                why[id(best)].append("faster")
            used[best_idx] = True
            rem_count -= 1
            out.append(best)
        for idx, item in enumerate(remaining):
            if not used[idx]:
                out.append(item)
    def _by_latency(self, group: list[Transport], did: str, op: str,
                    sts: dict[int, BreakerState], why: dict[int, list[str]] | None) -> list[Transport]:
        """Priority order; a later path moves ahead only when its circuit is closed and its
        measured latency for ``op`` is more than ``faster_ratio`` lower. A cloud path never
        overtakes any preceding local path on latency."""
        if len(group) < 2:
            return list(group)
        out: list[Transport] = []
        self._append_by_latency(out, group, did, op, sts, None, why)
        return out
    @staticmethod
    def _is_standby(t: Transport, did: str) -> bool:
        fn = getattr(t, "is_standby_for", None)
        if callable(fn):
            try:
                return bool(fn(did))
            except Exception:
                return False
        return False
    def _get_push(self, t: Transport, did: str, _name: str | None = None) -> tuple[float, int] | None:
        n = _name if _name is not None else self._names[id(t)]
        hit = self._push.get((n, did))
        if hit is not None:
            return hit
        if self._is_standby(t, did):
            return None
        same_kind = self._by_kind.get(t.kind, ())
        if len(same_kind) > 1:
            for ot in same_kind:
                if ot is not t and (self._names[id(ot)], did) in self._push:
                    return None
        return self._push.get((t.kind, did))
    def _push_fresh(self, t: Transport, did: str, _name: str | None = None) -> bool:
        c = self.config
        if not c.prefer_push_reads:
            return False
        seen = self._get_push(t, did, _name)
        if seen is None or self._clock() - seen[0] > c.push_fresh_s:
            return False
        return self._is_push_for(t, did)
    def _is_push(self, t: Transport) -> bool:
        try:
            return bool(t.supports_push)
        except Exception:
            return False
    def _is_push_for(self, t: Transport, did: str) -> bool:
        has_push = getattr(t, "has_push", None)
        if callable(has_push):
            try:
                return bool(has_push(did))
            except Exception:
                return False
        return self._is_push(t)
    def is_push_active_for(self, t: Transport, did: str) -> bool:
        """True when *t* is actively usable for *did* (not superseded by pin, standby, or open breaker)."""
        pin = self._pins.get(did)
        if pin is not None and self.name_of(t) != pin:
            return False
        is_sb = getattr(t, "is_standby_for", None)
        if callable(is_sb):
            try:
                if is_sb(did):
                    return False
            except Exception:
                pass
        sn = self.stats_name(t)
        tbr = self._transport_breakers.get(sn)
        if tbr is not None and tbr.state is BreakerState.OPEN:
            return False
        br = self._breakers.get((sn, did))
        if br is not None and br.state is BreakerState.OPEN:
            return False
        return True
    def _is_push_source_for(self, kind: TransportKind, did: str) -> bool:
        """Per-device push capability check for bus publications from ``kind``."""
        ts = self._by_kind.get(kind)
        if not ts:
            return True
        found_reach = False
        for t in ts:
            if self._reaches(t, did):
                found_reach = True
                if self._is_push_for(t, did):
                    return True
        if found_reach:
            return False
        return any(self._is_push(t) for t in ts)
    def has_recent_push(self, did: str) -> bool:
        """O(1) check whether an active push-capable source pushed for ``did`` within ``push_fresh_s``."""
        ts = self._last_push_did.get(did)
        now = self._clock()
        fresh_s = self.config.push_fresh_s
        if ts is None or (now - ts) > fresh_s:
            return False
        pin = self._pins.get(did)
        if pin is not None:
            hit = self._push.get((pin, did))
            if hit is None or (now - hit[0]) > fresh_s:
                return False
            return any(
                self.name_of(t) == pin and self.is_push_active_for(t, did) and self._is_push_for(t, did)
                for ts_k in self._by_kind.values()
                for t in ts_k
            )
        has_open = any(
            (b := self._breakers.get(bk)) is not None and b.state is BreakerState.OPEN
            for bk in self._breakers_by_did.get(did, ())
        ) or any(tb.state is BreakerState.OPEN for tb in self._transport_breakers.values())
        if not has_open:
            return True
        for k in _ALL_KINDS:
            hit = self._push.get((k, did))
            if hit is None or (now - hit[0]) > fresh_s:
                continue
            ts_k = self._by_kind.get(k)
            if not ts_k:
                return True
            if any(self.is_push_active_for(t, did) and self._is_push_for(t, did) for t in ts_k):
                return True
        return False
    def push_sources(self, did: str) -> list[TransportKind]:
        """Kinds that pushed state or events for ``did`` within ``push_fresh_s``, newest first.
        A poller can skip a device that has one. Sync, I/O-free."""
        if not self._push:
            return []
        now = self._clock()
        fresh_s = self.config.push_fresh_s
        fresh: list[tuple[float, TransportKind]] = []
        for k in _ALL_KINDS:
            hit = self._push.get((k, did))
            if hit is not None and now - hit[0] <= fresh_s and self._is_push_source_for(k, did):
                fresh.append((hit[0], k))
        if len(fresh) <= 1:
            return [fresh[0][1]] if fresh else []
        fresh.sort(key=lambda x: -x[0])
        return [k for _, k in fresh]
    def _reaches(self, t: Transport, did: str) -> bool:
        try:
            return bool(t.can_reach(did))
        except Exception:
            _LOG.warning("can_reach failed on %s", self.name_of(t), exc_info=True)
            return False
    def _explore(self, did: str, cands: Sequence[Transport]) -> Sequence[Transport]:
        n = self._read_count.get(did, 0) + 1
        self._read_count[did] = n
        if len(self._read_count) > 65536:
            self._read_count.clear()
        if n % self.config.explore_every or self._pins.get(did) is not None:
            return cands
        now = self._clock()
        c = self.config
        if c.explore_skip_push_p50_ms > 0 and cands:
            primary = cands[0]
            if not is_cloud(primary.kind):
                sn_prim = self.stats_name(primary)
                br, br_st = self._peek_breaker(primary, did, sn_prim)
                _, tst = self._peek_tbreaker(primary, sn_prim)
                if (
                    self._combine_states(br_st, tst) is BreakerState.CLOSED
                    and (br is None or br.consecutive_failures == 0)
                    and not self._demoted(primary, did, "read", sn_prim)
                    and self._push_fresh(primary, did)
                ):
                    ps_prim = self._op_stats.get((sn_prim, did, "read"))
                    no_recent_err = (
                        ps_prim is None
                        or ps_prim.last_fail is None
                        or (now - ps_prim.last_fail) > c.failure_memory
                    )
                    p50 = self._latency(primary, did, "p50", "read", sn_prim)
                    if no_recent_err and p50 is not None and p50 <= c.explore_skip_push_p50_ms:
                        prim_prio = self._priority(primary)
                        higher_stale = any(
                            not is_cloud(t.kind)
                            and not self._is_standby(t, did)
                            and self._priority(t) < prim_prio
                            and self._combine_states(
                                self._peek_breaker(t, did)[1],
                                self._peek_tbreaker(t)[1],
                            ) is not BreakerState.OPEN
                            and not self._demoted(t, did, "read")
                            and (
                                (ps_t := self._op_stats.get((self.stats_name(t), did, "read"))) is None
                                or ps_t.last_ok is None
                                or now - ps_t.last_ok > c.explore_stale_s
                            )
                            for t in cands[1:]
                        )
                        if not higher_stale:
                            return cands
        for i, t in enumerate(cands[1:], 1):
            sn_t = self.stats_name(t)
            _, br_st = self._peek_breaker(t, did, sn_t)
            _, tst = self._peek_tbreaker(t, sn_t)
            st_t = self._combine_states(br_st, tst)
            if is_cloud(t.kind) or st_t is BreakerState.OPEN or self._demoted(t, did, "read", sn_t) or self._is_standby(t, did):
                continue
            ps = self._op_stats.get((sn_t, did, "read"))
            if (
                st_t is BreakerState.HALF_OPEN
                or ps is None
                or ps.samples < self.config.min_samples
                or ps.last_ok is None
                or now - ps.last_ok > self.config.explore_stale_s
            ):
                self._bump(t, did, "explored", op="read")
                return [t, *cands[:i], *cands[i + 1:]]
        return cands
    def _has_tail(self, t: Transport, did: str, *, _sname: str | None = None) -> bool:
        """False only when ``t``'s reads for ``did`` (or path-wide reads) are measured and
        their p99 is within ``hedge_tail_ratio`` x p50 or within the hedge delay."""
        c = self.config
        if c.hedge_tail_ratio <= 0:
            return True
        sname = _sname if _sname is not None else self.stats_name(t)
        ps = self._op_stats.get((sname, did, "read"))
        if ps is None or ps.samples < c.timeout_min_samples:
            ps = self._nop_stats.get((sname, "read"))
        if ps is None or ps.samples < c.timeout_min_samples:
            return True
        p50, p99 = ps.p50() or 0.0, ps.p99() or 0.0
        # a tail that never outlasts the hedge delay would never fire a hedge either
        return p99 > c.hedge_tail_ratio * p50 and p99 >= self._hedge_delay(t, did, _sname=sname) * 1000.0
    def _hedge_allowed_for(self, t: Transport, did: str) -> bool:
        return not did.startswith("blt.") and t.kind not in self.config.hedge_disabled_kinds
    def _may_hedge(self, t: Transport, did: str | None = None) -> bool:
        if did is not None and self._is_standby(t, did):
            return False
        return self.config.hedge_to_cloud or not is_cloud(t.kind)
    def _hedge_delay(self, t: Transport, did: str, op: str = "read", *, _sname: str | None = None) -> float:
        c = self.config
        p95 = self._latency(t, did, "p95", op, _sname=_sname)
        d = c.hedge_default_delay if p95 is None else p95 / 1000.0
        return min(max(d, c.hedge_min_delay), c.hedge_max_delay)
    # ------------------------------------------------------------ one attempt
    def attempt_timeout(self, t: Transport, did: str, op: str = "read",
                        has_next: bool = False) -> float | None:
        """Timeout (s) for one attempt on ``t``. Reads with a path left to fail over to use
        the adaptive timeout once ``timeout_min_samples`` reads are measured; everything
        else uses the configured cap."""
        return self._timeout_src(t, did, op, has_next)[0]
    def _timeout_src(self, t: Transport, did: str, op: str,
                     has_next: bool, _sname: str | None = None) -> tuple[float | None, str]:
        cap = self.config.timeout_for(t.kind)
        if not has_next:
            return cap, "cap"
        adaptive = self._adaptive(t, did, op, _sname)
        if adaptive is None or (cap is not None and cap <= adaptive):
            return cap, "cap"
        return adaptive, "measured"
    def _adaptive(self, t: Transport, did: str, op: str, _sname: str | None = None) -> float | None:
        """Measured timeout (s) for a read or write on ``t``, uncapped, or None while the op
        has fewer than ``timeout_min_samples`` samples (device window, then path window),
        for actions, or when turned off."""
        c = self.config
        if op == "read":
            if not c.adaptive_read_timeout:
                return None
            floor = c.timeout_floor(t.kind, self._names[id(t)])
        elif op == "write":
            if not c.adaptive_write_timeout:
                return None
            floor = max(c.write_timeout_floor, c.timeout_floor(t.kind, self._names[id(t)]))
        else:
            return None
        n = _sname if _sname is not None else self.stats_name(t)
        for ps in (self._op_stats.get((n, did, op)), self._nop_stats.get((n, op))):
            if ps is not None and ps.samples >= c.timeout_min_samples:
                return max(floor, (ps.p99() or 0.0) * c.timeout_p99_mult / 1000.0)
        return None
    def _stall_threshold(
        self, t: Transport, did: str, op: str, _sname: str | None = None
    ) -> float | None:
        a = self._adaptive(t, did, op, _sname)
        if a is None:
            return None
        cap = self.config.timeout_for(t.kind)
        return a if cap is None else min(a, cap)
    def _timeout_and_th(
        self, t: Transport, did: str, op: str, has_next: bool, sname: str
    ) -> tuple[float | None, float | None]:
        cap = self.config.timeout_for(t.kind)
        adaptive = self._adaptive(t, did, op, sname)
        if adaptive is None:
            return cap, None
        th = adaptive if cap is None else min(adaptive, cap)
        to = th if has_next else cap
        return to, th
