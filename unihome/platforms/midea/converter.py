"""Midea 0xAC / 0xCC <-> MIoT-shaped UniHome property converters and spec documents."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict
import math
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    RO,
    RW,
    cached_spec_doc,
    climate_spec_doc,
    coerce_bool,
    make_lazy_spec_getattr,
    parse_prefixed_did,
    props_map_to_values,
    spec_prop,
)

from . import protocol as P

MODEL_AC = "midea.ac.lan"
MODEL_CC = "midea.cc.lan"
URN_AC = "urn:miot-spec-v2:device:air-conditioner:0000A004:midea-ac:1"
URN_CC = "urn:miot-spec-v2:device:air-conditioner:0000A004:midea-cc:1"
DID_PREFIX = "midea:"

ON = (2, 1)
MODE = (2, 2)
TARGET_TEMP = (2, 3)
ECO = (2, 4)
TURBO = (2, 5)
SLEEP = (2, 6)
AUX_HEAT = (2, 7)

FAN_LEVEL = (3, 1)
SWING_V = (3, 2)
SWING_H = (3, 3)

INDOOR_TEMP = (4, 1)
OUTDOOR_TEMP = (4, 2)

_AC_MODES: tuple[tuple[int, str], ...] = (
    (P.ACMode.AUTO, "Auto"),
    (P.ACMode.COOL, "Cool"),
    (P.ACMode.DRY, "Dry"),
    (P.ACMode.HEAT, "Heat"),
    (P.ACMode.FAN, "Fan"),
)

_AC_FANS: tuple[tuple[int, str], ...] = (
    (P.ACFanSpeed.AUTO, "Auto"),
    (P.ACFanSpeed.SILENT, "Silent"),
    (P.ACFanSpeed.LOW, "Low"),
    (P.ACFanSpeed.MEDIUM, "Medium"),
    (P.ACFanSpeed.HIGH, "High"),
)

_CC_MODES: tuple[tuple[int, str], ...] = (
    (P.CCMode.AUTO, "Auto"),
    (P.CCMode.COOL, "Cool"),
    (P.CCMode.DRY, "Dry"),
    (P.CCMode.HEAT, "Heat"),
    (P.CCMode.FAN, "Fan"),
)

_CC_FANS: tuple[tuple[int, str], ...] = (
    (8, "Auto"),
    (1, "Level 1"),
    (2, "Level 2"),
    (3, "Level 3"),
    (4, "Level 4"),
    (5, "Level 5"),
    (6, "Level 6"),
    (7, "Level 7"),
)

def _build_spec_doc_ac() -> dict[str, Any]:
    return climate_spec_doc(
        urn=URN_AC,
        vendor_tag="midea-ac",
        description="Midea Split/Cabinet Air Conditioner",
        modes=_AC_MODES,
        fans=_AC_FANS,
        temp_min=13.0,
        temp_max=43.0,
        temp_step=0.5,
        extra_ac_props=(
            spec_prop(4, "eco", "00000001", "bool", RW, "midea-ac", description="ECO Mode"),
            spec_prop(5, "turbo", "00000002", "bool", RW, "midea-ac", description="Turbo Mode"),
            spec_prop(6, "sleep", "00000003", "bool", RW, "midea-ac", description="Sleep Mode"),
            spec_prop(7, "aux-heat", "00000004", "bool", RW, "midea-ac", description="Aux Heat"),
        ),
        extra_fan_props=(
            spec_prop(2, "vertical-swing", "00000018", "bool", RW, "midea-ac", description="Vertical Swing"),
            spec_prop(3, "horizontal-swing", "00000019", "bool", RW, "midea-ac", description="Horizontal Swing"),
        ),
        extra_env_props=(
            spec_prop(
                2,
                "outdoor-temperature",
                "00000022",
                "float",
                RO,
                "midea-ac",
                description="Outdoor Temperature",
                unit="celsius",
                **{"value-range": [-40, 100, 0.5]},
            ),
        ),
    )


def _build_spec_doc_cc() -> dict[str, Any]:
    return climate_spec_doc(
        urn=URN_CC,
        vendor_tag="midea-cc",
        description="Midea Commercial / VRF Wired Panel",
        modes=_CC_MODES,
        fans=_CC_FANS,
        temp_min=16.0,
        temp_max=32.0,
        temp_step=0.5,
        extra_ac_props=(
            spec_prop(4, "eco", "00000001", "bool", RW, "midea-cc", description="ECO Mode"),
            spec_prop(6, "sleep", "00000003", "bool", RW, "midea-cc", description="Sleep Mode"),
        ),
        extra_fan_props=(
            spec_prop(2, "vertical-swing", "00000018", "bool", RW, "midea-cc", description="Swing"),
        ),
    )


def _get_spec_doc_ac() -> dict[str, Any]:
    return cached_spec_doc(globals(), "SPEC_DOC_AC", _build_spec_doc_ac)


def _get_spec_doc_cc() -> dict[str, Any]:
    return cached_spec_doc(globals(), "SPEC_DOC_CC", _build_spec_doc_cc)


__getattr__ = make_lazy_spec_getattr(
    __name__, globals(), {"SPEC_DOC_AC": _build_spec_doc_ac, "SPEC_DOC_CC": _build_spec_doc_cc}
)


def make_did(ident: int | str) -> str:
    """Build a canonical UniHome ``midea:<id>`` device identifier."""
    return f"{DID_PREFIX}{ident}"


def parse_did(did: str) -> str | None:
    """Extract the device identifier suffix from ``midea:<id>`` or return ``None``."""
    if not isinstance(did, str):
        return None
    return parse_prefixed_did(DID_PREFIX, did)


def model_for_device_type(device_type: int) -> str:
    """Map a Midea appliance type byte to its UniHome catalog model id."""
    dtype = int(device_type)
    if dtype == P.DeviceType.HOMLUX_BLE:
        from .homlux_ble import MODEL_HOMLUX_FAN_LIGHT

        return MODEL_HOMLUX_FAN_LIGHT
    if dtype == P.DeviceType.COMMERCIAL_AC:
        return MODEL_CC
    return MODEL_AC


def spec_for_model(model: str) -> tuple[str, dict[str, Any]]:
    """Return ``(urn, spec_doc)`` for *model*."""
    from .homlux_ble import MODEL_HOMLUX_FAN_LIGHT, SPEC_DOC_HOMLUX_FAN_LIGHT, URN_HOMLUX_FAN_LIGHT

    if model == MODEL_HOMLUX_FAN_LIGHT:
        return URN_HOMLUX_FAN_LIGHT, SPEC_DOC_HOMLUX_FAN_LIGHT
    if model == MODEL_CC:
        return URN_CC, _get_spec_doc_cc()
    return URN_AC, _get_spec_doc_ac()


def device_info(
    device_id: int | str,
    *,
    device_type: int = P.DeviceType.AIR_CONDITIONER,
    host: str = "",
    name: str = "",
    sn: str = "",
    ssid: str = "",
    version: int = 2,
    mac: str = "",
) -> DeviceInfo:
    """Construct :class:`DeviceInfo` for a Midea LAN or HomLux BLE device."""
    model = model_for_device_type(device_type)
    urn, _ = spec_for_model(model)
    is_homlux = int(device_type) == P.DeviceType.HOMLUX_BLE
    norm_mac = mac.strip().replace(":", "").replace("-", "").upper() if mac else ""
    ident = (
        (norm_mac.lower() if is_homlux and norm_mac else None)
        or (device_id if device_id not in (None, "", 0) else None)
        or norm_mac.lower()
        or sn
        or host
    )
    did = make_did(ident)
    if is_homlux:
        default_name = f"Midea HomLux {norm_mac or ident}"
    elif model == MODEL_CC:
        default_name = f"Midea VRF {ident}"
    else:
        default_name = f"Midea AC {ident}"
    extra: dict[str, Any] = {
        "manufacturer": "Midea",
        "device_type": int(device_type),
        "protocol_version": int(version),
    }
    if norm_mac:
        extra["mac"] = norm_mac
    if sn:
        extra["sn"] = sn
    if ssid:
        extra["ssid"] = ssid
    return DeviceInfo(
        did=did,
        model=model,
        name=name or default_name,
        urn=urn,
        ip=host or None,
        protocol="midea",
        extra=extra,
    )


def _normalize_ac_fan(raw: int) -> int:
    if raw == P.ACFanSpeed.AUTO:
        return P.ACFanSpeed.AUTO
    if raw <= 25:
        return P.ACFanSpeed.SILENT
    if raw <= 50:
        return P.ACFanSpeed.LOW
    if raw <= 70:
        return P.ACFanSpeed.MEDIUM
    return P.ACFanSpeed.HIGH


_to_bool = coerce_bool


def ac_state_to_props(state: P.ACState) -> dict[tuple[int, int], Any]:
    """Convert :class:`ACState` to UniHome ``(siid, piid) -> value`` mapping."""
    props: dict[tuple[int, int], Any] = {
        ON: state.power_on,
        MODE: state.mode if 1 <= state.mode <= 5 else P.ACMode.AUTO,
        TARGET_TEMP: float(state.target_temperature),
        ECO: state.eco,
        TURBO: state.turbo,
        SLEEP: state.sleep,
        AUX_HEAT: state.aux_heat,
        FAN_LEVEL: _normalize_ac_fan(state.fan_speed),
        SWING_V: state.swing_vertical,
        SWING_H: state.swing_horizontal,
        INDOOR_TEMP: state.indoor_temperature,
        OUTDOOR_TEMP: state.outdoor_temperature,
    }
    return props


def cc_state_to_props(state: P.CCState) -> dict[tuple[int, int], Any]:
    """Convert :class:`CCState` to UniHome ``(siid, piid) -> value`` mapping."""
    return {
        ON: state.power,
        MODE: state.mode if 1 <= state.mode <= 5 else P.CCMode.AUTO,
        TARGET_TEMP: float(state.target_temperature),
        ECO: state.eco,
        SLEEP: state.sleep,
        FAN_LEVEL: state.fan_level if 1 <= state.fan_level <= 8 else 8,
        SWING_V: state.swing,
        INDOOR_TEMP: state.indoor_temperature,
    }


_EMPTY_MAP: Mapping[tuple[int, int], Any] = {}


def _req_int(raw: Any, default: int, name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"invalid {name}: {raw!r}")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ValueError(f"invalid {name}: {raw!r}")
    return int(raw)


def _req_finite_float(raw: Any, default: float, name: str) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"invalid {name}: {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"invalid {name}: {raw!r}")
    return val


def encode_ac_set(
    updates: Mapping[tuple[int, int], Any],
    *,
    current: Mapping[tuple[int, int], Any] | P.ACState | None = None,
) -> bytes:
    """Encode property updates into an 0xAC 0x40 UART control frame."""
    base: Mapping[tuple[int, int], Any] = (
        ac_state_to_props(current) if isinstance(current, P.ACState) else (current or _EMPTY_MAP)
    )

    def _val(prop: tuple[int, int], default: Any = False) -> Any:
        if prop in updates:
            return updates[prop]
        return base.get(prop, default)

    return P.build_ac_set(
        power_on=_to_bool(_val(ON, False)),
        mode=_req_int(_val(MODE, None), P.ACMode.COOL, "mode"),
        target_temperature=_req_finite_float(_val(TARGET_TEMP, None), 25.0, "target temperature"),
        fan_speed=_req_int(_val(FAN_LEVEL, None), P.ACFanSpeed.AUTO, "fan speed"),
        swing_vertical=_to_bool(_val(SWING_V, False)),
        swing_horizontal=_to_bool(_val(SWING_H, False)),
        eco=_to_bool(_val(ECO, False)),
        turbo=_to_bool(_val(TURBO, False)),
        sleep=_to_bool(_val(SLEEP, False)),
        aux_heat=_to_bool(_val(AUX_HEAT, False)),
    )


def encode_cc_set(
    updates: Mapping[tuple[int, int], Any],
    *,
    current: Mapping[tuple[int, int], Any] | P.CCState | None = None,
    is_fe: bool = False,
) -> bytes:
    """Encode property updates into either an 0xFE TLV frame or legacy 0xC3 frame."""
    if isinstance(current, P.CCState):
        base: Mapping[tuple[int, int], Any] = cc_state_to_props(current)
        is_fe = current.is_fe_format or is_fe
    else:
        base = current or _EMPTY_MAP

    if is_fe:
        controls: list[tuple[P.CCControlId, int]] = []
        if ON in updates:
            controls.append((P.CCControlId.POWER, 1 if _to_bool(updates[ON]) else 0))
        if MODE in updates:
            m = _req_int(updates[MODE], P.CCMode.COOL, "mode")
            controls.append((P.CCControlId.MODE, P.INDEX_TO_FE_MODE.get(m, 0x05)))
        if TARGET_TEMP in updates:
            tf = _req_finite_float(updates[TARGET_TEMP], 26.0, "target temperature")
            temp = max(16.0, min(32.0, tf))
            controls.append((P.CCControlId.TARGET_TEMPERATURE, round((temp + 40.0) * 2.0)))
        if FAN_LEVEL in updates:
            lvl = max(1, min(8, _req_int(updates[FAN_LEVEL], 8, "fan level")))
            controls.append((P.CCControlId.FAN_SPEED, lvl))
        if SWING_V in updates:
            controls.append((P.CCControlId.SWING, P.FE_SWING_AUTO if _to_bool(updates[SWING_V]) else 0x00))
        if ECO in updates:
            controls.append((P.CCControlId.ECO, 1 if _to_bool(updates[ECO]) else 0))
        if SLEEP in updates:
            controls.append((P.CCControlId.SLEEP, 1 if _to_bool(updates[SLEEP]) else 0))
        if not controls:
            raise ValueError("No writable 0xFE CC properties in update")
        return P.build_cc_fe_set(controls)

    def _val(prop: tuple[int, int], default: Any = False) -> Any:
        if prop in updates:
            return updates[prop]
        return base.get(prop, default)

    fan_lvl = _req_int(_val(FAN_LEVEL, None), 8, "fan level")
    return P.build_cc_legacy_set(
        power=_to_bool(_val(ON, False)),
        mode=_req_int(_val(MODE, None), P.CCMode.COOL, "mode"),
        fan_speed=P.cc_fan_level_to_legacy(fan_lvl),
        target_temperature=_req_finite_float(_val(TARGET_TEMP, None), 26.0, "target temperature"),
        eco=_to_bool(_val(ECO, False)),
        sleep=_to_bool(_val(SLEEP, False)),
        swing=_to_bool(_val(SWING_V, False)),
    )


class _MideaBaseConverter:
    """Shared UniHome Converter adapter for Midea 0xAC and 0xCC payloads."""

    __slots__ = ()

    name = "midea"
    device_type: int = P.DeviceType.AIR_CONDITIONER

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        did = device.did if device is not None else make_did("0")
        if isinstance(payload, (bytes, bytearray)):
            state: P.ACState | P.CCState = (
                P.decode_cc_state(bytes(payload))
                if self.device_type == P.DeviceType.COMMERCIAL_AC
                else P.decode_ac_state(bytes(payload))
            )
        elif isinstance(payload, (P.ACState, P.CCState)):
            state = payload
        else:
            return [], []

        props = (
            cc_state_to_props(state)
            if isinstance(state, P.CCState)
            else ac_state_to_props(state)
        )
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> bytes:
        updates = {(pv.key.siid, pv.key.piid): pv.value for pv in values}
        if not updates:
            raise ValueError(f"{self.name}: empty set_props for {did}")
        if self.device_type == P.DeviceType.COMMERCIAL_AC:
            is_fe = bool(device.extra.get("is_fe")) if device else False
            return encode_cc_set(updates, is_fe=is_fe)
        return encode_ac_set(updates)

    def encode_action(
        self,
        call: ActionCall,
        *,
        device: DeviceInfo | None = None,
    ) -> Any:
        raise ValueError(f"{self.name}: no actions supported")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> bytes:
        _ = did, keys, device
        if self.device_type == P.DeviceType.COMMERCIAL_AC:
            return P.build_cc_query()
        return P.build_ac_query()


class MideaAcConverter(_MideaBaseConverter):
    """Converter for Midea 0xAC residential split/cabinet air conditioners."""

    __slots__ = ()

    name = "midea_ac"
    device_type = P.DeviceType.AIR_CONDITIONER


class MideaCcConverter(_MideaBaseConverter):
    """Converter for Midea 0xCC commercial central / VRF wired panels."""

    __slots__ = ()

    name = "midea_cc"
    device_type = P.DeviceType.COMMERCIAL_AC


CONVERTER_AC = MideaAcConverter()
CONVERTER_CC = MideaCcConverter()


def state_to_dict(state: P.ACState | P.CCState) -> dict[str, Any]:
    """Serialize a decoded state dataclass for probe/diagnostic payloads."""
    return asdict(state)
