"""Tests for Xiaomi BLE Mesh 1.0/2.0 Secure GATT 0xFE95 provisioner & 0x1827 discovery."""
from __future__ import annotations



import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

import unihome.ble.mesh_provision as mp_mod
from unihome.ble.adapter import BleAdapter
from unihome.ble.mesh_provision import (
    CTRL_PROV_FAILED,
    CTRL_PROV_SUCCESS,
    CTRL_START_BIND,
    CTRL_START_REG,
    MI_CONTROL_UUID,
    MI_SECURE_AUTH_UUID,
    MI_SERVICE_UUID,
    RDT_ACK,
    RDT_ACK_LOST,
    RDT_ACK_READY,
    RDT_ACK_SINGLE,
    RDT_ACK_SUCCESS,
    RDT_CMD_SINGLE,
    RDT_TYPE_CLOUD_CERT,
    RDT_TYPE_DEV_CERT,
    RDT_TYPE_DEV_SIGN,
    RDT_TYPE_PROV_DATA,
    RDT_TYPE_PUBKEY,
    RDT_TYPE_SERVER_SIGN,
    TLV_APP_KEY,
    TLV_DEVICE_KEY,
    TLV_MODEL_BIND,
    TLV_NET_INFO,
    BleakGattSession,
    MibleRdtChannel,
    async_provision_mesh_secure,
    b64url_decode,
    b64url_encode,
    compose_provision_tlv,
    compute_provision_auth,
    decrypt_provision_data,
    derive_device_key,
    encrypt_provision_data,
    pack_model_bind_list,
    parse_provision_tlv,
    rdt_encode_ack,
    select_best_esphome_proxies,
    split_dev_mesh_pub,
)
from unihome.ble.mibeacon import FE95_UUID128, build_frame, parse_frame
from unihome.ble.sources import _CB_FILTER_UUID_STRS, BleakSource
from unihome.core.bus import EventBus
def test_b64url_encode_decode_roundtrip() -> None:
    raw = bytes(range(251)) + b"\xfb\xff\xfe"
    enc = b64url_encode(raw)
    assert "+" not in enc
    assert "/" not in enc
    assert enc.endswith("=")
    assert b64url_decode(enc) == raw
    assert b64url_decode(enc.rstrip("=")) == raw
def test_split_dev_mesh_pub() -> None:
    dev_info_bytes = bytes.fromhex("00112233445566778899aabb")
    manu_id_le = bytes.fromhex("0102030405060708")
    pub_tail = b"\x04" + b"\xab\xff" * 16
    dev_info, manu_cert_id, dev_mesh_pub = split_dev_mesh_pub(dev_info_bytes + manu_id_le + pub_tail)
    assert dev_info == "00112233445566778899aabb"
    assert manu_cert_id == "0807060504030201"
    assert b64url_decode(dev_mesh_pub) == pub_tail

    with pytest.raises(ValueError, match="too short"):
        split_dev_mesh_pub(b"\x01" * 20)
def test_pack_model_bind_list_and_cap() -> None:
    packed = pack_model_bind_list(
        [{"num": 0, "model_id": ["1000", "038f0000", "038f0002"]}, {"num": 1, "model_id": ["1303"]}],
        app_key_index=2,
    )
    assert packed == (
        struct.pack("<HHHH", 0, 0x0000, 0x1000, 2)
        + struct.pack("<HHHH", 0, 0x038F, 0x0000, 2)
        + struct.pack("<HHHH", 0, 0x038F, 0x0002, 2)
        + struct.pack("<HHHH", 1, 0x0000, 0x1303, 2)
    )
    many = [
        {"num": 0, "model_id": [f"{i:04x}" for i in range(32)]},
        {"num": 1, "model_id": [f"{i:04x}" for i in range(20)]},
    ]
    assert len(pack_model_bind_list(many)) == 248
def test_compute_provision_auth_and_derive_device_key() -> None:
    import hashlib

    static_oob = bytes.fromhex("5566778899aabbccddeeff0011223344")
    seed = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    expected_auth = hashlib.sha256(static_oob).digest()[:16].hex()
    auth = compute_provision_auth(static_oob)
    assert auth == expected_auth
    assert len(auth) == 32 and auth == auth.lower()
    with pytest.raises(ValueError, match="16 bytes"):
        compute_provision_auth(b"\x01\x02")

    digest = hashlib.sha256(seed + static_oob).digest()
    expected_dk = bytes(digest[i] ^ digest[31 - i] for i in range(16))
    assert derive_device_key(static_oob, seed=seed) == expected_dk
    assert len(derive_device_key(static_oob)) == 16
def test_tlv_and_aesccm_roundtrip() -> None:
    dev_key = bytes.fromhex("101112131415161718191a1b1c1d1e1f")
    net_key = bytes.fromhex("202122232425262728292a2b2c2d2e2f")
    app_key = bytes.fromhex("303132333435363738393a3b3c3d3e3f")
    static_oob = bytes.fromhex("404142434445464748494a4b4c4d4e4f")
    models = pack_model_bind_list([{"num": 0, "model_id": ["1000", "038f0000"]}])

    tlv = compose_provision_tlv(
        device_key=dev_key,
        net_key=net_key,
        net_key_index=0x0005,
        flags=0,
        iv_index=0x11223344,
        pri_address=0x0123,
        app_key=app_key,
        app_key_index=0x0002,
        model_bind_bytes=models,
    )
    cipher = encrypt_provision_data(static_oob, tlv)
    dec = decrypt_provision_data(static_oob, cipher)
    assert dec == tlv
    parsed = parse_provision_tlv(dec)
    assert parsed[TLV_DEVICE_KEY] == dev_key
    assert parsed[TLV_NET_INFO][:16] == net_key
    assert struct.unpack("<HBIH", parsed[TLV_NET_INFO][16:]) == (5, 0, 0x11223344, 0x0123)
    assert struct.unpack("<HH", parsed[TLV_APP_KEY][:4]) == (5, 2)
    assert parsed[TLV_APP_KEY][4:] == app_key
    assert parsed[TLV_MODEL_BIND] == models
def test_rdt_channel_ack_codes_single_frame_and_retransmit() -> None:
    assert RDT_ACK_SUCCESS == 0x00
    assert RDT_ACK_READY == 0x01

    sender = MibleRdtChannel(dmtu=18)
    receiver = MibleRdtChannel(dmtu=18)
    payload = bytes(range(50))

    cmd_pkts = sender.start_send(RDT_TYPE_CLOUD_CERT, payload)
    assert len(cmd_pkts) == 1
    tx1, rx_done, tx_done, err = receiver.feed(cmd_pkts[0])
    assert err == "" and rx_done is None and not tx_done
    assert tx1[0] == struct.pack("<HBB", 0, RDT_ACK, RDT_ACK_READY)
    segs, _, _, _ = sender.feed(tx1[0])
    assert len(segs) == 3

    _, rx_done, _, _ = receiver.feed(segs[0])
    assert rx_done is None
    _, rx_done, _, _ = receiver.feed(segs[2])
    assert rx_done is None
    retrans, _, _, _ = sender.feed(rdt_encode_ack(RDT_ACK_LOST, [2]))
    assert retrans == [segs[1]]

    ack_ok, rx_done, _, err = receiver.feed(retrans[0])
    assert err == ""
    assert ack_ok[0] == struct.pack("<HBB", 0, RDT_ACK, RDT_ACK_SUCCESS)
    assert rx_done == (RDT_TYPE_CLOUD_CERT, payload)
    _, _, tx_done, err = sender.feed(ack_ok[0])
    assert err == "" and tx_done is True

    # Single-frame CMD=0x02 / ACK_SINGLE=0x03
    single_pkt = struct.pack("<HBB", 0, RDT_CMD_SINGLE, RDT_TYPE_DEV_SIGN) + b"SHORT_SIGN"
    s_acks, s_rx, _, err = receiver.feed(single_pkt)
    assert err == ""
    assert s_rx == (RDT_TYPE_DEV_SIGN, b"SHORT_SIGN")
    assert s_acks == [struct.pack("<HBB", 0, RDT_ACK_SINGLE, 0)]
@dataclass
class _FakeSample:
    ema_rssi: float
def test_select_best_esphome_proxies() -> None:
    mac = "AA:BB:CC:DD:EE:01"
    clients = {
        "proxy_busy": type("C", (), {"connected": True, "connections_free": 0})(),
        "proxy_weak": type("C", (), {"connected": True, "connections_free": 2})(),
        "proxy_strong": type("C", (), {"connected": True, "connections_free": 1})(),
        "proxy_down": type("C", (), {"connected": False, "connections_free": 2})(),
    }

    class _FakePool:
        def __init__(self, rssi_map: dict[str, Any]) -> None:
            self._clients = clients
            self._rssi_map = rssi_map
            self._candidates = {"k": type("Cand", (), {"ble_mac": mac, "address_type": 0})()}

        def _resolve_device_rssi_map(self, *, target_did: str = "", target_mac: str = "") -> dict[str, Any]:
            _ = target_did, target_mac
            return self._rssi_map

    pool = _FakePool(
        {
            "proxy_busy": _FakeSample(-40.0),
            "proxy_weak": _FakeSample(-82.0),
            "proxy_strong": _FakeSample(-55.0),
            "proxy_down": _FakeSample(-35.0),
        }
    )
    selected = select_best_esphome_proxies(pool, mac)
    assert [(k, r) for k, r, _ in selected] == [("proxy_strong", -55), ("proxy_weak", -82)]

    pool_empty = _FakePool({})
    fallback = select_best_esphome_proxies(pool_empty, mac)
    assert [k for k, _, _ in fallback] == ["proxy_weak", "proxy_strong"]

    # When pool RSSI map is empty, fall back to BleAdapter proxy_observations (including esphome:<key>)
    adp = BleAdapter(EventBus())
    adp._record_proxy_obs(mac, "esphome:proxy_weak", -48)
    adp._record_proxy_obs(mac, "proxy_strong", -76)
    obs_ranked = select_best_esphome_proxies(pool_empty, mac, ble_adapter=adp)
    assert [(k, r) for k, r, _ in obs_ranked] == [("proxy_weak", -48), ("proxy_strong", -76)]
class _FakePeripheralSession:
    """In-memory GATT 0xFE95 peripheral implementing Xiaomi Mesh Secure RDT state machine."""

    def __init__(
        self,
        *,
        dev_cert: bytes,
        raw_pub_blob: bytes,
        dev_sign: bytes,
        dev_sign_type: int = RDT_TYPE_DEV_SIGN,
        fail_bind: bool = False,
    ) -> None:
        self.proxy_key = "test_proxy"
        self.dev_cert = dev_cert
        self.raw_pub_blob = raw_pub_blob
        self.dev_sign = dev_sign
        self.dev_sign_type = dev_sign_type
        self.fail_bind = fail_bind
        self.closed = False
        self._rdt = MibleRdtChannel(dmtu=18)
        self._on_ctrl: Callable[[bytes], None] | None = None
        self._on_auth: Callable[[bytes], None] | None = None
        self._rx_by_type: dict[int, bytes] = {}
        self.mtu = 23

    async def connect(self, *, timeout: float = 15.0) -> int:
        _ = timeout
        return self.mtu

    async def start_notify(
        self,
        on_control: Callable[[bytes], None],
        on_auth: Callable[[bytes], None],
        *,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        _ = on_disconnect
        self._on_ctrl = on_control
        self._on_auth = on_auth

    async def _send_to_host_rdt(self, data_type: int, payload: bytes) -> None:
        pkts = self._rdt.start_send(data_type, payload)
        assert self._on_auth is not None
        for p in pkts:
            self._on_auth(p)

    async def write_control(self, data: bytes) -> None:
        code = struct.unpack_from("<I", data, 0)[0]
        if code == CTRL_START_REG:
            await self._send_to_host_rdt(RDT_TYPE_DEV_CERT, self.dev_cert)
        elif code == CTRL_START_BIND:
            pass

    async def write_auth(self, data: bytes) -> None:
        assert self._on_auth is not None
        assert self._on_ctrl is not None
        tx_pkts, rx_done, tx_done, _err = self._rdt.feed(data)
        for p in tx_pkts:
            self._on_auth(p)
        if tx_done:
            if not self._rx_by_type.get(RDT_TYPE_PUBKEY):
                await self._send_to_host_rdt(RDT_TYPE_PUBKEY, self.raw_pub_blob)
        if rx_done is not None:
            rtype, payload = rx_done
            self._rx_by_type[rtype] = payload
            if rtype == RDT_TYPE_SERVER_SIGN:
                await self._send_to_host_rdt(self.dev_sign_type, self.dev_sign)
            elif rtype == RDT_TYPE_PROV_DATA:
                if self.fail_bind:
                    self._on_ctrl(struct.pack("<I", CTRL_PROV_FAILED))
                else:
                    self._on_ctrl(struct.pack("<I", CTRL_PROV_SUCCESS))

    async def close(self) -> None:
        self.closed = True
class _FakeCloudRpc:
    def __init__(
        self,
        static_oob: bytes,
        app_key: bytes,
        *,
        omit_elements_on_bind: bool = True,
        fail_done_rpc: bool = False,
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.static_oob = static_oob
        self.app_key = app_key
        self.omit_elements_on_bind = omit_elements_on_bind
        self.fail_done_rpc = fail_done_rpc

    async def call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        _ = timeout
        self.calls.append((method, params))
        if method == "_sync.ble_mesh_device_auth":
            return {
                "did": "990001234",
                "server_cert": b64url_encode(b"SERVER_CERT_BYTES" + b"\xfb\xff"),
                "pub": b64url_encode(b"CLOUD_PUB_BYTES_64" * 2),
                "sign": b64url_encode(b"CLOUD_SIGN_BYTES" * 2),
            }
        if method == "_sync.ble_mesh_device_bind":
            res: dict[str, Any] = {
                "static_oob": self.static_oob.hex(),
                "address": 0x00A8,
                "appkey": {"id": "0000000000000002", "key": self.app_key.hex(), "bind_id": "03"},
            }
            if not self.omit_elements_on_bind:
                res["elements"] = [{"num": 0, "model_id": ["1000", "038f0000"]}]
            return res
        if method == "_sync.ble_mesh_query_model":
            return {"pdid": params["pdid"], "elements": [{"num": 0, "model_id": ["1000", "038f0000", "038f0002"]}]}
        if method == "_sync.ble_mesh_provision_done":
            if self.fail_done_rpc:
                raise TimeoutError("cloud provision_done timeout")
            return {"ok": True}
        raise AssertionError(f"unexpected RPC {method}")
@pytest.mark.parametrize("dev_sign_type", [RDT_TYPE_DEV_SIGN, RDT_TYPE_SERVER_SIGN])
async def test_async_provision_mesh_secure_success_both_sign_types(dev_sign_type: int) -> None:
    raw_pub = bytes.fromhex("000102030405060708090a0b") + bytes.fromhex("1122334455667788") + (b"\xfe\xff" * 16)
    dev_cert = b"DEV_CERT_" * 4
    dev_sign = f"DEV_SIGN_{dev_sign_type:02x}_".encode() * 2
    static_oob = bytes.fromhex("5566778899aabbccddeeff0011223344")
    net_key = bytes.fromhex("00112233445566778899aabbccddeeff")
    app_key = bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaabacadaeaf")

    sess = _FakePeripheralSession(
        dev_cert=dev_cert,
        raw_pub_blob=raw_pub,
        dev_sign=dev_sign,
        dev_sign_type=dev_sign_type,
    )
    rpc = _FakeCloudRpc(static_oob=static_oob, app_key=app_key, omit_elements_on_bind=True)

    res = await async_provision_mesh_secure(
        session=sess,
        cloud_rpc=rpc,
        mac="AA:BB:CC:DD:EE:02",
        pdid=12261,
        net_key=net_key,
        iv_index=7,
        step_timeout=5.0,
        total_timeout=15.0,
    )
    assert res.ok is True
    assert res.device_confirmed is True
    assert res.cloud_done_confirmed is True
    assert res.did == "990001234"
    assert res.pri_address == 0x00A8
    assert res.proxy_key == "test_proxy"
    assert sess.closed is True

    methods = [m for m, _ in rpc.calls]
    assert methods == [
        "_sync.ble_mesh_device_auth",
        "_sync.ble_mesh_device_bind",
        "_sync.ble_mesh_query_model",
        "_sync.ble_mesh_provision_done",
    ]
    auth_params = rpc.calls[0][1]
    assert auth_params["dev_info"] == "000102030405060708090a0b"
    assert auth_params["manu_cert_id"] == "8877665544332211"
    assert b64url_decode(auth_params["dev_mesh_pub"]) == b"\xfe\xff" * 16
    assert b64url_decode(auth_params["dev_cert"]) == dev_cert

    bind_params = rpc.calls[1][1]
    assert bind_params["auth_only"] is False
    assert b64url_decode(bind_params["sign"]) == dev_sign

    cipher = sess._rx_by_type[RDT_TYPE_PROV_DATA]
    plaintext = decrypt_provision_data(static_oob, cipher)
    assert plaintext is not None
    tlvs = parse_provision_tlv(plaintext)
    done_params = rpc.calls[3][1]
    assert done_params["result"] == 0
    assert done_params["from"] == 1
    assert done_params["auth"] == compute_provision_auth(static_oob)
    assert tlvs[TLV_DEVICE_KEY].hex() == done_params["device_key"]
    assert tlvs[TLV_NET_INFO][:16] == net_key
    assert struct.unpack("<HBIH", tlvs[TLV_NET_INFO][16:]) == (3, 0, 7, 0x00A8)
    assert tlvs[TLV_APP_KEY][4:] == app_key
    assert len(tlvs[TLV_MODEL_BIND]) == 24
    unpacked_models = [struct.unpack_from("<HHHH", tlvs[TLV_MODEL_BIND], off) for off in range(0, 24, 8)]
    assert [m[3] for m in unpacked_models] == [2, 2, 2]
async def test_async_provision_done_timeout_never_sends_negative_one() -> None:
    raw_pub = bytes.fromhex("000102030405060708090a0b") + bytes.fromhex("1122334455667788") + (b"\xfe\xff" * 16)
    sess = _FakePeripheralSession(
        dev_cert=b"DEV_CERT_" * 4,
        raw_pub_blob=raw_pub,
        dev_sign=b"DEV_SIGN_BYTES" * 2,
    )
    rpc = _FakeCloudRpc(
        static_oob=bytes.fromhex("5566778899aabbccddeeff0011223344"),
        app_key=bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaabacadaeaf"),
        omit_elements_on_bind=False,
        fail_done_rpc=True,
    )

    res = await async_provision_mesh_secure(
        session=sess,
        cloud_rpc=rpc,
        mac="AA:BB:CC:DD:EE:04",
        pdid=12261,
        net_key=bytes.fromhex("00112233445566778899aabbccddeeff"),
        step_timeout=5.0,
        total_timeout=15.0,
    )
    assert res.ok is True
    assert res.device_confirmed is True
    assert res.cloud_done_confirmed is False
    assert "provision_done_pending" in res.error
    done_calls = [p for m, p in rpc.calls if m == "_sync.ble_mesh_provision_done"]
    assert len(done_calls) == 1
    assert done_calls[0]["result"] == 0
async def test_async_provision_mesh_secure_ctrl_failed() -> None:
    raw_pub = bytes(range(40))
    sess = _FakePeripheralSession(
        dev_cert=b"CERT" * 6,
        raw_pub_blob=raw_pub,
        dev_sign=b"SIGN" * 6,
        fail_bind=True,
    )
    rpc = _FakeCloudRpc(
        static_oob=bytes(range(16)),
        app_key=bytes(range(16)),
        omit_elements_on_bind=False,
    )

    res = await async_provision_mesh_secure(
        session=sess,
        cloud_rpc=rpc,
        mac="AA:BB:CC:DD:EE:03",
        pdid=12261,
        net_key=bytes(range(16)),
        step_timeout=5.0,
        total_timeout=15.0,
    )
    assert res.ok is False
    assert res.device_confirmed is False
    assert "CTRL_PROV_FAILED" in res.error
    assert sess.closed is True
    assert rpc.calls[-1][0] == "_sync.ble_mesh_provision_done"
    assert rpc.calls[-1][1]["result"] == 1
    assert rpc.calls[-1][1]["from"] == 1
    assert rpc.calls[-1][1]["auth"] == compute_provision_auth(bytes(range(16)))
async def test_bleak_gatt_session_respects_write_without_response_and_fe95_before_1827(monkeypatch) -> None:
    target_mac = "AA:BB:CC:DD:EE:09"
    target_mac_le = bytes.fromhex(target_mac.replace(":", ""))[::-1]
    fe95_payload = struct.pack("<HHB", 0x5810, 3169, 1) + target_mac_le

    writes: list[tuple[str, bool]] = []
    fake_ctrl = SimpleNamespace(uuid=MI_CONTROL_UUID, properties=["write-without-response", "notify"])
    fake_auth = SimpleNamespace(uuid=MI_SECURE_AUTH_UUID, properties=["write-without-response", "notify"])
    fake_svc = SimpleNamespace(uuid=MI_SERVICE_UUID, characteristics=[fake_ctrl, fake_auth])

    class _FakeBleakClient:
        mtu_size = 247
        services = [fake_svc]

        def __init__(self, target: Any, *, timeout: float = 15.0) -> None:
            self.target = target
            _ = timeout

        async def connect(self) -> None:
            pass

        async def start_notify(self, char: Any, cb: Any) -> None:
            _ = char, cb

        async def write_gatt_char(self, char: Any, data: bytes, *, response: bool = True) -> None:
            _ = data
            writes.append((char.uuid, response))

        async def disconnect(self) -> None:
            pass

    class _FakeBleakScanner:
        def __init__(self, *, detection_callback: Callable[[Any, Any], None]) -> None:
            self._cb = detection_callback

        async def __aenter__(self) -> _FakeBleakScanner:
            dev = SimpleNamespace(address="CB-UUID-999")
            # Emit FE95 first, then standalone 1827 for the same CoreBluetooth UUID
            self._cb(dev, SimpleNamespace(service_data={MI_SERVICE_UUID: fe95_payload}))
            self._cb(dev, SimpleNamespace(service_data={"00001827-0000-1000-8000-00805f9b34fb": b"\x01"}))
            return self

        async def __aexit__(self, *_: Any) -> None:
            pass

    monkeypatch.setattr(mp_mod, "BleakClient", _FakeBleakClient)
    monkeypatch.setattr(mp_mod, "BleakScanner", _FakeBleakScanner)
    monkeypatch.setattr(sys, "platform", "darwin")

    sess = BleakGattSession(target_mac, scan_timeout=2.0)
    await sess.connect()
    await sess.start_notify(lambda _d: None, lambda _d: None)
    await sess.write_control(b"\x40\x00\x00\x00")
    await sess.write_auth(b"\x01\x02\x03")
    await sess.close()

    assert writes == [(MI_CONTROL_UUID, False), (MI_SECURE_AUTH_UUID, False)]
def test_sources_1827_filter_preserves_pdid_and_registered_blocks_unprov() -> None:
    assert "1827" in _CB_FILTER_UUID_STRS

    mac = "AA:BB:CC:DD:EE:05"
    # Even with mesh_info=0x000E (mesh_state=3 != 0, or registered=1), registered=1 is never unprovisioned
    reg_raw = build_frame(version=5, mac=mac, product_id=3169, frame_cnt=1, mesh_info=0x000E, registered=True)
    reg_frame = parse_frame(reg_raw)
    assert reg_frame.registered is True
    assert reg_frame.mesh_unprovisioned is False

    unprov_raw = build_frame(version=5, mac=mac, product_id=3169, frame_cnt=2, mesh_info=0x0000, registered=False)
    adp = BleAdapter(EventBus())
    src = BleakSource(adp)
    dev = SimpleNamespace(address="CB-UUID-555", name="")

    # 1. CoreBluetooth sees unprovisioned FE95 first -> learns MAC + PDID=3169
    src._process_detect(dev, SimpleNamespace(service_data={FE95_UUID128: unprov_raw}, service_uuids=[], rssi=-58))
    cands = adp.unknown_candidates()
    assert len(cands) == 1 and cands[0]["mac"] == mac and cands[0]["pdid"] == 3169

    # 2. CoreBluetooth sees standalone 1827 next without FE95 -> preserves PDID=3169!
    src._process_detect(
        dev,
        SimpleNamespace(
            service_data={},
            service_uuids=["00001827-0000-1000-8000-00805f9b34fb"],
            rssi=-56,
        ),
    )
    cands2 = adp.unknown_candidates()
    assert len(cands2) == 1 and cands2[0]["pdid"] == 3169

    # 3. Fresh registered=1 frame arrives -> blocks stale unprovisioned classification
    src._process_detect(dev, SimpleNamespace(service_data={FE95_UUID128: reg_raw}, service_uuids=[], rssi=-54))
    assert adp.has_fresh_registered(mac) is True
async def test_shared_proxy_adapter_aioesphomeapi_connect_and_2arg_notify() -> None:
    import asyncio
    from unihome.ble.mesh_provision import EspHomeGattSession
    from unihome.transports.esphome_mesh.pool import SharedProxyAdapter

    mac = "AA:BB:CC:DD:EE:07"
    seen_connect_kwargs: list[dict[str, Any]] = []
    ctrl_writes: list[bytes] = []
    auth_writes: list[bytes] = []
    notify_cbs: dict[int, Any] = {}

    class _FakeAioClient:
        connections_free = 2
        supports_remote_caching = True

        async def bluetooth_device_connect(
            self,
            address: int,
            on_bluetooth_connection_state: Callable[[bool, int, int], None],
            timeout: float = 30.0,
            disconnect_timeout: float = 20.0,
            feature_flags: int = 0,
            has_cache: bool = False,
            address_type: int | None = None,
        ) -> Callable[[], None]:
            _ = address, disconnect_timeout
            seen_connect_kwargs.append(
                {
                    "timeout": timeout,
                    "feature_flags": feature_flags,
                    "has_cache": has_cache,
                    "address_type": address_type,
                }
            )
            if not (feature_flags & 0x04):
                raise ValueError("ESPHome device does not support REMOTE_CACHING feature")
            on_bluetooth_connection_state(True, 23, 0)
            return lambda: None

        async def bluetooth_gatt_get_services(self, address: int) -> Any:
            _ = address
            return SimpleNamespace(
                services=[
                    SimpleNamespace(
                        uuid=MI_SERVICE_UUID,
                        characteristics=[
                            SimpleNamespace(uuid=MI_CONTROL_UUID, handle=0x0010, properties=0x14, descriptors=[]),
                            SimpleNamespace(uuid=MI_SECURE_AUTH_UUID, handle=0x0016, properties=0x14, descriptors=[]),
                        ],
                    )
                ]
            )

        async def bluetooth_gatt_start_notify(
            self,
            address: int,
            handle: int,
            on_bluetooth_gatt_notify: Callable[[int, bytearray], None],
            timeout: float = 10.0,
        ) -> tuple[Callable[[], Any], Callable[[], None]]:
            _ = address, timeout
            notify_cbs[handle] = on_bluetooth_gatt_notify

            async def _stop() -> None:
                pass

            return _stop, lambda: notify_cbs.pop(handle, None)

        async def bluetooth_gatt_write(
            self,
            address: int,
            handle: int,
            data: bytes,
            response: bool,
            timeout: float = 30.0,
        ) -> None:
            _ = address, response, timeout
            if handle == 0x0010:
                ctrl_writes.append(data)
            elif handle == 0x0016:
                auth_writes.append(data)

        async def bluetooth_device_disconnect(self, address: int, timeout: float = 20.0) -> None:
            _ = address, timeout

    fake_client = _FakeAioClient()

    class _FakeMgr:
        def get_client(self, node_id: str) -> Any:
            _ = node_id
            return fake_client

        def ble_connections_free(self, node_id: str) -> int:
            _ = node_id
            return 2

        def ble_feature_flags(self, node_id: str) -> int:
            _ = node_id
            return 0x07

        def node_health(self, node_id: str) -> dict[str, Any]:
            _ = node_id
            return {}

    pool_cb_log: list[tuple[str, int, int, bytes]] = []
    adapter = SharedProxyAdapter(_FakeMgr(), "proxy_shared", lambda n, a, h, d: pool_cb_log.append((n, a, h, d)))

    class _MiniPool:
        def __init__(self) -> None:
            self._clients = {"proxy_shared": adapter}
            self._connect_lock = asyncio.Lock()

    sess = EspHomeGattSession(_MiniPool(), "proxy_shared", mac, address_type=0)
    await sess.connect(timeout=5.0)
    ctrl_rx: list[bytes] = []
    auth_rx: list[bytes] = []
    await sess.start_notify(ctrl_rx.append, auth_rx.append)

    # Real aioesphomeapi invokes notify callback with 2 args: (handle, bytearray)
    notify_cbs[0x0010](0x0010, bytearray(b"\x41\x00\x00\x00"))
    notify_cbs[0x0016](0x0016, bytearray(b"\x01\x02\x03"))
    await sess.write_control(b"\x40\x00\x00\x00")
    await sess.write_auth(b"\x05\x06")
    await sess.close()

    assert len(seen_connect_kwargs) == 1
    assert seen_connect_kwargs[0]["feature_flags"] & 0x04
    assert seen_connect_kwargs[0]["has_cache"] is False
    assert ctrl_rx == [b"\x41\x00\x00\x00"]
    assert auth_rx == [b"\x01\x02\x03"]
    assert ctrl_writes == [b"\x40\x00\x00\x00"]
    assert auth_writes == [b"\x05\x06"]


async def test_router_miio_cloud_rpc_accepts_non_dict_provision_done_result() -> None:
    import asyncio
    import json
    from unihome.ble.mesh_provision import RouterMiioCloudRpc
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    class _FakeWriter:
        def __init__(self, q: asyncio.Queue[bytes], responses: list[Any]) -> None:
            self._q = q
            self._responses = responses

        def is_closing(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            req = json.loads(data.decode("utf-8"))
            nxt = self._responses.pop(0)
            payload: dict[str, Any] = {"id": req["id"]}
            if isinstance(nxt, dict) and "__err__" in nxt:
                payload["error"] = nxt["__err__"]
            else:
                payload["result"] = nxt
            self._q.put_nowait((json.dumps(payload) + "\n").encode("utf-8"))

        async def drain(self) -> None:
            pass

        def write_eof(self) -> None:
            pass

    class _FakeReader:
        def __init__(self, q: asyncio.Queue[bytes]) -> None:
            self._q = q

        async def readline(self) -> bytes:
            return await self._q.get()

    responses: list[Any] = [
        ["ok"],
        "ok",
        0,
        None,
        {"__err__": {"code": -8, "message": "invalid auth"}},
    ]
    q: asyncio.Queue[bytes] = asyncio.Queue()
    proc = SimpleNamespace(
        returncode=None,
        stdin=_FakeWriter(q, responses),
        stdout=_FakeReader(q),
        stderr=None,
        terminate=lambda: None,
        kill=lambda: None,
    )

    async def _fake_wait() -> int:
        return 0

    proc.wait = _fake_wait

    rpc = RouterMiioCloudRpc(CentralSshConfig(host="198.51.100.2", user="root", password="x"))
    rpc._proc = proc  # inject in-memory subprocess bridge

    assert await rpc.call("_sync.ble_mesh_provision_done", {"result": 0}) == {"ok": True, "result": ["ok"]}
    assert await rpc.call("_sync.ble_mesh_provision_done", {"result": 0}) == {"ok": True, "result": "ok"}
    assert await rpc.call("_sync.ble_mesh_provision_done", {"result": 0}) == {"ok": True, "result": 0}

    with pytest.raises(RuntimeError, match="invalid result"):
        await rpc.call("_sync.ble_mesh_provision_done", {"result": 0})

    rpc._proc = proc
    with pytest.raises(RuntimeError, match="cloud error"):
        await rpc.call("_sync.ble_mesh_provision_done", {"result": 0})

    await rpc.close()


async def test_router_miio_cloud_rpc_cleans_askpass_on_spawn_error(tmp_path, monkeypatch) -> None:
    import asyncio

    from unihome.ble.mesh_provision import RouterMiioCloudRpc
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    monkeypatch.setenv("TMPDIR", str(tmp_path))

    async def _fail_spawn(*_a, **_kw):
        raise OSError("ssh missing")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fail_spawn)
    rpc = RouterMiioCloudRpc(CentralSshConfig(host="198.51.100.2", user="root", password="secret-pw"))
    with pytest.raises(OSError, match="ssh missing"):
        await rpc.call("_sync.ble_mesh_provision_done", {"result": 0})
    assert list(tmp_path.iterdir()) == []


async def test_esphome_gatt_session_overlapping_out_of_order_close_preserves_notify() -> None:
    import asyncio
    from unihome.ble.mesh_provision import MI_CONTROL_UUID, MI_SECURE_AUTH_UUID, MI_SERVICE_UUID, EspHomeGattSession

    orig_calls: list[tuple[str, int, int, bytes]] = []

    def _orig_notify(proxy_name: str, addr: int, handle: int, data: bytes) -> None:
        orig_calls.append((proxy_name, addr, handle, data))

    class _MultiClient:
        def __init__(self) -> None:
            self.connected = True
            self.connections_free = 3
            self.supports_remote_caching = False
            self._on_gatt_notify = _orig_notify

        async def ble_connect(self, _addr: int, **_kw: Any) -> int:
            return 247

        async def ble_get_services(self, _addr: int, **_kw: Any) -> list[Any]:
            return [
                SimpleNamespace(
                    uuid=MI_SERVICE_UUID,
                    characteristics=[
                        SimpleNamespace(uuid=MI_CONTROL_UUID, handle=0x0010, properties=0x08, descriptors=[]),
                        SimpleNamespace(uuid=MI_SECURE_AUTH_UUID, handle=0x0016, properties=0x04, descriptors=[]),
                    ],
                )
            ]

        async def ble_start_notify(self, *_a: Any, **_kw: Any) -> None:
            pass

        async def ble_disconnect(self, *_a: Any, **_kw: Any) -> None:
            pass

    client = _MultiClient()
    pool = SimpleNamespace(_clients={"p1": client}, _connect_lock=asyncio.Lock())
    mac_a = "AA:BB:CC:DD:EE:01"
    mac_b = "AA:BB:CC:DD:EE:02"
    sess_a = EspHomeGattSession(pool, "p1", mac_a)
    sess_b = EspHomeGattSession(pool, "p1", mac_b)

    await sess_a.connect()
    await sess_b.connect()
    a_rx: list[bytes] = []
    b_rx: list[bytes] = []
    await sess_a.start_notify(a_rx.append, lambda _d: None)
    await sess_b.start_notify(b_rx.append, lambda _d: None)

    # Close A BEFORE B — must not break B or proxy notify chain
    await sess_a.close()
    client._on_gatt_notify("p1", sess_b._addr_int, 0x0010, b"\x01\x02")
    client._on_gatt_notify("p1", 0x112233445566, 0x0020, b"\x99")
    assert b_rx == [b"\x01\x02"]
    assert orig_calls == [("p1", 0x112233445566, 0x0020, b"\x99")]

    # Close B — original _on_gatt_notify must be restored
    await sess_b.close()
    assert client._on_gatt_notify is _orig_notify
    client._on_gatt_notify("p1", 0x112233445566, 0x0020, b"\xaa")
    assert orig_calls[-1] == ("p1", 0x112233445566, 0x0020, b"\xaa")


async def test_router_miio_cloud_rpc_connect_lock_and_close_cleanup_on_cancel(tmp_path, monkeypatch) -> None:
    import asyncio
    import os
    import tempfile
    from unihome.ble.mesh_provision import RouterMiioCloudRpc
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    spawn_calls = 0

    class _SlowProc:
        def __init__(self) -> None:
            self.returncode = None
            self.stdin = SimpleNamespace(is_closing=lambda: False, write_eof=lambda: None)
            self.stdout = None
            self.stderr = None

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            await asyncio.sleep(0.05)
            return 0

    async def _fake_exec(*_a: Any, **_kw: Any) -> _SlowProc:
        nonlocal spawn_calls
        spawn_calls += 1
        await asyncio.sleep(0.02)
        return _SlowProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    rpc = RouterMiioCloudRpc(CentralSshConfig(host="198.51.100.2", user="root", password="secret-pw"))
    await asyncio.gather(rpc.connect(), rpc.connect())
    assert spawn_calls == 1
    ap = rpc._askpass_path
    assert ap is not None and os.path.exists(ap)

    close_task = asyncio.create_task(rpc.close())
    await asyncio.sleep(0.005)
    close_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close_task
    assert not os.path.exists(ap) and not os.path.exists(ap + ".pw")
