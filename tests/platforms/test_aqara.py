from __future__ import annotations

import json
import logging

import pytest

from unihome.core.bus import AVAILABILITY, PROP
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.platforms import DiscoveryContext, PlatformRegistry, ServiceInfo, build_platform_transports
from unihome.platforms.aqara import (
    AqaraCloudTransport,
    AqaraLanConfig,
    AqaraLanTransport,
    AqaraPlatform,
    LumiLanConverter,
    lan_key,
)
from unihome.platforms.aqara.catalog import lan_model_index
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.gateway_root import GatewayRootTransport

from .conftest import FAKE_PASSWORD, FAKE_TOKEN, HUB_IP, HUB_SID, FakeLanHub, FakeMqttClient

HT = "lumi.158d0000aa01"
PLUG = "lumi.158d0000bb02"


@pytest.fixture
def aqara():
    return AqaraPlatform()


# ---------------------------------------------------------------- catalog

def test_catalog_has_all_requested_hub_families(aqara):
    fams = {m.family for m in aqara.catalog().hubs()}
    assert {"M1S", "M2", "M3", "E1", "G2H", "G3"} <= fams
    assert aqara.catalog().get("lumi.camera.gwpagl01").family == "G3"
    assert "rooted" in aqara.catalog().get("lumi.gateway.aqcn02").transports
    reg = PlatformRegistry()
    reg.register(aqara)   # validates every catalog reference
    assert reg.converter_for("lumi.gateway.aqcn02").name == "lumi_zigbee"
    assert reg.converter_for("lumi.weather").name == "lumi_lan"


# ---------------------------------------------------------------- LAN codec

def test_lan_key_matches_aes_cbc_vector():
    # independent reference: AES-128-CBC(key, fixed IV) of one 16-byte block
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    iv = bytes.fromhex("17996d093d28ddb3ba695a2e6f58562e")
    enc = Cipher(algorithms.AES(FAKE_PASSWORD.encode()), modes.CBC(iv)).encryptor()
    want = (enc.update(FAKE_TOKEN.encode()) + enc.finalize()).hex()
    assert lan_key(FAKE_PASSWORD, FAKE_TOKEN) == want and len(want) == 32
    with pytest.raises(ValueError):
        lan_key("short", FAKE_TOKEN)


def test_lan_converter_v1_v2_and_events(aqara):
    conv = LumiLanConverter(lan_model_index(aqara.catalog()))
    props, _ = conv.decode({"cmd": "report", "model": "weather.v1", "sid": "s1",
                            "data": json.dumps({"temperature": "2150", "humidity": "5000",
                                                "pressure": "100600", "mystery": 1})})
    got = {(p.key.siid, p.key.piid): p.value for p in props}
    assert got == {(2, 1): 21.5, (2, 2): 50.0, (2, 3): 100600}
    assert props[0].key.did == "lumi.s1"
    props, _ = conv.decode({"cmd": "report", "model": "plug", "sid": "s2",
                            "params": [{"channel_0": "on"}, {"load_power": 4.5}]})
    assert {(p.key.siid, p.key.piid): p.value for p in props} == {(2, 1): True, (3, 1): 4.5}
    props, events = conv.decode({"cmd": "report", "model": "switch", "sid": "s3",
                                 "data": '{"status":"double_click"}'})
    assert props == [] and (events[0].siid, events[0].eiid) == (2, 2)
    _, events = conv.decode({"cmd": "report", "model": "sensor_motion.aq2", "sid": "s4",
                             "data": '{"status":"motion"}'})
    assert events[0].did == "lumi.s4"
    assert conv.decode(b"not json") == ([], [])
    assert conv.decode({"cmd": "whois"}) == ([], [])


# ---------------------------------------------------------------- LAN transport

def _lan(bus, aqara, hub, **kw):
    cfg = AqaraLanConfig(host=HUB_IP, password=kw.pop("password", FAKE_PASSWORD),
                         proto=hub.proto, timeout=0.3, **kw)
    return AqaraLanTransport(bus, cfg, converter=aqara.converters()["lumi_lan"], sock=hub)


@pytest.mark.parametrize("proto", ["1", "2"])
async def test_lan_start_read_and_write(bus, aqara, proto):
    hub = FakeLanHub(proto=proto)
    t = _lan(bus, aqara, hub)
    seen = []
    bus.subscribe(PROP, seen.append)
    await t.start()
    assert t.health.connected and t.hub_sid == HUB_SID and t.token == FAKE_TOKEN
    devs = {d.did: d for d in await t.list_devices()}
    assert devs[HT].model == "lumi.sensor_ht" and devs[PLUG].model == "lumi.plug"
    assert devs[HT].extra["lan_attrs"]["voltage"] == 3005
    assert t.can_reach(PLUG) and not t.can_reach("lumi.zzz")
    [temp, hum, miss] = await t.get_props([PropKey(HT, 2, 1), PropKey(HT, 2, 2), PropKey(HT, 9, 9)])
    assert (temp.value, hum.value, miss.code) == (23.5, 45.2, -1)
    assert any(p.key == PropKey(PLUG, 2, 1) and p.value is False for p in seen)

    [res] = await t.set_props([PropValue(PropKey(PLUG, 2, 1), True)])
    assert res.code == 0 and res.value is True
    write = [m for m, _ in hub.sent if m["cmd"] == "write"][-1]
    if proto == "2":
        assert write["params"] == [{"channel_0": "on"}] and len(write["key"]) == 32
    else:
        assert json.loads(write["data"])["status"] == "on"
    assert all(addr == (HUB_IP, 9898) for _, addr in hub.sent)
    await t.stop()
    assert hub.closed and not t.health.connected


async def test_lan_bad_key_reports_error_code(bus, aqara):
    hub = FakeLanHub(password="OTHERPASSWORD000")
    t = _lan(bus, aqara, hub)
    await t.start()
    [res] = await t.set_props([PropValue(PropKey(PLUG, 2, 1), True)])
    assert res.code == -1


async def test_lan_readonly_without_password_and_unwritable(bus, aqara):
    hub = FakeLanHub()
    t = _lan(bus, aqara, hub, password=None)
    await t.start()
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(PropKey(PLUG, 2, 1), True)])
    t.config.password = FAKE_PASSWORD
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(PropKey(HT, 2, 1), 20)])
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall(PLUG, 2, 1))


async def test_lan_push_heartbeat_and_foreign_hub_ignored(bus, aqara):
    hub = FakeLanHub()
    t = _lan(bus, aqara, hub)
    avail, props = [], []
    bus.subscribe(AVAILABILITY, avail.append)
    bus.subscribe(PROP, props.append)
    await t.start()
    hub.push({"cmd": "heartbeat", "model": "gateway", "sid": HUB_SID, "token": "NEWTOKEN00000000"})
    assert t.token == "NEWTOKEN00000000"
    hub.push({"cmd": "heartbeat", "model": "gateway", "sid": "otherhub", "token": "EVILTOKEN0000000"},
             ip="10.99.0.77")
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'},
             ip="10.99.0.77")
    assert t.token == "NEWTOKEN00000000" and "lumi.cafe01" not in t.devices
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'})
    assert t.devices["lumi.cafe01"].model == "lumi.sensor_magnet"
    assert props[-1].value is False and props[-1].source is TransportKind.MIIO_LAN
    assert ("lumi.cafe01", True, TransportKind.MIIO_LAN) in avail


async def test_lan_timeout_keeps_transport_connecting(bus, aqara):
    # A silent hub no longer fails start(): the list is retried in the background.
    hub = FakeLanHub(silent=True)
    t = _lan(bus, aqara, hub)
    await t.start()
    assert t.health.state == "connecting" and not t.health.connected
    assert t.health.errors == 1 and not hub.closed
    [miss] = await t.get_props([PropKey(HT, 2, 1)])
    assert miss.code == -1
    await t.stop()
    assert hub.closed
    with pytest.raises(TransportError):
        await t.get_props([PropKey(HT, 2, 1)])


def test_lan_password_never_in_repr_or_logs(bus, aqara, caplog):
    caplog.set_level(logging.DEBUG)
    t = _lan(bus, aqara, FakeLanHub())
    assert FAKE_PASSWORD not in repr(t.config)
    assert FAKE_PASSWORD not in caplog.text


# ---------------------------------------------------------------- rooted

async def test_rooted_via_builder_uses_gateway_root(bus, aqara):
    reg = PlatformRegistry()
    reg.register(aqara)
    mqtt = FakeMqttClient()
    rep = build_platform_transports(reg, {"aqara": {"transports": {"rooted": {
        "host": "10.99.0.9", "did": "hub.e1", "model": "lumi.gateway.aqcn02",
        "mqtt_client": mqtt, "devices": [{"did": "lumi.158d00ff", "model": "lumi.weather"}]}}}}, bus)
    assert not rep.errors
    [built] = rep.transports
    t = built.transport
    assert isinstance(t, GatewayRootTransport) and built.priority == 20
    await t.start()
    assert "zigbee/send" in mqtt.subscribed
    devs = {d.did: d for d in await t.list_devices()}
    assert devs["hub.e1"].name == "Aqara Hub E1"
    seen = []
    bus.subscribe(PROP, seen.append)
    mqtt.feed("zigbee/send", {"cmd": "report", "did": "lumi.158d00ff",
                              "mi_spec": [{"siid": 2, "piid": 1, "value": 21.5}]})
    assert seen[0].value == 21.5
    await t.call_action(ActionCall("lumi.158d00ff", 5, 1))
    assert mqtt.published[-1][0] == "zigbee/recv"


def test_lumi_zigbee_converter_roundtrip(aqara):
    conv = aqara.converters()["lumi_zigbee"]
    props, events = conv.decode({"cmd": "report", "did": "lumi.x",
                                 "mi_spec": [{"siid": 3, "piid": 2, "value": 1}],
                                 "mi_spec_event": [{"siid": 4, "eiid": 1}]})
    assert props[0].key == PropKey("lumi.x", 3, 2) and events[0].eiid == 1
    assert json.loads(conv.encode_set("lumi.x", [PropValue(PropKey("lumi.x", 2, 1), True)]))["cmd"] == "write"


# ---------------------------------------------------------------- cloud

class FakeCloud:
    def __init__(self):
        self.writes = []

    async def list_devices(self):
        return [{"did": "lumi.c1", "model": "lumi.plug", "name": "Plug", "online": True}]

    async def read(self, did, rids):
        return {r: 1 for r in rids}

    async def write(self, did, values):
        self.writes.append((did, dict(values)))
        return {r: 0 for r in values}


async def test_cloud_stub_and_fake_api(bus, aqara):
    stub = aqara.transport_spec("cloud").factory(bus, {}, None)
    await stub.start()
    assert stub.health.state == "waiting_login" and not stub.can_reach("lumi.c1")
    with pytest.raises(NotSupported):
        await stub.get_props([PropKey("lumi.c1", 2, 1)])

    api = FakeCloud()
    t = aqara.transport_spec("cloud").factory(
        bus, {"res_maps": {"lumi.plug": {"4.1.85": (2, 1)}}}, {"aqara_cloud": lambda: api})
    assert isinstance(t, AqaraCloudTransport)
    await t.start()
    assert t.can_reach("lumi.c1")
    [v, miss] = await t.get_props([PropKey("lumi.c1", 2, 1), PropKey("lumi.c1", 9, 9)])
    assert (v.value, miss.code) == (1, -1)
    [ok, bad] = await t.set_props([PropValue(PropKey("lumi.c1", 2, 1), 0),
                                   PropValue(PropKey("lumi.c1", 7, 7), 0)])
    assert ok.code == 0 and bad.code == -4004
    assert api.writes == [("lumi.c1", {"4.1.85": 0})]


def test_lan_factory_takes_password_from_provider(bus, aqara):
    class P:
        def aqara_lan_password(self, host):
            return FAKE_PASSWORD if host == HUB_IP else None
    t = aqara.transport_spec("lan").factory(bus, {"host": HUB_IP, "socket": FakeLanHub()}, P())
    assert t.config.password == FAKE_PASSWORD


# ---------------------------------------------------------------- discovery

async def test_discovery_passive_and_active(aqara):
    async def browse(stype, timeout):
        if stype == "_aqara._tcp.local.":
            return [ServiceInfo(stype, "Aqara-Hub-E1-1234", "10.99.0.9", 443,
                                {"model": "lumi.gateway.aqcn02"})]
        if stype == "_hap._tcp.local.":
            return [ServiceInfo(stype, "Some TV", "10.99.0.20", 8080, {"md": "TV"}),
                    ServiceInfo(stype, "Aqara Hub-ABCD", "10.99.0.21", 8080,
                                {"md": "lumi.gateway.aqhm01"})]
        return []

    hub = FakeLanHub()

    def sock_factory():
        orig = hub.send

        async def send(msg, addr):
            await orig(msg, addr)
            if msg["cmd"] == "whois":
                hub.push({"cmd": "iam", "ip": "10.99.0.30", "port": "9898", "sid": "abc",
                          "model": "gateway", "proto_version": "1.1.2"}, ip="10.99.0.30")
        hub.send = send
        return hub

    ctx = DiscoveryContext(browse=browse, timeout=0.01,
                           hosts=[{"host": "10.99.0.40", "model": "lumi.camera.gwagl02"},
                                  {"host": "10.99.0.41", "platform": "other"}],
                           extra={"aqara_lan_socket": sock_factory})
    hubs = {h.host: h for h in await aqara.discover(ctx)}
    assert set(hubs) == {"10.99.0.9", "10.99.0.21", "10.99.0.40"}
    assert hubs["10.99.0.9"].transports == ("rooted", "cloud")
    assert hubs["10.99.0.21"].model == "lumi.gateway.aqhm01"
    assert hub.sent == []            # active discovery did not run

    ctx.allow_active = True
    hubs = {h.host: h for h in await aqara.discover(ctx)}
    assert hubs["10.99.0.30"].did == "lumi.abc" and hubs["10.99.0.30"].transports == ("lan",)
    assert hub.sent[0][1] == ("224.0.0.50", 4321) and hub.closed


async def test_udp_socket_loopback_only():
    import asyncio

    from unihome.platforms.aqara.lan import UdpLanSocket
    s = UdpLanSocket("127.0.0.1", 0, join_multicast=False)
    got = asyncio.get_running_loop().create_future()
    s.on_message(lambda m, a: got.done() or got.set_result((m, a)))
    await s.open()
    port = s._transport.get_extra_info("sockname")[1]
    await s.send({"cmd": "ping"}, ("127.0.0.1", port))
    msg, addr = await asyncio.wait_for(got, 1)
    assert msg == {"cmd": "ping"} and addr[0] == "127.0.0.1"
    await s.close()
