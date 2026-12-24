# ruff: noqa: E402, F401, F811, F821, F822
"""Panel WebSocket commands for other ecosystems: overview, ESPHome, SGCC and Haier."""

from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import math
from pathlib import Path
import sys
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import accepts_kw, ha_config_dir, maybe_await, run_blocking, update_entry_options
from ..core.redact import scrub
from ..core.stack_adapter import central_ssh_known_hosts
from ..ecosystems.payload import find_mesh_pool_and_transport as _find_mesh_pool_and_transport
from .common import _answer, _fail, _is_valid_port, _LOG, _resolve_masked_secret, make_ws_cmd

if TYPE_CHECKING:
    from unihome.ble.router_ssh_proxy import RouterBleProxyConfig
_load_split_part('_ecosystems_part_1', globals())
_load_split_part('_ecosystems_part_2', globals())
_load_split_part('_ecosystems_part_3', globals())
_load_split_part('_ecosystems_part_4', globals())
_load_split_part('_ecosystems_part_5', globals())


CSG_COMMANDS = (ws_csg_qr_start, ws_csg_qr_poll, ws_csg_sms_send, ws_csg_sms_login, ws_sgcc_sms_send, ws_sgcc_sms_login)


@make_ws_cmd("unihome/bridge_overview", pass_rt=True)
async def ws_bridge_overview(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return unified HomeKit Bridges, Matter Bridge, HA exposure, and cross-bridge overlaps."""
    from ..ecosystems.bridges import async_bridge_overview

    await _answer(connection, msg, lambda: async_bridge_overview(hass, rt.entry))


@make_ws_cmd("unihome/homekit_action", {
    vol.Required("action"): vol.In(("reset_accessory", "setup_sheet")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("entity_ids"): [str],
}, pass_rt=True)
async def ws_homekit_action(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Run an Apple HomeKit bridge helper action (reset_accessory or setup_sheet)."""
    from ..ecosystems.bridges import async_homekit_action

    await _answer(
        connection,
        msg,
        lambda: async_homekit_action(
            hass,
            str(msg["action"]),
            entry_id=str(msg.get("entry_id") or ""),
            entity_ids=msg.get("entity_ids"),
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/expose_apply", {
    vol.Optional("preset", default="unihome_primary_safe"): str,
    vol.Optional("assistants"): [str],
    vol.Optional("entry_id"): str,
    vol.Optional("dry_run", default=False): bool,
}, pass_rt=True)
async def ws_expose_apply(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Apply safe assistant exposure preset without auto-exposing locks/alarms/config."""
    from ..ecosystems.bridges import async_apply_exposure_preset

    await _answer(
        connection,
        msg,
        lambda: async_apply_exposure_preset(
            hass,
            preset=str(msg.get("preset") or "unihome_primary_safe"),
            assistants=msg.get("assistants"),
            entry_id=msg.get("entry_id"),
            dry_run=bool(msg.get("dry_run", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


def _curate_options_from_msg(msg: dict[str, Any]) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    for key in (
        "target",
        "entry_id",
        "light_group_policy",
        "include_safety_sensors",
        "include_climate_sensors",
        "include_security_domains",
        "include_cameras",
        "include_media_players",
        "include_appliance_switches",
        "critical_power_guard",
        "bilingual_aliases",
        "name_prefix_policy",
        "reset_changed_types",
    ):
        if key in msg and msg[key] is not None:
            opts[key] = msg[key]
    return opts


@make_ws_cmd("unihome/room_mapping_get", {})
async def ws_room_mapping_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return Step 0 HA room hygiene audit and cross-ecosystem room mapping table."""
    from ..ecosystems.curator import async_get_room_mapping

    await _answer(connection, msg, lambda: async_get_room_mapping(hass))


@make_ws_cmd("unihome/room_mapping_set", {
    vol.Required("mapping"): dict,
    vol.Optional("google_room_lang"): vol.In(("detected", "zh", "en")),
    vol.Optional("homekit_room_lang"): vol.In(("zh", "en")),
    vol.Optional("matter_room_lang"): vol.In(("ha", "google", "en")),
    vol.Optional("scope", default="all"): vol.In(("all", "homekit", "google_assistant", "matter_bridge")),
})
async def ws_room_mapping_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save cross-ecosystem room mapping overrides (all or per-ecosystem scope)."""
    from ..ecosystems.curator import async_set_room_mapping

    raw_map = msg.get("mapping") or {}
    await _answer(
        connection,
        msg,
        lambda: async_set_room_mapping(
            hass,
            raw_map,
            google_room_lang=msg.get("google_room_lang"),
            homekit_room_lang=msg.get("homekit_room_lang"),
            matter_room_lang=msg.get("matter_room_lang"),
            scope=str(msg.get("scope") or "all"),
        ),
    )


@make_ws_cmd("unihome/room_manage", {
    vol.Required("action"): vol.In(("create_area", "rename_area", "delete_area", "assign_area", "batch_assign")),
    vol.Optional("area_id", default=""): str,
    vol.Optional("name", default=""): str,
    vol.Optional("aliases"): [str],
    vol.Optional("icon", default=""): str,
    vol.Optional("homekit_room", default=""): str,
    vol.Optional("google_room", default=""): str,
    vol.Optional("matter_room", default=""): str,
    vol.Optional("floor_id", default=""): str,
    vol.Optional("entity_ids"): [str],
    vol.Optional("device_ids"): [str],
    vol.Optional("assignments"): list,
    vol.Optional("sync_device", default=True): bool,
    vol.Optional("force", default=False): bool,
})
async def ws_room_manage(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Create, rename, delete, or assign HA areas directly from Curator."""
    from ..ecosystems.curator import async_manage_room

    await _answer(
        connection,
        msg,
        lambda: async_manage_room(
            hass,
            str(msg["action"]),
            area_id=msg.get("area_id", ""),
            name=msg.get("name", ""),
            aliases=msg.get("aliases"),
            icon=msg.get("icon", ""),
            homekit_room=msg.get("homekit_room", ""),
            google_room=msg.get("google_room", ""),
            matter_room=msg.get("matter_room", ""),
            floor_id=msg.get("floor_id", ""),
            entity_ids=msg.get("entity_ids") or (),
            device_ids=msg.get("device_ids") or (),
            assignments=msg.get("assignments") or (),
            sync_device=bool(msg.get("sync_device", True)),
            force=bool(msg.get("force", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


_CURATE_COMMON_SCHEMA: dict[Any, Any] = {
    vol.Optional("target", default="homekit"): vol.In(("homekit", "google_assistant", "matter_bridge")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("light_group_policy", default="prefer_individual"): vol.In(("prefer_individual", "prefer_group", "keep_both")),
    vol.Optional("include_safety_sensors", default=False): bool,
    vol.Optional("include_climate_sensors", default=False): bool,
    vol.Optional("include_security_domains", default=False): bool,
    vol.Optional("include_cameras", default=False): bool,
    vol.Optional("include_media_players", default=False): bool,
    vol.Optional("include_appliance_switches", default=False): bool,
    vol.Optional("critical_power_guard", default=True): bool,
    vol.Optional("bilingual_aliases", default=True): bool,
    vol.Optional("name_prefix_policy", default=""): str,
    vol.Optional("reset_changed_types", default=False): bool,
}


@make_ws_cmd("unihome/ecosystem_curate_plan", {
    **_CURATE_COMMON_SCHEMA,
    vol.Optional("include_multi_bridge_plan", default=False): bool,
}, pass_rt=True)
async def ws_ecosystem_curate_plan(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Preview curated entities, quotas, room mappings, and warnings for one ecosystem."""
    from ..ecosystems.curator import async_curate_plan

    target = str(msg.get("target") or "homekit")
    opts = _curate_options_from_msg(msg)
    include_mb = bool(msg.get("include_multi_bridge_plan", False))
    await _answer(
        connection,
        msg,
        lambda: async_curate_plan(
            hass,
            target,
            entry=rt.entry,
            options=opts,
            include_multi_bridge_plan=include_mb,
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/ecosystem_curate_apply", {
    **_CURATE_COMMON_SCHEMA,
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("overrides", default={}): dict,
    vol.Optional("sync_aliases", default=False): bool,
    vol.Optional("auto_request_sync", default=False): bool,
}, pass_rt=True)
async def ws_ecosystem_curate_apply(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Dry-run or apply curated whitelist/config to HomeKit, Google Assistant, or Matter Bridge."""
    from ..ecosystems.curator import async_curate_apply

    target = str(msg.get("target") or "homekit")
    opts = _curate_options_from_msg(msg)
    await _answer(
        connection,
        msg,
        lambda: async_curate_apply(
            hass,
            target,
            entry=rt.entry,
            options=opts,
            dry_run=bool(msg.get("dry_run", True)),
            overrides=msg.get("overrides") or {},
            sync_aliases=bool(msg.get("sync_aliases", False)),
            auto_request_sync=bool(msg.get("auto_request_sync", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/ecosystem_curate_rollback", {
    vol.Required("snapshot_id"): str,
}, pass_rt=True)
async def ws_ecosystem_curate_rollback(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Restore a previously saved ecosystem curation snapshot."""
    from ..ecosystems.curator import async_curate_rollback

    snapshot_id = str(msg.get("snapshot_id") or "").strip()
    await _answer(
        connection,
        msg,
        lambda: async_curate_rollback(hass, snapshot_id, entry=rt.entry),
        ((ValueError, "invalid_args"),),
    )


BRIDGE_COMMANDS = (
    ws_bridge_overview,
    ws_homekit_action,
    ws_expose_apply,
    ws_room_mapping_get,
    ws_room_mapping_set,
    ws_room_manage,
    ws_ecosystem_curate_plan,
    ws_ecosystem_curate_apply,
    ws_ecosystem_curate_rollback,
)


@make_ws_cmd("unihome/haier_probe", {
    vol.Optional("action", default="probe"): vol.In(("probe", "discover", "account_status", "login", "sync", "logout")),
    vol.Optional("host", default=""): str,
    vol.Optional("port", default=56800): int,
    vol.Optional("mac", default=""): str,
    vol.Optional("key", default=""): str,
    vol.Optional("model", default="LHPA200-1.0HU1"): str,
    vol.Optional("username", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("refresh_token", default=""): str,
    vol.Optional("access_token", default=""): str,
    vol.Optional("client_id", default=""): str,
    vol.Optional("app_source", default=""): str,
}, pass_rt=True)
async def ws_haier_probe(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Probe a Haier LAN appliance, sweep UDP 7083, or manage Haier cloud account & sync."""
    action = str(msg.get("action") or "probe")
    if action != "probe":
        from unihome.platforms.haier.cloud import HaierCloudError

        from ..ecosystems.haier_cloud import haier_manager

        mgr = haier_manager(hass, rt.entry)
        try:
            if action == "discover":
                connection.send_result(msg["id"], {"ok": True, "discovered": await mgr.async_discover_lan()})
            elif action == "account_status":
                connection.send_result(msg["id"], {"ok": True, "haier_account": await mgr.async_status()})
            elif action == "logout":
                connection.send_result(msg["id"], {"ok": True, "haier_account": await mgr.async_logout()})
            elif action == "login":
                acct = await mgr.async_login(
                    username=str(msg.get("username") or ""),
                    password=str(msg.get("password") or ""),
                    refresh_token=str(msg.get("refresh_token") or ""),
                    access_token=str(msg.get("access_token") or ""),
                    client_id=str(msg.get("client_id") or ""),
                    app_source=str(msg.get("app_source") or ""),
                )
                try:
                    synced = await mgr.async_sync_devices(rt)
                except Exception as sync_err:
                    from ..ecosystems.payload import redact_haier_devices

                    cur_devs = list((rt.option("haier") or {}).get("devices") or ())
                    connection.send_result(
                        msg["id"],
                        {
                            "ok": True,
                            "haier_account": acct,
                            "haier_lan": redact_haier_devices(cur_devs),
                            "discovered": [],
                            "cloud_devices": [],
                            "sync_error": _scrub_err_msg(sync_err),
                            "sync_error_code": getattr(sync_err, "code", type(sync_err).__name__),
                        },
                    )
                else:
                    connection.send_result(msg["id"], {**synced, "haier_account": acct})
            else:
                connection.send_result(msg["id"], await mgr.async_sync_devices(rt))
        except HaierCloudError as err:
            connection.send_error(msg["id"], err.code, _scrub_err_msg(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

    from ..ecosystems.config import _clean_host
    from unihome.platforms.haier import probe_haier_lan

    try:
        host = _clean_host(msg.get("host"), "haier host")
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return
    from ..ecosystems.haier_cloud import resolve_haier_local_key

    stored_key = next(
        (
            resolve_haier_local_key(hass, mac=d.get("mac"), host=d.get("host"), fallback=d.get("key"))
            for d in (rt.option("haier") or {}).get("devices") or []
            if isinstance(d, dict) and d.get("host") == host
        ),
        "",
    )
    raw_key = _resolve_masked_secret(msg.get("key"), stored_key, keep=True)
    await _answer(
        connection,
        msg,
        lambda: probe_haier_lan(
            host=host,
            port=port,
            mac=str(msg.get("mac") or "").strip(),
            key=raw_key,
            model=str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        ),
    )


@make_ws_cmd("unihome/haier_save", {
    vol.Optional("enabled", default=True): bool,
    vol.Optional("host", default=""): str,
    vol.Optional("delete_host", default=""): str,
    vol.Optional("port", default=56800): int,
    vol.Optional("mac", default=""): str,
    vol.Optional("key", default=""): str,
    vol.Optional("keep_key", default=False): bool,
    vol.Optional("model", default="LHPA200-1.0HU1"): str,
    vol.Optional("name", default=""): str,
    vol.Optional("localkey_version"): vol.Any(int, None),
}, pass_rt=True)
def ws_haier_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Save, update, or remove a Haier local LAN appliance without echoing its key."""
    from ..ecosystems import redact_haier_devices
    from ..ecosystems.config import _clean_host

    del_host = str(msg.get("delete_host") or "").strip()
    cur = dict(rt.option("haier") or {})
    devs = [dict(d) for d in (cur.get("devices") or []) if isinstance(d, dict)]
    if del_host:
        next_devs = [d for d in devs if d.get("host") != del_host]
        saved = {"enabled": bool(next_devs) and bool(cur.get("enabled", True)), "devices": next_devs}
        if saved != cur:
            update_entry_options(hass, rt.entry, haier=saved)
        connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(next_devs)})
        return

    try:
        host = _clean_host(msg.get("host"), "haier host")
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return
    from ..ecosystems.haier_cloud import cache_haier_local_key, haier_manager, resolve_haier_local_key

    existing = next((d for d in devs if d.get("host") == host), None)
    existing_secret = (
        resolve_haier_local_key(
            hass, mac=existing.get("mac"), host=existing.get("host"), fallback=existing.get("key")
        )
        if existing is not None
        else ""
    )
    final_key = (
        _resolve_masked_secret(msg.get("key"), existing_secret, keep=bool(msg.get("keep_key")))
        if existing is not None
        else str(msg.get("key") or "")
    )
    mac_val = str(msg.get("mac") or "").strip() or (
        str(existing.get("mac") or "").strip() if existing else ""
    )
    rec = {
        "host": host,
        "port": port,
        "mac": mac_val,
        "key": final_key,
        "model": str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        "name": str(msg.get("name") or "").strip() or (existing.get("name") if existing else ""),
        "enabled": bool(msg.get("enabled", True)),
    }
    vers = msg.get("localkey_version")
    vers_int: int | None = None
    if isinstance(vers, int) and not isinstance(vers, bool):
        rec["localkey_version"] = vers
        vers_int = vers
    elif existing is not None and "localkey_version" in existing:
        rec["localkey_version"] = existing["localkey_version"]
        ev = existing["localkey_version"]
        if isinstance(ev, int) and not isinstance(ev, bool):
            vers_int = ev
    if final_key:
        cache_haier_local_key(hass, mac=mac_val, host=host, key=final_key, vers=vers_int)
        if hasattr(hass, "async_create_task") and getattr(rt, "entry", None) is not None:
            ident_k = mac_val or host
            mgr = haier_manager(hass, rt.entry)
            hass.async_create_task(mgr.async_save_local_keys({ident_k: (final_key, vers_int)}))
    if existing is not None:
        existing.update(rec)
    else:
        devs.append(rec)
    saved = {"enabled": bool(cur.get("enabled", False) or rec["enabled"]), "devices": devs}
    if saved != cur:
        update_entry_options(hass, rt.entry, haier=saved)
    connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(devs)})


@make_ws_cmd("unihome/router_wan_status", {}, pass_rt=True)
async def ws_router_wan_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return current RouterWanCoordinator status and resolved target host."""
    from ..ecosystems.router_wan import resolve_router_wan_host

    opts = getattr(rt.entry, "options", None) or {}
    rw_opt = opts.get("router_wan") if isinstance(opts.get("router_wan"), Mapping) else {}
    coord = getattr(rt, "attached_router_wan", None)
    data = getattr(coord, "data", None) if coord is not None else None
    connection.send_result(msg["id"], {
        "enabled": bool(rw_opt.get("enabled", False)),
        "host": resolve_router_wan_host(rt.entry),
        "running": coord is not None,
        "last_update_success": bool(getattr(coord, "last_update_success", False)) if coord is not None else False,
        "data": dict(data) if isinstance(data, Mapping) else None,
    })


@make_ws_cmd(
    "unihome/router_wan_adopt",
    {
        vol.Optional("enabled"): bool,
        vol.Optional("host"): str,
        vol.Optional("adopt", default=True): bool,
    },
    pass_rt=True,
)
async def ws_router_wan_adopt(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Adopt existing HA ``upnp`` WAN entities and optionally toggle/configure ``router_wan``."""
    from ..ecosystems.router_wan import async_adopt_upnp_router_entities, resolve_router_wan_host

    async def _work() -> dict[str, Any]:
        opts = dict(getattr(rt.entry, "options", None) or {})
        cur_rw = dict(opts["router_wan"]) if isinstance(opts.get("router_wan"), Mapping) else {}
        changed = False
        if "enabled" in msg:
            cur_rw["enabled"] = bool(msg["enabled"])
            changed = True
        if "host" in msg:
            h = str(msg.get("host") or "").strip()
            if h:
                cur_rw["host"] = h
            else:
                cur_rw.pop("host", None)
            changed = True
        if changed:
            update_entry_options(hass, rt.entry, router_wan=cur_rw)
            if cur_rw.get("enabled"):
                ensure = getattr(rt, "async_ensure_router_wan", None)
                if callable(ensure):
                    await ensure()
            else:
                coord = getattr(rt, "attached_router_wan", None)
                if coord is not None:
                    shut = getattr(coord, "async_shutdown", None)
                    if callable(shut):
                        await shut()
                    rt._router_wan = None

        adopted: list[str] = []
        if bool(msg.get("adopt", True)):
            adopted = await async_adopt_upnp_router_entities(hass, rt.entry)
            if adopted and not cur_rw.get("enabled") and "enabled" not in msg:
                cur_rw["enabled"] = True
                update_entry_options(hass, rt.entry, router_wan=cur_rw)
                ensure = getattr(rt, "async_ensure_router_wan", None)
                if callable(ensure):
                    await ensure()

        coord = getattr(rt, "attached_router_wan", None)
        data = getattr(coord, "data", None) if coord is not None else None
        return {
            "adopted": adopted,
            "count": len(adopted),
            "enabled": bool(cur_rw.get("enabled", False)),
            "host": resolve_router_wan_host(rt.entry),
            "running": coord is not None,
            "last_update_success": bool(getattr(coord, "last_update_success", False)) if coord is not None else False,
            "data": dict(data) if isinstance(data, Mapping) else None,
        }

    await _answer(connection, msg, _work)
