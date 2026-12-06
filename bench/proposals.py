"""What-if prototypes for the router hotspots. They monkeypatch the router IN MEMORY, only
inside this bench process, to put a number on a proposed fix. No code of other lanes is edited.

Fix A: cache the sorted latency window in ``PathStats`` (``percentile()`` sorted 512 samples on
       every ``_latency()`` call, several times per request).
Fix B: happy-path fast route. With no hedging, try the first healthy candidate inline
       (``await self._attempt``) instead of ``ensure_future`` + ``asyncio.wait``; fall back to
       the full loop only when that attempt fails.

Since R3 both fixes are in the router itself (H2: ``PathStats`` sort cache, H3: inline route
without hedging), so ``baseline`` already includes them and the patched variants should measure
about the same. The group is kept so a regression shows up as a gap again.
"""
from __future__ import annotations

import contextlib
import math
from collections.abc import Iterator
from typing import Any

from unihome.core.types import PropKey
from unihome.router import metrics as _metrics
from unihome.router import router as _router
from unihome.transports.base import NotSupported

from .common import measure, measure_concurrent, summarize
from .router import _rig


class CachedStats(_metrics.PathStats):
    """PathStats whose percentile reads reuse one sort until a new sample arrives."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self._sorted: list[float] | None = None

    def add_latency(self, ms: float, now: float | None = None) -> None:
        self._sorted = None
        super().add_latency(ms, now)

    def _pct(self, q: float) -> float | None:
        if not self.lat_ms:
            return None
        if self._sorted is None:
            self._sorted = sorted(self.lat_ms)
        s = self._sorted
        return s[min(max(1, math.ceil(q / 100.0 * len(s))), len(s)) - 1]

    def p50(self) -> float | None:
        return self._pct(50)

    def p95(self) -> float | None:
        return self._pct(95)


async def _route_fast(self, did, op, fn, *, hedge=False, timeout_failover=True):  # noqa: ANN001
    if not hedge:
        cands = self.candidates(did)
        if cands:
            t = cands[0]
            if self._breaker(t, did).acquire():
                try:
                    return await self._attempt(t, did, fn), t
                except NotSupported:
                    pass
                except Exception:
                    pass  # full loop below retries every path, incl. this one (prototype only)
    return await _orig_route(self, did, op, fn, hedge=hedge, timeout_failover=timeout_failover)


_orig_route = _router.TransportRouter._route


@contextlib.contextmanager
def patched(a: bool, b: bool) -> Iterator[None]:
    old_stats, old_route = _router.PathStats, _router.TransportRouter._route
    if a:
        _router.PathStats = CachedStats  # type: ignore[misc]
    if b:
        _router.TransportRouter._route = _route_fast  # type: ignore[method-assign]
    try:
        yield
    finally:
        _router.PathStats, _router.TransportRouter._route = old_stats, old_route  # type: ignore[misc]


async def _one(label: str, a: bool, b: bool, quick: bool) -> dict[str, Any]:
    import time
    n, warm = (30, 5) if quick else (3000, 200)
    with patched(a, b):
        out: dict[str, Any] = {}
        for tcount in (1, 3, 6):
            router, ts = _rig(tcount, ["d1"])
            k = [PropKey("d1", 2, 1)]

            async def get():
                await router.get_props(k)

            out[f"get_1_{tcount}_transports"] = summarize(await measure(get, n, warm))
            for t in ts:  # full latency windows, like a long running daemon
                for _ in range(520):
                    await router._attempt(t, "d1", lambda tr: tr.get_props(k))
            loops = 300 if quick else 3000
            t0 = time.perf_counter()
            for _ in range(loops):
                router.candidates("d1")
            out[f"candidates_us_{tcount}_transports"] = round((time.perf_counter() - t0) / loops * 1e6, 2)
        router, _ = _rig(3, [f"d{i}" for i in range(64)])
        c = {"i": 0}

        async def spray():
            c["i"] += 1
            await router.get_props([PropKey(f"d{c['i'] % 64}", 2, c["i"] % 7)])

        out["concurrent_get_width_100"] = await measure_concurrent(spray, 300 if quick else 20000, 100)
        return out


async def bench_proposals(quick: bool) -> dict[str, Any]:
    return {
        "baseline": await _one("baseline", False, False, quick),
        "fix_A_cached_sort": await _one("A", True, False, quick),
        "fix_B_fast_route": await _one("B", False, True, quick),
        "fix_A_plus_B": await _one("A+B", True, True, quick),
    }
