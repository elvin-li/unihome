"""Push fan-out: PROP events on the bus -> core Hub state cache -> MQTT bridge -> broker.

The producer runs in the daemon's own event loop (what a real transport does), values
carry their send time so a separate sink process can compute end-to-end latency. The sink
is a separate process (``bench.sink_broker``) so its CPU is not billed to the daemon.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.daemon.app import Daemon
from unihome.daemon.config import parse_config
from unihome.daemon.entities import EntitySpec

from .common import LoopLag, loopback_only, rss_mb


ROOT = str(Path(__file__).resolve().parent.parent)


class BenchHub:
    """HubLike + router stand-in: ``devices`` x ``sensors`` numeric sensor entities."""

    def __init__(self, bus: EventBus, devices: int, sensors: int) -> None:
        self.bus = bus
        self.devs = [DeviceInfo(f"bd{i}", "bench.sensor.v1", f"Bench {i}", protocol="zigbee", online=True)
                     for i in range(devices)]
        self.sensors = sensors
        self.keys = [PropKey(d.did, 2, j + 1) for d in self.devs for j in range(sensors)]

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devs)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        return [PropValue(k, 0.0, 0, source=TransportKind.XIAOMIHUB) for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        return [PropValue(v.key, v.value, 0) for v in values]

    async def call_action(self, call: ActionCall) -> dict:
        return {"code": 0}

    def entities_for(self, dev: DeviceInfo) -> list[EntitySpec]:
        return [EntitySpec("sensor", f"s{j}", f"S{j}", siid=2, piid=j + 1, state_class="measurement")
                for j in range(self.sensors)]


class Sink:
    """Handle on the sink broker subprocess."""

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.port = 0

    async def start(self) -> Sink:
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "bench.sink_broker", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, cwd=ROOT)
        self.port = (await self._read())["ready"]
        return self

    async def _read(self) -> dict:
        assert self.proc and self.proc.stdout
        return json.loads(await asyncio.wait_for(self.proc.stdout.readline(), 15))

    async def cmd(self, c: str) -> dict:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(c.encode() + b"\n")
        await self.proc.stdin.drain()
        return await self._read()

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                assert self.proc.stdin
                self.proc.stdin.write(b"quit\n")
                await self.proc.stdin.drain()
                await asyncio.wait_for(self.proc.wait(), 3)
            except Exception:
                self.proc.kill()


async def _produce(bus: EventBus, keys: list[PropKey], rate: int, seconds: float) -> int:
    """Publish ``rate`` props/s for ``seconds`` with catch-up pacing; return count sent."""
    mono = time.monotonic
    pub = bus.publish
    n_keys, sent = len(keys), 0
    start = mono()
    end = start + seconds
    while True:
        now = mono()
        if now >= end:
            break
        due = int((now - start) * rate)
        while sent < due:
            pub(busmod.PROP, PropValue(keys[sent % n_keys], mono(), 0, source=TransportKind.XIAOMIHUB))
            sent += 1
        await asyncio.sleep(0.005)
    return sent


async def _run_one(*, rate: int, seconds: float, devices: int, sensors: int, mqtt: bool,
                   profile: list | None = None) -> dict[str, Any]:
    bus = EventBus()
    bh = BenchHub(bus, devices, sensors)
    core = Hub(bus, bh, validate=False)
    core.start()
    sink: Sink | None = None
    daemon: Daemon | None = None
    try:
        if mqtt:
            sink = await Sink().start()
            cfg = parse_config({"node_id": "bench", "http": {"enabled": False, "port": 0},
                                "mqtt": {"host": "127.0.0.1", "port": sink.port, "keepalive": 30}}, env={})

            async def factory(_cfg):
                return bus, bh

            daemon = Daemon(cfg, stack_factory=factory)
            await daemon.start()
            # let discovery + initial refresh drain
            last = -1
            for _ in range(200):
                await asyncio.sleep(0.05)
                n = (await sink.cmd("report"))["n"]
                if n == last:
                    break
                last = n
            await sink.cmd("reset")
        await asyncio.sleep(0.2)
        import gc
        gc.collect()
        rss0 = rss_mb()
        lag = LoopLag()
        lag.start()
        bg_max = {"v": 0, "topics": 0}

        async def watch_bg() -> None:
            while True:
                if daemon and daemon.bridge:
                    bg_max["v"] = max(bg_max["v"], len(daemon.bridge._bg))
                    # R3 (H4): queued state topics, one entry per topic, last value wins
                    bg_max["topics"] = max(bg_max["topics"], len(getattr(daemon.bridge, "_pending", ())))
                await asyncio.sleep(0.01)

        w = asyncio.ensure_future(watch_bg())
        prof = None
        if profile is not None:
            import cProfile
            prof = cProfile.Profile()
            prof.enable()
        cpu0, t0 = time.process_time(), time.perf_counter()
        sent = await _produce(bus, bh.keys, rate, seconds)
        send_wall = time.perf_counter() - t0
        send_cpu = time.process_time() - cpu0
        if prof is not None:
            prof.disable()
            import pstats
            rows = []
            for (fn, line, name), (_cc, nc, tt, ct, _c) in pstats.Stats(prof).stats.items():  # type: ignore[attr-defined]
                rows.append({"fn": f"{fn.rsplit('/', 1)[-1]}:{line}({name})", "calls": nc,
                             "own_us_per_prop": round(tt / max(sent, 1) * 1e6, 2),
                             "cum_us_per_prop": round(ct / max(sent, 1) * 1e6, 2)})
            rows.sort(key=lambda r: -r["own_us_per_prop"])
            profile.extend(rows[:14])
        res: dict[str, Any] = {
            "offered_per_s": rate, "sent": sent, "send_wall_s": round(send_wall, 2),
            "achieved_per_s": round(sent / send_wall),
            "daemon_cpu_pct_of_one_core": round(send_cpu / send_wall * 100, 1),
            "daemon_cpu_us_per_prop": round(send_cpu / max(sent, 1) * 1e6, 2),
        }
        if sink is not None:
            t_drain = time.perf_counter()
            for _ in range(400):
                await asyncio.sleep(0.025)
                rep = await sink.cmd("report")
                if rep["n_state"] >= sent:
                    break
            res["drain_after_send_s"] = round(time.perf_counter() - t_drain, 2)
            res["delivered"] = rep["n_state"]
            res["lost_or_unfinished"] = sent - rep["n_state"]
            res["end_to_end_ms"] = rep["lat_ms"]
            res["sink_cpu_s"] = rep["cpu_s"]
        w.cancel()
        res["loop_lag_ms"] = await lag.stop()
        res["max_pending_bridge_tasks"] = bg_max["v"]
        res["max_queued_state_topics"] = bg_max["topics"]
        res["rss_delta_mb"] = round(rss_mb() - rss0, 1)
        res["core_hub_state_size"] = len(core._state)
        return res
    finally:
        core.stop()
        if daemon:
            await daemon.stop()
        if sink:
            await sink.stop()


async def profile_fanout(rate: int = 5000, seconds: float = 3.0) -> list[dict[str, Any]]:
    """cProfile of the daemon side while ``rate`` props/s flow through bus -> hub -> bridge -> MQTT."""
    rows: list[dict[str, Any]] = []
    with loopback_only():
        await _run_one(rate=rate, seconds=seconds, devices=200, sensors=5, mqtt=True, profile=rows)
    return rows


async def _burst(n: int, devices: int, sensors: int) -> dict[str, Any]:
    """``n`` PROP events published in one synchronous loop (e.g. a gateway reconnect dump)."""
    bus = EventBus()
    bh = BenchHub(bus, devices, sensors)
    core = Hub(bus, bh, validate=False)
    core.start()
    sink = await Sink().start()
    cfg = parse_config({"node_id": "bench", "http": {"enabled": False, "port": 0},
                        "mqtt": {"host": "127.0.0.1", "port": sink.port, "keepalive": 30}}, env={})

    async def factory(_cfg):
        return bus, bh

    daemon = Daemon(cfg, stack_factory=factory)
    try:
        await daemon.start()
        last = -1
        for _ in range(200):
            await asyncio.sleep(0.05)
            cur = (await sink.cmd("report"))["n"]
            if cur == last:
                break
            last = cur
        await sink.cmd("reset")
        lag = LoopLag()
        lag.start()
        await asyncio.sleep(0.05)
        mono = time.monotonic
        t0 = time.perf_counter()
        for i in range(n):
            bus.publish(busmod.PROP, PropValue(bh.keys[i % len(bh.keys)], mono(), 0,
                                               source=TransportKind.XIAOMIHUB))
        publish_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        # since R3 (H4) the bridge keeps only the latest value per topic, so a burst that
        # hits each key several times delivers one message per topic. Wait for at least that
        # many, then until the count stops changing; the time is that of the last change.
        topics = len({bh.keys[i % len(bh.keys)] for i in range(n)})
        rep: dict[str, Any] = {}
        last_n, last_change, stable = -1, t1, 0
        for _ in range(800):
            await asyncio.sleep(0.01)
            rep = await sink.cmd("report")
            if rep["n_state"] != last_n:
                last_n, last_change, stable = rep["n_state"], time.perf_counter(), 0
            elif rep["n_state"] >= topics:
                stable += 1
                if stable >= 5:
                    break
        return {"events": n, "distinct_topics": topics,
                "sync_publish_loop_blocked_ms": round(publish_ms, 1),
                "all_delivered_after_ms": round((last_change - t1) * 1000 + publish_ms, 1),
                "delivered": rep["n_state"], "end_to_end_ms": rep["lat_ms"],
                "loop_lag_ms": await lag.stop()}
    finally:
        core.stop()
        await daemon.stop()
        await sink.stop()


async def bench_fanout(quick: bool) -> dict[str, Any]:
    secs = 0.6 if quick else 4.0
    out: dict[str, Any] = {}
    with loopback_only():
        out["bus_and_core_hub_only_5000"] = await _run_one(rate=5000, seconds=secs, devices=200, sensors=5, mqtt=False)
        rates = (5000,) if quick else (1000, 5000, 10000, 20000, 40000)
        for r in rates:
            out[f"bus_hub_bridge_mqtt_{r}"] = await _run_one(
                rate=r, seconds=secs, devices=200, sensors=5, mqtt=True)
        out["burst_5000_events_at_once"] = await _burst(500 if quick else 5000, 200, 5)
    return out
