"""Clean-room Broadlink / AUX local LAN UDP protocol codecs (port 80).

Implements:
- ``0x30``-byte UDP hello discovery packet and ``0x80``-byte response parser.
- ``0x5aa5aa555aa5aa55`` framed packet header with ``0xBEAF`` checksums and AES-128-CBC.
- ``0x0065`` zero-account local authentication and session key extraction.
- ``0x006A`` AUX / Broadlink HVAC (``0x4E2A``, ``0x4F20``) ``0x00BB`` CRC-16 (``0x9BE4``) codec.
- ``0x006A`` Broadlink Smart Plug codecs (SP2 / SP2S / SP3 / SP3S / SP4 / SP4B / MP1).
"""
from __future__ import annotations

import datetime as dt
import enum
import json
import socket
import struct
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.platforms._lan_common import crc16_ansi, norm_mac_colon, norm_mac_compact

BROADLINK_PORT = 80

PACKET_MAGIC = bytes.fromhex("5aa5aa555aa5aa55")
INIT_KEY = bytes.fromhex("097628343fe99e23765c1513accf8b02")
INIT_IV = bytes.fromhex("562e17996d093d28ddb3ba695a2e6f58")

PACKET_AUTH = 0x0065
PACKET_SP1 = 0x0066
PACKET_CMD = 0x006A

CRC_POLY_AUX = 0x9BE4
AUX_FRAME_MAGIC = 0x00BB
AUX_REQ_SUBTYPE = 0x8006
AUX_RSP_SUBTYPE = 0x0007

AUX_CMD_SET_STATE = 0
AUX_CMD_GET_STATE = 1
AUX_CMD_GET_AC_INFO = 2

TEMP_MIN = 16.0
TEMP_MAX = 32.0
TEMP_STEP = 0.5

HVAC_DEVTYPES: frozenset[int] = frozenset({0x4E2A, 0x4F20})
SP2_DEVTYPES: frozenset[int] = frozenset({
    0x2717, 0x2719, 0x271A, 0x2720, 0x2728, 0x273E,
    0x7530, 0x7539, 0x753E, 0x7540, 0x7544, 0x7546,
    0x7547, 0x7549, 0x7918, 0x7919, 0x791A, 0x7D0D,
})
SP2S_DEVTYPES: frozenset[int] = frozenset({0x2711, 0x2716, 0x271D, 0x2736})
SP3_DEVTYPES: frozenset[int] = frozenset({0x2733, 0x7D00})
SP3S_DEVTYPES: frozenset[int] = frozenset({0x9479, 0x947A})
SP4_DEVTYPES: frozenset[int] = frozenset({
    0x7568, 0x756B, 0x756C, 0x756F, 0x7579, 0x757B,
    0x7583, 0x7587, 0x7D11, 0xA4F9, 0xA569, 0xA56A,
    0xA56B, 0xA56C, 0xA576, 0xA589, 0xA5D3, 0xA6F4,
})
SP4B_DEVTYPES: frozenset[int] = frozenset({
    0x5115, 0x51E2, 0x6111, 0x6113, 0x618B, 0x6489,
    0x648B, 0x648C, 0x6494,
})
MP1_DEVTYPES: frozenset[int] = frozenset({0x4EB5, 0x4F1B, 0x4F65})
MP1S_DEVTYPES: frozenset[int] = frozenset({0x4EF7})

PLUG_DEVTYPES: frozenset[int] = (
    SP2_DEVTYPES
    | SP2S_DEVTYPES
    | SP3_DEVTYPES
    | SP3S_DEVTYPES
    | SP4_DEVTYPES
    | SP4B_DEVTYPES
    | MP1_DEVTYPES
    | MP1S_DEVTYPES
)

_AUX_HDR_STRUCT = struct.Struct("<HHHHH")
_SP4_HDR_STRUCT = struct.Struct("<HHHBBI")
_SP4B_HDR_STRUCT = struct.Struct("<HHHHBBI")
_U32_LE = struct.Struct("<I")


class BroadlinkProtocolError(ValueError):
    """Malformed, corrupted, or error-flagged Broadlink LAN packet."""


def parse_mac_bytes(mac: bytes | bytearray | str) -> bytes:
    """Normalize a 6-byte MAC address or hex string into 6 raw bytes."""
    if isinstance(mac, (bytes, bytearray)):
        raw = bytes(mac)
        if len(raw) != 6:
            raise BroadlinkProtocolError(f"expected 6-byte MAC, got {len(raw)} bytes")
        return raw
    compact = norm_mac_compact(mac)
    if len(compact) != 12:
        raise BroadlinkProtocolError(f"expected 12-hex MAC, got {mac!r}")
    try:
        return bytes.fromhex(compact)
    except ValueError as exc:
        raise BroadlinkProtocolError(f"invalid MAC {mac!r}") from exc


def devtype_kind(devtype: int) -> str:
    """Classify a 16-bit Broadlink devtype code into a device family string."""
    dt_id = int(devtype) & 0xFFFF
    if dt_id in HVAC_DEVTYPES:
        return "hvac"
    if dt_id in SP2S_DEVTYPES:
        return "sp2s"
    if dt_id in SP2_DEVTYPES:
        return "sp2"
    if dt_id in SP3S_DEVTYPES:
        return "sp3s"
    if dt_id in SP3_DEVTYPES:
        return "sp3"
    if dt_id in SP4B_DEVTYPES:
        return "sp4b"
    if dt_id in SP4_DEVTYPES:
        return "sp4"
    if dt_id in MP1S_DEVTYPES:
        return "mp1s"
    if dt_id in MP1_DEVTYPES:
        return "mp1"
    return "unknown"


def is_hvac_devtype(devtype: int) -> bool:
    """Return True when *devtype* uses the AUX / Broadlink HVAC protocol."""
    return (int(devtype) & 0xFFFF) in HVAC_DEVTYPES


def is_plug_devtype(devtype: int) -> bool:
    """Return True when *devtype* is a supported Broadlink smart plug or power strip."""
    return (int(devtype) & 0xFFFF) in PLUG_DEVTYPES


def plug_has_energy(devtype: int) -> bool:
    """Return True when *devtype* supports power/wattage metering."""
    return devtype_kind(devtype) in ("sp2s", "sp3s", "sp4b", "mp1s")


def aes_encrypt(
    payload: bytes,
    key: bytes = INIT_KEY,
    iv: bytes = INIT_IV,
) -> bytes:
    """Zero-pad *payload* to a 16-byte boundary and encrypt with AES-128-CBC."""
    if len(key) != 16 or len(iv) != 16:
        raise BroadlinkProtocolError("AES key and IV must each be 16 bytes")
    padding = (16 - len(payload)) % 16
    padded = bytes(payload) + bytes(padding)
    encryptor = Cipher(algorithms.AES(bytes(key)), modes.CBC(bytes(iv))).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def aes_decrypt(
    ciphertext: bytes,
    key: bytes = INIT_KEY,
    iv: bytes = INIT_IV,
) -> bytes:
    """Decrypt AES-128-CBC *ciphertext* (must be a non-empty multiple of 16 bytes)."""
    if len(key) != 16 or len(iv) != 16:
        raise BroadlinkProtocolError("AES key and IV must each be 16 bytes")
    if not ciphertext or (len(ciphertext) % 16) != 0:
        raise BroadlinkProtocolError(
            f"AES ciphertext must be a non-empty multiple of 16 bytes, got {len(ciphertext)}"
        )
    decryptor = Cipher(algorithms.AES(bytes(key)), modes.CBC(bytes(iv))).decryptor()
    return decryptor.update(bytes(ciphertext)) + decryptor.finalize()


# ------------------------------------------------------------------ discovery


def pack_datetime(now: dt.datetime | None = None) -> bytes:
    """Pack a 12-byte Broadlink timestamp for discovery hello packets."""
    if now is None:
        tz_info = dt.timezone(dt.timedelta(seconds=-time.timezone))
        now = dt.datetime.now(tz_info)
    offset = now.utcoffset()
    utcoffset = int(offset.total_seconds() / 3600) if offset is not None else 0
    data = bytearray(12)
    data[0x00:0x04] = utcoffset.to_bytes(4, "little", signed=True)
    data[0x04:0x06] = now.year.to_bytes(2, "little")
    data[0x06] = now.minute
    data[0x07] = now.hour
    data[0x08] = now.year % 100
    data[0x09] = now.isoweekday()
    data[0x0A] = now.day
    data[0x0B] = now.month
    return bytes(data)


def build_hello_packet(
    local_ip: str = "0.0.0.0",
    local_port: int = 0,
    now: dt.datetime | None = None,
) -> bytes:
    """Build the ``0x30``-byte UDP port 80 Broadlink discovery hello packet."""
    try:
        ip_bytes = socket.inet_aton(local_ip or "0.0.0.0")
    except OSError:
        ip_bytes = socket.inet_aton("0.0.0.0")
    packet = bytearray(0x30)
    packet[0x08:0x14] = pack_datetime(now)
    packet[0x18:0x1C] = ip_bytes[::-1]
    packet[0x1C:0x1E] = (int(local_port) & 0xFFFF).to_bytes(2, "little")
    packet[0x26] = 6
    checksum = sum(packet, 0xBEAF) & 0xFFFF
    packet[0x20:0x22] = checksum.to_bytes(2, "little")
    return bytes(packet)


@dataclass(frozen=True, slots=True)
class HelloResponse:
    """Decoded response from a Broadlink ``0x30``-byte discovery hello."""

    devtype: int
    mac: bytes
    name: str
    is_locked: bool
    host: str = ""
    port: int = BROADLINK_PORT

    @property
    def mac_colon(self) -> str:
        return norm_mac_colon(self.mac)

    @property
    def mac_hex(self) -> str:
        return norm_mac_compact(self.mac)


def parse_hello_response(
    resp: bytes,
    *,
    host: str = "",
    port: int = BROADLINK_PORT,
) -> HelloResponse:
    """Parse a Broadlink discovery response packet into :class:`HelloResponse`."""
    if len(resp) < 0x41:
        raise BroadlinkProtocolError(f"hello response too short: {len(resp)} bytes")
    devtype = resp[0x34] | (resp[0x35] << 8)
    mac = bytes(resp[0x3A:0x40][::-1])
    name_slice = resp[0x40:0x7F] if len(resp) >= 0x80 else resp[0x40:]
    name = name_slice.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
    is_locked = bool(resp[0x7F]) if len(resp) > 0x7F else False
    return HelloResponse(
        devtype=devtype,
        mac=mac,
        name=name,
        is_locked=is_locked,
        host=host,
        port=port,
    )


# ------------------------------------------------------------------ 0x5aa5aa55 framing


@dataclass(frozen=True, slots=True)
class BroadlinkPacket:
    """Decoded ``0x5aa5aa555aa5aa55`` Broadlink UDP packet."""

    devtype: int
    packet_type: int
    count: int
    mac: bytes
    device_id: int
    error: int
    payload: bytes


def pack_packet(
    devtype: int,
    packet_type: int,
    count: int,
    mac: bytes | bytearray | str,
    device_id: int,
    payload: bytes,
    *,
    key: bytes = INIT_KEY,
    iv: bytes = INIT_IV,
) -> bytes:
    """Pack and AES-128-CBC encrypt a ``0x5aa5aa555aa5aa55`` Broadlink UDP packet."""
    mac_bytes = parse_mac_bytes(mac)
    packet = bytearray(0x38)
    packet[0x00:0x08] = PACKET_MAGIC
    packet[0x24:0x26] = (int(devtype) & 0xFFFF).to_bytes(2, "little")
    packet[0x26:0x28] = (int(packet_type) & 0xFFFF).to_bytes(2, "little")
    packet[0x28:0x2A] = (int(count) & 0xFFFF).to_bytes(2, "little")
    packet[0x2A:0x30] = mac_bytes[::-1]
    packet[0x30:0x34] = (int(device_id) & 0xFFFFFFFF).to_bytes(4, "little")

    p_checksum = sum(payload, 0xBEAF) & 0xFFFF
    packet[0x34:0x36] = p_checksum.to_bytes(2, "little")

    encrypted = aes_encrypt(payload, key=key, iv=iv)
    packet.extend(encrypted)

    checksum = sum(packet, 0xBEAF) & 0xFFFF
    packet[0x20:0x22] = checksum.to_bytes(2, "little")
    return bytes(packet)


def unpack_packet(
    resp: bytes,
    *,
    key: bytes | None = INIT_KEY,
    iv: bytes = INIT_IV,
    check_error: bool = True,
) -> BroadlinkPacket:
    """Validate checksums, check error header, and decrypt a Broadlink response."""
    if len(resp) < 0x30:
        raise BroadlinkProtocolError(f"packet too short: {len(resp)} bytes")
    if resp[0x00:0x08] != PACKET_MAGIC:
        raise BroadlinkProtocolError("bad Broadlink packet magic")

    nom_checksum = int.from_bytes(resp[0x20:0x22], "little")
    real_checksum = (sum(resp, 0xBEAF) - sum(resp[0x20:0x22])) & 0xFFFF
    if nom_checksum != real_checksum:
        raise BroadlinkProtocolError(
            f"packet checksum mismatch: expected {nom_checksum:#06x}, got {real_checksum:#06x}"
        )

    err = int.from_bytes(resp[0x22:0x24], "little", signed=True)
    if check_error and err != 0:
        raise BroadlinkProtocolError(f"Broadlink device error {err}")

    devtype = int.from_bytes(resp[0x24:0x26], "little")
    packet_type = int.from_bytes(resp[0x26:0x28], "little")
    count = int.from_bytes(resp[0x28:0x2A], "little")
    mac = bytes(resp[0x2A:0x30][::-1])
    device_id = int.from_bytes(resp[0x30:0x34], "little")

    enc_body = resp[0x38:] if len(resp) > 0x38 else b""
    if enc_body and key is not None:
        payload = aes_decrypt(enc_body, key=key, iv=iv)
    else:
        payload = bytes(enc_body)

    return BroadlinkPacket(
        devtype=devtype,
        packet_type=packet_type,
        count=count,
        mac=mac,
        device_id=device_id,
        error=err,
        payload=payload,
    )


# ------------------------------------------------------------------ 0x0065 auth


@dataclass(frozen=True, slots=True)
class AuthSession:
    """Session ID and 16-byte AES key returned by ``0x0065`` authentication."""

    device_id: int
    session_key: bytes


def build_auth_payload(device_name: str = "Test 1") -> bytes:
    """Build the ``0x50``-byte zero-account ``0x0065`` auth request payload."""
    packet = bytearray(0x50)
    packet[0x04:0x14] = bytes([0x31] * 16)
    packet[0x1E] = 0x01
    packet[0x2D] = 0x01
    name_bytes = device_name.encode("utf-8", errors="ignore")[:0x1E]
    packet[0x30 : 0x30 + len(name_bytes)] = name_bytes
    return bytes(packet)


def parse_auth_payload(payload: bytes) -> AuthSession:
    """Extract 4-byte ``device_id`` and 16-byte ``session_key`` from ``0x0065`` response."""
    if len(payload) < 0x14:
        raise BroadlinkProtocolError(f"auth payload too short: {len(payload)} bytes")
    return AuthSession(
        device_id=int.from_bytes(payload[0x00:0x04], "little"),
        session_key=bytes(payload[0x04:0x14]),
    )


# ------------------------------------------------------------------ AUX / HVAC (0x006A)


class HvacMode(enum.IntEnum):
    AUTO = 0
    COOL = 1
    DRY = 2
    HEAT = 3
    FAN = 4


class HvacSpeed(enum.IntEnum):
    HIGH = 1
    MID = 2
    LOW = 3
    AUTO = 5


class HvacPreset(enum.IntEnum):
    NORMAL = 0
    TURBO = 1
    MUTE = 2


class HvacSwHoriz(enum.IntEnum):
    ON = 0
    OFF = 7


class HvacSwVert(enum.IntEnum):
    ON = 0
    POS1 = 1
    POS2 = 2
    POS3 = 3
    POS4 = 4
    POS5 = 5
    OFF = 7


@dataclass(frozen=True, slots=True)
class AuxHvacState:
    """Decoded state of an AUX / Broadlink Wi-Fi HVAC unit."""

    power: bool
    target_temp: float
    mode: HvacMode
    speed: HvacSpeed
    preset: HvacPreset = HvacPreset.NORMAL
    swing_h: HvacSwHoriz = HvacSwHoriz.OFF
    swing_v: HvacSwVert = HvacSwVert.OFF
    sleep: bool = False
    ifeel: bool = False
    display: bool = True
    health: bool = False
    clean: bool = False
    mildew: bool = False


@dataclass(frozen=True, slots=True)
class AuxAcInfo:
    """Decoded telemetry from AUX ``cmd=2`` (``get_ac_info``)."""

    power: bool
    ambient_temp: float | None = None


def pack_aux_frame(data: bytes, *, subtype: int = AUX_REQ_SUBTYPE) -> bytes:
    """Wrap *data* inside the ``0x00BB`` length + CRC-16 (``0x9BE4``) HVAC frame."""
    p_len = 10 + len(data)
    packet = bytearray(10)
    _AUX_HDR_STRUCT.pack_into(packet, 0, p_len, AUX_FRAME_MAGIC, subtype, 0, len(data))
    packet.extend(data)
    crc = crc16_ansi(packet[0x02:], polynomial=CRC_POLY_AUX)
    packet.extend(crc.to_bytes(2, "little"))
    return bytes(packet)


def unpack_aux_frame(payload: bytes) -> bytes:
    """Verify CRC-16 (``0x9BE4``) on an ``0x00BB`` HVAC frame and return its data slice."""
    if len(payload) < 12:
        raise BroadlinkProtocolError(f"AUX HVAC frame too short: {len(payload)} bytes")
    p_len = int.from_bytes(payload[0x00:0x02], "little")
    if p_len < 10 or p_len + 2 > len(payload):
        raise BroadlinkProtocolError(f"AUX HVAC frame length out of bounds: {p_len}")
    magic = int.from_bytes(payload[0x02:0x04], "little")
    if magic != AUX_FRAME_MAGIC:
        raise BroadlinkProtocolError(f"bad AUX HVAC magic: {magic:#06x}")
    nom_crc = int.from_bytes(payload[p_len : p_len + 2], "little")
    real_crc = crc16_ansi(payload[0x02:p_len], polynomial=CRC_POLY_AUX)
    if nom_crc != real_crc:
        raise BroadlinkProtocolError(
            f"AUX CRC-16 mismatch: expected {nom_crc:#06x}, got {real_crc:#06x}"
        )
    d_len = int.from_bytes(payload[0x08:0x0A], "little")
    if 0x0A + d_len > p_len:
        raise BroadlinkProtocolError(f"AUX inner data length {d_len} exceeds frame {p_len}")
    return bytes(payload[0x0A : 0x0A + d_len])


def build_aux_command(command: int, data: bytes = b"") -> bytes:
    """Encode an AUX ``0x006A`` payload for ``command`` (0=set, 1=state, 2=ac_info)."""
    prefix = bytes([((command << 4) | 1), 1])
    return pack_aux_frame(prefix + data)


def build_aux_get_state() -> bytes:
    """Build the ``cmd=1`` AUX HVAC query payload."""
    return build_aux_command(AUX_CMD_GET_STATE)


def build_aux_get_ac_info() -> bytes:
    """Build the ``cmd=2`` AUX HVAC ambient-info query payload."""
    return build_aux_command(AUX_CMD_GET_AC_INFO)


def encode_aux_state_bytes(state: AuxHvacState) -> bytes:
    """Encode :class:`AuxHvacState` into the 13-byte (``0x0D``) AUX wire payload."""
    unk0 = 0b100
    unk1 = 0b1101
    unk2 = 0b101

    temp = round(max(TEMP_MIN, min(TEMP_MAX, float(state.target_temp))) * 2.0) / 2.0
    mode = HvacMode(state.mode)
    speed = HvacSpeed(state.speed)
    preset = HvacPreset(state.preset)
    swing_h = HvacSwHoriz(state.swing_h)
    swing_v = HvacSwVert(state.swing_v)

    if preset == HvacPreset.MUTE:
        if mode != HvacMode.FAN:
            raise ValueError("mute preset is only available in fan mode")
        speed = HvacSpeed.LOW
    elif preset == HvacPreset.TURBO:
        if mode not in (HvacMode.COOL, HvacMode.HEAT):
            raise ValueError("turbo preset is only available in cool or heat mode")
        speed = HvacSpeed.HIGH

    data = bytearray(0x0D)
    data[0x00] = ((int(temp) - 8) << 3) | int(swing_v)
    data[0x01] = (int(swing_h) << 5) | unk0
    data[0x02] = ((1 if (temp % 1.0) == 0.5 else 0) << 7) | unk1
    data[0x03] = int(speed) << 5
    data[0x04] = int(preset) << 6
    data[0x05] = (int(mode) << 5) | (int(bool(state.sleep)) << 2) | (int(bool(state.ifeel)) << 3)
    data[0x08] = (
        (int(bool(state.power)) << 5)
        | (int(bool(state.clean)) << 2)
        | (0b11 if state.health else 0)
    )
    data[0x0A] = (int(bool(state.display)) << 4) | (int(bool(state.mildew)) << 3)
    data[0x0C] = unk2
    return bytes(data)


def build_aux_set_state(state: AuxHvacState) -> bytes:
    """Build the ``cmd=0`` AUX HVAC control payload."""
    return build_aux_command(AUX_CMD_SET_STATE, encode_aux_state_bytes(state))


def parse_aux_state_bytes(data: bytes) -> AuxHvacState:
    """Parse 13+ byte AUX HVAC state payload (without the 2-byte command prefix)."""
    if len(data) < 13:
        raise BroadlinkProtocolError(f"AUX state payload too short: {len(data)} bytes")
    try:
        mode = HvacMode(data[0x05] >> 5)
        speed = HvacSpeed(data[0x03] >> 5)
        swing_v = HvacSwVert(data[0x00] & 0b111)
        swing_h = HvacSwHoriz(data[0x01] >> 5)
    except ValueError as exc:
        raise BroadlinkProtocolError(f"invalid AUX HVAC enum field: {exc}") from exc

    raw_preset = data[0x04] >> 6
    half_b2 = bool(data[0x02] & 0x80)
    half_b4 = bool(data[0x04] & 0x80)
    if raw_preset == 3:
        preset = HvacPreset.TURBO
        half = 0.5
    elif raw_preset == 2 and mode != HvacMode.FAN:
        preset = HvacPreset.NORMAL
        half = 0.5
    else:
        preset = HvacPreset(raw_preset)
        half = 0.5 if (half_b2 or (half_b4 and raw_preset != 2)) else 0.0

    target_temp = 8.0 + (data[0x00] >> 3) + half
    return AuxHvacState(
        power=bool(data[0x08] & (1 << 5)),
        target_temp=target_temp,
        mode=mode,
        speed=speed,
        preset=preset,
        swing_h=swing_h,
        swing_v=swing_v,
        sleep=bool(data[0x05] & (1 << 2)),
        ifeel=bool(data[0x05] & (1 << 3)),
        display=bool(data[0x0A] & (1 << 4)),
        health=bool(data[0x08] & (1 << 1)),
        clean=bool(data[0x08] & (1 << 2)),
        mildew=bool(data[0x0A] & (1 << 3)),
    )


def parse_aux_state_response(payload: bytes) -> AuxHvacState:
    """Decode an encrypted-unwrapped ``0x006A`` AUX ``cmd=0`` or ``cmd=1`` response."""
    inner = unpack_aux_frame(payload)
    if len(inner) < 2:
        raise BroadlinkProtocolError("AUX response missing 2-byte prefix")
    return parse_aux_state_bytes(inner[0x02:])


def parse_aux_ac_info_response(payload: bytes) -> AuxAcInfo:
    """Decode an encrypted-unwrapped ``0x006A`` AUX ``cmd=2`` (``get_ac_info``) response."""
    inner = unpack_aux_frame(payload)
    if len(inner) < 24:
        raise BroadlinkProtocolError(f"AUX ac_info response too short: {len(inner)} bytes")
    data = inner[0x02:]
    power = bool(data[0x01] & 1)
    whole = data[0x05] & 0b11111
    tenths = data[0x15] & 0b11111
    ambient_temp = (whole + tenths / 10.0) if (whole or tenths) else None
    return AuxAcInfo(power=power, ambient_temp=ambient_temp)


# ------------------------------------------------------------------ Smart Plugs (0x006A)


@dataclass(frozen=True, slots=True)
class PlugState:
    """Decoded Broadlink smart plug / power strip state."""

    power: bool
    power_w: float | None = None
    nightlight: bool | None = None
    sockets: dict[str, bool] | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _build_sp4_packet(flag: int, state: Mapping[str, Any], *, type_b: bool) -> bytes:
    data = json.dumps(dict(state), separators=(",", ":")).encode("utf-8")
    if type_b:
        packet = bytearray(14)
        _SP4B_HDR_STRUCT.pack_into(
            packet, 0, 12 + len(data), 0xA5A5, 0x5A5A, 0x0000, flag, 0x0B, len(data)
        )
        packet.extend(data)
        checksum = sum(packet[0x02:], 0xBEAF) & 0xFFFF
        packet[0x06:0x08] = checksum.to_bytes(2, "little")
        return bytes(packet)
    packet = bytearray(12)
    _SP4_HDR_STRUCT.pack_into(packet, 0, 0xA5A5, 0x5A5A, 0x0000, flag, 0x0B, len(data))
    packet.extend(data)
    checksum = sum(packet, 0xBEAF) & 0xFFFF
    packet[0x04:0x06] = checksum.to_bytes(2, "little")
    return bytes(packet)


def _parse_sp4_payload(payload: bytes, *, type_b: bool) -> dict[str, Any]:
    len_offset = 0x0A if type_b else 0x08
    json_offset = 0x0E if type_b else 0x0C
    if len(payload) < json_offset:
        raise BroadlinkProtocolError(f"SP4 payload too short: {len(payload)} bytes")
    js_len = _U32_LE.unpack_from(payload, len_offset)[0]
    if json_offset + js_len > len(payload):
        raise BroadlinkProtocolError(f"SP4 JSON length {js_len} exceeds payload {len(payload)}")
    try:
        obj = json.loads(payload[json_offset : json_offset + js_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BroadlinkProtocolError(f"invalid SP4 JSON payload: {exc}") from exc
    if not isinstance(obj, dict):
        raise BroadlinkProtocolError("SP4 JSON payload must be an object")
    if type_b:
        for attr in ("current", "volt", "power", "totalconsum", "overload"):
            val = obj.pop(attr, -1)
            if val != -1:
                obj[attr] = val / 1000.0
    return obj


def build_plug_check_power(devtype: int) -> bytes:
    """Build a ``0x006A`` power-state query payload for SP2/SP2S/SP3/SP3S/SP4/MP1."""
    kind = devtype_kind(devtype)
    if kind in ("sp4", "sp4b"):
        return _build_sp4_packet(1, {}, type_b=(kind == "sp4b"))
    if kind in ("mp1", "mp1s"):
        pkt = bytearray(16)
        pkt[0x00] = 0x0A
        pkt[0x02:0x06] = b"\xA5\xA5\x5A\x5A"
        pkt[0x06] = 0xAE
        pkt[0x07] = 0xC0
        pkt[0x08] = 0x01
        return bytes(pkt)
    pkt = bytearray(16)
    pkt[0x00] = 0x01
    return bytes(pkt)


def build_plug_set_power(
    devtype: int,
    power: bool,
    *,
    nightlight: bool = False,
    sid: int | None = None,
) -> bytes:
    """Build a ``0x006A`` power-state write payload for SP2/SP2S/SP3/SP3S/SP4/MP1."""
    kind = devtype_kind(devtype)
    if kind in ("sp4", "sp4b"):
        return _build_sp4_packet(2, {"pwr": int(bool(power))}, type_b=(kind == "sp4b"))
    if kind in ("mp1", "mp1s"):
        if sid is None:
            sid_mask = 0x0F
        elif 1 <= int(sid) <= 4:
            sid_mask = 0x01 << (int(sid) - 1)
        else:
            raise ValueError(f"MP1 socket id must be 1..4, got {sid}")
        pkt = bytearray(16)
        pkt[0x00] = 0x0D
        pkt[0x02:0x06] = b"\xA5\xA5\x5A\x5A"
        pkt[0x06] = 0xB2 + ((sid_mask << 1) if power else sid_mask)
        pkt[0x07] = 0xC0
        pkt[0x08] = 0x02
        pkt[0x0A] = 0x03
        pkt[0x0D] = sid_mask
        pkt[0x0E] = sid_mask if power else 0
        return bytes(pkt)
    pkt = bytearray(16)
    pkt[0x00] = 0x02
    if kind == "sp3":
        pkt[0x04] = (int(bool(nightlight)) << 1) | int(bool(power))
    else:
        pkt[0x04] = int(bool(power))
    return bytes(pkt)


def build_plug_get_energy(devtype: int) -> bytes | None:
    """Build a ``0x006A`` wattage query payload for SP2S / SP3S / MP1S (or None)."""
    kind = devtype_kind(devtype)
    if kind == "sp2s":
        pkt = bytearray(16)
        pkt[0x00] = 0x04
        return bytes(pkt)
    if kind == "sp3s":
        return bytes([8, 0, 254, 1, 5, 1, 0, 0, 0, 45])
    if kind == "mp1s":
        pkt = bytearray(16)
        pkt[0x00] = 0x0E
        pkt[0x02:0x06] = b"\xA5\xA5\x5A\x5A"
        pkt[0x06] = 0xB2
        pkt[0x07] = 0xC0
        pkt[0x08] = 0x01
        pkt[0x0A] = 0x04
        return bytes(pkt)
    if kind == "sp4b":
        return _build_sp4_packet(1, {}, type_b=True)
    return None


def parse_plug_power_response(devtype: int, payload: bytes) -> PlugState:
    """Parse a decrypted ``check_power`` / ``get_state`` response for a Broadlink plug."""
    kind = devtype_kind(devtype)
    if kind in ("sp4", "sp4b"):
        obj = _parse_sp4_payload(payload, type_b=(kind == "sp4b"))
        power_w = float(obj["power"]) if isinstance(obj.get("power"), (int, float)) else None
        nightlight = bool(obj["ntlight"]) if "ntlight" in obj else None
        return PlugState(
            power=bool(obj.get("pwr", False)),
            power_w=power_w,
            nightlight=nightlight,
            raw=obj,
        )
    if kind in ("mp1", "mp1s"):
        if len(payload) < 0x0F:
            raise BroadlinkProtocolError(f"MP1 payload too short: {len(payload)} bytes")
        mask = payload[0x0E]
        sockets = {
            "s1": bool(mask & 1),
            "s2": bool(mask & 2),
            "s3": bool(mask & 4),
            "s4": bool(mask & 8),
        }
        return PlugState(power=any(sockets.values()), sockets=sockets)
    if len(payload) < 5:
        raise BroadlinkProtocolError(f"SP2/SP3 payload too short: {len(payload)} bytes")
    if kind == "sp3":
        return PlugState(
            power=bool(payload[0x04] & 1),
            nightlight=bool(payload[0x04] & 2),
        )
    return PlugState(power=bool(payload[0x04] & 1))


def parse_plug_energy_response(devtype: int, payload: bytes) -> float:
    """Parse a decrypted ``get_energy`` response into instantaneous watts."""
    kind = devtype_kind(devtype)
    if kind == "sp2s":
        if len(payload) < 7:
            raise BroadlinkProtocolError(f"SP2S energy payload too short: {len(payload)} bytes")
        return int.from_bytes(payload[0x04:0x07], "little") / 1000.0
    if kind == "sp3s":
        if len(payload) < 8:
            raise BroadlinkProtocolError(f"SP3S energy payload too short: {len(payload)} bytes")
        bcd_hex = payload[0x07:0x04:-1].hex()
        try:
            return int(bcd_hex) / 100.0
        except ValueError as exc:
            raise BroadlinkProtocolError(f"invalid SP3S energy bytes {bcd_hex!r}") from exc
    if kind == "sp4b":
        obj = _parse_sp4_payload(payload, type_b=True)
        return float(obj.get("power", 0.0))
    if kind == "mp1s":
        if len(payload) < 26:
            raise BroadlinkProtocolError(f"MP1S energy payload too short: {len(payload)} bytes")
        hex_s = payload.hex()[4:-6]
        if len(hex_s) < 46:
            raise BroadlinkProtocolError("MP1S energy payload truncated")
        try:
            return sum(
                int(hex_s[i - 2 : i]) * factor
                for i, factor in zip(range(46, 40, -2), (100.0, 1.0, 0.01), strict=True)
            )
        except ValueError as exc:
            raise BroadlinkProtocolError(f"invalid MP1S energy digits: {exc}") from exc
    raise BroadlinkProtocolError(f"devtype {devtype:#06x} ({kind}) does not support get_energy")
