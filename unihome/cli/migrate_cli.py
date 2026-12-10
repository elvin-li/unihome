"""CLI parser and command runner for ``unihome migrate``."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ._common import emit_output, format_table
from .migrate_backup import (
    MigrationError,
    MigrationIntegrityError,
    export_backup_file,
    list_backup_files,
)
from .migrate_model import SUPPORTED_SOURCES
from .migrate_offline import (
    offline_apply_migration,
    offline_create_backup,
    offline_restore_backup,
    offline_scan,
)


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
