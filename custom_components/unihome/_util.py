"""Shared internal utilities for the UniHome Home Assistant integration."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .const import LIVE_KEYS, merged_options

_MISSING = object()


def accepts_kw(fn: Any, name: str) -> bool:
    """Return True when ``fn`` accepts keyword argument ``name`` or ``**kwargs``."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


async def maybe_await(v: Any) -> Any:
    """Await ``v`` if awaitable, otherwise return it directly."""
    if inspect.isawaitable(v):
        return await v
    return v


async def close_obj(obj: Any) -> None:
    """Best-effort close of sync or async ``obj.close()``."""
    close = getattr(obj, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            await maybe_await(close())


async def run_blocking(hass: Any, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run blocking work on HA's executor with ``asyncio.to_thread`` fallback."""
    call = functools.partial(fn, *args, **kwargs) if kwargs else fn
    pos = () if kwargs else args
    executor = getattr(hass, "async_add_executor_job", None)
    if callable(executor):
        return await executor(call, *pos)
    return await asyncio.to_thread(call, *pos)


def stack_options(options: Any) -> dict[str, Any]:
    """Return merged options stripped of ``LIVE_KEYS`` (keys that don't need stack reload)."""
    return {k: v for k, v in merged_options(dict(options or {})).items() if k not in LIVE_KEYS}


def update_entry_options(hass: Any, entry: Any, **updates: Any) -> dict[str, Any]:
    """Merge ``updates`` into ``entry.options`` via ``hass.config_entries.async_update_entry``."""
    new_opts = {**dict(getattr(entry, "options", None) or {}), **updates}
    hass.config_entries.async_update_entry(entry, options=new_opts)
    return new_opts


def iter_device_entries(dev_reg: Any) -> Iterator[Any]:
    """Yield DeviceEntry objects without using deprecated mapping methods on ``dev_reg.devices``."""
    devices = getattr(dev_reg, "devices", None)
    if devices is None:
        return
    get_dev = getattr(dev_reg, "async_get", None)
    for item in devices:
        if isinstance(item, str):
            dev = get_dev(item) if callable(get_dev) else (devices.get(item) if isinstance(devices, Mapping) else None)
            if dev is not None:
                yield dev
        else:
            yield item


def iter_entity_entries(ent_reg: Any) -> Iterator[Any]:
    """Yield RegistryEntry objects without using deprecated mapping methods on ``ent_reg.entities``."""
    entities = getattr(ent_reg, "entities", None)
    if entities is None:
        return
    get_ent = getattr(ent_reg, "async_get", None)
    for item in entities:
        if isinstance(item, str):
            ent = get_ent(item) if callable(get_ent) else (entities.get(item) if isinstance(entities, Mapping) else None)
            if ent is not None:
                yield ent
        else:
            yield item


def get_entity_entry(ent_reg: Any, entity_id: str) -> Any | None:
    """Resolve an EntityRegistry entry via ``async_get`` before touching ``entities``."""
    if ent_reg is None or not entity_id:
        return None
    get_ent = getattr(ent_reg, "async_get", None)
    if callable(get_ent):
        return get_ent(entity_id)
    entities = getattr(ent_reg, "entities", None)
    return entities.get(entity_id) if isinstance(entities, Mapping) else None


def device_config_entry_ids(dev: Any) -> list[str]:
    """Return config entry IDs for a DeviceEntry using ``config_entry_id`` before ``config_entries``."""
    ceid = getattr(dev, "config_entry_id", _MISSING)
    if ceid is not _MISSING:
        return [str(ceid)] if ceid else []
    return [str(x) for x in (getattr(dev, "config_entries", None) or ()) if x]
