"""End-to-end (R8 wire3): a hub that hangs mid-write, with the default 10 s cap.

The write fails over at the adaptive write timeout (1.5 s floor here, the hub's writes are
measured fast), not at the cap, and later writes skip the cut hub inside its cap window.
"""
from __future__ import annotations

import time

import pytest

from .helpers import record
from .home import Home
from .test_home import calls, once_ms

ROUTER = {"timeout_min_samples": 5, "breaker_cooldown": 0.2, "breaker_max_cooldown": 0.4}


@pytest.fixture
def home(hass, spec_loader):
    return Home(hass, spec_loader, router=ROUTER)


async def test_hung_hub_write_costs_the_adaptive_timeout_not_the_cap(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    router = rt.stack.router
    for v in range(10, 16):                            # measure the hub's writes
        await rt.async_set("1001", {(2, 2): v})
    row = router.explain("1001")["ops"]["write"]["paths"][0]
    assert row["name"] == "xiaomihub" and row["timeout_from"] == "measured"
    assert row["timeout_s"] == 1.5
    home.paths["xiaomihub"].hang = True
    t0 = time.perf_counter()
    await rt.async_set("1001", {(2, 2): 77})
    ms = (time.perf_counter() - t0) * 1000
    assert home.world.state[("1001", 2, 2)] == 77
    assert calls(home, "gateway_root", "set", "1001") == 1
    assert 1500 <= ms < 3000, ms                        # ~1.5 s, not the 10 s cap
    t1 = time.perf_counter()
    await rt.async_set("1001", {(2, 2): 78})            # guard: skips the cut hub
    ms2 = (time.perf_counter() - t1) * 1000
    record("hub_hangs_mid_write_adaptive", failover_ms=round(ms, 1), next_write_ms=round(ms2, 2))
    assert home.world.state[("1001", 2, 2)] == 78 and ms2 < once_ms("gateway_root"), ms2
    assert calls(home, "xiaomihub", "set", "1001") == 7
    home.paths["xiaomihub"].hang = False
