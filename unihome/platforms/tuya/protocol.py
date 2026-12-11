"""Clean-room Tuya LAN wire framing and command codec (v3.1, v3.3, v3.4, v3.5)."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import struct
import time
from typing import Any

from .crypto import (
    GCM_IV_LEN,
    GCM_TAG_LEN,
    UDP_KEY,
    TuyaCryptoError,
    aes_ecb_decrypt,
    aes_ecb_encrypt,
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    crc32_u32,
    hmac_sha256,
)

TUYA_UDP_PORT = 6666
TUYA_UDP_ENC_PORT = 6667
TUYA_TCP_PORT = 6668
TUYA_DEVINFO_PORT = 7000

PREFIX_55AA = 0x000055AA
SUFFIX_55AA = 0x0000AA55
PREFIX_6699 = 0x00006699
SUFFIX_6699 = 0x00009966

PREFIX_55AA_BYTES = b"\x00\x00\x55\xaa"
SUFFIX_55AA_BYTES = b"\x00\x00\xaa\x55"
PREFIX_6699_BYTES = b"\x00\x00\x66\x99"
SUFFIX_6699_BYTES = b"\x00\x00\x99\x66"

HEADER_55AA_STRUCT = struct.Struct(">4I")
HEADER_6699_STRUCT = struct.Struct(">IHIII")
RETCODE_STRUCT = struct.Struct(">I")
END_55AA_CRC_STRUCT = struct.Struct(">II")
END_55AA_HMAC_STRUCT = struct.Struct(">32sI")
END_6699_STRUCT = struct.Struct(">16sI")

PROTOCOL_33_HEADER = b"3.3" + b"\x00" * 12
PROTOCOL_34_HEADER = b"3.4" + b"\x00" * 12
PROTOCOL_35_HEADER = b"3.5" + b"\x00" * 12

MAX_PAYLOAD_LENGTH = 65536
SUPPORTED_VERSIONS = ("3.1", "3.3", "3.4", "3.5")
_SUPPORTED_VERSIONS_SET = frozenset(SUPPORTED_VERSIONS)
_NEW_VERSIONS = frozenset({"3.4", "3.5"})

# Tuya LAN command codes
AP_CONFIG = 0x01
ACTIVE = 0x02
SESS_KEY_NEG_START = 0x03
SESS_KEY_NEG_RESP = 0x04
SESS_KEY_NEG_FINISH = 0x05
UNBIND = 0x06
CONTROL = 0x07
STATUS = 0x08
HEART_BEAT = 0x09
DP_QUERY = 0x0A
QUERY_WIFI = 0x0B
TOKEN_BIND = 0x0C
CONTROL_NEW = 0x0D
ENABLE_WIFI = 0x0E
WIFI_INFO = 0x0F
DP_QUERY_NEW = 0x10
SCENE_EXECUTE = 0x11
UPDATEDPS = 0x12
UDP_NEW = 0x13
AP_CONFIG_NEW = 0x14
BOARDCAST_LPV34 = 0x23
REQ_DEVINFO = 0x25
LAN_EXT_STREAM = 0x40

NO_PROTOCOL_HEADER_CMDS = frozenset({
    DP_QUERY,
    DP_QUERY_NEW,
    UPDATEDPS,
    HEART_BEAT,
    SESS_KEY_NEG_START,
    SESS_KEY_NEG_RESP,
    SESS_KEY_NEG_FINISH,
    LAN_EXT_STREAM,
})
_NEG_CMDS = frozenset({SESS_KEY_NEG_START, SESS_KEY_NEG_RESP, SESS_KEY_NEG_FINISH})
_CONTROL_CMDS = frozenset({CONTROL, CONTROL_NEW})


class TuyaProtocolError(ValueError):
    """Malformed, truncated, or unauthenticated Tuya frame."""


class IncompleteFrameError(TuyaProtocolError):
    """Buffer does not yet contain a complete Tuya frame."""


@dataclass(frozen=True, slots=True)
class TuyaHeader:
    """Parsed Tuya packet header."""

    prefix: int
    seqno: int
    cmd: int
    length: int
    total_length: int


@dataclass(frozen=True, slots=True)
class TuyaFrame:
    """Decoded Tuya packet frame."""

    seqno: int
    cmd: int
    retcode: int | None
    payload: bytes
    prefix: int = PREFIX_55AA
    crc_good: bool = True
    iv: bytes | None = None


def normalize_version(version: str | float | int | None) -> str:
    """Normalize a Tuya protocol version string to one of 3.1, 3.3, 3.4, 3.5."""
    text = str(version or "3.3").strip()
    if text in _SUPPORTED_VERSIONS_SET:
        return text
    if text.startswith("3.1"):
        return "3.1"
    if text.startswith("3.4"):
        return "3.4"
    if text.startswith("3.5"):
        return "3.5"
    return "3.3"


def parse_header(data: bytes | bytearray | memoryview) -> TuyaHeader:
    """Parse a 0x000055AA or 0x00006699 packet header without decrypting payload."""
    if len(data) < 4:
        raise IncompleteFrameError("not enough bytes for Tuya frame prefix")
    prefix_bytes = bytes(data[:4])
    if prefix_bytes == PREFIX_6699_BYTES:
        hdr_len = HEADER_6699_STRUCT.size
        if len(data) < hdr_len:
            raise IncompleteFrameError("not enough bytes for 0x6699 header")
        prefix, _unknown, seqno, cmd, length = HEADER_6699_STRUCT.unpack_from(data, 0)
        total_length = hdr_len + length + 4
    elif prefix_bytes == PREFIX_55AA_BYTES:
        hdr_len = HEADER_55AA_STRUCT.size
        if len(data) < hdr_len:
            raise IncompleteFrameError("not enough bytes for 0x55AA header")
        prefix, seqno, cmd, length = HEADER_55AA_STRUCT.unpack_from(data, 0)
        total_length = hdr_len + length
    else:
        raise TuyaProtocolError(f"invalid Tuya prefix: {prefix_bytes.hex()}")

    if length > MAX_PAYLOAD_LENGTH:
        raise TuyaProtocolError(f"Tuya payload length {length} exceeds {MAX_PAYLOAD_LENGTH}")
    return TuyaHeader(prefix=prefix, seqno=seqno, cmd=cmd, length=length, total_length=total_length)


def resync_buffer(buf: bytearray) -> bool:
    """Discard stray or corrupt leading bytes up to the next 0x000055AA or 0x00006699 magic.

    Returns True when a candidate magic sits at offset 0 of *buf*, False when more bytes
    are needed (preserving up to 3 trailing bytes across split TCP chunk boundaries).
    """
    if not buf:
        return False
    search_from = 1 if buf[:4] in (PREFIX_55AA_BYTES, PREFIX_6699_BYTES) else 0
    i55 = buf.find(PREFIX_55AA_BYTES, search_from)
    i66 = buf.find(PREFIX_6699_BYTES, search_from)
    if i55 < 0:
        idx = i66
    elif i66 < 0:
        idx = i55
    else:
        idx = min(i55, i66)
    if idx >= 0:
        if idx > 0:
            del buf[:idx]
        return True
    if len(buf) > 3:
        del buf[:-3]
    elif search_from:
        del buf[:1]
    return False


def pack_frame(
    seqno: int,
    cmd: int,
    payload: bytes,
    *,
    prefix: int = PREFIX_55AA,
    hmac_key: bytes | None = None,
    gcm_key: bytes | None = None,
    retcode: int | None = None,
    iv: bytes | None = None,
) -> bytes:
    """Pack a raw Tuya 0x55AA or 0x6699 wire frame."""
    raw = RETCODE_STRUCT.pack(retcode) + payload if retcode is not None else payload
    if prefix == PREFIX_6699:
        key = gcm_key if gcm_key is not None else hmac_key
        if not key:
            raise TuyaProtocolError("gcm_key is required for 0x6699 frames")
        iv_bytes = iv if iv is not None else os.urandom(GCM_IV_LEN)
        if len(iv_bytes) != GCM_IV_LEN:
            raise TuyaProtocolError(f"invalid 0x6699 IV length: {len(iv_bytes)}")
        msg_len = GCM_IV_LEN + len(raw) + GCM_TAG_LEN
        header = HEADER_6699_STRUCT.pack(PREFIX_6699, 0, seqno, cmd, msg_len)
        ciphertext, tag = aes_gcm_encrypt(key, raw, iv_bytes, aad=header[4:18])
        return header + iv_bytes + ciphertext + tag + SUFFIX_6699_BYTES

    if prefix != PREFIX_55AA:
        raise TuyaProtocolError(f"unsupported frame prefix: 0x{prefix:08X}")
    end_len = END_55AA_HMAC_STRUCT.size if hmac_key else END_55AA_CRC_STRUCT.size
    header = HEADER_55AA_STRUCT.pack(PREFIX_55AA, seqno, cmd, len(raw) + end_len)
    body = header + raw
    if hmac_key:
        mac = hmac_sha256(hmac_key, body)
        return body + END_55AA_HMAC_STRUCT.pack(mac, SUFFIX_55AA)
    crc = crc32_u32(body)
    return body + END_55AA_CRC_STRUCT.pack(crc, SUFFIX_55AA)


def unpack_frame(
    buf: bytes | bytearray | memoryview,
    *,
    hmac_key: bytes | None = None,
    gcm_key: bytes | None = None,
    has_retcode: bool | None = True,
    _hdr: TuyaHeader | None = None,
) -> tuple[TuyaFrame, int]:
    """Unpack one Tuya 0x55AA or 0x6699 frame from *buf*, returning ``(frame, consumed)``."""
    hdr = _hdr if _hdr is not None else parse_header(buf)
    if len(buf) < hdr.total_length:
        raise IncompleteFrameError(
            f"need {hdr.total_length} bytes for Tuya frame, have {len(buf)}"
        )

    mv = memoryview(buf)[: hdr.total_length]
    iv_mv: memoryview | None = None
    ciphertext_mv: memoryview | None = None
    aad_mv: memoryview | None = None
    raw_body_mv: memoryview | None = None
    mac_slice_mv: memoryview | None = None
    try:
        if hdr.prefix == PREFIX_6699:
            key = gcm_key if gcm_key is not None else hmac_key
            if not key:
                raise TuyaProtocolError("gcm_key is required to unpack 0x6699 frames")
            hdr_len = HEADER_6699_STRUCT.size
            min_len = GCM_IV_LEN + GCM_TAG_LEN
            if hdr.length < min_len:
                raise TuyaProtocolError(f"truncated 0x6699 frame length: {hdr.length}")
            end_pos = hdr_len + hdr.length
            tag, suffix = END_6699_STRUCT.unpack_from(mv, end_pos - GCM_TAG_LEN)
            if suffix != SUFFIX_6699:
                raise TuyaProtocolError(f"invalid 0x6699 suffix: 0x{suffix:08X}")
            iv_mv = mv[hdr_len : hdr_len + GCM_IV_LEN]
            iv = bytes(iv_mv)
            ciphertext_mv = mv[hdr_len + GCM_IV_LEN : end_pos - GCM_TAG_LEN]
            aad_mv = mv[4:hdr_len]
            try:
                decrypted = aes_gcm_decrypt(key, ciphertext_mv, iv_mv, tag, aad=aad_mv)
            except TuyaCryptoError as exc:
                raise TuyaProtocolError(str(exc)) from exc
            retcode: int | None = None
            payload = decrypted
            if len(decrypted) >= RETCODE_STRUCT.size and (
                has_retcode is True
                or (
                    has_retcode is None
                    and decrypted[:1] != b"{"
                    and (
                        decrypted[4:5] == b"{"
                        or decrypted[4:7] == b"3.5"
                        or decrypted[:4] == b"\x00\x00\x00\x00"
                    )
                )
            ):
                retcode = RETCODE_STRUCT.unpack_from(decrypted, 0)[0]
                payload = decrypted[RETCODE_STRUCT.size :]
            return (
                TuyaFrame(
                    seqno=hdr.seqno,
                    cmd=hdr.cmd,
                    retcode=retcode,
                    payload=payload,
                    prefix=PREFIX_6699,
                    crc_good=True,
                    iv=iv,
                ),
                hdr.total_length,
            )

        hdr_len = HEADER_55AA_STRUCT.size
        end_struct = END_55AA_HMAC_STRUCT if hmac_key else END_55AA_CRC_STRUCT
        end_len = end_struct.size
        if hdr.length < end_len:
            raise TuyaProtocolError(f"truncated 0x55AA frame length: {hdr.length}")

        body_end = hdr.total_length - end_len
        raw_body_mv = mv[hdr_len:body_end]
        expected_mac_or_crc, suffix = end_struct.unpack_from(mv, body_end)
        if suffix != SUFFIX_55AA:
            raise TuyaProtocolError(f"invalid 0x55AA suffix: 0x{suffix:08X}")
        mac_slice_mv = mv[:body_end]
        if hmac_key:
            actual_mac = hmac_sha256(hmac_key, mac_slice_mv)
            if not hmac.compare_digest(actual_mac, expected_mac_or_crc):
                raise TuyaProtocolError("HMAC-SHA256 mismatch in Tuya 0x55AA frame")
        else:
            actual_crc = crc32_u32(mac_slice_mv)
            if actual_crc != expected_mac_or_crc:
                raise TuyaProtocolError(
                    f"CRC32 mismatch in Tuya 0x55AA frame: 0x{actual_crc:08X} != 0x{expected_mac_or_crc:08X}"
                )

        retcode = None
        strip_ret = False
        if has_retcode is True and len(raw_body_mv) >= RETCODE_STRUCT.size:
            strip_ret = True
        elif has_retcode is None and len(raw_body_mv) >= RETCODE_STRUCT.size:
            rem = len(raw_body_mv) - RETCODE_STRUCT.size
            if raw_body_mv[:4] == b"\x00\x00\x00\x00" and (
                rem == 0
                or rem % 16 == 0
                or raw_body_mv[4:5] == b"{"
                or raw_body_mv[4:7] == b"3.3"
            ):
                strip_ret = True
        if strip_ret:
            retcode = RETCODE_STRUCT.unpack_from(raw_body_mv, 0)[0]
            payload = bytes(raw_body_mv[RETCODE_STRUCT.size :])
        else:
            payload = bytes(raw_body_mv)

        return (
            TuyaFrame(
                seqno=hdr.seqno,
                cmd=hdr.cmd,
                retcode=retcode,
                payload=payload,
                prefix=PREFIX_55AA,
                crc_good=True,
                iv=None,
            ),
            hdr.total_length,
        )
    finally:
        for view in (mac_slice_mv, raw_body_mv, aad_mv, ciphertext_mv, iv_mv, mv):
            if view is not None:
                view.release()


def _json_bytes(payload: bytes | Mapping[str, Any]) -> bytes:
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def encode_command_frame(
    version: str,
    seqno: int,
    cmd: int,
    payload: bytes | Mapping[str, Any],
    *,
    local_key: bytes,
    session_key: bytes | None = None,
    retcode: int | None = None,
    iv: bytes | None = None,
) -> bytes:
    """Encrypt *payload* according to *version* and wrap it into a Tuya wire frame."""
    ver = normalize_version(version)
    raw = _json_bytes(payload)
    is_neg = cmd in _NEG_CMDS
    needs_proto_hdr = cmd not in NO_PROTOCOL_HEADER_CMDS

    if ver == "3.5":
        key = local_key if is_neg else (session_key or local_key)
        plain = (PROTOCOL_35_HEADER + raw) if needs_proto_hdr else raw
        return pack_frame(
            seqno,
            cmd,
            plain,
            prefix=PREFIX_6699,
            gcm_key=key,
            retcode=retcode,
            iv=iv,
        )

    if ver == "3.4":
        key = local_key if is_neg else (session_key or local_key)
        plain = (PROTOCOL_34_HEADER + raw) if needs_proto_hdr else raw
        enc = aes_ecb_encrypt(key, plain, pad=True)
        return pack_frame(
            seqno,
            cmd,
            enc,
            prefix=PREFIX_55AA,
            hmac_key=key,
            retcode=retcode,
        )

    if ver == "3.3":
        enc = aes_ecb_encrypt(local_key, raw, pad=True)
        wire_payload = (PROTOCOL_33_HEADER + enc) if needs_proto_hdr else enc
        return pack_frame(
            seqno,
            cmd,
            wire_payload,
            prefix=PREFIX_55AA,
            retcode=retcode,
        )

    # v3.1: CONTROL encrypts with base64(AES-ECB) + 16-char MD5 signature
    if cmd in _CONTROL_CMDS and raw:
        enc_b64 = base64.b64encode(aes_ecb_encrypt(local_key, raw, pad=True))
        sig_input = b"data=" + enc_b64 + b"||lpv=3.1||" + local_key
        sig = hashlib.md5(sig_input).hexdigest()[8:24].encode("ascii")
        wire_payload = b"3.1" + sig + enc_b64
    else:
        wire_payload = raw
    return pack_frame(seqno, cmd, wire_payload, prefix=PREFIX_55AA, retcode=retcode)


def decode_command_frame(
    buf: bytes | bytearray | memoryview,
    *,
    version: str,
    local_key: bytes,
    session_key: bytes | None = None,
    has_retcode: bool | None = True,
) -> tuple[TuyaFrame, int]:
    """Decode and decrypt one Tuya wire frame from *buf*."""
    ver = normalize_version(version)
    hdr = parse_header(buf)
    is_neg = hdr.cmd in _NEG_CMDS
    key = local_key if is_neg else (session_key or local_key)

    if hdr.prefix == PREFIX_6699 or ver == "3.5":
        frame, consumed = unpack_frame(buf, gcm_key=key, has_retcode=has_retcode, _hdr=hdr)
        plain = frame.payload
        if plain.startswith((PROTOCOL_35_HEADER, b"3.5\x00")):
            plain = plain[len(PROTOCOL_35_HEADER) :]
        iv: bytes | None = frame.iv
    elif ver == "3.4":
        frame, consumed = unpack_frame(buf, hmac_key=key, has_retcode=has_retcode, _hdr=hdr)
        plain = aes_ecb_decrypt(key, frame.payload, unpad=True) if frame.payload else b""
        if plain.startswith((PROTOCOL_34_HEADER, b"3.4\x00")):
            plain = plain[len(PROTOCOL_34_HEADER) :]
        iv = None
    else:
        frame, consumed = unpack_frame(buf, hmac_key=None, has_retcode=has_retcode, _hdr=hdr)
        payload = frame.payload
        iv = None
        if ver == "3.3":
            if payload.startswith((PROTOCOL_33_HEADER, b"3.3\x00")):
                payload = payload[len(PROTOCOL_33_HEADER) :]
            plain = aes_ecb_decrypt(local_key, payload, unpad=True) if payload else b""
        elif payload.startswith(b"3.1") and len(payload) > 19:
            enc_raw = base64.b64decode(payload[19:])
            plain = aes_ecb_decrypt(local_key, enc_raw, unpad=True)
        elif payload and not payload.lstrip().startswith(b"{") and len(payload) % 16 == 0:
            try:
                plain = aes_ecb_decrypt(local_key, payload, unpad=True)
            except TuyaCryptoError:
                plain = payload
        else:
            plain = payload

    return (
        TuyaFrame(
            seqno=frame.seqno,
            cmd=frame.cmd,
            retcode=frame.retcode,
            payload=plain,
            prefix=frame.prefix,
            crc_good=frame.crc_good,
            iv=iv,
        ),
        consumed,
    )


def build_dp_query_payload(
    device_id: str,
    *,
    version: str = "3.3",
    ts: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Build ``(cmd, body)`` for ``DP_QUERY`` (v3.1/v3.3) or ``DP_QUERY_NEW`` (v3.4/v3.5)."""
    ver = normalize_version(version)
    if ver in _NEW_VERSIONS:
        return DP_QUERY_NEW, {}
    now = int(ts if ts is not None else time.time())
    return DP_QUERY, {
        "gwId": device_id,
        "devId": device_id,
        "uid": device_id,
        "t": str(now),
    }


def build_control_payload(
    device_id: str,
    dps: Mapping[str, Any],
    *,
    version: str = "3.3",
    ts: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Build ``(cmd, body)`` for ``CONTROL`` (v3.1/v3.3) or ``CONTROL_NEW`` (v3.4/v3.5)."""
    ver = normalize_version(version)
    now = int(ts if ts is not None else time.time())
    clean_dps = {str(k): v for k, v in dps.items()}
    if ver in _NEW_VERSIONS:
        return CONTROL_NEW, {
            "protocol": 5,
            "t": now,
            "data": {"dps": clean_dps},
        }
    return CONTROL, {
        "devId": device_id,
        "uid": device_id,
        "t": str(now),
        "dps": clean_dps,
    }


def parse_dps_payload(raw: bytes | str | Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized ``{dp_id: value}`` dictionary from a Tuya JSON payload."""
    if not raw:
        return {}
    if isinstance(raw, Mapping):
        obj: Any = raw
    else:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        text = text.strip().rstrip("\x00")
        if not text:
            return {}
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise TuyaProtocolError(f"invalid Tuya JSON payload: {exc}") from exc
    if not isinstance(obj, Mapping):
        return {}
    dps = obj.get("dps")
    if not isinstance(dps, Mapping):
        data_part = obj.get("data")
        if isinstance(data_part, str):
            try:
                data_part = json.loads(data_part)
            except json.JSONDecodeError:
                data_part = None
        if isinstance(data_part, Mapping):
            dps = data_part.get("dps")
    if not isinstance(dps, Mapping):
        return {}
    return {str(k): v for k, v in dps.items()}


def encode_udp_beacon(
    payload: Mapping[str, Any],
    *,
    encrypted: bool = True,
    prefix: int = PREFIX_55AA,
    seqno: int = 1,
    cmd: int = UDP_NEW,
    iv: bytes | None = None,
) -> bytes:
    """Encode a Tuya UDP 6666/6667 discovery beacon packet."""
    raw = _json_bytes(payload)
    if not encrypted:
        if prefix == 0:
            return raw
        return pack_frame(seqno, cmd, raw, prefix=PREFIX_55AA, retcode=0)
    if prefix == PREFIX_6699:
        return pack_frame(seqno, cmd, raw, prefix=PREFIX_6699, gcm_key=UDP_KEY, retcode=0, iv=iv)
    enc = aes_ecb_encrypt(UDP_KEY, raw, pad=True)
    return pack_frame(seqno, cmd, enc, prefix=PREFIX_55AA, retcode=0)


def decode_udp_beacon(data: bytes) -> dict[str, Any]:
    """Decode a Tuya UDP 6666 (plain) or UDP 6667 (encrypted) discovery beacon."""
    stripped = data.lstrip()
    if stripped.startswith(b"{"):
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TuyaProtocolError(f"invalid UDP JSON beacon: {exc}") from exc
        if not isinstance(obj, dict):
            raise TuyaProtocolError("UDP beacon JSON must be an object")
        return obj

    if data[:4] == PREFIX_6699_BYTES:
        frame, _consumed = unpack_frame(data, gcm_key=UDP_KEY, has_retcode=None)
        raw = frame.payload
    elif data[:4] == PREFIX_55AA_BYTES:
        frame, _consumed = unpack_frame(data, hmac_key=None, has_retcode=None)
        if frame.payload.lstrip().startswith(b"{"):
            raw = frame.payload
        else:
            try:
                raw = aes_ecb_decrypt(UDP_KEY, frame.payload, unpad=True)
            except TuyaCryptoError as exc:
                raise TuyaProtocolError(f"UDP 6667 decrypt failed: {exc}") from exc
    else:
        raise TuyaProtocolError("unrecognized Tuya UDP beacon format")

    try:
        obj = json.loads(raw.decode("utf-8").rstrip("\x00"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TuyaProtocolError(f"invalid decoded UDP beacon JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise TuyaProtocolError("UDP beacon JSON must be an object")
    return obj
