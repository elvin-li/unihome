"""perf H5: packets of one batched get go out together when max_inflight allows it."""
import asyncio
import time

from unihome.core.types import PropKey

from .test_transport import DID, bus, fake, info, make  # noqa: F401  (fixtures)

KEYS40 = [PropKey(DID, 2, p) for p in range(1, 41)]


def _gets(fake):
    return [r for r in fake.requests if r["method"] == "get_properties"]


async def _until(pred, limit=5.0):
    """Yield to the loop until pred() holds; the limit only bounds a broken run."""
    end = asyncio.get_running_loop().time() + limit
    while not pred():
        assert asyncio.get_running_loop().time() < end, "condition not reached"
        await asyncio.sleep(0)


async def test_parallel_chunks_overlap(bus, fake):
    t = await make(bus, info(fake), max_inflight=2, timeout=5.0)
    try:
        await t.get_props([PropKey(DID, 2, 1)])      # handshake, kind detected
        fake.hold = True                              # replies wait until we release them
        task = asyncio.ensure_future(t.get_props(KEYS40))
        # max_inflight=2: two packets are out before any reply exists (sequential would show 1)
        await _until(lambda: len(fake.held) == 2)
        assert len(fake.held) == 2 and len(_gets(fake)) == 1 + 2
        fake.release(1)                               # a freed slot lets the third chunk go out
        await _until(lambda: len(_gets(fake)) == 1 + 3)
        while not task.done():                        # drain whatever is held until the batch ends
            fake.release()
            await asyncio.sleep(0)
        res = await task
        assert [pv.value for pv in res] == [p * 10 for p in range(1, 41)]
        assert len(_gets(fake)) == 1 + 3
    finally:
        await t.stop()


async def test_default_stays_sequential(bus, fake):
    fake.delay = 0.03
    t = await make(bus, info(fake), timeout=1.0)     # max_inflight=1
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        t0 = time.monotonic()
        await t.get_props(KEYS40)
        assert time.monotonic() - t0 >= 0.09
    finally:
        await t.stop()


async def test_first_packet_to_unknown_device_goes_alone(bus, fake):
    fake.delay = 0.02
    t = await make(bus, info(fake), max_inflight=2, timeout=1.0)
    try:
        res = await t.get_props(KEYS40)
        assert [pv.value for pv in res][-1] == 400
        gets = _gets(fake)
        assert len(gets[0]["params"]) == 16 and len(gets) == 3
    finally:
        await t.stop()


async def test_parallel_timeout_falls_back_to_sequential(bus, fake):
    t = await make(bus, info(fake), max_inflight=2, timeout=0.05, retries=0)
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        fake.drop_next = 1                            # device drops one of the two parallel packets
        res = await t.get_props(KEYS40)
        assert [pv.value for pv in res] == [p * 10 for p in range(1, 41)]
        dev = t._devs[DID]
        assert dev.parallel_ok is False
        n = len(_gets(fake))
        await t.get_props(KEYS40)
        assert len(_gets(fake)) == n + 3
    finally:
        await t.stop()
