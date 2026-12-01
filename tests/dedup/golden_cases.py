"""Golden cases for lane dedup: the same calls are run against the old code (lane base
a84d586) to write ``golden/*.json`` and against the current code to compare.

Only public or long-standing module names are called, so this file runs unchanged on both
trees. Regenerate (never needed unless a case is added) with::

    git worktree add --detach $KIROCREW_SCRATCH/old a84d586
    cp tests/dedup/golden_cases.py tests/dedup/test_golden.py $KIROCREW_SCRATCH/old/tests/dedup/
    cd $KIROCREW_SCRATCH/old && UNIHOME_GOLDEN_WRITE=$PWD/../golden .venv/bin/python -m pytest -q tests/dedup/test_golden.py

Everything runs on 127.0.0.1 with fake values; no real host is contacted.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import importlib
import inspect
import random
import ssl
import struct
from typing import Any

FAKE_TOKEN = "00112233445566778899aabbccddeeff"


# ------------------------------------------------------------------ normalisation
def norm(x: Any) -> Any:
    if isinstance(x, (bytes, bytearray)):
        b = bytes(x)
        return {"hex": b.hex()} if len(b) <= 512 else {"sha256": hashlib.sha256(b).hexdigest(), "len": len(b)}
    if isinstance(x, BaseException):
        return {"exc": True}
    if dataclasses.is_dataclass(x) and not isinstance(x, type):
        return {"dc": type(x).__name__, **{f.name: norm(getattr(x, f.name)) for f in dataclasses.fields(x)}}
    if isinstance(x, dict):
        return {str(k): norm(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        items = sorted(x, key=repr) if isinstance(x, (set, frozenset)) else x
        return [norm(v) for v in items]
    if isinstance(x, float):
        return round(x, 9)
    return x


CATCH = (ValueError, TypeError, struct.error, OSError, ConnectionError, asyncio.IncompleteReadError)


def exc_classes(e: BaseException, mod: Any = None) -> list[str]:
    """Which handler classes a caller could have caught it with."""
    out = [c.__name__ for c in CATCH if isinstance(e, c)]
    for name in ("MqttError", "MqttProtocolError", "FrameError"):
        cls = getattr(mod, name, None) if mod is not None else None
        if isinstance(cls, type) and isinstance(e, cls):
            out.append(name)
    return out


def call(fn, *a, mod=None, **kw) -> Any:
    try:
        r = fn(*a, **kw)
    except Exception as e:  # noqa: BLE001 - recorded, compared later
        return {"raises": exc_classes(e, mod)}
    return norm(r)


async def acall(fn, *a, mod=None, **kw) -> Any:
    try:
        r = await fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        return {"raises": exc_classes(e, mod)}
    return norm(r)


def reader(data: bytes, eof: bool = True) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    if eof:
        r.feed_eof()
    return r


def m(name: str) -> Any:
    return importlib.import_module(name)


# ------------------------------------------------------------------ codec inputs
LENGTHS = [0, 1, 127, 128, 16383, 16384, 2097151, 2097152, 268435455]
STRINGS = ["", "a", "abc/def", "é中", "x" * 65535]
TOPICS = ["a", "a/b", "c/appMsg/notify/iot/1/property/2.1", "é/中"]
FILTER_MATRIX = [("#", "x"), ("#", "a/b"), ("a/#", "a"), ("a/#", "a/b/c"), ("a/+", "a/b"),
                 ("a/+", "a/b/c"), ("a/+/c", "a/b/c"), ("a/+/c", "a/b/d"), ("a/b", "a/b"),
                 ("a/b", "a/b/c"), ("a/b/c", "a/b"), ("+", "a"), ("+/+", "a"), ("", ""),
                 ("a//b", "a//b"), ("+/b", "/b")]
RAW_PACKETS = [
    b"\x30\x00", b"\x30\x03\x00\x01a", b"\xd0\x00", b"\x20\x02\x00\x00",
    b"\x30\x80\x01" + b"\x00\x01a" + b"x" * 125,          # 2-byte length
    b"\x30\xff\xff\xff\x7f",                              # 268 MB announced, no body
    b"\x30\xff\xff\xff\xff\x01",                          # 5-byte length
    b"\x30\x05\x00\x01",                                  # truncated body
    b"", b"\x30",
    b"\x30" + bytes([0x80 | 0x00, 0x80 | 0x00, 0x10]) + b"",   # 262144 (xiaomihub cap)
    b"\x30\x81\x80\x10",                                  # 262145
    b"\x30\x80\x80\x40", b"\x30\x81\x80\x40",             # 1 MiB, 1 MiB + 1
    b"\x30\x80\x80\x80\x02", b"\x30\x81\x80\x80\x02",     # 4 MiB, 4 MiB + 1
]


def _short_bodies() -> list[bytes]:
    return [b"", b"\x00", b"\x00\x05ab", b"\x00\x01a", b"\x00\x01ab", b"\x00\x01a\x00", b"\x00\x01a\x00\x07",
            b"\x00\x01a\x00\x07pay", b"\x00\x03a/bxyz"]


async def read_all(read, mod) -> list[Any]:
    out = []
    for raw in RAW_PACKETS:
        try:
            r = await asyncio.wait_for(read(reader(raw)), 1.0)
        except Exception as e:  # noqa: BLE001
            out.append({"raises": exc_classes(e, mod)})
        else:
            out.append(norm(r))
    return out


# ------------------------------------------------------------------ cloud codec
async def cloud_codec() -> dict[str, Any]:
    c = m("unihome.transports.cloud.mqtt_client")
    res: dict[str, Any] = {}
    res["consts"] = [c.CONNECT, c.CONNACK, c.PUBLISH, c.PUBACK, c.PUBREC, c.PUBREL, c.PUBCOMP, c.SUBSCRIBE,
                     c.SUBACK, c.UNSUBSCRIBE, c.UNSUBACK, c.PINGREQ, c.PINGRESP, c.DISCONNECT, c.MAX_PACKET]
    res["reasons"] = norm(c.CONNACK_REASONS)
    res["varint"] = [call(c._varint, n, mod=c) for n in LENGTHS + [268435456, -1]]
    res["str"] = [call(c._str, s, mod=c) for s in STRINGS + [b"\x00\xff", "x" * 65536]]
    res["packet"] = [call(c.packet, t, f, b) for t, f, b in [(3, 0, b""), (3, 1, b"ab"), (8, 2, b"x" * 200), (14, 0, b"")]]
    res["connect"] = [call(c.encode_connect, *a, mod=c) for a in [
        ("cid", None, None, 60, True), ("cid", "u", None, 60, True), ("cid", "u", "p", 0, False),
        ("", "u", "p", 65535, True), ("ha.x", "user", "fake-token", 30, True), ("cid", None, "p", 60, True)]]
    pubs = [("a/b", b"x", 0, False, None, False), ("a/b", b"x", 1, True, 7, False), ("a", b"", 1, False, 65535, True),
            ("t", b"p" * 300, 0, True, None, False), ("a/b", b"x", 2, False, 9, False), ("a/b", b"x", 1, False, None, False)]
    res["publish"] = [call(c.encode_publish, *a, mod=c) for a in pubs]
    dec = []
    for a in pubs[:5]:
        pkt = c.encode_publish(*a)
        dec.append(call(c.decode_publish, pkt[0] & 0x0F, pkt[2:] if pkt[1] < 128 else pkt[3:], mod=c))
    for b in _short_bodies():
        for flags in (0, 2, 4, 1, 8):
            dec.append(call(c.decode_publish, flags, b, mod=c))
    res["decode"] = dec
    res["topic"] = [c.topic_matches(f, t) for f, t in FILTER_MATRIX]
    res["read"] = await read_all(c.read_packet, c)
    res["refused"] = [[str(c.ConnectRefused(rc)), c.ConnectRefused(rc).rc, c.ConnectRefused(rc).auth_failed]
                      for rc in (1, 2, 3, 4, 5, 6, 0x87)]
    return res


# ------------------------------------------------------------------ central codec
def _ssl_err(text: str, reason: str | None = None) -> ssl.SSLError:
    e = ssl.SSLError(1, text)
    if reason is not None:
        try:
            e.reason = reason  # type: ignore[misc]
        except AttributeError:
            pass
    return e


async def central_codec() -> dict[str, Any]:
    c = m("unihome.transports.central_mips.mqtt")
    res: dict[str, Any] = {}
    res["consts"] = [c.CONNECT, c.CONNACK, c.PUBLISH, c.PUBACK, c.PUBREC, c.PUBREL, c.PUBCOMP, c.SUBSCRIBE,
                     c.SUBACK, c.UNSUBSCRIBE, c.UNSUBACK, c.PINGREQ, c.PINGRESP, c.DISCONNECT, c.MAX_PACKET,
                     norm(c.NO_PROPS)]
    res["rl"] = [call(c.encode_remaining_length, n, mod=c) for n in LENGTHS + [268435456, -1]]
    res["varint"] = [call(c.decode_varint, b, o, mod=c) for b, o in [
        (b"\x00", 0), (b"\x7f", 0), (b"\x80\x01", 0), (b"\xff\xff\xff\x7f", 0), (b"\xff\xff\xff\xff\x01", 0),
        (b"\x80", 0), (b"", 0), (b"ab\x05", 2), (b"\x01", 1)]]
    res["skip"] = [call(c.skip_props, b, o, mod=c) for b, o in [
        (b"\x00", 0), (b"\x02ab", 0), (b"\x05ab", 0), (b"x\x01a", 1), (b"", 0)]]
    res["packet"] = [call(c.packet, h, b) for h, b in [(0x30, b""), (0x82, b"ab"), (0x30, b"x" * 130)]]
    res["connect"] = [call(c.build_connect, *a, **k, mod=c) for a, k in [
        (("cid", 60), {}), (("cid", 60), {"version": 5}), (("cid", 0, "u"), {}), (("cid", 30, "u", "p"), {"clean": False}),
        (("cid", 30, None, "p"), {}), (("c", 65535, "u", "p"), {"version": 5})]]
    pubs = [(("a/b", b"x"), {}), (("a/b", b"x", 1, 7), {}), (("a/b", b"x", 2, 9), {"version": 5}),
            (("a", b"", 0, 0, True), {}), (("a", b"p", 1, 3, True), {"version": 5}),
            (("a/+", b""), {}), (("#", b""), {}), (("", b""), {}), (("a", b"", 3), {}), (("a", b"", -1), {}),
            (("a\x00b", b"x"), {})]
    res["publish"] = [call(c.build_publish, *a, **k, mod=c) for a, k in pubs]
    res["ack"] = [call(c.build_ack, k, p) for k in (c.PUBACK, c.PUBREC, c.PUBREL, c.PUBCOMP) for p in (1, 65535)]
    res["sub"] = [call(c.build_subscribe, p, f, v, mod=c) for p, f, v in [
        (1, [("a/#", 0)], 4), (2, [("a", 1), ("b/+", 2)], 5), (3, [("", 0)], 4), (4, [], 4)]]
    res["unsub"] = [call(c.build_unsubscribe, p, f, v, mod=c) for p, f, v in [(1, ["a"], 4), (2, ["a", "b"], 5), (3, [], 4)]]
    res["ack_codes"] = [call(c.ack_codes, c.SUBACK, b, v, mod=c) for b, v in [
        (b"\x00\x01\x00", 4), (b"\x00\x01\x00\x01\x80", 4), (b"\x00\x03\x03\x1f\x00\x00\x02", 5),
        (b"\x00\x01\x00\x00", 5), (b"\x00\x01", 4), (b"\x00\x01\x09", 5)]]
    res["ack_reason"] = [c.ack_reason(b) for b in (b"\x00\x01", b"\x00\x01\x00", b"\x00\x01\x87\x00")]
    dec = []
    for a, k in pubs[:5]:
        pkt = c.build_publish(*a, **k)
        dec.append(call(c.parse_publish, pkt[0], pkt[2:], k.get("version", 4), mod=c))
    for b in _short_bodies():
        for hdr in (0x30, 0x32, 0x34, 0x31):
            for v in (4, 5):
                dec.append(call(c.parse_publish, hdr, b, v, mod=c))
    res["parse"] = dec
    res["topic"] = [c.topic_matches(f, t) for f, t in FILTER_MATRIX]
    res["read"] = await read_all(c.read_packet, c)
    errs = [_ssl_err("x", "CERTIFICATE_EXPIRED"), _ssl_err("[SSL: TLSV1_ALERT_UNKNOWN_CA] alert unknown ca"),
            _ssl_err("other"), _ssl_err("x", "WRONG_VERSION_NUMBER"), OSError("CERTIFICATE_EXPIRED"),
            _ssl_err("sslv3 alert handshake failure"), _ssl_err("x", "ACCESS_DENIED")]
    res["auth_tls"] = [c.is_auth_tls_error(e) for e in errs]
    res["err"] = [[str(c.MqttError("m")), c.MqttError("m").auth, c.MqttError("m", auth=True).auth]]
    return res


# ------------------------------------------------------------------ daemon codec
async def daemon_codec() -> dict[str, Any]:
    d = m("unihome.daemon.mqtt")
    res: dict[str, Any] = {}
    res["consts"] = [d.CONNECT, d.CONNACK, d.PUBLISH, d.PUBACK, d.SUBSCRIBE, d.SUBACK, d.UNSUBSCRIBE,
                     d.UNSUBACK, d.PINGREQ, d.PINGRESP, d.DISCONNECT, d.MAX_PACKET]
    res["len"] = [call(d.encode_len, n, mod=d) for n in LENGTHS + [268435456, -1]]
    res["str"] = [call(d.enc_str, s, mod=d) for s in STRINGS + [b"\x01", "x" * 65536]]
    res["packet"] = [call(d.packet, t, f, b) for t, f, b in [(3, 0, b""), (3, 1, b"ab"), (12, 0, b"")]]
    bodies = [d.enc_str("a/b") + b"pay", d.enc_str("a") + b"\x00\x05" + b"q", d.enc_str("t") + b"", *_short_bodies()]
    res["parse"] = [call(d.parse_publish, f, b, mod=d) for b in bodies for f in (0, 1, 2, 3, 4)]
    res["topic"] = [d.topic_matches(f, t) for f, t in FILTER_MATRIX]
    res["read"] = await read_all(d.read_packet, d)
    msg = d.Message("t", "é".encode() + b"\xff", True, 1)
    res["msg"] = [msg.text, norm(msg)]
    return res


# ------------------------------------------------------------------ xiaomihub codec
async def xhub_codec() -> dict[str, Any]:
    x = m("unihome.transports.xiaomihub.mqtt")
    res: dict[str, Any] = {}
    res["consts"] = [x.MAX_PACKET, norm(x.CONNACK_TEXT)]
    res["varlen"] = [call(x.enc_varlen, n, mod=x) for n in LENGTHS]
    res["str"] = [call(x.enc_str, s, mod=x) for s in STRINGS]
    res["connect"] = [call(x.build_connect, cid, **k, mod=x) for cid, k in [
        ("cid", {}), ("cid", {"username": "u"}), ("cid", {"username": "u", "password": "p"}),
        ("cid", {"username": "", "password": "p"}), ("cid", {"username": "u", "password": ""}),
        ("", {"keepalive": 0}), ("c", {"username": "é", "password": "ü", "keepalive": 65535})]]
    res["publish"] = [call(x.build_publish, t, p, **k, mod=x) for t, p, k in [
        ("a/b", b"x", {}), ("a", b"", {"retain": True}), ("t", b"p" * 300, {})]]
    res["sub"] = [call(x.build_subscribe, p, f, mod=x) for p, f in [(1, ["a/#"]), (65535, ["a", "b/+"]), (2, [])]]
    res["topic"] = [x.topic_matches(f, t) for f, t in FILTER_MATRIX]
    res["read"] = await read_all(x.read_packet, x)
    res["auth"] = [issubclass(x.AuthError, x.MqttError), x.MqttError("m", code=3).code]
    cl = x.MqttClient("127.0.0.1", 1, client_id="v")
    res["publish_check"] = [await acall(cl.publish, t, b"", mod=x) for t in ["", "a+", "a/#", "a\x00", "ok"]]
    return res


# ------------------------------------------------------------------ gateway codec
async def gw_codec() -> dict[str, Any]:
    g = m("unihome.transports.gateway_root.mqtt")
    res: dict[str, Any] = {}
    res["consts"] = [g.MAX_PACKET, issubclass(g.MqttProtocolError, ConnectionError)]
    res["rl"] = [call(g._encode_remaining_length, n, mod=g) for n in LENGTHS]
    res["str"] = [call(g._encode_string, s, mod=g) for s in STRINGS]

    async def read(r):
        if hasattr(g, "read_packet"):
            return await g.read_packet(r)
        c = g.AsyncMqttClient()
        c._reader = r
        return await c._read_packet()
    res["read"] = await read_all(read, g)
    res["protocol"] = isinstance(g.AsyncMqttClient(), g.MqttClient)
    return res


# ------------------------------------------------------------------ miio
def miio() -> dict[str, Any]:
    p = m("unihome.transports.miio_lan.protocol")
    pu = m("unihome.transports.miio_lan.push")
    res: dict[str, Any] = {}
    res["hello"] = norm(p.HELLO)
    res["consts"] = [norm(p.MAGIC), p.HEADER_LEN, p.PORT, norm(pu.MAGIC), pu.PROBE_LEN]
    codec = p.Codec(FAKE_TOKEN)
    frames = []
    for did, stamp, plain in [(1, 2, b"{}"), (0x12345678, 0xFFFFFFFF, b'{"id":1,"method":"get_properties","params":[]}'),
                              (2**33 + 5, 2**32 + 7, b"x" * 100), (0, 0, b"")]:
        f = codec.pack(did, stamp, plain)
        frames.append([norm(f), call(codec.unpack, f, mod=p)])
    res["frames"] = frames
    bad = [b"", b"\x21\x31", p.HELLO, b"\x21\x31\x00\x30" + b"\x00" * 44, frames[0][0] and codec.pack(1, 2, b"{}")[:-1],
           b"\x00\x00" + codec.pack(1, 2, b"{}")[2:], codec.pack(1, 2, b"{}")[:32] + b"\x00" * 16]
    res["unpack_bad"] = [call(codec.unpack, b, mod=p) for b in bad]
    replies = [p.build_hello_reply(d, s) for d, s in [(1, 2), (0xFFFFFFFF, 0), (123456, 999)]]
    res["hello_reply"] = [norm(r) for r in replies]
    res["parse_hello"] = [call(p.parse_hello_reply, b) for b in replies + [p.HELLO, b"", b"\x21\x31\x00\x40" + b"\x00" * 28,
                                                                          b"\x22\x31" + b"\x00" * 30, "str", codec.pack(5, 6, b"{}")]]
    res["is_hello"] = [p.is_hello_probe(b) for b in [p.HELLO, replies[0], b"", bytearray(p.HELLO), "x"]]
    res["token"] = [call(p.token_bytes, t) for t in [FAKE_TOKEN, " " + FAKE_TOKEN + " ", "zz", "00", bytes(16), bytes(15)]]
    res["request"] = [norm(p.encode_request(i, mth, prm)) for i, mth, prm in [
        (1, "get_properties", [{"did": "1", "siid": 2, "piid": 1}]), (2, "miIO.info", []), (3, "x", {"é": 1})]]
    res["decode_json"] = [call(p.decode_json, b, mod=p) for b in [
        b'{"id":1}', b'{"id":1}\x00\x00', b'{"a":[1,,2]}', b'{"a":[1,]}', b"[1]", b"nope", b'{"x":"\xff"}']]
    probes = [pu.build_probe(s) for s in (0, 1, 2**64 - 1, 2**64 + 3)]
    res["probe"] = [norm(b) for b in probes]
    res["is_probe"] = [pu.is_probe(b) for b in probes + [p.HELLO, b"", replies[0]]]
    subs = [None, pu.SubStatus(1700000000, 1, True), pu.SubStatus(0, 4, False)]
    pr = [pu.build_probe_reply(d, s, sub) for d, s, sub in [(1, 2, subs[0]), (7, 8, subs[1]), (2**32 + 1, 3, subs[2])]]
    res["probe_reply"] = [norm(b) for b in pr]
    res["sub_status"] = [call(pu.parse_sub_status, b) for b in pr + [p.HELLO, b""]]
    return res


# ------------------------------------------------------------------ JSON helpers
JSON_INPUTS: list[Any] = [b'{"a":1}', '{"a":1}', {"a": 1}, b"[1]", b"not json", b'{"x":"\xff"}', None, 5,
                          b"", '"str"', bytearray(b'{"b":[1,2]}'), b'{"cmd":"report","params":[{"res_name":"0.1.85","value":1}]}']


def jsonhelpers() -> dict[str, Any]:
    z = m("unihome.transports.gateway_root.converters.zigbee")
    b = m("unihome.transports.gateway_root.converters.ble")
    ac = m("unihome.platforms.aqara.converters")
    lan = m("unihome.platforms.aqara.lan")
    xp = m("unihome.transports.xiaomihub.protocol")
    src = m("unihome.ble.sources")
    cp = m("unihome.transports.central_mips.protocol")
    de = m("unihome.daemon.entities")
    res: dict[str, Any] = {}
    res["zigbee_as_dict"] = [call(z._as_dict, v) for v in JSON_INPUTS]
    res["ble_as_dict"] = [call(b._as_dict, v) for v in JSON_INPUTS]
    res["aqara_loads"] = [call(ac._loads, v) for v in JSON_INPUTS]
    res["zigbee_dump"] = [call(z._dump, v) for v in [{"a": 1, "b": [1, 2]}, {"é": "中"}, {}]]
    res["lan_encode"] = [call(lan.encode, v) for v in [{"cmd": "whois"}, {"a": [1, {"b": 2}]}, {"é": 1}]]
    res["lan_decode"] = [call(lan.decode, v) for v in JSON_INPUTS if isinstance(v, (bytes, bytearray))]
    states = [b'{"p_2_1": true, "p_3_1": 21.5}', b'{"p_2_1": "ON"}', b"[1]", b"nope", b'{"x":"\xff"}', b"{}",
              b'{"e_5_1": {"a": 1}}', b'{"p_2_1":null,"rssi":-50}']
    res["xhub_state"] = [call(xp.parse_state, v) for v in states]
    topics = xp.Topics()
    disc = [("homeassistant/sensor/xh_0123456789/temperature/config",
             b'{"device":{"via_device":"xiaomihub_bridge","identifiers":["xh_0123456789"],"name":"T","model":"m"},'
             b'"state_topic":"xiaomihub/xh_0123456789/state","unique_id":"u"}'),
            ("homeassistant/sensor/xh_0123456789/temperature/config", b"nope"),
            ("homeassistant/sensor/xh_0123456789/temperature/config", b"[1]"),
            ("homeassistant/sensor/xh_0123456789/temperature/config", b'{"x":"\xff"}'),
            ("homeassistant/sensor/xh_0123456789/temperature/config", b'{"device":{"via_device":"other"}}')]
    res["xhub_discovery"] = [call(xp.parse_discovery, topics, t, p) for t, p in disc]
    res["xhub_set"] = [call(xp.build_set_command, nid="xh_1", did=d, siid=2, piid=1, value=v)
                       for d, v in [("1", True), (None, 1.5), ("2", "é"), ("3", float("nan")), ("4", [1, 2])]]
    res["xhub_action"] = [call(xp.build_action_command, nid="xh_1", did=d, siid=5, aiid=1, params=p)
                          for d, p in [("1", ()), (None, (1, "a")), ("2", tuple(range(20)))]]
    st_topic = "xiaomihub/xh_0123456789/state"
    sp = [b'{"rssi":-60,"eid_0x1004":"cd00"}', b'{"x":"\xff"}', b"nope", b"[1]", '{"rssi":-1}', b"{}"]
    res["ble_state"] = [call(src.parse_xiaomihub_state, st_topic, v) for v in sp]
    res["ble_state_topic"] = [call(src.parse_xiaomihub_state, t, b"{}") for t in
                              ["xiaomihub/xh_1/state", "other/xh_1/state", "xiaomihub/x/state", "xiaomihub/xh_1"]]
    frame = cp.encode_request(5, "cid", {"did": "1", "siid": 2, "piid": 1})
    res["central_request"] = [norm(frame), norm(cp.encode_request(6, "cid", '{"raw":1}'))]
    notify_ok = cp.pack_frame(1, '{"did":"9","siid":2,"piid":1,"value":3}')
    notify_bad = [cp.pack_frame(1, "nope"), cp.pack_frame(1, "[1]"), cp.pack_frame(1, ""),
                  cp.pack_frame(1, '{"did":"9","siid":"x","piid":1}'), b"\x00garbage"]
    res["central_notify"] = [call(cp.parse_notify, "cid", "cid/appMsg/notify/iot/9/property/2.1", f)
                             for f in [notify_ok, *notify_bad]]
    res["central_reply"] = [call(cp.decode_reply, f) for f in [cp.pack_frame(3, '{"code":0}'), cp.pack_frame(3, "nope"),
                                                               cp.pack_frame(3, ""), b"\x00"]]
    res["central_devlist"] = [call(cp.parse_devlist_change, f) for f in [
        cp.pack_frame(1, '{"devList":["1","2"]}'), cp.pack_frame(1, "nope"), cp.pack_frame(1, '{"devList":5}')]]
    res["encode_plain"] = [call(de.encode_plain, v) for v in [True, 1.0, 1.5, {"a": [1]}, [1, "é"], (1, 2), "s", None, 3]]
    return res


# ------------------------------------------------------------------ units, mDNS, misc
OLD_UNIT_KEYS = ["celsius", "fahrenheit", "kelvin", "percentage", "lux", "watt", "kWh", "kilowatt", "w", "W",
                 "kw", "KW", "kW", "wh", "Wh", "watt-hour", "kwh", "KWH", "KWh", "kilowatt-hour", "mWh", "mwh",
                 "ampere", "volt", "mA", "mV", "pascal", "kPa", "hPa", "hours", "minutes", "seconds", "ms", "days",
                 "μg/m3", "ug/m3", "ppm", "ppb", "mg/m3", "arcdegrees", "rgb", "none", "dB", "dBm", "metre", "meter",
                 "cm", "mm", "km", "kg", "kilogram", "g", "gram", "L", "liter", "mL", "L/min", "m3/h", "rpm"]
# spellings outside the old table: the case-insensitive match maps the first eight now
NEW_UNIT_SPELLINGS = ["Watt", "WATT", "Kw", "kWH", "Kwh", "wH", "WH", "Watt-Hour", "MWh", "MW", "foo", "", None]


def units() -> dict[str, Any]:
    e = m("unihome.core.entities")
    return {"old_keys": [e.ha_unit(u) for u in OLD_UNIT_KEYS], "other": [e.ha_unit(u) for u in NEW_UNIT_SPELLINGS]}


def mdns_profiles() -> dict[str, Any]:
    md = m("unihome.transports.central_mips.mdns")
    rng = random.Random(20261201)
    vals = [base64.b64encode(bytes(rng.randrange(256) for _ in range(n))).decode() for n in [23] * 40 + [22, 24, 30, 64]]
    vals += ["!!!", "", "AAAA", base64.b64encode(b"\x00" * 23).decode(), base64.b64encode(b"\xff" * 23).decode()]
    out = []
    for v in vals:
        p = md.decode_profile(v)
        out.append(None if p is None else [norm(p), p.group_id, p.is_primary, p.usable])
    return {"profiles": out}


def subscriber_ids() -> dict[str, Any]:
    t = m("unihome.transports.miio_lan.transport")
    bus = m("unihome.core.bus").EventBus()
    out = []
    for cid in ["123456789", 42, "0", "18446744073709551615", "-5"]:
        out.append(t.MiioLanTransport(bus, subscribe=True, client_id=cid).subscriber)
    for cid in [None, "", "not-a-number", 1.5j]:
        s = t.MiioLanTransport(bus, subscribe=True, client_id=cid).subscriber
        out.append(["random", isinstance(s, int), 0 <= s < 2 ** 64])
    return {"ids": out}


# ------------------------------------------------------------------ backoff loops
class _SleepLog:
    """Replaces asyncio.sleep: records delays, parks after ``n`` of them."""

    def __init__(self, n: int) -> None:
        self.n, self.delays = n, []
        self.full = asyncio.Event()
        self._real = asyncio.sleep

    async def __call__(self, delay: float, result: Any = None) -> Any:
        if delay > 0:
            self.delays.append(delay)
            if len(self.delays) >= self.n:
                self.full.set()
                await asyncio.Event().wait()
        return await self._real(0)


async def _drive(coro_factory, n: int = 9) -> list[float]:
    log = _SleepLog(n)
    asyncio.sleep = log  # type: ignore[assignment]
    try:
        random.seed(1234)
        task = asyncio.ensure_future(coro_factory())
        await asyncio.wait_for(log.full.wait(), 5)
    finally:
        asyncio.sleep = log._real  # type: ignore[assignment]
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    return [round(d, 9) for d in log.delays]


async def backoff_loops() -> dict[str, Any]:
    bus = m("unihome.core.bus").EventBus()
    res: dict[str, Any] = {}

    xt = m("unihome.transports.xiaomihub.transport")
    xc = m("unihome.transports.xiaomihub.config")
    t = xt.XiaomiHubTransport(bus, xc.XhubConfig(rediscover_min_s=0.5, rediscover_max_s=6.0))

    async def none() -> None:
        return None
    t._find_and_connect = none
    res["xiaomihub"] = await _drive(t._run)

    lt = m("unihome.transports.xiaomihub.link.transport")
    lc = m("unihome.transports.xiaomihub.link.config")
    link = lt.LinkedXiaomiHubTransport(bus, xc.XhubConfig(), lc.LinkConfig(reconnect_min_s=0.25, reconnect_max_s=3.0))
    link._connect_link = none
    link._spawn_fallback = lambda: None
    res["link"] = await _drive(link._link_loop)

    gr = m("unihome.transports.gateway_root.mqtt_bridge")

    class Down:
        def on_message(self, h):
            pass

        async def connect(self):
            raise OSError("down")

        async def subscribe(self, topics):
            pass

        async def publish(self, topic, payload, *, qos=0):
            pass

        async def disconnect(self):
            pass
    gt = gr.GatewayRootTransport(bus, gr.GatewayRootConfig(reconnect_min=0.5, reconnect_max=5.0), mqtt_client=Down())
    res["gateway"] = await _drive(lambda: gt.bridge._reconnect([]))

    ct = m("unihome.transports.central_mips.transport")
    base = m("unihome.transports.base")
    cm = ct.CentralMipsTransport(bus, {"reconnect_min": 1.0, "reconnect_max": 7.0})

    async def fail() -> None:
        raise base.TransportError("down")
    cm._connect_once = fail
    cm.state = "idle"
    res["central"] = await _drive(cm._supervise)

    rn = m("unihome.transports.central_mips.renew")
    delays: list[float] = []
    full = asyncio.Event()

    async def sleep(d: float) -> None:
        delays.append(d)
        if len(delays) >= 9:
            full.set()
        await asyncio.Event().wait() if len(delays) >= 9 else None

    async def refuse(reason: str) -> bool:
        return False
    r = rn.CertRenewer(current=lambda: b"not a cert", issue=refuse, sleep=sleep)
    task = asyncio.ensure_future(r._run())
    await asyncio.wait_for(full.wait(), 5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    res["renew"] = delays
    return res


# ------------------------------------------------------------------ wire transcripts
class Recorder:
    """Loopback broker that logs every packet a client sends and answers like a broker."""

    def __init__(self) -> None:
        self.packets: list[str] = []
        self.version = 4
        self.w: asyncio.StreamWriter | None = None
        self.server: Any = None
        self.port = 0
        self.done = asyncio.Event()

    async def start(self) -> Recorder:
        self.server = await asyncio.start_server(self._conn, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def close(self) -> None:
        if self.w is not None:
            self.w.close()
        self.server.close()
        await self.server.wait_closed()

    async def _read(self, r: asyncio.StreamReader) -> tuple[int, bytes]:
        h = (await r.readexactly(1))[0]
        mult, n = 1, 0
        while True:
            b = (await r.readexactly(1))[0]
            n += (b & 0x7F) * mult
            if not b & 0x80:
                break
            mult *= 128
        return h, (await r.readexactly(n) if n else b"")

    def _pkt(self, h: int, body: bytes) -> bytes:
        n, rl = len(body), bytearray()
        while True:
            b, n = n % 128, n // 128
            rl.append(b | (0x80 if n else 0))
            if not n:
                break
        return bytes([h]) + bytes(rl) + body

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.w = w
        v5 = lambda: self.version == 5  # noqa: E731
        try:
            while True:
                h, body = await self._read(r)
                self.packets.append(bytes([h]).hex() + ":" + body.hex())
                k = h & 0xF0
                if k == 0x10:
                    self.version = body[6]
                    w.write(self._pkt(0x20, b"\x00\x00" + (b"\x00" if v5() else b"")))
                elif k == 0x80:
                    pid = body[:2]
                    i = 3 if v5() else 2
                    codes = bytearray()
                    while i < len(body):
                        n = struct.unpack_from(">H", body, i)[0]
                        codes.append(body[i + 2 + n])
                        i += 3 + n
                    w.write(self._pkt(0x90, pid + (b"\x00" if v5() else b"") + bytes(codes)))
                elif k == 0xA0:
                    w.write(self._pkt(0xB0, body[:2] + (b"\x00" if v5() else b"")))
                elif k == 0x30:
                    qos = (h >> 1) & 3
                    if qos:
                        tl = struct.unpack_from(">H", body, 0)[0]
                        pid = body[2 + tl:4 + tl]
                        w.write(self._pkt(0x40 if qos == 1 else 0x50, pid))
                elif k == 0x60:
                    w.write(self._pkt(0x70, body[:2]))
                elif k == 0x50:
                    w.write(self._pkt(0x62, body[:2]))
                elif k == 0xC0:
                    w.write(self._pkt(0xD0, b""))
                elif k == 0xE0:
                    self.done.set()
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            self.done.set()

    async def push(self, topic: str, payload: bytes, qos: int = 0, pid: int = 0, retain: bool = False) -> None:
        body = struct.pack(">H", len(topic.encode())) + topic.encode()
        if qos:
            body += struct.pack(">H", pid)
        if self.version == 5:
            body += b"\x00"
        assert self.w is not None
        self.w.write(self._pkt(0x30 | (qos << 1) | int(retain), body + payload))
        await self.w.drain()

    async def settle(self, n: int) -> None:
        for _ in range(300):
            if len(self.packets) >= n:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.03)


async def _until(cond) -> None:
    for _ in range(300):
        if cond():
            return
        await asyncio.sleep(0.01)


async def transcripts() -> dict[str, Any]:
    res: dict[str, Any] = {}

    # cloud
    c = m("unihome.transports.cloud.mqtt_client")
    b = await Recorder().start()
    got: list[Any] = []
    cl = c.MqttClient("127.0.0.1", b.port, client_id="c1", username="u", password="fake-p", keepalive=60,
                      on_message=lambda t, p, q, r: got.append([t, p, q, r]), backoff_min=0.01, backoff_max=0.02)
    await cl.connect()
    await cl.subscribe("a/#", 1)
    await cl.subscribe("b", 0)
    await cl.publish("t", b"x")
    await cl.publish("t1", "y", qos=1, retain=True)
    await b.push("a/1", b"v0")
    await b.push("a/2", b"v1", 1, 7)
    await b.push("a/3", b"v2", 2, 8, retain=True)
    await b.push("a/3", b"v2", 2, 8, retain=True)
    await _until(lambda: len(got) >= 3)
    await b.settle(9)
    await cl.unsubscribe("b")
    await cl.stop()
    await b.done.wait()
    res["cloud"] = {"wire": b.packets, "got": norm(got), "connects": cl.connects}
    await b.close()

    # daemon
    d = m("unihome.daemon.mqtt")
    b = await Recorder().start()
    got = []
    dc = d.MqttClient("127.0.0.1", b.port, client_id="d1", username="u", password="fake-p", keepalive=60,
                      will_topic="w/status", will_payload=b"offline")
    dc.subscribe_handler("a/#", lambda msg: got.append(norm(msg)))
    dc.subscribe_handler("a/+", lambda msg: got.append(["second", msg.topic]))
    await dc.start(timeout=3)
    await dc.subscribe("late/#")
    r1 = await dc.publish("t", "x", retain=True)
    r2 = await dc.publish("q", b"y", qos=1)
    r3 = await dc.publish_many([("m/1", "a"), ("m/2", b"b")], retain=True)
    await b.push("a/1", b"v0", retain=True)
    await b.push("a/2", b"v1", 1, 9)
    await _until(lambda: len(got) >= 4)
    await b.settle(8)
    await dc.stop()
    await b.done.wait()
    res["daemon"] = {"wire": b.packets, "got": got, "returns": [r1, r2, r3]}
    await b.close()

    # central, both versions
    cm = m("unihome.transports.central_mips.mqtt")
    for ver in (4, 5):
        b = await Recorder().start()
        got = []
        closed: list[Any] = []
        cc = cm.MqttClient("cid", keepalive=60, version=ver, on_message=lambda t, p, g=got: g.append([t, p]),
                           on_close=lambda e, c=closed: c.append(1))
        await cc.connect("127.0.0.1", b.port, ssl_ctx=None, timeout=2)
        codes = await cc.subscribe([("a/#", 2), ("b", 1)])
        await cc.publish("t", b"x")
        await cc.publish("t", b"y", 1)
        await cc.publish("t", b"z", 2)
        await b.push("a/1", b"v0")
        await b.push("a/2", b"v1", 1, 3)
        await b.push("a/3", b"v2", 2, 4)
        await b.push("a/3", b"v2", 2, 4)
        await _until(lambda g=got: len(g) >= 3)
        await b.settle(10)
        await cc.unsubscribe(["b"])
        await cc.disconnect()
        await b.done.wait()
        res[f"central_v{ver}"] = {"wire": b.packets, "got": norm(got), "codes": codes, "closed": closed,
                                  "connected": cc.connected}
        await b.close()

    # xiaomihub
    x = m("unihome.transports.xiaomihub.mqtt")
    b = await Recorder().start()
    got = []
    xc = x.MqttClient("127.0.0.1", b.port, client_id="x1", username="u", password="fake-p", keepalive=60,
                      on_message=lambda t, p, r: got.append([t, p, r]))
    await xc.connect()
    await xc.subscribe(["a/#", "b"])
    await xc.publish("t", b"x", retain=True)
    await b.push("a/1", b"v0", retain=True)
    await b.push("a/2", b"v1", 1, 5)
    await _until(lambda: len(got) >= 2)
    await b.settle(5)
    await xc.close()
    await b.done.wait()
    res["xiaomihub"] = {"wire": b.packets, "got": norm(got), "open": xc.is_open, "closed": xc.closed.is_set(),
                        "reason": xc.close_reason}
    await b.close()

    # rooted gateway
    g = m("unihome.transports.gateway_root.mqtt")
    b = await Recorder().start()
    got = []
    gc = g.AsyncMqttClient("127.0.0.1", b.port, client_id="g1", username="u", password="fake-p", keepalive=60)

    async def on(t, p):
        got.append([t, p])
    gc.on_message(on)
    await gc.connect()
    await gc.subscribe(["zigbee/recv", "miio/report"])
    await gc.publish("zigbee/send", b'{"cmd":"read"}')
    await b.push("zigbee/recv", b'{"cmd":"report"}')
    await _until(lambda: len(got) >= 1)
    await b.settle(4)
    await gc.disconnect()
    await b.done.wait()
    res["gateway"] = {"wire": b.packets, "got": norm(got)}
    await b.close()
    return res


GROUPS = {
    "cloud_codec": cloud_codec, "central_codec": central_codec, "daemon_codec": daemon_codec,
    "xhub_codec": xhub_codec, "gw_codec": gw_codec, "miio": miio, "jsonhelpers": jsonhelpers,
    "units": units, "mdns_profiles": mdns_profiles, "subscriber_ids": subscriber_ids,
    "backoff_loops": backoff_loops, "transcripts": transcripts,
}


async def run(name: str) -> Any:
    r = GROUPS[name]()
    if inspect.isawaitable(r):
        r = await r
    return r
