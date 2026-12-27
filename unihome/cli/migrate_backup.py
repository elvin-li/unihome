"""SHA-256 verified backup codec and storage helpers for UniHome migration."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._common import atomic_write_json, read_json_file

BACKUP_SCHEMA_VERSION = 1
BACKUP_SUBDIR = "unihome_migration"
MAX_AUTO_BACKUPS = 10
_MAX_BACKUP_BYTES = 16 * 1024 * 1024

_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}$")
_LIST_SUMMARY_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}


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


def _summary_row(p: Path, raw: Mapping[str, Any], *, valid: bool, err: str | None) -> dict[str, Any]:
    summary = raw.get("summary") or {}
    return {
        "backup_id": raw.get("backup_id") or p.stem,
        "created_at": raw.get("created_at") or "",
        "tag": raw.get("tag"),
        "sources": list(raw.get("sources") or ()),
        "sha256": raw.get("sha256") or "",
        "entity_count": summary.get("entity_count", 0),
        "device_count": summary.get("device_count", 0),
        "config_entry_count": summary.get("config_entry_count", 0),
        "summary": summary.get("description") or "",
        "valid": valid,
        "error": err,
        "path": str(p),
    }


def _copy_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["sources"] = list(row.get("sources") or ())
    return out


def _prune_old_auto_backups(config_dir: str | Path, keep: int = MAX_AUTO_BACKUPS) -> int:
    bdir = backup_dir_for(config_dir)
    if not bdir.is_dir() or keep <= 0:
        return 0
    rows = [r for r in list_backup_files(config_dir) if r.get("valid") and not r.get("tag")]
    if len(rows) <= keep:
        return 0
    removed = 0
    for r in rows[keep:]:
        path_str = r.get("path")
        if not path_str:
            continue
        p = Path(path_str)
        try:
            p.unlink(missing_ok=True)
            _LIST_SUMMARY_CACHE.pop(str(p), None)
            removed += 1
        except OSError:
            pass
    return removed


def _write_verified_backup(config_dir: str | Path, verified: Mapping[str, Any]) -> Path:
    bid = validate_backup_id(str(verified["backup_id"]))
    path = backup_dir_for(config_dir) / f"{bid}.json"
    atomic_write_json(path, verified)
    _LIST_SUMMARY_CACHE.pop(str(path), None)
    try:
        st = path.stat()
        row = _summary_row(path, verified, valid=True, err=None)
        if len(_LIST_SUMMARY_CACHE) >= 512:
            _LIST_SUMMARY_CACHE.clear()
        _LIST_SUMMARY_CACHE[str(path)] = (int(st.st_mtime_ns), int(st.st_size), row)
    except OSError:
        pass
    return path


def save_backup_file(
    config_dir: str | Path,
    payload: Mapping[str, Any],
    *,
    verify: bool = True,
) -> Path:
    verified = verify_backup_payload(dict(payload)) if verify else dict(payload)
    path = _write_verified_backup(config_dir, verified)
    if not verified.get("tag"):
        _prune_old_auto_backups(config_dir, MAX_AUTO_BACKUPS)
    return path


def _checked_backup_path(config_dir: str | Path, backup_id: str) -> Path:
    bid = validate_backup_id(backup_id)
    bdir = backup_dir_for(config_dir)
    if bdir.is_symlink():
        raise MigrationIntegrityError("Migration backup directory must not be a symlink")
    path = bdir / f"{bid}.json"
    if path.is_symlink():
        raise MigrationIntegrityError(f"Refusing symlinked migration backup: {bid}")
    if bdir.exists() and path.exists() and path.resolve().parent != bdir.resolve():
        raise MigrationIntegrityError(f"Migration backup escaped backup directory: {bid}")
    return path


def load_backup_file(
    config_dir: str | Path,
    backup_id_or_path: str | Path,
    allow_path: bool = True,
) -> dict[str, Any]:
    """Load a verified backup by id (in the backup directory) or, for the CLI, by file path.

    ``allow_path=False`` is for callers that take the id from a remote user (HA websocket and
    services): anything that is not a plain backup id is refused without touching the disk."""
    candidate = Path(str(backup_id_or_path))
    if allow_path and candidate.exists() and not candidate.is_dir():
        if candidate.is_symlink():
            raise MigrationIntegrityError(f"Refusing symlinked migration backup: {candidate}")
        path = candidate
    else:
        path = _checked_backup_path(config_dir, str(backup_id_or_path))
    if not path.is_file():
        raise FileNotFoundError(f"Migration backup not found: {backup_id_or_path}")
    doc = read_json_file(path, error_cls=MigrationIntegrityError, label="backup JSON")
    return verify_backup_payload(doc)


def list_backup_files(config_dir: str | Path) -> list[dict[str, Any]]:
    bdir = backup_dir_for(config_dir)
    if not bdir.is_dir():
        return []
    bdir_resolved = bdir.resolve()
    out: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for p in sorted(bdir.glob("*.json"), reverse=True):
        try:
            if p.is_symlink() or not p.resolve().is_relative_to(bdir_resolved):
                continue
            st = p.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        pkey = str(p)
        seen_paths.add(pkey)
        sig = (int(st.st_mtime_ns), int(st.st_size))
        cached = _LIST_SUMMARY_CACHE.get(pkey)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            out.append(_copy_row(cached[2]))
            continue
        try:
            fd = os.open(p, open_flags)
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode):
                    continue
                if fst.st_size > _MAX_BACKUP_BYTES:
                    raise MigrationIntegrityError(f"Backup file exceeds {_MAX_BACKUP_BYTES} bytes")
                with os.fdopen(fd, "rb") as fh:
                    fd = -1
                    raw_bytes = fh.read(_MAX_BACKUP_BYTES + 1)
            finally:
                if fd >= 0:
                    os.close(fd)
            if len(raw_bytes) > _MAX_BACKUP_BYTES:
                raise MigrationIntegrityError(f"Backup file exceeds {_MAX_BACKUP_BYTES} bytes")
            raw = json.loads(raw_bytes.decode("utf-8"))
            verify_backup_payload(raw)
            valid = True
            err = None
        except OSError:
            continue
        except Exception as exc:
            raw = {}
            valid = False
            err = str(exc)
        if isinstance(raw, dict):
            row = _summary_row(p, raw, valid=valid, err=err)
            if len(_LIST_SUMMARY_CACHE) >= 512:
                _LIST_SUMMARY_CACHE.clear()
            _LIST_SUMMARY_CACHE[pkey] = (sig[0], sig[1], row)
            out.append(_copy_row(row))
    prefix = str(bdir) + "/"
    for stale in [k for k in _LIST_SUMMARY_CACHE if k.startswith(prefix) and k not in seen_paths]:
        _LIST_SUMMARY_CACHE.pop(stale, None)
    out.sort(key=lambda item: (item.get("created_at", ""), item.get("backup_id", "")), reverse=True)
    return out


def delete_backup_file(config_dir: str | Path, backup_id: str) -> bool:
    path = _checked_backup_path(config_dir, backup_id)
    if not path.is_file():
        return False
    path.unlink()
    _LIST_SUMMARY_CACHE.pop(str(path), None)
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
