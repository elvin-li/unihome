"""Tests for Haier uSS v2 TCP 56800 local LAN protocol, UDISCOVERY, and LHPA200-1.0HU1 codec."""

from __future__ import annotations

import asyncio
import struct

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.haier import (
    HaierLanClient,
    HaierLanConfig,
    HaierLanTransport,
    LocalKeyRotatedError,
    probe_haier_lan,
    profile_descriptors,
)
from unihome.platforms.haier.protocol import HaierProtocolError
from unihome.platforms.haier.uss import (
    EPP_CMD_GET_ALL,
    EPP_FRAME_TYPE_CTRL,
    EPP_FRAME_TYPE_REFUSED,
    FLAG_BIZ_ENCRYPTED,
    INFO_BIZ,
    INFO_HELLO_DONE,
    INFO_HELLO_DONE_RESP,
    INFO_HELLO_RESP,
    TYPE_BYTE_V2,
    UDISCOVERY_PORT,
    biz_decrypt,
    biz_encrypt,
    build_cae_op_request,
    build_epp_frame,
    build_udiscovery_query,
    decode_lhpa200_status,
    decode_uss,
    derive_gateway_auth,
    destuff_epp,
    encode_lhpa200_command,
    encode_uss,
    hello_frame,
    localkey_request_payload,
    parse_hello_resp,
    parse_localkey_response,
    parse_udiscovery_reply,
    read_epp_field,
    stuff_epp,
)
from unihome.transports.base import NotSupported

_TEST_KEY = "00112233445566778899aabbccddeeff"
_SAMPLE_6D01_BLOB = bytes.fromhex(
    "00002715000000004e56010000030200000401"
    + "00" * 59
    + "003d"
    + "ffff3a000000000000066d01"
    + "3114"  # w01: current=49, target=20+30=50
    + "021e"  # w02
    + "0003"  # w03: oddHotWater=3
    + "03e8"  # w04: systemRunTime=1000
    + "0000"  # w05
    + "0000"  # w06: runPower=0
    + "0000"  # w07
    + "0800"  # w08
    + "1914"  # w09
    + "0019"  # w10
    + "0000"  # w11
    + "0000"  # w12
    + "0000"  # w13
    + "2222"  # w14
    + "0000"  # w15
    + "0000"  # w16
    + "0000"  # w17
    + "0000"  # w18
    + "4bc5"  # w19: envTemperature=75-50=25
    + "0000"  # w20: energySaved high
    + "2279"  # w21: energySaved low (=8825)
    + "0000"  # w22
    + "0003"  # w23: onOffStatus=1, runningMode=1('smart'), workStatus=0('保温')
    + "0000"  # w24
    + "41"
)


def test_uss_framing_and_biz_crypto_roundtrip() -> None:
    pkt = hello_frame("04:E2:29:A9:4F:38", sn=1)
    msg, consumed = decode_uss(pkt)
    assert consumed == len(pkt)
    assert msg.info_type == 0
    assert msg.sn == 1
    assert msg.payload == b"04E229A94F38".ljust(32, b"\x00")

    ct = biz_encrypt(784, _SAMPLE_6D01_BLOB, _TEST_KEY, pre4=b"12345")
    assert ct.endswith(b"12345")
    sn, plain = biz_decrypt(ct, _TEST_KEY)
    assert sn == 784
    assert plain == _SAMPLE_6D01_BLOB

    with pytest.raises(HaierProtocolError, match="localKey"):
        biz_decrypt(ct, "ff" * 16)


def test_epp_stuffing_checksum_and_cae_request() -> None:
    assert build_epp_frame(0x01, b"\x5d\x23", b"\x00\x02").hex() == "ffff0c000000000000015d2300028f"
    assert build_epp_frame(EPP_FRAME_TYPE_CTRL, EPP_CMD_GET_ALL).hex() == "ffff0a000000000000014d0159"

    with_ff = b"\xff\xff\x06\x01\xff\x02\xaa"
    stuffed = stuff_epp(with_ff)
    assert stuffed == b"\xff\xff\x06\x01\xff\x55\x02\xaa"
    assert destuff_epp(b"\x00" * 10 + stuffed) == b"\x00" * 10 + with_ff

    cae = build_cae_op_request(build_epp_frame(0x01, b"\x4d\x01"), "04e229a94f38", counter=3)
    assert cae[:4] == b"\x00\x00\x27\x14"
    assert cae[40:72] == b"04E229A94F38".ljust(32, b"\x00")


def test_lhpa200_decode_and_command_encode() -> None:
    decoded = decode_lhpa200_status(_SAMPLE_6D01_BLOB)
    assert decoded == {
        "power": True,
        "mode": "heat_pump",
        "target_temp": 50.0,
        "current_temp": 49.0,
        "ambient_temp": 25.0,
        "heating": False,
        "work_status": "保温",
        "defrost": False,
        "power_w": 0.0,
        "energy_kwh": 8825.0,
        "dual_heater": False,
        "odd_hot_water": 3.0,
    }
    assert read_epp_field(_SAMPLE_6D01_BLOB[92:-1], 21, 0, 32) == 8825

    assert encode_lhpa200_command("power", True) == build_epp_frame(0x01, b"\x5d\x00", b"\x00\x01")
    assert encode_lhpa200_command("target_temp", 52) == build_epp_frame(0x01, b"\x5d\x01", struct.pack(">H", 22))
    assert encode_lhpa200_command("target_temp", 10) == build_epp_frame(0x01, b"\x5d\x01", struct.pack(">H", 5))
    assert encode_lhpa200_command("mode", "heat_pump") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x00")
    assert encode_lhpa200_command("mode", "smart") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x00")
    assert encode_lhpa200_command("mode", "eco") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x00")
    assert encode_lhpa200_command("mode", "dual_heat") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x01")
    assert encode_lhpa200_command("mode", "fast_heat") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x01")
    assert encode_lhpa200_command("mode", "performance") == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x01")
    assert encode_lhpa200_command("dual_heater", True) == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x01")
    with pytest.raises(NotSupported):
        encode_lhpa200_command("current_temp", 40)

    descs = {d["key"]: d for d in profile_descriptors("LHPA200-1.0HU1")}
    assert "dual_heater" in descs and descs["dual_heater"]["writable"] is True
    assert descs["odd_hot_water"]["unit"] == "L"
    assert descs["work_status"]["options"] == ["保温", "加热"]


def test_udiscovery_hello_rotation_and_gateway_auth_helpers() -> None:
    q = build_udiscovery_query()
    assert q.startswith(b"Haier\x00\x00\x69\x15") and UDISCOVERY_PORT == 7083

    reply = bytearray(309)
    reply[0:5] = b"Haier"
    struct.pack_into(">I", reply, 5, 0x684D)
    reply[0x15:0x21] = b"04E229A94F38"
    reply[0x25:0x45] = bytes.fromhex("201c1200001186742001004180020658" + "00" * 15 + "40")
    struct.pack_into(">I", reply, 0x45, 1)
    reply[0x49:0x4F] = b"\x03\x04" + struct.pack(">I", 1000)
    reply[0xE5:0xF2] = b"198.51.100.24"
    struct.pack_into(">H", reply, 0xF5, 56800)
    reply[0xFD:0x101] = b"2.17"
    reply[0x105:0x10D] = b"e_4.6.32"
    reply[0x10D:0x113] = b"R_6.0."
    reply[0x115:0x123] = b"UDISCOVERY_UWT"

    info = parse_udiscovery_reply(bytes(reply))
    assert info is not None
    assert info.device_id == "04E229A94F38"
    assert info.host == "198.51.100.24"
    assert info.port == 56800
    assert info.cloud_state == 1000
    assert info.protocol_tag == "UDISCOVERY_UWT"

    resp_msg, _ = decode_uss(encode_uss(INFO_HELLO_RESP, 1, struct.pack(">II", 1, 5132), session=6066))
    assert parse_hello_resp(resp_msg, expected_version=5132) == (6066, 5132)
    with pytest.raises(LocalKeyRotatedError):
        parse_hello_resp(resp_msg, expected_version=5131)

    user, pwd = derive_gateway_auth("12345678")
    assert user == "0112345678" and len(pwd) == 32
    req = localkey_request_payload("04e229a94f38", "tok-abc", sn="42")
    assert '"devLocalkey"' in req and '"tok-abc"' in req

    import base64
    import json

    inner_b64 = base64.b64encode(json.dumps({"sn": "42", "errNo": 0, "vers": 5132, "key": _TEST_KEY}).encode()).decode()
    k, v, err = parse_localkey_response(json.dumps({"type": "devLocalkey", "data": inner_b64}))
    assert (k, v, err) == (_TEST_KEY, 5132, 0)


async def _start_fake_uss_server(*, refuse_writes: bool = False):
    words = bytearray(_SAMPLE_6D01_BLOB[92:-1])

    def make_status_blob(frame_type: int = 0x02) -> bytes:
        epp = build_epp_frame(frame_type, b"\x6d\x01", bytes(words))
        prefix = bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59)
        return prefix + struct.pack(">H", len(epp)) + epp

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        sess = 4321
        biz_sn = 784
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while buf:
                    try:
                        msg, consumed = decode_uss(bytes(buf))
                    except HaierProtocolError as err:
                        if "incomplete" in str(err):
                            break
                        return
                    del buf[:consumed]
                    if msg.info_type == 0:
                        writer.write(encode_uss(INFO_HELLO_RESP, msg.sn, struct.pack(">II", 1, 5132), type_byte=TYPE_BYTE_V2, session=sess))
                        await writer.drain()
                    elif msg.info_type == INFO_HELLO_DONE:
                        done_ct = biz_encrypt(1, struct.pack(">I", biz_sn), _TEST_KEY)
                        writer.write(encode_uss(INFO_HELLO_DONE_RESP, msg.sn, done_ct, type_byte=TYPE_BYTE_V2, session=sess))
                        await writer.drain()
                    elif msg.info_type == INFO_BIZ:
                        _, body = biz_decrypt(msg.payload, _TEST_KEY)
                        at = body.find(b"\xff\xff")
                        assert at >= 0
                        ft = body[at + 9]
                        cmd = body[at + 10 : at + 12]
                        arg = struct.unpack_from(">H", body, at + 12)[0] if len(body) >= at + 15 else 0
                        if cmd == EPP_CMD_GET_ALL:
                            ct = biz_encrypt(1, make_status_blob(0x02), _TEST_KEY)
                        elif refuse_writes:
                            ref = build_epp_frame(EPP_FRAME_TYPE_REFUSED, b"\x00\x00")
                            blob = bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59) + struct.pack(">H", len(ref)) + ref
                            ct = biz_encrypt(1, blob, _TEST_KEY)
                        elif ft == EPP_FRAME_TYPE_CTRL and cmd == b"\x5d\x01":
                            words[1] = arg & 0xFF
                            ct = biz_encrypt(1, make_status_blob(0x02), _TEST_KEY)
                        elif ft == EPP_FRAME_TYPE_CTRL and cmd == b"\x5d\x05":
                            if arg:
                                words[45] |= 1 << 6
                            else:
                                words[45] &= ~(1 << 6)
                            ct = biz_encrypt(1, make_status_blob(0x02), _TEST_KEY)
                        else:
                            ct = biz_encrypt(1, make_status_blob(0x02), _TEST_KEY)
                        writer.write(encode_uss(INFO_BIZ, 0, ct, type_byte=TYPE_BYTE_V2, flag=FLAG_BIZ_ENCRYPTED, session=sess))
                        await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_loopback_uss_client_probe_and_transport() -> None:
    server, port = await _start_fake_uss_server()
    try:
        probe = await probe_haier_lan("127.0.0.1", port=port, mac="04E229A94F38", key=_TEST_KEY)
        assert probe["reachable"] is True
        assert probe["protocol"] == "uss"
        assert probe["localkey_version"] == 5132
        assert probe["attrs"]["current_temp"] == 49.0
        assert probe["attrs"]["target_temp"] == 50.0
        assert probe["attrs"]["odd_hot_water"] == 3.0
        assert probe["attrs"]["work_status"] == "保温"

        cfg = HaierLanConfig(host="127.0.0.1", port=port, mac="04E229A94F38", key=_TEST_KEY)
        bus = EventBus()
        tr = HaierLanTransport(bus, [cfg])
        await tr.start()
        did = "haier:04E229A94F38"
        # target_temp=piid 3, current_temp=piid 4, dual_heater=piid 12, odd_hot_water=piid 13, work_status=piid 14
        pvs = await tr.get_props([PropKey(did, 2, 3), PropKey(did, 2, 4), PropKey(did, 2, 12), PropKey(did, 2, 13), PropKey(did, 2, 14)])
        assert [p.value for p in pvs] == [50.0, 49.0, False, 3.0, "保温"]

        await tr.set_props([PropValue(PropKey(did, 2, 3), 55.0), PropValue(PropKey(did, 2, 12), True)])
        pvs2 = await tr.get_props([PropKey(did, 2, 3), PropKey(did, 2, 12)])
        assert [p.value for p in pvs2] == [55.0, True]
        await tr.stop()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_loopback_uss_refusal_raises() -> None:
    server, port = await _start_fake_uss_server(refuse_writes=True)
    try:
        client = HaierLanClient(HaierLanConfig(host="127.0.0.1", port=port, mac="04E229A94F38", key=_TEST_KEY, protocol="uss"))
        await client.connect()
        with pytest.raises(HaierProtocolError, match="refused"):
            await client.set_property("target_temp", 55)
        await client.close()
    finally:
        server.close()
        await server.wait_closed()
