"""Fuzz/property tests for the miio LAN wire format (frames, JSON replies, push)."""
from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from unihome.core.types import TransportKind
from unihome.net.jsonwire import loads_object
from unihome.transports.miio_lan import protocol as P
from unihome.transports.miio_lan import push as PU

from .strategies import HOSTILE_JSON, json_values, mutate

FAKE_TOKEN = "00112233445566778899aabbccddeeff"
CODEC = P.Codec(FAKE_TOKEN)
SEED = CODEC.pack(0x01020304, 77, b'{"id":1,"result":["on"]}')

dids = st.integers(0, 0xFFFFFFFF)
stamps = st.integers(0, 0xFFFFFFFF)


@given(dids, stamps, st.binary(max_size=600))
def test_pack_unpack_round_trip(did, stamp, plain):
    frame = CODEC.pack(did, stamp, plain)
    assert len(frame) == int.from_bytes(frame[2:4], "big")
    assert (frame[0:2], (len(frame) - P.HEADER_LEN) % 16) == (P.MAGIC, 0)
    assert CODEC.unpack(frame) == (did, stamp, plain)


@given(st.one_of(mutate(SEED), st.binary(max_size=200)))
def test_unpack_raises_only_frame_error(data):
    try:
        did, stamp, plain = CODEC.unpack(data)
    except P.FrameError:
        return
    assert data == SEED or CODEC.pack(did, stamp, plain) == data


@given(st.binary(max_size=64))
def test_decrypt_raises_only_frame_error(data):
    try:
        CODEC.decrypt(data)
    except P.FrameError:
        pass


@given(st.one_of(mutate(P.build_hello_reply(5, 6)), st.binary(max_size=40)))
def test_hello_parsers_never_raise(data):
    r = P.parse_hello_reply(data)
    assert r is None or (0 <= r.did <= 0xFFFFFFFFFFFFFFFF and 0 <= r.stamp <= 0xFFFFFFFF)
    assert isinstance(P.is_hello_probe(data), bool)
    assert isinstance(PU.is_probe(data), bool)
    st_ = PU.parse_sub_status(data)
    assert st_ is None or len(data) == PU.PROBE_LEN


@given(dids, stamps)
def test_hello_reply_round_trip(did, stamp):
    r = P.parse_hello_reply(P.build_hello_reply(did, stamp))
    assert (r.did, r.stamp, r.token_present) == (did, stamp, False)


@given(dids, stamps, st.integers(0, 0xFFFFFFFF), st.integers(0, 255), st.booleans())
def test_sub_status_round_trip(did, stamp, ts, state, wildcard):
    sub = PU.SubStatus(update_ts=ts, state=state, wildcard=wildcard)
    data = PU.build_probe_reply(did, stamp, sub)
    assert PU.parse_sub_status(data) == sub
    assert P.parse_hello_reply(data).did == did


@given(st.integers(0, (1 << 64) - 1))
def test_probe_is_probe(sub):
    assert PU.is_probe(PU.build_probe(sub))


@given(st.one_of(st.binary(max_size=200), json_values.map(lambda v: json.dumps(v).encode())))
def test_decode_json_raises_only_frame_error(data):
    try:
        obj = P.decode_json(data)
    except P.FrameError:
        return
    assert isinstance(obj, dict)


@pytest.mark.parametrize("doc", HOSTILE_JSON)
def test_decode_json_hostile(doc):
    # regression: deeply nested JSON raised RecursionError past FrameError
    try:
        P.decode_json(doc)
    except P.FrameError:
        pass


@pytest.mark.parametrize("doc", HOSTILE_JSON)
def test_loads_object_hostile(doc):
    # regression: deeply nested JSON raised RecursionError instead of the default
    for payload in (doc, doc.decode("latin-1"), bytearray(doc)):
        out = loads_object(payload, "dflt")
        assert out == "dflt" or isinstance(out, dict)


@given(st.integers(0, 1 << 31), st.text(max_size=20), json_values)
def test_request_round_trip(mid, method, params):
    obj = P.decode_json(P.encode_request(mid, method, params))
    assert (obj["id"], obj["method"]) == (mid, method)


uplink_items = st.dictionaries(
    st.sampled_from(["did", "siid", "piid", "eiid", "value", "arguments"]), json_values, max_size=6)


@given(st.sampled_from([PU.M_PROPS, PU.M_EVENT, "event_occurred", "x"]),
       st.one_of(json_values, st.lists(uplink_items, max_size=4), uplink_items))
def test_parse_uplink_never_raises(method, params):
    # regression: siid/piid = Infinity raised OverflowError from int()
    props, events = PU.parse_uplink("1", {"method": method, "params": params}, TransportKind.MIIO_LAN)
    for p in props:
        assert isinstance(p.key.siid, int) and isinstance(p.key.piid, int)
    for e in events:
        assert isinstance(e.args, list)


def test_parse_uplink_infinite_ids_are_skipped():
    msg = json.loads('{"method":"properties_changed","params":[{"siid":Infinity,"piid":1,"value":1},'
                     '{"siid":2,"piid":3,"value":true}]}')
    props, _ = PU.parse_uplink("1", msg, TransportKind.MIIO_LAN)
    assert [(p.key.siid, p.key.piid) for p in props] == [(2, 3)]
    ev = json.loads('{"method":"event_occured","params":{"siid":-Infinity,"eiid":1}}')
    assert PU.parse_uplink("1", ev, TransportKind.MIIO_LAN) == ([], [])


def test_codec_repr_has_no_token():
    assert FAKE_TOKEN not in repr(CODEC) and "redacted" in repr(CODEC)
