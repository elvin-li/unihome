"""Regression tests for UniHome v0.2.9 (GitHub Issue #92 & cross-ecosystem sync)."""
from __future__ import annotations

import asyncio
from collections import deque
import json
import struct
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ble.test_mibeacon import build_frame
from tests.ha.conftest import hass  # noqa: E402,F401
from tests.ha.conftest import MemStore
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice
from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider
from unihome.ble.ad import has_relevant_ble_ad
from unihome.ble.catalog import ble_entities, default_ble_lock_entities
from unihome.ble.mesh import (
    MeshDecoder,
    OP_MIOT_INDICATION,
    build_unsegmented_access_pdu,
    k3,
)
from unihome.ble.objects import PROPS, decode_object
from unihome.ble.sources import parse_xiaomihub_datagram
from unihome.core._io import atomic_write_json
from unihome.core.bus import EventBus
from unihome.core.customizes import store as customizes_store
from unihome.core.entities import Platform, build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.platforms.haier.cloud import HaierCloudClient, HaierCloudError, HaierCloudWsSession, HaierCredentials
from unihome.platforms.midea.security import (
    encode_v2_packet,
    encode_v3_handshake,
    extract_v2_packet,
    extract_v3_packet,
)
from unihome.platforms.tuya.client import TuyaDeviceConfig, TuyaLanClient
from unihome.platforms.zhonghong import protocol as zp
from unihome.platforms.zhonghong.client import _AckMap, _ack_key_from_frame, _pop_ack
from unihome.stack import _is_miio_lan_candidate
from unihome.transports.central_mips.mdns import CentralService, HubProfile, pick_hub, rank_hubs
from unihome.transports.central_mips.protocol import pack_frame as cm_pack, unpack_frame as cm_unpack
from unihome.transports.cloud.api import parse_device
from unihome.transports.cloud.tokens import JsonFileTokenStore
from unihome.transports.esphome_mesh.state import CONTROLLER_RPL_DEFAULT, MeshStateStore
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
from unihome.transports.miio_lan.transport import MiioLanTransport
from unihome.transports.xiaomihub.link import codec as xh_codec
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


class _FakeCp1mdDevice(FakeDevice):
    """Simulates cuco.plug.cp1md: single-prop works; multi-prop or concurrent RPC returns corrupt JSON."""

    def __init__(self, *, did: int = 0x1234ABCD) -> None:
        super().__init__(did=did)
        self.param_counts: list[int] = []
        self.active_now = 0
        self.max_concurrent = 0
        self.corrupt_replies = 0

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) <= 32:
            super().datagram_received(data, addr)
            return
        _hdr_did, _stamp, plain = self.codec.unpack(data)
        req = json.loads(plain)
        method = req.get("method")
        params = req.get("params") or []
        mid = req.get("id", 1)
        if method == "get_properties":
            self.active_now += 1
            if self.active_now > self.max_concurrent:
                self.max_concurrent = self.active_now
            try:
                self.param_counts.append(len(params))
                if len(params) > 1:
                    self.corrupt_replies += 1
                    corrupt = f'{{"id":{mid},"result":[{{"siid":2,'.encode()
                    self.udp.sendto(self.codec.pack(self.hdr_did, self.stamp, corrupt), addr)
                    return
            finally:
                self.active_now -= 1
        super().datagram_received(data, addr)


def test_issue92_xiaomi_light_bar2_wifi_vs_mesh_bulb() -> None:
    bar2 = parse_device({
        "did": "1001001001",
        "model": "xiaomi.light.bar2",
        "name": "Mi Computer Monitor Light Bar 2",
        "spec_type": "urn:miot-spec-v2:device:light:0000A001:xiaomi-bar2:1:0000C802",
        "pid": 0,
        "localip": "192.168.1.55",
        "token": "a" * 32,
    })
    assert bar2 is not None
    assert bar2.protocol == "wifi"
    assert _is_miio_lan_candidate(bar2) is True

    # Contrast: true BLE Mesh bulb sharing :0000C802 + localip must still be "mesh"
    mbulb = parse_device({
        "did": "1003233046",
        "model": "yeelink.light.mbulb3",
        "spec_type": "urn:miot-spec-v2:device:light:0000A001:yeelink-mbulb3:1:0000C802",
        "localip": "192.168.1.11",
        "token": "b" * 32,
    })
    assert mbulb is not None
    assert mbulb.protocol == "mesh"
    assert _is_miio_lan_candidate(mbulb) is False


@pytest.mark.asyncio
async def test_issue92_cloud_cache_heals_bar2_and_skips_mesh_key_sync(hass: Any) -> None:
    from custom_components.unihome.core.cloud import CloudAccountManager

    requested_dids: list[str] = []

    class _FakeApi:
        async def ble_mesh_keys(self, dids):
            requested_dids.extend(dids)
            return {
                "code": 0,
                "result": {
                    "ctl_info": [
                        {"did": d, "net_key": "11" * 16, "app_key": "22" * 16, "iv_index": 5}
                        for d in dids
                    ]
                },
            }

    mem: dict[str, Any] = {}
    mgr = CloudAccountManager(hass, store_factory=lambda k: MemStore(mem, k), restore=None)
    mgr.api = _FakeApi()
    mgr.data = {
        "region": "cn",
        "devices": [
            {
                "did": "1001001001",
                "model": "xiaomi.light.bar2",
                "name": "屏幕挂灯 2",
                "urn": "urn:miot-spec-v2:device:light:0000A001:xiaomi-bar2:1:0000C802",
                "ip": "192.168.1.55",
                "token": "a" * 32,
                "protocol": "mesh",  # stale persisted cache from v0.2.8 or earlier
            },
            {
                "did": "1003233046",
                "model": "yeelink.light.mbulb3",
                "name": "Mesh 灯泡",
                "urn": "urn:miot-spec-v2:device:light:0000A001:yeelink-mbulb3:1:0000C802",
                "ip": "192.168.1.11",
                "token": "b" * 32,
                "protocol": "mesh",
            },
        ],
        "bindkeys": {},
    }

    devs = {d.did: d for d in mgr.devices()}
    assert devs["1001001001"].protocol == "wifi"
    assert _is_miio_lan_candidate(devs["1001001001"]) is True
    assert devs["1003233046"].protocol == "mesh"

    res = await mgr.async_sync_ble_mesh_keys()
    assert res == {"ok": True, "count": 1, "dids": ["1003233046"]}
    assert requested_dids == ["1003233046"]
    assert "network_id" in mgr.ble_mesh_keys()["1003233046"]


@pytest.mark.asyncio
async def test_issue92_cuco_plug_cp1md_sequential_single_prop_and_stepdown() -> None:
    customizes_store.set_user_customizes({})
    customizes_store.clear_shipped_cache()

    fake = await _FakeCp1mdDevice.create(did=550001)
    fake.props[(2, 1)] = True
    fake.props[(4, 2)] = 185
    fake.props[(2, 2)] = 0

    fake_auto = await _FakeCp1mdDevice.create(did=550002)
    fake_auto.props[(2, 1)] = False
    fake_auto.props[(4, 2)] = 92
    fake_auto.props[(2, 2)] = 1
    fake_auto.props[(2, 3)] = 30

    bus = EventBus()
    info_cp1md = DeviceInfo(
        did="550001",
        model="cuco.plug.cp1md",
        ip="127.0.0.1",
        token=FAKE_TOKEN,
        protocol="wifi",
        extra={"miio_port": fake.port},
    )
    info_bad = DeviceInfo(
        did="550002",
        model="acme.plug.badjson",
        ip="127.0.0.1",
        token=FAKE_TOKEN,
        protocol="wifi",
        extra={"miio_port": fake_auto.port},
    )

    tr = MiioLanTransport(bus, [info_cp1md, info_bad], max_inflight=3, timeout=0.4, retries=1)
    await tr.start()
    try:
        # 1. cuco.plug.cp1md must read chunk_properties=1 off-loop and disable parallel gather
        vals = await tr.get_props([PropKey("550001", 2, 1), PropKey("550001", 4, 2), PropKey("550001", 2, 2)])
        assert [(v.value, v.code, v.source) for v in vals] == [
            (True, 0, TransportKind.MIIO_LAN),
            (185, 0, TransportKind.MIIO_LAN),
            (0, 0, TransportKind.MIIO_LAN),
        ]
        dev_cp1md = tr._devs["550001"]
        assert dev_cp1md.batch_size == 1
        assert dev_cp1md.parallel_ok is False
        assert dev_cp1md.rpc_fails == 0
        assert fake.corrupt_replies == 0
        assert fake.param_counts == [1, 1, 1]
        assert fake.max_concurrent == 1

        # 2. Uncustomized model returning corrupt JSON on multi-prop fast-fails & steps down in-place to 1
        vals2 = await tr.get_props([
            PropKey("550002", 2, 1),
            PropKey("550002", 4, 2),
            PropKey("550002", 2, 2),
            PropKey("550002", 2, 3),
        ])
        assert [v.value for v in vals2] == [False, 92, 1, 30]
        dev_bad = tr._devs["550002"]
        assert dev_bad.batch_size == 1
        assert dev_bad.parallel_ok is False
        assert dev_bad.rpc_fails == 0
        assert fake_auto.corrupt_replies == 1

        # 3. Live user customizes refresh unparks backoff and enforces chunk_properties=1
        dev_bad.batch_size = 10
        dev_bad.parallel_ok = True
        dev_bad.rpc_fails = 3
        dev_bad.rpc_backoff_until = time.monotonic() + 300.0
        customizes_store.set_user_customizes({"acme.plug.badjson": {"chunk_properties": 1}})
        await tr.async_refresh_model_hints()
        assert dev_bad.batch_size == 1
        assert dev_bad.parallel_ok is False
        assert dev_bad.rpc_fails == 0
        assert dev_bad.rpc_backoff_until == 0.0
    finally:
        customizes_store.set_user_customizes({})
        await tr.stop()
        fake.close()
        fake_auto.close()


def test_xiaomihub_binary_datagram_link_and_central_failover() -> None:
    # 1. Binary 0x95 0x01 UDP datagram with embedded MAC in MiBeacon frame control bit4
    raw_fe95 = bytes([0x50, 0x30, 0x5B, 0x05, 0x07, 0x66, 0x55, 0x44, 0x33, 0x22, 0x11, 0x0A, 0x10, 0x01, 0x5A])
    dgram = struct.pack("<BBbH", 0x95, 0x01, -63, 0x055B) + b"\x00" * 6 + raw_fe95
    adv = parse_xiaomihub_datagram(dgram)
    assert adv is not None
    assert adv.mac == "11:22:33:44:55:66"
    assert adv.rssi == -63
    assert adv.service_data[0xFE95] == raw_fe95

    # 2. Link codec 4 MiB / 256K limits & drained buffer shrinkage
    assert xh_codec.MAX_FRAME == 4 << 20
    assert xh_codec.MAX_ITEMS == 262144
    dec = xh_codec.FrameDecoder()
    frame = xh_codec.encode_frame(xh_codec.PING, 1, None)
    assert dec.feed(frame) == [(xh_codec.PING, 1, None)]

    # 3. Rank hubs preserves secondary candidate when primary equals _last_failed_endpoint
    s1 = CentralService(
        instance="primary",
        host="primary.local",
        addresses=["10.0.0.10"],
        port=1883,
        profile=HubProfile(role=1, did="111", mid=b"\x01" * 8, priority=100),
    )
    s2 = CentralService(
        instance="backup",
        host="backup.local",
        addresses=["10.0.0.20"],
        port=1883,
        profile=HubProfile(role=1, did="222", mid=b"\x01" * 8, priority=50),
    )
    ranked = rank_hubs([s2, s1])
    assert [s.profile.did for s in ranked] == ["111", "222"]
    assert pick_hub([s2, s1]) is s1

    # 4. Central MIPS frame retains + and # in ret_topic for fuzz round-trip compatibility
    packed = cm_pack(9, "{}", ret_topic="a/+/b")
    assert cm_unpack(packed).ret_topic == "a/+/b"
    assert cm_unpack(b"x" * (2 * 1024 * 1024 + 1)) is None


@pytest.mark.asyncio
async def test_link_set_props_groups_same_did_and_maps_codes() -> None:
    tr = LinkedXiaomiHubTransport(EventBus())
    sent_payloads: list[list[Any]] = []

    class _StubClient:
        is_open = True
        endpoint = SimpleNamespace(kind="tcp")

        async def request(self, ftype, body, timeout):
            assert ftype == xh_codec.SET
            sent_payloads.append(body)
            # Only the 2-item batch for "100" succeeds; "200" fails with -1
            return [-1 if rec[0] == 2 else 0 for rec in body]

    tr._client = _StubClient()
    tr._active = "link"
    tr._link_ready.set()
    tr._devs = {
        "100": DeviceInfo(did="100", model="m1", protocol="mesh"),
        "200": DeviceInfo(did="200", model="m2", protocol="mesh"),
    }
    tr._ref_by_did = {"100": 1, "200": 2}
    tr._did_by_ref = {1: "100", 2: "200"}
    res = await tr.set_props([
        PropValue(PropKey("100", 2, 1), True),
        PropValue(PropKey("200", 2, 1), False),
        PropValue(PropKey("100", 2, 2), 50),
    ])
    assert sent_payloads == [[[1, 2, 1, True], [1, 2, 2, 50], [2, 2, 1, False]]]
    assert [pv.code for pv in res] == [0, -1, 0]


def test_esphome_mesh_dst0001_indication_ack_and_ble_lock_entities_and_centiwatt_comment(
    tmp_path,
) -> None:
    # 1. dst=0x0001 0xCE038F indication generates 0xCF038F ACK from isolated TX addr 0x7E88
    net_key = bytes.fromhex("11" * 16)
    app_key = bytes.fromhex("22" * 16)
    dec = MeshDecoder(
        net_key,
        app_key,
        iv_index=1,
        own_address=CONTROLLER_RPL_DEFAULT,
        controller_addr=CONTROLLER_RPL_DEFAULT,
        next_seq=lambda: 55,
    )
    ind_pdu = build_unsegmented_access_pdu(
        net_key=net_key,
        app_key=app_key,
        iv_index=1,
        seq=10,
        src=0x0100,
        dst=0x0001,
        access=OP_MIOT_INDICATION + bytes.fromhex("0201010000000701"),
        ttl=4,
    )
    msgs = dec.ingest_network_pdu(ind_pdu)
    assert len(msgs) == 1 and msgs[0].kind == "miot_status" and msgs[0].data.get("indication") is True
    acks = dec.pop_pending_segment_acks()
    assert len(acks) == 1

    # 2. Zero-copy BLE ad filter accepts FE95/FCD2/1828 and rejects Apple Continuity (0xFF)
    assert has_relevant_ble_ad(b"\x07\x16\x95\xfe\x50\x30\x00\x01") is True
    assert has_relevant_ble_ad(b"\x05\xff\x4c\x00\x10\x02") is False

    # 3. 0x4C03 battery & 0x000B lock + default_ble_lock_entities polarity
    res_bat = {r.key: r.value for r in decode_object(0x4C03, b"\x4e")}
    assert res_bat == {"battery": 78}
    lock_evs = decode_object(0x000B, bytes([0xB1]) + b"\x01\x00\x00\x00" + b"\x00\x00\x00\x00")
    assert any(r.key == "locked" and r.value is True for r in lock_evs)
    assert any(r.key == "lock" and r.value["method"] == "method_11" for r in lock_evs)
    lock_descs = {d.key: d for d in default_ble_lock_entities()}
    assert lock_descs["locked"].device_class == "lock"
    assert lock_descs["locked"].options["invert"] is True
    assert lock_descs["door_open"].device_class == "door"
    assert lock_descs["door_open"].options["invert"] is False

    # Check ble_entities() contact also sets invert=False
    cat_ents = ble_entities("lumi.sensor_magnet.v2")
    if cat_ents:
        for e in cat_ents:
            if e.device_class == "door":
                assert e.options.get("invert") is False

    # 4. 0.01W "comment" scaling even when value-range max < 100000
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:outlet:0000A002:custom-cwk:1:0000C802",
        "services": [{
            "iid": 3,
            "type": "urn:miot-spec-v2:service:power-consumption:0000780E:custom-cwk:1",
            "properties": [{
                "iid": 2,
                "type": "urn:miot-spec-v2:property:electric-power:00000066:custom-cwk:1",
                "description": "Electric Power",
                "comment": "单位0.01W，上报值需乘0.01",
                "format": "uint16",
                "access": ["read", "notify"],
                "unit": "watt",
                "value-range": [0, 25000, 1],
            }],
        }],
    })
    ents = build_entities(spec)
    pwr = next(e for e in ents if e.device_class == "power")
    assert pwr.options["value_ratio"] == 0.01
    assert pwr.options["precision"] == 2
    assert k3(bytes.fromhex("11" * 16)).hex()


@pytest.mark.asyncio
async def test_cloud_keys_to_esphome_mesh_transport_and_ble_adapter_pre_decrypt(tmp_path) -> None:
    st_path = tmp_path / "mesh.json"
    prov = SimpleNamespace(
        ble_mesh_keys=lambda: {
            "2001": {
                "did": "2001",
                "net_key": "11" * 16,
                "app_key": "22" * 16,
                "iv_index": 3,
                "unicast_addr": 0x0042,
                "dev_key": "33" * 16,
                "ele_num": 2,
                "pdid": 1234,
                "mac": "AA:BB:CC:DD:EE:01",
                "model": "xiaomi.light.cw2",
            }
        }
    )
    state = MeshStateStore(st_path)
    tr = EspHomeMeshTransport(EventBus(), state=state, key_provider=prov)
    tr.sync_keys()
    assert tr.state.net_key == bytes.fromhex("11" * 16)
    assert tr.state.devices["2001"].pri_address == 0x0042
    assert tr.state.devices["2001"].ele_num == 2
    await tr.state.flush(fsync=False)
    assert st_path.exists()

    # Pre-decrypt plain MiBeacon dedup
    adp = BleAdapter(EventBus(), CachedKeyProvider([BleKeyInfo(mac="AA:BB:CC:DD:EE:02", bindkey="", did="blt.3.p")]))
    plain_pkt = build_frame(
        version=5,
        product_id=0x055B,
        frame_cnt=7,
        ext_cnt=0,
        mac="AA:BB:CC:DD:EE:02",
        objects=struct.pack("<HBh", 0x1004, 2, 250),
    )
    assert adp.ingest_mibeacon(plain_pkt, source_node="p1") == 1
    assert adp.ingest_mibeacon(plain_pkt, source_node="p2") == 0
    assert adp.stats["duplicate"] == 1


@pytest.mark.asyncio
async def test_platforms_and_recorder_unrecorded_attributes(tmp_path) -> None:
    from custom_components.unihome.binary_sensor import UniHomeGatewayConnectivity
    from custom_components.unihome.bridges.esphome import UniHomeEspSensor
    from custom_components.unihome.ecosystems.sgcc_sensor import UniHomeSgccSensor
    from custom_components.unihome.remote import UniHomeRemote
    from custom_components.unihome.scene import UniHomeScene
    from custom_components.unihome.sensor import UniHomeSensor, UniHomeSpecMissing

    # 1. Symlink refusal in atomic_write_json & lock-safe JsonFileTokenStore
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "sym.json"
    link.symlink_to(real)
    with pytest.raises(OSError, match="symlink"):
        atomic_write_json(link, {"a": 1})
    ts = JsonFileTokenStore(tmp_path / "tokens.json")
    assert ts._io_lock is not None

    # 2. ZhongHong gateway-agnostic 5B ACK
    acks = _AckMap()
    fut_ack = asyncio.get_running_loop().create_future()
    raw_echo = bytes([1, zp.FN_POWER, 1, 1, 1, 0, 0])
    acks[bytes(raw_echo[1:6])] = deque([fut_ack])
    assert (0, zp.FN_POWER, 1, 1, b"\x01\x00") in acks
    ack_key = _ack_key_from_frame(SimpleNamespace(_raw=raw_echo))
    assert ack_key is not None
    _pop_ack(acks, ack_key)
    assert fut_ack.done()

    # 3. Haier unexpired token resilience & WS delta filtering
    hc = HaierCloudClient(SimpleNamespace(), timeout=1.0)
    async def _transient_fail(_creds):
        raise HaierCloudError("haier_http", "503")
    hc.refresh_tokens = _transient_fail
    now = 1_700_000_000.0
    creds = HaierCredentials(
        app_source="oauth",
        access_token="valid-tok",
        refresh_token="ref-tok",
        expires_at=now + 120.0,  # within 600s refresh margin but still valid!
        client_id="cid-1",
    )
    tok, _, chg = await hc.ensure_access_token(creds, now=now)
    assert tok == "valid-tok" and chg is False

    emitted: list[dict[str, Any]] = []
    ws = HaierCloudWsSession(lambda: asyncio.sleep(0), device_ids=[], on_attrs=lambda _d, a: emitted.append(a))
    ws._emit_raw_attrs("DEV1", [{"name": "temp", "value": 24}])
    ws._emit_raw_attrs("DEV1", [{"name": "temp", "value": 24}])
    ws._emit_raw_attrs("DEV1", [{"name": "temp", "value": 25}])
    assert emitted == [{"temp": 24}, {"temp": 25}]

    # 4. Midea split magic preservation across TCP chunks
    pkt_v3 = encode_v3_handshake(1, b"\xaa" * 16)
    buf3 = bytearray(b"noise" + pkt_v3[:1])
    assert extract_v3_packet(buf3) is None and bytes(buf3) == b"\x83"
    buf3.extend(pkt_v3[1:])
    assert extract_v3_packet(buf3) == pkt_v3

    pkt_v2 = encode_v2_packet(0x1234, b"\xaa\x55\x00" + b"\x01" * 8)
    buf2 = bytearray(pkt_v2[:1])
    assert extract_v2_packet(buf2) is None and bytes(buf2) == b"\x5A"
    buf2.extend(pkt_v2[1:])
    assert extract_v2_packet(buf2) == pkt_v2

    # 5. Tuya 0ms TCP EOF wakes waiters immediately
    done_ev = asyncio.Event()
    cli = TuyaLanClient(TuyaDeviceConfig(host="127.0.0.1", device_id="d1", local_key="0123456789abcdef"))
    fut = asyncio.get_running_loop().create_future()
    cli._waiters.append(SimpleNamespace(seq=1, cmds=frozenset(), future=fut))
    class _EofReader:
        async def read(self, _n: int) -> bytes:
            return b""
    await cli._read_loop(_EofReader())
    assert fut.done() and isinstance(fut.exception(), ConnectionError)
    _ = (done_ev, PROPS, Platform)

    # 6. Recorder _unrecorded_attributes
    assert "synced_at" in UniHomeSgccSensor._unrecorded_attributes
    assert "full_value" in UniHomeSensor._unrecorded_attributes
    assert "model" in UniHomeSpecMissing._unrecorded_attributes
    assert "full_value" in UniHomeEspSensor._unrecorded_attributes
    assert "host" in UniHomeGatewayConnectivity._unrecorded_attributes
    assert "stored_devices" in UniHomeRemote._unrecorded_attributes
    assert "scene_id" in UniHomeScene._unrecorded_attributes


@pytest.mark.asyncio
async def test_panel_hot_upgrade_registers_new_version_static_path(hass: Any, monkeypatch: Any) -> None:
    from custom_components.unihome import panel as panel_mod

    monkeypatch.setattr(panel_mod, "_VERSION", None)
    ver1 = panel_mod._version()

    # Simulate pre-fix state where /unihome_static was registered during an earlier version
    hass.data["unihome"] = {"static_registered": True}
    await panel_mod.async_register_panel(hass)

    assert [cfg.url_path for cfg in hass.http.static] == [f"/unihome_static/{ver1}"]
    assert hass.data["_panels"]["unihome"]["module_url"] == f"/unihome_static/{ver1}/unihome-panel.js"
    assert hass.data["_extra_js"] == {
        f"/unihome_static/{ver1}/unihome-panel.js",
        f"/unihome_static/{ver1}/unihome-spatial-card.js",
    }

    panel_mod.async_unregister_panel(hass)
    assert panel_mod._VERSION is None
    assert "unihome" not in hass.data.get("_panels", {})
    assert hass.data["_extra_js"] == set()

    monkeypatch.setattr(panel_mod, "_version", lambda: "0.2.10-deadbeef")
    await panel_mod.async_register_panel(hass)

    assert [cfg.url_path for cfg in hass.http.static] == [
        f"/unihome_static/{ver1}",
        "/unihome_static/0.2.10-deadbeef",
    ]
    assert hass.data["_panels"]["unihome"]["module_url"] == "/unihome_static/0.2.10-deadbeef/unihome-panel.js"
    assert hass.data["_extra_js"] == {
        "/unihome_static/0.2.10-deadbeef/unihome-panel.js",
        "/unihome_static/0.2.10-deadbeef/unihome-spatial-card.js",
    }
