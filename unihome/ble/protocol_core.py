"""Shared pure-Python Bluetooth Mesh & Xiaomi MiBeacon protocol primitives.

Zero-dependency core (stdlib + optional ``cryptography``) kept byte-identical
across UniHome, ESPHome Xiaomi Mesh, and XiaomiHub so KDF, SAR framing, MIoT
value/color codecs, and MiBeacon frame helpers stay 100% consistent.
"""
from __future__ import annotations

import functools
import math
import struct
from typing import Any

from unihome.core.native import get_native_core

_NATIVE = get_native_core()
_AES_ECB_FN = _NATIVE.aes_ecb
_AES_CMAC_FN = _NATIVE.aes_cmac
_MESH_S1_FN = _NATIVE.py_mesh_s1
_MESH_K1_FN = _NATIVE.py_mesh_k1
_MESH_K2_FN = _NATIVE.py_mesh_k2
_MESH_K3_FN = _NATIVE.py_mesh_k3
_MESH_K4_FN = _NATIVE.py_mesh_k4
_DERIVE_ID_KEY_FN = _NATIVE.py_derive_identity_key
_DERIVE_BCN_KEY_FN = _NATIVE.py_derive_beacon_key
_VERIFY_BCN_FN = _NATIVE.verify_secure_network_beacon
_SAR_ENCODE_FN = _NATIVE.sar_encode
_RGB_TO_HSL16_FN = _NATIVE.rgb_to_hsl16
_IS_PH_BKEY_FN = _NATIVE.is_placeholder_beaconkey
_EXPAND_BKEY_FN = _NATIVE.expand_legacy_beaconkey
_PARSE_MIBEACON_OBJS_FN = _NATIVE.parse_mibeacon_objects

XIAOMI_COMPANY_ID = 0x038F
XIAOMI_COMPANY_LE = b"\x8f\x03"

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

OP_LIGHT_HSL_SET = b"\x82\x76"
OP_LIGHT_HSL_SET_UNACK = b"\x82\x77"

MESH_GROUP_ADDR_MIN = 0xC000
MESH_GROUP_ADDR_MAX = 0xFEFF

LEGACY_MIBEACON_KEY_PAD = b"\x8d\x3d\x3c\x97"

_PLACEHOLDER_BKEY_BYTES = frozenset({b"\x00" * 12, b"\xff" * 12, b"\x00" * 16, b"\xff" * 16})
_PLACEHOLDER_BKEY_STRS = frozenset({"0" * 24, "f" * 24, "0" * 32, "f" * 32})

_ST_I8 = struct.Struct("<b")
_ST_U8 = struct.Struct("<B")
_ST_U16_LE = struct.Struct("<H")
_ST_I16_LE = struct.Struct("<h")
_ST_U32_LE = struct.Struct("<I")
_ST_I32_LE = struct.Struct("<i")
_ST_F32_LE = struct.Struct("<f")
_ST_U32_BE = struct.Struct(">I")
_ST_3HB_LE = struct.Struct("<HHHB")
_ST_TLV_LE = struct.Struct("<HB")
_ST_NONCE_MB_V4 = struct.Struct("<6sH4B")
_ST_NONCE_MB_V2 = struct.Struct("<HHB3B5s")

_INT_SPECS: dict[str, tuple[struct.Struct, int, int]] = {
    "uint8": (_ST_U8, 0, 255),
    "int8": (_ST_I8, -128, 127),
    "uint16": (_ST_U16_LE, 0, 65535),
    "int16": (_ST_I16_LE, -32768, 32767),
    "uint32": (_ST_U32_LE, 0, 0xFFFFFFFF),
    "int32": (_ST_I32_LE, -0x80000000, 0x7FFFFFFF),
}
_TYPED_INT_SPECS: dict[str, tuple[struct.Struct, int, int]] = {
    "uint8": (_ST_U32_LE, 0, 255),
    "int8": (_ST_I32_LE, -128, 127),
    "uint16": (_ST_U32_LE, 0, 65535),
    "int16": (_ST_I32_LE, -32768, 32767),
    "uint32": (_ST_U32_LE, 0, 0xFFFFFFFF),
    "int32": (_ST_I32_LE, -0x80000000, 0x7FFFFFFF),
}
_DECODE_INT_SPECS: dict[str, struct.Struct] = {
    "uint8": _ST_U8,
    "int8": _ST_I8,
    "uint16": _ST_U16_LE,
    "int16": _ST_I16_LE,
    "uint32": _ST_U32_LE,
    "int32": _ST_I32_LE,
}

def has_crypto() -> bool:
    """Return True — native Rust crypto in ``unihome_core`` is always required and active."""
    return _NATIVE is not None


def _as_byteslike(raw: bytes | bytearray | memoryview) -> bytes | bytearray | memoryview:
    return raw if isinstance(raw, (bytes, bytearray, memoryview)) else bytes(raw)


def aes_ecb(
    key: bytes,
    block: bytes,
    *,
    cipher_obj: Any = None,
    encryptor_obj: Any = None,
) -> bytes:
    """Encrypt a 16-byte block (or multi-block buffer) using Rust AES-128-ECB."""
    del cipher_obj, encryptor_obj
    return _AES_ECB_FN(_as_byteslike(key), _as_byteslike(block))


def aes_cmac(key: bytes, msg: bytes, *, _aes_alg: Any = None) -> bytes:
    """Compute AES-128-CMAC using Rust ``unihome_core``."""
    del _aes_alg
    return _AES_CMAC_FN(_as_byteslike(key), _as_byteslike(msg))


@functools.lru_cache(maxsize=32)
def _s1_cached(m: bytes) -> bytes:
    return _MESH_S1_FN(m)


def s1(m: bytes) -> bytes:
    """SIG Mesh ``s1`` salt generation function (Section 3.8.2.4)."""
    return _s1_cached(m if type(m) is bytes else bytes(m))


def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    """SIG Mesh ``k1`` derivation function (Section 3.8.2.5)."""
    return _MESH_K1_FN(_as_byteslike(n), _as_byteslike(salt), _as_byteslike(p))


def k2(net_key: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Derive ``(NID, EncryptionKey, PrivacyKey)`` from 16-byte ``NetKey`` (Section 3.8.2.6)."""
    return _MESH_K2_FN(_as_byteslike(net_key), _as_byteslike(p))


def k3(net_key: bytes) -> bytes:
    """Derive 8-byte ``NetworkID`` from 16-byte ``NetKey`` (Section 3.8.2.7)."""
    return _MESH_K3_FN(_as_byteslike(net_key))


def k4(app_key: bytes) -> int:
    """Derive 6-bit ``AID`` from 16-byte ``AppKey`` (Section 3.8.2.8)."""
    return int(_MESH_K4_FN(_as_byteslike(app_key)))


def derive_identity_key(net_key: bytes) -> bytes:
    """Derive 16-byte ``IdentityKey`` for Node Identity matching (Section 3.8.6.3.2)."""
    return _DERIVE_ID_KEY_FN(_as_byteslike(net_key))


def derive_beacon_key(net_key: bytes) -> bytes:
    """Derive 16-byte ``BeaconKey`` for Secure Network Beacon authentication (Section 3.8.6.3.1)."""
    return _DERIVE_BCN_KEY_FN(_as_byteslike(net_key))


def verify_secure_network_beacon(
    beacon: bytes,
    network_id: bytes,
    beacon_key: bytes,
) -> dict[str, Any] | None:
    """Verify a 22-byte Secure Network Beacon (``0x01 | flags | net_id[8] | iv_index[4] | auth[8]``)."""
    res = _VERIFY_BCN_FN(
        _as_byteslike(beacon),
        _as_byteslike(network_id),
        _as_byteslike(beacon_key),
    )
    if res is None:
        return None
    flags, iv_index = res
    return {
        "flags": flags,
        "key_refresh": bool(flags & 0x01),
        "iv_update": bool(flags & 0x02),
        "iv_index": iv_index,
    }


def sar_encode(msg_type: int, payload: bytes, mtu: int = 23) -> list[bytes]:
    """Split a Proxy PDU into GATT Proxy SAR chunks (Section 6.3.1)."""
    return _SAR_ENCODE_FN(int(msg_type) & 0x3F, _as_byteslike(payload), int(mtu))


def is_group_address(addr: int) -> bool:
    """Return True when ``addr`` is a SIG Mesh group address (``0xC000..0xFEFF``)."""
    if isinstance(addr, bool):
        return False
    try:
        val = int(addr)
    except (TypeError, ValueError, OverflowError):
        return False
    return MESH_GROUP_ADDR_MIN <= val <= MESH_GROUP_ADDR_MAX


def parse_mesh_address(raw: object, *, allow_group: bool = False) -> int:
    """Parse a Mesh unicast (``0x0001..0x7FFF``) or group (``0xC000..0xFEFF``) address; return ``0`` if invalid."""
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        if not s:
            return 0
        try:
            val = int(s, 16) if (s.startswith("0x") or any(ch in s for ch in "abcdef")) else int(s, 10)
        except ValueError:
            return 0
    else:
        return 0
    if 1 <= val <= 0x7FFF:
        return val
    if allow_group and is_group_address(val):
        return val
    return 0


def mesh_values_match(
    reported: object,
    target: object,
    *,
    category: str = "",
    piid: int = 0,
) -> bool:
    """Return True when a reported Mesh property state satisfies a target write."""
    if reported is None:
        return False
    if isinstance(target, bool):
        if isinstance(reported, bool):
            return reported is target
        if isinstance(reported, (int, float)) and not isinstance(reported, bool) and reported in (0, 1):
            return bool(reported) is target
        return False
    if isinstance(target, (int, float)) and not isinstance(target, bool):
        if isinstance(reported, bool) or not isinstance(reported, (int, float)):
            return False
        try:
            tf = float(target)
            rf = float(reported)
        except OverflowError:
            return False
        if not (math.isfinite(tf) and math.isfinite(rf)):
            return False
        if rf == tf:
            return True
        if category in ("light", "dimmer", "cct_light", "rgb_light"):
            if piid == 2:
                return abs(rf - tf) <= max(2.0, abs(tf) * 0.02)
            if piid == 3:
                return abs(rf - tf) <= 50.0
            if piid == 4:
                ti = int(tf) & 0xFFFFFF
                ri = int(rf) & 0xFFFFFF
                return max(
                    abs(((ri >> 16) & 0xFF) - ((ti >> 16) & 0xFF)),
                    abs(((ri >> 8) & 0xFF) - ((ti >> 8) & 0xFF)),
                    abs((ri & 0xFF) - (ti & 0xFF)),
                ) <= 8
        if isinstance(target, float) or isinstance(reported, float):
            return abs(rf - tf) <= 0.1
        return False
    return reported == target


def rgb_to_hsl16(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Convert 8-bit ``(r, g, b)`` into SIG Mesh ``(hue16, sat16, light16)``."""
    return _RGB_TO_HSL16_FN(
        max(0, min(255, int(r))),
        max(0, min(255, int(g))),
        max(0, min(255, int(b))),
    )


def hsl16_to_rgb(hue16: int, sat16: int, light16: int) -> tuple[int, int, int]:
    """Convert SIG Mesh ``(hue16, sat16, light16)`` into 8-bit ``(r, g, b)``."""
    import colorsys

    h = (int(hue16) & 0xFFFF) / 65536.0
    s = max(0, min(65535, int(sat16))) / 65535.0
    lv = max(0, min(65535, int(light16))) / 65535.0
    r, g, b = colorsys.hls_to_rgb(h, lv, s)
    return (
        max(0, min(255, round(r * 255.0))),
        max(0, min(255, round(g * 255.0))),
        max(0, min(255, round(b * 255.0))),
    )


def rgb24_to_hsl16(rgb24: int) -> tuple[int, int, int]:
    """Convert packed 24-bit ``0xRRGGBB`` into SIG Mesh ``(hue16, sat16, light16)``."""
    v = int(rgb24) & 0xFFFFFF
    return rgb_to_hsl16((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)


def hsl16_to_rgb24(hue16: int, sat16: int, light16: int) -> int:
    """Convert SIG Mesh ``(hue16, sat16, light16)`` into packed 24-bit ``0xRRGGBB``."""
    r, g, b = hsl16_to_rgb(hue16, sat16, light16)
    return (r << 16) | (g << 8) | b


def encode_hsl_set(
    lightness: int,
    hue: int,
    saturation: int,
    tid: int,
    *,
    ack: bool = True,
) -> bytes:
    """Encode SIG Mesh ``Light HSL Set`` (``0x8276``) or ``Light HSL Set Unacknowledged`` (``0x8277``)."""
    op = OP_LIGHT_HSL_SET if ack else OP_LIGHT_HSL_SET_UNACK
    return op + _ST_3HB_LE.pack(
        max(0, min(65535, int(lightness))),
        int(hue) & 0xFFFF,
        max(0, min(65535, int(saturation))),
        tid & 0xFF,
    )


def encode_miot_value(fmt: str, value: Any, *, strict: bool = False) -> bytes | None:
    """Encode a MIoT property value into compact little-endian wire bytes."""
    f = (fmt or "").strip().lower()
    if strict:
        if f == "string":
            return str(value).encode("utf-8")[:64]
        if f == "bool":
            return b"\x01" if value else b"\x00"
        if f == "float":
            if isinstance(value, bool):
                raise ValueError(f"non-finite float value: {value!r}")
            try:
                fv = float(value)
                if not math.isfinite(fv):
                    raise ValueError(f"non-finite float value: {value!r}")
                return _ST_F32_LE.pack(fv)
            except (TypeError, ValueError, OverflowError, struct.error) as exc:
                raise ValueError(f"invalid float32 value: {value!r}") from exc
        spec = _INT_SPECS.get(f)
        if spec is None:
            raise KeyError(fmt)
        return spec[0].pack(value)
    if not f:
        if isinstance(value, bool):
            f = "bool"
        elif isinstance(value, int):
            f = (
                "uint8"
                if 0 <= value <= 255
                else ("uint16" if 0 <= value <= 65535 else ("uint32" if 0 <= value <= 0xFFFFFFFF else "int32"))
            )
        elif isinstance(value, float):
            f = "float"
        elif isinstance(value, str):
            f = "string"
    try:
        if f == "bool":
            return b"\x01" if bool(value) else b"\x00"
        spec = _INT_SPECS.get(f)
        if spec is not None:
            st, lo, hi = spec
            return st.pack(max(lo, min(hi, int(value))))
        if f == "float":
            fv = float(value)
            return _ST_F32_LE.pack(fv) if math.isfinite(fv) else None
        if f == "string":
            return str(value).encode("utf-8")[:64]
        if f == "hex":
            return bytes.fromhex(str(value).strip())[:64]
    except (TypeError, ValueError, OverflowError, struct.error):
        return None
    return None


def _parse_miot_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes")
    return bool(value)


def encode_miot_typed_value(
    fmt: str,
    value: Any,
    *,
    strict_float: bool = False,
) -> tuple[bytes, int] | None:
    """Encode a MIoT value as ``(4B+ LE bytes, miot_type)`` for ``miot_payload_t``."""
    f = (fmt or "").strip().lower()
    if not f:
        if isinstance(value, bool):
            f = "bool"
        elif isinstance(value, int):
            f = "int32" if value < 0 else "uint32"
        elif isinstance(value, float):
            f = "float"
        elif isinstance(value, str):
            f = "string"
        else:
            return None
    try:
        if f == "bool":
            return (
                (b"\x01\x00\x00\x00" if _parse_miot_bool(value) else b"\x00\x00\x00\x00"),
                MIOT_TYPE_BOOL,
            )
        spec = _TYPED_INT_SPECS.get(f)
        if spec is not None:
            st, lo, hi = spec
            return st.pack(max(lo, min(hi, int(value)))), MIOT_TYPE_NUMBER
        if f == "float":
            fv = float(value)
            if not math.isfinite(fv):
                if strict_float:
                    raise ValueError(f"non-finite float value: {value!r}")
                return None
            return _ST_F32_LE.pack(fv), MIOT_TYPE_FLOAT
        if f == "hex":
            raw = (
                bytes(value)[:64]
                if isinstance(value, (bytes, bytearray, memoryview))
                else bytes.fromhex(str(value).strip())[:64]
            )
            return (raw.ljust(4, b"\x00") if len(raw) < 4 else raw), MIOT_TYPE_STRING
        raw = str(value).encode("utf-8")[:64]
        return (raw.ljust(4, b"\x00") if len(raw) < 4 else raw), MIOT_TYPE_STRING
    except (TypeError, ValueError, OverflowError, struct.error):
        if strict_float:
            raise
        return None


def decode_miot_value(
    fmt: str,
    raw: bytes,
    *,
    miot_type: int | None = None,
    strict_len: bool = True,
) -> Any:
    """Decode little-endian Xiaomi MIoT wire bytes into a typed Python value."""
    if not raw:
        return None
    raw = raw if isinstance(raw, (bytes, bytearray)) else bytes(raw)
    f = (fmt or "").strip().lower()
    if not f and miot_type is not None:
        if miot_type == MIOT_TYPE_BOOL:
            f = "bool"
        elif miot_type == MIOT_TYPE_FLOAT:
            f = "float"
        elif miot_type == MIOT_TYPE_STRING:
            f = "string"
        elif miot_type == MIOT_TYPE_NUMBER and len(raw) >= 4:
            f = "uint32"
    try:
        if f == "bool":
            return bool(raw[0] != 0)
        spec = _DECODE_INT_SPECS.get(f)
        if spec is not None:
            if len(raw) >= spec.size:
                return spec.unpack_from(raw, 0)[0]
            if strict_len:
                return None
        elif f == "float":
            if len(raw) >= 4:
                fv = _ST_F32_LE.unpack_from(raw, 0)[0]
                return round(fv, 4) if math.isfinite(fv) else None
            if strict_len:
                return None
        elif f == "string":
            return raw.decode("utf-8", "replace").rstrip("\x00")
        elif f == "hex":
            return raw.hex()
    except struct.error:
        return None
    n = len(raw)
    if n == 1:
        return raw[0]
    if n == 2:
        return _ST_U16_LE.unpack_from(raw, 0)[0]
    if n == 4:
        return _ST_U32_LE.unpack_from(raw, 0)[0]
    return raw.hex()


def encode_miot_get_property(siid: int, piid: int) -> bytes:
    """Encode Xiaomi ``0xC1038F`` MIoT Get Property payload."""
    return OP_MIOT_GET + bytes((siid & 0xFF, piid & 0xFF))


def encode_miot_set_property(
    siid: int,
    piid: int,
    value: bytes,
    *,
    ack: bool = True,
    tid: int | None = None,
    miot_type: int | None = MIOT_TYPE_NUMBER,
    pad_to_4: bool = True,
    omit_tail_when_no_tid: bool = True,
) -> bytes:
    """Encode Xiaomi ``0xC3038F``/``0xC4038F`` MIoT Set Property payload."""
    op = OP_MIOT_SET if ack else OP_MIOT_SET_UNACK
    raw_val = value if type(value) is bytes else bytes(value)
    if miot_type is None:
        val_b = (raw_val.ljust(4, b"\x00") if len(raw_val) < 4 else raw_val) if pad_to_4 else raw_val
        tail = bytes((tid & 0xFF,)) if tid is not None else b""
        return op + bytes((siid & 0xFF, piid & 0xFF)) + val_b + tail
    val4 = raw_val.ljust(4, b"\x00") if (pad_to_4 and len(raw_val) < 4) else raw_val
    if tid is None and len(val4) == 4 and pad_to_4 and omit_tail_when_no_tid:
        return op + bytes((siid & 0xFF, piid & 0xFF)) + val4
    t = 0 if tid is None else (tid & 0xFF)
    return op + bytes((siid & 0xFF, piid & 0xFF)) + val4 + bytes((t, miot_type & 0x03))


def encode_miot_action(
    siid: int,
    aiid: int,
    tid: int,
    in_bytes: bytes = b"",
    *,
    tid_after: bool = True,
) -> bytes:
    """Encode Xiaomi ``0xCA038F`` MIoT Action payload."""
    hdr = OP_MIOT_ACTION + bytes((siid & 0xFF, aiid & 0xFF))
    in_b = in_bytes if type(in_bytes) is bytes else bytes(in_bytes)
    if tid_after:
        return hdr + in_b + bytes((tid & 0xFF,))
    return hdr + bytes((tid & 0xFF,)) + in_b


def is_placeholder_beaconkey(raw: str | bytes | bytearray | memoryview | None) -> bool:
    """Return True if ``raw`` is an all-zero or all-F placeholder Xiaomi BeaconKey."""
    if raw is None:
        return False
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in _PLACEHOLDER_BKEY_STRS:
            return True
        try:
            raw_b = bytes.fromhex(s)
        except ValueError:
            return False
        return bool(_IS_PH_BKEY_FN(raw_b))
    return bool(_IS_PH_BKEY_FN(_as_byteslike(raw)))


def expand_legacy_beaconkey(beaconkey: bytes, *, strict: bool = False) -> bytes:
    """Expand a 12-byte MiBeacon v2/v3 token into a 16-byte AES key."""
    return _EXPAND_BKEY_FN(_as_byteslike(beaconkey), bool(strict))


def build_mibeacon_v4_nonce(
    mac_le: bytes,
    pdid: int,
    frame_cnt: int,
    ext0: int,
    ext1: int,
    ext2: int,
) -> bytes:
    """Build the 13-byte AES-CCM nonce for MiBeacon v4/v5."""
    mac_b = mac_le if type(mac_le) is bytes else bytes(mac_le)
    return _ST_NONCE_MB_V4.pack(mac_b, pdid & 0xFFFF, frame_cnt & 0xFF, ext0 & 0xFF, ext1 & 0xFF, ext2 & 0xFF)


def build_mibeacon_v2_nonce(
    frame_ctrl: int,
    pdid: int,
    frame_cnt: int,
    ext0: int,
    ext1: int,
    ext2: int,
    mac_le: bytes,
) -> bytes:
    """Build the 13-byte AES-CCM CTR nonce for legacy MiBeacon v2/v3."""
    mac_b = mac_le[:5] if type(mac_le) is bytes else bytes(mac_le[:5])
    return _ST_NONCE_MB_V2.pack(
        frame_ctrl & 0xFFFF,
        pdid & 0xFFFF,
        frame_cnt & 0xFF,
        ext0 & 0xFF,
        ext1 & 0xFF,
        ext2 & 0xFF,
        mac_b,
    )


def parse_mibeacon_objects(
    plaintext: bytes,
    *,
    stop_on_zero_len: bool = True,
) -> list[tuple[int, bytes]]:
    """Decode TLV objects ``[eid:u16le][len:u8][data:len]`` from decrypted MiBeacon plaintext."""
    return _PARSE_MIBEACON_OBJS_FN(_as_byteslike(plaintext), bool(stop_on_zero_len))


__all__ = [
    "LEGACY_MIBEACON_KEY_PAD",
    "MESH_GROUP_ADDR_MAX",
    "MESH_GROUP_ADDR_MIN",
    "MIOT_TYPE_BOOL",
    "MIOT_TYPE_FLOAT",
    "MIOT_TYPE_NUMBER",
    "MIOT_TYPE_STRING",
    "OP_LIGHT_HSL_SET",
    "OP_LIGHT_HSL_SET_UNACK",
    "OP_MIOT_ACTION",
    "OP_MIOT_ACTION_ACK",
    "OP_MIOT_EVENT",
    "OP_MIOT_EVENT_IND",
    "OP_MIOT_GET",
    "OP_MIOT_INDICATION",
    "OP_MIOT_INDICATION_ACK",
    "OP_MIOT_SET",
    "OP_MIOT_SET_UNACK",
    "OP_MIOT_STATUS",
    "XIAOMI_COMPANY_ID",
    "XIAOMI_COMPANY_LE",
    "aes_cmac",
    "aes_ecb",
    "build_mibeacon_v2_nonce",
    "build_mibeacon_v4_nonce",
    "decode_miot_value",
    "derive_beacon_key",
    "derive_identity_key",
    "encode_hsl_set",
    "encode_miot_action",
    "encode_miot_get_property",
    "encode_miot_set_property",
    "encode_miot_typed_value",
    "encode_miot_value",
    "expand_legacy_beaconkey",
    "has_crypto",
    "hsl16_to_rgb",
    "hsl16_to_rgb24",
    "is_group_address",
    "is_placeholder_beaconkey",
    "k1",
    "k2",
    "k3",
    "k4",
    "mesh_values_match",
    "parse_mesh_address",
    "parse_mibeacon_objects",
    "rgb24_to_hsl16",
    "rgb_to_hsl16",
    "s1",
    "sar_encode",
    "verify_secure_network_beacon",
]
