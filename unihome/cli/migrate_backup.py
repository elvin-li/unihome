"""SHA-256 verified backup codec and storage helpers for UniHome migration."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._common import atomic_write_json, read_json_file

BACKUP_SCHEMA_VERSION = 1
BACKUP_SUBDIR = "unihome_migration"

_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}$")


class MigrationError(Exception):
    """Base error for migration operations."""


class MigrationIntegrityError(MigrationError, ValueError):
    """Raised when a migration backup fails integrity or schema validation."""


class MigrationStalePlanError(MigrationError):
    """Raised when a migration plan no longer matches live HA sources or identities."""

    code = "stale_plan"


def _canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    clean = {k: v for k, v in payload.items() if k != "sha256"}
    return json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def compute_backup_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def validate_backup_id(backup_id: str) -> str:
    bid = str(backup_id or "").strip()
    if not _BACKUP_ID_RE.match(bid) or ".." in bid or "/" in bid or "\\" in bid:
        raise MigrationIntegrityError(f"Invalid backup_id: {backup_id!r}")
    return bid


def verify_backup_payload(payload: Any) -> dict[str, Any]:
    """Validate structure and SHA-256 checksum of a backup payload."""
    if not isinstance(payload, dict):
        raise MigrationIntegrityError("Backup payload must be a JSON object")
    if payload.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise MigrationIntegrityError(f"Unsupported backup schema_version: {payload.get('schema_version')!r}")
    validate_backup_id(str(payload.get("backup_id") or ""))
    recorded = payload.get("sha256")
    if not isinstance(recorded, str) or len(recorded) != 64:
        raise MigrationIntegrityError("Backup is missing a valid sha256 checksum")
    expected = compute_backup_sha256(payload)
    if not hmac.compare_digest(recorded.lower(), expected.lower()):
        raise MigrationIntegrityError("Backup SHA-256 checksum mismatch (file corrupted or modified)")
    snap = payload.get("snapshot")
    if not isinstance(snap, dict):
        raise MigrationIntegrityError("Backup is missing snapshot data")
    return payload


def backup_dir_for(config_dir: str | Path) -> Path:
    return Path(config_dir) / ".storage" / BACKUP_SUBDIR


def build_backup_payload(
    *,
    sources: Sequence[str],
    entity_snapshots: Sequence[Any],
    device_snapshots: Sequence[Any],
    entry_snapshots: Sequence[Any],
    plan: Mapping[str, Any] | None = None,
    tag: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    backup_id = f"mig_{now.strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(3)}"
    matches = list((plan or {}).get("matches") or [])
    pairs = [
        {
            "source_entity_id": m["source_entity_id"],
            "target_entity_id": m["target_entity_id"],
        }
        for m in matches
    ]
    ent_dicts = [e.to_dict() for e in entity_snapshots]
    dev_dicts = [d.to_dict() for d in device_snapshots]
    entry_dicts = [c.to_dict() for c in entry_snapshots]

    payload: dict[str, Any] = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "backup_id": backup_id,
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "tag": str(tag).strip() if tag else None,
        "sources": list(sources),
        "snapshot": {
            "entity_registry": ent_dicts,
            "device_registry": dev_dicts,
            "config_entries": entry_dicts,
        },
        "summary": {
            "entity_count": len(ent_dicts),
            "device_count": len(dev_dicts),
            "config_entry_count": len(entry_dicts),
            "matched_pairs": pairs,
            "description": (
                f"Snapshot of {len(ent_dicts)} entities, {len(dev_dicts)} devices, "
                f"and {len(entry_dicts)} config entries across {', '.join(sources) or 'none'}."
            ),
        },
    }
    payload["sha256"] = compute_backup_sha256(payload)
    return payload


def _write_verified_backup(config_dir: str | Path, verified: Mapping[str, Any]) -> Path:
    path = backup_dir_for(config_dir) / f"{verified['backup_id']}.json"
    atomic_write_json(path, verified)
    return path


def save_backup_file(config_dir: str | Path, payload: Mapping[str, Any]) -> Path:
    verified = verify_backup_payload(dict(payload))
    return _write_verified_backup(config_dir, verified)


def load_backup_file(
    config_dir: str | Path,
    backup_id_or_path: str | Path,
    allow_path: bool = True,
) -> dict[str, Any]:
    """Load a verified backup by id (in the backup directory) or, for the CLI, by file path.

    ``allow_path=False`` is for callers that take the id from a remote user (HA websocket and
    services): anything that is not a plain backup id is refused without touching the disk."""
    candidate = Path(str(backup_id_or_path))
    if allow_path and candidate.is_file():
        path = candidate
    else:
        bid = validate_backup_id(str(backup_id_or_path))
        path = backup_dir_for(config_dir) / f"{bid}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Migration backup not found: {backup_id_or_path}")
    doc = read_json_file(path, error_cls=MigrationIntegrityError, label="backup JSON")
    return verify_backup_payload(doc)


def list_backup_files(config_dir: str | Path) -> list[dict[str, Any]]:
    bdir = backup_dir_for(config_dir)
    if not bdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(bdir.glob("*.json"), reverse=True):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            verify_backup_payload(raw)
            valid = True
            err = None
        except Exception as exc:
            raw = {}
            valid = False
            err = str(exc)
        if isinstance(raw, dict):
            summary = raw.get("summary") or {}
            out.append({
                "backup_id": raw.get("backup_id") or p.stem,
                "created_at": raw.get("created_at") or "",
                "tag": raw.get("tag"),
                "sources": raw.get("sources") or [],
                "sha256": raw.get("sha256") or "",
                "entity_count": summary.get("entity_count", 0),
                "device_count": summary.get("device_count", 0),
                "config_entry_count": summary.get("config_entry_count", 0),
                "summary": summary.get("description") or "",
                "valid": valid,
                "error": err,
                "path": str(p),
            })
    out.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return out


def delete_backup_file(config_dir: str | Path, backup_id: str) -> bool:
    bid = validate_backup_id(backup_id)
    path = backup_dir_for(config_dir) / f"{bid}.json"
    if not path.is_file():
        return False
    path.unlink()
    return True


def export_backup_file(
    config_dir: str | Path,
    backup_id: str,
    dest_path: str | Path | None = None,
) -> dict[str, Any]:
    payload = load_backup_file(config_dir, backup_id, False)
    if dest_path is not None:
        atomic_write_json(Path(dest_path), payload)
    return payload


def import_backup_file(config_dir: str | Path, data_or_path: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(data_or_path, Mapping):
        doc: Any = dict(data_or_path)
    elif isinstance(data_or_path, Path) or (
        isinstance(data_or_path, str) and not data_or_path.lstrip().startswith("{")
    ):
        p = Path(data_or_path)
        if not p.is_file():
            raise FileNotFoundError(f"Backup import file not found: {p}")
        doc = read_json_file(p, error_cls=MigrationIntegrityError, label="backup JSON")
    else:
        try:
            doc = json.loads(str(data_or_path))
        except ValueError as exc:
            raise MigrationIntegrityError(f"Invalid backup JSON string: {exc}") from exc

    verified = verify_backup_payload(doc)
    _write_verified_backup(config_dir, verified)
    return verified
