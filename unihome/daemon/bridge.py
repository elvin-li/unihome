# ruff: noqa: E402, F401, F811, F821, F822
"""MQTT bridge: Home Assistant discovery, state/command topics, availability.

Topic layout (``B`` = base_topic, ``N`` = node_id, ``D`` = sanitized did, ``O`` = object_id)::

    B/N/status                       online|offline (retained, last will)
    B/N/D/availability               online|offline (retained)
    B/N/D/O/state                    main state          (retained)
    B/N/D/O/brightness|color_temp    light extras        (retained)
    B/N/D/O/mode|temperature|...     climate/fan/cover extras (retained)
    B/N/D/O/set                      command in (never honoured when retained)
    B/N/D/O/<extra>/set              sub-feature command in
    B/N/D/O/press                    button action
    <discovery_prefix>/<component>/N_D/O/config   discovery (retained)
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import hashlib
import itertools
import logging
import math
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.customizes.converters import (
    hvac_mode_from_text,
    scale as _scale,
    vacuum_state_from_text,
)
from unihome.core.entities import EntityDesc
from unihome.core.spec import DeviceSpec
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.net.jsonwire import dumps_bytes, dumps_compact

from .config import Config, DeviceOverride
from .entities import (
    _EMPTY_MAP,
    COMPONENTS,
    EntityError,
    EntitySpec,
    coerce_entity,
    decode_command,
    decode_int,
    encode_plain,
    encode_state,
    lookup_option as _lookup_option,
    norm_object_id as _norm_obj_id,
    opt_key as _opt_key,
)
from .interfaces import HubLike, optional
from .metrics import Metrics
from .mqtt import Message, MqttClient

_LOG = logging.getLogger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
MAX_COMMAND_BYTES = 1024
BATCH = 16
RICH_COMPONENTS = ("climate", "fan", "cover", "vacuum")
_HA_HVAC_MODES = frozenset({"off", "auto", "cool", "heat", "dry", "fan_only", "heat_cool"})
_VACUUM_STATES = frozenset({"cleaning", "docked", "paused", "idle", "returning", "error"})
_VACUUM_COMMANDS = ("start", "pause", "stop", "return_to_base", "locate")
_VACUUM_FEATURE_FOR_CMD = {
    "start": "start",
    "pause": "pause",
    "stop": "stop",
    "return_to_base": "return_home",
    "locate": "locate",
}


def safe_id(did: str) -> str:
    return _SAFE.sub("_", did).strip("_") or "x"


def _num_json(v: float | int) -> int | float:
    return int(v) if isinstance(v, float) and v.is_integer() else v


def _match_option_value(options: Mapping[Any, str], text: str) -> Any:
    stripped = text.strip()
    for dev_val, label in options.items():
        if label == stripped:
            return dev_val
    low = stripped.lower()
    for dev_val, label in options.items():
        if label.lower() == low:
            return dev_val
    raise EntityError(f"unknown option {stripped!r}")


def _parse_bool_payload(
    text: str,
    extra_on: tuple[str, ...] = (),
    extra_off: tuple[str, ...] = (),
) -> bool:
    low = text.strip().lower()
    if low in ("on", "true", "1", *extra_on):
        return True
    if low in ("off", "false", "0", *extra_off):
        return False
    raise EntityError(f"bad boolean payload {text.strip()!r}")


def _is_truthy_value(val: Any, on_value: Any, off_value: Any) -> bool:
    if val is None:
        return False
    if val == on_value and (type(val) is type(on_value) or not isinstance(val, bool)):
        return True
    if val == off_value and (type(val) is type(off_value) or not isinstance(val, bool)):
        return False
    if isinstance(val, str):
        return val.lower() in ("on", "true", "1")
    return bool(val)


def _is_false_value(val: Any, off_value: Any) -> bool:
    if val is None:
        return False
    if isinstance(off_value, bool):
        if isinstance(val, bool):
            return val is off_value
        return val == 0 and off_value is False
    return val == off_value


@dataclass(slots=True)
class _RichEntity:
    """Internal representation for multi-feature HA platforms (climate/fan/cover/vacuum)."""

    component: str
    object_id: str
    name: str = ""
    device_class: str | None = None
    icon: str | None = None
    entity_category: str | None = None
    unit: str | None = None
    disabled: bool = False
    on_value: Any = True
    off_value: Any = False
    props: Mapping[str, tuple[int, int]] = field(default_factory=lambda: _EMPTY_MAP)
    actions: Mapping[str, tuple[int, int, tuple[Any, ...]]] = field(default_factory=lambda: _EMPTY_MAP)
    readable_props: set[tuple[int, int]] | None = None
    # climate
    mode_map: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAP)
    mode_rev: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)
    hvac_modes: list[str] = field(default_factory=list)
    default_hvac_mode: str = "auto"
    temp_range: tuple[float, float, float | None] | None = None
    temp_is_int: bool = False
    fan_options: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)
    swing_options: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)
    # fan
    speed_range: tuple[float, float, float] | None = None
    fan_levels: list[tuple[Any, str]] = field(default_factory=list)
    preset_role: str | None = None
    preset_options: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)
    # cover
    motor_values: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_MAP)
    pos_range: tuple[float, float] = (0.0, 100.0)
    target_pos_range: tuple[float, float] = (0.0, 100.0)
    motor_reverse: bool = False
    position_reverse: bool = False
    status_options: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)

    def prop_key(self, did: str, role: str) -> PropKey | None:
        ref = self.props.get(role)
        return None if ref is None else PropKey(did, ref[0], ref[1])

    def action_call(self, did: str, role: str) -> ActionCall | None:
        ref = self.actions.get(role)
        return None if ref is None else ActionCall(did, ref[0], ref[1], ref[2])

    def watched_keys(self, did: str) -> list[PropKey]:
        keys: list[PropKey] = []
        for role, (siid, piid) in self.props.items():
            if self.readable_props is not None:
                if (siid, piid) not in self.readable_props:
                    continue
            elif self.component == "cover" and role == "motor":
                continue
            keys.append(PropKey(did, siid, piid))
        return keys


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _to_hvac_mode(label: str) -> str | None:
    low = label.strip().lower()
    if low in _HA_HVAC_MODES:
        return low
    return hvac_mode_from_text(label)


def _options_from_raw(raw: Any) -> dict[Any, str]:
    if isinstance(raw, Mapping):
        return {_opt_key(k): str(v) for k, v in raw.items()}
    if isinstance(raw, (list, tuple)):
        out: dict[Any, str] = {}
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                out[_opt_key(item[0])] = str(item[1])
            else:
                out[str(item)] = str(item)
        return out
    return {}


def _spec_prop_options(dev_spec: DeviceSpec | None, ref: tuple[int, int] | None) -> dict[Any, str]:
    if dev_spec is None or ref is None:
        return {}
    p = dev_spec.prop(ref[0], ref[1])
    if p is None or not p.value_list:
        return {}
    return {item.value: item.description for item in p.value_list}


def _desc_to_entity_spec(desc: EntityDesc, dev_spec: DeviceSpec | None) -> EntitySpec:
    comp = desc.platform.value
    obj_id = _norm_obj_id(desc.key)
    opts = desc.options
    if comp == "button":
        a = desc.actions.get("press")
        if a is None:
            raise EntityError("button EntityDesc missing press action")
        return EntitySpec(
            component="button", object_id=obj_id, name=desc.name,
            siid=a.siid, aiid=a.aiid, device_class=desc.device_class,
            entity_category="config" if desc.primary is False and not desc.device_class else None,
        )
    if comp == "light":
        on = desc.props.get("on")
        if on is None:
            raise EntityError("light EntityDesc missing on prop")
        br = desc.props.get("brightness")
        ct = desc.props.get("color_temp")
        br_rng = opts.get("brightness_range") or (0, 100)
        ct_rng = opts.get("color_temp_kelvin") or (2700, 6500)
        return EntitySpec(
            component="light", object_id=obj_id, name=desc.name,
            siid=on.siid, piid=on.piid,
            bright_siid=br.siid if br else None, bright_piid=br.piid if br else None,
            bright_max=int(br_rng[1]),
            ct_siid=ct.siid if ct else None, ct_piid=ct.piid if ct else None,
            ct_min=int(ct_rng[0]), ct_max=int(ct_rng[1]),
        )
    ref = desc.props.get("value") or desc.props.get("on")
    if ref is None:
        raise EntityError(f"{comp} EntityDesc missing value prop")
    val_opts = _options_from_raw(opts.get("values")) or _spec_prop_options(dev_spec, (ref.siid, ref.piid))
    return EntitySpec(
        component=comp, object_id=obj_id, name=desc.name,
        siid=ref.siid, piid=ref.piid,
        device_class=desc.device_class, unit=desc.unit,
        state_class=opts.get("state_class"),
        min=opts.get("min"), max=opts.get("max"), step=opts.get("step"),
        options=val_opts,
    )


def _pair_from(data: Mapping[str, Any], prefix: str, default_siid: int | None,
               piid_name: str = "piid") -> tuple[int, int] | None:
    piid = data.get(f"{prefix}_{piid_name}")
    if piid is None:
        return None
    siid = data.get(f"{prefix}_siid")
    if siid is None:
        siid = default_siid
    if siid is None:
        raise EntityError(f"{prefix}_{piid_name} requires {prefix}_siid or siid")
    return (int(siid), int(piid))


def _dict_props_and_actions(
    comp: str, data: Mapping[str, Any]
) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int, tuple[Any, ...]]], dict[str, Any]]:
    default_siid = int(data["siid"]) if data.get("siid") is not None else None
    props: dict[str, tuple[int, int]] = {}
    actions: dict[str, tuple[int, int, tuple[Any, ...]]] = {}
    opts = dict(data.get("options") or {})

    raw_props = data.get("props")
    if isinstance(raw_props, Mapping):
        for role, ref in raw_props.items():
            if isinstance(ref, (list, tuple)) and len(ref) >= 2:
                props[str(role)] = (int(ref[0]), int(ref[1]))
            elif isinstance(ref, Mapping) and "siid" in ref and "piid" in ref:
                props[str(role)] = (int(ref["siid"]), int(ref["piid"]))

    raw_actions = data.get("actions")
    if isinstance(raw_actions, Mapping):
        for role, ref in raw_actions.items():
            rname = "return_to_base" if role == "dock" else str(role)
            if isinstance(ref, (list, tuple)) and len(ref) >= 2:
                params = tuple(ref[2]) if len(ref) > 2 else ()
                actions[rname] = (int(ref[0]), int(ref[1]), params)
            elif isinstance(ref, Mapping) and "siid" in ref and "aiid" in ref:
                actions[rname] = (int(ref["siid"]), int(ref["aiid"]), tuple(ref.get("params") or ()))

    def take_prop(role: str, *prefixes: str, allow_bare: bool = False) -> None:
        if role in props:
            return
        for p in prefixes:
            if (pair := _pair_from(data, p, default_siid)) is not None:
                props[role] = pair
                return
        if allow_bare and default_siid is not None and data.get("piid") is not None:
            props[role] = (default_siid, int(data["piid"]))

    def take_action(role: str, *prefixes: str, allow_bare: bool = False) -> None:
        if role in actions:
            return
        for p in prefixes:
            if (pair := _pair_from(data, p, default_siid, piid_name="aiid")) is not None:
                actions[role] = (pair[0], pair[1], ())
                return
        if allow_bare and default_siid is not None and data.get("aiid") is not None:
            actions[role] = (default_siid, int(data["aiid"]), ())

    if comp == "climate":
        take_prop("on", "on")
        take_prop("mode", "mode")
        take_prop("target_temperature", "target_temp", "target_temperature", "temp", allow_bare=True)
        take_prop("current_temperature", "current_temp", "current_temperature")
        take_prop("current_humidity", "current_humidity")
        take_prop("fan_level", "fan", "fan_mode", "fan_level")
        take_prop("swing", "swing")
        for k in ("modes", "mode_options", "hvac_modes", "min_temp", "max_temp", "temp_step",
                  "temp_range", "temp_is_int", "fan_modes", "swing_modes", "default_mode"):
            if k in data and data[k] is not None:
                opts[k] = data[k]
    elif comp == "fan":
        take_prop("on", "on", allow_bare=True)
        take_prop("speed", "speed")
        take_prop("fan_level", "fan_level")
        take_prop("mode", "mode")
        take_prop("swing", "osc", "oscillation", "swing")
        for k in ("speed_range", "speed_min", "speed_max", "speed_step",
                  "fan_levels", "modes", "mode_options", "preset_modes"):
            if k in data and data[k] is not None:
                opts[k] = data[k]
    elif comp == "cover":
        take_prop("motor", "motor")
        take_prop("target_position", "target_position", "target_pos")
        take_prop("position", "position", "pos", allow_bare=True)
        take_prop("status", "status")
        for k in ("motor_values", "position_range", "position_min", "position_max",
                  "status_options", "motor_reverse", "position_reverse"):
            if k in data and data[k] is not None:
                opts[k] = data[k]
    elif comp == "vacuum":
        take_prop("status", "status", allow_bare=True)
        take_prop("fan_level", "fan", "fan_speed", "fan_level")
        take_prop("battery", "battery")
        take_action("start", "start", allow_bare=True)
        take_action("pause", "pause")
        take_action("stop", "stop")
        take_action("return_to_base", "dock", "return_to_base")
        take_action("locate", "locate")
        for k in ("status_options", "fan_speeds", "fan_speed_list", "fan_options"):
            if k in data and data[k] is not None:
                opts[k] = data[k]

    return props, actions, opts


def _build_rich_entity(
    *,
    component: str,
    object_id: str,
    name: str,
    props: dict[str, tuple[int, int]],
    actions: dict[str, tuple[int, int, tuple[Any, ...]]],
    options: Mapping[str, Any],
    dev_spec: DeviceSpec | None = None,
    device_class: str | None = None,
    icon: str | None = None,
    entity_category: str | None = None,
    unit: str | None = None,
    disabled: bool = False,
    on_value: Any = True,
    off_value: Any = False,
    svc_name: str = "",
) -> _RichEntity:
    readable: set[tuple[int, int]] | None = None
    if dev_spec is not None:
        readable = set()
        for siid, piid in props.values():
            sp = dev_spec.prop(siid, piid)
            if sp is None or sp.readable:
                readable.add((siid, piid))

    ent = _RichEntity(
        component=component,
        object_id=object_id,
        name=name,
        device_class=device_class,
        icon=icon,
        entity_category=entity_category,
        unit=unit,
        disabled=disabled,
        on_value=on_value,
        off_value=off_value,
        props=props,
        actions=actions,
        readable_props=readable,
    )

    if component == "climate":
        if not ("target_temperature" in props or "mode" in props or "on" in props):
            raise EntityError("climate needs target_temperature, mode, or on property")
        mode_map: dict[str, Any] = {}
        mode_rev: dict[Any, str] = {}
        raw_modes = options.get("mode_options") if options.get("mode_options") is not None else options.get("modes")
        spec_modes = _spec_prop_options(dev_spec, props.get("mode"))
        if spec_modes:
            for dev_val, label in spec_modes.items():
                m = _to_hvac_mode(label)
                if m and m not in mode_map:
                    mode_map[m] = dev_val
                    mode_rev[dev_val] = m
        elif isinstance(raw_modes, Mapping):
            for k, v in raw_modes.items():
                kl = str(k).strip().lower()
                if kl in _HA_HVAC_MODES and str(v).strip().lower() not in _HA_HVAC_MODES:
                    dev_val = _opt_key(v)
                    m = kl
                else:
                    dev_val = _opt_key(k)
                    m = _to_hvac_mode(str(v)) or ""
                if m and m not in mode_map:
                    mode_map[m] = dev_val
                    mode_rev[dev_val] = m
        elif isinstance(raw_modes, (list, tuple)):
            for item in raw_modes:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    dev_val, label = _opt_key(item[0]), str(item[1])
                else:
                    dev_val, label = str(item), str(item)
                m = _to_hvac_mode(label)
                if m and m not in mode_map:
                    mode_map[m] = dev_val
                    mode_rev[dev_val] = m

        default_mode = str(
            options.get("default_mode")
            or ("heat" if svc_name in ("heater", "ptc-bath-heater") else "auto")
        )
        modes: list[str] = []
        if "on" in props or "off" in mode_map:
            modes.append("off")
        if "mode" not in props and not mode_map:
            modes.append(default_mode)
        else:
            modes.extend(m for m in mode_map if m != "off")
        ent.mode_map = mode_map
        ent.mode_rev = mode_rev
        ent.hvac_modes = modes
        ent.default_hvac_mode = default_mode

        tt_ref = props.get("target_temperature")
        tt_prop = dev_spec.prop(*tt_ref) if (dev_spec and tt_ref) else None
        tr = options.get("temp_range")
        if tr is not None:
            ent.temp_range = (float(tr[0]), float(tr[1]), float(tr[2]) if len(tr) > 2 and tr[2] is not None else None)
        elif tt_prop is not None and tt_prop.value_range is not None:
            vr = tt_prop.value_range
            ent.temp_range = (float(vr.min), float(vr.max), float(vr.step) if vr.step is not None else None)
        elif options.get("min_temp") is not None and options.get("max_temp") is not None:
            step = options.get("temp_step")
            ent.temp_range = (float(options["min_temp"]), float(options["max_temp"]), float(step) if step is not None else None)
        elif options.get("temp_step") is not None:
            ent.temp_range = (16.0, 30.0, float(options["temp_step"]))
        if "temp_is_int" in options:
            ent.temp_is_int = bool(options["temp_is_int"])
        elif tt_prop is not None:
            ent.temp_is_int = tt_prop.format not in ("float", "double")

        ent.fan_options = _spec_prop_options(dev_spec, props.get("fan_level")) or _options_from_raw(options.get("fan_modes"))
        ent.swing_options = _spec_prop_options(dev_spec, props.get("swing")) or _options_from_raw(options.get("swing_modes"))

    elif component == "fan":
        if "on" not in props:
            raise EntityError("fan needs on property")
        sp_ref = props.get("speed")
        sp_prop = dev_spec.prop(*sp_ref) if (dev_spec and sp_ref) else None
        sr = options.get("speed_range")
        if sr is not None:
            step = float(sr[2]) if len(sr) > 2 and sr[2] is not None else (
                float(sp_prop.value_range.step) if sp_prop and sp_prop.value_range and sp_prop.value_range.step else 1.0
            )
            if not math.isfinite(step) or step <= 0:
                raise EntityError("speed_range step must be > 0")
            ent.speed_range = (float(sr[0]), float(sr[1]), step)
        elif sp_prop is not None and sp_prop.value_range is not None:
            vr = sp_prop.value_range
            vr_step = float(vr.step) if vr.step is not None else 1.0
            if not math.isfinite(vr_step) or vr_step <= 0:
                vr_step = 1.0
            ent.speed_range = (float(vr.min), float(vr.max), vr_step)
        elif sp_ref is not None:
            step = float(options.get("speed_step", 1))
            if not math.isfinite(step) or step <= 0:
                raise EntityError("speed_step must be > 0")
            ent.speed_range = (
                float(options.get("speed_min", 1)),
                float(options.get("speed_max", 100)),
                step,
            )

        mode_opts = _spec_prop_options(dev_spec, props.get("mode")) or _options_from_raw(
            options.get("mode_options") or options.get("modes")
        )
        fl_opts = _spec_prop_options(dev_spec, props.get("fan_level")) or _options_from_raw(
            options.get("fan_levels") or options.get("preset_modes")
        )
        if fl_opts:
            non_auto = [(k, v) for k, v in fl_opts.items() if v.strip().lower() not in ("auto", "自动")]
            ent.fan_levels = non_auto or list(fl_opts.items())
            ent.fan_levels.sort(key=lambda kv: (0, kv[0]) if isinstance(kv[0], (int, float)) else (1, str(kv[0])))
        if "mode" in props and mode_opts:
            ent.preset_role = "mode"
            ent.preset_options = mode_opts
        elif "fan_level" in props and fl_opts:
            ent.preset_role = "fan_level"
            ent.preset_options = fl_opts
        elif "preset_modes" in options and isinstance(options["preset_modes"], Mapping):
            ent.preset_role = "mode" if "mode" in props else ("fan_level" if "fan_level" in props else None)
            ent.preset_options = _options_from_raw(options["preset_modes"])

    elif component == "cover":
        if not any(k in props for k in ("motor", "target_position", "position")):
            raise EntityError("cover needs motor, target_position, or position property")
        raw_mv = options.get("motor_values")
        if isinstance(raw_mv, Mapping):
            ent.motor_values = {str(k).lower(): v for k, v in raw_mv.items()}
        elif (m_opts := _spec_prop_options(dev_spec, props.get("motor"))):
            cmds: dict[str, Any] = {}
            for val, desc in m_opts.items():
                d = desc.lower()
                if any(w in d for w in ("open", "up", "rise")):
                    cmds.setdefault("open", val)
                elif any(w in d for w in ("close", "down", "lower")):
                    cmds.setdefault("close", val)
                elif any(w in d for w in ("pause", "stop")):
                    cmds.setdefault("stop", val)
            ent.motor_values = cmds
        ent.motor_reverse = bool(options.get("motor_reverse"))
        ent.position_reverse = bool(options.get("position_reverse"))

        pr = options.get("position_range")
        if pr is not None:
            ent.pos_range = (float(pr[0]), float(pr[1]))
            ent.target_pos_range = ent.pos_range
        elif options.get("position_min") is not None or options.get("position_max") is not None:
            ent.pos_range = (float(options.get("position_min", 0)), float(options.get("position_max", 100)))
            ent.target_pos_range = ent.pos_range
        else:
            pos_prop = dev_spec.prop(*props["position"]) if (dev_spec and "position" in props) else None
            tgt_prop = dev_spec.prop(*props["target_position"]) if (dev_spec and "target_position" in props) else None
            if tgt_prop and tgt_prop.value_range:
                ent.target_pos_range = (float(tgt_prop.value_range.min), float(tgt_prop.value_range.max))
            if pos_prop and pos_prop.value_range:
                ent.pos_range = (float(pos_prop.value_range.min), float(pos_prop.value_range.max))
            else:
                ent.pos_range = ent.target_pos_range
        ent.status_options = _spec_prop_options(dev_spec, props.get("status")) or _options_from_raw(options.get("status_options"))

    elif component == "vacuum":
        if not actions and "status" not in props:
            raise EntityError("vacuum needs at least one action or status property")
        ent.status_options = _spec_prop_options(dev_spec, props.get("status")) or _options_from_raw(options.get("status_options"))
        ent.fan_options = (
            _spec_prop_options(dev_spec, props.get("fan_level"))
            or _options_from_raw(options.get("fan_options") or options.get("fan_speeds") or options.get("fan_speed_list"))
        )

    return ent


def _coerce_any_entity(raw: Any, dev_spec: DeviceSpec | None = None) -> EntitySpec | _RichEntity:
    if isinstance(raw, EntityDesc):
        comp = raw.platform.value
        if comp in COMPONENTS:
            spec = _desc_to_entity_spec(raw, dev_spec)
            return coerce_entity(spec)
        if comp in RICH_COMPONENTS:
            props = {r: (ref.siid, ref.piid) for r, ref in raw.props.items()}
            actions = {
                ("return_to_base" if r == "dock" else r): (ref.siid, ref.aiid, ())
                for r, ref in raw.actions.items()
            }
            svc_name = ""
            if dev_spec is not None and raw.siid in dev_spec.services:
                svc_name = dev_spec.services[raw.siid].name
            return _build_rich_entity(
                component=comp,
                object_id=_norm_obj_id(raw.key),
                name=raw.name,
                props=props,
                actions=actions,
                options=raw.options,
                dev_spec=dev_spec,
                device_class=raw.device_class,
                unit=raw.unit,
                disabled=raw.disabled,
                svc_name=svc_name,
            )
        raise EntityError(f"unsupported component {comp!r}")
    if isinstance(raw, Mapping) and raw.get("component") in RICH_COMPONENTS:
        comp = str(raw["component"])
        if not raw.get("object_id"):
            raise EntityError("object_id is required")
        obj_id = _norm_obj_id(raw["object_id"])
        props, actions, opts = _dict_props_and_actions(comp, raw)
        return _build_rich_entity(
            component=comp,
            object_id=obj_id,
            name=str(raw.get("name") or ""),
            props=props,
            actions=actions,
            options=opts,
            dev_spec=dev_spec,
            device_class=raw.get("device_class"),
            icon=raw.get("icon"),
            entity_category=raw.get("entity_category"),
            unit=raw.get("unit"),
            disabled=bool(raw.get("disabled", False)),
            on_value=raw.get("on_value", True),
            off_value=raw.get("off_value", False),
        )
    return coerce_entity(raw)


@dataclass(slots=True)
class _Route:
    did: str
    spec: EntitySpec | _RichEntity
    role: str


_load_split_part('_bridge_mqttbridge_1_1', globals())
_load_split_part('_bridge_mqttbridge_2_2', globals())
class MqttBridge(_MqttBridgeSplitMixin1, _MqttBridgeSplitMixin2):
    __slots__ = (
        "_avail_src",
        "_base",
        "_bg",
        "_cmd_queues",
        "_cmd_routes",
        "_cmd_workers",
        "_devices",
        "_did_cmd_topics",
        "_did_state_keys",
        "_disc",
        "_drop_warn_at",
        "_flusher",
        "_ha_status_task",
        "_last",
        "_pending",
        "_prefix",
        "_prop_cache",
        "_reset_on_next_sync",
        "_rich_keys",
        "_sem",
        "_specs",
        "_started",
        "_state_lock",
        "_state_routes",
        "_sync_lock",
        "_sync_task",
        "_synced_sig",
        "_tdid",
        "_tdid_reverse",
        "_unsubs",
        "bus",
        "cfg",
        "hub",
        "metrics",
        "mqtt",
        "status_topic",
    )
    def __init__(self, cfg: Config, bus: EventBus, hub: HubLike, mqtt: MqttClient | None = None,
                 metrics: Metrics | None = None) -> None:
        self.cfg, self.bus, self.hub = cfg, bus, hub
        self.mqtt: MqttClient = mqtt  # type: ignore[assignment]  # bound later via bind()
        self.metrics = metrics or Metrics()
        m = cfg.mqtt
        self._base = f"{m.base_topic}/{cfg.node_id}"
        self._prefix = m.discovery_prefix
        self.status_topic = f"{self._base}/status"
        self._tdid: dict[str, str] = {}                       # did -> topic id
        self._tdid_reverse: set[str] = set()                   # reverse lookup for O(1) collision checks
        self._specs: dict[str, list[EntitySpec | _RichEntity]] = {}  # did -> entities
        self._devices: dict[str, DeviceInfo] = {}
        self._cmd_routes: dict[str, _Route] = {}
        self._state_routes: dict[PropKey, list[tuple[EntitySpec | _RichEntity, str, str]]] = {}
        self._rich_keys: set[PropKey] = set()
        self._did_state_keys: dict[str, set[PropKey]] = {}
        self._did_cmd_topics: dict[str, list[str]] = {}
        self._synced_sig: dict[str, tuple[Any, ...]] = {}
        self._prop_cache: dict[PropKey, Any] = {}
        self._avail_src: dict[str, dict[TransportKind | None, bool]] = {}
        self._last: dict[str, str] = {}                       # topic -> last published payload
        self._disc: dict[str, bytes] = {}                      # discovery topic -> sha256 digest
        self._unsubs: list[Any] = []
        self._sync_task: asyncio.Task | None = None
        self._ha_status_task: asyncio.Task | None = None
        self._reset_on_next_sync = False
        self._sync_lock = asyncio.Lock()
        self._bg: set[asyncio.Task] = set()
        self._cmd_queues: dict[str, asyncio.Queue] = {}
        self._cmd_workers: dict[str, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(4)
        self._started = False
        # Prop pushes are queued here (last value wins) and written by one
        # flusher task, batching publishes per write/drain.
        self._pending: dict[str, str] = {}
        self._flusher: asyncio.Task | None = None
        self._state_lock = asyncio.Lock()   # state publishes reach the broker in record order
        self._drop_warn_at: dict[str, float] = {}
    FLUSH_CHUNK = 256   # publishes per write; the flusher yields to the loop between chunks
    _MAX_QUEUED = 32   # per device; older commands are dropped beyond this
