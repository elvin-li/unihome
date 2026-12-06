"""Regression tests for Lane 2 (r15-transports): stack, central_mips, gateway_root, miio_lan, ble, xiaomihub."""
from __future__ import annotations

import asyncio
import json
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from unihome.ble import BleAdapter, BleKeyInfo, CachedKeyProvider
from unihome.ble.mibeacon import build_frame
from unihome.ble.sources import HaBluetoothSource
from unihome.core.bus import AVAILABILITY, PROP, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.stack import (
    Providers,
    ServiceRecord,
    StackParts,
    _is_miio_lan_candidate,
    _miio_lan_candidates,
    build_stack,
)
from unihome.transports.base import NotSupported
from unihome.transports.central_mips.ssh_bridge import CentralSshBridge
from unihome.transports.central_mips.transport import CentralMipsTransport
from unihome.transports.gateway_root import create_transport as create_gw_transport
from unihome.transports.gateway_root.control import ZIGBEE_TOPIC, plan as gw_plan
from unihome.transports.gateway_root.converters import ble as gw_ble
from unihome.transports.gateway_root.converters import catalog as gw_catalog
from unihome.transports.gateway_root.converters import semantics as gw_sem
from unihome.transports.gateway_root.converters import zigbee as gw_zigbee
from unihome.transports.gateway_root.mqtt_bridge import (
    DEFAULT_SUB_TOPICS,
    DEFAULT_ZIGBEE_SEND,
    GatewayRootConfig,
    GatewayRootTransport,
)
from unihome.transports.miio_lan import (
    BATCH,
    AdaptivePoller,
    MiioLanTransport,
    create_transport as create_miio_transport,
)
from unihome.transports.miio_lan.protocol import Codec, header16, parse_hello_reply
from unihome.transports.xiaomihub import create_transport as create_xhub_transport
from unihome.transports.xiaomihub.link import LinkedXiaomiHubTransport

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.core import stack_adapter  # noqa: E402
from tests.gwroot.conftest import FakeMqttClient  # noqa: E402
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice  # noqa: E402

MAC = "A4:C1:38:11:22:33"
KEY = bytes(range(16))
TH = struct.pack("<HBhH", 0x100D, 4, 254, 482)
VALID_TOKEN = "0123456789abcdef0123456789abcdef"


class _Tokens:
    def __init__(self, devices=(), session=None):
        self._devices = list(devices)
        self._session = session

    def devices(self):
        return self._devices

    def cloud(self):
        return self._session


# ------------------------------------------------------------------ 1. stack & stack_adapter


def test_token_only_miio_candidates_and_create_transport():
    good = DeviceInfo(did="123456", model="hfjh.fishbowl.m100", ip=None, token=VALID_TOKEN, extra={"pid": 0})
    good_pid_23 = DeviceInfo(did="123457", model="yeelink.light.v1", ip=None, token=VALID_TOKEN, extra={"pid": "23"})
    good_no_pid = DeviceInfo(did="123458", model="m.dev.v1", ip=None, token=VALID_TOKEN)
    # 3+ token-only devices must NOT trigger ip_counts[None] > 2 collision filtering
    cands = _miio_lan_candidates([good, good_pid_23, good_no_pid])
    assert [d.did for d in cands] == ["123456", "123457", "123458"]

    # Rejections for ip=None
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token="0" * 32))
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token="f" * 32))
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token="zz" * 16))
    assert not _is_miio_lan_candidate(DeviceInfo(did="notnum", model="m", ip=None, token=VALID_TOKEN))
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token=VALID_TOKEN, parent_did="99"))
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token=VALID_TOKEN, protocol="mesh"))
    assert not _is_miio_lan_candidate(DeviceInfo(did="1", model="m", ip=None, token=VALID_TOKEN, extra={"pid": 6}))

    t = create_miio_transport(TransportKind.MIIO_LAN, EventBus(), {}, Providers(tokens=_Tokens([good])))
    assert [d.did for d in t._configured] == ["123456"]


async def test_uncertified_central_hub_cloud_probed_and_exposed_in_snapshot():
    devs = [DeviceInfo(did="901", model="xiaomi.gateway.hub1", name="MainHub", ip="192.0.2.55", token=VALID_TOKEN)]

    async def probe(host, port, _timeout):
        return (host, port) == ("192.0.2.55", 8883)

    prov = Providers(tokens=_Tokens(devs), cert=SimpleNamespace(central_cert=lambda: None), probe=probe)
    st = await build_stack({}, EventBus(), prov, parts=StackParts(ble_factory=lambda *a: None))
    cst = st.status[TransportKind.CENTRAL_MIPS]
    assert cst.enabled is False
    assert "certificate missing" in cst.reason
    assert cst.extra_hubs == [{"name": "MainHub", "host": "192.0.2.55", "port": 8883}]
    row = next(r for r in st.snapshot()["transports"] if r["kind"] == "central_mips")
    assert row["extra_hubs"] == [{"name": "MainHub", "host": "192.0.2.55", "port": 8883}]


async def test_central_hub_deduplication_by_host_prefers_mdns_over_18883(monkeypatch):
    browser = stack_adapter.DiscoveredCentralHubs([{"host": "192.0.2.40", "port": 18883, "name": "Manual"}])

    async def fake_zc(_stype, _timeout):
        return [ServiceRecord("HubMDNS", "192.0.2.40", 8883)]

    monkeypatch.setattr(browser, "_from_ha_zeroconf", fake_zc)
    recs = await browser.browse("_miot-central._tcp.local.", 0.2)
    assert recs == [ServiceRecord("HubMDNS", "192.0.2.40", 8883)]

    # Stack also deduplicates duplicate hubs returned by a custom browser
    class _DupBrowser:
        async def browse(self, _stype, timeout=3.0):
            return [
                ServiceRecord("Manual", "192.0.2.40", 18883),
                ServiceRecord("mDNS", "192.0.2.40", 8883),
            ]

    built: list[dict] = []
    prov = Providers(
        zeroconf=_DupBrowser(),
        cert=SimpleNamespace(central_cert=lambda: "BUNDLE"),
        probe=lambda *_a: asyncio.sleep(0, result=False),
    )
    st = await build_stack(
        {},
        EventBus(),
        prov,
        parts=StackParts(
            factories={TransportKind.CENTRAL_MIPS: lambda ctx: built.append(ctx.options) or SimpleNamespace(
                kind=TransportKind.CENTRAL_MIPS, start=lambda: None, stop=lambda: None, can_reach=lambda _d: False
            )},
            ble_factory=lambda *a: None,
        ),
    )
    assert len(built) == 1
    assert built[0]["hubs"] == [{"name": "mDNS", "host": "192.0.2.40", "port": 8883}]
    assert len([t for t in st.transports if t.kind is TransportKind.CENTRAL_MIPS]) == 1


def test_stack_adapter_options_providers_and_preload():
    opts = stack_adapter.to_stack_options({
        "central_client_id": "999888",
        "central_ssh": {"enabled": False, "host": "10.0.0.2"},
        "transports": {
            "gateway_root": {"enabled": True, "priority": 5, "options": {"cache_ttl": 12}},
        },
        "ble_local_radio": True,
        "ble_publish_rssi": True,
        "ble": {"accept_unknown_plain": True, "dedup_window": 32},
    })
    assert opts["transports"]["central_mips"]["options"]["client_id"] == "999888"
    assert "ssh" not in opts["transports"]["central_mips"]["options"]
    assert opts["transports"]["gateway_root"] == {"enabled": True, "priority": 5, "options": {"cache_ttl": 12}}
    assert opts["ble"]["local_radio"] is True
    assert opts["ble"]["publish_rssi"] is True
    assert opts["ble"]["accept_unknown_plain"] is True
    assert opts["ble"]["dedup_window"] == 32

    api_sentinel = object()
    acct = SimpleNamespace(key_provider=lambda: None, aqara_cloud_api=lambda: api_sentinel)
    prov = stack_adapter.make_providers(account=acct, options={}, spec_loader=None)
    assert prov.aqara_cloud() is api_sentinel

    stack_adapter._preload_sync_resources()
    assert gw_catalog.load.cache_info().currsize >= 1


# ------------------------------------------------------------------ 2. central_mips


async def test_central_mips_persists_fallback_port_and_uses_fast_idle_probe_timeout(monkeypatch):
    t = CentralMipsTransport(EventBus(), {"host": "192.0.2.10", "port": 18883})
    connect_ports: list[int] = []

    class _FakeMqtt:
        def __init__(self, *_a, **_kw):
            self.connected = False
            self.receive_maximum = 32
            self.peer_cert = None
            self.peer_cert_der = None

        async def connect(self, _host, port, **_kw):
            connect_ports.append(port)
            if port == 18883:
                from unihome.transports.central_mips.mqtt import MqttError
                raise MqttError("refused")
            self.connected = True

        async def subscribe(self, _filters):
            return [0]

        async def ping(self, timeout=2.0):
            return 1.0

        async def disconnect(self):
            self.connected = False

    monkeypatch.setattr("unihome.transports.central_mips.transport.MqttClient", _FakeMqtt)
    monkeypatch.setattr("unihome.transports.central_mips.transport.build_ssl_context_with_pin", lambda b: (None, None))
    monkeypatch.setattr("unihome.transports.central_mips.transport.cert_common_name", lambda _p: "mips.1.a.1")
    monkeypatch.setattr("unihome.transports.central_mips.transport.peer_common_name", lambda _p: "mips.1.a.1")
    monkeypatch.setattr("unihome.transports.central_mips.transport.cert_not_after", lambda _p: None)
    t.cert_provider = SimpleNamespace(get_certs=lambda: asyncio.sleep(0, result=SimpleNamespace(
        cert_pem=b"C", key_pem=b"K", ca_pem=b"A", client_id="1"
    )))

    recorded_timeouts: list[float] = []

    async def fake_request(method, payload, timeout=None, **_kw):
        recorded_timeouts.append(timeout)
        return {"devList": []}

    monkeypatch.setattr(t, "_request", fake_request)
    await t._connect_attempt()
    assert connect_ports == [18883, 8883]
    assert t._port == 8883
    assert recorded_timeouts == [3.5]


async def test_central_ssh_bridge_stop_offloads_remove_askpass(monkeypatch):
    removed: list[str] = []
    threads: list[object] = []

    async def spy_to_thread(fn, *args, **kwargs):
        threads.append(fn)
        return fn(*args, **kwargs)

    monkeypatch.setattr("unihome.transports.central_mips.ssh_bridge._remove_askpass", lambda p: removed.append(p))
    monkeypatch.setattr("unihome.transports.central_mips.ssh_bridge.asyncio.to_thread", spy_to_thread)

    br = CentralSshBridge({"enabled": True, "host": "192.0.2.1"})
    br._askpass = "/tmp/fake-askpass"
    await br.stop()
    assert removed == ["/tmp/fake-askpass"]
    assert len(threads) == 1
    assert br._askpass is None


# ------------------------------------------------------------------ 3. gateway_root


async def test_gateway_root_topics_heartbeat_offline_mesh_routing_and_config():
    assert DEFAULT_SUB_TOPICS == ("zigbee/send", "miio/report", "miio/command_ack")
    assert DEFAULT_ZIGBEE_SEND == "zigbee/recv"
    assert ZIGBEE_TOPIC == "zigbee/recv"
    assert gw_plan("pair", "192.0.2.1").steps[0].target == "zigbee/recv"

    # create_transport honors subscribe_topics & res_map and ignores None overrides
    gw_t = create_gw_transport(
        TransportKind.GATEWAY_ROOT,
        EventBus(),
        {
            "host": "192.0.2.1",
            "subscribe_topics": ["zigbee/send", "custom/topic"],
            "res_map": {"4.1.85": (2, 1)},
            "cache_ttl": None,
        },
    )
    assert gw_t.config.subscribe_topics == ("zigbee/send", "custom/topic")
    assert gw_t.config.res_map == {"4.1.85": (2, 1)}
    assert gw_t.config.cache_ttl == 30.0

    # Multi-device heartbeat + res_list + 8.0.2102 offline + mesh/numeric routing + model pass-through
    bus = EventBus()
    props: list[PropValue] = []
    avail: list[tuple] = []
    bus.subscribe(PROP, props.append)
    bus.subscribe(AVAILABILITY, avail.append)

    mqtt = FakeMqttClient()
    devs = [
        DeviceInfo(did="lumi.11", model="lumi.plug", online=True),
        DeviceInfo(did="lumi.22", model="lumi.sensor_ht", online=True),
        DeviceInfo(did="1091735761", model="lemesh.switch.sw0a02", protocol="mesh", online=True),
        DeviceInfo(did="blt.3.th", model="1371", protocol="ble", online=True),
    ]
    t = GatewayRootTransport(bus, GatewayRootConfig(host="192.0.2.1", devices=devs, set_timeout=0.05), mqtt_client=mqtt)
    await t.start()
    try:
        # Both zigbee/send and zigbee/recv accepted inbound
        await mqtt.feed("zigbee/recv", {
            "cmd": "heartbeat",
            "params": [
                {"did": "lumi.11", "res_list": [{"res_name": "4.1.85", "value": 1}]},
                {"did": "lumi.22", "res_list": [{"res_name": "8.0.2102", "value": "offline"}]},
            ],
        })
        assert any(p.key == PropKey("lumi.11", 0x10401, 85) and p.value is True for p in props)
        assert t.bridge.devices["lumi.22"].online is False
        assert any(a[0] == "lumi.22" and a[1] is False for a in avail)

        # Fallback BLE event without model emits SENSOR_SIID = 90 props
        await mqtt.feed("miio/report", {
            "method": "_async.ble_event",
            "params": {"dev": {"did": "blt.3.unknown"}, "evt": [{"eid": 0x1004, "edata": "fa00"}]},
        })
        assert any(p.key == PropKey("blt.3.unknown", 90, 1) and p.value == 25.0 for p in props)

        # Known BLE device passes model=dev.model to decode_ble_event
        await mqtt.feed("miio/report", {
            "method": "_async.ble_event",
            "params": {"dev": {"did": "blt.3.th"}, "evt": [{"eid": 0x100A, "edata": "50"}]},
        })
        assert any(p.key == PropKey("blt.3.th", 3, 1) and p.value == 80 for p in props)

        # Mesh device routes set_props & call_action via miio/command
        await t.set_props([PropValue(PropKey("1091735761", 2, 1), True)])
        assert mqtt.published[-1][0] == "miio/command"
        await t.call_action(ActionCall("1091735761", 2, 1))
        assert mqtt.published[-1][0] == "miio/command"

        # Zigbee set_props passes model=dev.model into encode_set (encoding bool 1 for lumi.plug)
        k_plug = gw_catalog.lumi_key("4.1.85")
        await t.set_props([PropValue(PropKey("lumi.11", *k_plug), False)])
        assert mqtt.published[-1][0] == "zigbee/recv"
        assert json.loads(mqtt.published[-1][1])["params"] == [{"res_name": "4.1.85", "value": 0}]
    finally:
        await t.stop()


def test_gateway_converters_semantics_catalog_and_zigbee():
    assert gw_sem.encode(gw_sem.Conv("ColorTempKelvin", "color_temp"), 4000) == 250
    assert gw_sem.encode(gw_sem.Conv("RGBColor", "rgb"), (255, 128, 1)) == (255 << 16) | (128 << 8) | 1

    c = gw_catalog.load()
    assert c.profile("lumi.sensor_wleak.v1") is c.profile("lumi.sensor_wleak.aq1")
    assert c.profile("lumi.plug.aq1") is c.profile("lumi.plug")

    # Multi-converter lumi resource (lumi.lock.aq1 13.16.85) emits all matching attrs without premature break
    res = gw_zigbee.decode_report(
        {"cmd": "heartbeat", "params": [{"did": "lumi.lk", "res_list": [{"res_name": "13.16.85", "value": 7}]}]},
        model="lumi.lock.aq1",
    )
    assert len(res) == 3

    # Fallback BLE decoder exposes SENSOR_SIID = 90
    p_fb, _ = gw_ble.decode_ble_event({
        "method": "_async.ble_event",
        "params": {"dev": {"did": "blt.3.x"}, "evt": [{"eid": 0x1019, "edata": "00"}]},
    })
    assert any(p.key == PropKey("blt.3.x", 90, 5) and p.value is True for p in p_fb)


# ------------------------------------------------------------------ 4. miio_lan


def test_miio_64bit_did_header_roundtrip():
    big_did = (0x1234 << 32) | 0xABCD0001
    hdr = header16(big_did, 777)
    r = parse_hello_reply(hdr + b"\xff" * 16)
    assert r is not None and r.did == big_did and r.stamp == 777
    c = Codec(FAKE_TOKEN)
    pkt = c.pack(big_did, 777, b'{"id":1}')
    assert c.unpack(pkt)[:2] == (big_did, 777)


async def test_miio_lan_fixes(monkeypatch):
    assert BATCH == 10
    big_did = (1 << 33) + 42
    fake = await FakeDevice.create(did=big_did)
    fake.props = {(2, p): p for p in range(1, 15)}

    bus = EventBus()
    info = DeviceInfo(
        did=str(big_did),
        model="fake.miot.v1",
        ip="127.0.0.1",
        token=FAKE_TOKEN,
        extra={"miio_port": fake.port},
    )
    t = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=0.1, retries=0, subscribe=False)
    await t.start()
    try:
        # 64-bit DID RPC + set_props <= 6 chunking
        vals = await t.get_props([PropKey(str(big_did), 2, p) for p in range(1, 12)])
        assert [v.value for v in vals] == list(range(1, 12))
        assert [len(r["params"]) for r in fake.requests if r["method"] == "get_properties"] == [10, 1]

        fake.requests.clear()
        await t.set_props([PropValue(PropKey(str(big_did), 2, p), p * 2) for p in range(1, 9)])
        assert [len(r["params"]) for r in fake.requests if r["method"] == "set_properties"] == [6, 2]

        # In-place update preserves ka_task, subscribed, last_seen, and live DHCP addr
        dev = t._devs[str(big_did)]
        ka_before = dev.ka_task
        dev.subscribed = True
        dev.last_seen = 1234.5
        t.add_device(DeviceInfo(
            did=str(big_did),
            model="fake.miot.v1",
            ip="192.0.2.250",  # stale cloud IP must not overwrite live addr
            token=FAKE_TOKEN,
            extra={"miio_port": fake.port},
        ))
        assert t._devs[str(big_did)] is dev
        assert dev.ka_task is ka_before
        assert dev.subscribed is True
        assert dev.last_seen == 1234.5
        assert dev.addr == ("127.0.0.1", fake.port)
    finally:
        await t.stop()
        fake.close()


async def test_miio_first_chunk_downsize_not_supported_and_rediscover_without_subscribe(monkeypatch):
    class _SmallBatchFake(FakeDevice):
        def datagram_received(self, data, addr):
            if len(data) > 32:
                _, _, plain = self.codec.unpack(data)
                req = json.loads(plain)
                if req.get("method") == "get_properties" and len(req.get("params") or []) > 4:
                    return
            super().datagram_received(data, addr)

    fake = await _SmallBatchFake.create(did=9001)
    fake.props = {(2, p): p for p in range(1, 13)}
    bus = EventBus()
    info = DeviceInfo(did="9001", model="fake.miot.v1", ip="127.0.0.1", token=FAKE_TOKEN, extra={"miio_port": fake.port})
    t = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=0.06, retries=0, subscribe=False, offline_after=1)
    await t.start()
    try:
        # Establish last_hello while dev.legacy is still None
        await t._hello(t._devs["9001"], 0.2)
        assert t._devs["9001"].legacy is None
        # First get_props with 12 keys (> BATCH) downsizes the initial chunk inside downsize_retried!
        vals = await t.get_props([PropKey("9001", 2, p) for p in range(1, 13)])
        assert [v.value for v in vals] == list(range(1, 13))
        assert t._devs["9001"].batch_size == 4

        # -32601 without legacy_map raises NotSupported
        fake.handle = lambda method, params: {"error": {"code": -32601, "message": "Method not found."}}
        with pytest.raises(NotSupported):
            await t.get_props([PropKey("9001", 2, 1)])

        # rediscover_stale fires on offline transition even when subscribe=False
        called = []

        async def spy_rediscover(*_a, **_kw):
            called.append(True)
            return 0

        monkeypatch.setattr(t, "rediscover_stale", spy_rediscover)
        t._last_rediscover = 0.0
        t._mark(t._devs["9001"], False, "timeout")
        await asyncio.sleep(0)
        assert called == [True]
    finally:
        await t.stop()
        fake.close()


async def test_adaptive_poller_stagger_jitter_semaphore_and_forced_guard():
    bus = EventBus()
    inflight = 0
    peak = 0

    class _SlowTransport:
        kind = TransportKind.MIIO_LAN

        def __init__(self):
            self.bus = bus

        async def get_props(self, keys):
            nonlocal inflight, peak
            inflight += 1
            peak = max(peak, inflight)
            await asyncio.sleep(0.02)
            inflight -= 1
            return [PropValue(k, 1, 0, source=self.kind) for k in keys]

    p = AdaptivePoller(_SlowTransport(), min_interval=0.05, max_interval=1.0, factor=2.0)
    await asyncio.gather(*(p.poll_once(f"d{i}") for i in range(12)))
    # poll_once with empty _keys returns False; register keys first
    for i in range(12):
        p._keys[f"d{i}"] = [PropKey(f"d{i}", 2, 1)]
        p._interval[f"d{i}"] = 0.05
    await asyncio.gather(*(p.poll_once(f"d{i}") for i in range(12)))
    assert peak <= 8

    # _forced reset guard keeps min_interval if poke() arrives mid-poll
    p._keys["d0"] = [PropKey("d0", 2, 1)]
    p._interval["d0"] = 0.5
    p._last[PropKey("d0", 2, 1)] = 1  # unchanged -> would normally grow
    p._wake["d0"] = asyncio.Event()

    async def poke_mid_poll():
        await asyncio.sleep(0.005)
        p.poke("d0")

    await asyncio.gather(p.poll_once("d0"), poke_mid_poll())
    assert p.interval("d0") == 0.05


# ------------------------------------------------------------------ 5. ble & xiaomihub


async def test_ha_bluetooth_source_under_stack_maybe_await():
    bus = EventBus()
    src = HaBluetoothSource(BleAdapter(bus), hass=None)
    st = await build_stack(
        {"ble": {"local_radio": True}},
        bus,
        Providers(probe=lambda *_a: asyncio.sleep(0, result=False), socket_present=lambda _p: False),
        parts=StackParts(ble_source_factory=lambda _a: src),
    )
    await st.start()
    assert st.started is True
    await st.stop()
    assert st.started is False


def test_ble_adapter_v4_v5_monotonic_and_v2_v3_post_parse_recording(monkeypatch):
    bus = EventBus()
    now = [100.0]
    monkeypatch.setattr("unihome.ble.adapter.time.monotonic", lambda: now[0])

    prov = CachedKeyProvider([BleKeyInfo(mac=MAC, bindkey=KEY, did="ble_dev", model="lywsd03mmc")])
    a = BleAdapter(bus, prov)

    # Monotonic v5 encrypted counter
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=10, ext_cnt=10, mac=MAC, objects=TH, bindkey=KEY)) == 2
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=9, ext_cnt=9, mac=MAC, objects=TH, bindkey=KEY)) == 0
    assert a.stats["duplicate"] == 1

    # Reboot reset via 2 consecutive higher jumps (1 -> 2)
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=1, ext_cnt=1, mac=MAC, objects=TH, bindkey=KEY)) == 0
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=2, ext_cnt=2, mac=MAC, objects=TH, bindkey=KEY)) == 2

    # Reboot reset via long silence (>= 600s)
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=50, ext_cnt=50, mac=MAC, objects=TH, bindkey=KEY)) == 2
    now[0] += 700.0
    assert a.ingest_mibeacon(build_frame(version=5, product_id=0x055B, frame_cnt=1, ext_cnt=1, mac=MAC, objects=TH, bindkey=KEY)) == 2

    # v2/v3 post-parse counter recording: corrupt objects with cnt=7 do NOT block valid cnt=7 later
    a_plain = BleAdapter(bus, CachedKeyProvider([BleKeyInfo(mac=MAC, did="ble_p", model="")]))
    bad_plain = build_frame(version=3, product_id=1, frame_cnt=7, mac=MAC, objects=b"\x04\x10\x00")
    assert a_plain.ingest_mibeacon(bad_plain) == 0
    good_plain = build_frame(version=3, product_id=1, frame_cnt=7, mac=MAC, objects=TH)
    assert a_plain.ingest_mibeacon(good_plain) == 2


def test_xiaomihub_activate_link_publishes_snapshot_props_and_seeds_known_dids():
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    t = create_xhub_transport(
        TransportKind.XIAOMIHUB,
        bus,
        {},
        Providers(tokens=_Tokens([DeviceInfo(did="888001", model="m")])),
    )
    assert "888001" in t._known_dids

    assert isinstance(t, LinkedXiaomiHubTransport)
    t._apply_snapshot({
        "bridge_online": True,
        "devices": [[1, "888001", "xiaomi.sensor.t2", "Temp", "ble", True, {}]],
        "props": [[1, 90, 1, 23.4]],
    })
    t._activate_link()
    assert any(p.key == PropKey("888001", 90, 1) and p.value == 23.4 and p.source is TransportKind.XIAOMIHUB for p in props)
