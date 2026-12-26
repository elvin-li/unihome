"""Path circuit breakers, concurrency semaphores, RTT quantiles, and demotion scoring."""
from __future__ import annotations

import math
import time

from unihome.transports.base import Transport

from ..breaker import BreakerState, CircuitBreaker
from ..metrics import PathStats
from ..router import OPS, _OP_CODES


class RouterHealthStatsMixin:
    """Per-path and per-device health, circuit breaker, and latency metrics."""

    def _prune_path_stats(self) -> None:
        if len(self._name_stats) <= 512 and len(self._nop_stats) <= 1024:
            return
        active = {self.stats_name(t) for t in self._transports}
        active.update(self.name_of(t) for t in self._transports)
        deleted = False
        if len(self._name_stats) > 512:
            for k in [k for k in self._name_stats if k not in active]:
                del self._name_stats[k]
                self._latency_table.reset_path(k)
                self._ps_latency_table.reset_path(k)
                deleted = True
                if len(self._name_stats) <= 256:
                    break
        if len(self._nop_stats) > 1024:
            for k in [k for k in self._nop_stats if k[0] not in active]:
                del self._nop_stats[k]
                deleted = True
                if len(self._nop_stats) <= 512:
                    break
        if deleted:
            self._stats_create_gen += 1
            self._all_stats_c.clear()
            self._all_stats_by_did.clear()

    def _breaker(self, t: Transport, did: str, _sname: str | None = None) -> CircuitBreaker:
        sn = _sname if _sname is not None else self.stats_name(t)
        k = (sn, did)
        b = self._breakers.get(k)
        if b is None:
            c = self.config
            b = CircuitBreaker(
                c.breaker_failures, c.breaker_cooldown, c.breaker_max_cooldown,
                self._clock, jitter=c.breaker_jitter,
            )
            self._breakers[k] = b
            self._breakers_by_did.setdefault(did, set()).add(k)
            self._bump_did(did)
            self._touch_did(did)
        return b

    def _tbreaker(self, t: Transport, _sname: str | None = None) -> CircuitBreaker | None:
        c = self.config
        if c.transport_breaker_failures <= 0:
            return None
        sn = _sname if _sname is not None else self.stats_name(t)
        b = self._transport_breakers.get(sn)
        if b is None:
            b = CircuitBreaker(
                c.transport_breaker_failures, c.breaker_cooldown, c.breaker_max_cooldown,
                self._clock, jitter=c.breaker_jitter,
            )
            self._transport_breakers[sn] = b
            self._tbr_gen += 1
        return b

    def _peek_breaker(
        self, t: Transport, did: str, _sname: str | None = None
    ) -> tuple[CircuitBreaker | None, BreakerState]:
        sn = _sname if _sname is not None else self.stats_name(t)
        br = self._breakers.get((sn, did))
        return (br, br.state) if br is not None else (None, BreakerState.CLOSED)

    def _peek_tbreaker(
        self, t: Transport, _sname: str | None = None
    ) -> tuple[CircuitBreaker | None, BreakerState]:
        if self.config.transport_breaker_failures <= 0:
            return None, BreakerState.CLOSED
        sn = _sname if _sname is not None else self.stats_name(t)
        tbr = self._transport_breakers.get(sn)
        return (tbr, tbr.state) if tbr is not None else (None, BreakerState.CLOSED)

    @staticmethod
    def _combine_states(bs: BreakerState, ts: BreakerState) -> BreakerState:
        if bs is BreakerState.OPEN or ts is BreakerState.OPEN:
            return BreakerState.OPEN
        if bs is BreakerState.HALF_OPEN or ts is BreakerState.HALF_OPEN:
            return BreakerState.HALF_OPEN
        return bs

    def _acquire_path(self, t: Transport, did: str, _sname: str | None = None) -> tuple[bool, bool, bool]:
        sn = _sname if _sname is not None else self.stats_name(t)
        tbr, _ = self._peek_tbreaker(t, sn)
        t_probe = False
        if tbr is not None:
            t_ok, t_probe = tbr.acquire_slot()
            if not t_ok:
                return False, False, False
        br, _ = self._peek_breaker(t, did, sn)
        d_probe = False
        if br is not None:
            d_ok, d_probe = br.acquire_slot()
            if not d_ok:
                if tbr is not None:
                    tbr.release(t_probe)
                return False, False, False
        return True, d_probe, t_probe

    def _release_path(self, t: Transport, did: str, d_probe: bool, t_probe: bool,
                      _sname: str | None = None) -> None:
        if not d_probe and not t_probe:
            return
        sn = _sname if _sname is not None else self.stats_name(t)
        if d_probe:
            br = self._breakers.get((sn, did))
            if br is not None:
                br.release(True)
        if t_probe:
            tbr = self._transport_breakers.get(sn)
            if tbr is not None:
                tbr.release(True)

    def _stats(self, name: str | Transport, did: str) -> PathStats:
        sn = name if isinstance(name, str) else self.stats_name(name)
        k = (sn, did)
        s = self._path_stats.get(k)
        if s is None:
            s = self._path_stats[k] = PathStats(
                window=self.config.latency_window,
                fast_window=0,
                outcomes_window=0,
                track_ewma=False,
                _native_table=self._ps_latency_table,
                _native_key=(sn, did, 255),
            )
            self._path_stats_by_did.setdefault(did, set()).add(k)
            self._stats_create_gen += 1
            if "@" in sn:
                self._multi_channels.setdefault(sn.partition("@")[0], set()).add(sn)
            self._touch_did(did)
        return s

    def _nstats(self, n: str | Transport) -> PathStats:
        if not isinstance(n, str):
            n = self.stats_name(n)
        s = self._name_stats.get(n)
        if s is None:
            s = self._name_stats[n] = PathStats(
                window=self.config.latency_window,
                fast_window=0,
                outcomes_window=0,
                track_ewma=False,
                _native_table=self._ps_latency_table,
                _native_key=(n, "__path__", 255),
            )
            self._stats_create_gen += 1
            self._prune_path_stats()
        return s

    def _ostats(self, name: str, did: str, op: str) -> PathStats:
        k = (name, did, op)
        s = self._op_stats.get(k)
        if s is None:
            s = self._op_stats[k] = PathStats(
                window=self.config.latency_window,
                fast_window=0,
                track_ewma=False,
                _native_table=self._ps_latency_table,
                _native_key=(name, did, _OP_CODES.get(op, 0)),
            )
            self._op_stats_by_did.setdefault(did, set()).add(k)
            self._stats_create_gen += 1
            if "@" in name:
                self._multi_channels.setdefault(name.partition("@")[0], set()).add(name)
            self._touch_did(did)
        return s

    def _nostats(self, name: str, op: str) -> PathStats:
        k = (name, op)
        s = self._nop_stats.get(k)
        if s is None:
            s = self._nop_stats[k] = PathStats(
                window=self.config.latency_window,
                fast_window=0,
                outcomes_window=0,
                track_ewma=False,
                _native_table=self._ps_latency_table,
                _native_key=(name, "", _OP_CODES.get(op, 0)),
            )
            self._stats_create_gen += 1
            self._prune_path_stats()
        return s

    def _all_stats(self, t: Transport, did: str, op: str | None,
                   name: str | None = None) -> tuple[PathStats, ...]:
        n = name or self.stats_name(t)
        if op is None:
            return self._stats(n, did), self._nstats(n)
        ck = (n, did, op)
        cached = self._all_stats_c.get(ck)
        if cached is not None:
            return cached
        res = (self._stats(n, did), self._nstats(n), self._ostats(n, did, op), self._nostats(n, op))
        if len(self._all_stats_c) >= 4096:
            self._all_stats_c.clear()
            self._all_stats_by_did.clear()
        self._all_stats_c[ck] = res
        self._all_stats_by_did.setdefault(did, set()).add(ck)
        return res

    def _bump(self, t: Transport, did: str, counter: str, n: int = 1, op: str | None = None) -> None:
        stats = self._all_stats(t, did, op)
        if counter == "skipped_open":
            for s in stats:
                s.skipped_open += n
        elif counter == "hedged":
            for s in stats:
                s.hedged += n
        elif counter == "hedge_wins":
            for s in stats:
                s.hedge_wins += n
        elif counter == "cancelled":
            for s in stats:
                s.cancelled += n
        elif counter == "explored":
            for s in stats:
                s.explored += n
        elif counter == "ok":
            for s in stats:
                s.ok += n
        elif counter == "error":
            for s in stats:
                s.error += n
        elif counter == "timeout":
            for s in stats:
                s.timeout += n
        elif counter == "unsupported":
            for s in stats:
                s.unsupported += n
        else:
            for s in stats:
                setattr(s, counter, getattr(s, counter) + n)

    @staticmethod
    def _ps_pct(ps: PathStats, which: str) -> float | None:
        if which == "p50":
            return ps.p50()
        if which == "p95":
            return ps.p95()
        if which == "p99":
            return ps.p99()
        return getattr(ps, which)()

    def _transport_rtt(self, t: Transport) -> float | None:
        rtt = t.health.rtt_ms_ewma
        if rtt is None:
            return None
        stale_s = self.config.rtt_stale_s
        if stale_s > 0.0:
            ts = getattr(t.health, "last_rtt_mono", 0.0)
            if ts > 0.0 and (time.monotonic() - ts) > stale_s:
                return None
        return rtt

    @staticmethod
    def _quant_rtt(rtt: float | None) -> float | None:
        return None if rtt is None else round(rtt, 1)

    def _latency(self, t: Transport, did: str, which: str = "p50", op: str | None = None,
                 _sname: str | None = None) -> float | None:
        """Measured latency (ms) of ``t`` for ``did``: the most specific window with enough
        samples wins: (path, device, op), (path, op), (path, device), path, then the
        transport's own RTT estimate (p50 only)."""
        return self._latency_src(t, did, which, op, _sname)[0]

    def _latency_src(self, t: Transport, did: str, which: str = "p50",
                     op: str | None = None, _sname: str | None = None) -> tuple[float | None, str]:
        ms = self.config.min_samples
        n = _sname if _sname is not None else self.stats_name(t)
        if op is not None:
            ps = self._op_stats.get((n, did, op))
            if ps is not None and ps.samples >= ms:
                return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "device_op"
            ps = self._nop_stats.get((n, op))
            if ps is not None and ps.samples >= ms:
                return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "path_op"
        ps = self._path_stats.get((n, did))
        if ps is not None and ps.samples >= ms:
            return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "device"
        ps = self._name_stats.get(n)
        if ps is not None and ps.samples >= ms:
            return (ps.p50() if which == "p50" else self._ps_pct(ps, which)), "path"
        if which == "p50":
            rtt = self._transport_rtt(t)
            if rtt is not None:
                return rtt, "transport_rtt"
        return None, "none"

    def _fail_rate(self, t: Transport, did: str, op: str, _sname: str | None = None) -> float | None:
        ps = self._op_stats.get((_sname if _sname is not None else self.stats_name(t), did, op))
        if ps is None:
            return None
        c = self.config
        return ps.fail_rate(self._clock(), c.failure_memory, c.demote_min_attempts)

    def _demoted(self, t: Transport, did: str, op: str, _sname: str | None = None) -> bool:
        sn = _sname if _sname is not None else self.stats_name(t)
        ps = self._op_stats.get((sn, did, op))
        if ps is None or ps.last_fail is None or \
                self._clock() - ps.last_fail > self.config.failure_memory:
            return False                     # cheap common case: no recent failure
        fr = ps.fail_rate(self._clock(), self.config.failure_memory, self.config.demote_min_attempts)
        return fr is not None and fr >= self.config.demote_fail_rate

    def _priority(self, t: Transport) -> int:
        """Instance override, then ``config.transport_priority[name]``, then the kind's priority."""
        p = self._prio.get(id(t))
        if p is not None:
            return p
        by_name = self.config.transport_priority.get(self._names.get(id(t), ""))
        if by_name is not None:
            return by_name
        return self.config.priority.get(t.kind, 1000)


    def _record_route_sample(
        self, path: str, did: str, op: str, ms: float | None, ok: bool, *, model: str = ""
    ) -> None:
        op_code = _OP_CODES.get(op, 0)
        rtt_us = (
            0
            if ms is None or not math.isfinite(ms)
            else min(0xFFFFFFFF, int(min(4294967.295, max(0.0, ms)) * 1000.0))
        )
        self._latency_table.record_4level(path, did, model, op_code, rtt_us, ok)
        self._latency_table.record(path, "", op_code, rtt_us, ok)

    def route_quantiles(
        self, path: str, did: str = "", op: str = "read"
    ) -> tuple[float, float, float, int, float] | None:
        """Return ``(p50_ms, p95_ms, p99_ms, count, fail_rate)`` from Rust ``RouteLatencyTable``."""
        res = self._latency_table.quantiles(path, did, _OP_CODES.get(op, 0))
        if res is None:
            return None
        p50_us, p95_us, p99_us, count, fail_rate = res
        return (p50_us / 1000.0, p95_us / 1000.0, p99_us / 1000.0, count, fail_rate)

    def route_score_4level(
        self, path: str, did: str = "", model: str = "", op: str = "read"
    ) -> tuple[float, float, float, int, float] | None:
        """Return 4-level fallback ``(p50_ms, p95_ms, p99_ms, count, fail_rate)`` from Rust."""
        res = self._latency_table.score_4level(path, did, model, _OP_CODES.get(op, 0))
        if res is None:
            return None
        p50_us, p95_us, p99_us, count, fail_rate = res
        return (p50_us / 1000.0, p95_us / 1000.0, p99_us / 1000.0, count, fail_rate)

    def reset_path_latency(self, path: str) -> None:
        """Reset all latency series for *path* in both Rust and Python metrics."""
        self._latency_table.reset_path(path)
        self._ps_latency_table.reset_path(path)
        for k in [k for k in self._path_stats if k[0] == path]:
            self._path_stats[k].clear()
        for k in [k for k in self._op_stats if k[0] == path]:
            self._op_stats[k].clear()
        for k in [k for k in self._nop_stats if k[0] == path]:
            self._nop_stats[k].clear()
        ps_name = self._name_stats.get(path)
        if ps_name is not None:
            ps_name.clear()
        self._stats_create_gen += 1
        self._all_stats_c.clear()
        self._all_stats_by_did.clear()

    def _clear_demotion(self, t: Transport, did: str) -> None:
        """Drop pre-outage failure outcomes once an open/half-open circuit recovers."""
        prefix = self.name_of(t)
        for sn in (prefix, *self._multi_channels.get(prefix, ())):
            for op in OPS:
                ps = self._op_stats.get((sn, did, op))
                if ps is not None:
                    ps.outcomes.clear()
                    ps.last_fail = None
                    ps.gen += 1
                    if ps._native_ps is not None:
                        try:
                            ps._native_ps.gen = ps.gen
                        except AttributeError:
                            pass
        self._bump_did(did)

    def _end_name(self, t: Transport, start: str) -> str:
        """Stats key for a finished attempt: the channel that answered (a transport may switch
        channel inside one call), or the one it started on if it has none now."""
        ch = self.channel_of(t)
        return f"{self._names[id(t)]}@{ch}" if ch is not None else start

    def _failed(self, t: Transport, did: str, op: str, br: CircuitBreaker, counter: str,
                start: str | None = None, *, tbr: CircuitBreaker | None = None) -> None:
        br.record_failure()
        if tbr is not None:
            tbr.record_failure()
        self._bump_did(did)
        sname = self._end_name(t, start or self.stats_name(t))
        s_path, s_name, s_op, s_nop = self._all_stats(t, did, op, sname)
        if counter == "timeout":
            s_path.timeout += 1
            s_name.timeout += 1
            s_op.timeout += 1
            s_nop.timeout += 1
        elif counter == "error":
            s_path.error += 1
            s_name.error += 1
            s_op.error += 1
            s_nop.error += 1
        else:
            for s in (s_path, s_name, s_op, s_nop):
                setattr(s, counter, getattr(s, counter) + 1)
        s_op.add_outcome(False, self._clock())
        self._record_route_sample(sname, did, op, None, False)
