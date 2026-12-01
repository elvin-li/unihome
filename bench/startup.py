"""Startup time, import cost, idle CPU and RSS. Each measurement runs in a fresh process."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from .fanout import Sink

ROOT = str(Path(__file__).resolve().parent.parent)


async def _child(*args: str) -> tuple[dict[str, Any], float]:
    t0 = time.perf_counter()
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "bench._child", *args, cwd=ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(p.communicate(), 120)
    wall = (time.perf_counter() - t0) * 1000
    if p.returncode != 0:
        raise RuntimeError(f"child failed: {err.decode()[-400:]}")
    return json.loads(out.decode().strip().splitlines()[-1]), wall


async def bench_startup(quick: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # bare interpreter for a floor
    t0 = time.perf_counter()
    p = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await p.wait()
    out["bare_interpreter_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    res, wall = await _child("imports")
    out.update(res)
    out["imports_child_wall_ms"] = round(wall, 1)
    idle = 1.5 if quick else 6.0
    sizes = [(2, 2)] if quick else [(2, 2), (50, 5), (300, 5)]
    for devs, sens in sizes:
        sink = await Sink().start()
        try:
            res, wall = await _child("daemon", str(sink.port), str(devs), str(sens), str(idle))
        finally:
            await sink.stop()
        res["process_spawn_to_exit_wall_ms"] = round(wall, 1)
        out[f"daemon_{devs}dev_x_{sens}"] = res
    return out
