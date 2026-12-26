"""Strict voluptuous schemas and payload validators for ``radar_map_manager.*`` services."""
from __future__ import annotations

import json
import math
from typing import Any

import voluptuous as vol

from .vacuum_map import sanitize_map_slug

MAX_RMM_JSON_BYTES = 2 * 1024 * 1024
MAX_RMM_ZONES = 512
MAX_RMM_BINDING_KEYS = 32

RMM_ZONE_TYPES: frozenset[str] = frozenset(
    {
        "include_zones",
        "exclude_zones",
        "entrance_zones",
        "stationary_zones",
        "room_zones",
        "furniture_zones",
        "device_pins",
    }
)

RMM_LAYOUT_KEYS: tuple[str, ...] = (
    "origin_x",
    "origin_y",
    "rotation",
    "scale_x",
    "scale_y",
    "mirror_x",
    "mount_height_m",
    "pitch_deg",
)

RMM_MAP_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "ppm",
        "fall_detect_enabled",
        "max_targets",
        "assoc_gate_m",
        "stale_timeout_secs",
        "scale",
        "width_m",
        "height_m",
        "physical_width_m",
        "physical_height_m",
        "aspect_ratio",
        "floor_name",
        "title",
        "bg_image",
        "image_url",
    }
)


def finite_float(value: Any, *, field: str = "value", lo: float = -1000.0, hi: float = 1000.0) -> float:
    """Validate that *value* is a non-boolean finite float within ``[lo, hi]``."""
    if isinstance(value, bool):
        raise vol.Invalid(f"{field} must be a finite number")
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise vol.Invalid(f"{field} must be a finite number") from exc
    if not math.isfinite(num) or not (lo <= num <= hi):
        raise vol.Invalid(f"{field} must be between {lo} and {hi}")
    return num


def _bounded_float(field: str, lo: float, hi: float) -> Any:
    return lambda val: finite_float(val, field=field, lo=lo, hi=hi)


def _non_empty_str(max_len: int = 128) -> Any:
    def _validate(val: Any) -> str:
        if not isinstance(val, str):
            raise vol.Invalid("expected string")
        text = val.strip()
        if not text or len(text) > max_len:
            raise vol.Invalid(f"string length must be 1..{max_len}")
        return text

    return _validate


def _bounded_str(max_len: int = 256) -> Any:
    def _validate(val: Any) -> str:
        if not isinstance(val, str):
            raise vol.Invalid("expected string")
        if len(val) > max_len:
            raise vol.Invalid(f"string length must be <= {max_len}")
        return val

    return _validate


def _map_group_validator(val: Any) -> str:
    if not isinstance(val, str):
        raise vol.Invalid("map_group must be a string")
    if len(val) > 128:
        raise vol.Invalid("map_group exceeds 128 characters")
    return sanitize_map_slug(val)


def validate_rmm_zones(raw_zones: Any) -> list[dict[str, Any]]:
    """Validate zone collections as bounded lists of dicts."""
    if not isinstance(raw_zones, list):
        raise vol.Invalid("zones must be a list")
    if len(raw_zones) > MAX_RMM_ZONES:
        raise vol.Invalid(f"zones count exceeds {MAX_RMM_ZONES}")
    out: list[dict[str, Any]] = []
    for item in raw_zones:
        if not isinstance(item, dict):
            raise vol.Invalid("each zone entry must be a dict")
        out.append(dict(item))
    return out


def validate_rmm_import_payload(raw: Any, map_group: Any = None) -> tuple[str, str | None]:
    """Validate and bound ``import_config`` JSON payload (2MB cap) and sanitize ``map_group``."""
    if isinstance(raw, str):
        if len(raw) > MAX_RMM_JSON_BYTES:
            raise ValueError("RMM config JSON exceeds 2MB size limit")
        txt = raw
    elif isinstance(raw, dict):
        try:
            txt = json.dumps(raw, ensure_ascii=False)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError(f"Invalid RMM config JSON: {exc}") from exc
    else:
        raise ValueError("config_json must be a JSON string or dict")

    if len(txt.encode("utf-8")) > MAX_RMM_JSON_BYTES:
        raise ValueError("RMM config JSON exceeds 2MB size limit")
    try:
        parsed = json.loads(txt)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid RMM config JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("RMM config JSON must be an object")

    clean_map = sanitize_map_slug(str(map_group)) if map_group else None
    return txt, clean_map


def _binding_dict(val: Any) -> dict[str, Any]:
    if not isinstance(val, dict):
        raise vol.Invalid("binding must be a dict")
    if len(val) > MAX_RMM_BINDING_KEYS:
        raise vol.Invalid(f"binding exceeds {MAX_RMM_BINDING_KEYS} keys")
    return dict(val)


def _strict_bool(val: Any) -> bool:
    if not isinstance(val, bool):
        raise vol.Invalid("expected boolean")
    return val


def _bounded_int(field: str, lo: int, hi: int) -> Any:
    def _validate(val: Any) -> int:
        if isinstance(val, bool) or not isinstance(val, int):
            raise vol.Invalid(f"{field} must be an integer")
        if not (lo <= val <= hi):
            raise vol.Invalid(f"{field} must be between {lo} and {hi}")
        return val

    return _validate


_RADAR_NAME = _non_empty_str(128)
_ZONES_MAP_SCHEMA = vol.Schema(
    {vol.Optional(zt): validate_rmm_zones for zt in sorted(RMM_ZONE_TYPES)},
    extra=vol.PREVENT_EXTRA,
)

RMM_SERVICE_SCHEMAS: dict[str, vol.Schema] = {
    "add_radar": vol.Schema(
        {
            vol.Required("radar_name"): _RADAR_NAME,
            vol.Optional("map_group", default="default"): _map_group_validator,
            vol.Optional("binding", default=dict): _binding_dict,
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "remove_radar": vol.Schema(
        {vol.Required("radar_name"): _RADAR_NAME},
        extra=vol.PREVENT_EXTRA,
    ),
    "set_radar_pause": vol.Schema(
        {
            vol.Required("radar_name"): _RADAR_NAME,
            vol.Optional("paused", default=False): _strict_bool,
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "update_radar_layout": vol.Schema(
        {
            vol.Required("radar_name"): _RADAR_NAME,
            vol.Optional("map_group"): _map_group_validator,
            vol.Optional("origin_x"): _bounded_float("origin_x", -1000.0, 1000.0),
            vol.Optional("origin_y"): _bounded_float("origin_y", -1000.0, 1000.0),
            vol.Optional("rotation"): _bounded_float("rotation", -360.0, 360.0),
            vol.Optional("scale"): _bounded_float("scale", 0.01, 1000.0),
            vol.Optional("scale_x"): _bounded_float("scale_x", 0.01, 1000.0),
            vol.Optional("scale_y"): _bounded_float("scale_y", 0.01, 1000.0),
            vol.Optional("mirror_x"): _strict_bool,
            vol.Optional("mount_height_m"): _bounded_float("mount_height_m", 0.0, 20.0),
            vol.Optional("pitch_deg"): _bounded_float("pitch_deg", -90.0, 90.0),
            vol.Optional("zones"): _ZONES_MAP_SCHEMA,
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "update_radar_zone": vol.Schema(
        {
            vol.Optional("map_group", default="default"): _map_group_validator,
            vol.Optional("zone_type", default="include_zones"): vol.In(sorted(RMM_ZONE_TYPES)),
            vol.Optional("radar_name"): vol.Any(None, _bounded_str(128)),
            vol.Optional("zones", default=list): validate_rmm_zones,
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "update_map_config": vol.Schema(
        {
            vol.Optional("map_group", default="default"): _map_group_validator,
            vol.Optional("ppm"): _bounded_float("ppm", 1.0, 10000.0),
            vol.Optional("fall_detect_enabled"): _strict_bool,
            vol.Optional("max_targets"): _bounded_int("max_targets", 1, 128),
            vol.Optional("assoc_gate_m"): _bounded_float("assoc_gate_m", 0.05, 50.0),
            vol.Optional("stale_timeout_secs"): _bounded_float("stale_timeout_secs", 0.1, 300.0),
            vol.Optional("scale"): _bounded_float("scale", 0.01, 1000.0),
            vol.Optional("width_m"): _bounded_float("width_m", 0.5, 500.0),
            vol.Optional("height_m"): _bounded_float("height_m", 0.5, 500.0),
            vol.Optional("physical_width_m"): _bounded_float("physical_width_m", 0.5, 500.0),
            vol.Optional("physical_height_m"): _bounded_float("physical_height_m", 0.5, 500.0),
            vol.Optional("aspect_ratio"): _bounded_float("aspect_ratio", 0.1, 20.0),
            vol.Optional("floor_name"): _bounded_str(128),
            vol.Optional("title"): _bounded_str(128),
            vol.Optional("bg_image"): _bounded_str(1024),
            vol.Optional("image_url"): _bounded_str(1024),
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "import_config": vol.Schema(
        {
            vol.Required("config_json"): vol.Any(str, dict),
            vol.Optional("map_group"): vol.Any(None, _bounded_str(128)),
        },
        extra=vol.PREVENT_EXTRA,
    ),
    "reset_tracking_history": vol.Schema(
        {vol.Required("confirm"): vol.All(_strict_bool, vol.In([True]))},
        extra=vol.PREVENT_EXTRA,
    ),
}
