"""Router overhead: the same call made directly on a transport and through ``TransportRouter``.

The fake transports answer inline (no sleep, no I/O), so what is left in the difference is
the router's own bookkeeping: candidate ordering, breaker, stats, timeout wrapper, task
creation, read de-dup, write coalescing.
"""
from __future__ import annotations

import time
from typing import Any

from tests.router.fakes import FakeTransport
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter

from .common import measure, measure_concurrent, summarize

KINDS = [TransportKind.XIAOMIHUB, TransportKind.GATEWAY_ROOT, TransportKind.CENTRAL_MIPS,
         TransportKind.MIIO_LAN, TransportKind.CLOUD_MQTT, TransportKind.CLOUD_HTTP]


def _rig(n_transports: int, dids: list[str], **cfg: Any) -> tuple[TransportRouter, list[FakeTransport]]:
    bus = EventBus()
    ts = [FakeTransport(k, bus, reach=dids) for k in KINDS[:n_transports]]
    return TransportRouter(ts, bus, config=RouterConfig(**cfg)), ts


def _delta(direct: dict[str, float], routed: dict[str, float]) -> dict[str, float]:
    return {"p50": round(routed["p50"] - direct["p50"], 4), "p99": round(routed["p99"] - direct["p99"], 4)}


async def bench_router(quick: bool) -> dict[str, Any]:
    import logging
    logging.getLogger("unihome.router").setLevel(logging.CRITICAL)  # failover case logs expected errors
    n, warm = (30, 5) if quick else (2000, 100)
    out: dict[str, Any] = {}

    # ---- single-device calls, 1 and 3 reachable transports -------------------
    for tcount in (1, 3):
        router, ts = _rig(tcount, ["d1"])
        direct = ts[0]
        k1 = [PropKey("d1", 2, 1)]
        k16 = [PropKey("d1", 2, p) for p in range(1, 17)]
        v1 = [PropValue(PropKey("d1", 2, 1), 1)]
        act = ActionCall("d1", 3, 1, (1,))
        res: dict[str, Any] = {}

        async def d_get():
            await direct.get_props(k1)

        async def r_get():
            await router.get_props(k1)

        async def d_get16():
            await direct.get_props(k16)

        async def r_get16():
            await router.get_props(k16)

        async def d_set():
            await direct.set_props(v1)

        async def r_set():
            await router.set_props(v1)

        async def d_act():
            await direct.call_action(act)

        async def r_act():
            await router.call_action(act)

        for name, d, r in (("get_1", d_get, r_get), ("get_16", d_get16, r_get16), ("action", d_act, r_act)):
            ds, rs = summarize(await measure(d, n, warm)), summarize(await measure(r, n, warm))
            res[name] = {"direct": ds, "routed": rs, "overhead_ms": _delta(ds, rs)}
        # set: default (leading edge since R3) vs window 0 vs the old 5 ms timer
        ds = summarize(await measure(d_set, n if quick else 400, warm))
        rs = summarize(await measure(r_set, n if quick else 400, warm))
        res["set_1_default_window"] = {"direct": ds, "routed": rs, "overhead_ms": _delta(ds, rs)}
        router0, _ = _rig(tcount, ["d1"], coalesce_window=0.0)

        async def r_set0():
            await router0.set_props(v1)

        rs0 = summarize(await measure(r_set0, n, warm))
        res["set_1_window_0"] = {"direct": ds, "routed": rs0, "overhead_ms": _delta(ds, rs0)}
        # R3: the default is leading edge; the old 5 ms timer stays reachable as an option
        router_t, _ = _rig(tcount, ["d1"], coalesce_leading_edge=False)

        async def r_set_t():
            await router_t.set_props(v1)

        rst = summarize(await measure(r_set_t, n if quick else 400, warm))
        res["set_1_timer_5ms"] = {"direct": ds, "routed": rst, "overhead_ms": _delta(ds, rst)}
        out[f"transports_{tcount}"] = res

    # ---- many devices in one call --------------------------------------------
    dids = [f"d{i}" for i in range(8)]
    router, ts = _rig(1, dids)
    keys = [PropKey(d, 2, 1) for d in dids]

    async def r_multi():
        await router.get_props(keys)

    async def d_multi():
        for d in dids:
            await ts[0].get_props([PropKey(d, 2, 1)])

    ds, rs = summarize(await measure(d_multi, n, warm)), summarize(await measure(r_multi, n, warm))
    out["get_8_devices_one_call"] = {"direct_sequential_8": ds, "routed": rs}

    # ---- ordering cost (called on every request) -----------------------------
    cand: dict[str, Any] = {}
    for tcount in (1, 3, 6):
        router, ts = _rig(tcount, ["d1"])
        # fill the latency window so percentile() sorts a full 512-sample deque
        for t in ts:
            for _ in range(600):
                await router._attempt(t, "d1", lambda tr: tr.get_props([PropKey("d1", 2, 1)]))
        loops = 500 if quick else 5000
        t0 = time.perf_counter()
        for _ in range(loops):
            router.candidates("d1")
        cand[f"candidates_us_{tcount}_transports"] = round((time.perf_counter() - t0) / loops * 1e6, 2)
    out["ordering"] = cand

    # ---- throughput with many in flight --------------------------------------
    router, ts = _rig(3, [f"d{i}" for i in range(64)])
    ctr = {"i": 0}

    async def spray():
        ctr["i"] += 1
        await router.get_props([PropKey(f"d{ctr['i'] % 64}", 2, ctr["i"] % 7)])

    total = 300 if quick else 20000
    out["concurrent_get_width_100"] = await measure_concurrent(spray, total, 100)
    direct = ts[0]

    async def spray_direct():
        ctr["i"] += 1
        await direct.get_props([PropKey(f"d{ctr['i'] % 64}", 2, ctr["i"] % 7)])

    out["concurrent_get_width_100_direct"] = await measure_concurrent(spray_direct, total, 100)

    # ---- failover cost: first path down, second answers ----------------------
    router, ts = _rig(2, ["d1"], breaker_failures=3, breaker_cooldown=60.0)
    ts[0].fail = RuntimeError  # unexpected exception, counted against the breaker

    async def r_fail():
        await router.get_props([PropKey("d1", 2, 1)])

    out["failover_get_circuit_open"] = summarize(await measure(r_fail, n, warm))
    out["failover_circuit_open_note"] = "after 3 failures the dead path is skipped, so steady state ~ healthy"
    return out


async def profile_router(calls: int = 5000, transports: int = 3, top: int = 12) -> list[dict[str, Any]]:
    """cProfile of ``calls`` sequential routed ``get_props``; returns the top rows by own time."""
    import cProfile
    import pstats

    router, _ = _rig(transports, ["d1"])
    k = [PropKey("d1", 2, 1)]
    for _ in range(600):                      # fill latency windows like a long-running daemon
        await router.get_props(k)
    prof = cProfile.Profile()
    prof.enable()
    for _ in range(calls):
        await router.get_props(k)
    prof.disable()
    st = pstats.Stats(prof)
    rows = []
    for (fn, line, name), (_cc, nc, tt, ct, _) in st.stats.items():  # type: ignore[attr-defined]
        rows.append({"fn": f"{fn.rsplit('/', 1)[-1]}:{line}({name})", "calls": nc,
                     "own_us_per_req": round(tt / calls * 1e6, 2), "cum_us_per_req": round(ct / calls * 1e6, 2)})
    rows.sort(key=lambda r: -r["own_us_per_req"])
    return rows[:top]
