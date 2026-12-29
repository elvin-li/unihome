"""Regression and optimization tests for Lane 1C (Haier, Aqara, ZhongHong, SGCC, Matter Bridge)."""

from __future__ import annotations

import asyncio
import importlib
import os
import struct
import subprocess
import sys
from typing import Any

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropValue
from unihome.platforms.aqara.converters import LumiLanConverter, lan_sid
from unihome.platforms.aqara.lan import AqaraLanConfig, AqaraLanTransport, lan_key
from unihome.platforms.base import DeviceCatalog
from unihome.platforms.haier import cloud as haier_cloud
from unihome.platforms.haier.profiles import (
    LHPA200_PROFILE,
    profile_descriptors,
    profile_spec_doc,
)
from unihome.platforms.haier.protocol import (
    MSG_STATUS_REQ,
    HaierProtocolError,
    crc16_ccitt,
    derive_aes_key,
    pack_frame,
    unpack_frame,
)
from unihome.platforms.haier.uss import (
    AC_SWING_MODES,
    EPP_FRAME_TYPE_CTRL,
    FLAG_BIZ_ENCRYPTED,
    INFO_BIZ,
    INFO_HELLO_DONE,
    INFO_HELLO_DONE_RESP,
    INFO_HELLO_RESP,
    TYPE_BYTE_V2,
    HaierUssSession,
    biz_encrypt,
    build_epp_frame,
    decode_ac_status,
    decode_lhpa200_status,
    decode_uss,
    destuff_epp,
    encode_ac_command,
    encode_uss,
    split_ac_swing,
    stuff_epp,
    unify_ac_swing,
    uss_read_status,
    uss_set_property,
)
from unihome.platforms.haier import uss as haier_uss
from unihome.platforms.matter_bridge.mapper import (
    BridgeFilter,
    EntitySnapshot,
    MappedEndpoint,
    _filter_rules_for_hamh,
    export_google_assistant_yaml,
    export_hamh_bridge_config,
    map_entity_to_matter,
)
from unihome.platforms.registry import PlatformRegistry
from unihome.platforms.sgcc import csg_client, smcrypto
from unihome.platforms.zhonghong import client as zh_client
from unihome.platforms.zhonghong import protocol as zh_proto

_TEST_KEY = "00112233445566778899aabbccddeeff"


def _bit_crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)) & 0xFFFF
    return crc


def test_haier_protocol_crc_padding_and_memoryview_no_buffer_error() -> None:
    for vec in (b"", b"\x00", b"123456789", os.urandom(97), b"\xff" * 64):
        expected = _bit_crc16_ccitt(vec)
        assert crc16_ccitt(vec) == expected
        assert crc16_ccitt(bytearray(vec)) == expected
        assert crc16_ccitt(memoryview(vec)) == expected

    key = derive_aes_key(_TEST_KEY)
    assert key is not None

    # Boundary payload lengths around 16-byte AES block size.
    for size in (0, 1, 15, 16, 17, 32):
        raw = bytes(i & 0xFF for i in range(size))
        pkt = pack_frame(3, MSG_STATUS_REQ, raw, aes_key=key, iv=b"\x02" * 16)
        ba = bytearray(pkt)
        frame, consumed = unpack_frame(ba, aes_key=key)
        assert consumed == len(pkt)
        assert frame.payload == raw
        del ba[:consumed]
        assert len(ba) == 0

    # Bad CRC or bad padding on bytearray must release memoryview before raising.
    bad_crc = bytearray(pack_frame(1, MSG_STATUS_REQ, b"abc", aes_key=key))
    bad_crc[-1] ^= 0xFF
    with pytest.raises(HaierProtocolError, match="CRC16"):
        unpack_frame(bad_crc, aes_key=key)
    bad_crc.clear()  # Raises BufferError if memoryview escaped.

    # Construct frame with invalid PKCS7 padding byte (0x00) and valid CRC.
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    iv = b"\x03" * 16
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = iv + enc.update(b"\x00" * 16) + enc.finalize()
    hdr = struct.pack("!2sBBHH", b"\xaa\x55", 1, MSG_STATUS_REQ | 0x80, 1, len(ct))
    bad_pad = bytearray(hdr + ct + struct.pack("!H", crc16_ccitt(hdr + ct)))
    with pytest.raises(HaierProtocolError, match="padding"):
        unpack_frame(bad_pad, aes_key=key)
    bad_pad.clear()


def test_haier_uss_epp_stuffing_fixed_offset_and_ac_swing() -> None:
    for sample in (
        b"\xff\xff\x06\x01\xff\x02\xff\x55\xaa",
        b"\xff\xff\x05\xff\xff\xaa",
        b"\xff\xff\x04\x12\x34",
    ):
        stuffed = stuff_epp(sample)
        assert destuff_epp(b"\x00\x00" + stuffed) == b"\x00\x00" + sample
    assert destuff_epp(b"\x01\x02\x03") == b"\x01\x02\x03"
    assert stuff_epp(b"\x01\x02\xff") == b"\x01\x02\xff"

    # LHPA200 fixed-offset decode including env_temp == 0 -> ambient_temp == 0.0 edge case.
    words = bytearray(48)
    words[0] = 45
    words[1] = 20  # 20 + 30 = 50
    struct.pack_into(">H", words, 4, 120)
    words[10] = 7
    words[36] = 0
    struct.pack_into(">I", words, 38, 12345)
    words[44] = 0x10  # defrost bit 12
    words[45] = 0xC1  # heating | dual_heater | power
    epp = build_epp_frame(0x02, b"\x6d\x01", bytes(words))
    blob = b"\x00" * 16 + epp
    d1 = decode_lhpa200_status(blob)
    d2 = decode_lhpa200_status(blob, _parts=(0x02, b"\x6d\x01", bytes(words)))
    assert d1 == d2
    assert d1 == {
        "power": True,
        "mode": "dual_heat",
        "target_temp": 50.0,
        "current_temp": 45.0,
        "ambient_temp": 0.0,
        "heating": True,
        "work_status": "加热",
        "defrost": True,
        "power_w": 700.0,
        "energy_kwh": 12345.0,
        "dual_heater": True,
        "odd_hot_water": 120.0,
    }

    # decode_uss accepts memoryview and bytearray.
    pkt = encode_uss(INFO_HELLO_RESP, 9, struct.pack(">II", 1, 5132), session=42)
    m_mv, c_mv = decode_uss(memoryview(pkt))
    m_ba, c_ba = decode_uss(bytearray(pkt))
    assert c_mv == c_ba == len(pkt)
    assert m_mv == m_ba

    # Unified 4-way AC swing (haismart-local PR #14).
    assert AC_SWING_MODES == ("off", "vertical", "horizontal", "both")
    for vert, horiz, mode in (
        (False, False, "off"),
        (True, False, "vertical"),
        (False, True, "horizontal"),
        (True, True, "both"),
    ):
        assert unify_ac_swing(vert, horiz) == mode
        assert split_ac_swing(mode) == (vert, horiz)
        assert encode_ac_command("swing", mode) == build_epp_frame(
            EPP_FRAME_TYPE_CTRL,
            b"\x5d\x03",
            struct.pack(">H", (1 if vert else 0) | (2 if horiz else 0)),
        )

    ac_words = bytearray(24)
    ac_words[1] = 8  # 16 + 8 = 24 C
    ac_words[2] = 1  # cool
    ac_words[3] = 2  # medium
    ac_words[4] = 0x03  # vertical + horizontal -> both
    ac_words[5] = 0x01  # power on
    ac_words[21] = 26  # indoor temp 26 C
    ac_blob = b"\x00" * 16 + build_epp_frame(0x02, b"\x6d\x01", bytes(ac_words))
    ac_state = decode_ac_status(ac_blob)
    assert ac_state == {
        "power": True,
        "mode": "cool",
        "target_temp": 24.0,
        "current_temp": 26.0,
        "fan_speed": "medium",
        "vertical_swing": True,
        "horizontal_swing": True,
        "swing": "both",
    }
    assert "odd_hot_water" not in ac_state
    assert "dual_heater" not in ac_state

    # Dead symbols deleted.
    for dead in ("CAE_OP_REPORT", "MODE_EPP_TO_NAME", "MODE_NAME_TO_EPP"):
        assert not hasattr(haier_uss, dead)
    assert not hasattr(HaierUssSession, "resolved_device_id")
    assert not hasattr(haier_cloud, "HAIER_ACCOUNT_HOST")


@pytest.mark.asyncio
async def test_haier_uss_serializes_sessions_redacts_ip_and_stops_ac_misdecode() -> None:
    active_conns = 0
    max_conns = 0

    ac_words = bytearray(48)
    ac_words[1] = 10  # 26 C for AC (would be 40 C if wrongly decoded as LHPA200)
    ac_words[2] = 1   # cool
    ac_words[3] = 1   # high
    ac_words[4] = 0x01  # vertical swing
    ac_words[5] = 0x01  # power on
    ac_words[21] = 25

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal active_conns, max_conns
        active_conns += 1
        max_conns = max(max_conns, active_conns)
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while buf:
                    try:
                        msg, consumed = decode_uss(buf)
                    except HaierProtocolError:
                        break
                    del buf[:consumed]
                    if msg.info_type == 0:
                        writer.write(encode_uss(INFO_HELLO_RESP, msg.sn, struct.pack(">II", 1, 1), session=7))
                        await writer.drain()
                    elif msg.info_type == INFO_HELLO_DONE:
                        await asyncio.sleep(0.03)
                        done_ct = biz_encrypt(1, struct.pack(">I", 10), _TEST_KEY)
                        writer.write(encode_uss(INFO_HELLO_DONE_RESP, msg.sn, done_ct, session=7))
                        await writer.drain()
                    elif msg.info_type == INFO_BIZ:
                        epp = build_epp_frame(0x02, b"\x6d\x01", bytes(ac_words))
                        blob = b"\x00" * 16 + epp
                        ct = biz_encrypt(1, blob, _TEST_KEY)
                        writer.write(
                            encode_uss(INFO_BIZ, 0, ct, type_byte=TYPE_BYTE_V2, flag=FLAG_BIZ_ENCRYPTED, session=7)
                        )
                        await writer.drain()
        finally:
            active_conns -= 1
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        # Concurrent uss_read_status calls to same endpoint are serialized (max_conns == 1),
        # and AC model decodes as AC state rather than LHPA200 water-heater state.
        r1, r2 = await asyncio.gather(
            uss_read_status("127.0.0.1", "04E229A94F38", _TEST_KEY, port=port, active_query=True, model="KFR-35GW"),
            uss_read_status("127.0.0.1", "04E229A94F38", _TEST_KEY, port=port, active_query=True, model="KFR-35GW"),
        )
        assert max_conns == 1
        assert r1[0]["swing"] == "vertical"
        assert r1[0]["target_temp"] == 26.0
        assert "odd_hot_water" not in r1[0]
        assert r2[0]["mode"] == "cool"
    finally:
        server.close()
        await server.wait_closed()

    # IP/host address must be redacted from failed command errors.
    closed_port = port
    with pytest.raises(HaierProtocolError) as exc_info:
        await uss_set_property(
            "127.0.0.1",
            "04E229A94F38",
            _TEST_KEY,
            "power",
            True,
            port=closed_port,
            timeout=0.5,
        )
    assert "127.0.0.1" not in str(exc_info.value)


def test_haier_profiles_lhpa200_entity_categories() -> None:
    by_key = {a.key: a for a in LHPA200_PROFILE.attrs}
    for cfg_key in ("device_time", "dual_heater_lock", "resn1_cycle", "resn2_cycle"):
        assert by_key[cfg_key].entity_category == "config"
    for diag_key in (
        "tank_temp",
        "coil_temp",
        "ambient_temp",
        "heat_mode_max_temp",
        "pump_mode_max_temp",
        "resn_supported",
        "pump_state",
    ):
        assert by_key[diag_key].entity_category == "diagnostic"
    for hero_key in ("odd_hot_water", "power_w", "energy_kwh"):
        assert by_key[hero_key].entity_category is None

    descs = {d["key"]: d for d in profile_descriptors("LHPA200-1.0HU1")}
    assert descs["device_time"]["entity_category"] == "config"
    assert descs["tank_temp"]["entity_category"] == "diagnostic"
    assert descs["odd_hot_water"]["entity_category"] is None

    spec_doc = profile_spec_doc(LHPA200_PROFILE)
    props = spec_doc["services"][1]["properties"]
    assert any(p.get("x-unihome-entity-category") == "diagnostic" for p in props)


def test_aqara_lan_key_cache_and_double_decode_avoidance() -> None:
    lan_key.cache_clear()
    k1 = lan_key("0123456789abcdef", "fedcba9876543210")
    k2 = lan_key("0123456789abcdef", "fedcba9876543210")
    assert k1 == k2 and len(k1) == 32
    assert lan_key.cache_info().hits >= 1
    assert lan_sid("lumi.158d0001") == "158d0001"
    assert lan_sid("158d0001") == "158d0001"

    conv = LumiLanConverter(lan_models={"sensor_ht": "lumi.sensor_ht"})
    dev = DeviceInfo(did="lumi.158d0001", model="lumi.sensor_ht")
    msg = {
        "cmd": "report",
        "sid": "158d0001",
        "model": "sensor_ht",
        "data": '{"temperature":"2450","humidity":"5100"}',
    }
    # Passing pre-parsed attrs works identically to parsing msg["data"] internally.
    p_default, _ = conv.decode(msg, device=dev)
    p_pre, _ = conv.decode(msg, device=dev, attrs={"temperature": "2450", "humidity": "5100"})
    # Attribute order may differ (the native JSON fallback without orjson sorts keys),
    # so compare order-insensitively while still requiring the same multiset of props.
    def _kv(props: Any) -> list[tuple[Any, Any]]:
        return sorted(((p.key, p.value) for p in props), key=lambda kv: (kv[0].did, kv[0].siid, kv[0].piid))

    assert p_default and _kv(p_default) == _kv(p_pre)

    class _FakeSock:
        def __init__(self) -> None:
            self.handler = None

        def on_message(self, h: Any) -> None:
            self.handler = h

        async def open(self) -> None:
            pass

        async def send(self, *_a: Any) -> None:
            pass

        async def close(self) -> None:
            pass

    bus = EventBus()
    tr = AqaraLanTransport(bus, AqaraLanConfig(host="192.0.2.5"), converter=conv, sock=_FakeSock())
    seen: list[PropValue] = []
    bus.subscribe("prop", seen.append)

    from unihome.platforms.aqara import converters as aq_conv

    loads_count = 0
    orig_loads = aq_conv.loads_object

    def _counting_loads(*a: Any, **kw: Any) -> Any:
        nonlocal loads_count
        loads_count += 1
        return orig_loads(*a, **kw)

    aq_conv.loads_object = _counting_loads  # type: ignore[assignment]
    try:
        tr._ingest("158d0001", msg)
    finally:
        aq_conv.loads_object = orig_loads
    assert loads_count == 1
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_zhonghong_cursor_drain_datagram_and_tuple_acks() -> None:
    assert not hasattr(zh_proto, "FANS")
    assert not hasattr(zh_proto, "HEARTBEAT_BYTES")
    assert zh_proto.DEFAULT_UDP_PORT == 43708

    # Noisy stream with garbage prefix + valid frame + keepalive.
    valid = zh_proto.command(1, zh_proto.FN_POWER, 1, 2, 3)
    noise = b"\x00\x99\xaa" * 500
    reader = zh_proto.FrameReader()
    frames = reader.feed(noise + b"\x12\x34" + valid)
    assert len(frames) == 1
    assert frames[0].gateway == 1 and frames[0].function == zh_proto.FN_POWER
    assert reader.dropped == len(noise)
    assert reader.pending == 0

    d_frames, uid, d_drop = zh_proto.decode_datagram(b"\xff" + valid)
    assert uid is None and d_drop == 1 and len(d_frames) == 1
    assert zh_proto.decode_datagram(b"\x01" * 16) == ([], "01" * 16, 0)

    # Tuple ack matching works without building f.raw.
    cfg = zh_client.ZhongHongConfig(host="192.0.2.10", ack_timeout=0.5)
    client = zh_client.ZhongHongClient(cfg, on_frame=lambda _f: None)
    client.connected = True
    client._writer = object()  # type: ignore[assignment]

    async def _fake_send_raw(_data: bytes) -> None:
        return None

    client._send_raw = _fake_send_raw  # type: ignore[method-assign]
    task = asyncio.create_task(client.send_command(zh_proto.FN_POWER, 1, 1, 2))
    await asyncio.sleep(0.01)
    assert (1, zh_proto.FN_POWER, 1, 1, bytes((1, 2))) in client._acks
    client._deliver_frames([zh_proto.Frame(1, zh_proto.FN_POWER, 1, 1, bytes((1, 2)))])
    rtt = await task
    assert rtt >= 0.0


def test_sgcc_sm3_digest_and_csg_cache() -> None:
    digest = smcrypto.sm3_digest(b"unihome-sgcc")
    assert isinstance(digest, bytes) and len(digest) == 32
    assert digest.hex() == smcrypto.sm3_hex(b"unihome-sgcc")

    priv = 0x123456789ABCDEF123456789ABCDEF01
    pub = smcrypto.sm2_public_from_private(priv)
    ct = smcrypto.sm2_encrypt_raw(b"hello-sm2", pub)
    assert smcrypto.sm2_decrypt_raw(ct, priv) == b"hello-sm2"

    csg_client._param_cipher.cache_clear()
    csg_client._credential_pubkey.cache_clear()
    p1 = csg_client.encrypt_params({"a": 1})
    p2 = csg_client.encrypt_params({"a": 2})
    c1 = csg_client.encrypt_credential("pw1")
    c2 = csg_client.encrypt_credential("pw2")
    assert p1 and p2 and c1 and c2
    assert csg_client._param_cipher.cache_info().hits >= 1
    assert csg_client._credential_pubkey.cache_info().hits >= 1


def test_matter_bridge_mapper_fixes_and_dead_platform_methods() -> None:
    assert not hasattr(DeviceCatalog, "by_family")
    assert not hasattr(PlatformRegistry, "unregister")

    # Unknown sensor device_class returns None rather than TemperatureSensor (0x0302).
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "sensor.uptime"})) is None
    assert (
        map_entity_to_matter(
            EntitySnapshot.from_mapping({"entity_id": "sensor.ts", "device_class": "timestamp"})
        )
        is None
    )
    assert (
        map_entity_to_matter(
            EntitySnapshot.from_mapping({"entity_id": "sensor.temp", "device_class": "temperature"})
        ).device_type
        == 0x0302
    )

    # HAMH filter alignment with BridgeFilter AND semantics.
    and_flt = BridgeFilter(mode="include", domains=("light", "switch"), areas=("kitchen",))
    hamh = export_hamh_bridge_config("Kitchen", 5540, and_flt)["filter"]
    assert hamh["includeMode"] == "all"
    assert {"type": "domain", "value": "light"} in hamh["include"]
    assert {"type": "area", "value": "kitchen"} in hamh["include"]

    empty_inc = _filter_rules_for_hamh(BridgeFilter(mode="include"))
    assert empty_inc["include"] == [{"type": "pattern", "value": "__unihome_none__"}]

    exc_rules = _filter_rules_for_hamh(
        BridgeFilter(mode="exclude", areas=("entry",), include_entities=("lock.front",))
    )
    assert exc_rules["include"] == []
    assert {"type": "pattern", "value": "lock.front"} not in exc_rules["exclude"]

    # Google Assistant YAML fixes: report_state: false + commented service_account, room + aliases,
    # no [:40] truncation, lock omitted by default and pin comment when included.
    eps = [
        MappedEndpoint(
            entity_id=f"light.lamp_{i}",
            domain="light",
            name=f"Lamp {i}",
            device_type=0x0100,
            device_type_name="OnOffLight",
            clusters=["OnOff"],
            area_id="living",
        )
        for i in range(55)
    ]
    eps.append(
        MappedEndpoint(
            entity_id="lock.front",
            domain="lock",
            name="Front Door",
            device_type=0x000A,
            device_type_name="DoorLock",
            clusters=["DoorLock"],
            area_id="entry",
        )
    )
    yaml_default = export_google_assistant_yaml(
        BridgeFilter(mode="include", domains=("light",)),
        project_id="my-proj",
        endpoints=eps,
    )
    assert "report_state: false" in yaml_default
    assert "# service_account: !include SERVICE_ACCOUNT.JSON" in yaml_default
    assert "- lock" not in yaml_default
    assert "lock.front:" not in yaml_default
    assert "light.lamp_54:" in yaml_default  # No [:40] truncation.
    assert "room: living" in yaml_default
    assert "- Lamp 54" in yaml_default

    yaml_with_lock = export_google_assistant_yaml(
        BridgeFilter(mode="include", domains=("light", "lock")),
        project_id="my-proj",
        endpoints=eps,
    )
    assert "- lock" in yaml_with_lock
    assert "secure_devices_pin" in yaml_with_lock
    assert "lock.front:" in yaml_with_lock
    assert "room: entry" in yaml_with_lock


def test_lazy_package_exports_preserve_all_without_eager_submodules() -> None:
    code = (
        "import sys, importlib\n"
        "for pkg, sub in [\n"
        "    ('unihome.platforms.haier', 'unihome.platforms.haier.uss'),\n"
        "    ('unihome.platforms.aqara', 'unihome.platforms.aqara.lan'),\n"
        "    ('unihome.platforms.zhonghong', 'unihome.platforms.zhonghong.client'),\n"
        "    ('unihome.platforms.matter_bridge', 'unihome.platforms.matter_bridge.mapper'),\n"
        "]:\n"
        "    m = importlib.import_module(pkg)\n"
        "    assert sub not in sys.modules, (pkg, sub)\n"
        "    for name in m.__all__:\n"
        "        assert hasattr(m, name), (pkg, name)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    for pkg_name in (
        "unihome.platforms.haier",
        "unihome.platforms.aqara",
        "unihome.platforms.zhonghong",
        "unihome.platforms.matter_bridge",
    ):
        mod = importlib.import_module(pkg_name)
        assert set(mod.__all__) <= set(dir(mod))


@pytest.mark.asyncio
async def test_haier_hot_update_key_tracks_reconnect_task_and_stop_drains() -> None:
    from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport

    class _FakeSession:
        def __init__(self, key: str, version: int | None) -> None:
            self.local_key = key
            self.expected_version = version
            self.connected = True
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.reconnect_calls = 0
            self.stopped = False

        async def request_reconnect(self) -> None:
            self.reconnect_calls += 1
            self.started.set()
            await self.release.wait()

        async def stop(self) -> None:
            self.stopped = True
            self.connected = False

    bus = EventBus()
    cfg = HaierLanConfig(host="192.0.2.50", mac="04E229A94F38", key=_TEST_KEY, localkey_version=1)
    tr = HaierLanTransport(bus, [cfg])
    dev = next(iter(tr._devs.values()))
    sess = _FakeSession(_TEST_KEY, 1)
    dev.session = sess  # type: ignore[assignment]
    tr._started = True

    # Normal completion: task is tracked in _bg_tasks and discarded via done callback.
    new_key_1 = "11223344556677889900aabbccddeeff"
    assert tr.hot_update_key("04E229A94F38", new_key_1, version=2) is True
    assert sess.local_key == new_key_1 and sess.expected_version == 2
    assert len(tr._bg_tasks) == 1
    tracked = next(iter(tr._bg_tasks))
    await asyncio.wait_for(sess.started.wait(), timeout=1.0)
    sess.release.set()
    await asyncio.wait_for(tracked, timeout=1.0)
    await asyncio.sleep(0)
    assert tr._bg_tasks == set()
    assert sess.reconnect_calls == 1

    # Pending reconnect during stop(): stop() cancels and drains _bg_tasks cleanly.
    sess.started.clear()
    sess.release.clear()
    new_key_2 = "ffeeddccbbaa00998877665544332211"
    assert tr.hot_update_key("04E229A94F38", new_key_2, version=3) is True
    assert len(tr._bg_tasks) == 1
    pending_task = next(iter(tr._bg_tasks))
    await asyncio.wait_for(sess.started.wait(), timeout=1.0)

    await tr.stop()
    assert tr._bg_tasks == set()
    assert pending_task.done() and pending_task.cancelled()
    assert sess.stopped is True
