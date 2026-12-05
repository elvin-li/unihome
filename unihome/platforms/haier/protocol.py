"""Haier uHome TCP 56800 local LAN binary frame codec & AES-128-CBC crypto."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import struct
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

UHOME_PORT = 56800
FRAME_MAGIC = b"\xaa\x55"
FRAME_VERSION = 1

MSG_HELLO = 0x01
MSG_HELLO_ACK = 0x02
MSG_STATUS_REQ = 0x03
MSG_STATUS_RSP = 0x04
MSG_SET_REQ = 0x05
MSG_SET_RSP = 0x06

_HDR_FMT = "!2sBBHH"  # magic(2), version(1), msg_type(1), seq(2), payload_len(2)
_HDR_LEN = struct.calcsize(_HDR_FMT)
_IV_LEN = 16


class HaierProtocolError(ValueError):
    """Malformed or corrupted uHome LAN frame."""


@dataclass(frozen=True, slots=True)
class UHomeFrame:
    """Decoded uHome TCP frame."""

    version: int
    msg_type: int
    seq: int
    encrypted: bool
    payload: bytes


def crc16_ccitt(data: bytes) -> int:
    """Compute CRC-16/CCITT-FALSE over *data*."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)) & 0xFFFF
    return crc


def derive_aes_key(key: str | bytes | None) -> bytes | None:
    """Derive a 16-byte AES-128 key from hex, bytes, or passphrase (None = plaintext)."""
    if not key:
        return None
    if isinstance(key, bytes):
        if len(key) == 16:
            return key
        return hashlib.sha256(key).digest()[:16]
    text = key.strip()
    if len(text) == 32:
        try:
            return bytes.fromhex(text)
        except ValueError:
            pass
    return hashlib.sha256(text.encode("utf-8")).digest()[:16]


def _encrypt_payload(plain: bytes, aes_key: bytes, iv: bytes | None) -> bytes:
    iv_bytes = iv if iv is not None else os.urandom(_IV_LEN)
    if len(iv_bytes) != _IV_LEN:
        raise HaierProtocolError(f"invalid AES IV length: {len(iv_bytes)}")
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain) + padder.finalize()
    enc = Cipher(algorithms.AES(aes_key), modes.CBC(iv_bytes)).encryptor()
    return iv_bytes + enc.update(padded) + enc.finalize()


def _decrypt_payload(blob: bytes, aes_key: bytes) -> bytes:
    if len(blob) < _IV_LEN + 16:
        raise HaierProtocolError("encrypted payload too short")
    iv_bytes, cipher = blob[:_IV_LEN], blob[_IV_LEN:]
    dec = Cipher(algorithms.AES(aes_key), modes.CBC(iv_bytes)).decryptor()
    try:
        padded = dec.update(cipher) + dec.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError as err:
        raise HaierProtocolError(f"AES decrypt/padding failed: {err}") from err


def pack_frame(
    seq: int,
    msg_type: int,
    payload: bytes | dict[str, Any],
    *,
    aes_key: bytes | None = None,
    iv: bytes | None = None,
) -> bytes:
    """Encode a framed uHome packet: header + optional encrypted body + CRC16."""
    raw = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if isinstance(payload, dict)
        else payload
    )
    if aes_key is not None:
        flags_type = msg_type | 0x80
        body = _encrypt_payload(raw, aes_key, iv)
    else:
        flags_type = msg_type & 0x7F
        body = raw
    hdr = struct.pack(_HDR_FMT, FRAME_MAGIC, FRAME_VERSION, flags_type, seq & 0xFFFF, len(body))
    crc = crc16_ccitt(hdr + body)
    return hdr + body + struct.pack("!H", crc)


def unpack_frame(buf: bytes, *, aes_key: bytes | None = None) -> tuple[UHomeFrame, int]:
    """Decode one frame from *buf*, returning ``(frame, bytes_consumed)``."""
    if len(buf) < _HDR_LEN + 2:
        raise HaierProtocolError("incomplete frame")
    magic, version, flags_type, seq, length = struct.unpack(_HDR_FMT, buf[:_HDR_LEN])
    if magic != FRAME_MAGIC:
        raise HaierProtocolError(f"bad magic {magic!r}")
    if version != FRAME_VERSION:
        raise HaierProtocolError(f"unsupported frame version {version}")
    total = _HDR_LEN + length + 2
    if len(buf) < total:
        raise HaierProtocolError("truncated frame body")
    hdr_and_body = buf[: _HDR_LEN + length]
    (got_crc,) = struct.unpack("!H", buf[_HDR_LEN + length : total])
    if crc16_ccitt(hdr_and_body) != got_crc:
        raise HaierProtocolError("CRC16 mismatch")
    body = buf[_HDR_LEN : _HDR_LEN + length]
    encrypted = bool(flags_type & 0x80)
    msg_type = flags_type & 0x7F
    if encrypted:
        if aes_key is None:
            raise HaierProtocolError("encrypted frame received without key")
        body = _decrypt_payload(body, aes_key)
    elif aes_key is not None:
        # A device with a key never sends plaintext; accepting it would let anyone on the TCP
        # path downgrade or forge replies (same rule as encrypted BTHome frames).
        raise HaierProtocolError("plaintext frame rejected: a key is configured")
    return UHomeFrame(version=version, msg_type=msg_type, seq=seq, encrypted=encrypted, payload=body), total


def decode_json_payload(frame: UHomeFrame) -> dict[str, Any]:
    """Parse JSON body from a decoded :class:`UHomeFrame`."""
    try:
        obj = json.loads(frame.payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise HaierProtocolError(f"invalid frame JSON: {err}") from err
    if not isinstance(obj, dict):
        raise HaierProtocolError("frame JSON must be an object")
    return obj


def build_hello_payload(mac: str = "") -> dict[str, Any]:
    return {"op": "hello", "proto": "uhome-lan", "mac": mac}


def build_status_payload(mac: str = "") -> dict[str, Any]:
    return {"op": "status", "mac": mac}


def build_command_payload(attrs: dict[str, Any], mac: str = "") -> dict[str, Any]:
    return {"op": "set", "mac": mac, "attrs": dict(attrs)}
