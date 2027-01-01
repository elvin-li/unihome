"""What each catalog converter means: value decoding, actions and HA entity sets.

The catalog (:mod:`.catalog`) says *which* converter class handles an item of a model. This
module is UniHome's own interpretation of those classes, written from the documented behaviour
of the upstream data (MIT, AlexxIT/XiaomiGateway3) and the zigbee2mqtt/ble_monitor protocol
notes it cites. Nothing here executes upstream code.

* :func:`decode` turns one raw item value into attributes, e.g. a lumi button resource value
  ``2`` into ``{"button": 2, "action": "double"}``.
* :func:`event_types` lists every ``action`` value a converter can produce, for HA event
  entities and device triggers.
* :func:`build_entities` turns a profile into :class:`unihome.core.entities.EntityDesc` rows.
"""
from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable
from typing import Any

from unihome.core.codes import LOCK_ACTIONS
from unihome.core.entities import EntityDesc, EventRef, Platform, PropRef

from .catalog import (
    Conv,
    MiRef,
    Profile,
    effective_mi as effective_mi,
    parse_mi,
)

UNKNOWN = "unknown"
BUTTON = {1: "single", 2: "double", 3: "triple", 4: "quadruple", 5: "quintuple",
          16: "hold", 17: "release", 18: "shake", 128: "many"}
BUTTON_BOTH = {4: "single", 5: "double", 6: "triple", 16: "hold", 17: "release"}
CUBE_ACTIONS = ("shake", "wakeup", "fall", "tap", "slide", "flip180", "flip90", "rotate")
VIBRATION_ACTIONS = ("vibration", "tilt", "drop")
TOOTHBRUSH_ACTIONS = ("start", "finish")
KETTLE_STATES = {0: "idle", 1: "heat", 2: "cool_down", 3: "warm_up"}
FINGER_RESULTS = ("match_successful", "match_failed", "timeout", "low_quality",
                  "insufficient_area", "skin_too_dry", "skin_too_wet")
DOOR_ACTIONS = ("open", "close", "timeout", "knock", "pry", "stuck")
LOCK_ACTIONS2 = {1: "lock", 2: "unlock", 3: "lock_outside", 8: "enable_away", 9: "disable_away",
                 10: "add_object", 11: "delete_object", 12: "add_object", 13: "delete_object"}

# converter classes whose decode yields an ``action`` (event entity, device triggers)
ACTION_CONVS = {
    "ButtonConv", "VibrationConv", "TiltAngleConv", "ZLumiCubeMain", "ZLumiCubeRotate",
    "BLEToothbrush", "BLEFinger", "BLEDoor", "BLELock", "BLELockAction", "BLELockError",
    "BLELockDoorbell", "LockActionConv",
}


def _num(v: Any) -> float | int | None:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        body = s.lstrip("-")
        try:
            if body.isascii() and body.isdigit():
                return int(s, 10)
            return float(s)
        except ValueError:
            return None
    return None


def _round(v: float, r: Any) -> float | int:
    if r is None or (isinstance(v, float) and not math.isfinite(v)):
        return v
    return round(v, int(r) or None)


def _hexbytes(v: Any) -> bytes | None:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    if isinstance(v, str):
        try:
            return bytes.fromhex(v)
        except ValueError:
            return None
    return None


def _button(conv: Conv, value: Any) -> dict[str, Any]:
    out = {conv.attr: value}
    if conv.attr == "button":
        out["action"] = BUTTON.get(value, UNKNOWN)
    elif conv.attr.startswith("button_both"):
        out["action"] = f"{conv.attr}_{BUTTON_BOTH.get(value, UNKNOWN)}"
    elif conv.attr.startswith("button"):
        out["action"] = f"{conv.attr}_{BUTTON.get(value, UNKNOWN)}"
    return out


def _cube(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {}
    v = _num(value)
    if not isinstance(v, int):
        return {}
    if v == 0:
        return {"action": "shake"}
    if v == 2:
        return {"action": "wakeup"}
    if v == 3:
        return {"action": "fall"}
    if v & 0x200:
        return {"action": "tap", "side": v & 0b111}
    if v & 0x100:
        return {"action": "slide", "side": v & 0b111}
    if v & 0x80:
        return {"action": "flip180", "side": v & 0b111}
    if v & 0x40:
        return {"action": "flip90", "from_side": (v >> 3) & 0b111, "to_side": v & 0b111}
    return {}


def _norm_mv(x: float | int) -> float | int:
    """Normalize volts (1.5..5.0) and decivolts (15..50) to millivolts."""
    if 1.5 <= x <= 5.0:
        return round(x * 1000)
    if 15 <= x <= 50:
        return round(x * 100)
    return x


def _bat_volt(conv: Conv, value: Any) -> dict[str, Any]:
    v = _num(value)
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return {}
    v = _norm_mv(v)
    lo = _norm_mv(conv.params.get("min", 2700))
    hi = _norm_mv(conv.params.get("max", 3200))
    pct = 0 if hi <= lo else 0 if v <= lo else 100 if v >= hi else int(100.0 * (v - lo) / (hi - lo))
    return {"battery_voltage": v, conv.attr: pct}


def _math(conv: Conv, value: Any) -> dict[str, Any]:
    v = _num(value)
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return {}
    p = conv.params
    if not (p.get("min", -float("inf")) <= v <= p.get("max", float("inf"))):
        return {}
    if p.get("multiply", 1.0) != 1.0:
        v = v * p["multiply"]
    return {conv.attr: _round(v, p.get("round"))}


def _ble_math(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b:
        return {}
    v: float = int.from_bytes(b, "little", signed=bool(conv.params.get("signed")))
    if conv.params.get("multiply", 1.0) != 1.0:
        v = v * conv.params["multiply"]
    return {conv.attr: _round(v, conv.params.get("round"))}


_F32_LE = struct.Struct("<f")

_ENABLED_CONFIG_ATTRS = frozenset({
    "flex_switch",
    "night_light",
    "led",
    "night_mode",
    "key_mode",
    "power_on_state",
    "save_state",
    "wireless_1",
    "wireless_2",
    "sensitivity",
    "occupancy_timeout",
    "motor_reverse",
    "speed_level",
    "light_on_gradient_time",
    "light_off_gradient_time",
    "has_someone_duration",
    "no_one_duration",
})


def _ble_float(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if b is None or len(b) != 4:
        return {}
    f = _F32_LE.unpack(b)[0]
    if not math.isfinite(f):
        return {}
    return {conv.attr: _round(f, conv.params.get("round"))}


def _ble_temp_humi(_conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) != 4:
        return {}
    return {
        "temperature": int.from_bytes(b[:2], "little", signed=True) / 10.0,
        "humidity": int.from_bytes(b[2:], "little") / 10.0,
    }


def _ble_toothbrush(_conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) < 2:
        return {}
    return {"action": "start", "counter": b[1]} if b[0] == 0 else {"action": "finish", "score": b[1]}


def _ble_kettle(_conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) < 2:
        return {}
    return {"power": bool(b[0]), "state": KETTLE_STATES.get(b[0], UNKNOWN), "temperature": b[1]}


def _ble_door(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or b[0] >= len(DOOR_ACTIONS):
        return {}
    out: dict[str, Any] = {"action": f"door_{DOOR_ACTIONS[b[0]]}", "action_id": b[0]}
    if b[0] in (0, 1):
        out["contact"] = b[0] == 0
    if len(b) >= 5:
        out["timestamp"] = int.from_bytes(b[1:5], "little")
    return out


def _ble_finger(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) < 5:
        return {}
    res = int.from_bytes(b[4:], "little")
    if res >= len(FINGER_RESULTS):
        return {}
    return {"action": f"fingerprint_{FINGER_RESULTS[res]}", "key_id": int.from_bytes(b[:4], "little")}


def _ble_lock(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) < 5:
        return {}
    act, method = b[0] & 0x0F, b[0] >> 4
    if act not in LOCK_ACTIONS:
        return {}
    return {"action": LOCK_ACTIONS[act], "method_id": method,
            "key_id": int.from_bytes(b[1:5], "little") & (0xFFFF if method else 0xFFFFFFFF)}


def _ble_lock_action(conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if not b or len(b) < 9:
        return {}
    if len(b) == 9 and b[2] in LOCK_ACTIONS2:
        return {"action": LOCK_ACTIONS2[b[2]], "method_id": b[1],
                "key_id": int.from_bytes(b[3:5], "little"), "timestamp": int.from_bytes(b[5:9], "little")}
    from unihome.ble.objects import _dec_miot_lock_event

    for r in _dec_miot_lock_event(0x4A14, b, len(b)):
        if r.kind == "event" and r.key == "lock" and isinstance(r.value, dict):
            args = r.value
            return {
                "action": args.get("action", UNKNOWN),
                "method": args.get("method", UNKNOWN),
                "key_id": args.get("key_id"),
                "timestamp": args.get("device_time"),
            }
    return {}


def _ble_lock_error(_conv: Conv, value: Any) -> dict[str, Any]:
    b = _hexbytes(value)
    if b and len(b) >= 5:
        from unihome.ble.objects import _MIOT_TS_MAX, _MIOT_TS_MIN, _dec_miot_lock_exception

        for r in _dec_miot_lock_exception(0x4A07, b, len(b)):
            if r.kind == "prop" and r.key == "lock_error":
                out: dict[str, Any] = {"action": "error", "error": r.value}
                ts_after = int.from_bytes(b[1:5], "little")
                ts_before = int.from_bytes(b[0:4], "little")
                if _MIOT_TS_MIN <= ts_after <= _MIOT_TS_MAX:
                    out["timestamp"] = ts_after
                elif _MIOT_TS_MIN <= ts_before <= _MIOT_TS_MAX:
                    out["timestamp"] = ts_before
                return out
    return {"action": "error"}


def _lock_action(conv: Conv, value: Any) -> dict[str, Any]:
    m = conv.params.get("map") or {}
    a = conv.attr
    if a in ("lock_control", "door_state", "lock_state"):
        return {"action": "lock", a: m.get(value)}
    if a == "key_id":
        return {"action": "lock", a: value}
    if a == "alarm":
        v = m.get(value)
        return {"action": "doorbell"} if v == "doorbell" else {"action": "alarm", a: v}
    if a.endswith("_wrong"):
        return {"action": "error", "error": a, a: value}
    if a in ("error", "method"):
        return {a: m.get(value)}
    return {a: value}


def _ble_map(conv: Conv, value: Any) -> dict[str, Any]:
    m = conv.params.get("map") or {}
    if value in m:
        return {conv.attr: m[value]}
    if isinstance(value, str) and len(value) > 2 and value[:2] in m:
        return {conv.attr: m[value[:2]]}
    return {}


def _z_ias_zone(conv: Conv, value: Any) -> dict[str, Any]:
    v = _num(value)
    if v is not None:
        return {conv.attr: bool(int(v) & 1)}
    return {conv.attr: bool(value)} if value is not None else {}


def _z_bat_perc(conv: Conv, value: Any) -> dict[str, Any]:
    v = _num(value)
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return {}
    return {conv.attr: max(0, min(100, round(v)))}


def _z_magnet_bat(conv: Conv, value: Any) -> dict[str, Any]:
    v = _num(value)
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return {}
    if v > 500 or 1.5 <= v <= 5.0:
        return _bat_volt(conv, v)
    return {conv.attr: max(0, min(100, round(v)))}


def _brightness_dec(conv: Conv, value: Any) -> dict[str, Any]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return {}
    raw_max = conv.params.get("max", 100.0)
    if isinstance(raw_max, bool):
        return {}
    hi = float(raw_max)
    if not math.isfinite(hi) or hi <= 0.0:
        return {}
    return {conv.attr: value / hi * 255.0}


def _ct_kelvin_dec(conv: Conv, value: Any) -> dict[str, Any]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return {}
    return {conv.attr: int(1000000.0 / value)}


def _climate_temp_dec(conv: Conv, value: Any) -> dict[str, Any]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return {}
    return {conv.attr: value if value < 255 else 0}


# HH:MM-HH:MM, the pattern upstream xg3 (68c514e) puts on its time-period text entities.
_TIME_PERIOD_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]$")


def _is_uint(v: Any, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi


def _giot_time_dec(conv: Conv, value: Any) -> dict[str, Any]:
    """``HHMMhhmm`` as a decimal int (``5300700`` is ``05:30-07:00``)."""
    if not _is_uint(value, 99_999_999):
        return {}
    s = f"{value:08d}"
    return {conv.attr: f"{s[:2]}:{s[2:4]}-{s[4:6]}:{s[6:]}"}


def _aqara_dnd_time_dec(conv: Conv, value: Any) -> dict[str, Any]:
    """One byte each, low to high: start hour, start minute, end hour, end minute."""
    if not _is_uint(value, 0xFFFFFFFF):
        return {}
    return {conv.attr: f"{value & 0xFF:02d}:{(value >> 8) & 0xFF:02d}-"
                       f"{(value >> 16) & 0xFF:02d}:{(value >> 24) & 0xFF:02d}"}


TIME_PERIOD_CONVS = frozenset({"GiotTimePatternConv", "AqaraDNDTimeConv"})
TIME_PERIOD_PATTERN = _TIME_PERIOD_RE.pattern


def time_period_text(conv_name: str, raw: Any) -> str | None:
    """Raw device value of a time-period converter as ``HH:MM-HH:MM``; ``None`` if not a valid period."""
    if conv_name not in TIME_PERIOD_CONVS:
        return None
    text = decode(Conv(conv_name, "v"), raw).get("v")
    return text if isinstance(text, str) and _TIME_PERIOD_RE.fullmatch(text) else None


def time_period_raw(conv_name: str, text: Any) -> int | None:
    """``HH:MM-HH:MM`` as the device int of a time-period converter; ``None`` if ``text`` is invalid."""
    if conv_name not in TIME_PERIOD_CONVS or not isinstance(text, str) or not _TIME_PERIOD_RE.fullmatch(text):
        return None
    return encode(Conv(conv_name, "v"), text)


_DECODERS: dict[str, Callable[[Conv, Any], dict[str, Any]]] = {
    "BoolConv": lambda c, v: {c.attr: bool(v)},
    "ConstConv": lambda c, v: {c.attr: c.params.get("value")},
    "MapConv": lambda c, v: {c.attr: c.params["map"][v]} if v in (c.params.get("map") or {}) else {},
    "BLEMapConv": _ble_map,
    "MathConv": _math,
    "MaskConv": lambda c, v: {c.attr: bool(int(v) & int(c.params.get("mask", 0)))},
    "BrightnessConv": _brightness_dec,
    "ColorTempKelvin": _ct_kelvin_dec,
    "RGBColor": lambda c, v: (
        {c.attr: ((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF)}
        if isinstance(v, int) and not isinstance(v, bool)
        else {}
    ),
    "BatVoltConv": _bat_volt,
    "ButtonConv": _button,
    "VibrationConv": lambda c, v: {c.attr: v, **({"action": "vibration"} if v == 1 else
                                              {"action": "drop"} if v == 3 else {})},
    "TiltAngleConv": lambda c, v: {"action": "tilt", "angle": v, "vibration": 2},
    "ClimateTempConv": _climate_temp_dec,
    "LockConv": lambda c, v: {c.attr: not bool(int(v) & int(c.params.get("mask", 0)))},
    "LockActionConv": _lock_action,
    "ZLumiCubeMain": lambda c, v: _cube(v),
    "ZLumiCubeRotate": (
        lambda c, v: {"action": "rotate", "angle": round(n)}
        if (n := _num(v)) is not None and math.isfinite(n)
        else {"action": "rotate", "angle": 0}
    ),
    "BLEByteConv": lambda c, v: {c.attr: int(v[:2], 16)} if isinstance(v, str) and len(v) >= 2 else {},
    "BLEMathConv": _ble_math,
    "BLEFloatConv": _ble_float,
    "BLETempHumi": _ble_temp_humi,
    "BLEToothbrush": _ble_toothbrush,
    "BLEKettle": _ble_kettle,
    "BLEDoor": _ble_door,
    "BLEFinger": _ble_finger,
    "BLELock": _ble_lock,
    "BLELockAction": _ble_lock_action,
    "BLELockError": _ble_lock_error,
    "BLELockDoorbell": lambda c, v: {"action": "doorbell"},
    "ZIASZoneConv": _z_ias_zone,
    "ZLumiMagnetTamperConv": lambda c, v: {c.attr: bool(v)},
    "ZLumiMagnetBatteryConv": _z_magnet_bat,
    "ZLumiMagnetDetectionDistanceConv": lambda c, v: {
        c.attr: {1: "low", 2: "middle", 3: "high"}.get(_num(v), str(v))
    } if v is not None else {},
    "ZBatteryPercConv": _z_bat_perc,
    "ZBatteryVoltConv": _bat_volt,
    "NotifyConv": lambda c, v: {c.attr: v} if v is not None else {},
    "GiotTimePatternConv": _giot_time_dec,
    "AqaraDNDTimeConv": _aqara_dnd_time_dec,
}


def decode(conv: Conv, value: Any) -> dict[str, Any]:
    """Attributes produced by one raw value. Bad values give ``{}``, never an exception."""
    fn = _DECODERS.get(conv.conv)
    try:
        return fn(conv, value) if fn else {conv.attr: value}
    except Exception:
        return {}


def encode(conv: Conv, value: Any) -> Any:
    """Inverse of :func:`decode` for writable converters (raw value to send)."""
    p = conv.params
    if conv.conv == "BoolConv":
        return int(bool(value))
    if conv.conv == "MapConv":
        for k, v in (p.get("map") or {}).items():
            if v == value:
                return k
        return value
    if conv.conv == "MathConv":
        mul = p.get("multiply", 1.0)
        if isinstance(mul, (int, float)) and not isinstance(mul, bool) and math.isfinite(mul) and mul not in (0, 0.0, 1.0):
            fv = _num(value)
            if fv is not None and not isinstance(value, bool) and math.isfinite(float(fv)):
                return fv / mul
        return value
    if conv.conv == "BrightnessConv":
        raw_max = p.get("max", 100.0)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and not isinstance(raw_max, bool)
        ):
            hi = float(raw_max)
            if math.isfinite(hi) and hi > 0.0:
                return round(value / 255.0 * hi)
        return value
    if conv.conv == "ColorTempKelvin":
        iv = _num(value)
        if iv is not None and not isinstance(value, bool) and math.isfinite(float(iv)) and int(iv) > 0:
            return round(1_000_000 / int(iv))
        return value
    if conv.conv in ("GiotTimePatternConv", "AqaraDNDTimeConv"):
        if not isinstance(value, str) or _TIME_PERIOD_RE.fullmatch(value) is None:
            return value
        if conv.conv == "GiotTimePatternConv":
            return int(value.replace(":", "").replace("-", ""))
        return int(value[:2]) | int(value[3:5]) << 8 | int(value[6:8]) << 16 | int(value[9:11]) << 24
    if conv.conv == "RGBColor":
        if isinstance(value, (tuple, list)) and len(value) == 3 and not any(isinstance(x, bool) for x in value):
            try:
                r, g, b = (int(x) & 0xFF for x in value)
                return (r << 16) | (g << 8) | b
            except (TypeError, ValueError):
                return value
        return value
    return value


def event_types(conv: Conv) -> list[str]:
    """Every ``action`` value ``conv`` can produce."""
    c, a = conv.conv, conv.attr
    if c == "ButtonConv":
        if a == "button":
            return list(BUTTON.values())
        if a.startswith("button_both"):
            return [f"{a}_{v}" for v in BUTTON_BOTH.values()]
        if a.startswith("button"):
            return [f"{a}_{v}" for v in BUTTON.values()]
        return []
    if c in ("VibrationConv", "TiltAngleConv"):
        return list(VIBRATION_ACTIONS)
    if c == "ZLumiCubeMain":
        return [x for x in CUBE_ACTIONS if x != "rotate"]
    if c == "ZLumiCubeRotate":
        return ["rotate"]
    if c == "ConstConv" and _is_event_mi(conv):
        v = conv.params.get("value")
        if a == "action":
            return [str(v)] if v is not None else []
        return [a] if v is True else []   # e.g. motion detected (2.e.1 -> motion=True)
    if c in ("BLEMapConv", "MapConv") and a == "action":
        return [str(v) for v in (conv.params.get("map") or {}).values()]
    if c == "BLEToothbrush":
        return list(TOOTHBRUSH_ACTIONS)
    if c == "BLEDoor":
        return [f"door_{x}" for x in DOOR_ACTIONS]
    if c == "BLEFinger":
        return [f"fingerprint_{x}" for x in FINGER_RESULTS]
    if c == "BLELock":
        return list(dict.fromkeys(LOCK_ACTIONS.values()))
    if c == "BLELockAction":
        return list(dict.fromkeys(LOCK_ACTIONS2.values()))
    if c == "BLELockError":
        return ["error"]
    if c == "BLELockDoorbell":
        return ["doorbell"]
    if c == "LockActionConv":
        return ["lock", "alarm", "doorbell", "error"]
    return []


def _is_event_mi(conv: Conv) -> bool:
    ref = parse_mi(conv.mi)
    return ref is not None and ref.kind == "event"


def is_action(conv: Conv) -> bool:
    if conv.conv in ACTION_CONVS or (conv.attr == "action" and conv.mi is not None):
        return True
    return conv.conv == "ConstConv" and _is_event_mi(conv) and conv.params.get("value") is True


def event_action(conv: Conv) -> str | None:
    """The fixed action name of a MIoT-event ``ConstConv`` (``None`` for other converters)."""
    if conv.conv != "ConstConv" or not _is_event_mi(conv):
        return None
    ts = event_types(conv)
    return ts[0] if ts else None


# ------------------------------------------------------------------ entity sets

SENSOR_CLASSES: dict[str, tuple[str | None, str | None, str | None]] = {
    # Map attribute name -> (device_class, unit, state_class)
    "temperature": ("temperature", "°C", "measurement"),
    "chip_temperature": ("temperature", "°C", "measurement"),
    "humidity": ("humidity", "%", "measurement"),
    "battery": ("battery", "%", "measurement"),
    "battery_voltage": ("voltage", "mV", "measurement"),
    "voltage": ("voltage", "V", "measurement"),
    "current": ("current", "A", "measurement"),
    "power": ("power", "W", "measurement"),
    "energy": ("energy", "kWh", "total_increasing"),
    "illuminance": ("illuminance", "lx", "measurement"),
    "pressure": ("pressure", "hPa", "measurement"),
    "co_two": ("carbon_dioxide", "ppm", "measurement"),
    "eco_two": ("carbon_dioxide", "ppm", "measurement"),
    "formaldehyde": (None, "mg/m³", "measurement"),
    "tvoc": ("volatile_organic_compounds_parts", "ppb", "measurement"),
    "moisture": ("moisture", "%", "measurement"),
    "conductivity": ("conductivity", "µS/cm", "measurement"),
    "weight": ("weight", "kg", "measurement"),
    "distance": ("distance", "m", "measurement"),
    "idle_time": ("duration", "s", None),
    "no_one_duration": ("duration", "min", None),
    "has_someone_duration": ("duration", "min", None),
    "smoke_density": (None, None, "measurement"),
    "gas_density": (None, None, "measurement"),
    "heart_rate": (None, "bpm", "measurement"),
    "pm25": ("pm25", "µg/m³", "measurement"),
    "voc_index": (None, None, "measurement"),
}
BINARY_CLASSES: dict[str, tuple[str | None, bool]] = {
    # attr: (device_class, invert)  -- upstream convention: on = open / wet / detected
    "contact": ("door", False),
    "door": ("door", False),
    "motion": ("motion", False),
    "occupancy": ("occupancy", False),
    "moisture": ("moisture", False),
    "water_leak": ("moisture", False),
    "smoke": ("smoke", False),
    "gas": ("gas", False),
    "battery_low": ("battery", False),
    "battery_charging": ("battery_charging", False),
    "light": ("light", False),
    "lock": ("lock", False),
    "tamper": ("tamper", False),
    "plug_detection": ("plug", False),
    "power": ("power", False),
    "fault": ("problem", False),
}
_SIMPLE = {"switch": Platform.SWITCH, "sensor": Platform.SENSOR, "binary_sensor": Platform.BINARY_SENSOR,
           "select": Platform.SELECT, "number": Platform.NUMBER, "button": Platform.BUTTON,
           "text": Platform.TEXT}


def _prop_ref(conv: Conv) -> PropRef | None:
    ref = parse_mi(effective_mi(conv))
    if ref is None or ref.kind not in ("lumi", "prop"):
        return None
    return PropRef(ref.siid, ref.iid)


def event_ref(ref: MiRef | None) -> EventRef | None:
    """Where an action of ``ref`` lands: MIoT events keep their ids; a lumi resource uses its
    synthetic key; a MiBeacon object uses service ``0`` and the object id."""
    if ref is None:
        return None
    if ref.kind in ("event", "event_arg", "lumi", "prop"):
        return EventRef(ref.siid, ref.iid)
    if ref.kind == "mibeacon":
        return EventRef(0, ref.iid)
    return None


def _title(attr: str) -> str:
    return attr.replace("_", " ").strip().capitalize() or "Value"


def _entity_opts(conv: Conv) -> tuple[dict[str, Any], bool]:
    e = conv.entity or {}
    opts: dict[str, Any] = {"xg3": conv.conv}
    if e.get("category") in ("config", "diagnostic"):
        opts["entity_category"] = e["category"]
    if e.get("lazy"):
        opts["lazy"] = True
    if e.get("icon"):
        opts["icon"] = e["icon"]
    disabled = (e.get("enabled") is False) and not (
        conv.attr in _ENABLED_CONFIG_ATTRS and not (conv.domain == "sensor" and conv.attr == "action")
    )
    return opts, disabled


def action_entity(profile: Profile, key: str = "action") -> EntityDesc | None:
    """One event entity gathering every action converter of a profile."""
    types: list[str] = []
    events: dict[str, EventRef] = {}
    event_map: dict[str, list[str]] = {}
    event_arg_maps: dict[str, tuple[int, dict[Any, str]]] = {}
    position_arg_maps: dict[str, tuple[int, dict[Any, str]]] = {}
    unlock_args: dict[str, tuple[int, Any]] = {}
    for conv in profile.spec:
        mi_ref = parse_mi(effective_mi(conv))
        raw_map = conv.params.get("map")
        if (
            conv.attr == "position"
            and mi_ref is not None
            and mi_ref.kind == "event_arg"
            and mi_ref.arg is not None
            and isinstance(raw_map, dict)
        ):
            tag = f"{mi_ref.siid}.{mi_ref.iid}"
            position_arg_maps[tag] = (int(mi_ref.arg), {mk: str(mv) for mk, mv in raw_map.items()})
        if not is_action(conv):
            continue
        ref = event_ref(mi_ref)
        if ref is None:
            continue
        ts = event_types(conv)
        if not ts:
            continue
        tag = f"{ref.siid}.{ref.eiid}"
        if tag not in event_map:
            events["event" if not events else f"e{len(events)}"] = ref
        event_map.setdefault(tag, [])
        for t in ts:
            if t not in event_map[tag]:
                event_map[tag].append(t)
            if t not in types:
                types.append(t)
        if (
            mi_ref is not None
            and mi_ref.kind == "event_arg"
            and mi_ref.arg is not None
            and isinstance(raw_map, dict)
            and raw_map
        ):
            cur_pair = event_arg_maps.get(tag)
            merged_map = dict(cur_pair[1]) if cur_pair is not None and cur_pair[0] == mi_ref.arg else {}
            for mk, mv in raw_map.items():
                merged_map[mk] = str(mv)
                if mv == "unlock":
                    unlock_args[tag] = (int(mi_ref.arg), mk)
            event_arg_maps[tag] = (int(mi_ref.arg), merged_map)
    if not types:
        return None
    directional_event_maps: dict[str, dict[str, Any]] = {}
    direction_names = {"indoor": "unlock_inside", "outdoor": "unlock_outside"}
    for tag, (action_arg, action_value) in unlock_args.items():
        pos_spec = position_arg_maps.get(tag)
        if pos_spec is None:
            continue
        position_arg, position_map = pos_spec
        directions = {
            raw: direction_names[name]
            for raw, name in position_map.items()
            if name in direction_names
        }
        if set(directions.values()) != set(direction_names.values()):
            continue
        directional_event_maps[tag] = {
            "action_arg": action_arg,
            "action_value": action_value,
            "position_arg": position_arg,
            "position_map": directions,
            "fallback": "unlock",
        }
        for event_type in direction_names.values():
            if event_type not in event_map[tag]:
                event_map[tag].append(event_type)
            if event_type not in types:
                types.append(event_type)
    first = next(iter(events.values()))
    opts: dict[str, Any] = {"event_types": types, "event_map": event_map, "event_type": types[0]}
    if event_arg_maps:
        opts["event_arg_maps"] = event_arg_maps
    if directional_event_maps:
        opts["directional_event_maps"] = directional_event_maps
        opts["translation_key"] = "lock_action"
    return EntityDesc(Platform.EVENT, key, "Action", first.siid, events=events, options=opts)


def build_entities(profile: Profile) -> list[EntityDesc]:
    """HA entity descriptions for one catalog profile.

    Values of lumi resources reach the bus already decoded (see :mod:`.zigbee`), so their
    entities read them as is. MIoT-addressed items keep raw spec values.
    """
    out: list[EntityDesc] = []
    seen: set[str] = set()
    by_attr: dict[str, Conv] = {}
    for conv in profile.spec:
        by_attr.setdefault(conv.attr, conv)
    for conv in profile.spec:
        dom = conv.domain
        if not dom or conv.attr in seen or conv.attr == "action":
            continue
        ref = _prop_ref(conv)
        opts, disabled = _entity_opts(conv)
        ent: EntityDesc | None = None
        if dom == "light" and ref is not None:
            ent = EntityDesc(Platform.LIGHT, conv.attr, _title(conv.attr), ref.siid, props={"on": ref},
                             options=opts, primary=True)
            b, ct = by_attr.get("brightness"), by_attr.get("color_temp")
            if b is not None and (bref := _prop_ref(b)) is not None:
                ent.props["brightness"] = bref
                ent.options["brightness_range"] = (0, 255) if b.conv == "BrightnessConv" and \
                    is_lumi(b) else (1, int(b.params.get("max", 100)))
            if ct is not None and (cref := _prop_ref(ct)) is not None:
                ent.props["color_temp"] = cref
                ent.options["color_temp_kelvin"] = (int(ct.params.get("mink", 2700)),
                                                    int(ct.params.get("maxk", 6500)))
        elif dom == "cover" and ref is not None:
            motor = {v: k for k, v in (conv.params.get("map") or {}).items() if v in ("open", "close", "stop")}
            ent = EntityDesc(Platform.COVER, conv.attr, _title(conv.attr), ref.siid, props={"motor": ref},
                             device_class="curtain", options={**opts, "motor_values": motor}, primary=True)
            for role in ("position", "target_position"):
                c = by_attr.get(role)
                if c is not None and (pref := _prop_ref(c)) is not None:
                    ent.props[role] = pref
        elif dom in _SIMPLE and ref is not None:
            plat = _SIMPLE[dom]
            dc = unit = None
            if plat is Platform.SENSOR:
                dc, unit, sc = SENSOR_CLASSES.get(conv.attr, (None, None, None))
                if sc and not isinstance(conv.params.get("map"), dict):
                    opts["state_class"] = sc
                if isinstance(conv.params.get("map"), dict):
                    dc, unit = "enum", None
            elif plat is Platform.BINARY_SENSOR:
                dc, inv = BINARY_CLASSES.get(conv.attr, (None, False))
                opts["invert"] = inv
            elif plat is Platform.NUMBER:
                for k in ("min", "max", "step"):
                    if k in conv.params:
                        opts[k] = conv.params[k]
            if isinstance(conv.params.get("map"), dict) and plat in (Platform.SELECT, Platform.SENSOR):
                if is_lumi(conv):
                    # lumi values are decoded to the labels already
                    opts["values"] = {v: str(v) for v in conv.params["map"].values()}
                else:
                    opts["values"] = {k: str(v) for k, v in conv.params["map"].items()}
            if plat is Platform.TEXT and conv.conv in TIME_PERIOD_CONVS and not is_lumi(conv):
                # MIoT values stay raw on the bus; the text entity converts both ways
                opts["time_period"] = conv.conv
                opts["pattern"] = TIME_PERIOD_PATTERN
            ent = EntityDesc(plat, conv.attr, _title(conv.attr), ref.siid, props={"value": ref},
                             device_class=dc, unit=unit, options=opts,
                             primary=plat is Platform.SWITCH and conv.attr in ("plug", "outlet", "switch",
                                                                               "channel_1"))
        if ent is None:
            continue
        ent.disabled = disabled
        seen.add(conv.attr)
        out.append(ent)
    act = action_entity(profile)
    if act is not None:
        out.append(act)
    # one primary entity at most
    prim = False
    for e in out:
        if e.primary:
            e.primary, prim = not prim, True
    return out


def is_lumi(conv: Conv) -> bool:
    ref = parse_mi(effective_mi(conv))
    return ref is not None and ref.kind == "lumi"
