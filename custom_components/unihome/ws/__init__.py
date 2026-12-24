# ruff: noqa: E402, F401, F811, F821, F822
"""HA WebSocket commands behind the UniHome panel. Shapes follow ``docs/ui.md``.

Every command is admin only (the panel itself is ``require_admin``) except the two
read-only spatial Lovelace card endpoints ``unihome/spatial_stream`` and
``unihome/spatial_history`` (where ``clear=True`` still enforces admin privileges
inside the handler). Admin submodules are
imported lazily on the first invocation of a command in that module while keeping every
command name and ``vol.Schema`` registered upfront at ``async_register_commands(hass)``.
"""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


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
_load_split_part('___init___part_1', globals())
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
