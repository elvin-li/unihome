"""Wire codec for the xiaomihub link (see docs/link-protocol.md).

Two layers, both pure functions with no I/O:

* values: a small self-describing binary encoding (one tag byte, then data);
* frames: ``varint(len) | type u8 | varint(seq) | body`` where ``body`` is zero
  or one encoded value.

Decoding is defensive: every length and count is bounded, nesting depth is
capped, and malformed input raises :class:`CodecError` (never anything else).
"""
from __future__ import annotations

import codecs
import struct
from typing import Any

VERSION = 1
MAX_FRAME = 4 << 20          # 4 MiB, body + header
MAX_ITEMS = 262144           # per list/map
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
_utf8_decode = codecs.utf_8_decode
_EMPTY = object()
_NONETYPE = type(None)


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
    if n <= 0x7F:
        out.append(n)
        return
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def dec_uvarint(
    buf: bytes | bytearray | memoryview, pos: int, limit: int | None = None
) -> tuple[int, int]:
    if limit is None:
        limit = len(buf)
    if pos < limit:
        b = buf[pos]
        if b < 0x80:
            return b, pos + 1
    n = shift = 0
    while True:
        if pos >= limit:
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


def _enc_subclass(v: Any, out: bytearray, depth: int) -> None:
    if isinstance(v, bool):
        out.append(T_TRUE if v else T_FALSE)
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
        raw = str(v).encode("utf-8")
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
        next_depth = depth + 1
        for x in v:
            _enc(x, out, next_depth)
    elif isinstance(v, dict):
        if len(v) > MAX_ITEMS:
            raise CodecError("map too long")
        out.append(T_MAP)
        _enc_uvarint_into(len(v), out)
        next_depth = depth + 1
        for k, x in v.items():
            if not isinstance(k, str):
                raise CodecError("map keys must be str")
            _enc(k, out, next_depth)
            _enc(x, out, next_depth)
    else:
        raise CodecError(f"cannot encode {type(v).__name__}")


def _enc(v: Any, out: bytearray, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise CodecError("value nested too deep")
    tv = type(v)
    append = out.append
    if tv is int:
        if 0 <= v <= _FIXINT_MAX:
            append(T_FIXINT | v)
        else:
            if not -(1 << 63) <= v < (1 << 63):
                raise CodecError("int out of 64-bit range")
            append(T_INT)
            zz = (v << 1) if v >= 0 else ((-v) << 1) - 1
            if zz <= 0x7F:
                append(zz)
            else:
                _enc_uvarint_into(zz, out)
    elif tv is str:
        raw = v.encode("utf-8")
        append(T_STR)
        n = len(raw)
        if n <= 0x7F:
            append(n)
        else:
            _enc_uvarint_into(n, out)
        out += raw
    elif tv is bool:
        append(T_TRUE if v else T_FALSE)
    elif tv is float:
        append(T_FLOAT)
        out += _F64.pack(v)
    elif tv is list or tv is tuple:
        n = len(v)
        if n > MAX_ITEMS:
            raise CodecError("list too long")
        append(T_LIST)
        if n <= 0x7F:
            append(n)
        else:
            _enc_uvarint_into(n, out)
        next_depth = depth + 1
        for x in v:
            _enc(x, out, next_depth)
    elif tv is dict:
        n = len(v)
        if n > MAX_ITEMS:
            raise CodecError("map too long")
        append(T_MAP)
        if n <= 0x7F:
            append(n)
        else:
            _enc_uvarint_into(n, out)
        next_depth = depth + 1
        for k, x in v.items():
            if type(k) is str:
                raw_k = k.encode("utf-8")
                append(T_STR)
                nk = len(raw_k)
                if nk <= 0x7F:
                    append(nk)
                else:
                    _enc_uvarint_into(nk, out)
                out += raw_k
            elif isinstance(k, str):
                _enc(k, out, next_depth)
            else:
                raise CodecError("map keys must be str")
            _enc(x, out, next_depth)
    elif tv is _NONETYPE:
        append(T_NONE)
    elif tv is bytes or tv is bytearray or tv is memoryview:
        append(T_BYTES)
        n = len(v)
        if n <= 0x7F:
            append(n)
        else:
            _enc_uvarint_into(n, out)
        out += v
    else:
        _enc_subclass(v, out, depth)


def decode_value(buf: bytes | bytearray | memoryview) -> Any:
    limit = len(buf)
    v, pos = _dec(buf, 0, limit, 0)
    if pos != limit:
        raise CodecError("trailing bytes after value")
    return v


def _dec(buf: bytes | bytearray | memoryview, pos: int, limit: int, depth: int) -> tuple[Any, int]:
    if depth > MAX_DEPTH:
        raise CodecError("value nested too deep")
    if pos >= limit:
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
        if pos < limit and buf[pos] < 0x80:
            n = buf[pos]
            pos += 1
        else:
            n, pos = dec_uvarint(buf, pos, limit)
        v = _unzz(n)
        if not (-(1 << 63) <= v < (1 << 63)):
            raise CodecError("int out of 64-bit range")
        return v, pos
    if tag == T_FLOAT:
        if pos + 8 > limit:
            raise CodecError("truncated float")
        return _F64.unpack_from(buf, pos)[0], pos + 8
    if tag == T_STR:
        if pos < limit and buf[pos] < 0x80:
            n = buf[pos]
            pos += 1
        else:
            n, pos = dec_uvarint(buf, pos, limit)
        end = pos + n
        if end > limit:
            raise CodecError("truncated string")
        try:
            if type(buf) is memoryview:
                return _utf8_decode(buf[pos:end], "strict", True)[0], end
            return buf[pos:end].decode("utf-8"), end
        except UnicodeDecodeError as exc:
            raise CodecError("invalid utf-8") from exc
    if tag == T_BYTES:
        if pos < limit and buf[pos] < 0x80:
            n = buf[pos]
            pos += 1
        else:
            n, pos = dec_uvarint(buf, pos, limit)
        end = pos + n
        if end > limit:
            raise CodecError("truncated string")
        return (buf[pos:end] if type(buf) is bytes else bytes(buf[pos:end])), end
    if tag == T_LIST:
        if pos < limit and buf[pos] < 0x80:
            n = buf[pos]
            pos += 1
        else:
            n, pos = dec_uvarint(buf, pos, limit)
        if n > MAX_ITEMS or n > limit - pos:
            raise CodecError("list count too large")
        items: list[Any] = [None] * n
        next_depth = depth + 1
        for idx in range(n):
            items[idx], pos = _dec(buf, pos, limit, next_depth)
        return items, pos
    if tag == T_MAP:
        if pos < limit and buf[pos] < 0x80:
            n = buf[pos]
            pos += 1
        else:
            n, pos = dec_uvarint(buf, pos, limit)
        if n > MAX_ITEMS or 2 * n > limit - pos:
            raise CodecError("map count too large")
        d: dict[str, Any] = {}
        next_depth = depth + 1
        for _ in range(n):
            k, pos = _dec(buf, pos, limit, next_depth)
            if not isinstance(k, str):
                raise CodecError("map key not str")
            d[k], pos = _dec(buf, pos, limit, next_depth)
        return d, pos
    raise CodecError(f"unknown tag 0x{tag:02x}")


# ---- frames ---------------------------------------------------------------
def encode_frame(ftype: int, seq: int = 0, body: Any = _EMPTY) -> bytes:
    if not 0 < ftype < 0x80:
        raise CodecError("bad frame type")
    # Reserve 1 byte for the common 1-byte frame length varint.
    buf = bytearray((0, ftype))
    if 0 <= seq <= 0x7F:
        buf.append(seq)
    else:
        _enc_uvarint_into(seq, buf)
    if body is not _EMPTY:
        _enc(body, buf, 0)
    length = len(buf) - 1
    if length > MAX_FRAME:
        raise CodecError("frame too large")
    if length <= 0x7F:
        buf[0] = length
        return bytes(buf)
    return enc_uvarint(length) + memoryview(buf)[1:]


def decode_frame_inner(
    inner: bytes | bytearray | memoryview, pos: int = 0, limit: int | None = None
) -> tuple[int, int, Any]:
    """Parse ``type | seq | body`` (the bytes after the length prefix)."""
    if limit is None:
        limit = len(inner)
    if pos >= limit:
        raise CodecError("empty frame")
    ftype = inner[pos]
    pos += 1
    if pos < limit and inner[pos] < 0x80:
        seq, pos = inner[pos], pos + 1
    else:
        seq, pos = dec_uvarint(inner, pos, limit)
    if pos == limit:
        return ftype, seq, None
    v, end = _dec(inner, pos, limit, 0)
    if end != limit:
        raise CodecError("trailing bytes after value")
    return ftype, seq, v


class FrameDecoder:
    """Incremental decoder for a byte stream (used by both peers)."""

    __slots__ = ("_buf", "_max")

    def __init__(self, max_frame: int = MAX_FRAME) -> None:
        self._buf = bytearray()
        self._max = max_frame

    def feed(self, data: bytes) -> list[tuple[int, int, Any]]:
        buf = self._buf
        if not buf:
            if not data:
                return []
            src: bytes | bytearray = data
        else:
            buf += data
            src = buf
        out: list[tuple[int, int, Any]] = []
        off = 0
        end = len(src)
        while off < end:
            b0 = src[off]
            if b0 < 0x80:
                n, pos = b0, off + 1
            else:
                try:
                    n, pos = dec_uvarint(src, off, end)
                except CodecError:
                    if end - off > 10:
                        raise
                    break  # need more bytes for the length prefix
            if n > self._max or n == 0:
                raise CodecError("bad frame length")
            if end - pos < n:
                break
            out.append(decode_frame_inner(src, pos, pos + n))
            off = pos + n
        if buf:
            if off:
                del buf[:off]
            if not buf and (end > 4096 or buf.__sizeof__() > 4096):
                self._buf = bytearray()
        elif off < end:
            self._buf.extend(data[off:])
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
