"""Hedged-read cost on a polled fleet: extra reads and router CPU with 500 devices.

``python -m bench.hedge_fleet [--devices 500] [--rounds 42] [--warmup 22] [--runs 3] [--json FILE]``

Every device has two local paths (gateway_root first, miio_lan behind it) and is polled once
per round, one after the other, like ``Runtime.async_poll_once`` does. The fakes sleep per read
with a latency profile per device class (seeded per device, so every config sees the same
delays for the same call number):

* ``steady`` (90 %): gateway 3 ms with +-25 % jitter, never stalls
* ``tail`` (6 %): gateway 3 ms, 5 % of reads stall 80 ms
* ``slow`` (4 %): gateway 3 ms, 30 % of reads take 60 ms ("often slow" path)

miio_lan answers in 8 ms for all. Three router configs run alternately: ``off``
(``hedge_reads=False``), ``always`` (``hedge_tail_ratio=0``, no gate), ``gated`` (defaults:
tail-gated). After ``--warmup`` rounds the counters are reset; the next ``--rounds - warmup``
rounds are measured. Nothing leaves the process.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import statistics
import sys
import time
from collections.abc import Iterable
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.base import Transport

K = TransportKind
CLASSES = (("steady", 0.90), ("tail", 0.06), ("slow", 0.04))
CONFIGS = {
    "off": dict(hedge_reads=False),
    "always": dict(hedge_reads=True, hedge_tail_ratio=0.0),
    "gated": dict(),
}


def device_class(i: int, n: int) -> str:
    edge = 0.0
    for name, share in CLASSES:
        edge += share
        if i < round(edge * n):
            return name
    return CLASSES[-1][0]


class FleetFake(Transport):
    def __init__(self, kind: TransportKind, bus: EventBus, classes: dict[str, str], *, primary: bool) -> None:
        self.kind = kind
        super().__init__(bus)
        self.classes = classes
        self.primary = primary
        self.reads = 0
        self._rng: dict[str, random.Random] = {}

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def list_devices(self) -> list[DeviceInfo]:
        return [DeviceInfo(did=d, model="fake.model") for d in self.classes]

    def can_reach(self, did: str) -> bool:
        return did in self.classes

    def _delay(self, did: str) -> float:
        rng = self._rng.get(did)
        if rng is None:
            rng = self._rng[did] = random.Random(f"{did}:{self.kind.value}")
        if not self.primary:
            return 0.008
        cls = self.classes[did]
        u = rng.random()
        if cls == "tail" and u < 0.05:
            return 0.080
        if cls == "slow" and u < 0.30:
            return 0.060
        return 0.003 * (0.75 + 0.5 * rng.random())

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        self.reads += 1
        await asyncio.sleep(self._delay(keys[0].did))
        return [PropValue(key=k, value=1) for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        raise NotImplementedError("read-only fleet bench")

    async def call_action(self, call: ActionCall) -> dict:
        raise NotImplementedError("read-only fleet bench")


async def run_one(name: str, devices: int, rounds: int, warmup: int) -> dict[str, Any]:
    classes = {f"{i:06d}": device_class(i, devices) for i in range(devices)}
    bus = EventBus()
    gw = FleetFake(K.GATEWAY_ROOT, bus, classes, primary=True)
    mi = FleetFake(K.MIIO_LAN, bus, classes, primary=False)
    router = TransportRouter([gw, mi], bus, config=RouterConfig(**CONFIGS[name]))
    keys = [[PropKey(d, 2, 1)] for d in classes]
    cpu = 0.0
    wall = 0.0
    reads0 = [0, 0]
    hedged_per_class = dict.fromkeys(("steady", "tail", "slow"), 0)
    for r in range(rounds):
        if r == warmup:
            reads0 = [gw.reads, mi.reads]
            cpu = wall = 0.0
            before = {d: _hedged(router, d) for d in classes}
        c0, w0 = time.process_time(), time.perf_counter()
        for k in keys:                       # the HA poll loop reads one device at a time
            await router.get_props(k)
        cpu += time.process_time() - c0
        wall += time.perf_counter() - w0
    for d, cls in classes.items():
        hedged_per_class[cls] += _hedged(router, d) - before[d]
    polls = (rounds - warmup) * devices
    out = {
        "config": name, "polls": polls,
        "reads_sent": gw.reads + mi.reads - sum(reads0),
        "reads_gateway": gw.reads - reads0[0], "reads_miio": mi.reads - reads0[1],
        "hedges_fired": sum(hedged_per_class.values()), "hedges_by_class": hedged_per_class,
        "cpu_us_per_poll": cpu / polls * 1e6, "wall_s": wall,
    }
    await router.stop()
    return out


def _hedged(router: TransportRouter, did: str) -> int:
    """Hedges fired for ``did``'s reads (counted on the path the hedge went to)."""
    return sum(ps.hedged for (_, d, op), ps in router._op_stats.items() if d == did and op == "read")


async def run(devices: int, rounds: int, warmup: int, runs: int) -> dict[str, Any]:
    logging.getLogger("unihome.router").setLevel(logging.CRITICAL)
    res: dict[str, list[dict[str, Any]]] = {n: [] for n in CONFIGS}
    for _ in range(runs):                           # alternate configs inside every run
        for name in CONFIGS:
            res[name].append(await run_one(name, devices, rounds, warmup))
    out: dict[str, Any] = {"devices": devices, "rounds": rounds, "warmup": warmup, "runs": runs, "configs": {}}
    base_reads = statistics.median(r["reads_sent"] for r in res["off"])
    base_cpu = statistics.median(r["cpu_us_per_poll"] for r in res["off"])
    for name, rows in res.items():
        reads = statistics.median(r["reads_sent"] for r in rows)
        cpu = statistics.median(r["cpu_us_per_poll"] for r in rows)
        out["configs"][name] = {
            "reads_sent": reads,
            "extra_reads_pct_vs_off": round((reads / base_reads - 1) * 100, 2),
            "cpu_us_per_poll": round(cpu, 1),
            "extra_cpu_pct_vs_off": round((cpu / base_cpu - 1) * 100, 2),
            "hedges_fired": statistics.median(r["hedges_fired"] for r in rows),
            "hedges_by_class": rows[len(rows) // 2]["hedges_by_class"],
            "runs": [{k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items()
                      if k in ("reads_sent", "cpu_us_per_poll", "hedges_fired")} for r in rows],
        }
    out["polls_per_run"] = res["off"][0]["polls"]
    # a 60 s poll interval: one core fraction spent on routing 500 polls
    out["core_pct_at_60s_poll"] = {n: round(c["cpu_us_per_poll"] * devices / 60.0 / 1e6 * 100, 4)
                                   for n, c in out["configs"].items()}
    return out


class _Fixed(FleetFake):
    """One fixed read delay for every device (unit cost runs)."""

    delay = 0.001

    def _delay(self, did: str) -> float:
        return self.delay if self.primary else 0.008


async def _unit_once(label: str, reads: int, primary_s: float, **cfg: Any) -> float:
    classes = {"000001": "steady"}
    bus = EventBus()
    gw = _Fixed(K.GATEWAY_ROOT, bus, classes, primary=True)
    gw.delay = primary_s
    mi = _Fixed(K.MIIO_LAN, bus, classes, primary=False)
    # min_samples is huge: latencies stay unmeasured, so the hedge delay is the fixed default
    router = TransportRouter([gw, mi], bus, config=RouterConfig(
        min_samples=10**9, timeout_min_samples=10**9, hedge_default_delay=0.005, **cfg))
    key = [PropKey("000001", 2, 1)]
    c0 = time.process_time()
    for _ in range(reads):
        await router.get_props(key)
    cpu = (time.process_time() - c0) / reads * 1e6
    await router.stop()
    return cpu


async def unit_costs(reads: int, runs: int) -> dict[str, Any]:
    """CPU per read: inline, hedge armed but never fired, hedge fired every time. The fakes
    sleep the same in the first two, so their difference is the cost of arming the timer."""
    logging.getLogger("unihome.router").setLevel(logging.CRITICAL)
    cases = {
        "inline (hedge_reads=False)": (0.001, dict(hedge_reads=False)),
        "armed, not fired": (0.001, dict(hedge_reads=True, hedge_tail_ratio=0.0)),
        "fired every read": (0.010, dict(hedge_reads=True, hedge_tail_ratio=0.0)),
        "inline, slow primary (10 ms)": (0.010, dict(hedge_reads=False)),
    }
    res: dict[str, list[float]] = {k: [] for k in cases}
    for _ in range(runs):
        for k, (lat, cfg) in cases.items():
            res[k].append(await _unit_once(k, reads, lat, **cfg))
    return {k: {"cpu_us_per_read_median": round(statistics.median(v), 1), "runs": [round(x, 1) for x in v]}
            for k, v in res.items()}


def main() -> None:
    ap = argparse.ArgumentParser(prog="bench.hedge_fleet", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--devices", type=int, default=500)
    ap.add_argument("--rounds", type=int, default=42)
    ap.add_argument("--warmup", type=int, default=22)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json")
    ap.add_argument("--unit", action="store_true", help="CPU per read: inline / armed / fired")
    a = ap.parse_args()
    from bench.common import loopback_only

    with loopback_only():
        res = asyncio.run(unit_costs(a.rounds * 50, a.runs) if a.unit else run(a.devices, a.rounds, a.warmup, a.runs))
    text = json.dumps(res, indent=1)
    if a.json:
        with open(a.json, "w") as f:
            f.write(text + "\n")
    print(text)


if __name__ == "__main__":
    sys.exit(main())
