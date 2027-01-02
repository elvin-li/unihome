"""Link vs MQTT latency benchmark, loopback only.

Run: ``.venv/bin/python -m tests.link.bench [-n 2000]``

Measures one ``set_props`` round trip through :class:`LinkedXiaomiHubTransport`:

* link-unix / link-tcp: SET frame -> hub applies -> RESULT frame (the hub's real answer);
* mqtt confirmed: publish command -> hub echoes the state doc -> state push seen
  (``confirm_timeout_s`` > 0, the only way MQTT can confirm);
* mqtt published: publish only (fire-and-forget, what code 0 means on MQTT).

Hubs are the reference link server and the xhub fake broker + hub emulator, so
numbers compare protocol and client overhead, not radio time.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import statistics
import tempfile
import time

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue, is_write_ok
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport

from ..xhub.fakes import FakeBroker, FakeHub
from .refserver import RefLinkServer

XCFG = dict(probe_window_s=0.3, rediscover_min_s=0.05, rediscover_max_s=0.2, discovery_settle_s=0.05,
            probe_connect_timeout_s=0.5, http_timeout_s=0.5, http_refresh_s=3600.0, http_ports=(1,))


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


async def _measure(t: LinkedXiaomiHubTransport, n: int, did: str) -> list[float]:
    out = []
    for i in range(n + 20):
        t0 = time.perf_counter()
        [r] = await t.set_props([PropValue(PropKey(did, 2, 1), bool(i % 2))])
        dt = (time.perf_counter() - t0) * 1000
        if not is_write_ok(r.code):
            raise RuntimeError(f"set failed code={r.code}")
        if i >= 20:  # warm-up
            out.append(dt)
    return out


async def run(n: int) -> dict[str, list[float]]:
    res: dict[str, list[float]] = {}
    d = tempfile.mkdtemp(prefix="uhlb")
    path = os.path.join(d, "link.sock")
    off = dict(socket_paths=(), tcp_port=0)
    try:
        srv = RefLinkServer()
        srv.add("5001", "xiaomi.switch.t1")
        await srv.start_unix(path)
        await srv.start_tcp()
        for name, lk in (("link-unix", dict(socket_paths=(path,), tcp_port=0)),
                         ("link-tcp", dict(socket_paths=(), tcp_port=srv.port))):
            t = LinkedXiaomiHubTransport(EventBus(), XhubConfig(mqtt_ports=(1,), **XCFG), LinkConfig(**lk))
            await t.start()
            assert t.channel == name, t.channel
            res[name] = await _measure(t, n, "5001")
            await t.stop()
        await srv.stop()

        broker = await FakeBroker().start()
        hub = FakeHub(broker)
        hub.availability(True)
        hub.add_mesh_switch("5001")
        for name, confirm in (("mqtt-confirmed", 2.0), ("mqtt-published", 0.0)):
            t = LinkedXiaomiHubTransport(EventBus(), XhubConfig(mqtt_ports=(broker.port,), confirm_timeout_s=confirm,
                                                                **XCFG), LinkConfig(**off, mqtt_fallback=True))
            await t.start()
            t._fallback.register_dids(["5001"])      # bench only: no HTTP panel to learn DIDs from
            for _ in range(200):
                if t.can_reach("5001"):
                    break
                await asyncio.sleep(0.01)
            assert t.channel == "mqtt", t.channel
            res[name] = await _measure(t, n, "5001")
            await t.stop()
        await broker.stop()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=2000)
    n = ap.parse_args().n
    res = asyncio.run(run(n))
    print(f"set_props round trip, n={n}, loopback, ms")
    print(f"{'channel':16} {'p50':>8} {'p99':>8} {'mean':>8}")
    for name, xs in res.items():
        print(f"{name:16} {statistics.median(xs):8.3f} {pct(xs, 0.99):8.3f} {statistics.fmean(xs):8.3f}")


if __name__ == "__main__":
    main()
