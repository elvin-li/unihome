"""Panel WebSocket commands for the migration assistant (scan, backup, apply, restore)."""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import run_blocking as _run_blocking
from .._util import update_entry_options
from .common import _fail, make_ws_cmd

_APPLY_LOCKS: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()
_FALLBACK_APPLY_LOCKS: dict[int, asyncio.Lock] = {}


def _apply_lock(hass: Any) -> asyncio.Lock:
    try:
        lock = _APPLY_LOCKS.get(hass)
        if lock is None:
            lock = asyncio.Lock()
            _APPLY_LOCKS[hass] = lock
        return lock
    except TypeError:
        key = id(hass)
        return _FALLBACK_APPLY_LOCKS.setdefault(key, asyncio.Lock())


async def _answer(
    connection: Any,
    msg: dict,
    work: Callable[[], Awaitable[Any]],
    errors: tuple[tuple[type[BaseException], str | None], ...],
    *,
    catch_all: bool = True,
) -> None:
    """Send ``await work()`` as the result, or the first matching ``errors`` code.

    ``errors`` is checked in order like ``except`` clauses; a ``None`` code means the
    exception's own ``code``. Anything else goes to ``_fail`` (or is raised when
    ``catch_all`` is off).
    """
    try:
        res = await work()
    except Exception as err:
        for etype, code in errors:
            if isinstance(err, etype):
                connection.send_error(msg["id"], code or err.code, str(err))
                return
        if not catch_all:
            raise
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], res)


@make_ws_cmd("unihome/migration_scan", {
    vol.Optional("sources"): vol.Any(None, [str]),
}, pass_rt=True)
async def ws_migration_scan(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Scan existing Xiaomi/Aqara integrations and build a UniHome migration plan."""
    from ..migration import MigrationError, async_scan_migration

    await _answer(
        connection, msg, lambda: async_scan_migration(hass, sources=msg.get("sources")),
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
    from ..migration import MigrationError, async_create_backup, async_scan_migration

    async def _work() -> Any:
        plan = msg.get("plan")
        if not isinstance(plan, dict) or not plan:
            plan = await async_scan_migration(hass, sources=msg.get("sources"))
        return await async_create_backup(hass, plan, tag=msg.get("tag"))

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
    from ..migration import MigrationError, MigrationStalePlanError, async_apply_migration, async_scan_migration

    async def _work() -> Any:
        dry_run = bool(msg.get("dry_run", False))
        lock = _apply_lock(hass)

        async def _execute() -> Any:
            plan = msg.get("plan")
            if not isinstance(plan, dict) or not plan:
                plan = await async_scan_migration(hass, sources=msg.get("sources"))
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
            )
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

    await _answer(
        connection, msg, lambda: async_restore_backup(hass, str(msg["backup_id"])),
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

    await _answer(connection, msg, _work, ((MigrationError, "invalid_args"),), catch_all=False)


@make_ws_cmd("unihome/migration_import", {vol.Required("data"): vol.Any(str, dict)}, pass_rt=True)
async def ws_migration_import(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Verify SHA-256 and store an uploaded migration backup JSON payload."""
    from ..migration import MigrationError, import_backup

    raw = msg["data"]
    if isinstance(raw, str) and not raw.lstrip().startswith("{"):
        connection.send_error(msg["id"], "invalid_backup", "data must be a JSON object")
        return
    await _answer(
        connection, msg, lambda: _run_blocking(hass, import_backup, hass, raw),
        ((MigrationError, "invalid_backup"),),
    )
