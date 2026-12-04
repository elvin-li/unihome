"""Wire codec for the xiaomihub link (see docs/link-protocol.md).

Two layers, both pure functions with no I/O:

* values: a small self-describing binary encoding (one tag byte, then data);
* frames: ``varint(len) | type u8 | varint(seq) | body`` where ``body`` is zero
  or one encoded value.

Decoding is defensive: every length and count is bounded, nesting depth is
capped, and malformed input raises :class:`CodecError` (never anything else).
"""
from __future__ import annotations

import struct
from typing import Any

VERSION = 1
MAX_FRAME = 1 << 20          # 1 MiB, body + header
MAX_ITEMS = 65536            # per list/map
MAX_DEPTH = 16

# value tags
T_NONE, T_FALSE, T_TRUE, T_INT, T_FLOAT, T_STR, T_BYTES, T_LIST, T_MAP = range(9)
T_FIXINT = 0x40              # 0x40..0x7F: ints 0..63 in the tag itself
_FIXINT_MAX = 63

# frame types
HELLO, WELCOME, AUTH, READY, PING, PONG, BYE = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x08
SUB, PROPS, EVENT, AVAIL, DEVICES, BRIDGE = 0x10, 0x12, 0x13, 0x14, 0x15, 0x16
GET, SET, ACTION = 0x20, 0x21, 0x22
RESULT, ERROR = 0x7E, 0x7F

FRAME_NAMES = {
    HELLO: "HELLO", WELCOME: "WELCOME", AUTH: "AUTH", READY: "READY", PING: "PING",
    PONG: "PONG", BYE: "BYE", SUB: "SUB", PROPS: "PROPS",
    EVENT: "EVENT", AVAIL: "AVAIL", DEVICES: "DEVICES", BRIDGE: "BRIDGE", GET: "GET",
    SET: "SET", ACTION: "ACTION", RESULT: "RESULT", ERROR: "ERROR",
}

# ERROR codes (frame-level, not MIoT codes)
E_PROTOCOL, E_AUTH, E_VERSION, E_UNKNOWN_TYPE, E_BAD_REQUEST, E_BUSY, E_INTERNAL = 1, 2, 3, 4, 5, 6, 7

_F64 = struct.Struct(">d")
_EMPTY = object()


class CodecError(ValueError):
    """Malformed or oversized input."""


# ---- varint -------------------------------------------------------------
def enc_uvarint(n: int) -> bytes:
    if n < 0:
        raise CodecError("negative uvarint")
    if n <= 0x7F:
        return bytes((n,))
    out = bytearray()
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _enc_uvarint_into(n: int, out: bytearray) -> None:
    if n < 0:
        raise CodecError("negative uvarint")
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def dec_uvarint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        if pos >= len(buf):
            raise CodecError("truncated varint")
        b = buf[pos]
        pos += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, pos
        shift += 7
        if shift > 63:
            raise CodecError("varint too long")


def _zz(n: int) -> int:
    return (n << 1) if n >= 0 else ((-n) << 1) - 1


def _unzz(n: int) -> int:
    return (n >> 1) if not n & 1 else -((n + 1) >> 1)


# ---- values ---------------------------------------------------------------
def encode_value(v: Any) -> bytes:
    out = bytearray()
    _enc(v, out, 0)
    return bytes(out)


def _enc(v: Any, out: bytearray, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise CodecError("value nested too deep")
    if v is None:
        out.append(T_NONE)
    elif v is True:
        out.append(T_TRUE)
    elif v is False:
        out.append(T_FALSE)
    elif isinstance(v, int):
        if 0 <= v <= _FIXINT_MAX:
            out.append(T_FIXINT | v)
        else:
            if not -(1 << 63) <= v < (1 << 63):
                raise CodecError("int out of 64-bit range")
            out.append(T_INT)
            _enc_uvarint_into(_zz(v), out)
    elif isinstance(v, float):
        out.append(T_FLOAT)
        out += _F64.pack(v)
    elif isinstance(v, str):
        raw = v.encode("utf-8")
        out.append(T_STR)
        _enc_uvarint_into(len(raw), out)
        out += raw
    elif isinstance(v, (bytes, bytearray, memoryview)):
        out.append(T_BYTES)
        _enc_uvarint_into(len(v), out)
        out += v
    elif isinstance(v, (list, tuple)):
        if len(v) > MAX_ITEMS:
            raise CodecError("list too long")
        out.append(T_LIST)
        _enc_uvarint_into(len(v), out)
        for x in v:
            _enc(x, out, depth + 1)
    elif isinstance(v, dict):
        if len(v) > MAX_ITEMS:
            raise CodecError("map too long")
        out.append(T_MAP)
        _enc_uvarint_into(len(v), out)
        for k, x in v.items():
            if not isinstance(k, str):
                raise CodecError("map keys must be str")
            _enc(k, out, depth + 1)
            _enc(x, out, depth + 1)
    else:
        raise CodecError(f"cannot encode {type(v).__name__}")


def decode_value(buf: bytes | bytearray | memoryview) -> Any:
    mv = buf if isinstance(buf, memoryview) else memoryview(buf)
    v, pos = _dec(mv, 0, 0)
    if pos != len(mv):
        raise CodecError("trailing bytes after value")
    return v


def _dec(buf: memoryview, pos: int, depth: int) -> tuple[Any, int]:
    if depth > MAX_DEPTH:
        raise CodecError("value nested too deep")
    if pos >= len(buf):
        raise CodecError("truncated value")
    tag = buf[pos]
    pos += 1
    if tag & 0xC0 == T_FIXINT:
        return tag & 0x3F, pos
    if tag == T_NONE:
        return None, pos
    if tag == T_FALSE:
        return False, pos
    if tag == T_TRUE:
        return True, pos
    if tag == T_INT:
        n, pos = dec_uvarint(buf, pos)
        return _unzz(n), pos
    if tag == T_FLOAT:
        if pos + 8 > len(buf):
            raise CodecError("truncated float")
        return _F64.unpack_from(buf, pos)[0], pos + 8
    if tag in (T_STR, T_BYTES):
        n, pos = dec_uvarint(buf, pos)
        if pos + n > len(buf):
            raise CodecError("truncated string")
        raw = bytes(buf[pos:pos + n])
        if tag == T_BYTES:
            return raw, pos + n
        try:
            return raw.decode("utf-8"), pos + n
        except UnicodeDecodeError as exc:
            raise CodecError("invalid utf-8") from exc
    if tag == T_LIST:
        n, pos = dec_uvarint(buf, pos)
        if n > MAX_ITEMS or n > len(buf) - pos:
            raise CodecError("list count too large")
        items = []
        for _ in range(n):
            x, pos = _dec(buf, pos, depth + 1)
            items.append(x)
        return items, pos
    if tag == T_MAP:
        n, pos = dec_uvarint(buf, pos)
        if n > MAX_ITEMS or 2 * n > len(buf) - pos:
            raise CodecError("map count too large")
        d: dict[str, Any] = {}
        for _ in range(n):
            k, pos = _dec(buf, pos, depth + 1)
            if not isinstance(k, str):
                raise CodecError("map key not str")
            d[k], pos = _dec(buf, pos, depth + 1)
        return d, pos
    raise CodecError(f"unknown tag 0x{tag:02x}")


# ---- frames ---------------------------------------------------------------
def encode_frame(ftype: int, seq: int = 0, body: Any = _EMPTY) -> bytes:
    if not 0 < ftype < 0x80:
        raise CodecError("bad frame type")
    inner = bytearray((ftype,))
    _enc_uvarint_into(seq, inner)
    if body is not _EMPTY:
        _enc(body, inner, 0)
    if len(inner) > MAX_FRAME:
        raise CodecError("frame too large")
    return enc_uvarint(len(inner)) + inner


def decode_frame_inner(inner: bytes | memoryview) -> tuple[int, int, Any]:
    """Parse ``type | seq | body`` (the bytes after the length prefix)."""
    if not inner:
        raise CodecError("empty frame")
    ftype = inner[0]
    seq, pos = dec_uvarint(inner, 1)
    mv = inner if isinstance(inner, memoryview) else memoryview(inner)
    body = None if pos == len(mv) else decode_value(mv[pos:])
    return ftype, seq, body


class FrameDecoder:
    """Incremental decoder for a byte stream (used by both peers)."""

    def __init__(self, max_frame: int = MAX_FRAME) -> None:
        self._buf = bytearray()
        self._max = max_frame

    def feed(self, data: bytes) -> list[tuple[int, int, Any]]:
        buf = self._buf
        buf += data
        out: list[tuple[int, int, Any]] = []
        off = 0
        end = len(buf)
        mv = memoryview(buf)
        while off < end:
            try:
                n, pos = dec_uvarint(buf, off)
            except CodecError:
                if end - off > 10:
                    del mv
                    raise
                break  # need more bytes for the length prefix
            if n > self._max or n == 0:
                del mv
                raise CodecError("bad frame length")
            if end - pos < n:
                break
            out.append(decode_frame_inner(mv[pos:pos + n]))
            off = pos + n
        del mv
        if off:
            del buf[:off]
        return out


async def read_frame(reader, max_frame: int = MAX_FRAME) -> tuple[int, int, Any]:
    """Read exactly one frame from an ``asyncio.StreamReader``."""
    n = shift = 0
    for _ in range(10):
        b = (await reader.readexactly(1))[0]
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            break
        shift += 7
    else:
        raise CodecError("length varint too long")
    if n == 0 or n > max_frame:
        raise CodecError("bad frame length")
    return decode_frame_inner(await reader.readexactly(n))
