"""Run a command N times while busy-loop spinner processes load the CPUs.

    python scripts/loadrun.py --spinners 6 --runs 20 -- .venv/bin/python -m pytest -q -p no:cacheprovider tests/x.py::t

Used to prove that timing-sensitive tests do not flake on a loaded box. Spinners are plain
child processes, capped at 6, and a wall-clock budget (default 600 s) stops the whole run.
Prints one line per run and a summary; exit code 1 if any run failed.
"""
from __future__ import annotations

import argparse
import multiprocessing as mp
import subprocess
import sys
import time

MAX_SPINNERS = 6
MAX_BUDGET = 600.0


def _spin() -> None:
    x = 0
    while True:
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spinners", type=int, default=6)
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--budget", type=float, default=MAX_BUDGET, help="seconds of load, max 600")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("no command")
    n = max(0, min(a.spinners, MAX_SPINNERS))
    budget = min(a.budget, MAX_BUDGET)
    procs = [mp.Process(target=_spin, daemon=True) for _ in range(n)]
    for p in procs:
        p.start()
    start = time.monotonic()
    ok = fail = 0
    try:
        for i in range(a.runs):
            if time.monotonic() - start > budget:
                print(f"budget of {budget:.0f}s used up after {i} runs")
                break
            t0 = time.monotonic()
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0:
                ok += 1
            else:
                fail += 1
                print(f"run {i + 1}: FAIL\n{r.stdout[-1500:]}\n{r.stderr[-500:]}")
            print(f"run {i + 1}: rc={r.returncode} {time.monotonic() - t0:.1f}s", flush=True)
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.join(2)
    print(f"spinners={n} ok={ok} fail={fail} load_seconds={time.monotonic() - start:.0f}")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
