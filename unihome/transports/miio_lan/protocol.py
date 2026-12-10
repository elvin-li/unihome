"""miio LAN wire format (UDP 54321): framing, checksum and AES-128-CBC.

Frame layout (all integers big endian)::

    0  magic      2  0x2131
    2  length     2  header + payload
    4  unknown    4  0 on data frames, 0xffffffff on the hello probe
    8  did        4  device id from the hello reply
    12 stamp      4  device clock, seconds
    16 checksum  16  md5(header[0:16] + token + payload)
    32 payload       AES-128-CBC(json), key=md5(token), iv=md5(key+token)

The hello probe is a bare 32 byte header; the reply carries did and stamp.
Nothing in this module logs or returns token material.
"""
from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.net.jsonwire import dumps_bytes, loads

MAGIC = b"\x21\x31"
_MAGIC_U16 = 0x2131
HEADER_LEN = 32
PORT = 54321
SHORT_PREFIX = MAGIC + HEADER_LEN.to_bytes(2, "big")   # bare 32-byte header prefix
_FF16 = b"\xff" * 16
_FF28 = b"\xff" * 28
_ZERO16 = b"\x00" * 16
HELLO = SHORT_PREFIX + _FF28

_HDR16_STRUCT = struct.Struct(">HHQI")
_HDR_UNPACK = struct.Struct(">HQI")
_QQ = struct.Struct(">QQ")
_PAD_BYTES = tuple(bytes((i,)) * i for i in range(17))
_md5_new = hashlib.md5


class FrameError(ValueError):
    """Malformed, truncated or wrongly signed frame."""


def _md5(data: bytes) -> bytes:
    return _md5_new(data).digest()


@dataclass(frozen=True, slots=True)
class HelloReply:
    did: int
    stamp: int
    token_present: bool  # checksum field non-trivial; the bytes are never kept


def header16(did: int, stamp: int, length: int = HEADER_LEN) -> bytes:
    """First 16 header bytes of a data frame or a hello/probe reply (checksum not included)."""
    return _HDR16_STRUCT.pack(_MAGIC_U16, length, did & 0xFFFFFFFFFFFFFFFF, stamp & 0xFFFFFFFF)


def parse_hello_reply(data: bytes) -> HelloReply | None:
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_LEN:
        return None
    if data[0] != 0x21 or data[1] != 0x31:
        return None
    length, did, stamp = _HDR_UNPACK.unpack_from(data, 2)
    if length < HEADER_LEN or length > len(data):
        return None
    checksum = data[16:32] if type(data) is bytes else bytes(data[16:32])
    return HelloReply(did=did, stamp=stamp, token_present=checksum not in (_FF16, _ZERO16))


def is_hello_probe(data: bytes) -> bool:
    if not isinstance(data, (bytes, bytearray)) or len(data) != HEADER_LEN:
        return False
    return data[:2] == MAGIC and data[4:HEADER_LEN] == _FF28


def build_hello_reply(did: int, stamp: int) -> bytes:
    """Build a hello reply frame for ``did`` and ``stamp``."""
    return header16(did, stamp) + _FF16


def token_bytes(token: str | bytes) -> bytes:
    if isinstance(token, (bytes, bytearray)):
        raw = bytes(token)
    else:
        try:
            raw = bytes.fromhex(token.strip())
        except ValueError:
            raise ValueError("miio token is not hex") from None
    if len(raw) != 16:
        raise ValueError("miio token must be 16 bytes")
    return raw


class Codec:
    """Per-device crypto. Holds derived key material only in memory."""

    __slots__ = (
        "_dec",
        "_dh",
        "_dl",
        "_eh",
        "_el",
        "_enc",
        "_iv_h",
        "_iv_l",
        "_token",
    )

    def __init__(self, token: str | bytes) -> None:
        self._token = token_bytes(token)
        key = _md5(self._token)
        iv = _md5(key + self._token)
        self._iv_h, self._iv_l = _QQ.unpack(iv)
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
        self._enc = cipher.encryptor()
        self._eh, self._el = self._iv_h, self._iv_l
        self._dec = cipher.decryptor()
        self._dh, self._dl = self._iv_h, self._iv_l

    @property
    def _key(self) -> bytes:
        return _md5(self._token)

    @property
    def _iv(self) -> bytes:
        return _QQ.pack(self._iv_h, self._iv_l)

    def __repr__(self) -> str:
        return "Codec(<redacted>)"

    def encrypt(self, plain: bytes) -> bytes:
        plen = len(plain)
        pad_len = 16 - (plen & 15)
        eh, el = self._eh, self._el
        iv_h, iv_l = self._iv_h, self._iv_l
        if eh == iv_h and el == iv_l:
            ct = self._enc.update(plain + _PAD_BYTES[pad_len])
        else:
            buf = bytearray(plen + pad_len)
            buf[:plen] = plain
            buf[plen:] = _PAD_BYTES[pad_len]
            p0, p1 = _QQ.unpack_from(buf, 0)
            _QQ.pack_into(buf, 0, p0 ^ iv_h ^ eh, p1 ^ iv_l ^ el)
            ct = self._enc.update(buf)
        self._eh, self._el = _QQ.unpack_from(ct, len(ct) - 16)
        return ct

    def decrypt(self, cipher: bytes | bytearray | memoryview) -> bytes:
        clen = len(cipher)
        if not clen or clen & 15:
            raise FrameError("ciphertext not block aligned")
        dh, dl = self._dh, self._dl
        iv_h, iv_l = self._iv_h, self._iv_l
        raw = self._dec.update(cipher)
        # Update decryptor chaining state immediately before padding validation.
        self._dh, self._dl = _QQ.unpack_from(cipher, clen - 16)
        if dh != iv_h or dl != iv_l:
            o0, o1 = _QQ.unpack_from(raw, 0)
            b0 = _QQ.pack(o0 ^ dh ^ iv_h, o1 ^ dl ^ iv_l)
            if clen == 16:
                pad_len = b0[-1]
                if pad_len < 1 or pad_len > 16 or b0[-pad_len:] != _PAD_BYTES[pad_len]:
                    raise FrameError("bad padding")
                return b0[:-pad_len]
            pad_len = raw[-1]
            if pad_len < 1 or pad_len > 16 or raw[-pad_len:] != _PAD_BYTES[pad_len]:
                raise FrameError("bad padding")
            return b0 + raw[16:-pad_len]
        pad_len = raw[-1]
        if pad_len < 1 or pad_len > 16 or raw[-pad_len:] != _PAD_BYTES[pad_len]:
            raise FrameError("bad padding")
        return raw[:-pad_len]

    def pack(self, did: int, stamp: int, plain: bytes) -> bytes:
        payload = self.encrypt(plain)
        head16 = _HDR16_STRUCT.pack(
            _MAGIC_U16, HEADER_LEN + len(payload), did & 0xFFFFFFFFFFFFFFFF, stamp & 0xFFFFFFFF
        )
        h = _md5_new(head16)
        h.update(self._token)
        h.update(payload)
        return head16 + h.digest() + payload

    def unpack(self, frame: bytes | bytearray | memoryview) -> tuple[int, int, bytes]:
        """Return (did, stamp, plaintext). Raises FrameError on any defect."""
        flen = len(frame)
        if flen < HEADER_LEN or frame[0] != 0x21 or frame[1] != 0x31:
            raise FrameError("not a miio frame")
        length, did, stamp = _HDR_UNPACK.unpack_from(frame, 2)
        if length != flen:
            raise FrameError("length mismatch")
        if length == HEADER_LEN:
            raise FrameError("empty payload")
        mv = memoryview(frame)
        payload = mv[HEADER_LEN:]
        try:
            h = _md5_new(mv[:16])
            h.update(self._token)
            h.update(payload)
            if not hmac.compare_digest(h.digest(), mv[16:32]):
                raise FrameError("checksum mismatch")
            return did, stamp, self.decrypt(payload)
        finally:
            del payload
            mv.release()


def encode_request(msg_id: int, method: str, params: Any) -> bytes:
    return dumps_bytes({"id": msg_id, "method": method, "params": params})


def decode_json(plain: bytes) -> dict:
    """Parse a device reply. Tolerates trailing NULs and the ',,' quirk."""
    trimmed = plain.rstrip(b"\x00")
    try:
        obj = loads(trimmed)
    except ValueError:
        text = trimmed.decode("utf-8", "replace").strip()
        try:
            obj = loads(text)
        except ValueError:
            # Some firmwares emit ",," or a trailing comma inside arrays/objects.
            fixed = text.replace(",,", ",").replace(",]", "]").replace(",}", "}")
            try:
                obj = loads(fixed)
            except ValueError:
                raise FrameError("reply is not JSON") from None
    if not isinstance(obj, dict):
        raise FrameError("reply is not a JSON object")
    return obj
