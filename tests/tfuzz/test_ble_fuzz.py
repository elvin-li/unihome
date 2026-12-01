"""Fuzz/property tests for BLE input: MiBeacon frames and objects, AD structures,
ESPHome proxy messages, xiaomihub state/datagrams and SIG Mesh (network, segments, proxy)."""
from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from unihome.ble import ad as AD
from unihome.ble import catalog as CAT
from unihome.ble import mesh as M
from unihome.ble import mibeacon as MB
from unihome.ble import objects as OBJ
from unihome.ble import sources as SRC
from unihome.ble.adapter import BleAdapter, BleKeyInfo, BleSettings, CachedKeyProvider, MeshNode
from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import Event, PropValue

from .strategies import HOSTILE_JSON, json_values, mutate

MAC = "A4:C1:38:00:00:01"
KEY16 = bytes(range(16))            # obvious fake bindkey
KEY12 = bytes(range(12))
NET = bytes(range(0x10, 0x20))      # obvious fake mesh keys
APP = bytes(range(0x20, 0x30))
DEVKEY = bytes(range(0x30, 0x40))

macs = st.binary(min_size=6, max_size=6).map(lambda b: ":".join(f"{x:02X}" for x in b))
objects_bytes = st.lists(
    st.tuples(st.integers(0, 0xFFFF), st.binary(min_size=1, max_size=12)), max_size=4,
).map(lambda objs: b"".join(e.to_bytes(2, "little") + bytes([len(d)]) + d for e, d in objs))


# ---- MiBeacon ---------------------------------------------------------------

@given(st.integers(2, 5), st.integers(0, 0xFFFF), st.integers(0, 255), macs, objects_bytes,
       st.sampled_from([None, KEY16, KEY12]), st.integers(0, 0xFFFFFF),
       st.one_of(st.none(), st.integers(0, 0xFFFF)), st.one_of(st.none(), st.integers(0, 255)),
       st.booleans())
def test_frame_round_trip(version, pid, cnt, mac, objs, key, ext, mesh_info, cap, registered):
    if key is KEY12 and version >= 4:
        key = KEY16
    if mesh_info is not None and version != 5:
        mesh_info = None
    raw = MB.build_frame(version=version, product_id=pid, frame_cnt=cnt, mac=mac, objects=objs,
                         bindkey=key, ext_cnt=ext, mesh_info=mesh_info, registered=registered,
                         capability=cap)
    if len(raw) > 256:
        with pytest.raises(MB.MiBeaconError):
            MB.parse_frame(raw)
        return
    f = MB.parse_frame(raw)
    assert (f.version, f.product_id, f.frame_cnt, f.mac, f.registered) == (version, pid, cnt, mac, registered)
    assert f.capability == cap and f.has_object == bool(objs)
    assert f.mesh_info == (mesh_info if mesh_info is not None and len(raw) - 11 - (cap is not None) - (
        bool(cap is not None and cap & 0x20)) >= 2 else 0)
    if mesh_info is not None:
        return   # the mesh trailer is cut from the payload tail; covered by parse only
    plain, full = MB.decrypt_payload(f, key or b"")
    assert plain == objs
    if key is not None and objs:
        assert full == cnt | (ext << 8)
    assert b"".join(o.eid.to_bytes(2, "little") + bytes([len(o.data)]) + o.data
                    for o in MB.parse_objects(plain)) == objs


SEED_V5 = MB.build_frame(version=5, product_id=0x055B, frame_cnt=7, mac=MAC,
                         objects=b"\x0d\x10\x04\xe4\x00\x88\x01", bindkey=KEY16, ext_cnt=3)
SEED_V3 = MB.build_frame(version=3, product_id=0x0098, frame_cnt=7, mac=MAC,
                         objects=b"\x04\x10\x02\xe4\x00", bindkey=KEY12, ext_cnt=3)
SEED_PLAIN = MB.build_frame(version=5, product_id=0x055B, frame_cnt=1, mac=MAC,
                            objects=b"\x04\x10\x02\xe4\x00\x06\x10\x02\x88\x01", capability=0x28)


@given(st.one_of(mutate(SEED_V5), mutate(SEED_V3), mutate(SEED_PLAIN), st.binary(max_size=300)),
       st.sampled_from(["", MAC, "not-a-mac", "a4c138000001"]),
       st.sampled_from([KEY16, KEY12, b"", b"\x00" * 7]))
def test_parse_and_decrypt_raise_only_mibeacon_error(data, fallback, key):
    try:
        f = MB.parse_frame(data, fallback)
    except MB.MiBeaconError:
        return
    assert 5 <= len(data) <= 256 and MB.is_mac(f.mac)
    try:
        plain, full = MB.decrypt_payload(f, key)
    except MB.MiBeaconError:
        return
    assert 0 <= full <= 0xFFFFFFFF
    for o in MB.parse_objects(plain):
        assert 1 <= len(o.data) <= 255 and 0 <= o.eid <= 0xFFFF


@given(st.binary(max_size=300))
def test_parse_objects_consumes_a_prefix(plain):
    objs = MB.parse_objects(plain)
    rebuilt = b"".join(o.eid.to_bytes(2, "little") + bytes([len(o.data)]) + o.data for o in objs)
    assert plain.startswith(rebuilt)


@given(st.text(max_size=20))
def test_normalize_mac_raises_only_value_error(text):
    try:
        out = MB.normalize_mac(text)
    except ValueError:
        return
    assert MB.normalize_mac(out) == out and len(out) == 17


@given(st.integers(0, 0xFFFF), st.binary(max_size=16))
def test_decode_object_never_raises(eid, data):
    for r in OBJ.decode_object(eid, data):
        assert r.spec_id   # key is in PROPS/EVENTS
        if r.kind == "event":
            assert OBJ.event_args(r.value, r.key)


ble_models = [m.model for m in CAT.ble_models()]
catalog_eids = sorted({c.mi for m in ble_models for c in (CAT.ble_profile(m).spec)
                       if isinstance(c.mi, int)}) or [0x1004]


@given(st.sampled_from(ble_models), st.one_of(st.sampled_from(catalog_eids), st.integers(0, 0xFFFF)),
       st.binary(max_size=16))
def test_catalog_decode_never_raises(model, eid, data):
    out = CAT.decode_for_model(model, eid, data)
    for r in out or []:
        assert r.spec_id
        if r.kind == "prop" and r.key in CAT.BINARY_KEYS:
            assert isinstance(r.value, bool)


# ---- AD structures / ESPHome ------------------------------------------------

AD_SEED = (AD.build_service_data_ad(0xFE95, SEED_V5) + AD.build_ad_structure(AD.AD_COMPLETE_NAME, b"LYWSD03MMC")
           + AD.build_ad_structure(AD.AD_MESH_MESSAGE, bytes(20)) + AD.build_ad_structure(AD.AD_MESH_BEACON, b"\x01\x00"))


@given(st.one_of(mutate(AD_SEED), st.binary(max_size=64)))
def test_parse_ad_structures_never_raises(raw):
    adv = AD.parse_ad_structures("aa:bb:cc:dd:ee:ff", -60, raw)
    assert adv.mac == "AA:BB:CC:DD:EE:FF"
    assert all(len(m) >= 14 for m in adv.mesh_messages)
    assert sum(len(v) for v in adv.service_data.values()) <= len(raw)


@given(st.lists(st.tuples(macs, st.integers(-128, 20), st.binary(max_size=40)), max_size=4))
def test_esphome_raw_round_trip(items):
    advs = AD.parse_esphome_message(AD.ESPHOME_MSG_LE_RAW_ADVS, AD.build_esphome_raw_advs(items))
    want = [(mac, rssi) for mac, rssi, _ in items if mac != "00:00:00:00:00:00"]
    assert [(a.mac, a.rssi) for a in advs] == want


ESP_SEED = AD.build_esphome_raw_advs([(MAC, -70, AD_SEED)])
LEGACY_SEED = (AD.pb_varint(1, 0xA4C138000001) + AD.pb_bytes(2, b"name") + AD.pb_varint(3, 139)
               + AD.pb_bytes(5, AD.pb_bytes(1, b"fe95") + AD.pb_bytes(3, SEED_V5)) + AD.pb_varint(7, 1))


@given(st.sampled_from([AD.ESPHOME_MSG_LE_RAW_ADVS, AD.ESPHOME_MSG_LE_ADV, 0, 1000]),
       st.one_of(mutate(ESP_SEED), mutate(LEGACY_SEED), st.binary(max_size=80)))
def test_parse_esphome_message_never_raises(msg_type, payload):
    for adv in AD.parse_esphome_message(msg_type, payload):
        assert MB.is_mac(adv.mac)


def test_esphome_address_wider_than_48_bits_is_dropped():
    # regression: an address >= 2**48 raised OverflowError from int.to_bytes
    big = AD.pb_bytes(1, AD.pb_varint(1, 1 << 60) + AD.pb_varint(2, 10))
    ok = AD.pb_bytes(1, AD.pb_varint(1, 0xA4C138000001) + AD.pb_varint(2, 10))
    assert [a.mac for a in AD.parse_esphome_message(93, big + ok)] == [MAC]
    assert AD.parse_esphome_message(67, AD.pb_varint(1, 1 << 63)) == []


# ---- xiaomihub ----------------------------------------------------------------

state_docs = st.dictionaries(
    st.one_of(st.sampled_from(["rssi", "e_1004", "e_100d", "e_zz", "x"]), st.text(max_size=6)),
    st.one_of(json_values, st.binary(max_size=6).map(bytes.hex)), max_size=5)


@given(st.one_of(state_docs.map(json.dumps), json_values.map(json.dumps), st.binary(max_size=40)),
       st.sampled_from(["xiaomihub/xh_0123456789/state", "xiaomihub/xh_1/state", "x/y", "xiaomihub/xh_/state/x"]))
def test_parse_xiaomihub_state_never_raises(payload, topic):
    out = SRC.parse_xiaomihub_state(topic, payload)
    if out is not None:
        node, rssi, objs = out
        assert node.startswith("xh_") and (rssi is None or isinstance(rssi, int))
        assert all(isinstance(e, int) and isinstance(d, bytes) for e, d in objs)


datagrams = st.fixed_dictionaries({}, optional={
    "m": st.one_of(st.just(MAC), json_values), "d": st.one_of(st.just(SEED_V5.hex()), json_values),
    "r": json_values, "p": json_values})


@given(st.one_of(datagrams.map(json.dumps), json_values.map(json.dumps), st.binary(max_size=40)))
def test_parse_xiaomihub_datagram_never_raises(data):
    adv = SRC.parse_xiaomihub_datagram(data)
    if adv is not None:
        assert MB.is_mac(adv.mac) and isinstance(adv.rssi, int)


@pytest.mark.parametrize("doc", HOSTILE_JSON + [
    b'{"m":"A4:C1:38:00:00:01","d":"","r":Infinity}',
    b'{"m":"A4:C1:38:00:00:01","d":"","r":-Infinity}',
    b'{"m":"A4:C1:38:00:00:01","d":"","r":NaN}',
])
def test_parse_xiaomihub_datagram_hostile(doc):
    # regression: rssi Infinity raised OverflowError, deep nesting raised RecursionError
    assert SRC.parse_xiaomihub_datagram(doc) is None
    assert SRC.parse_xiaomihub_datagram(doc.decode("latin-1")) is None


# ---- SIG Mesh -----------------------------------------------------------------

def _dec(**kw) -> M.MeshDecoder:
    return M.MeshDecoder(NET, APP, iv_index=0, own_address=1, device_keys={0x31: DEVKEY}, **kw)


NET_SEED = M.build_unsegmented_access_pdu(net_key=NET, app_key=APP, iv_index=0, seq=5, src=0x30,
                                          dst=1, access=M.OP_MIOT_STATUS + b"\x02\x01\x01")


@given(st.one_of(mutate(NET_SEED), st.binary(max_size=40)))
def test_decrypt_network_pdu_never_raises(pdu):
    n = M.decrypt_network_pdu(pdu, NET, 0)
    if n is not None:
        assert 0 <= n.src <= 0xFFFF and 0 <= n.dst <= 0xFFFF and 0 <= n.seq <= 0xFFFFFF


@given(st.binary(max_size=30))
def test_decode_access_never_raises(access):
    m = M.decode_access(2, 1, access)
    assert (m is None) == (not access)


@given(st.sampled_from(["bool", "uint8", "int8", "uint16", "int16", "uint32", "int32", "float",
                        "string", "", "weird", "FLOAT"]), st.binary(max_size=8))
def test_decode_miot_value_never_raises(fmt, raw):
    M.decode_miot_value(fmt, raw)


@given(st.sampled_from(["uint8", "int16", "uint32"]), st.integers(0, 127))
def test_miot_value_round_trip(fmt, v):
    assert M.decode_miot_value(fmt, M.encode_miot_value(fmt, v)) == v


@given(st.binary(min_size=1, max_size=22).map(lambda b: b"\x01" + b), st.integers(0, 3), st.integers(0, 1 << 32 - 1))
def test_secure_beacon_round_trip_and_forgery(junk, flags, iv):
    d = _dec()
    assert d.ingest_beacon(junk) is None or junk == M.build_secure_beacon(NET, d.iv_index, junk[1])
    info = d.ingest_beacon(M.build_secure_beacon(NET, iv, flags))
    assert info == {"key_refresh": bool(flags & 1), "iv_update": bool(flags & 2), "iv_index": iv}


segment = st.tuples(st.integers(0, 0x1FFF), st.integers(0, 31), st.integers(0, 31), st.binary(max_size=12),
                    st.booleans(), st.integers(0, 1))


@given(st.lists(segment, max_size=8), st.sampled_from([0x30, 0x31, 0x32]))
def test_segmented_pdus_never_raise(segs, src):
    """Validly encrypted network PDUs whose segment headers lie (seg_o/seg_n change mid-message)."""
    d = _dec()
    for i, (seq_zero, seg_o, seg_n, body, akf, szmic) in enumerate(segs):
        hdr = (szmic << 23) | (seq_zero << 10) | (seg_o << 5) | seg_n
        lt0 = 0x80 | ((0x40 | M.k4(APP)) if akf else 0)
        pdu = M.encrypt_network_pdu(net_key=NET, iv_index=0, ctl=False, ttl=5, seq=0x100 + i, src=src,
                                    dst=1, transport_pdu=bytes([lt0]) + hdr.to_bytes(3, "big") + body)
        for msg in d.ingest_network_pdu(pdu):
            assert msg.src == src
        assert len(d._segs) <= M.MAX_SEG_SESSIONS


def test_segment_beyond_announced_count_does_not_crash():
    # regression: a later segment announcing a larger seg_n completed the session with a hole,
    # and the join raised KeyError
    d = _dec()
    for i, (seg_o, seg_n) in enumerate([(0, 1), (3, 5)]):
        hdr = (0x42 << 10) | (seg_o << 5) | seg_n
        lt = bytes([0x80 | 0x40 | M.k4(APP)]) + hdr.to_bytes(3, "big") + b"\x00" * 8
        pdu = M.encrypt_network_pdu(net_key=NET, iv_index=0, ctl=False, ttl=5, seq=0x42 + i, src=0x30,
                                    dst=1, transport_pdu=lt)
        assert d.ingest_network_pdu(pdu) == []
    # the real segment 1 still completes the message (and fails auth, since the bytes are junk)
    hdr = (0x42 << 10) | (1 << 5) | 1
    lt = bytes([0x80 | 0x40 | M.k4(APP)]) + hdr.to_bytes(3, "big") + b"\x00" * 8
    pdu = M.encrypt_network_pdu(net_key=NET, iv_index=0, ctl=False, ttl=5, seq=0x50, src=0x30, dst=1,
                                transport_pdu=lt)
    before = d.stats["undecryptable"]
    assert d.ingest_network_pdu(pdu) == []
    assert d.stats["undecryptable"] == before + 1 and not d._segs


@given(st.lists(st.binary(max_size=40), max_size=60))
def test_proxy_assembler_cap(chunks):
    a = M.ProxyAssembler()
    for ch in chunks:
        out = a.feed(ch)
        assert len(a._buf) <= a.MAX
        if out is not None:
            assert 0 <= out[0] <= 0x3F and len(out[1]) <= max(a.MAX, len(ch))


# ---- adapter end to end -------------------------------------------------------

def _adapter(**settings):
    bus = EventBus()
    seen: list = []
    bus.subscribe(busmod.PROP, seen.append)
    bus.subscribe(busmod.EVENT, seen.append)
    keys = CachedKeyProvider([BleKeyInfo(mac=MAC, bindkey=KEY16, model="miaomiaoce.sensor_ht.t2"),
                              BleKeyInfo(mac="A4:C1:38:00:00:02", bindkey=KEY12)])
    a = BleAdapter(bus, keys, BleSettings(accept_unknown_plain=True, **settings))
    a.set_mesh(_dec(), [MeshNode("mesh1", 0x30, {(2, 1): "uint8"}), MeshNode("mesh2", 0x31)])
    return a, seen


@given(st.lists(st.one_of(
    st.tuples(st.just("beacon"), st.one_of(mutate(SEED_V5), mutate(SEED_V3), mutate(SEED_PLAIN))),
    st.tuples(st.just("raw"), mutate(AD_SEED)),
    st.tuples(st.just("esp"), st.one_of(mutate(ESP_SEED), mutate(LEGACY_SEED))),
    st.tuples(st.just("mesh"), mutate(NET_SEED)),
    st.tuples(st.just("dgram"), datagrams.map(json.dumps)),
    st.tuples(st.just("state"), state_docs.map(json.dumps)),
), max_size=6))
def test_adapter_ingest_never_raises(inputs):
    a, seen = _adapter()
    total = 0
    for kind, data in inputs:
        if kind == "beacon":
            total += a.ingest_mibeacon(data, fallback_mac=MAC)
        elif kind == "raw":
            total += a.ingest_raw_adv(MAC, -50, data)
        elif kind == "esp":
            total += a.ingest_esphome_message(93, data) + a.ingest_esphome_message(67, data)
        elif kind == "mesh":
            total += a.ingest_mesh_pdu(data)
        elif kind == "dgram":
            total += a.ingest_xiaomihub_datagram(data)
        else:
            total += a.ingest_xiaomihub_state("xiaomihub/" + SRC.hub_node_id("ble_a4c138000001") + "/state", data)
    assert total == len(seen)
    assert all(isinstance(m, (PropValue, Event)) for m in seen)


def _leaks(text: str, key: bytes) -> bool:
    return key.hex() in text.lower() or repr(key) in text or repr(key)[2:-1] in text


def test_reprs_have_no_secrets():
    a, _ = _adapter()
    a.ingest_mibeacon(SEED_V5)
    assert a._devs, "seed frame should resolve the keyed device"
    for dev in a._devs.values():
        assert not _leaks(repr(dev), KEY16) and not _leaks(repr(dev), KEY12)
    assert not _leaks(repr(BleKeyInfo(mac=MAC, bindkey=KEY16)), KEY16)
    d = _dec()
    for k in (NET, APP, DEVKEY):
        assert not _leaks(repr(d), k)
