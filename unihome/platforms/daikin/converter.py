"""Daikin LAN air-conditioner <-> MIoT-shaped properties and SPEC_DOC."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    HVAC_MODES as MODES,
    RO,
    RW,
    climate_spec_doc,
    coerce_bool,
    make_lazy_spec_getattr,
    make_mac_or_raw_did,
    norm_mac_colon,
    norm_mac_compact,
    props_map_to_values,
    spec_prop,
)

from . import protocol as P

MODEL = "daikin.ac.lan"
URN = "urn:miot-spec-v2:device:air-conditioner:0000A004:daikin-lan:1"
DID_PREFIX = "daikin:"
VENDOR_TAG = "daikin-lan"

ON = (2, 1)
MODE = (2, 2)
TARGET_TEMP = (2, 3)
TARGET_HUMIDITY = (2, 4)
FAN_LEVEL = (3, 1)
SWING = (3, 2)
INDOOR_TEMP = (4, 1)
INDOOR_HUMIDITY = (4, 2)
OUTDOOR_TEMP = (4, 3)


FAN_LEVELS: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Quiet"),
    (2, "Low"),
    (3, "Medium Low"),
    (4, "Medium"),
    (5, "Medium High"),
    (6, "High"),
)

SWING_MODES: tuple[tuple[int, str], ...] = (
    (0, "Off"),
    (1, "Vertical"),
    (2, "Horizontal"),
    (3, "Both"),
)

def _build_spec_doc() -> dict[str, Any]:
    return climate_spec_doc(
        urn=URN,
        vendor_tag=VENDOR_TAG,
        description="Daikin LAN Air Conditioner",
        modes=MODES,
        fans=FAN_LEVELS,
        temp_min=16.0,
        temp_max=32.0,
        temp_step=0.5,
        extra_ac_props=(
            spec_prop(
                4,
                "target-humidity",
                "00000022",
                "uint8",
                RW,
                VENDOR_TAG,
                description="Target Humidity",
                unit="percentage",
                **{"value-range": [0, 100, 1]},
            ),
        ),
        extra_fan_props=(
            spec_prop(
                2,
                "vertical-swing",
                "00000017",
                "uint8",
                RW,
                VENDOR_TAG,
                description="Swing Mode",
                **{"value-list": [{"value": v, "description": t} for v, t in SWING_MODES]},
            ),
        ),
        extra_env_props=(
            spec_prop(
                2,
                "relative-humidity",
                "00000023",
                "float",
                RO,
                VENDOR_TAG,
                description="Indoor Humidity",
                unit="percentage",
                **{"value-range": [0, 100, 1]},
            ),
            spec_prop(
                3,
                "outdoor-temperature",
                "00000024",
                "float",
                RO,
                VENDOR_TAG,
                description="Outdoor Temperature",
                unit="celsius",
                **{"value-range": [-40, 80, 0.5]},
            ),
        ),
    )


__getattr__ = make_lazy_spec_getattr(__name__, globals(), {"SPEC_DOC": _build_spec_doc})

_BRP_MODE_FROM_WIRE: dict[str, int] = {
    "0": 0,
    "1": 0,
    "7": 0,
    "2": 2,
    "3": 1,
    "4": 4,
    "6": 3,
}
_BRP_MODE_TO_WIRE: dict[int, str] = {
    0: "0",
    1: "3",
    2: "2",
    3: "6",
    4: "4",
}

_AIRBASE_MODE_FROM_WIRE: dict[str, int] = {
    "0": 3,
    "1": 4,
    "2": 1,
    "3": 0,
    "7": 2,
}
_AIRBASE_MODE_TO_WIRE: dict[int, str] = {
    0: "3",
    1: "2",
    2: "7",
    3: "0",
    4: "1",
}

_BRP_FAN_FROM_WIRE: dict[str, int] = {
    "A": 0,
    "B": 1,
    "3": 2,
    "4": 3,
    "5": 4,
    "6": 5,
    "7": 6,
}
_BRP_FAN_TO_WIRE: dict[int, str] = {
    0: "A",
    1: "B",
    2: "3",
    3: "4",
    4: "5",
    5: "6",
    6: "7",
}

_AIRBASE_FAN_FROM_WIRE: dict[str, int] = {
    "0": 0,
    "1": 2,
    "1a": 2,
    "3": 4,
    "3a": 4,
    "5": 6,
    "5a": 6,
}
_AIRBASE_FAN_TO_WIRE: dict[int, str] = {
    0: "0",
    1: "1",
    2: "1",
    3: "3",
    4: "3",
    5: "5",
    6: "5",
}

_SWING_FROM_WIRE: dict[str, int] = {
    "0": 0,
    "1": 1,
    "2": 2,
    "3": 3,
}
_SWING_TO_WIRE: dict[int, str] = {
    0: "0",
    1: "1",
    2: "2",
    3: "3",
}

_MODE_NAME_TO_CODE: dict[str, int] = {
    "auto": 0,
    "cool": 1,
    "dry": 2,
    "dehumid": 2,
    "fan": 3,
    "fan_only": 3,
    "heat": 4,
}

_FAN_NAME_TO_CODE: dict[str, int] = {
    "auto": 0,
    "quiet": 1,
    "silence": 1,
    "low": 2,
    "medium low": 3,
    "medium_low": 3,
    "medium": 4,
    "medium high": 5,
    "medium_high": 5,
    "high": 6,
}

_SWING_NAME_TO_CODE: dict[str, int] = {
    "off": 0,
    "none": 0,
    "vertical": 1,
    "horizontal": 2,
    "both": 3,
    "3d": 3,
    "on": 1,
}


def make_did(identifier: str) -> str:
    """Build a deterministic ``daikin:<id>`` device identifier."""
    raw = str(identifier or "").strip()
    if raw.startswith(DID_PREFIX):
        return raw
    if "." in raw or (":" in raw and len(norm_mac_compact(raw)) != 12):
        return f"{DID_PREFIX}{raw}"
    compact = norm_mac_compact(raw)
    if compact:
        return f"{DID_PREFIX}{compact}"
    return make_mac_or_raw_did(DID_PREFIX, raw)


def device_info(
    did: str,
    *,
    host: str = "",
    mac: str = "",
    name: str = "",
    variant: str = P.VARIANT_BRP069,
) -> DeviceInfo:
    """Build :class:`DeviceInfo` for one Daikin LAN adapter."""
    mac_colon = norm_mac_colon(mac) if mac else None
    extra: dict[str, Any] = {
        "manufacturer": "Daikin",
        "variant": variant,
    }
    if mac:
        extra["mac"] = norm_mac_compact(mac)
    return DeviceInfo(
        did=make_did(did),
        model=MODEL,
        name=name or f"Daikin AC ({host or did})",
        urn=URN,
        ip=host or None,
        mac=mac_colon,
        protocol="daikin_lan",
        extra=extra,
    )


def _parse_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if text in P._NUMERIC_SENTINELS:
        return None
    try:
        val = float(text)
    except (ValueError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def _parse_int(raw: Any) -> int | None:
    val = _parse_float(raw)
    if val is None:
        return None
    try:
        return round(val)
    except (ValueError, OverflowError):
        return None


def decode_payload(
    payload: Mapping[str, Any],
    *,
    variant: str = P.VARIANT_BRP069,
) -> dict[tuple[int, int], Any]:
    """Decode merged Daikin control/sensor/basic fields into ``{(siid, piid): value}``."""
    out: dict[tuple[int, int], Any] = {}
    if "pow" in payload:
        out[ON] = str(payload["pow"]).strip() == "1"

    mode_map = _AIRBASE_MODE_FROM_WIRE if variant == P.VARIANT_AIRBASE else _BRP_MODE_FROM_WIRE
    raw_mode = str(payload.get("mode") or "").strip()
    if raw_mode in mode_map:
        out[MODE] = mode_map[raw_mode]

    stemp = _parse_float(payload.get("stemp"))
    if stemp is not None:
        out[TARGET_TEMP] = stemp

    shum = _parse_int(payload.get("shum"))
    if shum is not None and 0 <= shum <= 100:
        out[TARGET_HUMIDITY] = shum

    fan_map = _AIRBASE_FAN_FROM_WIRE if variant == P.VARIANT_AIRBASE else _BRP_FAN_FROM_WIRE
    raw_fan = str(payload.get("f_rate") or "").strip()
    raw_fan = raw_fan.lower() if variant == P.VARIANT_AIRBASE else raw_fan.upper()
    if raw_fan in fan_map:
        out[FAN_LEVEL] = fan_map[raw_fan]

    raw_dir = str(payload.get("f_dir") or "").strip()
    if raw_dir in _SWING_FROM_WIRE:
        out[SWING] = _SWING_FROM_WIRE[raw_dir]

    htemp = _parse_float(payload.get("htemp"))
    if htemp is not None:
        out[INDOOR_TEMP] = htemp

    hhum = _parse_float(payload.get("hhum"))
    if hhum is not None and 0.0 <= hhum <= 100.0:
        out[INDOOR_HUMIDITY] = hhum

    otemp = _parse_float(payload.get("otemp"))
    if otemp is not None:
        out[OUTDOOR_TEMP] = otemp

    return out


def _coerce_code(value: Any, name_map: Mapping[str, int], valid_codes: Iterable[int], label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"invalid {label}: {value!r}")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"unsupported {label} code {value!r}")
        code = int(value)
        if code in valid_codes:
            return code
        raise ValueError(f"unsupported {label} code {value!r}")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in name_map:
            return name_map[text]
        if text.isascii() and text.isdigit():
            code = int(text)
            if code in valid_codes:
                return code
    raise ValueError(f"unsupported {label}: {value!r}")


def encode_prop_update(
    prop: tuple[int, int],
    value: Any,
    *,
    variant: str = P.VARIANT_BRP069,
    last_state: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Encode one MIoT-shaped property write into Daikin ``set_control_info`` fields."""
    if prop == ON:
        return {"pow": "1" if coerce_bool(value) else "0"}

    if prop == MODE:
        code = _coerce_code(value, _MODE_NAME_TO_CODE, _BRP_MODE_TO_WIRE, "mode")
        if variant == P.VARIANT_AIRBASE:
            return {"mode": _AIRBASE_MODE_TO_WIRE[code]}
        if code == 0 and last_state and last_state.get("mode") in ("0", "1", "7"):
            return {"mode": str(last_state["mode"])}
        return {"mode": _BRP_MODE_TO_WIRE[code]}

    if prop == TARGET_TEMP:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            try:
                temp = float(str(value).strip())
            except ValueError as exc:
                raise ValueError(f"invalid target temperature: {value!r}") from exc
        else:
            temp = float(value)
        if not math.isfinite(temp):
            raise ValueError(f"invalid target temperature: {value!r}")
        clamped = max(10.0, min(40.0, temp))
        if variant == P.VARIANT_AIRBASE:
            return {"stemp": str(round(clamped))}
        return {"stemp": f"{round(clamped * 2.0) / 2.0:.1f}"}

    if prop == TARGET_HUMIDITY:
        if isinstance(value, bool):
            raise ValueError(f"invalid target humidity: {value!r}")
        try:
            hf = float(value)
            if not math.isfinite(hf):
                raise ValueError("non-finite")
            hum = round(hf)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"invalid target humidity: {value!r}") from exc
        return {"shum": str(max(0, min(100, hum)))}

    if prop == FAN_LEVEL:
        code = _coerce_code(value, _FAN_NAME_TO_CODE, _BRP_FAN_TO_WIRE, "fan_level")
        fan_map = _AIRBASE_FAN_TO_WIRE if variant == P.VARIANT_AIRBASE else _BRP_FAN_TO_WIRE
        return {"f_rate": fan_map[code]}

    if prop == SWING:
        code = _coerce_code(value, _SWING_NAME_TO_CODE, _SWING_TO_WIRE, "swing")
        return {"f_dir": _SWING_TO_WIRE[code]}

    raise ValueError(f"property {prop[0]}.{prop[1]} is read-only or unsupported")


class DaikinConverter:
    """:class:`unihome.platforms.base.Converter` for Daikin LAN air conditioners."""

    __slots__ = ()

    name = "daikin_lan"

    @staticmethod
    def _variant(device: DeviceInfo | None) -> str:
        if device is not None:
            v = device.extra.get("variant")
            if isinstance(v, str) and v:
                return v
        return P.VARIANT_BRP069

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        if not isinstance(payload, Mapping):
            return [], []
        variant = str(payload.get("_variant") or self._variant(device))
        did = device.did if device is not None else make_did(str(payload.get("mac") or "unknown"))
        props = decode_payload(payload, variant=variant)
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
        last_state: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        variant = self._variant(device)
        updates: dict[str, str] = {}
        for pv in values:
            updates.update(
                encode_prop_update(
                    (pv.key.siid, pv.key.piid),
                    pv.value,
                    variant=variant,
                    last_state=last_state,
                )
            )
        return updates

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("Daikin LAN units have no actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[str, str]:
        ep = P.endpoint_paths(self._variant(device))
        return (ep.control_info, ep.sensor_info)


CONVERTER = DaikinConverter()
