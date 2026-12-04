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
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.net.jsonwire import dumps_bytes, loads

MAGIC = b"\x21\x31"
HEADER_LEN = 32
PORT = 54321
SHORT_PREFIX = MAGIC + HEADER_LEN.to_bytes(2, "big")   # a bare 32-byte header frame
HELLO = SHORT_PREFIX + b"\xff" * 28
_FF16 = b"\xff" * 16
_ZERO16 = b"\x00" * 16


class FrameError(ValueError):
    """Malformed, truncated or wrongly signed frame."""


def _md5(data: bytes) -> bytes:
    return hashlib.md5(data).digest()  # noqa: S324 - protocol mandated


@dataclass(frozen=True, slots=True)
class HelloReply:
    did: int
    stamp: int
    token_present: bool  # checksum field non-trivial; the bytes are never kept


def header16(did: int, stamp: int, length: int = HEADER_LEN) -> bytes:
    """First 16 header bytes of a data frame or a hello/probe reply (checksum not included)."""
    return (MAGIC + length.to_bytes(2, "big")
            + (did & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big") + (stamp & 0xFFFFFFFF).to_bytes(4, "big"))


def parse_hello_reply(data: bytes) -> HelloReply | None:
    if not isinstance(data, (bytes, bytearray)) or len(data) < HEADER_LEN:
        return None
    if data[:2] != MAGIC:
        return None
    length = int.from_bytes(data[2:4], "big")
    if length < HEADER_LEN or length > len(data):
        return None
    did = int.from_bytes(data[4:12], "big")
    stamp = int.from_bytes(data[12:16], "big")
    checksum = bytes(data[16:32])
    return HelloReply(did=did, stamp=stamp, token_present=checksum not in (_FF16, _ZERO16))


def is_hello_probe(data: bytes) -> bool:
    return isinstance(data, (bytes, bytearray)) and len(data) == HEADER_LEN and \
        bytes(data[:2]) == MAGIC and bytes(data[4:HEADER_LEN]) == b"\xff" * 28


def build_hello_reply(did: int, stamp: int) -> bytes:
    """What a device answers to HELLO (used by fakes and tests)."""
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

    __slots__ = ("_token", "_key", "_iv", "_cipher")

    def __init__(self, token: str | bytes) -> None:
        self._token = token_bytes(token)
        self._key = _md5(self._token)
        self._iv = _md5(self._key + self._token)
        self._cipher = Cipher(algorithms.AES(self._key), modes.CBC(self._iv))

    def __repr__(self) -> str:
        return "Codec(<redacted>)"

    def encrypt(self, plain: bytes) -> bytes:
        padder = padding.PKCS7(128).padder()
        data = padder.update(plain) + padder.finalize()
        enc = self._cipher.encryptor()
        return enc.update(data) + enc.finalize()

    def decrypt(self, cipher: bytes) -> bytes:
        if not cipher or len(cipher) % 16:
            raise FrameError("ciphertext not block aligned")
        dec = self._cipher.decryptor()
        data = dec.update(cipher) + dec.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        try:
            return unpadder.update(data) + unpadder.finalize()
        except ValueError:
            raise FrameError("bad padding") from None

    def _checksum(self, head16: bytes, payload: bytes) -> bytes:
        h = hashlib.md5(head16)
        h.update(self._token)
        h.update(payload)
        return h.digest()

    def pack(self, did: int, stamp: int, plain: bytes) -> bytes:
        payload = self.encrypt(plain)
        head16 = header16(did, stamp, HEADER_LEN + len(payload))
        return head16 + self._checksum(head16, payload) + payload

    def unpack(self, frame: bytes) -> tuple[int, int, bytes]:
        """Return (did, stamp, plaintext). Raises FrameError on any defect."""
        if len(frame) < HEADER_LEN or frame[:2] != MAGIC:
            raise FrameError("not a miio frame")
        length = int.from_bytes(frame[2:4], "big")
        if length != len(frame):
            raise FrameError("length mismatch")
        if length == HEADER_LEN:
            raise FrameError("empty payload")
        mv = memoryview(frame)
        h = hashlib.md5(mv[:16])
        h.update(self._token)
        h.update(mv[HEADER_LEN:])
        if h.digest() != mv[16:32]:
            del mv
            raise FrameError("checksum mismatch")
        did = int.from_bytes(mv[4:12], "big")
        stamp = int.from_bytes(mv[12:16], "big")
        payload = bytes(mv[HEADER_LEN:])
        del mv
        return did, stamp, self.decrypt(payload)


def encode_request(msg_id: int, method: str, params: Any) -> bytes:
    return dumps_bytes({"id": msg_id, "method": method, "params": params})


def decode_json(plain: bytes) -> dict:
    """Parse a device reply. Tolerates trailing NULs and the ',,' quirk."""
    text = plain.rstrip(b"\x00").decode("utf-8", "replace").strip()
    try:
        obj = loads(text)
    except ValueError:
        # some firmwares emit ",," or a trailing comma inside arrays
        fixed = text.replace(",,", ",").replace(",]", "]").replace(",}", "}")
        try:
            obj = loads(fixed)
        except ValueError:
            raise FrameError("reply is not JSON") from None
    if not isinstance(obj, dict):
        raise FrameError("reply is not a JSON object")
    return obj
