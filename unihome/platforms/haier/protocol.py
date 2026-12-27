"""Haier uHome TCP 56800 local LAN binary frame codec & AES-128-CBC crypto."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any

from unihome.core.native import get_native_core
from unihome.net import jsonwire as _jsonwire

UHOME_PORT = 56800
FRAME_MAGIC = b"\xaa\x55"
FRAME_VERSION = 1

MSG_HELLO = 0x01
MSG_HELLO_ACK = 0x02
MSG_STATUS_REQ = 0x03
MSG_STATUS_RSP = 0x04
MSG_SET_REQ = 0x05
MSG_SET_RSP = 0x06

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


def crc16_ccitt(data: bytes | bytearray | memoryview) -> int:
    """Compute CRC-16/CCITT-FALSE over *data* via Rust."""
    return int(get_native_core().haier_crc16_ccitt(data))


def derive_aes_key(key: str | bytes | None) -> bytes | None:
    """Derive a 16-byte AES-128 key from hex, bytes, or passphrase (None = plaintext) via Rust."""
    return get_native_core().haier_derive_uhome_key(key)


def pack_frame(
    seq: int,
    msg_type: int,
    payload: bytes | dict[str, Any],
    *,
    aes_key: bytes | None = None,
    iv: bytes | None = None,
) -> bytes:
    """Encode a framed uHome packet: header + optional encrypted body + CRC16 via Rust."""
    raw = (
        _jsonwire.dumps_bytes(payload, ensure_ascii=False)
        if isinstance(payload, dict)
        else payload
    )
    if aes_key is not None and iv is not None and len(iv) != _IV_LEN:
        raise HaierProtocolError("invalid AES IV: must be 16 bytes")
    iv_bytes = iv if iv is not None else (os.urandom(_IV_LEN) if aes_key is not None else None)
    try:
        return get_native_core().haier_pack_uhome_frame(
            int(seq) & 0xFFFF, int(msg_type) & 0xFF, raw, aes_key, iv_bytes
        )
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc


def unpack_frame(
    buf: bytes | bytearray | memoryview,
    *,
    aes_key: bytes | None = None,
) -> tuple[UHomeFrame, int]:
    """Decode one frame from *buf* via Rust, returning ``(frame, bytes_consumed)``."""
    try:
        raw_frame, total = get_native_core().haier_unpack_uhome_frame(buf, aes_key)
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
    return UHomeFrame(*raw_frame), total


def decode_json_payload(frame: UHomeFrame) -> dict[str, Any]:
    """Parse JSON body from a decoded :class:`UHomeFrame`."""
    try:
        obj = _jsonwire.loads(frame.payload)
    except ValueError as err:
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
