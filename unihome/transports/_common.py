"""Shared helper utilities for UniHome transport implementations."""
from __future__ import annotations

import ipaddress
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from unihome.net.engine import record_connected, record_error

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_HOST_HINT_RE = re.compile(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9._-]{1,253})$")


def normalize_excluded(excluded: Iterable[str]) -> set[str]:
    """Normalize an iterable of excluded DIDs into a clean set of non-empty strings."""
    return {str(x) for x in excluded if x}


def is_loopback_host(host: str) -> bool:
    """Return True if *host* names the local loopback interface."""
    return host in LOOPBACK_HOSTS


def is_strict_int(value: Any) -> bool:
    """Return True for integers excluding booleans."""
    return isinstance(value, int) and not isinstance(value, bool)


def coerce_int(value: Any, default: int | None = None) -> int | None:
    """Convert *value* to ``int`` safely, rejecting booleans and non-finite floats."""
    if type(value) is int:
        return value
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def is_valid_port(port: Any, *, min_port: int = 1, max_port: int = 65535) -> bool:
    """Return True if *port* is a non-boolean integer within ``[min_port, max_port]``."""
    return is_strict_int(port) and min_port <= port <= max_port


def validate_host_hint(host: str, *, error_msg: str = "invalid host") -> None:
    """Validate an optional hostname or IP literal hint, rejecting leading dashes."""
    if host and (host.startswith("-") or not _HOST_HINT_RE.fullmatch(host)):
        raise ValueError(error_msg)


def normalize_ip(ip: str | None) -> str | None:
    """Return canonical IP address string, or None when *ip* is empty or invalid."""
    if not ip:
        return None
    try:
        return str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        return None


def compute_ewma(prev: float | None, value: float, alpha: float) -> float:
    """Return updated EWMA value given *prev*, new sample *value*, and smoothing *alpha*."""
    return value if prev is None else (1.0 - alpha) * prev + alpha * value


def parse_devices_bus_payload(payload: Any) -> tuple[Any, list[Any]] | None:
    """Unpack ``(source, devices)`` from a ``DEVICES`` bus payload, or None if invalid."""
    try:
        source, devices = payload
    except (TypeError, ValueError):
        return None
    if devices is None:
        return source, []
    return source, list(devices)


def mark_connected(
    transport: Any,
    *,
    state: str = "connected",
    clock: Callable[[], float] | None = time.monotonic,
) -> None:
    """Mark *transport* connected, clearing ``_last_error`` (if present) and health error."""
    if hasattr(transport, "_last_error"):
        transport._last_error = ""
    record_connected(transport.health, state=state, clock=clock)


def mark_error(
    transport: Any,
    err: BaseException | str,
    *,
    count: bool = True,
    disconnect: bool = False,
    err_type: str | None = None,
) -> None:
    """Record an error on *transport*'s health and optional ``_last_error`` attribute."""
    record_error(transport.health, err, count=count, disconnect=disconnect, err_type=err_type)
    if hasattr(transport, "_last_error"):
        transport._last_error = transport.health.last_error


__all__ = [
    "LOOPBACK_HOSTS",
    "coerce_int",
    "compute_ewma",
    "is_loopback_host",
    "is_strict_int",
    "is_valid_port",
    "mark_connected",
    "mark_error",
    "normalize_excluded",
    "normalize_ip",
    "parse_devices_bus_payload",
    "validate_host_hint",
]
