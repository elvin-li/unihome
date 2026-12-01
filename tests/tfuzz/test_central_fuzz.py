"""Fuzz/property tests for the central hub: MIPS TLV frames, the JSON inside them
(replies, devListChange, notify, device lists, result codes) and mDNS / TXT parsing."""
from __future__ import annotations

import base64
import json
import struct

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.central.dnsbuild import name as dns_name
from tests.central.dnsbuild import profile as dns_profile
from tests.central.dnsbuild import response as dns_response
from tests.central.dnsbuild import rr as dns_rr
from unihome.core.types import DeviceInfo
from unihome.transports.central_mips import mdns as D
from unihome.transports.central_mips import protocol as P
from unihome.transports.central_mips import transport as T

from .strategies import HOSTILE_JSON, json_values, mutate

CID = "123456789012"
texts = st.text(max_size=40)


# ---- MIPS frames ----------------------------------------------------------------

@given(st.integers(0, P.U32_MAX), texts, st.one_of(st.none(), texts), st.one_of(st.none(), texts))
def test_frame_round_trip(mid, payload, sender, ret):
    fr = P.unpack_frame(P.pack_frame(mid, payload, sender=sender, ret_topic=ret))
    # strings travel NUL terminated, so trailing NULs in the text are not preserved
    assert (fr.mid, fr.payload) == (mid, payload.rstrip("\x00"))
    assert fr.sender == (sender.rstrip("\x00") if sender else None)
    assert fr.ret_topic == (ret.rstrip("\x00") if ret else None)


@given(st.integers(-(1 << 40), 1 << 40))
def test_pack_frame_rejects_out_of_range_ids(mid):
    if 0 <= mid <= P.U32_MAX:
        assert P.unpack_frame(P.pack_frame(mid, "{}")).mid == mid
    else:
        with pytest.raises(ValueError):
            P.pack_frame(mid, "{}")


SEED = P.encode_request(7, CID, {"did": "1", "siid": 2, "piid": 1})


@given(st.one_of(mutate(SEED), st.binary(max_size=80)))
def test_unpack_frame_never_raises(raw):
    fr = P.unpack_frame(raw)
    assert fr is None or (fr.mid >= 0 and (fr.payload is None or isinstance(fr.payload, str)))


json_docs = st.one_of(json_values.map(json.dumps), st.sampled_from([d.decode("latin-1") for d in HOSTILE_JSON]),
                      texts)


@given(json_docs)
def test_decode_reply_never_raises(text):
    mid, obj = P.decode_reply(P.pack_frame(3, text))
    assert mid == 3
    P.result_code(obj)


@pytest.mark.parametrize("doc", HOSTILE_JSON)
def test_hostile_json_in_frames(doc):
    # regression: deeply nested JSON raised RecursionError out of decode_reply/parse_devlist_change
    raw = P.pack_frame(1, doc.decode("latin-1"))
    mid, obj = P.decode_reply(raw)
    assert mid == 1
    if doc.startswith((b"[", b"{")) and len(doc) > 10_000:   # nested past the recursion limit
        assert obj == {"error": {"code": -1, "message": "reply is not JSON"}}
    out = P.parse_devlist_change(raw)
    assert out is None or isinstance(out, list)
    P.parse_notify(CID, f"{CID}/{P.NOTIFY}/1/property/2.1", raw)


devlist_change = st.one_of(json_values, st.fixed_dictionaries({"devList": json_values}))


@given(devlist_change)
def test_parse_devlist_change_never_raises(obj):
    out = P.parse_devlist_change(P.pack_frame(1, json.dumps(obj)))
    assert out is None or (out and all(isinstance(d, str) for d in out))


notify_bodies = st.fixed_dictionaries({}, optional={
    "did": json_values, "siid": st.one_of(st.integers(0, 9), json_values),
    "piid": st.one_of(st.integers(0, 9), json_values), "eiid": st.one_of(st.integers(0, 9), json_values),
    "value": json_values, "arguments": json_values})
topics = st.one_of(
    st.tuples(st.sampled_from(["1", "blt.1", ""]), st.sampled_from(["property", "event", "x"]),
              st.sampled_from(["2.1", "2", "a.b", "2.1.3", "-1.5", "1_0.2"])
              ).map(lambda t: f"{CID}/{P.NOTIFY}/{t[0]}/{t[1]}/{t[2]}"),
    texts)


@given(topics, st.one_of(notify_bodies.map(json.dumps), json_docs))
def test_parse_notify_never_raises(topic, body):
    n = P.parse_notify(CID, topic, P.pack_frame(1, body))
    if n is not None:
        assert isinstance(n.siid, int) and isinstance(n.iid, int) and isinstance(n.did, str)
        assert n.kind in ("property", "event")
        assert "value" in n.body if n.kind == "property" else isinstance(n.body["arguments"], list)


def test_notify_infinite_ids_are_dropped():
    # regression: siid/piid = Infinity raised OverflowError from int()
    topic = f"{CID}/{P.NOTIFY}/1/property/2.1"
    for body in ('{"siid":Infinity,"piid":1,"value":1}', '{"siid":2,"piid":-Infinity,"value":1}',
                 '{"siid":NaN,"piid":1,"value":1}'):
        assert P.parse_notify(CID, topic, P.pack_frame(1, body)) is None
    assert P.parse_notify(CID, topic, P.pack_frame(1, '{"value":1}')).siid == 2


dev_entries = st.fixed_dictionaries({}, optional={
    k: st.one_of(st.text(max_size=6), json_values)
    for k in ("did", "name", "urn", "model", "online", "parent_did", "protocol", "specV2Access",
              "pushAvailable", "fw_version")})


@given(st.one_of(json_values, st.fixed_dictionaries({"devList": st.one_of(
    st.lists(dev_entries, max_size=4), st.dictionaries(st.text(max_size=4), dev_entries, max_size=4), json_values)})))
def test_parse_devlist_never_raises(result):
    for d in T._parse_devlist(result):
        assert isinstance(d, DeviceInfo) and d.did and d.online in (True, False, None)


@given(json_values, st.text(max_size=4))
def test_result_and_set_codes_never_raise(obj, did):
    assert isinstance(P.result_code(obj), int)
    assert isinstance(T._set_code(obj, did), int)


# ---- mDNS / TXT ---------------------------------------------------------------

@given(st.lists(st.binary(max_size=30), max_size=6))
def test_parse_txt_never_raises(pieces):
    rdata = b"".join(bytes([len(p)]) + p for p in pieces)
    out = D.parse_txt(rdata)
    assert all(k == k.lower() for k in out)
    assert len(out) <= len(pieces)


@given(st.dictionaries(st.text("abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=8),
                       st.text("abcdefghijklmnopqrstuvwxyz0123456789+/=", max_size=40), min_size=1, max_size=5))
def test_txt_round_trip(txt):
    rdata = b"".join(bytes([len(s)]) + s for s in (f"{k}={v}".encode() for k, v in txt.items()))
    assert D.parse_txt(rdata) == txt


@given(st.text(max_size=40))
def test_parse_txt_truncated(raw):
    # a length byte that runs past the end gives the remainder, never an error
    D.parse_txt(bytes([200]) + raw.encode())


@given(st.integers(0, 255), st.integers(0, (1 << 64) - 1), st.binary(min_size=8, max_size=8),
       st.integers(0, (1 << 24) - 1), st.integers(0, 15), st.booleans())
def test_profile_round_trip(flags, did, mid, prio, role, mqtt):
    p = D.decode_profile(dns_profile(flags, did, mid, prio, hub_role=role, mqtt=mqtt))
    assert (p.flags, p.did, p.mid, p.priority, p.role, p.suite_mqtt) == (flags, str(did), mid, prio, role, mqtt)
    assert p.group_id == mid[::-1].hex() and p.usable == (role == 1 and mqtt)


@given(st.one_of(st.text(max_size=40), st.binary(max_size=40).map(lambda b: base64.b64encode(b).decode())))
def test_decode_profile_never_raises(value):
    p = D.decode_profile(value)
    assert p is None or len(base64.b64decode(value)) >= 23


PKT = dns_response("hub1", "xq-hb.local", "127.0.0.9", 8883, {"profile": dns_profile(0x14, 42)})


@given(st.one_of(mutate(PKT), st.binary(max_size=120)))
def test_parse_message_raises_only_dns_error(buf):
    try:
        recs = D.parse_message(buf)
    except D.DnsError:
        return
    for r in recs:
        if r.rtype == D.T_SRV:
            assert isinstance(r.data, tuple) and isinstance(r.data[3], str)
        elif r.rtype in (D.T_A, D.T_AAAA, D.T_PTR):
            assert isinstance(r.data, str)
        elif r.rtype == D.T_TXT:
            assert isinstance(r.data, dict)


@given(st.lists(st.one_of(mutate(PKT), st.binary(max_size=120)), max_size=4),
       st.one_of(st.none(), st.binary(min_size=8, max_size=8)), st.sampled_from([None, "", "0101010101010101"]))
def test_merge_and_pick_never_raise(pkts, uid_mid, gid):
    services = D.merge_packets(pkts + [PKT])
    for s in services:
        assert isinstance(s.host, str) and isinstance(s.port, int)
        assert all(isinstance(a, str) and not a.startswith("b'") for a in s.addresses)
    hub = D.pick_hub(services, uid_mid=uid_mid, group_id=gid)
    assert hub is None or hub.address


def _pkt(*recs: bytes) -> bytes:
    return struct.pack(">6H", 0, 0x8400, 0, len(recs), 0, 0) + b"".join(recs)


@pytest.mark.parametrize("srv_rdata", [b"\x00\x00\x22", b"\x00\x00\x00\x00\x22\xb3"])
def test_short_srv_record_is_skipped(srv_rdata):
    # regression: an SRV rdata shorter than 7 bytes was kept as raw bytes and then unpacked as
    # (prio, weight, port, host), raising ValueError/AttributeError out of merge_packets
    inst = "hub1._miot-central._tcp.local"
    pkt = _pkt(dns_rr(dns_name("_miot-central._tcp.local"), D.T_PTR, dns_name(inst)),
               dns_rr(dns_name(inst), D.T_SRV, srv_rdata))
    [s] = D.merge_packets([pkt])
    assert s.host == "" and s.port == D.DEFAULT_PORT


@pytest.mark.parametrize("rtype,rdata", [(D.T_A, b"\x7f\x00\x01"), (D.T_A, b"\x7f\x00\x00\x01\x00"),
                                         (D.T_AAAA, b"\x00" * 4)])
def test_wrong_sized_address_record_is_skipped(rtype, rdata):
    # regression: the raw bytes became an address string "b'...'" and pick_hub could choose it
    inst = "hub1._miot-central._tcp.local"
    srv = struct.pack(">HHH", 0, 0, 8883) + dns_name("xq-hb.local")
    pkt = _pkt(dns_rr(dns_name("_miot-central._tcp.local"), D.T_PTR, dns_name(inst)),
               dns_rr(dns_name(inst), D.T_SRV, srv), dns_rr(dns_name("xq-hb.local"), rtype, rdata))
    [s] = D.merge_packets([pkt])
    assert s.addresses == [] and D.pick_hub([s]) is None


def test_pointer_loop_is_a_dns_error():
    loop = struct.pack(">6H", 0, 0x8400, 0, 1, 0, 0) + b"\xc0\x0c"
    with pytest.raises(D.DnsError):
        D.parse_message(loop)
