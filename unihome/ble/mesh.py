"""Bluetooth Mesh cryptography, passive/active PDUs, SAR, and Xiaomi vendor model.

* "Mesh 1.0": Xiaomi MiBeacon v5 frames with the mesh flag, handled by
  :mod:`unihome.ble.mibeacon` (``MiBeaconFrame.is_mesh``, ``mesh_info``).
* "Mesh 2.0": standard SIG Mesh. Derives keys (s1/k1/k2/k3/k4), verifies Secure
  Network Beacons, de-obfuscates and decrypts Network PDUs carried in ``0x2A``
  advertisements or ``0x1828`` GATT Proxy frames, decrypts the access layer
  (app key or device key, including segmented messages), builds segmented/unsegmented
  TX PDUs + GATT Proxy SAR chunks, correlates in-flight MIoT/SIG replies, and
  decodes Generic OnOff, Light Lightness, Light CTL, Light HSL, and Xiaomi vendor
  model (company id 0x038F, MIoT property/event/action messages).

Algorithms follow the public Bluetooth Mesh Profile 1.0.1 specification.
"""
from __future__ import annotations



import asyncio
import hmac
import logging
import struct
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import protocol_core as _pc
_LOG = logging.getLogger(__name__)
_MESH_PDU_CODEC = getattr(_pc._NATIVE, "MeshPduCodec", None)

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM
XIAOMI_COMPANY_ID = 0x038F
XIAOMI_COMPANY_LE = XIAOMI_COMPANY_ID.to_bytes(2, "little")
# vendor opcodes: 0xC0|op, company id little endian
OP_MIOT_GET = b"\xc1" + XIAOMI_COMPANY_LE
OP_MIOT_SET = b"\xc3" + XIAOMI_COMPANY_LE
OP_MIOT_SET_UNACK = b"\xc4" + XIAOMI_COMPANY_LE
OP_MIOT_STATUS = b"\xc5" + XIAOMI_COMPANY_LE
OP_MIOT_ACTION_ACK = b"\xc6" + XIAOMI_COMPANY_LE
OP_MIOT_EVENT = b"\xc8" + XIAOMI_COMPANY_LE
OP_MIOT_ACTION = b"\xca" + XIAOMI_COMPANY_LE
OP_MIOT_EVENT_IND = b"\xcb" + XIAOMI_COMPANY_LE
OP_MIOT_INDICATION = b"\xce" + XIAOMI_COMPANY_LE
OP_MIOT_INDICATION_ACK = b"\xcf" + XIAOMI_COMPANY_LE
MIOT_TYPE_NUMBER = 0
MIOT_TYPE_BOOL = 1
MIOT_TYPE_FLOAT = 2
MIOT_TYPE_STRING = 3
OP_ONOFF_GET = b"\x82\x01"
OP_ONOFF_SET = b"\x82\x02"
OP_ONOFF_SET_UNACK = b"\x82\x03"
OP_ONOFF_STATUS = b"\x82\x04"
OP_LEVEL_GET = b"\x82\x05"
OP_LEVEL_SET = b"\x82\x06"
OP_LEVEL_STATUS = b"\x82\x08"
OP_LIGHTNESS_GET = b"\x82\x4b"
OP_LIGHTNESS_SET = b"\x82\x4c"
OP_LIGHTNESS_SET_UNACK = b"\x82\x4d"
OP_LIGHTNESS_STATUS = b"\x82\x4e"
OP_CTL_GET = b"\x82\x5d"
OP_CTL_SET_UNACK = b"\x82\x5f"
OP_CTL_STATUS = b"\x82\x60"
OP_CTL_TEMP_GET = b"\x82\x61"
OP_CTL_TEMP_SET = b"\x82\x64"
OP_CTL_TEMP_SET_UNACK = b"\x82\x65"
OP_CTL_TEMP_STATUS = b"\x82\x66"
OP_LIGHT_HSL_GET = b"\x82\x6d"
OP_LIGHT_HSL_SET = b"\x82\x76"
OP_LIGHT_HSL_SET_UNACK = b"\x82\x77"
OP_LIGHT_HSL_STATUS = b"\x82\x78"
SIG_MODEL_LIGHT_HSL_SERVER = 0x1307
SIG_MODEL_LIGHT_HSL_HUE_SERVER = 0x130A
SIG_MODEL_LIGHT_HSL_SAT_SERVER = 0x130B
MESH_GROUP_ADDR_MIN = 0xC000
MESH_GROUP_ADDR_MAX = 0xFEFF
PROXY_MSG_NETWORK = 0x00
PROXY_MSG_BEACON = 0x01
PROXY_MSG_CONFIG = 0x02
PROXY_MSG_PROV = 0x03
PROXY_CFG_SET_FILTER_TYPE = 0x00
PROXY_CFG_ADD_ADDRESSES = 0x01
PROXY_CFG_REMOVE_ADDRESSES = 0x02
PROXY_CFG_FILTER_STATUS = 0x03
PROXY_FILTER_WHITELIST = 0x00
PROXY_FILTER_BLACKLIST = 0x01
PROXY_BLACKLIST_FIXED_GROUPS: tuple[int, ...] = (0xFFFC, 0xFFFD, 0xFFFE)
MAX_SEG_SESSIONS = 64
MAX_REPLAY = 1024
SEG_TIMEOUT_S = 15.0
_SEG_PARTIAL_ACK_AFTER_S = 1.2
_TX_SEG_CACHE_MAX = 16
_TX_SEG_TTL_S = 5.0
_COMPLETED_RX_ACK_CACHE_MAX = 128
_COMPLETED_RX_ACK_TTL_S = 30.0
PROXY_SAR_TIMEOUT_S = 20.0
_MAX_CIPHER_CACHE = 256
_IND_ACK_DEDUP_S = 0.8
_IND_ACK_CACHE_MAX = 32
_U16_BE = struct.Struct(">H")
_U32_BE = struct.Struct(">I")
_IH_BE = struct.Struct(">IH")
_BIH_BE = struct.Struct(">BIH")
_U16_LE = struct.Struct("<H")
_I16_LE = struct.Struct("<h")
_U32_LE = struct.Struct("<I")
_HH_LE = struct.Struct("<HH")
_HHH_LE = struct.Struct("<HHH")
_3HB_LE = struct.Struct("<HHHB")
_ST_PRIV_BLK = struct.Struct(">5xI7s")
_ST_NET_NONCE = struct.Struct(">BIH2xI")
_ST_ACC_NONCE = struct.Struct(">BIHHI")
_ST_NODE_ID = struct.Struct(">6x8sH")
_ST_BEACON_BODY = struct.Struct(">B8sI")
_ST_SEG_ACK = struct.Struct(">xHI")
_CCM_CACHE: dict[tuple[bytes, int], Any] = {}
def _get_ccm(key: bytes, tag_length: int) -> Any:
    ckey = (key, tag_length)
    ccm = _CCM_CACHE.get(ckey)
    if ccm is None:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        if len(_CCM_CACHE) >= _MAX_CIPHER_CACHE:
            _CCM_CACHE.pop(next(iter(_CCM_CACHE)))
        ccm = AESCCM(key, tag_length=tag_length)
        _CCM_CACHE[ckey] = ccm
    return ccm
# ---- crypto primitives ------------------------------------------------------

class _RustEcbEncryptor:
    """Zero-allocation ECB encryptor adapter backed by Rust ``unihome_core.aes_ecb``."""

    __slots__ = ("_key",)

    def __init__(self, key: bytes) -> None:
        self._key = bytes(key)

    def update(self, block: bytes | bytearray | memoryview) -> bytes:
        return _pc.aes_ecb(self._key, bytes(block))
def _ecb_encryptor(key: bytes) -> _RustEcbEncryptor:
    return _RustEcbEncryptor(key)
def aes_ecb(key: bytes, block: bytes) -> bytes:
    return _pc.aes_ecb(key, block)
def aes_cmac(key: bytes, msg: bytes, *, _aes_alg: Any = None) -> bytes:
    return _pc.aes_cmac(key, msg, _aes_alg=_aes_alg)
def s1(m: bytes) -> bytes:
    return _pc.s1(m)
def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    return _pc.k1(n, salt, p)
def k2(net_key: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Return ``(nid, encryption_key, privacy_key)``."""
    return _pc.k2(net_key, p)
def k3(net_key: bytes) -> bytes:
    """8 byte Network ID."""
    return _pc.k3(net_key)
def k4(app_key: bytes) -> int:
    """6 bit AID."""
    return _pc.k4(app_key)
def beacon_key(net_key: bytes) -> bytes:
    return _pc.derive_beacon_key(net_key)
def identity_key(net_key: bytes) -> bytes:
    return _pc.derive_identity_key(net_key)
def match_proxy_adv_addr(
    service_data: bytes,
    network_id: bytes,
    *,
    identity_key: bytes = b"",
    known_addresses: Iterable[int] | None = None,
) -> tuple[bool, int | None]:
    """Match 0x1828 service data by Network ID (0x00) or Node Identity (0x01)."""
    if not service_data or len(network_id) != 8:
        return False, None
    id_type = service_data[0]
    if id_type == 0x00 and len(service_data) >= 9:
        return hmac.compare_digest(service_data[1:9], network_id), None
    if id_type == 0x01 and len(service_data) >= 17 and len(identity_key) == 16 and known_addresses:
        adv_hash = service_data[1:9]
        adv_rand = service_data[9:17]
        for addr in known_addresses:
            plain = _ST_NODE_ID.pack(adv_rand, addr & 0xFFFF)
            calc = aes_ecb(identity_key, plain)[8:16]
            if hmac.compare_digest(calc, adv_hash):
                return True, addr
    return False, None
def match_proxy_adv(
    service_data: bytes,
    network_id: bytes,
    *,
    identity_key: bytes = b"",
    known_addresses: Iterable[int] | None = None,
) -> bool:
    """True when 0x1828 service data advertises our Network ID (0x00) or Node Identity (0x01)."""
    return match_proxy_adv_addr(
        service_data,
        network_id,
        identity_key=identity_key,
        known_addresses=known_addresses,
    )[0]
def verify_secure_beacon(
    beacon: bytes,
    network_id: bytes,
    bkey: bytes,
) -> dict[str, Any] | None:
    """Check a Secure Network Beacon (type 1) and return flags and IV index."""
    res = _pc.verify_secure_network_beacon(beacon, network_id, bkey)
    if res is None:
        return None
    return {
        "key_refresh": res["key_refresh"],
        "iv_update": res["iv_update"],
        "iv_index": res["iv_index"],
    }
def build_secure_beacon(net_key: bytes, iv_index: int, flags: int = 0) -> bytes:
    body = _ST_BEACON_BODY.pack(flags, k3(net_key), iv_index & 0xFFFFFFFF)
    return b"\x01" + body + aes_cmac(beacon_key(net_key), body)[:8]
# ---- network layer ----------------------------------------------------------


def encrypt_network_pdu(
    *,
    net_key: bytes,
    iv_index: int,
    ctl: bool,
    ttl: int,
    seq: int,
    src: int,
    dst: int,
    transport_pdu: bytes,
    is_proxy_config: bool = False,
    _k2: tuple[int, bytes, bytes] | None = None,
    _priv_enc: Any = None,
    _ccm: dict[int, AESCCM] | None = None,
    _pdu_codec: Any = None,
) -> bytes:
    if _pdu_codec is not None:
        return _pdu_codec.encrypt_network_pdu(
            ctl, ttl, seq, src, dst, transport_pdu, is_proxy_config, iv_index
        )
    nid, enc, priv = _k2 if _k2 is not None else k2(net_key)
    ctl_ttl = (0x80 if ctl else 0) | (ttl & 0x7F)
    seq24 = seq & 0xFFFFFF
    src16 = src & 0xFFFF
    iv32 = iv_index & 0xFFFFFFFF
    if is_proxy_config:
        nonce = _ST_NET_NONCE.pack(0x03, seq24, src16, iv32)
        tag = 8
    else:
        nonce = _ST_NET_NONCE.pack(0x00, (ctl_ttl << 24) | seq24, src16, iv32)
        tag = 8 if ctl else 4
    aead = _ccm[tag] if _ccm is not None else _get_ccm(enc, tag)
    body = aead.encrypt(nonce, _U16_BE.pack(dst & 0xFFFF) + transport_pdu, b"")
    priv_in = _ST_PRIV_BLK.pack(iv32, body[:7])
    pecb = _priv_enc.update(priv_in) if _priv_enc is not None else aes_ecb(priv, priv_in)
    p_hi, p_lo = _IH_BE.unpack_from(pecb, 0)
    hdr_hi = ((ctl_ttl << 24) | seq24) ^ p_hi
    obf_src = src16 ^ p_lo
    return _BIH_BE.pack(((iv_index & 1) << 7) | nid, hdr_hi, obf_src) + body
@dataclass(frozen=True, slots=True)
class NetworkPdu:
    iv_index: int
    ctl: bool
    ttl: int
    seq: int
    src: int
    dst: int
    transport_pdu: bytes
def decrypt_network_pdu(
    pdu: bytes,
    net_key: bytes,
    iv_index: int,
    *,
    is_proxy_config: bool = False,
    _k2: tuple[int, bytes, bytes] | None = None,
    _priv_enc: Any = None,
    _ccm: dict[int, AESCCM] | None = None,
    _pdu_codec: Any = None,
) -> NetworkPdu | None:
    if len(pdu) < 14:
        return None
    if _pdu_codec is not None:
        hit = _pdu_codec.decrypt_network_pdu(pdu, is_proxy_config, iv_index)
        return NetworkPdu(*hit) if hit is not None else None
    nid, enc, priv = _k2 if _k2 is not None else k2(net_key)
    if pdu[0] & 0x7F != nid:
        return None
    ivi = pdu[0] >> 7
    if (iv_index & 1) == ivi:
        eff = iv_index
    elif iv_index > 0:
        eff = iv_index - 1
    else:
        return None
    iv32 = eff & 0xFFFFFFFF
    priv_in = _ST_PRIV_BLK.pack(iv32, pdu[7:14])
    pecb = _priv_enc.update(priv_in) if _priv_enc is not None else aes_ecb(priv, priv_in)
    obf_hi, obf_src = _IH_BE.unpack_from(pdu, 1)
    p_hi, p_lo = _IH_BE.unpack_from(pecb, 0)
    hdr_hi = obf_hi ^ p_hi
    ctl_ttl = (hdr_hi >> 24) & 0xFF
    seq = hdr_hi & 0xFFFFFF
    src = obf_src ^ p_lo
    ctl = bool(ctl_ttl & 0x80)
    tag = 8 if (is_proxy_config or ctl) else 4
    if len(pdu) < 9 + tag:
        return None
    nonce = (
        _ST_NET_NONCE.pack(0x03, seq, src, iv32)
        if is_proxy_config
        else _ST_NET_NONCE.pack(0x00, (ctl_ttl << 24) | seq, src, iv32)
    )
    aead = _ccm[tag] if _ccm is not None else _get_ccm(enc, tag)
    try:
        plain = aead.decrypt(nonce, pdu[7:], b"")
    except Exception:
        return None
    return NetworkPdu(
        iv_index=eff,
        ctl=ctl,
        ttl=ctl_ttl & 0x7F,
        seq=seq,
        src=src,
        dst=_U16_BE.unpack_from(plain, 0)[0],
        transport_pdu=plain[2:],
    )
# ---- access / upper transport -----------------------------------------------

def _access_nonce(dev: bool, aszmic: int, seq: int, src: int, dst: int, iv_index: int) -> bytes:
    return _ST_ACC_NONCE.pack(
        2 if dev else 1,
        ((aszmic & 1) << 31) | (seq & 0xFFFFFF),
        src & 0xFFFF,
        dst & 0xFFFF,
        iv_index & 0xFFFFFFFF,
    )
def encrypt_access(
    key: bytes,
    *,
    dev: bool,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    access: bytes,
    aszmic: int = 0,
    _ccm: AESCCM | None = None,
    _pdu_codec: Any = None,
) -> bytes:
    if _pdu_codec is not None:
        return _pdu_codec.encrypt_access(
            iv_index, seq, src, dst, access, aszmic, key if dev else None
        )
    aead = _ccm if _ccm is not None else _get_ccm(key, 8 if aszmic else 4)
    return aead.encrypt(_access_nonce(dev, aszmic, seq, src, dst, iv_index), access, b"")
def decrypt_access(
    key: bytes,
    *,
    dev: bool,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    enc: bytes,
    aszmic: int = 0,
    _ccm: AESCCM | None = None,
    _pdu_codec: Any = None,
) -> bytes | None:
    tag = 8 if aszmic else 4
    if len(enc) < tag + 1:
        return None
    if _pdu_codec is not None:
        return _pdu_codec.decrypt_access(
            iv_index, seq, src, dst, enc, aszmic, key if dev else None
        )
    aead = _ccm if _ccm is not None else _get_ccm(key, tag)
    try:
        return aead.decrypt(_access_nonce(dev, aszmic, seq, src, dst, iv_index), enc, b"")
    except Exception:
        return None
def build_unsegmented_access_pdu(
    *,
    net_key: bytes,
    app_key: bytes | None,
    dev_key: bytes | None = None,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    access: bytes,
    ttl: int = 5,
) -> bytes:
    """Build a full encrypted Network PDU carrying one unsegmented access message (test helper)."""
    dev = app_key is None
    key = dev_key if dev else app_key
    assert key is not None
    enc = encrypt_access(key, dev=dev, iv_index=iv_index, seq=seq, src=src, dst=dst, access=access)
    lt = bytes([0x00 if dev else 0x40 | k4(app_key)])  # SEG=0, AKF, AID
    return encrypt_network_pdu(
        net_key=net_key,
        iv_index=iv_index,
        ctl=False,
        ttl=ttl,
        seq=seq,
        src=src,
        dst=dst,
        transport_pdu=lt + enc,
    )
def build_access_pdus(
    *,
    net_key: bytes,
    app_key: bytes | None,
    dev_key: bytes | None = None,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    access: bytes,
    ttl: int = 7,
    aszmic: int = 0,
    _k2: tuple[int, bytes, bytes] | None = None,
    _aid: int | None = None,
    _priv_enc: Any = None,
    _net_ccm: dict[int, AESCCM] | None = None,
    _app_ccm: dict[int, AESCCM] | None = None,
    _pdu_codec: Any = None,
) -> tuple[list[bytes], int]:
    """Encrypt an Access PDU into unsegmented or segmented Network PDUs.

    Payloads larger than 11 bytes (15B encrypted with 4B MIC) automatically use
    upper-transport segmented SAR framing (12B segments, up to 32 segments).
    Returns ``(network_pdus, seq_count_used)``.
    """
    if not access or not (1 <= dst <= 0xFFFF):
        return [], 0
    dev = False if is_group_address(dst) else app_key is None
    key = dev_key if dev else app_key
    if key is None or len(key) != 16:
        return [], 0
    tag = 8 if aszmic else 4
    est_len = len(access) + tag
    seg_count = 1 if est_len <= 15 else (est_len + 11) // 12
    if seg_count > 32:
        return [], 0
    access_ccm = _app_ccm[tag] if (not dev and _app_ccm is not None) else None
    enc = encrypt_access(
        key,
        dev=dev,
        iv_index=iv_index,
        seq=seq,
        src=src,
        dst=dst,
        access=access,
        aszmic=aszmic,
        _ccm=access_ccm,
        _pdu_codec=_pdu_codec,
    )
    if dev:
        akf_aid = 0x00
    else:
        aid = _aid if _aid is not None else k4(app_key)  # type: ignore[arg-type]
        akf_aid = 0x40 | (aid & 0x3F)

    if seq < 0 or seq > 0xFFFFFF:
        return [], 0
    if not aszmic and len(enc) <= 15:
        pdu = encrypt_network_pdu(
            net_key=net_key,
            iv_index=iv_index,
            ctl=False,
            ttl=ttl,
            seq=seq,
            src=src,
            dst=dst,
            transport_pdu=bytes([akf_aid]) + enc,
            _k2=_k2,
            _priv_enc=_priv_enc,
            _ccm=_net_ccm,
            _pdu_codec=_pdu_codec,
        )
        return [pdu], 1

    segs = [enc[i:i + 12] for i in range(0, len(enc), 12)]
    if len(segs) > 32 or seq + len(segs) - 1 > 0xFFFFFF:
        return [], 0
    seg_n = len(segs) - 1
    seq_zero = seq & 0x1FFF
    pdus: list[bytes] = []
    for seg_o, body in enumerate(segs):
        seg_seq = (seq + seg_o) & 0xFFFFFF
        hdr24 = ((aszmic & 1) << 23) | (seq_zero << 10) | ((seg_o & 0x1F) << 5) | (seg_n & 0x1F)
        lt = _U32_BE.pack(((0x80 | akf_aid) << 24) | hdr24) + body
        pdus.append(
            encrypt_network_pdu(
                net_key=net_key,
                iv_index=iv_index,
                ctl=False,
                ttl=ttl,
                seq=seg_seq,
                src=src,
                dst=dst,
                transport_pdu=lt,
                _k2=_k2,
                _priv_enc=_priv_enc,
                _ccm=_net_ccm,
                _pdu_codec=_pdu_codec,
            )
        )
    return pdus, len(segs)
def sar_encode(msg_type: int, payload: bytes, mtu: int = 23) -> list[bytes]:
    """Split a GATT Proxy PDU into SAR chunks sized for ``0x2ADD`` writes (20B at MTU 23)."""
    return _pc.sar_encode(msg_type, payload, mtu=mtu)
def is_group_address(addr: int) -> bool:
    """Return True if *addr* is a SIG Mesh group multicast address (``0xC000..0xFEFF``)."""
    return _pc.is_group_address(addr)
def parse_mesh_address(raw: object, *, allow_group: bool = False) -> int:
    """Parse a Mesh unicast (``0x0001..0x7FFF``) or group (``0xC000..0xFEFF``) address; return ``0`` if invalid."""
    return _pc.parse_mesh_address(raw, allow_group=allow_group)
def _build_proxy_set_filter_net_pdu(
    *,
    net_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    filter_type: int = PROXY_FILTER_BLACKLIST,
    _k2: tuple[int, bytes, bytes] | None = None,
    _priv_enc: Any = None,
    _net_ccm: dict[int, AESCCM] | None = None,
) -> bytes:
    cfg_pdu = bytes([PROXY_CFG_SET_FILTER_TYPE, filter_type & 0xFF])
    return encrypt_network_pdu(
        net_key=net_key,
        iv_index=iv_index,
        ctl=True,
        ttl=0,
        seq=seq,
        src=src,
        dst=0x0000,
        transport_pdu=cfg_pdu,
        is_proxy_config=True,
        _k2=_k2,
        _priv_enc=_priv_enc,
        _ccm=_net_ccm,
    )
def build_proxy_config_blacklist(
    *,
    net_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    mtu: int = 23,
) -> list[bytes]:
    """Build encrypted GATT Proxy Configuration Blacklist SAR chunks."""
    net_pdu = _build_proxy_set_filter_net_pdu(
        net_key=net_key,
        iv_index=iv_index,
        seq=seq,
        src=src,
        filter_type=PROXY_FILTER_BLACKLIST,
    )
    return sar_encode(PROXY_MSG_CONFIG, net_pdu, mtu=mtu)


def build_proxy_config_add_addresses(
    *,
    net_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    addresses: Iterable[int] = PROXY_BLACKLIST_FIXED_GROUPS,
    mtu: int = 23,
) -> list[bytes]:
    """Build encrypted GATT Proxy Configuration Add Addresses (0x01) SAR chunks."""
    addr_bytes = b"".join(_U16_BE.pack(int(a) & 0xFFFF) for a in addresses)
    if not addr_bytes:
        return []
    cfg_pdu = bytes([PROXY_CFG_ADD_ADDRESSES]) + addr_bytes
    net_pdu = encrypt_network_pdu(
        net_key=net_key,
        iv_index=iv_index,
        ctl=True,
        ttl=0,
        seq=seq,
        src=src,
        dst=0x0000,
        transport_pdu=cfg_pdu,
        is_proxy_config=True,
    )
    return sar_encode(PROXY_MSG_CONFIG, net_pdu, mtu=mtu)


def reply_ttl_for_rx(rx_ttl: int) -> int:
    """Compute hop-bounded reply/ACK TTL from inbound Network PDU ``rx_ttl``.

    Xiaomi Mijia Mesh nodes transmit with default ``TTL=7`` (or ``5``). A frame
    received at ``rx_ttl >= 6`` traversed 0–1 hops, so ``TTL=2`` (at most 1 relay
    hop) avoids 6-hop house-wide ACK relay amplification while keeping a 1-hop
    asymmetric RF margin.
    """
    t = int(rx_ttl)
    if t >= 6:
        return 2
    if t >= 4:
        return 4
    return 5


def build_segment_ack_pdu(
    *,
    net_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    seq_zero: int,
    block_ack: int,
    obo: bool = False,
    ttl: int = 7,
    _k2: tuple[int, bytes, bytes] | None = None,
    _priv_enc: Any = None,
    _net_ccm: dict[int, AESCCM] | None = None,
    _pdu_codec: Any = None,
) -> bytes:
    """Build an encrypted SIG Mesh Lower Transport Segment Acknowledgment Network PDU (`CTL=1`)."""
    if not (1 <= src <= 0x7FFF) or not (1 <= dst <= 0x7FFF):
        return b""
    obo_seq_zero = ((1 if obo else 0) << 15) | ((seq_zero & 0x1FFF) << 2)
    lt_pdu = _ST_SEG_ACK.pack(obo_seq_zero, block_ack & 0xFFFFFFFF)
    return encrypt_network_pdu(
        net_key=net_key,
        iv_index=iv_index,
        ctl=True,
        ttl=ttl,
        seq=seq,
        src=src,
        dst=dst,
        transport_pdu=lt_pdu,
        is_proxy_config=False,
        _k2=_k2,
        _priv_enc=_priv_enc,
        _ccm=_net_ccm,
        _pdu_codec=_pdu_codec,
    )


def encode_miot_get(siid: int, piid: int) -> bytes:
    """Encode a Xiaomi vendor model ``0xC1038F`` MIoT Get Property payload."""
    return _pc.encode_miot_get_property(siid, piid)


def encode_miot_set(
    siid: int,
    piid: int,
    value: bytes,
    *,
    ack: bool = True,
    tid: int | None = None,
    miot_type: int | None = None,
) -> bytes:
    """Encode a Xiaomi vendor model ``0xC3038F``/``0xC4038F`` MIoT Set Property payload."""
    return _pc.encode_miot_set_property(
        siid,
        piid,
        value,
        ack=ack,
        tid=tid,
        miot_type=miot_type,
        pad_to_4=(miot_type is not None),
        omit_tail_when_no_tid=False,
    )


def rgb_to_hsl16(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Convert 8-bit ``(r, g, b)`` into SIG Mesh ``(hue16, sat16, light16)``."""
    return _pc.rgb_to_hsl16(r, g, b)


def hsl16_to_rgb(hue16: int, sat16: int, light16: int) -> tuple[int, int, int]:
    """Convert SIG Mesh ``(hue16, sat16, light16)`` into 8-bit ``(r, g, b)``."""
    return _pc.hsl16_to_rgb(hue16, sat16, light16)


def rgb24_to_hsl16(rgb24: int) -> tuple[int, int, int]:
    """Convert packed 24-bit ``0xRRGGBB`` into SIG Mesh ``(hue16, sat16, light16)``."""
    return _pc.rgb24_to_hsl16(rgb24)


def hsl16_to_rgb24(hue16: int, sat16: int, light16: int) -> int:
    """Convert SIG Mesh ``(hue16, sat16, light16)`` into packed 24-bit ``0xRRGGBB``."""
    return _pc.hsl16_to_rgb24(hue16, sat16, light16)


def encode_hsl_set(lightness: int, hue: int, saturation: int, tid: int, *, ack: bool = True) -> bytes:
    """Encode SIG Mesh ``Light HSL Set`` (``0x8276``) or ``Light HSL Set Unacknowledged`` (``0x8277``)."""
    return _pc.encode_hsl_set(lightness, hue, saturation, tid, ack=ack)


def encode_miot_action(siid: int, aiid: int, tid: int, in_bytes: bytes = b"") -> bytes:
    """Encode a Xiaomi vendor model ``0xCA038F`` MIoT Action payload."""
    return _pc.encode_miot_action(siid, aiid, tid, in_bytes, tid_after=True)


@dataclass(slots=True)
class MeshMessage:
    """Decoded access message. ``kind`` is a short name; ``data`` carries kind specific fields."""

    src: int
    dst: int
    kind: str
    data: dict[str, Any] = field(default_factory=dict)
    ttl: int = 0


def decode_access(src: int, dst: int, access: bytes) -> MeshMessage | None:
    if not access:
        return None
    b0 = access[0]
    if b0 & 0xC0 == 0xC0 and len(access) >= 3:
        op, params = bytes(access[:3]), access[3:]
        if op[1:] != XIAOMI_COMPANY_LE:
            return MeshMessage(src, dst, "vendor", {"opcode": op.hex(), "params": params.hex()})
        if op in (OP_MIOT_STATUS, OP_MIOT_INDICATION) and len(params) >= 2:
            if len(params) == 8 and params[7] in (MIOT_TYPE_NUMBER, MIOT_TYPE_BOOL, MIOT_TYPE_FLOAT):
                raw_val = bytes(params[2:6])
                data: dict[str, Any] = {
                    "siid": params[0],
                    "piid": params[1],
                    "raw": raw_val,
                    "tid": params[6],
                    "miot_type": params[7],
                }
            elif len(params) == 7:
                data = {
                    "siid": params[0],
                    "piid": params[1],
                    "raw": bytes(params[2:6]),
                    "tid": params[6],
                }
            else:
                data = {"siid": params[0], "piid": params[1], "raw": bytes(params[2:])}
            if op == OP_MIOT_INDICATION:
                data["indication"] = True
                data["_raw_params"] = bytes(params[:8])
            return MeshMessage(src, dst, "miot_status", data)
        if op in (OP_MIOT_EVENT, OP_MIOT_EVENT_IND) and len(params) >= 2:
            return MeshMessage(
                src, dst, "miot_event",
                {"siid": params[0], "eiid": params[1], "raw": bytes(params[2:])},
            )
        if op == OP_MIOT_ACTION_ACK and len(params) >= 2:
            return MeshMessage(
                src, dst, "miot_action_ack",
                {"siid": params[0], "aiid": params[1], "raw": bytes(params[2:])},
            )
        return MeshMessage(src, dst, "vendor", {"opcode": op.hex(), "params": params.hex()})
    if b0 & 0xC0 == 0x80 and len(access) >= 2:
        op, p = bytes(access[:2]), access[2:]
        if op == OP_ONOFF_STATUS and len(p) >= 1:
            present_on = bool(p[0])
            data_on: dict[str, Any] = {"on": present_on}
            if len(p) >= 3:
                target_on = bool(p[1])
                rem = int(p[2])
                data_on["present_on"] = present_on
                data_on["target_on"] = target_on
                data_on["remaining_time"] = rem
                if (rem & 0x3F) > 0:
                    data_on["on"] = target_on
            return MeshMessage(src, dst, "onoff", data_on)
        if op == OP_LEVEL_STATUS and len(p) >= 2:
            return MeshMessage(src, dst, "level", {"level": _I16_LE.unpack_from(p, 0)[0]})
        if op == OP_LIGHTNESS_STATUS and len(p) >= 2:
            present_li = _U16_LE.unpack_from(p, 0)[0]
            data_li: dict[str, Any] = {"lightness": present_li}
            if len(p) >= 5:
                target_li = _U16_LE.unpack_from(p, 2)[0]
                rem = int(p[4])
                data_li["present_lightness"] = present_li
                data_li["target_lightness"] = target_li
                data_li["remaining_time"] = rem
                if (rem & 0x3F) > 0:
                    data_li["lightness"] = target_li
            return MeshMessage(src, dst, "lightness", data_li)
        if op == OP_CTL_STATUS and len(p) >= 4:
            li, t = _HH_LE.unpack_from(p, 0)
            data_ctl: dict[str, Any] = {"lightness": li, "temperature": t}
            if len(p) >= 9:
                t_li, t_temp = _HH_LE.unpack_from(p, 4)
                rem = int(p[8])
                data_ctl["present_lightness"] = li
                data_ctl["present_temperature"] = t
                data_ctl["target_lightness"] = t_li
                data_ctl["target_temperature"] = t_temp
                data_ctl["remaining_time"] = rem
                if (rem & 0x3F) > 0:
                    data_ctl["lightness"] = t_li
                    data_ctl["temperature"] = t_temp
            return MeshMessage(src, dst, "ctl", data_ctl)
        if op == OP_CTL_TEMP_STATUS and len(p) >= 2:
            present_t = _U16_LE.unpack_from(p, 0)[0]
            data_ct: dict[str, Any] = {"temperature": present_t}
            if len(p) >= 4:
                data_ct["delta_uv"] = _I16_LE.unpack_from(p, 2)[0]
            if len(p) >= 9:
                target_t = _U16_LE.unpack_from(p, 4)[0]
                target_duv = _I16_LE.unpack_from(p, 6)[0]
                rem = int(p[8])
                data_ct["present_temperature"] = present_t
                data_ct["target_temperature"] = target_t
                data_ct["remaining_time"] = rem
                if (rem & 0x3F) > 0:
                    data_ct["temperature"] = target_t
                    data_ct["delta_uv"] = target_duv
            return MeshMessage(src, dst, "ctl_temp", data_ct)
        if op == OP_LIGHT_HSL_STATUS and len(p) >= 6:
            li, hue, sat = _HHH_LE.unpack_from(p, 0)
            rgb24 = hsl16_to_rgb24(hue, sat, li)
            return MeshMessage(
                src,
                dst,
                "light_hsl",
                {"lightness": li, "hue": hue, "saturation": sat, "rgb": rgb24},
            )
        return MeshMessage(src, dst, "sig", {"opcode": op.hex(), "params": p.hex()})
    return MeshMessage(src, dst, "sig", {"opcode": f"{b0:02x}", "params": access[1:].hex()})


SIG_LIGHTNESS_PCT_MODELS: frozenset[str] = frozenset({
    "lemesh.light.wy0c09",
    "lemesh.light.wy0c15",
    "lemesh.light.wy0d02",
    "trzn.light.wy0a01",
})


def is_pct_sig_lightness_model(model: str) -> bool:
    """Return True for OEM BLE Mesh light models whose 0x824C/0x824E uses 0..100."""
    m = (model or "").strip().lower()
    return m in SIG_LIGHTNESS_PCT_MODELS


def sig_lightness_scale(
    formats: Mapping[tuple[int, int], str] | None,
    prop_ranges: Mapping[tuple[int, int], tuple[float, float]] | None = None,
    key: tuple[int, int] = (2, 2),
) -> tuple[float, float]:
    """Return the MIoT `(lo, hi)` scale for a SIG Light Lightness property."""
    if prop_ranges and key in prop_ranges:
        rng = prop_ranges[key]
        lo, hi = float(rng[0]), float(rng[1])
        if hi > lo:
            return (lo, hi)
    if formats and formats.get(key) == "uint16":
        return (1.0, 65535.0)
    return (1.0, 100.0)


def sig_lightness_uses_raw_u16(
    formats: Mapping[tuple[int, int], str] | None,
    prop_ranges: Mapping[tuple[int, int], tuple[float, float]] | None = None,
    key: tuple[int, int] = (2, 2),
) -> bool:
    """True when the MIoT spec uses raw 1..65535 lightness rather than 1..100%."""
    return sig_lightness_scale(formats, prop_ranges, key)[1] >= 65535.0


def sig_lightness_to_miot(
    lightness_u16: int,
    formats: Mapping[tuple[int, int], str] | None,
    prop_ranges: Mapping[tuple[int, int], tuple[float, float]] | None = None,
    key: tuple[int, int] = (2, 2),
    *,
    pct_scale: bool = False,
) -> int:
    """Convert raw SIG Mesh Lightness (`0..65535`) to the device's MIoT scale."""
    v = max(0, min(65535, int(lightness_u16)))
    _lo, hi = sig_lightness_scale(formats, prop_ranges, key)
    if hi >= 65535.0:
        return v
    if pct_scale and hi <= 100.0 and v <= 100:
        return v
    scaled = round(v * hi / 65535.0)
    if pct_scale and hi <= 100.0 and v > 0:
        return max(1, scaled)
    return scaled


def miot_to_sig_lightness(
    raw_bri: int,
    formats: Mapping[tuple[int, int], str] | None,
    prop_ranges: Mapping[tuple[int, int], tuple[float, float]] | None = None,
    key: tuple[int, int] = (2, 2),
    *,
    pct_scale: bool = False,
) -> int:
    """Convert a device MIoT brightness value to raw SIG Mesh Lightness (`0..65535`)."""
    val = int(raw_bri)
    _lo, hi = sig_lightness_scale(formats, prop_ranges, key)
    if hi >= 65535.0:
        return max(0, min(65535, val))
    clamped = max(0, min(round(hi), val))
    if pct_scale and hi <= 100.0:
        return clamped
    return 0 if clamped == 0 else max(1, min(65535, round(clamped * 65535.0 / hi)))


def mesh_values_match(
    reported: object,
    target: object,
    *,
    category: str = "",
    piid: int = 0,
) -> bool:
    """Return True when a reported Mesh property state satisfies a target write."""
    return _pc.mesh_values_match(reported, target, category=category, piid=piid)


# ---- MIoT wire values -------------------------------------------------------

def decode_miot_value(fmt: str, raw: bytes, *, miot_type: int | None = None) -> Any:
    """Decode little endian MIoT value bytes. Unknown ``fmt`` falls back on ``miot_type`` or length."""
    return _pc.decode_miot_value(fmt, raw, miot_type=miot_type, strict_len=True)


def encode_miot_value(fmt: str, value: Any) -> bytes:
    out = _pc.encode_miot_value(fmt, value, strict=True)
    assert out is not None
    return out


def encode_miot_typed_value(fmt: str, value: Any) -> tuple[bytes, int]:
    """Encode a MIoT value into ``(4B+ LE bytes, miot_type)`` for ``miot_payload_t``."""
    out = _pc.encode_miot_typed_value(fmt, value, strict_float=True)
    assert out is not None
    return out


# ---- in-flight TX correlator ------------------------------------------------

class TxCorrelator:
    """Match in-flight TX requests ``(dst_unicast, siid, piid)`` to Mesh replies."""

    __slots__ = ("_waiters",)

    def __init__(self) -> None:
        self._waiters: list[tuple[int, int, int, asyncio.Future[MeshMessage]]] = []

    def register(self, dst_unicast: int, siid: int = 0, piid: int = 0) -> asyncio.Future[MeshMessage]:
        """Register a waiter for ``(dst_unicast, siid, piid)``; caller owns timeout/cancel."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[MeshMessage] = loop.create_future()
        entry = (int(dst_unicast), int(siid), int(piid), fut)
        self._waiters.append(entry)

        def _cleanup(_f: asyncio.Future[MeshMessage]) -> None:
            if entry in self._waiters:
                self._waiters.remove(entry)

        fut.add_done_callback(_cleanup)
        return fut

    def resolve(self, msg: MeshMessage) -> bool:
        """Resolve matching in-flight waiters from an incoming decoded :class:`MeshMessage`."""
        if not self._waiters:
            return False
        if msg.kind == "miot_status":
            siid = int(msg.data.get("siid", -1))
            piid = int(msg.data.get("piid", -1))
            targets = ((msg.src, siid, piid), (msg.src, 0, 0))
        elif msg.kind == "miot_action_ack":
            siid = int(msg.data.get("siid", -1))
            aiid = int(msg.data.get("aiid", -1))
            targets = ((msg.src, siid, aiid), (msg.src, 0, 0))
        elif msg.kind == "onoff":
            targets = ((msg.src, 2, 1), (msg.src, 0, 0))
        elif msg.kind == "lightness":
            targets = ((msg.src, 2, 2), (msg.src, 0, 0))
        elif msg.kind == "ctl_temp":
            targets = ((msg.src, 2, 3), (msg.src - 1, 2, 3), (msg.src + 1, 2, 3), (msg.src, 0, 0))
        elif msg.kind == "ctl":
            targets = (
                (msg.src, 2, 2),
                (msg.src, 2, 3),
                (msg.src - 1, 2, 3),
                (msg.src + 1, 2, 3),
                (msg.src, 0, 0),
            )
        elif msg.kind == "light_hsl":
            targets = ((msg.src, 2, 4), (msg.src, 2, 2), (msg.src, 0, 0))
        else:
            return False

        matched = False
        remaining: list[tuple[int, int, int, asyncio.Future[MeshMessage]]] = []
        for entry in self._waiters:
            dst, w_siid, w_piid, fut = entry
            if fut.done():
                continue
            hit = (dst, w_siid, w_piid) in targets or (
                msg.kind == "onoff" and dst == msg.src and w_piid == 1
            )
            if hit:
                fut.set_result(msg)
                matched = True
            else:
                remaining.append(entry)
        self._waiters = remaining
        return matched

    def cancel_all(self) -> None:
        for _dst, _s, _p, fut in self._waiters:
            if not fut.done():
                fut.cancel()
        self._waiters.clear()


# ---- stateful decoder -------------------------------------------------------

@dataclass(slots=True)
class _Seg:
    src: int
    dst: int
    iv_index: int
    seq_auth: int
    akf: bool
    aid: int
    aszmic: int
    seg_n: int
    ttl: int
    created_at: float = field(default_factory=time.monotonic)
    parts: dict[int, bytes] = field(default_factory=dict)
    raw_pdus: list[bytes] = field(default_factory=list)
    partial_ack_sent: bool = False


@dataclass(slots=True)
class _TxSegSession:
    segments: tuple[bytes, ...]
    created_at: float = field(default_factory=time.monotonic)
    retries: int = 0


class MeshDecoder:
    """Mesh receiver and TX helper for one network.

    ``device_keys`` maps a node's primary unicast address to its device key;
    access messages sent with the device key (AKF=0) need it.
    """
    __slots__ = (
        "_ack_indications",
        "_ack_targets",
        "_app_ccm",
        "_beacon_key",
        "_completed_rx_acks",
        "_last_dedup_hit",
        "_net_ccm",
        "_net_dedup",
        "_net_k2",
        "_next_seq_cb",
        "_pdu_codec",
        "_pending_seg_acks",
        "_priv_enc",
        "_raw_pdu_ack_key",
        "_raw_pdu_dedup",
        "_recent_ind_acks",
        "_replay",
        "_segs",
        "_tx_segs",
        "aid",
        "app_key",
        "controller_addr",
        "device_keys",
        "identity_key",
        "iv_index",
        "iv_update",
        "net_key",
        "network_id",
        "own_address",
        "stats",
    )
    def __init__(
        self,
        net_key: bytes,
        app_key: bytes,
        *,
        iv_index: int = 0,
        iv_update: bool = False,
        device_keys: dict[int, bytes] | None = None,
        own_address: int = 0,
        controller_addr: int = 0,
        next_seq: Callable[[], int] | None = None,
        ack_indications: Callable[[], bool] | bool = True,
    ) -> None:
        if len(net_key) != 16 or len(app_key) != 16:
            raise ValueError("net_key and app_key must be 16 bytes")
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        self.net_key, self.app_key = net_key, app_key
        self.iv_index = iv_index
        self.iv_update = bool(iv_update)
        self.device_keys = dict(device_keys or {})
        self.own_address = own_address
        self.controller_addr = int(controller_addr or own_address or 0)
        self._next_seq_cb = next_seq
        self._ack_indications = ack_indications
        self._pdu_codec = (
            _MESH_PDU_CODEC(net_key, app_key, iv_index, own_address or 1)
            if _MESH_PDU_CODEC is not None
            else None
        )
        if self._pdu_codec is not None:
            self.network_id = self._pdu_codec.network_id
            self.identity_key = identity_key(net_key)
            self.aid = self._pdu_codec.aid
            self._beacon_key = self._pdu_codec.beacon_key
            self._net_k2 = (
                self._pdu_codec.nid,
                self._pdu_codec.enc_key,
                self._pdu_codec.priv_key,
            )
            self._priv_enc = None
            self._net_ccm = None
            self._app_ccm = None
        else:
            self.network_id = k3(net_key)
            self.identity_key = identity_key(net_key)
            self.aid = k4(app_key)
            self._beacon_key = beacon_key(net_key)
            self._net_k2 = k2(net_key)
            self._priv_enc = _RustEcbEncryptor(self._net_k2[2])
            self._net_ccm = {
                4: AESCCM(self._net_k2[1], tag_length=4),
                8: AESCCM(self._net_k2[1], tag_length=8),
            }
            self._app_ccm = {
                4: AESCCM(app_key, tag_length=4),
                8: AESCCM(app_key, tag_length=8),
            }
        self._replay: dict[int, tuple[int, int, int]] = {}
        self._net_dedup: dict[tuple[int, int, int, bytes], None] = {}
        self._raw_pdu_dedup: dict[bytes, tuple[int, int]] = {}
        self._raw_pdu_ack_key: dict[bytes, tuple[int, int, int, int]] = {}
        self._completed_rx_acks: dict[tuple[int, int, int, int], tuple[bytes, float]] = {}
        self._last_dedup_hit: tuple[int, int] | None = None
        self._segs: dict[tuple[int, int], _Seg] = {}
        self._tx_segs: dict[tuple[int, int], _TxSegSession] = {}
        self._recent_ind_acks: dict[tuple[int, int, int], tuple[bytes, float]] = {}
        self._pending_seg_acks: deque[bytes] = deque(maxlen=64)
        self._ack_targets: dict[bytes, int] = {}
        self.stats = {"pdus": 0, "undecryptable": 0, "replayed": 0}

    def has_pending_segment_acks(self) -> bool:
        """Return True when queued Segment Acks/retransmits or due partial RX acks exist."""
        if self._pending_seg_acks:
            return True
        if self._segs:
            now = time.monotonic()
            for seg in self._segs.values():
                if (now - seg.created_at) >= _SEG_PARTIAL_ACK_AFTER_S:
                    return True
        return False
    def pop_pending_segment_acks(self) -> list[bytes]:
        """Drain queued inbound Segment Acks and selective TX segment retransmits."""
        now: float | None = None
        if self._segs:
            now = time.monotonic()
            self._prune_stale_segments(now)
        if self._recent_ind_acks:
            if now is None:
                now = time.monotonic()
            cutoff = now - _IND_ACK_DEDUP_S
            for k in [k for k, (_, ts) in self._recent_ind_acks.items() if ts <= cutoff]:
                del self._recent_ind_acks[k]
        if not self._pending_seg_acks:
            return []
        out = list(self._pending_seg_acks)
        self._pending_seg_acks.clear()
        return out
    def requeue_pending_segment_acks(self, ack_pdus: Iterable[bytes]) -> None:
        """Re-enqueue Segment Acks after a failed or dropped transmission."""
        items = [pdu for pdu in ack_pdus if pdu and pdu not in self._pending_seg_acks]
        if items:
            self._pending_seg_acks.extendleft(reversed(items))
    def _record_ack_target(self, pdu: bytes, dst: int) -> None:
        if not pdu or not (1 <= dst <= 0x7FFF):
            return
        self._ack_targets.pop(pdu, None)
        while len(self._ack_targets) >= _COMPLETED_RX_ACK_CACHE_MAX:
            self._ack_targets.pop(next(iter(self._ack_targets)))
        self._ack_targets[pdu] = int(dst)

    def ack_target_for(self, pdu: bytes) -> int:
        """Return target unicast address (``1..0x7FFF``) for a queued ACK/retransmit PDU, or ``0``."""
        return self._ack_targets.get(pdu, 0)

    def _enqueue_seg_ack(self, ack_pdu: bytes, dst: int = 0) -> None:
        if dst:
            self._record_ack_target(ack_pdu, dst)
        if ack_pdu and ack_pdu not in self._pending_seg_acks:
            self._pending_seg_acks.append(ack_pdu)
    def _get_completed_rx_ack(self, ack_key: tuple[int, int, int, int], now: float) -> bytes | None:
        entry = self._completed_rx_acks.get(ack_key)
        if entry is None:
            return None
        ack_pdu, ts = entry
        if (now - ts) >= _COMPLETED_RX_ACK_TTL_S:
            del self._completed_rx_acks[ack_key]
            return None
        return ack_pdu
    def _store_completed_rx_ack(
        self, ack_key: tuple[int, int, int, int], ack_pdu: bytes, raw_pdus: Iterable[bytes], now: float
    ) -> None:
        cutoff = now - _COMPLETED_RX_ACK_TTL_S
        for k in [k for k, (_, ts) in self._completed_rx_acks.items() if ts <= cutoff]:
            del self._completed_rx_acks[k]
        while len(self._completed_rx_acks) >= _COMPLETED_RX_ACK_CACHE_MAX:
            del self._completed_rx_acks[next(iter(self._completed_rx_acks))]
        self._completed_rx_acks[ack_key] = (ack_pdu, now)
        for rp in raw_pdus:
            if rp in self._raw_pdu_ack_key:
                del self._raw_pdu_ack_key[rp]
            while len(self._raw_pdu_ack_key) >= 512:
                del self._raw_pdu_ack_key[next(iter(self._raw_pdu_ack_key))]
            self._raw_pdu_ack_key[rp] = ack_key
    def match_proxy_adv(self, service_data: bytes) -> tuple[bool, int | None]:
        """Match 0x1828 service data against this network's ID or known node identities."""
        return match_proxy_adv_addr(
            service_data,
            self.network_id,
            identity_key=self.identity_key,
            known_addresses=self.device_keys.keys(),
        )
    @property
    def tx_iv_index(self) -> int:
        """SIG Mesh transmit IV index (uses ``iv_index - 1`` while IV Update is in progress)."""
        if self.iv_update and self.iv_index > 0:
            return self.iv_index - 1
        return self.iv_index
    def ingest_beacon(self, beacon: bytes) -> dict[str, Any] | None:
        """Track the IV index and IV Update state from a verified Secure Network Beacon."""
        info = verify_secure_beacon(beacon, self.network_id, self._beacon_key)
        if info is not None and info["iv_index"] >= self.iv_index:
            if info["iv_index"] > self.iv_index:
                self._raw_pdu_dedup.clear()
                self._net_dedup.clear()
            self.iv_index = info["iv_index"]
            self.iv_update = bool(info.get("iv_update"))
        return info
    def _is_fresh_candidate(self, src: int, iv: int, seq: int) -> bool:
        prev = self._replay.get(src)
        if prev is None:
            return True
        prev_iv, max_seq, mask = prev
        if iv != prev_iv:
            return iv > prev_iv
        if seq > max_seq:
            return True
        delta = max_seq - seq
        return delta < 64 and not (mask & (1 << delta))
    def _fresh(self, src: int, iv: int, seq: int) -> bool:
        """64-bit sliding replay bitmap per ``(src, iv_index)`` with LRU eviction."""
        prev = self._replay.get(src)
        if prev is None:
            if len(self._replay) >= MAX_REPLAY:
                self._replay.pop(next(iter(self._replay)))
            self._replay[src] = (iv, seq, 1)
            return True
        prev_iv, max_seq, mask = prev
        if iv < prev_iv:
            return False
        if iv > prev_iv:
            del self._replay[src]
            self._replay[src] = (iv, seq, 1)
            return True
        if seq > max_seq:
            shift = seq - max_seq
            new_mask = ((mask << shift) | 1) & 0xFFFFFFFFFFFFFFFF if shift < 64 else 1
            del self._replay[src]
            self._replay[src] = (iv, seq, new_mask)
            return True
        delta = max_seq - seq
        if delta >= 64:
            return False
        bit = 1 << delta
        if mask & bit:
            return False
        del self._replay[src]
        self._replay[src] = (iv, max_seq, mask | bit)
        return True
    def _record_net_dedup(self, key: tuple[int, int, int, bytes]) -> None:
        self._net_dedup.pop(key, None)
        if len(self._net_dedup) >= MAX_REPLAY:
            self._net_dedup.pop(next(iter(self._net_dedup)))
        self._net_dedup[key] = None
    def _safe_next_seq(self) -> int | None:
        cb = self._next_seq_cb
        if cb is None:
            return None
        from unihome.transports.esphome_mesh.state import MeshSeqUnavailableError

        try:
            return cb()
        except MeshSeqUnavailableError as exc:
            _LOG.debug("mesh RX ACK skipped (SEQ unavailable): %s", exc)
            return None
    def _prune_stale_segments(self, now: float) -> None:
        if not self._segs:
            return
        # SIG Mesh 3.5.3.3 Incomplete Timer >= 10s; emit one partial ack after 1.2s for incomplete unicast RX
        expired: list[tuple[int, int]] = []
        for k, seg in self._segs.items():
            age = now - seg.created_at
            if age > SEG_TIMEOUT_S:
                expired.append(k)
            elif (
                _SEG_PARTIAL_ACK_AFTER_S <= age < SEG_TIMEOUT_S
                and self.own_address
                and seg.dst == self.own_address
                and not is_group_address(seg.dst)
                and 1 <= seg.src <= 0x7FFF
                and not seg.partial_ack_sent
                and self._next_seq_cb is not None
            ):
                seg.partial_ack_sent = True
                seq = self._safe_next_seq()
                if seq is not None:
                    mask = sum(1 << i for i in seg.parts)
                    ack_pdu = build_segment_ack_pdu(
                        net_key=self.net_key,
                        iv_index=seg.iv_index,
                        seq=seq,
                        src=self.own_address,
                        dst=seg.src,
                        seq_zero=seg.seq_auth & 0x1FFF,
                        block_ack=mask,
                        ttl=reply_ttl_for_rx(seg.ttl),
                        _k2=self._net_k2,
                        _priv_enc=self._priv_enc,
                        _net_ccm=self._net_ccm,
                        _pdu_codec=self._pdu_codec,
                    )
                    if ack_pdu:
                        self._enqueue_seg_ack(ack_pdu, seg.src)
        for k in expired:
            del self._segs[k]
    def _prune_expired_tx_segs(self, now: float) -> None:
        if not self._tx_segs:
            return
        for tk in [k for k, sess in self._tx_segs.items() if (now - sess.created_at) > _TX_SEG_TTL_S]:
            self._tx_segs.pop(tk, None)
    def _handle_inbound_segment_ack(self, src: int, seq_zero: int, block_ack: int) -> None:
        if not self._tx_segs:
            return
        self._prune_expired_tx_segs(time.monotonic())
        tx_key = (src, seq_zero)
        tx_sess = self._tx_segs.get(tx_key)
        if tx_sess is None:
            return
        full_mask = (1 << len(tx_sess.segments)) - 1
        if block_ack == full_mask:
            self._tx_segs.pop(tx_key, None)
            return
        if 0 <= block_ack < full_mask and tx_sess.retries < 2:
            tx_sess.retries += 1
            for i, seg_pdu in enumerate(tx_sess.segments):
                if not (block_ack & (1 << i)):
                    self._enqueue_seg_ack(seg_pdu, src)
    def build_access_pdus(
        self,
        dst: int,
        access: bytes,
        *,
        seq: int,
        iv_index: int | None = None,
        ttl: int = 7,
        is_dev_key: bool = False,
        dev_key: bytes | None = None,
        aszmic: int = 0,
    ) -> tuple[list[bytes], int]:
        """Build encrypted TX Network PDUs using this decoder's derived network/app keys."""
        if not self.own_address:
            return [], 0
        eff_iv = self.tx_iv_index if iv_index is None else iv_index
        eff_dev = False if is_group_address(dst) else is_dev_key
        dkey = dev_key if dev_key is not None else self.device_keys.get(dst)
        pdus, used = build_access_pdus(
            net_key=self.net_key,
            app_key=None if eff_dev else self.app_key,
            dev_key=dkey if eff_dev else None,
            iv_index=eff_iv,
            seq=seq,
            src=self.own_address,
            dst=dst,
            access=access,
            ttl=ttl,
            aszmic=aszmic,
            _k2=self._net_k2,
            _aid=self.aid,
            _priv_enc=self._priv_enc,
            _net_ccm=self._net_ccm,
            _app_ccm=self._app_ccm,
            _pdu_codec=self._pdu_codec,
        )
        if len(pdus) > 1 and 1 <= dst <= 0x7FFF:
            now = time.monotonic()
            if self._tx_segs:
                self._prune_expired_tx_segs(now)
            tx_key = (dst, seq & 0x1FFF)
            self._tx_segs.pop(tx_key, None)
            while len(self._tx_segs) >= _TX_SEG_CACHE_MAX:
                self._tx_segs.pop(next(iter(self._tx_segs)))
            self._tx_segs[tx_key] = _TxSegSession(segments=tuple(pdus), created_at=now)
        return pdus, used
    def ingest_network_pdu(self, pdu: bytes) -> list[MeshMessage]:
        self._last_dedup_hit = None
        self.stats["pdus"] += 1
        if len(pdu) < 14 or (pdu[0] & 0x7F) != (self._net_k2[0] & 0x7F):
            self.stats["undecryptable"] += 1
            return []
        raw_key = bytes(pdu)
        hit = self._raw_pdu_dedup.get(raw_key)
        if hit is not None:
            del self._raw_pdu_dedup[raw_key]
            self._raw_pdu_dedup[raw_key] = hit
            self._last_dedup_hit = hit
            self.stats["replayed"] += 1
            ack_key = self._raw_pdu_ack_key.get(raw_key)
            if ack_key is not None:
                cached_ack = self._get_completed_rx_ack(ack_key, time.monotonic())
                if cached_ack is not None:
                    self._enqueue_seg_ack(cached_ack)
                else:
                    self._raw_pdu_ack_key.pop(raw_key, None)
            return []
        n = decrypt_network_pdu(
            raw_key,
            self.net_key,
            self.iv_index,
            _k2=self._net_k2,
            _priv_enc=self._priv_enc,
            _ccm=self._net_ccm,
            _pdu_codec=self._pdu_codec,
        )
        if n is None:
            self.stats["undecryptable"] += 1
            return []
        if len(self._raw_pdu_dedup) >= 512:
            evicted = next(iter(self._raw_pdu_dedup))
            self._raw_pdu_dedup.pop(evicted)
            self._raw_pdu_ack_key.pop(evicted, None)
        self._raw_pdu_dedup[raw_key] = (n.src, n.ttl)
        if not n.transport_pdu or n.src == self.own_address:
            return []
        dedup_key = (n.iv_index, n.seq, n.src, n.transport_pdu)
        if n.ctl:
            if (
                n.dst in (self.own_address, self.controller_addr)
                and n.dst != 0
                and len(n.transport_pdu) >= 7
                and (n.transport_pdu[0] & 0x7F) == 0x00
                and dedup_key not in self._net_dedup
            ):
                self._record_net_dedup(dedup_key)
                seq_zero = (_U16_BE.unpack_from(n.transport_pdu, 1)[0] >> 2) & 0x1FFF
                block_ack = _U32_BE.unpack_from(n.transport_pdu, 3)[0]
                self._handle_inbound_segment_ack(n.src, seq_zero, block_ack)
            return []
        if dedup_key in self._net_dedup:
            self.stats["replayed"] += 1
            return []
        lt = n.transport_pdu
        seg, akf, aid = bool(lt[0] & 0x80), bool(lt[0] & 0x40), lt[0] & 0x3F
        if akf and aid != self.aid:
            return []
        if not akf and aid != 0:
            return []
        if not seg:
            if not self._is_fresh_candidate(n.src, n.iv_index, n.seq):
                self.stats["replayed"] += 1
                return []
            msgs = self._finish(n.src, n.dst, n.iv_index, n.seq, akf, lt[1:], 0, n.ttl)
            if msgs:
                self._record_net_dedup(dedup_key)
            return msgs
        if len(lt) < 5:
            return []
        h = (lt[1] << 16) | (lt[2] << 8) | lt[3]
        szmic, seq_zero, seg_o, seg_n = (h >> 23) & 1, (h >> 10) & 0x1FFF, (h >> 5) & 0x1F, h & 0x1F
        if seg_o > seg_n:
            return []
        now = time.monotonic()
        if self._segs:
            self._prune_stale_segments(now)
        key = (n.src, seq_zero)
        s = self._segs.get(key)
        if s is None:
            ack_key = (n.iv_index, n.src, n.dst, seq_zero)
            cached_ack = self._get_completed_rx_ack(ack_key, now)
            if cached_ack is not None:
                self._enqueue_seg_ack(cached_ack)
                while len(self._raw_pdu_ack_key) >= 512:
                    del self._raw_pdu_ack_key[next(iter(self._raw_pdu_ack_key))]
                self._raw_pdu_ack_key[raw_key] = ack_key
                self.stats["replayed"] += 1
                return []
            seq_auth = (n.seq & ~0x1FFF) | seq_zero
            if seq_auth > n.seq:
                seq_auth -= 0x2000
            if seq_auth < 0:
                return []
            if not self._is_fresh_candidate(n.src, n.iv_index, seq_auth):
                self.stats["replayed"] += 1
                return []
            if len(self._segs) >= MAX_SEG_SESSIONS:
                oldest_k = min(self._segs, key=lambda k: self._segs[k].created_at)
                del self._segs[oldest_k]
            s = self._segs[key] = _Seg(
                n.src, n.dst, n.iv_index, seq_auth, akf, aid, szmic, seg_n, n.ttl, created_at=now
            )
        if (
            seg_o > s.seg_n
            or seg_n != s.seg_n
            or akf != s.akf
            or szmic != s.aszmic
            or n.dst != s.dst
            or n.iv_index != s.iv_index
        ):
            return []
        seg_body = lt[4:]
        if seg_o in s.parts:
            return []
        s.parts[seg_o] = seg_body
        s.raw_pdus.append(raw_key)
        if len(s.parts) < s.seg_n + 1:
            return []
        del self._segs[key]
        enc = b"".join(s.parts[i] for i in range(s.seg_n + 1))
        msgs = self._finish(s.src, s.dst, s.iv_index, s.seq_auth, s.akf, enc, s.aszmic, s.ttl)
        if msgs:
            self._record_net_dedup(dedup_key)
            if (
                self.own_address
                and s.dst == self.own_address
                and not is_group_address(s.dst)
                and 1 <= s.src <= 0x7FFF
                and self._next_seq_cb is not None
            ):
                seq = self._safe_next_seq()
                if seq is not None:
                    block_ack = (1 << (s.seg_n + 1)) - 1
                    ack_pdu = build_segment_ack_pdu(
                        net_key=self.net_key,
                        iv_index=s.iv_index,
                        seq=seq,
                        src=self.own_address,
                        dst=s.src,
                        seq_zero=s.seq_auth & 0x1FFF,
                        block_ack=block_ack,
                        ttl=reply_ttl_for_rx(s.ttl),
                        _k2=self._net_k2,
                        _priv_enc=self._priv_enc,
                        _net_ccm=self._net_ccm,
                        _pdu_codec=self._pdu_codec,
                    )
                    if ack_pdu:
                        ack_key = (s.iv_index, s.src, s.dst, s.seq_auth & 0x1FFF)
                        self._store_completed_rx_ack(ack_key, ack_pdu, s.raw_pdus, now)
                        self._enqueue_seg_ack(ack_pdu, s.src)
        return msgs
    def _should_ack_indications(self) -> bool:
        cb = self._ack_indications
        return bool(cb()) if callable(cb) else bool(cb)
    def _finish(
        self,
        src: int,
        dst: int,
        iv: int,
        seq: int,
        akf: bool,
        enc: bytes,
        aszmic: int,
        ttl: int,
    ) -> list[MeshMessage]:
        key = self.app_key if akf else self.device_keys.get(src)
        if key is None:
            return []
        if self._pdu_codec is not None:
            access = decrypt_access(
                key,
                dev=not akf,
                iv_index=iv,
                seq=seq,
                src=src,
                dst=dst,
                enc=enc,
                aszmic=aszmic,
                _pdu_codec=self._pdu_codec,
            )
        else:
            tag = 8 if aszmic else 4
            ccm = self._app_ccm[tag] if akf else _get_ccm(key, tag)
            access = decrypt_access(
                key, dev=not akf, iv_index=iv, seq=seq, src=src, dst=dst, enc=enc, aszmic=aszmic, _ccm=ccm
            )
        if access is None:
            self.stats["undecryptable"] += 1
            return []
        if not self._fresh(src, iv, seq):
            self.stats["replayed"] += 1
            return []
        m = decode_access(src, dst, access)
        if m is None:
            return []
        m.ttl = ttl
        if (
            m.kind == "miot_status"
            and m.data.get("indication")
            and self.controller_addr
            and dst in (0x0001, self.own_address, self.controller_addr)
            and not is_group_address(dst)
            and 1 <= src <= 0x7FFF
            and self._next_seq_cb is not None
            and isinstance(m.data.get("_raw_params"), bytes)
            and self._should_ack_indications()
        ):
            raw_params = m.data["_raw_params"]
            ind_key = (src, m.data["siid"], m.data["piid"])
            now = time.monotonic()
            prev = self._recent_ind_acks.get(ind_key)
            if prev is not None and prev[0] == raw_params and (now - prev[1]) < _IND_ACK_DEDUP_S:
                return [m]
            self._recent_ind_acks.pop(ind_key, None)
            if len(self._recent_ind_acks) >= _IND_ACK_CACHE_MAX:
                self._recent_ind_acks.pop(next(iter(self._recent_ind_acks)))
            self._recent_ind_acks[ind_key] = (raw_params, now)
            seq = self._safe_next_seq()
            if seq is not None:
                ack_access = OP_MIOT_INDICATION_ACK + raw_params
                ack_pdus, _ = self.build_access_pdus(
                    src,
                    ack_access,
                    seq=seq,
                    iv_index=iv,
                    ttl=reply_ttl_for_rx(ttl),
                )
                for apdu in ack_pdus:
                    self._enqueue_seg_ack(apdu, src)
        return [m]


class ProxyAssembler:
    """Reassemble GATT Proxy PDUs (SAR header byte: 2 bit SAR, 6 bit message type)."""

    __slots__ = ("_buf", "_started_at", "_type")
    MAX = 1024

    def __init__(self) -> None:
        self._type = -1
        self._buf = bytearray()
        self._started_at = 0.0

    def reset(self) -> None:
        self._type = -1
        self._buf.clear()
        self._started_at = 0.0

    def feed(self, chunk: bytes) -> tuple[int, bytes] | None:
        """Return ``(message_type, payload)`` once a message is complete."""
        if not chunk:
            return None
        if self._type != -1 and self._started_at > 0.0 and (time.monotonic() - self._started_at) > PROXY_SAR_TIMEOUT_S:
            self.reset()
        b0 = chunk[0]
        sar, mtype = b0 >> 6, b0 & 0x3F
        if sar == 0:
            if self._type != -1:
                self.reset()
            return mtype, chunk[1:] if type(chunk) is bytes else bytes(chunk[1:])
        if sar == 1:
            body = memoryview(chunk)[1:]
            if len(body) > self.MAX:
                self.reset()
                return None
            self._type = mtype
            self._buf.clear()
            self._buf.extend(body)
            self._started_at = time.monotonic()
            return None
        if self._type != mtype or not self._buf:
            if self._type != -1:
                self.reset()
            return None
        if len(self._buf) + len(chunk) - 1 > self.MAX:
            self.reset()
            return None
        self._buf.extend(memoryview(chunk)[1:])
        if sar == 3:
            out = bytes(self._buf)
            self.reset()
            return mtype, out
        return None
