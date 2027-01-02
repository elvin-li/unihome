"""Panel WebSocket commands: devices, status, logs, settings, path pins, filters, display."""

from __future__ import annotations



from collections.abc import Mapping
import itertools
import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .._util import accepts_kw as _accepts_kw, run_blocking as _run_blocking
from .._util import update_entry_options
from ..const import LOG_BUFFER, fast_copy
from ..core.redact import scrub
from ..core.settings import (
    SettingsError,
    apply_flat,
    compact_stored_options,
    flat_options,
    hidden_tabs_from_options,
    schema,
)
from .common import MAX_DID, _answer, _fail, make_ws_cmd
def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    n = val if isinstance(val, int) and not isinstance(val, bool) else default
    return max(lo, min(n, hi))
def _valid_device(rt: Any, did: Any) -> bool:
    return isinstance(did, str) and 0 < len(did) <= MAX_DID and rt.hub.device(did) is not None
@make_ws_cmd("unihome/devices", pass_rt=True)
def ws_devices(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], rt.devices_payload())
@make_ws_cmd("unihome/status", pass_rt=True)
def ws_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], rt.status_payload())
_VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
def _effective_log_level() -> str:
    lvl = logging.getLogger("unihome").getEffectiveLevel()
    name = str(logging.getLevelName(lvl) or "").upper()
    return name if name in _VALID_LOG_LEVELS or name == "CRITICAL" else "WARNING"
def _configured_log_level(rt: Any) -> str:
    opt_fn = getattr(rt, "option", None)
    raw = opt_fn("log_level", "warning") if callable(opt_fn) else "warning"
    lvl = str(raw or "warning").strip().upper()
    return lvl if lvl in _VALID_LOG_LEVELS else "WARNING"
def _ble_diag_summary(rt: Any) -> dict[str, Any]:
    """Return compact BLE / Mesh telemetry counters for the Log Panel (zero I/O)."""
    from ..ecosystems.payload import find_mesh_pool_and_transport

    pool, mesh_tr = find_mesh_pool_and_transport(rt)
    adapter = getattr(mesh_tr, "adapter", None) or getattr(pool, "adapter", None) or getattr(rt, "ble_adapter", None)
    if adapter is None:
        stack = getattr(rt, "stack", None)
        transports = getattr(stack, "transports", None)
        t_iter = transports.values() if isinstance(transports, Mapping) else (transports or ())
        for tr in t_iter:
            cand = getattr(tr, "adapter", None)
            if cand is not None and isinstance(getattr(cand, "stats", None), Mapping):
                adapter = cand
                break
    stats = getattr(adapter, "stats", None)
    has_stats = isinstance(stats, Mapping)
    proxies_connected = 0
    conflicts = 0
    if pool is not None:
        raw_px = getattr(pool, "proxies", None)
        px_iter = raw_px.values() if isinstance(raw_px, Mapping) else (raw_px or ())
        for px in px_iter:
            if isinstance(px, Mapping):
                if px.get("connected"):
                    proxies_connected += 1
                if px.get("subscription_conflict"):
                    conflicts += 1
    heard_devices = 0
    vfn = getattr(mesh_tr, "verify_stats", None)
    if callable(vfn):
        try:
            v = vfn()
            if isinstance(v, Mapping):
                heard_devices = int(v.get("heard_devices") or 0)
        except Exception:
            heard_devices = 0
    return {
        "available": bool(has_stats or mesh_tr is not None or pool is not None),
        "frames": int(stats.get("frames", 0)) if has_stats else 0,
        "published": int(stats.get("published", 0)) if has_stats else 0,
        "mesh_messages": int(stats.get("mesh_messages", 0)) if has_stats else 0,
        "no_key": int(stats.get("no_key", 0)) if has_stats else 0,
        "decrypt_failed": int(stats.get("decrypt_failed", 0)) if has_stats else 0,
        "heard_devices": heard_devices,
        "proxies_connected": proxies_connected,
        "conflicts": conflicts,
    }
@make_ws_cmd("unihome/logs", {vol.Optional("limit"): int}, pass_rt=True)
def ws_logs(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    limit = _clamp_int(msg.get("limit"), 200, 1, LOG_BUFFER)
    records = rt.logs.records
    n = len(records)
    connection.send_result(
        msg["id"],
        {
            "lines": list(itertools.islice(records, max(0, n - limit), n)),
            "backend_level": _effective_log_level(),
            "configured_level": _configured_log_level(rt),
            "ble_stats": _ble_diag_summary(rt),
        },
    )
@make_ws_cmd(
    "unihome/log_level_set",
    {
        vol.Required("level"): vol.In(("DEBUG", "INFO", "WARNING", "ERROR", "RESET")),
        vol.Optional("persist", default=False): bool,
        vol.Optional("limit"): int,
    },
    pass_rt=True,
)
def ws_log_level_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Dynamically change runtime log capture level for UniHome loggers without restart."""
    from .. import _apply_log_level

    raw = str(msg.get("level") or "DEBUG").strip().upper()
    target = _configured_log_level(rt) if raw == "RESET" else raw
    _apply_log_level(target)
    if bool(msg.get("persist", False)) and raw != "RESET" and getattr(rt, "entry", None) is not None:
        update_entry_options(hass, rt.entry, log_level=target.lower())
    logging.getLogger("unihome").info("UniHome live log level set to %s", target)
    limit = _clamp_int(msg.get("limit"), 500, 1, LOG_BUFFER)
    records = rt.logs.records
    n = len(records)
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "backend_level": _effective_log_level(),
            "configured_level": _configured_log_level(rt),
            "lines": list(itertools.islice(records, max(0, n - limit), n)),
            "ble_stats": _ble_diag_summary(rt),
        },
    )
@make_ws_cmd("unihome/subscribe", pass_rt=True)
def ws_subscribe(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    @callback
    def _push(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    prev = connection.subscriptions.pop(msg["id"], None)
    if callable(prev):
        prev()
    connection.subscriptions[msg["id"]] = rt.panel_subscribe(_push)
    connection.send_result(msg["id"])
# ------------------------------------------------------------------ settings

@make_ws_cmd("unihome/settings_get", pass_rt=True)
def ws_settings_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    try:
        schema_rows = schema(copy=False)
    except TypeError:
        schema_rows = schema()
    connection.send_result(
        msg["id"],
        {
            "options": flat_options(dict(rt.entry.options)),
            "schema": schema_rows,
            "mode": rt.entry.data.get("mode"),
        },
    )
@make_ws_cmd("unihome/settings_set", {vol.Required("options"): dict}, pass_rt=True)
def ws_settings_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    cur_opts = dict(rt.entry.options)
    cur_flat = flat_options(cur_opts)
    try:
        new = apply_flat(msg.get("options"), cur_opts)
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", scrub(str(e))[:200])
        return
    new_flat = flat_options(new)
    cur_aq = cur_opts.get("aqara")
    cur_ai = cur_opts.get("ai")
    secrets_changed = (
        new.get("ble_bindkeys") != (cur_opts.get("ble_bindkeys") or cur_opts.get("bindkeys") or {})
        or (new.get("aqara") or {}).get("lan_password", "")
        != (cur_aq.get("lan_password", "") if isinstance(cur_aq, dict) else "")
        or (new.get("ai") or {}).get("api_key", "")
        != (cur_ai.get("api_key", "") if isinstance(cur_ai, dict) else "")
    )
    if new_flat != cur_flat or secrets_changed:
        compact = compact_stored_options(new, cur_opts)
        if compact != cur_opts:
            # The entry update listener rebuilds the stack when a stack setting changes.
            hass.config_entries.async_update_entry(rt.entry, options=compact)
    connection.send_result(
        msg["id"],
        {"options": new_flat, "hidden_tabs": hidden_tabs_from_options(new)},
    )
# ------------------------------------------------------------------ path pin

@make_ws_cmd("unihome/path_set", {
    vol.Required("did"): str,
    vol.Required("path"): vol.Any(str, None),
}, pass_rt=True)
def ws_path_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Pin a device to one router path (``path``) or back to automatic choice (``null``)."""
    did, path = msg.get("did"), msg.get("path")
    if not _valid_device(rt, did):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    if path is not None and not isinstance(path, str):
        connection.send_error(msg["id"], "invalid_format", "path must be a path name or null")
        return
    if path:
        route_state_fn = getattr(rt, "_device_route_state", None)
        if callable(route_state_fn):
            paths = route_state_fn(did, rt.hub.device(did))[0]["paths"]
        else:
            state_fn = getattr(rt, "device_state_payload", None) or rt.device_payload
            paths = state_fn(did)["paths"]
        matched = next((p for p in paths if p.get("name") == path), None)
        if matched is None:
            connection.send_error(msg["id"], "invalid_path", "this path cannot reach the device")
            return
        if matched.get("routable") is False:
            connection.send_error(msg["id"], "invalid_path", "this fallback path is managed by Home Assistant")
            return
    if not rt.can_pin():
        connection.send_error(msg["id"], "not_supported", "this UniHome core cannot pin paths yet")
        return
    cur_pins = rt.option("pins") or {}
    pins = {k: v for k, v in cur_pins.items() if k != did}
    if path:
        pins[did] = path
    if pins != dict(cur_pins):
        # "pins" is a live key: the update listener applies it without rebuilding the stack
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["pins"] = dict(pins)
        update_entry_options(hass, rt.entry, pins=pins)
        rt.apply_pins()
    if path and did in (getattr(rt, "pending_pins", None) or {}):
        trs_fn = getattr(rt, "_router_transports", None)
        spawn_fn = getattr(rt, "_spawn", None)
        if callable(trs_fn) and callable(spawn_fn):
            for t_name, t_obj in trs_fn():
                if t_name == path and callable(getattr(t_obj, "probe_device_now", None)):
                    spawn_fn(t_obj.probe_device_now(did, timeout=1.0, attempts=2))
                    break
    mark_fn = getattr(rt, "_mark_dirty", None)
    if callable(mark_fn):
        mark_fn(did, state_only=True)
    connection.send_result(msg["id"], {"did": did, "path": path or None})
# ------------------------------------------------------------------ import filters

def _preview_filters(flt: Any, devs: Any, f: dict[str, Any], *, include_dids: bool) -> dict[str, Any]:
    if _accepts_kw(flt.preview, "include_dids"):
        return flt.preview(devs, f, include_dids=include_dids)
    return flt.preview(devs, f)
def _filters_body(rt: Any, f: dict[str, Any]) -> dict[str, Any]:
    from ..core import filters as flt

    devs = list(rt.hub.devices.values())
    mnames_fn = getattr(rt, "model_names_map", None)
    mnames = (
        mnames_fn(d.model for d in devs if getattr(d, "model", None))
        if callable(mnames_fn)
        else None
    )
    lang_fn = getattr(rt, "_ui_lang", None)
    lang = lang_fn() if callable(lang_fn) else "zh"
    return {
        "filters": f,
        "choices": flt.choices(devs, model_names=mnames, lang=lang),
        "preview": _preview_filters(flt, devs, f, include_dids=False),
    }
@make_ws_cmd("unihome/filters_get", pass_rt=True)
def ws_filters_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Stored filters, the values each picker offers, and how many devices pass now."""
    connection.send_result(msg["id"], _filters_body(rt, rt.filters))
@make_ws_cmd("unihome/filters_preview", {vol.Required("filters"): dict}, pass_rt=True)
def ws_filters_preview(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Matching count for a draft, before saving. Changes nothing."""
    from ..core import filters as flt

    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", scrub(str(e))[:200])
        return
    connection.send_result(msg["id"], flt.preview(rt.hub.devices.values(), f))
@make_ws_cmd("unihome/filters_set", {vol.Required("filters"): dict}, pass_rt=True)
def ws_filters_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Store the filters. ``filters`` is a live key: applied without a reload or HA restart."""
    from ..core import filters as flt

    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", scrub(str(e))[:200])
        return
    update_entry_options(hass, rt.entry, filters=f)
    connection.send_result(
        msg["id"], {"filters": f, "preview": _preview_filters(flt, rt.hub.devices.values(), f, include_dids=False)}
    )
@make_ws_cmd("unihome/spec_refresh", {vol.Optional("did"): str}, pass_rt=True)
async def ws_spec_refresh(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Re-fetch the spec of one device (``did``) or of all devices and rebuild entities."""
    did = msg.get("did")
    if did is not None and not _valid_device(rt, did):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    await _answer(connection, msg, lambda: rt.async_refresh_spec([did] if did else None))
@make_ws_cmd("unihome/display_set", {
    vol.Required("did"): str,
    vol.Required("key"): str,
    vol.Required("options"): dict,
}, pass_rt=True)
def ws_display_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Display options of one entity (binary as text/bool, cover dead zone / reverse).
    ``display`` is a live key: applied without a reload."""
    from ..core import display as disp
    from ..core.stack_adapter import kind_str

    did, key = msg.get("did"), msg.get("key")
    key = key.removesuffix(disp.TEXT_SUFFIX) if isinstance(key, str) else key
    # In "text" mode only the text twin (key + "_text") carries the binary entity's options.
    text_key = f"{key}{disp.TEXT_SUFFIX}"
    if isinstance(did, str):
        find_fn = getattr(rt.manager, "find_desc", None)
        desc = (
            find_fn(did, (key, text_key))
            if callable(find_fn)
            else next((d for d in rt.manager.descs.get(did, ()) if d.key in (key, text_key)), None)
        )
    else:
        desc = None
    if desc is None:
        connection.send_error(msg["id"], "not_found", "unknown entity")
        return
    try:
        body = disp.normalize_one(kind_str(desc.platform), msg.get("options"))
    except disp.DisplayError as e:
        connection.send_error(msg["id"], "invalid_display", scrub(str(e))[:200])
        return
    uid = f"{did}_{key}"
    current = disp.stored(rt.entry.options)
    if body:
        current[uid] = body
    else:
        current.pop(uid, None)
    if len(current) > disp.MAX_ENTRIES:
        connection.send_error(msg["id"], "invalid_display", "too many display options")
        return
    update_entry_options(hass, rt.entry, display=current)
    connection.send_result(msg["id"], {"did": did, "key": key,
                                       "display": disp.effective(kind_str(desc.platform), body)})
@make_ws_cmd("unihome/device_home_set", {
    vol.Required("did"): str,
    vol.Optional("home", default=""): vol.Any(str, None),
    vol.Optional("room"): vol.Any(str, None),
}, pass_rt=True)
def ws_device_home_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Assign or clear the panel home name for a device (``device_homes`` live key)."""
    did = msg.get("did")
    if not isinstance(did, str) or not (0 < len(did) <= MAX_DID):
        connection.send_error(msg["id"], "invalid_format", "invalid device id")
        return
    home = str(msg.get("home") or "").strip()
    if len(home) > 128:
        connection.send_error(msg["id"], "invalid_format", "home name too long")
        return
    raw_cur = rt.option("device_homes")
    cur = {
        str(k).strip(): str(v).strip()
        for k, v in (raw_cur.items() if isinstance(raw_cur, Mapping) else ())
        if str(k).strip() and str(v or "").strip()
    }
    nxt = dict(cur)
    if home:
        nxt[did] = home
    else:
        nxt.pop(did, None)
    if nxt != cur:
        update_entry_options(hass, rt.entry, device_homes=nxt)
    resolve_fn = getattr(rt, "resolve_device_home_for_did", None)
    if callable(resolve_fn):
        room_arg = msg.get("room")
        resolved = resolve_fn(did, room=str(room_arg).strip() if isinstance(room_arg, str) else None)
    else:
        resolved = home
    connection.send_result(msg["id"], {"ok": True, "did": did, "home": resolved or None})
@make_ws_cmd("unihome/light_group_save", {
    vol.Optional("group_id"): vol.Any(str, None),
    vol.Required("name"): str,
    vol.Optional("room"): vol.Any(str, None),
    vol.Optional("home"): vol.Any(str, None),
    vol.Required("entities"): [str],
    vol.Optional("member_dids"): [str],
    vol.Optional("member_did_map"): {str: str},
    vol.Optional("all_mode"): bool,
    vol.Optional("sync_on_off"): bool,
    vol.Optional("hide_members"): bool,
}, pass_rt=True)
def ws_light_group_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Create or update a local UniHome Light Group (``light_groups`` live key)."""
    from ..core.light_groups import (
        _MAX_GROUPS,
        _slug_gid,
        detect_light_group_cycle,
        normalize_light_groups,
        validate_light_group_entities,
    )

    name = str(msg.get("name") or "").strip()[:120]
    if not name:
        connection.send_error(msg["id"], "invalid_format", "灯组名称不能为空")
        return
    entities, ent_err = validate_light_group_entities(msg.get("entities"))
    if ent_err:
        connection.send_error(msg["id"], "invalid_format", scrub(str(ent_err))[:200])
        return

    cur = normalize_light_groups(rt.option("light_groups"))
    raw_id = str(msg.get("group_id") or "").strip().removeprefix("group.uh_")
    if raw_id:
        gid = _slug_gid(raw_id)
    else:
        base_gid = _slug_gid(name, fallback_seed="|".join(entities))
        gid = base_gid
        idx = 2
        while gid in cur:
            gid = f"{base_gid[:42]}_{idx}"
            idx += 1

    if gid not in cur and len(cur) >= _MAX_GROUPS:
        connection.send_error(msg["id"], "invalid_format", "灯组数量已达上限")
        return

    lg_mgr = getattr(rt, "light_groups", None)
    if detect_light_group_cycle(gid, entities, cur, hass=hass, lg_mgr=lg_mgr):
        connection.send_error(msg["id"], "invalid_format", "灯组不能包含自身或形成循环引用")
        return

    member_dids = list(msg.get("member_dids") or ())
    member_did_map: dict[str, str] = {}
    inferred_room = ""
    inferred_home = ""
    resolve_map_fn = getattr(lg_mgr, "resolve_members_meta_map", None) if lg_mgr is not None else None
    if callable(resolve_map_fn):
        member_dids, member_did_map, inferred_room, inferred_home = resolve_map_fn(
            entities,
            explicit_dids=member_dids,
            explicit_did_map=msg.get("member_did_map"),
        )
    elif lg_mgr is not None and callable(getattr(lg_mgr, "resolve_members_meta", None)):
        member_dids, inferred_room, inferred_home = lg_mgr.resolve_members_meta(
            entities, explicit_dids=member_dids
        )
    room_arg = msg.get("room")
    if isinstance(room_arg, str) and room_arg.strip():
        room = room_arg.strip()[:64]
    elif room_arg is None:
        room = (cur.get(gid) or {}).get("room") or inferred_room
    else:
        room = "" if gid in cur else inferred_room

    home_arg = msg.get("home")
    if isinstance(home_arg, str) and home_arg.strip():
        home = home_arg.strip()[:128]
    elif home_arg is None:
        home = (cur.get(gid) or {}).get("home") or inferred_home
    else:
        home = "" if gid in cur else inferred_home

    prev_group = cur.get(gid) or {}
    nxt = dict(cur)
    nxt[gid] = {
        "id": gid,
        "name": name,
        "room": room,
        "home": home,
        "entities": entities,
        "member_dids": member_dids,
        "member_did_map": member_did_map,
        "all_mode": bool(msg["all_mode"] if "all_mode" in msg else prev_group.get("all_mode", False)),
        "sync_on_off": bool(msg["sync_on_off"] if "sync_on_off" in msg else prev_group.get("sync_on_off", False)),
        "hide_members": bool(msg["hide_members"] if "hide_members" in msg else prev_group.get("hide_members", False)),
    }
    norm_next = normalize_light_groups(nxt)
    if gid not in norm_next:
        connection.send_error(msg["id"], "invalid_format", "too many light groups or invalid configuration")
        return
    if isinstance(getattr(rt, "applied_options", None), dict):
        rt.applied_options["light_groups"] = fast_copy(norm_next)
    update_entry_options(hass, rt.entry, light_groups=norm_next)
    if lg_mgr is not None:
        apply_fn = getattr(lg_mgr, "apply_options_if_needed", None) or getattr(lg_mgr, "apply_options", None)
        if callable(apply_fn):
            apply_fn()
    row_fn = getattr(lg_mgr, "panel_device_row", None) if lg_mgr is not None else None
    group_row = row_fn(gid) if callable(row_fn) else None
    if group_row is not None and isinstance(getattr(rt, "_bridged_ha_cache", None), dict):
        rt._bridged_ha_cache[f"group.uh_{gid}"] = group_row
    bump_fn = getattr(rt, "bump_devices_rev", None)
    base_rev, rev = bump_fn() if callable(bump_fn) else (0, 0)
    push_fn = getattr(rt, "panel_push", None)
    if callable(push_fn) and getattr(rt, "_panel_subs", None):
        if group_row is not None:
            push_fn("devices_delta", {"items": [group_row], "base_rev": base_rev, "rev": rev})
        else:
            push_fn("devices", rt.devices_payload())
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "did": f"group.uh_{gid}",
            "group": norm_next[gid],
            **({"device": group_row} if group_row is not None else {}),
            **({"base_rev": base_rev, "rev": rev} if rev else {}),
        },
    )
@make_ws_cmd("unihome/light_group_delete", {
    vol.Required("group_id"): str,
}, pass_rt=True)
def ws_light_group_delete(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Delete a configured UniHome Light Group and prune its HA entity/device."""
    from ..core.light_groups import _slug_gid, normalize_light_groups

    raw_id = str(msg.get("group_id") or "").strip().removeprefix("group.uh_")
    if not raw_id:
        connection.send_error(msg["id"], "invalid_format", "invalid group id")
        return
    cur = normalize_light_groups(rt.option("light_groups"))
    gid = raw_id if raw_id in cur else _slug_gid(raw_id)
    if gid not in cur:
        connection.send_error(msg["id"], "not_found", "unknown light group")
        return
    nxt = {k: v for k, v in cur.items() if k != gid}
    if isinstance(getattr(rt, "applied_options", None), dict):
        rt.applied_options["light_groups"] = fast_copy(nxt)
    update_entry_options(hass, rt.entry, light_groups=nxt)
    lg_mgr = getattr(rt, "light_groups", None)
    if lg_mgr is not None:
        apply_fn = getattr(lg_mgr, "apply_options_if_needed", None) or getattr(lg_mgr, "apply_options", None)
        if callable(apply_fn):
            apply_fn()
    _finish_panel_item_delete(connection, msg["id"], rt, f"group.uh_{gid}", gid)


def _finish_panel_item_delete(
    connection: Any, msg_id: int, rt: Any, did: str, deleted: str
) -> None:
    if isinstance(getattr(rt, "_bridged_ha_cache", None), dict):
        rt._bridged_ha_cache.pop(did, None)
    bump_fn = getattr(rt, "bump_devices_rev", None)
    base_rev, rev = bump_fn() if callable(bump_fn) else (0, 0)
    push_fn = getattr(rt, "panel_push", None)
    if callable(push_fn) and getattr(rt, "_panel_subs", None):
        push_fn(
            "devices_delta",
            {"items": [{"did": did, "removed": True}], "base_rev": base_rev, "rev": rev},
        )
    connection.send_result(msg_id, {"ok": True, "deleted": deleted})


def _device_model_counts(rt: Any) -> dict[str, dict[str, Any]]:
    """Aggregate loaded hub device counts and localized names keyed by model."""
    pname_fn = getattr(rt, "product_name", None)
    by_model: dict[str, dict[str, Any]] = {}
    for info in rt.hub.devices.values():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = by_model.get(model)
        if rec is None:
            pname = pname_fn(model) if callable(pname_fn) else ""
            rec = by_model[model] = {
                "count": 0,
                "name": pname or str(getattr(info, "name", "") or model),
                "urn": getattr(info, "urn", None),
            }
        rec["count"] += 1
    return by_model
@make_ws_cmd("unihome/customizes_get", pass_rt=True)
async def ws_customizes_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return shipped/market model catalogs, loaded models with spec links, and user rules."""
    from unihome.core.customizes.catalog import market_catalog_summary
    from unihome.core.customizes.store import get_user_customizes, load_customizes, shipped_summary
    from unihome.core.spec import spec_page_url

    opt_user = dict(rt.option("customizes") or {})

    def _load() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], Any]:
        u = get_user_customizes() or opt_user
        return shipped_summary(), market_catalog_summary(), u, load_customizes(u)

    try:
        summary, market, user, cz = await _run_blocking(hass, _load)
    except Exception as e:
        _fail(connection, msg, e)
        return
    shipped_models = set(summary["models"])
    user_prefixes = {k.partition(":")[0] for k in user}
    loaded_models = [
        {
            "model": model,
            "name": meta["name"],
            "count": meta["count"],
            "spec_url": (
                spec_page_url(model, meta["urn"])
                or f"https://home.miot-spec.com/spec/{model}"
            ),
            "has_shipped": model in shipped_models or cz.has_model(model),
            "has_user": model in user or model in user_prefixes,
            "effective": cz.model_options(model),
        }
        for model, meta in sorted(_device_model_counts(rt).items())
    ]
    connection.send_result(msg["id"], {
        "shipped": summary,
        "market": market,
        "user": user,
        "loaded_models": loaded_models,
    })


@make_ws_cmd("unihome/customizes_search", {
    vol.Optional("query", default=""): str,
    vol.Optional("limit", default=60): int,
}, pass_rt=True)
async def ws_customizes_search(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Search across the full bundled MIoT market model catalog and shipped/user rules."""
    from unihome.core.customizes.catalog import search_market_models
    from unihome.core.customizes.store import get_user_customizes, shipped_summary

    query = str(msg.get("query") or "")
    limit = _clamp_int(msg.get("limit", 60), 60, 1, 200)
    opt_user = dict(rt.option("customizes") or {})
    loaded = {
        model: {"count": meta["count"], "name": meta["name"]}
        for model, meta in _device_model_counts(rt).items()
    }

    def _search() -> dict[str, Any]:
        u = get_user_customizes() or opt_user
        user_models = {k.partition(":")[0] for k in u}
        sh = shipped_summary()
        return search_market_models(
            query,
            limit=limit,
            shipped_models=sh["models"],
            user_models=user_models,
            loaded=loaded,
        )

    await _answer(connection, msg, lambda: _run_blocking(hass, _search))


@make_ws_cmd("unihome/customizes_set", {vol.Required("customizes"): dict}, pass_rt=True)
async def ws_customizes_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Validate and apply per-model user customizes rules live."""
    raw = msg.get("customizes")
    if not isinstance(raw, dict) or len(raw) > 512:
        connection.send_error(
            msg["id"], "invalid_settings", "customizes must be a mapping (<= 512 entries)"
        )
        return
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or len(key) > 128 or not isinstance(v, dict):
            connection.send_error(
                msg["id"], "invalid_settings", f"invalid customizes rule for {k!r}"
            )
            return
        if v:
            clean[key] = dict(v)
    from unihome.core.customizes.store import get_user_customizes

    cur_customizes = rt.option("customizes") or {}
    if clean == cur_customizes and (get_user_customizes() or {}) == clean:
        rebuilt = 0
    else:
        try:
            rebuilt = await rt.async_apply_customizes(clean)
            update_entry_options(hass, rt.entry, customizes=clean)
        except Exception as e:
            _fail(connection, msg, e)
            return
    connection.send_result(msg["id"], {"ok": True, "user": clean, "rebuilt": rebuilt})


@make_ws_cmd("unihome/device_extended_detail", {
    vol.Optional("did", default=""): str,
    vol.Optional("entity_id", default=""): str,
}, pass_rt=True)
async def ws_device_extended_detail(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return stripped non-recorded device telemetry (RSSI matrix, proxy route, spec summary)."""
    did = str(msg.get("did") or "").strip()[:MAX_DID]
    entity_id = str(msg.get("entity_id") or "").strip()
    if not did and entity_id:
        mgr = getattr(rt, "manager", None)
        objs = getattr(mgr, "objects", None)
        if isinstance(objs, dict):
            for ent in objs.values():
                if getattr(ent, "entity_id", None) == entity_id:
                    did = str(getattr(ent, "did", "") or "")
                    break

    info = None
    if did:
        hub = getattr(rt, "hub", None)
        dev_fn = getattr(hub, "device", None)
        if callable(dev_fn):
            info = dev_fn(did)
        elif isinstance(hub_devs := getattr(hub, "devices", None), dict):
            info = hub_devs.get(did)
        if info is None:
            stack_devs = getattr(getattr(rt, "stack", None), "devices", None)
            if isinstance(stack_devs, dict):
                info = stack_devs.get(did)
    route: dict[str, Any] = {}
    proxy_rssi: dict[str, Any] = {}
    ble_stats: dict[str, Any] = {}
    ble_tr = None
    stack = getattr(rt, "stack", None)
    if stack is not None and hasattr(stack, "transports"):
        trs = stack.transports() if callable(stack.transports) else stack.transports
        tr_items = trs.items() if isinstance(trs, Mapping) else (trs or ())
        for item in tr_items:
            if isinstance(item, tuple) and len(item) == 2:
                kind_key, tr = item
            else:
                tr = item
                kind_key = getattr(tr, "kind", None)
            if kind_key == "ble" or getattr(tr, "_rust_engine", None) is not None:
                ble_tr = tr
                break
    if did:
        route_fn = getattr(rt, "route", None)
        if callable(route_fn):
            r = route_fn(did)
            if isinstance(r, dict) and r:
                route = dict(r)
        if not route and stack is not None:
            best_fn = getattr(stack, "route_of", None)
            if callable(best_fn):
                r = best_fn(did)
                if r is not None:
                    route = {"kind": str(getattr(r, "kind", "") or ""), "ok": bool(getattr(r, "connected", False))}

    if ble_tr is not None:
        rust_stats_fn = getattr(ble_tr, "rust_engine_stats", None)
        if callable(rust_stats_fn):
            raw_stats = rust_stats_fn()
            ble_stats = dict(raw_stats) if isinstance(raw_stats, Mapping) else {}
        mac = str(getattr(info, "mac", "") or "").strip()
        obs_fn = getattr(ble_tr, "proxy_observations_for", None)
        if mac and callable(obs_fn):
            raw_obs = obs_fn(mac)
            proxy_rssi = dict(raw_obs) if isinstance(raw_obs, Mapping) else {}

    spec_summary: dict[str, Any] = {}
    if info is not None:
        spec_summary = {
            "model": str(getattr(info, "model", "") or ""),
            "urn": str(getattr(info, "urn", "") or ""),
            "protocol": str(getattr(info, "protocol", "") or ""),
        }

    connection.send_result(msg["id"], {
        "ok": True,
        "did": did,
        "entity_id": entity_id,
        "route": route,
        "proxy_rssi": proxy_rssi,
        "ble_engine": ble_stats,
        "spec_summary": spec_summary,
    })


@make_ws_cmd("unihome/ha_entity_card_save", {
    vol.Required("entity_id"): str,
    vol.Optional("name"): vol.Any(None, str),
    vol.Optional("room"): vol.Any(None, str),
    vol.Optional("home"): vol.Any(None, str),
}, pass_rt=True)
def ws_ha_entity_card_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Pin an existing Home Assistant entity onto the UniHome Devices panel (Issue #112)."""
    from ..core.ha_entity_cards import (
        HA_ENTITY_DID_PREFIX,
        MAX_HA_ENTITY_CARDS,
        build_ha_entity_card_row,
        normalize_ha_entity_cards,
        normalize_ha_entity_id,
    )

    eid = normalize_ha_entity_id(msg.get("entity_id"))
    if not eid:
        connection.send_error(msg["id"], "invalid_format", "invalid or unsupported HA entity_id")
        return

    mgr = getattr(rt, "manager", None)
    objs = getattr(mgr, "objects", None)
    if isinstance(objs, Mapping):
        for ent in objs.values():
            if str(getattr(ent, "entity_id", "") or "").strip().lower() == eid:
                connection.send_error(msg["id"], "invalid_format", "entity already managed natively by UniHome")
                return

    cur = normalize_ha_entity_cards(rt.option("ha_entity_cards"))
    if eid not in cur and len(cur) >= MAX_HA_ENTITY_CARDS:
        connection.send_error(msg["id"], "invalid_format", f"at most {MAX_HA_ENTITY_CARDS} HA entity cards supported")
        return

    prev = cur.get(eid) or {}
    name = (
        str(msg.get("name") or "").strip()[:128]
        if "name" in msg
        else str(prev.get("name") or "").strip()[:128]
    )
    room = (
        str(msg.get("room") or "").strip()[:64]
        if "room" in msg
        else str(prev.get("room") or "").strip()[:64]
    )
    home = (
        str(msg.get("home") or "").strip()[:64]
        if "home" in msg
        else str(prev.get("home") or "").strip()[:64]
    )

    nxt = dict(cur)
    nxt[eid] = {"entity_id": eid, "name": name, "room": room, "home": home}
    norm_next = normalize_ha_entity_cards(nxt)
    if eid not in norm_next:
        connection.send_error(msg["id"], "invalid_format", "failed to save HA entity card")
        return

    if isinstance(getattr(rt, "applied_options", None), dict):
        rt.applied_options["ha_entity_cards"] = fast_copy(norm_next)
    update_entry_options(hass, rt.entry, ha_entity_cards=norm_next)

    did = f"{HA_ENTITY_DID_PREFIX}{eid}"
    row = build_ha_entity_card_row(hass, eid, norm_next[eid], lang=str(getattr(rt, "language", "zh") or "zh"))
    if isinstance(getattr(rt, "_bridged_ha_cache", None), dict):
        rt._bridged_ha_cache[did] = row
    bump_fn = getattr(rt, "bump_devices_rev", None)
    base_rev, rev = bump_fn() if callable(bump_fn) else (0, 0)
    push_fn = getattr(rt, "panel_push", None)
    if callable(push_fn) and getattr(rt, "_panel_subs", None):
        push_fn("devices_delta", {"items": [row], "base_rev": base_rev, "rev": rev})
    connection.send_result(
        msg["id"],
        {
            "ok": True,
            "did": did,
            "card": norm_next[eid],
            "device": row,
            **({"base_rev": base_rev, "rev": rev} if rev else {}),
        },
    )


@make_ws_cmd("unihome/ha_entity_card_delete", {
    vol.Required("entity_id"): str,
}, pass_rt=True)
def ws_ha_entity_card_delete(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Remove a user-pinned HA entity card from the UniHome panel without altering HA state/registry."""
    from ..core.ha_entity_cards import HA_ENTITY_DID_PREFIX, normalize_ha_entity_cards

    raw = str(msg.get("entity_id") or "").strip().lower()
    if raw.startswith(HA_ENTITY_DID_PREFIX):
        raw = raw[len(HA_ENTITY_DID_PREFIX) :].strip()
    if not raw:
        connection.send_error(msg["id"], "invalid_format", "invalid entity_id")
        return
    cur = normalize_ha_entity_cards(rt.option("ha_entity_cards"))
    if raw not in cur:
        connection.send_error(msg["id"], "not_found", "unknown HA entity card")
        return
    nxt = {k: v for k, v in cur.items() if k != raw}
    if isinstance(getattr(rt, "applied_options", None), dict):
        rt.applied_options["ha_entity_cards"] = fast_copy(nxt)
    update_entry_options(hass, rt.entry, ha_entity_cards=nxt)
    _finish_panel_item_delete(connection, msg["id"], rt, f"{HA_ENTITY_DID_PREFIX}{raw}", raw)
