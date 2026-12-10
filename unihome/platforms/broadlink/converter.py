"""Broadlink / AUX LAN <-> UniHome MIoT-shaped property converters (pure; no I/O)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.platforms._lan_common import (
    RO,
    RW,
    climate_spec_doc,
    norm_mac_colon,
    norm_mac_compact,
    spec_prop,
)

from . import protocol as P

MODEL_AC = "aux.ac.lan"
MODEL_PLUG = "broadlink.plug.lan"
URN_AC = "urn:miot-spec-v2:device:air-conditioner:0000A004:aux-lan:1"
URN_PLUG = "urn:miot-spec-v2:device:outlet:0000A002:broadlink-plug:1"
DID_PREFIX = "broadlink:"

_VENDOR_AC = "aux-lan"
_VENDOR_PLUG = "broadlink-plug"

# Air Conditioner (siid, piid)
AC_ON = (2, 1)
AC_MODE = (2, 2)
AC_TARGET_TEMP = (2, 3)
AC_PRESET = (2, 4)
AC_SLEEP = (2, 5)
AC_HEALTH = (2, 6)
AC_CLEAN = (2, 7)
AC_DISPLAY = (2, 8)
AC_FAN_LEVEL = (3, 1)
AC_SWING_V = (3, 2)
AC_SWING_H = (3, 3)
AC_AMBIENT_TEMP = (4, 1)

# Smart Plug (siid, piid)
PLUG_ON = (2, 1)
PLUG_POWER_W = (3, 1)

_AC_MODES: tuple[tuple[int, str], ...] = (
    (int(P.HvacMode.AUTO), "Auto"),
    (int(P.HvacMode.COOL), "Cool"),
    (int(P.HvacMode.DRY), "Dry"),
    (int(P.HvacMode.HEAT), "Heat"),
    (int(P.HvacMode.FAN), "Fan"),
)

_AC_FANS: tuple[tuple[int, str], ...] = (
    (int(P.HvacSpeed.AUTO), "Auto"),
    (int(P.HvacSpeed.LOW), "Low"),
    (int(P.HvacSpeed.MID), "Medium"),
    (int(P.HvacSpeed.HIGH), "High"),
)

_AC_PRESETS: tuple[tuple[int, str], ...] = (
    (int(P.HvacPreset.NORMAL), "Normal"),
    (int(P.HvacPreset.TURBO), "Turbo"),
    (int(P.HvacPreset.MUTE), "Mute"),
)

_AC_SWING_V: tuple[tuple[int, str], ...] = (
    (int(P.HvacSwVert.ON), "On"),
    (int(P.HvacSwVert.POS1), "Position 1"),
    (int(P.HvacSwVert.POS2), "Position 2"),
    (int(P.HvacSwVert.POS3), "Position 3"),
    (int(P.HvacSwVert.POS4), "Position 4"),
    (int(P.HvacSwVert.POS5), "Position 5"),
    (int(P.HvacSwVert.OFF), "Off"),
)

_AC_SWING_H: tuple[tuple[int, str], ...] = (
    (int(P.HvacSwHoriz.ON), "On"),
    (int(P.HvacSwHoriz.OFF), "Off"),
)

_MODE_ALIASES: dict[str, P.HvacMode] = {
    "auto": P.HvacMode.AUTO,
    "cool": P.HvacMode.COOL,
    "dry": P.HvacMode.DRY,
    "dehumidify": P.HvacMode.DRY,
    "heat": P.HvacMode.HEAT,
    "fan": P.HvacMode.FAN,
    "fan_only": P.HvacMode.FAN,
}

_SPEED_ALIASES: dict[str, P.HvacSpeed] = {
    "high": P.HvacSpeed.HIGH,
    "mid": P.HvacSpeed.MID,
    "medium": P.HvacSpeed.MID,
    "low": P.HvacSpeed.LOW,
    "auto": P.HvacSpeed.AUTO,
}

_PRESET_ALIASES: dict[str, P.HvacPreset] = {
    "normal": P.HvacPreset.NORMAL,
    "none": P.HvacPreset.NORMAL,
    "turbo": P.HvacPreset.TURBO,
    "boost": P.HvacPreset.TURBO,
    "mute": P.HvacPreset.MUTE,
    "quiet": P.HvacPreset.MUTE,
}

_SWING_V_ALIASES: dict[str, P.HvacSwVert] = {
    "on": P.HvacSwVert.ON,
    "pos1": P.HvacSwVert.POS1,
    "position 1": P.HvacSwVert.POS1,
    "pos2": P.HvacSwVert.POS2,
    "position 2": P.HvacSwVert.POS2,
    "pos3": P.HvacSwVert.POS3,
    "position 3": P.HvacSwVert.POS3,
    "pos4": P.HvacSwVert.POS4,
    "position 4": P.HvacSwVert.POS4,
    "pos5": P.HvacSwVert.POS5,
    "position 5": P.HvacSwVert.POS5,
    "off": P.HvacSwVert.OFF,
}

_SWING_H_ALIASES: dict[str, P.HvacSwHoriz] = {
    "on": P.HvacSwHoriz.ON,
    "off": P.HvacSwHoriz.OFF,
}

def _build_spec_doc_ac() -> dict[str, Any]:
    return climate_spec_doc(
        urn=URN_AC,
        vendor_tag=_VENDOR_AC,
        description="AUX / Broadlink Wi-Fi Air Conditioner",
        modes=_AC_MODES,
        fans=_AC_FANS,
        temp_min=P.TEMP_MIN,
        temp_max=P.TEMP_MAX,
        temp_step=P.TEMP_STEP,
        extra_ac_props=(
            spec_prop(
                4,
                "preset",
                "00000030",
                "uint8",
                RW,
                _VENDOR_AC,
                description="Preset",
                **{"value-list": [{"value": v, "description": t} for v, t in _AC_PRESETS]},
            ),
            spec_prop(5, "sleep", "00000031", "bool", RW, _VENDOR_AC, description="Sleep Mode"),
            spec_prop(6, "health", "00000032", "bool", RW, _VENDOR_AC, description="Health Mode"),
            spec_prop(7, "clean", "00000033", "bool", RW, _VENDOR_AC, description="Self Clean"),
            spec_prop(8, "screen-on", "00000034", "bool", RW, _VENDOR_AC, description="Display"),
        ),
        extra_fan_props=(
            spec_prop(
                2,
                "vertical-swing",
                "00000018",
                "uint8",
                RW,
                _VENDOR_AC,
                description="Vertical Swing",
                **{"value-list": [{"value": v, "description": t} for v, t in _AC_SWING_V]},
            ),
            spec_prop(
                3,
                "horizontal-swing",
                "00000019",
                "uint8",
                RW,
                _VENDOR_AC,
                description="Horizontal Swing",
                **{"value-list": [{"value": v, "description": t} for v, t in _AC_SWING_H]},
            ),
        ),
    )


def _build_spec_doc_plug() -> dict[str, Any]:
    return {
        "type": URN_PLUG,
        "description": "Broadlink Smart Plug",
        "services": [
            {
                "iid": 1,
                "type": f"urn:miot-spec-v2:service:device-information:00007801:{_VENDOR_PLUG}:1",
                "description": "Device Information",
                "properties": [],
            },
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:outlet:0000780A:{_VENDOR_PLUG}:1",
                "description": "Outlet",
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, _VENDOR_PLUG, description="Switch Status"),
                ],
            },
            {
                "iid": 3,
                "type": f"urn:miot-spec-v2:service:power-consumption:0000780E:{_VENDOR_PLUG}:1",
                "description": "Power Consumption",
                "properties": [
                    spec_prop(
                        1,
                        "electric-power",
                        "00000004",
                        "float",
                        RO,
                        _VENDOR_PLUG,
                        description="Power",
                        unit="watt",
                        **{"value-range": [0, 10000, 0.01]},
                    ),
                ],
            },
        ],
    }


def __getattr__(name: str) -> Any:
    if name == "SPEC_DOC_AC":
        val = _build_spec_doc_ac()
        globals()["SPEC_DOC_AC"] = val
        return val
    if name == "SPEC_DOC_PLUG":
        val = _build_spec_doc_plug()
        globals()["SPEC_DOC_PLUG"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def make_did(identifier: str | bytes | bytearray) -> str:
    """Return canonical ``broadlink:<HEX_MAC_OR_HOST>`` device ID."""
    if isinstance(identifier, (bytes, bytearray)):
        compact = norm_mac_compact(identifier)
        return f"{DID_PREFIX}{compact}"
    raw = str(identifier or "").strip()
    if raw.startswith(DID_PREFIX):
        raw = raw[len(DID_PREFIX) :]
    compact = norm_mac_compact(raw)
    if len(compact) == 12 and all(c in "0123456789ABCDEF" for c in compact):
        return f"{DID_PREFIX}{compact}"
    return f"{DID_PREFIX}{raw}"


def device_info(
    did: str,
    *,
    model: str,
    host: str = "",
    mac: str | bytes = "",
    name: str = "",
    devtype: int = 0,
    is_locked: bool = False,
) -> DeviceInfo:
    """Construct a UniHome :class:`DeviceInfo` for a Broadlink / AUX LAN device."""
    is_ac = model == MODEL_AC
    urn = URN_AC if is_ac else URN_PLUG
    default_name = f"AUX AC {host}".strip() if is_ac else f"Broadlink Plug {host}".strip()
    mac_colon = norm_mac_colon(mac) if mac else None
    extra: dict[str, Any] = {
        "manufacturer": "AUX / Broadlink" if is_ac else "Broadlink",
        "devtype": int(devtype),
        "kind": P.devtype_kind(devtype) if devtype else ("hvac" if is_ac else "sp2"),
        "is_locked": bool(is_locked),
    }
    if mac:
        extra["mac"] = norm_mac_compact(mac)
    return DeviceInfo(
        did=did,
        model=model,
        name=name or default_name,
        urn=urn,
        ip=host or None,
        mac=mac_colon,
        protocol="broadlink",
        extra=extra,
    )


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    parsed = safe_bool(value)
    if parsed is not None:
        return parsed
    raise ValueError(f"expected boolean value, got {value!r}")


def _coerce_enum(value: Any, enum_cls: type[Any], aliases: Mapping[str, Any]) -> Any:
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, bool):
        raise ValueError(f"invalid {enum_cls.__name__} value {value!r}")
    if isinstance(value, (int, float)) and float(value).is_integer():
        return enum_cls(int(value))
    text = str(value or "").strip().lower()
    if text in aliases:
        return aliases[text]
    if text.isdigit():
        return enum_cls(int(text))
    raise ValueError(f"invalid {enum_cls.__name__} value {value!r}")


def _coerce_swing_v(value: Any) -> P.HvacSwVert:
    if isinstance(value, bool):
        return P.HvacSwVert.ON if value else P.HvacSwVert.OFF
    return _coerce_enum(value, P.HvacSwVert, _SWING_V_ALIASES)


def _coerce_swing_h(value: Any) -> P.HvacSwHoriz:
    if isinstance(value, bool):
        return P.HvacSwHoriz.ON if value else P.HvacSwHoriz.OFF
    return _coerce_enum(value, P.HvacSwHoriz, _SWING_H_ALIASES)


def default_ac_state() -> P.AuxHvacState:
    """Return safe baseline :class:`AuxHvacState` when writing before first read."""
    return P.AuxHvacState(
        power=False,
        target_temp=24.0,
        mode=P.HvacMode.COOL,
        speed=P.HvacSpeed.AUTO,
        preset=P.HvacPreset.NORMAL,
        swing_h=P.HvacSwHoriz.OFF,
        swing_v=P.HvacSwVert.OFF,
    )


class _BaseBroadlinkConverter:
    """Shared base for Broadlink / AUX converters."""

    __slots__ = ()

    _get_primary_key: str = ""
    _get_secondary_key: str = ""
    _get_secondary_prop: tuple[int, int] = (0, 0)

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, bool]:
        key_props = {(k.siid, k.piid) for k in keys}
        return {
            self._get_primary_key: True,
            self._get_secondary_key: not key_props or self._get_secondary_prop in key_props,
        }


class BroadlinkAcConverter(_BaseBroadlinkConverter):
    """Converter for AUX / Broadlink Wi-Fi air conditioners (``aux.ac.lan``)."""

    __slots__ = ()

    name = "broadlink_ac"
    _get_primary_key = "state"
    _get_secondary_key = "ac_info"
    _get_secondary_prop = AC_AMBIENT_TEMP

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        did = device.did if device is not None else make_did("0")
        state: P.AuxHvacState | None = None
        ac_info: P.AuxAcInfo | None = None

        if isinstance(payload, P.AuxHvacState):
            state = payload
        elif isinstance(payload, P.AuxAcInfo):
            ac_info = payload
        elif isinstance(payload, Mapping):
            raw_state = payload.get("state")
            raw_info = payload.get("ac_info")
            if isinstance(raw_state, P.AuxHvacState):
                state = raw_state
            if isinstance(raw_info, P.AuxAcInfo):
                ac_info = raw_info

        out: list[PropValue] = []
        if state is not None:
            pairs: tuple[tuple[tuple[int, int], Any], ...] = (
                (AC_ON, bool(state.power)),
                (AC_MODE, int(state.mode)),
                (AC_TARGET_TEMP, float(state.target_temp)),
                (AC_PRESET, int(state.preset)),
                (AC_SLEEP, bool(state.sleep)),
                (AC_HEALTH, bool(state.health)),
                (AC_CLEAN, bool(state.clean)),
                (AC_DISPLAY, bool(state.display)),
                (AC_FAN_LEVEL, int(state.speed)),
                (AC_SWING_V, int(state.swing_v)),
                (AC_SWING_H, int(state.swing_h)),
            )
            for (siid, piid), val in pairs:
                out.append(
                    PropValue(PropKey(did, siid, piid), val, source=TransportKind.MIIO_LAN)
                )
        if ac_info is not None and ac_info.ambient_temp is not None:
            out.append(
                PropValue(
                    PropKey(did, AC_AMBIENT_TEMP[0], AC_AMBIENT_TEMP[1]),
                    float(ac_info.ambient_temp),
                    source=TransportKind.MIIO_LAN,
                )
            )
        return out, []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
        current_state: P.AuxHvacState | None = None,
    ) -> P.AuxHvacState:
        state = current_state if current_state is not None else default_ac_state()
        updates: dict[tuple[int, int], Any] = {
            (pv.key.siid, pv.key.piid): pv.value for pv in values
        }
        explicit_preset = AC_PRESET in updates

        for prop, value in updates.items():
            if prop == AC_ON:
                state = replace(state, power=_as_bool(value))
            elif prop == AC_MODE:
                state = replace(state, mode=_coerce_enum(value, P.HvacMode, _MODE_ALIASES))
            elif prop == AC_TARGET_TEMP:
                temp = round(max(P.TEMP_MIN, min(P.TEMP_MAX, float(value))) * 2.0) / 2.0
                state = replace(state, target_temp=temp)
            elif prop == AC_PRESET:
                state = replace(state, preset=_coerce_enum(value, P.HvacPreset, _PRESET_ALIASES))
            elif prop == AC_SLEEP:
                state = replace(state, sleep=_as_bool(value))
            elif prop == AC_HEALTH:
                state = replace(state, health=_as_bool(value))
            elif prop == AC_CLEAN:
                state = replace(state, clean=_as_bool(value))
            elif prop == AC_DISPLAY:
                state = replace(state, display=_as_bool(value))
            elif prop == AC_FAN_LEVEL:
                state = replace(state, speed=_coerce_enum(value, P.HvacSpeed, _SPEED_ALIASES))
            elif prop == AC_SWING_V:
                state = replace(state, swing_v=_coerce_swing_v(value))
            elif prop == AC_SWING_H:
                state = replace(state, swing_h=_coerce_swing_h(value))
            else:
                raise ValueError(f"unsupported/read-only property {prop[0]}.{prop[1]} on {did}")

        if not explicit_preset and (
            (state.preset == P.HvacPreset.MUTE and state.mode != P.HvacMode.FAN)
            or (
                state.preset == P.HvacPreset.TURBO
                and state.mode not in (P.HvacMode.COOL, P.HvacMode.HEAT)
            )
        ):
            state = replace(state, preset=P.HvacPreset.NORMAL)

        # Validate preset/mode constraints via wire encoder before returning.
        P.encode_aux_state_bytes(state)
        return state

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("AUX / Broadlink HVAC units have no actions")


class BroadlinkPlugConverter(_BaseBroadlinkConverter):
    """Converter for Broadlink smart plugs and power strips (``broadlink.plug.lan``)."""

    __slots__ = ()

    name = "broadlink_plug"
    _get_primary_key = "power"
    _get_secondary_key = "energy"
    _get_secondary_prop = PLUG_POWER_W

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        did = device.did if device is not None else make_did("0")
        plug: P.PlugState | None = None
        if isinstance(payload, P.PlugState):
            plug = payload
        elif isinstance(payload, Mapping) and isinstance(payload.get("plug"), P.PlugState):
            plug = payload["plug"]
        if plug is None:
            return [], []

        out = [
            PropValue(
                PropKey(did, PLUG_ON[0], PLUG_ON[1]),
                bool(plug.power),
                source=TransportKind.MIIO_LAN,
            )
        ]
        if plug.power_w is not None:
            out.append(
                PropValue(
                    PropKey(did, PLUG_POWER_W[0], PLUG_POWER_W[1]),
                    float(plug.power_w),
                    source=TransportKind.MIIO_LAN,
                )
            )
        return out, []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        cmd: dict[str, Any] = {}
        for pv in values:
            prop = (pv.key.siid, pv.key.piid)
            if prop == PLUG_ON:
                cmd["power"] = _as_bool(pv.value)
            else:
                raise ValueError(f"unsupported/read-only property {prop[0]}.{prop[1]} on {did}")
        if "power" not in cmd:
            raise ValueError(f"no writable properties provided for {did}")
        return cmd

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("Broadlink smart plugs have no actions")


CONVERTER_AC = BroadlinkAcConverter()
CONVERTER_PLUG = BroadlinkPlugConverter()
