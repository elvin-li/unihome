"""HA WebSocket commands behind the UniHome panel. Shapes follow ``docs/ui.md``.

Every command is admin only (the panel itself is ``require_admin``). Inputs are re-validated in
the handler bodies as well as in the schemas, and nothing returned here carries a token, a key or
a certificate.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import CLOUD_REGIONS, DOMAIN, LOG_BUFFER, ROOT_CONFIRM_WORD
from .settings import SettingsError, apply_flat, flat_options, schema

_LOG = logging.getLogger(__name__)
MAX_DID = 64


def _runtime(hass: HomeAssistant) -> Any:
    for entry in hass.config_entries.async_entries(DOMAIN):
        rt = getattr(entry, "runtime_data", None)
        if rt is not None:
            return rt
    return None


def _need_rt(hass: HomeAssistant, connection: Any, msg: dict) -> Any:
    rt = _runtime(hass)
    if rt is None:
        connection.send_error(msg["id"], "not_loaded", "UniHome is not loaded")
    return rt


def _fail(connection: Any, msg: dict, e: Exception) -> None:
    from .wizard import WizardError

    if isinstance(e, WizardError):
        connection.send_error(msg["id"], e.code, str(e))
        return
    _LOG.warning("%s failed: %s", msg.get("type"), type(e).__name__)
    connection.send_error(msg["id"], "failed", f"failed: {type(e).__name__}")


# ------------------------------------------------------------------ read-only

@websocket_api.websocket_command({vol.Required("type"): "unihome/devices"})
@websocket_api.require_admin
@callback
def ws_devices(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], rt.devices_payload())


@websocket_api.websocket_command({vol.Required("type"): "unihome/status"})
@websocket_api.require_admin
@callback
def ws_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], rt.status_payload())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/logs",
    vol.Optional("limit"): int,
})
@websocket_api.require_admin
@callback
def ws_logs(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    limit = msg.get("limit")
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 200
    limit = max(1, min(limit, LOG_BUFFER))
    connection.send_result(msg["id"], {"lines": list(rt.logs.records)[-limit:]})


@websocket_api.websocket_command({vol.Required("type"): "unihome/subscribe"})
@websocket_api.require_admin
@callback
def ws_subscribe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return

    @callback
    def _push(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    connection.subscriptions[msg["id"]] = rt.panel_subscribe(_push)
    connection.send_result(msg["id"])


# ------------------------------------------------------------------ cloud login

@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_login_start",
    vol.Optional("method"): vol.In(("qr", "oauth")),
    vol.Optional("region"): vol.In(CLOUD_REGIONS),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_cloud_login_start(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if rt.account is None:
        connection.send_error(msg["id"], "not_supported", "cloud login is not available")
        return
    region = msg.get("region") or rt.options["cloud_region"]
    method = msg.get("method") or "qr"
    if region not in CLOUD_REGIONS or method not in ("qr", "oauth"):
        connection.send_error(msg["id"], "invalid_format", "unknown region or login method")
        return
    try:
        res = await rt.account.async_login_start(region, method)
    except Exception as e:
        _LOG.warning("cloud login start failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", str(e) if type(e).__name__ == "LoginError" else
                              f"cloud login failed: {type(e).__name__}")
        return
    rt.pending_region = region if region != rt.options["cloud_region"] else None
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_login_poll",
    vol.Required("flow_id"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_cloud_login_poll(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if rt.account is None:
        connection.send_error(msg["id"], "not_supported", "cloud login is not available")
        return
    flow_id = msg.get("flow_id")
    if not isinstance(flow_id, str) or not 0 < len(flow_id) <= 128:
        connection.send_error(msg["id"], "invalid_format", "flow_id is required")
        return
    try:
        res = await rt.account.async_login_poll(flow_id)
    except Exception as e:
        _LOG.warning("cloud login poll failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", f"cloud login failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)
    if res.get("state") == "done" and not rt.reload_scheduled:
        rt.panel_push("cloud", rt.cloud_payload())
        # new tokens / rooms / bindkeys / cert: rebuild the stack so every transport sees them
        rt.reload_scheduled = True
        if rt.pending_region:
            hass.config_entries.async_update_entry(
                rt.entry, options={**rt.entry.options, "cloud_region": rt.pending_region})
        else:
            hass.async_create_task(hass.config_entries.async_reload(rt.entry.entry_id))


# ------------------------------------------------------------------ rooted gateway wizard

@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_detect",
    vol.Required("host"): str,
    vol.Optional("model"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_detect(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        connection.send_result(msg["id"], await rt.wizard.detect(msg.get("host"), msg.get("model")))
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_plan",
    vol.Required("host"): str,
    vol.Optional("profile"): object,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_plan(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        connection.send_result(msg["id"], await rt.wizard.plan(msg.get("host"), msg.get("profile")))
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_execute",
    vol.Required("plan"): dict,
    vol.Required("confirm"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_execute(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Run a rooting plan. The confirm word is checked here, and the plan is rebuilt server side
    from its host/model: commands in the client's ``plan`` are never used."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if msg.get("confirm") != ROOT_CONFIRM_WORD:
        connection.send_error(msg["id"], "confirm_required",
                              f"type {ROOT_CONFIRM_WORD} to run the plan on the gateway")
        return
    plan = msg.get("plan")
    if not isinstance(plan, dict):
        connection.send_error(msg["id"], "invalid_format", "plan is required")
        return
    from .wizard import gateway_entry

    host = plan.get("host")
    try:
        res = await rt.wizard.execute(host, plan, msg["confirm"])
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)
    if res.get("ok"):
        saved_host = str(res.get("host") or host)
        gws = [g for g in rt.options.get("gateways") or [] if g.get("host") != saved_host]
        gws.append(gateway_entry(saved_host, res.get("plan") or {}))
        hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "gateways": gws})


# ------------------------------------------------------------------ settings

@websocket_api.websocket_command({vol.Required("type"): "unihome/settings_get"})
@websocket_api.require_admin
@callback
def ws_settings_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], {"options": flat_options(dict(rt.entry.options)),
                                           "schema": schema(), "mode": rt.entry.data.get("mode")})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/settings_set",
    vol.Required("options"): dict,
})
@websocket_api.require_admin
@callback
def ws_settings_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        new = apply_flat(msg.get("options"), dict(rt.entry.options))
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    # the update listener rebuilds the stack when a stack setting changed
    hass.config_entries.async_update_entry(rt.entry, options=new)
    connection.send_result(msg["id"], {"options": flat_options(new)})


# ------------------------------------------------------------------ path pin

@websocket_api.websocket_command({
    vol.Required("type"): "unihome/path_set",
    vol.Required("did"): str,
    vol.Required("path"): vol.Any(str, None),
})
@websocket_api.require_admin
@callback
def ws_path_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Pin a device to one router path (``path``) or back to automatic choice (``null``)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did, path = msg.get("did"), msg.get("path")
    if not isinstance(did, str) or not 0 < len(did) <= MAX_DID or rt.hub.device(did) is None:
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    if path is not None and not isinstance(path, str):
        connection.send_error(msg["id"], "invalid_format", "path must be a path name or null")
        return
    if path:
        names = {p["name"] for p in rt.device_payload(did)["paths"]}
        if path not in names:
            connection.send_error(msg["id"], "invalid_path", "this path cannot reach the device")
            return
    if not rt.can_pin():
        connection.send_error(msg["id"], "not_supported", "this UniHome core cannot pin paths yet")
        return
    pins = {k: v for k, v in (rt.options.get("pins") or {}).items() if k != did}
    if path:
        pins[did] = path
    # "pins" is a live key: the update listener applies it without rebuilding the stack
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "pins": pins})
    rt.apply_pins()
    connection.send_result(msg["id"], {"did": did, "path": path or None})


# ------------------------------------------------------------------ import filters (P0-5)

def _filters_body(rt: Any, f: dict[str, Any]) -> dict[str, Any]:
    from . import filters as flt

    devs = list(rt.hub.devices.values())
    return {"filters": f, "choices": flt.choices(devs), "preview": flt.preview(devs, f)}


@websocket_api.websocket_command({vol.Required("type"): "unihome/filters_get"})
@websocket_api.require_admin
@callback
def ws_filters_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Stored filters, the values each picker offers, and how many devices pass now."""
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], _filters_body(rt, rt.filters))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/filters_preview",
    vol.Required("filters"): dict,
})
@websocket_api.require_admin
@callback
def ws_filters_preview(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Matching count for a draft, before saving. Changes nothing."""
    from . import filters as flt

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    connection.send_result(msg["id"], flt.preview(rt.hub.devices.values(), f))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/filters_set",
    vol.Required("filters"): dict,
})
@websocket_api.require_admin
@callback
def ws_filters_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Store the filters. ``filters`` is a live key: applied without a reload or HA restart."""
    from . import filters as flt

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "filters": f})
    connection.send_result(msg["id"], {"filters": f, "preview": flt.preview(rt.hub.devices.values(), f)})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/spec_refresh",
    vol.Optional("did"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_spec_refresh(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """P1-12: re-fetch the spec of one device (``did``) or of all devices and rebuild entities."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did = msg.get("did")
    if did is not None and (not isinstance(did, str) or not 0 < len(did) <= MAX_DID or rt.hub.device(did) is None):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    try:
        res = await rt.async_refresh_spec([did] if did else None)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/display_set",
    vol.Required("did"): str,
    vol.Required("key"): str,
    vol.Required("options"): dict,
})
@websocket_api.require_admin
@callback
def ws_display_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """P1-11: display options of one entity (binary as text/bool, cover dead zone / reverse).
    ``display`` is a live key: applied without a reload."""
    from . import display as disp
    from .stack_adapter import kind_str

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did, key = msg.get("did"), msg.get("key")
    key = key.removesuffix(disp.TEXT_SUFFIX) if isinstance(key, str) else key
    # in "text" mode only the text twin (key + "_text") exists; it carries the binary's options
    desc = next((d for d in rt.manager.descs.get(did, ()) if d.key in (key, f"{key}{disp.TEXT_SUFFIX}")
                 and d.key.removesuffix(disp.TEXT_SUFFIX) == key), None) if isinstance(did, str) else None
    if desc is None:
        connection.send_error(msg["id"], "not_found", "unknown entity")
        return
    try:
        body = disp.normalize_one(kind_str(desc.platform), msg.get("options"))
    except disp.DisplayError as e:
        connection.send_error(msg["id"], "invalid_display", str(e))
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
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "display": current})
    connection.send_result(msg["id"], {"did": did, "key": key,
                                       "display": disp.effective(kind_str(desc.platform), body)})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/gateway_control",
    vol.Required("action"): vol.In(("pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot")),
    vol.Optional("gateway"): str,
    vol.Optional("device"): str,
    vol.Optional("seconds"): int,
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("confirm"): str,
    vol.Optional("root_word"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_gateway_control(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Preview (dry_run=True default) or run a rooted-gateway Zigbee command from the Hubs page."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.gateway_root.control import ControlError

    from .services import _gateway_transport, _shell_factory

    action = msg["action"]
    raw_seconds = msg.get("seconds")
    if raw_seconds is None:
        seconds = 60
    elif isinstance(raw_seconds, bool) or not isinstance(raw_seconds, int) or raw_seconds <= 0:
        connection.send_error(msg["id"], "invalid_format", "seconds must be a positive integer")
        return
    else:
        seconds = raw_seconds
    try:
        t = _gateway_transport(rt, msg.get("gateway"))
        dry_run = msg.get("dry_run", True) is not False
        shell = _shell_factory(hass)(t.config.host) if action == "reboot" and not dry_run else None
        res = await t.control(
            action,
            did=msg.get("device"),
            seconds=seconds,
            dry_run=dry_run,
            confirm=msg.get("confirm"),
            root_word=msg.get("root_word"),
            shell=shell,
        )
    except ControlError as e:
        connection.send_error(msg["id"], "invalid_command", str(e))
        return
    except Exception as e:
        connection.send_error(msg["id"], "failed", str(e)[:200])
        return
    connection.send_result(msg["id"], res)


COMMANDS = (
    ws_devices, ws_status, ws_cloud_login_start, ws_cloud_login_poll, ws_root_detect,
    ws_root_plan, ws_root_execute, ws_settings_get, ws_settings_set, ws_logs, ws_subscribe,
    ws_path_set, ws_filters_get, ws_filters_preview, ws_filters_set,
    ws_spec_refresh, ws_display_set, ws_gateway_control,
)


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("ws_registered"):
        return
    for cmd in COMMANDS:
        websocket_api.async_register_command(hass, cmd)
    data["ws_registered"] = True
