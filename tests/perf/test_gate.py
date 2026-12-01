"""The regression gate: metric extraction, the comparison rules, the CLI and the stored baseline."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from bench import gate

ROOT = Path(__file__).resolve().parents[2]


def _results(scale: float = 1.0, lost: int = 0, packets: int = 126) -> dict:
    lat = {"n": 15, "min": 0.1 * scale, "p50": 0.2 * scale, "p90": 0.3, "p99": 0.4, "max": 0.5, "mean": 0.2}
    return {
        "transports": {"xiaomihub": {"set_confirmed": dict(lat), "idle_1s": {"loop_wakeups_per_s": 1.0}},
                       "miio_lan": {"udp_requests_sent": packets}},
        "router": {"concurrent_get_width_100": {"per_s": 1000.0 / scale},
                   "ordering": {"candidates_us_6_transports": 10.0 * scale}},
        "fanout": {"bus_hub_bridge_mqtt_5000": {"lost_or_unfinished": lost, "end_to_end_ms": dict(lat)}},
        "startup": {"daemon_2dev_x_2": {"rss_idle_end_mb": 40.0 * scale}},
    }


def _rows(base: dict, cur: dict) -> dict[str, dict]:
    return {r["name"]: r for r in gate.compare(gate.extract(base), gate.extract(cur))}


def test_metric_names_are_unique_and_kinds_known():
    names = [m.name for m in gate.METRICS]
    assert len(names) == len(set(names))
    assert {m.kind for m in gate.METRICS} <= {"lat", "time", "mem", "rate", "cap", "eq"}
    assert all(m.cap is not None for m in gate.METRICS if m.kind == "cap")


def test_extract_reads_paths_and_skips_absent():
    got = gate.extract(_results())
    assert got["xiaomihub.set_confirmed"] == {"min": 0.1, "p50": 0.2}
    assert got["miio_lan.udp_requests_sent"] == 126.0
    assert got["fanout.end_to_end_p99_ms"] == 0.4
    assert "central_mips.get_1" not in got
    assert gate.lookup({"a": {"b": 1}}, "a/b/c") is None


def test_same_numbers_pass():
    rows = _rows(_results(), _results())
    assert rows["xiaomihub.set_confirmed"]["status"] == "ok"
    assert rows["router.concurrent_get_per_s"]["status"] == "ok"
    assert rows["central_mips.get_1"]["status"] == "missing"     # not in either run


def test_noise_within_factor_passes_and_step_change_fails():
    ok = _rows(_results(), _results(scale=2.5))
    assert ok["xiaomihub.set_confirmed"]["status"] == "ok"
    assert ok["router.candidates_us_6"]["status"] == "ok"
    assert ok["router.concurrent_get_per_s"]["status"] == "ok"
    bad = _rows(_results(), _results(scale=10))
    for name in ("xiaomihub.set_confirmed", "router.candidates_us_6", "router.concurrent_get_per_s",
                 "startup.idle_rss_mb"):
        assert bad[name]["status"] == "regressed", name


def test_memory_uses_its_own_tighter_factor():
    rows = _rows(_results(), _results(scale=1.6))     # 40 MB -> 64 MB, limit 40 * 1.3 + 8 = 60
    assert rows["startup.idle_rss_mb"]["status"] == "regressed"
    assert rows["startup.idle_rss_mb"]["limit"] == 60.0
    assert rows["startup.idle_rss_cap_mb"]["status"] == "regressed"   # absolute 60 MB target


def test_caps_and_exact_counts():
    rows = _rows(_results(), _results(lost=3, packets=127))
    assert rows["fanout.lost"]["status"] == "regressed"
    assert rows["miio_lan.udp_requests_sent"]["status"] == "regressed"
    assert rows["xiaomihub.idle_wakeups_per_s"]["status"] == "ok"


def test_new_metric_without_baseline_never_fails():
    rows = gate.compare({}, gate.extract(_results()))
    assert rows[0]["status"] == "new"
    assert not [r for r in gate.failed(rows) if r["status"] == "regressed"]


def test_non_finite_current_value_fails():
    cur = gate.extract(_results())
    cur["router.candidates_us_6"] = float("nan")
    rows = {r["name"]: r for r in gate.compare(gate.extract(_results()), cur)}
    assert rows["router.candidates_us_6"]["status"] == "regressed"


def test_render_lists_failures():
    rows = gate.compare(gate.extract(_results()), gate.extract(_results(scale=10)))
    text = gate.render(rows)
    assert "regressed" in text and "failed:" in text and "router.candidates_us_6" in text


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "bench.gate", *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=120)


def test_cli_update_then_compare_from_file(tmp_path):
    res, base = tmp_path / "r.json", tmp_path / "b.json"
    res.write_text(json.dumps(_results()))
    assert _cli("--from", str(res), "--baseline", str(base)).returncode == 2     # no baseline yet
    p = _cli("--from", str(res), "--baseline", str(base), "--update")
    assert p.returncode == 0, p.stderr
    doc = json.loads(base.read_text())
    assert doc["metrics"]["xiaomihub.set_confirmed"] == {"min": 0.1, "p50": 0.2}
    # metrics this synthetic file lacks are "missing" -> exit 1; scope to what it has via --json rows
    out = tmp_path / "rows.json"
    p = _cli("--from", str(res), "--baseline", str(base), "--json", str(out))
    rows = {r["name"]: r for r in json.loads(out.read_text())["rows"]}
    assert rows["xiaomihub.set_confirmed"]["status"] == "ok"
    assert p.returncode == 1 and "missing" in p.stdout
    slow = tmp_path / "slow.json"
    slow.write_text(json.dumps(_results(scale=10)))
    p = _cli("--from", str(slow), "--baseline", str(base), "--json", str(out))
    rows = {r["name"]: r for r in json.loads(out.read_text())["rows"]}
    assert p.returncode == 1 and rows["xiaomihub.set_confirmed"]["status"] == "regressed"


def test_stored_baseline_covers_every_metric():
    doc = json.loads(gate.DEFAULT_BASELINE.read_text())
    have = set(doc["metrics"])
    want = {m.name for m in gate.METRICS if m.kind != "cap"}
    assert want <= have, sorted(want - have)
    assert all(m.kind != "eq" or doc["metrics"][m.name] > 0 for m in gate.METRICS)


@pytest.mark.skipif(not gate.DEFAULT_BASELINE.exists(), reason="no baseline")
async def test_live_quick_run_yields_every_metric_and_holds_the_caps():
    """One quick run of the gated groups on this machine. Timing against the baseline is the
    CLI's job (a parallel test run shares the CPU); here every metric must be produced and the
    absolute caps and exact counts must hold."""
    from bench.common import loopback_only

    with loopback_only():
        results = await gate.run_benches(best_of=1)
    base = json.loads(gate.DEFAULT_BASELINE.read_text())["metrics"]
    rows = gate.compare(base, gate.extract(results))
    bad = [r for r in rows if r["status"] == "missing" or
           (r["kind"] in ("cap", "eq") and r["status"] != "ok")]
    assert not bad, gate.render(rows)
