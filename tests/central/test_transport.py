import asyncio
import logging

import pytest

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.central_mips import (
    CentralMipsConfig,
    CentralMipsTransport,
    CertSlot,
    StaticCertProvider,
)
from unihome.transports.central_mips.transport import CODE_TIMEOUT
from unihome.transports.central_mips import mdns
from tests.helpers import wait_until

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub, Pki

FAST = {"request_timeout": 0.5, "connect_timeout": 2.0, "reconnect_min": 0.05,
        "reconnect_max": 0.2, "keepalive": 0, "rediscover_interval": 0.1}


@pytest.fixture(scope="module")
def pki():
    return Pki()


@pytest.fixture
async def hub(pki):
    h = FakeHub(pki.server_context())
    await h.start()
    yield h
    await h.stop()


def browser_for(hub):
    return FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])


@pytest.fixture
async def tr(hub, pki):
    bus = EventBus()
    t = CentralMipsTransport(bus, FAST, cert_provider=StaticCertProvider(pki.client_bundle()),
                             browser=browser_for(hub))
    await t.start()
    yield t
    await t.stop()


async def until(pred, timeout=2.0):
    await wait_until(pred, timeout, msg="condition not met")


def test_config_defaults():
    c = CentralMipsConfig.from_dict({})
    assert c.enabled and c.host is None and c.client_id is None and c.request_timeout > 0
    assert CentralMipsConfig.from_dict({"port": 1, "junk": 2, "host": None}).port == 1


async def test_resolve_deduplicates_ranked_endpoints_in_order(monkeypatch):
    services = [
        mdns.CentralService("a", port=8883, addresses=["10.0.0.1"]),
        mdns.CentralService("a-copy", port=8883, addresses=["10.0.0.1"]),
        mdns.CentralService("b", port=8884, addresses=["10.0.0.2"]),
    ]

    async def _discover(_browser, _timeout):
        return services

    monkeypatch.setattr(mdns, "discover", _discover)
    monkeypatch.setattr(mdns, "rank_hubs", lambda rows, **_kw: rows)
    t = CentralMipsTransport(EventBus())
    t._ever_connected = True
    t._hub_pool = [("10.0.0.3", 8885), ("10.0.0.1", 8883)]

    assert await t._resolve() == ("10.0.0.1", 8883)
    assert t._hub_pool == [
        ("10.0.0.1", 8883),
        ("10.0.0.2", 8884),
        ("10.0.0.3", 8885),
    ]


async def test_zero_config_waits_for_cert_then_connects(hub, pki):
    """No fields at all; the cloud account sync fills the cert slot later."""
    bus = EventBus()
    browser = browser_for(hub)
    t = CentralMipsTransport(bus, browser=browser)  # browse-only discovery is injected for the test
    assert isinstance(t.cert_provider, CertSlot)
    await t.start()
    try:
        assert t.state == "waiting_certs" and not t.connected and hub.connects == 0
        assert browser.calls == 0  # no network until there is a cert
        t.cert_provider.set(pki.client_bundle("900000042"))
        # `connected` flips true as soon as MQTT CONNACK arrives, before the session
        # setup (subscribe + device list) finishes; wait for the full setup.
        await until(lambda: t.state == "connected")
        assert t.endpoint == ("127.0.0.1", hub.port)
        assert hub.client_ids[-1] == "900000042"
        assert t.can_reach("1001") and not t.can_reach("1002") and not t.can_reach("9")
    finally:
        await t.stop()


async def test_default_constructor_has_no_required_fields():
    t = CentralMipsTransport(EventBus())
    assert t.kind is TransportKind.CENTRAL_MIPS and t.supports_push
    assert t.config == CentralMipsConfig()


async def test_disabled(pki, hub):
    t = CentralMipsTransport(EventBus(), {"enabled": False},
                             cert_provider=StaticCertProvider(pki.client_bundle()), browser=browser_for(hub))
    await t.start()
    assert t.state == "disabled" and hub.connects == 0
    await t.stop()


async def test_no_hub_found_then_appears(pki, hub):
    browser = FakeBrowser([])
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(pki.client_bundle()),
                             browser=browser)
    await t.start()
    try:
        assert t.state == "no_hub"
        browser.packets = browser_for(hub).packets
        await until(lambda: t.state == "connected")
    finally:
        await t.stop()


async def test_list_devices_and_bus(tr, hub):
    seen = []
    tr.bus.subscribe(B.DEVICES, seen.append)
    devs = await tr.list_devices()
    assert {d.did for d in devs} == {"1001", "1002"}
    lamp = next(d for d in devs if d.did == "1001")
    assert lamp.model == "yeelink.light.fake" and lamp.urn == "urn:fake:light:1" and lamp.online
    assert seen and seen[0][0] is TransportKind.CENTRAL_MIPS
    subs = next(iter(hub.subs.values()))
    assert f"{tr.client_id}/#" in subs and "master/appMsg/devListChange" in subs
    assert "master/appMsg/notify/iot/1001/property/#" in subs
    assert "master/appMsg/notify/iot/1001/event/#" in subs
    assert hub.versions[-1] == 5 and hub.keepalives[-1] == 0  # FAST sets keepalive 0
    method, payload = next(r for r in hub.requests if r[0] == "proxy/getDevList")
    assert payload["info"] == ["name", "model", "urn", "online", "specV2Access", "pushAvailable"]


async def test_get_props(tr):
    vals = await tr.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2), PropKey("1001", 9, 9)])
    assert [(v.value, v.code) for v in vals] == [(True, 0), (50, 0), (None, -704030013)]
    assert all(v.source is TransportKind.CENTRAL_MIPS for v in vals)
    assert tr.health.rtt_ms_ewma is not None and tr.health.rtt_ms_ewma < 1000


async def test_set_props(tr, hub):
    out = await tr.set_props([PropValue(PropKey("1001", 2, 1), False), PropValue(PropKey("1001", 5, 5), 1)])
    assert [o.code for o in out] == [0, -704030013]
    assert hub.props[("1001", 2, 1)] is False
    sets = [r for r in hub.requests[-2:]]
    assert all(m == "proxy/rpcReq" and p["rpc"]["method"] == "set_properties" for m, p in sets)
    assert sets[0][1]["did"] == "1001" and len(sets[0][1]["rpc"]["params"]) == 1
    assert set(hub.pub_qos) == {2}
    assert await tr.set_props([]) == []


async def test_call_action(tr, hub):
    res = await tr.call_action(ActionCall("1001", 3, 4, ("a", 1)))
    assert res == {"code": 0, "out": [4, "a", 1]}
    assert hub.requests[-1][0] == "proxy/rpcReq"


async def test_unknown_device_not_supported(tr):
    with pytest.raises(NotSupported):
        await tr.get_props([PropKey("nope", 1, 1)])


async def test_timeout(tr, hub):
    hub.mute.add("proxy/get")
    with pytest.raises(TransportError):
        await tr.get_props([PropKey("1001", 2, 1)])
    hub.mute.clear()
    hub.mute.add("proxy/rpcReq")
    with pytest.raises(TransportError):
        await tr.call_action(ActionCall("1001", 1, 1))
    assert tr.health.errors >= 2 and not tr._pending


async def test_partial_timeout(tr, hub, monkeypatch):
    orig = hub._answer
    calls = {"n": 0}

    async def handle_once(w, topic, raw):
        calls["n"] += 1
        if calls["n"] == 2:
            return
        await FakeHub._handle(hub, w, topic, raw)

    monkeypatch.setattr(hub, "_handle", handle_once)
    vals = await tr.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
    assert sorted(v.code for v in vals) == [CODE_TIMEOUT, 0]
    assert tr.health.errors == 0
    assert orig


async def test_multi_prop_timeout_counts_once_per_batch(tr, hub):
    before = tr.health.errors
    hub.mute.add("proxy/get")
    with pytest.raises(TransportError):
        await tr.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2), PropKey("1001", 2, 3)])
    hub.mute.clear()
    assert tr.health.errors == before + 1
    assert tr.health.last_error_type == "TimeoutError"


async def test_all_hub_timeout_raises_and_pop_op_rtt_records_per_rpc(tr, hub, monkeypatch):
    # Multi-property get_props measures per-RPC wire RTT via pop_op_rtt_ms.
    await tr.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
    rtt = tr.pop_op_rtt_ms("1001")
    assert rtt is not None and rtt < 500
    assert tr.pop_op_rtt_ms("1001") is None

    # All-timeout reply (e.g. sleeping BLE beacon reporting -10006) raises TransportError
    # instead of counting timeout latency as a healthy read.
    async def all_hub_timeout(w, topic, raw):
        import json as _json
        from unihome.transports.central_mips import protocol as P
        fr = P.unpack_frame(raw)
        rep = _json.dumps({"error": {"code": P.CODE_HUB_TIMEOUT, "message": "timeout"}})
        await w.send_publish(fr.ret_topic, P.pack_frame(fr.mid, rep, sender=None), qos=P.QOS)

    monkeypatch.setattr(hub, "_handle", all_hub_timeout)
    with pytest.raises(TransportError):
        await tr.get_props([PropKey("1001", 2, 1)])
    assert tr.pop_op_rtt_ms("1001") is None


async def test_push_property_and_event(tr, hub):
    props, events = [], []
    tr.bus.subscribe(B.PROP, props.append)
    tr.bus.subscribe(B.EVENT, events.append)
    cid = tr.client_id
    await hub.notify("1001", "property", "2.1", {"did": "1001", "siid": 2, "piid": 1, "value": False})
    await hub.notify("1001", "event", "4.1",
                     '{"did":"1001","siid":4,"eiid":1,"arguments":[{"piid":1,"value":3}]}')
    await hub.push(f"{cid}/appMsg/notify/iot/1001/property/bad", {"value": 1})
    await hub.push(f"{cid}/appMsg/notify/iot/1001/property/2.2", {"did": "1001", "siid": 2, "piid": 2})
    await until(lambda: props and events)
    assert props[0].key == PropKey("1001", 2, 1) and props[0].value is False
    assert props[0].source is TransportKind.CENTRAL_MIPS
    assert (events[0].siid, events[0].eiid) == (4, 1) and events[0].args == [{"piid": 1, "value": 3}]
    assert len(props) == 1


async def test_devlist_change_refreshes(tr, hub):
    avail = []
    tr.bus.subscribe(B.AVAILABILITY, avail.append)
    hub.devices["1003"] = {"name": "New", "model": "m.fake", "urn": "urn:x", "online": True,
                           "specV2Access": True, "pushAvailable": True}
    hub.devices["1002"]["online"] = True
    await hub.devlist_change(["1003", "1002"])
    # can_reach() turns True before _publish_devices() sends AVAILABILITY (a subscription sync is
    # awaited in between), so wait for the events themselves, not for the device list.
    await until(lambda: ("1003", True, TransportKind.CENTRAL_MIPS) in avail
                and ("1002", True, TransportKind.CENTRAL_MIPS) in avail)
    assert tr.can_reach("1003")
    method, payload = hub.requests[-1]
    assert method == "proxy/getDevList" and sorted(payload["filter"]["did"]) == ["1002", "1003"]
    await until(lambda: any("1003/property" in f for f in next(iter(hub.subs.values()))))
    # a named did that the hub no longer reports has left
    del hub.devices["1003"]
    await hub.devlist_change(["1003"])
    await until(lambda: ("1003", False, TransportKind.CENTRAL_MIPS) in avail)
    assert "1001" in tr._devices


async def test_reconnect_after_link_loss(tr, hub):
    avail = []
    tr.bus.subscribe(B.AVAILABILITY, avail.append)
    before = hub.connects
    await hub.kick()
    await until(lambda: ("1001", False, TransportKind.CENTRAL_MIPS) in avail)
    await until(lambda: tr.connected and hub.connects > before, timeout=3)
    vals = await tr.get_props([PropKey("1001", 2, 2)])
    assert vals[0].value == 50


async def test_not_connected_raises(pki):
    t = CentralMipsTransport(EventBus(), {**FAST, "host": "127.0.0.1", "port": 1},
                             cert_provider=StaticCertProvider(pki.client_bundle()))
    await t.start()
    try:
        assert not t.connected and not t.can_reach("1001")
        with pytest.raises(TransportError):
            await t.get_props([PropKey("1001", 2, 1)])
    finally:
        await t.stop()


async def test_untrusted_hub_rejected(pki):
    other = Pki()  # different CA
    h = FakeHub(other.server_context())
    await h.start()
    t = CentralMipsTransport(EventBus(), {**FAST, "host": "127.0.0.1", "port": h.port},
                             cert_provider=StaticCertProvider(pki.client_bundle()))
    try:
        await t.start()
        assert not t.connected and h.connects == 0
    finally:
        await t.stop()
        await h.stop()


async def test_other_home_hub_rejected(pki):
    key, cert = pki.issue("mips.2999999.cccc.1")
    h = FakeHub(pki.server_context(key, cert))
    await h.start()
    t = CentralMipsTransport(EventBus(), {**FAST, "host": "127.0.0.1", "port": h.port},
                             cert_provider=StaticCertProvider(pki.client_bundle()))
    try:
        await t.start()
        assert not t.connected and "another home" in t.health.last_error
    finally:
        await t.stop()
        await h.stop()


async def test_secrets_not_logged(hub, pki, caplog):
    caplog.set_level(logging.DEBUG)
    bundle = pki.client_bundle()
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(bundle),
                             browser=browser_for(hub))
    await t.start()
    await t.get_props([PropKey("1001", 2, 1)])
    await t.stop()
    text = caplog.text + repr(bundle)
    assert "PRIVATE KEY" not in text and "BEGIN CERTIFICATE" not in text


async def test_stop_fails_pending(tr, hub):
    hub.mute.add("proxy/get")
    task = asyncio.create_task(tr.get_props([PropKey("1001", 2, 1)]))
    await asyncio.sleep(0.05)
    await tr.stop()
    with pytest.raises(TransportError):
        await task
    assert tr.state != "connected"


async def test_reconnect_reannounces_online(tr, hub):
    """C1: after a link loss and reconnect, devices are announced online again."""
    avail = []
    tr.bus.subscribe(B.AVAILABILITY, avail.append)
    before = hub.connects
    await hub.kick()
    await until(lambda: ("1001", False, TransportKind.CENTRAL_MIPS) in avail)
    await until(lambda: hub.connects > before and tr.state == "connected", timeout=3)
    last = [a for a in avail if a[0] == "1001"][-1]
    assert last == ("1001", True, TransportKind.CENTRAL_MIPS)


async def test_connected_false_until_setup_done(hub, pki, monkeypatch):
    """C2: connected/can_reach stay False while session setup is still running."""
    gate = asyncio.Event()
    seen = []
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(pki.client_bundle()),
                             browser=browser_for(hub))
    orig = t.list_devices

    async def slow_list():
        seen.append((t._mqtt is not None and t._mqtt.connected, t.connected, t.can_reach("1001")))
        await gate.wait()
        return await orig()

    monkeypatch.setattr(t, "list_devices", slow_list)
    task = asyncio.create_task(t.start())
    try:
        await until(lambda: seen)
        assert seen[0] == (True, False, False)
        gate.set()
        await task
        assert t.connected
    finally:
        gate.set()
        await t.stop()


async def test_stop_cancels_drop_task(tr, hub):
    """C3: a drop task in flight when stop() runs must not publish afterwards."""
    started = asyncio.Event()
    release = asyncio.Event()
    orig_drop = tr._drop

    async def slow_drop(reason, *, publish):
        if reason == "link lost":
            started.set()
            await release.wait()
        return await orig_drop(reason, publish=publish)

    tr._drop = slow_drop
    await hub.kick()
    await until(started.is_set)
    task = tr._drop_task
    await tr.stop()
    assert task is not None and task.done()
    assert tr._drop_task is None


async def test_devlist_timeout_escalates_hint(tr, hub):
    """Repeated proxy/getDevList timeouts record counter and suggest SSH fast-link."""
    hub.mute.add("proxy/getDevList")
    for _ in range(2):
        with pytest.raises(TransportError):
            await tr.list_devices()
    assert tr._devlist_timeouts >= 2
    assert "SSH fast-link" in tr.health.last_error


async def test_initial_devlist_timeout_parks_idle_hub_with_zero_errors(hub, pki):
    """Two initial proxy/getDevList timeouts without SSH park the idle hub with 0 errors."""
    hub.mute.add("proxy/getDevList")
    t = CentralMipsTransport(
        EventBus(),
        {**FAST, "request_timeout": 0.1, "reconnect_min": 0.02, "reconnect_max": 0.05},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser_for(hub),
    )
    await t.start()
    try:
        await until(lambda: t.idle_hub and t.state == "idle", timeout=2.0)
        assert t.idle_hub is True
        assert t.state == "idle"
        assert t.health.errors == 0
        assert t.health.last_error == ""
    finally:
        await t.stop()


async def test_sync_subscriptions_chunks_unsubscribe_and_browser_closes_socket_on_error(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from unihome.core.types import DeviceInfo
    from unihome.transports.central_mips.browser import OneShotBrowser

    t = CentralMipsTransport(EventBus(), CentralMipsConfig(host="127.0.0.1"))
    t._mqtt = MagicMock()
    t._mqtt.connected = True
    t._mqtt.subscribe = AsyncMock()
    t._mqtt.unsubscribe = AsyncMock()
    t.state = "connected"
    t._devices = {
        str(1000 + i): DeviceInfo(did=str(1000 + i), model="fake.plug.v1", name=f"d{i}", extra={"pushAvailable": True})
        for i in range(40)
    }
    await t._sync_subscriptions()
    assert len(t._subscribed) == 40
    # Exclude 35 devices -> unsubscribe must be chunked (chunks of 16 devices = 32 filters, so 3 calls)
    await t.set_excluded([str(1000 + i) for i in range(35)])
    assert len(t._subscribed) == 5
    assert t._mqtt.unsubscribe.await_count == 3

    closed = []

    class _FakeSock:
        def setblocking(self, _v):
            pass

        def setsockopt(self, *_a):
            raise OSError("boom")

        def close(self):
            closed.append(True)

    monkeypatch.setattr("unihome.transports.central_mips.browser.socket.socket", lambda *_a: _FakeSock())
    with pytest.raises(OSError):
        await OneShotBrowser().browse("_miot-central._tcp.local", 0.1)
    assert closed == [True]
