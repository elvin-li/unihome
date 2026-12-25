"""Integration tests for BLE optimizations, Mesh 2.0 TX/RX, and ESPHome Mesh transport."""
from __future__ import annotations



import asyncio
import base64
import os
import struct
import time
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ble import ad, bthome, catalog, mesh, mibeacon
from unihome.ble.adapter import BleAdapter, BleKeyInfo, CachedKeyProvider, MeshNode
from unihome.ble.sources import HaBluetoothSource
from unihome.core import bus as busmod
from unihome.core.bus import AvailEvent, EventBus
from unihome.core.hub import Hub
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router import TransportRouter
from unihome.transports.base import DeviceOffline, NotSupported
from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec
from unihome.transports.esphome_mesh import (
    CAND_BACKOFF_MAX_S,
    CAND_BACKOFF_MIN_S,
    CONTROLLER_RPL_DEFAULT,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    GATT_PROXY_SERVICE_UUID,
    STARTUP_SEQ_STRIDE,
    EspHomeApiError,
    EspHomeMeshTransport,
    EspHomeProxyClient,
    EspHomeProxyPool,
    MeshDeviceSpec,
    MeshRule,
    MeshStateStore,
    NoiseNNpsk0Handshake,
    ProxyCandidate,
)
from unihome.transports.esphome_mesh.api import (
    MSG_BLE_CONN_FREE_RESP,
    MSG_BLE_DEVICE_CONN_RESP,
    MSG_BLE_DEVICE_REQ,
    MSG_BLE_GATT_NOTIFY_DATA_RESP,
    MSG_BLE_GATT_NOTIFY_REQ,
    MSG_BLE_GATT_NOTIFY_RESP,
    MSG_BLE_GATT_SERVICES_DONE,
    MSG_BLE_GATT_SERVICES_REQ,
    MSG_BLE_GATT_SERVICES_RESP,
    MSG_BLE_GATT_WRITE_REQ,
    MSG_BLE_RAW_ADV_RESP,
    MSG_BLE_SUB_ADV_REQ,
    MSG_DEVICE_INFO_REQ,
    MSG_DEVICE_INFO_RESP,
    MSG_EXECUTE_SERVICE_REQ,
    MSG_HELLO_REQ,
    MSG_HELLO_RESP,
    MSG_LIST_ENTITIES_DONE,
    MSG_LIST_ENTITIES_REQ,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    NOISE_CLIENT_HELLO,
    pb_encode_varint,
    pb_field_bytes,
    pb_field_fixed32,
    pb_field_str,
    pb_field_varint,
    pb_iter_views,
)
MAC1 = "A4:C1:38:11:22:33"
KEY16 = bytes(range(16))
NET = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
APP = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")
DEVKEY = bytes.fromhex("00112233445566778899aabbccddeeff")
# ---- 1. ad.py / mibeacon.py / bthome.py / catalog.py ------------------------

def test_ad_sig_mesh_types_and_fields() -> None:
    assert ad.AD_MESH_MESSAGE == 0x2A
    assert ad.AD_MESH_BEACON == 0x2B
    assert ad.mac_from_int(0xA4C138112233) == MAC1

    pdu = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=1, src=0x10, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x01"
    )
    beacon = mesh.build_secure_beacon(NET, 2)
    raw = (
        ad.build_service_data_ad(0xFE95, b"\x58\x50\x5b\x05\x01\x33\x22\x11\x38\xc1\xa4")
        + ad.build_ad_structure(ad.AD_MESH_MESSAGE, pdu)
        + ad.build_ad_structure(ad.AD_MESH_BEACON, beacon)
    )
    parsed = ad.parse_ad_structures(MAC1, -55, raw, source_node="proxy_a", rx_mono=12.5)
    assert parsed.mesh_messages == [pdu]
    assert parsed.mesh_beacons == [beacon]
    assert parsed.source_node == "proxy_a"
    assert parsed.rx_mono == 12.5
def test_mibeacon_v5_mesh_bits_capability_and_legacy_ctr() -> None:
    assert not hasattr(mibeacon, "FE95_UUID16")
    objs = struct.pack("<HBhH", 0x100D, 4, 245, 510)

    # Unprovisioned plain v5 mesh frame (state bits 2..3 == 0)
    raw_unprov = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=1, mac=MAC1, objects=objs, mesh_info=0x0010
    )
    f_unprov = mibeacon.parse_frame(raw_unprov)
    assert f_unprov.mesh_state == 0
    assert f_unprov.mesh_unprovisioned is True

    # Provisioned v5 mesh frame (state bits 2..3 == 2)
    raw_prov = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=2, mac=MAC1, objects=objs, bindkey=KEY16, mesh_info=0x0028
    )
    f_prov = mibeacon.parse_frame(raw_prov)
    assert f_prov.mesh_state == 2
    assert f_prov.mesh_unprovisioned is False

    # 2-byte capability 0x20 IO + bond_ability=3 (0x18) in v5
    raw_cap = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=3, mac=MAC1, objects=objs, bindkey=KEY16, capability=0x38
    )
    f_cap = mibeacon.parse_frame(raw_cap)
    assert f_cap.capability == 0x38
    assert f_cap.mac_le == bytes.fromhex("33221138c1a4")
    plain, cnt = mibeacon.decrypt_payload(f_cap, KEY16)
    assert plain == objs and cnt == 3

    # v2/v3 single-pass CTR matches multi-block keystream
    long_objs = b"\x0d\x10\x04\x01\x00\x02\x00" * 5  # 35 bytes (>2 AES blocks)
    raw_v3 = mibeacon.build_frame(
        version=3, product_id=0x01AA, frame_cnt=4, mac=MAC1, objects=long_objs, bindkey=KEY16[:12], ext_cnt=9
    )
    p3, c3 = mibeacon.decrypt_payload(mibeacon.parse_frame(raw_v3), KEY16[:12])
    assert p3 == long_objs and c3 == (4 | (9 << 8))
def test_bthome_cleanup_and_decrypt_before_dedup() -> None:
    assert not hasattr(bthome, "BTHOME_UUID16S")
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    bus = EventBus()
    prov = CachedKeyProvider([BleKeyInfo(mac=MAC1, bindkey=KEY16, did="bt_dev")])
    adapter = BleAdapter(bus, prov)

    plain = bytes([0x02]) + struct.pack("<h", 2310)
    cnt_b = struct.pack("<I", 42)
    mac_be = bytes.fromhex(MAC1.replace(":", ""))
    nonce = mac_be + struct.pack("<HB", bthome.BTHOME_V2_UUID16, 0x41) + cnt_b
    ct = AESCCM(KEY16, tag_length=4).encrypt(nonce, plain, None)
    # Official BTHome v2: dev_info=0x41 (v2 + enc); MAC comes from advertisement metadata
    payload = bytes([0x41]) + ct[:-4] + cnt_b + ct[-4:]

    assert adapter.ingest_bthome(bthome.BTHOME_V2_UUID16, payload, -55, mac=MAC1, source_node="p1") == 1
    # Forged payload with same counter must fail AEAD BEFORE duplicate check
    forged = bytearray(payload)
    forged[2] ^= 0xFF
    assert adapter.ingest_bthome(bthome.BTHOME_V2_UUID16, bytes(forged), -55, mac=MAC1, source_node="p2") == 0
    assert adapter.stats["decrypt_failed"] == 1
    assert adapter.stats["duplicate"] == 0

    # Valid duplicate from second proxy increments duplicate and updates ProxyObs
    assert adapter.ingest_bthome(bthome.BTHOME_V2_UUID16, payload, -48, mac=MAC1, source_node="p2") == 0
    assert adapter.stats["duplicate"] == 1
    obs = adapter.proxy_observations(MAC1)
    assert obs["p1"].dedup_wins == 1 and obs["p2"].dedup_wins == 0 and obs["p2"].last_rssi == -48
def test_catalog_indexed_bytes_decode() -> None:
    res = catalog.decode_for_model(1371, 0x100D, bytes.fromhex("e4001b02"))
    assert res is not None
    assert {r.key: r.value for r in res} == {"temperature": 22.8, "humidity": 53.9}
# ---- 2. mesh.py security, replay bitmap, SAR TX & correlator ----------------

def test_mesh_ivi_zero_reject_and_node_identity_match() -> None:
    # IVI=1 at iv_index=0 must be rejected
    pdu_iv1 = mesh.encrypt_network_pdu(
        net_key=NET, iv_index=1, ctl=False, ttl=5, seq=1, src=0x10, dst=1, transport_pdu=b"\x00abcd"
    )
    assert mesh.decrypt_network_pdu(pdu_iv1, NET, 0) is None
    assert mesh.decrypt_network_pdu(pdu_iv1, NET, 1) is not None

    # Node Identity 0x01 proxy adv matching
    ik = mesh.identity_key(NET)
    nid = mesh.k3(NET)
    adv_rand = b"\x01\x02\x03\x04\x05\x06\x07\x08"
    h = mesh.aes_ecb(ik, b"\x00" * 6 + adv_rand + struct.pack(">H", 0x0025))[8:16]
    svc_data = b"\x01" + h + adv_rand
    assert mesh.match_proxy_adv(svc_data, nid, identity_key=ik, known_addresses={0x0024, 0x0025}) is True
    assert mesh.match_proxy_adv_addr(svc_data, nid, identity_key=ik, known_addresses={0x0025}) == (True, 0x0025)
    assert mesh.match_proxy_adv(svc_data, nid, identity_key=ik, known_addresses={0x0024}) is False
def test_mesh_rpl_after_mic_and_64bit_sliding_window() -> None:
    dec = mesh.MeshDecoder(NET, APP, iv_index=0, own_address=0x0001)

    # Forged access payload (valid Network key + matching AID, corrupted access MIC) at seq=10 must NOT poison RPL
    valid10 = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=10, src=0x0020, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x01"
    )
    net_dec10 = mesh.decrypt_network_pdu(valid10, NET, 0)
    assert net_dec10 is not None
    bad_tpdu = bytearray(net_dec10.transport_pdu)
    bad_tpdu[-1] ^= 0xFF
    forged = mesh.encrypt_network_pdu(
        net_key=NET, iv_index=0, ctl=False, ttl=5, seq=10, src=0x0020, dst=1, transport_pdu=bytes(bad_tpdu)
    )
    assert dec.ingest_network_pdu(forged) == []
    assert dec.stats["undecryptable"] == 1

    # Legitimate seq=10 arrives after forged seq=10 and succeeds
    ok10 = valid10
    assert len(dec.ingest_network_pdu(ok10)) == 1

    # Out-of-order multi-proxy delivery within 64-bit window (seq=8, then seq=9) succeeds
    ok8 = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=8, src=0x0020, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x00"
    )
    ok9 = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=9, src=0x0020, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x01"
    )
    assert len(dec.ingest_network_pdu(ok8)) == 1
    assert len(dec.ingest_network_pdu(ok9)) == 1
    # Replay of seq=8 is dropped
    assert dec.ingest_network_pdu(ok8) == []
    assert dec.stats["replayed"] == 1

    # Advance to seq=100; seq=20 (delta=80 >= 64) is rejected
    ok100 = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=100, src=0x0020, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x01"
    )
    ok20 = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=20, src=0x0020, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x00"
    )
    assert len(dec.ingest_network_pdu(ok100)) == 1
    assert dec.ingest_network_pdu(ok20) == []
def test_mesh_sar_timeouts_and_segmented_tx_roundtrip() -> None:
    # Proxy SAR 20s timeout
    asm = mesh.ProxyAssembler()
    assert asm.feed(bytes([0x40 | mesh.PROXY_MSG_NETWORK]) + b"\xaa\xbb") is None
    asm._started_at -= 25.0
    assert asm.feed(bytes([0xC0 | mesh.PROXY_MSG_NETWORK]) + b"\xcc") is None

    # Proxy SAR TX splitter (<= 20 bytes per write at MTU 23)
    long_pdu = bytes(range(35))
    chunks = mesh.sar_encode(mesh.PROXY_MSG_NETWORK, long_pdu, mtu=23)
    assert len(chunks) == 2 and all(len(c) <= 20 for c in chunks)
    asm2 = mesh.ProxyAssembler()
    assert asm2.feed(chunks[0]) is None
    assert asm2.feed(chunks[1]) == (mesh.PROXY_MSG_NETWORK, long_pdu)

    # Upper-transport segmented SAR TX (>11B MIoT payload) roundtrips through MeshDecoder
    long_miot = mesh.encode_miot_set(2, 5, b"hello-segmented-payload", ack=True, tid=7)
    assert len(long_miot) > 11
    pdus, used = mesh.build_access_pdus(
        net_key=NET, app_key=APP, iv_index=0, seq=50, src=0x7E88, dst=0x0020, access=long_miot
    )
    assert used == len(pdus) and len(pdus) >= 2
    rx = mesh.MeshDecoder(NET, APP, iv_index=0, own_address=0x0020)
    decoded: list[mesh.MeshMessage] = []
    for p in pdus:
        decoded.extend(rx.ingest_network_pdu(p))
    assert len(decoded) == 1
    assert decoded[0].src == 0x7E88 and decoded[0].dst == 0x0020
async def test_tx_correlator_matches_miot_and_onoff() -> None:
    corr = mesh.TxCorrelator()
    f1 = corr.register(0x0010, 2, 1)
    f2 = corr.register(0x0011, 3, 2)
    f3 = corr.register(0x0012, 2, 1)

    assert corr.resolve(mesh.MeshMessage(0x0010, 0x7E88, "miot_status", {"siid": 2, "piid": 1, "raw": b"\x01"}))
    assert corr.resolve(mesh.MeshMessage(0x0011, 0x7E88, "miot_action_ack", {"siid": 3, "aiid": 2, "raw": b""}))
    assert corr.resolve(mesh.MeshMessage(0x0012, 0x7E88, "onoff", {"on": True}))

    assert (await f1).data["raw"] == b"\x01"
    assert (await f2).kind == "miot_action_ack"
    assert (await f3).data["on"] is True
# ---- 3. adapter.py multi-proxy MiBeacon & HaBluetoothSource -----------------

def test_adapter_mibeacon_decrypt_before_dedup_wrap_and_proxy_obs() -> None:
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(busmod.PROP, props.append)
    prov = CachedKeyProvider([BleKeyInfo(mac=MAC1, bindkey=KEY16, did="mb_1")])
    adapter = BleAdapter(bus, prov)
    objs = struct.pack("<HBhH", 0x100D, 4, 250, 500)

    # First arrival at ext_cnt=0xFFFFFF (full_cnt = 0xFFFFFFFE) via proxy_a
    raw1 = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=0xFE, mac=MAC1, objects=objs, bindkey=KEY16, ext_cnt=0xFFFFFF
    )
    assert adapter.ingest_mibeacon(raw1, -65, source_node="proxy_a") == 2

    # Forged frame at same counter must increment decrypt_failed, NOT duplicate
    bad = bytearray(raw1)
    bad[-2] ^= 0xFF
    assert adapter.ingest_mibeacon(bytes(bad), -40, source_node="proxy_b") == 0
    assert adapter.stats["decrypt_failed"] == 1 and adapter.stats["duplicate"] == 0

    # Duplicate from proxy_b updates ProxyObs without publishing duplicate values
    assert adapter.ingest_mibeacon(raw1, -50, source_node="proxy_b") == 0
    assert adapter.stats["duplicate"] == 1

    # 32-bit counter wrap forward to 0x00000002, then delayed 0xFFFFFFFF from slower proxy_c
    raw_wrap = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=2, mac=MAC1, objects=objs, bindkey=KEY16, ext_cnt=0
    )
    raw_prev = mibeacon.build_frame(
        version=5, product_id=0x055B, frame_cnt=0xFF, mac=MAC1, objects=objs, bindkey=KEY16, ext_cnt=0xFFFFFF
    )
    assert adapter.ingest_mibeacon(raw_wrap, -62, source_node="proxy_a") == 2
    assert adapter.ingest_mibeacon(raw_prev, -58, source_node="proxy_c") == 2
    assert adapter.ingest_mibeacon(raw_prev, -58, source_node="proxy_b") == 0

    obs = adapter.proxy_observations(MAC1)
    assert obs["proxy_a"].dedup_wins == 2
    assert obs["proxy_b"].pkt_count == 2 and obs["proxy_b"].dedup_wins == 0
    assert obs["proxy_c"].dedup_wins == 1
    best_name, _ = adapter.best_proxy(MAC1)  # type: ignore[misc]
    assert best_name == "proxy_b"
def test_ha_bluetooth_source_forwards_mesh_and_source_node(monkeypatch) -> None:
    import sys
    from types import ModuleType

    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(busmod.PROP, props.append)
    adapter = BleAdapter(bus)
    adapter.set_mesh(mesh.MeshDecoder(NET, APP, own_address=1), [MeshNode("m1", 0x10)])

    pdu = mesh.build_unsegmented_access_pdu(
        net_key=NET, app_key=APP, iv_index=0, seq=1, src=0x10, dst=1, access=mesh.OP_ONOFF_STATUS + b"\x01"
    )
    raw_ad = ad.build_ad_structure(ad.AD_MESH_MESSAGE, pdu)
    callbacks: list[Any] = []
    fake_bt = ModuleType("homeassistant.components.bluetooth")
    fake_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")
    fake_bt.async_register_callback = lambda _h, cb, _m, _mode: callbacks.append(cb) or (lambda: None)
    fake_bt.async_discovered_service_info = lambda _h, connectable=False: []
    if "homeassistant" not in sys.modules:
        fake_ha = ModuleType("homeassistant")
        monkeypatch.setitem(sys.modules, "homeassistant", fake_ha)
    if "homeassistant.components" not in sys.modules:
        fake_comp = ModuleType("homeassistant.components")
        monkeypatch.setitem(sys.modules, "homeassistant.components", fake_comp)
    monkeypatch.setattr(sys.modules["homeassistant.components"], "bluetooth", fake_bt, raising=False)
    monkeypatch.setitem(sys.modules, "homeassistant.components.bluetooth", fake_bt)

    src = HaBluetoothSource(adapter, SimpleNamespace())
    assert src.start() is True
    callbacks[-1](
        SimpleNamespace(
            address="AA:BB:CC:DD:EE:01",
            rssi=-52,
            name="",
            source="esp_hallway",
            service_data={},
            raw=raw_ad,
        ),
        None,
    )
    assert len(props) == 1 and props[0].value is True
    assert adapter.proxy_observations("AA:BB:CC:DD:EE:01")["esp_hallway"].last_rssi == -52
    src.stop()
# ---- 4. Pure-Python Noise :6053 API client loopback test --------------------

async def test_esphome_api_noise_client_loopback_adv_and_tx() -> None:
    psk = os.urandom(32)
    psk_b64 = base64.b64encode(psk).decode("ascii")
    received_advs: list[ad.Advertisement] = []
    sent_mesh_pdus: list[bytes] = []

    def _frame(msg_type: int, payload: bytes, enc_cs: Any) -> bytes:
        hdr = struct.pack(">HH", msg_type, len(payload))
        ct = enc_cs.encrypt_with_ad(b"", hdr + payload)
        return bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF)) + ct

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hello = await reader.readexactly(3)
            assert hello == NOISE_CLIENT_HELLO
            fhdr = await reader.readexactly(3)
            fbody = await reader.readexactly((fhdr[1] << 8) | fhdr[2])
            assert fbody[0] == 0x00
            hs = NoiseNNpsk0Handshake(psk, initiator=False)
            hs.read_message_1(fbody[1:])
            msg2, srv_enc, srv_dec = hs.write_message_2(b"")
            srv_hello = b"\x01server\x00"
            writer.write(bytes((0x01, 0, len(srv_hello))) + srv_hello)
            hs_resp = b"\x00" + msg2
            writer.write(bytes((0x01, 0, len(hs_resp))) + hs_resp)
            await writer.drain()

            while True:
                rh = await reader.readexactly(3)
                ct = await reader.readexactly((rh[1] << 8) | rh[2])
                pt = srv_dec.decrypt_with_ad(b"", ct)
                mtype, mlen = struct.unpack_from(">HH", pt, 0)
                mpayload = pt[4:4 + mlen]

                if mtype == MSG_HELLO_REQ:
                    resp = pb_field_varint(1, 1) + pb_field_varint(2, 10) + pb_field_str(4, "proxy_noise")
                    writer.write(_frame(MSG_HELLO_RESP, resp, srv_enc))
                elif mtype == MSG_DEVICE_INFO_REQ:
                    resp = (
                        pb_field_str(2, "proxy_noise")
                        + pb_field_str(3, "AA:BB:CC:00:00:01")
                        + pb_field_str(4, "2026.9.0")
                        + pb_field_varint(15, 0x07)
                    )
                    writer.write(_frame(MSG_DEVICE_INFO_RESP, resp, srv_enc))
                elif mtype == MSG_LIST_ENTITIES_REQ:
                    svc = pb_field_str(1, "send_mesh_pdu") + pb_field_fixed32(2, 0x12345678)
                    writer.write(_frame(MSG_LIST_ENTITIES_SERVICE_RESP, svc, srv_enc))
                    writer.write(_frame(MSG_LIST_ENTITIES_DONE, b"", srv_enc))
                elif mtype == MSG_BLE_SUB_ADV_REQ:
                    writer.write(_frame(MSG_BLE_CONN_FREE_RESP, pb_field_varint(1, 2) + pb_field_varint(2, 3), srv_enc))
                    raw_adv = ad.build_service_data_ad(0x1828, b"\x00" + mesh.k3(NET))
                    item = pb_field_varint(1, 0xA4C138112233) + pb_field_varint(2, 100) + pb_field_bytes(4, raw_adv)
                    writer.write(_frame(MSG_BLE_RAW_ADV_RESP, pb_field_bytes(1, item), srv_enc))
                elif mtype == MSG_EXECUTE_SERVICE_REQ:
                    for fn, wt, val in pb_iter_views(mpayload):
                        if fn == 2 and wt == 2:
                            for sfn, swt, sval in pb_iter_views(val):  # type: ignore[arg-type]
                                if sfn == 4 and swt == 2:
                                    sent_mesh_pdus.append(bytes.fromhex(bytes(sval).decode("ascii")))  # type: ignore[arg-type]
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()

    srv = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    client = EspHomeProxyClient(
        "127.0.0.1",
        port,
        noise_psk=psk_b64,
        on_raw_adv=lambda _n, adv: received_advs.append(adv),
    )
    try:
        info = await client.connect(timeout=12.0)
        assert info.name == "proxy_noise" and client.supports_adv_tx
        await client.subscribe_bluetooth()
        for _ in range(30):
            if received_advs:
                break
            await asyncio.sleep(0.02)
        assert len(received_advs) == 1
        assert received_advs[0].source_node == "proxy_noise"
        assert received_advs[0].mesh_proxy == b"\x00" + mesh.k3(NET)
        assert client.connections_free == 2

        test_pdu = b"\x68" + b"\x01" * 13
        assert await client.send_adv_mesh_pdu(test_pdu) is True
        for _ in range(20):
            if sent_mesh_pdus:
                break
            await asyncio.sleep(0.02)
        assert sent_mesh_pdus == [test_pdu]
    finally:
        await client.close()
        srv.close()
        await srv.wait_closed()
async def test_esphome_api_plaintext_and_gatt_proxy_loopback() -> None:
    notifies: list[tuple[int, int, bytes]] = []
    gatt_writes: list[bytes] = []

    def _pt_frame(msg_type: int, payload: bytes) -> bytes:
        return b"\x00" + pb_encode_varint(len(payload)) + pb_encode_varint(msg_type) + payload

    async def _read_pt_varint(reader: asyncio.StreamReader) -> int:
        res = shift = 0
        while True:
            b = (await reader.readexactly(1))[0]
            res |= (b & 0x7F) << shift
            if not (b & 0x80):
                return res
            shift += 7

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                pre = (await reader.readexactly(1))[0]
                assert pre == 0x00
                mlen = await _read_pt_varint(reader)
                mtype = await _read_pt_varint(reader)
                mpayload = await reader.readexactly(mlen) if mlen else b""
                if mtype == MSG_HELLO_REQ:
                    writer.write(_pt_frame(MSG_HELLO_RESP, pb_field_varint(1, 1) + pb_field_varint(2, 10)))
                elif mtype == MSG_DEVICE_INFO_REQ:
                    writer.write(_pt_frame(MSG_DEVICE_INFO_RESP, pb_field_str(2, "plain_proxy") + pb_field_varint(15, 0x07)))
                elif mtype == MSG_LIST_ENTITIES_REQ:
                    writer.write(_pt_frame(MSG_LIST_ENTITIES_DONE, b""))
                elif mtype == MSG_BLE_DEVICE_REQ:
                    addr = next(int(v) for fn, wt, v in pb_iter_views(mpayload) if fn == 1 and wt == 0)
                    writer.write(_pt_frame(
                        MSG_BLE_DEVICE_CONN_RESP,
                        pb_field_varint(1, addr) + pb_field_varint(2, 1) + pb_field_varint(3, 23),
                    ))
                elif mtype == MSG_BLE_GATT_SERVICES_REQ:
                    addr = next(int(v) for fn, wt, v in pb_iter_views(mpayload) if fn == 1 and wt == 0)
                    ch_in = pb_field_varint(2, 10) + pb_field_varint(5, 0x2ADD)
                    ch_out = pb_field_varint(2, 11) + pb_field_varint(5, 0x2ADE)
                    svc = pb_field_varint(2, 1) + pb_field_varint(4, 0x1828) + pb_field_bytes(3, ch_in) + pb_field_bytes(3, ch_out)
                    writer.write(_pt_frame(MSG_BLE_GATT_SERVICES_RESP, pb_field_varint(1, addr) + pb_field_bytes(2, svc)))
                    writer.write(_pt_frame(MSG_BLE_GATT_SERVICES_DONE, pb_field_varint(1, addr)))
                elif mtype == MSG_BLE_GATT_NOTIFY_REQ:
                    addr = next(int(v) for fn, wt, v in pb_iter_views(mpayload) if fn == 1 and wt == 0)
                    handle = next(int(v) for fn, wt, v in pb_iter_views(mpayload) if fn == 2 and wt == 0)
                    writer.write(_pt_frame(MSG_BLE_GATT_NOTIFY_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle)))
                elif mtype == MSG_BLE_GATT_WRITE_REQ:
                    addr = handle = 0
                    data = b""
                    for fn, wt, v in pb_iter_views(mpayload):
                        if fn == 1 and wt == 0:
                            addr = int(v)  # type: ignore[arg-type]
                        elif fn == 2 and wt == 0:
                            handle = int(v)  # type: ignore[arg-type]
                        elif fn == 4 and wt == 2:
                            data = bytes(v)  # type: ignore[arg-type]
                    gatt_writes.append(data)
                    writer.write(_pt_frame(
                        MSG_BLE_GATT_NOTIFY_DATA_RESP,
                        pb_field_varint(1, addr) + pb_field_varint(2, 11) + pb_field_bytes(3, b"\x00\xab"),
                    ))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()

    srv = await asyncio.start_server(_serve, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    client = EspHomeProxyClient(
        "127.0.0.1",
        port,
        on_gatt_notify=lambda _n, addr, h, data: notifies.append((addr, h, data)),
    )
    try:
        info = await client.connect(timeout=5.0)
        assert info.name == "plain_proxy" and client.supports_active_ble
        mtu = await client.ble_connect(0x112233445566)
        assert mtu == 23
        svcs = await client.ble_get_services(0x112233445566)
        assert svcs[0].uuid == GATT_PROXY_SERVICE_UUID
        await client.ble_start_notify(0x112233445566, 11)
        await client.ble_write_gatt(0x112233445566, 10, b"\x02\xff")
        for _ in range(20):
            if notifies:
                break
            await asyncio.sleep(0.02)
        assert gatt_writes == [b"\x02\xff"]
        assert notifies == [(0x112233445566, 11, b"\x00\xab")]
    finally:
        await client.close()
        srv.close()
        await srv.wait_closed()
# ---- 5. state.py, pool.py, transport.py, manager.py integration -------------

def test_state_store_rpl_isolation_stride_and_persistence(tmp_path) -> None:
    st_path = tmp_path / "mesh_state.json"
    store = MeshStateStore(
        st_path,
        net_key=NET,
        app_key=APP,
        unicast_address=1,
        devices={"m1": MeshDeviceSpec(did="m1", pri_address=0x0010)},
    )
    addr = store.ensure_rpl_isolation()
    assert addr == CONTROLLER_RPL_DEFAULT
    assert store.apply_startup_stride() == 1 + STARTUP_SEQ_STRIDE
    store.record_learned_rule("m1", MeshRule(2, 1, "bool", 0, "8204"), learned_proto="sig")

    reloaded = MeshStateStore(st_path, net_key=NET, app_key=APP)
    assert reloaded.unicast_address == CONTROLLER_RPL_DEFAULT
    assert reloaded.seq == 1 + STARTUP_SEQ_STRIDE
    assert reloaded.devices["m1"].learned_rules[(2, 1)].notify == "8204"
    assert reloaded.devices["m1"].learned_proto == "sig"
async def test_pool_backoff_roaming_coexistence_and_manager_socket_sharing() -> None:
    bus = EventBus()
    adapter = BleAdapter(bus)
    state = MeshStateStore(net_key=NET, app_key=APP)
    ext_active = False

    class _MockManagerClient:
        def __init__(self, nid: str, *, flags: int = 0x07, free: int = 1, adv_tx: bool = True) -> None:
            self.nid = nid
            self.flags = flags
            self.connections_free = free
            self.connections_limit = 3
            self.adv_cb: Any = None
            self.writes: list[tuple[int, int, bytes]] = []
            self.adv_tx_pdus: list[bytes] = []
            self.ble_connects = 0
            self.ble_disconnects = 0
            self.services = {"send_mesh_pdu": SimpleNamespace(name="send_mesh_pdu", key=1)} if adv_tx else {}

        async def connect(self, login: bool = True) -> None:
            pass

        async def disconnect(self) -> None:
            pass

        async def device_info(self):
            return SimpleNamespace(
                name=self.nid, friendly_name=self.nid, mac_address="AA:BB:CC:00:00:01",
                esphome_version="2026.9.0", bluetooth_proxy_feature_flags=self.flags,
            )

        async def list_entities_services(self):
            class SwitchInfo:
                def __init__(self, key: int, name: str, object_id: str, entity_category: int = 0) -> None:
                    self.key = key
                    self.name = name
                    self.object_id = object_id
                    self.entity_category = entity_category

            sw1 = SwitchInfo(1, "Relay 1", "relay_1")
            sw_rst = SwitchInfo(2, "Restart Device", "restart_device", entity_category=2)
            return [sw1, sw_rst], list(self.services.values())

        def subscribe_states(self, _cb):
            return lambda: None

        def subscribe_bluetooth_le_raw_advertisements(self, cb):
            self.adv_cb = cb
            return lambda: None

        def subscribe_bluetooth_connections_free(self, cb):
            cb(self.connections_free, self.connections_limit)
            return lambda: None

        def switch_command(self, key: int, state_val: bool) -> None:
            pass

        async def ble_connect(self, addr: int, **_kw: Any) -> int:
            self.ble_connects += 1
            return 23

        async def ble_disconnect(self, addr: int) -> None:
            self.ble_disconnects += 1

        async def ble_get_services(self, addr: int, **_kw: Any):
            return [
                SimpleNamespace(
                    uuid=GATT_PROXY_SERVICE_UUID,
                    characteristics=[
                        SimpleNamespace(uuid=GATT_PROXY_DATA_IN_UUID, handle=10, cccd_handle=0),
                        SimpleNamespace(uuid=GATT_PROXY_DATA_OUT_UUID, handle=11, cccd_handle=12),
                    ],
                )
            ]

        async def ble_start_notify(self, addr: int, handle: int, **_kw: Any) -> None:
            pass

        async def ble_write_descriptor(self, addr: int, handle: int, data: bytes, **_kw: Any) -> None:
            pass

        async def ble_write_gatt(self, addr: int, handle: int, data: bytes, **_kw: Any) -> None:
            self.writes.append((addr, handle, data))

        async def send_adv_mesh_pdu(self, net_pdu: bytes) -> bool:
            self.adv_tx_pdus.append(net_pdu)
            return True

    clients: dict[str, _MockManagerClient] = {}
    mgr = EspHomeManager(
        client_factory=lambda s: clients.setdefault(s.node_id, _MockManagerClient(s.node_id))
    )
    mgr.set_specs([
        EspHomeNodeSpec("p_a", "p_a", "Proxy A", "10.0.0.10"),
        EspHomeNodeSpec("p_b", "p_b", "Proxy B", "10.0.0.11"),
    ])
    await mgr.connect("p_a")
    await mgr.connect("p_b")

    # Switch discovery + diagnostic/restart guard + service discovery
    assert mgr.list_services("p_a")
    assert mgr.node_health("p_a")["supports_mesh_service"] is True
    assert mgr.node_health("p_a")["ble_slots_free"] == 1
    snap_a = await mgr.set_switch("p_a", "Relay 1", True)
    assert any(s["name"] == "Relay 1" and s["state"] is True for s in snap_a["switches"])
    with pytest.raises(PermissionError):
        await mgr.set_switch("p_a", "Restart Device", True)
    assert await mgr.execute_service("p_a", "send_mesh_pdu", {"pdu_hex": "00" * 14}) is True
    assert len(clients["p_a"].adv_tx_pdus) == 1

    # Socket sharing: pool attaches to mgr without opening new TCP sockets
    dec = mesh.MeshDecoder(NET, APP, own_address=state.unicast_address)
    pool = EspHomeProxyPool(
        adapter,
        state,
        decoder=dec,
        external_gatt_active=lambda: ext_active,
        roam_delta_db=6,
        roam_cooldown_s=30.0,
    )
    detach = pool.attach_esphome_manager(mgr)
    assert set(pool._shared_nodes) == {"p_a", "p_b"}

    # Emit 0x1828 proxy ads through mgr's BLE callback -> pool ingests with source_node
    nid = mesh.k3(NET)
    proxy_ad = ad.build_service_data_ad(0x1828, b"\x00" + nid)
    clients["p_a"].adv_cb(SimpleNamespace(advertisements=[
        SimpleNamespace(address=0x112233445501, rssi=-70, address_type=0, data=proxy_ad)
    ]))
    clients["p_b"].adv_cb(SimpleNamespace(advertisements=[
        SimpleNamespace(address=0x112233445502, rssi=-60, address_type=0, data=proxy_ad)
    ]))
    assert mgr.node_health("p_a")["adv_rx_per_s"] > 0

    best = pool.select_best_candidate()
    assert best is not None and best.proxy_key == "p_b" and best.rssi == -60

    # HA Bleak coexistence guard blocks GATT connect when external_gatt_active is True
    ext_active = True
    assert await pool.connect_gatt_candidate(best) is False
    ext_active = False
    assert await pool.connect_gatt_candidate(best) is True
    assert pool.active_session is not None and pool.active_session.proxy_key == "p_b"
    assert clients["p_b"].writes  # Proxy config blacklist filter written

    # Roam hysteresis: +5 dB or <30s does not roam; >=+6 dB after 30s does roam
    cand_strong = ProxyCandidate("p_a", "11:22:33:44:55:01", 0, -55, time.monotonic())
    assert pool.should_roam(cand_strong) is False
    pool.active_session.connected_at -= 35.0
    assert pool.should_roam(cand_strong) is False  # only +5 dB (-55 vs -60)
    cand_strong.rssi = -54
    assert pool.should_roam(cand_strong) is True

    # Per-(proxy, mac) jittered exponential backoff in [5s, 120s]
    d1 = pool._record_cand_failure("p_a", "11:22:33:44:55:01")
    d2 = pool._record_cand_failure("p_a", "11:22:33:44:55:01")
    assert CAND_BACKOFF_MIN_S <= d1 <= CAND_BACKOFF_MAX_S
    assert d2 > d1 and d2 <= CAND_BACKOFF_MAX_S

    # 0x2A ADV-TX cascade when GATT session is dropped
    await pool._disconnect_session()
    ok, bearer, _detail = await pool.send_mesh_pdus_detailed([b"\x68" + b"\x02" * 13])
    assert ok is True and bearer == "adv_0x2a"

    detach()
    await pool.stop()
    await mgr.async_close()
async def test_esphome_mesh_transport_rtt_channel_and_avail() -> None:
    bus = EventBus()
    avails: list[AvailEvent] = []
    bus.subscribe(busmod.AVAILABILITY, avails.append)

    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={
            "mesh_switch": MeshDeviceSpec(
                did="mesh_switch", mac=MAC1, pri_address=0x0010, category="switch"
            )
        },
    )
    transport = EspHomeMeshTransport(bus, state, ack_timeout_s=1.0)
    assert transport.channel == "passive"

    # Simulate an active connected proxy client with ADV-TX and inject replies
    class _FakeTxProxy:
        name = "p1"
        connected = True
        connections_free = 1
        supports_adv_tx = True

        def __init__(self) -> None:
            self.tx: list[bytes] = []
            self.reply_seq = 10
            self.rx_node = mesh.MeshDecoder(NET, APP, iv_index=state.iv_index, own_address=0x0010)

        async def send_adv_mesh_pdu(self, net_pdu: bytes) -> bool:
            self.tx.append(net_pdu)
            # Decode controller's TX (including multi-segment SAR) and synthesize a reply into BleAdapter
            msgs = self.rx_node.ingest_network_pdu(net_pdu)
            for m in msgs:
                if m.kind == "vendor":
                    op = bytes.fromhex(m.data["opcode"])
                    params = bytes.fromhex(m.data["params"])
                    if op == mesh.OP_MIOT_GET:
                        reply_acc = mesh.OP_MIOT_STATUS + bytes([params[0], params[1], 1])
                    elif op == mesh.OP_MIOT_ACTION:
                        reply_acc = mesh.OP_MIOT_ACTION_ACK + bytes([params[0], params[1]])
                    else:
                        reply_acc = mesh.OP_MIOT_STATUS + bytes([params[0], params[1], 1])
                elif m.kind == "sig" and m.data.get("opcode") in ("8201", "8202"):
                    reply_acc = mesh.OP_ONOFF_STATUS + b"\x01"
                else:
                    continue
                self.reply_seq += 1
                reply_pdu = mesh.build_unsegmented_access_pdu(
                    net_key=NET, app_key=APP, iv_index=state.iv_index, seq=self.reply_seq,
                    src=0x0010, dst=state.unicast_address, access=reply_acc,
                )
                asyncio.get_running_loop().call_soon(
                    transport.adapter.ingest_mesh_pdu, reply_pdu, transport.kind
                )
            return True

        async def close(self) -> None:
            pass

    fake_p = _FakeTxProxy()
    transport.pool._clients["p1"] = fake_p
    await transport.start()
    assert transport.channel == "adv_0x2a"
    assert any(isinstance(a, AvailEvent) and a.origin is transport for a in avails)

    # get_props & set_props measure real RTT
    res_get = await transport.get_props([PropKey("mesh_switch", 2, 1)])
    assert res_get[0].value is True and res_get[0].source is transport.kind
    assert transport.health.rtt_ms_ewma is not None and transport.health.rtt_ms_ewma >= 0.0

    res_set = await transport.set_props([PropValue(PropKey("mesh_switch", 2, 1), True)])
    assert res_set[0].code == 0

    # call_action with >11B payload triggers upper-transport segmented SAR TX
    act_res = await transport.call_action(ActionCall("mesh_switch", 4, 1, ("long-action-payload",)))
    assert act_res["code"] == 0 and act_res["bearer"] == "adv_0x2a"
    assert len(fake_p.tx) >= 2  # Segmented across >=2 Network PDUs

    await transport.stop()
# ---- 6. v0.7.0 / v0.8.0 link hardening, SAR Ack, Groups & Curtain ----

async def test_esphome_v08_scanner_state_keepalive_and_watchdog() -> None:
    from unihome.transports.esphome_mesh import EspHomeDeviceInfo
    from unihome.transports.esphome_mesh.api import (
        BLE_PROXY_FEATURE_STATE_AND_MODE,
        MSG_BLE_SCANNER_STATE_RESP,
    )
    from unihome.transports.esphome_mesh.pool import _is_stale_gatt_connect_error

    client = EspHomeProxyClient("10.0.0.5", name="scan_node")
    client.device_info_obj = EspHomeDeviceInfo(
        name="scan_node",
        bluetooth_proxy_feature_flags=BLE_PROXY_FEATURE_STATE_AND_MODE,
    )
    client._connected = True
    client.server_keepalive_interval = 45
    assert client._effective_ping_timing() == (45.0, 67.5)

    sent_msgs: list[tuple[int, bytes]] = []

    async def _fake_write(packets, **_kw):
        sent_msgs.extend(packets)

    client._write_and_drain = _fake_write  # type: ignore[method-assign]
    client._sub_retry_delays = (0.01, 0.01)
    await client.subscribe_ble_adv()
    assert client._sub_watchdog_task is not None
    await asyncio.sleep(0.05)
    assert client.subscription_conflict is True
    assert any(mtype == MSG_BLE_SUB_ADV_REQ for mtype, _ in sent_msgs)

    scanner_pb = pb_field_varint(1, 2) + pb_field_varint(2, 1) + pb_field_varint(3, 1)
    client._dispatch_packet(MSG_BLE_SCANNER_STATE_RESP, scanner_pb)
    assert client.subscription_confirmed is True
    assert client.subscription_conflict is False
    assert client.scanner_state == 2 and client.scanner_mode == 1
    assert client._sub_watchdog_task is None

    exc_3e = EspHomeApiError("connect failed", error_code=0x3E)
    assert exc_3e.error_code == 0x3E
    assert _is_stale_gatt_connect_error(exc_3e, client) is True
    await client.close()
def test_pool_backoff_circuit_breaker_health_and_segment_ack() -> None:
    from unihome.transports.esphome_mesh import BreakerState, ConnectionBackoff, ProxyCircuitBreaker, ProxyHealth

    now = [100.0]
    br = ProxyCircuitBreaker(failures=2, cooldown=5.0, max_cooldown=20.0, clock=lambda: now[0])
    assert br.state is BreakerState.CLOSED and br.acquire() is True
    br.record_failure()
    assert br.state is BreakerState.CLOSED
    br.record_failure()
    assert br.state is BreakerState.OPEN and br.acquire() is False
    now[0] += 6.0
    assert br.state is BreakerState.HALF_OPEN and br.acquire() is True
    assert br.acquire() is False
    br.record_success()
    assert br.state is BreakerState.CLOSED

    bo = ConnectionBackoff(1.0, 10.0, spread=0.0, stable_s=15.0, settle_s=0.5)
    assert bo.after_session(3.0) == 1.0
    assert bo.after_session(20.0) == 0.5 and bo.attempt == 0

    h = ProxyHealth()
    h.observe_rssi(-60)
    h.record_outcome(True)
    assert h.ema_rssi == -60.0 and h.success_rate > 0.75

    # Segmented unicast RX to controller queues a CTL=1 Segment Ack Network PDU
    ack_seqs = iter(range(50, 70))
    dec = mesh.MeshDecoder(NET, APP, iv_index=0, own_address=0x0010, controller_addr=0x0010, next_seq=lambda: next(ack_seqs))
    long_access = mesh.OP_MIOT_STATUS + bytes([2, 1]) + b"long-segmented-reply"
    segs, _ = mesh.build_access_pdus(
        net_key=NET, app_key=APP, iv_index=0, seq=10, src=0x0022, dst=0x0010, access=long_access,
    )
    assert len(segs) >= 2
    out_msgs = []
    for seg_pdu in segs:
        out_msgs.extend(dec.ingest_network_pdu(seg_pdu))
    assert len(out_msgs) == 1
    acks = dec.pop_pending_segment_acks()
    assert len(acks) == 1
    ctl_pdu = mesh.decrypt_network_pdu(acks[0], NET, 0)
    assert ctl_pdu is not None and ctl_pdu.ctl is True and ctl_pdu.src == 0x0010 and ctl_pdu.dst == 0x0022
async def test_esphome_mesh_group_multicast_curtain_and_stale_gatt_retry() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={
            "grp_room": MeshDeviceSpec(did="grp_room", pri_address=0xC001, category="light"),
            "curtain_1": MeshDeviceSpec(did="curtain_1", pri_address=0x0033, category="curtain"),
        },
    )
    tr = EspHomeMeshTransport(bus, state, ack_timeout_s=0.2)

    class _FakeGattAndAdvProxy:
        name = "p_retry"
        connected = True
        connections_free = 1
        supports_adv_tx = True
        supports_remote_caching = False

        def __init__(self) -> None:
            self.adv_tx: list[bytes] = []
            self.connect_attempts = 0
            self.disconnects = 0

        async def ble_connect(self, addr: int, **_kw: Any) -> int:
            self.connect_attempts += 1
            if self.connect_attempts == 1:
                raise EspHomeApiError("BLE connect failed (err=62)", error_code=0x3E)
            return 23

        async def ble_disconnect(self, addr: int) -> None:
            self.disconnects += 1

        async def ble_get_services(self, addr: int, **_kw: Any):
            return [
                SimpleNamespace(
                    uuid=GATT_PROXY_SERVICE_UUID,
                    characteristics=[
                        SimpleNamespace(uuid=GATT_PROXY_DATA_IN_UUID, handle=10, cccd_handle=0),
                        SimpleNamespace(uuid=GATT_PROXY_DATA_OUT_UUID, handle=11, cccd_handle=0),
                    ],
                )
            ]

        async def ble_start_notify(self, addr: int, handle: int, **_kw: Any) -> None:
            pass

        async def ble_write_gatt(self, addr: int, handle: int, data: bytes, **_kw: Any) -> None:
            self.adv_tx.append(data)

        async def send_adv_mesh_pdu(self, net_pdu: bytes) -> bool:
            self.adv_tx.append(net_pdu)
            return True

        async def close(self) -> None:
            pass

    proxy = _FakeGattAndAdvProxy()
    tr.pool._clients["p_retry"] = proxy

    # Stale 0x3E error triggers disconnect + single retry -> succeeds on attempt 2 even without CCCD 0x2902
    cand = ProxyCandidate("p_retry", "AA:BB:CC:00:11:22", 0, -58, time.monotonic())
    assert await tr.pool.connect_gatt_candidate(cand, timeout=10.0) is True, tr.pool.last_gatt_error
    assert proxy.connect_attempts == 2 and proxy.disconnects >= 1
    await tr.pool._disconnect_session()

    # Mesh Group write uses unack AppKey multicast immediately (no Ack wait), and get_props rejects groups
    rx_member = mesh.MeshDecoder(NET, APP, iv_index=state.iv_index, own_address=0x0040)
    res_grp = await tr.set_props([PropValue(PropKey("grp_room", 2, 1), True)])
    assert res_grp[0].code == 0 and len(proxy.adv_tx) >= 1
    decoded_grp = rx_member.ingest_network_pdu(proxy.adv_tx[-1])
    assert decoded_grp and decoded_grp[0].dst == 0xC001
    assert decoded_grp[0].kind == "sig" and decoded_grp[0].data["opcode"] == "8203"
    with pytest.raises(NotSupported):
        await tr.get_props([PropKey("grp_room", 2, 1)])

    # Curtain piid=1 learns uint8 (not bool) on C5 MIoT status reports
    state.devices["curtain_1"].learned_rules.clear()
    curtain_msg = mesh.MeshMessage(src=0x0033, dst=state.unicast_address, kind="miot_status", data={"siid": 2, "piid": 1, "raw": b"\x01"})
    tr._learn_from_message(curtain_msg, "p_retry")
    assert state.devices["curtain_1"].learned_rules[(2, 1)].fmt == "uint8"
    grp_pdus = tr.build_group_command_pdus(0xC001, brightness_pct=50, color_temp_k=4000)
    assert len(grp_pdus) == 1
    await tr.stop()
async def test_esphome_v09_health_seeds_climate_rgb_and_pacing(tmp_path, monkeypatch) -> None:
    from unihome.transports.esphome_mesh import pool as poolmod
    from unihome.transports.esphome_mesh.transport import _resolve_rule_target

    state_file = tmp_path / "mesh_state.json"
    state = MeshStateStore(
        state_file,
        net_key=NET,
        app_key=APP,
        devices={
            "clim_1": MeshDeviceSpec(did="clim_1", pri_address=0x0044, category="climate"),
        },
    )
    assert _resolve_rule_target(state.devices["clim_1"], 2, 3, for_set=True) == (0x0044, "C5", "", False)

    tr = EspHomeMeshTransport(EventBus(), state, ack_timeout_s=0.1)
    tr.pool.import_health_seeds({"p_fast": {"rtt_ms": 14.5, "ema_rssi": -54.0, "success_rate": 0.92}})
    exported = tr.pool.export_health_seeds()
    assert exported["p_fast"]["rtt_ms"] == 14.5
    assert exported["p_fast"]["ema_rssi"] == -54.0
    assert exported["p_fast"]["success_rate"] == pytest.approx(0.8775, abs=1e-4)

    # Verify stop persists seeds into MeshStateStore and reloads cleanly
    await tr.stop()
    reloaded = MeshStateStore(state_file, net_key=NET, app_key=APP)
    assert reloaded.proxy_health_seeds["p_fast"]["rtt_ms"] == 14.5

    # Verify 12 ms GATT chunk pacing helper
    sleeps: list[float] = []
    writes: list[bytes] = []

    async def _rec_sleep(d: float) -> None:
        sleeps.append(d)

    class _PaceClient:
        async def ble_write_gatt(self, addr: int, handle: int, data: bytes, **_kw: Any) -> None:
            writes.append(data)

    monkeypatch.setattr(poolmod.asyncio, "sleep", _rec_sleep)
    await poolmod._write_gatt_chunks_paced(_PaceClient(), 1, 10, [b"a", b"b", b"c"])
    assert writes == [b"a", b"b", b"c"]
    assert sleeps == [poolmod._GATT_SAR_PACE_S, poolmod._GATT_SAR_PACE_S]

    # Group RGB multicast
    await state.ensure_seq_reserved(1, fsync=True)
    rx_member = mesh.MeshDecoder(NET, APP, iv_index=state.iv_index, own_address=0x0040)
    rgb_pdus = tr.build_group_command_pdus(0xC001, rgb_u32=0xFF3366, color_piid=4)
    assert len(rgb_pdus) == 1
    dec_rgb = rx_member.ingest_network_pdu(rgb_pdus[0])
    assert dec_rgb and dec_rgb[0].dst == 0xC001 and dec_rgb[0].data["opcode"] == "c48f03"
async def test_esphome_yaml_dir_shared_manager_ble_filter_and_pdu_hex_execute_service() -> None:
    from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec
    from unihome.stack import DEFAULT_OPTIONS, Providers, Stack, StackParts, TransportKind

    # 1. allow_shared_manager enables TransportKind.ESPHOME_MESH when cloud keys exist without static proxies
    norm = {
        **DEFAULT_OPTIONS,
        "transports": {
            TransportKind.ESPHOME_MESH: {"enabled": None, "options": {"allow_shared_manager": True}},
        },
    }

    class _KeyProv:
        def ble_mesh_keys(self) -> dict[str, Any]:
            return {"net_key": NET, "app_key": APP}

    stack = Stack(options=norm, bus=EventBus(), providers=Providers(tokens=_KeyProv()), parts=StackParts())
    found, reason, _extra, _ = await stack._detect(TransportKind.ESPHOME_MESH)
    assert found is True and "shared BLE Mesh" in reason

    # 2. Non-BLE ESP8266 node excluded from _shared_nodes; BLE/send_mesh_pdu node auto-bound;
    #    APIClient-style execute_service receives clean {"pdu_hex": ...} without net_pdu/net_pdus keys.
    class _SvcArg:
        def __init__(self, name: str) -> None:
            self.name = name

    class _RealStyleApiClient:
        def __init__(self, nid: str, *, flags: int, with_mesh_svc: bool) -> None:
            self.nid = nid
            self.flags = flags
            self.services = (
                {"send_mesh_pdu": SimpleNamespace(name="send_mesh_pdu", key=1, args=[_SvcArg("pdu_hex")])}
                if with_mesh_svc
                else {}
            )
            self.exec_calls: list[dict[str, Any]] = []

        async def connect(self, login: bool = True) -> None:
            pass

        async def disconnect(self) -> None:
            pass

        async def device_info(self):
            return SimpleNamespace(
                name=self.nid, friendly_name=self.nid, mac_address="AA:BB:CC:00:00:02",
                esphome_version="2026.7.0", bluetooth_proxy_feature_flags=self.flags,
            )

        async def list_entities_services(self):
            return [], list(self.services.values())

        def subscribe_states(self, _cb):
            return lambda: None

        def subscribe_bluetooth_le_raw_advertisements(self, _cb):
            return lambda: None

        async def execute_service(self, service: Any, data: dict[str, Any]) -> None:
            allowed = {a.name for a in service.args}
            assert set(data) == allowed
            self.exec_calls.append(dict(data))

    clients: dict[str, _RealStyleApiClient] = {}
    mgr = EspHomeManager(
        client_factory=lambda s: clients.setdefault(
            s.node_id,
            _RealStyleApiClient(
                s.node_id,
                flags=0x07 if s.node_id == "aq_ble" else 0,
                with_mesh_svc=s.node_id == "aq_ble",
            ),
        )
    )
    mgr.set_specs([
        EspHomeNodeSpec("plug_esp8266", "plug_esp8266", "Strip", "10.0.0.21"),
        EspHomeNodeSpec("aq_ble", "aq_ble", "Air Monitor", "10.0.0.22"),
    ])
    state = MeshStateStore(net_key=NET, app_key=APP)
    pool = EspHomeProxyPool(BleAdapter(EventBus()), state)
    detach = pool.attach_esphome_manager(mgr)
    try:
        await mgr.connect("plug_esp8266")
        await mgr.connect("aq_ble")
        assert set(pool._shared_nodes) == {"aq_ble"}
        adapter = pool._clients["aq_ble"]
        assert await adapter.send_adv_mesh_pdu(b"\x01\x02\x03") is True
        assert await adapter.send_adv_mesh_pdu([b"\xaa\xbb", b"\xcc\xdd"]) is True
        assert clients["aq_ble"].exec_calls == [
            {"pdu_hex": "010203"},
            {"pdu_hex": "aabb ccdd"},
        ]
        # Dropped underlying _connection after OTA reboot triggers stale-client cleanup & reconnect
        clients["aq_ble"]._connection = None
        assert mgr.is_connected("aq_ble") is False
        assert mgr.get_client("aq_ble") is None
    finally:
        detach()
        await mgr.async_close()
async def test_esphome_mesh_unconfirmed_does_not_mask_cloud_offline_or_fake_control() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={"m_dead": MeshDeviceSpec(did="m_dead", mac=MAC1, pri_address=0x0020, category="switch")},
    )
    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.04,
        command_verify=True,
        command_retries=0,
        verify_wait_s=0.04,
        verify_get_wait_s=0.04,
    )
    async def _noop_close() -> None:
        return None

    tr.pool._clients = {
        "px1": SimpleNamespace(connected=True, connections_free=1, supports_adv_tx=True, close=_noop_close)
    }

    async def _fake_send(_pdus, **_kw):
        return True, "adv_0x2a", "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]
    hub = Hub(bus, TransportRouter([tr], bus), validate=False)
    hub.start()
    try:
        hub.merge_devices(
            TransportKind.CLOUD_HTTP,
            [DeviceInfo(did="m_dead", model="lemesh.switch.sw0a02", name="Switch", online=False)],
        )
        assert hub.device("m_dead").online is False

        await tr.start()
        assert tr.is_device_confirmed_online("m_dead") is False
        # Startup unconfirmed ESPHome Mesh availability must NOT flip a cloud-offline device online.
        assert hub.device("m_dead").online is False

        # Once marked unreachable by Hub/cloud-offline conflict, ACK timeout raises DeviceOffline instead of code=1.
        with pytest.raises(DeviceOffline):
            await tr.set_props([PropValue(PropKey("m_dead", 2, 1), True)])

        # Receiving a real decrypted packet from the device restores confirmed online status.
        tr._learn_from_message(mesh.MeshMessage(0x0020, 0x0001, "onoff", {"on": True}), "px1")
        assert tr.is_device_confirmed_online("m_dead") is True
        assert hub.device("m_dead").online is True
    finally:
        await tr.stop()
        hub.stop()


async def test_esphome_mesh_unacked_verify_marks_unreachable_and_fails_next_write() -> None:
    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={"m_lost": MeshDeviceSpec(did="m_lost", mac=MAC1, pri_address=0x0021, category="switch")},
    )
    avails: list[AvailEvent] = []
    bus.subscribe(busmod.AVAILABILITY, avails.append)
    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.04,
        command_verify=True,
        command_retries=1,
        verify_wait_s=0.04,
        verify_get_wait_s=0.04,
        health_monitor=False,
    )

    async def _silent_send(_pdus, **_kw):
        return True, "gatt_proxy", "ok"

    tr.pool.send_mesh_pdus_detailed = _silent_send  # type: ignore[method-assign]
    try:
        res = await tr.set_props([PropValue(PropKey("m_lost", 2, 1), True)])
        assert res[0].code == 1
        await asyncio.sleep(0.22)
        assert tr.verify_stats()["command_verify_stats"]["unacked"] == 1
        assert any(a[0] == "m_lost" and a[1] is False and getattr(a, "origin", None) is tr for a in avails)
        with pytest.raises(DeviceOffline):
            await tr.set_props([PropValue(PropKey("m_lost", 2, 1), False)])
    finally:
        await tr.stop()


async def test_esphome_mesh_has_push_verified_and_cross_source_correlator() -> None:
    from unihome.transports._common import mark_connected

    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={
            "hb01_1": MeshDeviceSpec(
                did="hb01_1",
                mac=MAC1,
                pri_address=0x0040,
                model="linp.sensor_occupy.hb01",
                category="sensor",
            )
        },
    )
    adapter = BleAdapter(bus)
    tr = EspHomeMeshTransport(bus, state, adapter=adapter)
    mark_connected(tr)
    try:
        # Before receiving live property push, has_verified_push MUST stay False so polling is not blackholed.
        assert tr.can_reach("hb01_1") is True
        assert tr.has_push("hb01_1") is False
        assert tr.has_verified_push("hb01_1") is False

        # Correlator waiter resolves when a Mesh status arrives through cross-source adapter ingestion.
        waiter = tr.correlator.register(0x0040, 2, 1)
        pdu = mesh.build_unsegmented_access_pdu(
            net_key=NET,
            app_key=APP,
            iv_index=0,
            seq=11,
            src=0x0040,
            dst=state.unicast_address,
            access=mesh.OP_MIOT_STATUS + bytes([2, 1]) + b"\x01\x00\x00\x00" + bytes([1, mesh.MIOT_TYPE_BOOL]),
        )
        adapter.ingest_mesh_pdu(pdu, source=TransportKind.BLE, source_node="ha_bt")
        assert waiter.done() and waiter.result().data["siid"] == 2
        assert tr.has_push("hb01_1") is True
        assert tr.has_verified_push("hb01_1") is True
        assert tr.verify_stats()["heard_devices"] == 1

        tr.mark_device_reset("hb01_1")
        assert tr.has_verified_push("hb01_1") is False
    finally:
        await tr.stop()


def test_ha_bluetooth_source_subscribes_mesh_mac_and_ingests_raw_0x2a(monkeypatch) -> None:
    import sys
    import types

    registered_matchers: list[Any] = []
    addr_cbs: dict[str, list[Any]] = {}
    addr_unsub_calls: list[str] = []

    def fake_register_cb(_hass, cb, matcher, _mode):
        registered_matchers.append((cb, matcher))
        return lambda: None

    def fake_register_adv(_hass, cb, address: str):
        addr_cbs.setdefault(address, []).append(cb)

        def _unsub():
            addr_unsub_calls.append(address)
            addr_cbs.pop(address, None)

        return _unsub

    fake_bt = types.ModuleType("homeassistant.components.bluetooth")
    fake_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")
    fake_bt.async_register_callback = fake_register_cb
    fake_bt.async_register_advertisement_callback = fake_register_adv
    if "homeassistant" not in sys.modules:
        monkeypatch.setitem(sys.modules, "homeassistant", types.ModuleType("homeassistant"))
    if "homeassistant.components" not in sys.modules:
        monkeypatch.setitem(
            sys.modules, "homeassistant.components", types.ModuleType("homeassistant.components")
        )
    monkeypatch.setattr(sys.modules["homeassistant.components"], "bluetooth", fake_bt, raising=False)
    monkeypatch.setitem(sys.modules, "homeassistant.components.bluetooth", fake_bt)

    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(busmod.PROP, props.append)
    adapter = BleAdapter(bus)
    dec = mesh.MeshDecoder(NET, APP, iv_index=0, own_address=0x0001)
    adapter.set_mesh(dec, [MeshNode(did="hb01_did", address=0x0050, mac=MAC1, category="sensor")])

    src = HaBluetoothSource(adapter, SimpleNamespace())
    assert src.start() is True
    assert MAC1 in addr_cbs

    # Send raw 0x2A-only Mesh PDU (no FE95 / 1828 service_data) via the per-MAC callback.
    pdu = mesh.build_unsegmented_access_pdu(
        net_key=NET,
        app_key=APP,
        iv_index=0,
        seq=5,
        src=0x0050,
        dst=0x0001,
        access=mesh.OP_MIOT_STATUS + bytes([2, 1]) + b"\x01\x00\x00\x00" + bytes([1, mesh.MIOT_TYPE_BOOL]),
    )
    raw_ad = ad.build_ad_structure(ad.AD_MESH_MESSAGE, pdu)
    svc_info = SimpleNamespace(
        address=MAC1,
        name="",
        rssi=-58,
        source="esphome-px1",
        service_data={},
        manufacturer_data={},
        service_uuids=[],
        raw=raw_ad,
    )
    for cb in addr_cbs[MAC1]:
        cb(svc_info)

    assert any(p.key == PropKey("hb01_did", 2, 1) and p.value is True for p in props)

    # Removing the node unsubscribes the per-MAC callback cleanly.
    adapter.set_mesh(dec, [])
    assert MAC1 in addr_unsub_calls
    src.stop()


def test_pool_build_proxy_row_preserves_host_for_shared_node() -> None:
    pool = EspHomeProxyPool(BleAdapter(EventBus()), MeshStateStore())
    pool._shared_nodes.add("esp32-bluetooth-proxy")
    pool._clients["esp32-bluetooth-proxy"] = SimpleNamespace(
        host="10.10.10.200",
        port=6053,
        connected=True,
        connections_free=0,
        supports_adv_tx=True,
        subscription_conflict=True,
        subscription_confirmed=False,
        scanner_state=None,
        scanner_mode=None,
        rtt_ms=12.4,
    )
    row = pool.proxies["esp32-bluetooth-proxy"]
    assert row["host"] == "10.10.10.200"
    assert row["port"] == 6053
    assert row["subscription_conflict"] is True


@pytest.mark.asyncio
async def test_esphome_mesh_pushed_key_and_conflict_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.transports._common import mark_connected
    from unihome.transports.base import NotSupported, TransportError

    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        unicast_address=0x0001,
        seq=50,
        devices={
            "hb01_1": MeshDeviceSpec(
                did="hb01_1",
                mac=MAC1,
                pri_address=0x0040,
                model="linp.sensor_occupy.hb01",
                category="sensor",
            ),
            "sleepy_1": MeshDeviceSpec(
                did="sleepy_1",
                mac="AA:BB:CC:DD:EE:02",
                pri_address=0x0041,
                model="lumi.sensor_motion.agl02",
                category="motion_sensor",
            ),
        },
    )
    adapter = BleAdapter(bus)
    tr = EspHomeMeshTransport(bus, state, adapter=adapter)
    mark_connected(tr)
    try:
        # Receiving illuminance (2, 5) must NOT mark occupancy (2, 1) as pushed.
        pdu_lux = mesh.build_unsegmented_access_pdu(
            net_key=NET,
            app_key=APP,
            iv_index=0,
            seq=12,
            src=0x0040,
            dst=state.unicast_address,
            access=mesh.OP_MIOT_STATUS + bytes([2, 5]) + b"\x20\x00\x00\x00" + bytes([5, mesh.MIOT_TYPE_NUMBER]),
        )
        adapter.ingest_mesh_pdu(pdu_lux, source=TransportKind.BLE, source_node="ha_bt")
        assert tr.has_verified_push("hb01_1") is True
        assert tr.has_pushed_key("hb01_1", 2, 5) is True
        assert tr.has_pushed_key("hb01_1", 2, 1) is False

        # All connected proxies reporting subscription_conflict disables has_push and fails over get_props
        # when no active GATT proxy connection slots are available.
        tr.pool._clients["p1"] = SimpleNamespace(
            connected=True, subscription_conflict=True, close=lambda: asyncio.sleep(0)
        )
        assert tr.pool.has_unconflicted_proxy is False
        assert tr.pool.has_gatt_proxy is False
        tr.pool._clients["p1"].supports_active_connections = True
        tr.pool._clients["p1"].connections_free = 1
        assert tr.pool.has_gatt_proxy is True
        tr.pool._clients["p1"].supports_active_connections = False
        tr.pool._clients["p1"].connections_free = 0
        assert tr.pool.has_gatt_proxy is False
        assert tr.has_push("hb01_1") is False
        assert tr.has_verified_push("hb01_1") is False
        assert tr.has_pushed_key("hb01_1", 2, 5) is False
        with pytest.raises(TransportError, match="subscription conflict"):
            await tr.get_props([PropKey("hb01_1", 2, 1)])

        # Clear conflict: sleepy cache valid within 60s, bypassed once older than 60s.
        tr.pool._clients["p1"].subscription_conflict = False
        assert tr.pool.has_unconflicted_proxy is True
        assert tr.has_pushed_key("hb01_1", 2, 5) is True

        tr._cache_prop_value("sleepy_1", 2, 1, True)
        res = await tr.get_props([PropKey("sleepy_1", 2, 1)])
        assert res and res[0].value is True

        tr._cached_prop_ts[("sleepy_1", 2, 1)] -= 120.0
        with pytest.raises(NotSupported, match="passive/battery mesh device"):
            await tr.get_props([PropKey("sleepy_1", 2, 1)])
    finally:
        await tr.stop()
