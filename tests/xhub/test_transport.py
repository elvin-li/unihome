import asyncio
import re
import socket
import statistics
import time
from pathlib import Path

import pytest

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.xiaomihub import XhubConfig, XiaomiHubTransport
from unihome.transports.xiaomihub import protocol as P
from tests.helpers import poll_until

from .fakes import FakeBroker, FakeHub, FakeHubHttp, nid_of

FAST = dict(probe_window_s=0.3, rediscover_min_s=0.05, rediscover_max_s=0.2, discovery_settle_s=0.05,
            probe_connect_timeout_s=0.5, http_timeout_s=0.5, http_refresh_s=3600.0)


class Rig:
    def __init__(self):
        self.bus = EventBus()
        self.props, self.events, self.avail, self.devs = [], [], [], []
        self.bus.subscribe(busmod.PROP, self.props.append)
        self.bus.subscribe(busmod.EVENT, self.events.append)
        self.bus.subscribe(busmod.AVAILABILITY, self.avail.append)
        self.bus.subscribe(busmod.DEVICES, self.devs.append)


async def until(pred, timeout=2.0):
    return await poll_until(pred, timeout)


@pytest.fixture
async def world():
    broker = await FakeBroker().start()
    hub = FakeHub(broker)
    hub.availability(True)
    hub.add_mesh_switch("5001")
    hub.add_ble_sensor("5002")
    rig = Rig()
    made = []

    async def make(**kw):
        cfg = XhubConfig(**{**dict(mqtt_ports=(broker.port,), http_ports=(1,)), **FAST, **kw})
        t = XiaomiHubTransport(rig.bus, cfg)
        made.append(t)
        await t.start()
        return t

    yield broker, hub, rig, make
    for t in made:
        await t.stop()
    await broker.stop()


async def test_finds_hub_on_loopback_without_config(world):
    broker, hub, rig, make = world
    t = await make()
    assert t.status()["state"] == "connected" and t.status()["broker"] == f"127.0.0.1:{broker.port}"
    assert t.health.connected and t.supports_push and t.kind == TransportKind.XIAOMIHUB
    devs = {d.extra["node_id"]: d for d in await t.list_devices()}
    assert set(devs) == {nid_of("5001"), nid_of("5002")}
    sw = devs[nid_of("5001")]
    assert sw.protocol == "mesh" and sw.model == "xiaomi.pdid.4101" and sw.online is True
    assert devs[nid_of("5002")].protocol == "ble"
    assert t.can_reach(nid_of("5001")) and t.can_reach("5001") and not t.can_reach("nope")


async def test_skips_non_hub_broker_and_finds_next_port(world):
    broker, hub, rig, make = world
    other = await FakeBroker().start()      # a broker with no xiaomihub on it
    try:
        t = await make(mqtt_ports=(other.port, broker.port))
        assert t.status()["broker"] == f"127.0.0.1:{broker.port}"
        assert t.status()["state"] == "connected"
    finally:
        await other.stop()


async def test_searching_when_nothing_found_then_picks_up_hub_later():
    broker = await FakeBroker().start()      # broker up, hub not yet publishing
    rig = Rig()
    t = XiaomiHubTransport(rig.bus, XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,), **FAST))
    try:
        await t.start()
        assert t.status()["state"] == "searching" and not t.can_reach("x")
        assert await t.list_devices() == []
        hub = FakeHub(broker)
        hub.availability(True)
        hub.add_mesh_switch("6001")
        assert await until(lambda: t.status()["state"] == "connected", 3)
        assert len(await t.list_devices()) == 1
    finally:
        await t.stop()
        await broker.stop()


async def test_http_panel_reports_broker_and_teaches_dids():
    broker = await FakeBroker().start()
    hub = FakeHub(broker)
    hub.add_mesh_switch("7001")                       # no availability message: only the panel vouches
    http = await FakeHubHttp(broker_port=broker.port, dids=("7001",)).start()
    rig = Rig()
    cfg = XhubConfig(mqtt_ports=(2,), http_ports=(http.port,), **FAST)   # loopback default ports are wrong
    t = XiaomiHubTransport(rig.bus, cfg)
    try:
        await t.start()
        assert t.status()["broker"] == f"127.0.0.1:{broker.port}"
        assert t.status()["hub_http"] == f"http://127.0.0.1:{http.port}"
        assert await until(lambda: any(d.did == "7001" for d in rig.devs[-1][1]) if rig.devs else False)
        assert t.can_reach("7001")
        assert all(m == "GET" for m, _ in http.requests) and http.requests
    finally:
        await t.stop()
        await broker.stop()
        await http.stop()


async def test_devicelist_only_with_stok():
    broker = await FakeBroker().start()
    FakeHub(broker).add_mesh_switch("8001")
    http = await FakeHubHttp(broker_port=broker.port, dids=("8001",)).start()
    rig = Rig()
    t = XiaomiHubTransport(rig.bus, XhubConfig(mqtt_ports=(2,), http_ports=(http.port,), stok="tok123", **FAST))
    try:
        await t.start()
        assert await until(lambda: any("devicelist" in p for _, p in http.requests))
        assert await until(lambda: any(d.model == "lumi.test" for d in t._device_infos()))
    finally:
        await t.stop()
        await broker.stop()
        await http.stop()


async def test_push_props_events_availability(world):
    broker, hub, rig, make = world
    t = await make()
    nid = nid_of("5001")
    hub.state("5001", {"rssi": -48, "s2_p1": True, "switch": "ON", "event": "s4_e1"})
    hub.state("5002", {"rssi": -70, "temperature": 21.5, "opening": "OFF"})
    assert await until(lambda: len(rig.props) >= 4 and rig.events)
    by = {(p.key.did, p.key.siid, p.key.piid): p for p in rig.props}
    sw = by[(nid, 2, 1)]
    assert sw.value is True and sw.source == TransportKind.XIAOMIHUB and sw.code == 0
    assert sum(1 for p in rig.props if p.key == PropKey(nid, 2, 1)) == 1
    assert by[(nid_of("5002"), P.SENSOR_SIID, 1)].value == 21.5
    assert by[(nid_of("5002"), P.SENSOR_SIID, 5)].value is False
    assert (rig.events[0].siid, rig.events[0].eiid) == (4, 1)
    assert (nid, True, TransportKind.XIAOMIHUB) in rig.avail
    # offline bridge -> everything unavailable, nothing reachable
    hub.availability(False)
    assert await until(lambda: (nid, False, TransportKind.XIAOMIHUB) in rig.avail)
    assert not t.can_reach("5001") and t.status()["state"] == "hub_offline"
    hub.availability(True)
    assert await until(lambda: t.can_reach("5001"))


async def test_retained_state_is_ignored(world):
    broker, hub, rig, make = world
    broker.inject(f"xiaomihub/{nid_of('5001')}/state", {"s2_p1": True}, retain=True)
    t = await make()
    await asyncio.sleep(0.1)
    assert not any(p.key.siid == 2 for p in rig.props)
    assert (await t.get_props([PropKey("5001", 2, 1)]))[0].code == P.ERR_NO_VALUE


async def test_real_did_learned_from_other_transports(world):
    broker, hub, rig, make = world
    t = await make()
    nid = nid_of("5001")
    rig.bus.publish(busmod.DEVICES, (TransportKind.CLOUD_HTTP, [DeviceInfo(did="5001", model="m")]))
    hub.state("5001", {"s2_p1": False})
    assert await until(lambda: any(p.key.did == "5001" for p in rig.props))
    assert not any(p.key.did == nid for p in rig.props)
    assert {d.did for d in await t.list_devices()} >= {"5001"}


async def test_get_props_from_push_cache(world):
    broker, hub, rig, make = world
    t = await make()
    hub.state("5001", {"s3_p4": 17})
    assert await until(lambda: any(p.key.piid == 4 for p in rig.props))
    got = await t.get_props([PropKey("5001", 3, 4), PropKey("5001", 9, 9)])
    assert (got[0].value, got[0].code) == (17, 0) and got[1].code == P.ERR_NO_VALUE
    with pytest.raises(NotSupported):
        await t.get_props([PropKey("unknown", 1, 1)])


async def test_set_props_command_shape_and_confirm(world):
    broker, hub, rig, make = world
    t = await make(confirm_timeout_s=1.0)
    t.register_dids(["5001"])
    out = await t.set_props([PropValue(PropKey("5001", 2, 1), True)])
    assert out[0].code == 0
    assert hub.commands[-1] == {"method": "set_properties", "node_id": nid_of("5001"), "siid": 2,
                                "piid": 1, "value": True, "did": "5001"}
    assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 500
    t._did_by_nid.clear()
    t._nodes[nid_of("5001")].did = nid_of("5001")   # real DID unknown: command carries only the node id
    out = await t.set_props([PropValue(PropKey(nid_of("5001"), 3, 2), 5)])
    assert out[0].code == 0 and "did" not in hub.commands[-1]


async def test_set_props_without_echo_times_out_but_publishes(world):
    broker, hub, rig, make = world
    hub.echo = False
    t = await make(confirm_timeout_s=0.2)
    out = await t.set_props([PropValue(PropKey("5001", 2, 1), False)])
    assert out[0].code == P.ERR_TIMEOUT and len(hub.commands) == 1
    t.cfg.confirm_timeout_s = 0
    out = await t.set_props([PropValue(PropKey("5001", 2, 1), False)])
    assert out[0].code == 1


async def test_set_props_rejections(world):
    broker, hub, rig, make = world
    t = await make()
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(PropKey("nope", 2, 1), True)])
    with pytest.raises(NotSupported):           # BLE sensor: no command path
        await t.set_props([PropValue(PropKey("5002", 2, 1), True)])
    bad = await t.set_props([PropValue(PropKey("5001", 2, 1), float("nan"))])
    assert bad[0].code == P.ERR_INVALID
    assert hub.commands == []


async def test_call_action(world):
    broker, hub, rig, make = world
    t = await make()
    res = await t.call_action(ActionCall("5001", 5, 1, (1, "a")))
    assert res["code"] == 0
    assert await until(lambda: hub.commands)
    assert hub.commands[-1]["method"] == "action" and hub.commands[-1]["in"] == [1, "a"]


async def test_disconnect_marks_unavailable_and_reconnects(world):
    broker, hub, rig, make = world
    t = await make()
    nid = nid_of("5001")
    await broker.drop_clients()
    assert await until(lambda: (nid, False, TransportKind.XIAOMIHUB) in rig.avail)
    assert not t.health.connected and not t.can_reach("5001")
    with pytest.raises(TransportError):
        await t.set_props([PropValue(PropKey("5001", 2, 1), True)])
    assert await until(lambda: t.health.connected, 4)
    assert await until(lambda: t.can_reach("5001"), 2)


async def test_auth_required_is_reported_not_fatal():
    broker = await FakeBroker(user="ha", password="pw").start()
    hub = FakeHub(broker)
    hub.availability(True)
    hub.add_mesh_switch("1")
    rig = Rig()
    t = XiaomiHubTransport(rig.bus, XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,), **FAST))
    try:
        await t.start()
        assert t.status()["state"] == "auth_required"
    finally:
        await t.stop()
    t = XiaomiHubTransport(rig.bus, XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,),
                                               username="ha", password="pw", **FAST))
    try:
        await t.start()
        assert t.status()["state"] == "connected"
        assert "pw" not in repr(t.cfg) and "pw" not in str(t.status())
    finally:
        await t.stop()
        await broker.stop()


async def test_client_only_never_claims_anything(world):
    broker, hub, rig, make = world
    t = await make()
    # start() can return before the retained switch config creates node 5001
    assert await until(lambda: t.can_reach("5001"))
    await t.set_props([PropValue(PropKey("5001", 2, 1), True)])
    await t.call_action(ActionCall("5001", 5, 1))
    await asyncio.sleep(0.1)
    # everything we ever published is a command on the hub's set topic, never retained
    assert broker.published
    for topic, _, retain in broker.published:
        assert re.fullmatch(r"xiaomihub/mesh/xh_[0-9a-f]{10}/set", topic) and not retain
    assert all(cid.startswith("unihome_xhub_") for cid in broker.client_ids)


def test_source_has_no_mdns_or_http_writes():
    root = Path(__file__).resolve().parents[2] / "unihome/transports/xiaomihub"
    text = "\n".join(p.read_text() for p in root.glob("*.py"))
    for word in ("zeroconf", "mdns", "5353", "ServiceInfo", "register_service", "allow_primary",
                 ".post(", ".put(", ".delete(", "launchctl"):
        assert word not in text, word


async def test_command_round_trip_p50_under_30ms(world):
    broker, hub, rig, make = world
    t = await make(confirm_timeout_s=1.0)
    # start() can return before the retained switch config creates node 5001
    assert await until(lambda: t.can_reach("5001"))
    samples = []
    for i in range(30):
        t0 = time.perf_counter()
        out = await t.set_props([PropValue(PropKey("5001", 2, 1), bool(i % 2))])
        samples.append((time.perf_counter() - t0) * 1000)
        assert out[0].code == 0
    assert statistics.median(samples) < 30


async def test_default_config_zero_config_on_default_ports():
    """XhubConfig() with nothing set finds a hub on loopback 1883. Skipped if the
    ports are taken, so this never talks to a real local service."""
    try:
        broker = await FakeBroker().start(1883)
    except OSError:
        pytest.skip("loopback 1883 in use")
    try:
        FakeHub(broker).availability(True)
        rig = Rig()
        t = XiaomiHubTransport(rig.bus, XhubConfig(http_timeout_s=0.3, probe_window_s=0.5))
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", 18088))   # keep the HTTP probe away from anything real
                s.listen(1)
            except OSError:
                pytest.skip("loopback 18088 in use")
            try:
                await t.start()
                assert t.status()["state"] == "connected" and t.status()["broker"] == "127.0.0.1:1883"
            finally:
                await t.stop()
    finally:
        await broker.stop()


async def test_zero_config_port_probing_with_injected_ephemeral_ports():
    broker = await FakeBroker().start(0)
    try:
        FakeHub(broker).availability(True)
        rig = Rig()
        cfg = XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,), http_timeout_s=0.2, probe_window_s=0.5)
        t = XiaomiHubTransport(rig.bus, cfg)
        try:
            await t.start()
            assert await until(lambda: t.status()["state"] == "connected")
            assert t.status()["broker"] == f"127.0.0.1:{broker.port}"
        finally:
            await t.stop()
    finally:
        await broker.stop()


async def test_set_excluded_skips_can_reach_and_push_decoding(world):
    broker, hub, rig, make = world
    t = await make()
    assert await until(lambda: t.can_reach("5001") and t.can_reach("5002"))

    # Exclude 5001 (even via real DID) -> can_reach False & state pushes ignored
    t.set_excluded(["5001"])
    assert not t.can_reach("5001")
    assert not t.can_reach(nid_of("5001"))
    assert t.can_reach("5002")

    before_props = len(rig.props)
    hub.state("5001", {"s2_p1": True})
    hub.state("5002", {"temperature": 24.1})
    assert await until(lambda: any(p.key == PropKey(nid_of("5002"), 90, 1) and p.value == 24.1 for p in rig.props))
    assert not any(p.key.did in ("5001", nid_of("5001")) for p in rig.props[before_props:])

    # Un-exclude restores reachability & push decoding
    t.set_excluded([])
    assert t.can_reach("5001")
    hub.state("5001", {"s2_p1": False})
    assert await until(lambda: any(p.key.siid == 2 and p.value is False for p in rig.props[before_props:]))


async def test_hub_http_guards_deeply_nested_json():
    import aiohttp
    from unihome.transports.xiaomihub.hubhttp import HubHttp

    class _DeepResp:
        status = 200

        class content:
            @staticmethod
            async def read(_n):
                return b'{"a":' * 1500 + b"1" + b"}" * 1500

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeSession:
        def get(self, *_a, **_kw):
            return _DeepResp()

    http = HubHttp(_FakeSession(), "http://127.0.0.1:18088")  # type: ignore[arg-type]
    assert isinstance(http, HubHttp)
    assert await http.ha_bridge() is None
    assert isinstance(aiohttp.ClientTimeout(total=1.0), aiohttp.ClientTimeout)


async def test_hub_http_devicelist_redacts_stok_in_debug_logs(caplog):
    import logging
    from unihome.transports.xiaomihub.hubhttp import HubHttp

    class _ErrResp:
        status = 403

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session:
        def __init__(self, fail: bool = False):
            self.fail = fail

        def get(self, *_a, **_kw):
            if self.fail:
                raise TimeoutError("boom")
            return _ErrResp()

    secret = "supersecretstok999"
    with caplog.at_level(logging.DEBUG, logger="unihome.transports.xiaomihub.hubhttp"):
        assert await HubHttp(_Session(False), "http://127.0.0.1:18088").devicelist(secret) == []  # type: ignore[arg-type]
        assert await HubHttp(_Session(True), "http://127.0.0.1:18088").devicelist(secret) == []  # type: ignore[arg-type]
    assert secret not in caplog.text
    assert ";stok=***" in caplog.text


async def test_set_props_cleans_earlier_inflight_writes_on_publish_error(world, monkeypatch):
    from unihome.transports.xiaomihub.mqtt import MqttError

    _, _, _, make = world
    t = await make(confirm_timeout_s=5.0)
    assert await until(lambda: t.can_reach("5001") and t.can_reach("5002"))
    orig_publish = type(t._client).publish
    calls = 0

    async def fail_second(client_self, topic, payload):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise MqttError("disconnect mid-batch")
        return await orig_publish(client_self, topic, payload)

    monkeypatch.setattr(type(t._client), "publish", fail_second)
    with pytest.raises(TransportError):
        await t.set_props([
            PropValue(PropKey("5001", 2, 1), True),
            PropValue(PropKey("5001", 2, 2), False),
        ])
    assert t._inflight == {}
