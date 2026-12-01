"""Smoke tests for the benchmark harness. Loopback only; thresholds are generous on purpose
(CI boxes and busy dev machines are noisy). Real numbers live in docs/perf.md."""
import asyncio
import json
import math
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from bench import common, fanout, proposals, router, startup, transports

ROOT = Path(__file__).resolve().parents[2]


def test_percentile_and_summarize():
    assert common.percentile([], 0.5) != common.percentile([], 0.5)  # nan
    assert common.percentile([5.0], 0.99) == 5.0
    vals = [float(i) for i in range(1, 101)]
    assert common.percentile(vals, 0.5) == pytest.approx(50.5)
    s = common.summarize(vals)
    assert s["n"] == 100 and s["min"] == 1.0 and s["max"] == 100.0 and s["p99"] > s["p90"] > s["p50"]
    assert common.summarize([]) == {"n": 0}


def test_loopback_guard_blocks_lan_and_names():
    before = (socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto)
    with common.loopback_only():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            with pytest.raises(AssertionError):
                s.sendto(b"x", ("10.0.0.2", 54321))
            with pytest.raises(AssertionError):
                s.connect(("10.0.0.1", 80))
            with pytest.raises(AssertionError):
                s.connect_ex(("example.com", 80))
        finally:
            s.close()
    assert (socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto) == before  # restored


async def test_rss_and_idle_probe():
    assert 5 < common.rss_mb() < 4000
    r = await common.idle_probe(0.2)
    assert r["loop_wakeups_per_s"] < 50 and r["cpu_ms"] < 100


async def test_measure_returns_ms():
    n = {"i": 0}

    async def f():
        n["i"] += 1
        await asyncio.sleep(0.002)

    out = await common.measure(f, 5, warmup=2)
    assert len(out) == 5 and all(1.5 < x < 200 for x in out) and n["i"] == 7


async def test_transport_benches_run_without_errors():
    with common.loopback_only():
        res = await transports.run(quick=True)
    assert set(res) == set(transports.SCENARIOS)
    for name, r in res.items():
        assert "error" not in r, f"{name}: {r.get('error')}"
        assert r["idle_1s"]["loop_wakeups_per_s"] < 20, f"{name} busy-looping while idle"
    # loopback fakes: anything near a real network time would mean the bench measures the wrong thing
    assert res["gateway_root"]["set_echoed"]["p50"] < 50
    assert res["miio_lan"]["get_16_one_packet"]["p50"] < 50
    assert res["central_mips"]["get_1"]["p50"] < 50


async def test_router_bench_shape_and_overhead_bound():
    with common.loopback_only():
        r = await router.bench_router(quick=True)
    one = r["transports_1"]
    for op in ("get_1", "get_16", "action", "set_1_window_0"):
        assert one[op]["routed"]["p50"] >= one[op]["direct"]["p50"]
        assert one[op]["overhead_ms"]["p50"] < 10      # real ~0.2 ms; loose for loaded machines
    # the old 5 ms timer is part of set latency; the leading-edge default (R3) does not wait
    assert one["set_1_timer_5ms"]["routed"]["p50"] > 4
    assert one["set_1_timer_5ms"]["routed"]["p50"] > one["set_1_default_window"]["routed"]["p50"]
    assert set(r["ordering"]) == {f"candidates_us_{n}_transports" for n in (1, 3, 6)}
    assert r["concurrent_get_width_100"]["per_s"] > 100


async def test_proposals_patch_is_scoped_and_cheaper_ordering():
    from unihome.router import router as live
    orig_stats, orig_route = live.PathStats, live.TransportRouter._route
    res = await proposals.bench_proposals(quick=True)
    assert live.PathStats is orig_stats and live.TransportRouter._route is orig_route  # restored
    assert set(res) == {"baseline", "fix_A_cached_sort", "fix_B_fast_route", "fix_A_plus_B"}
    base, a = res["baseline"], res["fix_A_cached_sort"]
    # H2 is in the router since R3: the baseline no longer sorts per read (was ~500 us)
    assert base["candidates_us_6_transports"] < 200
    assert a["candidates_us_6_transports"] < 200


async def test_profile_rows():
    rows = await router.profile_router(calls=50, top=5)
    assert len(rows) == 5 and rows[0]["own_us_per_req"] >= rows[-1]["own_us_per_req"]


async def test_fanout_delivers_everything_at_5000_per_s():
    res = await fanout.bench_fanout(quick=True)
    hub_only = res["bus_and_core_hub_only_5000"]
    assert hub_only["core_hub_state_size"] == 1000
    full = res["bus_hub_bridge_mqtt_5000"]
    assert full["lost_or_unfinished"] == 0 and full["delivered"] == full["sent"]
    assert full["end_to_end_ms"]["p99"] < 500
    b = res["burst_5000_events_at_once"]
    # latest value per topic since R3 (H4): at least one message per topic, never more than sent
    assert b["distinct_topics"] <= b["delivered"] <= b["events"]


async def test_startup_children():
    res = await startup.bench_startup(quick=True)
    assert res["bare_interpreter_ms"] > 0
    rows = {r["after"]: r for r in res["imports"]}
    assert rows["unihome.stack"]["rss_mb"] > rows["aiohttp"]["rss_mb"] > 10
    assert all("error" not in r for r in res["imports"]), res["imports"]
    d = res["daemon_2dev_x_2"]
    assert d["discovery_topics"] == 4
    assert d["rss_idle_end_mb"] < 60                   # architecture target: idle RSS < 60 MB
    assert d["idle_loop_wakeups_per_s"] < 20


def test_cli_quick_writes_json(tmp_path):
    out = tmp_path / "r.json"
    p = subprocess.run([sys.executable, "-m", "bench", "--quick", "router", "--json", str(out)],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-500:]
    data = json.loads(out.read_text())
    assert data["quick"] is True and "router" in data and "transports" not in data
    assert math.isfinite(data["bench_process_peak_rss_mb"])


def test_cli_rejects_unknown_group():
    p = subprocess.run([sys.executable, "-m", "bench", "nope"], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode != 0


def test_best_of_merges_runs():
    a = {"lat": {"p50": 2.0, "p99": 9.0}, "per_s": 100.0, "candidates_us": 50.0, "note": "x", "n": {"v": 1}}
    b = {"lat": {"p50": 1.0, "p99": 30.0}, "per_s": 300.0, "candidates_us": 40.0, "note": "y", "n": {"v": 2}}
    m = common.best_of([a, b])
    assert m["lat"] == {"p50": 1.0, "p99": 30.0}      # whole summary from the best run
    assert m["per_s"] == 300.0 and m["candidates_us"] == 40.0 and m["note"] == "x"


def test_scale_child_measures_setup_rss_and_idle():
    from bench import scale

    res = scale.run_sizes([10], idle=0.5)["10"]
    assert "error" not in res, res.get("error")
    assert res["devices"] == 10 and res["entities"] == 50          # 5 entities per fake device
    assert 0 < res["start_cpu_ms"] < 30000 and res["ready_ms"] >= res["start_cpu_ms"] * 0.5
    assert res["rss_after_setup_mb"] >= res["rss_after_imports_mb"] > 10
    assert res["push_only_idle"]["loop_wakeups_per_s"] < 20
    assert "profile_top" not in res


def test_cli_knows_the_scale_group():
    from bench.__main__ import GROUPS

    assert "scale" in GROUPS
