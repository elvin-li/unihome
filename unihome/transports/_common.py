"""Shared helper utilities for UniHome transport implementations."""
from __future__ import annotations

import ipaddress
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from unihome.core.device_classify import (
    MAINS_OCCUPANCY_MODELS,
    is_catalog_mains_mesh_model,
    is_mains_occupancy_model,
)
from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.engine import record_connected, record_error

try:
    _NATIVE_IS_SLEEPY_MESH = getattr(get_native_core(), "is_sleepy_mesh_device", None)
except NativeKernelUnavailableError:
    _NATIVE_IS_SLEEPY_MESH = None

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


def is_presence_model(model: str | None) -> bool:
    """Return True for occupancy/motion models that should bypass push value dedup."""
    if not model:
        return False
    low = str(model).lower()
    return ".sensor_occupy." in low or ".sensor_motion." in low or ".motion." in low


_SLEEPY_MESH_CATEGORIES = frozenset({
    "button",
    "remote",
    "wireless_switch",
    "knob",
    "sensor",
    "binary_sensor",
    "motion",
    "motion_sensor",
    "contact",
    "door_sensor",
    "magnet",
    "water_leak",
    "smoke",
    "gas",
    "temp_humi",
    "thermometer",
    "hygrometer",
    "illuminance",
    "occupancy",
    "lock",
    "door_lock",
})
_MAINS_MESH_SENSOR_MODELS = MAINS_OCCUPANCY_MODELS
_MAINS_MESH_MODEL_TOKENS = (
    "light",
    "bulb",
    "lamp",
    "ceiling",
    "curtain",
    "cover",
    "blind",
    "aircondition",
    "thermostat",
    "heater",
    "climate",
    "plug",
    "outlet",
    "relay",
)
_SLEEPY_MESH_MODEL_TOKENS = (
    ".remote.",
    ".button.",
    ".knob.",
    ".sensor",
    ".magnet.",
    ".motion.",
    ".lock.",
    "wireless_switch",
    "door_lock",
)


def is_sleepy_mesh_model(
    model: str | None,
    category: str | None = None,
    *,
    mains_powered: bool | None = None,
) -> bool:
    """Return True for passive/battery BLE Mesh models that lack mains-powered actuators."""
    if mains_powered is True:
        return False
    if mains_powered is False:
        return True
    if is_mains_occupancy_model(model) or is_catalog_mains_mesh_model(model):
        return False
    if _NATIVE_IS_SLEEPY_MESH is not None and (model or category):
        cat_raw = str(category or "").strip().lower()
        if cat_raw and cat_raw in _SLEEPY_MESH_CATEGORIES:
            return True
        if not cat_raw or cat_raw == "switch":
            return bool(_NATIVE_IS_SLEEPY_MESH(str(model or ""), "", "", False))
    m = (model or "").strip().lower()
    cat = (category or "").strip().lower()
    if cat and cat in _SLEEPY_MESH_CATEGORIES:
        return True
    if m and (not cat or cat == "switch"):
        if (
            not any(tok in m for tok in _MAINS_MESH_MODEL_TOKENS)
            and any(tok in m for tok in _SLEEPY_MESH_MODEL_TOKENS)
        ):
            return True
    return False


def should_emit_prop(
    prop_diff: Any,
    did: str,
    siid: int,
    piid: int,
    value: Any,
    *,
    model: str | None = None,
    allow_none: bool = True,
) -> bool:
    """Return True when a scalar property push differs from cached state (or bypasses dedup)."""
    if prop_diff is None or is_presence_model(model):
        return True
    if not (isinstance(value, (bool, int, float, str)) or (allow_none and value is None)):
        return True
    return bool(prop_diff.check_and_update_py(did, siid, piid, value))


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
    "is_presence_model",
    "is_sleepy_mesh_model",
    "is_strict_int",
    "is_valid_port",
    "mark_connected",
    "mark_error",
    "normalize_excluded",
    "normalize_ip",
    "parse_devices_bus_payload",
    "should_emit_prop",
    "validate_host_hint",
]
