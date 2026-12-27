"""MIoT-shaped models and pure DP <-> PropValue converters for Tuya Local LAN devices."""
from __future__ import annotations

from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
import math
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    HVAC_MODES as CLIMATE_MODES,
    RO,
    RW,
    climate_spec_doc,
    make_prefixed_did,
    parse_prefixed_did,
    props_map_to_values,
    spec_prop,
)

DID_PREFIX = "tuya:"

MODEL_SWITCH = "tuya.switch.lan"
MODEL_CLIMATE = "tuya.climate.lan"
MODEL_COVER = "tuya.cover.lan"

URN_SWITCH = "urn:miot-spec-v2:device:switch:0000A003:tuya-lan:1"
URN_CLIMATE = "urn:miot-spec-v2:device:air-conditioner:0000A004:tuya-lan:1"
URN_COVER = "urn:miot-spec-v2:device:curtain:0000A00C:tuya-lan:1"

# Switch / multi-gang plug properties
SW_1 = (2, 1)
SW_2 = (3, 1)
SW_3 = (4, 1)
SW_4 = (5, 1)
SW_CURRENT = (6, 1)
SW_POWER = (6, 2)
SW_VOLTAGE = (6, 3)

# Climate / thermostat properties (matches _lan_common.climate_spec_doc)
CLIMATE_ON = (2, 1)
CLIMATE_MODE = (2, 2)
CLIMATE_TARGET_TEMP = (2, 3)
CLIMATE_FAN = (3, 1)
CLIMATE_CURRENT_TEMP = (4, 1)

# Cover / curtain properties
COVER_MOTOR = (2, 1)
COVER_TARGET_POS = (2, 2)
COVER_CURRENT_POS = (2, 3)

CLIMATE_FANS: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Low"),
    (2, "Medium"),
    (3, "High"),
)
COVER_MOTORS: tuple[tuple[int, str], ...] = (
    (0, "Open"),
    (1, "Stop"),
    (2, "Close"),
)

_CLIMATE_MODE_DECODE: dict[str, int] = {
    "auto": 0,
    "smart": 0,
    "cold": 1,
    "cool": 1,
    "cooling": 1,
    "dry": 2,
    "wet": 2,
    "dehumidify": 2,
    "wind": 3,
    "fan": 3,
    "hot": 4,
    "heat": 4,
    "heating": 4,
    "manual": 4,
}
_CLIMATE_MODE_ENCODE: dict[int, str] = {
    0: "auto",
    1: "cold",
    2: "dry",
    3: "wind",
    4: "hot",
}

_CLIMATE_FAN_DECODE: dict[str, int] = {
    "auto": 0,
    "low": 1,
    "quiet": 1,
    "sleep": 1,
    "mid": 2,
    "middle": 2,
    "medium": 2,
    "high": 3,
    "strong": 3,
    "turbo": 3,
}
_CLIMATE_FAN_ENCODE: dict[int, str] = {
    0: "auto",
    1: "low",
    2: "mid",
    3: "high",
}

_COVER_MOTOR_DECODE: dict[str, int] = {
    "open": 0,
    "up": 0,
    "stop": 1,
    "pause": 1,
    "close": 2,
    "down": 2,
}
_COVER_MOTOR_ENCODE: dict[int, str] = {
    0: "open",
    1: "stop",
    2: "close",
}

_MODEL_URNS: dict[str, str] = {
    MODEL_SWITCH: URN_SWITCH,
    MODEL_CLIMATE: URN_CLIMATE,
    MODEL_COVER: URN_COVER,
}


def get_switch_spec_doc() -> dict[str, Any]:
    """Lazily build and cache ``SWITCH_SPEC_DOC``."""
    doc = globals().get("SWITCH_SPEC_DOC")
    if doc is None:
        doc = {
            "type": URN_SWITCH,
            "description": "Tuya LAN Switch / Smart Plug",
            "services": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:service:device-information:00007801:tuya-lan:1",
                    "description": "Device Information",
                    "properties": [],
                },
                *[
                    {
                        "iid": idx + 1,
                        "type": "urn:miot-spec-v2:service:switch:0000780C:tuya-lan:1",
                        "description": f"Switch {idx}",
                        "properties": [
                            spec_prop(
                                1,
                                "on",
                                "00000006",
                                "bool",
                                RW,
                                "tuya-lan",
                                description=f"Switch {idx}",
                            ),
                        ],
                    }
                    for idx in range(1, 5)
                ],
                {
                    "iid": 6,
                    "type": "urn:miot-spec-v2:service:power-consumption:0000780E:tuya-lan:1",
                    "description": "Power Consumption",
                    "properties": [
                        spec_prop(
                            1,
                            "electric-current",
                            "00000067",
                            "float",
                            RO,
                            "tuya-lan",
                            description="Current",
                            unit="ampere",
                            **{"value-range": [0.0, 100.0, 0.001]},
                        ),
                        spec_prop(
                            2,
                            "electric-power",
                            "00000066",
                            "float",
                            RO,
                            "tuya-lan",
                            description="Power",
                            unit="watt",
                            **{"value-range": [0.0, 100000.0, 0.1]},
                        ),
                        spec_prop(
                            3,
                            "voltage",
                            "00000068",
                            "float",
                            RO,
                            "tuya-lan",
                            description="Voltage",
                            unit="volt",
                            **{"value-range": [0.0, 500.0, 0.1]},
                        ),
                    ],
                },
            ],
        }
        globals()["SWITCH_SPEC_DOC"] = doc
    return doc


def get_climate_spec_doc() -> dict[str, Any]:
    """Lazily build and cache ``CLIMATE_SPEC_DOC``."""
    doc = globals().get("CLIMATE_SPEC_DOC")
    if doc is None:
        doc = climate_spec_doc(
            urn=URN_CLIMATE,
            vendor_tag="tuya-lan",
            description="Tuya LAN Thermostat / AC",
            modes=CLIMATE_MODES,
            fans=CLIMATE_FANS,
            temp_min=5.0,
            temp_max=35.0,
            temp_step=0.5,
        )
        globals()["CLIMATE_SPEC_DOC"] = doc
    return doc


def get_cover_spec_doc() -> dict[str, Any]:
    """Lazily build and cache ``COVER_SPEC_DOC``."""
    doc = globals().get("COVER_SPEC_DOC")
    if doc is None:
        doc = {
            "type": URN_COVER,
            "description": "Tuya LAN Curtain / Cover",
            "services": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:service:device-information:00007801:tuya-lan:1",
                    "description": "Device Information",
                    "properties": [],
                },
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:curtain:00007812:tuya-lan:1",
                    "description": "Curtain",
                    "properties": [
                        spec_prop(
                            1,
                            "motor-control",
                            "00000033",
                            "uint8",
                            RW,
                            "tuya-lan",
                            description="Motor Control",
                            **{
                                "value-list": [
                                    {"value": v, "description": desc} for v, desc in COVER_MOTORS
                                ]
                            },
                        ),
                        spec_prop(
                            2,
                            "target-position",
                            "00000035",
                            "uint8",
                            RW,
                            "tuya-lan",
                            description="Target Position",
                            unit="percentage",
                            **{"value-range": [0, 100, 1]},
                        ),
                        spec_prop(
                            3,
                            "current-position",
                            "00000034",
                            "uint8",
                            RO,
                            "tuya-lan",
                            description="Current Position",
                            unit="percentage",
                            **{"value-range": [0, 100, 1]},
                        ),
                    ],
                },
            ],
        }
        globals()["COVER_SPEC_DOC"] = doc
    return doc


_SPEC_FACTORIES: dict[str, Callable[[], dict[str, Any]]] = {
    MODEL_SWITCH: get_switch_spec_doc,
    MODEL_CLIMATE: get_climate_spec_doc,
    MODEL_COVER: get_cover_spec_doc,
}


def normalize_model(model: str | None) -> str:
    """Resolve a Tuya model name or category alias to one of the 3 canonical models."""
    raw = str(model or MODEL_SWITCH).strip().lower()
    if raw in _MODEL_URNS:
        return raw
    if any(tok in raw for tok in ("climate", "thermostat", "ac", "hvac", "kt")):
        return MODEL_CLIMATE
    if any(tok in raw for tok in ("cover", "curtain", "blind", "shade", "cl")):
        return MODEL_COVER
    return MODEL_SWITCH


def urn_for_model(model: str | None) -> str:
    """Return the MIoT URN for *model* without materializing ``SPEC_DOC``."""
    return _MODEL_URNS[normalize_model(model)]


def spec_factory_for_model(model: str | None) -> tuple[str, Callable[[], dict[str, Any]]]:
    """Return ``(urn, lazy_spec_builder)`` for *model*."""
    canon = normalize_model(model)
    return _MODEL_URNS[canon], _SPEC_FACTORIES[canon]


def spec_for_model(model: str | None) -> tuple[str, dict[str, Any]]:
    """Return ``(urn, spec_doc)`` for *model*."""
    canon = normalize_model(model)
    return _MODEL_URNS[canon], _SPEC_FACTORIES[canon]()


def make_did(device_id: str) -> str:
    """Build a canonical UniHome ``tuya:<device_id>`` identifier."""
    return make_prefixed_did(DID_PREFIX, device_id)


def parse_did(did: str) -> str | None:
    """Extract the raw Tuya ``device_id`` from ``tuya:<device_id>`` or return None."""
    return parse_prefixed_did(DID_PREFIX, did)


def device_info(
    device_id: str,
    *,
    model: str = MODEL_SWITCH,
    host: str = "",
    name: str = "",
    version: str = "3.3",
    product_key: str = "",
    dp_map: Mapping[str, str] | None = None,
    temp_scale: float = 1.0,
) -> DeviceInfo:
    """Construct a :class:`DeviceInfo` for a Tuya LAN device."""
    canon_model = normalize_model(model)
    urn = urn_for_model(canon_model)
    extra: dict[str, Any] = {
        "manufacturer": "Tuya",
        "tuya_version": str(version or "3.3"),
        "temp_scale": _safe_temp_scale(temp_scale),
    }
    if product_key:
        extra["product_key"] = str(product_key)
    if dp_map:
        extra["dp_map"] = {str(k): str(v) for k, v in dp_map.items()}
    return DeviceInfo(
        did=make_did(device_id),
        model=canon_model,
        name=name or f"Tuya {device_id[-6:]}",
        urn=urn,
        ip=host or None,
        protocol="tuya_lan",
        extra=extra,
    )


_BOOL_TRUE = frozenset({"1", "true", "on", "yes"})
_CLIMATE_MODE_INTS = frozenset(range(5))
_CLIMATE_FAN_INTS = frozenset(range(4))
_COVER_MOTOR_INTS = frozenset(range(3))
_SWITCH_PROPS = frozenset({SW_1, SW_2, SW_3, SW_4})
_SWITCH_SCALE10_PROPS = frozenset({SW_POWER, SW_VOLTAGE})
_CLIMATE_TEMP_PROPS = frozenset({CLIMATE_TARGET_TEMP, CLIMATE_CURRENT_TEMP})
_COVER_POS_PROPS = frozenset({COVER_TARGET_POS, COVER_CURRENT_POS})


def _safe_temp_scale(raw: Any) -> float:
    if raw is None or isinstance(raw, bool):
        return 1.0
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 1.0
    return val if math.isfinite(val) and val > 0.0 else 1.0


def _as_bool(val: Any) -> bool:
    if isinstance(val, str):
        return val.strip().lower() in _BOOL_TRUE
    return bool(val)


def _as_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return fval if math.isfinite(fval) else None


def _as_int(val: Any) -> int | None:
    fval = _as_float(val)
    return None if fval is None else round(fval)


def _decode_enum(val: Any, str_map: Mapping[str, int], valid_ints: Container[int]) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val in valid_ints else None
    text = str(val).strip().lower()
    if text in str_map:
        return str_map[text]
    if text.isascii() and text.isdigit():
        num = int(text)
        return num if num in valid_ints else None
    return None


def _encode_enum(val: Any, str_to_int: Mapping[str, int], int_to_wire: Mapping[int, str]) -> str:
    if isinstance(val, str):
        low = val.strip().lower()
        if low in str_to_int:
            return int_to_wire[str_to_int[low]]
        if low.isascii() and low.isdigit() and int(low) in int_to_wire:
            return int_to_wire[int(low)]
        raise ValueError(f"unsupported enum value {val!r}")
    num = _as_int(val)
    if num is None or num not in int_to_wire:
        raise ValueError(f"unsupported enum value {val!r}")
    return int_to_wire[num]


@dataclass(frozen=True, slots=True)
class _DpBinding:
    prop: tuple[int, int]
    role: str
    default_dp: str
    writable: bool


_SWITCH_BINDINGS: tuple[_DpBinding, ...] = (
    _DpBinding(SW_1, "switch_1", "1", True),
    _DpBinding(SW_2, "switch_2", "2", True),
    _DpBinding(SW_3, "switch_3", "3", True),
    _DpBinding(SW_4, "switch_4", "4", True),
    _DpBinding(SW_CURRENT, "current", "18", False),
    _DpBinding(SW_POWER, "power", "19", False),
    _DpBinding(SW_VOLTAGE, "voltage", "20", False),
)

_CLIMATE_BINDINGS: tuple[_DpBinding, ...] = (
    _DpBinding(CLIMATE_ON, "on", "1", True),
    _DpBinding(CLIMATE_TARGET_TEMP, "target_temperature", "2", True),
    _DpBinding(CLIMATE_CURRENT_TEMP, "current_temperature", "3", False),
    _DpBinding(CLIMATE_MODE, "mode", "4", True),
    _DpBinding(CLIMATE_FAN, "fan_level", "5", True),
)

_COVER_BINDINGS: tuple[_DpBinding, ...] = (
    _DpBinding(COVER_MOTOR, "motor", "1", True),
    _DpBinding(COVER_TARGET_POS, "target_position", "2", True),
    _DpBinding(COVER_CURRENT_POS, "current_position", "3", False),
)


class _BaseTuyaConverter:
    """Base converter translating Tuya DPs to/from MIoT-shaped properties."""

    __slots__ = ()

    name: str = ""
    model: str = ""
    bindings: tuple[_DpBinding, ...] = ()
    _by_prop: Mapping[tuple[int, int], _DpBinding] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.bindings:
            cls._by_prop = {b.prop: b for b in cls.bindings}

    def _dp_for_binding(self, b: _DpBinding, dp_map: Mapping[str, str] | None) -> str:
        if dp_map:
            prop_key = f"{b.prop[0]}.{b.prop[1]}"
            if prop_key in dp_map:
                return str(dp_map[prop_key])
            if b.role in dp_map:
                return str(dp_map[b.role])
        return b.default_dp

    def _extract_dps(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            return {}
        if isinstance(payload.get("dps"), Mapping):
            return {str(k): v for k, v in payload["dps"].items()}
        data = payload.get("data")
        if isinstance(data, Mapping) and isinstance(data.get("dps"), Mapping):
            return {str(k): v for k, v in data["dps"].items()}
        return {str(k): v for k, v in payload.items()}

    def decode_props(
        self,
        dps: Mapping[str, Any],
        *,
        dp_map: Mapping[str, str] | None = None,
        temp_scale: float = 1.0,
    ) -> dict[tuple[int, int], Any]:
        raise NotImplementedError

    def encode_prop(
        self,
        prop: tuple[int, int],
        value: Any,
        *,
        temp_scale: float = 1.0,
    ) -> Any:
        raise NotImplementedError

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        dps = self._extract_dps(payload)
        if not dps:
            return {}
        extra = device.extra if device is not None else {}
        dp_map = extra.get("dp_map") if isinstance(extra, Mapping) else None
        temp_scale = _safe_temp_scale(extra.get("temp_scale", 1.0)) if isinstance(extra, Mapping) else 1.0
        return self.decode_props(dps, dp_map=dp_map, temp_scale=temp_scale)

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        props = self.decode_map(payload, device=device)
        if not props:
            return [], []
        did = device.did if device is not None else make_did("unknown")
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        extra = device.extra if device is not None else {}
        dp_map = extra.get("dp_map") if isinstance(extra, Mapping) else None
        temp_scale = _safe_temp_scale(extra.get("temp_scale", 1.0)) if isinstance(extra, Mapping) else 1.0
        by_prop = self._by_prop
        dps: dict[str, Any] = {}
        for pv in values:
            prop = (pv.key.siid, pv.key.piid)
            binding = by_prop.get(prop)
            if binding is None or not binding.writable:
                raise ValueError(f"{self.model}: property {prop[0]}.{prop[1]} is not writable")
            dp_id = self._dp_for_binding(binding, dp_map)
            dps[dp_id] = self.encode_prop(prop, pv.value, temp_scale=temp_scale)
        return dps

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError(f"{self.model} defines no actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> list[str]:
        extra = device.extra if device is not None else {}
        dp_map = extra.get("dp_map") if isinstance(extra, Mapping) else None
        by_prop = self._by_prop
        out: list[str] = []
        for k in keys:
            binding = by_prop.get((k.siid, k.piid))
            if binding is not None:
                dp_id = self._dp_for_binding(binding, dp_map)
                if dp_id not in out:
                    out.append(dp_id)
        return out


class TuyaSwitchConverter(_BaseTuyaConverter):
    """Converter for ``tuya.switch.lan`` (1-4 switch channels + energy telemetry)."""

    __slots__ = ()

    name = "tuya_switch"
    model = MODEL_SWITCH
    bindings = _SWITCH_BINDINGS

    def decode_props(
        self,
        dps: Mapping[str, Any],
        *,
        dp_map: Mapping[str, str] | None = None,
        temp_scale: float = 1.0,
    ) -> dict[tuple[int, int], Any]:
        del temp_scale
        out: dict[tuple[int, int], Any] = {}
        for b in self.bindings:
            dp_id = self._dp_for_binding(b, dp_map)
            if dp_id not in dps:
                continue
            raw = dps[dp_id]
            if b.prop in _SWITCH_PROPS:
                out[b.prop] = _as_bool(raw)
            elif b.prop == SW_CURRENT:
                num = _as_float(raw)
                if num is not None:
                    out[b.prop] = round(num / 1000.0, 3)
            elif b.prop in _SWITCH_SCALE10_PROPS:
                num = _as_float(raw)
                if num is not None:
                    out[b.prop] = round(num / 10.0, 1)
        return out

    def encode_prop(
        self,
        prop: tuple[int, int],
        value: Any,
        *,
        temp_scale: float = 1.0,
    ) -> Any:
        del temp_scale
        if prop in _SWITCH_PROPS:
            return _as_bool(value)
        raise ValueError(f"{self.model}: property {prop[0]}.{prop[1]} is read-only")


class TuyaClimateConverter(_BaseTuyaConverter):
    """Converter for ``tuya.climate.lan`` (thermostat / air-conditioner)."""

    __slots__ = ()

    name = "tuya_climate"
    model = MODEL_CLIMATE
    bindings = _CLIMATE_BINDINGS

    def decode_props(
        self,
        dps: Mapping[str, Any],
        *,
        dp_map: Mapping[str, str] | None = None,
        temp_scale: float = 1.0,
    ) -> dict[tuple[int, int], Any]:
        scale = _safe_temp_scale(temp_scale)
        out: dict[tuple[int, int], Any] = {}
        for b in self.bindings:
            dp_id = self._dp_for_binding(b, dp_map)
            if dp_id not in dps:
                continue
            raw = dps[dp_id]
            if b.prop == CLIMATE_ON:
                out[b.prop] = _as_bool(raw)
            elif b.prop in _CLIMATE_TEMP_PROPS:
                num = _as_float(raw)
                if num is not None:
                    out[b.prop] = round(num / scale, 2)
            elif b.prop == CLIMATE_MODE:
                mode = _decode_enum(raw, _CLIMATE_MODE_DECODE, _CLIMATE_MODE_INTS)
                if mode is not None:
                    out[b.prop] = mode
            elif b.prop == CLIMATE_FAN:
                fan = _decode_enum(raw, _CLIMATE_FAN_DECODE, _CLIMATE_FAN_INTS)
                if fan is not None:
                    out[b.prop] = fan
        return out

    def encode_prop(
        self,
        prop: tuple[int, int],
        value: Any,
        *,
        temp_scale: float = 1.0,
    ) -> Any:
        scale = _safe_temp_scale(temp_scale)
        if prop == CLIMATE_ON:
            return _as_bool(value)
        if prop == CLIMATE_TARGET_TEMP:
            num = _as_float(value)
            if num is None:
                raise ValueError("target temperature must be numeric")
            clamped = max(5.0, min(35.0, num))
            scaled = clamped * scale
            return round(scaled) if abs(scaled - round(scaled)) < 1e-6 else round(scaled, 1)
        if prop == CLIMATE_MODE:
            return _encode_enum(value, _CLIMATE_MODE_DECODE, _CLIMATE_MODE_ENCODE)
        if prop == CLIMATE_FAN:
            return _encode_enum(value, _CLIMATE_FAN_DECODE, _CLIMATE_FAN_ENCODE)
        raise ValueError(f"{self.model}: property {prop[0]}.{prop[1]} is read-only")


class TuyaCoverConverter(_BaseTuyaConverter):
    """Converter for ``tuya.cover.lan`` (curtain / blind motor)."""

    __slots__ = ()

    name = "tuya_cover"
    model = MODEL_COVER
    bindings = _COVER_BINDINGS

    def decode_props(
        self,
        dps: Mapping[str, Any],
        *,
        dp_map: Mapping[str, str] | None = None,
        temp_scale: float = 1.0,
    ) -> dict[tuple[int, int], Any]:
        del temp_scale
        out: dict[tuple[int, int], Any] = {}
        for b in self.bindings:
            dp_id = self._dp_for_binding(b, dp_map)
            if dp_id not in dps:
                continue
            raw = dps[dp_id]
            if b.prop == COVER_MOTOR:
                motor = _decode_enum(raw, _COVER_MOTOR_DECODE, _COVER_MOTOR_INTS)
                if motor is not None:
                    out[b.prop] = motor
            elif b.prop in _COVER_POS_PROPS:
                pos = _as_int(raw)
                if pos is not None:
                    out[b.prop] = max(0, min(100, pos))
        return out

    def encode_prop(
        self,
        prop: tuple[int, int],
        value: Any,
        *,
        temp_scale: float = 1.0,
    ) -> Any:
        del temp_scale
        if prop == COVER_MOTOR:
            return _encode_enum(value, _COVER_MOTOR_DECODE, _COVER_MOTOR_ENCODE)
        if prop == COVER_TARGET_POS:
            pos = _as_int(value)
            if pos is None:
                raise ValueError("cover target position must be an integer")
            return max(0, min(100, pos))
        raise ValueError(f"{self.model}: property {prop[0]}.{prop[1]} is read-only")


_CONVERTERS: dict[str, _BaseTuyaConverter] = {
    MODEL_SWITCH: TuyaSwitchConverter(),
    MODEL_CLIMATE: TuyaClimateConverter(),
    MODEL_COVER: TuyaCoverConverter(),
}
CONVERTERS = _CONVERTERS


def converter_for_model(model: str | None) -> _BaseTuyaConverter:
    """Return the converter instance matching *model*."""
    return _CONVERTERS[normalize_model(model)]


def __getattr__(name: str) -> Any:
    if name == "SWITCH_SPEC_DOC":
        return get_switch_spec_doc()
    if name == "CLIMATE_SPEC_DOC":
        return get_climate_spec_doc()
    if name == "COVER_SPEC_DOC":
        return get_cover_spec_doc()
    if name == "MODEL_SPECS":
        specs = {
            MODEL_SWITCH: (URN_SWITCH, get_switch_spec_doc()),
            MODEL_CLIMATE: (URN_CLIMATE, get_climate_spec_doc()),
            MODEL_COVER: (URN_COVER, get_cover_spec_doc()),
        }
        globals()["MODEL_SPECS"] = specs
        return specs
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(
        set(globals())
        | {"CLIMATE_SPEC_DOC", "COVER_SPEC_DOC", "MODEL_SPECS", "SWITCH_SPEC_DOC"}
    )
