"""Tests for miIO LAN empty-IP Wi-Fi auto-discovery, event-driven keepalive, and throttled uplink dedup."""
from __future__ import annotations

import asyncio
import time

import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.types import DeviceInfo, PropKey, TransportKind
from unihome.transports.miio_lan import push as PU
from unihome.transports.miio_lan import transport as tr_mod
from unihome.transports.miio_lan.protocol import HELLO, PORT, build_hello_reply
from unihome.transports.miio_lan.transport import (
    UPLINK_DEDUP_MAX,
    UPLINK_PRUNE_THRESHOLD,
    MiioLanTransport,
)

from .fake_device import FAKE_TOKEN, FakeDevice


@pytest.mark.asyncio
async def test_empty_ip_wifi_parked_and_non_wifi_rejected() -> None:
    bus = EventBus()
    t = MiioLanTransport(bus, bind_host="127.0.0.1")
    await t.start()
    try:
        wifi_empty = DeviceInfo(
            did="698502632",
            model="hfjh.fishbowl.m100",
            ip="",
            token=FAKE_TOKEN,
            protocol="wifi",
        )
        assert t.add_device(wifi_empty) is False
        assert t._ip_missing.get(698502632) is wifi_empty
        assert "698502632" not in t._devs
        assert t.can_reach("698502632") is False

        # Non-LAN / invalid entries must not be parked in _ip_missing
        rejected = [
            DeviceInfo(did="blt.3.12345", model="m", ip="", token=FAKE_TOKEN),
            DeviceInfo(did="100001", model="m", ip="", token=FAKE_TOKEN, parent_did="10"),
            DeviceInfo(did="100002", model="m", ip="", token=FAKE_TOKEN, protocol="ble"),
            DeviceInfo(did="100003", model="m", ip="", token=FAKE_TOKEN, protocol="mesh"),
            DeviceInfo(did="100004", model="m", ip="", token=FAKE_TOKEN, protocol="zigbee"),
            DeviceInfo(did="100005", model="m", ip="", token="bad-token", protocol="wifi"),
            DeviceInfo(did="100006", model="m", ip="", token="", protocol="wifi"),
            DeviceInfo(did="not-digits", model="m", ip="", token=FAKE_TOKEN, protocol="wifi"),
        ]
        for bad in rejected:
            assert t.add_device(bad) is False
        assert list(t._ip_missing.keys()) == [698502632]

        # remove_device cleans _ip_missing by matching did
        t.remove_device("698502632")
        assert 698502632 not in t._ip_missing

        # Re-add and verify stop() clears _ip_missing
        assert t.add_device(wifi_empty) is False
        assert 698502632 in t._ip_missing
    finally:
        await t.stop()
    assert t._ip_missing == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("subscribe", [False, True])
async def test_empty_ip_wifi_auto_discovered_on_lan_hello(subscribe: bool) -> None:
    bus = EventBus()
    seen_devices: list[tuple[TransportKind, list[DeviceInfo]]] = []
    seen_avail: list[tuple[str, bool, TransportKind]] = []
    bus.subscribe(DEVICES, seen_devices.append)
    bus.subscribe(AVAILABILITY, seen_avail.append)

    fake = await FakeDevice.create(did=698502632, stamp=4321)
    fake.props[(2, 1)] = 26

    wifi_missing_ip = DeviceInfo(
        did="698502632",
        model="hfjh.fishbowl.m100",
        name="Fishbowl",
        ip=None,
        token=FAKE_TOKEN,
        protocol="wifi",
    )
    sent_datagrams: list[tuple[bytes, tuple[str, int]]] = []
    t = MiioLanTransport(
        bus,
        [wifi_missing_ip],
        bind_host="127.0.0.1",
        timeout=0.3,
        retries=0,
        subscribe=subscribe,
    )
    await t.start()
    try:
        assert 698502632 in t._ip_missing
        assert t.can_reach("698502632") is False

        # Allow the scheduled start() rediscover_stale() task to run
        await asyncio.sleep(0)
        assert t._last_rediscover > 0.0

        # Verify explicit rediscover_stale() broadcasts HELLO to 255.255.255.255:54321 when no device IPs exist
        assert t._udp is not None
        orig_sendto = t._udp.sendto

        def spy_sendto(pkt: bytes, addr: tuple[str, int]) -> None:
            sent_datagrams.append((pkt, addr))
            if addr[0] == "255.255.255.255":
                return
            orig_sendto(pkt, addr)

        t._udp.sendto = spy_sendto  # type: ignore[method-assign]
        count = await t.rediscover_stale()
        assert count == 1
        assert (HELLO, ("255.255.255.255", PORT)) in sent_datagrams

        # Rate-limited background call within cooldown window is suppressed
        assert await t.rediscover_stale(min_interval=30.0) == 0

        # Simulate LAN HELLO reply arriving from the device's real address
        hello_pkt = build_hello_reply(698502632, 4321)
        t._on_datagram(hello_pkt, ("127.0.0.1", fake.port))

        assert 698502632 not in t._ip_missing
        assert "698502632" in t._devs
        dev = t._devs["698502632"]
        assert dev.info.ip == "127.0.0.1"
        assert dev.hdr_did == 698502632
        assert dev.dev_stamp == 4321
        assert dev.last_seen > 0.0
        assert dev.stamp_base > 0.0
        assert dev.seen_ev.is_set() is True
        assert t.can_reach("698502632") is True

        assert len(seen_devices) == 1
        src_kind, disc_list = seen_devices[0]
        assert src_kind is TransportKind.MIIO_LAN
        assert len(disc_list) == 1
        assert disc_list[0].did == "698502632"
        assert disc_list[0].ip == "127.0.0.1"
        assert wifi_missing_ip.ip is None  # original DeviceInfo not mutated in-place

        assert ("698502632", True, TransportKind.MIIO_LAN) in seen_avail

        # Promoted device can immediately execute encrypted MIoT RPCs over LAN
        vals = await t.get_props([PropKey("698502632", 2, 1)])
        assert vals[0].value == 26
    finally:
        await t.stop()
        fake.close()


@pytest.mark.asyncio
async def test_keepalive_event_driven_wakeup_without_50ms_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PU, "FAST_PING", 2.0)
    monkeypatch.setattr(PU, "KA_MIN", 20.0)
    monkeypatch.setattr(PU, "KA_MAX", 40.0)

    sleep_durations: list[float] = []
    real_sleep = asyncio.sleep

    async def tracked_sleep(delay: float, *args: object) -> object:
        sleep_durations.append(delay)
        return await real_sleep(delay, *args)

    monkeypatch.setattr(tr_mod.asyncio, "sleep", tracked_sleep)

    bus = EventBus()
    avail: list[tuple[str, bool, TransportKind]] = []
    bus.subscribe(AVAILABILITY, avail.append)

    d = DeviceInfo(
        did="555001",
        model="fake.plug.v1",
        ip="127.0.0.1",
        token=FAKE_TOKEN,
        extra={"miio_port": 59999},
    )
    t = MiioLanTransport(bus, [d], bind_host="127.0.0.1", subscribe=True)
    await t.start()
    try:
        dev = t._devs["555001"]
        # Pause the auto-started keepalive so we can test deterministic probe wakeup
        if dev.ka_task is not None:
            dev.ka_task.cancel()
            try:
                await dev.ka_task
            except asyncio.CancelledError:
                pass
            dev.ka_task = None
        sleep_durations.clear()

        probes_sent = 0

        def fake_send(pkt: bytes, addr: tuple[str, int]) -> None:
            nonlocal probes_sent
            probes_sent += 1
            # First wake is spurious (seen_ev set without updating last_seen);
            # 5ms later a genuine HELLO reply updates last_seen and sets seen_ev.
            loop = asyncio.get_running_loop()
            loop.call_later(0.002, dev.seen_ev.set)
            loop.call_later(
                0.006,
                t._on_datagram,
                build_hello_reply(555001, 100),
                dev.addr,
            )

        monkeypatch.setattr(t, "_send", fake_send)

        t0 = time.monotonic()
        ka = asyncio.create_task(t._keepalive(dev))
        # Wait until _keepalive marks device online and enters the long post-answer sleep
        for _ in range(50):
            if sleep_durations:
                break
            await real_sleep(0.002)
        elapsed = time.monotonic() - t0

        assert probes_sent == 1
        assert dev.online is True
        assert ("555001", True, TransportKind.MIIO_LAN) in avail
        # Woke via seen_ev in a few ms, not 50ms polling and not 2.0s FAST_PING timeout
        assert elapsed < 0.25
        # Only sleep called is the long keepalive interval (>= ~18s), never 0.05s busy-wait
        assert all(s >= 10.0 for s in sleep_durations)

        ka.cancel()
        try:
            await ka
        except asyncio.CancelledError:
            pass
    finally:
        await t.stop()


@pytest.mark.asyncio
async def test_seen_uplink_dedup_throttled_pruning_and_bounded_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    props: list[object] = []
    bus.subscribe(PROP, props.append)

    fake = await FakeDevice.create(did=777001, stamp=500)
    d = DeviceInfo(
        did="777001",
        model="fake.plug.v1",
        ip="127.0.0.1",
        token=FAKE_TOKEN,
        extra={"miio_port": fake.port},
    )
    t = MiioLanTransport(bus, [d], bind_host="127.0.0.1", subscribe=False)
    await t.start()
    try:
        dev = t._devs["777001"]
        dev.hdr_did = 777001
        dev.dev_stamp = 500
        dev.stamp_base = asyncio.get_running_loop().time()

        fake_clock = [1000.0]
        monkeypatch.setattr(tr_mod, "_loop_time", lambda: fake_clock[0])

        acks: list[tuple[bytes, tuple[str, int]]] = []
        monkeypatch.setattr(t, "_send", lambda pkt, addr: acks.append((pkt, addr)))

        def msg_for(val: int) -> dict[str, object]:
            return {
                "id": 1,
                "method": "properties_changed",
                "params": [{"did": "777001", "siid": 2, "piid": 1, "value": val}],
            }

        # First uplink at t=1000.0 triggers initial prune window update and publishes prop
        dev.seen_ev.clear()
        t._on_uplink(dev, 10, msg_for(1))
        assert dev.seen_ev.is_set() is True
        assert len(props) == 1
        assert len(acks) == 1
        assert t._last_uplink_prune == 1000.0

        # Duplicate within DUP_WINDOW (t=1002.0): acked again, NOT republished
        fake_clock[0] = 1002.0
        t._on_uplink(dev, 10, msg_for(1))
        assert len(acks) == 2
        assert len(props) == 1

        # Seed a stale foreign entry while under threshold and within prune cooldown:
        # throttled cleanup skips full-dict scan on the next uplink (t=1003.0)
        t._seen_uplink[("stale_dev", 99)] = 900.0
        t._seen_uplink[("777001", 11)] = 900.0  # expired entry for same dev
        fake_clock[0] = 1003.0
        t._on_uplink(dev, 12, msg_for(2))
        assert len(props) == 2
        assert ("stale_dev", 99) in t._seen_uplink  # full scan was throttled!

        # Even before full scan runs, an expired entry for the SAME key is not dropped as dup
        t._on_uplink(dev, 11, msg_for(3))
        assert len(props) == 3

        # Exceeding UPLINK_PRUNE_THRESHOLD (64) immediately prunes expired entries even within DUP_WINDOW
        for mid in range(100, 100 + UPLINK_PRUNE_THRESHOLD + 2):
            t._seen_uplink[("expired_bulk", mid)] = 900.0
        t._on_uplink(dev, 13, msg_for(4))
        assert ("stale_dev", 99) not in t._seen_uplink
        assert not any(k[0] == "expired_bulk" for k in t._seen_uplink)
        assert t._last_uplink_prune == 1003.0

        # Advancing >= DUP_WINDOW also triggers scheduled prune
        t._seen_uplink[("stale_after_window", 1)] = 990.0
        fake_clock[0] = 1003.0 + PU.DUP_WINDOW
        t._on_uplink(dev, 14, msg_for(5))
        assert ("stale_after_window", 1) not in t._seen_uplink

        # Burst of fresh unique uplinks stays strictly bounded by UPLINK_DEDUP_MAX
        for mid in range(1000, 1000 + UPLINK_DEDUP_MAX + 120):
            t._on_uplink(dev, mid, msg_for(mid))
        assert len(t._seen_uplink) <= UPLINK_DEDUP_MAX
    finally:
        await t.stop()
        fake.close()
