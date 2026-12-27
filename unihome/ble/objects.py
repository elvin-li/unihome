"""MiBeacon object id (eid) decoding and the UniHome virtual BLE spec.

BLE advertisements carry no MIoT spec, so decoded readings are mapped onto a
small fixed virtual spec (``VIRTUAL_PROPS`` / ``VIRTUAL_EVENTS``). The mapping
is stable and documented here so the HA lane and the router can rely on it.

Properties (service id, property id)::

    2 environment : 1 temperature C, 2 humidity %, 3 illuminance lx,
                    4 soil_moisture %, 5 conductivity uS/cm, 6 formaldehyde mg/m3,
                    7 body_temperature C, 8 co2 ppm, 9 pressure hPa,
                    10 pm25 ug/m3, 11 pm10 ug/m3
    3 battery     : 1 battery %, 2 voltage V
    4 state       : 1 door_open, 2 motion, 3 moisture_leak, 4 smoke, 5 gas,
                    6 bright, 7 locked, 8 switch, 9 armed, 11 sleep,
                    12 occupancy_close_range, 13 door_left_open,
                    14 tamper, 15 door_stuck, 16 knock
    5 misc        : 1 no_motion_seconds, 2 consumable %, 3 light_raw, 4 rssi,
                    5 occupancy_zones_mask, 6 occupancy_distance_m,
                    7 lock_action, 8 lock_method, 9 lock_key_id,
                    10 no_one_minutes, 11 has_someone_minutes,
                    12 occupancy_close_range_mask

Events (service id, event id; args are ``{"piid": n, "value": v}``)::

    6 button      : 1 press   piid 1 button index, 2 value, 3 press type
    7 lock        : 1 action  piid 1 action, 2 method, 3 key id, 4 device time
    7 lock        : 2 fingerprint  piid 1 key id, 2 result
    4 state       : 10 door_alert  piid 1 kind (knock / pry / stuck)
    6 button      : 2 action  piid 1 action name from the per-model catalog
                    (``unihome.ble.catalog``), e.g. ``button_1_double``, ``left``, ``lock``
"""
from __future__ import annotations



import math
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from unihome.core.codes import LOCK_ACTIONS
PROPS: dict[str, tuple[int, int]] = {
    "temperature": (2, 1),
    "humidity": (2, 2),
    "illuminance": (2, 3),
    "soil_moisture": (2, 4),
    "conductivity": (2, 5),
    "formaldehyde": (2, 6),
    "body_temperature": (2, 7),
    "co2": (2, 8),
    "pressure": (2, 9),
    "pm25": (2, 10),
    "pm10": (2, 11),
    "battery": (3, 1),
    "voltage": (3, 2),
    "battery_low": (3, 3),
    "door_open": (4, 1),
    "motion": (4, 2),
    "moisture_leak": (4, 3),
    "smoke": (4, 4),
    "gas": (4, 5),
    "bright": (4, 6),
    "locked": (4, 7),
    "switch": (4, 8),
    "armed": (4, 9),
    "sleep": (4, 11),
    "occupancy_close_range": (4, 12),
    "door_left_open": (4, 13),
    "tamper": (4, 14),
    "door_stuck": (4, 15),
    "knock": (4, 16),
    "no_motion_seconds": (5, 1),
    "consumable": (5, 2),
    "light_raw": (5, 3),
    "rssi": (5, 4),
    "occupancy_zones_mask": (5, 5),
    "occupancy_distance_m": (5, 6),
    "lock_action": (5, 7),
    "lock_method": (5, 8),
    "lock_key_id": (5, 9),
    "no_one_minutes": (5, 10),
    "has_someone_minutes": (5, 11),
    "occupancy_close_range_mask": (5, 12),
    "lock_position": (5, 13),
    "lock_error": (5, 14),
}
EVENTS: dict[str, tuple[int, int]] = {
    "button": (6, 1),
    "lock": (7, 1),
    "fingerprint": (7, 2),
    "door_alert": (4, 10),
    "action": (6, 2),
}
BUTTON_PRESS = {0: "single", 1: "double", 2: "long", 3: "triple", 4: "rotate", 5: "hold"}
LOCK_METHODS = {
    0: "bluetooth", 1: "password", 2: "biometrics", 3: "key", 4: "turntable",
    5: "nfc", 6: "one_time_password", 7: "two_step", 8: "coercion",
    9: "manual", 10: "automatic", 15: "abnormal",
}
FINGERPRINT_RESULTS = {
    0: "match_successful", 1: "match_failed", 2: "timeout", 3: "low_quality",
    4: "insufficient_area", 5: "skin_too_dry", 6: "skin_too_wet",
}
DOOR_ALERTS = {3: "knock", 4: "pry", 5: "stuck"}
_MIOT_TS_MIN = 1_500_000_000
_MIOT_TS_MAX = 2_500_000_000
_MIOT_LOCK_POSITIONS = {1: "indoor", 2: "outdoor", 3: "unknown"}
_MIOT_LOCK_STD_ACTIONS = {
    1: "lock", 2: "unlock", 3: "lock_outside", 4: "lock_inside",
    5: "release_lock_inside", 6: "child_lock_on", 7: "child_lock_off",
    8: "away_mode_on", 9: "away_mode_off", 10: "add_key",
    11: "delete_key", 12: "add_key", 13: "delete_key", 14: "cancel_share",
}
_MIOT_LOCK_V2_ACTIONS = {
    1: "lock", 2: "unlock", 3: "lock_inside", 4: "release_lock_inside",
    5: "child_lock_on", 6: "child_lock_off", 7: "away_mode_on",
    8: "away_mode_off", 9: "close_door", 10: "child_and_inside_lock_on",
    11: "child_and_inside_lock_off",
}
_MIOT_LOCK_4CS_ACTIONS = {2: "unlock", 7: "away_mode_on", 8: "away_mode_off"}
_MIOT_LOCK_STD_METHODS = {
    1: "mobile", 2: "fingerprint", 3: "password", 4: "nfc", 5: "face",
    6: "finger_vein", 7: "palm_print", 8: "key", 9: "one_time_password",
    10: "periodic_password", 11: "homekit", 12: "coerce",
    13: "two_step_verification", 14: "turntable", 15: "manual", 16: "auto", 20: "member",
}
_MIOT_LOCK_V2_METHODS = {
    1: "mobile", 2: "fingerprint", 3: "password", 4: "nfc", 5: "key",
    6: "one_time_password", 7: "periodic_password", 8: "coerce",
    9: "button_unlock_inside", 11: "face", 12: "palm_print", 13: "remote",
}
_MIOT_LOCK_4CS_METHODS = {
    1: "mobile", 2: "fingerprint", 3: "password", 4: "nfc",
    7: "one_time_password", 8: "periodic_password", 9: "coerce",
    11: "manual", 15: "remote", 16: "wechat", 18: "temp_passcode",
}
_MIOT_LOCK_STD_ERRORS = {
    1: "frequent_unlock_failed", 2: "frequent_password_failed", 3: "frequent_fingerprint_failed",
    4: "frequent_nfc_failed", 5: "frequent_face_failed", 6: "frequent_palmprint_failed",
    7: "frequent_finger_vein_failed", 8: "frequent_key_failed", 9: "lock_damaged",
    10: "lock_failed", 11: "unlock_inside_after_away", 12: "lock_reset",
    13: "keyhole_foreign_object", 14: "key_not_removed", 15: "fingerprint_sensor_error",
    16: "mechanical_failure", 17: "lock_sensor_failure", 18: "battery_overheat",
    19: "battery_low", 20: "battery_depleted", 21: "camera_battery_low",
    22: "camera_battery_depleted", 23: "door_left_open", 24: "door_ajar", 25: "door_forced_open",
    26: "small_battery_depleted", 27: "small_battery_depleted_large_low",
    28: "large_battery_depleted", 29: "large_battery_depleted_small_low",
    30: "large_battery_removed", 31: "large_battery_installed",
    32: "small_battery_removed", 33: "small_battery_installed",
    34: "battery_low_cat_eye_suspended", 35: "ultrasonic_sensitivity_decreased",
}
_MIOT_LOCK_V2_ERRORS = {
    1: "frequent_unlock_failed", 2: "lock_damaged", 3: "lock_reset",
    4: "battery_low", 5: "battery_depleted", 6: "unlock_inside_after_away",
    7: "door_ajar", 9: "door_left_open", 10: "door_closed_after_ajar",
    11: "door_not_closed", 12: "unlock_exception", 13: "battery_overheat",
    14: "camera_battery_low", 15: "camera_battery_depleted", 16: "lithium_battery_overheat",
    19: "lithium_battery_removed", 20: "aa_battery_removed",
    21: "lithium_battery_installed", 22: "aa_battery_installed", 23: "lithium_battery_temp_normal",
}
_MIOT_LOCK_OMS_ERRORS = {
    **_MIOT_LOCK_STD_ERRORS,
    23: "door_ajar", 24: "door_left_open", 25: "unlock_inside_after_away",
}
_ES5B_CUSTOM_EVENTS = {
    0: "device_reset", 1: "off_light_leave", 2: "off_light_leave_exit",
    3: "off_light_sleep", 4: "off_light_sleep_exit", 5: "radar_noise_minor",
    6: "radar_noise_critical", 7: "radar_noise_normal", 8: "radar_noise_error",
}
@dataclass(frozen=True, slots=True)
class Reading:
    """One decoded value. ``kind`` is ``"prop"`` or ``"event"``."""

    key: str                    # PROPS / EVENTS key
    value: Any                  # prop value, or event args dict
    kind: str = "prop"

    @property
    def spec_id(self) -> tuple[int, int]:
        return (PROPS if self.kind == "prop" else EVENTS)[self.key]
_I16_LE = struct.Struct("<h")
_U16_LE = struct.Struct("<H")
_TH_LE = struct.Struct("<hH")
_U32_LE = struct.Struct("<I")
_F32_LE = struct.Struct("<f")
_LOCK_STRUCT = struct.Struct("<BII")
_EVENT_ARG_ORDER: dict[str, tuple[str, ...]] = {
    "button": ("button", "value", "press"),
    "lock": ("action", "method", "key_id", "device_time"),
    "fingerprint": ("key_id", "result"),
    "door_alert": ("kind",),
    "action": ("action",),
}
def _key_id_from_int(v: int) -> str:
    if v == 0:
        return "administrator"
    if v == 0xFFFFFFFF:
        return "unknown"
    if v == 0xDEADBEEF:
        return "invalid"
    return str(v)
_BOOL_KEYS: dict[int, str] = {
    0x1012: "switch",
    0x1014: "moisture_leak",
    0x4A12: "moisture_leak",
    0x4806: "moisture_leak",
    0x487B: "moisture_leak",
    0x1015: "smoke",
    0x1016: "gas",
    0x1018: "bright",
    0x483C: "motion",
    0x5413: "occupancy_close_range",
    0x4A01: "motion",
}
# Prebuilt immutable Reading singletons for binary properties (Reading is frozen=True, slots=True).
_BOOL_READINGS: dict[str, tuple[Reading, Reading]] = {
    k: (Reading(k, False, "prop"), Reading(k, True, "prop"))
    for k in (
        "battery_low", "switch", "moisture_leak", "smoke", "gas", "bright", "motion",
        "occupancy_close_range", "door_open", "door_left_open", "door_stuck",
        "tamper", "knock", "locked", "armed",
    )
}
_BOOL_READINGS_BY_EID: dict[int, tuple[Reading, Reading]] = {
    eid: _BOOL_READINGS[key] for eid, key in _BOOL_KEYS.items()
}
_R_BAT_LOW_F, _R_BAT_LOW_T = _BOOL_READINGS["battery_low"]
_R_SWITCH_F, _R_SWITCH_T = _BOOL_READINGS["switch"]
_R_MOTION_F, _R_MOTION_T = _BOOL_READINGS["motion"]
_R_DOOR_OPEN_F, _R_DOOR_OPEN_T = _BOOL_READINGS["door_open"]
_R_DOOR_LEFT_F, _R_DOOR_LEFT_T = _BOOL_READINGS["door_left_open"]
_R_DOOR_STUCK_F, _R_DOOR_STUCK_T = _BOOL_READINGS["door_stuck"]
_R_TAMPER_F, _R_TAMPER_T = _BOOL_READINGS["tamper"]
_R_KNOCK_F, _R_KNOCK_T = _BOOL_READINGS["knock"]
_R_LOCKED_F, _R_LOCKED_T = _BOOL_READINGS["locked"]
_R_ARMED_F, _R_ARMED_T = _BOOL_READINGS["armed"]
_FLOAT_SPECS: dict[int, tuple[str, float, float]] = {
    0x4801: ("temperature", -60.0, 125.0),
    0x4C01: ("temperature", -60.0, 125.0),
    0x4808: ("humidity", 0.0, 100.0),
    0x4C08: ("humidity", 0.0, 100.0),
    0x4805: ("illuminance", 0.0, 200000.0),
    0x4807: ("illuminance", 0.0, 200000.0),
    0x5C01: ("temperature", -60.0, 125.0),
}
_BTN_PRESS_NIBBLE: dict[int, str] = {0xC: "single", 0xD: "double", 0xE: "long"}
def _dec_temp_x10(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("temperature", round(_I16_LE.unpack_from(d, 0)[0] / 10.0, 1), "prop")] if n == 2 else []
def _dec_humi_x10(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("humidity", round(_U16_LE.unpack_from(d, 0)[0] / 10.0, 1), "prop")] if n == 2 else []
def _dec_temp_humi(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 4:
        return []
    t, h = _TH_LE.unpack_from(d, 0)
    return [
        Reading("temperature", round(t / 10.0, 1), "prop"),
        Reading("humidity", round(h / 10.0, 1), "prop"),
    ]
def _dec_float_range(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 4:
        return []
    v = _F32_LE.unpack_from(d, 0)[0]
    if not math.isfinite(v):
        return []
    v = round(v, 1)
    key, lo, hi = _FLOAT_SPECS[eid]
    return [Reading(key, v, "prop")] if lo <= v <= hi else []
def _dec_humi_flex(eid: int, d: bytes, n: int) -> list[Reading]:
    if n not in (1, 4):
        return []
    v = float(d[0]) if n == 1 else _F32_LE.unpack_from(d, 0)[0]
    if not math.isfinite(v):
        return []
    if n == 4:
        v = round(v, 1)
    return [Reading("humidity", v, "prop")] if 0.0 <= v <= 100.0 else []
def _dec_switch_temp(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 2:
        return []
    return [
        _R_SWITCH_T if d[0] else _R_SWITCH_F,
        Reading("temperature", float(d[1]), "prop"),
    ]
def _dec_lux_24(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("illuminance", d[0] | (d[1] << 8) | (d[2] << 16), "prop")] if n == 3 else []
def _dec_soil(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("soil_moisture", d[0], "prop")] if n == 1 else []
def _dec_conductivity(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("conductivity", _U16_LE.unpack_from(d, 0)[0], "prop")] if n == 2 else []
def _dec_battery(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("battery", min(100, d[0]), "prop")] if n >= 1 else []
def _dec_body_temp(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("body_temperature", round(_I16_LE.unpack_from(d, 0)[0] / 100.0, 2), "prop")] if n == 2 else []
def _dec_formaldehyde(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("formaldehyde", round(_U16_LE.unpack_from(d, 0)[0] / 100.0, 2), "prop")] if n == 2 else []
def _dec_consumable(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("consumable", min(100, d[0]), "prop")] if n >= 1 else []
def _dec_bool(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_BOOL_READINGS_BY_EID[eid][1 if d[0] else 0]] if n >= 1 else []
def _dec_no_motion_u32(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 4:
        return []
    idle = _U32_LE.unpack_from(d, 0)[0]
    if idle > 0:
        return [Reading("no_motion_seconds", idle, "prop"), _R_MOTION_F]
    return [Reading("no_motion_seconds", idle, "prop")]
def _dec_door_1019(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    code = d[0]
    if code == 0:
        return [_R_DOOR_OPEN_T]
    if code == 1:
        return [_R_DOOR_OPEN_F, _R_DOOR_LEFT_F]
    if code == 2:
        return [_R_DOOR_OPEN_T, _R_DOOR_LEFT_T]
    return []
def _dec_door_4804(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    code = d[0]
    if code == 1:
        return [_R_DOOR_OPEN_T]
    if code == 2:
        return [_R_DOOR_OPEN_F, _R_DOOR_LEFT_F, _R_TAMPER_F]
    return []
def _dec_door_480c(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    if d[0] == 0:
        return [_R_DOOR_OPEN_T]
    if d[0] == 1:
        return [_R_DOOR_OPEN_F]
    return []
def _dec_door_4a0f(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_DOOR_OPEN_T, _R_TAMPER_T] if n >= 1 and d[0] == 1 else []
def _dec_door_4a1a(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_DOOR_OPEN_T, _R_DOOR_LEFT_T] if n >= 1 and d[0] == 1 else []
def _dec_radar_484e(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    mask = d[0]
    out = [_R_MOTION_T if mask > 0 else _R_MOTION_F, Reading("occupancy_zones_mask", mask, "prop")]
    if mask > 0:
        low_bit = (mask & -mask).bit_length() - 1
        dist_m = round((low_bit + 1) * 0.75, 2)
        if math.isfinite(dist_m) and 0.0 < dist_m <= 10.0:
            out.append(Reading("occupancy_distance_m", dist_m, "prop"))
    return out
def _dec_motion_off(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_MOTION_F]
def _unpack_uint_le_strict(d: bytes, n: int) -> int | None:
    if n == 4:
        return _U32_LE.unpack_from(d, 0)[0]
    if n == 2:
        return _U16_LE.unpack_from(d, 0)[0]
    if n == 1:
        return d[0]
    return None
def _dec_bounded_minutes(
    d: bytes,
    n: int,
    key: str,
    active_reading: Reading,
    *,
    scale: int = 1,
    zero_reading: Reading | None = None,
) -> list[Reading]:
    mins = _unpack_uint_le_strict(d, n)
    if mins is None or mins > 100_000:
        return []
    base = Reading(key, mins * scale, "prop")
    if mins > 0:
        return [base, active_reading]
    return [base, zero_reading] if zero_reading is not None else [base]
def _dec_no_one_min(eid: int, d: bytes, n: int) -> list[Reading]:
    return _dec_bounded_minutes(d, n, "no_one_minutes", _R_MOTION_F)
def _dec_has_someone_min(eid: int, d: bytes, n: int) -> list[Reading]:
    return _dec_bounded_minutes(d, n, "has_someone_minutes", _R_MOTION_T)
def _dec_no_motion_minutes(eid: int, d: bytes, n: int) -> list[Reading]:
    """Decode `0x4835` (2.p.1053 custom-no-motion-time in minutes, Linptech HS1BB2)."""
    return _dec_bounded_minutes(d, n, "no_motion_seconds", _R_MOTION_F, scale=60, zero_reading=_R_MOTION_T)
def _dec_occ_close_5412(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    mask = d[0]
    return [
        _BOOL_READINGS["occupancy_close_range"][1 if mask else 0],
        Reading("occupancy_close_range_mask", mask, "prop"),
    ]
def _dec_co2(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 2:
        return []
    co2 = _U16_LE.unpack_from(d, 0)[0]
    return [Reading("co2", co2, "prop")] if 200 <= co2 <= 10000 else []
def _dec_door_100f(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 1:
        return []
    if d[0] == 0:
        return [_R_DOOR_OPEN_T]
    if d[0] == 1:
        return [_R_DOOR_OPEN_F]
    return []
def _dec_motion_on(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_MOTION_T]
def _dec_motion_light(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 3:
        return []
    return [
        _R_MOTION_T,
        Reading("light_raw", d[0] | (d[1] << 8) | (d[2] << 16), "prop"),
    ]
def _dec_motion_lux_4a08(eid: int, d: bytes, n: int) -> list[Reading]:
    out = [_R_MOTION_T]
    if n == 4:
        v = _F32_LE.unpack_from(d, 0)[0]
        if math.isfinite(v):
            v = round(v, 1)
            if 0.0 <= v <= 200000.0:
                out.append(Reading("illuminance", v, "prop"))
    elif n in (2, 3):
        v_i = int.from_bytes(d, "little")
        if 0 <= v_i <= 200000:
            out.append(Reading("illuminance", v_i, "prop"))
    return out
def _dec_no_motion_4818(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 2:
        return []
    idle = _U16_LE.unpack_from(d, 0)[0] if n < 4 else _U32_LE.unpack_from(d, 0)[0]
    return [Reading("no_motion_seconds", idle, "prop"), _R_MOTION_T if idle == 0 else _R_MOTION_F]
def _dec_motion_4e16(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_MOTION_T] if n == 0 or d[0] != 0 else []
def _dec_motion_4e17(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_MOTION_F] if n == 0 or d[0] != 0 else []
def _dec_door_0007(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 1:
        return []
    code = d[0]
    if code == 0:
        return [_R_DOOR_OPEN_T, _R_KNOCK_F, _R_DOOR_STUCK_F]
    if code == 1:
        return [_R_DOOR_OPEN_F, _R_DOOR_LEFT_F, _R_DOOR_STUCK_F]
    if code == 2:
        return [_R_DOOR_OPEN_T, _R_DOOR_LEFT_T]
    if code == 3:
        return [
            _R_DOOR_OPEN_F,
            _R_KNOCK_T,
            Reading("door_alert", {"kind": DOOR_ALERTS[3]}, "event"),
        ]
    if code == 4:
        return [
            _R_DOOR_OPEN_T,
            _R_TAMPER_T,
            Reading("door_alert", {"kind": DOOR_ALERTS[4]}, "event"),
        ]
    if code == 5:
        return [
            _R_DOOR_OPEN_F,
            _R_DOOR_STUCK_T,
            Reading("door_alert", {"kind": DOOR_ALERTS[5]}, "event"),
        ]
    return []
def _dec_armed(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_ARMED_F if (d[0] & 1) else _R_ARMED_T] if n >= 1 else []
def _dec_locked(eid: int, d: bytes, n: int) -> list[Reading]:
    return [_R_LOCKED_T if (d[0] & 0x01) else _R_LOCKED_F] if n == 1 else []
def _dec_lock(eid: int, d: bytes, n: int) -> list[Reading]:
    if n < 9:
        return []
    b0, key_int, dev_time = _LOCK_STRUCT.unpack_from(d, 0)
    action, method = b0 & 0x0F, b0 >> 4
    act_name = LOCK_ACTIONS.get(action)
    if act_name is None:
        return []
    method_name = LOCK_METHODS.get(method, f"method_{method}")
    out = [
        Reading(
            "lock",
            {
                "action": act_name,
                "method": method_name,
                "key_id": _key_id_from_int(key_int),
                "device_time": dev_time,
            },
            "event",
        )
    ]
    if action in (0, 4):
        out.append(_R_LOCKED_F)
    elif action in (1, 2, 5, 6, 7, 8):
        out.append(_R_LOCKED_T)
    return out
def _dec_fingerprint(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 5:
        return []
    res = FINGERPRINT_RESULTS.get(d[4])
    if res is None:
        return []
    return [Reading("fingerprint", {"key_id": _key_id_from_int(_U32_LE.unpack_from(d, 0)[0]), "result": res}, "event")]
def _dec_button_1001(eid: int, d: bytes, n: int) -> list[Reading]:
    if n != 3:
        return []
    return [
        Reading(
            "button",
            {"button": d[0], "value": d[1], "press": BUTTON_PRESS.get(d[2], f"type_{d[2]}")},
            "event",
        )
    ]
def _dec_button_pair(eid: int, d: bytes, n: int) -> list[Reading]:
    return [
        Reading(
            "button",
            {"button": d[0] if n else 0, "value": 0, "press": "single" if eid == 0x4E01 else "double"},
            "event",
        )
    ]
def _dec_action(eid: int, d: bytes, n: int) -> list[Reading]:
    return [Reading("action", {"action": "start" if d[0] == 0 else "finish"}, "event")] if n >= 2 else []
def _dec_button_nibble(eid: int, d: bytes, n: int) -> list[Reading]:
    return [
        Reading(
            "button",
            {"button": d[0] if n else 0, "value": 0, "press": _BTN_PRESS_NIBBLE[eid & 0xF]},
            "event",
        )
    ]
def _dec_battery_low(eid: int, d: bytes, n: int) -> list[Reading]:
    del eid, d, n
    return [_R_BAT_LOW_T]
def _dec_device_reset(eid: int, d: bytes, n: int) -> list[Reading]:
    del eid, d, n
    return [Reading("action", {"action": "device_reset"}, "event")]
def _dec_es5b_custom_event(eid: int, d: bytes, n: int) -> list[Reading]:
    if n == 4:
        return _dec_custom_u32_event(eid, d, n)
    if n < 1:
        return []
    code = d[0]
    return [Reading("action", {"action": _ES5B_CUSTOM_EVENTS.get(code, f"custom_event_{code}")}, "event")]


def _dec_miot_doorbell(eid: int, d: bytes, n: int) -> list[Reading]:
    del eid, d, n
    return [Reading("action", {"action": "doorbell"}, "event")]


def _is_xiaomi_v2_lock_model(model: str | int | None) -> bool:
    m = str(model or "").strip().lower()
    return m.startswith("xiaomi.lock.") and not m.startswith("xiaomi.lock.4cs")


def _is_loock_lock_model(model: str | int | None) -> bool:
    return str(model or "").strip().lower().startswith("loock.lock.")


def _emit_miot_lock_readings(
    action: int,
    method: int,
    position: int,
    op_id: int,
    ts: int,
    *,
    schema: str,
) -> list[Reading]:
    pos_name = _MIOT_LOCK_POSITIONS.get(position)
    if schema == "v2":
        act_tbl, method_tbl = _MIOT_LOCK_V2_ACTIONS, _MIOT_LOCK_V2_METHODS
        lock_actions, away_pair = (1, 3), (7, 8)
    elif schema == "4cs":
        act_tbl, method_tbl = _MIOT_LOCK_4CS_ACTIONS, _MIOT_LOCK_4CS_METHODS
        lock_actions, away_pair = (1, 3, 4), (7, 8)
    else:
        act_tbl, method_tbl = _MIOT_LOCK_STD_ACTIONS, _MIOT_LOCK_STD_METHODS
        lock_actions, away_pair = (1, 3, 4), (8, 9)

    act_name = act_tbl.get(action)
    if action == 2:
        if pos_name == "outdoor":
            act_name = "unlock_outside"
        elif pos_name == "indoor":
            act_name = "unlock_inside"
    method_name = method_tbl.get(method)

    ev_args: dict[str, Any] = {
        "action": act_name if act_name is not None else str(action),
        "method": method_name if method_name is not None else f"method_{method}",
        "key_id": _key_id_from_int(op_id),
        "device_time": ts,
    }
    if pos_name is not None:
        ev_args["position"] = pos_name
    out: list[Reading] = [Reading("lock", ev_args, "event")]
    if pos_name is not None:
        out.append(Reading("lock_position", pos_name, "prop"))
    if action == 2:
        out.append(_R_LOCKED_F)
    elif action in lock_actions:
        out.append(_R_LOCKED_T)
    if action == away_pair[0]:
        out.append(_R_ARMED_T)
    elif action == away_pair[1]:
        out.append(_R_ARMED_F)
    return out


def _dec_miot_lock_event(eid: int, d: bytes, n: int, *, model: str | int | None = "") -> list[Reading]:
    del eid
    if n < 9:
        return []
    m_low = str(model or "").strip().lower()
    schema_b = "4cs" if m_low.startswith("xiaomi.lock.4cs") else "std"
    act_b = _MIOT_LOCK_4CS_ACTIONS if schema_b == "4cs" else _MIOT_LOCK_STD_ACTIONS
    method_b = _MIOT_LOCK_4CS_METHODS if schema_b == "4cs" else _MIOT_LOCK_STD_METHODS

    cand_a = (_U32_LE.unpack_from(d, 2)[0], d[6], d[7], d[8], _U16_LE.unpack_from(d, 0)[0], "std", _MIOT_LOCK_STD_ACTIONS, _MIOT_LOCK_STD_METHODS)
    cand_c = (_U32_LE.unpack_from(d, 3)[0], d[8], d[0], d[7], _U16_LE.unpack_from(d, 1)[0], "v2", _MIOT_LOCK_V2_ACTIONS, _MIOT_LOCK_V2_METHODS)
    cand_b = (_U32_LE.unpack_from(d, 5)[0], d[2], d[1], d[0], _U16_LE.unpack_from(d, 3)[0], schema_b, act_b, method_b)

    if _is_xiaomi_v2_lock_model(m_low):
        ordered = (cand_c, cand_a, cand_b)
    elif _is_loock_lock_model(m_low) or m_low.startswith("xiaomi.lock.4cs"):
        ordered = (cand_b, cand_a, cand_c)
    else:
        ordered = (cand_a, cand_c, cand_b)

    scored = [
        (
            _MIOT_TS_MIN <= ts <= _MIOT_TS_MAX,
            action in act_tbl and method in method_tbl and pos in _MIOT_LOCK_POSITIONS,
            action,
            method,
            pos,
            op_id,
            ts,
            schema,
        )
        for ts, action, method, pos, op_id, schema, act_tbl, method_tbl in ordered
    ]
    for need_ts, need_enums in ((True, True), (True, False), (False, True)):
        for ts_ok, enums_ok, action, method, pos, op_id, ts, schema in scored:
            if (not need_ts or ts_ok) and (not need_enums or enums_ok):
                return _emit_miot_lock_readings(action, method, pos, op_id, ts, schema=schema)
    return []


def _dec_miot_lock_event_3(eid: int, d: bytes, n: int, *, model: str = "") -> list[Reading]:
    if n < 9:
        return []
    ts_d = _U32_LE.unpack_from(d, 5)[0]
    if (
        _MIOT_TS_MIN <= ts_d <= _MIOT_TS_MAX
        and d[2] in _MIOT_LOCK_STD_METHODS
        and d[3] in _MIOT_LOCK_STD_ACTIONS
        and d[4] in _MIOT_LOCK_POSITIONS
    ):
        op_id = _U16_LE.unpack_from(d, 0)[0]
        return _emit_miot_lock_readings(d[3], d[2], d[4], op_id, ts_d, schema="std")
    return _dec_miot_lock_event(eid, d, n, model=model)


def _dec_miot_lock_exception(
    eid: int,
    d: bytes,
    n: int,
    *,
    model: str = "",
    is_service_3: bool = False,
) -> list[Reading]:
    del eid
    if n < 5:
        return []
    ts_after = _U32_LE.unpack_from(d, 1)[0]
    ts_before = _U32_LE.unpack_from(d, 0)[0]
    is_v2 = (not is_service_3) and _is_xiaomi_v2_lock_model(model)

    if _MIOT_TS_MIN <= ts_after <= _MIOT_TS_MAX:
        err_id, layout = d[0], "bi"
    elif _MIOT_TS_MIN <= ts_before <= _MIOT_TS_MAX:
        err_id, layout = d[4], "ib"
    else:
        cand_table = _MIOT_LOCK_V2_ERRORS if is_v2 else _MIOT_LOCK_STD_ERRORS
        prefer_bi = is_v2 or is_service_3
        bi_ok = d[0] in cand_table
        ib_ok = d[4] in _MIOT_LOCK_STD_ERRORS
        if prefer_bi and bi_ok:
            err_id, layout = d[0], "bi"
        elif ib_ok and not bi_ok:
            err_id, layout = d[4], "ib"
        elif bi_ok and not ib_ok:
            err_id, layout = d[0], "bi"
        elif ib_ok:
            err_id, layout = d[4], "ib"
        else:
            return []

    if is_service_3:
        err_table = _MIOT_LOCK_OMS_ERRORS
        tamper_ids, bat_ids, left_open_ids, ajar_ids, closed_ajar_ids = (9,), (19, 20), (24,), (23,), ()
    elif layout == "bi" and is_v2:
        err_table = _MIOT_LOCK_V2_ERRORS
        tamper_ids, bat_ids, left_open_ids, ajar_ids, closed_ajar_ids = (2,), (4, 5, 14, 15), (9,), (7, 11), (10,)
    else:
        err_table = _MIOT_LOCK_STD_ERRORS
        tamper_ids = (9, 25)
        bat_ids = (19, 20, 21, 22, 26, 27, 28, 29, 34)
        left_open_ids, ajar_ids, closed_ajar_ids = (23,), (24,), ()

    err_name = err_table.get(err_id, f"error_{err_id}")
    out: list[Reading] = [
        Reading("lock_error", err_name, "prop"),
        Reading("action", {"action": err_name}, "event"),
    ]
    if err_id in tamper_ids:
        out.append(_R_TAMPER_T)
    elif err_id in bat_ids:
        out.append(_R_BAT_LOW_T)
    elif err_id in left_open_ids:
        out.extend((_R_DOOR_OPEN_T, _R_DOOR_LEFT_T))
    elif err_id in ajar_ids:
        out.extend((_R_DOOR_OPEN_T, _R_DOOR_STUCK_T))
    elif err_id in closed_ajar_ids:
        out.extend((_R_DOOR_OPEN_F, _R_DOOR_STUCK_F))
    return out


def _dec_miot_lock_exception_3(eid: int, d: bytes, n: int, *, model: str = "") -> list[Reading]:
    return _dec_miot_lock_exception(eid, d, n, model=model, is_service_3=True)


def _dec_miot_door_state(eid: int, d: bytes, n: int, *, model: str = "") -> list[Reading]:
    del eid
    if n < 1:
        return []
    code = d[0]
    loock = _is_loock_lock_model(model)
    v2 = _is_xiaomi_v2_lock_model(model)
    if code in (1, 16, 17, 24, 28, 33, 49) or (code == 20 and loock):
        return [_R_DOOR_OPEN_F, _R_LOCKED_T, _R_DOOR_LEFT_F, _R_DOOR_STUCK_F]
    if code in (2, 18, 32, 34, 40, 44, 50) or (code == 36 and loock):
        return [_R_DOOR_OPEN_T, _R_LOCKED_F, _R_DOOR_LEFT_F, _R_DOOR_STUCK_F]
    if code in (19, 35, 51) or (code == 3 and v2):
        return [_R_DOOR_OPEN_F, _R_DOOR_LEFT_F, _R_DOOR_STUCK_F]
    if code in (5, 21, 37, 48, 53, 56, 60) or (code == 3 and not v2) or (code == 52 and loock):
        return [_R_DOOR_OPEN_T, _R_DOOR_LEFT_T]
    if code in (4, 6, 20, 22, 36, 38, 52, 54, 64, 68, 72, 76):
        return [_R_DOOR_OPEN_T, _R_DOOR_STUCK_T]
    return []


_CUSTOM_U32_BUTTON_EIDS: tuple[int, ...] = (
    0x0446,
    0x0449,
    *range(0x485A, 0x485F),
    *range(0x4A5D, 0x4A62),
    *range(0x4C5A, 0x4C5F),
    *range(0x4E5D, 0x4E62),
    *range(0x505A, 0x505F),
    *range(0x525D, 0x5262),
    *range(0x545A, 0x545F),
    *range(0x565D, 0x5661),
    *range(0x585A, 0x585F),
)


def _dec_custom_u32_event(eid: int, d: bytes, n: int) -> list[Reading]:
    del eid
    if n != 4:
        return []
    val = _U32_LE.unpack_from(d, 0)[0]
    if ((val >> 24) & 0xFF) != 0x11 or (val & 0xFF) != 0x00:
        return []
    btn_byte = (val >> 8) & 0xFF
    act_byte = (val >> 16) & 0xFF
    press = {0x03: "click", 0x04: "double_click", 0x05: "long_press", 0x0B: "long_press_release"}.get(act_byte)
    if press is not None and 1 <= btn_byte <= 12:
        return [Reading("button", {"button": btn_byte - 1, "value": val, "press": press}, "event")]
    return []


_DECODERS: dict[int, Callable[[int, bytes, int], list[Reading]]] = {
    0x0003: _dec_motion_on,
    0x0006: _dec_fingerprint,
    0x0007: _dec_door_0007,
    0x0008: _dec_armed,
    0x000A: _dec_body_temp,
    0x000B: _dec_lock,
    0x000F: _dec_motion_light,
    0x0010: _dec_action,
    0x03E9: _dec_battery_low,
    0x03EB: _dec_battery,
    **dict.fromkeys(_CUSTOM_U32_BUTTON_EIDS, _dec_custom_u32_event),
    0x1001: _dec_button_1001,
    0x1004: _dec_temp_x10,
    0x1005: _dec_switch_temp,
    0x1006: _dec_humi_x10,
    0x1007: _dec_lux_24,
    0x1008: _dec_soil,
    0x1009: _dec_conductivity,
    0x100A: _dec_battery,
    0x100D: _dec_temp_humi,
    0x100E: _dec_locked,
    0x100F: _dec_door_100f,
    0x1010: _dec_formaldehyde,
    0x1013: _dec_consumable,
    0x1017: _dec_no_motion_u32,
    0x1019: _dec_door_1019,
    0x101B: _dec_motion_off,
    0x3003: _dec_action,
    0x4802: _dec_humi_flex,
    0x4803: _dec_battery,
    0x4804: _dec_door_4804,
    0x480C: _dec_door_480c,
    0x4818: _dec_no_motion_4818,
    0x4835: _dec_no_motion_minutes,
    0x484E: _dec_radar_484e,
    0x484F: _dec_no_one_min,
    0x4850: _dec_has_someone_min,
    0x4851: _dec_has_someone_min,
    0x4852: _dec_no_one_min,
    0x4A08: _dec_motion_lux_4a08,
    0x4A0C: _dec_button_nibble,
    0x4A0D: _dec_button_nibble,
    0x4A0E: _dec_button_nibble,
    0x4A0F: _dec_door_4a0f,
    0x4A1A: _dec_door_4a1a,
    0x4A1C: _dec_device_reset,
    0x4C02: _dec_humi_flex,
    0x4C03: _dec_battery,
    0x4C1D: _dec_co2,
    0x4E01: _dec_button_pair,
    0x4E02: _dec_button_pair,
    0x4E0C: _dec_button_nibble,
    0x4E0D: _dec_button_nibble,
    0x4E0E: _dec_button_nibble,
    0x4E16: _dec_motion_4e16,
    0x4E17: _dec_motion_4e17,
    0x5003: _dec_battery,
    0x5403: _dec_battery,
    0x5803: _dec_battery,
    0x5C02: _dec_humi_flex,
    0x5C03: _dec_battery,
    0x6003: _dec_battery,
    0x5201: _dec_battery_low,
    0x5601: _dec_battery_low,
    0x5A01: _dec_battery_low,
    0x5E01: _dec_battery_low,
    0x5412: _dec_occ_close_5412,
    0x5606: _dec_miot_doorbell,
    0x5A06: _dec_miot_doorbell,
    0x5E06: _dec_miot_doorbell,
    0x560C: _dec_button_nibble,
    0x560D: _dec_button_nibble,
    0x560E: _dec_button_nibble,
    0x561C: _dec_device_reset,
    0x5661: _dec_es5b_custom_event,
    **dict.fromkeys(_BOOL_KEYS, _dec_bool),
    **dict.fromkeys(_FLOAT_SPECS, _dec_float_range),
}

_MODEL_DECODERS: dict[int, Callable[..., list[Reading]]] = {
    0x4A14: _dec_miot_lock_event,
    0x4E14: _dec_miot_lock_event_3,
    0x4A07: _dec_miot_lock_exception,
    0x4E07: _dec_miot_lock_exception_3,
    0x4C15: _dec_miot_door_state,
    0x5015: _dec_miot_door_state,
}


_NATIVE_DECODE_EID = getattr(
    __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core(),
    "decode_mibeacon_eid",
    None,
)


def decode_object(eid: int, d: bytes, *, model: str | int | None = "") -> list[Reading]:
    """Decode one MiBeacon object. Unknown ids and malformed lengths return ``[]``."""
    if _NATIVE_DECODE_EID is not None:
        raw_rows = _NATIVE_DECODE_EID(int(eid), d, str(model or ""))
        if not raw_rows:
            return []
        out: list[Reading] = []
        for k, v, kind in raw_rows:
            if kind == "prop" and type(v) is bool and k in _BOOL_READINGS:
                out.append(_BOOL_READINGS[k][1 if v else 0])
            else:
                out.append(Reading(k, v, kind))
        return out
    mfn = _MODEL_DECODERS.get(eid)
    if mfn is not None:
        return mfn(eid, d, len(d), model=str(model or "").strip().lower())
    fn = _DECODERS.get(eid)
    return fn(eid, d, len(d)) if fn is not None else []


def event_args(args: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Convert an event args dict into MIoT style ``[{"piid", "value"}]`` using the fixed order."""
    order = _EVENT_ARG_ORDER[key]
    return [{"piid": i + 1, "value": args[name]} for i, name in enumerate(order) if name in args]
