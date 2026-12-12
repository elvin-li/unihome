"""Xiaomi MiBeacon (service data UUID 0xFE95) frame parser and decryptor.

Wire layout (little endian)::

    frame_ctrl u16 | product_id u16 | frame_cnt u8 | [mac 6] | [capability 1(+1)] | object/payload

``frame_ctrl`` bits: 3 encrypted, 4 MAC present, 5 capability present, 6 object
present, 7 mesh, 8 registered, 9 solicited, 10-11 auth mode, 12-15 version.

Encryption:

* v4/v5: AES-128-CCM, 4 byte tag, AAD ``0x11``. Nonce is
  ``mac_le(6) | product_id(2) | frame_cnt(1) | ext_cnt(3)``. The tail of the
  payload is ``ext_cnt(3) | tag(4)``.
* v2/v3 ("legacy"): AES-128-CCM keystream without a verified tag. Nonce is
  ``frame_ctrl(2) | product_id(2) | frame_cnt(1) | ext_cnt(3) | mac_le[:5]``.
  The payload tail is ``ext_cnt(3) | 1 trailing byte``. Because nothing
  authenticates the result, a wrong key yields garbage; callers must sanity
  check the decoded objects.

The decrypted plaintext is a list of objects ``eid u16 | len u8 | data``.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from unihome.core.values import accepts

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

FE95_UUID128 = "0000fe95-0000-1000-8000-00805f9b34fb"

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_MAX_FRAME = 256
_MAX_CACHE = 256
_MAX_MAC_CACHE = 512

_HDR_STRUCT = struct.Struct("<HHB")
_U16_LE = struct.Struct("<H")
_OBJ_STRUCT = struct.Struct("<HB")
_NONCE_V4 = struct.Struct("<6sH4B")
_NONCE_V2 = struct.Struct("<HHB3B5s")

# the 4 bytes Xiaomi inserts when a 12 byte token is expanded to a legacy beacon key
_LEGACY_KEY_PAD = bytes.fromhex("8d3d3c97")
_CCM_CACHE: dict[bytes, AESCCM] = {}
_AES_ALG_CACHE: dict[bytes, Any] = {}
_MAC_LE_TO_STR: dict[bytes, str] = {}
_MAC_BE_TO_STR: dict[bytes, str] = {}
_MAC_STR_CACHE: dict[str, tuple[str, bytes]] = {}
_MAC_BE_CACHE: dict[str, tuple[str, bytes]] = {}
_PLACEHOLDER_BYTES = frozenset({b"\x00" * 12, b"\xff" * 12, b"\x00" * 16, b"\xff" * 16})
_PLACEHOLDER_STRS = frozenset({"0" * 24, "f" * 24, "0" * 32, "f" * 32})
_CIPHER_CLS: Any = None
_MODES_MOD: Any = None


def _get_ccm(bindkey: bytes) -> AESCCM:
    ccm = _CCM_CACHE.get(bindkey)
    if ccm is None:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        if len(_CCM_CACHE) >= _MAX_CACHE:
            _CCM_CACHE.pop(next(iter(_CCM_CACHE)))
        ccm = AESCCM(bindkey, tag_length=4)
        _CCM_CACHE[bindkey] = ccm
    return ccm


def _get_aes_alg(key: bytes) -> Any:
    alg = _AES_ALG_CACHE.get(key)
    if alg is None:
        from cryptography.hazmat.primitives.ciphers import algorithms

        if len(_AES_ALG_CACHE) >= _MAX_CACHE:
            _AES_ALG_CACHE.pop(next(iter(_AES_ALG_CACHE)))
        alg = algorithms.AES(key)
        _AES_ALG_CACHE[key] = alg
    return alg


class MiBeaconError(ValueError):
    """Frame is malformed or cannot be decrypted."""


@dataclass(frozen=True, slots=True)
class MiBeaconFrame:
    version: int
    frame_ctrl: int
    product_id: int
    frame_cnt: int
    mac: str                  # "AA:BB:CC:DD:EE:FF", upper case
    encrypted: bool
    has_object: bool
    is_mesh: bool
    registered: bool
    auth_mode: int
    capability: int | None
    payload: bytes            # ciphertext (or plaintext objects) incl. tail
    raw: bytes
    mesh_info: int = 0        # v5 mesh trailer (2 bytes), 0 if absent
    _mac_le: bytes = field(default=b"", repr=False, compare=False)

    @property
    def mac_le(self) -> bytes:
        if self._mac_le:
            return self._mac_le
        m = self.mac
        if len(m) == 17 and m[2] == ":" and " " not in m:
            try:
                return bytes.fromhex(m.replace(":", ""))[::-1]
            except ValueError:
                pass
        return mac_to_bytes(m)[::-1]

    @property
    def mesh_state(self) -> int:
        """Mesh provisioning state bits (0=unprovisioned, 1=provisioning, 2=provisioned)."""
        return (self.mesh_info >> 2) & 0x03 if self.is_mesh and self.version == 5 else 0

    @property
    def mesh_unprovisioned(self) -> bool:
        if not (self.is_mesh and self.version == 5) or self.registered:
            return False
        if (self.mesh_info & 0xFFFC) == 0:
            return True
        return not self.encrypted and ((self.mesh_info >> 2) & 0x03) == 0

    @property
    def mesh_version(self) -> int:
        """Mesh generation advertised by a v5 mesh frame (0 when not a mesh frame)."""
        return (self.mesh_info >> 4) & 0x0F if self.is_mesh else 0


@dataclass(frozen=True, slots=True)
class MiBeaconObject:
    eid: int
    data: bytes


@lru_cache(maxsize=512)
def try_normalize_mac(mac: str) -> str:
    """Return normalized upper-case colon MAC or ``""`` if invalid (propagates ``AttributeError`` on non-``str``)."""
    m = mac.strip()
    if _MAC_RE.fullmatch(m):
        return m.replace("-", ":").upper()
    clean = m.replace(":", "").replace("-", "")
    if len(clean) == 12:
        try:
            int(clean, 16)
        except ValueError:
            return ""
        return ":".join(clean[i:i + 2] for i in range(0, 12, 2)).upper()
    return ""


@lru_cache(maxsize=512)
def normalize_mac(mac: str) -> str:
    norm = try_normalize_mac(mac)
    if not norm:
        raise ValueError("invalid MAC address")
    return norm


def is_mac(value: str) -> bool:
    return accepts(normalize_mac, value)


def mac_to_bytes(mac: str) -> bytes:
    return bytes.fromhex(normalize_mac(mac).replace(":", ""))


def mac_str_from_le(raw6: bytes) -> str:
    """Convert 6 little-endian MAC bytes into ``"AA:BB:CC:DD:EE:FF"`` using a bounded cache."""
    mac = _MAC_LE_TO_STR.get(raw6)
    if mac is None:
        key = bytes(raw6)
        mac = key[::-1].hex(":").upper()
        if len(_MAC_LE_TO_STR) >= _MAX_MAC_CACHE:
            _MAC_LE_TO_STR.pop(next(iter(_MAC_LE_TO_STR)))
        _MAC_LE_TO_STR[key] = mac
    return mac


def mac_str_from_be(raw6: bytes) -> str:
    """Convert 6 big-endian MAC bytes into ``"AA:BB:CC:DD:EE:FF"`` using a bounded cache."""
    mac = _MAC_BE_TO_STR.get(raw6)
    if mac is None:
        key = bytes(raw6)
        mac = key.hex(":").upper()
        if len(_MAC_BE_TO_STR) >= _MAX_MAC_CACHE:
            _MAC_BE_TO_STR.pop(next(iter(_MAC_BE_TO_STR)))
        _MAC_BE_TO_STR[key] = mac
    return mac


def resolve_mac_be(mac: str) -> tuple[str, bytes]:
    """Return ``(normalized_mac, big_endian_6_bytes)`` or ``("", b"")`` if invalid."""
    if not mac:
        return "", b""
    cached = _MAC_BE_CACHE.get(mac)
    if cached is not None:
        return cached
    norm = try_normalize_mac(mac)
    if not norm:
        return "", b""
    mac_be = bytes.fromhex(norm.replace(":", ""))
    if len(_MAC_BE_CACHE) >= _MAX_MAC_CACHE:
        _MAC_BE_CACHE.pop(next(iter(_MAC_BE_CACHE)))
    _MAC_BE_CACHE[mac] = (norm, mac_be)
    return norm, mac_be


def _mac_str_and_le(fallback_mac: str) -> tuple[str, bytes]:
    cached = _MAC_STR_CACHE.get(fallback_mac)
    if cached is not None:
        return cached
    norm = normalize_mac(fallback_mac)
    mac_le = bytes.fromhex(norm.replace(":", ""))[::-1]
    if len(_MAC_STR_CACHE) >= _MAX_MAC_CACHE:
        _MAC_STR_CACHE.pop(next(iter(_MAC_STR_CACHE)))
    _MAC_STR_CACHE[fallback_mac] = (norm, mac_le)
    return norm, mac_le


def parse_frame(raw: bytes, fallback_mac: str = "") -> MiBeaconFrame:
    """Parse FE95 service data. Raises :class:`MiBeaconError` when malformed."""
    if len(raw) < 5 or len(raw) > _MAX_FRAME:
        raise MiBeaconError("bad length")
    fctrl, pid, cnt = _HDR_STRUCT.unpack_from(raw, 0)
    version = (fctrl >> 12) & 0x0F
    if version < 2:
        raise MiBeaconError("unsupported version")
    encrypted = bool(fctrl & 0x0008)
    has_mac = bool(fctrl & 0x0010)
    has_cap = bool(fctrl & 0x0020)
    has_obj = bool(fctrl & 0x0040)
    is_mesh = bool(fctrl & 0x0080)
    pos = 5
    if has_mac:
        if len(raw) < pos + 6:
            raise MiBeaconError("truncated mac")
        mac_le = raw[pos:pos + 6]
        mac = mac_str_from_le(mac_le)
        pos += 6
    elif fallback_mac:
        try:
            mac, mac_le = _mac_str_and_le(fallback_mac)
        except ValueError:
            raise MiBeaconError("no mac") from None
    else:
        raise MiBeaconError("no mac")
    capability: int | None = None
    if has_cap:
        if len(raw) < pos + 1:
            raise MiBeaconError("truncated capability")
        capability = raw[pos]
        pos += 1
        if ((capability >> 3) & 0x03) == 3:
            if len(raw) < pos + 2:
                raise MiBeaconError("truncated capability bond")
            pos += 2
        if capability & 0x20:  # IO capability follows (2 bytes in v4+, 1 byte in v2/v3)
            io_len = 2 if version >= 4 else 1
            if len(raw) < pos + io_len:
                raise MiBeaconError("truncated capability io")
            pos += io_len
    end = len(raw)
    mesh_info = 0
    if version == 5 and is_mesh and end - pos >= 2:
        mesh_info = _U16_LE.unpack_from(raw, end - 2)[0]
        end -= 2
    return MiBeaconFrame(
        version=version, frame_ctrl=fctrl, product_id=pid, frame_cnt=cnt, mac=mac,
        encrypted=encrypted, has_object=has_obj, is_mesh=is_mesh,
        registered=bool(fctrl & 0x0100), auth_mode=(fctrl >> 10) & 0x03,
        capability=capability, payload=raw[pos:end], raw=raw, mesh_info=mesh_info,
        _mac_le=mac_le,
    )


def expand_legacy_key(key: bytes) -> bytes:
    """Turn a 12 byte token into the 16 byte v2/v3 beacon key; 16 byte keys pass through."""
    if len(key) == 12:
        return key[:6] + _LEGACY_KEY_PAD + key[6:]
    if len(key) == 16:
        return key
    raise MiBeaconError("bindkey must be 16 bytes (or a 12 byte legacy token)")


def _ccm_keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    """CCM payload encryption/decryption without tag (counter blocks start at 1)."""
    global _CIPHER_CLS, _MODES_MOD
    if len(nonce) != 13:
        raise MiBeaconError("legacy nonce must be 13 bytes")
    if len(data) > 65535 * 16:
        raise MiBeaconError("payload exceeds CCM 16-bit counter limit")
    if not data:
        return b""
    if _CIPHER_CLS is None or _MODES_MOD is None:
        from cryptography.hazmat.primitives.ciphers import Cipher, modes

        _CIPHER_CLS = Cipher
        _MODES_MOD = modes
    enc = _CIPHER_CLS(_get_aes_alg(key), _MODES_MOD.CTR(b"\x01" + nonce + b"\x00\x01")).encryptor()
    return enc.update(data) + enc.finalize()


def is_placeholder_bindkey(raw: str | bytes | bytearray | memoryview | None) -> bool:
    """Return True if ``raw`` is an all-zero or all-F placeholder Xiaomi BeaconKey."""
    if raw is None:
        return False
    if isinstance(raw, bytes):
        return raw in _PLACEHOLDER_BYTES
    if isinstance(raw, (bytearray, memoryview)):
        return len(raw) in (12, 16) and bytes(raw) in _PLACEHOLDER_BYTES
    if isinstance(raw, str):
        return raw.strip().lower() in _PLACEHOLDER_STRS
    return False


def decrypt_payload(frame: MiBeaconFrame, bindkey: bytes) -> tuple[bytes, int]:
    """Return ``(plaintext_objects, full_counter)``.

    Unencrypted frames return the payload untouched. Raises
    :class:`MiBeaconError` when the key is wrong or the payload is too short.
    """
    if not frame.has_object:
        return b"", frame.frame_cnt
    if not frame.encrypted:
        return frame.payload, frame.frame_cnt
    if is_placeholder_bindkey(bindkey):
        raise MiBeaconError("placeholder bindkey")
    p = frame.payload
    if frame.version >= 4:
        if len(bindkey) != 16:
            raise MiBeaconError("v4/v5 bindkey must be 16 bytes")
        if len(p) < 8:
            raise MiBeaconError("encrypted payload too short")
        e0, e1, e2 = p[-7], p[-6], p[-5]
        nonce = _NONCE_V4.pack(frame.mac_le, frame.product_id, frame.frame_cnt, e0, e1, e2)
        try:
            plain = _get_ccm(bindkey).decrypt(nonce, p[:-7] + p[-4:], b"\x11")
        except Exception as exc:  # InvalidTag
            raise MiBeaconError("authentication failed") from exc
    else:
        key = expand_legacy_key(bindkey)
        if len(p) < 5:
            raise MiBeaconError("encrypted payload too short")
        e0, e1, e2 = p[-4], p[-3], p[-2]
        nonce = _NONCE_V2.pack(frame.frame_ctrl, frame.product_id, frame.frame_cnt, e0, e1, e2, frame.mac_le)
        plain = _ccm_keystream_xor(key, nonce, p[:-4])
        pos, objs_ok, n_plain = 0, 0, len(plain)
        unpack_obj = _OBJ_STRUCT.unpack_from
        while pos + 3 <= n_plain:
            _eid, ln = unpack_obj(plain, pos)
            pos += 3
            end = pos + ln
            if ln == 0 or end > n_plain:
                break
            pos = end
            objs_ok += 1
        if pos != n_plain or objs_ok == 0:
            raise MiBeaconError("v2/v3 decrypted payload failed TLV boundary check")
    full = frame.frame_cnt | (e0 << 8) | (e1 << 16) | (e2 << 24)
    return plain, full


def frame_counter(frame: MiBeaconFrame) -> int | None:
    """Return the full 32-bit MiBeacon frame counter without decrypting or mutating state."""
    if not frame.has_object or not frame.encrypted:
        return frame.frame_cnt
    p = frame.payload
    if frame.version >= 4:
        if len(p) < 8:
            return None
        return frame.frame_cnt | (p[-7] << 8) | (p[-6] << 16) | (p[-5] << 24)
    if len(p) < 5:
        return None
    return frame.frame_cnt | (p[-4] << 8) | (p[-3] << 16) | (p[-2] << 24)


def parse_objects(plain: bytes) -> list[MiBeaconObject]:
    """Split plaintext into ``eid u16 | len u8 | data`` objects (stops at the first bad one)."""
    out: list[MiBeaconObject] = []
    pos = 0
    n = len(plain)
    unpack_obj = _OBJ_STRUCT.unpack_from
    append = out.append
    while pos + 3 <= n:
        eid, ln = unpack_obj(plain, pos)
        pos += 3
        end = pos + ln
        if ln == 0 or end > n:
            break
        append(MiBeaconObject(eid, plain[pos:end]))
        pos = end
    return out


# ---- builders (used by tests and by anyone replaying fixtures) ----------------

def build_frame(
    *, version: int, product_id: int, frame_cnt: int, mac: str, objects: bytes = b"",
    bindkey: bytes | None = None, ext_cnt: int = 0, mesh_info: int | None = None,
    registered: bool = False, capability: int | None = None,
) -> bytes:
    """Build a MiBeacon frame; encrypts when ``bindkey`` is given. Test/fixture helper."""
    mac_le = mac_to_bytes(mac)[::-1]
    fctrl = (version & 0x0F) << 12 | 0x0010
    if objects:
        fctrl |= 0x0040
    if bindkey is not None:
        fctrl |= 0x0008
    if capability is not None:
        fctrl |= 0x0020
    if registered:
        fctrl |= 0x0100
    if mesh_info is not None:
        fctrl |= 0x0080
    head = _HDR_STRUCT.pack(fctrl, product_id, frame_cnt & 0xFF) + mac_le
    if capability is not None:
        head += bytes([capability])
        if ((capability >> 3) & 0x03) == 3:
            head += b"\x00\x00"
        if capability & 0x20:
            head += b"\x00\x00" if version >= 4 else b"\x00"
    ext = (ext_cnt & 0xFFFFFF).to_bytes(3, "little")
    body = objects
    if bindkey is not None and objects:
        if version >= 4:
            nonce = mac_le + head[2:5] + ext
            enc = _get_ccm(bindkey).encrypt(nonce, objects, b"\x11")
            body = enc[:-4] + ext + enc[-4:]
        else:
            key = expand_legacy_key(bindkey)
            nonce = head[0:5] + ext + mac_le[:5]
            body = _ccm_keystream_xor(key, nonce, objects) + ext + b"\x00"
    tail = _U16_LE.pack(mesh_info) if mesh_info is not None else b""
    return head + body + tail
