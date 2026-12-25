# ruff: noqa: E402, F401, F811, F821, F822
"""Map a MIoT device spec to platform-neutral entity descriptions.

Each service that matches a known device class becomes one *primary* entity
(light, climate, cover, ...) that claims the properties/actions it uses. What is
left over becomes generic entities: sensor / binary_sensor for read-only
properties, switch / number / select for writable ones, button for actions
without input and event for events.

Front ends (HA integration, daemon MQTT discovery) turn these descriptions into
their own objects; nothing here depends on them.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import enum
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.scale_s400 import S400_SENSOR_DEFS, S400_VIRTUAL_SIID, is_s400_model

try:
    _nc_ent = get_native_core()
    _NATIVE_NORMALIZE_HA_UNIT = getattr(_nc_ent, "normalize_ha_unit_py", None)
    _NATIVE_STEP_PRECISION = getattr(_nc_ent, "step_precision_py", None)
except NativeKernelUnavailableError:
    _NATIVE_NORMALIZE_HA_UNIT = None
    _NATIVE_STEP_PRECISION = None
from unihome.core.spec import (
    _CENTIWATT_COMMENT_TOKENS,
    INT_FORMATS,
    DeviceSpec,
    SpecAction,
    SpecEvent,
    SpecProperty,
    SpecService,
    is_centiwatt_comment_prop,
)
_load_split_part('_entities_part_3', globals())
_load_split_part('_entities_part_4', globals())


# Power and energy: specs write these in any letter case (w, KW, KWh, watt-hour ...).
# Matched without case, so "MWh" (mega) is not among them and "mWh" stays exact above.
_POWER_ENERGY = {
    "w": "W", "watt": "W",
    "kw": "kW", "kilowatt": "kW",
    "wh": "Wh", "watt-hour": "Wh",
    "kwh": "kWh", "kilowatt-hour": "kWh",
}


_HA_UNIT_CACHE: dict[str, str | None] = {**_UNIT_MAP}


def ha_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    hit = _HA_UNIT_CACHE.get(unit, _HA_UNIT_MISS)
    if hit is not _HA_UNIT_MISS:
        return hit  # type: ignore[return-value]
    res = (
        _NATIVE_NORMALIZE_HA_UNIT(unit)
        if _NATIVE_NORMALIZE_HA_UNIT is not None
        else (_POWER_ENERGY.get(unit.lower()) or _UNIT_MAP.get(unit, unit))
    )
    if len(_HA_UNIT_CACHE) < 512:
        _HA_UNIT_CACHE[unit] = res
    return res


_HA_UNIT_MISS = object()


def step_precision(step: float | None) -> int | None:
    """Decimal places of a value-range step: 0.1 -> 1, 0.01 -> 2, 1 -> 0."""
    if not step:
        return None
    if type(step) is int or (isinstance(step, float) and step.is_integer()):
        return 0
    if _NATIVE_STEP_PRECISION is not None:
        return _NATIVE_STEP_PRECISION(float(step))
    text = f"{float(step):.6f}".rstrip("0").rstrip(".")
    dot = text.find(".")
    return len(text) - dot - 1 if dot >= 0 else 0


def sensor_class(name: str, unit: str | None) -> str | None:
    """HA sensor device class for a property name, only when its unit agrees."""
    dc = _SENSOR_CLASS.get(name)
    if dc is None:
        return None
    allowed = _CLASS_UNITS.get(dc)
    if allowed is not None and unit is not None and unit not in allowed:
        return None
    return dc


STANDARD_NAMESPACES = frozenset({"miot-spec-v2", "miot-spec"})


def is_standard(urn: Any) -> bool:
    """True for elements defined by the public MIoT spec, False for vendor extensions.

    Vendor elements (``urn:<vendor>-spec:...``) are often undocumented debug knobs, so
    their generic entities start disabled (the user can enable them in HA)."""
    ns = getattr(urn, "namespace", "") or ""
    return not ns or ns in STANDARD_NAMESPACES


# --------------------------------------------------------------- overrides

# Per-model overrides. Keys are model names or fnmatch patterns; all matching
# entries apply in order of increasing specificity (exact match last). Fields:
#   exclude:            ["p:2:3", "a:5:1", "e:7:1", "s:4"]  -> drop element / service
#   service_platform:   {siid_or_name: platform or None}    -> force/disable primary
#   prop_platform:      {"siid:piid": platform}             -> generic platform
#   names:              {entity key: name}
#   disabled:           [entity key]
#   options:            {entity key: {...}}                 -> merged into options
Overrides = Mapping[str, Mapping[str, Any]]

MODEL_OVERRIDES: dict[str, dict[str, Any]] = {}


def _matching_overrides(model: str, overrides: Overrides) -> list[Mapping[str, Any]]:
    if not overrides or not model:
        return []
    from unihome.core.customizes.names import pattern_specificity

    hits: list[tuple[int, Mapping[str, Any]]] = []
    for pat, ov in overrides.items():
        spec_score = pattern_specificity(pat, model)
        if spec_score is not None:
            hits.append((spec_score, ov))
    hits.sort(key=lambda t: t[0])
    return [ov for _, ov in hits]


@dataclass(slots=True)
class _Merged:
    exclude: set[str] = field(default_factory=set)
    service_platform: dict[str, Platform | None] = field(default_factory=dict)
    prop_platform: dict[str, Platform] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    disabled: set[str] = field(default_factory=set)
    options: dict[str, dict[str, Any]] = field(default_factory=dict)


def _merge(ovs: Iterable[Mapping[str, Any]]) -> _Merged:
    m = _Merged()
    for ov in ovs:
        m.exclude.update(ov.get("exclude", ()))
        for k, v in (ov.get("service_platform") or {}).items():
            m.service_platform[str(k)] = Platform(v) if v else None
        for k, v in (ov.get("prop_platform") or {}).items():
            m.prop_platform[str(k)] = Platform(v)
        m.names.update(ov.get("names") or {})
        m.disabled.update(ov.get("disabled", ()))
        for k, v in (ov.get("options") or {}).items():
            m.options.setdefault(k, {}).update(v)
    return m


# ----------------------------------------------------------------- builder


_COVER_OPEN_WORDS = ("open", "up", "rise", "raise", "ascend")
_COVER_CLOSE_WORDS = ("close", "down", "lower", "drop", "fall", "descend")
_COVER_STOP_WORDS = ("pause", "stop")
_COVER_EXACT = (
    ("open", _COVER_OPEN_WORDS),
    ("close", _COVER_CLOSE_WORDS),
    ("stop", _COVER_STOP_WORDS),
)


_MEDIA_ACTION_ROLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("play", ("play",)),
    ("pause", ("pause",)),
    ("next", ("next",)),
    ("previous", ("previous",)),
    ("power_on", ("turn-on",)),
    ("power_off", ("turn-off",)),
)
_MEDIA_FALLBACK_ROLES = ("play", "pause", "next", "previous")
_TIME_SKIP_TOKENS = (
    "delay-time",
    "delaytime",
    "left-time",
    "duration",
    "countdown",
    "auto-screen-time",
    "working-time",
    "work-time",
    "used-time",
)
_CAMERA_ROLE_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("on", ("on", "switch-status")),
    ("motion_detection", ("motion-detection",)),
    ("night_shot", ("night-shot",)),
    ("recording_mode", ("recording-mode",)),
    ("battery_level", ("battery-level",)),
    ("cloud_video_id", ("cloud-video-id", "video-id")),
    ("stream_url", ("stream-url", "rtsp-url", "live-stream-url", "hls-url", "stream-address")),
    ("image_url", ("image-url", "snapshot-url", "picture-url", "thumb-url")),
)
_CAMERA_SIGNAL_ROLES = (
    "motion_detection",
    "recording_mode",
    "battery_level",
    "cloud_video_id",
    "stream_url",
    "image_url",
)


def _has_centiwatt_desc(desc: str | None) -> bool:
    if not desc:
        return False
    low = desc.lower()
    return any(tok in low for tok in _CENTIWATT_COMMENT_TOKENS)


_load_split_part('_entities__builder_1_1', globals())
_load_split_part('_entities__builder_2_2', globals())
class _Builder(__BuilderSplitMixin1, __BuilderSplitMixin2):
    __slots__ = (
        "_has_primary",
        "_name_count",
        "entities",
        "hide_non_standard",
        "model",
        "ov",
        "spec",
        "used_actions",
        "used_props",
    )
    def __init__(
        self,
        spec: DeviceSpec,
        ov: _Merged,
        hide_non_standard: bool = True,
        model: str = "",
    ) -> None:
        self.spec = spec
        self.ov = ov
        self.hide_non_standard = hide_non_standard
        self.model = model
        self.used_props: set[tuple[int, int]] = set()
        self.used_actions: set[tuple[int, int]] = set()
        self.entities: list[EntityDesc] = []
        self._has_primary = False
        self._name_count: dict[str, int] = {}
        for s in spec.services.values():
            self._name_count[s.name] = self._name_count.get(s.name, 0) + 1


_PRIMARY_BUILDERS = {
    Platform.SWITCH: _Builder._p_switch,
    Platform.LIGHT: _Builder._p_light,
    Platform.CLIMATE: _Builder._p_climate,
    Platform.FAN: _Builder._p_fan,
    Platform.COVER: _Builder._p_cover,
    Platform.HUMIDIFIER: _Builder._p_humidifier,
    Platform.VACUUM: _Builder._p_vacuum,
    Platform.LOCK: _Builder._p_lock,
    Platform.MEDIA_PLAYER: _Builder._p_media_player,
    Platform.WATER_HEATER: _Builder._p_water_heater,
    Platform.ALARM_CONTROL_PANEL: _Builder._p_alarm_control_panel,
    Platform.SIREN: _Builder._p_siren,
    Platform.VALVE: _Builder._p_valve,
    Platform.UPDATE: _Builder._p_update,
}


IR_REMOTE_MODELS: tuple[str, ...] = (
    "chuangmi.remote.",
    "chuangmi.ir.",
    "xiaomi.ir.",
    "miir.",
)


def is_ir_remote_model(model: str) -> bool:
    """True for universal IR blasters / miio IR hubs that speak ``miIO.ir_play`` / ``ir_learn``."""
    return (model or "").strip().lower().startswith(IR_REMOTE_MODELS)


def ir_remote_desc(name: str = "IR Remote") -> EntityDesc:
    """Synthetic ``remote`` entity description for a miio IR blaster hub."""
    return EntityDesc(
        platform=Platform.REMOTE,
        key="ir_remote",
        name=name or "IR Remote",
        siid=0,
        primary=True,
        options={"ir_remote": True},
    )


def _is_central_virtual_service(svc: SpecService) -> bool:
    """True for standard MIoT Central Hub virtual-service (000078E0 / emit-virtual-event)."""
    if svc.name != "virtual-service":
        return False
    if str(getattr(svc.urn, "value", "") or "").upper() == "000078E0":
        return True
    return any(a.name == "emit-virtual-event" for a in svc.actions.values())


def _is_router_device(spec: DeviceSpec, model: str) -> bool:
    ml = (model or "").lower()
    return getattr(spec.urn, "name", "") == "router" or ".router." in ml or "minet" in ml


def _apply_router_defaults(spec: DeviceSpec, model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Demote router indicator lights, noisy events, and diagnostic stats while keeping central virtual events active."""
    if not _is_router_device(spec, model):
        return ents
    for ent in ents:
        svc = spec.services.get(ent.siid)
        if svc is not None and _is_central_virtual_service(svc):
            continue
        is_indicator = bool(svc and svc.name == "indicator-light") or ent.options.get("entity_category") == "config"
        if ent.platform is Platform.LIGHT and is_indicator:
            ent.primary = False
            ent.disabled = True
        elif ent.platform is Platform.EVENT:
            ent.disabled = True
            ent.options.setdefault("entity_category", "diagnostic")
        elif ent.platform is Platform.SENSOR:
            ent.options.setdefault("entity_category", "diagnostic")
    return ents


def _finalize_entities(spec: DeviceSpec, model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Apply router defaults and reconcile ``settings_group`` after customizes overrides."""
    ents = _apply_router_defaults(spec, model, ents)
    for ent in ents:
        cur_sg = ent.options.get("settings_group")
        if cur_sg == "noise" and not ent.disabled:
            ent.options.pop("settings_group", None)
            cur_sg = None
        if cur_sg is not None or ent.primary:
            continue
        if ent.platform in (Platform.EVENT, Platform.DEVICE_TRACKER):
            continue
        if ent.platform in (Platform.SENSOR, Platform.BINARY_SENSOR) and not ent.disabled:
            continue
        svc = spec.services.get(ent.siid)
        svc_name = svc.name if svc is not None else ""
        ref = ent.props.get("value") or ent.props.get("on")
        prop = svc.properties.get(ref.piid) if (svc is not None and ref is not None) else None
        prop_name = prop.name if prop is not None else ent.key
        desc = (prop.description if prop is not None else "") or ent.name
        sg = classify_settings_group(
            svc_name,
            prop_name,
            desc,
            ent.platform,
            writable=bool(prop.writable) if prop is not None else ent.platform is Platform.BUTTON,
            value_range=prop.value_range if prop is not None else None,
            value_list=prop.value_list if prop is not None else (),
            unit=ent.unit,
            disabled=bool(ent.disabled),
            entity_category=ent.options.get("entity_category"),
        )
        if sg is not None:
            ent.options["settings_group"] = sg
    return ents


def _append_s400_entities(model: str, ents: list[EntityDesc]) -> list[EntityDesc]:
    """Append virtual S400 body composition scale sensors without duplicating existing ones."""
    if not is_s400_model(model):
        return ents
    existing_keys = {e.key for e in ents}
    existing_refs = {(r.siid, r.piid) for e in ents for r in e.props.values()}
    has_primary = any(e.primary for e in ents)
    for piid, name, unit, dc, sc, prec in S400_SENSOR_DEFS:
        key = f"sensor_{S400_VIRTUAL_SIID}_{piid}"
        ref = (S400_VIRTUAL_SIID, piid)
        if key in existing_keys or ref in existing_refs:
            continue
        is_primary = (piid == 31) and not has_primary
        if is_primary:
            has_primary = True
        ents.append(EntityDesc(
            platform=Platform.SENSOR,
            key=key,
            name=name,
            siid=S400_VIRTUAL_SIID,
            props={"value": PropRef(S400_VIRTUAL_SIID, piid)},
            device_class=dc,
            unit=unit,
            options={"state_class": sc, "precision": prec},
            primary=is_primary,
        ))
    return ents


def build_entities(
    spec: DeviceSpec,
    model: str = "",
    overrides: Overrides | None = None,
    *,
    customizes: bool = True,
    hide_non_standard: bool = True,
) -> list[EntityDesc]:
    """Return entity descriptions for one device.

    With ``overrides=None`` (what :class:`unihome.core.hub.Hub` passes by default) and a known
    ``model``, the per-model customizations in :mod:`unihome.core.customizes` are applied on
    top of the spec rules. Hand written :data:`MODEL_OVERRIDES` for the model take precedence
    over the customizations. Explicit ``overrides`` (a mapping, may be empty) run the spec
    rules with exactly those overrides and nothing else.

    ``hide_non_standard`` disables (but still describes) generic entities whose element or
    service comes from a vendor namespace instead of ``miot-spec-v2``.
    """
    if overrides is None:
        hand = _matching_overrides(model, MODEL_OVERRIDES) if (model and MODEL_OVERRIDES) else []
        if model and customizes and not hand:
            ents = _with_customizes(spec, model)
            if ents is not None:
                if not hide_non_standard:
                    for e in ents:
                        e.disabled = False
                    return _append_s400_entities(model, _finalize_entities(spec, model, ents))
                return _append_s400_entities(model, ents)
        ents = _Builder(spec, _merge(hand), hide_non_standard, model).build()
        ents = _finalize_entities(spec, model, ents) if _is_router_device(spec, model) else ents
        return _append_s400_entities(model, ents)
    ovs = _matching_overrides(model, overrides) if (model and overrides) else []
    ents = _Builder(spec, _merge(ovs), hide_non_standard, model).build()
    ents = _finalize_entities(spec, model, ents) if _is_router_device(spec, model) else ents
    return _append_s400_entities(model, ents)


def _with_customizes(spec: DeviceSpec, model: str) -> list[EntityDesc] | None:
    """Spec rules plus the shipped per-model data; ``None`` when that data is unusable."""
    try:
        from unihome.core.customizes.apply import build_entities_for_model
    except ImportError:
        return None
    try:
        return build_entities_for_model(spec, model)
    except Exception:  # bad data must never cost the user the device
        _LOG.exception("customizations failed for %s; using plain spec rules", model)
        return None
