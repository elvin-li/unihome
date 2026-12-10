"""``unihome migrate`` CLI of the Migration & Rollback Assistant ("切换助理").

The engine is split by concern: ``migrate_model`` (constants, snapshots),
``migrate_match`` (device/entity matching), ``migrate_refs`` (YAML/dashboard
reference scan), ``migrate_plan`` (plan plus apply/restore steps shared with the
HA integration), ``migrate_offline`` (``.storage`` scan/backup/apply/restore) and
``migrate_backup``. Every symbol is re-exported through this module.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._common import atomic_write_json, emit_output, format_table, read_json_file
from .migrate_backup import (
    BACKUP_SCHEMA_VERSION, BACKUP_SUBDIR, MigrationError, MigrationIntegrityError,
    MigrationStalePlanError, backup_dir_for, build_backup_payload, compute_backup_sha256,
    delete_backup_file, export_backup_file, import_backup_file, list_backup_files,
    load_backup_file, save_backup_file, validate_backup_id, verify_backup_payload,
)
from .migrate_match import (
    _add_did_token, _BLE_MAC_PREFIX_RE, _extract_dids_from_token, _GENERIC_PREFIX_ATTR_RE,
    _match_entities_for_devices, _MIOT_ATTR_RE, _MIOT_SIID_PIID_RE, _MIOT_SIID_PROP_PIID_RE,
    _MIOT_SIID_SVC_RE, _record_mac, _score_entity_pair, _UH_KEY_PROP_RE, _UH_KEY_SVC_RE,
    _XH_ACT_RE, _XH_EVT_RE, _XH_PROP_RE, _XH_SVC_RE, extract_device_keys, match_devices,
    parse_source_unique_id, parse_unihome_unique_id,
)
from .migrate_model import (
    _ATTR_CANON, _canon_attr, ConfigEntrySnapshot, DeviceSnapshot, EntitySnapshot,
    is_parked_backup_entity_id, _MAC_STRIP_RE, _NON_ALNUM_RE, normalize_mac, _normalize_text,
    SnapshotBuckets, strip_migrated_backup_suffix, SUPPORTED_SOURCES, TARGET_DOMAIN,
)
if TYPE_CHECKING:
    from .migrate_cli import _fmt_backups, _fmt_scan, register_parser, run_migrate
    from .migrate_offline import (
        _find_offline_entity_row, _get_offline_occupant, _index_entity_rows,
        _load_offline_snapshots, _name_map, _park_entity_row, _plan_from_snapshots,
        _read_core_registries, _read_storage_doc, _read_storage_optional, _reassign_entity_id,
        _restore_indexed_rows, _rows_by, _write_offline_registries, offline_apply_migration,
        offline_create_backup, offline_restore_backup, offline_scan,
    )
from .migrate_plan import (
    _collect_affected_snapshots, assemble_migration_plan, assert_plan_entries_current,
    build_apply_result, build_device_metadata_patch, build_dry_run_result,
    build_entity_metadata_patch, build_restore_result, build_snapshot_identities,
    classify_match_action, classify_matches, locate_match, next_parked_entity_id,
    occupied_conflict, restore_order, validate_match_record, validate_plan_sources,
)
from .migrate_refs import (
    _collect_scan_files, _ENTITY_ID_RE, _HEX32_RE, _infer_scan_kind, _MAX_SCAN_FILE_BYTES,
    _read_text_checked, _record_regex_counts, _YAML_INCLUDE_RE, evaluate_references_for_options,
    scan_references, scan_references_report,
)

# The engine lives in the migrate_* modules; this module re-exports every symbol.
__all__ = [
    "BACKUP_SCHEMA_VERSION",
    "BACKUP_SUBDIR",
    "SUPPORTED_SOURCES",
    "TARGET_DOMAIN",
    "_ATTR_CANON",
    "_BLE_MAC_PREFIX_RE",
    "_ENTITY_ID_RE",
    "_GENERIC_PREFIX_ATTR_RE",
    "_HEX32_RE",
    "_MAC_STRIP_RE",
    "_MAX_SCAN_FILE_BYTES",
    "_MIOT_ATTR_RE",
    "_MIOT_SIID_PIID_RE",
    "_MIOT_SIID_PROP_PIID_RE",
    "_MIOT_SIID_SVC_RE",
    "_NON_ALNUM_RE",
    "_UH_KEY_PROP_RE",
    "_UH_KEY_SVC_RE",
    "_XH_ACT_RE",
    "_XH_EVT_RE",
    "_XH_PROP_RE",
    "_XH_SVC_RE",
    "_YAML_INCLUDE_RE",
    "ConfigEntrySnapshot",
    "DeviceSnapshot",
    "EntitySnapshot",
    "MigrationError",
    "MigrationIntegrityError",
    "MigrationStalePlanError",
    "SnapshotBuckets",
    "_add_did_token",
    "_canon_attr",
    "_collect_affected_snapshots",
    "_collect_scan_files",
    "_extract_dids_from_token",
    "_find_offline_entity_row",
    "_fmt_backups",
    "_fmt_scan",
    "_get_offline_occupant",
    "_index_entity_rows",
    "_infer_scan_kind",
    "_load_offline_snapshots",
    "_match_entities_for_devices",
    "_name_map",
    "_normalize_text",
    "_park_entity_row",
    "_plan_from_snapshots",
    "_read_core_registries",
    "_read_storage_doc",
    "_read_storage_optional",
    "_read_text_checked",
    "_reassign_entity_id",
    "_record_mac",
    "_record_regex_counts",
    "_restore_indexed_rows",
    "_rows_by",
    "_score_entity_pair",
    "_write_offline_registries",
    "assemble_migration_plan",
    "assert_plan_entries_current",
    "atomic_write_json",
    "backup_dir_for",
    "build_apply_result",
    "build_backup_payload",
    "build_device_metadata_patch",
    "build_dry_run_result",
    "build_entity_metadata_patch",
    "build_restore_result",
    "build_snapshot_identities",
    "classify_match_action",
    "classify_matches",
    "compute_backup_sha256",
    "delete_backup_file",
    "emit_output",
    "evaluate_references_for_options",
    "export_backup_file",
    "extract_device_keys",
    "format_table",
    "import_backup_file",
    "is_parked_backup_entity_id",
    "list_backup_files",
    "load_backup_file",
    "locate_match",
    "match_devices",
    "next_parked_entity_id",
    "normalize_mac",
    "occupied_conflict",
    "offline_apply_migration",
    "offline_create_backup",
    "offline_restore_backup",
    "offline_scan",
    "parse_source_unique_id",
    "parse_unihome_unique_id",
    "read_json_file",
    "register_parser",
    "restore_order",
    "run_migrate",
    "save_backup_file",
    "scan_references",
    "scan_references_report",
    "strip_migrated_backup_suffix",
    "validate_backup_id",
    "validate_match_record",
    "validate_plan_sources",
    "verify_backup_payload",
]

_OFFLINE_EXPORTS = frozenset({
    "_find_offline_entity_row",
    "_get_offline_occupant",
    "_index_entity_rows",
    "_load_offline_snapshots",
    "_name_map",
    "_park_entity_row",
    "_plan_from_snapshots",
    "_read_core_registries",
    "_read_storage_doc",
    "_read_storage_optional",
    "_reassign_entity_id",
    "_restore_indexed_rows",
    "_rows_by",
    "_write_offline_registries",
    "offline_apply_migration",
    "offline_create_backup",
    "offline_restore_backup",
    "offline_scan",
})

_CLI_EXPORTS = frozenset({
    "_fmt_backups",
    "_fmt_scan",
    "register_parser",
    "run_migrate",
})


def __getattr__(name: str) -> Any:
    if name in _OFFLINE_EXPORTS:
        from . import migrate_offline

        val = getattr(migrate_offline, name)
        globals()[name] = val
        return val
    if name in _CLI_EXPORTS:
        from . import migrate_cli

        val = getattr(migrate_cli, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
