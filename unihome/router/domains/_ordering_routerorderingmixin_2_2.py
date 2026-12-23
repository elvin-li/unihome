# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'ordering' == '__init__' else _il.import_module('.ordering', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterOrderingMixinSplitMixin2:
    __slots__ = ()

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
        while len(remaining) > 1:
            best = remaining[0]
            rb = lat[id(best)]
            saw_local = not cloud_map.get(id(best), is_cloud(best.kind))
            for c in remaining[1:]:
                cid = id(c)
                rc = lat[cid]
                c_cloud = cloud_map.get(cid, is_cloud(c.kind))
                if not c_cloud:
                    saw_local = True
                if (rb is not None and rc is not None and sts[cid] is BreakerState.CLOSED
                        and not (c_cloud and saw_local)
                        and rc * ratio < rb):
                    best, rb = c, rc
            if why is not None and best is not remaining[0]:
                why[id(best)].append("faster")
            out.append(best)
            remaining.remove(best)
        out.extend(remaining)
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
