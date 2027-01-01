"""Resolve vacuum capabilities and custom configuration against UniHome specs."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.types import PropKey, TransportKind

VACUUM_CONFIG_KEYS = (
    "vacuum_map_type",
    "vacuum_map_name",
    "vacuum_map_name_action",
    "vacuum_map_template",
    "vacuum_map_interval",
    "vacuum_map_image",
    "vacuum_map_show_dock",
    "vacuum_map_show_robot",
    "vacuum_map_show_zones",
    "vacuum_room_property",
    "vacuum_room_action",
    "vacuum_rooms_template",
    "vacuum_room_clean_action",
    "vacuum_room_clean_prepare",
    "vacuum_map_id",
    "vacuum_stop_action",
)


def resolve_vacuum_config(entity: Any) -> dict[str, Any]:
    """Merge entity, model, and device vacuum options using normal UniHome precedence."""
    cfg: dict[str, Any] = {}
    opts = getattr(entity, "desc_opts", None) or {}
    if isinstance(opts, Mapping):
        cfg.update((key, opts[key]) for key in VACUUM_CONFIG_KEYS if key in opts)
    rt = entity.rt
    option = getattr(rt, "option", None)
    customizes = option("customizes") if callable(option) else None
    if not isinstance(customizes, Mapping):
        return cfg
    hub = getattr(rt, "hub", None)
    info = hub.device(entity.did) if hub is not None and callable(getattr(hub, "device", None)) else None
    model = str(getattr(info, "model", "") or "").strip()
    sources: list[Any] = []
    models = customizes.get("models")
    if isinstance(models, Mapping) and model:
        sources.append(models.get(model))
    if model:
        sources.append(customizes.get(model))
    sources.append(customizes.get(entity.did))
    for source in sources:
        if isinstance(source, Mapping):
            cfg.update((key, source[key]) for key in VACUUM_CONFIG_KEYS if key in source)
    return cfg


def resolve_cloud_api(rt: Any) -> Any:
    """Return a Xiaomi cloud API capable of signing interim files."""
    router = getattr(rt, "router", None)
    transports = getattr(router, "transports", None) if router is not None else None
    for transport in transports or ():
        if getattr(transport, "kind", None) is TransportKind.CLOUD_HTTP:
            api = getattr(transport, "api", None)
            if api is not None and callable(getattr(api, "get_interim_file_url", None)):
                return api
    return None


def _normalized(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", "-")


def _matches_name(service: Any, element: Any, requested: str) -> bool:
    wanted = _normalized(requested)
    if not wanted:
        return False
    name = _normalized(getattr(element, "name", ""))
    service_name = _normalized(getattr(service, "name", ""))
    return wanted == name or wanted == f"{service_name}.{name}"


def find_property(entity: Any, configured: Any, defaults: Iterable[str] = ()) -> Any | None:
    """Find a readable property by configured full/short name, then exact defaults."""
    spec = entity.rt.hub.spec_for(entity.did)
    if spec is None:
        return None
    names = ([configured.strip()] if isinstance(configured, str) and configured.strip() else []) + list(defaults)
    for requested in names:
        for service in spec.services.values():
            for prop in service.properties.values():
                if prop.readable and _matches_name(service, prop, requested):
                    return prop
    return None


def find_action(entity: Any, configured: Any, defaults: Iterable[str] = ()) -> Any | None:
    """Find an action by configured full/short name, then exact defaults."""
    spec = entity.rt.hub.spec_for(entity.did)
    if spec is None:
        return None
    names = ([configured.strip()] if isinstance(configured, str) and configured.strip() else []) + list(defaults)
    for requested in names:
        for service in spec.services.values():
            for action in service.actions.values():
                if _matches_name(service, action, requested):
                    return action
    return None


def property_full_name(prop: Any) -> str:
    """Return the underscore-form MIoT service/property attribute name."""
    service = str(getattr(prop, "service_name", "") or "").replace("-", "_")
    name = str(getattr(prop, "name", "") or "").replace("-", "_")
    return f"{service}.{name}" if service else name


def template_attrs(entity: Any, fresh: Mapping[tuple[int, int], Any] | None = None) -> dict[str, Any]:
    """Build template attributes from the device cache plus explicitly fresh values."""
    spec = entity.rt.hub.spec_for(entity.did)
    if spec is None:
        return {}
    attrs: dict[str, Any] = {}
    fresh = fresh or {}
    for service in spec.services.values():
        service_name = str(service.name).replace("-", "_")
        for prop in service.properties.values():
            ref = (prop.siid, prop.piid)
            value = fresh[ref] if ref in fresh else entity.rt.value(entity.did, *ref)
            if value is None:
                continue
            prop_name = str(prop.name).replace("-", "_")
            attrs[f"{service_name}.{prop_name}"] = value
            attrs.setdefault(prop_name, value)
    return attrs


async def read_properties(entity: Any, props: Iterable[Any]) -> dict[tuple[int, int], Any] | None:
    """Read properties together and return ``None`` if any requested value failed."""
    unique = {(prop.siid, prop.piid): prop for prop in props if prop is not None}
    if not unique:
        return {}
    values = await entity.rt.hub.get_props(
        [PropKey(entity.did, siid, piid) for siid, piid in unique],
    )
    if len(values) != len(unique) or any(getattr(value, "code", -1) != 0 for value in values):
        return None
    return {(value.key.siid, value.key.piid): value.value for value in values}
