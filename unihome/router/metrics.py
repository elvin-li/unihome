"""Per-path counters and latency percentiles."""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any


def percentile(samples: list[float], q: float) -> float | None:
    """Nearest-rank percentile, q in [0, 100]."""
    if not samples:
        return None
    return _ranked(sorted(samples), q)


def _ranked(s: list[float], q: float) -> float:
    rank = max(1, math.ceil(q / 100.0 * len(s)))
    return s[min(rank, len(s)) - 1]


@dataclass(slots=True)
class PathStats:
    window: int = 512
    ok: int = 0
    error: int = 0
    timeout: int = 0
    unsupported: int = 0
    skipped_open: int = 0      # skipped because the circuit was open
    hedged: int = 0            # times this path was fired as a hedge
    hedge_wins: int = 0        # hedge answered first
    cancelled: int = 0         # lost a hedge race
    explored: int = 0          # read sent here first to measure this path
    lat_ms: deque = field(default_factory=deque)
    # (monotonic ts, ok) of recent attempts; feeds fail_rate() for path demotion
    outcomes: deque = field(default_factory=lambda: deque(maxlen=32))
    last_fail: float | None = None   # ts of the newest failed outcome (fast "no recent failure")
    last_ok: float | None = None     # ts of the newest successful outcome
    # sorted copy of lat_ms, rebuilt on the first read after a new sample (perf H2)
    _sorted: list | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.lat_ms = deque(maxlen=self.window)

    def add_latency(self, ms: float) -> None:
        self.lat_ms.append(ms)
        self._sorted = None

    def _pct(self, q: float) -> float | None:
        if not self.lat_ms:
            return None
        s = self._sorted
        if s is None:
            s = self._sorted = sorted(self.lat_ms)
        return _ranked(s, q)

    @property
    def samples(self) -> int:
        return len(self.lat_ms)

    def p50(self) -> float | None:
        return self._pct(50)

    def p95(self) -> float | None:
        return self._pct(95)

    def p99(self) -> float | None:
        return self._pct(99)

    def add_outcome(self, ok: bool, now: float) -> None:
        self.outcomes.append((now, ok))
        if ok:
            self.last_ok = now
        else:
            self.last_fail = now

    def fail_rate(self, now: float, memory: float, min_n: int) -> float | None:
        """Share of failed attempts in the last ``memory`` seconds, or None below ``min_n``."""
        n = bad = 0
        since = now - memory
        for ts, ok in self.outcomes:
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
