"""ZhongHong (中宏/中弘) VRF gateway wire format and frame codec.

Specs follow the public V2.37 protocol and clean-room frame rules documented in
``docs/zhonghong.md``.

Every frame on the TCP socket (default port 9999) is::

    gateway | function | control | count | payload ... | checksum

``checksum`` is the sum of every byte before it, modulo 256. ``function`` picks the
payload layout:

* ``0x50`` status. ``control`` 0x01 one unit, 0x0F several, 0xFF all: ``count`` records
  of 10 bytes ``outdoor, indoor, power, target, mode, fan, room, error, -, -``.
  ``control`` 0x02 (bus list): ``count`` records of 3 bytes ``outdoor, indoor, online``.
* ``0x31`` power, ``0x32`` target temperature, ``0x33`` mode, ``0x34`` fan speed: the new
  value sits in ``control``; the payload is ``count`` 2-byte unit addresses. The gateway
  echoes a write back byte for byte, then pushes a status frame once the unit updates.

Requests the client sends use the same header; a query for "every unit" puts 0xFF in
``count`` and one 2-byte address ``FF FF`` as payload. Requests are never received, so
the reader decodes only gateway replies and pushes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from unihome.core.native import get_native_core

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
ST_FAULT = 0x04
ST_SOME = 0x0F
ST_ALL = 0xFF
ONLINE_OK = 0x01
ONLINE_OFF = 0x02
_STATUS_RECORD = {ST_ONE: 10, ST_FAULT: 10, ST_SOME: 10, ST_ALL: 10, ST_BUS: 3}
_ADDR_RECORD = 2

#: mode byte -> name, as the gateway reports it (V2.37 spec + B17 firmware)
MODES: dict[int, str] = {
    0x00: "auto",
    0x01: "cool",
    0x02: "dry",
    0x04: "fan_only",
    0x08: "heat",
}
_FANS: dict[int, str] = {
    0x00: "auto",
    0x06: "breeze",
    0x04: "low",
    0x05: "medium_low",
    0x02: "medium",
    0x03: "medium_high",
    0x01: "high",
}
TEMP_MIN = 16
TEMP_MAX = 32

HEADER_LEN = 4
GW_UID_LEN = 16
#: largest frame we accept: 255 status records plus header and checksum
MAX_FRAME = HEADER_LEN + 10 * 255 + 1
_QUERY_GW_ID = b"\xff\xb0\x00\x00\x00\x00\xaf"
_PREBUILT_GWS = (0, 1, 2)
_PREBUILT_QUERIES: dict[int, tuple[bytes, ...]] = {
    ctl: tuple(
        bytes((gw, FN_STATUS, ctl, 0xFF, 0xFF, 0xFF, (gw + FN_STATUS + ctl + 0x2FD) & 0xFF))
        for gw in _PREBUILT_GWS
    )
    for ctl in (ST_ALL, ST_BUS, ST_FAULT)
}
_QUERY_CACHE: dict[tuple[int, int], bytes] = {}


class ZhongHongProtocolError(ValueError):
    """A frame could not be built or understood."""


def checksum(data: bytes | bytearray | memoryview) -> int:
    return int(get_native_core().zhonghong_checksum(bytes(data)))


def _byte(v: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 0xFF:
        raise ZhongHongProtocolError(f"{what} must be a byte, got {v!r}")
    return v


def build(gateway: int, function: int, control: int, count: int, payload: bytes = b"") -> bytes:
    if (
        type(gateway) is int
        and type(function) is int
        and type(control) is int
        and type(count) is int
        and 0 <= (gateway | function | control | count) <= 0xFF
    ):
        gw, fn, ctl, cnt = gateway, function, control, count
    else:
        gw = _byte(gateway, "gateway")
        fn = _byte(function, "function")
        ctl = _byte(control, "control")
        cnt = _byte(count, "count")
    return get_native_core().zhonghong_build_frame(gw, fn, ctl, cnt, bytes(payload))


def _query_frame(gateway: int, control: int) -> bytes:
    if type(gateway) is int:
        if 0 <= gateway <= 2:
            return _PREBUILT_QUERIES[control][gateway]
        if 0 <= gateway <= 0xFF:
            key = (control, gateway)
            frame = _QUERY_CACHE.get(key)
            if frame is None:
                frame = bytes((
                    gateway,
                    FN_STATUS,
                    control,
                    0xFF,
                    0xFF,
                    0xFF,
                    (gateway + FN_STATUS + control + 0x2FD) & 0xFF,
                ))
                _QUERY_CACHE[key] = frame
            return frame
    return build(gateway, FN_STATUS, control, 0xFF, b"\xff\xff")


def query_all(gateway: int) -> bytes:
    """Status of every unit; also the idle health probe."""
    return _query_frame(gateway, ST_ALL)


def query_bus(gateway: int) -> bytes:
    """Which indoor units are on the gateway's bus."""
    return _query_frame(gateway, ST_BUS)


def query_faults(gateway: int) -> bytes:
    """Build V2.37 OEM ASCII fault-code query."""
    return _query_frame(gateway, ST_FAULT)


def query_gateway_id() -> bytes:
    """UDP gateway identity query (FF B0 00 00 00 00 AF -> 16-byte hardware UID)."""
    return _QUERY_GW_ID


def query_one(gateway: int, outdoor: int, indoor: int) -> bytes:
    if (
        type(gateway) is int
        and type(outdoor) is int
        and type(indoor) is int
        and 0 <= (gateway | outdoor | indoor) <= 0xFF
    ):
        return bytes(
            (
                gateway,
                FN_STATUS,
                ST_ONE,
                1,
                outdoor,
                indoor,
                (gateway + FN_STATUS + ST_ONE + 1 + outdoor + indoor) & 0xFF,
            )
        )
    return build(gateway, FN_STATUS, ST_ONE, 1, bytes((_byte(outdoor, "outdoor"),
                                                       _byte(indoor, "indoor"))))


def command(gateway: int, function: int, value: int, outdoor: int, indoor: int) -> bytes:
    """One write to one unit; ``value`` is the raw power/target/mode/fan/swing byte."""
    if isinstance(function, bool) or not isinstance(function, int) or function not in CONTROL_FUNCTIONS:
        fn_repr = f"0x{function:02x}" if type(function) is int else repr(function)
        raise ZhongHongProtocolError(f"not a control function: {fn_repr}")
    if (
        type(gateway) is int
        and type(function) is int
        and type(value) is int
        and type(outdoor) is int
        and type(indoor) is int
        and 0 <= (gateway | function | value | outdoor | indoor) <= 0xFF
    ):
        return bytes(
            (
                gateway,
                function,
                value,
                1,
                outdoor,
                indoor,
                (gateway + function + value + 1 + outdoor + indoor) & 0xFF,
            )
        )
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
class UnitFault:
    """Decoded 10-byte V2.37 OEM ASCII fault record."""

    outdoor: int
    indoor: int
    code: str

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
    _raw: bytes | None = field(default=None, repr=False, compare=False)

    @property
    def raw(self) -> bytes:
        return (
            self._raw
            if self._raw is not None
            else build(self.gateway, self.function, self.control, self.count, self.payload)
        )

    def statuses(self) -> list[UnitStatus]:
        rows = get_native_core().zhonghong_decode_statuses(self.function, self.control, self.payload)
        return [UnitStatus(*r) for r in rows]

    def presence(self) -> list[UnitPresence]:
        rows = get_native_core().zhonghong_decode_presence(self.function, self.control, self.payload)
        return [UnitPresence(*r) for r in rows]

    def faults(self) -> list[UnitFault]:
        rows = get_native_core().zhonghong_decode_faults(self.function, self.control, self.payload)
        return [UnitFault(*r) for r in rows]

    def addresses(self) -> list[tuple[int, int]]:
        return get_native_core().zhonghong_decode_addresses(self.function, self.count, self.payload)


def payload_len(function: int, control: int, count: int) -> int | None:
    """Payload size the gateway sends for this header, None when the header is unknown."""
    if function == FN_STATUS:
        rec = _STATUS_RECORD.get(control)
        return None if rec is None else rec * count
    if function in CONTROL_FUNCTIONS:
        return _ADDR_RECORD * count
    return None


def is_empty_status_frame(data: bytes | bytearray, gateway: int | None = None) -> int | None:
    """Return gateway byte if *data* contains a valid 5-byte empty status reply (count == 0) via Rust."""
    return get_native_core().zhonghong_is_empty_status_frame(data, gateway)


def _scan_frames(
    view: memoryview,
    gateway: int | None,
    frames: list[Frame],
    raw_bytes: bytes | None = None,
) -> tuple[int, int, int]:
    """Scan *view* with Rust ``zhonghong_scan_frames``, returning ``(consumed, dropped, heartbeats)``."""
    rows, pos, dropped, heartbeats = get_native_core().zhonghong_scan_frames(view, gateway)
    frames.extend(Frame(gw, fn, ctl, n, pl, raw) for gw, fn, ctl, n, pl, raw in rows)
    return pos, dropped, heartbeats


class FrameReader:
    """Native Rust-backed stream decoder. Feed raw socket bytes, get whole checked frames back.

    Garbage, unknown headers and bad checksums cost one byte each (the reader slides
    forward to resynchronise). The buffer never holds more than one maximum frame.
    """

    __slots__ = ("_native",)

    def __init__(self, gateway: int | None = None) -> None:
        gw = None if gateway is None else _byte(gateway, "gateway")
        self._native = get_native_core().ZhongHongFrameReader(gw)

    @property
    def gateway(self) -> int | None:
        return self._native.gateway

    @gateway.setter
    def gateway(self, value: int | None) -> None:
        self._native.gateway = None if value is None else _byte(value, "gateway")

    @property
    def pending(self) -> int:
        return int(self._native.pending)

    @property
    def dropped(self) -> int:
        return int(self._native.dropped)

    @property
    def heartbeats(self) -> int:
        return int(self._native.heartbeats)

    def resync(self) -> list[Frame]:
        """Skip one leading byte of an incomplete head frame and decode the remainder."""
        rows = self._native.resync()
        return [Frame(gw, fn, ctl, n, pl, raw) for gw, fn, ctl, n, pl, raw in rows]

    def feed(self, data: bytes | bytearray | memoryview) -> list[Frame]:
        if not data:
            return []
        rows = self._native.feed(data)
        return [Frame(gw, fn, ctl, n, pl, raw) for gw, fn, ctl, n, pl, raw in rows]


def decode_datagram(
    data: bytes | bytearray | memoryview,
    gateway: int | None = None,
    *,
    expect_uid: bool = True,
) -> tuple[list[Frame], str | None, int]:
    """Decode one discrete UDP datagram into ``(frames, gateway_uid, dropped_bytes)`` via Rust."""
    rows, uid, dropped = get_native_core().zhonghong_decode_datagram(data, gateway, bool(expect_uid))
    return [Frame(gw, fn, ctl, n, pl, raw) for gw, fn, ctl, n, pl, raw in rows], uid, dropped
