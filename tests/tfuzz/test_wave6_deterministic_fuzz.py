"""Pure-stdlib deterministic fuzz suite (Wave 6) for ``unihome_core`` and Python parsers.

Uses ``random.Random(0x5EED2026)`` exclusively (zero external fuzz library dependency)
so it runs identically in local virtualenvs and CI. Each target exercises >= 2,000
deterministic mutated, malformed, and boundary inputs.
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

I64_MIN = -(1 << 63)
I64_MAX = (1 << 63) - 1
U64_MAX = (1 << 64) - 1
MAC_DIR_C2S = 0x01
MAC_DIR_S2C = 0x02

_F64_BE = struct.Struct(">d")
_NON_FINITE_FLOATS = (float("nan"), float("inf"), float("-inf"))
_EDGE_FLOATS = (
    0.0,
    -0.0,
    1.0,
    -1.0,
    5e-324,
    -5e-324,
    1.7976931348623157e308,
    -1.7976931348623157e308,
    1e-100,
    -1e100,
    math.pi,
    *(_NON_FINITE_FLOATS),
)
_EDGE_INTS = (
    I64_MIN,
    I64_MIN + 1,
    -(1 << 32),
    -129,
    -128,
    -1,
    0,
    1,
    63,
    64,
    127,
    128,
    255,
    0xFFFF,
    (1 << 32) - 1,
    1 << 32,
    I64_MAX - 1,
    I64_MAX,
)
_OVERFLOW_INTS = (
    I64_MIN - 1,
    I64_MAX + 1,
    -(1 << 64),
    1 << 64,
    -(1 << 128),
    1 << 128,
)
_VALID_FTYPES = (
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x08,
    0x10, 0x12, 0x13, 0x14, 0x15, 0x16,
    0x20, 0x21, 0x22, 0x7E, 0x7F,
)


def _rng(tag: int) -> random.Random:
    return random.Random(SEED ^ tag)


def _native_core() -> Any:
    try:
        from unihome.core.native import get_native_core

        return get_native_core()
    except Exception as exc:
        pytest.skip(f"unihome_core native library unavailable: {exc}")


def _dec_uvarint(buf: bytes, pos: int = 0) -> tuple[int, int]:
    val = 0
    shift = 0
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
    ops = rng.randint(1, 4)
    for _ in range(ops):
        op = rng.randint(0, 4)
        if op == 0 and buf:
            idx = rng.randrange(len(buf))
            buf[idx] ^= 1 << rng.randrange(8)
        elif op == 1 and buf:
            buf[rng.randrange(len(buf))] = rng.randrange(256)
        elif op == 2 and len(buf) > 1:
            cut = rng.randint(0, len(buf) - 1)
            del buf[cut:]
        elif op == 3:
            buf.insert(rng.randrange(len(buf) + 1), rng.randrange(256))
        else:
            buf.extend(rng.randbytes(rng.randint(1, 8)))
    return bytes(buf)


def _rand_text(rng: random.Random, max_len: int = 32, *, allow_bad: bool = False) -> str:
    alphabet = (
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        ":/?#[]@!$&'()*+,;=-._~ \t\r\n\"'\\<>"
    )
    if allow_bad and rng.random() < 0.2:
        alphabet += "\x00\x01\x7f\u00e9\u4e2d\u2603\U0001f511"
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, max_len)))


def _rand_link_val(rng: random.Random, depth: int = 0) -> Any:
    if depth >= 4:
        kind = rng.randint(0, 5)
    else:
        kind = rng.randint(0, 8)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice((False, True))
    if kind == 2:
        return rng.choice(_EDGE_INTS) if rng.random() < 0.4 else rng.randint(I64_MIN, I64_MAX)
    if kind == 3:
        if rng.random() < 0.5:
            return rng.choice(_EDGE_FLOATS)
        return rng.uniform(-1e12, 1e12)
    if kind == 4:
        return _rand_text(rng, 24, allow_bad=True)
    if kind == 5:
        raw = _rand_bytes(rng, 24)
        mode = rng.randint(0, 2)
        if mode == 1:
            return bytearray(raw)
        if mode == 2:
            return memoryview(raw)
        return raw
    if kind == 6:
        items = [_rand_link_val(rng, depth + 1) for _ in range(rng.randint(0, 4))]
        return tuple(items) if rng.random() < 0.3 else items
    return {
        _rand_text(rng, 8, allow_bad=True): _rand_link_val(rng, depth + 1)
        for _ in range(rng.randint(0, 4))
    }


def _assert_link_eq(expected: Any, actual: Any) -> None:
    if expected is None:
        assert actual is None
    elif type(expected) is bool:
        assert type(actual) is bool and actual is expected
    elif type(expected) is int:
        assert type(actual) is int and actual == expected
    elif type(expected) is float:
        assert type(actual) is float
        if math.isnan(expected):
            assert math.isnan(actual)
        else:
            assert _F64_BE.pack(actual) == _F64_BE.pack(expected)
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
    enc = nc.link_encode_frame
    dec_inner = nc.link_decode_frame_inner
    decoder_cls = nc.LinkFrameDecoder
    rng = _rng(0x1001)

    # PyBool traps on integer header fields.
    for bad_ftype in (True, False):
        with pytest.raises(TypeError):
            enc(bad_ftype, 0, None, False)
    for bad_seq in (True, False):
        with pytest.raises(TypeError):
            enc(0x01, bad_seq, None, False)

    # Invalid frame types and seq values.
    for bad_ftype in (0, 0x80, 0xFE, 0xFF):
        with pytest.raises(ValueError):
            enc(bad_ftype, 0, None, False)
    for bad_ftype in (-1, 256, 1 << 40):
        with pytest.raises((ValueError, OverflowError)):
            enc(bad_ftype, 0, None, False)
    with pytest.raises((ValueError, OverflowError)):
        enc(0x01, -1, None, False)
    with pytest.raises((ValueError, OverflowError)):
        enc(0x01, U64_MAX + 1, None, False)

    # i64 overflow and invalid container/key/value types.
    for bad_int in _OVERFLOW_INTS:
        with pytest.raises(ValueError):
            enc(0x12, 1, bad_int, True)
        with pytest.raises(ValueError):
            enc(0x12, 1, [bad_int], True)
    for bad_val in ({1}, 1 + 2j, object(), "\ud800", {1: "a"}, {True: "a"}, {b"k": "a"}, {"\ud800": 1}):
        with pytest.raises(ValueError):
            enc(0x12, 1, bad_val, True)

    # Max nesting depth (LINK_MAX_DEPTH = 16).
    deep: Any = 0
    for _ in range(18):
        deep = [deep]
    with pytest.raises(ValueError):
        enc(0x12, 1, deep, True)

    # Explicit IEEE-754 float boundary round-trips (NaN, Inf, -Inf, -0.0, subnormals).
    for fv in _EDGE_FLOATS:
        wire = enc(0x12, 42, fv, True)
        ft, sq, body = dec_inner(_strip_len(wire))
        assert (ft, sq) == (0x12, 42)
        _assert_link_eq(fv, body)

    # Deterministic 2,000+ round-trip + PyBool-in-body + mutated decode cases.
    stream_dec = decoder_cls(65536)
    for i in range(ITERS):
        ftype = rng.choice(_VALID_FTYPES) if i % 4 else rng.randint(1, 0x7F)
        seq = rng.choice((0, 1, 127, 128, I64_MAX, U64_MAX)) if i % 8 == 0 else rng.randint(0, U64_MAX)
        if i % 10 == 0:
            wire = enc(ftype, seq, None, False)
            inner = _strip_len(wire)
            ft, sq, body = dec_inner(inner)
            assert (ft, sq, body) == (ftype, seq, None)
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
                assert len(out) == 1
                assert (out[0][0], out[0][1]) == (ftype, seq)
                _assert_link_eq(val, out[0][2])

        # Mutated/truncated inner frames may only raise ValueError.
        bad = _mutate_bytes(rng, inner) if i % 2 == 0 else _rand_bytes(rng, 80)
        try:
            dec_inner(bad)
        except ValueError:
            pass

    # Random/mutated byte streams fed into LinkFrameDecoder.
    for _ in range(ITERS):
        fdec = decoder_cls(rng.randint(8, 256))
        chunk = _rand_bytes(rng, 160)
        try:
            step = rng.randint(1, 24)
            for off in range(0, len(chunk), step):
                fdec.feed(chunk[off : off + step])
        except ValueError:
            pass


def test_fuzz_link_auth_wrap_unwrap() -> None:
    nc = _native_core()
    enc = nc.link_encode_frame
    wrap_auth = nc.link_wrap_auth_frame
    unwrap_auth = nc.link_unwrap_auth_frame
    enc_auth = getattr(nc, "link_encode_auth_frame", None)
    raw_dec_cls = getattr(nc, "LinkRawFrameDecoder", None)
    rng = _rng(0x1002)

    key = rng.randbytes(32)
    sample_inner = _strip_len(enc(0x05, 1, None, False))

    # PyBool traps on auth integer arguments.
    for bad in (True, False):
        with pytest.raises(TypeError):
            wrap_auth(key, bad, 1, sample_inner)
        with pytest.raises(TypeError):
            wrap_auth(key, MAC_DIR_C2S, bad, sample_inner)
        with pytest.raises(TypeError):
            unwrap_auth(key, bad, 0, b"\x00" * 48)
        with pytest.raises(TypeError):
            unwrap_auth(key, MAC_DIR_C2S, bad, b"\x00" * 48)

    # Bad key length, bad direction, seq == 0.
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

        wrapped = wrap_auth(k, direction, mac_seq, inner)
        payload = _strip_len(wrapped)
        out_seq, out_inner = unwrap_auth(k, direction, last_seq, payload)
        assert out_seq == mac_seq
        assert out_inner == inner

        # Replay, wrong direction, wrong key rejected.
        with pytest.raises(ValueError):
            unwrap_auth(k, direction, mac_seq, payload)
        with pytest.raises(ValueError):
            unwrap_auth(k, other_dir, last_seq, payload)
        wrong_key = bytearray(k)
        wrong_key[i % 32] ^= 0x01
        with pytest.raises(ValueError):
            unwrap_auth(bytes(wrong_key), direction, last_seq, payload)

        # Bit-flip / truncation / garbage payload rejected.
        mutated = _mutate_bytes(rng, payload) if i % 2 == 0 else _rand_bytes(rng, 96)
        if mutated != payload:
            with pytest.raises(ValueError):
                unwrap_auth(k, direction, last_seq, mutated)

        # Optional fused encode_auth + LinkRawFrameDecoder.feed_auth check.
        if enc_auth is not None and raw_dec_cls is not None and i % 10 == 0:
            val = _rand_link_val(rng)
            fused = enc_auth(k, direction, mac_seq, 0x12, i, val, True)
            rdec = raw_dec_cls()
            nseq, frames = rdec.feed_auth(fused, k, direction, last_seq)
            assert nseq == mac_seq and len(frames) == 1
            assert (frames[0][0], frames[0][1]) == (0x12, i)
            _assert_link_eq(val, frames[0][2])


# ---- 2. BTHome v2 (native + pure Python) ------------------------------------


def _build_bthome_v2_sample(rng: random.Random) -> bytes:
    dev_info = 0x40 | (0x04 if rng.random() < 0.2 else 0x00)
    out = bytearray((dev_info,))
    for _ in range(rng.randint(1, 5)):
        oid = rng.choice((0x00, 0x01, 0x02, 0x03, 0x05, 0x0C, 0x0F, 0x10, 0x12, 0x21, 0x2D, 0x3A, 0x45))
        if oid in (0x00, 0x01, 0x0F, 0x10, 0x21, 0x2D, 0x3A):
            out.extend((oid, rng.randrange(256)))
        elif oid in (0x02, 0x03, 0x0C, 0x12, 0x45):
            out.extend((oid, rng.randrange(256), rng.randrange(256)))
        else:
            out.extend((oid, rng.randrange(256), rng.randrange(256), rng.randrange(256)))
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
        if i % 5 == 0:
            payload = _build_bthome_v2_sample(rng)
        elif i % 3 == 0:
            payload = _mutate_bytes(rng, _build_bthome_v2_sample(rng))
        else:
            payload = _rand_bytes(rng, 48)
        mac = rng.choice(macs)
        bk = None if i % 3 else _rand_bytes(rng, rng.choice((0, 12, 16, 20)))
        try:
            ver, clean_mac, enc, trig, _pkt_id, _cnt, meas = fn(uuid16, payload, mac, bk)
        except ValueError:
            continue
        assert ver in (1, 2)
        assert isinstance(clean_mac, str)
        assert isinstance(enc, bool) and isinstance(trig, bool)
        assert isinstance(meas, list)


def test_fuzz_bthome_v2_pure_python() -> None:
    from unihome.ble import bthome as bh

    rng = _rng(0x2002)
    orig_native = bh._NATIVE_BTHOME_PARSE
    bh._NATIVE_BTHOME_PARSE = None
    try:
        for i in range(ITERS):
            uuid16 = 0xFCD2 if i % 4 else rng.choice((0xFCD2, 0x181C, 0x181E, 0x1234))
            if i % 5 == 0:
                payload = _build_bthome_v2_sample(rng)
            elif i % 3 == 0:
                payload = _mutate_bytes(rng, _build_bthome_v2_sample(rng))
            else:
                payload = _rand_bytes(rng, 48)
            mac = rng.choice(("", "A4:C1:38:11:22:33", "ZZ:ZZ"))
            bk = None if i % 4 else _rand_bytes(rng, rng.choice((0, 12, 16)))
            try:
                frame = bh.parse_bthome(uuid16, payload, mac=mac, bindkey=bk)
            except bh.BTHomeError:
                continue
            assert frame.version in (1, 2)
            assert isinstance(frame.measurements, tuple)
    finally:
        bh._NATIVE_BTHOME_PARSE = orig_native


# ---- 3. Media / RTSP / WebRTC -----------------------------------------------


def test_fuzz_scrub_media_url() -> None:
    nc = _native_core()
    scrub = nc.scrub_media_url
    rng = _rng(0x3001)
    secret = "S3CR3T_PW_98765"

    schemes = ("rtsp", "rtsps", "http", "https", "rtmp", "srt", "ffmpeg")
    qkeys = ("token", "password", "pwd", "auth", "key", "sig", "signature", "apikey", "pass")
    for i in range(ITERS):
        scheme = rng.choice(schemes)
        if i % 3 == 0:
            url = f"{scheme}://admin:{secret}@192.168.1.{(i % 250) + 1}:554/stream{i}?ch=1"
            out = scrub(url)
            assert isinstance(out, str)
            assert secret not in out
        elif i % 3 == 1:
            qk = rng.choice(qkeys)
            url = f"{scheme}://cam.local/live?{qk}={secret}&foo=bar"
            out = scrub(url)
            assert isinstance(out, str)
            assert secret not in out
        else:
            raw = _rand_text(rng, 96, allow_bad=True)
            if rng.random() < 0.4:
                raw = f"{scheme}://{raw}"
            out = scrub(raw)
            assert isinstance(out, str)


def test_fuzz_rtsp_parse_response() -> None:
    nc = _native_core()
    parse_resp = nc.rtsp_parse_response
    rng = _rng(0x3002)

    for i in range(ITERS):
        if i % 4 == 0:
            code = rng.choice((100, 200, 301, 401, 404, 500, 999))
            sep = b"\r\n" if i % 8 == 0 else b"\n"
            hdrs = sep.join(
                f"{_rand_text(rng, 10)}: {_rand_text(rng, 18)}".encode("utf-8", "ignore")
                for _ in range(rng.randint(0, 6))
            )
            body = _rand_text(rng, 40, allow_bad=True).encode("utf-8", "ignore")
            raw = f"RTSP/1.0 {code} OK".encode() + sep + hdrs + sep + sep + body
        elif i % 2 == 0:
            raw = _mutate_bytes(rng, b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\nWWW-Authenticate: Digest realm=\"cam\", nonce=\"abc\"\r\n\r\n")
        else:
            raw = _rand_bytes(rng, 160)
        buf: Any = raw if i % 3 == 0 else (bytearray(raw) if i % 3 == 1 else memoryview(raw))
        res = parse_resp(buf)
        assert isinstance(res, dict)
        assert isinstance(res["status_code"], int)
        assert isinstance(res["headers"], list)
        assert isinstance(res["body"], str)
        for item in res["headers"]:
            assert isinstance(item, tuple) and len(item) == 2


def test_fuzz_rtsp_build_auth_header() -> None:
    nc = _native_core()
    build_auth = nc.rtsp_build_auth_header
    rng = _rng(0x3003)

    for i in range(ITERS):
        method = rng.choice(("OPTIONS", "DESCRIBE", "SETUP", "PLAY", "GET_PARAMETER", _rand_text(rng, 8)))
        uri = f"rtsp://192.168.1.10/live/{i}" if i % 2 else _rand_text(rng, 40, allow_bad=True)
        user = _rand_text(rng, 12, allow_bad=True)
        pw = _rand_text(rng, 16, allow_bad=True)
        nc_val = None if i % 3 == 0 else rng.choice(("00000001", "", _rand_text(rng, 10)))
        cnonce = None if i % 3 == 0 else rng.choice(("unihome01", "", _rand_text(rng, 12)))
        if i % 4 == 0:
            algo = rng.choice(("MD5", "MD5-SESS", "SHA-256"))
            qop = ', qop="auth"' if i % 8 == 0 else ""
            chal = f'Digest realm="cam", nonce="{rng.getrandbits(64):016x}", algorithm={algo}{qop}'
            hdr = build_auth(method, uri, user, pw, chal, nc_val, cnonce)
            assert isinstance(hdr, str) and hdr.startswith("Digest ")
        else:
            chal = _rand_text(rng, 80, allow_bad=True)
            if rng.random() < 0.3:
                chal = rng.choice(("Basic realm=\"x\"", "Digest ", "Bearer ")) + chal
            hdr = build_auth(method, uri, user, pw, chal, nc_val, cnonce)
            assert hdr is None or isinstance(hdr, str)


def test_fuzz_webrtc_analyze_sdp() -> None:
    nc = _native_core()
    analyze = nc.webrtc_analyze_sdp
    rng = _rng(0x3004)
    codec_pool = ("H264", "H265", "HEVC", "VP8", "VP9", "AV1", "PCMA", "PCMU", "OPUS", "AAC")

    for i in range(ITERS):
        if i % 3 == 0:
            lines = ["v=0", "o=- 0 0 IN IP4 127.0.0.1", "s=-"]
            if rng.random() < 0.8:
                lines.append("m=video 9 UDP/TLS/RTP/SAVPF 96 97")
                lines.append(f"a=rtpmap:96 {rng.choice(('H264/90000', 'H265/90000', 'VP8/90000'))}")
            if rng.random() < 0.8:
                lines.append("m=audio 9 UDP/TLS/RTP/SAVPF 0 8 111")
                lines.append(f"a=rtpmap:111 {rng.choice(('opus/48000/2', 'PCMA/8000', 'PCMU/8000'))}")
            sdp = ("\r\n" if i % 6 == 0 else "\n").join(lines)
        else:
            sdp = _rand_text(rng, 140, allow_bad=True)
        sc = None if i % 4 == 0 else [rng.choice(codec_pool) for _ in range(rng.randint(0, 4))]
        src_count = rng.choice((0, 1, 2, 10))
        res = analyze(sdp, sc, src_count)
        assert isinstance(res, dict)
        for k in ("wants_video", "wants_audio", "need_h264_fallback", "need_opus_fallback"):
            assert isinstance(res[k], bool)
        assert isinstance(res["codecs"], list)


def test_fuzz_webrtc_filter_sort_candidates() -> None:
    nc = _native_core()
    fn = nc.webrtc_filter_sort_candidates
    rng = _rng(0x3005)
    ips = (
        "192.168.1.10", "192.168.1.20", "10.0.0.5", "172.16.0.9",
        "127.0.0.1", "0.0.0.0", "169.254.1.2", "::1", "fe80::1",
        "203.0.113.5", "abc.local", "not-an-ip", "999.999.999.999",
    )

    for i in range(ITERS):
        cands = []
        for idx in range(rng.randint(0, 8)):
            if rng.random() < 0.7:
                ip = rng.choice(ips)
                typ = rng.choice(("host", "srflx", "relay"))
                proto = rng.choice(("udp", "tcp"))
                cands.append(f"candidate:{idx} 1 {proto} {rng.randint(1, 2000000)} {ip} {rng.randint(1, 65535)} typ {typ}")
            else:
                cands.append(_rand_text(rng, 64, allow_bad=True))
        pref = None if i % 2 == 0 else rng.choice(ips)
        extra = [rng.choice(ips) for _ in range(rng.randint(0, 3))]
        out = fn(cands, pref, extra)
        assert isinstance(out, list)
        cand_set = set(cands)
        for item in out:
            assert isinstance(item, str) and item in cand_set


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
    for field_num in range(1, 17):
        if rng.random() < 0.45:
            continue
        if field_num in (1, 7, 16):
            out.extend(_pb_varint((field_num << 3) | 0))
            out.extend(_pb_varint(rng.choice((0, 1, 127, 0xFFFFFFFF))))
        elif field_num in (10, 11, 14, 15):
            out.extend(_pb_varint((field_num << 3) | 0))
            out.extend(_pb_varint(rng.randint(0, 0xFFFF)))
        else:
            s = _rand_text(rng, 16, allow_bad=True).encode("utf-8", "ignore")
            out.extend(_pb_varint((field_num << 3) | 2))
            out.extend(_pb_varint(len(s)))
            out.extend(s)
    return bytes(out)


def test_fuzz_esphome_decode_device_info() -> None:
    nc = _native_core()
    decode = nc.esphome_decode_device_info
    rng = _rng(0x4001)
    versions = ((1, 0), (1, 8), (1, 9), (1, 10), (1, 13), (0, 0), (99, 99))

    for i in range(ITERS):
        maj, minor = rng.choice(versions)
        if i % 4 == 0:
            payload = _build_esphome_devinfo_pb(rng)
        elif i % 2 == 0:
            payload = _mutate_bytes(rng, _build_esphome_devinfo_pb(rng))
        else:
            payload = _rand_bytes(rng, 128)
        try:
            info = decode(payload, maj, minor)
        except ValueError:
            continue
        assert isinstance(info, dict)
        assert "uses_password" in info and "bluetooth_proxy_feature_flags_compat" in info


# ---- 5. BleMeshEngine & MeshRuntimeCore set_tracked_macs --------------------


def _exercise_tracked_macs(engine: Any, rng: random.Random, *, tracks_zero: bool) -> None:
    # Non-iterable traps.
    for non_iter in (42, True, False, None, 3.14):
        with pytest.raises(TypeError):
            engine.set_tracked_macs(non_iter)

    for i in range(ITERS):
        if i % 5 == 0:
            # Valid list / tuple / set / generator.
            macs = [0 if (rng.random() < 0.1) else rng.randint(1, 0xFFFFFFFFFFFF) for _ in range(rng.randint(0, 8))]
            kind = i % 4
            arg: Any = macs if kind == 0 else (tuple(macs) if kind == 1 else (set(macs) if kind == 2 else (m for m in macs)))
            engine.set_tracked_macs(arg)
            expected = set(macs) if tracks_zero else {m for m in macs if m != 0}
            assert engine.tracked_macs_len() == len(expected)
        elif i % 5 == 1:
            # PyBool trap mid-list must raise TypeError and preserve prior tracked set.
            sentinel = [0xA4C138000001, 0xA4C138000002]
            engine.set_tracked_macs(sentinel)
            bad = [0xA4C138000003, rng.choice((True, False))]
            if rng.random() < 0.5:
                bad.reverse()
            with pytest.raises(TypeError):
                engine.set_tracked_macs(bad)
            assert engine.tracked_macs_len() == 2
        elif i % 5 == 2:
            # Negative / u64 overflow traps.
            bad_int = rng.choice((-1, I64_MIN, U64_MAX + 1, 1 << 128))
            with pytest.raises((OverflowError, ValueError)):
                engine.set_tracked_macs([0x112233445566, bad_int])
        elif i % 5 == 3:
            # Non-int element traps.
            bad_el = rng.choice(("a4:c1:38:00:00:01", 1.5, None, b"\x01\x02", [1], {}))
            with pytest.raises(TypeError):
                engine.set_tracked_macs([bad_el])
        else:
            # Upper u64 boundary values.
            edge = rng.choice((0, 1, 0xFFFFFFFFFFFF, I64_MAX, U64_MAX))
            engine.set_tracked_macs([edge])
            expected_len = 1 if (tracks_zero or edge != 0) else 0
            assert engine.tracked_macs_len() == expected_len


def test_fuzz_ble_mesh_engine_set_tracked_macs() -> None:
    nc = _native_core()
    eng = nc.BleMeshEngine(256)
    _exercise_tracked_macs(eng, _rng(0x5001), tracks_zero=False)


def test_fuzz_mesh_runtime_core_set_tracked_macs() -> None:
    nc = _native_core()
    cls = getattr(nc, "MeshRuntimeCore", None)
    if cls is None:
        pytest.skip("MeshRuntimeCore not compiled in this build")
    eng = cls(256)
    _exercise_tracked_macs(eng, _rng(0x5002), tracks_zero=True)


# ---- 6. SpatialEngine -------------------------------------------------------


def test_fuzz_spatial_engine() -> None:
    nc = _native_core()
    cls = getattr(nc, "SpatialEngine", None)
    if cls is None:
        pytest.skip("SpatialEngine not compiled in this build")
    eng = cls()
    rng = _rng(0x6001)

    zone_types = (
        "include_zones", "exclude_zones", "entrance_zones", "stationary_zones",
        "room_zones", "device_pins", "monitor_zones", "hw_detect_zones",
        "hw_block_zones", "hw_stay_zones", "unknown_zone_type", "",
    )
    finite_extremes = (0.0, -0.0, 1e-300, -1e-300, 1e12, -1e12, 1e100, -1e100, 1e308, -1e308)

    for i in range(ITERS):
        radar = f"r_{i % 4}"
        # set_radar_online: non-finite now_ts must raise ValueError; finite extremes succeed.
        if i % 3 == 0:
            with pytest.raises(ValueError):
                eng.set_radar_online(radar, i % 2 == 0, rng.choice(_NON_FINITE_FLOATS))
        else:
            ts = rng.choice(finite_extremes) if i % 6 == 1 else rng.uniform(-1e6, 1e9)
            eng.set_radar_online(radar, i % 2 == 0, ts)

        # ingest_points with extreme/non-finite coords.
        if i % 4 == 0:
            pts = [
                (
                    rng.randint(0, 255),
                    rng.choice((*_EDGE_FLOATS, 1e9, -1e9)),
                    rng.choice((*_EDGE_FLOATS, 1e9, -1e9)),
                    rng.choice((*_EDGE_FLOATS, 0.0)),
                    rng.choice((*_EDGE_FLOATS, 0.0)),
                    rng.choice((False, True)),
                )
                for _ in range(rng.randint(0, 4))
            ]
            eng.ingest_points(radar, pts, rng.uniform(0.0, 1e9))
        elif i % 4 == 1:
            with pytest.raises(ValueError):
                eng.ingest_points(radar, [], rng.choice(_NON_FINITE_FLOATS))

        # Malformed snapshot / RMM JSON strings.
        if i % 2 == 0:
            bad_json = rng.choice((
                "", "{", "[]", "null", "123", "{\"maps\": \"oops\"}",
                "{\"maps\": {\"m\": {\"zones\": {\"include_zones\": [{\"points\": [[1e999, 0]]}]}}}}",
                "{" * 40 + "}" * 40,
                json.dumps({"maps": {f"m{i}": {"meta": {"scale": rng.choice((0, -1, 1e100))}}}}),
                _rand_text(rng, 80, allow_bad=True),
            ))
            for fn in (eng.load_snapshot_json, eng.import_rmm_json):
                try:
                    fn(bad_json)
                except ValueError:
                    pass

        # Malformed zone objects via update_zones.
        ztype = rng.choice(zone_types)
        rname = radar if (i % 5 == 0) else None
        zobj: Any = rng.choice((
            None,
            123,
            "not-a-list",
            {"points": [[float("nan"), 0.0]]},
            [{"id": i, "points": [[1e308, -1e308], [0, 0]]}],
            [{"id": "z", "polygon": "bad"}],
            [[]],
            [{"x": rng.choice(_EDGE_FLOATS), "y": rng.choice(_EDGE_FLOATS)}],
        ))
        try:
            eng.update_zones("map0", ztype, zobj, rname)
        except (ValueError, TypeError):
            pass

    with pytest.raises(ValueError):
        eng.tick(float("nan"))
    with pytest.raises(ValueError):
        eng.tick(float("inf"))


# ---- 7. Pure-Python Hue redactor & HTTP API parser helpers -------------------


def test_fuzz_hue_redact_secret() -> None:
    hue_client = pytest.importorskip("unihome.platforms.hue.client")
    redact = hue_client._redact_hue_secret
    rng = _rng(0x7001)

    for i in range(ITERS):
        if i % 3 == 0:
            key = _rand_text(rng, 24, allow_bad=True)
            key_q = quote(key, safe="")
            text = f"PUT https://bridge/api/{key_q}/lights/1/state failed for key={key}"
            out = redact(text, key)
            assert isinstance(out, str)
            assert f"/api/{key_q}/" not in out or key_q == "<redacted>"
            if key and key not in "<redacted>" and key_q not in "<redacted>":
                assert key not in out
                assert key_q not in out
        elif i % 3 == 1:
            seg = "".join(rng.choice("abcdef0123456789-_.*+[]()") for _ in range(rng.randint(1, 32)))
            out = redact(f"GET /api/{seg}/config and /api/{seg}/lights/2", "")
            assert isinstance(out, str)
            assert "/api/<redacted>/" in out
            if seg not in "<redacted>":
                assert f"/api/{seg}/" not in out
        else:
            out = redact(_rand_text(rng, 80, allow_bad=True), _rand_text(rng, 16, allow_bad=True))
            assert isinstance(out, str)


def test_fuzz_http_api_parser_helpers() -> None:
    http_api = pytest.importorskip("unihome.daemon.http_api")
    ApiError = http_api.ApiError
    rng = _rng(0x7002)

    # Known boundary truths for loopback checks.
    assert http_api.is_loopback("localhost") is True
    assert http_api.is_loopback("127.0.0.1") is True
    assert http_api.is_loopback("::1") is True
    assert http_api.is_loopback("[::1]") is True
    assert http_api.is_loopback("") is False
    assert http_api.is_loopback(None) is False
    assert http_api.is_loopback("0.0.0.0") is False
    assert http_api.is_loopback("192.168.1.1") is False

    for i in range(ITERS):
        # _int: bool / negative / overflow / non-int traps.
        if i % 3 == 0:
            v = rng.randint(0, 0xFFFFFF)
            assert http_api._int(v, "siid") == v
        else:
            bad_v: Any = rng.choice((True, False, -1, 0x1000000, 1.5, "1", None, [], {}))
            with pytest.raises(ApiError) as ei:
                http_api._int(bad_v, "siid")
            assert ei.value.status == 400

        # _did: bool / empty / >128 / bad types.
        if i % 3 == 0:
            d = _rand_text(rng, 64) or "1"
            assert http_api._did(d) == d
        else:
            bad_d: Any = rng.choice((True, False, "", "x" * 129, 1.5, None, [], {}))
            with pytest.raises(ApiError) as ei:
                http_api._did(bad_d)
            assert ei.value.status == 400

        # parse_key.
        if i % 4 == 0:
            did = f"dev_{i}"
            siid = rng.randint(0, 0xFFFFFF)
            piid = rng.randint(0, 0xFFFFFF)
            pk = http_api.parse_key(f"{did}:{siid}:{piid}")
            assert (pk.did, pk.siid, pk.piid) == (did, siid, piid)
        else:
            raw_k = rng.choice((
                "", "a:b:c", ":1:2", "d:-1:2", "d:1:16777216", "d:1:2:3",
                f"d:{'9' * 5000}:1", _rand_text(rng, 60, allow_bad=True),
            ))
            try:
                pk = http_api.parse_key(raw_k)
                assert 1 <= len(pk.did) <= 128
                assert 0 <= pk.siid <= 0xFFFFFF and 0 <= pk.piid <= 0xFFFFFF
            except ApiError as err:
                assert err.status == 400

        # is_loopback & _is_loopback_host_header never raise.
        host = rng.choice((
            None, "", "localhost", "127.0.0.1", "127.0.0.1:8080", "[::1]:8080",
            "[::1", "127.0.0.1:abc", "evil.com", "10.0.0.1:80",
            _rand_text(rng, 48, allow_bad=True),
        ))
        assert isinstance(http_api.is_loopback(host), bool)
        if host is not None:
            assert isinstance(http_api._is_loopback_host_header(host), bool)

        # _is_allowed_origin: urlsplit may raise ValueError on malformed IPv6 brackets.
        origin = rng.choice((
            "http://127.0.0.1:8123", "https://localhost", "http://[::1]:8080",
            "http://evil.example", "javascript://localhost", "http://[::1",
            _rand_text(rng, 64, allow_bad=True),
        ))
        try:
            assert isinstance(http_api._is_allowed_origin(origin), bool)
        except ValueError:
            pass
