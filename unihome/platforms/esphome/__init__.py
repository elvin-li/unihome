"""ESPHome persistent & on-demand node manager and OTA/core updater."""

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
from .updater import (
    compare_version,
    find_esphome_cli,
    get_esphome_versions,
    ota_update_node,
    upgrade_esphome_core,
)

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
