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
Used by ``python -m bench scale`` and by the gate (sizes 50 and 500).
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
from itertools import islice
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _cb_name(cb: Any) -> str:
    fn = getattr(cb, "func", cb)                        # functools.partial
    mod = getattr(fn, "__module__", "") or ""
    return f"{mod.rsplit('.', 1)[-1]}.{getattr(fn, '__qualname__', type(fn).__name__)}"


async def _window(seconds: float, ticks: list[int], who: dict[str, int] | None = None) -> dict[str, Any]:
    """Loop wakeups and CPU over ``seconds``. With ``who`` also counts which callbacks ran."""
    c0, k0, w0 = time.process_time(), ticks[0], time.perf_counter()
    if who is not None:
        who.clear()
        real_run = asyncio.events.Handle._run

        def run(self: Any) -> None:
            n = _cb_name(self._callback)
            who[n] = who.get(n, 0) + 1
            real_run(self)

        asyncio.events.Handle._run = run                # type: ignore[method-assign]
    try:
        await asyncio.sleep(seconds)
    finally:
        if who is not None:
            asyncio.events.Handle._run = real_run       # type: ignore[method-assign]
    wall = time.perf_counter() - w0
    # the window's own sleep costs one wakeup at its end
    out: dict[str, Any] = {"seconds": round(wall, 2),
                           "loop_wakeups_per_s": round(max(0, ticks[0] - k0 - 1) / wall, 2),
                           "cpu_ms_per_s": round((time.process_time() - c0) * 1000 / wall, 3)}
    if who:
        out["callbacks"] = dict(sorted(who.items(), key=lambda kv: -kv[1])[:8])
    return out


def _index_device_registry() -> None:
    """The HA stub's ``async_get_device`` scans every device (O(n), 882 ms of 3.6 s at 2000
    devices). Real Home Assistant keeps an identifier index, so give the stub one: the
    bench then measures UniHome, not the stub. Same answers (first device in insertion
    order that shares an identifier)."""
    from homeassistant.helpers import device_registry as dr

    cls = dr.DeviceRegistry
    if getattr(cls, "_bench_indexed", False):
        return

    orig_get_device = cls.async_get_device

    def async_get_device(
        self: Any,
        identifiers: set | None = None,
        connections: set | None = None,
    ) -> Any:
        if connections or not identifiers:
            return orig_get_device(self, identifiers=identifiers, connections=connections)
        done, m = self.__dict__.setdefault("_bench_index", [0, {}])
        if done != len(self.devices):                  # index only the devices added since
            new = list(islice(reversed(self.devices.values()), len(self.devices) - done))
            for pos, d in enumerate(reversed(new), done):
                for ident in d.identifiers:
                    m.setdefault(ident, (pos, d))
            self.__dict__["_bench_index"][0] = len(self.devices)
        hits = [m[i] for i in identifiers if i in m]
        return min(hits, key=lambda h: h[0])[1] if hits else None

    cls.async_get_device = async_get_device            # type: ignore[method-assign]
    cls._bench_indexed = True                          # type: ignore[attr-defined]


async def _child(n: int, idle: float, profile_top: int, mem_top: int = 0) -> dict[str, Any]:
    sys.path[:0] = [str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)]
    import logging

    logging.disable(logging.WARNING)
    import homeassistant.core  # noqa: F401  (imported before rss_imported, as before)

    import tests.ha.conftest  # noqa: F401
    from bench.common import count_loop_ticks, rss_mb
    from tests.helpers import add_numbered_lights_plugs, light_plug_harness

    rss_imported = rss_mb()
    ticks = count_loop_ticks(asyncio.get_running_loop())
    with tempfile.TemporaryDirectory(prefix="uh_scale_", dir=os.environ.get("KIROCREW_SCRATCH")) as tmp:
        hass, h = light_plug_harness(tmp)
        _index_device_registry()
        add_numbered_lights_plugs(h, n)
        prof = None
        if mem_top:
            import tracemalloc

            tracemalloc.start(1)
            mem0 = tracemalloc.take_snapshot()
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
        mem_rows: list[dict[str, Any]] = []
        mem_files: list[dict[str, Any]] = []
        if mem_top:
            snap = tracemalloc.take_snapshot().compare_to(mem0, "lineno")
            mem_rows = [{"where": f"{os.path.relpath(str(st.traceback[0].filename), ROOT)}:{st.traceback[0].lineno}",
                         "kb": round(st.size_diff / 1024, 1), "blocks": st.count_diff} for st in snap[:mem_top]]
            files = tracemalloc.take_snapshot().compare_to(mem0, "filename")
            mem_files = [{"file": os.path.relpath(str(st.traceback[0].filename), ROOT)
                          if str(st.traceback[0].filename).startswith(str(ROOT)) else str(st.traceback[0].filename)[-60:],
                          "kb": round(st.size_diff / 1024, 1), "blocks": st.count_diff} for st in files[:mem_top]]
            tracemalloc.stop()
        ents = len(h.entities(entry))
        await asyncio.sleep(0.5)                     # let stragglers finish before measuring idle
        push_only = await _window(idle, ticks, {})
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
        if mem_rows:
            out["mem_top"], out["mem_files"] = mem_rows, mem_files
        await hass.config_entries.async_unload(entry.entry_id)
    if prof is not None:
        out["profile_top"] = _top(prof, profile_top)
        out["profile_cum_top"] = _top_cum(prof, profile_top)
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


def _top_cum(prof: Any, n: int) -> list[dict[str, Any]]:
    """Functions of this repo by cumulative time (who to blame, not who is slow itself)."""
    import pstats

    st = pstats.Stats(prof)
    rows = []
    for (fn, line, name), (_cc, nc, tt, ct, _callers) in st.stats.items():   # type: ignore[attr-defined]
        if fn.startswith(str(ROOT)) and "/tests/" not in fn and "/bench/" not in fn:
            rows.append({"func": f"{os.path.relpath(fn, ROOT)}:{line}({name})", "calls": nc,
                         "own_ms": round(tt * 1000, 1), "cum_ms": round(ct * 1000, 1)})
    rows.sort(key=lambda r: -r["cum_ms"])
    return rows[:n]


def run_sizes(sizes: list[int], idle: float, profile_top: int = 0, mem_top: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for n in sizes:
        p = subprocess.run([sys.executable, "-m", "bench.scale", "--child", str(n), "--idle", str(idle),
                            "--profile", str(profile_top), "--mem", str(mem_top)],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=600 + idle * 4)
        line = (p.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            out[str(n)] = json.loads(line)
        except ValueError:
            out[str(n)] = {"devices": n, "error": (p.stderr or p.stdout)[-600:]}
    return out


async def bench_scale(quick: bool) -> dict[str, Any]:
    sizes, idle = ([50, 500], 1.5) if quick else ([50, 500, 2000], 5.0)
    return await asyncio.to_thread(run_sizes, sizes, idle)


def main() -> None:
    ap = argparse.ArgumentParser(prog="bench.scale", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default="50,500,2000")
    ap.add_argument("--idle", type=float, default=5.0, help="seconds per idle window")
    ap.add_argument("--profile", type=int, default=0, metavar="TOP")
    ap.add_argument("--mem", type=int, default=0, metavar="TOP",
                    help="top allocation sites kept after setup (tracemalloc; slow, memory numbers only)")
    ap.add_argument("--json")
    ap.add_argument("--child", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    from bench.common import loopback_only

    if a.child:
        with loopback_only():
            print(json.dumps(asyncio.run(_child(a.child, a.idle, a.profile, a.mem))))
        return
    res = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "python": sys.version.split()[0],
           "idle_s": a.idle, "sizes": run_sizes([int(x) for x in a.sizes.split(",") if x], a.idle, a.profile, a.mem)}
    text = json.dumps(res, indent=1)
    if a.json:
        Path(a.json).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
