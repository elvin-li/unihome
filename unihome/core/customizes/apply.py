"""Apply customizations on top of :func:`unihome.core.entities.build_entities`.

Two steps, because the core builder only knows numeric ids:

1. :func:`resolve_overrides` turns the symbolic data (``fan_level``, ``light.*``) into the
   core override format for *this* spec (``p:2:3`` exclusions, forced platforms).
2. :func:`build_entities_for_model` runs the core builder with those overrides and then
   post-processes the result: per-entity unit / device class / ratio, cover and climate
   options, entity categories, role re-pointing.

Everything is pure. Unknown names are not errors: models share patterns across firmware
revisions, so a name that is absent from this spec is recorded in :class:`Report` and skipped.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from unihome.core.customizes._normalize import _split as _as_list
from unihome.core.customizes.names import (
    _ref,
    first_prop,
    match_actions,
    match_props,
    match_services,
)
from unihome.core.customizes.store import Customizes, _clone, load_customizes
from unihome.core.entities import (
    ActionRef,
    EntityDesc,
    Platform,
    PropRef,
    build_entities,
)
from unihome.core.spec import DeviceSpec, SpecProperty

# model option key -> generic platform for the listed properties
PROP_LIST_PLATFORM: dict[str, Platform] = {
    "sensor_properties": Platform.SENSOR,
    "binary_sensor_properties": Platform.BINARY_SENSOR,
    "switch_properties": Platform.SWITCH,
    "select_properties": Platform.SELECT,
    "number_properties": Platform.NUMBER,
    "number_select_properties": Platform.SELECT,
    "text_properties": Platform.TEXT,
    "time_properties": Platform.TIME,
    "button_properties": Platform.BUTTON,
}

# keys we cannot map to a core platform (kept in Report.unsupported so nothing is silently lost)
UNSUPPORTED_PROP_LISTS = ("scanner_properties",)

# upstream converter class -> primary platform
CLASS_PLATFORM: dict[str, Platform] = {
    "MiotSwitchConv": Platform.SWITCH,
    "MiotLightConv": Platform.LIGHT,
    "MiotFanConv": Platform.FAN,
    "MiotClimateConv": Platform.CLIMATE,
    "MiotCoverConv": Platform.COVER,
    "MiotHumidifierConv": Platform.HUMIDIFIER,
}

# model option -> (platform it applies to, option key it becomes on the entity)
_PRIMARY_PASSTHROUGH: dict[Platform, tuple[str, ...]] = {
    Platform.COVER: (
        "motor_reverse", "position_reverse", "open_texts", "close_texts", "cover_position_mapping",
        "deviated_position", "target2current_position",
    ),
    Platform.CLIMATE: ("turn_on_hvac", "target2current_temp"),
    Platform.FAN: ("ignore_fan_switch",),
    Platform.LIGHT: ("brightness_for_on", "brightness_for_off"),
    Platform.HUMIDIFIER: ("target_humidity_ratio", "without_mode_off"),
    Platform.VACUUM: (
        "vacuum_map_type", "vacuum_map_name", "vacuum_map_name_action",
        "vacuum_map_template", "vacuum_map_interval", "vacuum_map_image",
        "vacuum_map_show_dock", "vacuum_map_show_robot", "vacuum_map_show_zones",
        "vacuum_room_property", "vacuum_room_action", "vacuum_rooms_template",
        "vacuum_room_clean_action", "vacuum_room_clean_prepare", "vacuum_map_id",
        "vacuum_stop_action",
    ),
    Platform.SWITCH: ("descriptions_for_on", "descriptions_for_off"),
}

# model option -> (platform, role it re-points)
_REPOINT: dict[str, tuple[Platform, str]] = {
    "current_temp_property": (Platform.CLIMATE, "current_temperature"),
    "swing_property": (Platform.CLIMATE, "swing"),
    "speed_property": (Platform.FAN, "speed"),
    "percentage_property": (Platform.FAN, "speed"),
    "brightness_property": (Platform.LIGHT, "brightness"),
    "color_property": (Platform.LIGHT, "color"),
    "mode_property": (Platform.HUMIDIFIER, "mode"),
    "power_property": (Platform.HUMIDIFIER, "on"),
}

# entity level option -> where it lands on the EntityDesc
_ENTITY_OPTION_FIELDS = {"device_class", "unit_of_measurement", "state_class", "icon", "value_ratio",
                         "reverse_state", "entity_category", "action_params"}


@dataclass(slots=True)
class Report:
    """What the customizations did to one device (for diagnostics and tests)."""

    model: str
    matched: bool = False
    forced: dict[str, str] = field(default_factory=dict)         # "siid:piid" -> platform
    excluded: list[str] = field(default_factory=list)            # core exclusion keys
    unmatched: list[str] = field(default_factory=list)           # names not present in this spec
    unsupported: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Plan:
    core: dict[str, Any] = field(default_factory=dict)
    entity_opts: list[tuple[set[tuple[int, int]], dict[str, Any]]] = field(default_factory=list)
    action_opts: list[tuple[set[tuple[int, int]], dict[str, Any]]] = field(default_factory=list)
    categories: dict[tuple[int, int], str] = field(default_factory=dict)
    service_categories: dict[int, str] = field(default_factory=dict)
    repoints: list[tuple[Platform, str, tuple[int, int]]] = field(default_factory=list)
    primary: dict[Platform, dict[str, Any]] = field(default_factory=dict)
    drop_roles: list[tuple[Platform, str]] = field(default_factory=list)
    binary_reverse: bool | None = None
    descs: set[tuple[int, int]] = field(default_factory=set)
    curated: set[tuple[int, int]] = field(default_factory=set)
    button_actions: list[tuple[int, int, str]] = field(default_factory=list)
    text_actions: list[tuple[int, int, str]] = field(default_factory=list)


def _forceable(p: SpecProperty, platform: Platform) -> bool:
    """Whether a forced platform makes sense for this property's shape."""
    if platform in (Platform.SENSOR, Platform.BINARY_SENSOR):
        return p.readable or p.notifiable
    if not p.writable:
        return False
    if platform is Platform.SWITCH:
        return p.is_bool or (p.is_numeric and not p.value_list) or bool(p.value_list)
    if platform is Platform.SELECT:
        return bool(p.value_list)
    if platform is Platform.NUMBER:
        return p.is_numeric and not p.value_list
    if platform is Platform.TEXT:
        return p.format == "string" and not p.value_list
    if platform is Platform.TIME:
        return not p.value_list and (p.format == "string" or (p.is_numeric and bool(p.value_range)))
    if platform is Platform.BUTTON:
        return p.is_bool or p.is_numeric or bool(p.value_list)
    return False


def _force_props(
    plan: _Plan, rep: Report, props: Iterable[SpecProperty], platform: Platform, *,
    label: str | None = None, quiet: bool = False,
) -> None:
    for p in props:
        if _forceable(p, platform):
            key = f"{p.siid}:{p.piid}"
            plan.core.setdefault("prop_platform", {})[key] = platform.value
            rep.forced[key] = platform.value
            plan.curated.add(_ref(p))
        elif not quiet:
            rep.notes.append(f"{label or platform.value}: {p.siid}.{p.piid} {p.name} not usable as {platform.value}")


def _plan_globals(spec: DeviceSpec, cz: Customizes, plan: _Plan, rep: Report) -> None:
    """GLOBAL_CONVERTERS: service classes and forced domains shared by all models."""
    for entry in cz.global_converters:
        services = match_services(spec, entry.get("services") or [])
        if not services:
            continue
        cls = entry.get("class")
        kw_opt = (entry.get("kwargs") or {}).get("option") or {}
        platform = CLASS_PLATFORM.get(cls) if cls else None
        for svc in services:
            if platform is not None:
                plan.core.setdefault("service_platform", {}).setdefault(str(svc.siid), platform.value)
            cat = kw_opt.get("entity_category")
            if cat:
                plan.service_categories[svc.siid] = cat
            for name in (entry.get("kwargs") or {}).get("main_props") or []:
                if (entry.get("kwargs") or {}).get("desc"):
                    for p in match_props(spec, [name], services=[svc]):
                        plan.descs.add(_ref(p))
        for conv in entry.get("converters") or []:
            domain = conv.get("domain")
            scope = list(spec.services.values()) if conv.get("all_services") else services
            props = match_props(
                spec, conv.get("props") or [], services=scope,
                only_format=conv.get("only_format"), exclude_format=conv.get("exclude_format"),
            )
            cat = (conv.get("option") or {}).get("entity_category")
            for p in props:
                if cat:
                    plan.categories[_ref(p)] = cat
                    plan.curated.add(_ref(p))
                if conv.get("desc"):
                    plan.descs.add(_ref(p))
                    plan.curated.add(_ref(p))
            if domain:
                try:
                    plat = Platform(domain)
                except ValueError:
                    continue
                _force_props(plan, rep, props, plat, label="global", quiet=True)


def _plan_model(spec: DeviceSpec, model: str, cz: Customizes, plan: _Plan, rep: Report) -> None:
    opts = cz.model_options(model)

    def note_unmatched(kind: str, names: list[str], hits: list[Any]) -> None:
        if names and not hits:
            rep.unmatched.append(f"{kind}:{','.join(names)}")

    # platforms forced by property lists
    for key, platform in PROP_LIST_PLATFORM.items():
        names = _as_list(opts.get(key))
        if not names:
            continue
        hits = match_props(spec, names)
        note_unmatched(key, names, hits)
        for p in hits:
            this = platform
            if key == "number_select_properties":
                this = Platform.SELECT if p.value_list else Platform.NUMBER
            _force_props(plan, rep, [p], this, label=key)
    for key in UNSUPPORTED_PROP_LISTS:
        names = _as_list(opts.get(key))
        if names:
            rep.unsupported[key] = names

    # exclusions
    ex = plan.core.setdefault("exclude", [])
    for p in match_props(spec, _as_list(opts.get("exclude_miot_properties"))):
        ex.append(f"p:{p.siid}:{p.piid}")
    for s in match_services(spec, _as_list(opts.get("exclude_miot_services"))):
        ex.append(f"s:{s.siid}")
    rep.excluded = list(ex)

    # entity categories
    for key, cat in (("configuration_entities", "config"), ("diagnostic_entities", "diagnostic")):
        names = _as_list(opts.get(key))
        hits = match_props(spec, names)
        for p in hits:
            plan.categories[_ref(p)] = cat
            plan.curated.add(_ref(p))
        for s in match_services(spec, names):
            plan.service_categories[s.siid] = cat

    # re-pointed roles
    for key, (platform, role) in _REPOINT.items():
        name = opts.get(key)
        if not name:
            continue
        p = first_prop(spec, str(name))
        if p is None:
            rep.unmatched.append(f"{key}:{name}")
            continue
        plan.repoints.append((platform, role, _ref(p)))

    # primary entity pass-through options
    for platform, keys in _PRIMARY_PASSTHROUGH.items():
        for k in keys:
            if k in opts and opts[k] is not None:
                plan.primary.setdefault(platform, {})[k] = opts[k]
    if opts.get("auto_position_reverse"):
        plan.primary.setdefault(Platform.COVER, {})["position_reverse"] = True
    if opts.get("disable_target_position"):
        plan.drop_roles.append((Platform.COVER, "target_position"))
    tpp = _as_list(opts.get("target_position_props"))
    if tpp:
        hits = [p for p in match_props(spec, tpp) if p.value_range]
        note_unmatched("target_position_props", tpp, hits)
        if hits:
            plan.repoints.append((Platform.COVER, "target_position", _ref(hits[0])))
    if "reverse_state" in opts and opts["reverse_state"] is not None:
        plan.binary_reverse = bool(opts["reverse_state"])

    # entity level options
    for pattern, eopts in cz.entity_options(model).items():
        hits = match_props(spec, [pattern])
        keep = {k: v for k, v in eopts.items() if v is not None}
        if hits and keep:
            refs = {_ref(p) for p in hits}
            plan.entity_opts.append((refs, keep))
            plan.curated.update(refs)
        extra = _as_list(eopts.get("with_properties"))
        if hits and extra:
            hit2 = match_props(spec, extra)
            if hit2:
                plan.entity_opts.append(({_ref(p) for p in hits}, {"with_properties": [list(_ref(p)) for p in hit2]}))
        act_hits = match_actions(spec, [pattern]) if (not hits or "action_params" in keep) else []
        if act_hits and keep:
            plan.action_opts.append(({(a.siid, a.aiid) for a in act_hits}, keep))
        if not hits and not act_hits:
            rep.unmatched.append(f"entity:{pattern}")

    ba_names = _as_list(opts.get("button_actions"))
    if ba_names:
        for act in match_actions(spec, ba_names):
            svc = spec.services.get(act.siid)
            label = (svc.description or svc.name) if svc else ""
            plan.button_actions.append((act.siid, act.aiid, f"{label} {act.description or act.name}".strip()))

    ta_names = _as_list(opts.get("text_actions"))
    if ta_names:
        for act in match_actions(spec, ta_names):
            svc = spec.services.get(act.siid)
            if svc is None or not act.in_:
                continue
            first_p = svc.properties.get(act.in_[0])
            if first_p is None or first_p.format != "string":
                continue
            label = svc.description or svc.name
            plan.text_actions.append((act.siid, act.aiid, f"{label} {act.description or act.name}".strip()))


def _spec_fingerprint(spec: DeviceSpec) -> tuple[Any, ...]:
    """Everything :func:`_plan_globals` and :func:`_plan_model` read from a spec, as one hashable value.

    Two specs with the same fingerprint give the same plan under the same data, so devices of
    one model (the same spec object, or an equal copy) share one plan.
    """
    return tuple(
        (
            s.siid, s.name, s.description,
            tuple((p.piid, p.name, p.description, p.format, p.access, bool(p.value_list), bool(p.value_range))
                  for p in s.properties.values()),
            tuple((a.aiid, a.name, a.description) for a in s.actions.values()),
        )
        for s in spec.services.values()
    )


def _build_plan(spec: DeviceSpec, model: str, cz: Customizes) -> tuple[_Plan, Report]:
    rep = Report(model=model, matched=cz.has_model(model))
    plan = _Plan()
    _plan_globals(spec, cz, plan, rep)
    _plan_model(spec, model, cz, plan, rep)
    return plan, rep


def _clone_plan(p: _Plan) -> _Plan:
    return _Plan(
        core=_clone(p.core),
        entity_opts=[(set(refs), _clone(o)) for refs, o in p.entity_opts],
        action_opts=[(set(refs), _clone(o)) for refs, o in p.action_opts],
        categories=dict(p.categories),
        service_categories=dict(p.service_categories),
        repoints=list(p.repoints),
        primary={k: _clone(v) for k, v in p.primary.items()},
        drop_roles=list(p.drop_roles),
        binary_reverse=p.binary_reverse,
        descs=set(p.descs),
        curated=set(p.curated),
        button_actions=list(p.button_actions),
        text_actions=list(p.text_actions),
    )


def _clone_report(r: Report) -> Report:
    return Report(
        model=r.model, matched=r.matched, forced=dict(r.forced), excluded=list(r.excluded),
        unmatched=list(r.unmatched), unsupported={k: list(v) for k, v in r.unsupported.items()},
        notes=list(r.notes),
    )


def _make_plan(spec: DeviceSpec, model: str, cz: Customizes) -> tuple[_Plan, Report]:
    """The plan for this spec and model. Same-model devices reuse one plan (the answer depends only
    on the spec's names and shapes, the model and the data); callers get their own copy."""
    key = (model, _spec_fingerprint(spec))
    hit = cz.cached_plan(key)
    if hit is None:
        plan, rep = _build_plan(spec, model, cz)
        cz.store_plan(key, (_clone_plan(plan), _clone_report(rep)))
        return plan, rep
    return _clone_plan(hit[0]), _clone_report(hit[1])


def _core_overrides(plan: _Plan, model: str) -> dict[str, Any]:
    core = {k: v for k, v in plan.core.items() if v and not k.startswith("_")}
    return {model: core}


def resolve_overrides(
    spec: DeviceSpec, model: str, customizes: Customizes | None = None
) -> tuple[dict[str, Any], Report]:
    """Core override mapping for this spec plus a report of what matched.

    The mapping is keyed by ``model`` so it can be passed as
    ``build_entities(spec, model, overrides=mapping)``. It only carries what the core builder
    understands (exclusions, forced platforms); use :func:`build_entities_for_model` for the
    full effect.
    """
    plan, rep = _make_plan(spec, model, customizes or load_customizes())
    return _core_overrides(plan, model), rep


# ---------------------------------------------------------------- post-processing


def _entity_refs(ent: EntityDesc) -> set[tuple[int, int]]:
    return {(r.siid, r.piid) for r in ent.props.values()}


def _apply_entity_options(
    ent: EntityDesc,
    opts: Mapping[str, Any],
    spec: DeviceSpec | None = None,
    *,
    ent_refs: set[tuple[int, int]] | None = None,
) -> None:
    has_transform = bool(
        spec is not None
        and "value_ratio" in opts
        and any(
            getattr(spec.prop(*ref), "transform", None)
            for ref in (ent_refs if ent_refs is not None else _entity_refs(ent))
        )
    )
    for k, v in opts.items():
        if k == "value_ratio" and has_transform:
            continue
        if k == "device_class":
            ent.device_class = v
        elif k == "unit_of_measurement":
            ent.unit = v
        elif k in _ENTITY_OPTION_FIELDS or k == "with_properties":
            ent.options[k] = v
        else:
            ent.options.setdefault("upstream", {})[k] = v


def _post(spec: DeviceSpec, plan: _Plan, ents: list[EntityDesc]) -> list[EntityDesc]:
    # re-point roles; drop generic entities that now duplicate the new property
    moved: set[tuple[int, int]] = set()
    for platform, role, ref in plan.repoints:
        adopted = False
        for ent in ents:
            if ent.primary and ent.platform is platform:
                adopted = True
                ent.props[role] = PropRef(*ref)
                prop = spec.prop(*ref)
                if prop and prop.value_range:
                    rng = (prop.value_range.min, prop.value_range.max)
                    if role == "speed":
                        ent.options["speed_range"] = rng
                    elif role == "target_position":
                        ent.options["position_range"] = rng
                    elif role == "brightness":
                        ent.options["brightness_range"] = rng
                    elif role == "target_humidity":
                        ent.options["humidity_range"] = rng
        if adopted:
            moved.add(ref)
    if moved:
        ents = [e for e in ents if e.primary or _entity_refs(e).isdisjoint(moved)]
    for platform, role in plan.drop_roles:
        for ent in ents:
            if ent.primary and ent.platform is platform:
                ent.props.pop(role, None)
                ent.options.pop("position_range", None)

    for ent in ents:
        if ent.primary:
            for k, v in plan.primary.get(ent.platform, {}).items():
                ent.options[k] = v
            if ent.platform is Platform.COVER:
                svc = spec.services.get(ent.siid)
                if svc is not None and svc.name == "airer":
                    ent.options.setdefault("position_reverse", True)
        if ent.platform is Platform.BINARY_SENSOR and plan.binary_reverse is not None:
            ent.options["reverse_state"] = plan.binary_reverse

    # categories, descriptions, and enabling curated/forced vendor properties
    disabled_keys = set(plan.core.get("disabled") or ())
    need_refs = bool(plan.categories or plan.descs or plan.curated or plan.entity_opts)
    refs_list = [_entity_refs(ent) for ent in ents] if need_refs else [set() for _ in ents]
    for ent, refs in zip(ents, refs_list, strict=True):
        if plan.categories and (
            not ent.primary or ent.props.get("value") is not None or set(ent.props) <= {"on", "value"}
        ):
            for ref in refs:
                cat = plan.categories.get(ref)
                if cat is not None:
                    ent.options["entity_category"] = cat
        cat = plan.service_categories.get(ent.siid)
        if cat and (ent.primary or ent.platform not in (Platform.SENSOR, Platform.BINARY_SENSOR)):
            ent.options.setdefault("entity_category", cat)
        if plan.descs and ent.platform is Platform.SENSOR and not refs.isdisjoint(plan.descs):
            ent.options["desc"] = True
        if not ent.primary and ent.disabled and ent.key not in disabled_keys and plan.curated and not refs.isdisjoint(plan.curated):
            ent.disabled = False

    # per entity options (unit, device_class, ratio, ...)
    if plan.entity_opts:
        for ent, er in zip(ents, refs_list, strict=True):
            if ent.primary:
                continue
            for refs, eopts in plan.entity_opts:
                if not er.isdisjoint(refs):
                    _apply_entity_options(ent, eopts, spec, ent_refs=er)

    ents = _add_button_actions(plan, ents)
    ents = _add_text_actions(spec, plan, ents)
    if plan.action_opts:
        for ent in ents:
            if not ent.actions:
                continue
            arefs = {(a.siid, a.aiid) for a in ent.actions.values()}
            for refs, aopts in plan.action_opts:
                if arefs.isdisjoint(refs):
                    continue
                for k, v in aopts.items():
                    if k == "action_params":
                        ent.options["action_params"] = v
                        if ent.platform is Platform.BUTTON and v is not None:
                            ent.options["params"] = v
                    elif k == "icon":
                        ent.options["icon"] = v
                    elif k == "entity_category":
                        ent.options["entity_category"] = v

    map_images: list[EntityDesc] = []
    for ent in ents:
        if not ent.primary or ent.platform is not Platform.VACUUM:
            continue
        opts = ent.options
        if (
            opts.get("vacuum_map_image") is not True
            or opts.get("vacuum_map_type") != "interim_file"
            or not isinstance(opts.get("vacuum_map_name"), str)
        ):
            continue
        status = ent.props.get("status")
        map_images.append(
            EntityDesc(
                platform=Platform.IMAGE,
                key=f"{ent.key}_map",
                name="Map",
                siid=ent.siid,
                props={"status": status} if status is not None else {},
                options={k: v for k, v in opts.items() if k.startswith("vacuum_map_")},
            )
        )
    ents.extend(map_images)
    return ents


def _add_button_actions(plan: _Plan, ents: list[EntityDesc]) -> list[EntityDesc]:
    if not plan.button_actions:
        return ents
    have = {(a.siid, a.aiid) for e in ents for a in e.actions.values()}
    for siid, aiid, name in plan.button_actions:
        if (siid, aiid) in have:
            continue
        ents.append(EntityDesc(
            platform=Platform.BUTTON,
            key=f"button_{siid}_{aiid}",
            name=name,
            siid=siid,
            actions={"press": ActionRef(siid, aiid)},
            options={"params": [], "customized": True},
        ))
        have.add((siid, aiid))
    return ents


def _add_text_actions(spec: DeviceSpec, plan: _Plan, ents: list[EntityDesc]) -> list[EntityDesc]:
    if not plan.text_actions:
        return ents
    have_text = {
        (a.siid, a.aiid)
        for e in ents
        if e.platform is Platform.TEXT
        for a in e.actions.values()
    }
    for siid, aiid, name in plan.text_actions:
        if (siid, aiid) in have_text:
            continue
        svc = spec.services.get(siid)
        act = svc.actions.get(aiid) if svc is not None else None
        if act is None:
            continue
        ents.append(EntityDesc(
            platform=Platform.TEXT,
            key=f"text_action_{siid}_{aiid}",
            name=name,
            siid=siid,
            actions={"text": ActionRef(siid, aiid)},
            options={
                "action_inputs": list(act.in_),
                "action_name": act.name,
                "customized": True,
            },
        ))
        have_text.add((siid, aiid))
    return ents


_DESC_FIELDS = tuple(f.name for f in fields(EntityDesc))


def _clone_desc(d: EntityDesc) -> EntityDesc:
    """An own copy of ``d``: containers are copied (nested ones too), refs and scalars are shared
    (they are immutable)."""
    opts = d.options
    if opts:
        opts_copy = dict(opts)
        for k, x in opts_copy.items():
            if isinstance(x, (dict, list)):
                opts_copy[k] = _clone(x)
    else:
        opts_copy = {}
    return EntityDesc(
        d.platform,
        d.key,
        d.name,
        d.siid,
        dict(d.props) if d.props else {},
        dict(d.actions) if d.actions else {},
        dict(d.events) if d.events else {},
        d.device_class,
        d.unit,
        opts_copy,
        d.primary,
        d.disabled,
    )


def build_entities_for_model(
    spec: DeviceSpec,
    model: str = "",
    *,
    customizes: Customizes | None = None,
    user: Mapping[str, Mapping[str, Any]] | None = None,
    report: Report | None = None,
) -> list[EntityDesc]:
    """Drop-in for :func:`build_entities` that also applies the per-model customizations.

    ``user`` is optional user supplied ``device_customizes`` (same shape as upstream) layered on top
    of the shipped data. Pass a :class:`Report` to learn what matched.
    """
    if not model:
        return build_entities(spec, "", overrides={})
    cz = customizes.with_user(user) if customizes is not None else load_customizes(user)
    # Devices of one model share a spec object: build their descriptions once and hand out copies
    # (the build reads the whole spec, not only the plan's fingerprint, so the key is the object).
    key = (id(spec), model)
    if report is None:
        hit = cz.cached_ents(key)
        if hit is not None and hit[0] is spec:
            return [_clone_desc(d) for d in hit[1]]
    plan, rep = _make_plan(spec, model, cz)
    ents = build_entities(spec, model, overrides=_core_overrides(plan, model))
    ents = _post(spec, plan, ents)
    from ..entities import _finalize_entities

    ents = _finalize_entities(spec, model, ents)
    cz.store_ents(key, (spec, [_clone_desc(d) for d in ents]))
    if report is not None:
        for f in ("model", "matched", "forced", "excluded", "unmatched", "unsupported", "notes"):
            setattr(report, f, getattr(rep, f))
    return ents
