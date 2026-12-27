"""ZhongHong indoor unit <-> MIoT-shaped properties, so each unit becomes an HA ``climate``.

UniHome builds entities from a MIoT spec. ZhongHong units have none, so this module ships
one small spec document (an ``air-conditioner`` with ``fan-control`` and ``environment``)
whose value lists use the gateway's own mode and fan bytes. Converting is then a straight
table lookup in both directions. Pure; no I/O.
"""
from __future__ import annotations

from collections.abc import Iterable
import math
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    RO,
    RW,
    clamp_finite_int,
    climate_spec_doc,
    parse_prefixed_did,
    spec_prop,
)

from . import protocol as P

MODEL = "zhonghong.vrf.indoor"
URN = "urn:miot-spec-v2:device:air-conditioner:0000A004:zhonghong-vrf:1"
DID_PREFIX = "zhonghong:"

# (siid, piid) of every property this platform knows
ON = (2, 1)
MODE = (2, 2)
TARGET = (2, 3)
FAULT = (2, 4)
FAN = (3, 1)
SWING = (3, 2)
ROOM = (4, 1)
ALL_PROPS: tuple[tuple[int, int], ...] = (ON, MODE, TARGET, FAULT, FAN, SWING, ROOM)
WRITABLE: dict[tuple[int, int], int] = {
    ON: P.FN_POWER,
    MODE: P.FN_MODE,
    TARGET: P.FN_TARGET,
    FAN: P.FN_FAN,
    SWING: P.FN_SWING,
}

_MODE_TEXT = {
    0x00: "Auto",
    0x01: "Cool",
    0x02: "Dry",
    0x04: "Fan",
    0x08: "Heat",
}
_FAN_TEXT = {
    0x00: "Auto",
    0x06: "Breeze",
    0x04: "Low",
    0x05: "Medium Low",
    0x02: "Medium",
    0x03: "Medium High",
    0x01: "High",
}


SPEC_DOC: dict[str, Any] = climate_spec_doc(
    urn=URN,
    vendor_tag="zhonghong-vrf",
    description="ZhongHong VRF indoor unit",
    modes=tuple(_MODE_TEXT.items()),
    fans=tuple(_FAN_TEXT.items()),
    temp_min=P.TEMP_MIN,
    temp_max=P.TEMP_MAX,
    temp_step=1,
    extra_ac_props=(
        spec_prop(
            4,
            "fault",
            "00000009",
            "uint8",
            RO,
            "zhonghong-vrf",
            description="Device Fault",
            **{"value-range": [0, 255, 1]},
        ),
    ),
    extra_fan_props=(
        spec_prop(
            2,
            "swing",
            "00000018",
            "uint8",
            RW,
            "zhonghong-vrf",
            description="Swing Mode",
            **{"value-range": [0, 255, 1]},
        ),
    ),
)


# ------------------------------------------------------------------ ids

def make_did(gateway_key: str, outdoor: int, indoor: int) -> str:
    return f"{DID_PREFIX}{gateway_key}:{outdoor}-{indoor}"


def parse_did(did: str) -> tuple[str, int, int] | None:
    """Return ``(gateway_key, outdoor, indoor)`` or ``None`` when ``did`` is not ours."""
    if not isinstance(did, str):
        return None
    tail = parse_prefixed_did(DID_PREFIX, did)
    if tail is None:
        return None
    key, sep, addr = tail.rpartition(":")
    out_s, dash, in_s = addr.partition("-")
    if not sep or not dash or not (out_s.isascii() and out_s.isdigit()) or not (in_s.isascii() and in_s.isdigit()):
        return None
    out, ind = int(out_s), int(in_s)
    if out > 0xFF or ind > 0xFF:
        return None
    return key, out, ind


_ROOM_SUFFIXES = (
    "中央空调室内机",
    "空调室内机",
    "中央空调",
    "室内机",
    "风管机",
    "多联机",
    "新风机",
    "内机",
    "空调",
    "air conditioner",
    "indoor unit",
    "fan coil",
    "hvac",
    "vrf",
    "fcu",
    "ac",
)
_GENERIC_PREFIXES = ("中弘", "中宏", "zhonghong", "空调")


def unit_name(outdoor: int, indoor: int) -> str:
    return f"空调 {outdoor}-{indoor}"


def _infer_room(name: str) -> str:
    """Extract room prefix from unit names like ``餐厅空调`` or ``Living Room AC``."""
    s = (name or "").strip()
    low = s.lower()
    for suf in _ROOM_SUFFIXES:
        if low.endswith(suf):
            if suf.isascii() and len(s) > len(suf):
                prev = s[-len(suf) - 1]
                if prev.isascii() and prev.isalnum() and not s[-len(suf)].isupper():
                    continue
            pre = s[: -len(suf)].strip(" -_·/")
            if not pre or pre.lower().startswith(_GENERIC_PREFIXES):
                return ""
            if all((c.isascii() and c.isdigit()) or c in " -_" for c in pre):
                return ""
            return pre
    return ""


def device_info(gateway_key: str, outdoor: int, indoor: int, *, host: str = "",
                parent: str | None = None, name: str = "", room: str = "") -> DeviceInfo:
    rm = (room or "").strip() or _infer_room(name)
    extra: dict[str, Any] = {
        "zhonghong_addr": f"{outdoor}-{indoor}",
        "manufacturer": "ZhongHong",
    }
    if rm:
        extra["room"] = rm
    return DeviceInfo(did=make_did(gateway_key, outdoor, indoor), model=MODEL,
                      name=name or unit_name(outdoor, indoor), urn=URN, ip=host or None,
                      parent_did=parent, protocol="zhonghong", extra=extra)


# ------------------------------------------------------------------ values

def _room_temp(raw: int) -> float | None:
    """Decode signed int8 room temperature, filtering sensor fault sentinels."""
    val = raw - 256 if raw >= 0x80 else raw
    if val < -40 or val > 100:
        return None
    return float(val)


def status_values(st: P.UnitStatus) -> dict[tuple[int, int], Any]:
    """Property values a status record carries. Unknown mode/fan bytes become None."""
    return {
        ON: st.on,
        MODE: st.mode if st.mode in _MODE_TEXT else None,
        TARGET: st.target if st.target else None,
        FAULT: st.error,
        FAN: st.fan if st.fan in _FAN_TEXT else None,
        SWING: st.swing,
        ROOM: _room_temp(st.room),
    }


def encode_value(prop: tuple[int, int], value: Any) -> tuple[int, int]:
    """``(function, raw byte)`` for one write. Raises ValueError for a bad value."""
    fn = WRITABLE.get(prop)
    if fn is None:
        raise ValueError(f"property {prop[0]}.{prop[1]} is read only")
    if prop == ON:
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "on")
        return fn, 1 if bool(value) else 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"property {prop[0]}.{prop[1]} needs a number")
    if prop == TARGET:
        return fn, clamp_finite_int(value, P.TEMP_MIN, P.TEMP_MAX, "target_temperature")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"non-finite value {value!r} not allowed for {prop[0]}.{prop[1]}")
    v = int(value)
    if prop == SWING:
        if v != value or not 0 <= v <= 0xFF:
            raise ValueError(f"value {value!r} not allowed for {prop[0]}.{prop[1]}")
        return fn, v
    allowed = _MODE_TEXT if prop == MODE else _FAN_TEXT
    if v != value or v not in allowed:
        raise ValueError(f"value {value!r} not allowed for {prop[0]}.{prop[1]}")
    return fn, v


def decoded_value(prop: tuple[int, int], raw: int) -> Any:
    """Return the decoded value expected when ``raw`` is confirmed."""
    if prop == ON:
        return bool(raw & 1)
    return raw


class ZhongHongConverter:
    """:class:`unihome.platforms.base.Converter` for ZhongHong indoor units."""

    __slots__ = ()

    name = "zhonghong_vrf"

    def decode(self, payload: Any, *, device: DeviceInfo | None = None
               ) -> tuple[list[PropValue], list[Event]]:
        if isinstance(payload, P.UnitStatus):
            records = [payload]
        elif isinstance(payload, P.Frame):
            records = payload.statuses()
        else:
            return [], []
        key = ""
        if device is not None:
            hit = parse_did(device.did)
            key = hit[0] if hit else ""
        out: list[PropValue] = []
        for st in records:
            did = make_did(key, st.outdoor, st.indoor)
            for (siid, piid), v in status_values(st).items():
                out.append(PropValue(PropKey(did, siid, piid), v, source=TransportKind.MIIO_LAN))
        return out, []

    def encode_set(self, did: str, values: Iterable[PropValue],
                   *, device: DeviceInfo | None = None) -> list[tuple[int, int, int, int]]:
        hit = parse_did(did)
        if hit is None:
            raise ValueError(f"not a ZhongHong unit: {did}")
        _key, out, ind = hit
        cmds = []
        for pv in values:
            fn, raw = encode_value((pv.key.siid, pv.key.piid), pv.value)
            cmds.append((fn, raw, out, ind))
        return cmds

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("ZhongHong units have no actions")

    def encode_get(self, did: str, keys: Iterable[PropKey],
                   *, device: DeviceInfo | None = None) -> Any:
        hit = parse_did(did)
        if hit is None:
            raise ValueError(f"not a ZhongHong unit: {did}")
        return (hit[1], hit[2])
