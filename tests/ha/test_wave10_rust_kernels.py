"""Wave 10 regression & differential parity tests:
1. Zhimeng Human Presence Sensor (zywjw.sensor_occupy.c01, FW 2.1.2_0035) 4-layer fix.
2. Consolidated single-file Haier uSS/uHome/Gateway/Cloud + ZhongHong + TP-Link KLAP +
   Midea UART/AC/CC + HomeConnect AES-256-CBC+HMAC Rust kernels.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import struct
import time
import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.customizes.product_names import product_name
from unihome.core.device_classify import is_mains_occupancy_model, is_sleepy_device_info
from unihome.core.hub import Hub
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.platforms.haier import cloud as haier_cloud
from unihome.platforms.haier import protocol as haier_uhome
from unihome.platforms.haier import uss as haier_uss
from unihome.platforms.homeconnect import protocol as hc_proto
from unihome.platforms.midea import protocol as midea_proto
from unihome.platforms.tplink import protocol as tplink_proto
from unihome.platforms.zhonghong import protocol as zh_proto
from unihome.transports.base import NotSupported
from unihome.transports.cloud.api import CloudApi
from unihome.transports.gateway_root.converters import catalog as gw_catalog


ZHIMENG_C01_SPEC_DOC = {
    "type": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:zywjw-c01:1:0000C824",
    "description": "Occupancy Sensor",
    "services": [
        {
            "iid": 1,
            "type": "urn:miot-spec-v2:service:device-information:00007801:zywjw-c01:1:0000C824",
            "description": "Device Information",
            "properties": [
                {"iid": 1, "type": "urn:miot-spec-v2:property:manufacturer:00000001:zywjw-c01:1", "format": "string", "access": ["read"]},
                {"iid": 2, "type": "urn:miot-spec-v2:property:model:00000002:zywjw-c01:1", "format": "string", "access": ["read"]},
            ],
        },
        {
            "iid": 2,
            "type": "urn:miot-spec-v2:service:occupancy-sensor:000078C0:zywjw-c01:1:0000C824",
            "description": "Occupancy Sensor",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:occupancy-status:00000166:zywjw-c01:1:0000C824",
                    "description": "Occupancy Status",
                    "format": "uint8",
                    "access": ["notify", "read"],
                    "value-list": [
                        {"value": 0, "description": "No One"},
                        {"value": 1, "description": "Has One"},
                    ],
                },
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:property:no-one-determine-time:00000169:zywjw-c01:1:0000C824",
                    "description": "No One Determine Time",
                    "format": "uint16",
                    "access": ["read", "write", "notify"],
                    "unit": "seconds",
                    "value-range": [5, 1500, 1],
                },
                {
                    "iid": 5,
                    "type": "urn:miot-spec-v2:property:illumination:0000004E:zywjw-c01:1:0000C824",
                    "description": "Illumination",
                    "format": "uint16",
                    "access": ["notify", "read"],
                    "unit": "lux",
                    "value-range": [0, 10000, 1],
                },
                {
                    "iid": 7,
                    "type": "urn:miot-spec-v2:property:has-someone-duration:00000168:zywjw-c01:1:0000C824",
                    "description": "Has Someone Duration",
                    "format": "uint8",
                    "access": ["notify"],
                    "unit": "minutes",
                    "value-range": [0, 255, 1],
                },
                {
                    "iid": 8,
                    "type": "urn:miot-spec-v2:property:no-one-duration:00000167:zywjw-c01:1:0000C824",
                    "description": "No One Duration",
                    "format": "uint8",
                    "access": ["notify"],
                    "unit": "minutes",
                    "value-range": [0, 255, 1],
                },
            ],
        },
        {
            "iid": 3,
            "type": "urn:miot-spec-v2:service:motion-sensor:00007825:zywjw-c01:1",
            "description": "Motion Sensor",
            "properties": [
                {
                    "iid": 10,
                    "type": "urn:miot-spec-v2:property:detection-sensitivity:00000090:zywjw-c01:1",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-range": [1, 9, 1],
                },
            ],
        },
        {
            "iid": 6,
            "type": "urn:miot-spec-v2:service:indicator-light:00007803:zywjw-c01:1",
            "description": "Indicator Light",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:zywjw-c01:1",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                },
            ],
        },
    ],
}


def test_zhimeng_c01_classification_catalog_and_supervisor_not_sleepy():
    from custom_components.unihome.core.supervisor import is_sleepy_or_passive_device

    spec = parse_spec(ZHIMENG_C01_SPEC_DOC)
    info = DeviceInfo(
        did="1142891001",
        model="zywjw.sensor_occupy.c01",
        name="执梦人体存在传感器",
        urn=ZHIMENG_C01_SPEC_DOC["type"],
        protocol="mesh",
    )
    assert is_mains_occupancy_model("zywjw.sensor_occupy.c01") is True
    assert is_sleepy_device_info(info) is False
    # Auxiliary svc 3 (motion-sensor) MUST NOT misclassify zywjw.sensor_occupy.c01 as sleepy!
    assert is_sleepy_or_passive_device(info, spec) is False
    assert product_name("zywjw.sensor_occupy.c01", lang="zh") == "执梦人体存在传感器"
    assert gw_catalog.model_kind("zywjw.sensor_occupy.c01") == "mesh"


@pytest.mark.asyncio
async def test_zhimeng_c01_cloud_ds2_fallback_while_mains_plug_stays_strict():
    calls: list[tuple[int, list[dict]]] = []

    class _FakeCloud(CloudApi):
        path_prop_get = '/miotspec/prop/get'
        max_batch = 100
        async def open(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def device_list(self) -> list[DeviceInfo]:
            return []

        async def _call(self, path: str, payload: dict):
            ds = payload.get("datasource", 1)
            params = payload.get("params", [])
            calls.append((ds, params))
            if ds == 1:
                return {
                    "code": 0,
                    "result": [
                        {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": -704083036}
                        for p in params
                    ],
                }
            rows = []
            for p in params:
                if p["did"] == "1142891001":
                    val = {1: 0, 2: 30, 5: 88}.get(p["piid"], 1)
                    rows.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": val})
                else:
                    rows.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": True})
            return {"code": 0, "result": rows}

    api = _FakeCloud()
    api.register_device_models([
        DeviceInfo(did="1142891001", model="zywjw.sensor_occupy.c01", name="c01"),
        DeviceInfo(did="99887766", model="giot.plug.v6shsm", name="plug"),
    ])
    res = await api.prop_get(
        [
            PropKey("1142891001", 2, 1),
            PropKey("1142891001", 2, 5),
            PropKey("99887766", 2, 1),
        ],
        TransportKind.CLOUD_HTTP,
    )
    by_k = {(pv.key.did, pv.key.siid, pv.key.piid): pv for pv in res}
    assert by_k[("1142891001", 2, 1)].code == 0
    assert by_k[("1142891001", 2, 1)].value == 0
    assert by_k[("1142891001", 2, 5)].value == 88
    # Smart plug MUST stay strict on offline code and NOT use stale datasource=2 cache!
    assert by_k[("99887766", 2, 1)].code == -704083036


@pytest.mark.asyncio
async def test_zhimeng_c01_hub_duration_backfills_occupancy_status_and_opposite_duration():
    class _DummyRouter:
        async def get_props(self, keys):
            return []
        async def set_props(self, values):
            return []
        async def call_action(self, call):
            return {}

    bus = EventBus()
    hub = Hub(bus, _DummyRouter())
    hub.start()
    did = "1142891001"
    spec = parse_spec(ZHIMENG_C01_SPEC_DOC)
    bus.publish(
        topics.DEVICES,
        topics.DevicesEvent(
            TransportKind.GATEWAY_ROOT,
            [DeviceInfo(did=did, model="zywjw.sensor_occupy.c01", name="执梦人体存在传感器")],
        ),
    )
    hub.set_spec(did, spec)

    seen: dict[tuple[int, int], object] = {}
    bus.subscribe(topics.PROP, lambda pv: seen.__setitem__((pv.key.siid, pv.key.piid), pv.value))

    # Exact user screenshot reproduction: FW 2.1.2_0035 only pushes 2.8 (no-one-duration = 100 min)
    t0 = time.monotonic()
    bus.publish(
        topics.PROP,
        PropValue(PropKey(did, 2, 8), 100, code=0, ts=t0, source=TransportKind.GATEWAY_ROOT),
    )
    assert hub.cached_value(did, 2, 8) == 100
    assert hub.cached_value(did, 2, 1) == 0
    assert hub.cached_value(did, 2, 7) == 0
    assert seen[(2, 1)] == 0
    assert seen[(2, 7)] == 0

    # Now person stays in room and FW pushes 2.7 (has-someone-duration = 3 min)
    bus.publish(
        topics.PROP,
        PropValue(PropKey(did, 2, 7), 3, code=0, ts=t0 + 60.0, source=TransportKind.GATEWAY_ROOT),
    )
    assert hub.cached_value(did, 2, 1) == 1


def test_consolidated_haier_and_multibrand_rust_kernels_parity():
    # 1. Haier uSS framing, handshake, LocalKeyRotatedError, EPP/CAE, status & command codecs
    hframe = haier_uss.hello_frame("aa:bb:cc:dd:ee:ff", sn=7)
    msg, consumed = haier_uss.decode_uss(hframe)
    assert consumed == len(hframe) and msg.sn == 7 and msg.info_type == haier_uss.INFO_HELLO

    resp_ok = haier_uss.UssMessage(
        info_type=haier_uss.INFO_HELLO_RESP,
        info_code=haier_uss.USS_CODE_BASE + 1,
        type_byte=1,
        flag=0,
        sn=7,
        session=42,
        payload=struct.pack(">II", 1, 3),
    )
    assert haier_uss.parse_hello_resp(resp_ok, expected_version=3) == (42, 3)
    with pytest.raises(haier_uss.LocalKeyRotatedError) as exc_info:
        haier_uss.parse_hello_resp(resp_ok, expected_version=2)
    assert (exc_info.value.device_version, exc_info.value.held_version) == (3, 2)

    q = haier_uss.build_udiscovery_query()
    assert len(q) == 77 and q[:5] == b"Haier"

    u, p = haier_uss.derive_gateway_auth("12345678")
    assert u == "0112345678" and len(p) == 32
    inner_gz = gzip.compress(json.dumps({"key": "abcdef0123456789", "vers": 5, "errNo": 0}).encode())
    outer = json.dumps({"type": "devLocalkey", "data": base64.b64encode(inner_gz).decode()})
    assert haier_uss.parse_localkey_response(outer) == ("abcdef0123456789", 5, 0)

    # LHPA200 & AC round-ties-even parity (e.g. 22.5 -> 22, 23.5 -> 24)
    ac_cmd_even1 = haier_uss.encode_ac_command("target_temp", 22.5)
    ac_cmd_even2 = haier_uss.encode_ac_command("target_temp", 23.5)
    assert ac_cmd_even1 != ac_cmd_even2
    with pytest.raises(NotSupported):
        haier_uss.encode_ac_command("unknown_attr", 1)

    # Haier uHome 0xAA55 + anti-downgrade guard + Cloud signer
    ukey = haier_uhome.derive_aes_key("00112233445566778899aabbccddeeff")
    iv = b"1234567890abcdef"
    packed = haier_uhome.pack_frame(9, haier_uhome.MSG_STATUS_RSP, {"on": True}, aes_key=ukey, iv=iv)
    uframe, ulen = haier_uhome.unpack_frame(packed, aes_key=ukey)
    assert ulen == len(packed) and uframe.encrypted and json.loads(uframe.payload) == {"on": True}
    plain_packed = haier_uhome.pack_frame(9, haier_uhome.MSG_STATUS_RSP, b"{}")
    with pytest.raises(haier_uhome.HaierProtocolError, match="plaintext frame rejected"):
        haier_uhome.unpack_frame(plain_packed, aes_key=ukey)

    test_url = "https:" + "//zj.haier.net/uds/v1/protected/deviceinfos?foo=1"
    sig = haier_cloud._sign_request("APPID", "APPKEY", "1700000000000", test_url, "{ \"a\": 1 }\n")
    expected_sig = hashlib.sha256(b"/uds/v1/protected/deviceinfos{\"a\":1}APPIDAPPKEY1700000000000").hexdigest()
    assert sig == expected_sig

    # 2. ZhongHong FrameReader & 0x12 0x34 heartbeat vs gw=0x12 FN_FAN disambiguation
    reader = zh_proto.FrameReader()
    fan_frame = zh_proto.command(0x12, zh_proto.FN_FAN, 0x01, 1, 2)
    frames = reader.feed(b"\x12\x34" + fan_frame + b"\x12\x34")
    assert len(frames) == 1 and reader.heartbeats == 1 and reader.pending == 2 and frames[0].addresses() == [(1, 2)]
    assert reader.resync() == [] and reader.heartbeats == 2

    # 3. TP-Link Kasa TCP & Tapo KLAP v2 handshake + session cipher
    tframe = tplink_proto.pack_tcp_frame(b'{"ok":1}')
    assert tplink_proto.unpack_tcp_frame(tframe) == b'{"ok":1}'
    ah = tplink_proto.klap_auth_hash("user@example.com", "secret")
    sess = tplink_proto.KlapSession(auth_hash=ah, local_seed=b"L" * 16)
    rseed = b"R" * 16
    srv_hash = hashlib.sha256(sess.local_seed + rseed + ah).digest()
    hs2 = sess.verify_handshake1(rseed + srv_hash, session_id="SID1")
    assert hs2 == hashlib.sha256(rseed + sess.local_seed + ah).digest()
    ct, seq = sess.encrypt(b'{"method":"get_device_info"}')
    assert sess.decrypt(ct, seq) == b'{"method":"get_device_info"}'

    # 4. Midea 0xAC & 0xCC build + decode roundtrip
    ac_set = midea_proto.build_ac_set(power_on=True, mode=midea_proto.ACMode.COOL, target_temperature=23.5, msg_id=9)
    _, _, ac_body = midea_proto.validate_uart_frame(ac_set, expected_device_type=0xAC)
    assert ac_body[0] == 0x40
    cc_set = midea_proto.build_cc_legacy_set(power=True, mode=midea_proto.CCMode.COOL, target_temperature=24.5)
    assert cc_set[0] == 0xAA and cc_set[2] == 0xCC

    # 5. HomeConnect running-IV AES-256-CBC + chained 16B HMAC-SHA256 (directional E / C)
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    psk = b"K" * 32
    iv0 = b"I" * 16
    psk64 = base64.urlsafe_b64encode(psk).decode().rstrip("=")
    iv64 = base64.urlsafe_b64encode(iv0).decode().rstrip("=")
    hc = hc_proto.HCAesCipher(psk64, iv64)
    enckey = hmac.digest(psk, b"ENC", "sha256")
    mackey = hmac.digest(psk, b"MAC", "sha256")
    app_dec = Cipher(algorithms.AES(enckey), modes.CBC(iv0)).decryptor()
    app_enc = Cipher(algorithms.AES(enckey), modes.CBC(iv0)).encryptor()
    last_e_mac = bytes(16)
    last_c_mac = bytes(16)
    for idx in range(5):
        msg_s = json.dumps({"sID": 1, "msgID": idx, "resource": "/ro/allMandatoryValues", "action": "GET"})
        wire_e = hc.encrypt(msg_s, rng=lambda n: b"\x42" * n)
        ct_e, mac_e = wire_e[:-16], wire_e[-16:]
        assert mac_e == hmac.digest(mackey, iv0 + b"E" + last_e_mac + ct_e, "sha256")[:16]
        last_e_mac = mac_e
        pt_e = app_dec.update(ct_e)
        assert pt_e[: -pt_e[-1]].decode() == msg_s

        # Appliance -> client ("C") directional frame + tamper-resistance check
        raw_c = msg_s.encode()
        pad_c = 16 - (len(raw_c) % 16)
        if pad_c == 1:
            pad_c += 16
        ct_c = app_enc.update(raw_c + b"\x00" + (b"\x24" * (pad_c - 2)) + bytes([pad_c]))
        mac_c = hmac.digest(mackey, iv0 + b"C" + last_c_mac + ct_c, "sha256")[:16]
        last_c_mac = mac_c
        wire_c = ct_c + mac_c
        bad_c = wire_c[:-1] + bytes([wire_c[-1] ^ 0xFF])
        with pytest.raises(hc_proto.HomeConnectAuthError):
            hc.decrypt(bad_c)
        assert hc.decrypt(wire_c) == msg_s
