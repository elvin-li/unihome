# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import services as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


async def _migrate_takeover(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    sources = call.data.get("sources")
    try:
        plan = await _migration.async_scan_migration(hass, sources=sources)
        res = await _migration.async_apply_migration(
            hass,
            plan,
            backup=bool(call.data.get("backup", True)),
            disable_source_entries=bool(call.data.get("disable_source_entries", False)),
            disable_source_entities=bool(call.data.get("disable_source_entities", True)),
            rename_entity_ids=bool(call.data.get("rename_entity_ids", True)),
            copy_metadata=bool(call.data.get("copy_metadata", True)),
            dry_run=bool(call.data.get("dry_run", True)),
            tag=call.data.get("tag"),
        )
    except _migration.MigrationError as e:
        raise HomeAssistantError(str(e)) from e
    return _jsonable(res)
