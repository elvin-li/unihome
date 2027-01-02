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
from unihome.core.values import safe_float as _finite_float
from unihome.net.engine import finish_cleanup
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


def _as_miid(val: Any, label: str) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, str)):
        raise EntityError(f"{label} must be an integer")
    try:
        return int(val)
    except ValueError as exc:
        raise EntityError(f"{label} must be an integer") from exc


def _finite_num(val: Any, label: str) -> float:
    if isinstance(val, bool):
        raise EntityError(f"{label} must be a finite number")
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EntityError(f"{label} must be a finite number") from exc
    if not math.isfinite(num):
        raise EntityError(f"{label} must be a finite number")
    return num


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
    return (_as_miid(siid, f"{prefix}_siid"), _as_miid(piid, f"{prefix}_{piid_name}"))


def _dict_props_and_actions(
    comp: str, data: Mapping[str, Any]
) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int, tuple[Any, ...]]], dict[str, Any]]:
    default_siid = _as_miid(data["siid"], "siid") if data.get("siid") is not None else None
    props: dict[str, tuple[int, int]] = {}
    actions: dict[str, tuple[int, int, tuple[Any, ...]]] = {}
    opts = dict(data.get("options") or {})

    raw_props = data.get("props")
    if isinstance(raw_props, Mapping):
        for role, ref in raw_props.items():
            if isinstance(ref, (list, tuple)) and len(ref) >= 2:
                props[str(role)] = (_as_miid(ref[0], "siid"), _as_miid(ref[1], "piid"))
            elif isinstance(ref, Mapping) and "siid" in ref and "piid" in ref:
                props[str(role)] = (_as_miid(ref["siid"], "siid"), _as_miid(ref["piid"], "piid"))

    raw_actions = data.get("actions")
    if isinstance(raw_actions, Mapping):
        for role, ref in raw_actions.items():
            rname = "return_to_base" if role == "dock" else str(role)
            if isinstance(ref, (list, tuple)) and len(ref) >= 2:
                params = tuple(ref[2]) if len(ref) > 2 else ()
                actions[rname] = (_as_miid(ref[0], "siid"), _as_miid(ref[1], "aiid"), params)
            elif isinstance(ref, Mapping) and "siid" in ref and "aiid" in ref:
                actions[rname] = (_as_miid(ref["siid"], "siid"), _as_miid(ref["aiid"], "aiid"), tuple(ref.get("params") or ()))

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
            ent.temp_range = (
                _finite_num(tr[0], "temp_range[0]"),
                _finite_num(tr[1], "temp_range[1]"),
                _finite_num(tr[2], "temp_range[2]") if len(tr) > 2 and tr[2] is not None else None,
            )
        elif tt_prop is not None and tt_prop.value_range is not None:
            vr = tt_prop.value_range
            ent.temp_range = (float(vr.min), float(vr.max), float(vr.step) if vr.step is not None else None)
        elif options.get("min_temp") is not None and options.get("max_temp") is not None:
            step = options.get("temp_step")
            ent.temp_range = (
                _finite_num(options["min_temp"], "min_temp"),
                _finite_num(options["max_temp"], "max_temp"),
                _finite_num(step, "temp_step") if step is not None else None,
            )
        elif options.get("temp_step") is not None:
            ent.temp_range = (16.0, 30.0, _finite_num(options["temp_step"], "temp_step"))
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
            step = _finite_num(sr[2], "speed_range[2]") if len(sr) > 2 and sr[2] is not None else (
                float(sp_prop.value_range.step) if sp_prop and sp_prop.value_range and sp_prop.value_range.step else 1.0
            )
            if not math.isfinite(step) or step <= 0:
                raise EntityError("speed_range step must be > 0")
            ent.speed_range = (_finite_num(sr[0], "speed_range[0]"), _finite_num(sr[1], "speed_range[1]"), step)
        elif sp_prop is not None and sp_prop.value_range is not None:
            vr = sp_prop.value_range
            vr_step = float(vr.step) if vr.step is not None else 1.0
            if not math.isfinite(vr_step) or vr_step <= 0:
                vr_step = 1.0
            ent.speed_range = (float(vr.min), float(vr.max), vr_step)
        elif sp_ref is not None:
            step = _finite_num(options.get("speed_step", 1), "speed_step")
            if step <= 0:
                raise EntityError("speed_step must be > 0")
            ent.speed_range = (
                _finite_num(options.get("speed_min", 1), "speed_min"),
                _finite_num(options.get("speed_max", 100), "speed_max"),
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
            ent.pos_range = (_finite_num(pr[0], "position_range[0]"), _finite_num(pr[1], "position_range[1]"))
            ent.target_pos_range = ent.pos_range
        elif options.get("position_min") is not None or options.get("position_max") is not None:
            ent.pos_range = (
                _finite_num(options.get("position_min", 0), "position_min"),
                _finite_num(options.get("position_max", 100), "position_max"),
            )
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


class MqttBridge:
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

    # ---- lifecycle --------------------------------------------------------
    def bind(self, mqtt: MqttClient) -> None:
        self.mqtt = mqtt
    def attach(self) -> None:
        """Wire handlers. Call before ``mqtt.start()`` so filters are subscribed on connect."""
        b = self._base
        for flt in (f"{b}/+/+/set", f"{b}/+/+/+/set", f"{b}/+/+/press"):
            self.mqtt.subscribe_handler(flt, self._on_command)
        self.mqtt.subscribe_handler(f"{self._prefix}/status", self._on_ha_status)
        self._unsubs += [
            self.bus.subscribe(busmod.PROP, self._on_prop),
            self.bus.subscribe(busmod.AVAILABILITY, self._on_avail),
            self.bus.subscribe(busmod.DEVICES, lambda _p: self.request_sync()),
        ]
        self._started = True
    async def on_connect(self) -> None:
        """Called by the MQTT client after each (re)connect."""
        await self.mqtt.publish(self.status_topic, "online", qos=1, retain=True)
        self._last.clear()
        self._disc.clear()
        self._synced_sig.clear()
        await self.sync(force_refresh=True)
        if self._pending and (self._flusher is None or self._flusher.done()):
            self._flusher = asyncio.get_running_loop().create_task(self._flush_states())
    async def stop(self) -> None:
        self._started = False
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        tasks = [
            t for t in (self._sync_task, self._ha_status_task, self._flusher, *self._bg, *self._cmd_workers.values()) if t
        ]
        self._sync_task = None
        self._ha_status_task = None
        self._reset_on_next_sync = False
        self._flusher = None
        self._bg.clear()
        self._cmd_workers.clear()
        self._cmd_queues.clear()
        self._drop_warn_at.clear()
        self._pending.clear()
        for t in tasks:
            if not t.done():
                t.cancel()

        async def _teardown() -> None:
            try:
                for t in tasks:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await t
            finally:
                # a clean DISCONNECT suppresses the will, so say goodbye ourselves
                if self.mqtt is not None:
                    with contextlib.suppress(Exception):
                        await self.mqtt.publish(self.status_topic, "offline", qos=1, retain=True)

        await finish_cleanup(_teardown())
    # ---- topics -----------------------------------------------------------
    def _t(self, did: str, *parts: str) -> str:
        return "/".join((self._base, self._tdid[did], *parts))
    def _assign_tdid(self, did: str) -> bool:
        if did in self._tdid:
            return True
        if len(self._tdid_reverse) != len(self._tdid):
            self._tdid_reverse = set(self._tdid.values())
        cand = safe_id(did)
        if cand in self._tdid_reverse:
            _LOG.error("device id collision after sanitising %r; device skipped", did)
            return False
        self._tdid[did] = cand
        self._tdid_reverse.add(cand)
        return True
    # ---- sync devices -----------------------------------------------------
    def request_sync(self) -> None:
        if not self._started or self._sync_task and not self._sync_task.done():
            return

        async def _later() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts of DEVICES events
            await self.sync()

        self._sync_task = asyncio.create_task(_later())
    def _spec_for(self, did: str) -> DeviceSpec | None:
        for obj in (self.hub, getattr(self.hub, "hub", None)):
            if obj is None:
                continue
            fn = optional(obj, "spec_for")
            if fn is not None:
                try:
                    spec = fn(did)
                    if spec is not None:
                        return spec
                except Exception:
                    pass
        return None
    async def _resolve_entities(self, dev: DeviceInfo, ov: DeviceOverride | None) -> list[EntitySpec | _RichEntity]:
        dev_spec = self._spec_for(dev.did)
        raw: Iterable[Any] = ()
        if ov and ov.entities:
            raw = ov.entities
        else:
            fn = optional(self.hub, "entities_for")
            if fn is not None:
                try:
                    raw = fn(dev) or ()
                except Exception:
                    _LOG.exception("entities_for failed for %s", dev.did)
            else:
                for obj in (self.hub, getattr(self.hub, "hub", None)):
                    efn = optional(obj, "entities") if obj is not None else None
                    if efn is not None:
                        try:
                            raw = await efn(dev.did) or ()
                            if dev_spec is None:
                                dev_spec = self._spec_for(dev.did)
                        except Exception:
                            _LOG.exception("entities() failed for %s", dev.did)
                        break
        out: list[EntitySpec | _RichEntity] = []
        seen: set[str] = set()
        for r in raw:
            try:
                spec = _coerce_any_entity(r, dev_spec)
            except EntityError as exc:
                _LOG.warning("device %s: bad entity skipped: %s", dev.did, exc)
                continue
            if spec.object_id in seen:
                _LOG.warning("device %s: duplicate object_id %s skipped", dev.did, spec.object_id)
                continue
            seen.add(spec.object_id)
            out.append(spec)
        return out
    @staticmethod
    def _dev_sync_sig(dev: DeviceInfo, ov: DeviceOverride | None, spec: DeviceSpec | None) -> tuple[Any, ...]:
        extra = getattr(dev, "extra", None)
        extra_sig = (
            tuple(sorted((str(k), repr(v)) for k, v in extra.items()))
            if isinstance(extra, Mapping)
            else ()
        )
        ov_sig = (
            None
            if ov is None
            else (
                ov.name,
                ov.room,
                ov.ignore,
                repr(ov.entities) if ov.entities else "",
            )
        )
        return (
            dev.name,
            dev.model,
            getattr(dev, "urn", None),
            getattr(dev, "protocol", None),
            getattr(dev, "ip", None),
            getattr(dev, "mac", None),
            getattr(dev, "parent_did", None),
            extra_sig,
            ov_sig,
            id(spec) if spec is not None else 0,
        )
    async def sync(self, force_refresh: bool = False) -> None:
        async with self._sync_lock:
            try:
                devices = await self.hub.list_devices()
            except Exception:
                _LOG.exception("list_devices failed")
                return
            if self._reset_on_next_sync:
                self._reset_on_next_sync = False
                self._last.clear()
                self._disc.clear()
                self._synced_sig.clear()
            overrides = self.cfg.devices
            current = {d.did: d for d in devices if not (overrides.get(d.did) and overrides[d.did].ignore)}
            for did in [d for d in self._devices if d not in current]:
                await self._remove_device(did)
            if not self._disc:
                self._synced_sig.clear()
            fresh: list[str] = []
            for did in current:
                self._assign_tdid(did)
            for did, dev in current.items():
                if did not in self._tdid:
                    continue
                self._devices[did] = dev
                ov = overrides.get(did)
                dev_spec = self._spec_for(did)
                sig = self._dev_sync_sig(dev, ov, dev_spec)
                if not force_refresh and did in self._specs and self._synced_sig.get(did) == sig:
                    continue
                specs = await self._resolve_entities(dev, ov)
                old_specs = self._specs.get(did)
                new = old_specs is None
                self._specs[did] = specs
                self._index(did, specs)
                if old_specs is not None:
                    self._evict_orphaned_device_state(did, old_specs, specs)
                await self._publish_device(did, dev, specs)
                # Refresh spec reference after _resolve_entities in case entities() loads the spec.
                self._synced_sig[did] = self._dev_sync_sig(dev, ov, self._spec_for(did))
                if new or force_refresh:
                    fresh.append(did)
            if self.cfg.initial_refresh and fresh:
                self._spawn(self._refresh(fresh))
    def _evict_orphaned_device_state(
        self,
        did: str,
        old_specs: list[EntitySpec | _RichEntity],
        specs: list[EntitySpec | _RichEntity],
    ) -> None:
        new_disc = {self._disc_topic(did, s) for s in specs}
        for s in old_specs:
            t = self._disc_topic(did, s)
            if t not in new_disc:
                self._disc.pop(t, None)
        for k in [k for k in self._prop_cache if k.did == did and k not in self._rich_keys]:
            del self._prop_cache[k]
        prefix = f"{self._base}/{self._tdid[did]}/"
        valid_topics = {f"{prefix}availability"}
        rich_prefixes: list[str] = []
        for s in specs:
            ent_base = f"{prefix}{s.object_id}"
            if isinstance(s, _RichEntity):
                rich_prefixes.append(f"{ent_base}/")
            elif s.component != "button":
                valid_topics.add(f"{ent_base}/state")
                if s.component == "light":
                    if s.bright_siid is not None and s.bright_piid is not None:
                        valid_topics.add(f"{ent_base}/brightness")
                    if s.ct_siid is not None and s.ct_piid is not None:
                        valid_topics.add(f"{ent_base}/color_temp")
        rich_tup = tuple(rich_prefixes)
        for cache in (self._last, self._pending):
            for t in [
                t for t in cache
                if t.startswith(prefix) and t not in valid_topics and not (rich_tup and t.startswith(rich_tup))
            ]:
                del cache[t]
    def _clear_routes(self, did: str) -> None:
        for k in self._did_state_keys.pop(did, ()):
            self._state_routes.pop(k, None)
            self._rich_keys.discard(k)
        for t in self._did_cmd_topics.pop(did, ()):
            self._cmd_routes.pop(t, None)
    def _add_state_route(
        self,
        did: str,
        key: PropKey,
        entry: tuple[EntitySpec | _RichEntity, str, str],
        *,
        rich: bool = False,
    ) -> None:
        self._state_routes.setdefault(key, []).append(entry)
        self._did_state_keys.setdefault(did, set()).add(key)
        if rich:
            self._rich_keys.add(key)
    def _add_cmd_route(self, did: str, topic: str, spec: EntitySpec | _RichEntity, role: str) -> None:
        self._cmd_routes[topic] = _Route(did, spec, role)
        self._did_cmd_topics.setdefault(did, []).append(topic)
    def _index(self, did: str, specs: list[EntitySpec | _RichEntity]) -> None:
        self._clear_routes(did)
        for s in specs:
            base = self._t(did, s.object_id)
            if isinstance(s, _RichEntity):
                for role, (siid, piid) in s.props.items():
                    self._add_state_route(did, PropKey(did, siid, piid), (s, role, base), rich=True)
                self._index_rich(did, base, s)
                continue
            roles = (
                ("main", s.state_key(did), f"{base}/state"),
                ("brightness", s.bright_key(did), f"{base}/brightness"),
                ("color_temp", s.ct_key(did), f"{base}/color_temp"),
            )
            for role, key, topic in roles:
                if key is not None:
                    self._add_state_route(did, key, (s, role, topic))
            if s.component == "button":
                self._add_cmd_route(did, f"{base}/press", s, "press")
            elif s.component in ("switch", "light", "number", "select"):
                self._add_cmd_route(did, f"{base}/set", s, "main")
                if s.component == "light":
                    if s.bright_key(did):
                        self._add_cmd_route(did, f"{base}/brightness/set", s, "brightness")
                    if s.ct_key(did):
                        self._add_cmd_route(did, f"{base}/color_temp/set", s, "color_temp")
    def _index_rich(self, did: str, base: str, s: _RichEntity) -> None:
        c = s.component
        if c == "climate":
            self._add_cmd_route(did, f"{base}/mode/set", s, "mode")
            if "on" in s.props:
                self._add_cmd_route(did, f"{base}/power/set", s, "power")
            if "target_temperature" in s.props:
                self._add_cmd_route(did, f"{base}/temperature/set", s, "temperature")
            if "fan_level" in s.props and s.fan_options:
                self._add_cmd_route(did, f"{base}/fan_mode/set", s, "fan_mode")
            if "swing" in s.props:
                self._add_cmd_route(did, f"{base}/swing_mode/set", s, "swing_mode")
        elif c == "fan":
            self._add_cmd_route(did, f"{base}/set", s, "power")
            if "speed" in s.props or ("fan_level" in s.props and s.fan_levels):
                self._add_cmd_route(did, f"{base}/percentage/set", s, "percentage")
            if "swing" in s.props:
                self._add_cmd_route(did, f"{base}/oscillation/set", s, "oscillation")
            if s.preset_role and s.preset_options:
                self._add_cmd_route(did, f"{base}/preset_mode/set", s, "preset_mode")
        elif c == "cover":
            self._add_cmd_route(did, f"{base}/set", s, "cover")
            if "target_position" in s.props:
                self._add_cmd_route(did, f"{base}/position/set", s, "position")
        elif c == "vacuum":
            self._add_cmd_route(did, f"{base}/set", s, "vacuum")
            if "fan_level" in s.props and s.fan_options:
                self._add_cmd_route(did, f"{base}/fan_speed/set", s, "fan_speed")
    async def _remove_device(self, did: str) -> None:
        for spec in self._specs.get(did, []):
            topic = self._disc_topic(did, spec)
            await self.mqtt.publish(topic, b"", retain=True)
            self._disc.pop(topic, None)
        if did in self._tdid:
            await self.mqtt.publish(self._t(did, "availability"), b"", retain=True)
        for k in self._did_state_keys.get(did, ()):
            self._prop_cache.pop(k, None)
        self._clear_routes(did)
        prefix = f"{self._base}/{self._tdid[did]}/" if did in self._tdid else None
        if prefix:
            for t in [t for t in self._last if t.startswith(prefix)]:
                del self._last[t]
            for t in [t for t in self._pending if t.startswith(prefix)]:
                del self._pending[t]
        worker = self._cmd_workers.pop(did, None)
        if worker is not None:
            if not worker.done():
                worker.cancel()
            elif not worker.cancelled():
                worker.exception()
        self._cmd_queues.pop(did, None)
        self._drop_warn_at.pop(did, None)
        self._devices.pop(did, None)
        self._specs.pop(did, None)
        self._synced_sig.pop(did, None)
        self._avail_src.pop(did, None)
        removed_tdid = self._tdid.pop(did, None)
        if removed_tdid is not None:
            self._tdid_reverse.discard(removed_tdid)
    # ---- discovery --------------------------------------------------------
    def _disc_topic(self, did: str, spec: EntitySpec | _RichEntity) -> str:
        return f"{self._prefix}/{spec.component}/{self.cfg.node_id}_{self._tdid[did]}/{spec.object_id}/config"
    def _discovery_device_meta(self, dev: DeviceInfo) -> dict[str, Any]:
        did = dev.did
        ov = self.cfg.devices.get(did)
        dev_name = (ov.name if ov and ov.name else dev.name) or dev.model or did
        device: dict[str, Any] = {
            "identifiers": [f"unihome_{did}"],
            "name": dev_name,
            "model": dev.model,
            "manufacturer": "Xiaomi",
        }
        if ov and ov.room:
            device["suggested_area"] = ov.room
        if dev.parent_did and dev.parent_did in self._tdid:
            device["via_device"] = f"unihome_{dev.parent_did}"
        return device
    def _build_discovery_payload(
        self,
        spec: EntitySpec | _RichEntity,
        *,
        tdid: str,
        dev_base: str,
        device: dict[str, Any],
        availability: list[dict[str, str]],
        origin: dict[str, str],
    ) -> dict[str, Any]:
        ent_base = f"{dev_base}/{spec.object_id}"
        pl: dict[str, Any] = {
            "name": spec.name or spec.object_id.replace("_", " ").title(),
            "unique_id": f"{self.cfg.node_id}_{tdid}_{spec.object_id}",
            "default_entity_id": f"{spec.component}.{tdid}_{spec.object_id}",
            "device": device,
            "origin": origin,
            "availability": availability,
            "availability_mode": "all",
        }
        if spec.device_class:
            pl["device_class"] = spec.device_class
        if spec.icon:
            pl["icon"] = spec.icon
        if spec.entity_category:
            pl["entity_category"] = spec.entity_category
        if isinstance(spec, _RichEntity):
            if spec.disabled:
                pl["enabled_by_default"] = False
            self._populate_rich_discovery(pl, spec, ent_base)
            return pl
        c = spec.component
        if c == "button":
            pl["command_topic"] = f"{ent_base}/press"
            pl["payload_press"] = "PRESS"
            return pl
        pl["state_topic"] = f"{ent_base}/state"
        if c in ("sensor", "number") and spec.unit:
            pl["unit_of_measurement"] = spec.unit
        if c == "sensor" and spec.state_class:
            pl["state_class"] = spec.state_class
        if c in ("switch", "binary_sensor", "light"):
            pl["payload_on"] = "ON"
            pl["payload_off"] = "OFF"
            if c == "switch":
                pl["state_on"] = "ON"
                pl["state_off"] = "OFF"
        if c in ("switch", "light", "number", "select"):
            pl["command_topic"] = f"{ent_base}/set"
        if c == "number":
            pl["mode"] = "auto"
            if spec.min is not None:
                pl["min"] = spec.min
            if spec.max is not None:
                pl["max"] = spec.max
            if spec.step is not None:
                pl["step"] = spec.step
        elif c == "select":
            pl["options"] = list(spec.options.values())
        elif c == "light":
            if spec.bright_siid is not None and spec.bright_piid is not None:
                pl["brightness_state_topic"] = f"{ent_base}/brightness"
                pl["brightness_command_topic"] = f"{ent_base}/brightness/set"
                pl["brightness_scale"] = spec.bright_max
            if spec.ct_siid is not None and spec.ct_piid is not None:
                pl["color_temp_state_topic"] = f"{ent_base}/color_temp"
                pl["color_temp_command_topic"] = f"{ent_base}/color_temp/set"
                pl["color_temp_kelvin"] = True
                pl["min_kelvin"] = spec.ct_min
                pl["max_kelvin"] = spec.ct_max
        return pl
    def discovery_payload(self, dev: DeviceInfo, spec: EntitySpec | _RichEntity) -> dict[str, Any]:
        tdid = self._tdid[dev.did]
        dev_base = f"{self._base}/{tdid}"
        return self._build_discovery_payload(
            spec,
            tdid=tdid,
            dev_base=dev_base,
            device=self._discovery_device_meta(dev),
            availability=[{"topic": self.status_topic}, {"topic": f"{dev_base}/availability"}],
            origin={"name": "UniHome"},
        )
    def _populate_rich_discovery(
        self, pl: dict[str, Any], spec: _RichEntity, ent_base: str
    ) -> None:
        c = spec.component
        if c == "climate":
            pl["modes"] = list(spec.hvac_modes)
            pl["mode_state_topic"] = f"{ent_base}/mode"
            pl["mode_command_topic"] = f"{ent_base}/mode/set"
            if "on" in spec.props:
                pl["power_command_topic"] = f"{ent_base}/power/set"
                pl["payload_on"] = "ON"
                pl["payload_off"] = "OFF"
            if "target_temperature" in spec.props:
                pl["temperature_state_topic"] = f"{ent_base}/temperature"
                pl["temperature_command_topic"] = f"{ent_base}/temperature/set"
                if spec.temp_range is not None:
                    lo, hi, step = spec.temp_range
                    pl["min_temp"] = _num_json(lo)
                    pl["max_temp"] = _num_json(hi)
                    if step is not None:
                        pl["temp_step"] = _num_json(step)
                if spec.unit:
                    pl["temperature_unit"] = "F" if spec.unit in ("°F", "F", "fahrenheit") else "C"
            if "current_temperature" in spec.props:
                pl["current_temperature_topic"] = f"{ent_base}/current_temperature"
            if "current_humidity" in spec.props:
                pl["current_humidity_topic"] = f"{ent_base}/current_humidity"
            if "fan_level" in spec.props and spec.fan_options:
                pl["fan_mode_state_topic"] = f"{ent_base}/fan_mode"
                pl["fan_mode_command_topic"] = f"{ent_base}/fan_mode/set"
                pl["fan_modes"] = list(spec.fan_options.values())
            if "swing" in spec.props:
                pl["swing_mode_state_topic"] = f"{ent_base}/swing_mode"
                pl["swing_mode_command_topic"] = f"{ent_base}/swing_mode/set"
                pl["swing_modes"] = list(spec.swing_options.values()) if spec.swing_options else ["on", "off"]
        elif c == "fan":
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["payload_on"] = "ON"
            pl["payload_off"] = "OFF"
            pl["state_on"] = "ON"
            pl["state_off"] = "OFF"
            if "speed" in spec.props or ("fan_level" in spec.props and spec.fan_levels):
                pl["percentage_state_topic"] = f"{ent_base}/percentage"
                pl["percentage_command_topic"] = f"{ent_base}/percentage/set"
            if "swing" in spec.props:
                pl["oscillation_state_topic"] = f"{ent_base}/oscillation"
                pl["oscillation_command_topic"] = f"{ent_base}/oscillation/set"
                pl["payload_oscillation_on"] = "ON"
                pl["payload_oscillation_off"] = "OFF"
            if spec.preset_role and spec.preset_options:
                pl["preset_mode_state_topic"] = f"{ent_base}/preset_mode"
                pl["preset_mode_command_topic"] = f"{ent_base}/preset_mode/set"
                pl["preset_modes"] = list(spec.preset_options.values())
        elif c == "cover":
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["payload_open"] = "OPEN"
            pl["payload_close"] = "CLOSE"
            pl["state_open"] = "open"
            pl["state_opening"] = "opening"
            pl["state_closed"] = "closed"
            pl["state_closing"] = "closing"
            pl["state_stopped"] = "stopped"
            if "stop" in spec.motor_values:
                pl["payload_stop"] = "STOP"
            if "position" in spec.props or "target_position" in spec.props:
                pl["position_topic"] = f"{ent_base}/position"
                pl["position_open"] = 100
                pl["position_closed"] = 0
            if "target_position" in spec.props:
                pl["set_position_topic"] = f"{ent_base}/position/set"
        elif c == "vacuum":
            features: list[str] = []
            for cmd in _VACUUM_COMMANDS:
                if cmd in spec.actions:
                    features.append(_VACUUM_FEATURE_FOR_CMD[cmd])
                    pl[f"payload_{cmd}"] = cmd
            if "status" in spec.props:
                features.append("status")
            if "battery" in spec.props:
                features.append("battery")
            if "fan_level" in spec.props and spec.fan_options:
                features.append("fan_speed")
                pl["fan_speed_list"] = list(spec.fan_options.values())
                pl["set_fan_speed_topic"] = f"{ent_base}/fan_speed/set"
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["supported_features"] = features
    async def _publish_device(self, did: str, dev: DeviceInfo, specs: list[EntitySpec | _RichEntity]) -> None:
        tdid = self._tdid[did]
        dev_base = f"{self._base}/{tdid}"
        node_tdid = f"{self.cfg.node_id}_{tdid}"
        device = self._discovery_device_meta(dev)
        availability = [{"topic": self.status_topic}, {"topic": f"{dev_base}/availability"}]
        origin = {"name": "UniHome"}
        items: list[tuple[str, bytes]] = []
        digests: list[tuple[str, bytes]] = []
        for spec in specs:
            topic = f"{self._prefix}/{spec.component}/{node_tdid}/{spec.object_id}/config"
            pl = self._build_discovery_payload(
                spec,
                tdid=tdid,
                dev_base=dev_base,
                device=device,
                availability=availability,
                origin=origin,
            )
            body = dumps_bytes(pl, sort_keys=True)
            digest = hashlib.sha256(body).digest()[:16]
            if self._disc.get(topic) != digest:
                items.append((topic, body))
                digests.append((topic, digest))
        if items:
            if len(items) > 1 and getattr(self.mqtt, "publish_many", None) is not None:
                if await self.mqtt.publish_many(items, retain=True):
                    self._disc.update(digests)
            else:
                for (topic, body), (_t, digest) in zip(items, digests, strict=True):
                    if await self.mqtt.publish(topic, body, retain=True):
                        self._disc[topic] = digest
        await self._publish_avail(did)
    # ---- availability -----------------------------------------------------
    def _is_online(self, did: str) -> bool:
        src = self._avail_src.get(did)
        if src:
            return any(src.values())
        dev = self._devices.get(did)
        return dev is None or dev.online is not False
    async def _publish_avail(self, did: str) -> None:
        await self._pub_state(self._t(did, "availability"), "online" if self._is_online(did) else "offline")
    def _on_avail(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        if did not in self._tdid:
            return
        self._avail_src.setdefault(did, {})[source] = bool(online)
        self._queue_state(self._t(did, "availability"), "online" if self._is_online(did) else "offline")
    # ---- state ------------------------------------------------------------
    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)

        def _done(task: asyncio.Task) -> None:
            self._bg.discard(task)
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    _LOG.warning("bridge background task failed: %s", exc)

        t.add_done_callback(_done)
    async def _pub_state(self, topic: str, payload: str) -> None:
        # Record the payload before awaiting, so a later push compares against
        # what is about to be retained, not against an older value. Roll back
        # on failure unless a newer payload took over meanwhile.
        # this payload is newer than a queued push for the same topic
        self._pending.pop(topic, None)
        prev = self._last.get(topic)
        if prev == payload:
            return
        self._last[topic] = payload
        ok = False
        try:
            async with self._state_lock:
                ok = bool(await self.mqtt.publish(topic, payload, retain=True))
        finally:
            if not ok and self._last.get(topic) == payload:
                if prev is None:
                    self._last.pop(topic, None)
                else:
                    self._last[topic] = prev
        if ok:
            self.metrics.inc("unihome_state_publishes_total")

    def _on_prop(self, pv: Any) -> None:
        """Bus handler: only encodes and queues, O(routes) work, no task per prop."""
        if (type(pv) is not PropValue and not isinstance(pv, PropValue)) or pv.code != 0:
            return
        key = pv.key
        routes = self._state_routes.get(key)
        if not routes:
            return
        if key in self._rich_keys:
            self._prop_cache[key] = pv.value
        try:
            for spec, role, topic in routes:
                if type(spec) is _RichEntity:
                    for rich_topic, payload in self._rich_updates(key.did, spec, role, base=topic):
                        self._queue_state(rich_topic, payload)
                    continue
                if role == "main":
                    self._queue_state(topic, encode_state(spec, pv.value))
                else:
                    self._queue_state(topic, encode_plain(pv.value))
        except Exception:
            _LOG.exception("encoding state for %s failed", key.did)
    def _prop_val(self, did: str, spec: _RichEntity, role: str) -> Any:
        ref = spec.props.get(role)
        return None if ref is None else self._prop_cache.get(PropKey(did, ref[0], ref[1]))
    def _climate_hvac_state(self, did: str, spec: _RichEntity) -> str | None:
        on_val = self._prop_val(did, spec, "on")
        if "on" in spec.props and _is_false_value(on_val, spec.off_value):
            return "off"
        mode_val = self._prop_val(did, spec, "mode")
        if mode_val is not None:
            if mode_val in spec.mode_rev:
                return spec.mode_rev[mode_val]
            k = _opt_key(mode_val)
            if k in spec.mode_rev:
                return spec.mode_rev[k]
        if "mode" not in spec.props and "on" in spec.props and _is_truthy_value(
            on_val, spec.on_value, spec.off_value
        ):
            return spec.default_hvac_mode
        return None
    def _fan_pct_state(self, did: str, spec: _RichEntity) -> str | None:
        if "on" in spec.props:
            on_val = self._prop_val(did, spec, "on")
            if on_val is not None and _is_false_value(on_val, spec.off_value):
                return "0"
        if "speed" in spec.props and spec.speed_range is not None:
            fsp = _finite_float(self._prop_val(did, spec, "speed"))
            if fsp is None:
                return None
            lo, hi, _step = spec.speed_range
            if fsp <= 0 and lo <= 0:
                return "0"
            if lo > 0:
                denom = hi - lo + 1
                pct = 100 if denom <= 0 else max(1, min(100, round(100 * (fsp - lo + 1) / denom)))
            else:
                pct = max(0, min(100, round(_scale(fsp, (lo, hi), (0.0, 100.0)))))
            return str(pct)
        if spec.fan_levels:
            lv = self._prop_val(did, spec, "fan_level")
            if lv is None:
                return None
            for idx, (dev_val, _label) in enumerate(spec.fan_levels):
                if dev_val == lv or _opt_key(dev_val) == _opt_key(lv):
                    return str(round(100 * (idx + 1) / len(spec.fan_levels)))
        return None
    def _cover_position(self, did: str, spec: _RichEntity) -> int | None:
        pos_f = _finite_float(self._prop_val(did, spec, "position"))
        if pos_f is not None:
            pct = round(_scale(pos_f, spec.pos_range, (0.0, 100.0)))
        else:
            tgt_f = _finite_float(self._prop_val(did, spec, "target_position"))
            if tgt_f is None:
                return None
            pct = round(_scale(tgt_f, spec.target_pos_range, (0.0, 100.0)))
        pct = max(0, min(100, pct))
        return (100 - pct) if spec.position_reverse else pct
    def _cover_state(self, did: str, spec: _RichEntity, pos: int | None) -> str | None:
        st_val = self._prop_val(did, spec, "status")
        if st_val is not None:
            desc = (_lookup_option(spec.status_options, st_val) or (st_val if isinstance(st_val, str) else "")).lower()
            rev = spec.position_reverse
            if any(w in desc for w in ("closing", "lowering", "going down")):
                return "opening" if rev else "closing"
            if any(w in desc for w in ("opening", "rising", "going up")):
                return "closing" if rev else "opening"
            if any(w in desc for w in ("closed", "lower limit", "lowest", "floor")):
                return "open" if rev else "closed"
            if "opened" in desc or desc == "open" or any(w in desc for w in ("upper limit", "highest", "ceiling")):
                return "closed" if rev else "open"
            if any(w in desc for w in ("stop", "pause", "idle")):
                if pos is not None:
                    return "closed" if pos <= 0 else "open"
                return "stopped"
        if pos is not None:
            return "closed" if pos <= 0 else "open"
        return None
    def _vacuum_state_json(self, did: str, spec: _RichEntity) -> str | None:
        # Insert keys in sorted order so dumps_compact matches sort_keys=True directly.
        payload: dict[str, Any] = {}
        if "battery" in spec.props:
            bat = self._prop_val(did, spec, "battery")
            if bat is not None:
                payload["battery_level"] = bat
        if "fan_level" in spec.props and spec.fan_options:
            fl_val = self._prop_val(did, spec, "fan_level")
            if fl_val is not None:
                label = _lookup_option(spec.fan_options, fl_val)
                if label is not None:
                    payload["fan_speed"] = label
        st_val = self._prop_val(did, spec, "status")
        if st_val is not None:
            desc = _lookup_option(spec.status_options, st_val)
            if desc is None and isinstance(st_val, str):
                desc = st_val
            if desc:
                low = desc.strip().lower()
                st = low if low in _VACUUM_STATES else vacuum_state_from_text(desc)
                if st:
                    payload["state"] = st
        return dumps_compact(payload) if payload else None
    def _rich_updates(
        self, did: str, spec: _RichEntity, role: str, *, base: str | None = None
    ) -> list[tuple[str, str]]:
        if base is None:
            base = self._t(did, spec.object_id)
        c = spec.component
        out: list[tuple[str, str]] = []
        if c == "climate":
            if role in ("on", "mode"):
                st = self._climate_hvac_state(did, spec)
                if st is not None:
                    out.append((f"{base}/mode", st))
            elif role == "target_temperature":
                v = self._prop_val(did, spec, "target_temperature")
                if v is not None:
                    out.append((f"{base}/temperature", encode_plain(v)))
            elif role == "current_temperature":
                v = self._prop_val(did, spec, "current_temperature")
                if v is not None:
                    out.append((f"{base}/current_temperature", encode_plain(v)))
            elif role == "current_humidity":
                v = self._prop_val(did, spec, "current_humidity")
                if v is not None:
                    out.append((f"{base}/current_humidity", encode_plain(v)))
            elif role == "fan_level":
                v = self._prop_val(did, spec, "fan_level")
                label = _lookup_option(spec.fan_options, v)
                if label is not None:
                    out.append((f"{base}/fan_mode", label))
            elif role == "swing":
                v = self._prop_val(did, spec, "swing")
                if v is not None:
                    label = _lookup_option(spec.swing_options, v) if spec.swing_options else ("on" if bool(v) and v != 0 else "off")
                    if label is not None:
                        out.append((f"{base}/swing_mode", label))
        elif c == "fan":
            if role == "on":
                v = self._prop_val(did, spec, "on")
                if v is not None:
                    out.append((f"{base}/state", "ON" if _is_truthy_value(v, spec.on_value, spec.off_value) else "OFF"))
                if "speed" in spec.props or ("fan_level" in spec.props and spec.fan_levels):
                    pct = self._fan_pct_state(did, spec)
                    if pct is not None:
                        out.append((f"{base}/percentage", pct))
            elif role == "speed":
                pct = self._fan_pct_state(did, spec)
                if pct is not None:
                    out.append((f"{base}/percentage", pct))
            elif role == "fan_level":
                if "speed" not in spec.props and spec.fan_levels:
                    pct = self._fan_pct_state(did, spec)
                    if pct is not None:
                        out.append((f"{base}/percentage", pct))
                if spec.preset_role == "fan_level":
                    v = self._prop_val(did, spec, "fan_level")
                    label = _lookup_option(spec.preset_options, v)
                    if label is not None:
                        out.append((f"{base}/preset_mode", label))
            elif role == "mode" and spec.preset_role == "mode":
                v = self._prop_val(did, spec, "mode")
                label = _lookup_option(spec.preset_options, v)
                if label is not None:
                    out.append((f"{base}/preset_mode", label))
            elif role == "swing":
                v = self._prop_val(did, spec, "swing")
                if v is not None:
                    out.append((f"{base}/oscillation", "ON" if bool(v) and v != 0 else "OFF"))
        elif c == "cover":
            pos = self._cover_position(did, spec)
            if pos is not None and (
                role == "position"
                or (role == "target_position" and ("position" not in spec.props or self._prop_val(did, spec, "position") is None))
            ):
                out.append((f"{base}/position", str(pos)))
            st = self._cover_state(did, spec, pos)
            if st is not None:
                out.append((f"{base}/state", st))
        elif c == "vacuum":
            js = self._vacuum_state_json(did, spec)
            if js is not None:
                out.append((f"{base}/state", js))
        return out
    def _queue_state(self, topic: str, payload: str) -> None:
        if self._last.get(topic) == payload:
            self._pending.pop(topic, None)
            return
        self._pending[topic] = payload
        if getattr(self.mqtt, "connected", True) and (self._flusher is None or self._flusher.done()):
            self._flusher = asyncio.get_running_loop().create_task(self._flush_states())
    async def _flush_states(self) -> None:
        while self._pending:
            items = list(itertools.islice(self._pending.items(), self.FLUSH_CHUNK))
            prev: list[str | None] = []
            for topic, payload in items:
                del self._pending[topic]
                prev.append(self._last.get(topic))
                self._last[topic] = payload   # what is about to be retained (see _pub_state)
            ok = False
            try:
                async with self._state_lock:
                    ok = await self._publish_batch(items)
            finally:
                if not ok:
                    for (topic, payload), old in zip(items, prev, strict=True):
                        if self._last.get(topic) == payload:
                            if old is None:
                                self._last.pop(topic, None)
                            else:
                                self._last[topic] = old
                            self._pending.setdefault(topic, payload)
            if not ok:
                # Disconnected: restore unsent topics into _pending unless a newer
                # value arrives while in flight; they flush on the next run or reconnect.
                return
            self.metrics.inc("unihome_state_publishes_total", by=len(items))
            await asyncio.sleep(0)
    async def _publish_batch(self, items: list[tuple[str, str]]) -> bool:
        many = getattr(self.mqtt, "publish_many", None)
        if many is not None:
            return bool(await many(items, retain=True))
        ok = True
        for topic, payload in items:
            ok = bool(await self.mqtt.publish(topic, payload, retain=True)) and ok
        return ok
    async def _refresh(self, dids: list[str]) -> None:
        async def one(did: str) -> None:
            keys = list(dict.fromkeys(
                k for s in self._specs.get(did, ()) for k in s.watched_keys(did)
            ))
            async with self._sem:
                for i in range(0, len(keys), BATCH):
                    try:
                        res = await asyncio.wait_for(self.hub.get_props(keys[i:i + BATCH]), 15)
                    except Exception as exc:
                        _LOG.info("initial refresh of %s failed: %s", did, type(exc).__name__)
                        return
                    for pv in res:
                        self._on_prop(pv)

        await asyncio.gather(*(one(d) for d in dids), return_exceptions=True)
    # ---- commands ---------------------------------------------------------
    def _on_ha_status(self, msg: Message) -> None:
        p = msg.payload
        if p == b"online" or p.strip().lower() == b"online":
            if not self._started or (self._ha_status_task is not None and not self._ha_status_task.done()):
                return
            _LOG.info("Home Assistant came online; republishing discovery")

            async def _republish() -> None:
                try:
                    await asyncio.sleep(0.2)
                    if not self._started:
                        return
                    self._reset_on_next_sync = True
                    await self.sync(force_refresh=True)
                finally:
                    self._ha_status_task = None

            self._ha_status_task = asyncio.get_running_loop().create_task(_republish())
    def _on_command(self, msg: Message) -> None:
        """Queue a command for its device. Synchronous on purpose: the MQTT
        client calls handlers in arrival order, so enqueueing here keeps the
        order of commands per device (ON then OFF never lands as OFF, ON)."""
        if not self._started or msg.retain:  # a retained command would re-fire on every reconnect
            return
        route = self._cmd_routes.get(msg.topic)
        if route is None or len(msg.payload) > MAX_COMMAND_BYTES:
            return
        q = self._cmd_queues.get(route.did)
        if q is None:
            q = self._cmd_queues[route.did] = asyncio.Queue()
        if q.qsize() >= self._MAX_QUEUED:
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
            self.metrics.inc("unihome_commands_total", {"result": "dropped"})
            now = time.monotonic()
            if now - self._drop_warn_at.get(route.did, -1e9) >= 30.0:
                if len(self._drop_warn_at) >= 1024:
                    self._drop_warn_at.clear()
                self._drop_warn_at[route.did] = now
                _LOG.warning(
                    "device %s command queue full (%d); dropped oldest command",
                    route.did,
                    self._MAX_QUEUED,
                )
        q.put_nowait((msg.topic, route, msg.text))
        w = self._cmd_workers.get(route.did)
        if w is None or w.done():
            w = asyncio.get_running_loop().create_task(self._cmd_worker(route.did, q))
            self._cmd_workers[route.did] = w
    async def _cmd_worker(self, did: str, q: asyncio.Queue) -> None:
        cur = asyncio.current_task()
        try:
            while not q.empty():
                topic, route, text = q.get_nowait()
                await self._run_command(topic, route, text)
        finally:
            if self._cmd_workers.get(did) is cur:
                del self._cmd_workers[did]
            if q.empty() and self._cmd_queues.get(did) is q:
                del self._cmd_queues[did]
    async def _run_command(self, topic: str, route: _Route, text: str) -> None:
        t0 = time.monotonic()
        result = "ok"
        try:
            await self._execute(route, text)
        except asyncio.CancelledError:
            raise
        except EntityError as exc:
            result = "invalid"
            _LOG.warning("rejected command on %s: %s", topic, exc)
        except Exception as exc:
            result = "error"
            _LOG.warning("command on %s failed: %s", topic, exc or type(exc).__name__)
        self.metrics.inc("unihome_commands_total", {"result": result})
        self.metrics.observe("unihome_command_seconds", time.monotonic() - t0)
    async def _write_props(self, pairs: list[tuple[PropKey, Any]]) -> bool:
        res = await self.hub.set_props([PropValue(k, v) for k, v in pairs])
        if not res:
            raise RuntimeError("no result from hub")
        for r in res:
            if not is_write_ok(r.code):
                raise RuntimeError(f"set failed, MIoT code {r.code}")
        if any(r.code != 0 for r in res):
            return False  # code == 1 (WRITE_ACCEPTED): let device push confirm
        for k, v in pairs:
            if k in self._rich_keys:
                self._prop_cache[k] = v
        return True
    async def _execute(self, route: _Route, text: str) -> None:
        spec, did = route.spec, route.did
        if isinstance(spec, _RichEntity):
            await self._execute_rich(did, spec, route.role, text)
            return
        if route.role == "press":
            call = spec.action_call(did)
            assert call is not None
            await self.hub.call_action(call)
            return
        if route.role == "brightness":
            key = spec.bright_key(did)
            value: Any = decode_int(text, 0, spec.bright_max)
        elif route.role == "color_temp":
            key = spec.ct_key(did)
            value = decode_int(text, 1000, 20000)
        else:
            key = spec.command_key(did)
            value = decode_command(spec, text)
        assert key is not None
        if not await self._write_props([(key, value)]):
            return
        # Echo immediately; a later push from the device overwrites it.
        base = self._t(did, spec.object_id)
        if route.role == "main":
            await self._pub_state(f"{base}/state", encode_state(spec, value))
        else:
            await self._pub_state(f"{base}/{route.role}", encode_plain(value))
    async def _execute_rich(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        c = spec.component
        if c == "climate":
            await self._exec_climate(did, spec, role, text)
        elif c == "fan":
            await self._exec_fan(did, spec, role, text)
        elif c == "cover":
            await self._exec_cover(did, spec, role, text)
        elif c == "vacuum":
            await self._exec_vacuum(did, spec, role, text)
    async def _echo_rich(self, did: str, spec: _RichEntity, roles: Iterable[str]) -> None:
        base = self._t(did, spec.object_id)
        seen: set[str] = set()
        for r in roles:
            for topic, payload in self._rich_updates(did, spec, r, base=base):
                if topic not in seen:
                    seen.add(topic)
                    await self._pub_state(topic, payload)
    async def _exec_climate(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        writes: list[tuple[PropKey, Any]] = []
        echo_roles: list[str] = []
        if role == "mode":
            mode = text.strip().lower()
            if mode == "off":
                on_key = spec.prop_key(did, "on")
                if on_key is not None:
                    writes.append((on_key, spec.off_value))
                elif "off" in spec.mode_map:
                    mkey = spec.prop_key(did, "mode")
                    assert mkey is not None
                    writes.append((mkey, spec.mode_map["off"]))
                else:
                    raise EntityError("climate does not support off")
            elif mode in spec.mode_map:
                on_key = spec.prop_key(did, "on")
                if on_key is not None:
                    writes.append((on_key, spec.on_value))
                mkey = spec.prop_key(did, "mode")
                if mkey is not None:
                    writes.append((mkey, spec.mode_map[mode]))
            elif "mode" not in spec.props and "on" in spec.props and mode == spec.default_hvac_mode:
                on_key = spec.prop_key(did, "on")
                assert on_key is not None
                writes.append((on_key, spec.on_value))
            else:
                raise EntityError(f"unknown hvac mode {text.strip()!r}")
            echo_roles.append("mode")
        elif role == "power":
            on = _parse_bool_payload(text)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.on_value if on else spec.off_value))
            echo_roles.append("on")
        elif role == "temperature":
            raw_text = text.strip()
            try:
                num = float(raw_text)
            except ValueError:
                raise EntityError(f"bad temperature {raw_text!r}") from None
            if not math.isfinite(num):
                raise EntityError("temperature is not finite")
            if spec.temp_range is not None:
                lo, hi, _step = spec.temp_range
                if num < lo or num > hi:
                    raise EntityError(f"temperature {raw_text} outside {lo}..{hi}")
            val: Any = round(num) if spec.temp_is_int else (int(num) if num.is_integer() else num)
            tkey = spec.prop_key(did, "target_temperature")
            assert tkey is not None
            writes.append((tkey, val))
            echo_roles.append("target_temperature")
        elif role == "fan_mode":
            val = _match_option_value(spec.fan_options, text)
            fkey = spec.prop_key(did, "fan_level")
            assert fkey is not None
            writes.append((fkey, val))
            echo_roles.append("fan_level")
        elif role == "swing_mode":
            val = _match_option_value(spec.swing_options, text) if spec.swing_options else _parse_bool_payload(text)
            skey = spec.prop_key(did, "swing")
            assert skey is not None
            writes.append((skey, val))
            echo_roles.append("swing")
        if writes and await self._write_props(writes):
            await self._echo_rich(did, spec, echo_roles)
    async def _exec_fan(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        writes: list[tuple[PropKey, Any]] = []
        echo_roles: list[str] = []
        if role == "power":
            on = _parse_bool_payload(text)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.on_value if on else spec.off_value))
            echo_roles.append("on")
        elif role == "percentage":
            pct = decode_int(text, 0, 100)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.off_value if pct == 0 else spec.on_value))
            echo_roles.append("on")
            if pct > 0:
                if "speed" in spec.props and spec.speed_range is not None:
                    lo, hi, step = spec.speed_range
                    if not math.isfinite(step) or step <= 0:
                        raise EntityError("invalid speed_range step")
                    steps = max(1.0, (hi - lo) / step + 1.0)
                    raw = min(hi, max(lo, lo + (math.ceil(pct / 100.0 * steps) - 1) * step))
                    raw_val: Any = round(raw) if float(step).is_integer() and float(lo).is_integer() else round(raw, 2)
                    skey = spec.prop_key(did, "speed")
                    assert skey is not None
                    writes.append((skey, raw_val))
                    echo_roles.append("speed")
                elif spec.fan_levels:
                    idx = max(0, min(len(spec.fan_levels) - 1, math.ceil(pct / 100.0 * len(spec.fan_levels)) - 1))
                    flkey = spec.prop_key(did, "fan_level")
                    assert flkey is not None
                    writes.append((flkey, spec.fan_levels[idx][0]))
                    echo_roles.append("fan_level")
        elif role == "oscillation":
            on = _parse_bool_payload(text, extra_on=("oscillate_on",), extra_off=("oscillate_off",))
            skey = spec.prop_key(did, "swing")
            assert skey is not None
            writes.append((skey, on))
            echo_roles.append("swing")
        elif role == "preset_mode":
            assert spec.preset_role is not None
            val = _match_option_value(spec.preset_options, text)
            pkey = spec.prop_key(did, spec.preset_role)
            assert pkey is not None
            writes.append((pkey, val))
            echo_roles.append(spec.preset_role)
        if writes and await self._write_props(writes):
            await self._echo_rich(did, spec, echo_roles)
    async def _exec_cover(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        if role == "cover":
            cmd = text.strip().upper()
            if cmd not in ("OPEN", "CLOSE", "STOP"):
                raise EntityError(f"unknown cover command {text.strip()!r}")
            eff = {"OPEN": "close", "CLOSE": "open"}.get(cmd, "stop") if spec.motor_reverse else cmd.lower()
            if eff in spec.motor_values and "motor" in spec.props:
                mkey = spec.prop_key(did, "motor")
                assert mkey is not None
                if (
                    await self._write_props([(mkey, spec.motor_values[eff])])
                    and not any(k in spec.props for k in ("status", "position", "target_position"))
                ):
                    state = {"OPEN": "open", "CLOSE": "closed", "STOP": "stopped"}[cmd]
                    await self._pub_state(self._t(did, spec.object_id, "state"), state)
                return
            if cmd in ("OPEN", "CLOSE") and "target_position" in spec.props:
                pct = 100 if cmd == "OPEN" else 0
            else:
                raise EntityError(f"cover does not support {cmd}")
        else:
            pct = decode_int(text, 0, 100)
        eff_pct = (100 - pct) if spec.position_reverse else pct
        raw = round(_scale(float(eff_pct), (0.0, 100.0), spec.target_pos_range))
        tkey = spec.prop_key(did, "target_position")
        assert tkey is not None
        if await self._write_props([(tkey, raw)]):
            await self._echo_rich(did, spec, ("target_position",))
    async def _exec_vacuum(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        if role == "vacuum":
            cmd = text.strip().lower()
            if cmd not in _VACUUM_COMMANDS:
                raise EntityError(f"unknown vacuum command {text.strip()!r}")
            call = spec.action_call(did, cmd)
            if call is None:
                raise EntityError(f"vacuum does not support {cmd}")
            await self.hub.call_action(call)
            return
        if role == "fan_speed":
            val = _match_option_value(spec.fan_options, text)
            fkey = spec.prop_key(did, "fan_level")
            assert fkey is not None
            if await self._write_props([(fkey, val)]):
                await self._echo_rich(did, spec, ("fan_level",))
