"""Performance regression gate: run a small bench set and compare it with a stored baseline.

``python -m bench.gate [--baseline FILE] [--update] [--from RESULTS.json] [--factor 3] [--json OUT]``

* Runs the quick variants of the ``transports``, ``router``, ``fanout``, ``startup`` and
  ``scale`` groups (``--best-of`` repeats for the latency groups, default 3), or reads a
  results file written by ``python -m bench --json`` with ``--from``.
* Pulls the metrics listed in :data:`METRICS` out of the results and checks each one:

  ``lat``   latency summary, lower is better. Fails when ``min`` grows past
            ``baseline * factor + slack`` or ``p50`` past ``baseline * p50_factor + slack``.
  ``time``  scalar, lower is better, same rule as ``min``.
  ``mem``   scalar MB, lower is better, ``baseline * mem_factor + mem_slack``.
  ``rate``  scalar, higher is better: fails below ``baseline / factor``.
  ``cap``   absolute ceiling that holds on any machine (no baseline needed).
  ``eq``    deterministic count (packets, topics) that must equal the baseline.

* Exit code 0: no regression. 1: at least one metric regressed or is missing.
  2: no baseline file (run with ``--update`` first).

Thresholds are generous on purpose: CI boxes and a shared dev machine add noise, and
neighbours only ever make a sample slower. The gate catches step changes (a lost cache, an
extra round trip, a busy loop), not 10 % drifts; those go through ``python -m bench``.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE = ROOT / "bench" / "baseline.json"
GATE_GROUPS = ("transports", "router", "fanout", "startup", "scale")


@dataclass(frozen=True, slots=True)
class Metric:
    name: str
    path: str          # slash separated keys into the results document
    kind: str          # lat | time | mem | rate | cap | eq
    cap: float | None = None


def _m(name: str, path: str, kind: str, cap: float | None = None) -> Metric:
    return Metric(name, path, kind, cap)


_T = "transports"
_R = "router/transports_1"
_R3 = "router/transports_3"
METRICS: tuple[Metric, ...] = (
    # one round trip per transport against its loopback fake
    _m("xiaomihub.set_confirmed", f"{_T}/xiaomihub/set_confirmed", "lat"),
    _m("xiaomihub.push_to_bus", f"{_T}/xiaomihub/push_to_bus", "lat"),
    _m("gateway_root.get_cold", f"{_T}/gateway_root/get_cold", "lat"),
    _m("gateway_root.set_echoed", f"{_T}/gateway_root/set_echoed", "lat"),
    _m("central_mips.get_1", f"{_T}/central_mips/get_1", "lat"),
    _m("central_mips.set_1", f"{_T}/central_mips/set_1", "lat"),
    _m("miio_lan.get_16_one_packet", f"{_T}/miio_lan/get_16_one_packet", "lat"),
    _m("miio_lan.get_40_three_packets", f"{_T}/miio_lan/get_40_three_packets", "lat"),
    _m("miio_lan.udp_requests_sent", f"{_T}/miio_lan/udp_requests_sent", "eq"),
    _m("cloud_http.get_1", f"{_T}/cloud_http/get_1", "lat"),
    _m("cloud_mqtt.push_to_bus", f"{_T}/cloud_mqtt/push_to_bus", "lat"),
    *(_m(f"{t}.idle_wakeups_per_s", f"{_T}/{t}/idle_1s/loop_wakeups_per_s", "cap", 20.0)
      for t in ("xiaomihub", "gateway_root", "central_mips", "miio_lan", "cloud_http", "cloud_mqtt")),
    # a call through the router to a fake transport that answers at once
    _m("router.get_1_routed", f"{_R}/get_1/routed", "lat"),
    _m("router.get_16_routed", f"{_R}/get_16/routed", "lat"),
    _m("router.action_routed", f"{_R}/action/routed", "lat"),
    _m("router.set_1_routed", f"{_R}/set_1_default_window/routed", "lat"),
    _m("router.3paths_get_1_routed", f"{_R3}/get_1/routed", "lat"),
    _m("router.candidates_us_6", "router/ordering/candidates_us_6_transports", "time"),
    _m("router.concurrent_get_per_s", "router/concurrent_get_width_100/per_s", "rate"),
    # bus -> hub -> daemon bridge -> MQTT at 5000 props/s
    _m("fanout.cpu_us_per_prop", "fanout/bus_hub_bridge_mqtt_5000/daemon_cpu_us_per_prop", "time"),
    _m("fanout.lost", "fanout/bus_hub_bridge_mqtt_5000/lost_or_unfinished", "cap", 0.0),
    _m("fanout.end_to_end_p99_ms", "fanout/bus_hub_bridge_mqtt_5000/end_to_end_ms/p99", "cap", 500.0),
    # daemon start and idle
    _m("startup.imports_ms", "startup/daemon_2dev_x_2/interpreter_to_imports_done_ms", "time"),
    _m("startup.daemon_ready_ms", "startup/daemon_2dev_x_2/daemon_ready_incl_discovery_ms", "time"),
    _m("startup.idle_rss_mb", "startup/daemon_2dev_x_2/rss_idle_end_mb", "mem"),
    _m("startup.idle_rss_cap_mb", "startup/daemon_2dev_x_2/rss_idle_end_mb", "cap", 60.0),
    _m("startup.idle_wakeups_per_s", "startup/daemon_2dev_x_2/idle_loop_wakeups_per_s", "cap", 20.0),
    # HA integration on the real stack (router + core hub + entities) with 50 fake devices
    _m("scale.50.ready_ms", "scale/50/ready_ms", "time"),
    _m("scale.50.start_cpu_ms", "scale/50/start_cpu_ms", "time"),
    _m("scale.50.rss_idle_mb", "scale/50/rss_idle_mb", "mem"),
    _m("scale.50.entities", "scale/50/entities", "eq"),
    # target 3.0 once the idle-wakeup hotspot is fixed (R7 t-perf); 5.0 holds today's ~4/s
    _m("scale.50.push_only_wakeups_per_s", "scale/50/push_only_idle/loop_wakeups_per_s", "cap", 5.0),
)


@dataclass
class Limits:
    factor: float = 3.0         # min / scalar time / rate
    p50_factor: float = 5.0     # p50 moves more with load than min
    slack_ms: float = 0.2       # absolute slack: loopback timings near 0.1 ms jitter by 5x
    mem_factor: float = 1.3
    mem_slack_mb: float = 8.0


def lookup(doc: Mapping[str, Any], path: str) -> Any:
    cur: Any = doc
    for part in path.split("/"):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def extract(results: Mapping[str, Any], metrics: tuple[Metric, ...] = METRICS) -> dict[str, Any]:
    """``{metric name: value}``; a ``lat`` metric becomes ``{"min": .., "p50": ..}``.
    Metrics whose path is absent are left out."""
    out: dict[str, Any] = {}
    for m in metrics:
        v = lookup(results, m.path)
        if v is None:
            continue
        if m.kind == "lat":
            if isinstance(v, Mapping) and "min" in v and "p50" in v:
                out[m.name] = {"min": float(v["min"]), "p50": float(v["p50"])}
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[m.name] = float(v)
    return out


def _num_ok(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def compare(baseline: Mapping[str, Any], current: Mapping[str, Any], limits: Limits | None = None,
            metrics: tuple[Metric, ...] = METRICS) -> list[dict[str, Any]]:
    """One row per metric: ``{"name", "kind", "status", "current", "baseline", "limit"}``.

    ``status`` is ``ok``, ``regressed``, ``missing`` (current run lacks it) or ``new`` (no
    baseline value yet; never fails)."""
    lim = limits or Limits()
    rows: list[dict[str, Any]] = []
    for m in metrics:
        cur = current.get(m.name)
        base = baseline.get(m.name)
        row: dict[str, Any] = {"name": m.name, "kind": m.kind, "current": cur, "baseline": base,
                               "limit": None, "status": "ok"}
        rows.append(row)
        if cur is None:
            row["status"] = "missing"
            continue
        if m.kind == "cap":
            row["limit"] = m.cap
            if not _num_ok(cur) or cur > (m.cap or 0.0):
                row["status"] = "regressed"
            continue
        if base is None:
            row["status"] = "new"
            continue
        if m.kind == "lat":
            lim_min = base["min"] * lim.factor + lim.slack_ms
            lim_p50 = base["p50"] * lim.p50_factor + lim.slack_ms
            row["limit"] = {"min": round(lim_min, 4), "p50": round(lim_p50, 4)}
            if not (_num_ok(cur["min"]) and _num_ok(cur["p50"])) \
                    or cur["min"] > lim_min or cur["p50"] > lim_p50:
                row["status"] = "regressed"
        elif m.kind == "time":
            limit = base * lim.factor + lim.slack_ms
            row["limit"] = round(limit, 4)
            if not _num_ok(cur) or cur > limit:
                row["status"] = "regressed"
        elif m.kind == "mem":
            limit = base * lim.mem_factor + lim.mem_slack_mb
            row["limit"] = round(limit, 2)
            if not _num_ok(cur) or cur > limit:
                row["status"] = "regressed"
        elif m.kind == "rate":
            limit = base / lim.factor
            row["limit"] = round(limit, 2)
            if not _num_ok(cur) or cur < limit:
                row["status"] = "regressed"
        elif m.kind == "eq":
            row["limit"] = base
            if cur != base:
                row["status"] = "regressed"
    return rows


def failed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["status"] in ("regressed", "missing")]


def _fmt(v: Any) -> str:
    if isinstance(v, Mapping):
        return "/".join(_fmt(x) for x in v.values())
    if isinstance(v, float):
        return f"{v:.4g}"
    return "-" if v is None else str(v)


def render(rows: list[dict[str, Any]]) -> str:
    w = max(len(r["name"]) for r in rows)
    lines = [f"{'metric':<{w}}  {'status':<9}  {'current':>17}  {'baseline':>17}  {'limit':>17}"]
    for r in rows:
        lines.append(f"{r['name']:<{w}}  {r['status']:<9}  {_fmt(r['current']):>17}  "
                     f"{_fmt(r['baseline']):>17}  {_fmt(r['limit']):>17}")
    bad = failed(rows)
    lines.append(f"{len(rows) - len(bad)} ok, {len(bad)} failed"
                 + (": " + ", ".join(r["name"] for r in bad) if bad else ""))
    return "\n".join(lines)


async def run_benches(best_of: int = 3, groups: tuple[str, ...] = GATE_GROUPS) -> dict[str, Any]:
    from .__main__ import amain
    ns = argparse.Namespace(groups=list(groups), quick=True, profile=False, best_of=best_of, json=None)
    return await amain(ns)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.gate", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="baseline file (default: %(default)s)")
    ap.add_argument("--update", action="store_true", help="write the current numbers as the new baseline")
    ap.add_argument("--from", dest="src", metavar="RESULTS", help="compare this results file instead of running")
    ap.add_argument("--best-of", type=int, default=3, metavar="N")
    ap.add_argument("--factor", type=float, default=Limits.factor)
    ap.add_argument("--p50-factor", type=float, default=Limits.p50_factor)
    ap.add_argument("--mem-factor", type=float, default=Limits.mem_factor)
    ap.add_argument("--json", metavar="OUT", help="also write rows and raw results here")
    a = ap.parse_args(argv)

    if a.src:
        results = json.loads(Path(a.src).read_text(encoding="utf-8"))
    else:
        results = asyncio.run(run_benches(max(1, a.best_of)))
    current = extract(results)
    base_path = Path(a.baseline)
    if a.update:
        doc = {"created": time.strftime("%Y-%m-%d %H:%M:%S"), "env": results.get("env", {}),
               "best_of": results.get("best_of"), "metrics": current}
        base_path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote baseline {base_path} ({len(current)} metrics)", file=sys.stderr)
        return 0
    if not base_path.exists():
        print(f"no baseline at {base_path}; run `python -m bench.gate --update` first", file=sys.stderr)
        return 2
    baseline = json.loads(base_path.read_text(encoding="utf-8")).get("metrics", {})
    lim = Limits(factor=a.factor, p50_factor=a.p50_factor, mem_factor=a.mem_factor)
    rows = compare(baseline, current, lim)
    print(render(rows))
    if a.json:
        Path(a.json).write_text(json.dumps({"rows": rows, "results": results}, indent=1) + "\n",
                                encoding="utf-8")
    return 1 if failed(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
