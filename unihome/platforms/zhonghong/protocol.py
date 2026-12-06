"""ZhongHong (中宏/中弘) VRF gateway wire format, written from protocol facts only.

Facts come from reading the Apache-2.0 driver ``zhong-hong-hvac`` 1.0.21 (crhan /
azureology ``ZhongHongHVAC``) and Home Assistant's ``zhong_hong`` platform. No code is
copied; see ``docs/zhonghong.md`` for the fact list and the licence note.

Every frame on the TCP socket (default port 9999) is::

    gateway | function | control | count | payload ... | checksum

``checksum`` is the sum of every byte before it, modulo 256. ``function`` picks the
payload layout:

* ``0x50`` status. ``control`` 0x01 one unit, 0x0F several, 0xFF all: ``count`` records
  of 10 bytes ``outdoor, indoor, power, target, mode, fan, room, error, -, -``.
  ``control`` 0x02 (bus list): ``count`` records of 3 bytes ``outdoor, indoor, online``.
* ``0x31`` power, ``0x32`` target temperature, ``0x33`` mode, ``0x34`` fan speed: the new
  value sits in ``control``; the payload is ``count`` 2-byte unit addresses. The gateway
  echoes a write back byte for byte, then pushes a status frame once the unit changed.

Requests the client sends use the same header; a query for "every unit" puts 0xFF in
``count`` and one 2-byte address ``FF FF`` as payload. Requests are never received, so
the reader below only has to understand what the gateway sends.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

DEFAULT_PORT = 9999
DEFAULT_UDP_PORT = 43708
DEFAULT_GATEWAY_ADDR = 1
DEFAULT_UDP_GATEWAY_ADDR = 0

FN_STATUS = 0x50
FN_POWER = 0x31
FN_TARGET = 0x32
FN_MODE = 0x33
FN_FAN = 0x34
FN_SWING = 0x35
FN_GW_HELLO = 0xB0
CONTROL_FUNCTIONS = frozenset({FN_POWER, FN_TARGET, FN_MODE, FN_FAN, FN_SWING})

ST_ONE = 0x01
ST_BUS = 0x02
ST_SOME = 0x0F
ST_ALL = 0xFF
ONLINE_OK = 0x01
ONLINE_OFF = 0x02
_STATUS_RECORD = {ST_ONE: 10, ST_SOME: 10, ST_ALL: 10, ST_BUS: 3}
_ADDR_RECORD = 2

#: mode byte -> name, as the gateway reports it (V2.37 spec + B17 firmware)
MODES: dict[int, str] = {
    0x00: "auto",
    0x01: "cool",
    0x02: "dry",
    0x04: "fan_only",
    0x08: "heat",
}
TEMP_MIN = 16
TEMP_MAX = 32

HEADER_LEN = 4
GW_UID_LEN = 16
#: largest frame we accept: 255 status records plus header and checksum
MAX_FRAME = HEADER_LEN + 10 * 255 + 1


class ZhongHongProtocolError(ValueError):
    """A frame could not be built or understood."""


def checksum(data: bytes | bytearray | memoryview) -> int:
    return sum(data) & 0xFF


def _byte(v: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 0xFF:
        raise ZhongHongProtocolError(f"{what} must be a byte, got {v!r}")
    return v


def build(gateway: int, function: int, control: int, count: int, payload: bytes = b"") -> bytes:
    head = bytes((_byte(gateway, "gateway"), _byte(function, "function"),
                  _byte(control, "control"), _byte(count, "count")))
    body = head + bytes(payload)
    return body + bytes((checksum(body),))


def query_all(gateway: int) -> bytes:
    """Status of every unit; also the idle health probe."""
    return build(gateway, FN_STATUS, ST_ALL, 0xFF, b"\xff\xff")


def query_bus(gateway: int) -> bytes:
    """Which indoor units are on the gateway's bus."""
    return build(gateway, FN_STATUS, ST_BUS, 0xFF, b"\xff\xff")


def query_gateway_id() -> bytes:
    """UDP gateway identity query (FF B0 00 00 00 00 AF -> 16-byte hardware UID)."""
    return build(0xFF, FN_GW_HELLO, 0x00, 0x00, b"\x00\x00")


def query_one(gateway: int, outdoor: int, indoor: int) -> bytes:
    return build(gateway, FN_STATUS, ST_ONE, 1, bytes((_byte(outdoor, "outdoor"),
                                                       _byte(indoor, "indoor"))))


def command(gateway: int, function: int, value: int, outdoor: int, indoor: int) -> bytes:
    """One write to one unit; ``value`` is the raw power/target/mode/fan byte."""
    if function not in CONTROL_FUNCTIONS:
        raise ZhongHongProtocolError(f"not a control function: 0x{function:02x}")
    return build(gateway, function, value, 1, bytes((_byte(outdoor, "outdoor"),
                                                     _byte(indoor, "indoor"))))


# ------------------------------------------------------------------ decoded frames

@dataclass(frozen=True, slots=True)
class UnitStatus:
    outdoor: int
    indoor: int
    on: bool
    target: int
    mode: int
    fan: int
    room: int
    error: int
    swing: int = 0

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


@dataclass(frozen=True, slots=True)
class UnitPresence:
    outdoor: int
    indoor: int
    online: int

    @property
    def addr(self) -> tuple[int, int]:
        return (self.outdoor, self.indoor)


@dataclass(frozen=True, slots=True)
class Frame:
    gateway: int
    function: int
    control: int
    count: int
    payload: bytes

    @property
    def raw(self) -> bytes:
        return build(self.gateway, self.function, self.control, self.count, self.payload)

    def statuses(self) -> list[UnitStatus]:
        if self.function != FN_STATUS or self.control == ST_BUS:
            return []
        p = self.payload
        return [UnitStatus(p[i], p[i + 1], bool(p[i + 2] & 1), p[i + 3], p[i + 4], p[i + 5],
                           p[i + 6], p[i + 7], p[i + 8])
                for i in range(0, len(p) - 9, 10)]

    def presence(self) -> list[UnitPresence]:
        if self.function != FN_STATUS or self.control != ST_BUS:
            return []
        p = self.payload
        return [UnitPresence(p[i], p[i + 1], p[i + 2]) for i in range(0, len(p) - 2, 3)]

    def addresses(self) -> list[tuple[int, int]]:
        if self.function not in CONTROL_FUNCTIONS:
            return []
        p = self.payload
        return [(p[i], p[i + 1]) for i in range(0, len(p) - 1, 2)]


def payload_len(function: int, control: int, count: int) -> int | None:
    """Payload size the gateway sends for this header, None when the header is unknown."""
    if function == FN_STATUS:
        rec = _STATUS_RECORD.get(control)
        return None if rec is None else rec * count
    if function in CONTROL_FUNCTIONS:
        return _ADDR_RECORD * count
    return None


def _scan_frames(view: memoryview, gateway: int | None, frames: list[Frame]) -> tuple[int, int]:
    """Scan *view* with a cursor, appending decoded frames and returning ``(consumed, dropped)``."""
    n_buf = len(view)
    pos = 0
    dropped = 0
    while pos < n_buf:
        rem = n_buf - pos
        if rem >= 2 and view[pos] == 0x12 and view[pos + 1] == 0x34 and gateway != 0x12:
            pos += 2  # 2-byte TCP keepalive frame (0x12 0x34)
            continue
        if rem < HEADER_LEN + 1:
            break
        gw, fn, ctl, n = view[pos], view[pos + 1], view[pos + 2], view[pos + 3]
        if (
            fn == FN_STATUS
            and n == 0xFF
            and rem >= 7
            and view[pos + 4] == 0xFF
            and view[pos + 5] == 0xFF
            and view[pos + 6] == (sum(view[pos : pos + 6]) & 0xFF)
        ):
            pos += 7  # reflected "every unit" query
            continue
        plen = payload_len(fn, ctl, n)
        if plen is None or n == 0 or (gateway is not None and gw != gateway):
            pos += 1
            dropped += 1
            continue
        total = HEADER_LEN + plen + 1
        if rem < total:
            break
        if (sum(view[pos : pos + total - 1]) & 0xFF) != view[pos + total - 1]:
            pos += 1
            dropped += 1
            continue
        frames.append(Frame(gw, fn, ctl, n, bytes(view[pos + HEADER_LEN : pos + total - 1])))
        pos += total
    return pos, dropped


class FrameReader:
    """Stream decoder. Feed raw socket bytes, get whole checked frames back.

    Garbage, unknown headers and bad checksums cost one byte each (the reader slides
    forward to resynchronise). The buffer never holds more than one maximum frame.
    """

    __slots__ = ("_buf", "dropped", "gateway")

    def __init__(self, gateway: int | None = None) -> None:
        self._buf = bytearray()
        self.gateway = gateway
        self.dropped = 0          # bytes skipped while resynchronising

    @property
    def pending(self) -> int:
        return len(self._buf)

    def resync(self) -> list[Frame]:
        """Give up on a head frame that never completed (a corrupt length byte): skip one
        byte and decode what follows. The client calls this when bytes sit idle too long."""
        if self._buf:
            del self._buf[:1]
            self.dropped += 1
        return list(self._drain())

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        return list(self._drain())

    def _drain(self) -> Iterator[Frame]:
        buf = self._buf
        if not buf:
            return iter(())
        frames: list[Frame] = []
        view = memoryview(buf)
        try:
            pos, dropped = _scan_frames(view, self.gateway, frames)
            self.dropped += dropped
        finally:
            view.release()
        if pos:
            del buf[:pos]
        if len(buf) > MAX_FRAME:          # cannot happen with the length rules; belt and braces
            self.dropped += len(buf)
            buf.clear()
        return iter(frames)


def decode_datagram(
    data: bytes | bytearray | memoryview, gateway: int | None = None
) -> tuple[list[Frame], str | None, int]:
    """Decode one discrete UDP datagram into ``(frames, gateway_uid, dropped_bytes)``.

    Valid status/bus/control frames have lengths ``5 + 10n``, ``5 + 3n`` or ``5 + 2n``, none
    of which can ever equal 16; a 16-byte datagram is the hardware UID answer to ``0xB0``.
    """
    if len(data) == GW_UID_LEN:
        raw = bytes(data) if not isinstance(data, (bytes, bytearray)) else data
        return [], raw.hex().upper(), 0
    own_view = not isinstance(data, memoryview)
    view = memoryview(data) if own_view else data
    frames: list[Frame] = []
    try:
        pos, dropped = _scan_frames(view, gateway, frames)
        pending = len(view) - pos
    finally:
        if own_view:
            view.release()
    if pending > MAX_FRAME:
        dropped += pending
        pending = 0
    return frames, None, dropped + pending
