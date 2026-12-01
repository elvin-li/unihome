import struct

import pytest

from unihome.ble import mibeacon as mb
from unihome.ble.mibeacon import MiBeaconError, build_frame, decrypt_payload, parse_frame, parse_objects

MAC = "A4:C1:38:11:22:33"
KEY = bytes(range(16))          # fake key
TH = struct.pack("<HBhH", 0x100D, 4, 254, 482)   # eid 100d, len 4: 25.4C 48.2%


def test_plain_v3_roundtrip():
    raw = build_frame(version=3, product_id=0x055B, frame_cnt=7, mac=MAC, objects=TH)
    f = parse_frame(raw)
    assert (f.version, f.product_id, f.frame_cnt, f.mac, f.encrypted) == (3, 0x055B, 7, MAC, False)
    plain, cnt = decrypt_payload(f, b"")
    assert cnt == 7
    assert [(o.eid, o.data) for o in parse_objects(plain)] == [(0x100D, struct.pack("<hH", 254, 482))]


@pytest.mark.parametrize("version", [4, 5])
def test_encrypted_v4_v5(version):
    raw = build_frame(version=version, product_id=0x0A83, frame_cnt=9, mac=MAC, objects=TH,
                      bindkey=KEY, ext_cnt=0x010203)
    f = parse_frame(raw)
    assert f.encrypted and f.version == version
    plain, cnt = decrypt_payload(f, KEY)
    assert plain == TH
    assert cnt == 9 | (0x010203 << 8)


def test_wrong_key_and_tamper_rejected():
    raw = build_frame(version=5, product_id=1, frame_cnt=1, mac=MAC, objects=TH, bindkey=KEY)
    f = parse_frame(raw)
    with pytest.raises(MiBeaconError):
        decrypt_payload(f, bytes(16))
    bad = bytearray(raw)
    bad[-6] ^= 1
    with pytest.raises(MiBeaconError):
        decrypt_payload(parse_frame(bytes(bad)), KEY)
    with pytest.raises(MiBeaconError):
        decrypt_payload(f, b"short")


def test_legacy_v2_v3_encrypted_matches_ccm_ciphertext():
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    raw = build_frame(version=3, product_id=0x01AA, frame_cnt=3, mac=MAC, objects=TH,
                      bindkey=KEY, ext_cnt=0x0A0B0C)
    f = parse_frame(raw)
    plain, cnt = decrypt_payload(f, KEY)
    assert plain == TH and cnt == 3 | (0x0A0B0C << 8)
    # keystream must equal what a real AES-CCM implementation produces for the same nonce
    nonce = f.raw[0:5] + f.payload[-4:-1] + f.mac_le[:5]
    ct = AESCCM(KEY, tag_length=4).encrypt(nonce, TH, b"\x11")[:-4]
    assert f.payload[:-4] == ct


def test_legacy_12_byte_token_is_expanded():
    tok = bytes(range(12))
    assert mb.expand_legacy_key(tok) == tok[:6] + bytes.fromhex("8d3d3c97") + tok[6:]
    raw = build_frame(version=2, product_id=2, frame_cnt=1, mac=MAC, objects=TH, bindkey=tok)
    assert decrypt_payload(parse_frame(raw), tok)[0] == TH


def test_capability_and_mac_fallback():
    raw = build_frame(version=3, product_id=2, frame_cnt=1, mac=MAC, objects=TH, capability=0x28)
    assert parse_frame(raw).capability == 0x28
    assert decrypt_payload(parse_frame(raw), b"")[0] == TH
    no_mac = bytearray(raw)
    # strip the mac flag and the 6 mac bytes, fallback supplies it
    no_mac[0] &= ~0x10
    del no_mac[5:11]
    with pytest.raises(MiBeaconError):
        parse_frame(bytes(no_mac))
    assert parse_frame(bytes(no_mac), fallback_mac=MAC).mac == MAC


def test_malformed_inputs():
    for raw in (b"", b"\x00" * 4, b"\x30\x58\x5b\x05\x01", b"\x70\x20" + b"\x00" * 300):
        with pytest.raises(MiBeaconError):
            parse_frame(raw)
    assert parse_objects(b"\x04\x10\x09\x00") == []
    assert parse_objects(b"\x04\x10\x02\x01") == []


def test_mesh_trailer_v5():
    raw = build_frame(version=5, product_id=3, frame_cnt=1, mac=MAC, objects=TH,
                      bindkey=KEY, mesh_info=0x0020)
    f = parse_frame(raw)
    assert f.is_mesh and f.mesh_version == 2 and not f.mesh_unprovisioned
    assert decrypt_payload(f, KEY)[0] == TH
    unprov = parse_frame(build_frame(version=5, product_id=3, frame_cnt=1, mac=MAC,
                                     objects=TH, mesh_info=0x0000))
    assert unprov.mesh_unprovisioned


def test_mac_helpers():
    assert mb.normalize_mac("a4-c1-38-11-22-33") == MAC
    assert mb.normalize_mac("a4c138112233") == MAC
    assert not mb.is_mac("zz")
