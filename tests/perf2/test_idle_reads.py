"""R7 perf2: a boot re-read batch that has nothing to read costs no task and no wakeups."""
from __future__ import annotations

import asyncio

from unihome.core.types import TransportKind

from tests.ha.conftest import light_info, plug_info

STATE = {("1001", 2, 1): True, ("1001", 2, 2): 50, ("1002", 2, 1): False}


async def _setup(harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], state=STATE)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await harness.hass.async_block_till_done()
    return entry.runtime_data


async def test_empty_boot_batch_spawns_no_task(hass, harness):
    rt = await _setup(harness)
    reads = rt.supervisor.reads
    spawned = []
    real = rt._spawn
    rt._spawn = lambda coro: (spawned.append(coro), real(coro))
    for did in ("1001", "1002"):
        reads.mark_read(did)                      # the initial read just happened
    reads.request(["1001", "1002"], delay=0, boot=True)
    await asyncio.sleep(0.02)
    assert spawned == []
    assert not reads._pending and not reads._pending_boot and reads._handle is None
    assert reads.reads == 0


async def test_due_batch_still_reads_every_device_once(hass, harness):
    rt = await _setup(harness)
    reads = rt.supervisor.reads
    reads.boot_read.clear()
    reads.request(["1001", "1002"], delay=0, boot=True)
    reads.request(["1001"], delay=0)              # same timer, one batch
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert reads.reads == 2
    assert set(reads.last_read) == {"1001", "1002"}


async def test_flush_returns_count_and_reads(hass, harness):
    rt = await _setup(harness)
    reads = rt.supervisor.reads
    reads.cancel()
    reads.boot_read.clear()
    reads._pending.update({"1001", "1002", "nope"})
    assert await reads.flush() == 2
    assert reads.reads == 2
    assert await reads.flush() == 0               # empty queue: nothing to do


async def test_idle_supervisor_wakes_the_loop_once_per_tick(hass, harness):
    rt = await _setup(harness)
    reads = rt.supervisor.reads
    for _ in range(40):                           # the path's boot connect batch fires first
        await asyncio.sleep(0.1)
        if rt.supervisor.watch._ever_up and reads._handle is None:
            break
    loop = asyncio.get_running_loop()
    ticks = [0]
    real = loop._run_once

    def counted():
        ticks[0] += 1
        real()

    loop._run_once = counted
    try:
        await asyncio.sleep(2.0)
    finally:
        loop._run_once = real
    # 2 supervisor ticks + this sleep's own wakeup (+1 for scheduling jitter)
    assert ticks[0] <= 4, ticks[0]
    assert reads._handle is None
