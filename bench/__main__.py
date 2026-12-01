"""``python -m bench [--quick] [--json FILE] [--profile] [transports router routing proposals fanout startup scale]``"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

from .common import best_of, env_info, loopback_only, peak_rss_mb

GROUPS = ("transports", "router", "routing", "proposals", "fanout", "startup", "scale")


async def amain(args: argparse.Namespace) -> dict:
    which = args.groups or list(GROUPS)
    out: dict = {"env": env_info(), "quick": args.quick, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    reps = max(1, args.best_of)
    with loopback_only():
        if "transports" in which:
            from . import transports
            out["transports"] = best_of([await transports.run(quick=args.quick) for _ in range(reps)])
        if "router" in which:
            from . import router
            out["router"] = best_of([await router.bench_router(args.quick) for _ in range(reps)])
            if args.profile:
                prof = [await router.profile_router(500 if args.quick else 5000) for _ in range(reps)]
                out["router_profile_top"] = min(prof, key=lambda rows: sum(r["own_us_per_req"] for r in rows))
        if "routing" in which:
            from . import routing
            out["routing"] = await routing.bench_routing(args.quick)
        if "proposals" in which:
            from . import proposals
            out["proposals"] = best_of([await proposals.bench_proposals(args.quick) for _ in range(reps)])
        if "fanout" in which:
            from . import fanout
            out["fanout"] = await fanout.bench_fanout(args.quick)
            if args.profile:
                out["fanout_profile_top_5000_per_s"] = await fanout.profile_fanout(5000, 1.0 if args.quick else 3.0)
        if "startup" in which:
            from . import startup
            out["startup"] = await startup.bench_startup(args.quick)
        if "scale" in which:
            from . import scale
            out["scale"] = await scale.bench_scale(args.quick)
    out["best_of"] = reps
    out["bench_process_peak_rss_mb"] = peak_rss_mb()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(prog="bench", description=__doc__)
    ap.add_argument("groups", nargs="*", metavar="group", help=" | ".join(GROUPS))
    ap.add_argument("--quick", action="store_true", help="tiny sample counts (smoke test)")
    ap.add_argument("--profile", action="store_true", help="add cProfile tables for the router and the fan-out path")
    ap.add_argument("--best-of", type=int, default=1, metavar="N",
                    help="repeat transports/router/proposals N times, keep the least disturbed run")
    ap.add_argument("--json", metavar="FILE", help="write results here (default: stdout)")
    args = ap.parse_args()
    bad = [g for g in args.groups if g not in GROUPS]
    if bad:
        ap.error(f"unknown group(s) {bad}; choose from {GROUPS}")
    res = asyncio.run(amain(args))
    text = json.dumps(res, indent=1)
    if args.json:
        with open(args.json, "w") as f:
            f.write(text + "\n")
        print(f"wrote {args.json}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
