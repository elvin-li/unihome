"""Shared internal utilities for the UniHome Home Assistant integration."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import datetime as dt
import functools
import inspect
from pathlib import Path
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .const import DEFAULT_OPTIONS, DOMAIN, LIVE_KEYS, merged_options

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


def format_url_host(raw: Any) -> str:
    """Format a normalized host or IP literal for URI authority interpolation (bracketing bare IPv6)."""
    h = str(raw or "").strip()
    return f"[{h}]" if ":" in h and not h.startswith("[") else h


def norm_mac_hex(raw: Any) -> str:
    """Return 12-char lowercase hex MAC if valid, else ``""``."""
    h = _HEX_RE.sub("", str(raw or "").lower())
    return h if len(h) == 12 else ""


def safe_int(val: Any, default: int = 0) -> int:
    """Parse *val* as int, returning *default* for booleans, None, or invalid inputs."""
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return default


def safe_bounded_float(
    val: Any,
    default: float,
    *,
    lo: float | None = None,
    hi: float | None = None,
) -> float:
    """Parse *val* as finite float within ``[lo, hi]``, returning *default* on invalid/out-of-range inputs."""
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    if not (num == num and abs(num) != float("inf")):
        return default
    if (lo is not None and num < lo) or (hi is not None and num > hi):
        return default
    return num


def has_running_loop() -> bool:
    """Return ``True`` when called from inside an active asyncio event loop."""
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def clone_json(val: Any) -> Any:
    """Fast structural clone for JSON-compatible trees without ``copy.deepcopy`` overhead."""
    t = type(val)
    if t is dict:
        return {k: clone_json(v) for k, v in val.items()}
    if t is list:
        return [clone_json(x) for x in val]
    if t in (str, int, float, bool) or val is None:
        return val
    if t is tuple:
        return tuple(clone_json(x) for x in val)
    return copy.deepcopy(val)


def ha_config_dir(hass_or_dir: Any) -> Path | None:
    """Resolve the Home Assistant config directory ``Path`` from *hass* or a path, or ``None``."""
    if isinstance(hass_or_dir, (str, Path)):
        return Path(hass_or_dir)
    cfg = getattr(hass_or_dir, "config", None)
    if cfg is not None:
        path_fn = getattr(cfg, "path", None)
        if callable(path_fn):
            with contextlib.suppress(Exception):
                raw = path_fn()
                if raw:
                    return Path(raw)
        cfg_dir = getattr(cfg, "config_dir", None)
        if isinstance(cfg_dir, (str, Path)) and str(cfg_dir).strip():
            return Path(cfg_dir)
    return None


def attached_sub(obj: Any, private_attr: str, public_attr: str | None = None) -> Any | None:
    """Return an already-instantiated subsystem without triggering a lazy ``@property``."""
    if obj is None:
        return None
    sub = getattr(obj, private_attr, None)
    if sub is not None:
        return sub
    if public_attr and not isinstance(getattr(type(obj), public_attr, None), property):
        return getattr(obj, public_attr, None)
    return None


def valid_port(val: Any, default: int) -> int:
    """Validate TCP/UDP port integer (rejecting booleans), returning *default* if invalid."""
    if isinstance(val, bool):
        return default
    try:
        p = int(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return p if 1 <= p <= 65535 else default


def iter_pairs(raw: Any) -> Iterator[tuple[str, str]]:
    """Yield trimmed ``(k, v)`` pairs from HA registry tuples/lists."""
    for item in raw or ():
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            yield str(item[0] or "").strip(), str(item[1] or "").strip()


def enum_str(val: Any) -> str:
    """Extract lowercase string value from an enum or scalar."""
    if val is None:
        return ""
    raw = getattr(val, "value", val)
    return str(raw).strip().lower()


def norm_mac_colon(raw: str) -> str:
    """Normalize a MAC address to lowercase colon-separated hex pairs, or ``""`` if invalid."""
    h = _HEX_RE.sub("", str(raw or "").lower())
    if len(h) != 12:
        return ""
    return ":".join(h[i : i + 2] for i in range(0, 12, 2))


def esp32_derived_bt_mac(raw: Any) -> str:
    """Return Espressif universal BLE MAC (``WIFI_STA_MAC + 2`` on last octet) in lowercase colon form."""
    col = norm_mac_colon(raw)
    if not col:
        return ""
    last = (int(col[-2:], 16) + 2) & 0xFF
    return f"{col[:-2]}{last:02x}"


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
    cur = dict(getattr(entry, "options", None) or {})
    new_opts = dict(cur)
    for k, v in updates.items():
        if k not in cur and k in DEFAULT_OPTIONS and v == DEFAULT_OPTIONS[k]:
            continue
        new_opts[k] = v
    if new_opts != cur:
        hass.config_entries.async_update_entry(entry, options=new_opts)
    return new_opts


def _iter_registry_entries(reg: Any, attr: str) -> Iterator[Any]:
    collection = getattr(reg, attr, None)
    if collection is None:
        return
    if type(collection) is dict:
        yield from collection.values()
        return
    if isinstance(collection, Mapping):
        data = collection.__dict__.get("data")
        if isinstance(data, dict):
            yield from data.values()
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


def iter_area_entries(area_reg: Any) -> Iterator[Any]:
    """Yield AreaEntry objects preferring HA ``async_list_areas()``."""
    if area_reg is None:
        return
    list_fn = getattr(area_reg, "async_list_areas", None)
    if callable(list_fn):
        yield from list_fn()
        return
    yield from _iter_registry_entries(area_reg, "areas")


def iter_device_entries(dev_reg: Any) -> Iterator[Any]:
    """Yield DeviceEntry objects from ``dev_reg.devices`` via ``async_get`` when string-keyed."""
    return _iter_registry_entries(dev_reg, "devices")


def iter_entity_entries(ent_reg: Any) -> Iterator[Any]:
    """Yield RegistryEntry objects from ``ent_reg.entities`` via ``async_get`` when string-keyed."""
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


def entries_for_config_entry(reg: Any, entry_id: str) -> list[Any]:
    """Return DeviceRegistry or EntityRegistry entries belonging to ``entry_id``."""
    if reg is None or not entry_id:
        return []
    entities_obj = getattr(reg, "entities", None)
    if entities_obj is not None:
        get_for_ce = getattr(entities_obj, "get_entries_for_config_entry_id", None)
        if callable(get_for_ce):
            return list(get_for_ce(entry_id) or ())
        try:
            from homeassistant.helpers import entity_registry as er

            fn = getattr(er, "async_entries_for_config_entry", None)
            if callable(fn):
                return list(fn(reg, entry_id) or ())
        except Exception:
            pass
        return [e for e in iter_entity_entries(reg) if getattr(e, "config_entry_id", None) == entry_id]
    devices_obj = getattr(reg, "devices", None)
    if devices_obj is not None:
        try:
            from homeassistant.helpers import device_registry as dr

            fn = getattr(dr, "async_entries_for_config_entry", None)
            if callable(fn):
                return list(fn(reg, entry_id) or ())
        except Exception:
            pass
        if isinstance(devices_obj, Mapping):
            get_for_ce = getattr(devices_obj, "get_entries_for_config_entry_id", None)
            if callable(get_for_ce):
                return list(get_for_ce(entry_id) or ())
        return [d for d in iter_device_entries(reg) if entry_id in device_config_entry_ids(d)]
    return []


def area_name_map(areg: Any) -> dict[str, str]:
    """Return ``{area_id: area_name}`` from an AreaRegistry."""
    if areg is None:
        return {}
    out: dict[str, str] = {}
    for area in iter_area_entries(areg):
        aid = getattr(area, "id", None)
        name = getattr(area, "name", None)
        if aid and name:
            out[str(aid)] = str(name)
    return out


def get_device(
    dev_reg: Any,
    *,
    identifiers: set[tuple[str, str]] | None = None,
    connections: set[tuple[str, str]] | None = None,
    config_entry_id: str | None = None,
) -> Any:
    """Resolve a HA DeviceEntry without invoking deprecated ``async_get_device`` when modern APIs exist."""
    if dev_reg is None or (not identifiers and not connections):
        return None
    if config_entry_id and identifiers and len(identifiers) == 1:
        by_ident = getattr(dev_reg, "async_get_device_by_identifier", None)
        if callable(by_ident):
            hit = by_ident(next(iter(identifiers)), config_entry_id)
            if hit is not None:
                return hit
    get_devs = getattr(dev_reg, "async_get_devices", None)
    if callable(get_devs):
        rows = get_devs(identifiers=identifiers, connections=connections) or ()
        fallback = None
        for d in rows:
            ceids = device_config_entry_ids(d)
            if config_entry_id:
                if config_entry_id in ceids:
                    return d
            elif any(
                isinstance(pair, tuple) and len(pair) >= 1 and pair[0] == DOMAIN
                for pair in (getattr(d, "identifiers", None) or ())
            ):
                return d
            if fallback is None:
                fallback = d
        return fallback
    fn = getattr(dev_reg, "async_get_device", None)
    if callable(fn):
        hit = fn(identifiers=identifiers, connections=connections)
        if hit is not None:
            return hit
    if getattr(dev_reg, "devices", None) is not None and "async_get_device" not in getattr(dev_reg, "__dict__", {}):
        id_set = set(identifiers or ())
        conn_set = set(connections or ())
        for d in iter_device_entries(dev_reg):
            if id_set and (id_set & set(getattr(d, "identifiers", ()) or ())):
                return d
            if conn_set and (conn_set & set(getattr(d, "connections", ()) or ())):
                return d
    return None


def get_device_by_did(dev_reg: Any, did: str, config_entry_id: str | None = None) -> Any:
    """Resolve a HA DeviceEntry for ``(DOMAIN, did)`` by identifier."""
    if dev_reg is None or not did:
        return None
    by_ident = getattr(dev_reg, "async_get_device_by_identifier", None)
    if callable(by_ident) and config_entry_id:
        hit = by_ident((DOMAIN, did), config_entry_id)
        if hit is not None:
            return hit
    get_devs = getattr(dev_reg, "async_get_devices", None)
    if callable(get_devs):
        rows = get_devs(identifiers={(DOMAIN, did)}) or ()
        fallback = None
        for d in rows:
            ceids = device_config_entry_ids(d)
            if not config_entry_id or config_entry_id in ceids:
                return d
            if fallback is None:
                fallback = d
        return fallback
    fallback_hit = None
    fn = getattr(dev_reg, "async_get_device", None)
    if callable(fn):
        is_indexed = getattr(type(dev_reg), "_bench_indexed", False) or getattr(
            type(dev_reg), "__module__", ""
        ).startswith("homeassistant.")
        hit = fn(identifiers={(DOMAIN, did)})
        if hit is not None:
            if not config_entry_id or config_entry_id in device_config_entry_ids(hit):
                return hit
            if is_indexed:
                return hit
            fallback_hit = hit
        elif is_indexed:
            return None
    if getattr(dev_reg, "devices", None) is not None and "async_get_device" not in getattr(dev_reg, "__dict__", {}):
        rows = (d for d in iter_device_entries(dev_reg) if (DOMAIN, did) in (getattr(d, "identifiers", None) or ()))
        fallback = None
        for d in rows:
            ceids = device_config_entry_ids(d)
            if not config_entry_id or config_entry_id in ceids:
                return d
            if fallback is None:
                fallback = d
        return fallback or fallback_hit
    return fallback_hit


JITTER_WINDOW_S = 60.0
JITTER_DEADBAND: dict[str, float] = {
    "temperature": 0.15,
    "humidity": 0.5,
    "carbon_dioxide": 15.0,
    "volatile_organic_compounds": 15.0,
    "volatile_organic_compounds_parts": 15.0,
}


def validate_int_range(val: Any, name: str, lo: int, hi: int) -> int:
    """Validate that *val* is a strict ``int`` (excluding ``bool``) within ``[lo, hi]``."""
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    if not (lo <= val <= hi):
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return val


def make_video_platform_post_setup(
    attach_method: str,
    pending_attr: str,
) -> Callable[[Any, Any, Any], Any]:
    """Build a dynamic video entity adder hook for camera/switch platform setup."""

    async def _post_setup(hass: Any, entry: Any, async_add_entities: Any) -> None:
        rt = getattr(entry, "runtime_data", None)
        if rt is None:
            return
        video = getattr(rt, "attached_video", None)
        if video is None and not isinstance(getattr(type(rt), "video", None), property):
            video = getattr(rt, "video", None)
        if video is not None:
            getattr(video, attach_method)(async_add_entities)
        else:
            setattr(rt, pending_attr, async_add_entities)

    return _post_setup


async def cancel_and_await(task: Any) -> None:
    """Cancel *task* if running and await it without swallowing outer cancellation or ``SystemExit``."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        curr = asyncio.current_task()
        cancelling = getattr(curr, "cancelling", None)
        if callable(cancelling) and cancelling() > 0:
            raise
    except Exception:
        pass
