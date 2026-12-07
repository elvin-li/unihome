"""Tests for miio LAN latency optimizations (r48)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tests.miio.fake_device import FakeDevice
from tests.miio.test_transport import DID, info, make
from tests.rev5.test_r36_v0142_haier_persistent_push import (
    _TEST_KEY as HAIER_TEST_KEY,
    _start_persistent_uss_server,
    _wait_until,
)
from custom_components.unihome.core.stack_adapter import to_stack_options
from unihome.core.bus import AVAILABILITY, PROP, EventBus
from unihome.core.types import PropKey
from unihome.platforms.haier import HaierLanConfig, HaierLanTransport, HaierUssSession
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.miio_lan import push as PU
from unihome.transports.miio_lan.transport import HELLO_MAX_AGE, MiioLanTransport


class _SubFakeDevice(FakeDevice):
    def datagram_received(self, data: bytes, addr) -> None:
        if PU.is_probe(data):
            self.hellos += 1
            self.udp.sendto(PU.build_probe_reply(self.hdr_did, self.stamp), addr)
            return
        super().datagram_received(data, addr)


async def test_decrypted_reply_and_uplink_refresh_stamp() -> None:
    bus = EventBus()
    fake = await _SubFakeDevice.create()
    fake.props = {(2, 1): 42}
    received: list = []
    bus.subscribe(PROP, received.append)
    t = await make(bus, info(fake), timeout=0.5, subscribe=True)
    try:
        vals = await t.get_props([PropKey(DID, 2, 1)])
        assert vals[0].value == 42
        dev = t._devs[DID]
        if dev.ka_task is not None:
            dev.ka_task.cancel()
            dev.ka_task = None
        hellos_before = fake.hellos

        # Within extended HELLO_MAX_AGE (300s), no extra HELLO is sent.
        assert HELLO_MAX_AGE >= 300.0
        dev.last_hello = (t._loop or asyncio.get_running_loop()).time() - 200.0
        vals2 = await t.get_props([PropKey(DID, 2, 1)])
        assert vals2[0].value == 42
        assert fake.hellos == hellos_before

        # An encrypted uplink frame advances dev_stamp and refreshes last_hello.
        stale_hello = (t._loop or asyncio.get_running_loop()).time() - 295.0
        dev.last_hello = stale_hello
        fake.stamp = 5000
        uplink_msg = {
            "id": 987654,
            "method": "properties_changed",
            "params": [{"did": DID, "siid": 2, "piid": 1, "value": 99}],
        }
        pkt = fake.codec.pack(fake.hdr_did, 5000, json.dumps(uplink_msg).encode())
        fake.udp.sendto(pkt, t.local_addr)
        for _ in range(50):
            if any(pv.value == 99 for pv in received):
                break
            await asyncio.sleep(0.01)
        assert any(pv.value == 99 for pv in received)
        assert dev.dev_stamp == 5000
        assert dev.last_hello is not None and dev.last_hello > stale_hello

        # Next RPC uses the refreshed stamp directly with 0 extra HELLO packets.
        vals3 = await t.get_props([PropKey(DID, 2, 1)])
        assert vals3[0].value == 42
        assert fake.hellos == hellos_before
    finally:
        await t.stop()
        fake.close()


async def test_median_rtt_isolates_slow_device_outlier() -> None:
    bus = EventBus()
    fast_fakes = [await FakeDevice.create(did=0x2000 + i) for i in range(4)]
    slow_fake = await FakeDevice.create(did=0x2999)
    slow_fake.delay = 0.25
    for f in [*fast_fakes, slow_fake]:
        f.props = {(2, 1): 7}
    infos = [
        *[info(f, did=f"fast{i}") for i, f in enumerate(fast_fakes)],
        info(slow_fake, did="slow"),
    ]
    t = await make(bus, *infos, timeout=1.0, retries=0)
    try:
        keys = [PropKey(f"fast{i}", 2, 1) for i in range(4)] + [PropKey("slow", 2, 1)]
        for _ in range(5):
            res = await t.get_props(keys)
            assert [pv.value for pv in res] == [7, 7, 7, 7, 7]

        slow_dev = t._devs["slow"]
        assert slow_dev.rtt_ms_ewma is not None and slow_dev.rtt_ms_ewma >= 150.0
        for i in range(4):
            d = t._devs[f"fast{i}"]
            assert d.rtt_ms_ewma is not None and d.rtt_ms_ewma < 50.0
        # Median of [fast, fast, fast, fast, >200ms] stays well below the slow outlier.
        assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 50.0

        # Taking the slow device offline updates aggregate RTT cleanly.
        t._mark(slow_dev, False, "down")
        t._mark(slow_dev, False, "down")
        assert slow_dev.online is False
        assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 50.0
    finally:
        await t.stop()
        for f in fast_fakes:
            f.close()
        slow_fake.close()


async def test_single_device_ewma_matches_dev_rtt() -> None:
    bus = EventBus()
    fake = await FakeDevice.create()
    fake.props = {(2, 1): 11}
    t = await make(bus, info(fake), timeout=0.5)
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        assert t.health.rtt_ms_ewma is not None
        assert t.health.rtt_ms_ewma == pytest.approx(t._devs[DID].rtt_ms_ewma)
    finally:
        await t.stop()
        fake.close()


async def test_adaptive_fast_timeout_and_retry_recovery() -> None:
    bus = EventBus()
    fake = await FakeDevice.create()
    fake.props = {(2, 1): 10}
    t = MiioLanTransport(
        bus,
        [info(fake)],
        bind_host="127.0.0.1",
        timeout=1.0,
        retry_delay=0.1,
        retries=2,
        subscribe=False,
    )
    await t.start()
    try:
        # Warm up rpc_ok >= 2 and establish low per-device RTT.
        for _ in range(2):
            await t.get_props([PropKey(DID, 2, 1)])
        assert t._devs[DID].rpc_ok >= 2

        fake.drop_next = 1
        t0 = time.monotonic()
        res = await t.get_props([PropKey(DID, 2, 1)])
        elapsed = time.monotonic() - t0
        assert res[0].value == 10
        # Adaptive 0.25s timeout + 0.03s retry delay instead of 1.0s + 0.1s.
        assert elapsed < 0.65
    finally:
        await t.stop()
        fake.close()


async def test_ping_measures_probe_rtt_and_refreshes_stamp() -> None:
    bus = EventBus()
    fake = await FakeDevice.create()
    fake.props = {(2, 1): 1}
    t = await make(bus, info(fake), timeout=0.2)
    try:
        dev = t._devs[DID]
        assert dev.last_hello is None
        rtt_ms = await t.ping(DID)
        assert isinstance(rtt_ms, float) and rtt_ms >= 0.0
        assert dev.last_hello is not None
        assert t.health.rtt_ms_ewma is not None

        rtt_default = await t.ping()
        assert isinstance(rtt_default, float) and rtt_default >= 0.0
        assert fake.hellos == 2

        with pytest.raises(NotSupported):
            await t.ping("missing-did")

        fake.silent = True
        with pytest.raises(TransportError):
            await t.ping(DID)
    finally:
        await t.stop()
        fake.close()


def test_stack_adapter_miio_lan_max_inflight_default_and_override() -> None:
    opts = to_stack_options({})
    assert opts["transports"]["miio_lan"]["options"]["max_inflight"] == 2

    custom = to_stack_options({
        "transports": {"miio_lan": {"enabled": True, "options": {"max_inflight": 1}}}
    })
    assert custom["transports"]["miio_lan"]["options"]["max_inflight"] == 1


class _DtimFakeDevice(FakeDevice):
    def __init__(self, *, probe_delays: list[float], **kw) -> None:
        super().__init__(**kw)
        self._probe_delays = list(probe_delays)

    def datagram_received(self, data: bytes, addr) -> None:
        if PU.is_probe(data):
            self.hellos += 1
            delay = self._probe_delays.pop(0) if self._probe_delays else 0.0
            pkt = PU.build_probe_reply(self.hdr_did, self.stamp)
            if delay > 0:
                asyncio.get_running_loop().call_later(delay, self.udp.sendto, pkt, addr)
            else:
                self.udp.sendto(pkt, addr)
            return
        super().datagram_received(data, addr)


async def test_psm_awake_followup_probe_in_ping_and_keepalive() -> None:
    bus = EventBus()
    # Cold DTIM wake ~80ms, then immediate awake reply ~1ms
    dtim_dev = await _DtimFakeDevice.create(probe_delays=[0.08, 0.0], did=0x3001)
    # Genuinely slow link ~80ms on every probe
    slow_dev = await _DtimFakeDevice.create(probe_delays=[0.08, 0.08], did=0x3002)
    t = await make(bus, info(dtim_dev, did="dtim"), info(slow_dev, did="slow"), timeout=0.5, subscribe=False)
    try:
        ms_dtim = await t.ping("dtim")
        assert ms_dtim < 40.0
        assert dtim_dev.hellos == 2
        assert t._devs["dtim"].rtt_ms_ewma is not None and t._devs["dtim"].rtt_ms_ewma < 40.0

        ms_slow = await t.ping("slow")
        assert ms_slow >= 65.0
        assert slow_dev.hellos == 2
        assert t._devs["slow"].rtt_ms_ewma is not None and t._devs["slow"].rtt_ms_ewma >= 65.0
    finally:
        await t.stop()
        dtim_dev.close()
        slow_dev.close()

    # Also verify keepalive initial wake probe triggers immediate awake follow-up (< 40ms).
    bus2 = EventBus()
    ka_dev = await _DtimFakeDevice.create(probe_delays=[0.08, 0.0], did=0x3003)
    t2 = await make(bus2, info(ka_dev, did="ka"), timeout=0.5, subscribe=True)
    try:
        dev = t2._devs["ka"]
        await _wait_until(lambda: dev.rtt_ms_ewma is not None and ka_dev.hellos >= 2, timeout=2.0)
        assert dev.rtt_ms_ewma < 40.0
        assert t2.health.rtt_ms_ewma is not None and t2.health.rtt_ms_ewma < 40.0
    finally:
        await t2.stop()
        ka_dev.close()


async def test_slow_uart_rpc_isolated_from_subscribe_link_rtt() -> None:
    bus = EventBus()
    fake = await _SubFakeDevice.create()
    fake.props = {(2, 1): 88}
    fake.delay = 0.22
    t = await make(bus, info(fake), timeout=1.0, retries=1, retry_delay=0.01, subscribe=True)
    try:
        dev = t._devs[DID]
        await _wait_until(lambda: dev.rtt_ms_ewma is not None, timeout=2.0)
        assert dev.rtt_ms_ewma < 40.0

        for _ in range(3):
            res = await t.get_props([PropKey(DID, 2, 1)])
            assert res[0].value == 88

        assert dev.rpc_rtt_ms_ewma is not None and dev.rpc_rtt_ms_ewma >= 150.0
        assert dev.rtt_ms_ewma < 40.0
        assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 40.0
        assert t.health.errors == 0
    finally:
        await t.stop()
        fake.close()


async def test_transient_miio_sub_timeout_retries_without_permanent_lockout() -> None:
    class _SubDropFake(_SubFakeDevice):
        def __init__(self, **kw) -> None:
            super().__init__(**kw)
            self.sub_drops = 1
            self.sub_calls = 0

        def datagram_received(self, data: bytes, addr) -> None:
            if PU.is_probe(data):
                self.hellos += 1
                pkt = PU.build_probe_reply(
                    self.hdr_did,
                    self.stamp,
                    PU.SubStatus(update_ts=0, state=0, wildcard=True),
                )
                self.udp.sendto(pkt, addr)
                return
            super().datagram_received(data, addr)

        def handle(self, method: str, params):
            if method == PU.M_SUB:
                self.sub_calls += 1
                if self.sub_drops > 0:
                    self.sub_drops -= 1
                    self.drop_next = 0
                return {"result": {"code": 0}}
            return super().handle(method, params)

    bus = EventBus()
    fake = await _SubDropFake.create()
    # Intercept at datagram_received for miIO.sub so reply is genuinely dropped
    orig_dg = fake.datagram_received

    def _dg(data: bytes, addr):
        if not PU.is_probe(data) and fake.sub_drops > 0:
            try:
                _did, _st, plain = fake.codec.unpack(data)
                req = json.loads(plain)
                if req.get("method") == PU.M_SUB:
                    fake.sub_drops -= 1
                    fake.sub_calls += 1
                    return
            except Exception:
                pass
        orig_dg(data, addr)

    fake.datagram_received = _dg
    t = await make(bus, info(fake), timeout=0.05, retries=0, subscribe=True)
    try:
        dev = t._devs[DID]
        if dev.ka_task is not None:
            dev.ka_task.cancel()
            dev.ka_task = None
        await asyncio.sleep(0.08)
        dev.sub_busy = False
        dev.sub_unsupported = False
        dev.sub_retry_after = 0.0
        fake.sub_drops = 1

        # Trigger probe reply -> _subscribe times out cleanly -> cooldown set, NOT sub_unsupported
        t._on_probe_reply(
            dev,
            PU.build_probe_reply(fake.hdr_did, fake.stamp, PU.SubStatus(update_ts=0, state=0, wildcard=True)),
            type("R", (), {"did": fake.hdr_did, "stamp": fake.stamp})(),
        )
        await _wait_until(lambda: not dev.sub_busy and fake.sub_calls >= 1, timeout=1.0)
        assert dev.subscribed is False
        assert dev.sub_unsupported is False
        assert dev.sub_retry_after > 0.0

        # Once cooldown elapses, next probe retries and succeeds
        dev.sub_retry_after = 0.0
        t._on_probe_reply(
            dev,
            PU.build_probe_reply(fake.hdr_did, fake.stamp, PU.SubStatus(update_ts=0, state=0, wildcard=True)),
            type("R", (), {"did": fake.hdr_did, "stamp": fake.stamp})(),
        )
        await _wait_until(lambda: dev.subscribed is True, timeout=1.0)
        assert dev.sub_retry_after == 0.0
    finally:
        await t.stop()
        fake.close()


async def test_haier_9s_keepalive_and_seamless_transient_drop() -> None:
    assert HaierUssSession("127.0.0.1", "04E229A94F38", HAIER_TEST_KEY).keepalive_s == 9.0
    server, port, stats, _push_temp, drop_active = await _start_persistent_uss_server()
    bus = EventBus()
    avail_events: list = []
    bus.subscribe(AVAILABILITY, avail_events.append)

    did = "haier:04E229A94F38"
    cfg = HaierLanConfig(
        host="127.0.0.1",
        port=port,
        mac="04E229A94F38",
        key=HAIER_TEST_KEY,
        protocol="uss",
        timeout=0.6,
    )
    tr = HaierLanTransport(bus, [cfg])
    assert tr._keepalive_s == 9.0
    try:
        await tr.start()
        await _wait_until(lambda: tr.has_push(did), timeout=2.0)
        avail_events.clear()

        # Routine peer TCP close reconnects without incrementing health.errors or going offline.
        await drop_active()
        await _wait_until(lambda: stats["connections"] >= 2 and tr.has_push(did), timeout=2.5)
        assert tr.health.errors == 0
        assert tr.health.last_error == ""
        assert all(ev[1] for ev in avail_events)

        # Genuine outage after stopping server reports error and marks offline.
        server.close()
        await drop_active()
        await _wait_until(lambda: tr.health.errors >= 1, timeout=3.0)
        assert any(not ev[1] for ev in avail_events)
    finally:
        await tr.stop()
        server.close()
        await server.wait_closed()


async def test_slow_uart_device_adapts_past_250ms_and_keeps_late_reply() -> None:
    """Slow 9600-baud UART devices (>250ms) must adapt Attempt 0 timeout instead of retrying every poll."""
    bus = EventBus()
    fake = await FakeDevice.create()
    fake.props = {(2, 1): 55}
    fake.delay = 0.36
    t = await make(bus, info(fake), timeout=1.0, retries=2, retry_delay=0.05)
    try:
        for _ in range(2):
            res = await t.get_props([PropKey(DID, 2, 1)])
            assert res[0].value == 55

        dev = t._devs[DID]
        assert dev.rpc_ok >= 2 and dev.rpc_rtt_ms_ewma is not None and dev.rpc_rtt_ms_ewma >= 300.0
        reqs_before = len(fake.requests)
        t0 = time.monotonic()
        res2 = await t.get_props([PropKey(DID, 2, 1)])
        elapsed = time.monotonic() - t0
        assert res2[0].value == 55
        assert len(fake.requests) == reqs_before + 1
        assert elapsed < 0.65
    finally:
        await t.stop()
        fake.close()


async def test_late_attempt0_reply_resolves_shared_retry_future() -> None:
    """Keeping Attempt 0's mid in _pending lets a slightly late reply resolve the shared future immediately."""
    class _LateAttempt0Fake(FakeDevice):
        def handle(self, method: str, params):
            if len(self.requests) == 2:
                self.delay = 0.22
            elif len(self.requests) >= 3:
                self.delay = 2.0  # blackhole retry so only Attempt 0's late reply can win
            return super().handle(method, params)

    bus = EventBus()
    fake = await _LateAttempt0Fake.create()
    fake.props = {(2, 1): 77}
    t = await make(bus, info(fake), timeout=1.0, retries=2, retry_delay=0.05)
    try:
        # Warm up hello + rpc_ok >= 2 with 0ms delay so Attempt 0 uses 0.15s adaptive timeout.
        await t.get_props([PropKey(DID, 2, 1)])
        dev = t._devs[DID]
        dev.rpc_ok = 2
        dev.rpc_rtt_ms_ewma = 50.0
        t0 = time.monotonic()
        res = await t.get_props([PropKey(DID, 2, 1)])
        elapsed = time.monotonic() - t0
        assert res[0].value == 77
        assert len(fake.requests) == 3
        assert elapsed < 0.35
    finally:
        await t.stop()
        fake.close()


async def test_router_records_pop_op_rtt_ms_for_slow_uart_with_subscribe() -> None:
    """Router reads record LAN keepalive RTT (<40ms) via pop_op_rtt_ms even with slow 0.36s UART replies."""
    from unihome.router import RouterConfig, TransportRouter

    bus = EventBus()
    fake = await _SubFakeDevice.create()
    fake.props = {(2, 1): 91}
    fake.delay = 0.36
    t = await make(bus, info(fake), timeout=1.0, retries=2, subscribe=True)
    router = TransportRouter([t], bus, config=RouterConfig())
    router.add_transport(t)
    try:
        dev = t._devs[DID]
        await _wait_until(lambda: dev.rtt_ms_ewma is not None, timeout=2.0)
        res = await router.get_props([PropKey(DID, 2, 1)])
        assert res[0].value == 91
        ex = router.explain(DID)
        p50 = ex["ops"]["read"]["paths"][0]["p50_ms"]
        assert p50 is not None and p50 < 40.0
    finally:
        await t.stop()
        fake.close()


async def test_router_child_write_propagates_parent_pop_op_rtt_ms() -> None:
    """Child writes record pure LAN keepalive RTT (<40ms) even when gateway UART reply takes 0.36s."""
    from unihome.core.types import DeviceInfo, PropValue
    from unihome.router import RouterConfig, TransportRouter

    class _ChildWriteFake(_SubFakeDevice):
        def handle(self, method: str, params):
            if method == "set_properties" and isinstance(params, list):
                return {"result": [{"did": p.get("did", ""), "siid": p["siid"], "piid": p["piid"], "code": 0}
                                   for p in params]}
            return super().handle(method, params)

    bus = EventBus()
    fake = await _ChildWriteFake.create()
    fake.delay = 0.36
    t = await make(bus, info(fake), timeout=1.0, retries=2, subscribe=True)
    child_info = DeviceInfo(
        did="vrf_child_1",
        model="sochuang.aircondition.v1",
        name="Child AC",
        parent_did=DID,
        protocol="subdevice",
    )
    assert t.add_subdevice(child_info) is True
    router = TransportRouter([t], bus, config=RouterConfig())
    router.add_transport(t)
    try:
        dev = t._devs[DID]
        await _wait_until(lambda: dev.rtt_ms_ewma is not None, timeout=2.0)
        res = await router.set_props([PropValue(PropKey("vrf_child_1", 2, 1), 1)])
        assert res[0].code == 0
        ex = router.explain("vrf_child_1")
        p50 = ex["ops"]["write"]["paths"][0]["p50_ms"]
        assert p50 is not None and p50 < 40.0
    finally:
        await t.stop()
        fake.close()


async def test_vrf_child_ac_latency_seed_purge_and_push_tracking() -> None:
    """Reject stale >=200ms local seeds, classify pid=17 VRF children, and keep child has_push False."""
    from homeassistant.core import HomeAssistant
    from custom_components.unihome.core import latency_store
    from unihome.core.types import DeviceInfo
    from unihome.transports.cloud.api import parse_device
    from unihome.stack import _miio_lan_subdevices

    hass = HomeAssistant()

    # 1. pid=17 without BLE Mesh prefix/URN under a VRF gateway is classified as subdevice, not mesh.
    gw = parse_device({
        "did": "900001", "model": "vrf.gw.v1", "name": "VRF Gateway",
        "localip": "127.0.0.1", "token": "00" * 16, "pid": "0",
    })
    child = parse_device({
        "did": "vrf_sub_1", "model": "vrf.ac.v1", "name": "卧室空调",
        "parent_id": "900001", "pid": "17",
    })
    assert gw is not None and child is not None
    assert child.protocol == "subdevice"
    assert [s.did for s in _miio_lan_subdevices([gw, child], [gw])] == ["vrf_sub_1"]

    # 2. Stale >=200ms local seeds from v0.2.0 are purged on load, while healthy <200ms seeds stay.
    hass.data.setdefault("_stores", {})[latency_store.STORE_KEY] = {
        "seeds": {
            "vrf_sub_1": {"miio_lan": 495.2, "central_mips": 488.0, "cloud_http": 420.0},
            "900001": {"miio_lan": 18.5},
        }
    }
    captured: list[dict] = []
    loaded = await latency_store.async_load_seeds(
        hass,
        type("_Router", (), {"seed_latencies": staticmethod(lambda s: captured.append(s) or len(s))})(),
    )
    assert loaded == 2
    assert captured == [{
        "vrf_sub_1": {"cloud_http": 420.0},
        "900001": {"miio_lan": 18.5},
    }]

    # 3. MiioLan child has_push stays False until an uplink actually arrives for that child DID.
    class _SubOkFake(_SubFakeDevice):
        def datagram_received(self, data: bytes, addr) -> None:
            if PU.is_probe(data):
                self.hellos += 1
                self.udp.sendto(
                    PU.build_probe_reply(
                        self.hdr_did,
                        self.stamp,
                        PU.SubStatus(update_ts=0, state=0, wildcard=True),
                    ),
                    addr,
                )
                return
            super().datagram_received(data, addr)

        def handle(self, method: str, params):
            if method == PU.M_SUB:
                return {"result": {"code": 0}}
            return super().handle(method, params)

    bus = EventBus()
    fake = await _SubOkFake.create()
    t = await make(bus, info(fake), timeout=1.0, retries=2, subscribe=True)
    child_dev = DeviceInfo(
        did="vrf_sub_1", model="vrf.ac.v1", name="卧室空调",
        parent_did=DID, protocol="subdevice",
    )
    assert t.add_subdevice(child_dev) is True
    try:
        dev = t._devs[DID]
        await _wait_until(lambda: dev.subscribed, timeout=2.0)
        assert t.has_push(DID) is True
        assert t.has_push("vrf_sub_1") is False
        t._on_uplink(dev, 42, {
            "method": "properties_changed",
            "params": [{"did": "vrf_sub_1", "siid": 2, "piid": 1, "value": True}],
        })
        assert t.has_push("vrf_sub_1") is True
    finally:
        await t.stop()
        fake.close()


async def test_central_mips_subdevice_isolates_rs485_proxy_latency() -> None:
    """central_mips caps child-AC proxy wait by link ping RTT while preserving standalone ops."""
    from unihome.core.types import DeviceInfo, PropKey
    from unihome.transports.central_mips import protocol as CP
    from unihome.transports.central_mips.transport import CentralMipsTransport

    class _FakeMqtt:
        connected = True

        def __init__(self, tr: CentralMipsTransport) -> None:
            self.tr = tr
            self.subs: list = []

        async def subscribe(self, filters):
            self.subs.extend(filters)

        async def unsubscribe(self, filters):
            return None

        async def publish(self, topic, payload, qos=1):
            fr = CP.unpack_frame(payload)
            msg = json.loads(fr.payload)
            did = msg["did"]

            async def _reply() -> None:
                await asyncio.sleep(0.18 if did == "vrf_child_slow" else 0.025)
                rep = json.dumps({
                    "result": {"did": did, "siid": 2, "piid": 1, "code": 0, "value": True}
                })
                self.tr._on_message(fr.ret_topic, CP.pack_frame(fr.mid, rep, sender=None))

            asyncio.get_running_loop().create_task(_reply())

    bus = EventBus()
    tr = CentralMipsTransport(bus, {"host": "127.0.0.1", "port": 18883, "client_id": "cid"})
    fake_mqtt = _FakeMqtt(tr)
    tr._mqtt = fake_mqtt
    tr.state = "connected"
    tr._devices = {
        "vrf_child_slow": DeviceInfo(did="vrf_child_slow", model="vrf.ac.v1", parent_did="gw1"),
        "standalone_1": DeviceInfo(did="standalone_1", model="light.v1"),
    }
    tr._on_ping_rtt(12.0)
    await tr.get_props([PropKey("vrf_child_slow", 2, 1), PropKey("standalone_1", 2, 1)])
    child_rtt = tr.pop_op_rtt_ms("vrf_child_slow")
    plain_rtt = tr.pop_op_rtt_ms("standalone_1")
    assert child_rtt == pytest.approx(12.0)
    assert plain_rtt is not None and plain_rtt >= 20.0
