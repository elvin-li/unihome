"""Per-path counters and latency percentiles (backed by Rust `NativePathStats` in TransportRouter)."""
from __future__ import annotations

import math
import time
from bisect import bisect_left, insort
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

_NATIVE_PS_CLS: Any = False


def _get_native_ps_cls() -> Any:
    global _NATIVE_PS_CLS
    if _NATIVE_PS_CLS is False:
        try:
            from unihome.core.native import get_native_core

            _NATIVE_PS_CLS = getattr(get_native_core(), "NativePathStats", None)
        except Exception:
            _NATIVE_PS_CLS = None
        if not callable(_NATIVE_PS_CLS):
            _NATIVE_PS_CLS = None
    return _NATIVE_PS_CLS


def percentile(samples: list[float], q: float) -> float | None:
    """Nearest-rank percentile, q in [0, 100]."""
    if not samples:
        return None
    return _ranked(sorted(samples), q)


def _ranked(s: list[float], q: float) -> float:
    rank = max(1, math.ceil(q / 100.0 * len(s)))
    return s[min(rank, len(s)) - 1]


class Window(list):
    """The newest ``maxlen`` items, oldest first: ``deque(maxlen=n)`` semantics on a plain list."""

    __slots__ = ("maxlen",)

    def __init__(self, maxlen: int) -> None:
        super().__init__()
        self.maxlen = maxlen

    def append(self, item: Any) -> None:
        if self.maxlen <= 0:
            return
        if len(self) >= self.maxlen:
            del self[0]
        list.append(self, item)

    def appendleft(self, item: Any) -> None:
        if self.maxlen <= 0:
            return
        if len(self) >= self.maxlen:
            self.pop()
        self.insert(0, item)

    def popleft(self) -> Any:
        if not self:
            raise IndexError("pop from an empty window")
        return self.pop(0)


_EMPTY_WINDOW = Window(0)


class _NativeOutcomesView:
    """Zero-allocation view over Rust `NativePathStats` outcomes supporting `len()`, `iter()`, and `clear()`."""

    __slots__ = ("_ps",)

    def __init__(self, ps: PathStats) -> None:
        self._ps = ps

    def __len__(self) -> int:
        nps = self._ps._native_ps
        return len(nps.outcome_samples()) if nps is not None else 0

    def __bool__(self) -> bool:
        return len(self) > 0

    def __iter__(self) -> Iterator[tuple[float, bool]]:
        nps = self._ps._native_ps
        return iter(nps.outcome_samples() if nps is not None else ())

    def clear(self) -> None:
        nps = self._ps._native_ps
        if nps is None:
            return
        clear_out = getattr(nps, "clear_outcomes", None)
        if clear_out is not None:
            clear_out()
            return
        lats = nps.lat_samples()
        fasts = nps.fast_samples()
        ewma = nps.ewma_ms
        ewma_ts = self._ps._ewma_ts
        lok = nps.last_ok
        g = nps.gen
        nps.clear()
        if lats:
            for v in lats:
                nps.add_latency(v, ewma_ts)
        elif fasts:
            for v in fasts:
                nps.add_latency(v, ewma_ts)
        nps.ewma_ms = ewma
        nps.last_ok = lok
        nps.gen = g


@dataclass(slots=True)
class PathStats:
    window: int = 512
    fast_window: int = 16
    half_life_s: float = 30.0
    track_ewma: bool = True
    ok: int = 0
    error: int = 0
    timeout: int = 0
    unsupported: int = 0
    skipped_open: int = 0      # skipped because the circuit was open
    hedged: int = 0            # times this path was fired as a hedge
    hedge_wins: int = 0        # hedge answered first
    cancelled: int = 0         # lost a hedge race
    explored: int = 0          # read sent here first to measure this path
    lat_ms: Window = field(init=False)
    _fast_ms: Window | None = field(default=None, init=False, repr=False, compare=False)
    _outcomes: Any = field(default=None, init=False, repr=False, compare=False)
    last_fail: float | None = None
    last_ok: float | None = None
    ewma_ms: float | None = None
    _ewma_ts: float = 0.0
    gen: int = 0
    outcomes_window: int = 32
    _sorted: list | None = field(default=None, repr=False, compare=False)
    _native_table: Any = field(default=None, repr=False, compare=False)
    _native_key: tuple[str, str, int] | None = field(default=None, repr=False, compare=False)
    _native_ps: Any = field(default=None, init=False, repr=False, compare=False)
    use_native_ps: bool = field(default=False, repr=False, compare=False)

    def _is_native(self) -> bool:
        return self._native_table is not None and self._native_key is not None and self.window >= 64

    def _native_quantiles(self) -> tuple[int, int, int, int, float] | None:
        if not self._is_native():
            return None
        return self._native_table.quantiles(*self._native_key)

    def __post_init__(self) -> None:
        self.window = max(0, int(self.window))
        self.fast_window = max(0, int(self.fast_window))
        self.half_life_s = max(0.1, float(self.half_life_s))
        self.outcomes_window = max(0, int(self.outcomes_window))
        if self.use_native_ps or (self._native_table is not None and self._native_key is not None):
            cls = _get_native_ps_cls()
            if cls is not None:
                self._native_ps = cls(
                    self.window,
                    self.fast_window,
                    self.half_life_s,
                    self.track_ewma,
                    self.outcomes_window,
                )
        self.lat_ms = _EMPTY_WINDOW if (self._native_ps is not None or self._is_native()) else Window(self.window)

    @property
    def fast_ms(self) -> Window:
        if self.fast_window <= 0:
            return _EMPTY_WINDOW
        if self._native_ps is not None:
            w = Window(self.fast_window)
            for v in self._native_ps.fast_samples():
                w.append(v)
            return w
        return self._fast_ms if self._fast_ms is not None else _EMPTY_WINDOW

    @property
    def outcomes(self) -> Any:
        if self._native_ps is not None:
            if self._outcomes is None:
                self._outcomes = _NativeOutcomesView(self)
            return self._outcomes
        return self._outcomes if self._outcomes is not None else _EMPTY_WINDOW

    def add_latency(
        self, ms: float, now: float | None = None, *, _record_native: bool = True
    ) -> None:
        if not math.isfinite(ms):
            return
        v = 0.0 if ms < 0.0 else ms
        ts = time.monotonic() if now is None else (now if type(now) is float else float(now))
        if self._is_native() and _record_native:
            rtt_us = min(0xFFFFFFFF, int(min(4294967.295, v) * 1000.0))
            self._native_table.record(*self._native_key, rtt_us, True)
        if self._native_ps is not None:
            self._native_ps.add_latency(v, ts)
            if self.track_ewma:
                self.ewma_ms = self._native_ps.ewma_ms
                self._ewma_ts = ts
            return
        if not self._is_native() and self.window > 0:
            lat = self.lat_ms
            srt = self._sorted
            if srt is not None:
                if len(lat) == lat.maxlen:
                    if lat:
                        i = bisect_left(srt, lat[0])
                        if i < len(srt) and srt[i] == lat[0]:
                            del srt[i]
                        else:
                            srt = None
                    else:
                        srt = None
                if srt is not None:
                    insort(srt, v)
            lat.append(v)
            self._sorted = srt
        if self.fast_window > 0:
            fast = self._fast_ms
            if fast is None:
                fast = self._fast_ms = Window(self.fast_window)
            fast.append(v)
        if self.track_ewma:
            if self.ewma_ms is None:
                self.ewma_ms = v
            else:
                dt = ts - self._ewma_ts
                if dt <= 0.0:
                    alpha = 0.30000000000000004
                else:
                    alpha = 1.0 - 0.7 * math.exp(-dt / self.half_life_s)
                self.ewma_ms = (1.0 - alpha) * self.ewma_ms + alpha * v
            self._ewma_ts = ts

    def clear(self) -> None:
        """Reset all counters and bounded sample/outcome windows."""
        self.ok = 0
        self.error = 0
        self.timeout = 0
        self.unsupported = 0
        self.skipped_open = 0
        self.hedged = 0
        self.hedge_wins = 0
        self.cancelled = 0
        self.explored = 0
        self.lat_ms.clear()
        self._fast_ms = None
        if self._native_ps is not None:
            self._native_ps.clear()
        else:
            self._outcomes = None
        self.last_fail = None
        self.last_ok = None
        self.ewma_ms = None
        self._ewma_ts = 0.0
        self._sorted = None
        self.gen += 1
        if self._native_ps is not None:
            self._native_ps.gen = self.gen
        if self._native_key is not None:
            path, scope, op = self._native_key
            base_scope = scope.partition("\x00")[0]
            self._native_key = (path, f"{base_scope}\x00{self.gen}", op)

    def _percentile(self, q: float) -> float | None:
        if self._native_ps is not None:
            return self._native_ps.percentile(q)
        lat = self.lat_ms
        n = len(lat)
        if n == 0:
            return None
        s = self._sorted
        if s is None:
            if n == 1:
                v = lat[0]
                self._sorted = [v]
                return v
            if n == 2:
                a, b = lat[0], lat[1]
                s = self._sorted = [b, a] if b < a else [a, b]
                return s[0] if q <= 0.5 else s[1]
            s = self._sorted = sorted(lat)
        ns = len(s)
        if ns <= 2:
            return s[0] if (ns == 1 or q <= 0.5) else s[1]
        return s[min(max(1, math.ceil(q * ns)), ns) - 1]

    @property
    def samples(self) -> int:
        if self._native_ps is not None:
            return int(self._native_ps.samples())
        if self._is_native():
            q = self._native_table.quantiles(*self._native_key)
            return int(q[3]) if q is not None else 0
        return len(self.lat_ms)

    def p50(self) -> float | None:
        if self._native_ps is not None:
            return self._native_ps.p50()
        if self._is_native():
            q = self._native_table.quantiles(*self._native_key)
            return None if q is None or q[3] == 0 else q[0] / 1000.0
        lat = self.lat_ms
        n = len(lat)
        if n == 0:
            return None
        s = self._sorted
        if s is None:
            if n == 1:
                v = lat[0]
                self._sorted = [v]
                return v
            if n == 2:
                a, b = lat[0], lat[1]
                s = self._sorted = [b, a] if b < a else [a, b]
                return s[0]
            s = self._sorted = sorted(lat)
        return s[(len(s) - 1) >> 1]

    def p95(self) -> float | None:
        if self._native_ps is not None:
            return self._native_ps.p95()
        if self._is_native():
            q = self._native_table.quantiles(*self._native_key)
            return None if q is None or q[3] == 0 else q[1] / 1000.0
        return self._percentile(0.95)

    def p99(self) -> float | None:
        if self._native_ps is not None:
            return self._native_ps.p99()
        if self._is_native():
            q = self._native_table.quantiles(*self._native_key)
            return None if q is None or q[3] == 0 else q[2] / 1000.0
        return self._percentile(0.99)

    def fast_p50(self) -> float | None:
        """Median of the short recent sliding window."""
        if self._native_ps is not None:
            return self._native_ps.fast_p50()
        fast = self._fast_ms
        if not fast:
            return None
        n = len(fast)
        if n == 1:
            return fast[0]
        if n == 2:
            a, b = fast[0], fast[1]
            return b if b < a else a
        return sorted(fast)[(n - 1) >> 1]

    def decayed_ewma(self) -> float | None:
        """Current time-decayed EWMA latency (ms)."""
        if self._native_ps is not None:
            return self._native_ps.ewma_ms
        return self.ewma_ms

    def add_outcome(self, ok: bool, now: float) -> None:
        if self._native_ps is not None:
            self._native_ps.add_outcome(bool(ok), float(now))
            if ok:
                self.last_ok = now
            else:
                self.last_fail = now
            self.gen = max(self.gen, int(self._native_ps.gen))
            return
        had_fail = self.last_fail is not None
        evicting_fail = False
        if self.outcomes_window > 0:
            outcomes = self._outcomes
            if outcomes is None:
                outcomes = self._outcomes = Window(self.outcomes_window)
            elif len(outcomes) == outcomes.maxlen and not outcomes[0][1]:
                evicting_fail = True
            outcomes.append((now, ok))
        if ok:
            self.last_ok = now
        else:
            self.last_fail = now
        if not ok or had_fail or evicting_fail:
            self.gen += 1

    def fail_rate(self, now: float, memory: float, min_n: int) -> float | None:
        """Share of failed attempts in the last ``memory`` seconds, or None below ``min_n``."""
        if self._native_ps is not None:
            return self._native_ps.fail_rate(float(now), float(memory), max(0, int(min_n)))
        outcomes = self._outcomes
        if not outcomes:
            return None
        n = bad = 0
        since = now - memory
        for ts, ok in outcomes:
            if ts >= since:
                n += 1
                bad += not ok
        if n < min_n:
            return None
        return bad / n

    def snapshot(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "error": self.error, "timeout": self.timeout,
            "unsupported": self.unsupported, "skipped_open": self.skipped_open,
            "hedged": self.hedged, "hedge_wins": self.hedge_wins,
            "cancelled": self.cancelled, "explored": self.explored, "samples": self.samples,
            "p50_ms": self.p50(), "p95_ms": self.p95(),
        }
