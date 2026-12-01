"""Start-up time, CPU and RSS of the full stack with N fake devices; idle loop wakeups.

``python -m bench.scale [--sizes 50,500,2000] [--idle 5] [--json FILE] [--profile TOP]``

Each size runs in its own child process (fresh interpreter, fresh RSS). The child sets the
HA integration up under the offline harness of ``tests/ha`` (HA stubs, the real UniHome
stack: build_stack -> TransportRouter -> core Hub -> spec and customizes -> entities, one
fake xiaomihub transport that never opens a socket), half lights and half plugs, then:

* ``ready_ms`` / ``start_cpu_ms``: wall and process CPU from ``async_setup_entry`` to every
  entity added and the first refresh done
* ``rss_*_mb``: resident set size before setup, after it, and after the idle windows
* ``push_only_idle``: loop wakeups per second and CPU with polling off; every device here
  pushes, so the target is near zero
* ``poll_60s_idle``: the same with the default 60 s safety poll on

``--profile TOP`` adds the TOP functions by own time during setup (cProfile) per size.
Used by ``python -m bench scale`` and by the gate (size 50 only).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


async def _window(seconds: float, ticks: list[int]) -> dict[str, float]:
    c0, k0, w0 = time.process_time(), ticks[0], time.perf_counter()
    await asyncio.sleep(seconds)
    wall = time.perf_counter() - w0
    # the window's own sleep costs one wakeup at its end
    return {"seconds": round(wall, 2), "loop_wakeups_per_s": round(max(0, ticks[0] - k0 - 1) / wall, 2),
            "cpu_ms_per_s": round((time.process_time() - c0) * 1000 / wall, 3)}


async def _child(n: int, idle: float, profile_top: int) -> dict[str, Any]:
    sys.path[:0] = [str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)]
    import logging

    logging.disable(logging.WARNING)
    from homeassistant.core import HomeAssistant

    from bench.common import rss_mb
    from tests.ha.conftest import FakeConfigEntries, FakeHttp, Harness, light_info, load_doc, plug_info
    from unihome.core.spec import SpecLoader
    from unihome.core.types import TransportKind

    rss_imported = rss_mb()
    loop = asyncio.get_running_loop()
    ticks = [0]
    real = loop._run_once                                  # type: ignore[attr-defined]

    def counted() -> None:
        ticks[0] += 1
        real()

    loop._run_once = counted                               # type: ignore[attr-defined]
    with tempfile.TemporaryDirectory(prefix="uh_scale_", dir=os.environ.get("KIROCREW_SCRATCH")) as tmp:
        hass = HomeAssistant(tmp)
        hass.config_entries = FakeConfigEntries(hass)
        hass.http = FakeHttp()
        loader = SpecLoader(None, None)
        loader.add(load_doc("light"), model="fake.light.v1")
        loader.add(load_doc("plug"), model="fake.plug.v1")
        h = Harness(hass, loader)
        devs, state = [], {}
        for i in range(n):
            did = f"9{i:05d}"
            if i % 2:
                devs.append(light_info(did=did, name=f"lamp {i}", ip=None))
                state[(did, 2, 1)], state[(did, 2, 2)] = False, 10
            else:
                devs.append(plug_info(did=did, name=f"plug {i}"))
                state[(did, 2, 1)] = False
        h.add(TransportKind.XIAOMIHUB, devs, state=state)
        h.probe_open.add(("127.0.0.1", 1883))
        prof = None
        if profile_top:
            import cProfile

            prof = cProfile.Profile()
            prof.enable()
        c0, t0 = time.process_time(), time.perf_counter()
        entry = await h.setup()                      # poll_interval 0: polling off
        ready_ms = (time.perf_counter() - t0) * 1000
        cpu_ms = (time.process_time() - c0) * 1000
        if prof is not None:
            prof.disable()
        rss_setup = rss_mb()
        ents = len(h.entities(entry))
        await asyncio.sleep(0.5)                     # let stragglers finish before measuring idle
        push_only = await _window(idle, ticks)
        rt = entry.runtime_data
        entry.options = {**entry.options, "poll_interval": 60}
        rt.start_polling()
        await asyncio.sleep(0.2)
        poll_60 = await _window(idle, ticks)
        out: dict[str, Any] = {
            "devices": n, "entities": ents, "ready_ms": round(ready_ms, 1),
            "start_cpu_ms": round(cpu_ms, 1), "start_cpu_ms_per_device": round(cpu_ms / max(1, n), 3),
            "rss_after_imports_mb": rss_imported, "rss_after_setup_mb": rss_setup,
            "push_only_idle": push_only, "poll_60s_idle": poll_60, "rss_idle_mb": rss_mb(),
        }
        await hass.config_entries.async_unload(entry.entry_id)
    if prof is not None:
        out["profile_top"] = _top(prof, profile_top)
    return out


def _top(prof: Any, n: int) -> list[dict[str, Any]]:
    import pstats

    st = pstats.Stats(prof)
    rows = []
    for (fn, line, name), (_cc, nc, tt, ct, _callers) in st.stats.items():   # type: ignore[attr-defined]
        rows.append({"func": f"{os.path.relpath(fn, ROOT) if fn.startswith(str(ROOT)) else fn}:{line}({name})",
                     "calls": nc, "own_ms": round(tt * 1000, 1), "cum_ms": round(ct * 1000, 1)})
    rows.sort(key=lambda r: -r["own_ms"])
    return rows[:n]


def run_sizes(sizes: list[int], idle: float, profile_top: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for n in sizes:
        p = subprocess.run([sys.executable, "-m", "bench.scale", "--child", str(n), "--idle", str(idle),
                            "--profile", str(profile_top)],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=600 + idle * 4)
        line = (p.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            out[str(n)] = json.loads(line)
        except ValueError:
            out[str(n)] = {"devices": n, "error": (p.stderr or p.stdout)[-600:]}
    return out


async def bench_scale(quick: bool) -> dict[str, Any]:
    sizes, idle = ([50], 1.5) if quick else ([50, 500, 2000], 5.0)
    return await asyncio.to_thread(run_sizes, sizes, idle)


def main() -> None:
    ap = argparse.ArgumentParser(prog="bench.scale", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default="50,500,2000")
    ap.add_argument("--idle", type=float, default=5.0, help="seconds per idle window")
    ap.add_argument("--profile", type=int, default=0, metavar="TOP")
    ap.add_argument("--json")
    ap.add_argument("--child", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    from bench.common import loopback_only

    if a.child:
        with loopback_only():
            print(json.dumps(asyncio.run(_child(a.child, a.idle, a.profile))))
        return
    res = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "python": sys.version.split()[0],
           "idle_s": a.idle, "sizes": run_sizes([int(x) for x in a.sizes.split(",") if x], a.idle, a.profile)}
    text = json.dumps(res, indent=1)
    if a.json:
        Path(a.json).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
