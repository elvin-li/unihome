import struct

from unihome.ble import mesh as m

NET = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")   # Mesh Profile spec sample key
APP = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")   # Mesh Profile spec sample key
DEV = bytes(range(16))


def test_spec_sample_key_derivation():
    nid, enc, priv = m.k2(NET)
    assert nid == 0x68
    assert enc.hex() == "0953fa93e7caac9638f58820220a398e"
    assert priv.hex() == "8b84eedec100067d670971dd2aa700cf"
    assert m.k3(NET).hex() == "3ecaff672f673370"
    assert m.k4(APP) == 0x26
    assert m.s1(b"test").hex() == "b73cefbd641ef2ea598c2b6efb62f79c"


def test_network_pdu_roundtrip_and_wrong_key():
    pdu = m.encrypt_network_pdu(net_key=NET, iv_index=0x12345678, ctl=False, ttl=7, seq=0x010203,
                                src=0x0005, dst=0x0001, transport_pdu=b"\x00abcdefgh")
    d = m.decrypt_network_pdu(pdu, NET, 0x12345678)
    assert (d.src, d.dst, d.seq, d.ttl, d.ctl) == (5, 1, 0x010203, 7, False)
    assert d.transport_pdu == b"\x00abcdefgh"
    # receiver one IV index ahead with other parity still resolves via IVI bit
    assert m.decrypt_network_pdu(pdu, NET, 0x12345679).iv_index == 0x12345678
    assert m.decrypt_network_pdu(pdu, bytes(16), 0x12345678) is None
    assert m.decrypt_network_pdu(pdu[:10], NET, 0) is None


def _dec(**kw):
    return m.MeshDecoder(NET, APP, iv_index=0, own_address=0x0001, **kw)


def pdu(access, seq=1, src=0x0010, app=APP, dev=None):
    return m.build_unsegmented_access_pdu(net_key=NET, app_key=app, dev_key=dev, iv_index=0,
                                          seq=seq, src=src, dst=0x0001, access=access)


def test_decoder_miot_and_sig_messages():
    d = _dec()
    (s,) = d.ingest_network_pdu(pdu(m.OP_MIOT_STATUS + bytes([2, 1]) + b"\x01"))
    assert (s.kind, s.src, s.data["siid"], s.data["piid"], s.data["raw"]) == ("miot_status", 0x10, 2, 1, b"\x01")
    (e,) = d.ingest_network_pdu(pdu(m.OP_MIOT_EVENT + bytes([3, 1]) + b"\xaa", seq=2))
    assert e.kind == "miot_event" and e.data["eiid"] == 1
    (o,) = d.ingest_network_pdu(pdu(m.OP_ONOFF_STATUS + b"\x01", seq=3))
    assert o.kind == "onoff" and o.data["on"] is True
    (c,) = d.ingest_network_pdu(pdu(m.OP_CTL_STATUS + struct.pack("<HH", 32768, 4000), seq=4))
    assert c.data == {"lightness": 32768, "temperature": 4000}


def test_decoder_replay_wrong_appkey_and_own_address():
    d = _dec()
    p = pdu(m.OP_ONOFF_STATUS + b"\x00", seq=9)
    assert len(d.ingest_network_pdu(p)) == 1
    assert d.ingest_network_pdu(p) == [] and d.stats["replayed"] == 1
    other = bytes(range(100, 116))
    assert d.ingest_network_pdu(pdu(m.OP_ONOFF_STATUS + b"\x00", seq=10, app=other)) == []
    assert d.ingest_network_pdu(pdu(m.OP_ONOFF_STATUS + b"\x00", seq=11, src=0x0001)) == []
    assert d.ingest_network_pdu(b"\x00" * 20) == [] and d.stats["undecryptable"] >= 1


def test_device_key_messages_need_key():
    access = m.OP_MIOT_STATUS + bytes([2, 1, 5])
    p = m.build_unsegmented_access_pdu(net_key=NET, app_key=None, dev_key=DEV, iv_index=0,
                                       seq=1, src=0x20, dst=1, access=access)
    assert _dec().ingest_network_pdu(p) == []
    (r,) = _dec(device_keys={0x20: DEV}).ingest_network_pdu(p)
    assert r.kind == "miot_status"


def test_segmented_message_reassembly():
    access = m.OP_MIOT_STATUS + bytes([2, 1]) + bytes(range(20))
    seq_zero, src, dst, iv = 0x0042, 0x30, 1, 0
    seq0 = 0x000042
    enc = m.encrypt_access(APP, dev=False, iv_index=iv, seq=seq0, src=src, dst=dst, access=access)
    chunks = [enc[i:i + 12] for i in range(0, len(enc), 12)]
    d = _dec()
    out = []
    for i, ch in enumerate(chunks):
        hdr = (0 << 23) | (seq_zero << 10) | (i << 5) | (len(chunks) - 1)
        lt = bytes([0x80 | 0x40 | m.k4(APP)]) + hdr.to_bytes(3, "big") + ch
        net = m.encrypt_network_pdu(net_key=NET, iv_index=iv, ctl=False, ttl=5,
                                    seq=seq0 + i, src=src, dst=dst, transport_pdu=lt)
        out += d.ingest_network_pdu(net)
    assert len(out) == 1 and out[0].data["raw"] == bytes(range(20))


def test_secure_beacon_iv_tracking():
    d = _dec()
    assert d.ingest_beacon(m.build_secure_beacon(NET, 5, flags=2))["iv_update"] is True
    assert d.iv_index == 5
    forged = bytearray(m.build_secure_beacon(NET, 99))
    forged[-1] ^= 1
    assert d.ingest_beacon(bytes(forged)) is None and d.iv_index == 5
    assert d.ingest_beacon(m.build_secure_beacon(bytes(16), 7)) is None


def test_proxy_match_and_assembler():
    nid = m.k3(NET)
    assert m.match_proxy_adv(b"\x00" + nid, nid)
    assert not m.match_proxy_adv(b"\x00" + bytes(8), nid)
    a = m.ProxyAssembler()
    assert a.feed(bytes([0x00]) + b"abc") == (0, b"abc")
    assert a.feed(bytes([0x40 | 1]) + b"ab") is None
    assert a.feed(bytes([0x80 | 1]) + b"cd") is None
    assert a.feed(bytes([0xC0 | 1]) + b"ef") == (1, b"abcdef")
    assert a.feed(bytes([0xC0 | 1]) + b"zz") is None


def test_miot_values():
    assert m.decode_miot_value("uint16", b"\x01\x02") == 0x0201
    assert m.decode_miot_value("bool", b"\x01") is True
    assert m.decode_miot_value("float", struct.pack("<f", 1.5)) == 1.5
    assert m.decode_miot_value("uint32", b"\x01") is None
    assert m.decode_miot_value("", b"\x07") == 7
    assert m.encode_miot_value("uint16", 513) == b"\x01\x02"
