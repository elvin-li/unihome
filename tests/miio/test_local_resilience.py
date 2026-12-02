"""Tests for miIO LAN resilience: /24 subnet broadcast rediscovery, cooldown expiry, and in-place batch step-down."""
from __future__ import annotations

import json
import time

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey
from unihome.transports.miio_lan.transport import MiioLanTransport

from .fake_device import FAKE_TOKEN, FakeDevice


def test_broadcast_targets_include_subnet_before_global() -> None:
    bus = EventBus()
    devs = [
        DeviceInfo(did="101", model="m1", ip="10.0.0.15", token=FAKE_TOKEN),
        DeviceInfo(did="102", model="m2", ip="10.0.0.28", token=FAKE_TOKEN),
    ]
    t = MiioLanTransport(bus, devs)
    t._configured.clear()
    # Populate _devs directly without needing live UDP socket
    for d in devs:
        t._udp = object()  # type: ignore[assignment]
        t.add_device(d)
    targets = t._broadcast_targets()
    assert targets == ["10.0.0.255", "255.255.255.255"]


@pytest.mark.asyncio
async def test_rpc_unsupported_cooldown_and_rehome_reset() -> None:
    bus = EventBus()
    fake = await FakeDevice.create(did=800001)
    fake.props[(2, 1)] = True
    d = DeviceInfo(did="800001", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN,
                   extra={"miio_port": fake.port})
    t = MiioLanTransport(bus, [d], timeout=0.2, retries=0)
    await t.start()
    try:
        dev = t._devs["800001"]
        dev.rpc_unsupported = True
        dev.rpc_unsupported_until = time.monotonic() + 60.0
        assert t.can_reach("800001") is False

        # Expiry lifts the cooldown automatically
        dev.rpc_unsupported_until = time.monotonic() - 1.0
        assert t.can_reach("800001") is True
        assert dev.rpc_unsupported is False

        # Re-homing on a new IP/port also resets rpc_unsupported immediately
        dev.rpc_unsupported = True
        dev.rpc_unsupported_until = time.monotonic() + 60.0
        t._rehome_dev(dev, ("127.0.0.1", fake.port + 1))
        assert dev.rpc_unsupported is False
        assert dev.rpc_unsupported_until == 0.0
    finally:
        await t.stop()
        fake.close()


@pytest.mark.asyncio
async def test_get_dev_in_place_batch_downsize_recovery() -> None:
    class Max4BatchDevice(FakeDevice):
        def datagram_received(self, data: bytes, addr) -> None:
            if len(data) > 32:
                _did, _stamp, plain = self.codec.unpack(data)
                req = json.loads(plain)
                if req.get("method") == "get_properties" and len(req.get("params") or []) > 4:
                    return  # drop oversized batches >4 props without replying
            super().datagram_received(data, addr)

    bus = EventBus()
    fake = await Max4BatchDevice.create(did=800002)
    for piid in range(1, 7):
        fake.props[(2, piid)] = piid * 10
    d = DeviceInfo(did="800002", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN,
                   extra={"miio_port": fake.port})
    t = MiioLanTransport(bus, [d], timeout=0.08, retries=0)
    await t.start()
    try:
        # Establish last_hello first with 1 prop
        first = await t.get_props([PropKey("800002", 2, 1)])
        assert first[0].value == 10
        assert t._devs["800002"].last_hello is not None

        # Asking for 6 props at once triggers timeout on 6 -> steps down to 4 in-place and succeeds!
        vals = await t.get_props([PropKey("800002", 2, p) for p in range(1, 7)])
        assert [v.value for v in vals] == [10, 20, 30, 40, 50, 60]
        assert t._devs["800002"].batch_size == 4
    finally:
        await t.stop()
        fake.close()
