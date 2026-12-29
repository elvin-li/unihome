"""H1: a write must not wait behind other devices' polls queued on the poll semaphore."""

from __future__ import annotations

import asyncio
import time

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice


class _Fleet(BaseLanPlatformTransport):
    platform_name = "stub"

    def __init__(self, n: int, offline: set[str], *, offline_s: float = 1.0) -> None:
        super().__init__(
            EventBus(), instance_id="stub:fleet", post_write_readback_delay=10.0, poll_concurrency=4
        )
        self.offline = offline
        self.offline_s = offline_s
        self.active: dict[str, int] = {}
        self.overlap = False
        for i in range(n):
            dev = ManagedLanDevice(info=DeviceInfo(did=f"d{i}", model="stub.v1"))
            dev.values = {(2, 1): False}
            self._devices[f"d{i}"] = dev
        self._started = True

    async def _io(self, did: str, secs: float) -> None:
        self.active[did] = self.active.get(did, 0) + 1
        if self.active[did] > 1:
            self.overlap = True
        try:
            await asyncio.sleep(secs)
        finally:
            self.active[did] -= 1

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        if dev.info.did in self.offline:
            await self._io(dev.info.did, self.offline_s)
            raise TimeoutError("no reply")
        await self._io(dev.info.did, 0.05)

    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict:
        await self._io(dev.info.did, 0.05)
        return {}


async def test_write_to_online_device_is_not_blocked_by_offline_polls() -> None:
    t = _Fleet(20, {f"d{i}" for i in range(8)})
    cycle = asyncio.create_task(t._run_poll_cycle())
    await asyncio.sleep(0.01)
    t0 = time.monotonic()
    await t.set_props([PropValue(PropKey("d19", 2, 1), True)])
    dt = time.monotonic() - t0
    await cycle
    await t.stop()
    assert dt < 0.5, dt
    assert not t.overlap  # F04: same-device write and poll still never overlap


async def test_poll_cycle_still_bounded_by_semaphore() -> None:
    t = _Fleet(12, set())
    peak = 0
    orig = t._io

    async def _io(did: str, secs: float) -> None:
        nonlocal peak
        peak = max(peak, sum(t.active.values()) + 1)
        await orig(did, secs)

    t._io = _io  # type: ignore[method-assign]
    await t._run_poll_cycle()
    await t.stop()
    assert peak <= 4


async def test_failure_backoff_is_jittered_within_cap() -> None:
    t = _Fleet(1, {"d0"}, offline_s=0.0)
    dev = t._devices["d0"]
    base = max(0.5, t._poll_interval)
    cap = max(base * 6.0, t._max_idle_poll, min(120.0, base * 30.0))
    seen: set[float] = set()
    for rng_val in (0.0, 0.5, 1.0):
        t._poll_jitter_rng = lambda v=rng_val: v  # type: ignore[assignment]
        dev.fail_streak = 1  # next failure -> streak 2 -> nominal base*2
        now = t._clock()
        await t._poll_one(dev, force=True)
        delay = dev.next_poll_at - now
        nominal = min(base * 2, cap)
        assert nominal * 0.8 - 0.05 <= delay <= nominal * 1.2 + 0.05
        seen.add(round(delay, 1))
    assert len(seen) == 3
    # cap is never exceeded even with maximal jitter
    t._poll_jitter_rng = lambda: 1.0  # type: ignore[assignment]
    dev.fail_streak = 10
    now = t._clock()
    await t._poll_one(dev, force=True)
    assert dev.next_poll_at - now <= cap + 0.05
    await t.stop()
