"""Haier uSS v2 (TCP 56800) & UDISCOVERY_UWT (UDP 7083) local LAN protocol and China localKey client."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import functools
import hashlib
import hmac
import json
import logging
import random
import re
import secrets
import ssl
import struct
import time
from typing import Any
import weakref
import zlib

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.net.engine import configure_tcp_socket
from unihome.platforms._lan_common import norm_mac_compact
from unihome.transports.base import NotSupported

from .protocol import HaierProtocolError

_LOG = logging.getLogger(__name__)

USS_PORT = 56800
UDISCOVERY_PORT = 7083

INFO_HELLO = 0
INFO_HELLO_RESP = 1
INFO_HELLO_DONE = 2
INFO_HELLO_DONE_RESP = 3
INFO_HEARTBEAT = 4
INFO_HEARTBEAT_RESP = 5
INFO_BIZ = 0x64

USS_CODE_BASE = 0xEA60
TYPE_BYTE_V2 = 0x01
FLAG_BIZ_ENCRYPTED = 1

EPP_HEAD = b"\xff\xff"
EPP_FRAME_TYPE_CTRL = 0x01
EPP_FRAME_TYPE_REFUSED = 0x03
EPP_CMD_GET_ALL = b"\x4d\x01"
EPP_RPT_STATUS = b"\x6d\x01"
EPP_RPT_ALARM = b"\x0f\x5a"

CAE_OP_REQUEST = 0x2714

_ZERO_IV = b"\x00" * 16
_HDR_STRUCT = struct.Struct(">IHBBIHH")
_HDR_LEN = _HDR_STRUCT.size
_U16_BE = struct.Struct(">H")
_U32_BE = struct.Struct(">I")
_U32_PAIR_BE = struct.Struct(">II")
_BIZ_HDR_STRUCT = struct.Struct(">HI")
_UDISC_HDR_STRUCT = struct.Struct(">I8xI")
_CAE_HDR_STRUCT = struct.Struct(">I36x32sII")
_MAX_USS_BUF = 65536
_UDISC_MAGIC = b"Haier"
_UDISC_CMD_SEARCH = 0x6915
_UDISC_CMD_INFO = 0x684D
_EPP_ESCAPE = b"\xff\x55"

_HEAT_PUMP_MODES = frozenset({"heat_pump", "normal", "eco", "smart", "off", "0", "false"})
_DUAL_HEAT_MODES = frozenset({"dual_heat", "fast_heat", "performance", "1", "true"})

AC_SWING_MODES: tuple[str, ...] = ("off", "vertical", "horizontal", "both")
_AC_MODE_EPP_TO_NAME: dict[int, str] = {
    0: "auto",
    1: "cool",
    2: "heat",
    3: "fan_only",
    4: "dry",
}
_AC_MODE_NAME_TO_EPP: dict[str, int] = {v: k for k, v in _AC_MODE_EPP_TO_NAME.items()}
_AC_FAN_EPP_TO_NAME: dict[int, str] = {
    0: "auto",
    1: "high",
    2: "medium",
    3: "low",
}
_AC_MODEL_PREFIXES = ("KFR", "KFRD", "KFRG", "CAS", "HSU", "AS", "YR-", "AC-")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
_IPV6_RE = re.compile(
    r"\[[0-9a-fA-F:]+\](?::\d{1,5})?"
    r"|(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}(?![0-9a-fA-F:])"
    r"|(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{1,4}:)*::(?:[0-9a-fA-F]{1,4}:)*[0-9a-fA-F]{0,4}(?![0-9a-fA-F:])"
)
_ENDPOINT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.WeakValueDictionary[tuple[str, int], asyncio.Lock]
] = weakref.WeakKeyDictionary()
_CHINA_GW_SSL_CTX: ssl.SSLContext | None = None

CHINA_GW_HOST = "39.107.46.61"
CHINA_GW_PORT = 56262
CHINA_GW_SNI = "gw.haier.net"
CHINA_PACKAGE = "com.haier.uhome.uplus"
_GATEWAY_SALT = b"haier_sdk"
_GATEWAY_AUTH_BLOCK = (
    _U16_BE.pack(len(_GATEWAY_SALT))
    + _GATEWAY_SALT
    + b"\x00" * (-(2 + len(_GATEWAY_SALT)) % 16)
)


def _opt_int(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None

# Trust anchor for Haier's China uSDK MQTT gateway (gw.haier.net).
_CHINA_GW_CA_PEM = """-----BEGIN CERTIFICATE-----
MIIC+zCCAmSgAwIBAgIJALAzf2S68LuUMA0GCSqGSIb3DQEBBAUAMF0xEzARBgNVBAoTCmhhaWVy
IHViaWMxEDAOBgNVBAcTB0JlaUppbmcxEDAOBgNVBAgTB0JlaUppbmcxCzAJBgNVBAYTAkNOMRUw
EwYDVQQDEwxndy5oYWllci5uZXQwHhcNMTQxMDMwMDUyMjQ5WhcNNDQxMDIyMDUyMjQ5WjBdMRMw
EQYDVQQKEwpoYWllciB1YmljMRAwDgYDVQQHEwdCZWlKaW5nMRAwDgYDVQQIEwdCZWlKaW5nMQsw
CQYDVQQGEwJDTjEVMBMGA1UEAxMMZ3cuaGFpZXIubmV0MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCB
iQKBgQDYumqy7zPpMwaCeZz3jORg7aRG3O0SjgVV0XII8v0uUAKUMWTgg4TkCp2CtLU3HcnN1R36
F7fOVtgscmIcqDYrfS8Q1Y5o2WL/j+GJkYvDWx+wZ0OfVCUDjs1sn9+iMD2up00R0XtQNrncj+fJ
OYlkCCFTaBi2aarYQHRM0jjWkwIDAQABo4HCMIG/MAwGA1UdEwQFMAMBAf8wHQYDVR0OBBYEFMai
7HidORmppPsFMPjtKAFHzb+4MIGPBgNVHSMEgYcwgYSAFMai7HidORmppPsFMPjtKAFHzb+4oWGk
XzBdMRMwEQYDVQQKEwpoYWllciB1YmljMRAwDgYDVQQHEwdCZWlKaW5nMRAwDgYDVQQIEwdCZWlK
aW5nMQswCQYDVQQGEwJDTjEVMBMGA1UEAxMMZ3cuaGFpZXIubmV0ggkAsDN/ZLrwu5QwDQYJKoZI
hvcNAQEEBQADgYEAIT0N0QE+YWg6KcEBm3f8T3+EvnzUM+zdojTLUf3lXGhs5RG5RPh8DF/nlYQk
VbUbiP++/dVpewi1ubCdFGlpPA13krct3LhlTDAcypvjwIaWqiN6ugui3M36ue+VSmHCkxdm6bVP
B0EuvUqKTc8+eqe/1SDk2RoOQR67Y4PeH60=
-----END CERTIFICATE-----"""


class LocalKeyRotatedError(HaierProtocolError):
    """Appliance reported a different localKey version than the held key."""

    def __init__(self, device_version: int, held_version: int) -> None:
        super().__init__(
            f"haier localKey rotated on device (device v{device_version} != held v{held_version})"
        )
        self.device_version = device_version
        self.held_version = held_version


@dataclass(frozen=True, slots=True)
class UDiscoveryInfo:
    """Decoded UDISCOVERY_UWT UDP :7083 reply."""

    device_id: str
    host: str
    uplus_id: str = ""
    port: int = USS_PORT
    sdk_version: str = ""
    firmware: tuple[str, ...] = ()
    protocol_tag: str = ""
    cloud_state: int | None = None


@dataclass(frozen=True, slots=True)
class UssMessage:
    """Decoded Haier uSS transport message."""

    info_type: int
    info_code: int
    type_byte: int
    flag: int
    sn: int
    session: int
    payload: bytes


def _ascii_field(buf: bytes, start: int, end: int) -> str:
    if len(buf) < end:
        return ""
    return buf[start:end].split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def build_udiscovery_query() -> bytes:
    """Build the 77-byte UDISCOVERY_UWT UDP :7083 search datagram."""
    payload = bytearray(56)
    payload[0x10:0x15] = b"2.0.0"
    payload[0x18:0x26] = b"UDISCOVERY_SDK"
    return _UDISC_MAGIC + _UDISC_HDR_STRUCT.pack(_UDISC_CMD_SEARCH, len(payload)) + bytes(payload)


def parse_udiscovery_reply(data: bytes) -> UDiscoveryInfo | None:
    """Parse a UDISCOVERY_UWT UDP :7083 reply, or return ``None`` if invalid."""
    if len(data) < 0x49 or data[:5] != _UDISC_MAGIC:
        return None
    (cmd,) = _U32_BE.unpack_from(data, 5)
    if cmd != _UDISC_CMD_INFO:
        return None

    tlvs: dict[int, bytes] = {}
    (count,) = _U32_BE.unpack_from(data, 0x45)
    pos = 0x49
    for _ in range(min(count, 32)):
        if pos + 2 > len(data):
            break
        kind, length = data[pos], data[pos + 1]
        if kind == 0:
            break
        val = data[pos + 2 : pos + 2 + length]
        if len(val) < length:
            break
        tlvs.setdefault(kind, val)
        pos += 2 + length

    dev_id = _ascii_field(data, 0x15, 0x25)
    if not dev_id and 0x01 in tlvs:
        dev_id = tlvs[0x01].split(b"\x00", 1)[0].decode("ascii", "replace").strip()

    cloud_state: int | None = None
    if 0x03 in tlvs and len(tlvs[0x03]) == 4:
        (cloud_state,) = _U32_BE.unpack_from(tlvs[0x03], 0)

    uplus_id = data[0x25:0x45].hex()
    host = _ascii_field(data, 0xE5, 0xF5)
    port = _U16_BE.unpack_from(data, 0xF5)[0] if len(data) >= 0xF7 else USS_PORT
    sdk_ver = _ascii_field(data, 0xFD, 0x102)
    fw = tuple(
        s for s in (_ascii_field(data, 0x105, 0x10D), _ascii_field(data, 0x10D, 0x115)) if s
    )
    proto_tag = _ascii_field(data, 0x115, 0x135)
    return UDiscoveryInfo(
        device_id=dev_id,
        host=host,
        uplus_id=uplus_id,
        port=port or USS_PORT,
        sdk_version=sdk_ver,
        firmware=fw,
        protocol_tag=proto_tag,
        cloud_state=cloud_state,
    )


async def async_udiscovery_sweep(
    *,
    port: int = UDISCOVERY_PORT,
    timeout: float = 2.0,
    broadcast_addr: str = "255.255.255.255",
) -> list[UDiscoveryInfo]:
    """Broadcast a single UDP ``UDISCOVERY_UWT`` query and collect all responding LAN appliances."""
    found: dict[str, UDiscoveryInfo] = {}

    class _SweepProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: Any) -> None:
            info = parse_udiscovery_reply(data)
            if info is None:
                return
            peer_host = str(addr[0]) if isinstance(addr, tuple) and addr else ""
            eff_host = info.host or peer_host
            eff_port = info.port or USS_PORT
            rec = UDiscoveryInfo(
                device_id=info.device_id,
                host=eff_host,
                uplus_id=info.uplus_id,
                port=eff_port,
                sdk_version=info.sdk_version,
                firmware=info.firmware,
                protocol_tag=info.protocol_tag,
                cloud_state=info.cloud_state,
            )
            key = (rec.device_id or rec.host).upper()
            if key:
                found[key] = rec

        def error_received(self, _exc: Exception) -> None:
            pass

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        _SweepProto,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        transport.sendto(build_udiscovery_query(), (broadcast_addr, int(port)))
        await asyncio.sleep(max(0.1, float(timeout)))
    finally:
        transport.close()
    return list(found.values())


async def async_udiscovery_query(host: str, *, timeout: float = 2.0) -> UDiscoveryInfo | None:
    """Send a read-only UDISCOVERY_UWT unicast query on UDP 7083."""

    class _Proto(asyncio.DatagramProtocol):
        def __init__(self, fut: asyncio.Future[UDiscoveryInfo | None]) -> None:
            self._fut = fut

        def datagram_received(self, data: bytes, _addr: Any) -> None:
            if not self._fut.done():
                info = parse_udiscovery_reply(data)
                if info is not None:
                    self._fut.set_result(info)

        def error_received(self, _exc: Exception) -> None:
            if not self._fut.done():
                self._fut.set_result(None)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[UDiscoveryInfo | None] = loop.create_future()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Proto(fut), remote_addr=(host, UDISCOVERY_PORT)
    )
    try:
        transport.sendto(build_udiscovery_query())
        return await asyncio.wait_for(fut, timeout=timeout)
    except TimeoutError:
        return None
    finally:
        transport.close()


def _normalize_device_id(device_id: str) -> bytes:
    clean = norm_mac_compact(device_id)
    if not clean:
        raise HaierProtocolError("haier uSS requires device_id/mac")
    raw = clean.encode("ascii")
    if len(raw) > 32:
        raise HaierProtocolError("device_id exceeds 32 bytes")
    return raw.ljust(32, b"\x00")


def encode_uss(
    info_type: int,
    sn: int,
    payload: bytes = b"",
    *,
    type_byte: int = TYPE_BYTE_V2,
    flag: int = 0,
    session: int = 0,
) -> bytes:
    """Encode a uSS message header and payload."""
    hdr = _HDR_STRUCT.pack(
        USS_CODE_BASE + info_type,
        len(payload) + 0x0A,
        type_byte & 0xFF,
        flag & 0xFF,
        sn & 0xFFFFFFFF,
        0,
        session & 0xFFFF,
    )
    return hdr + payload


def decode_uss(buf: bytes | bytearray | memoryview) -> tuple[UssMessage, int]:
    """Decode one uSS message from *buf*, returning ``(message, bytes_consumed)``."""
    if len(buf) < _HDR_LEN:
        raise HaierProtocolError("incomplete uSS frame")
    info_code, length, type_byte, flag, sn, _code2, session = _HDR_STRUCT.unpack_from(buf, 0)
    if length < 0x0A or info_code < USS_CODE_BASE:
        raise HaierProtocolError(f"invalid uSS header: code=0x{info_code:x} len={length}")
    total = 6 + length
    if len(buf) < total:
        raise HaierProtocolError("incomplete uSS frame body")
    msg = UssMessage(
        info_type=info_code - USS_CODE_BASE,
        info_code=info_code,
        type_byte=type_byte,
        flag=flag,
        sn=sn,
        session=session,
        payload=bytes(buf[_HDR_LEN:total]),
    )
    return msg, total


def hello_frame(device_id: str, *, sn: int = 1) -> bytes:
    """Build uSS v2 HELLO frame for *device_id*."""
    return encode_uss(INFO_HELLO, sn, _normalize_device_id(device_id), type_byte=TYPE_BYTE_V2)


def parse_hello_resp(
    msg: UssMessage, *, expected_version: int | None = None
) -> tuple[int, int]:
    """Validate HELLO_RESP and return ``(session, localkey_version)``."""
    if msg.info_type != INFO_HELLO_RESP:
        raise HaierProtocolError(f"unexpected uSS handshake reply 0x{msg.info_code:x}")
    if len(msg.payload) < 8:
        raise HaierProtocolError("truncated uSS HELLO_RESP payload")
    status, version = _U32_PAIR_BE.unpack_from(msg.payload, 0)
    if status != 1:
        raise HaierProtocolError(
            f"haier uSS rejected handshake (status={status}); check device_id/mac"
        )
    if expected_version is not None and version and version != expected_version:
        raise LocalKeyRotatedError(version, expected_version)
    return msg.session, version


@functools.lru_cache(maxsize=16)
def uss_aes_key(local_key: str) -> bytes:
    """Derive 16-byte uSS AES-128 key as MD5 of the 32-char ASCII hex *local_key*."""
    clean = local_key.strip()
    if not clean:
        raise HaierProtocolError("haier uSS requires localKey")
    return hashlib.md5(clean.encode("ascii")).digest()


@functools.lru_cache(maxsize=16)
def _uss_cipher(key: bytes) -> Cipher:
    return Cipher(algorithms.AES(key), modes.CBC(_ZERO_IV))


def _aes_cbc(key: bytes, data: bytes | bytearray | memoryview, *, decrypt: bool) -> bytes:
    cipher = _uss_cipher(key)
    op = cipher.decryptor() if decrypt else cipher.encryptor()
    return op.update(data) + op.finalize()


def destuff_epp(blob: bytes) -> bytes:
    """Unescape ``FF 55 -> FF`` inside any EPP frame carried by *blob*."""
    at = blob.find(EPP_HEAD)
    if at < 0:
        return blob
    body = blob[at + 2 :]
    if _EPP_ESCAPE not in body:
        return blob
    return blob[: at + 2] + body.replace(_EPP_ESCAPE, b"\xff")


def stuff_epp(frame: bytes) -> bytes:
    """Escape ``FF -> FF 55`` after the leading ``FF FF`` delimiter of *frame*."""
    if not frame.startswith(EPP_HEAD):
        return frame
    body = frame[2:]
    if b"\xff" not in body:
        return frame
    return EPP_HEAD + body.replace(b"\xff", _EPP_ESCAPE)


def biz_decrypt(ciphertext: bytes, local_key: str) -> tuple[int, bytes]:
    """Decrypt a uSS biz-data payload, verify integrity MD5, and return ``(biz_sn, body)``."""
    n = (len(ciphertext) // 16) * 16
    if n < 48:
        raise HaierProtocolError("uSS biz ciphertext too short")
    pt = _aes_cbc(uss_aes_key(local_key), ciphertext[:n], decrypt=True)
    rawlen, sn = _BIZ_HDR_STRUCT.unpack_from(pt, 0)
    datalen = rawlen - 0x28
    if not 0x28 < rawlen <= min(len(ciphertext) - 2, 0xE028) or 0x2A + datalen > len(pt):
        raise HaierProtocolError(
            f"uSS biz decrypt bad rawlen={rawlen} (payload={len(ciphertext)}B); check localKey"
        )
    if not hmac.compare_digest(hashlib.md5(pt[0x26 : 0x26 + datalen + 4]).digest(), pt[6:22]):
        raise HaierProtocolError("uSS biz MD5 integrity check failed; wrong or stale localKey")
    return sn, destuff_epp(pt[0x2A : 0x2A + datalen])


def biz_encrypt(sn: int, data: bytes, local_key: str, *, pre4: bytes | None = None) -> bytes:
    """Encrypt an outbound biz-data payload with AES-128-CBC (IV=0) and 5-digit nonce trailer."""
    if pre4 is None:
        nonce5 = f"{random.randint(10000, 99999)}".encode("ascii")
    elif len(pre4) >= 5:
        nonce5 = pre4[:5]
    else:
        nonce5 = pre4 + f"{random.randint(0, 9)}".encode("ascii")
    pre4b = nonce5[:4]
    rawlen = 0x28 + len(data)
    pt = (
        _BIZ_HDR_STRUCT.pack(rawlen, sn & 0xFFFFFFFF)
        + hashlib.md5(pre4b + data).digest()
        + b"\x00" * 16
        + pre4b
        + data
    )
    if len(pt) % 16:
        pt += b"\x00" * (16 - len(pt) % 16)
    return _aes_cbc(uss_aes_key(local_key), pt, decrypt=False) + nonce5


def build_epp_frame(frame_type: int, cmd: bytes, data: bytes = b"") -> bytes:
    """Build an EPP ``FF FF | len | 00*6 | type | cmd(2) | data | checksum`` frame."""
    if len(cmd) != 2:
        raise HaierProtocolError("EPP cmd must be exactly 2 bytes")
    payload = b"\x00" * 6 + bytes([frame_type & 0xFF]) + cmd + data
    body = bytes([len(payload) + 1]) + payload
    checksum = (sum(body) + 0x55 * body.count(0xFF)) & 0xFF
    return EPP_HEAD + body + bytes([checksum])


_EPP_GET_ALL_FRAME = build_epp_frame(EPP_FRAME_TYPE_CTRL, EPP_CMD_GET_ALL)


def build_cae_op_request(epp_frame: bytes, device_id: str, counter: int = 1) -> bytes:
    """Wrap an EPP frame inside a CAE 0x2714 outbound request envelope."""
    wire = stuff_epp(epp_frame)
    return _CAE_HDR_STRUCT.pack(CAE_OP_REQUEST, _normalize_device_id(device_id), counter, len(wire)) + wire


def read_epp_field(data: bytes, start_word: int, start_bit: int, length: int) -> int | None:
    """Extract an unsigned bitfield from a 16-bit big-endian word array (1-based *start_word*)."""
    if start_word < 1 or length <= 0:
        return None
    high = start_word - start_bit // 16
    low = start_word - (start_bit + length - 1) // 16
    end = 2 * high
    if low < 1 or end > len(data):
        return None
    if high == low:
        raw = _U16_BE.unpack_from(data, 2 * (low - 1))[0]
    else:
        raw = int.from_bytes(data[2 * (low - 1) : end], "big")
    return (raw >> (start_bit % 16)) & ((1 << length) - 1)


def _epp_frame_parts(blob: bytes) -> tuple[int, bytes, bytes] | None:
    at = blob.find(EPP_HEAD)
    if at < 0 or len(blob) < at + 13:
        return None
    declared = blob[at + 2]
    end = at + 2 + declared  # byte immediately before checksum is end - 1
    if declared < 10 or end >= len(blob):
        data = blob[at + 12 : -1] if len(blob) > at + 13 else b""
    else:
        data = blob[at + 12 : end]
    return blob[at + 9], bytes(blob[at + 10 : at + 12]), data


def _endpoint_lock(host: str, port: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _ENDPOINT_LOCKS.get(loop)
    if locks is None:
        locks = weakref.WeakValueDictionary()
        _ENDPOINT_LOCKS[loop] = locks
    key = (host.strip(), int(port))
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def _redact_host_in_error(text: Any, host: str = "") -> str:
    s = str(text or "")
    h = (host or "").strip()
    if h and h in s:
        s = s.replace(h, "[REDACTED]")
    s = _IPV4_RE.sub("[REDACTED]", s)
    return _IPV6_RE.sub("[REDACTED]", s)


def _reraise_redacted(err: Exception, host: str) -> None:
    if isinstance(err, (LocalKeyRotatedError, NotSupported)):
        raise err
    msg = _redact_host_in_error(err, host)
    if isinstance(err, TimeoutError):
        raise TimeoutError(msg) from err
    if isinstance(err, HaierProtocolError):
        raise HaierProtocolError(msg) from err
    raise HaierProtocolError(msg or type(err).__name__) from err


def _is_ac_target(model: str = "", category: str = "") -> bool:
    cat = (category or "").strip().lower()
    if cat == "climate":
        return True
    if cat and cat != "climate":
        return False
    m = (model or "").strip().upper()
    return bool(m) and m.startswith(_AC_MODEL_PREFIXES)


def _is_lhpa200_target(model: str = "", category: str = "") -> bool:
    if _is_ac_target(model, category):
        return False
    cat = (category or "").strip().lower()
    if cat and cat != "water_heater":
        return False
    m = (model or "").strip().lower()
    return (not m) or ("lhpa200" in m) or ("gk0gxp009" in m)


def unify_ac_swing(vertical: bool, horizontal: bool) -> str:
    """Combine vertical and horizontal swing flags into unified 4-way AC swing mode."""
    if vertical and horizontal:
        return "both"
    if vertical:
        return "vertical"
    if horizontal:
        return "horizontal"
    return "off"


def split_ac_swing(mode: Any) -> tuple[bool, bool]:
    """Split unified 4-way AC swing mode into ``(vertical, horizontal)`` booleans."""
    if isinstance(mode, bool):
        return (mode, mode)
    low = str(mode or "").strip().lower()
    if low in ("off", "none", "关闭", "false", "0"):
        return (False, False)
    if low in ("vertical", "up_down", "ud", "上下摆风", "上下"):
        return (True, False)
    if low in ("horizontal", "left_right", "lr", "左右摆风", "左右"):
        return (False, True)
    if low in ("both", "all", "4way", "4-way", "on", "true", "1", "上下左右", "全向摆风"):
        return (True, True)
    raise HaierProtocolError(f"unsupported AC swing mode: {mode!r}")


def decode_lhpa200_status(
    blob: bytes,
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    """Decode a decrypted CAE/EPP ``6D01`` blob for ``LHPA200-1.0HU1``."""
    parts = _parts if _parts is not None else _epp_frame_parts(blob)
    if parts is None:
        return None
    frame_type, cmd, data = parts
    if frame_type == EPP_FRAME_TYPE_REFUSED or cmd == EPP_RPT_ALARM:
        return None
    if cmd != EPP_RPT_STATUS and len(data) < 46:
        return None
    if len(data) < 48:
        return None

    cur_temp = data[0]
    tgt_temp = data[1]
    odd_hot = _U16_BE.unpack_from(data, 4)[0]
    run_power = data[10]
    env_temp = data[36]
    energy_saved = _U32_BE.unpack_from(data, 38)[0]
    w23_hi = data[44]
    w23_lo = data[45]
    defrost = bool((w23_hi >> 4) & 1)
    heating = bool(w23_lo & 0x80)
    dual = bool(w23_lo & 0x40)
    power = bool(w23_lo & 0x01)

    return {
        "power": power,
        "mode": "dual_heat" if dual else "heat_pump",
        "target_temp": float(tgt_temp + 30),
        "current_temp": float(cur_temp),
        "ambient_temp": float((env_temp or 50) - 50),
        "heating": heating,
        "work_status": "加热" if heating else "保温",
        "defrost": defrost,
        "power_w": float(run_power * 100),
        "energy_kwh": float(energy_saved),
        "dual_heater": dual,
        "odd_hot_water": float(odd_hot),
    }


def decode_ac_status(
    blob: bytes,
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    """Decode a decrypted CAE/EPP ``6D01`` blob for Haier AC models with 4-way swing."""
    parts = _parts if _parts is not None else _epp_frame_parts(blob)
    if parts is None:
        return None
    frame_type, cmd, data = parts
    if frame_type == EPP_FRAME_TYPE_REFUSED or cmd == EPP_RPT_ALARM:
        return None
    if cmd != EPP_RPT_STATUS or len(data) < 12:
        return None

    tgt_temp = float(data[1] + 16)
    mode_name = _AC_MODE_EPP_TO_NAME.get(data[2], "auto")
    fan_name = _AC_FAN_EPP_TO_NAME.get(data[3], "auto")
    swing_bits = data[4]
    vert = bool(swing_bits & 0x01)
    horiz = bool(swing_bits & 0x02)
    power = bool(data[5] & 0x01)
    cur_temp = float(data[21] if len(data) >= 22 else data[11])
    return {
        "power": power,
        "mode": mode_name,
        "target_temp": tgt_temp,
        "current_temp": cur_temp,
        "fan_speed": fan_name,
        "vertical_swing": vert,
        "horizontal_swing": horiz,
        "swing": unify_ac_swing(vert, horiz),
    }


def _clamp_target_temp(value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HaierProtocolError(f"invalid target_temp value: {value!r}")
    return max(lo, min(hi, round(float(value))))


_LHPA200_MODE_EPP: dict[str, int] = {
    "eco": 0,
    "smart": 1,
    "fast_heat": 2,
    "vacation": 3,
}


def encode_lhpa200_command(attr: str, value: Any) -> bytes:
    """Build an outbound EPP ``5Dxx`` control frame for writable ``LHPA200-1.0HU1`` attributes."""
    if attr == "power":
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x00", _U16_BE.pack(1 if bool(value) else 0))
    if attr == "target_temp":
        temp = _clamp_target_temp(value, 35, 75)
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x01", _U16_BE.pack(temp - 30))
    if attr == "running_mode":
        if isinstance(value, bool):
            raise HaierProtocolError(f"unsupported running_mode: {value!r}")
        if isinstance(value, str) and value.strip().lower() in _LHPA200_MODE_EPP:
            code = _LHPA200_MODE_EPP[value.strip().lower()]
        elif isinstance(value, (int, float)):
            code = max(0, min(14, int(value) - 1))
        elif isinstance(value, str):
            try:
                code = max(0, min(14, int(value.strip()) - 1))
            except ValueError as err:
                raise HaierProtocolError(f"unsupported running_mode: {value!r}") from err
        else:
            raise HaierProtocolError(f"unsupported running_mode: {value!r}")
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x04", _U16_BE.pack(code))
    if attr == "mode":
        if isinstance(value, bool):
            flag = 1 if value else 0
        elif isinstance(value, (int, float)) and int(value) in (0, 1):
            flag = int(value)
        elif isinstance(value, str):
            low = value.strip().lower()
            if low in _HEAT_PUMP_MODES:
                flag = 0
            elif low in _DUAL_HEAT_MODES:
                flag = 1
            else:
                raise HaierProtocolError(f"unsupported haier mode: {value!r}")
        else:
            raise HaierProtocolError(f"unsupported haier mode: {value!r}")
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x05", _U16_BE.pack(flag))
    if attr == "dual_heater":
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x05", _U16_BE.pack(1 if bool(value) else 0))
    raise NotSupported(f"haier uSS attribute not writable: {attr}")


def encode_ac_command(attr: str, value: Any) -> bytes:
    """Build an outbound EPP ``5Dxx`` control frame for Haier AC models (including 4-way swing)."""
    if attr == "power":
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x00", _U16_BE.pack(1 if bool(value) else 0))
    if attr == "target_temp":
        temp = _clamp_target_temp(value, 16, 30)
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x01", _U16_BE.pack(temp - 16))
    if attr == "mode":
        low = str(value or "").strip().lower()
        code = _AC_MODE_NAME_TO_EPP.get(low)
        if code is None:
            raise HaierProtocolError(f"unsupported AC mode: {value!r}")
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x02", _U16_BE.pack(code))
    if attr == "swing":
        vert, horiz = split_ac_swing(value)
        mask = (1 if vert else 0) | (2 if horiz else 0)
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x03", _U16_BE.pack(mask))
    if attr == "vertical_swing":
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x03", _U16_BE.pack(1 if bool(value) else 0))
    if attr == "horizontal_swing":
        return build_epp_frame(EPP_FRAME_TYPE_CTRL, b"\x5d\x04", _U16_BE.pack(2 if bool(value) else 0))
    raise NotSupported(f"haier AC uSS attribute not writable: {attr}")


def _decode_status_for_target(
    blob: bytes,
    *,
    model: str = "",
    category: str = "",
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    if _is_ac_target(model, category):
        return decode_ac_status(blob, _parts=_parts)
    if _is_lhpa200_target(model, category):
        return decode_lhpa200_status(blob, _parts=_parts)
    return None


def _encode_command_for_target(
    attr: str,
    value: Any,
    *,
    model: str = "",
    category: str = "",
) -> bytes:
    if _is_ac_target(model, category):
        return encode_ac_command(attr, value)
    if _is_lhpa200_target(model, category):
        return encode_lhpa200_command(attr, value)
    raise NotSupported(f"haier uSS attribute not writable: {attr}")


async def _read_uss_until(
    reader: asyncio.StreamReader,
    buf: bytearray,
    timeout: float,
    *,
    expect_type: int,
) -> UssMessage:
    deadline = time.monotonic() + max(0.1, float(timeout))
    while True:
        if buf:
            pos = 0
            mv = memoryview(buf)
            try:
                while pos < len(mv):
                    sub = mv[pos:]
                    try:
                        msg, consumed = decode_uss(sub)
                    except HaierProtocolError as err:
                        if "incomplete" in str(err):
                            break
                        raise
                    finally:
                        sub.release()
                    pos += consumed
                    if msg.info_type == expect_type:
                        return msg
            finally:
                mv.release()
                if pos:
                    del buf[:pos]
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"timed out waiting for uSS info_type={expect_type}")
        chunk = await asyncio.wait_for(reader.read(4096), timeout=rem)
        if not chunk:
            raise HaierProtocolError(f"peer closed before uSS info_type={expect_type}")
        buf.extend(chunk)
        if len(buf) > _MAX_USS_BUF:
            raise HaierProtocolError("uSS receive buffer exceeded limit")


async def _perform_uss_handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    buf: bytearray,
    device_id: str,
    local_key: str,
    timeout: float,
    *,
    expected_version: int | None = None,
) -> tuple[int, int, int, int]:
    """Run uSS v2 HELLO / HELLO_DONE handshake, returning ``(session, speak, biz_sn, kv)``."""
    writer.write(hello_frame(device_id, sn=1))
    await asyncio.wait_for(writer.drain(), timeout=timeout)

    resp = await _read_uss_until(reader, buf, timeout, expect_type=INFO_HELLO_RESP)
    session, kv = parse_hello_resp(resp, expected_version=expected_version)
    speak = resp.type_byte or TYPE_BYTE_V2

    writer.write(encode_uss(INFO_HELLO_DONE, 2, b"", type_byte=speak, session=session))
    await asyncio.wait_for(writer.drain(), timeout=timeout)

    done = await _read_uss_until(reader, buf, timeout, expect_type=INFO_HELLO_DONE_RESP)
    _, done_body = biz_decrypt(done.payload, local_key)
    if len(done_body) < 4:
        raise HaierProtocolError("uSS HELLO_DONE_RESP missing session sequence base")
    (biz_sn,) = _U32_BE.unpack_from(done_body, 0)
    return session, speak, biz_sn, kv


async def _uss_session(
    host: str,
    device_id: str,
    local_key: str,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    outbound_epp: bytes | None = None,
    op_counter: int = 1,
    raise_on_refusal: bool = False,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    resolved_did = norm_mac_compact(device_id)
    if not resolved_did:
        uinfo = await async_udiscovery_query(host, timeout=min(float(timeout), 2.0))
        if uinfo is not None and uinfo.device_id:
            resolved_did = norm_mac_compact(uinfo.device_id)
    if not resolved_did:
        raise HaierProtocolError("haier uSS requires mac/device_id (UDISCOVERY returned none)")
    if not local_key or not local_key.strip():
        raise HaierProtocolError("haier uSS requires localKey")

    async with _endpoint_lock(host, port):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        except Exception as err:
            _reraise_redacted(err, host)
        configure_tcp_socket(writer)
        buf = bytearray()
        try:
            session, speak, biz_sn, kv = await _perform_uss_handshake(
                reader,
                writer,
                buf,
                resolved_did,
                local_key,
                timeout,
                expected_version=expected_version,
            )

            if outbound_epp is not None:
                cae = build_cae_op_request(outbound_epp, resolved_did, counter=op_counter)
                ct = biz_encrypt(biz_sn, cae, local_key)
                writer.write(
                    encode_uss(INFO_BIZ, 0, ct, type_byte=speak, flag=FLAG_BIZ_ENCRYPTED, session=session)
                )
                await asyncio.wait_for(writer.drain(), timeout=timeout)

            cached_attrs: dict[str, Any] | None = None
            live_attrs: dict[str, Any] | None = None
            refused = False
            auto_queried = outbound_epp is not None
            deadline = time.monotonic() + max(0.2, float(timeout))
            passive_wait_until = min(deadline, time.monotonic() + 0.5)

            while True:
                if buf:
                    pos = 0
                    mv = memoryview(buf)
                    try:
                        while pos < len(mv):
                            sub = mv[pos:]
                            try:
                                msg, consumed = decode_uss(sub)
                            except HaierProtocolError as err:
                                if "incomplete" in str(err):
                                    break
                                raise
                            finally:
                                sub.release()
                            pos += consumed
                            if len(msg.payload) < 48:
                                continue
                            _, body = biz_decrypt(msg.payload, local_key)
                            parts = _epp_frame_parts(body)
                            if parts is not None and parts[0] == EPP_FRAME_TYPE_REFUSED:
                                refused = True
                                continue
                            decoded = _decode_status_for_target(
                                body, model=model, category=category, _parts=parts
                            )
                            if decoded is not None:
                                ft = parts[0] if parts is not None else 0
                                if ft == 0x02 or (ft != 0x06 and cached_attrs is not None):
                                    live_attrs = decoded
                                elif cached_attrs is None:
                                    cached_attrs = decoded
                    finally:
                        mv.release()
                        if pos:
                            del buf[:pos]

                if live_attrs is not None or (not auto_queried and cached_attrs is not None):
                    break
                now = time.monotonic()
                rem = deadline - now
                if rem <= 0:
                    break
                if not auto_queried and now >= passive_wait_until:
                    cae = build_cae_op_request(
                        _EPP_GET_ALL_FRAME,
                        resolved_did,
                        counter=op_counter,
                    )
                    ct = biz_encrypt(biz_sn, cae, local_key)
                    writer.write(
                        encode_uss(
                            INFO_BIZ, 0, ct, type_byte=speak, flag=FLAG_BIZ_ENCRYPTED, session=session
                        )
                    )
                    await asyncio.wait_for(writer.drain(), timeout=rem)
                    auto_queried = True
                    continue
                wait_s = rem if auto_queried else max(0.02, passive_wait_until - now)
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=wait_s)
                except TimeoutError:
                    if not auto_queried:
                        continue
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > _MAX_USS_BUF:
                    break

            best = live_attrs if live_attrs is not None else cached_attrs
            if raise_on_refusal and refused and live_attrs is None:
                raise HaierProtocolError("haier appliance refused outbound command")
            if best is None:
                if outbound_epp is not None:
                    return {}, kv
                raise HaierProtocolError("no decodable uSS 6D01 status frame received")
            return best, kv
        except Exception as err:
            _reraise_redacted(err, host)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)


async def uss_read_status(
    host: str,
    device_id: str,
    local_key: str,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    active_query: bool = False,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    """Read live appliance attributes over Haier uSS v2 TCP 56800."""
    epp = _EPP_GET_ALL_FRAME if active_query else None
    return await _uss_session(
        host,
        device_id,
        local_key,
        port=port,
        timeout=timeout,
        expected_version=expected_version,
        outbound_epp=epp,
        model=model,
        category=category,
    )


async def uss_set_property(
    host: str,
    device_id: str,
    local_key: str,
    attr: str,
    value: Any,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    """Send an EPP control command over Haier uSS v2 and return updated state and key version."""
    epp = _encode_command_for_target(attr, value, model=model, category=category)
    try:
        attrs, kv = await _uss_session(
            host,
            device_id,
            local_key,
            port=port,
            timeout=timeout,
            expected_version=expected_version,
            outbound_epp=epp,
            raise_on_refusal=True,
            model=model,
            category=category,
        )
    except Exception as err:
        _reraise_redacted(err, host)
    if not attrs:
        attrs = {attr: value}
    return attrs, kv


def _is_transient_peer_drop(err: Exception | None) -> bool:
    if err is None:
        return False
    if isinstance(err, (ConnectionResetError, BrokenPipeError, EOFError, TimeoutError)):
        return True
    if isinstance(err, LocalKeyRotatedError):
        return False
    return "peer closed connection" in str(err).lower()


class HaierUssSession:
    """Persistent Haier uSS v2 TCP 56800 session with passive push, 4D01 keepalive, and 0xEA64 RTT probe."""

    __slots__ = (
        "_attrs",
        "_biz_sn",
        "_biz_waiters",
        "_clock",
        "_cmd_fut",
        "_cmd_lock",
        "_connected",
        "_hb_fut",
        "_hb_sn",
        "_ka_task",
        "_last_biz_at",
        "_last_error",
        "_last_key_refresh_at",
        "_last_rtt_ms",
        "_last_rx_at",
        "_localkey_version",
        "_on_key_refresh",
        "_on_rtt",
        "_on_state",
        "_on_status",
        "_op_counter",
        "_reader",
        "_ready_ev",
        "_resolved_did",
        "_send_lock",
        "_session_id",
        "_speak",
        "_stopped",
        "_task",
        "_writer",
        "category",
        "expected_version",
        "host",
        "keepalive_s",
        "local_key",
        "model",
        "port",
        "timeout",
    )

    def __init__(
        self,
        host: str,
        device_id: str,
        local_key: str,
        *,
        port: int = USS_PORT,
        timeout: float = 4.0,
        keepalive_s: float = 9.0,
        expected_version: int | None = None,
        model: str = "",
        category: str = "",
        on_status: Callable[[dict[str, Any], int], None] | None = None,
        on_state: Callable[[bool, Exception | None], None] | None = None,
        on_rtt: Callable[[float], None] | None = None,
        on_key_refresh: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.local_key = local_key
        self.timeout = max(0.3, float(timeout))
        self.keepalive_s = max(0.2, float(keepalive_s))
        self.expected_version = expected_version
        self.model = model
        self.category = category
        self._on_status = on_status
        self._on_state = on_state
        self._on_rtt = on_rtt
        self._on_key_refresh = on_key_refresh
        self._last_key_refresh_at = -1e9
        self._clock = clock

        self._resolved_did = norm_mac_compact(device_id)
        self._stopped = False
        self._connected = False
        self._attrs: dict[str, Any] = {}
        self._localkey_version = 0
        self._last_rtt_ms: float | None = None
        self._last_error: Exception | None = None

        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._task: asyncio.Task[None] | None = None
        self._ka_task: asyncio.Task[None] | None = None
        self._ready_ev = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._cmd_lock = asyncio.Lock()
        self._cmd_fut: asyncio.Future[dict[str, Any]] | None = None
        self._hb_fut: asyncio.Future[float] | None = None
        self._biz_waiters: list[asyncio.Future[None]] = []

        self._session_id = 0
        self._speak = TYPE_BYTE_V2
        self._biz_sn = 0
        self._op_counter = 1
        self._hb_sn = 3
        self._last_rx_at = 0.0
        self._last_biz_at = 0.0

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def attrs(self) -> dict[str, Any]:
        return dict(self._attrs)

    @property
    def localkey_version(self) -> int:
        return self._localkey_version

    @property
    def last_rtt_ms(self) -> float | None:
        return self._last_rtt_ms

    def start(self) -> None:
        """Start background uSS v2 session supervisor without blocking."""
        self._stopped = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._supervisor(), name=f"haier_uss:{self.host}")

    async def stop(self) -> None:
        """Close the persistent session and stop background reconnects."""
        self._stopped = True
        tasks = [t for t in (self._ka_task, self._task) if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        self._fail_waiters(HaierProtocolError("haier uSS session closed"))
        await self._close_writer()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._ka_task = None
        self._task = None
        if self._connected:
            self._connected = False
            self._emit_state(False, None)

    async def request_reconnect(self) -> None:
        """Close the active socket so the supervisor reconnects immediately with updated key."""
        await self._close_writer()

    async def wait_ready(self, timeout: float = 3.0) -> dict[str, Any]:
        """Wait for initial appliance status frame on this persistent session."""
        if self._attrs:
            return dict(self._attrs)
        try:
            await asyncio.wait_for(self._ready_ev.wait(), timeout=max(0.1, float(timeout)))
        except TimeoutError as err:
            if self._last_error is not None:
                raise self._last_error from err
            raise
        return dict(self._attrs)

    def _emit_state(self, up: bool, err: Exception | None) -> None:
        if self._on_state is not None:
            with contextlib.suppress(Exception):
                self._on_state(up, err)

    def _notify_biz_waiters(self) -> None:
        for fut in self._biz_waiters:
            if not fut.done():
                fut.set_result(None)
        self._biz_waiters.clear()

    def _fail_waiters(self, err: Exception) -> None:
        if self._cmd_fut is not None and not self._cmd_fut.done():
            self._cmd_fut.set_exception(err)
        if self._hb_fut is not None and not self._hb_fut.done():
            self._hb_fut.set_exception(err)
        self._notify_biz_waiters()

    async def _close_writer(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)

    async def _send_raw(self, frame: bytes) -> None:
        async with self._send_lock:
            writer = self._writer
            if writer is None:
                raise HaierProtocolError("haier uSS session not connected")
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=self.timeout)

    async def _send_biz_epp(self, epp_frame: bytes) -> None:
        async with self._send_lock:
            writer = self._writer
            if writer is None:
                raise HaierProtocolError("haier uSS session not connected")
            cae = build_cae_op_request(epp_frame, self._resolved_did, counter=self._op_counter)
            self._op_counter += 1
            ct = biz_encrypt(self._biz_sn, cae, self.local_key)
            self._biz_sn += 1
            frame = encode_uss(
                INFO_BIZ,
                0,
                ct,
                type_byte=self._speak,
                flag=FLAG_BIZ_ENCRYPTED,
                session=self._session_id,
            )
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=self.timeout)

    async def probe_heartbeat(self, *, timeout_s: float = 1.5) -> float | None:
        if self._stopped or self._writer is None:
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[float] = loop.create_future()
        self._hb_fut = fut
        try:
            async with self._send_lock:
                writer = self._writer
                if writer is None:
                    return None
                sn = self._hb_sn
                self._hb_sn += 1
                t0 = self._clock()
                writer.write(encode_uss(INFO_HEARTBEAT, sn, b"", type_byte=self._speak, session=self._session_id))
                await asyncio.wait_for(writer.drain(), timeout=min(self.timeout, timeout_s))
            t1 = await asyncio.wait_for(fut, timeout=timeout_s)
            rtt_ms = max(0.05, (t1 - t0) * 1000.0)
            self._last_rtt_ms = rtt_ms
            if self._on_rtt is not None:
                with contextlib.suppress(Exception):
                    self._on_rtt(rtt_ms)
            return rtt_ms
        except Exception:
            return None
        finally:
            if self._hb_fut is fut:
                self._hb_fut = None

    async def send_command(self, attr: str, value: Any, *, timeout: float | None = None) -> dict[str, Any]:
        """Send an EPP control write over the live TCP session, falling back if disconnected."""
        epp = _encode_command_for_target(attr, value, model=self.model, category=self.category)
        op_timeout = max(0.3, float(self.timeout if timeout is None else timeout))
        async with self._cmd_lock:
            if not self._connected or self._writer is None:
                try:
                    attrs, kv = await uss_set_property(
                        self.host,
                        self._resolved_did,
                        self.local_key,
                        attr,
                        value,
                        port=self.port,
                        timeout=op_timeout,
                        expected_version=self.expected_version,
                        model=self.model,
                        category=self.category,
                    )
                except Exception as err:
                    _reraise_redacted(err, self.host)
                self._localkey_version = kv
                self._attrs.update(attrs)
                return dict(attrs)

            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._cmd_fut = fut
            try:
                await self._send_biz_epp(epp)
                attrs = await asyncio.wait_for(fut, timeout=op_timeout)
                return attrs or {attr: value}
            except Exception as err:
                _reraise_redacted(err, self.host)
            finally:
                if self._cmd_fut is fut:
                    self._cmd_fut = None

    async def _query_4d01(self) -> bool:
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._biz_waiters.append(fut)
        try:
            await self._send_biz_epp(_EPP_GET_ALL_FRAME)
            await asyncio.wait_for(fut, timeout=min(self.timeout, 4.0))
            return True
        except TimeoutError:
            return False
        finally:
            if fut in self._biz_waiters:
                self._biz_waiters.remove(fut)

    async def _keepalive_loop(self, initial_ev: asyncio.Event) -> None:
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(initial_ev.wait(), timeout=0.5)
            if not initial_ev.is_set() and not self._stopped and self._writer is not None:
                await self._query_4d01()
            await self.probe_heartbeat(timeout_s=min(self.timeout, 1.5))

            next_sleep = self.keepalive_s
            hb_every = max(1, round(60.0 / self.keepalive_s))
            cycle = 0
            while not self._stopped and self._writer is not None:
                await asyncio.sleep(next_sleep)
                if self._stopped or self._writer is None:
                    break
                cycle_t0 = self._clock()
                since_biz = cycle_t0 - self._last_biz_at
                if since_biz < self.keepalive_s:
                    next_sleep = max(min(0.1, self.keepalive_s), self.keepalive_s - since_biz)
                    continue
                cycle += 1
                # 4D01 refreshes all attributes and resets the module's 17s INFO_BIZ watchdog.
                ok = await self._query_4d01()
                if (self._clock() - self._last_rx_at) > (self.keepalive_s + max(self.timeout, 6.0)):
                    await self._close_writer()
                    break
                if self._last_rtt_ms is None or not ok or (cycle % hb_every == 0):
                    await self.probe_heartbeat(timeout_s=min(self.timeout, 1.5))
                elapsed = max(0.0, self._clock() - cycle_t0)
                next_sleep = max(min(0.1, self.keepalive_s), self.keepalive_s - elapsed)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._close_writer()

    async def _read_loop(self, reader: asyncio.StreamReader, buf: bytearray, initial_ev: asyncio.Event) -> None:
        while not self._stopped:
            if buf:
                pos = 0
                mv = memoryview(buf)
                try:
                    while pos < len(mv):
                        sub = mv[pos:]
                        try:
                            msg, consumed = decode_uss(sub)
                        except HaierProtocolError as err:
                            if "incomplete" in str(err):
                                break
                            raise
                        finally:
                            sub.release()
                        pos += consumed
                        self._last_rx_at = self._clock()
                        if msg.info_type == INFO_HEARTBEAT_RESP:
                            if self._hb_fut is not None and not self._hb_fut.done():
                                self._hb_fut.set_result(self._last_rx_at)
                            continue
                        if msg.info_type != INFO_BIZ or len(msg.payload) < 48:
                            continue
                        _, body = biz_decrypt(msg.payload, self.local_key)
                        self._last_biz_at = self._last_rx_at
                        if self._biz_waiters:
                            self._notify_biz_waiters()
                        parts = _epp_frame_parts(body)
                        if parts is not None and parts[0] == EPP_FRAME_TYPE_REFUSED:
                            if self._cmd_fut is not None and not self._cmd_fut.done():
                                self._cmd_fut.set_exception(
                                    HaierProtocolError("haier appliance refused outbound command")
                                )
                            continue
                        decoded = _decode_status_for_target(
                            body, model=self.model, category=self.category, _parts=parts
                        )
                        if decoded is not None:
                            ft = parts[0] if parts is not None else 0
                            self._attrs.update(decoded)
                            self._ready_ev.set()
                            initial_ev.set()
                            if self._on_status is not None:
                                with contextlib.suppress(Exception):
                                    self._on_status(decoded, ft)
                            if self._cmd_fut is not None and not self._cmd_fut.done() and (ft == 0x02 or ft != 0x06):
                                self._cmd_fut.set_result(dict(decoded) if self._on_status is not None else decoded)
                finally:
                    mv.release()
                    if pos:
                        del buf[:pos]
                        if not buf and buf.__sizeof__() > 8192:
                            buf = bytearray()

            chunk = await reader.read(4096)
            if not chunk:
                raise HaierProtocolError("haier uSS peer closed connection")
            buf.extend(chunk)
            if len(buf) > _MAX_USS_BUF:
                raise HaierProtocolError("uSS receive buffer exceeded limit")

    async def _try_refresh_key(self) -> bool:
        if self._on_key_refresh is None:
            return False
        now = self._clock()
        if now - self._last_key_refresh_at < 120.0:
            return False
        self._last_key_refresh_at = now
        with contextlib.suppress(Exception):
            res = self._on_key_refresh(self._resolved_did)
            if asyncio.iscoroutine(res):
                res = await res
            if (
                isinstance(res, tuple)
                and len(res) == 2
                and isinstance(res[0], str)
                and res[0].strip()
            ):
                new_key, new_vers = res[0].strip(), res[1]
                changed = new_key != self.local_key or new_vers != self.expected_version
                self.local_key = new_key
                self.expected_version = new_vers
                return changed
        return False

    async def _supervisor(self) -> None:
        backoff = 1.0
        fail_streak = 0
        transient_drops = 0
        had_silent_retry = False
        connected_at = 0.0
        try:
            while not self._stopped:
                err_out: Exception | None = None
                silent_retry = False
                try:
                    if not self._resolved_did:
                        uinfo = await async_udiscovery_query(self.host, timeout=min(self.timeout, 2.0))
                        if uinfo is not None and uinfo.device_id:
                            self._resolved_did = norm_mac_compact(uinfo.device_id)
                    if not self._resolved_did:
                        raise HaierProtocolError("haier uSS requires mac/device_id (UDISCOVERY returned none)")
                    if not self.local_key or not self.local_key.strip():
                        await self._try_refresh_key()
                    if not self.local_key or not self.local_key.strip():
                        raise HaierProtocolError("haier uSS requires localKey")

                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(self.host, self.port), timeout=self.timeout
                    )
                    configure_tcp_socket(writer)
                    buf = bytearray()
                    self._writer = writer
                    self._reader = reader

                    session, speak, biz_sn, kv = await _perform_uss_handshake(
                        reader,
                        writer,
                        buf,
                        self._resolved_did,
                        self.local_key,
                        self.timeout,
                        expected_version=self.expected_version,
                    )

                    self._session_id = session
                    self._speak = speak
                    self._biz_sn = biz_sn
                    self._op_counter = 1
                    self._hb_sn = 3
                    self._localkey_version = kv
                    now = self._clock()
                    self._last_rx_at = now
                    self._last_biz_at = now
                    self._last_error = None
                    backoff = 1.0
                    fail_streak = 0
                    connected_at = now
                    self._connected = True
                    had_silent_retry = False
                    self._emit_state(True, None)

                    initial_ev = asyncio.Event()
                    self._ka_task = asyncio.create_task(
                        self._keepalive_loop(initial_ev), name=f"haier_uss_ka:{self.host}"
                    )
                    await self._read_loop(reader, buf, initial_ev)
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    err_out = err
                    self._last_error = err
                finally:
                    if self._ka_task is not None and not self._ka_task.done():
                        self._ka_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await self._ka_task
                    self._ka_task = None
                    self._fail_waiters(err_out or HaierProtocolError("haier uSS session disconnected"))
                    await self._close_writer()
                    # Clear transient session state so reconnects renegotiate cleanly.
                    self._session_id = 0
                    self._speak = TYPE_BYTE_V2
                    self._biz_sn = 0
                    self._op_counter = 1
                    self._hb_sn = 3
                    was_up = self._connected
                    self._connected = False
                    if was_up and not self._stopped and _is_transient_peer_drop(err_out):
                        if self._clock() - connected_at >= 30.0:
                            transient_drops = 0
                        transient_drops += 1
                        if transient_drops <= 2:
                            silent_retry = True
                            had_silent_retry = True
                            _LOG.debug(
                                "haier uSS: transient peer disconnect (%s); reconnecting immediately",
                                _redact_host_in_error(err_out, self.host),
                            )
                    if not silent_retry and (was_up or had_silent_retry or err_out is not None):
                        had_silent_retry = False
                        self._emit_state(False, err_out)

                if self._stopped:
                    break
                if silent_retry:
                    await asyncio.sleep(0.2)
                    continue
                msg = str(err_out or "")
                key_err = (
                    isinstance(err_out, LocalKeyRotatedError)
                    or "localKey" in msg
                    or "rejected handshake" in msg
                )
                refreshed = False
                if key_err and await self._try_refresh_key():
                    backoff = 1.0
                    fail_streak = 0
                    refreshed = True
                else:
                    fail_streak += 1
                max_backoff = 60.0 if fail_streak >= 4 else 30.0
                delay = 0.2 if refreshed else (max_backoff if key_err else backoff)
                if not refreshed:
                    backoff = min(max_backoff, max(1.0, backoff * 2.0))
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise


def _mqtt_field(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _U16_BE.pack(len(raw)) + raw


_MQTT_LEN_FAST = tuple(bytes((i,)) for i in range(128))


def _mqtt_encode_len(n: int) -> bytes:
    if 0 <= n < 128:
        return _MQTT_LEN_FAST[n]
    out = bytearray()
    while True:
        digit = n % 128
        n //= 128
        if n > 0:
            digit |= 0x80
        out.append(digit)
        if n == 0:
            return bytes(out)


def derive_gateway_auth(username_body: str | None = None) -> tuple[str, str]:
    """Derive ``(username, password)`` for Haier's uSDK MQTT gateway CONNECT packet."""
    body = username_body if username_body is not None else f"{secrets.randbelow(100_000_000):08d}"
    key = hashlib.md5(body.encode("ascii")).digest()
    enc = Cipher(algorithms.AES(key), modes.CBC(_ZERO_IV)).encryptor()
    return "01" + body, (enc.update(_GATEWAY_AUTH_BLOCK) + enc.finalize()).hex()


def localkey_request_payload(device_id: str, access_token: str, *, sn: str | int) -> str:
    """Build the ``devLocalkey`` JSON publish payload for the uSDK MQTT gateway."""
    clean_did = norm_mac_compact(device_id)
    inner = json.dumps({"sn": str(sn), "dev": clean_did, "flag": 0}, separators=(",", ":"))
    data = base64.b64encode(inner.encode("utf-8")).decode("ascii")
    return json.dumps({"type": "devLocalkey", "data": data, "tokens": [access_token]}, separators=(",", ":"))


def parse_localkey_response(payload: bytes | str) -> tuple[str | None, int | None, int | None]:
    """Parse a ``devLocalkey`` reply into ``(local_key, version, err_no)``."""
    try:
        outer = json.loads(payload)
        if not isinstance(outer, dict) or outer.get("type") != "devLocalkey" or "data" not in outer:
            return None, None, None
        raw_data = base64.b64decode(outer["data"])
        try:
            inner = json.loads(raw_data)
        except (ValueError, UnicodeDecodeError):
            inner = json.loads(zlib.decompress(raw_data, 16 + zlib.MAX_WBITS))
        if not isinstance(inner, dict):
            return None, None, None
    except Exception:
        return None, None, None

    key = inner.get("key") or inner.get("localkey")
    vers_raw = inner.get("vers")
    if vers_raw is None:
        vers_raw = inner.get("localkey_vers")
    return (str(key) if key else None), _opt_int(vers_raw), _opt_int(inner.get("errNo"))


def _china_gateway_ssl_context() -> ssl.SSLContext:
    global _CHINA_GW_SSL_CTX
    if _CHINA_GW_SSL_CTX is not None:
        return _CHINA_GW_SSL_CTX
    ctx = ssl.create_default_context(cadata=_CHINA_GW_CA_PEM)
    # Keep pinned CA verification while handling CN-only legacy certs via _verify_gateway_peer_hostname.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    with contextlib.suppress(ssl.SSLError):
        ctx.set_ciphers("DEFAULT@SECLEVEL=0")
    _CHINA_GW_SSL_CTX = ctx
    return ctx


def _verify_gateway_peer_hostname(writer: asyncio.StreamWriter, expected_host: str) -> None:
    """Verify gateway peer certificate SAN DNS or subject CN matches *expected_host*."""
    ssl_obj = writer.get_extra_info("ssl_object")
    if ssl_obj is None:
        return
    cert = ssl_obj.getpeercert()
    if not isinstance(cert, dict):
        raise HaierProtocolError("gateway certificate details unavailable")
    want = str(expected_host or "").strip().lower()
    if not want:
        return
    sans = cert.get("subjectAltName") or ()
    if sans:
        for kind, val in sans:
            if kind in ("DNS", "IP Address") and str(val).strip().lower() == want:
                return
        raise HaierProtocolError("gateway certificate hostname mismatch")
    for rdn in cert.get("subject") or ():
        for k, v in rdn:
            if k == "commonName" and str(v).strip().lower() == want:
                return
    raise HaierProtocolError("gateway certificate hostname mismatch")


async def fetch_china_local_key(
    access_token: str,
    device_id: str,
    *,
    host: str = CHINA_GW_HOST,
    port: int = CHINA_GW_PORT,
    sni: str = CHINA_GW_SNI,
    package: str = CHINA_PACKAGE,
    timeout: float = 8.0,
) -> tuple[str, int | None]:
    """Fetch a Mainland China device's ``(local_key, version)`` via Haier's uSDK MQTT gateway."""
    if not access_token:
        raise HaierProtocolError("access_token is required to fetch localKey")
    cid = hashlib.md5(f"{secrets.token_hex(16)}_{package}".encode("ascii")).hexdigest()
    username, password = derive_gateway_auth()
    ssl_ctx = (
        _CHINA_GW_SSL_CTX
        if _CHINA_GW_SSL_CTX is not None
        else await asyncio.to_thread(_china_gateway_ssl_context)
    )

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=ssl_ctx, server_hostname=sni),
        timeout=timeout,
    )
    try:
        _verify_gateway_peer_hostname(writer, sni)
    except Exception:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        raise
    buf = bytearray()
    try:
        vh = b"\x00\x04MQTT\x04\xc2\x00\x3c"
        conn_body = vh + _mqtt_field(cid) + _mqtt_field(username) + _mqtt_field(password)
        writer.write(b"\x10" + _mqtt_encode_len(len(conn_body)) + conn_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        ack = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        if ack[0] != 0x20 or ack[3] != 0:
            raise HaierProtocolError(f"gateway CONNACK rejected (rc={ack[3]})")

        sub_topic = f"Client/{cid}/Business/Down"
        pub_topic = f"Client/{cid}/Business/Up"
        sub_body = _U16_BE.pack(1) + _mqtt_field(sub_topic) + b"\x00"
        writer.write(b"\x82" + _mqtt_encode_len(len(sub_body)) + sub_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        sn = str(int(time.time() * 1000) % 1_000_000_000)
        req = localkey_request_payload(device_id, access_token, sn=sn).encode("utf-8")
        pub_body = _mqtt_field(pub_topic) + req
        writer.write(b"\x30" + _mqtt_encode_len(len(pub_body)) + pub_body)
        await asyncio.wait_for(writer.drain(), timeout=timeout)

        deadline = time.monotonic() + max(0.5, float(timeout))
        while True:
            if len(buf) >= 2:
                pos = 0
                try:
                    while len(buf) - pos >= 2:
                        hdr_byte = buf[pos]
                        pkt_type = hdr_byte >> 4
                        mult, rem_len, idx = 1, 0, pos + 1
                        complete = False
                        while idx < len(buf):
                            b = buf[idx]
                            rem_len += (b & 0x7F) * mult
                            idx += 1
                            if rem_len > _MAX_USS_BUF:
                                raise HaierProtocolError("gateway MQTT packet remaining length exceeded limit")
                            if not (b & 0x80):
                                complete = True
                                break
                            mult *= 128
                            if mult > 128**3:
                                raise HaierProtocolError("malformed gateway MQTT remaining length")
                        if not complete or idx + rem_len > len(buf):
                            break
                        pkt = bytes(buf[idx : idx + rem_len])
                        pos = idx + rem_len
                        if pkt_type == 3 and len(pkt) >= 2:
                            tlen = _U16_BE.unpack_from(pkt, 0)[0]
                            qos = (hdr_byte >> 1) & 3
                            payload = pkt[2 + tlen + (2 if qos > 0 else 0) :]
                            key, vers, err_no = parse_localkey_response(payload)
                            if key:
                                return key, vers
                            if err_no not in (None, 0):
                                raise HaierProtocolError(f"gateway devLocalkey refused (errNo={err_no})")
                finally:
                    if pos:
                        del buf[:pos]

            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("timed out waiting for gateway devLocalkey reply")
            chunk = await asyncio.wait_for(reader.read(4096), timeout=rem)
            if not chunk:
                raise HaierProtocolError("gateway closed connection before devLocalkey reply")
            buf.extend(chunk)
            if len(buf) > _MAX_USS_BUF:
                raise HaierProtocolError("gateway MQTT receive buffer exceeded limit")
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)


__all__ = [
    "AC_SWING_MODES",
    "CAE_OP_REQUEST",
    "CHINA_GW_HOST",
    "CHINA_GW_PORT",
    "CHINA_GW_SNI",
    "EPP_CMD_GET_ALL",
    "EPP_FRAME_TYPE_CTRL",
    "EPP_FRAME_TYPE_REFUSED",
    "EPP_HEAD",
    "EPP_RPT_ALARM",
    "EPP_RPT_STATUS",
    "FLAG_BIZ_ENCRYPTED",
    "INFO_BIZ",
    "INFO_HEARTBEAT",
    "INFO_HEARTBEAT_RESP",
    "INFO_HELLO",
    "INFO_HELLO_DONE",
    "INFO_HELLO_DONE_RESP",
    "INFO_HELLO_RESP",
    "TYPE_BYTE_V2",
    "UDISCOVERY_PORT",
    "USS_CODE_BASE",
    "USS_PORT",
    "HaierUssSession",
    "LocalKeyRotatedError",
    "UDiscoveryInfo",
    "UssMessage",
    "async_udiscovery_query",
    "async_udiscovery_sweep",
    "biz_decrypt",
    "biz_encrypt",
    "build_cae_op_request",
    "build_epp_frame",
    "build_udiscovery_query",
    "decode_ac_status",
    "decode_lhpa200_status",
    "decode_uss",
    "derive_gateway_auth",
    "destuff_epp",
    "encode_ac_command",
    "encode_lhpa200_command",
    "encode_uss",
    "fetch_china_local_key",
    "hello_frame",
    "localkey_request_payload",
    "parse_hello_resp",
    "parse_localkey_response",
    "parse_udiscovery_reply",
    "read_epp_field",
    "split_ac_swing",
    "stuff_epp",
    "unify_ac_swing",
    "uss_aes_key",
    "uss_read_status",
    "uss_set_property",
]
