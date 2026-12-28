"""Pure-stdlib deterministic fuzz suite (Wave 6) for ``unihome_core`` and Python parsers.

Uses ``random.Random(0x5EED2026)`` exclusively (zero external fuzz dependency) so it
runs identically in local virtualenvs and CI. Each target runs >= 2,000 deterministic
mutated, malformed, and boundary cases.
"""
from __future__ import annotations

import json
import math
import random
import struct
from typing import Any
from urllib.parse import quote

import pytest

SEED = 0x5EED2026
ITERS = 2000
I64_MIN, I64_MAX, U64_MAX = -(1 << 63), (1 << 63) - 1, (1 << 64) - 1
MAC_DIR_C2S, MAC_DIR_S2C = 0x01, 0x02

_F64_BE = struct.Struct(">d")
_NON_FINITE = (float("nan"), float("inf"), float("-inf"))
_EDGE_FLOATS = (
    0.0, -0.0, 1.0, -1.0, 5e-324, -5e-324, 1.7976931348623157e308,
    -1.7976931348623157e308, 1e-100, -1e100, math.pi, *_NON_FINITE,
)
_EDGE_INTS = (
    I64_MIN, I64_MIN + 1, -(1 << 32), -129, -128, -1, 0, 1, 63, 64,
    127, 128, 255, 0xFFFF, (1 << 32) - 1, 1 << 32, I64_MAX - 1, I64_MAX,
)
_OVERFLOW_INTS = (I64_MIN - 1, I64_MAX + 1, -(1 << 64), 1 << 64, -(1 << 128), 1 << 128)
_VALID_FTYPES = (
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x08, 0x10, 0x12,
    0x13, 0x14, 0x15, 0x16, 0x20, 0x21, 0x22, 0x7E, 0x7F,
)
_SAFE_ALPHA = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    ":/?#[]@!$&'()*+,;=-._~ \t\r\n\"'\\<>"
)
_BAD_ALPHA = _SAFE_ALPHA + "\x00\x01\x7f\u00e9\u4e2d\u2603\U0001f511"


def _rng(tag: int) -> random.Random:
    return random.Random(SEED ^ tag)


def _native_core() -> Any:
    try:
        from unihome.core.native import get_native_core

        return get_native_core()
    except Exception as exc:
        pytest.skip(f"unihome_core native library unavailable: {exc}")


def _dec_uvarint(buf: bytes, pos: int = 0) -> tuple[int, int]:
    val = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated varint")
        b = buf[pos]
        pos += 1
        if shift == 63 and b > 1:
            raise ValueError("varint overflow")
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _strip_len(frame: bytes) -> bytes:
    n, pos = _dec_uvarint(frame, 0)
    assert n == len(frame) - pos
    return frame[pos:]


def _rand_bytes(rng: random.Random, max_len: int = 64) -> bytes:
    return rng.randbytes(rng.randint(0, max_len))


def _mutate_bytes(rng: random.Random, base: bytes) -> bytes:
    if not base:
        return rng.randbytes(rng.randint(0, 8))
    buf = bytearray(base)
    for _ in range(rng.randint(1, 4)):
        op = rng.randint(0, 4)
        if op == 0 and buf:
            buf[rng.randrange(len(buf))] ^= 1 << rng.randrange(8)
        elif op == 1 and buf:
            buf[rng.randrange(len(buf))] = rng.randrange(256)
        elif op == 2 and len(buf) > 1:
            del buf[rng.randint(0, len(buf) - 1):]
        elif op == 3:
            buf.insert(rng.randrange(len(buf) + 1), rng.randrange(256))
        else:
            buf.extend(rng.randbytes(rng.randint(1, 8)))
    return bytes(buf)


def _rand_text(rng: random.Random, max_len: int = 32, *, allow_bad: bool = False) -> str:
    alpha = _BAD_ALPHA if (allow_bad and rng.random() < 0.2) else _SAFE_ALPHA
    return "".join(rng.choice(alpha) for _ in range(rng.randint(0, max_len)))


def _rand_link_val(rng: random.Random, depth: int = 0) -> Any:
    kind = rng.randint(0, 5 if depth >= 4 else 8)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice((False, True))
    if kind == 2:
        return rng.choice(_EDGE_INTS) if rng.random() < 0.4 else rng.randint(I64_MIN, I64_MAX)
    if kind == 3:
        return rng.choice(_EDGE_FLOATS) if rng.random() < 0.5 else rng.uniform(-1e12, 1e12)
    if kind == 4:
        return _rand_text(rng, 24, allow_bad=True)
    if kind == 5:
        raw = _rand_bytes(rng, 24)
        return (raw, bytearray(raw), memoryview(raw))[rng.randint(0, 2)]
    if kind == 6:
        items = [_rand_link_val(rng, depth + 1) for _ in range(rng.randint(0, 4))]
        return tuple(items) if rng.random() < 0.3 else items
    return {_rand_text(rng, 8, allow_bad=True): _rand_link_val(rng, depth + 1) for _ in range(rng.randint(0, 4))}


def _assert_link_eq(expected: Any, actual: Any) -> None:
    if expected is None:
        assert actual is None
    elif type(expected) is bool:
        assert type(actual) is bool and actual is expected
    elif type(expected) is int:
        assert type(actual) is int and actual == expected
    elif type(expected) is float:
        assert type(actual) is float
        assert math.isnan(actual) if math.isnan(expected) else _F64_BE.pack(actual) == _F64_BE.pack(expected)
    elif type(expected) is str:
        assert type(actual) is str and actual == expected
    elif isinstance(expected, (bytes, bytearray, memoryview)):
        assert type(actual) is bytes and actual == bytes(expected)
    elif isinstance(expected, (list, tuple)):
        assert type(actual) is list and len(actual) == len(expected)
        for e_item, a_item in zip(expected, actual):
            _assert_link_eq(e_item, a_item)
    elif isinstance(expected, dict):
        assert type(actual) is dict and expected.keys() == actual.keys()
        for k, e_val in expected.items():
            _assert_link_eq(e_val, actual[k])
    else:
        raise AssertionError(f"unexpected expected type: {type(expected)!r}")


# ---- 1. LINK-01 frame codec & auth envelope ---------------------------------


def test_fuzz_link_encode_decode_roundtrip_and_traps() -> None:
    nc = _native_core()
    enc, dec_inner, decoder_cls = nc.link_encode_frame, nc.link_decode_frame_inner, nc.LinkFrameDecoder
    rng = _rng(0x1001)

    for bad in (True, False):
        with pytest.raises(TypeError):
            enc(bad, 0, None, False)
        with pytest.raises(TypeError):
            enc(0x01, bad, None, False)
    for bad_ftype in (0, 0x80, 0xFE, 0xFF):
        with pytest.raises(ValueError):
            enc(bad_ftype, 0, None, False)
    for bad_arg in ((-1, 0), (256, 0), (1 << 40, 0), (0x01, -1), (0x01, U64_MAX + 1)):
        with pytest.raises((ValueError, OverflowError)):
            enc(bad_arg[0], bad_arg[1], None, False)
    for bad_int in _OVERFLOW_INTS:
        with pytest.raises(ValueError):
            enc(0x12, 1, bad_int, True)
        with pytest.raises(ValueError):
            enc(0x12, 1, [bad_int], True)
    for bad_val in ({1}, 1 + 2j, object(), "\ud800", {1: "a"}, {True: "a"}, {b"k": "a"}, {"\ud800": 1}):
        with pytest.raises(ValueError):
            enc(0x12, 1, bad_val, True)
    deep: Any = 0
    for _ in range(18):
        deep = [deep]
    with pytest.raises(ValueError):
        enc(0x12, 1, deep, True)

    for fv in _EDGE_FLOATS:
        ft, sq, body = dec_inner(_strip_len(enc(0x12, 42, fv, True)))
        assert (ft, sq) == (0x12, 42)
        _assert_link_eq(fv, body)

    stream_dec = decoder_cls(65536)
    for i in range(ITERS):
        ftype = rng.choice(_VALID_FTYPES) if i % 4 else rng.randint(1, 0x7F)
        seq = rng.choice((0, 1, 127, 128, I64_MAX, U64_MAX)) if i % 8 == 0 else rng.randint(0, U64_MAX)
        if i % 10 == 0:
            inner = _strip_len(enc(ftype, seq, None, False))
            assert dec_inner(inner) == (ftype, seq, None)
        else:
            val = _rand_link_val(rng)
            wire = enc(ftype, seq, val, True)
            inner = _strip_len(wire)
            ft, sq, body = dec_inner(inner)
            assert (ft, sq) == (ftype, seq)
            _assert_link_eq(val, body)
            if i % 5 == 0:
                cut = rng.randint(0, len(wire))
                out = stream_dec.feed(wire[:cut]) + stream_dec.feed(wire[cut:])
                assert len(out) == 1 and (out[0][0], out[0][1]) == (ftype, seq)
                _assert_link_eq(val, out[0][2])
        bad = _mutate_bytes(rng, inner) if i % 2 == 0 else _rand_bytes(rng, 80)
        try:
            dec_inner(bad)
        except ValueError:
            pass

    for _ in range(ITERS):
        fdec = decoder_cls(rng.randint(8, 256))
        chunk = _rand_bytes(rng, 160)
        step = rng.randint(1, 24)
        try:
            for off in range(0, len(chunk), step):
                fdec.feed(chunk[off : off + step])
        except ValueError:
            pass


def test_fuzz_link_auth_wrap_unwrap() -> None:
    nc = _native_core()
    enc, wrap_auth, unwrap_auth = nc.link_encode_frame, nc.link_wrap_auth_frame, nc.link_unwrap_auth_frame
    enc_auth = getattr(nc, "link_encode_auth_frame", None)
    raw_dec_cls = getattr(nc, "LinkRawFrameDecoder", None)
    rng = _rng(0x1002)
    key = rng.randbytes(32)
    sample_inner = _strip_len(enc(0x05, 1, None, False))

    for bad in (True, False):
        for call in (
            lambda b=bad: wrap_auth(key, b, 1, sample_inner),
            lambda b=bad: wrap_auth(key, MAC_DIR_C2S, b, sample_inner),
            lambda b=bad: unwrap_auth(key, b, 0, b"\x00" * 48),
            lambda b=bad: unwrap_auth(key, MAC_DIR_C2S, b, b"\x00" * 48),
        ):
            with pytest.raises(TypeError):
                call()
    for bad_key in (b"", b"short", b"k" * 31, b"k" * 33):
        with pytest.raises(ValueError):
            wrap_auth(bad_key, MAC_DIR_C2S, 1, sample_inner)
        with pytest.raises(ValueError):
            unwrap_auth(bad_key, MAC_DIR_C2S, 0, b"\x00" * 48)
    for bad_dir in (0, 3, 255):
        with pytest.raises(ValueError):
            wrap_auth(key, bad_dir, 1, sample_inner)
    with pytest.raises(ValueError):
        wrap_auth(key, MAC_DIR_C2S, 0, sample_inner)

    for i in range(ITERS):
        k = rng.randbytes(32)
        direction = MAC_DIR_C2S if i % 2 == 0 else MAC_DIR_S2C
        other_dir = MAC_DIR_S2C if direction == MAC_DIR_C2S else MAC_DIR_C2S
        last_seq = rng.randint(0, U64_MAX - 1) if i % 5 == 0 else i
        mac_seq = rng.randint(last_seq + 1, U64_MAX) if i % 5 == 0 else last_seq + 1
        inner = _strip_len(enc(rng.choice(_VALID_FTYPES), i & 0xFFFF, _rand_link_val(rng), True))
        payload = _strip_len(wrap_auth(k, direction, mac_seq, inner))
        assert unwrap_auth(k, direction, last_seq, payload) == (mac_seq, inner)

        wrong_key = bytearray(k)
        wrong_key[i % 32] ^= 0x01
        for args in (
            (k, direction, mac_seq, payload),
            (k, other_dir, last_seq, payload),
            (bytes(wrong_key), direction, last_seq, payload),
        ):
            with pytest.raises(ValueError):
                unwrap_auth(*args)
        mutated = _mutate_bytes(rng, payload) if i % 2 == 0 else _rand_bytes(rng, 96)
        if mutated != payload:
            with pytest.raises(ValueError):
                unwrap_auth(k, direction, last_seq, mutated)
        if enc_auth is not None and raw_dec_cls is not None and i % 10 == 0:
            val = _rand_link_val(rng)
            fused = enc_auth(k, direction, mac_seq, 0x12, i, val, True)
            nseq, frames = raw_dec_cls().feed_auth(fused, k, direction, last_seq)
            assert nseq == mac_seq and len(frames) == 1 and (frames[0][0], frames[0][1]) == (0x12, i)
            _assert_link_eq(val, frames[0][2])


# ---- 2. BTHome v2 (native + pure Python) ------------------------------------


def _build_bthome_v2_sample(rng: random.Random) -> bytes:
    out = bytearray((0x40 | (0x04 if rng.random() < 0.2 else 0x00),))
    for _ in range(rng.randint(1, 5)):
        oid = rng.choice((0x00, 0x01, 0x02, 0x03, 0x05, 0x0C, 0x0F, 0x10, 0x12, 0x21, 0x2D, 0x3A, 0x45))
        nbytes = 1 if oid in (0x00, 0x01, 0x0F, 0x10, 0x21, 0x2D, 0x3A) else (2 if oid != 0x05 else 3)
        out.append(oid)
        out.extend(rng.randbytes(nbytes))
    return bytes(out)


def test_fuzz_bthome_v2_native() -> None:
    nc = _native_core()
    fn = getattr(nc, "bthome_parse_service_data", None)
    if fn is None:
        pytest.skip("bthome_parse_service_data unavailable")
    rng = _rng(0x2001)
    macs = ("", "A4:C1:38:00:00:01", "aabbccddeeff", "INVALID", "00:11:22:33:44:55")
    for bad_uuid in (True, False):
        with pytest.raises(TypeError):
            fn(bad_uuid, b"\x40\x00\x01", "", None)
    for i in range(ITERS):
        uuid16 = 0xFCD2 if i % 4 else rng.choice((0xFCD2, 0x181C, 0x181E, 0x0000, 0xFFFF))
        payload = (
            _build_bthome_v2_sample(rng) if i % 5 == 0
            else (_mutate_bytes(rng, _build_bthome_v2_sample(rng)) if i % 3 == 0 else _rand_bytes(rng, 48))
        )
        bk = None if i % 3 else _rand_bytes(rng, rng.choice((0, 12, 16, 20)))
        try:
            ver, clean_mac, enc, trig, _pid, _cnt, meas = fn(uuid16, payload, rng.choice(macs), bk)
        except ValueError:
            continue
        assert ver in (1, 2) and isinstance(clean_mac, str)
        assert isinstance(enc, bool) and isinstance(trig, bool) and isinstance(meas, list)


def test_fuzz_bthome_v2_pure_python() -> None:
    from unihome.ble import bthome as bh

    rng = _rng(0x2002)
    orig_native = bh._NATIVE_BTHOME_PARSE
    bh._NATIVE_BTHOME_PARSE = None
    try:
        for i in range(ITERS):
            uuid16 = 0xFCD2 if i % 4 else rng.choice((0xFCD2, 0x181C, 0x181E, 0x1234))
            payload = (
                _build_bthome_v2_sample(rng) if i % 5 == 0
                else (_mutate_bytes(rng, _build_bthome_v2_sample(rng)) if i % 3 == 0 else _rand_bytes(rng, 48))
            )
            bk = None if i % 4 else _rand_bytes(rng, rng.choice((0, 12, 16)))
            try:
                frame = bh.parse_bthome(uuid16, payload, mac=rng.choice(("", "A4:C1:38:11:22:33", "ZZ:ZZ")), bindkey=bk)
            except bh.BTHomeError:
                continue
            assert frame.version in (1, 2) and isinstance(frame.measurements, tuple)
    finally:
        bh._NATIVE_BTHOME_PARSE = orig_native


# ---- 3. Media / RTSP / WebRTC -----------------------------------------------


def test_fuzz_scrub_media_url() -> None:
    scrub = _native_core().scrub_media_url
    rng = _rng(0x3001)
    secret = "S3CR3T_PW_98765"
    schemes = ("rtsp", "rtsps", "http", "https", "rtmp", "srt", "ffmpeg")
    qkeys = (
        "private_key", "client_private", "password", "passwd", "pass", "pwd",
        "sign", "signature", "token", "access_token", "secret", "key", "auth", "sid",
    )
    for i in range(ITERS):
        scheme = rng.choice(schemes)
        if i % 3 == 0:
            out = scrub(f"{scheme}://admin:{secret}@192.168.1.{(i % 250) + 1}:554/stream{i}?ch=1")
            assert isinstance(out, str) and secret not in out
        elif i % 3 == 1:
            out = scrub(f"{scheme}://cam.local/live?{rng.choice(qkeys)}={secret}&foo=bar")
            assert isinstance(out, str) and secret not in out
        else:
            raw = _rand_text(rng, 96, allow_bad=True)
            assert isinstance(scrub(f"{scheme}://{raw}" if rng.random() < 0.4 else raw), str)


def test_fuzz_rtsp_parse_response() -> None:
    parse_resp = _native_core().rtsp_parse_response
    rng = _rng(0x3002)
    base = b'RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\nWWW-Authenticate: Digest realm="cam", nonce="abc"\r\n\r\n'
    for i in range(ITERS):
        if i % 4 == 0:
            sep = b"\r\n" if i % 8 == 0 else b"\n"
            hdrs = sep.join(
                f"{_rand_text(rng, 10)}: {_rand_text(rng, 18)}".encode("utf-8", "ignore")
                for _ in range(rng.randint(0, 6))
            )
            body = _rand_text(rng, 40, allow_bad=True).encode("utf-8", "ignore")
            raw = f"RTSP/1.0 {rng.choice((100, 200, 301, 401, 404, 500, 999))} OK".encode() + sep + hdrs + sep + sep + body
        else:
            raw = _mutate_bytes(rng, base) if i % 2 == 0 else _rand_bytes(rng, 160)
        res = parse_resp((raw, bytearray(raw), memoryview(raw))[i % 3])
        assert isinstance(res, dict) and isinstance(res["status_code"], int)
        assert isinstance(res["headers"], list) and isinstance(res["body"], str)
        assert all(isinstance(h, tuple) and len(h) == 2 for h in res["headers"])


def test_fuzz_rtsp_build_auth_header() -> None:
    build_auth = _native_core().rtsp_build_auth_header
    rng = _rng(0x3003)
    for i in range(ITERS):
        method = rng.choice(("OPTIONS", "DESCRIBE", "SETUP", "PLAY", "GET_PARAMETER", _rand_text(rng, 8)))
        uri = f"rtsp://192.168.1.10/live/{i}" if i % 2 else _rand_text(rng, 40, allow_bad=True)
        user, pw = _rand_text(rng, 12, allow_bad=True), _rand_text(rng, 16, allow_bad=True)
        if i % 4 == 0:
            algo = rng.choice(("MD5", "MD5-SESS"))
            qop = ', qop="auth"' if i % 8 == 0 else ""
            chal = f'Digest realm="cam", nonce="{rng.getrandbits(64):016x}", algorithm={algo}{qop}'
            hdr = build_auth(method, uri, user, pw, chal, "00000001", "unihome01")
            if any(c in (uri + user) for c in ("\r", "\n", '"', "\\", "\x00")):
                assert hdr is None
            elif hdr is not None:
                assert isinstance(hdr, str) and hdr.startswith("Digest ")
        else:
            chal = _rand_text(rng, 80, allow_bad=True)
            if rng.random() < 0.3:
                chal = rng.choice(('Basic realm="x"', "Digest ", "Bearer ")) + chal
            nc_val = None if i % 3 == 0 else rng.choice(("00000001", "", _rand_text(rng, 10)))
            cnonce = None if i % 3 == 0 else rng.choice(("unihome01", "", _rand_text(rng, 12)))
            hdr = build_auth(method, uri, user, pw, chal, nc_val, cnonce)
            assert hdr is None or isinstance(hdr, str)


def test_fuzz_webrtc_analyze_sdp() -> None:
    analyze = _native_core().webrtc_analyze_sdp
    rng = _rng(0x3004)
    codec_pool = ("H264", "H265", "HEVC", "VP8", "VP9", "AV1", "PCMA", "PCMU", "OPUS", "AAC")
    for i in range(ITERS):
        if i % 3 == 0:
            lines = ["v=0", "o=- 0 0 IN IP4 127.0.0.1", "s=-"]
            if rng.random() < 0.8:
                lines += ["m=video 9 UDP/TLS/RTP/SAVPF 96 97", f"a=rtpmap:96 {rng.choice(('H264/90000', 'H265/90000', 'VP8/90000'))}"]
            if rng.random() < 0.8:
                lines += ["m=audio 9 UDP/TLS/RTP/SAVPF 0 8 111", f"a=rtpmap:111 {rng.choice(('opus/48000/2', 'PCMA/8000', 'PCMU/8000'))}"]
            sdp = ("\r\n" if i % 6 == 0 else "\n").join(lines)
        else:
            sdp = _rand_text(rng, 140, allow_bad=True)
        sc = None if i % 4 == 0 else [rng.choice(codec_pool) for _ in range(rng.randint(0, 4))]
        res = analyze(sdp, sc, rng.choice((0, 1, 2, 10)))
        assert isinstance(res, dict) and isinstance(res["codecs"], list)
        assert all(isinstance(res[k], bool) for k in ("wants_video", "wants_audio", "need_h264_fallback", "need_opus_fallback"))


def test_fuzz_webrtc_filter_sort_candidates() -> None:
    fn = _native_core().webrtc_filter_sort_candidates
    rng = _rng(0x3005)
    ips = (
        "192.168.1.10", "192.168.1.20", "10.0.0.5", "172.16.0.9", "127.0.0.1", "0.0.0.0",
        "169.254.1.2", "::1", "fe80::1", "203.0.113.5", "abc.local", "not-an-ip", "999.999.999.999",
    )
    for i in range(ITERS):
        cands = [
            f"candidate:{idx} 1 {rng.choice(('udp', 'tcp'))} {rng.randint(1, 2000000)} {rng.choice(ips)} {rng.randint(1, 65535)} typ {rng.choice(('host', 'srflx', 'relay'))}"
            if rng.random() < 0.7 else _rand_text(rng, 64, allow_bad=True)
            for idx in range(rng.randint(0, 8))
        ]
        out = fn(cands, None if i % 2 == 0 else rng.choice(ips), [rng.choice(ips) for _ in range(rng.randint(0, 3))])
        cand_set = set(cands)
        assert isinstance(out, list) and all(isinstance(x, str) and x in cand_set for x in out)


# ---- 4. ESPHome device info decoder -----------------------------------------


def _pb_varint(n: int) -> bytes:
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _build_esphome_devinfo_pb(rng: random.Random) -> bytes:
    out = bytearray()
    for fnum in range(1, 17):
        if rng.random() < 0.45:
            continue
        if fnum in (1, 7, 16, 10, 11, 14, 15):
            out.extend(_pb_varint(fnum << 3))
            out.extend(_pb_varint(rng.choice((0, 1, 127, 0xFFFFFFFF)) if fnum in (1, 7, 16) else rng.randint(0, 0xFFFF)))
        else:
            s = _rand_text(rng, 16, allow_bad=True).encode("utf-8", "ignore")
            out.extend(_pb_varint((fnum << 3) | 2) + _pb_varint(len(s)) + s)
    return bytes(out)


def test_fuzz_esphome_decode_device_info() -> None:
    decode = _native_core().esphome_decode_device_info
    rng = _rng(0x4001)
    versions = ((1, 0), (1, 8), (1, 9), (1, 10), (1, 13), (0, 0), (99, 99))
    for i in range(ITERS):
        maj, minor = rng.choice(versions)
        payload = (
            _build_esphome_devinfo_pb(rng) if i % 4 == 0
            else (_mutate_bytes(rng, _build_esphome_devinfo_pb(rng)) if i % 2 == 0 else _rand_bytes(rng, 128))
        )
        try:
            info = decode(payload, maj, minor)
        except ValueError:
            continue
        assert isinstance(info, dict) and "uses_password" in info and "bluetooth_proxy_feature_flags_compat" in info


# ---- 5. BleMeshEngine & MeshRuntimeCore set_tracked_macs --------------------


def _exercise_tracked_macs(engine: Any, rng: random.Random, *, tracks_zero: bool | None) -> None:
    for non_iter in (42, True, False, None, 3.14):
        with pytest.raises(TypeError):
            engine.set_tracked_macs(non_iter)
    for i in range(ITERS):
        bucket = i % 5
        if bucket == 0:
            macs = [0 if rng.random() < 0.1 else rng.randint(1, 0xFFFFFFFFFFFF) for _ in range(rng.randint(0, 8))]
            arg: Any = (macs, tuple(macs), set(macs), (m for m in macs))[i % 4]
            engine.set_tracked_macs(arg)
            if tracks_zero is None:
                assert engine.tracked_macs_len() in (len(set(macs)), len({m for m in macs if m != 0}))
            else:
                assert engine.tracked_macs_len() == len(set(macs) if tracks_zero else {m for m in macs if m != 0})
        elif bucket == 1:
            engine.set_tracked_macs([0xA4C138000001, 0xA4C138000002])
            bad = [0xA4C138000003, rng.choice((True, False))]
            if rng.random() < 0.5:
                bad.reverse()
            with pytest.raises(TypeError):
                engine.set_tracked_macs(bad)
            assert engine.tracked_macs_len() == 2
        elif bucket == 2:
            with pytest.raises((OverflowError, ValueError)):
                engine.set_tracked_macs([0x112233445566, rng.choice((-1, I64_MIN, U64_MAX + 1, 1 << 128))])
        elif bucket == 3:
            with pytest.raises(TypeError):
                engine.set_tracked_macs([rng.choice(("a4:c1:38:00:00:01", 1.5, None, b"\x01\x02", [1], {}))])
        else:
            edge = rng.choice((0, 1, 0xFFFFFFFFFFFF, I64_MAX, U64_MAX))
            engine.set_tracked_macs([edge])
            if tracks_zero is None and edge == 0:
                assert engine.tracked_macs_len() in (0, 1)
            else:
                assert engine.tracked_macs_len() == (1 if (tracks_zero or edge != 0) else 0)


def test_fuzz_ble_mesh_engine_set_tracked_macs() -> None:
    _exercise_tracked_macs(_native_core().BleMeshEngine(256), _rng(0x5001), tracks_zero=False)


def test_fuzz_mesh_runtime_core_set_tracked_macs() -> None:
    cls = getattr(_native_core(), "MeshRuntimeCore", None)
    if cls is None:
        pytest.skip("MeshRuntimeCore not compiled in this build")
    _exercise_tracked_macs(cls(256), _rng(0x5002), tracks_zero=None)


# ---- 6. SpatialEngine -------------------------------------------------------


def test_fuzz_spatial_engine() -> None:
    cls = getattr(_native_core(), "SpatialEngine", None)
    if cls is None:
        pytest.skip("SpatialEngine not compiled in this build")
    eng, rng = cls(), _rng(0x6001)
    zone_types = (
        "include_zones", "exclude_zones", "entrance_zones", "stationary_zones", "room_zones",
        "device_pins", "monitor_zones", "hw_detect_zones", "hw_block_zones", "hw_stay_zones", "bad", "",
    )
    finite_extremes = (0.0, -0.0, 1e-300, -1e-300, 1e12, -1e12, 1e100, -1e100, 1e308, -1e308)
    for i in range(ITERS):
        radar = f"r_{i % 4}"
        if i % 3 == 0:
            with pytest.raises(ValueError):
                eng.set_radar_online(radar, i % 2 == 0, rng.choice(_NON_FINITE))
        else:
            eng.set_radar_online(radar, i % 2 == 0, rng.choice(finite_extremes) if i % 6 == 1 else rng.uniform(-1e6, 1e9))
        if i % 4 == 0:
            pts = [
                (rng.randint(0, 255), rng.choice((*_EDGE_FLOATS, 1e9, -1e9)), rng.choice((*_EDGE_FLOATS, 1e9, -1e9)),
                 rng.choice((*_EDGE_FLOATS, 0.0)), rng.choice((*_EDGE_FLOATS, 0.0)), rng.choice((False, True)))
                for _ in range(rng.randint(0, 4))
            ]
            if any(not math.isfinite(v) for pt in pts for v in pt[1:5]):
                with pytest.raises(ValueError):
                    eng.ingest_points(radar, pts, rng.uniform(0.0, 1e9))
            else:
                eng.ingest_points(radar, pts, rng.uniform(0.0, 1e9))
        elif i % 4 == 1:
            with pytest.raises(ValueError):
                eng.ingest_points(radar, [], rng.choice(_NON_FINITE))
        if i % 2 == 0:
            bad_json = rng.choice((
                "", "{", "[]", "null", "123", '{"maps": "oops"}', "{" * 40 + "}" * 40,
                '{"maps": {"m": {"zones": {"include_zones": [{"points": [[1e999, 0]]}]}}}}',
                json.dumps({"maps": {f"m{i}": {"meta": {"scale": rng.choice((0, -1, 1e100))}}}}),
                _rand_text(rng, 80, allow_bad=True),
            ))
            for fn in (eng.load_snapshot_json, eng.import_rmm_json):
                try:
                    fn(bad_json)
                except ValueError:
                    pass
        zobj: Any = rng.choice((
            None, 123, "not-a-list", {"points": [[float("nan"), 0.0]]},
            [{"id": i, "points": [[1e308, -1e308], [0, 0]]}], [{"id": "z", "polygon": "bad"}],
            [[]], [{"x": rng.choice(_EDGE_FLOATS), "y": rng.choice(_EDGE_FLOATS)}],
        ))
        try:
            eng.update_zones("map0", rng.choice(zone_types), zobj, radar if i % 5 == 0 else None)
        except (ValueError, TypeError):
            pass
    for bad_ts in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            eng.tick(bad_ts)


# ---- 7. Pure-Python Hue redactor & HTTP API parser helpers -------------------


def test_fuzz_hue_redact_secret() -> None:
    redact = pytest.importorskip("unihome.platforms.hue.client")._redact_hue_secret
    rng = _rng(0x7001)
    for i in range(ITERS):
        if i % 3 == 0:
            key = _rand_text(rng, 24, allow_bad=True)
            key_q = quote(key, safe="")
            out = redact(f"PUT https://bridge/api/{key_q}/lights/1/state failed for key={key}", key)
            assert isinstance(out, str)
            if key and key_q != "<redacted>":
                assert f"/api/{key_q}/" not in out
            if key and key not in "<redacted>" and key_q not in "<redacted>":
                assert key not in out and key_q not in out
        elif i % 3 == 1:
            seg = "".join(rng.choice("abcdef0123456789-_.*+[]()") for _ in range(rng.randint(1, 32)))
            out = redact(f"GET /api/{seg}/config and /api/{seg}/lights/2", "")
            assert isinstance(out, str) and "/api/<redacted>/" in out
            if seg not in "<redacted>":
                assert f"/api/{seg}/" not in out
        else:
            assert isinstance(redact(_rand_text(rng, 80, allow_bad=True), _rand_text(rng, 16, allow_bad=True)), str)


def test_fuzz_http_api_parser_helpers() -> None:
    http_api = pytest.importorskip("unihome.daemon.http_api")
    ApiError, rng = http_api.ApiError, _rng(0x7002)
    for ok_host in ("localhost", "127.0.0.1", "::1", "[::1]"):
        assert http_api.is_loopback(ok_host) is True
    for bad_host in ("", None, "0.0.0.0", "192.168.1.1"):
        assert http_api.is_loopback(bad_host) is False
    for i in range(ITERS):
        if i % 3 == 0:
            v = rng.randint(0, 0xFFFFFF)
            assert http_api._int(v, "siid") == v
            d = _rand_text(rng, 64) or "1"
            assert http_api._did(d) == d
        else:
            with pytest.raises(ApiError) as ei:
                http_api._int(rng.choice((True, False, -1, 0x1000000, 1.5, "1", None, [], {})), "siid")
            assert ei.value.status == 400
            with pytest.raises(ApiError) as ei:
                http_api._did(rng.choice((True, False, "", "x" * 129, 1.5, None, [], {})))
            assert ei.value.status == 400
        if i % 4 == 0:
            did, siid, piid = f"dev_{i}", rng.randint(0, 0xFFFFFF), rng.randint(0, 0xFFFFFF)
            pk = http_api.parse_key(f"{did}:{siid}:{piid}")
            assert (pk.did, pk.siid, pk.piid) == (did, siid, piid)
        else:
            raw_k = rng.choice(("", "a:b:c", ":1:2", "d:-1:2", "d:1:16777216", "d:1:2:3", f"d:{'9' * 5000}:1", _rand_text(rng, 60, allow_bad=True)))
            try:
                pk = http_api.parse_key(raw_k)
                assert 1 <= len(pk.did) <= 128 and 0 <= pk.siid <= 0xFFFFFF and 0 <= pk.piid <= 0xFFFFFF
            except ApiError as err:
                assert err.status == 400
        host = rng.choice((None, "", "localhost", "127.0.0.1", "127.0.0.1:8080", "[::1]:8080", "[::1", "127.0.0.1:abc", "evil.com", _rand_text(rng, 48, allow_bad=True)))
        assert isinstance(http_api.is_loopback(host), bool)
        if host is not None:
            assert isinstance(http_api._is_loopback_host_header(host), bool)
        origin = rng.choice(("http://127.0.0.1:8123", "https://localhost", "http://[::1]:8080", "http://evil.example", "javascript://localhost", "http://[::1", _rand_text(rng, 64, allow_bad=True)))
        try:
            assert isinstance(http_api._is_allowed_origin(origin), bool)
        except ValueError:
            pass
