"""RT1-2: the optimistic confirm window starts when the write gets the device lock."""

from __future__ import annotations

import asyncio
from typing import Any

from unihome.core.bus import PROP, EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

DID = "stub-1"
P = (2, 1)
CONFIRM = 0.1
POLL_S = 0.3


class _SlowPollTransport(BaseLanPlatformTransport):
    platform_name = "stub"

    def __init__(self, *, poll_reports: bool) -> None:
        super().__init__(
            EventBus(), instance_id="stub:test", confirm_window=CONFIRM, post_write_readback_delay=10.0
        )
        self.poll_reports = poll_reports
        self.device_state: dict[tuple[int, int], Any] = {P: False}
        dev = ManagedLanDevice(info=DeviceInfo(did=DID, model="stub.v1"))
        dev.values = dict(self.device_state)
        self._devices[DID] = dev
        self._started = True
        self.published: list[Any] = []
        self.bus.subscribe(PROP, lambda ev: self.published.append(ev.value))

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        reply = dict(self.device_state)  # state at request time, answered after a slow round trip
        await asyncio.sleep(POLL_S)
        if self.poll_reports:
            self._apply_reported(dev, reply)

    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
        for pv in items:
            self.device_state[(pv.key.siid, pv.key.piid)] = pv.value
        return {}


async def _write_during_slow_poll(t: _SlowPollTransport) -> list[PropValue]:
    dev = t._devices[DID]
    poll = asyncio.create_task(t._poll_one(dev, force=True))
    await asyncio.sleep(0)
    res = await t.set_props([PropValue(PropKey(DID, *P), True)])
    await poll
    await asyncio.sleep(0.02)  # let an already-due expiry callback run
    return res


async def test_lock_wait_longer_than_confirm_window_does_not_snap_back() -> None:
    t = _SlowPollTransport(poll_reports=False)
    dev = t._devices[DID]
    res = await _write_during_slow_poll(t)
    assert [pv.code for pv in res] == [0]
    assert t.published == [True]
    assert dev.shown(P) is True
    assert P in dev.pending  # still awaiting confirmation, so a readback is scheduled
    assert dev.readback_timer is not None
    await t.stop()


async def test_stale_poll_reply_while_write_waits_keeps_optimistic_value() -> None:
    t = _SlowPollTransport(poll_reports=True)
    dev = t._devices[DID]
    res = await _write_during_slow_poll(t)
    assert [pv.code for pv in res] == [0]
    assert t.published == [True]
    assert dev.shown(P) is True
    assert dev.readback_timer is not None
    await t.stop()


async def test_refreshed_window_still_expires_after_the_write() -> None:
    t = _SlowPollTransport(poll_reports=False)
    dev = t._devices[DID]
    t.device_state[P] = False
    await _write_during_slow_poll(t)
    dev.values[P] = False  # device never confirmed
    await asyncio.sleep(CONFIRM * 2)
    assert P not in dev.pending
    assert t.published == [True, False]
    await t.stop()
