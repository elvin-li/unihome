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


def build_feature_index(raw_features: Any) -> dict[str, Any]:
    """Build fast forward (uid->meta) and reverse (name->uid, program maps) lookup tables."""
    by_uid = normalize_features_map(raw_features)
    by_name: dict[str, int] = {}
    programs_by_uid: dict[int, str] = {}
    programs_by_name: dict[str, int] = {}
    for uid, meta in by_uid.items():
        nm = str(meta.get("name") or "")
        if nm:
            by_name[nm] = uid
            by_name[nm.lower()] = uid
        if meta.get("kind") == "program" and nm:
            programs_by_uid[uid] = nm
            programs_by_name[nm] = uid
            programs_by_name[nm.lower()] = uid
            programs_by_name[nm.rsplit(".", 1)[-1].lower()] = uid
    return {
        "by_uid": by_uid,
        "by_name": by_name,
        "programs_by_uid": programs_by_uid,
        "programs_by_name": programs_by_name,
    }


def _resolve_enum(meta: Mapping[str, Any], raw_val: Any) -> Any:
    values = meta.get("values")
    if isinstance(values, Mapping):
        s_key = str(raw_val)
        if s_key in values:
            return values[s_key]
        if isinstance(raw_val, (int, float)) and str(int(raw_val)) in values:
            return values[str(int(raw_val))]
    return raw_val


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "on", "yes", "present", "confirmed")
    return bool(val)


class HomeConnectConverter:
    """Converter mapping BSH UID updates <-> UniHome PropValue / ActionCall."""

    name = "homeconnect"

    def __init__(self, features: Any = None) -> None:
        self._idx = build_feature_index(features)

    def update_features(self, features: Any) -> None:
        self._idx = build_feature_index(features)

    def decode(self, payload: Any, *, device: DeviceInfo) -> tuple[list[PropValue], list[Event]]:
        if not isinstance(payload, list):
            return [], []
        by_uid: dict[int, dict[str, Any]] = self._idx["by_uid"]
        progs_by_uid: dict[int, str] = self._idx["programs_by_uid"]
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
            val = row.get("value")
            meta = by_uid.get(uid, {})
            fname = str(meta.get("name") or "")
            low = fname.lower()

            if fname == "BSH.Common.Setting.PowerState" or low.endswith(".powerstate"):
                resolved = _resolve_enum(meta, val)
                if isinstance(resolved, bool):
                    on_b = resolved
                elif isinstance(resolved, str):
                    on_b = resolved.strip().lower() in ("on", "true", "2")
                else:
                    try:
                        on_b = int(resolved or 0) == 2
                    except (TypeError, ValueError):
                        on_b = False
                props.append(PropValue(PropKey(device.did, *POWER), on_b, source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Status.OperationState" or low.endswith(".operationstate"):
                resolved = str(_resolve_enum(meta, val)).lower()
                props.append(PropValue(PropKey(device.did, *OPERATION_STATE), resolved, source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Status.DoorState" or low.endswith(".doorstate"):
                resolved = str(_resolve_enum(meta, val)).lower()
                props.append(PropValue(PropKey(device.did, *DOOR_OPEN), resolved != "closed", source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Option.ProgramProgress" or low.endswith(".programprogress"):
                try:
                    pct = max(0, min(100, round(float(val)))) if val not in (None, "") else 0
                except (TypeError, ValueError):
                    pct = 0
                props.append(PropValue(PropKey(device.did, *PROGRESS), pct, source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Option.RemainingProgramTime" or low.endswith(".remainingprogramtime"):
                try:
                    secs = float(val) if val not in (None, "") else 0.0
                    mins = max(0, round(secs / 60))
                except (TypeError, ValueError):
                    mins = 0
                props.append(PropValue(PropKey(device.did, *REMAINING_TIME), mins, source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Setting.ChildLock" or low.endswith(".childlock"):
                props.append(PropValue(PropKey(device.did, *CHILD_LOCK), _parse_bool(val), source=TransportKind.MIIO_LAN))
            elif low.endswith(".silenceondemand"):
                props.append(PropValue(PropKey(device.did, *SILENCE_ON_DEMAND), _parse_bool(val), source=TransportKind.MIIO_LAN))
            elif fname == "BSH.Common.Root.ActiveProgram" or low.endswith(".activeprogram"):
                if isinstance(val, int) and val in progs_by_uid:
                    active_prog_val = progs_by_uid[val]
                elif isinstance(val, str) and val:
                    active_prog_val = val
            elif fname == "BSH.Common.Root.SelectedProgram" or low.endswith(".selectedprogram"):
                if isinstance(val, int) and val in progs_by_uid:
                    selected_prog_val = progs_by_uid[val]
                elif isinstance(val, str) and val:
                    selected_prog_val = val

        prog = active_prog_val or selected_prog_val
        if prog:
            props.append(PropValue(PropKey(device.did, *PROGRAM), prog, source=TransportKind.MIIO_LAN))
        return props, []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo,
    ) -> list[tuple[str, int, Any]]:
        """Encode ``PropValue`` writes into ``(kind, uid_or_prog, wire_val)`` steps."""
        by_name: dict[str, int] = self._idx["by_name"]
        by_uid: dict[int, dict[str, Any]] = self._idx["by_uid"]
        progs_by_name: dict[str, int] = self._idx["programs_by_name"]

        def _enum_rev(uid: int, want: str) -> Any:
            vals = by_uid.get(uid, {}).get("values") or {}
            wl = want.lower()
            for k, v in vals.items():
                if str(v).lower() == wl:
                    return int(k)
            return 2 if wl == "on" else 1

        out: list[tuple[str, int, Any]] = []
        for pv in values:
            prop = (pv.key.siid, pv.key.piid)
            if prop == POWER:
                uid = by_name.get("BSH.Common.Setting.PowerState", 539)
                out.append(("value", uid, _enum_rev(uid, "On" if bool(pv.value) else "Off")))
            elif prop == CHILD_LOCK:
                uid = by_name.get("BSH.Common.Setting.ChildLock", 524)
                out.append(("value", uid, bool(pv.value)))
            elif prop == SILENCE_ON_DEMAND:
                uid = by_name.get("Dishcare.Dishwasher.Option.SilenceOnDemand", 5136)
                out.append(("value", uid, bool(pv.value)))
            elif prop == PROGRAM:
                sval = str(pv.value or "").strip()
                puid = progs_by_name.get(sval) or progs_by_name.get(sval.lower())
                if puid is not None:
                    out.append(("select_program", puid, []))
        return out

    def encode_action(self, call: ActionCall, *, device: DeviceInfo) -> tuple[str, int, Any] | None:
        by_name: dict[str, int] = self._idx["by_name"]
        act = (call.siid, call.aiid)
        if act == ACT_START_PROGRAM:
            progs_by_name: dict[str, int] = self._idx["programs_by_name"]
            puid = None
            if call.params:
                raw = str(call.params[0])
                puid = progs_by_name.get(raw) or progs_by_name.get(raw.lower())
            if puid is None and progs_by_name:
                puid = progs_by_name.get("Dishcare.Dishwasher.Program.Eco50") or next(iter(progs_by_name.values()))
            return ("start_program", int(puid or 8196), [])
        if act == ACT_STOP_PROGRAM:
            return (
                "command",
                by_name.get("BSH.Common.Command.AbortProgram")
                or by_name.get("BSH.Common.Command.StopProgram")
                or 512,
                True,
            )
        if act == ACT_PAUSE_PROGRAM:
            uid = by_name.get("BSH.Common.Command.PauseProgram")
            if uid is None:
                return None
            return ("command", uid, True)
        if act == ACT_RESUME_PROGRAM:
            return ("command", by_name.get("BSH.Common.Command.ResumeProgram", 525), True)
        return None
