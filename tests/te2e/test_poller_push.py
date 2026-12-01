"""R5 carry-over: the router's ``push_sources(did)`` feeds the pollers, so devices that push
are not polled (miio ``AdaptivePoller`` and the HA runtime's poll loop)."""
from __future__ import annotations

import asyncio

from unihome.core.bus import PROP, EventBus
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.miio_lan import AdaptivePoller

from ..router.fakes import FakeTransport
from .helpers import until

K = TransportKind
DID = "d1"
KEY = PropKey(DID, 2, 1)


class PushFake(FakeTransport):
    def __init__(self, kind, bus, push=True, **kw):
        super().__init__(kind, bus, **kw)
        self.push = push

    @property
    def supports_push(self):
        return self.push

    async def get_props(self, keys):
        out = await super().get_props(keys)
        for pv in out:
            pv.source = self.kind
        return out


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def rig(miio_push=False):
    bus = EventBus()
    clock = Clock()
    miio = PushFake(K.MIIO_LAN, bus, push=miio_push)
    central = PushFake(K.CENTRAL_MIPS, bus, push=True)
    r = TransportRouter([miio, central], bus, config=RouterConfig(push_fresh_s=60.0), clock=clock)
    return bus, clock, miio, central, r


async def test_poller_skips_a_device_another_path_pushes():
    bus, clock, miio, central, r = rig()
    p = AdaptivePoller(miio, min_interval=0.01, max_interval=0.02, factor=1.0, push_sources=r.push_sources)
    try:
        p.watch(DID, [KEY])
        assert await until(lambda: len(miio.calls) >= 2)
        bus.publish(PROP, PropValue(KEY, 1, source=K.CENTRAL_MIPS))
        assert p.pushed(DID)
        await asyncio.sleep(0.03)
        n = len(miio.calls)
        await asyncio.sleep(0.1)
        assert len(miio.calls) == n and p.skipped >= 2
        assert p.interval(DID) == 0.02                    # backs off to max while pushed
        p.poke(DID)                                       # explicit poke still polls once
        assert await until(lambda: len(miio.calls) == n + 1)
        clock.t += 61                                     # push went stale: polling resumes
        assert not p.pushed(DID)
        assert await until(lambda: len(miio.calls) >= n + 3)
    finally:
        await p.stop()


async def test_poller_ignores_its_own_publications():
    """miio with LAN push on: the values the poller publishes itself carry source=miio_lan
    and must not stop the polling (no subscription for this device yet)."""
    bus, clock, miio, central, r = rig(miio_push=True)
    p = AdaptivePoller(miio, min_interval=0.01, max_interval=0.02, factor=1.0, push_sources=r.push_sources)
    try:
        p.watch(DID, [KEY])
        assert await until(lambda: len(miio.calls) >= 1)
        assert r.push_sources(DID) == [K.MIIO_LAN]         # its own publication
        assert not p.pushed(DID)
        n = len(miio.calls)
        assert await until(lambda: len(miio.calls) >= n + 2)
    finally:
        await p.stop()


async def test_poller_uses_the_transport_has_push():
    bus, clock, miio, central, r = rig()
    live = {DID: False}
    miio.has_push = lambda did: live.get(did, False)
    p = AdaptivePoller(miio, min_interval=0.01, max_interval=0.02, factor=1.0)
    try:
        assert not p.pushed(DID)
        live[DID] = True
        assert p.pushed(DID)
        p.watch(DID, [KEY])
        await asyncio.sleep(0.08)
        assert miio.calls == [] and p.skipped >= 1
        live[DID] = False
        assert await until(lambda: miio.calls)
    finally:
        await p.stop()


async def test_poller_survives_a_broken_push_check():
    bus, clock, miio, central, r = rig()

    def boom(did):
        raise RuntimeError("x")

    p = AdaptivePoller(miio, min_interval=0.01, push_sources=boom)
    assert p.pushed(DID) is False


def test_poller_without_push_sources_polls():
    bus, clock, miio, central, r = rig()
    p = AdaptivePoller(miio)
    assert p.pushed(DID) is False


# ---------------------------------------------------------------- HA runtime poll loop

async def test_ha_poll_skips_devices_with_fresh_push(hass, harness):
    """A non-push path holds the device, but another source (BLE here) pushed it recently."""
    from ..ha.conftest import light_info, plug_info

    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], push=False,
                state={("1001", 2, 1): True, ("1002", 2, 1): False})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    refreshed = []
    orig = rt.hub.refresh

    async def spy(did, **kw):
        refreshed.append(did)
        return await orig(did, **kw)

    rt.hub.refresh = spy
    assert await rt.async_poll_once() == 2
    rt.stack.bus.publish(PROP, PropValue(PropKey("1001", 2, 1), False, source=TransportKind.BLE))
    refreshed.clear()
    assert rt.stack.router.push_sources("1001") == [TransportKind.BLE]
    assert await rt.async_poll_once() == 1 and refreshed == ["1002"]


async def test_ble_beacons_count_as_push_for_the_router():
    """Regression (R6 t-e2e): the BLE adapter published direct radio frames with
    ``source=None``, so the router never saw BLE as a push source and pollers kept polling
    BLE-fed devices over cloud or miio. They now carry ``TransportKind.BLE``."""
    import struct

    from unihome.ble import BleAdapter, BleKeyInfo, CachedKeyProvider
    from unihome.ble.mibeacon import build_frame

    mac, key = "A4:C1:38:11:22:33", bytes(range(16))          # fake key
    bus = EventBus()
    cloud = PushFake(K.CLOUD_HTTP, bus, push=False, reach=("blt.th1",))
    r = TransportRouter([cloud], bus)
    ble = BleAdapter(bus, CachedKeyProvider([BleKeyInfo.from_hex(mac, key.hex(), did="blt.th1",
                                                                 model="lywsd03mmc")]))
    frame = build_frame(version=5, product_id=0x055B, frame_cnt=1, mac=mac,
                        objects=struct.pack("<HBhH", 0x100D, 4, 254, 482), bindkey=key, ext_cnt=1)
    got = []
    bus.subscribe(PROP, got.append)
    assert ble.ingest_mibeacon(frame, -60) >= 2
    assert {p.source for p in got} == {K.BLE}
    assert r.push_sources("blt.th1") == [K.BLE]
    p = AdaptivePoller(cloud, push_sources=r.push_sources)
    assert p.pushed("blt.th1")
    assert r.explain("blt.th1")["ops"]["event"]["order"] == ["ble"]
