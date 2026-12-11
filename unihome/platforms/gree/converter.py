"""Gree Wi-Fi LAN device <-> MIoT-shaped property converter. Pure; no I/O."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.platforms._lan_common import (
    RW,
    climate_spec_doc,
    norm_mac_colon,
    norm_mac_compact,
    parse_prefixed_did,
    spec_prop,
)

from .protocol import CORE_COLS, decode_temsen, parse_status_response

MODEL = "gree.ac.lan"
URN = "urn:miot-spec-v2:device:air-conditioner:0000A004:gree-lan:1"
DID_PREFIX = "gree:"
VENDOR_TAG = "gree-lan"

# (siid, piid) property tuples
PROP_ON = (2, 1)
PROP_MODE = (2, 2)
PROP_TARGET_TEMP = (2, 3)
PROP_ECO = (2, 4)
PROP_TURBO = (2, 5)
PROP_QUIET = (2, 6)
PROP_LIGHT = (2, 7)
PROP_BLOW = (2, 8)
PROP_HEALTH = (2, 9)
PROP_FAN = (3, 1)
PROP_SWING_VERT = (3, 2)
PROP_SWING_HORIZ = (3, 3)
PROP_CURRENT_TEMP = (4, 1)

ALL_PROPS: tuple[tuple[int, int], ...] = (
    PROP_ON,
    PROP_MODE,
    PROP_TARGET_TEMP,
    PROP_ECO,
    PROP_TURBO,
    PROP_QUIET,
    PROP_LIGHT,
    PROP_BLOW,
    PROP_HEALTH,
    PROP_FAN,
    PROP_SWING_VERT,
    PROP_SWING_HORIZ,
    PROP_CURRENT_TEMP,
)

GREE_MODES: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Cool"),
    (2, "Dry"),
    (3, "Fan"),
    (4, "Heat"),
)
_MODE_MAP = dict(GREE_MODES)

GREE_FANS: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Low"),
    (2, "Medium Low"),
    (3, "Medium"),
    (4, "Medium High"),
    (5, "High"),
)
_FAN_MAP = dict(GREE_FANS)

_SWITCH_COL_MAP: dict[tuple[int, int], str] = {
    PROP_ON: "Pow",
    PROP_ECO: "SvSt",
    PROP_TURBO: "Tur",
    PROP_QUIET: "Quiet",
    PROP_LIGHT: "Lig",
    PROP_BLOW: "Blo",
    PROP_HEALTH: "Health",
    PROP_SWING_VERT: "SwUpDn",
    PROP_SWING_HORIZ: "SwingLfRig",
}

_COL_TO_BOOL_PROP: dict[str, tuple[int, int]] = {col: prop for prop, col in _SWITCH_COL_MAP.items()}

TEMP_MIN = 16.0
TEMP_MAX = 31.0
TEMP_STEP = 0.5

def _build_spec_doc() -> dict[str, Any]:
    return climate_spec_doc(
        urn=URN,
        vendor_tag=VENDOR_TAG,
        description="Gree Wi-Fi Air Conditioner",
        modes=GREE_MODES,
        fans=GREE_FANS,
        temp_min=TEMP_MIN,
        temp_max=TEMP_MAX,
        temp_step=TEMP_STEP,
        extra_ac_props=(
            spec_prop(4, "eco", "00000031", "bool", RW, VENDOR_TAG, description="Eco"),
            spec_prop(5, "turbo", "00000032", "bool", RW, VENDOR_TAG, description="Turbo"),
            spec_prop(6, "quiet", "00000033", "bool", RW, VENDOR_TAG, description="Quiet"),
            spec_prop(7, "indicator-light", "00000034", "bool", RW, VENDOR_TAG, description="Display Light"),
            spec_prop(8, "blow", "00000035", "bool", RW, VENDOR_TAG, description="X-Fan"),
            spec_prop(9, "health", "00000036", "bool", RW, VENDOR_TAG, description="Health"),
        ),
        extra_fan_props=(
            spec_prop(2, "vertical-swing", "00000017", "bool", RW, VENDOR_TAG, description="Vertical Swing"),
            spec_prop(3, "horizontal-swing", "00000018", "bool", RW, VENDOR_TAG, description="Horizontal Swing"),
        ),
    )


def __getattr__(name: str) -> Any:
    if name == "SPEC_DOC":
        val = _build_spec_doc()
        globals()["SPEC_DOC"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def make_did(mac_or_host: str) -> str:
    comp = norm_mac_compact(mac_or_host).lower()
    return f"{DID_PREFIX}{comp}"


def parse_did(did: str) -> str | None:
    if not isinstance(did, str):
        return None
    return parse_prefixed_did(DID_PREFIX, did)


def make_device_info(
    mac: str,
    *,
    host: str = "",
    name: str = "",
    model_name: str = "",
    mid: str = "",
    ver: str = "",
    parent_mac: str | None = None,
) -> DeviceInfo:
    """Construct a :class:`DeviceInfo` for a Gree standalone unit or child sub-unit."""
    compact = norm_mac_compact(mac)
    did = f"{DID_PREFIX}{compact.lower()}"
    colon_mac = norm_mac_colon(mac)
    extra: dict[str, Any] = {"manufacturer": "Gree"}
    if model_name:
        extra["vendor_model"] = model_name
    if mid:
        extra["mid"] = mid
    if ver:
        extra["fw_version"] = ver
    return DeviceInfo(
        did=did,
        model=MODEL,
        name=name or f"Gree AC {compact[-4:].upper()}",
        urn=URN,
        ip=host or None,
        mac=colon_mac if len(compact) == 12 else mac,
        parent_did=make_did(parent_mac) if parent_mac else None,
        protocol="gree",
        extra=extra,
    )


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool:
    parsed = safe_bool(value)
    if parsed is not None:
        return parsed
    return False if isinstance(value, str) else bool(value)


def decode_status_with_state(
    status: Mapping[str, Any],
    *,
    tem_offset: int | None = None,
    tem_un: int | None = None,
) -> tuple[dict[tuple[int, int], Any], int | None, int | None]:
    """Decode a Gree column dictionary into MIoT property values plus updated temp state."""
    props: dict[tuple[int, int], Any] = {}
    next_offset = tem_offset
    next_un = tem_un

    raw_un = status.get("TemUn")
    if raw_un is not None and raw_un != "":
        parsed_un = _as_int(raw_un)
        if parsed_un in (0, 1):
            next_un = parsed_un
    effective_un = 1 if next_un == 1 else 0

    for col, prop in _COL_TO_BOOL_PROP.items():
        raw_bool = status.get(col)
        if raw_bool is not None and raw_bool != "":
            iv = _as_int(raw_bool)
            if iv is not None:
                props[prop] = iv != 0

    raw_mod = status.get("Mod")
    if raw_mod is not None and raw_mod != "":
        mod = _as_int(raw_mod)
        if mod is not None:
            props[PROP_MODE] = mod if mod in _MODE_MAP else None

    raw_fan = status.get("WdSpd")
    if raw_fan is not None and raw_fan != "":
        fan = _as_int(raw_fan)
        if fan is not None:
            props[PROP_FAN] = fan if fan in _FAN_MAP else None

    # Target temperature priority: SetDeciTem -> StTem -> SetTem (+ TemRec / TemUn)
    raw_deci = status.get("SetDeciTem")
    raw_st = status.get("StTem")
    raw_set = status.get("SetTem")
    if raw_deci is not None and raw_deci != "":
        deci = _as_float(raw_deci)
        if deci is not None and deci > 0:
            props[PROP_TARGET_TEMP] = round(deci / 10.0, 1)
    elif raw_st is not None and raw_st != "":
        st_val = _as_float(raw_st)
        if st_val is not None and st_val > 0:
            if effective_un == 1 and st_val > 45.0:
                props[PROP_TARGET_TEMP] = round((st_val - 32.0) * 5.0 / 9.0 * 2.0) / 2.0
            else:
                props[PROP_TARGET_TEMP] = round(st_val, 1)
    elif raw_set is not None and raw_set != "":
        set_val = _as_float(raw_set)
        if set_val is not None and set_val > 0:
            rec = 1 if (_as_int(status.get("TemRec"), 0) or 0) != 0 else 0
            if effective_un == 1:
                f_val = set_val + (0.5 if rec else 0.0)
                props[PROP_TARGET_TEMP] = round((f_val - 32.0) * 5.0 / 9.0 * 2.0) / 2.0
            else:
                props[PROP_TARGET_TEMP] = round(set_val + (0.5 if rec else 0.0), 1)

    # Indoor temperature priority: InTem (when non-zero or TemSen invalid) / TemSen
    temsen_val, next_offset = decode_temsen(status.get("TemSen"), next_offset)
    intem_val: float | None = None
    raw_in_val = status.get("InTem")
    if raw_in_val is not None and raw_in_val != "":
        raw_in = _as_float(raw_in_val)
        if raw_in is not None and -40.0 <= raw_in <= 100.0:
            intem_val = round(raw_in, 1)

    if intem_val is not None and (intem_val != 0.0 or temsen_val is None):
        props[PROP_CURRENT_TEMP] = intem_val
    elif temsen_val is not None:
        props[PROP_CURRENT_TEMP] = temsen_val

    return props, next_offset, next_un


def decode_status(
    status: Mapping[str, Any],
    *,
    tem_offset: int | None = None,
    tem_un: int | None = None,
) -> dict[tuple[int, int], Any]:
    """Pure conversion from Gree column dict to ``{(siid, piid): value}``."""
    props, _, _ = decode_status_with_state(status, tem_offset=tem_offset, tem_un=tem_un)
    return props


def encode_commands(
    values: Iterable[PropValue] | Mapping[tuple[int, int], Any],
    *,
    active_cols: Iterable[str] = (),
    tem_un: int = 0,
) -> tuple[list[str], list[int]]:
    """Pure conversion from UniHome properties to Gree ``(opt, p)`` command lists."""
    active_set = {str(c) for c in active_cols} if active_cols else frozenset()
    cmd: dict[str, int] = {}

    pairs = (
        values.items()
        if isinstance(values, Mapping)
        else (((pv.key.siid, pv.key.piid), pv.value) for pv in values)
    )

    for prop, value in pairs:
        if prop in _SWITCH_COL_MAP:
            cmd[_SWITCH_COL_MAP[prop]] = 1 if _as_bool(value) else 0
            continue

        if prop == PROP_MODE:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"property {prop[0]}.{prop[1]} needs a numeric mode")
            m = int(value)
            if m != value or m not in _MODE_MAP:
                raise ValueError(f"unsupported Gree mode {value!r}")
            cmd["Mod"] = m
            continue

        if prop == PROP_FAN:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"property {prop[0]}.{prop[1]} needs a numeric fan level")
            f = int(value)
            if f != value or f not in _FAN_MAP:
                raise ValueError(f"unsupported Gree fan level {value!r}")
            cmd["WdSpd"] = f
            continue

        if prop == PROP_TARGET_TEMP:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("target temperature must be numeric")
            temp_c = max(TEMP_MIN, min(TEMP_MAX, float(value)))
            if "SetDeciTem" in active_set:
                cmd["SetDeciTem"] = round(temp_c * 10.0)
            elif "StTem" in active_set:
                cmd["StTem"] = round(temp_c)
            else:
                if tem_un == 1:
                    f_half = round((temp_c * 9.0 / 5.0 + 32.0) * 2.0) / 2.0
                    set_tem = int(f_half)
                    tem_rec = 1 if (f_half - set_tem) >= 0.5 else 0
                else:
                    snapped = round(temp_c * 2.0) / 2.0
                    set_tem = int(snapped)
                    tem_rec = 1 if abs(snapped - set_tem - 0.5) < 1e-6 else 0
                cmd["SetTem"] = set_tem
                if not active_set or "TemRec" in active_set or tem_rec:
                    cmd["TemRec"] = tem_rec
            continue

        raise ValueError(f"property {prop[0]}.{prop[1]} is read-only or unsupported")

    return list(cmd.keys()), list(cmd.values())


class GreeConverter:
    """:class:`unihome.platforms.base.Converter` for Gree Wi-Fi LAN units."""

    __slots__ = ()

    name = "gree_lan"

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        if not isinstance(payload, Mapping):
            return [], []
        if "cols" in payload and "dat" in payload:
            col_map = parse_status_response(payload)
        else:
            col_map = dict(payload)
        did = device.did if device is not None else make_did(str(col_map.get("mac") or "unknown"))
        raw_tem_un = device.extra.get("tem_un") if device is not None else None
        tem_un = _as_int(raw_tem_un) if raw_tem_un is not None else None
        decoded = decode_status(col_map, tem_un=tem_un)
        out = [
            PropValue(PropKey(did, siid, piid), val, source=TransportKind.MIIO_LAN)
            for (siid, piid), val in decoded.items()
        ]
        return out, []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        target_mac = parse_did(did)
        if target_mac is None:
            raise ValueError(f"not a Gree unit: {did}")
        active_cols: Iterable[str] = ()
        tem_un = 0
        if device is not None:
            active_cols = device.extra.get("active_cols") or ()
            tem_un = int(device.extra.get("tem_un") or 0)
        opts, vals = encode_commands(values, active_cols=active_cols, tem_un=tem_un)
        payload: dict[str, Any] = {"t": "cmd", "opt": opts, "p": vals}
        if device is not None and device.parent_did:
            payload["sub"] = target_mac
        return payload

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("Gree LAN units have no MIoT actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> Any:
        del keys
        target_mac = parse_did(did)
        if target_mac is None:
            raise ValueError(f"not a Gree unit: {did}")
        cols = (
            list(device.extra["active_cols"])
            if device is not None and device.extra.get("active_cols")
            else list(CORE_COLS)
        )
        return {"t": "status", "mac": target_mac, "cols": cols}


CONVERTER = GreeConverter()
