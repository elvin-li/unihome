"""Same-host load of the UniHome HA integration with N fake devices (backlog P1-13).

``python -m bench.ha_load [--sizes 50,500] [--seconds 20] [--json FILE]``

Each size runs in its own child process (fresh RSS). The child starts the integration under
the offline HA harness of ``tests/ha`` (HA stubs, the real UniHome stack, fake transports
that never open a socket), lets setup settle, then measures one idle window and one window
where every device pushes one property change per minute:

* RSS: resident set size of the child after the window (``ps``), MB
* CPU per minute: process CPU seconds used in the window, scaled to 60 s
* loop wakeups per second: event loop iterations (``_run_once`` calls) in the window

ha_xiaomi_home is not run (it needs a real Home Assistant core and its own cloud login);
its idle timer load is derived from its timer constants instead, see ``XH_TIMERS`` and
docs/perf.md section 7.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# PARITY(xh): P1-13 idle timers read from ha_xiaomi_home v0.5.0 (constants, not code):
# each MIPS client (cloud MQTT, each central hub) re-arms a 1 s MQTT loop timer
# (MQTT_INTERVAL_S = 1); each LAN device gets a keepalive whose interval starts at 10 s and
# doubles to 50 s (KA_INTERVAL_MIN / KA_INTERVAL_MAX).
XH_TIMERS = {"mips_loop_s": 1.0, "lan_keepalive_min_s": 10.0, "lan_keepalive_max_s": 50.0}


def xh_idle_wakeups(devices: int, mips_clients: int = 2, lan_share: float = 0.5) -> dict[str, float]:
    """Lower bound of xh's idle timer wakeups per second (steady state and first minutes)."""
    lan = devices * lan_share
    mips = mips_clients / XH_TIMERS["mips_loop_s"]
    return {"steady": round(mips + lan / XH_TIMERS["lan_keepalive_max_s"], 2),
            "after_start": round(mips + lan / XH_TIMERS["lan_keepalive_min_s"], 2)}


# ------------------------------------------------------------------ child


def _rss_mb() -> float:
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        return round(int(out) / 1024, 1)
    except Exception:
        import resource

        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(r / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


async def _child(n: int, seconds: float) -> dict:
    sys.path[:0] = [str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)]
    from homeassistant.core import HomeAssistant

    from tests.ha.conftest import FakeConfigEntries, FakeHttp, Harness, load_doc, light_info, plug_info
    from unihome.core.spec import SpecLoader
    from unihome.core.types import TransportKind

    loop = asyncio.get_running_loop()
    ticks = [0]
    real = loop._run_once                                  # type: ignore[attr-defined]

    def counted() -> None:
        ticks[0] += 1
        real()

    loop._run_once = counted                               # type: ignore[attr-defined]

    tmp = Path(os.environ.get("KIROCREW_SCRATCH") or os.environ.get("TMPDIR") or "/tmp") / f"ha_load_{os.getpid()}"
    tmp.mkdir(parents=True, exist_ok=True)
    hass = HomeAssistant(str(tmp))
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
    t0 = time.perf_counter()
    entry = await h.setup()              # poll off during setup (the stub waits for all tasks)
    setup_s = time.perf_counter() - t0
    entry.options = {**entry.options, "poll_interval": 60}   # then the normal 60 s safety poll
    entry.runtime_data.start_polling()
    await asyncio.sleep(1.0)
    _ = setup_s = time.perf_counter() - t0
    ents = len(h.entities(entry))
    tr = h.transports[TransportKind.XIAOMIHUB]

    async def window(push: bool) -> dict:
        c0, k0, w0 = time.process_time(), ticks[0], time.perf_counter()
        sent = 0
        driver = 0                       # our own 0.1 s pacing sleeps, subtracted below
        if push:      # every device once per minute, spread evenly
            per_s = n / 60.0
            due = 0.0
            while time.perf_counter() - w0 < seconds:
                due += per_s * 0.1
                while due >= 1:
                    d = devs[sent % n]
                    tr.emit(d.did, 2, 1, bool(sent // n % 2 == 0))
                    sent += 1
                    due -= 1
                await asyncio.sleep(0.1)
                driver += 1
        else:
            await asyncio.sleep(seconds)
        wall = time.perf_counter() - w0
        cpu = time.process_time() - c0
        return {"cpu_s_per_min": round(cpu * 60 / wall, 3),
                "wakeups_per_s": round((ticks[0] - k0 - driver) / wall, 1),
                "pushes": sent, "rss_mb": _rss_mb()}

    idle = await window(False)
    busy = await window(True)
    await hass.config_entries.async_unload(entry.entry_id)
    import shutil

    shutil.rmtree(tmp, ignore_errors=True)
    return {"devices": n, "entities": ents, "setup_s": round(setup_s, 2), "idle": idle, "push_1_per_min": busy}


# ------------------------------------------------------------------ parent


def run(sizes: list[int], seconds: float) -> dict:
    rows = []
    for n in sizes:
        out = subprocess.run([sys.executable, "-m", "bench.ha_load", "--child", str(n), "--seconds", str(seconds)],
                             cwd=str(ROOT), capture_output=True, text=True, timeout=seconds * 4 + 120)
        line = (out.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            row = json.loads(line)
        except ValueError:
            row = {"devices": n, "error": (out.stderr or out.stdout)[-400:]}
        row["xh_idle_wakeups_model"] = xh_idle_wakeups(n)
        rows.append(row)
    return {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": seconds, "python": sys.version.split()[0],
            "platform": sys.platform, "rows": rows, "xh_timers": XH_TIMERS}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="50,500")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--json")
    ap.add_argument("--child", type=int)
    a = ap.parse_args()
    if a.child:
        from bench.common import loopback_only

        with loopback_only():
            print(json.dumps(asyncio.run(_child(a.child, a.seconds))))
        return
    res = run([int(x) for x in a.sizes.split(",") if x], a.seconds)
    text = json.dumps(res, indent=1)
    if a.json:
        Path(a.json).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
