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
import struct
from dataclasses import dataclass
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.jsonwire import dumps_bytes, loads

try:
    _NATIVE_SANITIZE_MIIO_JSON = getattr(get_native_core(), "sanitize_miio_json_py", None)
except NativeKernelUnavailableError:
    _NATIVE_SANITIZE_MIIO_JSON = None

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


def token_bytes(token: str | bytes | bytearray | memoryview) -> bytes:
    if isinstance(token, (bytes, bytearray, memoryview)):
        raw = bytes(token)
    elif isinstance(token, str):
        try:
            raw = bytes.fromhex(token.strip())
        except ValueError:
            raise ValueError("miio token is not hex") from None
    else:
        raise ValueError("miio token must be hex string or 16 bytes")
    if len(raw) != 16:
        raise ValueError("miio token must be 16 bytes")
    return raw


class Codec:
    """Per-device crypto backed by Rust ``unihome_core.MiioCrypto``. Holds derived key material in Rust."""

    __slots__ = ("_native", "_token")

    def __init__(self, token: str | bytes) -> None:
        self._token = token_bytes(token)
        self._native = get_native_core().MiioCrypto(self._token)

    @property
    def _key(self) -> bytes:
        return _md5(self._token)

    @property
    def _iv(self) -> bytes:
        key = _md5(self._token)
        return _md5(key + self._token)

    def __repr__(self) -> str:
        return "Codec(<redacted>)"

    def encrypt(self, plain: bytes) -> bytes:
        return self._native.encrypt(bytes(plain))

    def decrypt(self, cipher: bytes | bytearray | memoryview) -> bytes:
        clen = len(cipher)
        if not clen or clen & 15:
            raise FrameError("ciphertext not block aligned")
        try:
            return self._native.decrypt(bytes(cipher))
        except ValueError as exc:
            raise FrameError(str(exc)) from exc

    def pack(self, did: int, stamp: int, plain: bytes) -> bytes:
        return self._native.pack(int(did) & 0xFFFFFFFFFFFFFFFF, int(stamp) & 0xFFFFFFFF, bytes(plain))

    def unpack(self, frame: bytes | bytearray | memoryview) -> tuple[int, int, bytes]:
        """Return (did, stamp, plaintext). Raises FrameError on any defect."""
        try:
            did, stamp, plain = self._native.unpack(bytes(frame))
            return int(did), int(stamp), plain
        except ValueError as exc:
            raise FrameError(str(exc)) from exc


def encode_request(msg_id: int, method: str, params: Any) -> bytes:
    return dumps_bytes({"id": msg_id, "method": method, "params": params})


def _sanitize_miio_json_str(text: str) -> str:
    """Strip unquoted duplicate/trailing commas without mutating string literals."""
    out: list[str] = []
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            continue
        if ch in (",", "]", "}"):
            idx = len(out) - 1
            while idx >= 0 and out[idx] in " \t\r\n":
                idx -= 1
            if idx >= 0 and out[idx] == ",":
                del out[idx]
        out.append(ch)
    return "".join(out)


def decode_json(plain: bytes) -> dict:
    """Parse a device reply. Tolerates trailing NULs and the ',,' quirk."""
    trimmed = plain.rstrip(b"\x00")
    try:
        obj = loads(trimmed)
    except ValueError:
        if _NATIVE_SANITIZE_MIIO_JSON is not None:
            cleaned = _NATIVE_SANITIZE_MIIO_JSON(trimmed)
            try:
                obj = loads(cleaned)
            except ValueError:
                text = cleaned.decode("utf-8", "replace")
                try:
                    obj = loads(text)
                except ValueError:
                    raise FrameError("reply is not JSON") from None
        else:
            text = trimmed.decode("utf-8", "replace").strip()
            try:
                obj = loads(text)
            except ValueError:
                # Some firmwares emit ",," or a trailing comma inside arrays/objects.
                fixed = _sanitize_miio_json_str(text)
                try:
                    obj = loads(fixed)
                except ValueError:
                    raise FrameError("reply is not JSON") from None
    if not isinstance(obj, dict):
        raise FrameError("reply is not a JSON object")
    return obj
