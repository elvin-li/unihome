"""Regression tests for cross-chat peer absorptions (Mesh Light HSL, passive BLE, ZhongHong, Haier, MIPS)."""
from __future__ import annotations

import ast
import json
import struct
from pathlib import Path

from scripts.build_release_zip import strip_python
from unihome.ble import (
    PassiveBleFrame,
    decode_atc_pvvx,
    decode_passive_adv,
    decode_qingping,
    decode_switchbot,
    mesh as meshmod,
)
from unihome.ble.ad import (
    AD_MANUFACTURER_DATA,
    MFR_SWITCHBOT,
    build_ad_structure,
    build_service_data_ad,
    has_relevant_ble_ad,
    parse_ad_structures,
    parse_esphome_message,
    pb_bytes,
    pb_varint,
)
from unihome.ble.adapter import BleAdapter, BleSettings
from unihome.ble.catalog import ble_entities
from unihome.ble.objects import PROPS
from unihome.core._io import atomic_write_json
from unihome.core.bus import PROP, EventBus
from unihome.core.entities import Platform
from unihome.core.types import PropKey, PropValue
from unihome.platforms.haier.uss import (
    EPP_FRAME_TYPE_CTRL,
    biz_decrypt,
    biz_encrypt,
    build_epp_frame,
    derive_gateway_auth,
    parse_localkey_response,
    read_epp_field,
)
from unihome.platforms.zhonghong import protocol as zh_proto
from unihome.transports.central_mips import protocol as mips_proto
from unihome.transports.esphome_mesh.pool import ProxyConfig
from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
from unihome.transports.xiaomihub.link.codec import (
    decode_frame_inner,
    decode_value,
    encode_frame,
    encode_value,
)


class _DummyProxyClient:
    def __init__(self, cfg: ProxyConfig) -> None:
        self.cfg = cfg
        self.sent_pdus: list[bytes] = []

    def is_connected(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def test_sig_mesh_light_hsl_encode_decode_and_group(tmp_path: Path) -> None:
    h16, s16, l16 = meshmod.rgb_to_hsl16(0, 255, 0)
    assert meshmod.hsl16_to_rgb(h16, s16, l16) == (0, 255, 0)

    net_key = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
    app_key = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")
    ctrl = meshmod.MeshDecoder(net_key, app_key, iv_index=0x12345678, own_address=0x0001)
    node = meshmod.MeshDecoder(net_key, app_key, iv_index=0x12345678, own_address=0x0030)

    # Encode Light HSL Status (Lightness, Hue, Saturation) and ingest into controller.
    hsl_params = struct.pack("<HHH", l16, h16, s16)
    pdus, _used = node.build_access_pdus(0xFFFF, meshmod.OP_LIGHT_HSL_STATUS + hsl_params, seq=1)
    msgs = ctrl.ingest_network_pdu(pdus[0])
    assert len(msgs) == 1
    assert msgs[0].kind == "light_hsl"
    assert msgs[0].data["rgb"] == 0x00FF00

    # Mesh value tolerance handles 16-bit HSL quantization noise for rgb_light.
    assert meshmod.mesh_values_match(0x02FC01, 0x00FF00, category="rgb_light", piid=4) is True
    assert meshmod.mesh_values_match(0x20FF00, 0x00FF00, category="rgb_light", piid=4) is False

    # Verify EspHomeMeshTransport routes RGB get/set & group multicast with sig_hsl=True.
    bus = EventBus()
    state = MeshStateStore(tmp_path / "mesh_state.json")
    state.net_key = net_key
    state.app_key = app_key
    state.iv_index = 0x12345678
    state.unicast_address = 0x0001
    state.register_device(
        MeshDeviceSpec(
            did="sig_rgb_1",
            pri_address=0x0030,
            category="rgb_light",
            proto="sig",
        )
    )
    tr = EspHomeMeshTransport(
        bus,
        state,
        proxies=[ProxyConfig(name="p1", host="127.0.0.1", port=6053)],
        client_factory=_DummyProxyClient,
    )
    grp_pdus = tr.build_group_command_pdus(0xC002, rgb_u32=0x0000FF, sig_hsl=True)
    assert len(grp_pdus) == 2
    decoded_ops = [node.ingest_network_pdu(p)[0] for p in grp_pdus]
    assert any(m.kind == "vendor" and m.data["opcode"] == meshmod.OP_MIOT_SET_UNACK.hex() for m in decoded_ops)
    assert any(m.kind == "sig" and m.data["opcode"] == meshmod.OP_LIGHT_HSL_SET_UNACK.hex() for m in decoded_ops)


def test_multi_brand_passive_ble_and_catalog() -> None:
    # 1. Qingping (0xFDCD)
    qp_mac_le = bytes.fromhex("582D34010203")[::-1]
    qp_raw = (
        bytes([0x00, 0x0E])
        + qp_mac_le
        + bytes([0x01, 4])
        + struct.pack("<hH", 235, 512)
        + bytes([0x07, 2])
        + struct.pack("<H", 10132)
        + bytes([0x12, 4])
        + struct.pack("<HH", 12, 18)
        + bytes([0x13, 2])
        + struct.pack("<H", 620)
        + bytes([0x02, 1, 88])
    )
    qp = decode_qingping(qp_raw)
    assert isinstance(qp, PassiveBleFrame)
    assert qp.brand == "Qingping"
    assert qp.mac == "58:2D:34:01:02:03"
    qp_map = {r.key: r.value for r in qp.readings}
    assert qp_map == {
        "temperature": 23.5,
        "humidity": 51.2,
        "pressure": 1013.2,
        "pm25": 12,
        "pm10": 18,
        "co2": 620,
        "battery": 88,
    }

    # 2. ATC1441 & PVVX (0x181A)
    atc_raw = bytes.fromhex("A4C138112233") + struct.pack(">hBBHB", 245, 55, 92, 2985, 7)
    atc = decode_atc_pvvx(atc_raw)
    assert atc is not None and atc.protocol == "atc1441"
    atc_map = {r.key: r.value for r in atc.readings}
    assert atc_map["temperature"] == 24.5
    assert atc_map["voltage"] == 2.985

    pvvx_raw = bytes.fromhex("A4C138112233")[::-1] + struct.pack("<hHHBBB", 2465, 5525, 2990, 93, 9, 0x04)
    pvvx = decode_atc_pvvx(pvvx_raw)
    assert pvvx is not None and pvvx.protocol == "pvvx"
    pvvx_map = {r.key: r.value for r in pvvx.readings}
    assert pvvx_map == {"temperature": 24.65, "humidity": 55.25, "voltage": 2.99, "battery": 93}

    # 3. SwitchBot (0xFD3D + mfr 0x0969) & raw AD filter + BleAdapter bus publish + entities
    sb_svc = bytes([0x35, 0x00, 95])
    sb_mfr = b"\x00" * 8 + bytes([0x05, 0x80 | 24, 52]) + b"\x00\x00" + struct.pack(">H", 780)
    raw_ad = build_service_data_ad(0xFD3D, sb_svc) + build_ad_structure(
        AD_MANUFACTURER_DATA, MFR_SWITCHBOT.to_bytes(2, "little") + sb_mfr
    )
    assert has_relevant_ble_ad(raw_ad) is True
    adv = parse_ad_structures("CC:DD:EE:01:02:03", -55, raw_ad)
    frames = decode_passive_adv(adv)
    assert len(frames) == 1
    assert frames[0].model == "switchbot.meter_pro_co2"

    # Also test legacy ESPHome msg 67 manufacturer_data field 6
    mfr_entry = pb_bytes(1, b"0969") + pb_bytes(3, sb_mfr)
    svc_entry = pb_bytes(1, b"fd3d") + pb_bytes(3, sb_svc)
    legacy_payload = (
        pb_varint(1, 0xCCDDEE010203)
        + pb_varint(3, (-55 << 1) ^ (-55 >> 63))
        + pb_bytes(5, svc_entry)
        + pb_bytes(6, mfr_entry)
    )
    legacy_advs = parse_esphome_message(67, legacy_payload)
    assert len(legacy_advs) == 1 and MFR_SWITCHBOT in legacy_advs[0].manufacturer_data

    bus = EventBus()
    seen: list[PropValue] = []
    bus.subscribe(PROP, seen.append)
    adapter = BleAdapter(bus, settings=BleSettings(publish_rssi=True))
    published = adapter.ingest_advertisement(adv)
    assert published == 5  # battery, temperature, humidity, co2, rssi
    assert any(pv.key == PropKey("ble_ccddee010203", *PROPS["co2"]) and pv.value == 780 for pv in seen)

    contact = decode_switchbot(bytes([0x64, 0x40, 80, 0x03]), mac="11:22:33:44:55:66")
    assert contact is not None and contact.model == "switchbot.contact"
    assert {r.key: r.value for r in contact.readings} == {
        "battery": 80,
        "motion": True,
        "door_open": True,
        "bright": True,
    }

    # Fallback entity catalogs for passive multi-brand BLE models
    assert {d.key for d in ble_entities("switchbot.meter_pro_co2")} >= {"temperature", "humidity", "battery", "co2"}
    assert {d.key for d in ble_entities("qingping.cgpd_0e")} >= {"pm25", "pm10", "pressure", "co2"}
    bth_ents = {d.key: d for d in ble_entities("bthome.v2")}
    assert bth_ents["temperature"].platform is Platform.SENSOR
    assert bth_ents["opening"].platform is Platform.BINARY_SENSOR


def test_zhonghong_zero_copy_and_type_checking_strip() -> None:
    st_frame = zh_proto.build(
        1,
        zh_proto.FN_STATUS,
        zh_proto.ST_ALL,
        1,
        bytes([1, 2, 1, 24, 0x01, 0x02, 25, 0, 0, 0]),
    )
    reader = zh_proto.FrameReader(1)
    assert len(reader.feed(memoryview(st_frame))) == 1
    assert reader.pending == 0

    frames, uid, dropped = zh_proto.decode_datagram(st_frame, 1)
    assert len(frames) == 1 and uid is None and dropped == 0

    src = (
        "from __future__ import annotations\n"
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from typing import Any\n"
        "def greet(name: str) -> str:\n"
        "    msg = f'''hi\n"
        "    {name}'''\n"
        "    return msg\n"
    )
    compacted = strip_python(src)
    assert "TYPE_CHECKING" not in compacted
    assert "{name}'''" in compacted
    ast.parse(compacted)


def test_build_release_zip_lossless_compaction() -> None:
    from scripts.build_release_zip import minify_js

    src = (
        "from __future__ import annotations\n"
        "ITEMS: tuple[int, ...] = (\n"
        "    1,\n"
        "    2,\n"
        ")\n"
        "def f(a: int, b: str = 'x',) -> tuple[dict[str, str], tuple[int]]:\n"
        "    d = {'k': f'{{\"m\": {a}}}',}\n"
        "    single = (a,)\n"
        "    return (d, single)\n"
        "def single_ret(x: int) -> tuple[int]:\n"
        "    return (x,)\n"
    )
    compacted = strip_python(src)
    ast.parse(compacted)
    assert "ITEMS=(" in compacted
    assert ",}" not in compacted
    assert "(a,)" in compacted
    assert "return(x,)" in compacted or "return (x,)" in compacted

    js = (
        "const base = `.a { color: red; }`;\n"
        "const CSS = `\n  ${base}\n  .b { border: 1px solid ${clr}; }\n`;\n"
        "const html = `\n  <div>\n    <span>hi</span>\n    <textarea>\n  keep\n  indent\n</textarea>\n  </div>\n`;\n"
    )
    mjs = minify_js(js)
    assert "<textarea>\n  keep\n  indent\n</textarea>" in mjs
    assert "<div><span>hi</span>" in mjs
    assert "1px solid ${clr}" in mjs
    assert ".b{border:1px solid ${clr}" in mjs or "1px solid ${clr}" in mjs


def test_haier_uss_xiaomi_link_and_io_absorptions(tmp_path: Path) -> None:
    epp = build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x4d\x01", b"\x00\x05")
    assert read_epp_field(epp[12:-1], 1, 0, 16) == 5

    key_hex = "00112233445566778899aabbccddeeff"
    ct = biz_encrypt(9, epp, key_hex, pre4=b"12345")
    sn, body = biz_decrypt(ct, key_hex)
    assert sn == 9 and body == epp

    u, p = derive_gateway_auth("12345678")
    assert u == "0112345678" and len(p) == 32

    import base64

    inner = base64.b64encode(json.dumps({"key": "abc", "vers": 2, "errNo": False}).encode()).decode()
    lk, vers, err = parse_localkey_response(json.dumps({"type": "devLocalkey", "data": inner}))
    assert lk == "abc" and vers == 2 and err is None

    # Link binary codec preallocated list roundtrip
    payload_obj = [1, "a", {"k": [True, False, None, 3.5]}]
    raw = encode_value(payload_obj)
    assert decode_value(raw) == payload_obj
    ftype, seq, val = decode_frame_inner(encode_frame(2, 5, payload_obj)[1:])
    assert (ftype, seq, val) == (2, 5, payload_obj)

    # MIPS unpack_frame rejects overlong ret_topic (> 512B) while allowing normal roundtrips
    overlong_mips = mips_proto.pack_frame(1, "{}", ret_topic="a" * 513)
    assert mips_proto.unpack_frame(overlong_mips) is None
    good_mips = mips_proto.pack_frame(1, '{"ok":1}', ret_topic="local/reply/1")
    fr = mips_proto.unpack_frame(good_mips)
    assert fr is not None and fr.ret_topic == "local/reply/1"

    # Atomic JSON write
    target = tmp_path / "cfg.json"
    atomic_write_json(target, {"a": 1})
    assert json.loads(target.read_text()) == {"a": 1}
