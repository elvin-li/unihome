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
                    7 lock_action, 8 lock_method, 9 lock_key_id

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


def _key_id(raw: bytes) -> str:
    return _key_id_from_int(int.from_bytes(raw, "little"))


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
    0x5412: "occupancy_close_range",
    0x5413: "occupancy_close_range",
    0x4A01: "motion",
}

# Prebuilt immutable Reading singletons for binary properties (Reading is frozen=True, slots=True).
_BOOL_READINGS: dict[str, tuple[Reading, Reading]] = {
    k: (Reading(k, False, "prop"), Reading(k, True, "prop"))
    for k in (
        "switch", "moisture_leak", "smoke", "gas", "bright", "motion",
        "occupancy_close_range", "door_open", "door_left_open", "door_stuck",
        "tamper", "knock", "locked", "armed",
    )
}
_BOOL_READINGS_BY_EID: dict[int, tuple[Reading, Reading]] = {
    eid: _BOOL_READINGS[key] for eid, key in _BOOL_KEYS.items()
}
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
        out.append(Reading("illuminance", int.from_bytes(d, "little"), "prop"))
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


_DECODERS: dict[int, Callable[[int, bytes, int], list[Reading]]] = {
    0x0003: _dec_motion_on,
    0x0006: _dec_fingerprint,
    0x0007: _dec_door_0007,
    0x0008: _dec_armed,
    0x000A: _dec_body_temp,
    0x000B: _dec_lock,
    0x000F: _dec_motion_light,
    0x0010: _dec_action,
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
    0x3003: _dec_action,
    0x4802: _dec_humi_flex,
    0x4803: _dec_battery,
    0x4804: _dec_door_4804,
    0x480C: _dec_door_480c,
    0x4818: _dec_no_motion_4818,
    0x484E: _dec_radar_484e,
    0x4A08: _dec_motion_lux_4a08,
    0x4A0C: _dec_button_nibble,
    0x4A0D: _dec_button_nibble,
    0x4A0E: _dec_button_nibble,
    0x4A0F: _dec_door_4a0f,
    0x4A1A: _dec_door_4a1a,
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
    0x560C: _dec_button_nibble,
    0x560D: _dec_button_nibble,
    0x560E: _dec_button_nibble,
    **dict.fromkeys(_BOOL_KEYS, _dec_bool),
    **dict.fromkeys(_FLOAT_SPECS, _dec_float_range),
}


def decode_object(eid: int, d: bytes) -> list[Reading]:
    """Decode one MiBeacon object. Unknown ids and malformed lengths return ``[]``."""
    fn = _DECODERS.get(eid)
    return fn(eid, d, len(d)) if fn is not None else []


def event_args(args: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Convert an event args dict into MIoT style ``[{"piid", "value"}]`` using the fixed order."""
    order = _EVENT_ARG_ORDER[key]
    return [{"piid": i + 1, "value": args[name]} for i, name in enumerate(order) if name in args]
