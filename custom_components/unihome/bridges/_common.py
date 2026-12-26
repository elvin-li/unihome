"""Shared file-I/O helpers for SmartCore bridge storage and migration."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from unihome.core._io import atomic_write_bytes
from unihome.net.jsonwire import loads as _json_loads


def read_json_file(
    path: Path,
    *,
    max_bytes: int = 4 * 1024 * 1024,
    dict_only: bool = True,
) -> Any:
    """Safely read and decode a JSON file with size guard.

    Returns ``{}`` (when ``dict_only=True``) or ``None`` (when ``dict_only=False``)
    if the file is missing, oversized, unreadable, or invalid JSON.
    """
    fallback: Any = {} if dict_only else None
    try:
        if not path.is_file():
            return fallback
        if max_bytes > 0 and path.stat().st_size > max_bytes:
            return fallback
        raw = _json_loads(path.read_text(encoding="utf-8"))
        if dict_only:
            return raw if isinstance(raw, dict) else {}
        return raw
    except Exception:
        return fallback


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    mode: int = 0o600,
    unique_tmp: bool = True,
) -> None:
    """Atomically serialize ``data`` as JSON to ``path`` with restrictive permissions and fsync."""
    del unique_tmp  # Always allocate O_EXCL randomized temp files via atomic_write_bytes.
    from unihome.net.jsonwire import _orjson

    payload: bytes | None = None
    if _orjson is not None:
        try:
            payload = _orjson.dumps(data, option=_orjson.OPT_INDENT_2)
        except Exception:
            payload = None
    if payload is None:
        import json

        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, payload, mode=mode, fsync=True)


async def async_get_ha_zeroconf(hass: Any) -> Any:
    """Return Home Assistant's shared ``HaAsyncZeroconf`` instance."""
    from homeassistant.components import zeroconf as ha_zc

    async_inst = getattr(ha_zc, "async_get_async_instance", None)
    return await async_inst(hass) if callable(async_inst) else None


async def async_register_mdns_service(
    hass: Any,
    *,
    service_type: str,
    service_name: str,
    port: int,
    properties: Mapping[str, Any],
    server: str,
    address_filter: Callable[[Iterable[Any]], list[str]] | None = None,
    prev_handle: tuple[Any, Any] | None = None,
) -> tuple[Any, Any] | None:
    """Register an mDNS service via HA Zeroconf, optionally unregistering *prev_handle* first."""
    if prev_handle is not None:
        prev_azc, prev_info = prev_handle
        with suppress(Exception):
            await prev_azc.async_unregister_service(prev_info)
    if port <= 0:
        return None
    from homeassistant.components.zeroconf import AsyncServiceInfo

    azc = await async_get_ha_zeroconf(hass)
    if azc is None:
        return None
    parsed_addresses: list[str] = []
    with suppress(Exception):
        from homeassistant.components.network import async_get_announce_addresses

        raw_addrs = await async_get_announce_addresses(hass) or ()
        if callable(address_filter):
            parsed_addresses = address_filter(raw_addrs)
        else:
            parsed_addresses = [str(a) for a in raw_addrs if a]
    info = AsyncServiceInfo(
        service_type,
        service_name,
        port=port,
        properties={str(k): str(v) for k, v in properties.items()},
        server=server,
        parsed_addresses=parsed_addresses,
    )
    await azc.async_register_service(info)
    return (azc, info)


def lower_set(vals: Any) -> frozenset[str]:
    """Normalize an iterable of strings (rejecting scalar str/bytes/Mapping) to a lowercase frozenset."""
    if not isinstance(vals, Iterable) or isinstance(vals, (str, bytes, Mapping)):
        return frozenset()
    return frozenset(s for x in vals if (s := str(x).strip().lower()))


def lower_tuple(vals: Any) -> tuple[str, ...]:
    """Normalize an iterable of strings (rejecting scalar str/bytes/Mapping) to a lowercase tuple."""
    if not isinstance(vals, Iterable) or isinstance(vals, (str, bytes, Mapping)):
        return ()
    return tuple(s for x in vals if (s := str(x).strip().lower()))


__all__ = [
    "async_get_ha_zeroconf",
    "async_register_mdns_service",
    "atomic_write_json",
    "lower_set",
    "lower_tuple",
    "read_json_file",
]
