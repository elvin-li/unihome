import hashlib

import pytest

from unihome.transports.miio_lan.protocol import (
    HELLO,
    Codec,
    FrameError,
    build_hello_reply,
    decode_json,
    encode_request,
    is_hello_probe,
    parse_hello_reply,
    token_bytes,
)

from .fake_device import FAKE_TOKEN


def test_hello_probe_shape():
    assert len(HELLO) == 32 and HELLO[:4] == b"\x21\x31\x00\x20"
    assert is_hello_probe(HELLO)
    assert not is_hello_probe(build_hello_reply(1, 2))


def test_parse_hello_reply():
    r = parse_hello_reply(build_hello_reply(0x01020304, 77))
    assert (r.did, r.stamp, r.token_present) == (0x01020304, 77, False)
    assert parse_hello_reply(b"\x00" * 32) is None
    assert parse_hello_reply(b"\x21\x31\x00\x40" + b"\x00" * 28) is None  # length > data
    assert parse_hello_reply(b"short") is None


def test_key_and_iv_derivation():
    tok = bytes.fromhex(FAKE_TOKEN)
    c = Codec(FAKE_TOKEN)
    key = hashlib.md5(tok).digest()
    iv = hashlib.md5(key + tok).digest()
    assert c._key == key and c._iv == iv
    assert "redacted" in repr(c) and FAKE_TOKEN not in repr(c)


def test_pack_unpack_roundtrip_and_checksum():
    c = Codec(FAKE_TOKEN)
    plain = encode_request(5, "get_properties", [{"did": "1", "siid": 2, "piid": 1}])
    frame = c.pack(0xAABBCCDD, 1234, plain)
    assert int.from_bytes(frame[2:4], "big") == len(frame)
    tok = bytes.fromhex(FAKE_TOKEN)
    assert frame[16:32] == hashlib.md5(frame[:16] + tok + frame[32:]).digest()
    did, stamp, out = c.unpack(frame)
    assert (did, stamp, out) == (0xAABBCCDD, 1234, plain)


def test_unpack_rejects_tampering_and_wrong_token():
    c = Codec(FAKE_TOKEN)
    frame = bytearray(c.pack(1, 2, b'{"id":1}'))
    frame[-1] ^= 1
    with pytest.raises(FrameError):
        c.unpack(bytes(frame))
    other = Codec("ff" * 16)
    with pytest.raises(FrameError):
        other.unpack(c.pack(1, 2, b'{"id":1}'))


def test_token_validation():
    with pytest.raises(ValueError):
        token_bytes("zz" * 16)
    with pytest.raises(ValueError):
        token_bytes("00" * 8)


def test_decode_json_quirks():
    assert decode_json(b'{"id":1,"result":[1,2]}\x00') == {"id": 1, "result": [1, 2]}
    assert decode_json(b'{"id":1,"result":[1,,2]}')["result"] == [1, 2]
    with pytest.raises(FrameError):
        decode_json(b"[1]")
    with pytest.raises(FrameError):
        decode_json(b"nope")
