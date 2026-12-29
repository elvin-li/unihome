"""F04: BaseLanPlatformTransport serialises writes, polls and ping per device."""

from __future__ import annotations

import asyncio
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

DID = "stub-1"


class _BucketTransport(BaseLanPlatformTransport):
    """Device keeps one full-state snapshot; poll reads it, writes encode from it."""

    platform_name = "stub"

    def __init__(self) -> None:
        super().__init__(EventBus(), instance_id="stub:test", post_write_readback_delay=10.0)
        self.device_state: dict[tuple[int, int], Any] = {(2, 1): False, (2, 2): 20}
        self.log: list[str] = []
        self.active = 0
        self.max_active = 0
        dev = ManagedLanDevice(info=DeviceInfo(did=DID, model="stub.v1"))
        dev.values = dict(self.device_state)
        dev.meta["snapshot"] = dict(self.device_state)
        self._devices[DID] = dev
        self._started = True

    async def _io(self, tag: str) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.log.append(f"{tag}-start")
        await asyncio.sleep(0.02)
        self.log.append(f"{tag}-end")
        self.active -= 1

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        reply = dict(self.device_state)  # device answers with its state at request time
        await self._io("poll")
        dev.meta["snapshot"] = reply
        dev.values.update(reply)

    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
        full = dict(dev.meta["snapshot"])
        for pv in items:
            full[(pv.key.siid, pv.key.piid)] = pv.value
        await self._io("write")
        self.device_state = dict(full)  # full-state write
        dev.meta["snapshot"] = dict(full)
        return {}


async def test_write_and_poll_do_not_overlap_and_final_state_keeps_both_writes() -> None:
    t = _BucketTransport()
    dev = t._devices[DID]
    poll = asyncio.create_task(t._poll_one(dev, force=True))
    await asyncio.sleep(0)
    w1 = asyncio.create_task(t.set_props([PropValue(PropKey(DID, 2, 1), True)]))
    w2 = asyncio.create_task(t.set_props([PropValue(PropKey(DID, 2, 2), 26)]))
    res = await asyncio.gather(poll, w1, w2)
    assert [pv.code for pv in res[1] + res[2]] == [0, 0]
    assert t.max_active == 1, t.log
    assert t.log == ["poll-start", "poll-end", "write-start", "write-end", "write-start", "write-end"]
    assert t.device_state == {(2, 1): True, (2, 2): 26}
    assert dev.meta["snapshot"] == {(2, 1): True, (2, 2): 26}
    await t.stop()


async def test_ping_shares_the_device_io_lock_with_writes() -> None:
    t = _BucketTransport()
    w = asyncio.create_task(t.set_props([PropValue(PropKey(DID, 2, 1), True)]))
    await asyncio.sleep(0)
    p = asyncio.create_task(t.ping(DID))
    await asyncio.gather(w, p)
    assert t.max_active == 1, t.log
    assert t.log == ["write-start", "write-end", "poll-start", "poll-end"]
    assert t.device_state[(2, 1)] is True
    assert t._devices[DID].values[(2, 1)] is True
    await t.stop()
