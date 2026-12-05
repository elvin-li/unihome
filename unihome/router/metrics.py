"""Per-path counters and latency percentiles."""
from __future__ import annotations

import math
from bisect import bisect_left, insort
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


class Window(list):
    """The newest ``maxlen`` items, oldest first: ``deque(maxlen=n)`` semantics on a plain list.

    A router keeps four of these pairs per device (per path, per op); an empty ``deque`` holds a
    600 byte block, a list with a few samples about a sixth of that. Windows are at most a few
    hundred long, so dropping the oldest sample is a short memmove."""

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
    lat_ms: Window = field(default_factory=lambda: Window(0))
    # (monotonic ts, ok) of recent attempts; feeds fail_rate() for path demotion
    outcomes: Window = field(default_factory=lambda: Window(32))
    last_fail: float | None = None   # ts of the newest failed outcome (fast "no recent failure")
    last_ok: float | None = None     # ts of the newest successful outcome
    outcomes_window: int = 32
    # Sorted copy of lat_ms, rebuilt on the first read after a new sample.
    _sorted: list | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.window = max(0, int(self.window))
        self.outcomes_window = max(1, int(self.outcomes_window))
        self.lat_ms = Window(self.window)
        self.outcomes = Window(self.outcomes_window)

    def add_latency(self, ms: float) -> None:
        if not math.isfinite(ms):
            return
        v = 0.0 if ms < 0.0 else ms
        lat = self.lat_ms
        srt = self._sorted
        if srt is not None:
            # keep the sorted copy in step (one removal, one insertion) instead of sorting again
            # on the next read; any mismatch falls back to the lazy rebuild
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
        self.outcomes.clear()
        self.last_fail = None
        self.last_ok = None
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
