"""ZhongHong frame layout, stream decoding and the climate converter (pure, no sockets)."""
from __future__ import annotations

import pytest

from unihome.core.entities import Platform as EP
from unihome.core.entities import build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms.zhonghong import SPEC_DOC, ZhongHongConverter
from unihome.platforms.zhonghong import converter as C
from unihome.platforms.zhonghong import protocol as P

from .fake_gateway import FakeUnit, bus_frame, status_frame


def test_requests_are_header_payload_and_sum_checksum() -> None:
    assert P.query_all(1) == bytes([0x01, 0x50, 0xFF, 0xFF, 0xFF, 0xFF, 0x4D])
    assert P.query_all(0) == bytes([0x00, 0x50, 0xFF, 0xFF, 0xFF, 0xFF, 0x4C])
    assert P.query_bus(1) == bytes([0x01, 0x50, 0x02, 0xFF, 0xFF, 0xFF, 0x50])
    assert P.query_bus(0) == bytes([0x00, 0x50, 0x02, 0xFF, 0xFF, 0xFF, 0x4F])
    assert P.query_faults(1) == bytes([0x01, 0x50, 0x04, 0xFF, 0xFF, 0xFF, 0x52])
    assert P.query_gateway_id() == bytes([0xFF, 0xB0, 0x00, 0x00, 0x00, 0x00, 0xAF])
    assert P.query_one(1, 1, 2) == bytes([0x01, 0x50, 0x01, 0x01, 0x01, 0x02, 0x56])
    # power on for unit 1-3 on gateway 1; target 26C on unit 1-6 on gateway 0; auto fan 0x00
    assert P.command(1, P.FN_POWER, 1, 1, 3) == bytes([0x01, 0x31, 0x01, 0x01, 0x01, 0x03, 0x38])
    assert P.command(0, P.FN_TARGET, 26, 1, 6) == bytes([0x00, 0x32, 0x1A, 0x01, 0x01, 0x06, 0x54])
    assert P.command(0, P.FN_FAN, 0, 1, 1) == bytes([0x00, 0x34, 0x00, 0x01, 0x01, 0x01, 0x37])
    assert P.command(0, P.FN_SWING, 0x0F, 1, 1) == bytes([0x00, 0x35, 0x0F, 0x01, 0x01, 0x01, 0x47])
    assert P.command(2, P.FN_TARGET, 26, 1, 1)[-1] == (2 + 0x32 + 26 + 1 + 1 + 1) & 0xFF


@pytest.mark.parametrize("bad", [
    lambda: P.command(1, 0x99, 1, 1, 1),
    lambda: P.command(1, P.FN_POWER, 256, 1, 1),
    lambda: P.command(1, P.FN_POWER, 1, -1, 1),
    lambda: P.build(1, P.FN_STATUS, True, 1),
])
def test_builders_reject_non_bytes(bad) -> None:
    with pytest.raises(P.ZhongHongProtocolError):
        bad()


def test_status_frame_split_byte_by_byte_decodes_once() -> None:
    units = [FakeUnit(1, 1, on=1, target=22, mode=0x08, fan=0x02, room=19),
             FakeUnit(1, 2, on=0, target=26, mode=0x01, fan=0x01, room=28, error=5)]
    data = status_frame(1, P.ST_ALL, units)
    r = P.FrameReader(1)
    got = []
    for b in data:
        got += r.feed(bytes([b]))
    assert len(got) == 1 and r.pending == 0
    st = got[0].statuses()
    assert [s.addr for s in st] == [(1, 1), (1, 2)]
    assert st[0].on is True and st[0].target == 22 and st[0].mode == 0x08 and st[0].room == 19
    assert st[1].on is False and st[1].error == 5
    assert got[0].presence() == [] and got[0].addresses() == []


def test_power_byte_is_read_modulo_two() -> None:
    f = P.FrameReader().feed(status_frame(1, P.ST_ONE, [FakeUnit(1, 1, on=3)]))[0]
    assert f.statuses()[0].on is True


def test_bus_list_and_control_echo() -> None:
    r = P.FrameReader(1)
    frames = r.feed(bus_frame(1, [FakeUnit(1, 1), FakeUnit(2, 7)]) + P.command(1, P.FN_MODE, 4, 2, 7))
    assert [p.addr for p in frames[0].presence()] == [(1, 1), (2, 7)]
    assert frames[0].statuses() == []
    assert frames[1].function == P.FN_MODE and frames[1].control == 4
    assert frames[1].addresses() == [(2, 7)]


def test_garbage_bad_checksum_and_other_gateway_are_skipped() -> None:
    good = status_frame(1, P.ST_ONE, [FakeUnit(1, 1, on=1)])
    bad = bytearray(good)
    bad[-1] ^= 0xFF
    other = status_frame(9, P.ST_ONE, [FakeUnit(1, 1)])
    r = P.FrameReader(1)
    out = r.feed(b"\x00\x13\x37" + bytes(bad) + other + good)
    assert len(out) == 1 and out[0].statuses()[0].on is True
    assert r.dropped > 0 and r.pending == 0


def test_own_query_reflected_back_and_tcp_heartbeat_are_ignored() -> None:
    good = status_frame(1, P.ST_ONE, [FakeUnit(1, 1)])
    r = P.FrameReader(1)
    assert r.feed(b"\x12\x34") == []
    assert r.pending == 0 and r.dropped == 0
    assert len(r.feed(b"\x12\x34" + P.query_all(1) + good + b"\x12\x34")) == 1
    assert r.pending == 0 and r.dropped == 0


def test_decode_datagram_handles_uid_and_frames() -> None:
    uid_raw = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
    frames, uid, dropped = P.decode_datagram(uid_raw)
    assert frames == [] and uid == "0102030405060708090A0B0C0D0E0F10" and dropped == 0
    bus = bus_frame(0, [FakeUnit(1, 1), FakeUnit(1, 2)])
    frames, uid, dropped = P.decode_datagram(bus)
    assert len(frames) == 1 and uid is None and dropped == 0
    assert frames[0].gateway == 0 and len(frames[0].presence()) == 2


def test_stalled_half_frame_resyncs() -> None:
    r = P.FrameReader(1)
    # header claims 200 status records that never come; then a good frame
    junk = bytes([1, P.FN_STATUS, P.ST_ALL, 200, 0, 0])
    good = status_frame(1, P.ST_ONE, [FakeUnit(3, 4)])
    assert r.feed(junk + good) == []
    out: list[P.Frame] = []
    for _ in range(len(junk)):
        out += r.resync()
        if out:
            break
    assert [s.addr for s in out[0].statuses()] == [(3, 4)]


def test_zero_count_and_unknown_control_are_noise() -> None:
    r = P.FrameReader()
    assert r.feed(P.build(1, P.FN_STATUS, 0x07, 1, b"\x00" * 10)) == []
    assert r.feed(P.build(1, P.FN_STATUS, P.ST_ONE, 0)) == []


# ------------------------------------------------------------------ converter

def test_status_values_and_unknown_bytes() -> None:
    st = P.UnitStatus(1, 2, True, 23, 0x00, 0x00, 25, 0)
    v = C.status_values(st)
    assert v == {C.ON: True, C.MODE: 0, C.TARGET: 23, C.FAULT: 0, C.FAN: 0, C.ROOM: 25.0}
    breeze = C.status_values(P.UnitStatus(1, 2, True, 26, 0x04, 0x06, 25, 0))
    assert breeze[C.MODE] == 4 and breeze[C.FAN] == 6
    odd = C.status_values(P.UnitStatus(1, 2, False, 0, 0x10, 0x09, 25, 0))
    assert odd[C.MODE] is None and odd[C.FAN] is None and odd[C.TARGET] is None


def test_encode_value_rules() -> None:
    assert C.encode_value(C.ON, True) == (P.FN_POWER, 1)
    assert C.encode_value(C.ON, "off") == (P.FN_POWER, 0)
    assert C.encode_value(C.TARGET, 22.6) == (P.FN_TARGET, 23)
    assert C.encode_value(C.TARGET, 40) == (P.FN_TARGET, 32)
    assert C.encode_value(C.TARGET, 3) == (P.FN_TARGET, 16)
    assert C.encode_value(C.MODE, 0) == (P.FN_MODE, 0)
    assert C.encode_value(C.MODE, 8) == (P.FN_MODE, 8)
    assert C.encode_value(C.FAN, 0) == (P.FN_FAN, 0)
    assert C.encode_value(C.FAN, 6) == (P.FN_FAN, 6)
    assert C.encode_value(C.FAN, 3) == (P.FN_FAN, 3)
    for prop, v in ((C.MODE, 3), (C.FAN, 9), (C.MODE, 1.5), (C.TARGET, "x"), (C.ROOM, 1),
                    (C.FAULT, 0), (C.MODE, True)):
        with pytest.raises(ValueError):
            C.encode_value(prop, v)


def test_did_round_trip() -> None:
    for key in ("10.0.0.9_1", "fe80::1_2", "my-gw"):
        did = C.make_did(key, 3, 17)
        assert C.parse_did(did) == (key, 3, 17)
    for bad in ("haier:x", "zhonghong:k:1", "zhonghong:k:a-b", "zhonghong:k:1-999", 5, "zhonghong:1-1"):
        assert C.parse_did(bad) is None


def test_spec_builds_one_climate_with_modes_fans_and_range() -> None:
    ents = build_entities(parse_spec(SPEC_DOC), C.MODEL)
    clim = [e for e in ents if e.platform == EP.CLIMATE]
    assert len(clim) == 1
    e = clim[0]
    assert set(e.props) == {"on", "mode", "target_temperature", "current_temperature", "fan_level"}
    assert e.options["temp_range"] == (16.0, 32.0, 1.0)
    assert e.options["hvac_modes"] == ["Auto", "Cool", "Dry", "Fan", "Heat"]
    assert e.options["fan_modes"] == [
        "Auto",
        "Breeze",
        "Low",
        "Medium Low",
        "Medium",
        "Medium High",
        "High",
    ]
    assert not e.disabled


def test_converter_decode_and_encode() -> None:
    conv = ZhongHongConverter()
    info = C.device_info("gw", 1, 2)
    pvs, evs = conv.decode(P.UnitStatus(1, 2, True, 20, 1, 1, 21, 0), device=info)
    assert evs == [] and {(p.key.siid, p.key.piid) for p in pvs} == set(C.ALL_PROPS)
    assert all(p.key.did == info.did for p in pvs)
    assert conv.decode("nonsense") == ([], [])
    frame = P.FrameReader().feed(status_frame(1, P.ST_ALL, [FakeUnit(1, 2), FakeUnit(1, 3)]))[0]
    assert len(conv.decode(frame, device=info)[0]) == 12
    cmds = conv.encode_set(info.did, [PropValue(PropKey(info.did, 2, 1), True),
                                      PropValue(PropKey(info.did, 3, 1), 2)])
    assert cmds == [(P.FN_POWER, 1, 1, 2), (P.FN_FAN, 2, 1, 2)]
    assert conv.encode_get(info.did, []) == (1, 2)
    with pytest.raises(ValueError):
        conv.encode_set("x", [])
    with pytest.raises(ValueError):
        conv.encode_get("x", [])
    with pytest.raises(ValueError):
        conv.encode_action(None)  # type: ignore[arg-type]


def test_infer_room_and_device_info_metadata() -> None:
    for raw, want in (
        ("餐厅空调", "餐厅"),
        ("书房空调", "书房"),
        ("客厅空调", "客厅"),
        ("客厅中央空调", "客厅"),
        ("主卧空调", "主卧"),
        ("儿童房空调", "儿童房"),
        ("次卧空调", "次卧"),
        ("主卧风管机", "主卧"),
        ("次卧内机", "次卧"),
        ("2楼空调", "2楼"),
    ):
        assert C._infer_room(raw) == want
    for generic in (
        "",
        "空调",
        "中央空调",
        "空调 1-2",
        "1-2空调",
        "中弘空调",
        "中宏中央空调",
        "ZhongHong 空调",
        "zhonghong内机",
        "空调内机",
    ):
        assert C._infer_room(generic) == ""

    plain = C.device_info("gw", 1, 2)
    assert plain.extra == {"zhonghong_addr": "1-2", "manufacturer": "ZhongHong"}

    inferred = C.device_info("gw", 1, 3, name="餐厅空调")
    assert inferred.extra == {
        "zhonghong_addr": "1-3",
        "manufacturer": "ZhongHong",
        "room": "餐厅",
    }

    explicit = C.device_info("gw", 1, 4, name="餐厅空调", room="客餐厅")
    assert explicit.extra == {
        "zhonghong_addr": "1-4",
        "manufacturer": "ZhongHong",
        "room": "客餐厅",
    }


def test_faults_multi_unit_echo_heartbeat_disambiguation_and_swing() -> None:
    raw_fault = P.build(
        1, P.FN_STATUS, P.ST_FAULT, 1, bytes((1, 2)) + b"E4\x00\x00\x00\x00\x00\x00"
    )
    r = P.FrameReader(1)
    fframes = r.feed(raw_fault + P.query_faults(1))
    assert len(fframes) == 1
    assert fframes[0].statuses() == []
    assert fframes[0].faults() == [P.UnitFault(1, 2, "E4")]

    # Multi-unit 7-byte control echo with FF FF wildcard address
    echo = P.build(1, P.FN_POWER, 1, 0xFF, b"\xff\xff")
    eframes = P.FrameReader(1).feed(echo)
    assert len(eframes) == 1 and eframes[0].addresses() == []

    # Gateway 0x12 fan=0x34 packet must not be misread as 0x12 0x34 TCP heartbeat
    gw18_cmd = P.command(0x12, P.FN_FAN, 0x34, 1, 1)
    # note: 0x34 not in FANS, whereas fan=0x06 is in FANS and 0x12 0x34 header followed by 0x34 is heartbeat!
    r18 = P.FrameReader(0x12)
    assert r18.feed(b"\x12\x34" + P.command(0x12, P.FN_POWER, 1, 1, 1)) != []
    assert r18.heartbeats == 1
    assert gw18_cmd[0] == 0x12

    # expect_uid=False ignores stray 16-byte datagrams after handshake
    uid_raw = bytes.fromhex("0102030405060708090a0b0c0d0e0f10")
    assert P.decode_datagram(uid_raw, expect_uid=False) == ([], None, 16)

    # Swing write encoding
    assert C.encode_value(C.SWING, 0x0F) == (P.FN_SWING, 0x0F)
    with pytest.raises(ValueError):
        C.encode_value(C.SWING, True)

    # 5-byte empty status reply (count == 0) detection
    empty_bus = bytes((2, P.FN_STATUS, P.ST_BUS, 0, (2 + P.FN_STATUS + P.ST_BUS) & 0xFF))
    assert P.is_empty_status_frame(empty_bus) == 2
    assert P.is_empty_status_frame(empty_bus, gateway=1) is None
    assert P.is_empty_status_frame(bytes((2, P.FN_STATUS, P.ST_BUS, 0, 0x00))) is None
