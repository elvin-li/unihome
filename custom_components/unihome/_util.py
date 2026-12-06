"""Shared internal utilities for the UniHome Home Assistant integration."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import functools
import inspect
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .const import LIVE_KEYS, merged_options

_MISSING = object()
_HEX_RE = re.compile(r"[^0-9a-f]")
_HOST_SUFFIX_RE = re.compile(r"\.(?:local|lan)\.?$", re.IGNORECASE)
_PAREN_SLUG_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")
_NAME_SEP_RE = re.compile(r"[\s_\-]+")
_COMPACT_ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def norm_host(raw: Any) -> str:
    """Normalize a hostname by stripping whitespace, trailing dots, and ``.local``/``.lan`` suffixes."""
    h = str(raw or "").strip().lower().rstrip(".")
    return _HOST_SUFFIX_RE.sub("", h)


def norm_mac_colon(raw: str) -> str:
    """Normalize a MAC address to lowercase colon-separated hex pairs, or ``""`` if invalid."""
    h = _HEX_RE.sub("", str(raw or "").lower())
    if len(h) != 12:
        return ""
    return ":".join(h[i : i + 2] for i in range(0, 12, 2))


def name_variants(*raws: Any, sep: str = "-", include_compact: bool = False) -> set[str]:
    """Return separator-normalized name variants (including parenthesized slugs) for matching."""
    out: set[str] = set()
    for raw in raws:
        text = str(raw or "").strip()
        if not text:
            continue
        cands = [text]
        m = _PAREN_SLUG_RE.match(text)
        if m:
            if m.group(1).strip():
                cands.append(m.group(1).strip())
            if m.group(2).strip():
                cands.append(m.group(2).strip())
        for cand in cands:
            low = cand.lower()
            norm = _NAME_SEP_RE.sub(sep, low).strip(sep)
            if norm:
                out.add(norm)
            if include_compact:
                compact = _COMPACT_ALNUM_RE.sub("", low)
                if compact:
                    out.add(compact)
    return out


def now_local() -> dt.datetime:
    """Return Home Assistant's local datetime when available, else ``datetime.now()``."""
    try:
        from homeassistant.util import dt as dt_util

        return dt_util.now()
    except Exception:
        return dt.datetime.now()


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


def _iter_registry_entries(reg: Any, attr: str) -> Iterator[Any]:
    collection = getattr(reg, attr, None)
    if collection is None:
        return
    getter = getattr(reg, "async_get", None)
    for item in collection:
        if isinstance(item, str):
            entry = (
                getter(item)
                if callable(getter)
                else (collection.get(item) if isinstance(collection, Mapping) else None)
            )
            if entry is not None:
                yield entry
        else:
            yield item


def iter_device_entries(dev_reg: Any) -> Iterator[Any]:
    """Yield DeviceEntry objects without using deprecated mapping methods on ``dev_reg.devices``."""
    return _iter_registry_entries(dev_reg, "devices")


def iter_entity_entries(ent_reg: Any) -> Iterator[Any]:
    """Yield RegistryEntry objects without using deprecated mapping methods on ``ent_reg.entities``."""
    return _iter_registry_entries(ent_reg, "entities")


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
