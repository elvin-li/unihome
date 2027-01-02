import asyncio
import os
import statistics
import time
from typing import Any

import pytest

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.xiaomihub import XhubConfig
from unihome.transports.xiaomihub import protocol as P
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport
from tests.helpers import poll_until

from ..xhub.fakes import FakeBroker, FakeHub
from .refserver import RefLinkServer

XFAST = dict(probe_window_s=0.3, rediscover_min_s=0.05, rediscover_max_s=0.2, discovery_settle_s=0.05,
             probe_connect_timeout_s=0.5, http_timeout_s=0.5, http_refresh_s=3600.0, confirm_timeout_s=1.0)
LFAST = dict(connect_timeout_s=0.5, request_timeout_s=1.0, keepalive_s=5.0, first_wait_s=0.5,
             failover_grace_s=0.5, reconnect_min_s=0.05, reconnect_max_s=0.2)
KEY = "fake-test-key"


until = poll_until


class Rig:
    def __init__(self):
        self.bus = EventBus()
        self.props, self.events, self.avail, self.devs = [], [], [], []
        self.bus.subscribe(busmod.PROP, self.props.append)
        self.bus.subscribe(busmod.EVENT, self.events.append)
        self.bus.subscribe(busmod.AVAILABILITY, self.avail.append)
        self.bus.subscribe(busmod.DEVICES, self.devs.append)


def ref_server(**kw):
    s = RefLinkServer(**kw)
    s.add("5001", "xiaomi.switch.t1", name="lamp")
    s.add("5002", "xiaomi.sensor.t2", name="temp", protocol="ble", writable=False)
    s.devices["5002"].props[(90, 1)] = 21.5
    return s


@pytest.fixture
async def world(sockdir):
    broker = await FakeBroker().start()
    hub = FakeHub(broker)
    hub.availability(True)
    hub.add_mesh_switch("5001")
    hub.add_ble_sensor("5002")
    rig = Rig()
    made, servers = [], []
    path = os.path.join(sockdir, "link.sock")

    async def make(link_kw=None, **kw):
        cfg = XhubConfig(**{**dict(mqtt_ports=(broker.port,), http_ports=(1,)), **XFAST, **kw})
        lk = {**dict(socket_paths=(path,), tcp_port=0), **LFAST, **(link_kw or {})}
        t = LinkedXiaomiHubTransport(rig.bus, cfg, LinkConfig(**lk))
        made.append(t)
        await t.start()
        return t

    async def serve_unix(**kw):
        s = await ref_server(**kw).start_unix(path)
        servers.append(s)
        return s

    async def serve_tcp(**kw):
        s = await ref_server(**kw).start_tcp()
        servers.append(s)
        return s

    yield broker, hub, rig, make, serve_unix, serve_tcp
    for t in made:
        await t.stop()
    for s in servers:
        await s.stop()
    await broker.stop()


async def test_unix_link_is_preferred_and_mqtt_never_starts(world):
    broker, hub, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    assert t.channel == "link-unix" and t.health.connected and t.supports_push
    assert t.kind == TransportKind.XIAOMIHUB
    assert broker.client_ids == [] and t.status()["mqtt"] is None
    devs = {d.did: d for d in await t.list_devices()}
    assert set(devs) == {"5001", "5002"} and devs["5001"].model == "xiaomi.switch.t1"
    assert devs["5002"].protocol == "ble" and devs["5001"].extra["channel"] == "link"
    assert t.can_reach("5001") and t.can_reach(P.node_id_for_did("5001")) and not t.can_reach("nope")
    assert rig.devs and rig.devs[-1][0] == TransportKind.XIAOMIHUB
    assert ("5001", True, TransportKind.XIAOMIHUB) in rig.avail
    # snapshot props answer get_props
    [pv] = await t.get_props([PropKey("5002", 90, 1)])
    assert pv.value == 21.5 and pv.code == 0 and pv.source == TransportKind.XIAOMIHUB
    [miss] = await t.get_props([PropKey("5001", 9, 9)])
    assert miss.code == P.ERR_NO_VALUE
    assert srv.accepts == 1


async def test_push_set_get_action_over_link(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    srv.inject_props("5002", {(90, 1): 22.0})
    srv.inject_event("5001", 3, 1, [{"piid": 1, "value": 2}])
    assert await until(lambda: rig.props and rig.events)
    p = rig.props[-1]
    assert (p.key, p.value, p.source) == (PropKey("5002", 90, 1), 22.0, TransportKind.XIAOMIHUB)
    e = rig.events[-1]
    assert (e.did, e.siid, e.eiid, e.args) == ("5001", 3, 1, [{"piid": 1, "value": 2}])
    res = await t.set_props([PropValue(PropKey("5001", 2, 1), True), PropValue(PropKey("5002", 90, 1), 1)])
    assert [r.code for r in res] == [0, -4003]
    assert await until(lambda: any(x.key == PropKey("5001", 2, 1) and x.value is True for x in rig.props))
    assert srv.requests[-1][0] != 0 and t.health.rtt_ms_ewma is not None
    [pv] = await t.get_props([PropKey("5001", 2, 1)])
    assert pv.value is True
    out = await t.call_action(ActionCall("5001", 5, 1, ("a", 1)))
    assert out == {"code": 0, "out": ["a", 1]}
    assert await t.ping() < 100
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(PropKey("nope", 2, 1), True)])
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall("nope", 1, 1))
    bad = await t.set_props([PropValue(PropKey("5001", 2, 1), object())])
    assert bad[0].code == P.ERR_INVALID


async def test_availability_and_bridge_pushes(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    srv.inject_avail("5002", False)
    assert await until(lambda: ("5002", False, TransportKind.XIAOMIHUB) in rig.avail)
    assert not t.can_reach("5002") and t.can_reach("5001")
    srv.inject_bridge(False)
    assert await until(lambda: ("5001", False, TransportKind.XIAOMIHUB) in rig.avail)
    assert not t.can_reach("5001") and t.status()["bridge_online"] is False
    srv.inject_bridge(True)
    srv.add("5003", "xiaomi.new.v1")
    srv.inject_devices()
    assert await until(lambda: t.can_reach("5003") and t.can_reach("5001"))
    assert {d.did for d in rig.devs[-1][1]} == {"5001", "5002", "5003"}


async def test_tcp_link_with_key(world):
    broker, _, _, make, _, serve_tcp = world
    srv = await serve_tcp(key=KEY)
    t = await make(link_kw=dict(tcp_port=srv.port, key=KEY))
    assert t.channel == "link-tcp" and t.status()["link"]["authenticated"] is True
    assert broker.client_ids == []
    assert KEY not in repr(t.link_cfg) and KEY not in str(t.status())


async def test_wrong_key_falls_back_to_mqtt_and_reports(world):
    broker, _, _, make, _, serve_tcp = world
    srv = await serve_tcp(key=KEY)
    t = await make(link_kw=dict(tcp_port=srv.port, key="other-fake", mqtt_fallback=True))
    assert await until(lambda: t.channel == "mqtt")
    assert "auth" in t.status()["error"] and "other-fake" not in str(t.status())
    res = await t.set_props([PropValue(PropKey("5001", 2, 1), True)])
    assert res[0].code == 0 and broker.published


async def test_no_link_uses_mqtt_then_upgrades_without_flap(world):
    broker, hub, rig, make, serve_unix, _ = world
    t = await make(link_kw=dict(mqtt_fallback=True))
    assert await until(lambda: t.channel == "mqtt")
    assert await until(lambda: t.can_reach("5001"))
    res = await t.set_props([PropValue(PropKey(P.node_id_for_did("5001"), 2, 1), True)])
    assert res[0].code == 0
    assert await until(lambda: rig.props)
    n_before = len(broker.client_ids)
    srv = await serve_unix()
    assert await until(lambda: t.channel == "link-unix")
    assert await until(lambda: not broker.sessions)           # MQTT session closed after the switch
    assert len(broker.client_ids) == n_before
    assert not [a for a in rig.avail if a[1] is False]        # nobody went offline
    hub.state("5001", {"switch": "OFF"})                     # MQTT traffic no longer reaches the bus
    srv.inject_props("5001", {(2, 1): False})
    await until(lambda: rig.props[-1].value is False)
    await asyncio.sleep(0.05)
    assert all(p.key.did == "5001" for p in rig.props[-1:])
    assert t.status()["link"]["switches"] >= 1


async def test_link_drop_fails_over_to_mqtt_and_back(world):
    broker, hub, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make(link_kw={"failover_grace_s": 0.1, "mqtt_fallback": True})
    assert t.channel == "link-unix"
    await srv.stop()
    assert await until(lambda: t.channel == "mqtt")
    assert t.health.last_error == "link lost: peer closed"
    assert t.status()["error"] == "link lost: peer closed"
    # the fallback learned the real DIDs from the link, so ids stay stable
    assert await until(lambda: t.can_reach("5001"))
    hub.state("5001", {"s2_p1": True})
    assert await until(lambda: any(p.key == PropKey("5001", 2, 1) for p in rig.props))
    res = await t.set_props([PropValue(PropKey("5001", 2, 1), False)])
    assert res[0].code == 0 and hub.commands[-1]["did"] == "5001"
    await asyncio.sleep(0.15)                                  # past the grace window
    assert not [a for a in rig.avail if a[1] is False]
    srv2 = await serve_unix()
    assert await until(lambda: t.channel == "link-unix")
    assert t.health.last_error == ""
    assert t.status()["error"] == ""
    assert srv2.accepts == 1
    assert await until(lambda: not broker.sessions)
    assert not [a for a in rig.avail if a[1] is False]


async def test_nothing_reachable_marks_offline_after_grace(world):
    broker, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make(mqtt_ports=(1,))
    await broker.stop()
    await srv.stop()
    assert await until(lambda: t.channel is None)
    with pytest.raises(TransportError):
        await t.set_props([PropValue(PropKey("5001", 2, 1), True)])
    with pytest.raises(NotSupported):
        await t.ping()
    assert await until(lambda: ("5001", False, TransportKind.XIAOMIHUB) in rig.avail, 2.0)
    assert not t.can_reach("5001") and await t.list_devices() == []


async def test_disabled_link_is_plain_mqtt(world):
    broker, _, _, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make(link_kw=dict(enabled=False))
    assert await until(lambda: t.channel == "mqtt")
    assert srv.accepts == 0


async def test_stop_is_clean(world):
    _, _, _, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    await t.stop()
    assert t.channel is None and not t.health.connected
    assert await until(lambda: not srv.sessions)
    await t.stop()


def test_link_config_validation_and_from_dict():
    c = LinkConfig.from_dict({"link_key": "k", "link_tcp_port": 1234, "host": "ignored", "link_socket_paths": ["/a"]})
    assert (c.key, c.tcp_port, c.host, c.socket_paths) == ("k", 1234, "", ("/a",))
    assert "key=" not in repr(c)
    for bad in (dict(tcp_port=70000), dict(host="-x"), dict(socket_paths=("rel",)), dict(connect_timeout_s=0)):
        with pytest.raises(ValueError):
            LinkConfig(**bad)


async def test_link_set_round_trip_p50_under_30ms(world):
    _, _, _, make, serve_unix, _ = world
    await serve_unix()
    t = await make()
    rtts = []
    for i in range(50):
        t0 = time.perf_counter()
        [r] = await t.set_props([PropValue(PropKey("5001", 2, 1), bool(i % 2))])
        rtts.append((time.perf_counter() - t0) * 1000)
        assert r.code == 0
    assert statistics.median(rtts) < 30


async def test_bench_smoke():
    from .bench import run
    res = await run(30)
    assert set(res) == {"link-unix", "link-tcp", "mqtt-confirmed", "mqtt-published"}
    assert statistics.median(res["link-unix"]) < 30 and statistics.median(res["link-tcp"]) < 30


async def test_link_resolves_xh_node_id_and_rejects_readonly_writes(world):
    from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue
    from unihome.transports.base import NotSupported
    from unihome.transports.xiaomihub.protocol import node_id_for_did

    _, _, _, make, serve_unix, _ = world
    await serve_unix()
    t = await make()
    try:
        nid = node_id_for_did("888001")
        t._set_devices([[99, nid, "yeelink.light.nl1", "Night", "ble", True, {"writable": False}]])
        assert t._resolve("888001") == nid
        assert t._devs[nid].extra["node_id"] == nid
        with pytest.raises(NotSupported):
            await t.set_props([PropValue(PropKey("888001", 2, 1), True)])
        with pytest.raises(NotSupported):
            await t.call_action(ActionCall("888001", 2, 1))
        # Early DEVICES event from outer bus records real DIDs for fallback seeding
        t._on_outer_devices(("cloud_http", [DeviceInfo(did="888002", model="m")]))
        assert "888002" in t._known_dids
    finally:
        await t.stop()


async def test_sleeping_blt_sensor_stays_reachable_while_bridge_online(world):
    _, _, _, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    srv.add("blt.3.sleep1", "lumi.flood.bmcn01", name="leak", protocol="ble", writable=False)
    srv.inject_devices()
    assert await until(lambda: t.can_reach("blt.3.sleep1"))
    srv.inject_avail("blt.3.sleep1", False)
    assert await until(lambda: t._devs["blt.3.sleep1"].online is False)
    # Sleeping passive BLE sensor stays locally reachable while bridge is healthy
    assert t.can_reach("blt.3.sleep1") is True
    srv.inject_bridge(False)
    assert await until(lambda: not t.can_reach("blt.3.sleep1"))


async def test_link_set_excluded_skips_reachability_and_pushes_and_prunes_cache(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    assert t.can_reach("5001") and t.can_reach("5002")

    t.set_excluded(["5001"])
    assert not t.can_reach("5001")
    assert not t.can_reach(P.node_id_for_did("5001"))
    assert t.can_reach("5002")

    before_props = len(rig.props)
    before_events = len(rig.events)
    srv.inject_props("5001", {(2, 1): True})
    srv.inject_event("5001", 3, 1, [{"piid": 1, "value": 9}])
    srv.inject_props("5002", {(90, 1): 19.5})
    assert await until(lambda: any(p.key == PropKey("5002", 90, 1) and p.value == 19.5 for p in rig.props))
    assert not any(p.key.did == "5001" for p in rig.props[before_props:])
    assert not any(e.did == "5001" for e in rig.events[before_events:])

    # Un-excluding restores reachability and pushes
    t.set_excluded([])
    assert t.can_reach("5001")
    srv.inject_props("5001", {(2, 1): False})
    assert await until(lambda: any(p.key == PropKey("5001", 2, 1) and p.value is False for p in rig.props))

    # Removing device in snapshot prunes _cache
    t._cache[("stale_did", 2, 1)] = (True, 1.0)
    t._set_devices([[1, "5001", "xiaomi.switch.t1", "lamp", "mesh", True]])
    assert ("stale_did", 2, 1) not in t._cache


async def test_call_action_maps_inactive_and_unknown_errors_to_not_supported(world, monkeypatch):
    from unihome.transports.xiaomihub.link.client import LinkRemoteError

    _, _, _, make, serve_unix, _ = world
    await serve_unix()
    t = await make()
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall("unknown_did", 2, 1, ()))

    async def _fail_inactive(*_a, **_kw):
        raise LinkRemoteError(5, "mesh command handler inactive")

    monkeypatch.setattr(t._client, "request", _fail_inactive)
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall("5001", 2, 1, ()))

    async def _fail_readonly_code(*_a, **_kw):
        raise LinkRemoteError(-4003, "ro")

    monkeypatch.setattr(t._client, "request", _fail_readonly_code)
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall("5001", 2, 1, ()))


async def test_graceful_bye_failover_does_not_increment_errors(world):
    from unihome.transports.xiaomihub.link import codec as link_codec

    _, _, _, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make(link_kw=dict(mqtt_fallback=True))
    assert t.channel == "link-unix"
    err_before = t.health.errors
    for s in list(srv._servers):
        s.close()
    for sess in list(srv.sessions):
        sess.w.write(link_codec.encode_frame(link_codec.BYE, 0))
        await sess.w.drain()
    assert await until(lambda: t.channel == "mqtt")
    assert t.health.errors == err_before


async def test_link_siid0_eid_updates_has_pushed_key(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()
    srv.add("blt.3.temp1", "miaomiaoce.sensor_ht.t2", name="Temp", protocol="ble", writable=False)
    srv.inject_devices()
    assert await until(lambda: t.can_reach("blt.3.temp1"))
    # EID 0x1004 = temperature 22.8 C (little-endian int16 228 -> e400) -> decoded (2, 1)
    srv.inject_props("blt.3.temp1", {(0, 0x1004): "e400"})
    assert await until(lambda: any(p.key == PropKey("blt.3.temp1", 2, 1) and p.value == 22.8 for p in rig.props))
    assert t.has_pushed_key("blt.3.temp1", 2, 1) is True


async def test_start_idempotent_when_link_disabled(world):
    _, _, _, make, _, _ = world
    t = await make(link_kw={"enabled": False})
    unsub_first = t._unsub
    fb_first = t._fb_task
    assert unsub_first is not None
    assert await until(lambda: t.channel == "mqtt")
    await t.start()
    assert t._unsub is unsub_first
    assert t._fb_task is fb_first


async def test_link_skips_stateless_siid0_snapshot_replay_but_processes_live_pushes(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    srv.add("blt.3.btn1", "lumi.remote.b186acn01", name="Button", protocol="ble", writable=False)
    # Seed a stateless siid=0 MiBeacon event (0x4A0C button press) in the SUB snapshot
    srv.devices["blt.3.btn1"].props[(0, 0x4A0C)] = "01"
    t = await make()
    assert t.channel == "link-unix"
    assert ("blt.3.btn1", 0, 0x4A0C) not in t._cache
    assert not [e for e in rig.events if e.did == "blt.3.btn1"]

    # Live siid=0 push frame still emits the button event normally
    srv.inject_props("blt.3.btn1", {(0, 0x4A0C): "01"})
    assert await until(lambda: any(e.did == "blt.3.btn1" for e in rig.events))
    assert ("blt.3.btn1", 0, 0x4A0C) not in t._cache

    # Reconnect must not replay the live event either
    before_events = len(rig.events)
    t._activate_link()
    assert len(rig.events) == before_events


async def test_link_push_capabilities_for_ble_vs_mesh_and_reconnect_reset(world):
    _, _, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    t = await make()

    # 1. Offline blt.* with no props/events -> push-only, reachable while bridge online, not verified
    srv.add("blt.3.sleep_off", "miaomiaoce.sensor_ht.t2", name="SleepOff", protocol="ble", writable=False).online = False
    srv.add("blt.3.sleep_on", "miaomiaoce.sensor_ht.t2", name="SleepOn", protocol="ble", writable=False).online = True
    srv.inject_devices()
    assert await until(lambda: t.can_reach("blt.3.sleep_off") and t.can_reach("blt.3.sleep_on"))

    assert t.can_reach("blt.3.sleep_off") is True
    assert t.is_push_only_read("blt.3.sleep_off") is True
    assert t.has_push("blt.3.sleep_off") is False
    assert t.has_verified_push("blt.3.sleep_off") is False

    # 2. Online blt.* with no props/events yet -> has_push=True, has_verified_push=False
    assert t.is_push_only_read("blt.3.sleep_on") is True
    assert t.has_push("blt.3.sleep_on") is True
    assert t.has_verified_push("blt.3.sleep_on") is False

    # 3. Prop arrives on online blt.* -> has_verified_push=True; C.AVAIL False drops verified while can_reach stays True
    srv.inject_props("blt.3.sleep_on", {(90, 1): 23.4})
    assert await until(lambda: t.has_verified_push("blt.3.sleep_on"))
    srv.inject_avail("blt.3.sleep_on", False)
    assert await until(lambda: t._devs["blt.3.sleep_on"].online is False)
    assert t.can_reach("blt.3.sleep_on") is True
    assert t.has_verified_push("blt.3.sleep_on") is False

    # 4. Event-only push also verifies an online blt.* device
    srv.add("blt.3.btn_ev", "lumi.remote.b186acn01", name="BtnEv", protocol="ble", writable=False).online = True
    srv.inject_devices()
    assert await until(lambda: "blt.3.btn_ev" in t._devs)
    assert t.has_verified_push("blt.3.btn_ev") is False
    srv.inject_event("blt.3.btn_ev", 6, 1, [{"action": "single"}])
    assert await until(lambda: t.has_verified_push("blt.3.btn_ev"))

    # 5. Mains mesh device -> is_push_only_read=False, has_push=True, has_verified_push=True
    assert t.is_push_only_read("5001") is False
    assert t.has_push("5001") is True
    assert t.has_verified_push("5001") is True

    # 6. set_excluded prunes _pushed_keys and _pushed_event_dids
    srv.inject_avail("blt.3.sleep_on", True)
    assert await until(lambda: t.has_verified_push("blt.3.sleep_on"))
    t.set_excluded(["blt.3.sleep_on", "blt.3.btn_ev"])
    assert "blt.3.sleep_on" not in t._pushed_keys
    assert "blt.3.btn_ev" not in t._pushed_event_dids
    t.set_excluded([])

    # 7. Fresh C.SUB snapshot clears stale pushed event/key state
    srv.inject_event("blt.3.btn_ev", 6, 1, [{"action": "double"}])
    assert await until(lambda: "blt.3.btn_ev" in t._pushed_event_dids)
    t._apply_snapshot({
        "bridge_online": True,
        "devices": [
            [1, "5001", "xiaomi.switch.t1", "lamp", "mesh", True],
            [2, "blt.3.btn_ev", "lumi.remote.b186acn01", "BtnEv", "ble", True],
        ],
        "props": [],
    })
    assert "blt.3.btn_ev" not in t._pushed_event_dids
    assert t.has_verified_push("blt.3.btn_ev") is False
    del rig


async def test_xiaomihub_unconfirmed_snapshot_does_not_override_cloud_offline():
    import time
    from unihome.core.hub import Hub
    from unihome.router.router import TransportRouter
    from unihome.transports.xiaomihub.link import codec as C

    bus = EventBus()
    router = TransportRouter([], bus)
    hub = Hub(bus, router)
    hub.start()
    t = LinkedXiaomiHubTransport(bus)
    t._active = "link"
    t._apply_snapshot({
        "bridge_online": True,
        "devices": [
            [1, "1089505014", "giot.plug.v6shsm", "Plug", "mesh", True],
        ],
        "props": [],
    })
    assert t.is_device_confirmed_online("1089505014") is False
    t._emit_devices()
    bus.publish(busmod.AVAILABILITY, busmod.AvailEvent("1089505014", True, TransportKind.XIAOMIHUB, origin=t))

    # Cloud reports offline -> unconfirmed xiaomihub snapshot True must NOT override it
    cloud_origin = object()
    bus.publish(busmod.AVAILABILITY, busmod.AvailEvent("1089505014", False, TransportKind.CLOUD_HTTP, origin=cloud_origin))
    assert hub.device("1089505014").online is False

    # Live prop push from xiaomihub confirms online and flips Hub back to True
    t._dispatch_push(C.PROPS, [[1, 2, 1, False]], time.monotonic())
    assert t.is_device_confirmed_online("1089505014") is True
    assert hub.device("1089505014").online is True

    # Live C.AVAIL False drops confirmation and Hub marks offline again
    t._dispatch_push(C.AVAIL, [[1, False]], time.monotonic())
    assert t.is_device_confirmed_online("1089505014") is False
    assert hub.device("1089505014").online is False

    # Live C.AVAIL True re-confirms online
    t._dispatch_push(C.AVAIL, [[1, True]], time.monotonic())
    assert t.is_device_confirmed_online("1089505014") is True
    assert hub.device("1089505014").online is True
    hub.stop()


async def test_cloud_http_syncs_avail_from_offline_codes_and_recovery():
    from unihome.core.types import DeviceInfo, PropKey, PropValue
    from unihome.transports.base import DEVICE_OFFLINE_CODES
    from unihome.transports.cloud.http_transport import CloudHttpTransport

    bus = EventBus()
    events: list[Any] = []
    bus.subscribe(busmod.AVAILABILITY, events.append)
    off_code = next(iter(DEVICE_OFFLINE_CODES))

    class _Api:
        max_batch = 10

        def __init__(self) -> None:
            self.code = off_code

        async def open(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def device_list(self):
            return [DeviceInfo(did="1089505014", model="giot.plug.v6shsm", online=True)]

        async def prop_get(self, keys, source):
            return [PropValue(k, None if self.code else True, self.code, source=source) for k in keys]

        async def prop_set(self, values, source):
            return [PropValue(v.key, v.value, self.code, source=source) for v in values]

    api = _Api()
    tr = CloudHttpTransport(bus, api, list_on_start=False, initial_devices=await api.device_list(), refresh_interval_s=0)
    await tr.get_props([PropKey("1089505014", 2, 1)])
    assert tr.devices["1089505014"].online is False
    assert events[-1] == ("1089505014", False, TransportKind.CLOUD_HTTP)

    # Cached cloud get_props returning code=0 must NOT flip an offline device back online.
    api.code = 0
    await tr.get_props([PropKey("1089505014", 2, 1)])
    assert tr.devices["1089505014"].online is False
    assert len(events) == 1

    # Active write ACK (set_props code=0) DOES prove reachability and restores online.
    await tr.set_props([PropValue(PropKey("1089505014", 2, 1), True)])
    assert tr.devices["1089505014"].online is True
    assert events[-1] == ("1089505014", True, TransportKind.CLOUD_HTTP)
    await tr.stop()


