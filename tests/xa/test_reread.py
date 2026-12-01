"""P0-2: one batched read after a path reconnects, and for devices that went silent."""
from __future__ import annotations

import asyncio

from unihome.core.types import TransportKind

from tests.ha.conftest import light_info, plug_info
from .conftest import Clock, counting

STATE = {("1001", 2, 1): True, ("1001", 2, 2): 50, ("1002", 2, 1): False}


async def _setup(harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], state=STATE)
    harness.custom[TransportKind.XIAOMIHUB] = lambda ctx, spec: counting(ctx, spec, TransportKind.XIAOMIHUB)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await harness.hass.async_block_till_done()
    return entry.runtime_data, harness.transports[TransportKind.XIAOMIHUB]


async def test_reconnect_reads_every_device_once_within_2s(hass, harness):
    rt, t = await _setup(harness)
    sup = rt.supervisor
    sup._tick()
    before = dict(t.reads)
    assert before == {"1001": 1, "1002": 1}       # the initial read

    t.health.connected = False                     # link drops; pushes are lost meanwhile
    t.state[("1001", 2, 1)] = False
    sup._tick()
    assert not rt.supervisor.reads._pending
    t.health.connected = True
    sup._tick()
    await asyncio.sleep(0.6)
    await hass.async_block_till_done()
    assert t.reads == {"1001": 2, "1002": 2}
    assert rt.value("1001", 2, 1) is False         # the missed change is picked up
    assert sup.watch.reconnects["xiaomihub"] == 1

    # a flap right after: no second read inside a minute
    t.health.connected = False
    sup._tick()
    t.health.connected = True
    sup._tick()
    await asyncio.sleep(0.6)
    await hass.async_block_till_done()
    assert t.reads == {"1001": 2, "1002": 2}
    assert sup.reads.skipped == 2


async def test_silent_device_gets_one_read(hass, harness):
    rt, t = await _setup(harness)
    reads = rt.supervisor.reads
    clock = Clock(1000.0)
    reads.clock = clock
    reads.boot_read.clear()
    for i in range(4):                     # a report every 60 s -> limit max(300, 3 * 60)
        clock.t = 1000.0 + 60 * i
        t.emit("1001", 2, 2, 40 + i)
        t.emit("1001", 2, 1, True)         # same report, merged
    assert reads.usual_gap("1001") == 60.0
    assert reads.silence_limit("1001") == 300.0
    assert reads.usual_gap("1002") is None

    def check(at: float) -> list[str]:
        clock.t = at
        reads._next_silence = 0
        return reads.check_silence(rt.supervisor._push_dids(rt._router_transports()))

    last = 1180.0
    assert check(last + 299) == []
    assert check(last + 301) == ["1001"]
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert t.reads["1001"] == 2 and t.reads["1002"] == 1
    assert check(last + 361) == []                 # read just now: quiet again for 300 s
    assert check(last + 301 + 300) == ["1001"]
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert t.reads["1001"] == 3


async def test_rate_limit_is_per_device_per_minute(hass, harness):
    rt, t = await _setup(harness)
    reads = rt.supervisor.reads
    clock = Clock(5000.0)
    reads.clock = clock
    reads.boot_read.clear()
    reads.request(["1001", "1002"], delay=0)
    await asyncio.sleep(0.05)
    reads.request(["1001"], delay=0)
    await asyncio.sleep(0.05)
    clock.t += 59
    reads.request(["1001"], delay=0)
    await asyncio.sleep(0.05)
    assert t.reads == {"1001": 2, "1002": 2}
    clock.t += 2
    reads.request(["1001"], delay=0)
    await asyncio.sleep(0.05)
    assert t.reads == {"1001": 3, "1002": 2}
