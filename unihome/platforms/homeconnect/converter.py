"""Home Connect LAN <-> MIoT-shaped properties, actions, and SPEC_DOC."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    RO,
    RW,
    norm_mac_colon,
    norm_mac_compact,
    spec_prop,
)

from .protocol import normalize_features_map

DID_PREFIX = "homeconnect:"
MODEL = "bosch.dishwasher.hc"
URN = "urn:miot-spec-v2:device:dishwasher:0000A034:bsh-hc:1"
VENDOR_TAG = "bsh-hc"

POWER = (2, 1)
OPERATION_STATE = (2, 2)
PROGRAM = (2, 3)
PROGRESS = (2, 4)
REMAINING_TIME = (2, 5)
DOOR_OPEN = (2, 6)
CHILD_LOCK = (2, 7)
SILENCE_ON_DEMAND = (2, 8)

ACT_START_PROGRAM = (2, 1)
ACT_STOP_PROGRAM = (2, 2)
ACT_PAUSE_PROGRAM = (2, 3)
ACT_RESUME_PROGRAM = (2, 4)

_DEFAULT_PROGRAMS: list[dict[str, Any]] = [
    {"value": "Dishcare.Dishwasher.Program.Eco50", "description": "Eco 50"},
    {"value": "Dishcare.Dishwasher.Program.Auto1", "description": "Auto 1"},
    {"value": "Dishcare.Dishwasher.Program.Auto2", "description": "Auto 2"},
    {"value": "Dishcare.Dishwasher.Program.Auto3", "description": "Auto 3"},
    {"value": "Dishcare.Dishwasher.Program.Intensiv70", "description": "Intensive 70"},
    {"value": "Dishcare.Dishwasher.Program.Kurz60", "description": "Express 60"},
    {"value": "Dishcare.Dishwasher.Program.Quick45", "description": "Quick 45"},
    {"value": "Dishcare.Dishwasher.Program.Quick65", "description": "Quick 65"},
    {"value": "Dishcare.Dishwasher.Program.Glas40", "description": "Glass 40"},
    {"value": "Dishcare.Dishwasher.Program.NightWash", "description": "Night Wash"},
    {"value": "Dishcare.Dishwasher.Program.MagicDaily", "description": "Magic Daily"},
    {"value": "Dishcare.Dishwasher.Program.SteamFresh", "description": "Steam Fresh"},
    {"value": "Dishcare.Dishwasher.Program.MaximumCleaning", "description": "Maximum Cleaning"},
    {"value": "Dishcare.Dishwasher.Program.QuickD", "description": "Quick D"},
    {"value": "Dishcare.Dishwasher.Program.MachineCare", "description": "Machine Care"},
    {"value": "Dishcare.Dishwasher.Program.PreRinse", "description": "PreRinse"},
    {"value": "BSH.Common.Program.Favorite.001", "description": "Favorite 001"},
]

_OP_STATES: list[dict[str, Any]] = [
    {"value": s.lower(), "description": s}
    for s in (
        "Inactive",
        "Ready",
        "DelayedStart",
        "Run",
        "Pause",
        "ActionRequired",
        "Finished",
        "Error",
        "Aborting",
    )
]


def build_spec_doc(
    model: str = MODEL,
    urn: str = URN,
    description: str = "Home Connect Appliance",
    programs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build MIoT-shaped spec doc for Home Connect appliances."""
    progs = programs if programs else list(_DEFAULT_PROGRAMS)
    return {
        "type": urn,
        "description": description,
        "services": [
            {
                "iid": 1,
                "type": f"urn:miot-spec-v2:service:device-information:00007801:{VENDOR_TAG}:1",
                "description": "Device Information",
                "properties": [],
            },
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:dishwasher:000078D2:{VENDOR_TAG}:1",
                "description": "Dishwasher",
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                    spec_prop(
                        2,
                        "status",
                        "00000007",
                        "string",
                        RO,
                        VENDOR_TAG,
                        description="Operation State",
                        **{"value-list": _OP_STATES},
                    ),
                    spec_prop(
                        3,
                        "mode",
                        "00000008",
                        "string",
                        RW,
                        VENDOR_TAG,
                        description="Program",
                        **{"value-list": progs},
                    ),
                    spec_prop(
                        4,
                        "progress",
                        "000000F1",
                        "uint8",
                        RO,
                        VENDOR_TAG,
                        description="Program Progress",
                        unit="percentage",
                        **{"value-range": [0, 100, 1]},
                    ),
                    spec_prop(
                        5,
                        "left-time",
                        "0000003C",
                        "uint16",
                        RO,
                        VENDOR_TAG,
                        description="Remaining Time",
                        unit="minutes",
                        **{"value-range": [0, 1440, 1]},
                    ),
                    spec_prop(
                        6,
                        "door-state",
                        "00000043",
                        "bool",
                        RO,
                        VENDOR_TAG,
                        description="Door Open",
                    ),
                    spec_prop(
                        7,
                        "child-lock",
                        "00000055",
                        "bool",
                        RW,
                        VENDOR_TAG,
                        description="Child Lock",
                    ),
                    spec_prop(
                        8,
                        "silence",
                        "00000056",
                        "bool",
                        RW,
                        VENDOR_TAG,
                        description="Silence On Demand",
                    ),
                ],
                "actions": [
                    {
                        "iid": 1,
                        "type": f"urn:miot-spec-v2:action:start-wash:00002824:{VENDOR_TAG}:1",
                        "description": "Start Program",
                        "in": [],
                        "out": [],
                    },
                    {
                        "iid": 2,
                        "type": f"urn:miot-spec-v2:action:stop-washing:00002845:{VENDOR_TAG}:1",
                        "description": "Stop Program",
                        "in": [],
                        "out": [],
                    },
                    {
                        "iid": 3,
                        "type": f"urn:miot-spec-v2:action:pause:0000280C:{VENDOR_TAG}:1",
                        "description": "Pause Program",
                        "in": [],
                        "out": [],
                    },
                    {
                        "iid": 4,
                        "type": f"urn:miot-spec-v2:action:resume:0000280D:{VENDOR_TAG}:1",
                        "description": "Resume Program",
                        "in": [],
                        "out": [],
                    },
                ],
            },
        ],
    }


SPEC_DOC: dict[str, Any] = build_spec_doc()


def make_did(ident: str) -> str:
    clean = str(ident or "").strip()
    if clean.startswith(DID_PREFIX):
        return clean
    return f"{DID_PREFIX}{clean}"


def make_model(brand: str = "bosch", appliance_type: str = "dishwasher", vib: str = "") -> str:
    b = (brand or "bosch").strip().lower().replace(" ", "_")
    t = (appliance_type or "dishwasher").strip().lower().replace(" ", "_")
    v = (vib or "hc").strip().lower().replace(" ", "_")
    return f"{b}.{t}.{v}"


def device_info(
    did: str,
    *,
    host: str,
    ha_id: str = "",
    mac: str = "",
    name: str = "",
    brand: str = "Bosch",
    appliance_type: str = "Dishwasher",
    vib: str = "",
    urn: str = URN,
) -> DeviceInfo:
    model = make_model(brand, appliance_type, vib)
    clean_mac = norm_mac_colon(mac)
    compact = norm_mac_compact(mac)
    display_name = str(name or "").strip() or " ".join(p for p in (brand, vib or appliance_type) if p) or did
    return DeviceInfo(
        did=did,
        model=model,
        name=display_name,
        urn=urn,
        mac=clean_mac or None,
        ip=host or None,
        protocol="homeconnect",
        extra={
            "manufacturer": brand.title() if brand.isupper() else brand,
            "ha_id": ha_id,
            "mac": compact,
            "vib": vib,
            "appliance_type": appliance_type,
        },
    )


_ROLE_POWER = 1
_ROLE_OP_STATE = 2
_ROLE_DOOR_STATE = 3
_ROLE_PROGRESS = 4
_ROLE_REMAINING = 5
_ROLE_CHILD_LOCK = 6
_ROLE_SILENCE = 7
_ROLE_ACTIVE_PROG = 8
_ROLE_SELECTED_PROG = 9


def _compile_enum_lookup(
    values: Any, *, lower: bool = False, bool_on: bool = False
) -> dict[Any, Any] | None:
    if not isinstance(values, Mapping) or not values:
        return None
    out: dict[Any, Any] = {}
    for k, v in values.items():
        mapped: Any
        if bool_on:
            mapped = str(v).strip().lower() in ("on", "true", "2")
        elif lower:
            mapped = str(v).lower()
        else:
            mapped = v
        sk = str(k)
        out[sk] = mapped
        try:
            out[int(sk)] = mapped
        except (TypeError, ValueError):
            pass
    return out


def _build_feature_index_raw(raw_features: Any) -> dict[str, Any]:
    """Build precompiled UID role, command UID, and program lookup tables."""
    by_uid = normalize_features_map(raw_features)
    by_name: dict[str, int] = {}
    uid_roles: dict[int, tuple[int, dict[Any, Any] | None]] = {}
    programs_by_uid: dict[int, str] = {}
    programs_by_name: dict[str, int] = {}

    for uid, meta in by_uid.items():
        nm = str(meta.get("name") or "")
        if not nm:
            continue
        by_name[nm] = uid
        low = nm.lower()
        if meta.get("kind") == "program":
            programs_by_uid[uid] = nm
            programs_by_name[nm] = uid
            programs_by_name[low] = uid
            programs_by_name[nm.rsplit(".", 1)[-1].lower()] = uid
        if nm == "BSH.Common.Setting.PowerState" or low.endswith(".powerstate"):
            uid_roles[uid] = (_ROLE_POWER, _compile_enum_lookup(meta.get("values"), bool_on=True))
        elif nm == "BSH.Common.Status.OperationState" or low.endswith(".operationstate"):
            uid_roles[uid] = (_ROLE_OP_STATE, _compile_enum_lookup(meta.get("values"), lower=True))
        elif nm == "BSH.Common.Status.DoorState" or low.endswith(".doorstate"):
            uid_roles[uid] = (_ROLE_DOOR_STATE, _compile_enum_lookup(meta.get("values"), lower=True))
        elif nm == "BSH.Common.Option.ProgramProgress" or low.endswith(".programprogress"):
            uid_roles[uid] = (_ROLE_PROGRESS, None)
        elif nm == "BSH.Common.Option.RemainingProgramTime" or low.endswith(".remainingprogramtime"):
            uid_roles[uid] = (_ROLE_REMAINING, None)
        elif nm == "BSH.Common.Setting.ChildLock" or low.endswith(".childlock"):
            uid_roles[uid] = (_ROLE_CHILD_LOCK, None)
        elif low.endswith(".silenceondemand"):
            uid_roles[uid] = (_ROLE_SILENCE, None)
        elif nm == "BSH.Common.Root.ActiveProgram" or low.endswith(".activeprogram"):
            uid_roles[uid] = (_ROLE_ACTIVE_PROG, None)
        elif nm == "BSH.Common.Root.SelectedProgram" or low.endswith(".selectedprogram"):
            uid_roles[uid] = (_ROLE_SELECTED_PROG, None)

    def _rev_power(uid: int, want: str) -> int:
        vals = (by_uid.get(uid) or {}).get("values") or {}
        wl = want.lower()
        for k, v in vals.items():
            if str(v).lower() == wl:
                return int(k)
        return 2 if wl == "on" else 1

    power_uid = by_name.get("BSH.Common.Setting.PowerState", 539)
    cmd_uids: dict[str, Any] = {
        "power": (power_uid, _rev_power(power_uid, "On"), _rev_power(power_uid, "Off")),
        "child_lock": by_name.get("BSH.Common.Setting.ChildLock", 524),
        "silence": by_name.get("Dishcare.Dishwasher.Option.SilenceOnDemand", 5136),
        "stop": (
            by_name.get("BSH.Common.Command.AbortProgram")
            or by_name.get("BSH.Common.Command.StopProgram")
            or 512
        ),
        "pause": by_name.get("BSH.Common.Command.PauseProgram"),
        "resume": by_name.get("BSH.Common.Command.ResumeProgram", 525),
        "default_program": (
            programs_by_name.get("Dishcare.Dishwasher.Program.Eco50")
            or next(iter(programs_by_name.values()), None)
            or 8196
        ),
    }
    return {
        "uid_roles": uid_roles,
        "cmd_uids": cmd_uids,
        "programs_by_uid": programs_by_uid,
        "programs_by_name": programs_by_name,
    }


_DEFAULT_FEATURE_INDEX: dict[str, Any] = _build_feature_index_raw(None)


def build_feature_index(raw_features: Any) -> dict[str, Any]:
    """Build fast precompiled UID role, command UID, and program lookup tables."""
    if not raw_features:
        return _DEFAULT_FEATURE_INDEX
    return _build_feature_index_raw(raw_features)


def _fast_enum_lower(enum_map: dict[Any, Any] | None, raw_val: Any) -> str:
    if enum_map is not None:
        hit = enum_map.get(raw_val)
        if hit is not None:
            return hit
        if isinstance(raw_val, float):
            hit = enum_map.get(int(raw_val))
            if hit is not None:
                return hit
        hit = enum_map.get(str(raw_val))
        if hit is not None:
            return hit
    return str(raw_val).lower()


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "on", "yes", "present", "confirmed")
    return bool(val)


class HomeConnectConverter:
    """Converter mapping BSH UID updates <-> UniHome PropValue / ActionCall."""

    __slots__ = ("_idx",)

    name = "homeconnect"

    def __init__(self, features: Any = None) -> None:
        self._idx = build_feature_index(features)

    def update_features(self, features: Any) -> None:
        self._idx = build_feature_index(features)

    def decode(self, payload: Any, *, device: DeviceInfo) -> tuple[list[PropValue], list[Event]]:
        if not isinstance(payload, list):
            return [], []
        uid_roles: dict[int, tuple[int, dict[Any, Any] | None]] = self._idx["uid_roles"]
        progs_by_uid: dict[int, str] = self._idx["programs_by_uid"]
        did = device.did
        props: list[PropValue] = []
        active_prog_val: str | None = None
        selected_prog_val: str | None = None

        for row in payload:
            if not isinstance(row, Mapping) or "uid" not in row:
                continue
            try:
                uid = int(row["uid"])
            except (TypeError, ValueError):
                continue
            entry = uid_roles.get(uid)
            if entry is None:
                continue
            role, enum_map = entry
            val = row.get("value")

            if role == _ROLE_POWER:
                on_b: bool | None = None
                if enum_map is not None:
                    on_b = enum_map.get(val)
                    if on_b is None and isinstance(val, float):
                        on_b = enum_map.get(int(val))
                    if on_b is None:
                        on_b = enum_map.get(str(val))
                if on_b is None:
                    if isinstance(val, bool):
                        on_b = val
                    elif isinstance(val, str):
                        on_b = val.strip().lower() in ("on", "true", "2")
                    else:
                        try:
                            on_b = int(val or 0) == 2
                        except (TypeError, ValueError):
                            on_b = False
                props.append(PropValue(PropKey(did, *POWER), on_b, source=TransportKind.MIIO_LAN))
            elif role == _ROLE_OP_STATE:
                props.append(
                    PropValue(
                        PropKey(did, *OPERATION_STATE),
                        _fast_enum_lower(enum_map, val),
                        source=TransportKind.MIIO_LAN,
                    )
                )
            elif role == _ROLE_DOOR_STATE:
                props.append(
                    PropValue(
                        PropKey(did, *DOOR_OPEN),
                        _fast_enum_lower(enum_map, val) != "closed",
                        source=TransportKind.MIIO_LAN,
                    )
                )
            elif role == _ROLE_PROGRESS:
                try:
                    pct = max(0, min(100, round(float(val)))) if val not in (None, "") else 0
                except (TypeError, ValueError):
                    pct = 0
                props.append(PropValue(PropKey(did, *PROGRESS), pct, source=TransportKind.MIIO_LAN))
            elif role == _ROLE_REMAINING:
                try:
                    secs = float(val) if val not in (None, "") else 0.0
                    mins = max(0, round(secs / 60))
                except (TypeError, ValueError):
                    mins = 0
                props.append(PropValue(PropKey(did, *REMAINING_TIME), mins, source=TransportKind.MIIO_LAN))
            elif role == _ROLE_CHILD_LOCK:
                props.append(PropValue(PropKey(did, *CHILD_LOCK), _parse_bool(val), source=TransportKind.MIIO_LAN))
            elif role == _ROLE_SILENCE:
                props.append(PropValue(PropKey(did, *SILENCE_ON_DEMAND), _parse_bool(val), source=TransportKind.MIIO_LAN))
            elif role == _ROLE_ACTIVE_PROG:
                if isinstance(val, int) and val in progs_by_uid:
                    active_prog_val = progs_by_uid[val]
                elif isinstance(val, str) and val:
                    active_prog_val = val
            elif role == _ROLE_SELECTED_PROG:
                if isinstance(val, int) and val in progs_by_uid:
                    selected_prog_val = progs_by_uid[val]
                elif isinstance(val, str) and val:
                    selected_prog_val = val

        prog = active_prog_val or selected_prog_val
        if prog:
            props.append(PropValue(PropKey(did, *PROGRAM), prog, source=TransportKind.MIIO_LAN))
        return props, []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo,
    ) -> list[tuple[str, int, Any]]:
        """Encode ``PropValue`` writes into ``(kind, uid_or_prog, wire_val)`` steps."""
        cmd_uids: dict[str, Any] = self._idx["cmd_uids"]
        progs_by_name: dict[str, int] = self._idx["programs_by_name"]

        out: list[tuple[str, int, Any]] = []
        for pv in values:
            prop = (pv.key.siid, pv.key.piid)
            if prop == POWER:
                p_uid, p_on, p_off = cmd_uids["power"]
                out.append(("value", p_uid, p_on if bool(pv.value) else p_off))
            elif prop == CHILD_LOCK:
                out.append(("value", cmd_uids["child_lock"], bool(pv.value)))
            elif prop == SILENCE_ON_DEMAND:
                out.append(("value", cmd_uids["silence"], bool(pv.value)))
            elif prop == PROGRAM:
                sval = str(pv.value or "").strip()
                puid = progs_by_name.get(sval) or progs_by_name.get(sval.lower())
                if puid is not None:
                    out.append(("select_program", puid, []))
        return out

    def encode_action(self, call: ActionCall, *, device: DeviceInfo) -> tuple[str, int, Any] | None:
        cmd_uids: dict[str, Any] = self._idx["cmd_uids"]
        act = (call.siid, call.aiid)
        if act == ACT_START_PROGRAM:
            progs_by_name: dict[str, int] = self._idx["programs_by_name"]
            puid = None
            if call.params:
                raw = str(call.params[0])
                puid = progs_by_name.get(raw) or progs_by_name.get(raw.lower())
            if puid is None:
                puid = cmd_uids["default_program"]
            return ("start_program", int(puid), [])
        if act == ACT_STOP_PROGRAM:
            return ("command", cmd_uids["stop"], True)
        if act == ACT_PAUSE_PROGRAM:
            uid = cmd_uids["pause"]
            if uid is None:
                return None
            return ("command", uid, True)
        if act == ACT_RESUME_PROGRAM:
            return ("command", cmd_uids["resume"], True)
        return None
