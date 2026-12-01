"""500 devices behind every path: boot, entities, a whole-house write sweep and reads."""
from __future__ import annotations

import asyncio
import time

from unihome.core.types import PropKey

from .helpers import record
from .home import LAYOUT, Home, big_layout

N = 500


async def test_500_devices_boot_and_sweep(hass, spec_loader):
    dids, layout = big_layout(N)
    home = Home(hass, spec_loader, dids=dids, layout=layout)
    t0 = time.perf_counter()
    entry = await home.boot()
    await hass.async_block_till_done()
    boot_s = time.perf_counter() - t0
    rt = entry.runtime_data
    assert set(rt.hub.devices) == set(dids)
    ents = home.entities(entry)
    per_dev = len(ents) / N
    assert {u.split("_")[0] for u in ents} == set(dids)
    assert boot_s < 30.0, boot_s

    # every device once, all at the same time, through HA (light: on, plug: on)
    t0 = time.perf_counter()
    await asyncio.gather(*(rt.async_set(d, {(2, 1): True}) for d in dids))
    sweep_s = time.perf_counter() - t0
    assert all(home.world.state[(d, 2, 1)] is True for d in dids)
    assert sweep_s < 10.0, sweep_s

    # the router used each device's local path, never the cloud
    assert not [c for c in home.paths["cloud_http"].calls if c[0] == "set"]
    m = rt.stack.router.metrics()
    rows = {}
    for name in layout:
        if name.startswith("cloud"):
            continue
        n = sum(1 for o, _ in home.paths[name].calls if o == "set")
        assert n == len(layout[name][1]), name
        rows[name] = {"writes": n, "p50_ms": round(m[name]["p50_ms"], 2), "p95_ms": round(m[name]["p95_ms"], 2)}
        # under a 500-wide burst the device time stays the floor
        assert m[name]["p50_ms"] >= LAYOUT[name][2] * 1000 * 0.9

    # sequential reads of a sample through the hub: unaffected by the house size
    sample = dids[::25]
    lat = []
    for d in sample:
        t1 = time.perf_counter()
        await rt.hub.get_props([PropKey(d, 2, 1)])
        lat.append((time.perf_counter() - t1) * 1000)
    lat.sort()
    p50 = lat[len(lat) // 2]
    assert p50 < 40.0, lat
    record("500_devices", boot_s=round(boot_s, 2), entities=len(ents), entities_per_device=round(per_dev, 1),
           sweep_s=round(sweep_s, 3), read_p50_ms=round(p50, 2), paths=rows)
    _, _, _ = rt.devices_payload(), rt.status_payload(), rt.stack.router.snapshot()
