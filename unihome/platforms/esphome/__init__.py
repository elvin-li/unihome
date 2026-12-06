"""ESPHome persistent & on-demand node manager and OTA/core updater."""

from __future__ import annotations

from typing import Any

from .manager import (
    DEFAULT_IDLE_TTL_S,
    ESP_FIELDS,
    SWITCH_ALLOWED,
    EspHomeManager,
    EspHomeNodeSpec,
    is_fake_ip,
    merge_esphome_specs,
    parse_esphome_yaml,
    scan_yaml_dir,
)

_UPDATER_EXPORTS = frozenset({
    "compare_version",
    "find_esphome_cli",
    "get_esphome_versions",
    "ota_update_node",
    "upgrade_esphome_core",
})

__all__ = [
    "DEFAULT_IDLE_TTL_S",
    "ESP_FIELDS",
    "SWITCH_ALLOWED",
    "EspHomeManager",
    "EspHomeNodeSpec",
    "compare_version",
    "find_esphome_cli",
    "get_esphome_versions",
    "is_fake_ip",
    "merge_esphome_specs",
    "ota_update_node",
    "parse_esphome_yaml",
    "scan_yaml_dir",
    "upgrade_esphome_core",
]


def __getattr__(name: str) -> Any:
    if name in _UPDATER_EXPORTS:
        from . import updater as _mod

        val = getattr(_mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
