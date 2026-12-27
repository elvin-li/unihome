"""Shared declarative helpers for Home Assistant entity platform modules."""
from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterable, Mapping
import math
from typing import Any, TypeVar

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .entity import EntityFactory, async_setup_platform_entities

_F = TypeVar("_F")
AsyncMethod = Callable[..., Coroutine[Any, Any, None]]


def make_platform_setup(
    platform: str,
    factory: EntityFactory,
    *,
    esphome: bool = False,
    post_setup: Callable[[Any, Any, Any], Coroutine[Any, Any, None]] | None = None,
) -> Callable[[Any, Any, Any], Coroutine[Any, Any, None]]:
    """Build the standard ``async_setup_entry`` coroutine function for *platform*."""

    async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
        await async_setup_platform_entities(
            hass, entry, async_add_entities, platform, factory, esphome=esphome
        )
        if post_setup is not None:
            await post_setup(hass, entry, async_add_entities)

    return async_setup_entry


def make_esphome_platform_setup(
    platform: str,
) -> Callable[[Any, Any, Any], Coroutine[Any, Any, None]]:
    """Build ``async_setup_entry`` for ESPHome-only platforms such as ``update``."""

    async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
        from .bridges.esphome import async_setup_esphome_entities

        await async_setup_esphome_entities(hass, entry, async_add_entities, platform)

    return async_setup_entry


def set_temperature_unit(entity: Any, base_cls: type[Any], unit: Any) -> None:
    """Assign temperature unit matching *base_cls* (``native_temperature_unit`` landed in HA 2026.11)."""
    if hasattr(base_cls, "_attr_native_temperature_unit") or hasattr(base_cls, "native_temperature_unit"):
        entity._attr_native_temperature_unit = unit
    else:
        entity._attr_temperature_unit = unit


def alias_legacy_temperature_props(entity_cls: type[Any], base_cls: type[Any]) -> None:
    """Alias ``*temperature`` properties to ``native_*`` on HA <2026.11 base classes."""
    if not hasattr(base_cls, "native_current_temperature"):
        entity_cls.target_temperature = entity_cls.native_target_temperature  # type: ignore[attr-defined]
        entity_cls.current_temperature = entity_cls.native_current_temperature  # type: ignore[attr-defined]
        for legacy_attr, native_attr in (
            ("target_temperature_low", "native_target_temperature_low"),
            ("target_temperature_high", "native_target_temperature_high"),
        ):
            if hasattr(entity_cls, native_attr):
                setattr(entity_cls, legacy_attr, getattr(entity_cls, native_attr))


def action_feature_flags(entity: Any, base: _F, pairs: Iterable[tuple[str, _F]]) -> _F:
    """OR feature flags for every ``(action_role, flag)`` supported by *entity*."""
    flags: Any = base
    for role, flag in pairs:
        if entity.has_action(role):
            flags |= flag
    return flags


def linear_scale(
    v: Any,
    src_lo: float,
    src_hi: float,
    dst_lo: float,
    dst_hi: float,
    *,
    degenerate: float | None = None,
) -> float | None:
    """Linearly map *v* from ``[src_lo, src_hi]`` into ``[dst_lo, dst_hi]`` with clamping."""
    if v is None or isinstance(v, bool):
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (
        math.isfinite(fv)
        and math.isfinite(src_lo)
        and math.isfinite(src_hi)
        and math.isfinite(dst_lo)
        and math.isfinite(dst_hi)
    ):
        return None
    if src_hi <= src_lo:
        return degenerate
    clamped = max(src_lo, min(src_hi, fv))
    out = dst_lo + (clamped - src_lo) * (dst_hi - dst_lo) / (src_hi - src_lo)
    if not math.isfinite(out):
        return degenerate
    lo, hi = (dst_lo, dst_hi) if dst_lo <= dst_hi else (dst_hi, dst_lo)
    return max(lo, min(hi, out))


def role_float_prop(role: str = "value") -> property:
    """Entity property reading *role* as ``float | None``."""
    return property(lambda self: self.pv_float(role))


def role_bool_prop(role: str = "value") -> property:
    """Entity property reading *role* as ``bool | None``."""
    return property(lambda self: self.pv_bool(role))


def _safe_role_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def role_int_prop(role: str = "value") -> property:
    """Entity property reading *role* as ``int | None``."""
    return property(lambda self: _safe_role_int(self.pv(role)))


def role_str_prop(role: str = "value") -> property:
    """Entity property reading *role* as ``str | None``."""
    return property(lambda self: None if (v := self.pv(role)) is None else str(v))


def role_describe_prop(role: str = "value") -> property:
    """Entity property describing the current value of *role* via its value list."""
    return property(lambda self: self.pv_describe(role))


def role_vlist_prop(role: str = "value", *, empty_none: bool = True) -> property:
    """Entity property returning value-list descriptions for *role*."""
    if empty_none:
        return property(lambda self: self.vlist_descriptions(role) or None)
    return property(lambda self: self.vlist_descriptions(role))


def const_role_method(role: str, value: Any) -> AsyncMethod:
    """Async entity method writing a constant *value* to *role*."""

    async def _method(self: Any, **_kwargs: Any) -> None:
        await self.async_set_roles({role: value})

    return _method


def _role_arg_setter(
    role: str,
    arg_name: str,
    transform: Callable[[Any, Any], Any],
) -> AsyncMethod:
    async def _method(self: Any, *args: Any, **kwargs: Any) -> None:
        raw_arg = args[0] if args else kwargs[arg_name]
        await self.async_set_roles({role: transform(self, raw_arg)})

    return _method


def set_role_arg_method(
    role: str,
    arg_name: str,
    cast: Callable[[Any], Any] | None = None,
) -> AsyncMethod:
    """Async entity method writing its first positional (or *arg_name* keyword) argument to *role*."""
    mapper = (lambda _self, val: val) if cast is None else (lambda _self, val: cast(val))
    return _role_arg_setter(role, arg_name, mapper)


def lookup_role_method(
    role: str,
    arg_name: str = "value",
    *,
    use_labels: bool = False,
) -> AsyncMethod:
    """Async entity method resolving an option description/label and writing it to *role*."""
    resolver = (
        (lambda ent, opt: ent.lookup_label(role, opt))
        if use_labels
        else (lambda ent, opt: ent.lookup(role, opt))
    )
    return _role_arg_setter(role, arg_name, resolver)


def run_action_method(action_role: str) -> AsyncMethod:
    """Async entity method invoking *action_role*."""

    async def _method(self: Any, **_kwargs: Any) -> None:
        await self.async_run_action(action_role)

    return _method


def unsupported_error(entity: Any, action: str) -> Exception:
    """Return a ``HomeAssistantError`` stating *entity* does not support *action*."""
    from homeassistant.exceptions import HomeAssistantError

    target = getattr(entity, "entity_id", None) or getattr(entity, "did", "")
    return HomeAssistantError(f"UniHome: {target} does not support {action}")


def action_or_role_method(action_role: str, prop_role: str, value: Any) -> AsyncMethod:
    """Async entity method preferring *action_role* when present, else setting *prop_role*."""

    async def _method(self: Any, **_kwargs: Any) -> None:
        if self.has_action(action_role):
            await self.async_run_action(action_role)
        elif self.has(prop_role):
            await self.async_set_roles({prop_role: value})
        else:
            raise unsupported_error(self, action_role)

    return _method


def video_device_info(
    rt: Any,
    source_id: str,
    cfg: Mapping[str, Any],
    *,
    default_manufacturer: str,
    default_model: str,
    use_kind_for_model: bool = True,
) -> DeviceInfo:
    """Build HA ``DeviceInfo`` for a video camera or companion IR LED switch."""
    did = str(cfg.get("did") or "").strip()
    hub_devs = getattr(getattr(rt, "hub", None), "devices", None) or {}
    if did and did in hub_devs:
        return DeviceInfo(identifiers={(DOMAIN, did)})
    model_val = cfg.get("model") or (cfg.get("kind") if use_kind_for_model else "") or default_model
    kw: dict[str, Any] = {
        "identifiers": {(DOMAIN, f"video_{source_id}")},
        "name": str(cfg.get("name") or source_id),
        "manufacturer": str(cfg.get("brand") or default_manufacturer),
        "model": str(model_val),
    }
    mac = str(cfg.get("mac") or "").strip()
    if mac:
        kw["connections"] = {("mac", mac.lower())}
    room = str(cfg.get("room") or "").strip()
    if room:
        kw["suggested_area"] = room
    return DeviceInfo(**kw)
