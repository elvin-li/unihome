"""Clean-room Midea 0xAA UART frame codec for 0xAC residential and 0xCC central/VRF AC."""
from __future__ import annotations

from unihome.core.native import get_native_core

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
import itertools

from .security import MideaProtocolError

#: Midea CRC8-854 (CRC-8/MAXIM, poly 0x31 / reflected 0x8C, init 0x00) lookup table.
CRC8_854_TABLE: tuple[int, ...] = (
    0x00, 0x5E, 0xBC, 0xE2, 0x61, 0x3F, 0xDD, 0x83,
    0xC2, 0x9C, 0x7E, 0x20, 0xA3, 0xFD, 0x1F, 0x41,
    0x9D, 0xC3, 0x21, 0x7F, 0xFC, 0xA2, 0x40, 0x1E,
    0x5F, 0x01, 0xE3, 0xBD, 0x3E, 0x60, 0x82, 0xDC,
    0x23, 0x7D, 0x9F, 0xC1, 0x42, 0x1C, 0xFE, 0xA0,
    0xE1, 0xBF, 0x5D, 0x03, 0x80, 0xDE, 0x3C, 0x62,
    0xBE, 0xE0, 0x02, 0x5C, 0xDF, 0x81, 0x63, 0x3D,
    0x7C, 0x22, 0xC0, 0x9E, 0x1D, 0x43, 0xA1, 0xFF,
    0x46, 0x18, 0xFA, 0xA4, 0x27, 0x79, 0x9B, 0xC5,
    0x84, 0xDA, 0x38, 0x66, 0xE5, 0xBB, 0x59, 0x07,
    0xDB, 0x85, 0x67, 0x39, 0xBA, 0xE4, 0x06, 0x58,
    0x19, 0x47, 0xA5, 0xFB, 0x78, 0x26, 0xC4, 0x9A,
    0x65, 0x3B, 0xD9, 0x87, 0x04, 0x5A, 0xB8, 0xE6,
    0xA7, 0xF9, 0x1B, 0x45, 0xC6, 0x98, 0x7A, 0x24,
    0xF8, 0xA6, 0x44, 0x1A, 0x99, 0xC7, 0x25, 0x7B,
    0x3A, 0x64, 0x86, 0xD8, 0x5B, 0x05, 0xE7, 0xB9,
    0x8C, 0xD2, 0x30, 0x6E, 0xED, 0xB3, 0x51, 0x0F,
    0x4E, 0x10, 0xF2, 0xAC, 0x2F, 0x71, 0x93, 0xCD,
    0x11, 0x4F, 0xAD, 0xF3, 0x70, 0x2E, 0xCC, 0x92,
    0xD3, 0x8D, 0x6F, 0x31, 0xB2, 0xEC, 0x0E, 0x50,
    0xAF, 0xF1, 0x13, 0x4D, 0xCE, 0x90, 0x72, 0x2C,
    0x6D, 0x33, 0xD1, 0x8F, 0x0C, 0x52, 0xB0, 0xEE,
    0x32, 0x6C, 0x8E, 0xD0, 0x53, 0x0D, 0xEF, 0xB1,
    0xF0, 0xAE, 0x4C, 0x12, 0x91, 0xCF, 0x2D, 0x73,
    0xCA, 0x94, 0x76, 0x28, 0xAB, 0xF5, 0x17, 0x49,
    0x08, 0x56, 0xB4, 0xEA, 0x69, 0x37, 0xD5, 0x8B,
    0x57, 0x09, 0xEB, 0xB5, 0x36, 0x68, 0x8A, 0xD4,
    0x95, 0xCB, 0x29, 0x77, 0xF4, 0xAA, 0x48, 0x16,
    0xE9, 0xB7, 0x55, 0x0B, 0x88, 0xD6, 0x34, 0x6A,
    0x2B, 0x75, 0x97, 0xC9, 0x4A, 0x14, 0xF6, 0xA8,
    0x74, 0x2A, 0xC8, 0x96, 0x15, 0x4B, 0xA9, 0xF7,
    0xB6, 0xE8, 0x0A, 0x54, 0xD7, 0x89, 0x6B, 0x35,
)

_MSG_ID_SEQ = itertools.count(1)


def _next_msg_id() -> int:
    return next(_MSG_ID_SEQ) & 0xFF


_NATIVE_MIDEA = __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core()
_NATIVE_CRC8 = getattr(_NATIVE_MIDEA, "midea_crc8", None)
_NATIVE_UART_CS = getattr(_NATIVE_MIDEA, "midea_uart_checksum", None)
_NATIVE_BUILD_UART = getattr(_NATIVE_MIDEA, "midea_build_uart_frame", None)
_NATIVE_VALIDATE_UART = getattr(_NATIVE_MIDEA, "midea_validate_uart_frame", None)


def crc8_calculate(data: bytes | bytearray | memoryview) -> int:
    """Compute Midea CRC8-854 checksum over *data* via Rust native core."""
    if _NATIVE_CRC8 is not None:
        return _NATIVE_CRC8(data)
    crc = 0
    for b in data:
        crc = CRC8_854_TABLE[crc ^ b]
    return crc


def frame_checksum(frame: bytes | bytearray | memoryview) -> int:
    """Compute 8-bit two's-complement checksum: ``(~sum(frame) + 1) & 0xFF`` via Rust native core."""
    if _NATIVE_UART_CS is not None:
        return _NATIVE_UART_CS(frame)
    return (~sum(frame) + 1) & 0xFF


class DeviceType(IntEnum):
    """Supported Midea appliance types."""

    AIR_CONDITIONER = 0xAC
    COMMERCIAL_AC = 0xCC


class FrameType(IntEnum):
    """Midea 0xAA UART frame message types."""

    CONTROL = 0x02
    QUERY = 0x03
    REPORT = 0x04
    NOTIFY2 = 0x05
    ABNORMAL_REPORT = 0x06


# --------------------------------------------------------------------------- 0xAA framing

def build_uart_frame(
    device_type: int,
    frame_type: int,
    body: bytes | bytearray,
    *,
    protocol_version: int = 0x00,
    append_crc8: bool = True,
) -> bytes:
    """Build a Midea 0xAA UART frame with header, optional payload CRC8, and frame checksum."""
    body_len = len(body)
    total_len = 11 + body_len + (1 if append_crc8 else 0)
    if total_len - 1 > 0xFF:
        raise MideaProtocolError(f"UART frame too large: {total_len} bytes (max 256)")
    if _NATIVE_BUILD_UART is not None:
        return _NATIVE_BUILD_UART(
            int(device_type),
            int(frame_type),
            body,
            int(protocol_version),
            bool(append_crc8),
        )
    frame = bytearray(total_len)
    frame[0] = 0xAA
    frame[1] = total_len - 1
    frame[2] = device_type & 0xFF
    frame[8] = protocol_version & 0xFF
    frame[9] = frame_type & 0xFF
    frame[10 : 10 + body_len] = body
    if append_crc8:
        frame[10 + body_len] = crc8_calculate(body)
    mv = memoryview(frame)
    frame[-1] = frame_checksum(mv[1:-1])
    mv.release()
    return bytes(frame)


def validate_uart_frame(
    frame: bytes | bytearray | memoryview,
    *,
    expected_device_type: int | None = None,
) -> tuple[int, int, bytes]:
    """Validate an 0xAA UART frame and return ``(device_type, frame_type, body)``."""
    if _NATIVE_VALIDATE_UART is not None:
        try:
            exp = None if expected_device_type is None else int(expected_device_type)
            return _NATIVE_VALIDATE_UART(frame, exp)
        except ValueError as exc:
            raise MideaProtocolError(str(exc)) from exc
    mv = memoryview(frame)
    if len(mv) < 12:
        raise MideaProtocolError(f"UART frame too short: {len(mv)} bytes")
    if mv[0] != 0xAA:
        raise MideaProtocolError(f"Invalid UART sync byte: 0x{mv[0]:02X}")
    if mv[1] != len(mv) - 1:
        raise MideaProtocolError(f"UART length mismatch: header={mv[1]}, actual={len(mv) - 1}")
    expected_cs = frame_checksum(mv[1:-1])
    if mv[-1] != expected_cs:
        raise MideaProtocolError(
            f"UART checksum mismatch: got 0x{mv[-1]:02X}, expected 0x{expected_cs:02X}"
        )
    dev_type = int(mv[2])
    if expected_device_type is not None and dev_type != expected_device_type:
        raise MideaProtocolError(
            f"Unexpected device type 0x{dev_type:02X} (expected 0x{expected_device_type:02X})"
        )
    frame_type = int(mv[9])
    return dev_type, frame_type, bytes(mv[10:-1])


# --------------------------------------------------------------------------- 0xAC Residential AC

class ACMode(IntEnum):
    """0xAC operational modes."""

    AUTO = 1
    COOL = 2
    DRY = 3
    HEAT = 4
    FAN = 5


class ACFanSpeed(IntEnum):
    """0xAC discrete fan speeds."""

    SILENT = 20
    LOW = 40
    MEDIUM = 60
    HIGH = 80
    FULL = 100
    AUTO = 102


class ACSwingMode(IntEnum):
    """0xAC louver swing bitmask."""

    OFF = 0x00
    HORIZONTAL = 0x03
    VERTICAL = 0x0C
    BOTH = 0x0F


@dataclass(slots=True)
class ACState:
    """Decoded 0xAC 0xC0 state response."""

    power_on: bool = False
    mode: int = ACMode.AUTO
    target_temperature: float = 25.0
    fan_speed: int = ACFanSpeed.AUTO
    swing_vertical: bool = False
    swing_horizontal: bool = False
    swing_mode: int = ACSwingMode.OFF
    eco: bool = False
    turbo: bool = False
    sleep: bool = False
    aux_heat: bool = False
    independent_aux_heat: bool = False
    purifier: bool = False
    follow_me: bool = False
    fahrenheit: bool = False
    freeze_protection: bool = False
    display_on: bool = True
    filter_alert: bool = False
    indoor_temperature: float | None = None
    outdoor_temperature: float | None = None
    target_humidity: int | None = None
    error_code: int = 0


def _decode_ac_temp(raw: int, dec: int) -> float | None:
    if raw == 0xFF:
        return None
    temp = (raw - 50) / 2
    frac = dec / 10.0
    if frac:
        return float(int(temp)) + (frac if temp >= 0 else -frac)
    return float(temp)


_AC_QUERY_PREFIX = bytes([0x41, 0x81, 0x00, 0xFF, 0x03, 0xFF, 0x00, 0x02, *([0x00] * 12), 0x03])
_CC_LEGACY_TAIL = b"\x00" * 12


def build_ac_query(*, msg_id: int | None = None) -> bytes:
    """Build an 0xAC 0x41 state query frame via Rust."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    return get_native_core().midea_build_ac_query(mid)


def build_ac_set(
    *,
    power_on: bool = False,
    mode: int = ACMode.AUTO,
    target_temperature: float = 25.0,
    fan_speed: int = ACFanSpeed.AUTO,
    swing_vertical: bool = False,
    swing_horizontal: bool = False,
    swing_mode: int | None = None,
    eco: bool = False,
    turbo: bool = False,
    sleep: bool = False,
    aux_heat: bool = False,
    independent_aux_heat: bool = False,
    purifier: bool = False,
    follow_me: bool = False,
    fahrenheit: bool = False,
    freeze_protection: bool = False,
    target_humidity: int = 40,
    beep_on: bool = True,
    msg_id: int | None = None,
) -> bytes:
    """Build an 0xAC 0x40 state control frame with 0.5 C precision and 13-43 C range via Rust."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    return get_native_core().midea_build_ac_set(
        bool(power_on),
        int(mode) & 0xFF,
        float(target_temperature),
        int(fan_speed) & 0xFF,
        bool(swing_vertical),
        bool(swing_horizontal),
        None if swing_mode is None else (int(swing_mode) & 0xFF),
        bool(eco),
        bool(turbo),
        bool(sleep),
        bool(aux_heat),
        bool(independent_aux_heat),
        bool(purifier),
        bool(follow_me),
        bool(fahrenheit),
        bool(freeze_protection),
        int(target_humidity) & 0xFF,
        bool(beep_on),
        mid,
    )


def decode_ac_state(frame: bytes) -> ACState:
    """Decode an 0xAC 0xAA UART frame (or raw 0xC0 payload) into :class:`ACState` via Rust."""
    try:
        return ACState(**get_native_core().midea_decode_ac_state(frame))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc


# --------------------------------------------------------------------------- 0xCC Commercial / VRF Panel

FE_FORMAT_BYTE = 0xFE
FE_SWING_AUTO = 0x06
MAX_VALID_INDOOR_TEMP = 60.0


class CCMode(IntEnum):
    """Unified internal CC mode indices (shared across legacy 0xC3 and 0xFE panel)."""

    FAN = 1
    DRY = 2
    HEAT = 3
    COOL = 4
    AUTO = 5


class CCControlId(IntEnum):
    """TLV control IDs for the 0xFE VRF wired panel (171PNL01 / 171PANEL) protocol."""

    POWER = 0x0000
    TARGET_TEMPERATURE = 0x0003
    MODE = 0x0012
    FAN_SPEED = 0x0015
    SWING = 0x001C
    ECO = 0x0028
    SLEEP = 0x002C


FE_MODE_TO_INDEX: dict[int, int] = {
    0x01: CCMode.FAN,
    0x06: CCMode.DRY,
    0x03: CCMode.HEAT,
    0x02: CCMode.COOL,
    0x05: CCMode.AUTO,
}
INDEX_TO_FE_MODE: dict[int, int] = {v: k for k, v in FE_MODE_TO_INDEX.items()}


def cc_fan_level_to_legacy(level: int) -> int:
    """Convert unified 1-8 (8=auto) CC fan level to legacy 0xC3 bitmask."""
    if level == 8 or level <= 0:
        return 0x80
    if 1 <= level <= 7:
        return 1 << (level - 1)
    return 0x80


def cc_legacy_to_fan_level(raw: int) -> int:
    """Convert legacy 0xC3 bitmask fan speed to unified 1-8 (8=auto) level."""
    low = raw & 0x7F
    return (low & -low).bit_length() if low else 8


@dataclass(slots=True)
class CCState:
    """Decoded 0xCC state response (both legacy 0xC3 and 0xFE 171PNL01 formats)."""

    is_fe_format: bool = False
    power: bool = False
    mode: int = CCMode.AUTO
    fan_speed: int = 0x80
    fan_level: int = 8
    target_temperature: float = 26.0
    indoor_temperature: float | None = None
    eco: bool = False
    sleep: bool = False
    swing: bool = False
    night_light: bool = False
    ventilation: bool = False
    aux_heat_status: int = 0
    auto_aux_heat_running: bool = False
    fan_speed_level: bool = False
    temperature_precision: float = 0.5
    fahrenheit: bool = False


_CC_QUERY_FRAME = build_uart_frame(
    DeviceType.COMMERCIAL_AC, FrameType.QUERY, bytes([0x01]) + bytes(23)
)


def build_cc_query() -> bytes:
    """Build an 0xCC 0x01 query frame."""
    return _CC_QUERY_FRAME


def build_cc_legacy_set(
    *,
    power: bool = False,
    mode: int = CCMode.COOL,
    fan_speed: int = 0x80,
    target_temperature: float = 26.0,
    eco: bool = False,
    sleep: bool = False,
    swing: bool = False,
    night_light: bool = False,
    ventilation: bool = False,
    aux_heat_status: int = 0,
) -> bytes:
    """Build a legacy 0xCC 0xC3 bitmask control frame via Rust."""
    return get_native_core().midea_build_cc_legacy_set(
        bool(power),
        int(mode) & 0xFF,
        int(fan_speed) & 0xFF,
        float(target_temperature),
        bool(eco),
        bool(sleep),
        bool(swing),
        bool(night_light),
        bool(ventilation),
        int(aux_heat_status) & 0xFF,
    )


def build_cc_fe_set(
    controls: Sequence[tuple[CCControlId | int, int]],
    *,
    msg_id: int | None = None,
) -> bytes:
    """Build an 0xCC 0xFE VRF panel TLV control frame via Rust."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    return get_native_core().midea_build_cc_fe_set(
        [(int(cid) & 0xFFFF, int(val)) for cid, val in controls],
        mid,
    )


def decode_cc_state(frame: bytes) -> CCState:
    """Decode an 0xCC 0xAA UART frame (or raw body), auto-detecting 0xFE vs legacy 0xC3 via Rust."""
    try:
        return CCState(**get_native_core().midea_decode_cc_state(frame))
    except ValueError as exc:
        raise MideaProtocolError(str(exc)) from exc
