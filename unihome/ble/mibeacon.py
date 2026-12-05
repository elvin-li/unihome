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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from unihome.core.values import accepts

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

FE95_UUID16 = 0xFE95
FE95_UUID128 = "0000fe95-0000-1000-8000-00805f9b34fb"

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_MAX_FRAME = 256

# the 4 bytes Xiaomi inserts when a 12 byte token is expanded to a legacy beacon key
_LEGACY_KEY_PAD = bytes.fromhex("8d3d3c97")
_CCM_CACHE: dict[bytes, AESCCM] = {}


def _get_ccm(bindkey: bytes) -> AESCCM:
    ccm = _CCM_CACHE.get(bindkey)
    if ccm is None:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        if len(_CCM_CACHE) >= 256:
            _CCM_CACHE.pop(next(iter(_CCM_CACHE)))
        ccm = AESCCM(bindkey, tag_length=4)
        _CCM_CACHE[bindkey] = ccm
    return ccm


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

    @property
    def mac_le(self) -> bytes:
        m = self.mac
        if len(m) == 17 and m[2] == ":" and " " not in m:
            try:
                return bytes.fromhex(m.replace(":", ""))[::-1]
            except ValueError:
                pass
        return mac_to_bytes(m)[::-1]

    @property
    def mesh_unprovisioned(self) -> bool:
        return self.is_mesh and self.version == 5 and (self.mesh_info & 0xFFFC) == 0

    @property
    def mesh_version(self) -> int:
        """Mesh generation advertised by a v5 mesh frame (0 when not a mesh frame)."""
        return (self.mesh_info >> 4) & 0x0F if self.is_mesh else 0


@dataclass(frozen=True, slots=True)
class MiBeaconObject:
    eid: int
    data: bytes


def normalize_mac(mac: str) -> str:
    m = mac.strip()
    if _MAC_RE.fullmatch(m):
        return m.replace("-", ":").upper()
    clean = m.replace(":", "").replace("-", "")
    if len(clean) == 12:
        try:
            int(clean, 16)
        except ValueError:
            pass
        else:
            return ":".join(clean[i:i + 2] for i in range(0, 12, 2)).upper()
    raise ValueError("invalid MAC address")


def is_mac(value: str) -> bool:
    return accepts(normalize_mac, value)


def mac_to_bytes(mac: str) -> bytes:
    return bytes.fromhex(normalize_mac(mac).replace(":", ""))


def parse_frame(raw: bytes, fallback_mac: str = "") -> MiBeaconFrame:
    """Parse FE95 service data. Raises :class:`MiBeaconError` when malformed."""
    if len(raw) < 5 or len(raw) > _MAX_FRAME:
        raise MiBeaconError("bad length")
    fctrl, pid, cnt = struct.unpack_from("<HHB", raw, 0)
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
        mac = ":".join(f"{b:02X}" for b in raw[pos:pos + 6][::-1])
        pos += 6
    elif fallback_mac and is_mac(fallback_mac):
        mac = normalize_mac(fallback_mac)
    else:
        raise MiBeaconError("no mac")
    capability: int | None = None
    if has_cap:
        if len(raw) < pos + 1:
            raise MiBeaconError("truncated capability")
        capability = raw[pos]
        pos += 1
        if capability & 0x20:  # IO capability byte follows
            if len(raw) < pos + 1:
                raise MiBeaconError("truncated capability io")
            pos += 1
    end = len(raw)
    mesh_info = 0
    if version == 5 and is_mesh and end - pos >= 2:
        mesh_info = struct.unpack_from("<H", raw, end - 2)[0]
        end -= 2
    return MiBeaconFrame(
        version=version, frame_ctrl=fctrl, product_id=pid, frame_cnt=cnt, mac=mac,
        encrypted=encrypted, has_object=has_obj, is_mesh=is_mesh,
        registered=bool(fctrl & 0x0100), auth_mode=(fctrl >> 10) & 0x03,
        capability=capability, payload=raw[pos:end], raw=raw, mesh_info=mesh_info,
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
    if len(nonce) != 13:
        raise MiBeaconError("legacy nonce must be 13 bytes")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.ECB())
    out = bytearray()
    for i in range(0, len(data), 16):
        ctr = bytes((0x01,)) + nonce + struct.pack(">H", i // 16 + 1)
        enc = cipher.encryptor()
        ks = enc.update(ctr) + enc.finalize()
        chunk = data[i:i + 16]
        out.extend(a ^ b for a, b in zip(chunk, ks))
    return bytes(out)


def decrypt_payload(frame: MiBeaconFrame, bindkey: bytes) -> tuple[bytes, int]:
    """Return ``(plaintext_objects, full_counter)``.

    Unencrypted frames return the payload untouched. Raises
    :class:`MiBeaconError` when the key is wrong or the payload is too short.
    """
    if not frame.has_object:
        return b"", frame.frame_cnt
    if not frame.encrypted:
        return frame.payload, frame.frame_cnt
    p = frame.payload
    if frame.version >= 4:
        if len(bindkey) != 16:
            raise MiBeaconError("v4/v5 bindkey must be 16 bytes")
        if len(p) < 8:
            raise MiBeaconError("encrypted payload too short")
        ct, ext, tag = p[:-7], p[-7:-4], p[-4:]
        nonce = frame.mac_le + frame.raw[2:5] + ext
        try:
            plain = _get_ccm(bindkey).decrypt(nonce, ct + tag, b"\x11")
        except Exception as exc:  # InvalidTag
            raise MiBeaconError("authentication failed") from exc
    else:
        key = expand_legacy_key(bindkey)
        if len(p) < 5:
            raise MiBeaconError("encrypted payload too short")
        ct, ext = p[:-4], p[-4:-1]
        nonce = frame.raw[0:5] + ext + frame.mac_le[:5]
        plain = _ccm_keystream_xor(key, nonce, ct)
    full = frame.frame_cnt | (ext[0] << 8) | (ext[1] << 16) | (ext[2] << 24)
    return plain, full


def parse_objects(plain: bytes) -> list[MiBeaconObject]:
    """Split plaintext into ``eid u16 | len u8 | data`` objects (stops at the first bad one)."""
    out: list[MiBeaconObject] = []
    pos = 0
    n = len(plain)
    while pos + 3 <= n:
        eid, ln = struct.unpack_from("<HB", plain, pos)
        pos += 3
        if ln == 0 or pos + ln > n:
            break
        out.append(MiBeaconObject(eid, plain[pos:pos + ln]))
        pos += ln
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
    head = struct.pack("<HHB", fctrl, product_id, frame_cnt & 0xFF) + mac_le
    if capability is not None:
        head += bytes([capability])
        if capability & 0x20:
            head += b"\x00"
    ext = (ext_cnt & 0xFFFFFF).to_bytes(3, "little")
    body = objects
    if bindkey is not None and objects:
        if version >= 4:
            from cryptography.hazmat.primitives.ciphers.aead import AESCCM

            nonce = mac_le + head[2:5] + ext
            enc = AESCCM(bindkey, tag_length=4).encrypt(nonce, objects, b"\x11")
            body = enc[:-4] + ext + enc[-4:]
        else:
            key = expand_legacy_key(bindkey)
            nonce = head[0:5] + ext + mac_le[:5]
            body = _ccm_keystream_xor(key, nonce, objects) + ext + b"\x00"
    tail = struct.pack("<H", mesh_info) if mesh_info is not None else b""
    return head + body + tail
