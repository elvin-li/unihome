"""ESPHome persistent & on-demand node manager and OTA/core updater."""

from __future__ import annotations

from unihome.net.engine import make_lazy_getattr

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
    "compare_version": (".updater", "compare_version"),
    "find_esphome_cli": (".updater", "find_esphome_cli"),
    "get_esphome_versions": (".updater", "get_esphome_versions"),
    "ota_update_node": (".updater", "ota_update_node"),
    "upgrade_esphome_core": (".updater", "upgrade_esphome_core"),
}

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

__getattr__ = make_lazy_getattr(__name__, globals(), _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
