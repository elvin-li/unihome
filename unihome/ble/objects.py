"""MiBeacon object id (eid) decoding and the UniHome virtual BLE spec.

BLE advertisements carry no MIoT spec, so decoded readings are mapped onto a
small fixed virtual spec (``VIRTUAL_PROPS`` / ``VIRTUAL_EVENTS``). The mapping
is stable and documented here so the HA lane and the router can rely on it.

Properties (service id, property id)::

    2 environment : 1 temperature C, 2 humidity %, 3 illuminance lx,
                    4 soil_moisture %, 5 conductivity uS/cm, 6 formaldehyde mg/m3,
                    7 body_temperature C, 8 co2 ppm
    3 battery     : 1 battery %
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
    "battery": (3, 1),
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

_EVENT_ARG_ORDER: dict[str, tuple[str, ...]] = {
    "button": ("button", "value", "press"),
    "lock": ("action", "method", "key_id", "device_time"),
    "fingerprint": ("key_id", "result"),
    "door_alert": ("kind",),
    "action": ("action",),
}


def _f32(data: bytes) -> float:
    return _F32_LE.unpack_from(data, 0)[0]


def _prop(key: str, value: Any) -> Reading:
    return Reading(key, value, "prop")


def _event(key: str, **args: Any) -> Reading:
    return Reading(key, args, "event")


def _key_id(raw: bytes) -> str:
    v = int.from_bytes(raw, "little")
    if v == 0:
        return "administrator"
    if v == 0xFFFFFFFF:
        return "unknown"
    if v == 0xDEADBEEF:
        return "invalid"
    return str(v)


def decode_object(eid: int, d: bytes) -> list[Reading]:
    """Decode one MiBeacon object. Unknown ids and malformed lengths return ``[]``."""
    n = len(d)
    out: list[Reading] = []
    if eid == 0x1004 and n == 2:
        out.append(_prop("temperature", round(_I16_LE.unpack_from(d, 0)[0] / 10.0, 1)))
    elif eid == 0x1006 and n == 2:
        out.append(_prop("humidity", round(_U16_LE.unpack_from(d, 0)[0] / 10.0, 1)))
    elif eid == 0x100D and n == 4:
        t, h = _TH_LE.unpack_from(d, 0)
        out.append(_prop("temperature", round(t / 10.0, 1)))
        out.append(_prop("humidity", round(h / 10.0, 1)))
    elif eid in (0x4801, 0x4C01) and n >= 4:
        v = _f32(d)
        if math.isfinite(v):
            v = round(v, 1)
            if -60.0 <= v <= 125.0:
                out.append(_prop("temperature", v))
    elif eid in (0x4802, 0x4C02) and n in (1, 4):
        v = float(d[0]) if n == 1 else _f32(d)
        if math.isfinite(v):
            v = round(v, 1) if n == 4 else v
            if 0.0 <= v <= 100.0:
                out.append(_prop("humidity", v))
    elif eid in (0x4808, 0x4C08) and n >= 4:
        v = _f32(d)
        if math.isfinite(v):
            v = round(v, 1)
            if 0.0 <= v <= 100.0:
                out.append(_prop("humidity", v))
    elif eid == 0x1005 and n >= 2:  # power on/off + temperature
        out.append(_prop("switch", bool(d[0])))
        out.append(_prop("temperature", float(d[1])))
    elif eid == 0x1007 and n == 3:
        out.append(_prop("illuminance", int.from_bytes(d, "little")))
    elif eid in (0x4805, 0x4807) and n >= 4:
        v = _f32(d)
        if math.isfinite(v):
            v = round(v, 1)
            if 0.0 <= v <= 200000.0:
                out.append(_prop("illuminance", v))
    elif eid == 0x1008 and n == 1:
        out.append(_prop("soil_moisture", d[0]))
    elif eid == 0x1009 and n == 2:
        out.append(_prop("conductivity", _U16_LE.unpack_from(d, 0)[0]))
    elif eid in (0x100A, 0x4803, 0x4C03, 0x5003) and n >= 1:
        out.append(_prop("battery", min(100, d[0])))
    elif eid == 0x000A and n == 2:
        out.append(_prop("body_temperature", round(_I16_LE.unpack_from(d, 0)[0] / 100.0, 2)))
    elif eid == 0x1010 and n == 2:
        out.append(_prop("formaldehyde", round(_U16_LE.unpack_from(d, 0)[0] / 100.0, 2)))
    elif eid == 0x1012 and n >= 1:
        out.append(_prop("switch", bool(d[0])))
    elif eid == 0x1013 and n >= 1:
        out.append(_prop("consumable", min(100, d[0])))
    elif eid in (0x1014, 0x4A12, 0x4806, 0x487B) and n >= 1:
        out.append(_prop("moisture_leak", d[0] != 0))
    elif eid == 0x1015 and n >= 1:
        out.append(_prop("smoke", d[0] != 0))
    elif eid == 0x1016 and n >= 1:
        out.append(_prop("gas", d[0] != 0))
    elif eid == 0x1017 and n == 4:
        idle = _U32_LE.unpack_from(d, 0)[0]
        out.append(_prop("no_motion_seconds", idle))
        if idle > 0:
            out.append(_prop("motion", False))
    elif eid == 0x1018 and n >= 1:
        out.append(_prop("bright", d[0] != 0))
    elif eid == 0x1019 and n >= 1:
        # 0 open, 1 closed, 2 open too long, >2 reset/unknown (ignored)
        if d[0] == 0:
            out.append(_prop("door_open", True))
        elif d[0] == 1:
            out.append(_prop("door_open", False))
            out.append(_prop("door_left_open", False))
        elif d[0] == 2:
            out.append(_prop("door_open", True))
            out.append(_prop("door_left_open", True))
    elif eid == 0x4804 and n >= 1:
        if d[0] == 1:
            out.append(_prop("door_open", True))
        elif d[0] == 2:
            out.append(_prop("door_open", False))
            out.append(_prop("door_left_open", False))
            out.append(_prop("tamper", False))
    elif eid == 0x480C and n >= 1:
        if d[0] == 0:
            out.append(_prop("door_open", True))
        elif d[0] == 1:
            out.append(_prop("door_open", False))
    elif eid == 0x4A0F and n >= 1 and d[0] == 1:
        out.append(_prop("door_open", True))
        out.append(_prop("tamper", True))
    elif eid == 0x4A1A and n >= 1 and d[0] == 1:
        out.append(_prop("door_open", True))
        out.append(_prop("door_left_open", True))
    elif eid == 0x484E and n >= 1:
        mask = d[0]
        out.append(_prop("motion", mask > 0))
        out.append(_prop("occupancy_zones_mask", mask))
        if mask > 0:
            low_bit = (mask & -mask).bit_length() - 1
            dist_m = round((low_bit + 1) * 0.75, 2)
            if math.isfinite(dist_m) and 0.0 < dist_m <= 10.0:
                out.append(_prop("occupancy_distance_m", dist_m))
    elif eid == 0x483C and n >= 1:
        out.append(_prop("motion", d[0] > 0))
    elif eid in (0x5412, 0x5413) and n >= 1:
        out.append(_prop("occupancy_close_range", d[0] > 0))
    elif eid == 0x4C1D and n >= 2:
        co2 = _U16_LE.unpack_from(d, 0)[0]
        if 200 <= co2 <= 10000:
            out.append(_prop("co2", co2))
    elif eid == 0x100F and n == 1 and d[0] in (0, 1):
        out.append(_prop("door_open", d[0] == 0))
    elif eid == 0x0003:
        out.append(_prop("motion", True))
    elif eid == 0x000F and n == 3:
        out.append(_prop("motion", True))
        out.append(_prop("light_raw", int.from_bytes(d, "little")))
    elif eid == 0x4A01 and n >= 1:
        out.append(_prop("motion", d[0] != 0))
    elif eid == 0x4A08:
        out.append(_prop("motion", True))
        if n == 4:
            v = _f32(d)
            if math.isfinite(v):
                v = round(v, 1)
                if 0.0 <= v <= 200000.0:
                    out.append(_prop("illuminance", v))
        elif n in (2, 3):
            out.append(_prop("illuminance", int.from_bytes(d, "little")))
    elif eid == 0x4818 and n >= 2:
        idle = _U16_LE.unpack_from(d, 0)[0] if n < 4 else _U32_LE.unpack_from(d, 0)[0]
        out.append(_prop("no_motion_seconds", idle))
        out.append(_prop("motion", idle == 0))
    elif eid == 0x4E16 and (n == 0 or d[0] != 0):
        out.append(_prop("motion", True))
    elif eid == 0x4E17 and (n == 0 or d[0] != 0):
        out.append(_prop("motion", False))
    elif eid == 0x0007 and n >= 1:
        code = d[0]
        if code == 0:
            out.append(_prop("door_open", True))
            out.append(_prop("knock", False))
            out.append(_prop("door_stuck", False))
        elif code == 1:
            out.append(_prop("door_open", False))
            out.append(_prop("door_left_open", False))
            out.append(_prop("door_stuck", False))
        elif code == 2:
            out.append(_prop("door_open", True))
            out.append(_prop("door_left_open", True))
        elif code == 3:
            out.append(_prop("door_open", False))
            out.append(_prop("knock", True))
            out.append(_event("door_alert", kind=DOOR_ALERTS[3]))
        elif code == 4:
            out.append(_prop("door_open", True))
            out.append(_prop("tamper", True))
            out.append(_event("door_alert", kind=DOOR_ALERTS[4]))
        elif code == 5:
            out.append(_prop("door_open", False))
            out.append(_prop("door_stuck", True))
            out.append(_event("door_alert", kind=DOOR_ALERTS[5]))
    elif eid == 0x0008 and n >= 1:
        out.append(_prop("armed", bool(d[0] ^ 1)))
    elif eid == 0x100E and n == 1:
        out.append(_prop("locked", bool(d[0] & 0x01)))
    elif eid == 0x000B and n >= 9:
        action, method = d[0] & 0x0F, d[0] >> 4
        if action in LOCK_ACTIONS:
            act_name = LOCK_ACTIONS[action]
            method_name = LOCK_METHODS.get(method, f"method_{method}")
            out.append(_event(
                "lock", action=act_name, method=method_name,
                key_id=_key_id(d[1:5]), device_time=_U32_LE.unpack_from(d, 5)[0],
            ))
            if action in (0, 4):
                out.append(_prop("locked", False))
            elif action in (1, 2, 5, 6, 7, 8):
                out.append(_prop("locked", True))
    elif eid == 0x0006 and n == 5:
        res = FINGERPRINT_RESULTS.get(d[4])
        if res is not None:
            out.append(_event("fingerprint", key_id=_key_id(d[0:4]), result=res))
    elif eid == 0x1001 and n == 3:
        out.append(_event(
            "button", button=d[0], value=d[1], press=BUTTON_PRESS.get(d[2], f"type_{d[2]}"),
        ))
    elif eid in (0x4E01, 0x4E02):
        out.append(_event("button", button=d[0] if n else 0, value=0,
                          press="single" if eid == 0x4E01 else "double"))
    elif eid in (0x0010, 0x3003) and n >= 2:
        out.append(_event("action", action="start" if d[0] == 0 else "finish"))
    elif eid in (0x4E0C, 0x4E0D, 0x4E0E, 0x4A0C, 0x4A0D, 0x4A0E, 0x560C, 0x560D, 0x560E):
        press = {0xC: "single", 0xD: "double", 0xE: "long"}[eid & 0xF]
        out.append(_event("button", button=d[0] if n else 0, value=0, press=press))
    return out


def event_args(args: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Convert an event args dict into MIoT style ``[{"piid", "value"}]`` using the fixed order."""
    order = _EVENT_ARG_ORDER[key]
    return [{"piid": i + 1, "value": args[name]} for i, name in enumerate(order) if name in args]
