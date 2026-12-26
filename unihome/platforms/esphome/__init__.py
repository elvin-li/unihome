"""ESPHome persistent & on-demand node manager and OTA/core updater."""

from __future__ import annotations

from typing import Any

from unihome.platforms._lan_common import resolve_lazy_export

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

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "YAML_TEMPLATES": (".config_manager", "YAML_TEMPLATES"),
    "compare_version": (".updater", "compare_version"),
    "delete_yaml_config": (".config_manager", "delete_yaml_config"),
    "find_esphome_cli": (".updater", "find_esphome_cli"),
    "get_esphome_versions": (".updater", "get_esphome_versions"),
    "list_yaml_configs": (".config_manager", "list_yaml_configs"),
    "ota_update_node": (".updater", "ota_update_node"),
    "read_yaml_config": (".config_manager", "read_yaml_config"),
    "render_yaml_template": (".config_manager", "render_yaml_template"),
    "save_yaml_config": (".config_manager", "save_yaml_config"),
    "upgrade_esphome_core": (".updater", "upgrade_esphome_core"),
    "validate_yaml_config": (".config_manager", "validate_yaml_config"),
}

__all__ = [
    "DEFAULT_IDLE_TTL_S",
    "ESP_FIELDS",
    "SWITCH_ALLOWED",
    "YAML_TEMPLATES",
    "EspHomeManager",
    "EspHomeNodeSpec",
    "compare_version",
    "delete_yaml_config",
    "find_esphome_cli",
    "get_esphome_versions",
    "is_fake_ip",
    "list_yaml_configs",
    "merge_esphome_specs",
    "ota_update_node",
    "parse_esphome_yaml",
    "read_yaml_config",
    "render_yaml_template",
    "save_yaml_config",
    "scan_yaml_dir",
    "upgrade_esphome_core",
    "validate_yaml_config",
]

def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
