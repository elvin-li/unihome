"""Clean-room Midea LAN V2 (0x5A5A) & V3 (0x8370) cryptography, framing, and UDP discovery codecs."""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from enum import IntEnum
from hashlib import md5
import ipaddress
import os
import struct
from typing import Any

from unihome.core.native import get_native_core

#: Fixed signature key shared by Midea V2/V3 local LAN packets and discovery payloads.
SIGN_KEY = b"xhdiwjnchekd4d512chdjx5d8e4c394D2D7S"
ENC_KEY = md5(SIGN_KEY).digest()

DEFAULT_PORT = 6444
DISCOVERY_PORTS: tuple[int, ...] = (6445, 20086)

#: Exact 72-byte UDP broadcast discovery packet sent to ports 6445 and 20086.
DISCOVERY_MSG = bytes(
    [
        0x5A, 0x5A, 0x01, 0x11, 0x48, 0x00, 0x92, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x7F, 0x75, 0xBD, 0x6B, 0x3E, 0x4F, 0x8B, 0x76,
        0x2E, 0x84, 0x9C, 0x6E, 0x57, 0x8D, 0x65, 0x90,
        0x03, 0x6E, 0x9D, 0x43, 0x42, 0xA5, 0x0F, 0x1F,
        0x56, 0x9E, 0xB8, 0xEC, 0x91, 0x8E, 0x92, 0xE5,
    ]
)

_V2_HEADER_LEN = 40
_V2_SIGN_LEN = 16
_V3_HEADER_LEN = 6
_V3_SIGN_LEN = 32

_TS_STRUCT = struct.Struct("8B")
_V3_HDR_STRUCT = struct.Struct(">2sHBB")
_U16_LE = struct.Struct("<H")
_U16_BE = struct.Struct(">H")


class MideaProtocolError(Exception):
    """Raised when a Midea LAN packet fails framing, padding, or integrity checks."""


class MideaAuthError(MideaProtocolError):
    """Raised when a Midea V3 handshake or credential check fails."""


class V3PacketType(IntEnum):
    """Midea V3 (0x8370) packet types."""

    HANDSHAKE_REQUEST = 0x0
    HANDSHAKE_RESPONSE = 0x1
    ENCRYPTED_RESPONSE = 0x3
    ENCRYPTED_REQUEST = 0x6
    ERROR = 0xF


def encrypt_aes_ecb(data: bytes, key: bytes = ENC_KEY) -> bytes:
    """Encrypt *data* with Rust AES-128-ECB + PKCS7 padding."""
    try:
        return get_native_core().midea_aes_ecb_encrypt(bytes(data), bytes(key))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


def decrypt_aes_ecb(data: bytes, key: bytes = ENC_KEY) -> bytes:
    """Decrypt Rust AES-128-ECB + PKCS7 padded *data*."""
    try:
        return get_native_core().midea_aes_ecb_decrypt(bytes(data), bytes(key))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


def encrypt_aes_cbc(key: bytes, data: bytes) -> bytes:
    """Encrypt block-aligned *data* with Rust AES-128-CBC and an all-zero 16-byte IV."""
    try:
        return get_native_core().midea_aes_cbc_encrypt(bytes(key), bytes(data))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


def decrypt_aes_cbc(key: bytes, data: bytes) -> bytes:
    """Decrypt block-aligned *data* with Rust AES-128-CBC and an all-zero 16-byte IV."""
    try:
        return get_native_core().midea_aes_cbc_decrypt(bytes(key), bytes(data))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


def sign_v2(data: bytes | bytearray | memoryview) -> bytes:
    """Compute the 16-byte MD5 trailer for a V2 0x5A5A packet via Rust."""
    return get_native_core().midea_sign_v2(bytes(data))


def pack_v2_timestamp(now: datetime | None = None) -> bytes:
    """Pack UTC timestamp into Midea's 8-byte BCD-like header slot."""
    dt = now or datetime.now(UTC)
    return _TS_STRUCT.pack(
        int(dt.microsecond / 10000),
        dt.second,
        dt.minute,
        dt.hour,
        dt.day,
        dt.month,
        dt.year % 100,
        int(dt.year / 100),
    )


def encode_v2_packet(
    device_id: int,
    command: bytes,
    *,
    message_type: bytes = b"\x01\x11",
    magic: bytes = b"\x20\x00",
    message_id: bytes = b"\x00\x00\x00\x00",
    timestamp: bytes | None = None,
) -> bytes:
    """Wrap an inner command frame in a V2 0x5A5A header + AES-ECB payload + MD5 signature via Rust."""
    ts = timestamp if timestamp is not None else pack_v2_timestamp()
    return get_native_core().midea_encode_v2_packet(
        int(device_id), bytes(command), bytes(message_type), bytes(magic), bytes(message_id), bytes(ts)
    )


def decode_v2_packet(data: bytes) -> bytes:
    """Verify MD5 signature and decrypt a V2 0x5A5A packet via Rust."""
    try:
        return get_native_core().midea_decode_v2_packet(bytes(data))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


def extract_v2_packet(buf: bytearray) -> bytes | None:
    """Pop one complete V2 0x5A5A packet from *buf*, discarding leading noise."""
    while True:
        start = buf.find(b"\x5A\x5A")
        if start < 0:
            if buf.endswith(b"\x5A"):
                if buf.__sizeof__() > 16384:
                    buf[:] = b"\x5A"
                elif len(buf) > 1:
                    del buf[:-1]
            else:
                buf.clear()
            return None
        if start > 0:
            del buf[:start]
        if len(buf) < 6:
            return None
        length = _U16_LE.unpack_from(buf, 4)[0]
        if length < _V2_HEADER_LEN + _V2_SIGN_LEN or length > 4096:
            del buf[:2]
            continue
        if len(buf) < length:
            return None
        pkt = bytes(buf[:length])
        del buf[:length]
        if not buf and buf.__sizeof__() > 16384:
            buf.clear()
        return pkt


def _build_v3_header(length: int, extra: int) -> bytes:
    return _V3_HDR_STRUCT.pack(b"\x83\x70", length, 0x20, extra & 0xFF)


def encode_v3_handshake(packet_id: int, token: bytes) -> bytes:
    """Build a V3 0x8370 HANDSHAKE_REQUEST carrying *token*."""
    header = _build_v3_header(len(token), int(V3PacketType.HANDSHAKE_REQUEST))
    return header + _U16_BE.pack(packet_id & 0xFFFF) + token


def encode_v3_encrypted(
    packet_id: int,
    data: bytes,
    local_key: bytes,
    *,
    packet_type: V3PacketType = V3PacketType.ENCRYPTED_REQUEST,
    padding_bytes: bytes | None = None,
) -> bytes:
    """Encrypt *data* into a V3 0x8370 frame with SHA-256 integrity trailer via Rust."""
    remainder = (len(data) + 2) % 16
    pad = 16 - remainder if remainder != 0 else 0
    if padding_bytes is None:
        pad_buf = os.urandom(pad) if pad else b""
    else:
        if len(padding_bytes) != pad:
            raise ValueError(f"Expected {pad} padding bytes, got {len(padding_bytes)}")
        pad_buf = padding_bytes
    return get_native_core().midea_encode_v3_encrypted(
        int(packet_id) & 0xFFFF,
        bytes(data),
        bytes(local_key),
        int(packet_type),
        bytes(pad_buf),
    )


def decode_v3_packet(packet: bytes, local_key: bytes | None = None) -> tuple[V3PacketType, bytes]:
    """Decode one V3 0x8370 packet into ``(packet_type, payload)`` via Rust."""
    try:
        ptype_int, out = get_native_core().midea_decode_v3_packet(
            bytes(packet),
            bytes(local_key) if local_key is not None else None,
        )
        return V3PacketType(ptype_int), out
    except ValueError as exc:
        msg = str(exc)
        if "local_key required" in msg:
            raise MideaAuthError(msg) from exc
        raise MideaProtocolError(msg) from exc


def extract_v3_packet(buf: bytearray) -> bytes | None:
    """Pop one complete V3 0x8370 packet from *buf*, discarding leading noise."""
    while True:
        start = buf.find(b"\x83\x70")
        if start < 0:
            if buf.endswith(b"\x83"):
                if buf.__sizeof__() > 16384:
                    buf[:] = b"\x83"
                elif len(buf) > 1:
                    del buf[:-1]
            else:
                buf.clear()
            return None
        if start > 0:
            del buf[:start]
        if len(buf) < _V3_HEADER_LEN:
            return None
        total_size = _U16_BE.unpack_from(buf, 2)[0] + 8
        if buf[4] != 0x20 or total_size < _V3_HEADER_LEN + 2 or total_size > 4096:
            del buf[:2]
            continue
        if len(buf) < total_size:
            return None
        pkt = bytes(buf[:total_size])
        del buf[:total_size]
        if not buf and buf.__sizeof__() > 16384:
            buf.clear()
        return pkt


def derive_local_key(key: bytes, handshake_payload: bytes) -> bytes:
    """Verify the 64-byte handshake payload and derive the 32-byte V3 session ``local_key`` via Rust."""
    try:
        return get_native_core().midea_derive_local_key(bytes(key), bytes(handshake_payload))
    except ValueError as exc:
        raise MideaAuthError(str(exc)) from exc


def udpid_bytes(device_id: bytes) -> bytes:
    """Compute the 16-byte Midea UDPID from raw device_id bytes via Rust."""
    return get_native_core().midea_udpid_bytes(bytes(device_id))


def udpid(device_id: int | bytes, *, endian: str = "little") -> str:
    """Return the 32-char hex Midea UDPID for *device_id*."""
    raw = device_id if isinstance(device_id, (bytes, bytearray)) else int(device_id).to_bytes(6, endian)
    return udpid_bytes(bytes(raw)).hex()


def decode_discovery_response(data: bytes, ip: str = "") -> dict[str, Any]:
    """Decode a V2 (0x5A5A) or V3 (0x8370) UDP discovery response packet."""
    if len(data) < 2:
        raise MideaProtocolError("Empty discovery response")

    prefix = data[:2]
    if prefix == b"\x5A\x5A":
        version = 2
        v2_view = memoryview(data)
    elif prefix == b"\x83\x70":
        version = 3
        if len(data) < 24:
            raise MideaProtocolError("V3 discovery response too short")
        v2_view = memoryview(data)[8:-16]
    else:
        raise MideaProtocolError(f"Unsupported discovery packet prefix: {prefix.hex()}")

    if len(v2_view) < _V2_HEADER_LEN + _V2_SIGN_LEN + 16:
        raise MideaProtocolError(f"Discovery inner packet too short: {len(v2_view)} bytes")

    device_id = int.from_bytes(v2_view[20:26], "little")
    encrypted_data = bytes(v2_view[40:-16])
    decrypted = decrypt_aes_ecb(encrypted_data)
    if len(decrypted) < 42:
        raise MideaProtocolError(f"Decrypted discovery payload too short: {len(decrypted)} bytes")

    reported_ip = str(ipaddress.IPv4Address(bytes(decrypted[3::-1])))
    port = _U16_LE.unpack_from(decrypted, 4)[0] or DEFAULT_PORT
    sn = decrypted[8:40].rstrip(b"\x00").decode("utf-8", errors="replace")
    ssid_len = decrypted[40]
    ssid = decrypted[41 : 41 + ssid_len].decode("utf-8", errors="replace")

    device_type = 0xAC
    parts = ssid.split("_")
    if len(parts) >= 2:
        with contextlib.suppress(ValueError):
            device_type = int(parts[1], 16)

    return {
        "ip": ip or reported_ip,
        "port": port,
        "device_id": device_id,
        "sn": sn,
        "ssid": ssid,
        "device_type": device_type,
        "version": version,
    }
