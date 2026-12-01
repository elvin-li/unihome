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
    s = sorted(samples)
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
    lat_ms: deque = field(default_factory=deque)

    def __post_init__(self) -> None:
        self.lat_ms = deque(maxlen=self.window)

    def add_latency(self, ms: float) -> None:
        self.lat_ms.append(ms)

    @property
    def samples(self) -> int:
        return len(self.lat_ms)

    def p50(self) -> float | None:
        return percentile(list(self.lat_ms), 50)

    def p95(self) -> float | None:
        return percentile(list(self.lat_ms), 95)

    def snapshot(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "error": self.error, "timeout": self.timeout,
            "unsupported": self.unsupported, "skipped_open": self.skipped_open,
            "hedged": self.hedged, "hedge_wins": self.hedge_wins,
            "cancelled": self.cancelled, "samples": self.samples,
            "p50_ms": self.p50(), "p95_ms": self.p95(),
        }
