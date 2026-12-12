"""The modules split out of large files keep every old import path."""

from __future__ import annotations

import importlib

import pytest

# Every top-level name of unihome/cli/migrate_cmd.py before the R10 split.
MIGRATE_CMD_NAMES = """
BACKUP_SCHEMA_VERSION BACKUP_SUBDIR MigrationError MigrationIntegrityError
MigrationStalePlanError backup_dir_for build_backup_payload compute_backup_sha256
delete_backup_file export_backup_file import_backup_file list_backup_files
load_backup_file save_backup_file validate_backup_id verify_backup_payload
SUPPORTED_SOURCES TARGET_DOMAIN _MAC_STRIP_RE _NON_ALNUM_RE _XH_PROP_RE _XH_ACT_RE
_XH_EVT_RE _XH_SVC_RE _MIOT_SIID_PROP_PIID_RE _MIOT_SIID_PIID_RE _MIOT_SIID_SVC_RE
_MIOT_ATTR_RE _BLE_MAC_PREFIX_RE _GENERIC_PREFIX_ATTR_RE _UH_KEY_PROP_RE _UH_KEY_SVC_RE
_ENTITY_ID_RE _HEX32_RE _YAML_INCLUDE_RE _MAX_SCAN_FILE_BYTES _ATTR_CANON DeviceSnapshot
EntitySnapshot ConfigEntrySnapshot normalize_mac _normalize_text _canon_attr
_add_did_token _extract_dids_from_token extract_device_keys match_devices
parse_source_unique_id parse_unihome_unique_id _score_entity_pair
_match_entities_for_devices _read_text_checked _infer_scan_kind _collect_scan_files
evaluate_references_for_options _record_regex_counts scan_references_report
scan_references _read_storage_doc _read_storage_optional _load_offline_snapshots
assemble_migration_plan _collect_affected_snapshots next_parked_entity_id
_plan_from_snapshots _write_offline_registries offline_scan offline_create_backup
_find_offline_entity_row _get_offline_occupant validate_plan_sources
validate_match_record classify_match_action build_dry_run_result
build_snapshot_identities assert_plan_entries_current classify_matches locate_match
build_apply_result restore_order occupied_conflict build_restore_result
offline_apply_migration offline_restore_backup register_parser _fmt_scan _fmt_backups
run_migrate
atomic_write_json format_table read_json_file
""".split()


@pytest.mark.parametrize("name", MIGRATE_CMD_NAMES)
def test_migrate_cmd_keeps_old_names(name):
    mod = importlib.import_module("unihome.cli.migrate_cmd")
    assert hasattr(mod, name), name


def test_migrate_cmd_reexports_are_the_same_objects():
    from unihome.cli import (
        migrate_cmd,
        migrate_match,
        migrate_model,
        migrate_offline,
        migrate_plan,
        migrate_refs,
    )

    for sub in (migrate_model, migrate_match, migrate_refs, migrate_plan, migrate_offline):
        for name, value in vars(sub).items():
            if name.startswith("__") or getattr(value, "__module__", sub.__name__) != sub.__name__:
                continue
            if callable(value) or isinstance(value, type):
                assert getattr(migrate_cmd, name) is value, (sub.__name__, name)


# Every top-level name of custom_components/unihome/websocket.py before the R10 split.
WEBSOCKET_NAMES = """
_LOG MAX_DID _runtime _need_rt _need_cloud_flow _activate_cloud_after_login
_resolve_masked_secret _save_gateway_entry _fail ws_devices ws_device_home_set ws_status ws_logs ws_subscribe
ws_cloud_login_start ws_cloud_login_poll ws_cloud_oauth_submit ws_cloud_xh_accounts
ws_cloud_logout ws_cloud_import_xh ws_root_detect
ws_root_attach ws_root_plan ws_root_execute ws_settings_get ws_settings_set ws_path_set
_filters_body ws_filters_get ws_filters_preview ws_filters_set ws_spec_refresh
ws_display_set ws_gateway_control ws_central_ssh_probe ws_central_ssh_save
ws_central_ssh_clear ws_central_host_save ws_central_host_clear ws_ecosystems
ws_ecosystem_action ws_esphome_action ws_sgcc_status ws_sgcc_save ws_sgcc_sync
ws_haier_probe ws_haier_save ws_customizes_get ws_customizes_search ws_customizes_set
ws_migration_scan ws_migration_backups ws_migration_backup ws_migration_apply
ws_migration_restore ws_migration_export ws_migration_delete ws_migration_import COMMANDS
async_register_commands
""".split()


def test_websocket_keeps_old_names_and_registers_every_command():
    from custom_components.unihome import ws as websocket
    from custom_components.unihome.ws import (
        ai as websocket_ai,
        ecosystems as ws_ecosystems,
        xiaoai as ws_xiaoai,
    )

    for name in WEBSOCKET_NAMES:
        assert hasattr(websocket, name), name
    handlers = [n for n in WEBSOCKET_NAMES if n.startswith("ws_")]
    assert len(handlers) == 48
    own = websocket.COMMANDS[: len(handlers)]
    assert len(set(own)) == len(handlers)
    assert set(own) == {getattr(websocket, n) for n in handlers}
    assert tuple(websocket.COMMANDS[len(handlers):]) == (
        tuple(websocket_ai.AI_COMMANDS)
        + tuple(ws_xiaoai.XIAOAI_COMMANDS)
        + tuple(ws_ecosystems.CSG_COMMANDS)
        + tuple(ws_ecosystems.BRIDGE_COMMANDS)
    )
    assert websocket._LOG.name == "custom_components.unihome.ws"


# Every top-level name of custom_components/unihome/ecosystems.py before the R10 split.
ECOSYSTEMS_NAMES = """
Iterable Mapping Any urlsplit EspHomeManager EspHomeNodeSpec get_esphome_versions
is_fake_ip merge_esphome_specs scan_yaml_dir hub_rows known_hubs MASK ECOSYSTEM_DOMAINS
_CAMERA_BRANDS PROTOCOL_IDS PROTOCOL_DEFAULTS PROTOCOL_ENTRY_DOMAINS _DOMAIN_LABELS
_ZIGBEE_BACKENDS _HOSTNAME_RE _MAX_PROTO_DEVICES _PROBE_TIMEOUT_S _iter_pairs _tri_name
_tri_value _clean_host _clean_url normalize_ecosystems_config validate_protocol_config
apply_aqara_update sync_esphome_specs _match_spec_id _entity_entry_to_summary
_entity_summary _is_z2m_device _dev_mac _dev_record _deviceless_cam_record
_collect_ha_ecosystem_data redact_haier_devices is_esphome_enabled
build_ecosystems_payload _tcp_probe _http_get_probe _aqara_udp_whois async_probe_protocol
_scan_yaml_offload async_sync_esphome_specs async_build_ecosystems_payload
""".split()


def test_ecosystems_keeps_old_names():
    from custom_components.unihome import ecosystems

    for name in ECOSYSTEMS_NAMES:
        assert hasattr(ecosystems, name), name


async def test_ecosystems_patch_points_still_reach_the_async_layer(monkeypatch):
    """Tests and callers patch these names on ecosystems; the code reading them stays there."""
    from custom_components.unihome import ecosystems

    for name in ("get_esphome_versions", "_tcp_probe", "_aqara_udp_whois"):
        user = {
            "get_esphome_versions": ecosystems.async_build_ecosystems_payload,
            "_tcp_probe": ecosystems.async_probe_protocol,
            "_aqara_udp_whois": ecosystems.async_probe_protocol,
        }[name]
        assert user.__module__ == ecosystems.__name__
        assert name in user.__code__.co_names, name
