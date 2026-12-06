"""Microbenchmarks and edge-case tests for optimized wire codecs and crypto primitives."""
from __future__ import annotations

import base64
import time

import pytest

from unihome.net import jsonwire, mqtt
from unihome.transports.central_mips import protocol as mips_proto
from unihome.transports.cloud import rc4
from unihome.transports.miio_lan.protocol import Codec, FrameError
from unihome.transports.xiaomihub.link import codec as link_codec


def test_jsonwire_roundtrip_and_nan_perf() -> None:
    sample = {
        "method": "properties_changed",
        "params": [{"did": "12345678", "siid": 2, "piid": 1, "value": True}, {"did": "99", "value": 23.5}],
    }
    encoded = jsonwire.dumps_bytes(sample)
    assert isinstance(encoded, bytes)
    assert jsonwire.loads_object(encoded) == sample

    # Non-finite float falls back to stdlib encoder when allow_nan=True and rejects when False.
    nan_text = jsonwire.dumps_compact({"v": float("nan")}, allow_nan=True)
    assert "NaN" in nan_text
    with pytest.raises(ValueError):
        jsonwire.dumps_compact({"v": float("nan")}, allow_nan=False)

    t0 = time.perf_counter()
    for _ in range(2000):
        raw = jsonwire.dumps_bytes(sample)
        jsonwire.loads_object(raw)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0


def test_mqtt_codec_v4_and_v5_perf() -> None:
    topic = "device/123456/up/properties_changed/2/1"
    payload = b'{"did":"123456","siid":2,"piid":1,"value":true}'
    pkt4 = mqtt.build_publish(topic, payload, qos=1, packet_id=7, version=4)
    pkt5 = mqtt.build_publish(topic, payload, qos=0, packet_id=0, version=5)
    m4 = mqtt.parse_publish(pkt4[0], pkt4[2:], version=4)
    m5 = mqtt.parse_publish(pkt5[0], pkt5[2:], version=5)
    assert m4.topic == topic and m4.packet_id == 7 and m4.payload == payload
    assert m5.topic == topic and m5.packet_id is None and m5.payload == payload

    t0 = time.perf_counter()
    for _ in range(3000):
        raw = mqtt.build_publish(topic, payload, qos=0, packet_id=0, version=5)
        mqtt.parse_publish(raw[0], raw[2:], version=5)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0


def test_miio_lan_persistent_cbc_roundtrip_and_bad_cipher_recovery() -> None:
    token = bytes.fromhex("0123456789abcdef0123456789abcdef")
    codec = Codec(token)
    body = b'{"id":1,"method":"get_properties","params":[{"did":"1","siid":2,"piid":1}]}'
    wire = codec.pack(100, 1, body)
    did, stamp, plain = codec.unpack(wire)
    assert (did, stamp, plain) == (100, 1, body)

    # Corrupted packet fails MD5/padding without desynchronizing persistent decryptor IV state.
    bad = bytearray(wire)
    bad[-1] ^= 0xFF
    with pytest.raises(FrameError):
        codec.unpack(bytes(bad))
    assert codec.unpack(codec.pack(100, 2, body)) == (100, 2, body)

    t0 = time.perf_counter()
    for i in range(1000):
        pkt = codec.pack(100, i + 10, body)
        codec.unpack(pkt)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0


def test_xiaomihub_link_codec_roundtrip_and_perf() -> None:
    val = [1, 2, 3, {"did": "lumi.158d0001", "ok": True, "val": 21.5, "raw": b"\x01\x02"}]
    frame = link_codec.encode_frame(link_codec.PROPS, 42, val)
    dec = link_codec.FrameDecoder()
    frames = dec.feed(frame)
    assert frames == [(link_codec.PROPS, 42, val)]

    t0 = time.perf_counter()
    for i in range(2000):
        f = link_codec.encode_frame(link_codec.PROPS, i, val)
        link_codec.decode_frame_inner(f[2:] if f[0] >= 0x80 else f[1:])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0


def test_cloud_rc4_arc4_roundtrip_fallback_and_perf() -> None:
    sec = base64.b64encode(b"0123456789abcdef").decode()
    nonce = rc4.make_nonce(now=120 * 60, rand=lambda n: b"\x02" * n)
    wire, sn = rc4.encrypt_params("POST", "/miotspec/prop/get", sec, nonce, {"data": '{"a":1}'})
    assert rc4.decrypt(sn, wire["data"]) == b'{"a":1}'

    # Short key still works via pure-Python RC4 fallback + zero-alloc drop().
    r = rc4.RC4(b"Key")
    assert r.crypt(b"Plaintext").hex() == "bbf316e8d940af0ad3"
    r2 = rc4.RC4(b"Key")
    r2.drop(4)
    r3 = rc4.RC4(b"Key")
    r3.crypt(b"\x00" * 4)
    assert r2.crypt(b"abc") == r3.crypt(b"abc")

    t0 = time.perf_counter()
    for _ in range(1000):
        w, s = rc4.encrypt_params("POST", "/miotspec/prop/get", sec, nonce, {"data": '{"a":1}'})
        rc4.decrypt(s, w["data"])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0


def test_central_mips_protocol_pack_unpack_and_non_utf8_drop() -> None:
    raw = mips_proto.pack_frame(99, '{"ok":true}', ret_topic="cid/reply")
    fr = mips_proto.unpack_frame(raw)
    assert fr is not None
    assert fr.mid == 99 and fr.sender == "local" and fr.ret_topic == "cid/reply" and fr.payload == '{"ok":true}'

    # Corrupt payload UTF-8 bytes are dropped safely (returns None instead of U+FFFD replacement).
    bad = mips_proto._HDR_STR.pack(3, mips_proto.F_PAYLOAD) + b"\xff\xfe\x00"
    assert mips_proto.unpack_frame(bad) is None

    t0 = time.perf_counter()
    for i in range(2000):
        f = mips_proto.pack_frame(i, '{"k":1}', ret_topic="cid/reply")
        mips_proto.unpack_frame(f)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0
