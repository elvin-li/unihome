"""Fuzz/property tests for the xiaomihub link codec (values + frames)."""
from __future__ import annotations

import asyncio
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from unihome.transports.xiaomihub.link import codec as C

from .strategies import mutate

scalars = st.one_of(
    st.none(), st.booleans(),
    st.integers(-(1 << 63), (1 << 63) - 1),
    st.floats(allow_nan=False),
    st.text(max_size=30), st.binary(max_size=30),
)
values = st.recursive(
    scalars,
    lambda kids: st.one_of(st.lists(kids, max_size=6), st.dictionaries(st.text(max_size=8), kids, max_size=6)),
    max_leaves=30,
)
ftypes = st.sampled_from(sorted(C.FRAME_NAMES))
seqs = st.integers(0, (1 << 63) - 1)


def _depth(v, d=0):
    if isinstance(v, list):
        return max([d] + [_depth(x, d + 1) for x in v])
    if isinstance(v, dict):
        return max([d] + [_depth(x, d + 1) for x in v.values()])
    return d


@given(values)
def test_value_round_trip(v):
    assert C.decode_value(C.encode_value(v)) == v


@given(st.floats(allow_nan=True))
def test_float_round_trip_bitwise(f):
    out = C.decode_value(C.encode_value(f))
    assert (math.isnan(f) and math.isnan(out)) or out == f


@given(st.one_of(st.integers(max_value=-(1 << 63) - 1), st.integers(min_value=1 << 63)))
def test_int_out_of_range(n):
    with pytest.raises(C.CodecError):
        C.encode_value(n)


@given(st.integers(0, 1 << 64))
def test_uvarint_round_trip(n):
    enc = C.enc_uvarint(n)
    assert C.dec_uvarint(enc, 0) == (n, len(enc))


@given(st.binary(max_size=200))
def test_decode_value_only_codec_error(data):
    try:
        v = C.decode_value(data)
    except C.CodecError:
        return
    assert _depth(v) <= C.MAX_DEPTH + 1


@given(values.flatmap(lambda v: mutate(C.encode_value(v))))
def test_decode_mutated_value_only_codec_error(data):
    try:
        C.decode_value(data)
    except C.CodecError:
        pass


def test_depth_cap_both_ways():
    deep = []
    for _ in range(C.MAX_DEPTH + 2):
        deep = [deep]
    with pytest.raises(C.CodecError):
        C.encode_value(deep)
    raw = bytes([C.T_LIST, 1]) * 1000 + bytes([C.T_NONE])
    with pytest.raises(C.CodecError, match="deep"):
        C.decode_value(raw)


def test_huge_counts_rejected_without_allocation():
    for tag in (C.T_LIST, C.T_MAP, C.T_STR, C.T_BYTES):
        with pytest.raises(C.CodecError):
            C.decode_value(bytes([tag]) + C.enc_uvarint(1 << 60))


@given(ftypes, seqs, st.one_of(st.just(C._EMPTY), values))
def test_frame_round_trip(ftype, seq, body):
    frame = C.encode_frame(ftype, seq, body)
    n, pos = C.dec_uvarint(frame, 0)
    assert n == len(frame) - pos
    assert C.decode_frame_inner(frame[pos:]) == (ftype, seq, None if body is C._EMPTY else body)


@given(st.lists(st.tuples(ftypes, seqs, values), max_size=6), st.lists(st.integers(1, 40), max_size=20))
def test_stream_decoder_any_chunking(frames, cuts):
    stream = b"".join(C.encode_frame(t, s, b) for t, s, b in frames)
    dec, out, pos = C.FrameDecoder(), [], 0
    for c in cuts:
        out += dec.feed(stream[pos:pos + c])
        pos += c
    out += dec.feed(stream[pos:])
    assert out == list(frames)


@given(st.binary(max_size=120), st.integers(2, 64))
def test_stream_decoder_only_codec_error_and_cap(data, cap):
    dec = C.FrameDecoder(max_frame=cap)
    try:
        for i in range(0, len(data), 7):
            for _t, _s, _b in dec.feed(data[i:i + 7]):
                pass
    except C.CodecError:
        return
    assert len(dec._buf) <= cap + 10   # never buffers more than one frame + prefix


@given(st.binary(max_size=60), st.integers(1, 64))
def test_read_frame_only_codec_error_or_eof(data, cap):
    async def go():
        r = asyncio.StreamReader()
        r.feed_data(data)
        r.feed_eof()
        try:
            await C.read_frame(r, cap)
        except (C.CodecError, asyncio.IncompleteReadError):
            pass
    asyncio.run(go())


@given(st.integers(max_value=0) | st.integers(min_value=0x80))
def test_encode_frame_bad_type(ftype):
    with pytest.raises(C.CodecError):
        C.encode_frame(ftype)


# ---- what the transport does with decoded push frames --------------------------
wire_any = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-3, 70), st.text(max_size=6),
              st.sampled_from(["100", "lumi.1", ""]), st.binary(max_size=4)),
    lambda kids: st.one_of(st.lists(kids, max_size=7), st.dictionaries(st.text(max_size=4), kids, max_size=3)),
    max_leaves=40,
)
dev_rec = st.tuples(st.integers(0, 5), st.sampled_from(["100", "200", "x" * 80]), wire_any, wire_any, wire_any,
                    st.one_of(st.booleans(), wire_any)).map(list)


@settings(max_examples=100)
@given(st.lists(st.tuples(st.sampled_from([C.PROPS, C.EVENT, C.AVAIL, C.BRIDGE, C.DEVICES, 0x55]),
                          st.one_of(wire_any, st.lists(dev_rec, max_size=4))), max_size=8))
def test_link_transport_push_handler_never_raises(pushes):
    from unihome.core.bus import EventBus
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    bus = EventBus()
    t = LinkedXiaomiHubTransport(bus)
    t._active = "link"
    t._set_devices([[1, "100", "m", "n", "zigbee", True], [2, "200", "m", "n", "ble", False]])
    for ftype, body in pushes:
        t._on_push(ftype, body)
    for did, info in t._devs.items():
        assert isinstance(did, str) and len(did) <= 64 and len(info.model) <= 128
