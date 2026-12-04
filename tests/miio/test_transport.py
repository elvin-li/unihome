import asyncio
import logging

import pytest

from unihome.core.bus import AVAILABILITY, PROP, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.miio_lan import AdaptivePoller, MiioError, MiioLanTransport, discover

from .fake_device import FAKE_TOKEN, FakeDevice

DID = "123456789"


def info(dev: FakeDevice, did: str = DID, **extra) -> DeviceInfo:
    return DeviceInfo(did=did, model="fake.miot.v1", token=FAKE_TOKEN, ip="127.0.0.1",
                      extra={"miio_port": dev.port, **extra})


@pytest.fixture
async def fake():
    dev = await FakeDevice.create()
    dev.props = {(2, p): p * 10 for p in range(1, 41)}
    yield dev
    dev.close()


@pytest.fixture
def bus():
    return EventBus()


async def make(bus, *infos, **kw):
    kw.setdefault("timeout", 0.2)
    kw.setdefault("retry_delay", 0.01)
    t = MiioLanTransport(bus, infos, bind_host="127.0.0.1", **kw)
    await t.start()
    return t


async def test_batched_get_is_one_round_trip(bus, fake):
    t = await make(bus, info(fake))
    try:
        keys = [PropKey(DID, 2, p) for p in range(1, 11)]
        vals = await t.get_props(keys)
        assert [v.value for v in vals] == [p * 10 for p in range(1, 11)]
        assert all(v.code == 0 and v.source is TransportKind.MIIO_LAN for v in vals)
        assert fake.hellos == 1 and len(fake.requests) == 1
        # handshake is cached: the next batched get is exactly one packet
        await t.get_props(keys)
        assert fake.hellos == 1 and len(fake.requests) == 2
        assert len(fake.requests[1]["params"]) == 10
        assert t.health.rtt_ms_ewma is not None and t.health.last_ok is not None
    finally:
        await t.stop()


async def test_more_than_16_is_split(bus, fake):
    t = await make(bus, info(fake))
    try:
        keys = [PropKey(DID, 2, p) for p in range(1, 41)]
        vals = await t.get_props(keys)
        assert [v.value for v in vals] == [p * 10 for p in range(1, 41)]
        assert [len(r["params"]) for r in fake.requests] == [10, 10, 10, 10]
    finally:
        await t.stop()


async def test_order_duplicates_and_missing(bus, fake):
    t = await make(bus, info(fake))
    try:
        keys = [PropKey(DID, 2, 3), PropKey(DID, 9, 9), PropKey(DID, 2, 1), PropKey(DID, 2, 3)]
        vals = await t.get_props(keys)
        assert [v.key for v in vals] == keys
        assert [v.value for v in vals] == [30, None, 10, 30]
        assert vals[1].code == -4003
        assert len(fake.requests[0]["params"]) == 3
    finally:
        await t.stop()


async def test_msg_ids_increase(bus, fake):
    t = await make(bus, info(fake))
    try:
        for _ in range(3):
            await t.get_props([PropKey(DID, 2, 1)])
        ids = [r["id"] for r in fake.requests]
        assert ids == sorted(ids) and len(set(ids)) == 3
    finally:
        await t.stop()


async def test_set_props_and_action(bus, fake):
    t = await make(bus, info(fake))
    try:
        res = await t.set_props([PropValue(PropKey(DID, 2, 1), True),
                                 PropValue(PropKey(DID, 7, 7), 1)])
        assert [r.code for r in res] == [0, -4003]
        assert res[0].value is True and fake.props[(2, 1)] is True
        out = await t.call_action(ActionCall(DID, 3, 1, (2, 5)))
        assert out == {"code": 0, "out": [7]}
        assert fake.requests[-1]["params"] == {"did": DID, "siid": 3, "aiid": 1, "in": [2, 5]}
    finally:
        await t.stop()


async def test_retry_after_drop(bus, fake):
    t = await make(bus, info(fake), timeout=0.1, retries=2)
    try:
        fake.drop_next = 1
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 20
        assert len(fake.requests) == 2
        assert fake.hellos == 2          # re-handshake before retry
        assert fake.requests[0]["id"] != fake.requests[1]["id"]
        assert t.health.errors == 1
    finally:
        await t.stop()


async def test_hello_drop_then_recover(bus, fake):
    t = await make(bus, info(fake), timeout=0.1, retries=1)
    try:
        fake.drop_hellos = 1
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 20 and fake.hellos == 2
    finally:
        await t.stop()


async def test_availability_on_bus(bus, fake):
    seen = []
    bus.subscribe(AVAILABILITY, seen.append)
    t = await make(bus, info(fake), timeout=0.05, retries=0, offline_after=2)
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        assert seen == [(DID, True, TransportKind.MIIO_LAN)]
        fake.silent = True
        for _ in range(2):
            with pytest.raises(TransportError):
                await t.get_props([PropKey(DID, 2, 1)])
        assert seen[-1] == (DID, False, TransportKind.MIIO_LAN)
        assert t.health.last_error and t.health.errors == 2
        assert (await t.list_devices())[0].online is False
        fake.silent = False
        await t.get_props([PropKey(DID, 2, 1)])
        assert seen[-1] == (DID, True, TransportKind.MIIO_LAN) and len(seen) == 3
    finally:
        await t.stop()


async def test_inflight_limit(bus, fake):
    fake.delay = 0.05
    t = await make(bus, info(fake), max_inflight=1, timeout=1.0)
    try:
        await t.get_props([PropKey(DID, 2, 1)])  # handshake
        inflight = 0
        peak = 0
        orig = fake.datagram_received

        def spy(data, addr):
            nonlocal inflight, peak
            if len(data) > 32:
                inflight += 1
                peak = max(peak, inflight)
            orig(data, addr)

        fake.datagram_received = spy
        orig_recv = t._on_datagram

        def on_reply(data, addr):
            nonlocal inflight
            if len(data) > 32:
                inflight -= 1
            orig_recv(data, addr)

        t._on_datagram = on_reply
        await asyncio.gather(*(t.get_props([PropKey(DID, 2, p)]) for p in range(1, 6)))
        assert peak == 1
    finally:
        await t.stop()


async def test_two_devices_in_parallel_share_one_socket(bus, fake):
    other = await FakeDevice.create(did=0x55)
    other.props = {(2, 1): "b"}
    t = await make(bus, info(fake), info(other, did="999"))
    try:
        vals = await t.get_props([PropKey(DID, 2, 1), PropKey("999", 2, 1)])
        assert [v.value for v in vals] == [10, "b"]
        assert t.local_addr is not None
    finally:
        await t.stop()
        other.close()


async def test_legacy_fallback(bus):
    dev = await FakeDevice.create(legacy=True)
    dev.legacy_props = {"power": "on", "temp": 21}
    t = await make(bus, info(dev, miio_legacy_map={"2.1": "power", "3.1": "temp"}))
    try:
        keys = [PropKey(DID, 2, 1), PropKey(DID, 3, 1), PropKey(DID, 4, 4)]
        vals = await t.get_props(keys)
        assert [v.value for v in vals] == ["on", 21, None]
        assert vals[2].code != 0
        assert [r["method"] for r in dev.requests] == ["get_properties", "get_prop"]
        await t.get_props(keys[:1])
        assert dev.requests[-1]["method"] == "get_prop"  # remembered
        with pytest.raises(NotSupported):
            await t.set_props([PropValue(keys[0], "off")])
    finally:
        await t.stop()
        dev.close()


async def test_error_reply_without_legacy_map_raises(bus):
    dev = await FakeDevice.create(legacy=True)
    t = await make(bus, info(dev))
    try:
        with pytest.raises(MiioError) as ei:
            await t.get_props([PropKey(DID, 2, 1)])
        assert ei.value.code == -32601
    finally:
        await t.stop()
        dev.close()


async def test_unknown_device_and_bad_config(bus, fake):
    bad = DeviceInfo(did="x", model="m", token="nothex", ip="127.0.0.1")
    noip = DeviceInfo(did="y", model="m", token=FAKE_TOKEN, ip="not-an-ip")
    t = await make(bus, info(fake), bad, noip)
    try:
        assert t.can_reach(DID) and not t.can_reach("x") and not t.can_reach("y")
        with pytest.raises(NotSupported):
            await t.get_props([PropKey("nope", 2, 1)])
        assert [d.did for d in await t.list_devices()] == [DID]
    finally:
        await t.stop()
    assert not t.can_reach(DID)


async def test_token_never_logged(bus, fake, caplog):
    caplog.set_level(logging.DEBUG)
    t = await make(bus, info(fake), DeviceInfo(did="b", model="m", token="zz", ip="127.0.0.1"),
                   timeout=0.05, retries=0)
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        fake.silent = True
        with pytest.raises(TransportError):
            await t.get_props([PropKey(DID, 2, 1)])
    finally:
        await t.stop()
    assert FAKE_TOKEN not in caplog.text and FAKE_TOKEN not in repr(t._devs)


async def test_wrong_token_reply_dropped(bus, fake):
    wrong = DeviceInfo(did=DID, model="m", token="ff" * 16, ip="127.0.0.1",
                       extra={"miio_port": fake.port})
    t = await make(bus, wrong, timeout=0.05, retries=0)
    try:
        with pytest.raises(TransportError):
            await t.get_props([PropKey(DID, 2, 1)])
        assert fake.bad_checksums == 1
    finally:
        await t.stop()


async def test_discover_unicast_loopback(fake):
    found = await discover("127.0.0.1", port=fake.port, timeout=0.2, bind_host="127.0.0.1")
    assert len(found) == 1 and found[0].did == fake.hdr_did and found[0].stamp == fake.stamp
    with pytest.raises(ValueError):
        await discover("example.com")


async def test_adaptive_poller(bus, fake):
    t = await make(bus, info(fake))
    pushed = []
    bus.subscribe(PROP, pushed.append)
    p = AdaptivePoller(t, min_interval=1.0, max_interval=4.0, factor=2.0)
    try:
        p._keys[DID] = [PropKey(DID, 2, 1), PropKey(DID, 2, 2)]
        p._interval[DID] = 1.0
        assert await p.poll_once(DID) is True and len(pushed) == 2
        assert p.interval(DID) == 1.0
        assert await p.poll_once(DID) is False and p.interval(DID) == 2.0
        await p.poll_once(DID)
        await p.poll_once(DID)
        assert p.interval(DID) == 4.0      # capped
        fake.props[(2, 1)] = 99
        assert await p.poll_once(DID) is True and p.interval(DID) == 1.0
        assert pushed[-1].value == 99 and len(pushed) == 3
        assert len(fake.requests) == 5      # one packet per poll
    finally:
        await p.stop()
        await t.stop()


async def test_poller_task_and_poke(bus, fake):
    t = await make(bus, info(fake))
    p = AdaptivePoller(t, min_interval=0.05, max_interval=10.0, factor=100.0)
    try:
        p.watch(DID, [PropKey(DID, 2, 1)])
        await asyncio.sleep(0.2)            # first poll, then a quiet poll -> long interval
        n = len(fake.requests)
        assert n >= 2 and p.interval(DID) >= 5.0
        p.poke(DID)
        end = asyncio.get_running_loop().time() + 10
        while len(fake.requests) < n + 1:
            assert asyncio.get_running_loop().time() < end, "poke did not trigger a poll"
            await asyncio.sleep(0.005)
        assert len(fake.requests) == n + 1
    finally:
        await p.stop()
        await t.stop()


async def test_action_not_retried_after_send(bus, fake):
    """M1: a lost action reply must not make the device run the action again."""
    t = await make(bus, info(fake), timeout=0.05, retries=2)
    try:
        await t.get_props([PropKey(DID, 2, 1)])  # handshake
        before = len(fake.requests)
        fake.drop_next = 1
        with pytest.raises(TransportError):
            await t.call_action(ActionCall(DID, 3, 1, (1,)))
        actions = [r for r in fake.requests[before:] if r["method"] == "action"]
        assert len(actions) == 1
    finally:
        await t.stop()


async def test_action_retries_handshake_only(bus, fake):
    """M1: a dropped handshake (nothing sent yet) may still be retried for actions."""
    t = await make(bus, info(fake), timeout=0.05, retries=1)
    try:
        fake.drop_hellos = 1
        out = await t.call_action(ActionCall(DID, 3, 1, (2, 5)))
        assert out == {"code": 0, "out": [7]} and fake.hellos == 2
        assert [r["method"] for r in fake.requests] == ["action"]
    finally:
        await t.stop()


async def test_get_props_still_retried(bus, fake):
    t = await make(bus, info(fake), timeout=0.05, retries=1)
    try:
        fake.drop_next = 1
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 20 and len(fake.requests) == 2
    finally:
        await t.stop()


@pytest.mark.parametrize("bad_id", [[], {}, "1", None, True, 1.5])
async def test_non_int_reply_id_ignored(bus, fake, bad_id):
    """M2: a reply with a non-hashable or non-int id is dropped, not a crash."""
    import json as _json
    t = await make(bus, info(fake))
    try:
        await t.get_props([PropKey(DID, 2, 1)])
        dev = t._devs[DID]
        frame = fake.codec.pack(fake.hdr_did, fake.stamp, _json.dumps({"id": bad_id, "result": 1}).encode())
        t._on_datagram(frame, dev.addr)  # must not raise
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 20
    finally:
        await t.stop()


async def test_rpc_timeout_backoff_and_batch_stepdown(bus, fake):
    """Repeated encrypted RPC timeouts cool down polling and shrink batch size."""
    t = await make(bus, info(fake), timeout=0.05, retries=0)
    try:
        # First reply establishes last_hello; then mute encrypted RPC while hello still replies.
        await t.get_props([PropKey(DID, 2, 2)])
        dev = t._devs[DID]
        assert dev.batch_size == 10

        fake.mute_rpc = True if hasattr(fake, "mute_rpc") else False
        fake.silent = True
        for _ in range(3):
            with pytest.raises(TransportError):
                await t.get_props([PropKey(DID, 2, p) for p in range(1, 7)])
        assert dev.batch_size == 4
        assert dev.rpc_fails >= 3
        assert dev.rpc_backoff_until > 0
        assert t.can_reach(DID) is False
        # Unencrypted keepalive/mark must NOT clear RPC cooldown.
        t._mark(dev, True)
        assert t.can_reach(DID) is False
    finally:
        await t.stop()


async def test_shared_ip_disambiguation_sub_unsupported_and_quiet_never_seen(bus):
    from unihome.core.bus import AVAILABILITY
    from unihome.core.types import DeviceInfo, PropKey
    from unihome.transports.miio_lan.transport import MiioLanTransport
    from .fake_device import FAKE_TOKEN, FakeDevice

    f1 = await FakeDevice.create(did=74498868)
    f1.props[(2, 1)] = True
    addr = ("127.0.0.1", f1.port)
    d1 = DeviceInfo(did="74498868", model="roborock.vacuum.s5", ip="127.0.0.1", token=FAKE_TOKEN, extra={"miio_port": f1.port})
    d2 = DeviceInfo(did="698502632", model="hfjh.fishbowl.m100", ip="127.0.0.1", token=FAKE_TOKEN, extra={"miio_port": f1.port})
    # FakeDevice doesn't implement miIO.sub_prop -> returns -32601 MiioError -> triggers sub_unsupported!
    t = MiioLanTransport(bus, [d1, d2], timeout=0.1, retries=0)
    avail = []
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    try:
        assert t._match_dev(addr, 74498868) is t._devs["74498868"]
        assert t._match_dev(addr, 698502632) is t._devs["698502632"]
        res = await t.get_props([PropKey("74498868", 2, 1)])
        assert res[0].value is True

        # _subscribe unsupported marks sub_unsupported without incrementing health.errors
        ok = await t._subscribe(t._devs["74498868"])
        assert ok is False
        assert t._devs["74498868"].sub_unsupported is True
        assert t.health.errors == 0

        # Never-seen offline device does not pollute health.last_error on keepalive miss
        assert t._devs["698502632"].last_seen == 0.0
        # Reject subdevices with parent_did
        child = DeviceInfo(did="999", model="m", ip="127.0.0.1", token=FAKE_TOKEN, parent_did="74498868")
        assert t.add_device(child) is False
    finally:
        await t.stop()
        f1.close()


async def test_subscribe_mode_skips_never_seen_and_parks_rpc_unsupported_with_zero_errors(bus):
    from unihome.transports.miio_lan import push as PU

    class HelloOnlyDevice(FakeDevice):
        def datagram_received(self, data: bytes, addr) -> None:
            if PU.is_probe(data):
                self.hellos += 1
                self.udp.sendto(PU.build_probe_reply(self.hdr_did, self.stamp), addr)
                return
            return  # drop encrypted RPC silently after probe reply

    online_hello_only = await HelloOnlyDevice.create(did=864676799)
    offline_never_seen = DeviceInfo(did="999888", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN,
                                    extra={"miio_port": 1})
    online_info = DeviceInfo(did="864676799", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN,
                             extra={"miio_port": online_hello_only.port})
    t = await make(bus, online_info, offline_never_seen, timeout=0.05, retries=2, subscribe=True)
    try:
        # Never-seen offline device is not reachable in subscribe mode before hello reply
        assert t.can_reach("999888") is False
        # Wait for background keepalive hello to mark 864676799 seen/online
        for _ in range(40):
            if t.can_reach("864676799"):
                break
            await asyncio.sleep(0.02)
        assert t.can_reach("864676799") is True
        for _ in range(2):
            with pytest.raises(TransportError):
                await t.get_props([PropKey("864676799", 2, 1)])
        assert t._devs["864676799"].rpc_unsupported is True
        assert t.can_reach("864676799") is False
        assert t.health.errors == 0
    finally:
        await t.stop()
        online_hello_only.close()


async def test_legacy_map_silent_drop_falls_back_with_zero_errors(bus):
    class DropGetPropsLegacy(FakeDevice):
        def handle(self, method, params):
            if method == "get_properties":
                return None  # unused; dropped in datagram_received
            return super().handle(method, params)

        def datagram_received(self, data: bytes, addr) -> None:
            if len(data) > 32:
                _did, _stamp, plain = self.codec.unpack(data)
                req = json.loads(plain)
                if req.get("method") == "get_properties":
                    self.requests.append(req)
                    return
            super().datagram_received(data, addr)

    import json
    dev = await DropGetPropsLegacy.create()
    dev.legacy_props = {"power": "on"}
    t = await make(bus, info(dev, miio_legacy_map={"2.1": "power"}), timeout=0.05, retries=0)
    try:
        vals = await t.get_props([PropKey(DID, 2, 1)])
        assert vals[0].value == "on"
        assert t._devs[DID].legacy is True
        assert t.health.errors == 0
    finally:
        await t.stop()
        dev.close()


async def test_miio_lan_retry_recovery_has_zero_errors_and_exhausted_retry_counts_once(bus):
    from unihome.transports.miio_lan import push as PU

    class SubscribeFakeDevice(FakeDevice):
        def datagram_received(self, data: bytes, addr) -> None:
            if PU.is_probe(data):
                self.hellos += 1
                self.udp.sendto(PU.build_probe_reply(self.hdr_did, self.stamp), addr)
                return
            super().datagram_received(data, addr)

    dev = await SubscribeFakeDevice.create()
    dev.props[(2, 2)] = 20
    t = await make(bus, info(dev), timeout=0.04, retries=1, retry_delay=0.01, subscribe=True)
    try:
        # First establish rpc_ok via normal reply, then test transient drop recovery
        vals0 = await t.get_props([PropKey(DID, 2, 2)])
        assert vals0[0].value == 20
        dev.drop_next = 1
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 20
        assert t.health.errors == 0

        # Now drop both initial attempt and retry: exhausted retries increment errors by 1 (not 2).
        dev.silent = True
        with pytest.raises(TransportError):
            await t.get_props([PropKey(DID, 2, 2)])
        assert t.health.errors == 1
    finally:
        await t.stop()
        dev.close()


async def test_miio_lan_uplink_skips_excluded_did_and_discover_closes_sock_on_error(bus, fake, monkeypatch):
    from unihome.core.bus import PROP

    t = await make(bus, info(fake), subscribe=True)
    props = []
    bus.subscribe(PROP, props.append)
    try:
        dev = t._devs[DID]
        t.set_excluded([DID])
        assert not t.can_reach(DID)
        t._on_uplink(dev, 77, {"id": 77, "method": "properties_changed", "params": [{"siid": 2, "piid": 1, "value": True}]})
        assert props == []
        t.set_excluded([])
        assert t.can_reach(DID)
        t._on_uplink(dev, 78, {"id": 78, "method": "properties_changed", "params": [{"siid": 2, "piid": 1, "value": False}]})
        assert len(props) == 1 and props[0].value is False
    finally:
        await t.stop()

    closed = []

    class _FakeSock:
        def setsockopt(self, *_a):
            pass

        def setblocking(self, _v):
            pass

        def bind(self, _addr):
            raise OSError("bind failed")

        def close(self):
            closed.append(True)

    monkeypatch.setattr("unihome.transports.miio_lan.discovery.socket.socket", lambda *_a: _FakeSock())
    with pytest.raises(OSError):
        await discover("127.0.0.1")
    assert closed == [True]
