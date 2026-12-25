"""HA WebSocket commands behind the UniHome panel. Shapes follow ``docs/ui.md``.

Every command is admin only (the panel itself is ``require_admin``) except the two
read-only spatial Lovelace card endpoints ``unihome/spatial_stream`` and
``unihome/spatial_history`` (where ``clear=True`` still enforces admin privileges
inside the handler). Admin submodules are
imported lazily on the first invocation of a command in that module while keeping every
command name and ``vol.Schema`` registered upfront at ``async_register_commands(hass)``.
"""
from __future__ import annotations



import inspect
from typing import Any

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
import voluptuous as vol

from .._util import run_blocking
from ..const import CLOUD_REGIONS, DOMAIN
from .common import (
    MAX_DID,
    _LOG,
    _activate_cloud_after_login,
    _fail,
    _need_cloud_flow,
    _need_rt,
    _resolve_masked_secret,
    _runtime,
    _save_gateway_entry,
    make_ws_cmd,
)

__all__ = [
    "BRIDGE_COMMANDS",
    "COMMANDS",
    "MAX_DID",
    "OPTIMIZER_COMMANDS",
    "SMARTCORE_COMMANDS",
    "SPATIAL_COMMANDS",
    "_LOG",
    "_activate_cloud_after_login",
    "_fail",
    "_filters_body",
    "_need_cloud_flow",
    "_need_rt",
    "_resolve_masked_secret",
    "_runtime",
    "_save_gateway_entry",
    "async_register_commands",
    "make_ws_cmd",
    "ws_bridge_overview",
    "ws_central_host_clear",
    "ws_central_host_save",
    "ws_central_ssh_clear",
    "ws_central_ssh_probe",
    "ws_central_ssh_save",
    "ws_cloud_import_xh",
    "ws_cloud_login_poll",
    "ws_cloud_login_start",
    "ws_cloud_logout",
    "ws_cloud_oauth_submit",
    "ws_cloud_xh_accounts",
    "ws_csg_qr_poll",
    "ws_csg_qr_start",
    "ws_csg_sms_login",
    "ws_csg_sms_send",
    "ws_customizes_get",
    "ws_customizes_search",
    "ws_customizes_set",
    "ws_device_extended_detail",
    "ws_device_home_set",
    "ws_devices",
    "ws_display_set",
    "ws_ecosystem_action",
    "ws_ecosystem_curate_apply",
    "ws_ecosystem_curate_plan",
    "ws_ecosystem_curate_rollback",
    "ws_ecosystems",
    "ws_esphome_action",
    "ws_expose_apply",
    "ws_filters_get",
    "ws_filters_preview",
    "ws_filters_set",
    "ws_gateway_control",
    "ws_ha_entity_card_delete",
    "ws_ha_entity_card_save",
    "ws_haier_probe",
    "ws_haier_save",
    "ws_homekit_action",
    "ws_light_group_delete",
    "ws_light_group_save",
    "ws_log_level_set",
    "ws_logs",
    "ws_migrate_switch_as_x",
    "ws_migration_apply",
    "ws_migration_backup",
    "ws_migration_backups",
    "ws_migration_delete",
    "ws_migration_export",
    "ws_migration_import",
    "ws_migration_restore",
    "ws_migration_scan",
    "ws_path_set",
    "ws_proactive_diagnostics",
    "ws_room_mapping_get",
    "ws_room_mapping_set",
    "ws_root_attach",
    "ws_root_detect",
    "ws_root_execute",
    "ws_root_plan",
    "ws_router_wan_adopt",
    "ws_router_wan_status",
    "ws_settings_get",
    "ws_settings_set",
    "ws_sgcc_save",
    "ws_sgcc_sms_login",
    "ws_sgcc_sms_send",
    "ws_sgcc_status",
    "ws_sgcc_sync",
    "ws_spatial_calibrate",
    "ws_spatial_export_rmm",
    "ws_spatial_floorplan_upload",
    "ws_spatial_history",
    "ws_spatial_hw_sync",
    "ws_spatial_import_rmm",
    "ws_spatial_import_vacuum",
    "ws_spatial_map_delete",
    "ws_spatial_map_save",
    "ws_spatial_radar_delete",
    "ws_spatial_radar_save",
    "ws_spatial_status",
    "ws_spatial_stream",
    "ws_spatial_zone_save",
    "ws_spec_refresh",
    "ws_status",
    "ws_subscribe",
    "ws_system_optimizer_apply",
    "ws_system_optimizer_config",
    "ws_system_optimizer_scan",
]
_SUBMOD_CACHE: dict[str, Any] = {}
_LAZY_STUBS: tuple[Any, ...] | None = None
_CURATE_COMMON_SCHEMA: dict[Any, Any] = {
    vol.Optional("target", default="homekit"): vol.In(("homekit", "google_assistant", "matter_bridge")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("light_group_policy", default="prefer_individual"): vol.In(("prefer_individual", "prefer_group", "keep_both")),
    vol.Optional("include_safety_sensors", default=False): bool,
    vol.Optional("include_climate_sensors", default=False): bool,
    vol.Optional("include_security_domains", default=False): bool,
    vol.Optional("include_cameras", default=False): bool,
    vol.Optional("include_media_players", default=False): bool,
    vol.Optional("include_appliance_switches", default=False): bool,
    vol.Optional("critical_power_guard", default=True): bool,
    vol.Optional("bilingual_aliases", default=True): bool,
    vol.Optional("name_prefix_policy", default=""): str,
    vol.Optional("reset_changed_types", default=False): bool,
}
# (submodule, handler_name, ws_command_type, schema_fields)
_COMMAND_SPECS: tuple[tuple[str, str, str, dict[Any, Any] | None], ...] = (
    ("panel", "ws_devices", "unihome/devices", None),
    ("panel", "ws_device_extended_detail", "unihome/device_extended_detail", {
        vol.Optional("did", default=""): str,
        vol.Optional("entity_id", default=""): str,
    }),
    ("panel", "ws_device_home_set", "unihome/device_home_set", {
        vol.Required("did"): str,
        vol.Optional("home", default=""): vol.Any(str, None),
        vol.Optional("room"): vol.Any(str, None),
    }),
    ("panel", "ws_ha_entity_card_save", "unihome/ha_entity_card_save", {
        vol.Required("entity_id"): str,
        vol.Optional("name"): vol.Any(None, str),
        vol.Optional("room"): vol.Any(None, str),
        vol.Optional("home"): vol.Any(None, str),
    }),
    ("panel", "ws_ha_entity_card_delete", "unihome/ha_entity_card_delete", {
        vol.Required("entity_id"): str,
    }),
    ("panel", "ws_light_group_save", "unihome/light_group_save", {
        vol.Optional("group_id"): vol.Any(str, None),
        vol.Required("name"): str,
        vol.Optional("room"): vol.Any(str, None),
        vol.Optional("home"): vol.Any(str, None),
        vol.Required("entities"): [str],
        vol.Optional("member_dids"): [str],
        vol.Optional("member_did_map"): {str: str},
        vol.Optional("all_mode"): bool,
        vol.Optional("sync_on_off"): bool,
        vol.Optional("hide_members"): bool,
    }),
    ("panel", "ws_light_group_delete", "unihome/light_group_delete", {
        vol.Required("group_id"): str,
    }),
    ("panel", "ws_status", "unihome/status", None),
    ("cloud", "ws_cloud_login_start", "unihome/cloud_login_start", {
        vol.Optional("method"): vol.In(("qr", "oauth")),
        vol.Optional("region"): vol.In(CLOUD_REGIONS),
    }),
    ("cloud", "ws_cloud_login_poll", "unihome/cloud_login_poll", {
        vol.Required("flow_id"): str,
    }),
    ("cloud", "ws_cloud_oauth_submit", "unihome/cloud_oauth_submit", {
        vol.Required("flow_id"): str,
        vol.Required("code_or_url"): str,
        vol.Optional("state"): str,
    }),
    ("cloud", "ws_cloud_xh_accounts", "unihome/cloud_xh_accounts", {}),
    ("cloud", "ws_cloud_logout", "unihome/cloud_logout", {}),
    ("cloud", "ws_cloud_import_xh", "unihome/cloud_import_xh", {
        vol.Required("user_id"): str,
        vol.Required("region"): vol.In(CLOUD_REGIONS),
    }),
    ("gateway", "ws_root_detect", "unihome/root_detect", {
        vol.Required("host"): str,
        vol.Optional("model"): str,
    }),
    ("gateway", "ws_root_attach", "unihome/root_attach", {
        vol.Required("host"): str,
        vol.Optional("model"): str,
    }),
    ("gateway", "ws_root_plan", "unihome/root_plan", {
        vol.Required("host"): str,
        vol.Optional("profile"): object,
    }),
    ("gateway", "ws_root_execute", "unihome/root_execute", {
        vol.Required("plan"): dict,
        vol.Required("confirm"): str,
    }),
    ("panel", "ws_settings_get", "unihome/settings_get", None),
    ("panel", "ws_settings_set", "unihome/settings_set", {vol.Required("options"): dict}),
    ("panel", "ws_logs", "unihome/logs", {vol.Optional("limit"): int}),
    ("panel", "ws_log_level_set", "unihome/log_level_set", {
        vol.Required("level"): vol.In(("DEBUG", "INFO", "WARNING", "ERROR", "RESET")),
        vol.Optional("persist", default=False): bool,
        vol.Optional("limit"): int,
    }),
    ("panel", "ws_subscribe", "unihome/subscribe", None),
    ("panel", "ws_path_set", "unihome/path_set", {
        vol.Required("did"): str,
        vol.Required("path"): vol.Any(str, None),
    }),
    ("panel", "ws_filters_get", "unihome/filters_get", None),
    ("panel", "ws_filters_preview", "unihome/filters_preview", {vol.Required("filters"): dict}),
    ("panel", "ws_filters_set", "unihome/filters_set", {vol.Required("filters"): dict}),
    ("panel", "ws_spec_refresh", "unihome/spec_refresh", {vol.Optional("did"): str}),
    ("panel", "ws_display_set", "unihome/display_set", {
        vol.Required("did"): str,
        vol.Required("key"): str,
        vol.Required("options"): dict,
    }),
    ("gateway", "ws_gateway_control", "unihome/gateway_control", {
        vol.Required("action"): vol.In((
            "pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot",
            "set_auto_recover_mqtt", "recover_mqtt",
        )),
        vol.Optional("gateway"): str,
        vol.Optional("device"): str,
        vol.Optional("seconds"): int,
        vol.Optional("dry_run", default=True): bool,
        vol.Optional("confirm"): str,
        vol.Optional("root_word"): str,
        vol.Optional("enabled"): bool,
    }),
    ("gateway", "ws_central_ssh_probe", "unihome/central_ssh_probe", {
        vol.Required("host"): str,
        vol.Optional("port", default=22): int,
        vol.Optional("lan_port", default=18889): int,
        vol.Optional("user", default="root"): str,
        vol.Optional("key_path", default=""): str,
        vol.Optional("password", default=""): str,
    }),
    ("gateway", "ws_central_ssh_save", "unihome/central_ssh_save", {
        vol.Optional("enabled", default=True): bool,
        vol.Required("host"): str,
        vol.Optional("port", default=22): int,
        vol.Optional("user", default="root"): str,
        vol.Optional("key_path", default=""): str,
        vol.Optional("password"): str,
        vol.Optional("keep_password", default=False): bool,
        vol.Optional("mode", default="ssh_tunnel"): vol.In(("ssh_tunnel", "lan_direct")),
        vol.Optional("remote_port", default=0): int,
        vol.Optional("lan_port", default=18889): int,
        vol.Optional("plaintext", default=True): bool,
    }),
    ("gateway", "ws_central_ssh_clear", "unihome/central_ssh_clear", None),
    ("gateway", "ws_central_host_save", "unihome/central_host_save", {
        vol.Required("host"): str,
        vol.Optional("port", default=18883): int,
        vol.Optional("name"): str,
    }),
    ("gateway", "ws_central_host_clear", "unihome/central_host_clear", {
        vol.Optional("host"): str,
        vol.Optional("retrust", default=False): bool,
    }),
    ("ecosystems", "ws_ecosystems", "unihome/ecosystems", None),
    ("ecosystems", "ws_ecosystem_action", "unihome/ecosystem_action", {
        vol.Required("protocol"): vol.In((
            "thread",
            "zigbee",
            "aqara",
            "matter",
            "homekit",
            "ble",
            "lan_iot",
            "matter_bridge",
            "lan_brands",
            "esphome",
            "video",
        )),
        vol.Required("action"): vol.In((
            "toggle",
            "save",
            "probe",
            "detect",
            "preview",
            "create",
            "update",
            "delete",
            "control",
            "export",
            "google_sync",
            "status",
            "quick_setup",
            "scan",
            "connect_ready",
            "import_ha",
            "hc_oauth_start",
            "hc_oauth_submit",
            "hc_import_profile",
            "hue_pair",
            "g2h_enable",
            "g2h_restore",
            "g2h_ir_led",
            "save_source",
            "delete_source",
            "probe_source",
            "refresh_still",
            "xm_qr_start",
            "xm_qr_poll",
            "xm_pwd_login",
            "xm_verify_2fa",
            "xm_logout",
            "pair_lock",
            "hibernate",
            "archive_save",
            "archive_device_save",
            "archive_sync",
            "archive_list",
            "archive_delete",
            "ble_self_heal",
        )),
        vol.Optional("brand", default=""): str,
        vol.Optional("enabled"): vol.Any(bool, str, None),
        vol.Optional("config", default=dict): dict,
        vol.Optional("bridge_id", default=""): str,
        vol.Optional("bridge_action", default=""): str,
        vol.Optional("target", default="hamh"): str,
        vol.Optional("preset", default="google_safe"): str,
        vol.Optional("areas"): vol.Any(None, [str]),
    }),
    ("ecosystems", "ws_esphome_action", "unihome/esphome_action", {
        vol.Required("action"): vol.In((
            "connect",
            "disconnect",
            "switch",
            "save_config",
            "refresh",
            "ota_update",
            "upgrade_core",
            "scan_nodes",
            "add_node",
            "remove_node",
            "yaml_list",
            "yaml_read",
            "yaml_save",
            "yaml_validate",
            "yaml_delete",
            "scan_proxies",
            "add_proxy",
            "enable_proxy",
            "update_proxy",
            "remove_proxy",
            "test_proxy",
            "mesh_sync_keys",
            "ble_discover_join",
            "ble_discover",
            "ble_self_heal",
            "mesh_rotate_addr",
            "mesh_reconnect_gatt",
            "probe_router_ble",
            "save_router_ble",
            "remove_router_ble",
            "restore_router_ble",
        )),
        vol.Optional("node_id", default=""): str,
        vol.Optional("entity", default="A1.开关"): str,
        vol.Optional("state"): bool,
        vol.Optional("enabled"): bool,
        vol.Optional("control_enabled"): bool,
        vol.Optional("mode"): str,
        vol.Optional("lan_port"): vol.Any(int, None),
        vol.Optional("yaml_dir", default=""): str,
        vol.Optional("idle_ttl_s"): vol.Any(int, float),
        vol.Optional("persistent"): bool,
        vol.Optional("host", default=""): str,
        vol.Optional("port"): vol.Any(int, None),
        vol.Optional("user", default=""): str,
        vol.Optional("key_path", default=""): str,
        vol.Optional("room", default=""): str,
        vol.Optional("name", default=""): str,
        vol.Optional("friendly_name", default=""): str,
        vol.Optional("noise_psk", default=""): str,
        vol.Optional("password", default=""): str,
        vol.Optional("mac", default=""): str,
        vol.Optional("did", default=""): str,
        vol.Optional("proxy_id", default=""): str,
        vol.Optional("config", default=dict): dict,
        vol.Optional("filename", default=""): str,
        vol.Optional("content", default=""): str,
        vol.Optional("template", default=""): str,
        vol.Optional("create_only", default=False): bool,
    }),
    ("ecosystems", "ws_sgcc_status", "unihome/sgcc_status", None),
    ("ecosystems", "ws_sgcc_save", "unihome/sgcc_save", {
        vol.Optional("enabled", default=False): bool,
        vol.Optional("provider"): vol.In(("sgcc", "csg")),
        vol.Optional("account", default=""): str,
        vol.Optional("password", default=""): str,
        vol.Optional("keep_password", default=False): bool,
        vol.Optional("sgcc_session", default=""): str,
        vol.Optional("auth_token", default=""): str,
        vol.Optional("keep_token"): bool,
        vol.Optional("tariff_override", default=""): str,
        vol.Optional("daily_budget"): int,
        vol.Optional("fresh_hours", default=8): int,
    }),
    ("ecosystems", "ws_sgcc_sync", "unihome/sgcc_sync", {vol.Optional("force", default=False): bool}),
    ("ecosystems", "ws_haier_probe", "unihome/haier_probe", {
        vol.Optional("action", default="probe"): vol.In(("probe", "discover", "account_status", "login", "sync", "logout")),
        vol.Optional("host", default=""): str,
        vol.Optional("port", default=56800): int,
        vol.Optional("mac", default=""): str,
        vol.Optional("key", default=""): str,
        vol.Optional("model", default="LHPA200-1.0HU1"): str,
        vol.Optional("username", default=""): str,
        vol.Optional("password", default=""): str,
        vol.Optional("refresh_token", default=""): str,
        vol.Optional("access_token", default=""): str,
        vol.Optional("client_id", default=""): str,
        vol.Optional("app_source", default=""): str,
    }),
    ("ecosystems", "ws_haier_save", "unihome/haier_save", {
        vol.Optional("enabled", default=True): bool,
        vol.Optional("host", default=""): str,
        vol.Optional("delete_host", default=""): str,
        vol.Optional("port", default=56800): int,
        vol.Optional("mac", default=""): str,
        vol.Optional("key", default=""): str,
        vol.Optional("keep_key", default=False): bool,
        vol.Optional("model", default="LHPA200-1.0HU1"): str,
        vol.Optional("name", default=""): str,
        vol.Optional("localkey_version"): vol.Any(int, None),
    }),
    ("panel", "ws_customizes_get", "unihome/customizes_get", None),
    ("panel", "ws_customizes_search", "unihome/customizes_search", {
        vol.Optional("query", default=""): str,
        vol.Optional("limit", default=60): int,
    }),
    ("panel", "ws_customizes_set", "unihome/customizes_set", {vol.Required("customizes"): dict}),
    ("migration", "ws_migration_scan", "unihome/migration_scan", {
        vol.Optional("sources"): vol.Any(None, [str]),
    }),
    ("migration", "ws_migration_backups", "unihome/migration_backups", None),
    ("migration", "ws_migration_backup", "unihome/migration_backup", {
        vol.Optional("plan"): vol.Any(None, dict),
        vol.Optional("tag"): vol.Any(None, str),
        vol.Optional("sources"): vol.Any(None, [str]),
    }),
    ("migration", "ws_migration_apply", "unihome/migration_apply", {
        vol.Optional("plan"): vol.Any(None, dict),
        vol.Optional("sources"): vol.Any(None, [str]),
        vol.Optional("backup", default=True): bool,
        vol.Optional("rename_entity_ids", default=True): bool,
        vol.Optional("copy_metadata", default=True): bool,
        vol.Optional("disable_source_entities", default=True): bool,
        vol.Optional("disable_source_entries", default=False): bool,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("tag"): vol.Any(None, str),
    }),
    ("migration", "ws_migration_restore", "unihome/migration_restore", {vol.Required("backup_id"): str}),
    ("migration", "ws_migration_export", "unihome/migration_export", {vol.Required("backup_id"): str}),
    ("migration", "ws_migration_delete", "unihome/migration_delete", {vol.Required("backup_id"): str}),
    ("migration", "ws_migration_import", "unihome/migration_import", {vol.Required("data"): vol.Any(str, dict)}),
    ("migration", "ws_migrate_switch_as_x", "unihome/migrate_switch_as_x", {
        vol.Optional("dry_run", default=True): bool,
        vol.Optional("entry_ids"): [str],
        vol.Optional("keep_canonical_map"): {str: str},
    }),
    ("ecosystems", "ws_router_wan_status", "unihome/router_wan_status", {}),
    ("ecosystems", "ws_router_wan_adopt", "unihome/router_wan_adopt", {
        vol.Optional("enabled"): bool,
        vol.Optional("host"): str,
        vol.Optional("adopt", default=True): bool,
    }),
    ("ai", "ws_ai_status", "unihome/ai_status", None),
    ("ai", "ws_ai_settings_get", "unihome/ai_settings_get", None),
    ("ai", "ws_ai_settings_set", "unihome/ai_settings_set", {vol.Required("options"): dict}),
    ("ai", "ws_ai_detect", "unihome/ai_detect", None),
    ("ai", "ws_ai_models", "unihome/ai_models", None),
    ("ai", "ws_ai_allow", "unihome/ai_allow", {
        vol.Optional("did"): str,
        vol.Optional("dids"): [str],
        vol.Required("allowed"): bool,
    }),
    ("ai", "ws_ai_plan", "unihome/ai_plan", {
        vol.Required("text"): str,
        vol.Optional("language"): str,
    }),
    ("ai", "ws_ai_run", "unihome/ai_run", {
        vol.Required("plan_id"): str,
        vol.Required("confirm"): bool,
        vol.Optional("indices"): [int],
    }),
    ("ai", "ws_ai_discard", "unihome/ai_discard", {vol.Required("plan_id"): str}),
    ("ai", "ws_ai_audit", "unihome/ai_audit", {vol.Optional("limit"): int}),
    ("ai", "ws_ai_undo", "unihome/ai_undo", {vol.Optional("batch"): int}),
    ("ai", "ws_ai_stop", "unihome/ai_stop", None),
    ("ai", "ws_ai_rules", "unihome/ai_rules", None),
    ("ai", "ws_ai_rule_compile", "unihome/ai_rule_compile", {
        vol.Required("text"): str,
        vol.Optional("language"): str,
    }),
    ("ai", "ws_ai_rule_approve", "unihome/ai_rule_approve", {vol.Required("rule_id"): str}),
    ("ai", "ws_ai_rule_disable", "unihome/ai_rule_disable", {vol.Required("rule_id"): str}),
    ("ai", "ws_ai_rule_delete", "unihome/ai_rule_delete", {vol.Required("rule_id"): str}),
    ("ai", "ws_ai_voice_get", "unihome/ai_voice_get", None),
    ("ai", "ws_ai_voice_set", "unihome/ai_voice_set", {
        vol.Optional("voice"): dict,
        vol.Optional("stt"): dict,
        vol.Optional("tts"): dict,
        vol.Optional("task"): dict,
    }),
    ("ai", "ws_ai_voice_test", "unihome/ai_voice_test", {vol.Optional("target"): str}),
    ("ai", "ws_ai_pipeline_create", "unihome/ai_pipeline_create", {
        vol.Optional("set_preferred", default=False): bool,
    }),
    ("ai", "ws_ai_voice_audit", "unihome/ai_voice_audit", None),
    ("ai", "ws_ai_voice_fix", "unihome/ai_voice_fix", {vol.Optional("items"): list}),
    ("ai", "ws_ai_shortcut_recipes", "unihome/ai_shortcut_recipes", {
        vol.Optional("room"): str,
        vol.Optional("speaker"): str,
    }),
    ("xiaoai", "ws_xiaoai_status", "unihome/xiaoai_status", None),
    ("xiaoai", "ws_xiaoai_speakers", "unihome/xiaoai_speakers", None),
    ("xiaoai", "ws_xiaoai_settings_set", "unihome/xiaoai_settings_set", {
        vol.Optional("enabled"): bool,
        vol.Optional("triggers"): [str],
        vol.Optional("interval_s"): vol.Any(int, float),
        vol.Optional("stop_xiaoai"): bool,
    }),
    ("xiaoai", "ws_xiaoai_speaker_set", "unihome/xiaoai_speaker_set", {
        vol.Required("did"): str,
        vol.Required("enabled"): bool,
    }),
    ("ecosystems", "ws_csg_qr_start", "unihome/csg_qr_start", {
        vol.Optional("channel", default="app"): vol.In(("app", "wechat", "alipay")),
    }),
    ("ecosystems", "ws_csg_qr_poll", "unihome/csg_qr_poll", {vol.Required("login_id"): str}),
    ("ecosystems", "ws_csg_sms_send", "unihome/csg_sms_send", {vol.Required("phone"): str}),
    ("ecosystems", "ws_csg_sms_login", "unihome/csg_sms_login", {
        vol.Required("phone"): str,
        vol.Required("code"): str,
        vol.Optional("password", default=""): str,
    }),
    ("ecosystems", "ws_sgcc_sms_send", "unihome/sgcc_sms_send", {vol.Required("phone"): str}),
    ("ecosystems", "ws_sgcc_sms_login", "unihome/sgcc_sms_login", {
        vol.Required("phone"): str,
        vol.Required("code"): str,
        vol.Optional("code_key", default=""): str,
        vol.Optional("business_type", default=""): str,
    }),
    ("ecosystems", "ws_bridge_overview", "unihome/bridge_overview", None),
    ("ecosystems", "ws_homekit_action", "unihome/homekit_action", {
        vol.Required("action"): vol.In(("reset_accessory", "setup_sheet")),
        vol.Optional("entry_id", default=""): str,
        vol.Optional("entity_ids"): [str],
    }),
    ("ecosystems", "ws_expose_apply", "unihome/expose_apply", {
        vol.Optional("preset", default="unihome_primary_safe"): str,
        vol.Optional("assistants"): [str],
        vol.Optional("entry_id"): str,
        vol.Optional("dry_run", default=False): bool,
    }),
    ("ecosystems", "ws_room_mapping_get", "unihome/room_mapping_get", {}),
    ("ecosystems", "ws_room_mapping_set", "unihome/room_mapping_set", {
        vol.Required("mapping"): dict,
        vol.Optional("google_room_lang"): vol.In(("detected", "zh", "en")),
        vol.Optional("homekit_room_lang"): vol.In(("zh", "en")),
        vol.Optional("matter_room_lang"): vol.In(("ha", "google", "en")),
        vol.Optional("scope", default="all"): vol.In(("all", "homekit", "google_assistant", "matter_bridge")),
    }),
    ("ecosystems", "ws_room_manage", "unihome/room_manage", {
        vol.Required("action"): vol.In(("create_area", "rename_area", "delete_area", "assign_area", "batch_assign")),
        vol.Optional("area_id", default=""): str,
        vol.Optional("name", default=""): str,
        vol.Optional("aliases"): [str],
        vol.Optional("icon", default=""): str,
        vol.Optional("homekit_room", default=""): str,
        vol.Optional("google_room", default=""): str,
        vol.Optional("matter_room", default=""): str,
        vol.Optional("floor_id", default=""): str,
        vol.Optional("entity_ids"): [str],
        vol.Optional("device_ids"): [str],
        vol.Optional("assignments"): list,
        vol.Optional("sync_device", default=True): bool,
        vol.Optional("force", default=False): bool,
    }),
    ("ecosystems", "ws_ecosystem_curate_plan", "unihome/ecosystem_curate_plan", {
        **_CURATE_COMMON_SCHEMA,
        vol.Optional("include_multi_bridge_plan", default=False): bool,
    }),
    ("ecosystems", "ws_ecosystem_curate_apply", "unihome/ecosystem_curate_apply", {
        **_CURATE_COMMON_SCHEMA,
        vol.Optional("dry_run", default=True): bool,
        vol.Optional("overrides", default={}): dict,
        vol.Optional("sync_aliases", default=False): bool,
        vol.Optional("auto_request_sync", default=False): bool,
    }),
    ("ecosystems", "ws_ecosystem_curate_rollback", "unihome/ecosystem_curate_rollback", {
        vol.Required("snapshot_id"): str,
    }),
    ("smartcore", "ws_smartcore_status", "unihome/smartcore_status", None),
    ("smartcore", "ws_smartcore_hap_action", "unihome/smartcore_hap_action", {
        vol.Required("action"): vol.In((
            "scan",
            "takeover",
            "rollback",
            "start",
            "stop",
            "create_bridge",
            "remove_bridge",
            "set_room_bridges",
            "sync_room_bridges",
            "plan_shards",
            "qr",
        )),
        vol.Optional("entry_id", default=""): str,
        vol.Optional("source", default="homeassistant_homekit"): vol.In((
            "homeassistant_homekit",
            "homebridge",
        )),
        vol.Optional("homebridge_dir", default=""): str,
        vol.Optional("bridge_name", default="UniHome SmartCore Bridge"): str,
        vol.Optional("port"): vol.Any(int, None),
        vol.Optional("pincode", default=""): str,
        vol.Optional("bridge_id", default=""): str,
        vol.Optional("room", default=""): str,
        vol.Optional("as_sub_bridge", default=False): bool,
        vol.Optional("enabled"): bool,
        vol.Optional("pause_primary"): vol.Any(bool, None),
    }),
    ("smartcore", "ws_smartcore_matter_action", "unihome/smartcore_matter_action", {
        vol.Required("action"): vol.In((
            "scan_hamh",
            "import_hamh",
            "check_port",
            "start",
            "stop",
            "open_commissioning",
            "revoke_commissioning",
            "remove_fabric",
            "update_filter",
            "qr",
        )),
        vol.Optional("bridge_id", default=""): str,
        vol.Optional("storage_path", default=""): str,
        vol.Optional("port"): vol.Any(int, None),
        vol.Optional("http_port", default=8482): int,
        vol.Optional("timeout_secs", default=300): int,
        vol.Optional("passcode"): vol.Any(int, None),
        vol.Optional("discriminator"): vol.Any(int, None),
        vol.Optional("fabric_index"): vol.Any(int, None),
        vol.Optional("strip_global_ipv6"): vol.Any(bool, None),
        vol.Optional("node_label", default=""): str,
        vol.Optional("filter", default=dict): dict,
    }),
    ("smartcore", "ws_smartcore_gemini_action", "unihome/smartcore_gemini_action", {
        vol.Required("action"): vol.In((
            "status",
            "save",
            "sync_graph",
            "test_fast_intent",
            "command",
            "undo",
        )),
        vol.Optional("config", default=dict): dict,
        vol.Optional("text", default=""): str,
        vol.Optional("lang", default="zh"): str,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("undo_token", default=""): str,
    }),
    ("optimizer", "ws_system_optimizer_scan", "unihome/system_optimizer_scan", None),
    ("optimizer", "ws_system_optimizer_apply", "unihome/system_optimizer_apply", {
        vol.Optional("trim_memory", default=False): bool,
        vol.Optional("purge_deleted_registry", default=False): bool,
        vol.Optional("disable_entry_ids", default=list): [str],
        vol.Optional("enable_entry_ids", default=list): [str],
        vol.Optional("apply_recommended_safe", default=False): bool,
        vol.Optional("adopt_switch_as_x", default=False): bool,
        vol.Optional("adopt_router_wan", default=False): bool,
        vol.Optional("install_stub_domains", default=list): [str],
        vol.Optional("remove_stub_domains", default=list): [str],
        vol.Optional("archive_custom_components", default=list): [str],
    }),
    ("optimizer", "ws_system_optimizer_config", "unihome/system_optimizer_config", {
        vol.Optional("auto_trim_enabled"): bool,
        vol.Optional("trim_interval_hours"): int,
    }),
    ("optimizer", "ws_proactive_diagnostics", "unihome/proactive_diagnostics", {
        vol.Optional("ambient_temp_c"): vol.Any(int, float, None),
    }),
    ("spatial", "ws_spatial_status", "unihome/spatial_status", None),
    ("spatial", "ws_spatial_map_save", "unihome/spatial_map_save", {
        vol.Required("map_id"): str,
        vol.Optional("meta"): vol.Any(dict, None),
        vol.Optional("config"): vol.Any(dict, None),
        vol.Optional("auto_generate_svg", default=False): bool,
        vol.Optional("auto_seed_rooms", default=False): bool,
    }),
    ("spatial", "ws_spatial_map_delete", "unihome/spatial_map_delete", {
        vol.Required("map_id"): str,
    }),
    ("spatial", "ws_spatial_floorplan_upload", "unihome/spatial_floorplan_upload", {
        vol.Required("map_id"): str,
        vol.Required("filename"): str,
        vol.Required("data_b64"): str,
    }),
    ("spatial", "ws_spatial_radar_save", "unihome/spatial_radar_save", {
        vol.Required("radar_name"): str,
        vol.Optional("node", default=dict): dict,
        vol.Optional("binding"): vol.Any(dict, None),
    }),
    ("spatial", "ws_spatial_radar_delete", "unihome/spatial_radar_delete", {
        vol.Required("radar_name"): str,
    }),
    ("spatial", "ws_spatial_zone_save", "unihome/spatial_zone_save", {
        vol.Optional("map_id", default="default"): str,
        vol.Required("zone_type"): str,
        vol.Required("zones"): list,
        vol.Optional("radar_name"): vol.Any(str, None),
    }),
    ("spatial", "ws_spatial_calibrate", "unihome/spatial_calibrate", {
        vol.Required("mode"): vol.In(("ruler", "pose")),
        vol.Optional("map_id", default="default"): str,
        vol.Optional("radar_name"): vol.Any(str, None),
        vol.Optional("x1"): vol.Any(int, float),
        vol.Optional("y1"): vol.Any(int, float),
        vol.Optional("x2"): vol.Any(int, float),
        vol.Optional("y2"): vol.Any(int, float),
        vol.Optional("real_meters"): vol.Any(int, float),
        vol.Optional("pairs", default=list): list,
        vol.Optional("lock_origin", default=False): bool,
        vol.Optional("apply", default=True): bool,
    }),
    ("spatial", "ws_spatial_hw_sync", "unihome/spatial_hw_sync", {
        vol.Required("radar_name"): str,
    }),
    ("spatial", "ws_spatial_import_rmm", "unihome/spatial_import_rmm", {
        vol.Required("config_json"): vol.Any(str, dict),
        vol.Optional("target_map"): vol.Any(str, None),
    }),
    ("spatial", "ws_spatial_import_vacuum", "unihome/spatial_import_vacuum", {
        vol.Optional("map_id", default="default"): str,
        vol.Optional("source_id", default=""): str,
        vol.Optional("vacuum_entity_id", default=""): str,
        vol.Optional("map_entity_id", default=""): str,
        vol.Optional("replace_rooms", default=True): bool,
    }),
    ("spatial", "ws_spatial_export_rmm", "unihome/spatial_export_rmm", None),
    ("spatial", "ws_spatial_history", "unihome/spatial_history", {
        vol.Optional("map_id", default="default"): str,
        vol.Optional("start_ts"): vol.Any(int, float, None),
        vol.Optional("end_ts"): vol.Any(int, float, None),
        vol.Optional("max_points", default=1200): int,
        vol.Optional("clear", default=False): bool,
    }),
    ("spatial", "ws_spatial_stream", "unihome/spatial_stream", None),
)
_EXPORT_TO_SUBMOD: dict[str, str] = {attr: sub for sub, attr, _, _ in _COMMAND_SPECS}
_EXPORT_TO_SUBMOD.update({
    "_filters_body": "panel",
    "AI_COMMANDS": "ai",
    "BRIDGE_COMMANDS": "ecosystems",
    "CSG_COMMANDS": "ecosystems",
    "OPTIMIZER_COMMANDS": "optimizer",
    "SMARTCORE_COMMANDS": "smartcore",
    "SPATIAL_COMMANDS": "spatial",
    "XIAOAI_COMMANDS": "xiaoai",
})


def _import_submod(submod: str) -> Any:
    mod = _SUBMOD_CACHE.get(submod)
    if mod is not None:
        return mod
    if submod == "panel":
        from . import panel as mod
    elif submod == "cloud":
        from . import cloud as mod
    elif submod == "gateway":
        from . import gateway as mod
    elif submod == "ecosystems":
        from . import ecosystems as mod
    elif submod == "migration":
        from . import migration as mod
    elif submod == "ai":
        from . import ai as mod
    elif submod == "smartcore":
        from . import smartcore as mod
    elif submod == "optimizer":
        from . import optimizer as mod
    elif submod == "xiaoai":
        from . import xiaoai as mod
    elif submod == "spatial":
        from . import spatial as mod
    else:
        raise ImportError(f"Unknown ws submodule: {submod}")
    _SUBMOD_CACHE[submod] = mod
    return mod


_NON_ADMIN_WS_CMDS = frozenset({"unihome/spatial_stream", "unihome/spatial_history"})


def _lazy_ws_stub(submod: str, attr_name: str, cmd_type: str, fields: dict[Any, Any] | None) -> Any:
    @make_ws_cmd(cmd_type, fields, is_async=True, require_admin=(cmd_type not in _NON_ADMIN_WS_CMDS))
    async def _stub(hass: HomeAssistant, connection: Any, msg: dict) -> Any:
        mod = _SUBMOD_CACHE.get(submod)
        if mod is None:
            mod = await run_blocking(hass, _import_submod, submod)
        real = getattr(mod, attr_name)
        websocket_api.async_register_command(hass, real)
        target = inspect.unwrap(real)
        if inspect.iscoroutinefunction(target):
            return await target(hass, connection, msg)
        return target(hass, connection, msg)

    _stub.__name__ = attr_name
    _stub.__qualname__ = attr_name
    return _stub


def _build_lazy_stubs() -> tuple[Any, ...]:
    global _LAZY_STUBS
    if _LAZY_STUBS is None:
        _LAZY_STUBS = tuple(
            _lazy_ws_stub(submod, attr, cmd_type, fields)
            for submod, attr, cmd_type, fields in _COMMAND_SPECS
        )
    return _LAZY_STUBS


def __getattr__(name: str) -> Any:
    if name == "COMMANDS":
        cmds = tuple(
            getattr(_import_submod(submod), attr)
            for submod, attr, _, _ in _COMMAND_SPECS
        )
        globals()["COMMANDS"] = cmds
        return cmds
    submod = _EXPORT_TO_SUBMOD.get(name)
    if submod is not None:
        val = getattr(_import_submod(submod), name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    """Register all 106 admin WS command schemas upfront while deferring submodule imports."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("ws_registered"):
        return
    for cmd in _build_lazy_stubs():
        websocket_api.async_register_command(hass, cmd)
    data["ws_registered"] = True
