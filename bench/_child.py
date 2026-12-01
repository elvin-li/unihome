"""Child process for the startup/RSS bench. ``python -m bench._child imports|daemon ...``

Prints exactly one JSON line. Loopback only (the daemon connects to the sink on 127.0.0.1).
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

T_BOOT = time.perf_counter()


def imports() -> dict:
    from bench.common import rss_mb
    steps = ["aiohttp", "cryptography.hazmat.primitives.ciphers", "cryptography.x509",
             "unihome.core.hub", "unihome.router", "unihome.transports.xiaomihub",
             "unihome.transports.gateway_root", "unihome.transports.central_mips",
             "unihome.transports.miio_lan", "unihome.transports.cloud", "unihome.ble",
             "unihome.daemon.app", "unihome.stack", "unihome.cli.main"]
    rows = [{"after": "python + bench.common", "ms": 0.0, "rss_mb": rss_mb()}]
    import importlib
    for m in steps:
        t0 = time.perf_counter()
        try:
            importlib.import_module(m)
            ms = (time.perf_counter() - t0) * 1000
            rows.append({"after": m, "ms": round(ms, 1), "rss_mb": rss_mb()})
        except Exception as e:  # report, keep going
            rows.append({"after": m, "error": f"{type(e).__name__}: {e}"[:120], "rss_mb": rss_mb()})
    return {"imports": rows}


async def daemon(port: int, devices: int, sensors: int, idle_s: float) -> dict:
    from bench.common import rss_mb
    from bench.fanout import BenchHub
    from unihome.core.bus import EventBus
    from unihome.core.hub import Hub
    from unihome.daemon.app import Daemon
    from unihome.daemon.config import parse_config

    imported_ms = (time.perf_counter() - T_BOOT) * 1000
    rss_imported = rss_mb()
    loop = asyncio.get_running_loop()
    counter = {"n": 0}
    real = loop._run_once  # type: ignore[attr-defined]

    def counted() -> None:
        counter["n"] += 1
        real()

    loop._run_once = counted  # type: ignore[attr-defined]
    bus = EventBus()
    bh = BenchHub(bus, devices, sensors)
    core = Hub(bus, bh, validate=False)
    core.start()
    cfg = parse_config({"node_id": "bench", "http": {"enabled": True, "host": "127.0.0.1", "port": 0},
                        "mqtt": {"host": "127.0.0.1", "port": port, "keepalive": 30}}, env={})

    async def factory(_cfg):
        return bus, bh

    d = Daemon(cfg, stack_factory=factory)
    t0 = time.perf_counter()
    await d.start()
    started_ms = (time.perf_counter() - t0) * 1000
    # wait for discovery of every entity to finish publishing
    want = devices * sensors
    for _ in range(600):
        await asyncio.sleep(0.05)
        if d.bridge and len(d.bridge._disc) >= want and not d.bridge._bg:
            break
    ready_ms = (time.perf_counter() - t0) * 1000
    discovery_publishes = len(d.bridge._disc) if d.bridge else 0
    await asyncio.sleep(0.3)
    rss_started = rss_mb()
    n0, c0, w0 = counter["n"], time.process_time(), time.perf_counter()
    await asyncio.sleep(idle_s)
    wall = time.perf_counter() - w0
    out = {
        "interpreter_to_imports_done_ms": round(imported_ms, 1),
        "rss_after_imports_mb": rss_imported,
        "daemon_start_call_ms": round(started_ms, 1),
        "daemon_ready_incl_discovery_ms": round(ready_ms, 1),
        "discovery_topics": discovery_publishes,
        "rss_after_start_mb": rss_started,
        "idle_s": round(wall, 2),
        "idle_cpu_ms": round((time.process_time() - c0) * 1000, 2),
        "idle_loop_wakeups_per_s": round((counter["n"] - n0 - 0) / wall, 1),
        "rss_idle_end_mb": rss_mb(),
        "devices": devices, "entities": want,
    }
    await d.stop()
    core.stop()
    return out


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "imports":
        print(json.dumps(imports()))
    else:
        port, devs, sens, idle = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5])
        print(json.dumps(asyncio.run(daemon(port, devs, sens, idle))))
