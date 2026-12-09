"""``unihome migrate`` CLI of the Migration & Rollback Assistant ("切换助理").

The engine is split by concern: ``migrate_model`` (constants, snapshots),
``migrate_match`` (device/entity matching), ``migrate_refs`` (YAML/dashboard
reference scan), ``migrate_plan`` (plan plus apply/restore steps shared with the
HA integration), ``migrate_offline`` (``.storage`` scan/backup/apply/restore) and
``migrate_backup``. Every symbol is re-exported through this module.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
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
    from .migrate_offline import (
        _find_offline_entity_row, _get_offline_occupant, _load_offline_snapshots, _name_map,
        _park_entity_row, _plan_from_snapshots, _read_core_registries, _read_storage_doc,
        _read_storage_optional, _reassign_entity_id, _restore_indexed_rows, _rows_by,
        _write_offline_registries, offline_apply_migration, offline_create_backup,
        offline_restore_backup, offline_scan,
    )
from .migrate_plan import (
    _collect_affected_snapshots, assemble_migration_plan, assert_plan_entries_current,
    build_apply_result, build_dry_run_result, build_restore_result, build_snapshot_identities,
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
    "build_dry_run_result",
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


def __getattr__(name: str) -> Any:
    if name in _OFFLINE_EXPORTS:
        from . import migrate_offline

        val = getattr(migrate_offline, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def register_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register ``unihome migrate ...`` subcommands."""
    m = subparsers.add_parser(
        "migrate",
        help="scan, back up, apply, or roll back HA migration to UniHome",
    )
    msub = m.add_subparsers(dest="migrate_cmd", required=True)

    def _add_sub(name: str, help_text: str, *, with_sources: bool = False) -> argparse.ArgumentParser:
        sp = msub.add_parser(name, help=help_text)
        sp.add_argument("--ha-config", required=True, help="Home Assistant config directory path")
        sp.add_argument("--json", action="store_true", help="print raw JSON")
        if with_sources:
            sp.add_argument("--sources", nargs="*", choices=SUPPORTED_SOURCES, help="filter source integrations")
        return sp

    _add_sub("scan", "scan HA .storage and YAML/dashboards offline", with_sources=True)

    p_bkp = _add_sub("backup", "create a SHA-256 verified migration backup", with_sources=True)
    p_bkp.add_argument("--tag", help="optional backup tag")
    p_bkp.add_argument("--out", help="optional destination JSON path to export the backup")

    p_apply = _add_sub("apply", "apply migration handover offline to HA .storage", with_sources=True)
    p_apply.add_argument("--dry-run", action="store_true", help="preview changes without writing files")
    p_apply.add_argument("--disable-sources", action="store_true", help="disable source config_entries after handover")
    p_apply.add_argument("--no-disable-entities", action="store_true", help="keep source entities enabled")
    p_apply.add_argument("--no-rename", action="store_true", help="do not rename entity_ids")
    p_apply.add_argument("--no-copy-metadata", action="store_true", help="do not copy name/area/labels/aliases/options")
    p_apply.add_argument("--no-backup", action="store_true", help="skip automatic pre-migration backup")
    p_apply.add_argument("--tag", help="optional backup tag")

    p_res = _add_sub("restore", "lossless rollback from a verified backup")
    p_res.add_argument("--backup", required=True, help="backup_id or path to backup JSON")

    _add_sub("backups", "list available migration backups")


def _fmt_scan(plan: Mapping[str, Any]) -> str:
    c = plan.get("counts") or {}
    lines = [
        f"UniHome Migration Scan ({plan.get('config_dir', '')})",
        f"  Devices : {c.get('matched_devices', 0)} / {c.get('source_devices', 0)} matched",
        f"  Entities: {c.get('matched_entities', 0)} exact, "
        f"{c.get('cross_domain', 0)} cross-domain, "
        f"{c.get('unmatched_entities', 0)} unmatched (of {c.get('source_entities', 0)})",
        f"  Refs    : {c.get('references_total', 0)} found "
        f"({c.get('references_preserved', 0)} preserved, {c.get('references_warn', 0)} warnings)",
    ]
    by_src = plan.get("by_source") or {}
    active = [(k, v) for k, v in by_src.items() if v.get("devices") or v.get("entities")]
    if active:
        lines.append("\nSources:")
        for k, v in active:
            lines.append(
                f"  - {k}: {v['matched_devices']}/{v['devices']} devices, "
                f"{v['exact_matches']} exact / {v['cross_domain']} cross / {v['unmatched']} unmatched"
            )
    if plan.get("warnings"):
        lines.append("\nWarnings:")
        lines.extend(f"  ! {w}" for w in plan["warnings"])
    return "\n".join(lines)


def _fmt_backups(items: Sequence[Mapping[str, Any]]) -> str:
    if not items:
        return "No migration backups found."
    rows = [("BACKUP_ID", "CREATED_AT", "VALID", "ENTITIES", "TAG", "SHA256")]
    rows.extend(
        (
            str(b.get("backup_id") or ""),
            str(b.get("created_at") or ""),
            "yes" if b.get("valid") else "NO",
            str(b.get("entity_count", 0)),
            str(b.get("tag") or "-"),
            str(b.get("sha256") or "")[:12],
        )
        for b in items
    )
    return format_table(rows)


def run_migrate(args: argparse.Namespace) -> int:
    """Execute ``unihome migrate ...`` and return process exit code."""
    from .migrate_offline import (
        offline_apply_migration,
        offline_create_backup,
        offline_restore_backup,
        offline_scan,
    )

    ha_config = Path(args.ha_config)
    if not ha_config.is_dir():
        print(f"error: HA config directory not found: {ha_config}", file=sys.stderr)
        return 2
    sub = args.migrate_cmd
    sources = getattr(args, "sources", None)
    try:
        if sub == "scan":
            res = offline_scan(ha_config, sources)
            emit_output(args.json, res, _fmt_scan(res))
            return 0
        if sub == "backup":
            bkp = offline_create_backup(ha_config, tag=getattr(args, "tag", None), sources=sources)
            if getattr(args, "out", None):
                export_backup_file(ha_config, bkp["backup_id"], args.out)
            emit_output(args.json, bkp, f"Backup created: {bkp['backup_id']} (sha256={bkp['sha256'][:12]}...)")
            return 0
        if sub == "apply":
            res = offline_apply_migration(
                ha_config,
                backup=not getattr(args, "no_backup", False),
                disable_source_entries=bool(getattr(args, "disable_sources", False)),
                disable_source_entities=not getattr(args, "no_disable_entities", False),
                rename_entity_ids=not getattr(args, "no_rename", False),
                copy_metadata=not getattr(args, "no_copy_metadata", False),
                dry_run=bool(getattr(args, "dry_run", False)),
                tag=getattr(args, "tag", None),
                sources=sources,
            )
            summary = (
                f"DRY-RUN: {len(res['entity_handovers'])} handovers, "
                f"{len(res['skipped_cross_domain'])} cross-domain skipped"
                if res.get("dry_run")
                else f"Applied migration: {len(res['handed_over'])} handed over, "
                f"backup={res.get('backup_id') or 'none'}"
            )
            emit_output(args.json, res, summary)
            return 0
        if sub == "restore":
            res = offline_restore_backup(ha_config, args.backup)
            emit_output(
                args.json,
                res,
                f"Restored backup {res['backup_id']}: {len(res['restored_entities'])} entities, "
                f"{len(res['restored_config_entries'])} config entries",
            )
            return 0
        if sub == "backups":
            items = list_backup_files(ha_config)
            emit_output(args.json, items, _fmt_backups(items))
            return 0
    except MigrationIntegrityError as exc:
        print(f"error: integrity check failed: {exc}", file=sys.stderr)
        return 1
    except (MigrationError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2
