"""ESPHome on-demand node manager (connect-when-needed, idle auto-disconnect)."""

from .manager import (
    DEFAULT_IDLE_TTL_S,
    ESP_FIELDS,
    SWITCH_ALLOWED,
    EspHomeManager,
    EspHomeNodeSpec,
    is_fake_ip,
    parse_esphome_yaml,
    scan_yaml_dir,
)

__all__ = [
    "DEFAULT_IDLE_TTL_S",
    "ESP_FIELDS",
    "SWITCH_ALLOWED",
    "EspHomeManager",
    "EspHomeNodeSpec",
    "is_fake_ip",
    "parse_esphome_yaml",
    "scan_yaml_dir",
]
