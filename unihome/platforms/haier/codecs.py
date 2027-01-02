"""Model-specific Haier local uSS/EPP codecs (Casarte 645 fridge, Compact-12 AC, KFR-35G/LAA81U1 AC)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
import struct
from typing import Any

from unihome.core.values import safe_bool
from .protocol import HaierProtocolError

_U16_BE = struct.Struct(">H")
_EPP_FRAME_CTRL = 0x01
_EPP_FRAME_RESP = 0x02
_EPP_FRAME_REFUSED = 0x03
_EPP_FRAME_REPORT = 0x06
_EPP_RPT_STATUS = b"\x6d\x01"
_EPP_RPT_ALARM = b"\x0f\x5a"

_COMPACT12_STATUS_CMDS = (_EPP_RPT_STATUS, b"\x6d\x5f")
_COMPACT12_GROUP_CMD = b"\x4d\x5f"
_LAA81_GROUP_CMD = b"\x60\x01"
AC_MODE_EPP_TO_NAME: dict[int, str] = {0: "auto", 1: "cool", 2: "heat", 3: "fan_only", 4: "dry"}
_COMPACT12_MODE_CODES: dict[str, int] = {v: k for k, v in AC_MODE_EPP_TO_NAME.items()}
_COMPACT12_FANS: dict[int, str] = {0: "high", 1: "medium", 2: "low", 3: "auto"}
_COMPACT12_FAN_CODES: dict[str, int] = {v: k for k, v in _COMPACT12_FANS.items()}
_CODEC_ATTR_ALIASES: dict[str, str] = {
    "onOffStatus": "power",
    "on_off_status": "power",
    "operationMode": "mode",
    "operation_mode": "mode",
    "windSpeed": "fan_speed",
    "wind_speed": "fan_speed",
    "windDirectionVertical": "vertical_swing",
    "wind_direction_vertical": "vertical_swing",
    "windDirectionHorizontal": "horizontal_swing",
    "wind_direction_horizontal": "horizontal_swing",
    "targetTemperature": "target_temp",
    "target_temperature": "target_temp",
    "humanSensingStatus": "human_sensing_status",
}
_COMPACT12_WRITABLE_ATTRS = frozenset({
    "power",
    "mode",
    "fan_speed",
    "vertical_swing",
    "horizontal_swing",
    "target_temp",
    "human_sensing_status",
})


def _is_casarte645(model: str) -> bool:
    return "BCD-645WGCTDM7Y9U1" in (model or "").strip().upper()


def _is_compact12_ac(model: str) -> bool:
    ml = (model or "").strip().lower()
    return "xab13tu1" in ml or "aaabv5007" in ml


def _is_kfr35g_laa81u1(model: str) -> bool:
    mu = (model or "").strip().upper()
    return "KFR-35G/LAA81U1" in mu or "AAC7C1000" in mu


def decode_casarte645_status(frame_type: int, cmd: bytes, data: bytes) -> dict[str, Any] | None:
    """Decode read-only 54-byte ``6D01`` EPP status for Casarte ``BCD-645WGCTDM7Y9U1`` fridge."""
    if frame_type not in (_EPP_FRAME_REPORT, _EPP_FRAME_RESP):
        return None
    if cmd != _EPP_RPT_STATUS or len(data) != 54:
        return None
    out: dict[str, Any] = {
        "refrigerator_door_status": bool(data[15] & 0x01),
        "freezer_door_status": bool(data[15] & 0x02),
        "vt_room_door_status": bool(data[15] & 0x04),
        "refrigerator2_door_status": bool(data[17] & 0x02),
        "quick_freezing_mode": bool(data[13] & 0x08),
        "intelligence_mode": bool(data[13] & 0x02),
        "human_sensing_status": bool(data[15] & 0x40),
        "human_sensing_result": "1" if (data[14] & 0x80) else "0",
        "travel_mode": bool(data[18] & 0x10),
        "ref_sterilization_module_status": bool(data[20] & 0x02),
        "dayparting_electricity_status": bool(data[24] & 0x40),
    }
    for idx, key in enumerate(("refrigerator_temperature_c", "freezer_temperature_c", "vt_room_temperature")):
        if data[idx] <= 88:
            out[key] = float(data[idx] - 38)
    if 2 <= data[6] <= 10:
        out["refrigerator_target_temp_level"] = str(data[6])
    if 6 <= data[7] <= 16:
        out["freezer_target_temp_level"] = str(data[7])
    if 11 <= data[8] <= 36:
        out["vt_room_target_temp_level"] = str(data[8])
    if data[9] in (31, 33, 35, 37):
        out["vt_room2_target_temp_level"] = str(data[9])
    return out


def decode_compact12_ac_status(frame_type: int, cmd: bytes, data: bytes) -> dict[str, Any] | None:
    """Decode 12-word (24-byte) Compact-12 AC ``6D01``/``6D5F`` status (e.g. ``KFR-35G/XAB13TU1``)."""
    if frame_type == _EPP_FRAME_REFUSED or cmd == _EPP_RPT_ALARM:
        return None
    if cmd not in _COMPACT12_STATUS_CMDS or len(data) != 24:
        return None
    words = [_U16_BE.unpack_from(data, i)[0] for i in range(0, 24, 2)]
    indoor = words[0]
    target = words[11] + 16
    if not (0 <= indoor <= 60 and 16 <= target <= 30):
        return None
    w6, w7, w8, w9, w10, w11 = words[5], words[6], words[7], words[8], words[9], words[10]
    vert = bool(w8 & 0x0001)
    horiz = bool(w8 & 0x0002)
    out: dict[str, Any] = {
        "power": bool(w9 & 0x0001),
        "target_temp": float(target),
        "current_temp": float(indoor),
        "vertical_swing": vert,
        "horizontal_swing": horiz,
        "electric_heating_status": bool(w9 & 0x0002),
        "self_cleaning_status": bool(w9 & 0x0004),
        "health_mode": bool(w9 & 0x0008),
        "humidification_status": bool(w9 & 0x0040),
        "energy_saving_status": bool(w9 & 0x0400),
        "human_sensing_status": bool(w9 & 0x1000),
        "sleep_curve_status": bool(w9 & 0x4000),
        "lock_status": bool(w9 & 0x8000),
        "fresh_air_status": bool(w10 & 0x0001),
        "rapid_mode": bool(w10 & 0x0002),
        "mute_status": bool(w10 & 0x0004),
        "screen_display_status": not bool(w10 & 0x0020),
    }
    if w6 in AC_MODE_EPP_TO_NAME:
        out["mode"] = AC_MODE_EPP_TO_NAME[w6]
    if w7 in _COMPACT12_FANS:
        out["fan_speed"] = _COMPACT12_FANS[w7]
    target_hum = (w11 >> 8) & 0xFF
    if 0 <= target_hum <= 100:
        out["target_humidity"] = float(target_hum)
    return out


def _set_u16_bits(buf: bytearray, word_1b: int, bit: int, width: int, value: int) -> None:
    off = (word_1b - 1) * 2
    cur = _U16_BE.unpack_from(buf, off)[0]
    mask = ((1 << width) - 1) << bit
    _U16_BE.pack_into(buf, off, (cur & ~mask) | ((value << bit) & mask))


def encode_compact12_ac_group_payload(
    updates: Mapping[str, Any],
    baseline_24b: bytes,
) -> bytes:
    """Apply *updates* onto a 24-byte Compact-12 baseline and return the updated 24-byte ``4D5F`` payload."""
    if len(baseline_24b) != 24:
        raise HaierProtocolError("compact-12 group write requires a 24-byte status baseline")
    words = bytearray(baseline_24b)
    for raw_k, v in updates.items():
        k = _CODEC_ATTR_ALIASES.get(raw_k, raw_k)
        if k == "power":
            b = safe_bool(v)
            _set_u16_bits(words, 9, 0, 1, 1 if (b if b is not None else bool(v)) else 0)
        elif k == "mode":
            code = _COMPACT12_MODE_CODES.get(str(v).strip().lower())
            if code is None:
                raise HaierProtocolError(f"unsupported compact-12 mode: {v!r}")
            _set_u16_bits(words, 6, 0, 16, code)
        elif k == "fan_speed":
            code = _COMPACT12_FAN_CODES.get(str(v).strip().lower())
            if code is None:
                raise HaierProtocolError(f"unsupported compact-12 fan_speed: {v!r}")
            _set_u16_bits(words, 7, 0, 16, code)
        elif k == "vertical_swing":
            b = safe_bool(v)
            _set_u16_bits(words, 8, 0, 1, 1 if (b if b is not None else str(v) == "8") else 0)
        elif k == "horizontal_swing":
            b = safe_bool(v)
            _set_u16_bits(words, 8, 1, 1, 1 if (b if b is not None else str(v) == "7") else 0)
        elif k == "target_temp":
            if isinstance(v, bool):
                raise HaierProtocolError(f"invalid target_temp: {v!r}")
            tf = float(v)
            if not math.isfinite(tf) or not (16 <= round(tf) <= 30):
                raise HaierProtocolError(f"compact-12 target_temp out of range (16..30): {v!r}")
            _set_u16_bits(words, 12, 0, 16, int(round(tf)) - 16)
        elif k == "human_sensing_status":
            b = safe_bool(v)
            _set_u16_bits(words, 9, 12, 1, 1 if (b if b is not None else str(v) == "3") else 0)
        else:
            raise HaierProtocolError(f"unsupported compact-12 writable attr: {raw_k}")
    return bytes(words)


@dataclass(frozen=True, slots=True)
class _BitField:
    key: str
    word_1b: int
    bit: int
    width: int
    kind: str
    scale: float = 1.0
    offset: float = 0.0
    val_map: Mapping[int, Any] | None = None
    dac_word_1b: int | None = None


_LAA81_WIND_MAP: dict[int, str] = {
    2: "high",
    4: "medium",
    6: "low",
    0: "auto",
}
_LAA81_MODE_MAP: dict[int, str] = {
    0: "auto",
    1: "cool",
    2: "dry",
    4: "heat",
    6: "fan_only",
}
_LAA81_FIELDS: tuple[_BitField, ...] = (
    _BitField("target_temp", 20, 8, 8, "linear", 0.5, 0.0, dac_word_1b=1),
    _BitField("mode", 21, 13, 3, "enum", val_map=_LAA81_MODE_MAP, dac_word_1b=2),
    _BitField("wind_speed_l", 21, 8, 3, "enum", val_map=_LAA81_WIND_MAP, dac_word_1b=2),
    _BitField("self_cleaning_56_status", 22, 15, 1, "bool", dac_word_1b=3),
    _BitField("screen_display_status", 22, 9, 1, "bool", dac_word_1b=3),
    _BitField("lock_status", 22, 6, 1, "bool", dac_word_1b=3),
    _BitField("silent_sleep_status", 22, 5, 1, "bool", dac_word_1b=3),
    _BitField("mute_status", 22, 4, 1, "bool", dac_word_1b=3),
    _BitField("rapid_mode", 22, 3, 1, "bool", dac_word_1b=3),
    _BitField("electric_heating_status", 22, 2, 1, "bool", dac_word_1b=3),
    _BitField("health_mode", 22, 1, 1, "bool", dac_word_1b=3),
    _BitField("power", 22, 0, 1, "bool", dac_word_1b=3),
    _BitField("target_humidity", 23, 8, 8, "linear", 1.0, 30.0, dac_word_1b=4),
    _BitField("energy_saving_status", 24, 6, 1, "bool", dac_word_1b=5),
    _BitField("light_status", 24, 5, 1, "bool", dac_word_1b=5),
    _BitField("fresh_air_status", 24, 0, 1, "bool", dac_word_1b=5),
    _BitField("fan_speed", 26, 8, 3, "enum", val_map=_LAA81_WIND_MAP, dac_word_1b=7),
    _BitField("current_temp", 33, 8, 8, "linear", 0.5, 0.0),
    _BitField("indoor_humidity", 33, 0, 8, "linear", 1.0, 0.0),
    _BitField("outdoor_temperature", 34, 8, 8, "linear", 1.0, -64.0),
)
_LAA81_DAC_OFFSET = 38
_LAA81_DAC_LEN = 26


def decode_kfr35g_laa81u1_status(frame_type: int, cmd: bytes, data: bytes) -> dict[str, Any] | None:
    """Decode >=68-byte ``6D01`` EPP status for Haier ``KFR-35G/LAA81U1`` (``AAC7C1000``)."""
    if frame_type not in (_EPP_FRAME_REPORT, _EPP_FRAME_RESP) or cmd != _EPP_RPT_STATUS:
        return None
    nwords = len(data) // 2
    if nwords < 34:
        return None
    out: dict[str, Any] = {}
    for spec in _LAA81_FIELDS:
        if spec.word_1b > nwords:
            continue
        wval = _U16_BE.unpack_from(data, (spec.word_1b - 1) * 2)[0]
        raw = (wval >> spec.bit) & ((1 << spec.width) - 1)
        if spec.kind == "bool":
            out[spec.key] = bool(raw)
        elif spec.kind == "enum":
            if spec.val_map is not None:
                if raw in spec.val_map:
                    out[spec.key] = spec.val_map[raw]
            else:
                out[spec.key] = raw
        elif spec.kind == "linear":
            out[spec.key] = round(raw * spec.scale + spec.offset, 2)
    return out


def encode_kfr35g_laa81u1_group_payload(
    updates: Mapping[str, Any],
    status_data: bytes,
) -> bytes:
    """Patch writable fields into the 26-byte ``6001`` DAC slice of ``KFR-35G/LAA81U1``."""
    if len(status_data) < _LAA81_DAC_OFFSET + _LAA81_DAC_LEN:
        raise HaierProtocolError("KFR-35G/LAA81U1 group write requires full 6D01 status baseline")
    dac = bytearray(status_data[_LAA81_DAC_OFFSET : _LAA81_DAC_OFFSET + _LAA81_DAC_LEN])
    by_key = {f.key: f for f in _LAA81_FIELDS if f.dac_word_1b is not None}
    for raw_k, v in updates.items():
        k = _CODEC_ATTR_ALIASES.get(raw_k, raw_k)
        spec = by_key.get(k)
        if spec is None or spec.dac_word_1b is None:
            raise HaierProtocolError(f"unsupported KFR-35G/LAA81U1 writable attr: {raw_k}")
        if spec.kind == "bool":
            b = safe_bool(v)
            raw = 1 if (b if b is not None else bool(v)) else 0
        elif spec.kind == "enum" and spec.val_map is not None:
            rev = {str(mv): mk for mk, mv in spec.val_map.items()}
            sv = str(v).strip().lower()
            if sv not in rev:
                raise HaierProtocolError(f"unsupported value for {raw_k}: {v!r}")
            raw = rev[sv]
        else:
            raw = int(round((float(v) - spec.offset) / spec.scale))
        _set_u16_bits(dac, spec.dac_word_1b, spec.bit, spec.width, raw)
    return bytes(dac)


_LAA81_WRITABLE_ATTRS = frozenset(f.key for f in _LAA81_FIELDS if f.dac_word_1b is not None)


def supports_model_epp_write(model: str, attr: str) -> bool:
    """Return ``True`` when *model* has a local EPP group-write codec for *attr*."""
    canon = _CODEC_ATTR_ALIASES.get(attr, attr)
    if _is_compact12_ac(model):
        return canon in _COMPACT12_WRITABLE_ATTRS
    if _is_kfr35g_laa81u1(model):
        return canon in _LAA81_WRITABLE_ATTRS
    return False


def encode_model_epp_command(
    model: str,
    updates: Mapping[str, Any],
    baseline: bytes,
) -> tuple[bytes, bytes] | None:
    """Encode a model-specific local EPP group write into ``(cmd, payload)``, or ``None``."""
    if _is_compact12_ac(model):
        return _COMPACT12_GROUP_CMD, encode_compact12_ac_group_payload(updates, baseline)
    if _is_kfr35g_laa81u1(model):
        return _LAA81_GROUP_CMD, encode_kfr35g_laa81u1_group_payload(updates, baseline)
    return None


def decode_model_epp_status(
    model: str,
    frame_type: int,
    cmd: bytes,
    data: bytes,
) -> dict[str, Any] | None:
    """Dispatch model-specific local EPP status decoding when *model* matches a known codec."""
    if _is_casarte645(model):
        return decode_casarte645_status(frame_type, cmd, data)
    if _is_compact12_ac(model):
        return decode_compact12_ac_status(frame_type, cmd, data)
    if _is_kfr35g_laa81u1(model):
        return decode_kfr35g_laa81u1_status(frame_type, cmd, data)
    return None
