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


def test_mesh_replay_lru_eviction_preserves_recent_nodes():
    d = _dec()
    # Record MAX_REPLAY distinct sources; oldest source is evicted, recent ones keep replay guard
    for i in range(m.MAX_REPLAY):
        assert d._fresh(0x1000 + i, 0, 1) is True
    assert d._fresh(0x1000 + m.MAX_REPLAY, 0, 1) is True
    assert len(d._replay) == m.MAX_REPLAY
    # Most recent node (0x1000 + MAX_REPLAY - 1) is still protected against replay
    assert d._fresh(0x1000 + m.MAX_REPLAY - 1, 0, 1) is False
    # Oldest node (0x1000) was evicted
    assert 0x1000 not in d._replay


def test_mesh_segment_mismatch_rejected():
    access = m.OP_MIOT_STATUS + bytes([2, 1]) + bytes(range(20))
    seq_zero, src, dst, iv = 0x0042, 0x31, 1, 0
    seq0 = 0x000042
    enc = m.encrypt_access(APP, dev=False, iv_index=iv, seq=seq0, src=src, dst=dst, access=access)
    chunks = [enc[i:i + 12] for i in range(0, len(enc), 12)]
    d = _dec()
    # Segment 0 for dst=1
    hdr0 = (0 << 23) | (seq_zero << 10) | (0 << 5) | (len(chunks) - 1)
    lt0 = bytes([0x80 | 0x40 | m.k4(APP)]) + hdr0.to_bytes(3, "big") + chunks[0]
    net0 = m.encrypt_network_pdu(net_key=NET, iv_index=iv, ctl=False, ttl=5,
                                 seq=seq0, src=src, dst=dst, transport_pdu=lt0)
    assert d.ingest_network_pdu(net0) == []
    # Segment 1 with mismatched dst=2 -> rejected, does not complete session
    hdr1 = (0 << 23) | (seq_zero << 10) | (1 << 5) | (len(chunks) - 1)
    lt1 = bytes([0x80 | 0x40 | m.k4(APP)]) + hdr1.to_bytes(3, "big") + chunks[1]
    net1 = m.encrypt_network_pdu(net_key=NET, iv_index=iv, ctl=False, ttl=5,
                                 seq=seq0 + 1, src=src, dst=2, transport_pdu=lt1)
    assert d.ingest_network_pdu(net1) == []


def test_parse_mesh_address_and_sar_selective_retransmit():
    assert m.parse_mesh_address("0x0042") == 0x0042
    assert m.parse_mesh_address("100") == 100
    assert m.parse_mesh_address("0xC001") == 0
    assert m.parse_mesh_address("0xC001", allow_group=True) == 0xC001
    assert m.parse_mesh_address(True) == 0

    # Outbound segmented TX selective retransmit on partial CTL=1 Segment Ack
    tx_dec = m.MeshDecoder(NET, APP, iv_index=0, own_address=0x0010, controller_addr=0x0010)
    long_access = m.OP_MIOT_STATUS + bytes([2, 1]) + b"0123456789abcdef0123"
    pdus, used = tx_dec.build_access_pdus(0x0022, long_access, seq=0x000100)
    assert len(pdus) >= 3 and used == len(pdus)
    # Peer sends Segment Ack with only segment 0 set (block_ack=0b001)
    ack = m.build_segment_ack_pdu(
        net_key=NET, iv_index=0, seq=1, src=0x0022, dst=0x0010, seq_zero=0x0100 & 0x1FFF, block_ack=0b001
    )
    assert tx_dec.ingest_network_pdu(ack) == []
    retransmits = tx_dec.pop_pending_segment_acks()
    assert len(retransmits) == len(pdus) - 1
    assert retransmits == pdus[1:]
    # Duplicate ACK with same seq is deduplicated; full ACK clears TX session
    assert tx_dec.ingest_network_pdu(ack) == []
    assert tx_dec.pop_pending_segment_acks() == []

    full_ack = m.build_segment_ack_pdu(
        net_key=NET, iv_index=0, seq=2, src=0x0022, dst=0x0010, seq_zero=0x0100 & 0x1FFF,
        block_ack=(1 << len(pdus)) - 1,
    )
    tx_dec.ingest_network_pdu(full_ack)
    assert (0x0022, 0x0100 & 0x1FFF) not in tx_dec._tx_segs

    # Inbound incomplete unicast RX emits one partial Segment Ack after 1.2s
    ack_seqs = iter(range(70, 80))
    rx_dec = m.MeshDecoder(
        NET, APP, iv_index=0, own_address=0x0010, controller_addr=0x0010, next_seq=lambda: next(ack_seqs)
    )
    # Build segmented PDU from 0x0022 -> 0x0010 and feed only segment 0
    enc = m.encrypt_access(APP, dev=False, iv_index=0, seq=0x000200, src=0x0022, dst=0x0010, access=long_access)
    chunks = [enc[i:i + 12] for i in range(0, len(enc), 12)]
    seg_pdus = []
    for i, ch in enumerate(chunks):
        hdr = (0 << 23) | (0x0200 << 10) | (i << 5) | (len(chunks) - 1)
        lt = bytes([0x80 | 0x40 | m.k4(APP)]) + hdr.to_bytes(3, "big") + ch
        seg_pdus.append(
            m.encrypt_network_pdu(
                net_key=NET, iv_index=0, ctl=False, ttl=5, seq=0x000200 + i, src=0x0022, dst=0x0010, transport_pdu=lt
            )
        )
    assert rx_dec.ingest_network_pdu(seg_pdus[0]) == []
    rx_dec._segs[(0x0022, 0x0200)].created_at -= 1.5
    partial_acks = rx_dec.pop_pending_segment_acks()
    assert len(partial_acks) == 1
    dec_ctl = m.decrypt_network_pdu(partial_acks[0], NET, 0)
    assert dec_ctl is not None and dec_ctl.ctl is True
    assert struct.unpack(">I", dec_ctl.transport_pdu[3:7])[0] == 0b001
