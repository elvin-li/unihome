"""Clean-room Midea 0xAA UART frame codec for 0xAC residential and 0xCC central/VRF AC."""
from __future__ import annotations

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


def crc8_calculate(data: bytes | bytearray | memoryview) -> int:
    """Compute Midea CRC8-854 checksum over *data*."""
    crc = 0
    for b in data:
        crc = CRC8_854_TABLE[crc ^ b]
    return crc


def frame_checksum(frame: bytes | bytearray | memoryview) -> int:
    """Compute 8-bit two's-complement checksum: ``(~sum(frame) + 1) & 0xFF``."""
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
    payload = bytes(body)
    if append_crc8:
        payload = payload + bytes([crc8_calculate(payload)])
    total_minus_one = 10 + len(payload)
    header = bytes(
        [
            0xAA,
            total_minus_one & 0xFF,
            device_type & 0xFF,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            protocol_version & 0xFF,
            frame_type & 0xFF,
        ]
    )
    without_csum = header + payload
    return without_csum + bytes([frame_checksum(without_csum[1:])])


def validate_uart_frame(
    frame: bytes | bytearray | memoryview,
    *,
    expected_device_type: int | None = None,
) -> tuple[int, int, bytes]:
    """Validate an 0xAA UART frame and return ``(device_type, frame_type, body)``."""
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


def build_ac_query(*, msg_id: int | None = None) -> bytes:
    """Build an 0xAC 0x41 state query frame."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    payload = bytes(
        [
            0x41,
            0x81,
            0x00,
            0xFF,
            0x03,
            0xFF,
            0x00,
            0x02,  # indoor temp request
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x03,
            mid,
        ]
    )
    return build_uart_frame(DeviceType.AIR_CONDITIONER, FrameType.QUERY, payload)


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
    """Build an 0xAC 0x40 state control frame with 0.5 C precision and 12-43 C alt range."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    beep = 0x40 if beep_on else 0
    pwr = 0x01 if power_on else 0

    rounded = round(float(target_temperature) * 2.0) / 2.0
    rounded = max(12.0, min(43.5, rounded))
    integral = int(rounded)
    has_half = (rounded - integral) >= 0.5

    if 17 <= integral <= 30:
        temp_byte = (integral - 16) & 0x0F
        temp_alt = 0
    else:
        temp_byte = 0
        temp_alt = (integral - 12) & 0x1F
    if has_half:
        temp_byte |= 0x10

    mode_bits = (int(mode) & 0x07) << 5

    if swing_mode is None:
        swing_bits = (0x0C if swing_vertical else 0) | (0x03 if swing_horizontal else 0)
    else:
        swing_bits = int(swing_mode) & 0x3F

    payload = bytes(
        [
            0x40,
            0x02 | beep | pwr,
            temp_byte | mode_bits,
            int(fan_speed) & 0x7F,
            0x7F,
            0x7F,
            0x00,
            0x30 | swing_bits,
            (0x80 if follow_me else 0) | (0x20 if turbo else 0),
            (0x80 if eco else 0) | (0x20 if purifier else 0) | (0x08 if aux_heat else 0),
            (0x01 if sleep else 0) | (0x02 if turbo else 0) | (0x04 if fahrenheit else 0),
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            temp_alt,
            int(target_humidity) & 0x7F,
            0x00,
            0x80 if freeze_protection else 0,
            0x08 if independent_aux_heat else 0,
            0x00,
            mid,
        ]
    )
    return build_uart_frame(DeviceType.AIR_CONDITIONER, FrameType.CONTROL, payload)


def decode_ac_state(frame: bytes) -> ACState:
    """Decode an 0xAC 0xAA UART frame (or raw 0xC0 payload) into :class:`ACState`."""
    if frame and frame[0] == 0xAA:
        _, _, body = validate_uart_frame(frame, expected_device_type=DeviceType.AIR_CONDITIONER)
        if len(body) < 18:
            raise MideaProtocolError(f"AC body too short: {len(body)} bytes")
        if body[0] != 0xC0:
            raise MideaProtocolError(f"Expected 0xC0 AC state response, got 0x{body[0]:02X}")
        rx_crc = body[-1]
        payload = body[:-1]
        if crc8_calculate(payload) != rx_crc and frame_checksum(payload) != rx_crc:
            raise MideaProtocolError("AC payload CRC8/checksum mismatch")
    else:
        payload = bytes(frame)
        if len(payload) < 17 or payload[0] != 0xC0:
            raise MideaProtocolError("Invalid raw 0xC0 AC state payload")

    target_temp = (payload[2] & 0x0F) + 16.0 + (0.5 if (payload[2] & 0x10) else 0.0)
    target_alt = payload[13] & 0x1F
    if target_alt != 0:
        target_temp = target_alt + 12.0 + (0.5 if (payload[2] & 0x10) else 0.0)

    swing_mode = payload[7] & 0x0F
    fahrenheit = bool(payload[10] & 0x04)

    return ACState(
        power_on=bool(payload[1] & 0x01),
        mode=(payload[2] >> 5) & 0x07,
        target_temperature=target_temp,
        fan_speed=payload[3] & 0x7F,
        swing_vertical=bool(swing_mode & 0x0C),
        swing_horizontal=bool(swing_mode & 0x03),
        swing_mode=swing_mode,
        eco=bool(payload[9] & 0x10),
        turbo=bool(payload[8] & 0x20) or bool(payload[10] & 0x02),
        sleep=bool(payload[10] & 0x01),
        aux_heat=bool(payload[9] & 0x08),
        independent_aux_heat=bool(payload[8] & 0x40),
        purifier=bool(payload[9] & 0x20),
        follow_me=bool(payload[8] & 0x80),
        fahrenheit=fahrenheit,
        freeze_protection=bool(payload[21] & 0x80) if len(payload) >= 22 else False,
        display_on=payload[14] != 0x70,
        filter_alert=bool(payload[13] & 0x20),
        indoor_temperature=_decode_ac_temp(payload[11], payload[15] & 0x0F),
        outdoor_temperature=_decode_ac_temp(payload[12], payload[15] >> 4),
        target_humidity=(payload[19] & 0x7F) if len(payload) >= 20 else None,
        error_code=payload[16],
    )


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
    if raw == 0x80 or raw == 0:
        return 8
    for bit in range(7):
        if raw & (1 << bit):
            return bit + 1
    return 8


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


def build_cc_query() -> bytes:
    """Build an 0xCC 0x01 query frame."""
    body = bytes([0x01]) + bytes(23)
    return build_uart_frame(DeviceType.COMMERCIAL_AC, FrameType.QUERY, body)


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
    """Build a legacy 0xCC 0xC3 bitmask control frame."""
    pwr_bit = 0x80 if power else 0
    mode_bit = 1 << (max(1, min(5, int(mode))) - 1)
    temp_int = int(target_temperature) & 0xFF
    temp_dot = int(round((float(target_temperature) - int(target_temperature)) * 10)) & 0xFF

    eco_bit = 0x01 if eco else 0
    swing_bit = 0x04 if swing else 0
    vent_bit = 0x08 if ventilation else 0
    aux_bit = 0x10 if aux_heat_status == 1 else (0x20 if aux_heat_status == 2 else 0)
    sleep_bit = 0x10 if sleep else 0
    night_bit = 0x08 if night_light else 0

    body = bytes(
        [
            0xC3,
            pwr_bit | mode_bit,
            int(fan_speed) & 0xFF,
            temp_int,
            0x00,
            0x00,
            eco_bit | vent_bit | swing_bit | aux_bit,
            0xFF,
            sleep_bit | night_bit,
            0x00,
            0x00,
            temp_dot,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
        ]
    )
    return build_uart_frame(DeviceType.COMMERCIAL_AC, FrameType.CONTROL, body)


def build_cc_fe_set(
    controls: Sequence[tuple[CCControlId | int, int]],
    *,
    msg_id: int | None = None,
) -> bytes:
    """Build an 0xCC 0xFE VRF panel TLV control frame."""
    mid = _next_msg_id() if msg_id is None else (msg_id & 0xFF)
    payload = bytearray()
    for cid, val in controls:
        payload += int(cid).to_bytes(2, "big")
        payload.append(1)
        payload.append(int(val) & 0xFF)
        payload.append(0xFF)
    payload.append(mid)
    payload.append(crc8_calculate(payload))
    return build_uart_frame(
        DeviceType.COMMERCIAL_AC,
        FrameType.CONTROL,
        payload,
        append_crc8=False,
    )


def decode_cc_state(frame: bytes) -> CCState:
    """Decode an 0xCC 0xAA UART frame (or raw body), auto-detecting 0xFE vs legacy 0xC3."""
    if frame and frame[0] == 0xAA:
        _, _, raw_body = validate_uart_frame(frame, expected_device_type=DeviceType.COMMERCIAL_AC)
        if len(raw_body) > 21 and crc8_calculate(raw_body[:-1]) == raw_body[-1]:
            body = raw_body[:-1]
        else:
            body = raw_body
    else:
        body = bytes(frame)

    if len(body) > 1 and body[1] == FE_FORMAT_BYTE:
        if len(body) <= 34:
            raise MideaProtocolError(f"CC 0xFE body too short: {len(body)} bytes")
        indoor_raw = ((body[12] << 8) | body[13]) / 10.0
        indoor = indoor_raw if 0 < indoor_raw < MAX_VALID_INDOOR_TEMP else None
        fan = body[34]
        return CCState(
            is_fe_format=True,
            power=bool(body[8]),
            target_temperature=(body[11] / 2.0) - 40.0,
            indoor_temperature=indoor,
            mode=FE_MODE_TO_INDEX.get(body[31], CCMode.AUTO),
            fan_speed=fan,
            fan_level=fan if 1 <= fan <= 8 else 8,
            eco=bool(body[56]) if len(body) > 56 else False,
            sleep=bool(body[60]) if len(body) > 60 else False,
            swing=(body[41] == FE_SWING_AUTO) if len(body) > 41 else False,
            fahrenheit=bool(body[21]) if len(body) > 21 else False,
            temperature_precision=0.5,
        )

    if len(body) < 20:
        raise MideaProtocolError(f"CC legacy body too short: {len(body)} bytes")
    mode_bits = body[1] & 0x1F
    mode = 0
    while mode_bits >= 1:
        mode_bits //= 2
        mode += 1
    if mode == 0:
        mode = CCMode.AUTO
    fan_raw = body[2]
    indoor_legacy: float | None = None if body[4] == 0xFF else (body[4] - 40) / 2.0
    return CCState(
        is_fe_format=False,
        power=(body[1] & 0x80) > 0,
        mode=mode,
        fan_speed=fan_raw,
        fan_level=cc_legacy_to_fan_level(fan_raw),
        target_temperature=body[3] + body[19] / 10.0,
        indoor_temperature=indoor_legacy,
        eco=(body[13] & 0x01) > 0,
        auto_aux_heat_running=(body[13] & 0x02) > 0,
        swing=(body[13] & 0x04) > 0,
        ventilation=(body[13] & 0x08) > 0,
        fan_speed_level=(body[13] & 0x40) > 0,
        sleep=(body[14] & 0x10) > 0,
        night_light=(body[14] & 0x08) > 0,
        aux_heat_status=(body[14] & 0x60) >> 5,
        temperature_precision=1.0 if (body[14] & 0x80) > 0 else 0.5,
        fahrenheit=(body[20] & 0x80) > 0 if len(body) > 20 else False,
    )
