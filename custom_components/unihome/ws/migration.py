"""Panel WebSocket commands for the migration assistant (scan, backup, apply, restore)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import run_blocking as _run_blocking
from .._util import update_entry_options
from ..const import DOMAIN
from .common import _answer, make_ws_cmd


def _apply_lock(hass: Any) -> asyncio.Lock:
    data = getattr(hass, "data", None)
    if isinstance(data, dict):
        bucket = data.setdefault(DOMAIN, {})
        lock = bucket.get("migration_apply_lock")
        if lock is None:
            lock = asyncio.Lock()
            bucket["migration_apply_lock"] = lock
        return lock
    return asyncio.Lock()


_SCAN_SNAP_TTL_S = 15.0


def _registry_counts(hass: Any) -> tuple[int, int] | None:
    try:
        from homeassistant.helpers import device_registry as dr
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        ents = getattr(ent_reg, "entities", None)
        devs = getattr(dev_reg, "devices", None)
        if ents is not None and devs is not None:
            return len(ents), len(devs)
    except Exception:
        pass
    return None


def _store_scan_snapshot(hass: Any, sources: Any, snap: dict[str, Any]) -> None:
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return
    counts = _registry_counts(hass)
    if counts is None:
        return
    src_key = tuple(sources) if sources else ()
    data.setdefault(DOMAIN, {})["_mig_scan_snap"] = (time.monotonic(), src_key, counts, snap)


def _take_cached_scan_snapshot(hass: Any, sources: Any) -> dict[str, Any] | None:
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return None
    bucket = data.get(DOMAIN)
    cached = bucket.get("_mig_scan_snap") if isinstance(bucket, dict) else None
    if not cached:
        return None
    ts, src_key, counts, snap = cached
    if time.monotonic() - ts > _SCAN_SNAP_TTL_S:
        bucket.pop("_mig_scan_snap", None)
        return None
    req_key = tuple(sources) if sources else ()
    if req_key and src_key != req_key:
        return None
    if _registry_counts(hass) != counts:
        bucket.pop("_mig_scan_snap", None)
        return None
    return snap


def _clear_scan_snapshot(hass: Any) -> None:
    data = getattr(hass, "data", None)
    if isinstance(data, dict) and isinstance(data.get(DOMAIN), dict):
        data[DOMAIN].pop("_mig_scan_snap", None)


@make_ws_cmd("unihome/migration_scan", {
    vol.Optional("sources"): vol.Any(None, [str]),
}, pass_rt=True)
async def ws_migration_scan(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Scan existing Xiaomi/Aqara integrations and build a UniHome migration plan."""
    from ..migration import MigrationError, _async_scan_migration_with_snapshot

    async def _work() -> dict[str, Any]:
        plan, snap = await _async_scan_migration_with_snapshot(hass, sources=msg.get("sources"))
        _store_scan_snapshot(hass, snap.get("sources"), snap)
        return plan

    await _answer(
        connection, msg, _work,
        ((MigrationError, "invalid_args"),),
    )


@make_ws_cmd("unihome/migration_backups", pass_rt=True)
async def ws_migration_backups(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """List SHA-256 verified migration backups."""
    from ..migration import async_list_backups

    res = await async_list_backups(hass)
    connection.send_result(msg["id"], res)


@make_ws_cmd("unihome/migration_backup", {
    vol.Optional("plan"): vol.Any(None, dict),
    vol.Optional("tag"): vol.Any(None, str),
    vol.Optional("sources"): vol.Any(None, [str]),
}, pass_rt=True)
async def ws_migration_backup(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Create and persist a SHA-256 verified migration snapshot."""
    from ..migration import MigrationError, _async_scan_migration_with_snapshot, async_create_backup

    async def _work() -> Any:
        plan = msg.get("plan")
        snap: dict[str, Any] | None = None
        if not isinstance(plan, dict) or not plan:
            plan, snap = await _async_scan_migration_with_snapshot(hass, sources=msg.get("sources"))
            _store_scan_snapshot(hass, snap.get("sources"), snap)
        else:
            snap = _take_cached_scan_snapshot(hass, plan.get("sources") or msg.get("sources"))
        return await async_create_backup(hass, plan, tag=msg.get("tag"), snapshot=snap)

    await _answer(connection, msg, _work, ((MigrationError, "invalid_args"),))


@make_ws_cmd("unihome/migration_apply", {
    vol.Optional("plan"): vol.Any(None, dict),
    vol.Optional("sources"): vol.Any(None, [str]),
    vol.Optional("backup", default=True): bool,
    vol.Optional("rename_entity_ids", default=True): bool,
    vol.Optional("copy_metadata", default=True): bool,
    vol.Optional("disable_source_entities", default=True): bool,
    vol.Optional("disable_source_entries", default=False): bool,
    vol.Optional("dry_run", default=False): bool,
    vol.Optional("tag"): vol.Any(None, str),
}, pass_rt=True)
async def ws_migration_apply(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Preview (dry_run) or apply lossless UniHome migration takeover."""
    from ..migration import (
        MigrationError,
        MigrationStalePlanError,
        _async_scan_migration_with_snapshot,
        async_apply_migration,
    )

    async def _work() -> Any:
        dry_run = bool(msg.get("dry_run", False))
        lock = _apply_lock(hass)

        async def _execute() -> Any:
            plan = msg.get("plan")
            snap: dict[str, Any] | None = None
            if not isinstance(plan, dict) or not plan:
                plan, snap = await _async_scan_migration_with_snapshot(hass, sources=msg.get("sources"))
            else:
                snap = _take_cached_scan_snapshot(hass, plan.get("sources") or msg.get("sources"))
            res = await async_apply_migration(
                hass,
                plan,
                backup=bool(msg.get("backup", True)),
                disable_source_entries=bool(msg.get("disable_source_entries", False)),
                disable_source_entities=bool(msg.get("disable_source_entities", True)),
                rename_entity_ids=bool(msg.get("rename_entity_ids", True)),
                copy_metadata=bool(msg.get("copy_metadata", True)),
                dry_run=dry_run,
                tag=msg.get("tag"),
                sources=msg.get("sources"),
                snapshot=snap,
            )
            if not dry_run:
                _clear_scan_snapshot(hass)
            if not dry_run and isinstance(res, Mapping) and res.get("applied") is True:
                entry = getattr(rt, "entry", None)
                if entry is not None:
                    opts = getattr(entry, "options", None) or {}
                    panel_opt = opts.get("panel")
                    next_panel = dict(panel_opt) if isinstance(panel_opt, Mapping) else {}
                    if not next_panel.get("migration_adapted"):
                        next_panel["migration_adapted"] = True
                        update_entry_options(hass, entry, panel=next_panel)
                push_fn = getattr(rt, "panel_push", None) or getattr(rt, "push", None)
                if callable(push_fn):
                    push_fn("status", rt.status_payload())
            return res

        if dry_run:
            return await _execute()
        async with lock:
            return await _execute()

    if not bool(msg.get("dry_run", False)) and _apply_lock(hass).locked():
        connection.send_error(msg["id"], "busy", "Migration already in progress")
        return

    await _answer(
        connection, msg, _work,
        ((MigrationStalePlanError, None), (MigrationError, "migration_failed")),
    )


@make_ws_cmd("unihome/migration_restore", {vol.Required("backup_id"): str}, pass_rt=True)
async def ws_migration_restore(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Losslessly restore registries and config entries from a verified backup."""
    from ..migration import MigrationError, async_restore_backup

    async def _work() -> Any:
        _clear_scan_snapshot(hass)
        return await async_restore_backup(hass, str(msg["backup_id"]))

    await _answer(
        connection, msg, _work,
        ((FileNotFoundError, "not_found"), (MigrationError, "restore_failed")),
    )


@make_ws_cmd("unihome/migration_export", {vol.Required("backup_id"): str}, pass_rt=True)
async def ws_migration_export(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Verify and return the JSON payload of a stored migration backup."""
    from ..migration import MigrationError, export_backup

    await _answer(
        connection, msg, lambda: _run_blocking(hass, export_backup, hass, str(msg["backup_id"])),
        ((FileNotFoundError, "not_found"), (MigrationError, "invalid_backup")),
    )


@make_ws_cmd("unihome/migration_delete", {vol.Required("backup_id"): str}, pass_rt=True)
async def ws_migration_delete(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Delete a migration backup file."""
    from ..migration import MigrationError, delete_backup

    async def _work() -> dict[str, Any]:
        deleted = await _run_blocking(hass, delete_backup, hass, str(msg["backup_id"]))
        return {"deleted": deleted, "backup_id": str(msg["backup_id"])}

    await _answer(connection, msg, _work, ((MigrationError, "invalid_args"),))


_MAX_BACKUP_IMPORT_BYTES = 16 * 1024 * 1024


@make_ws_cmd("unihome/migration_import", {vol.Required("data"): vol.Any(str, dict)}, pass_rt=True)
async def ws_migration_import(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Verify SHA-256 and store an uploaded migration backup JSON payload."""
    from ..migration import MigrationError, import_backup

    raw = msg["data"]
    if isinstance(raw, str):
        if not raw.lstrip().startswith("{"):
            connection.send_error(msg["id"], "invalid_backup", "data must be a JSON object")
            return
        if len(raw) > _MAX_BACKUP_IMPORT_BYTES or len(raw.encode("utf-8")) > _MAX_BACKUP_IMPORT_BYTES:
            connection.send_error(msg["id"], "invalid_backup", "backup payload exceeds 16MB size limit")
            return

    def _bounded_import() -> dict[str, Any]:
        if isinstance(raw, dict):
            try:
                encoded_len = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
            except (TypeError, ValueError, RecursionError) as exc:
                raise MigrationError(f"Invalid backup payload: {exc}") from exc
            if encoded_len > _MAX_BACKUP_IMPORT_BYTES:
                raise MigrationError("backup payload exceeds 16MB size limit")
        return import_backup(hass, raw)

    await _answer(
        connection,
        msg,
        lambda: _run_blocking(hass, _bounded_import),
        ((MigrationError, "invalid_backup"), (RecursionError, "invalid_backup"), (ValueError, "invalid_backup")),
    )


@make_ws_cmd("unihome/migrate_switch_as_x", {
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("entry_ids"): [str],
    vol.Optional("keep_canonical_map"): {str: str},
}, pass_rt=True)
async def ws_migrate_switch_as_x(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Scan or execute safe in-place migration of ``switch_as_x`` lights into UniHome."""
    from ..migration.switch_as_x import async_migrate_switch_as_x

    dry_run = bool(msg.get("dry_run", True))
    entry_ids = msg.get("entry_ids")
    keep_map = msg.get("keep_canonical_map")

    async def _work() -> dict[str, Any]:
        return await async_migrate_switch_as_x(
            hass,
            rt.entry,
            entry_ids=entry_ids,
            keep_canonical_map=keep_map,
            apply_changes=not dry_run,
        )

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"), (RuntimeError, "migration_failed")))
