"""HA WebSocket commands behind the UniHome panel. Shapes follow ``docs/ui.md``.

Every command is admin only (the panel itself is ``require_admin``). Inputs are re-validated in
the handler bodies as well as in the schemas, and nothing returned here carries a token, a key or
a certificate.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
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


async def _run_blocking(hass: HomeAssistant, fn: Callable[..., Any], *args: Any) -> Any:
    exec_job = getattr(hass, "async_add_executor_job", None)
    if callable(exec_job):
        return await exec_job(fn, *args)
    return await asyncio.to_thread(fn, *args)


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


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_oauth_submit",
    vol.Required("flow_id"): str,
    vol.Required("code_or_url"): str,
    vol.Optional("state"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_cloud_oauth_submit(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Finish an OAuth2 cloud login from a callback URL or authorization code."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if rt.account is None:
        connection.send_error(msg["id"], "not_supported", "cloud login is not available")
        return
    flow_id = msg.get("flow_id")
    code_or_url = msg.get("code_or_url")
    if not isinstance(flow_id, str) or not 0 < len(flow_id) <= 128:
        connection.send_error(msg["id"], "invalid_format", "flow_id is required")
        return
    if not isinstance(code_or_url, str) or not 0 < len(code_or_url.strip()) <= 2048:
        connection.send_error(msg["id"], "invalid_format", "code_or_url is required")
        return
    fn = getattr(rt.account, "async_oauth_submit", None)
    if not callable(fn):
        connection.send_error(msg["id"], "not_supported", "OAuth submit is not available")
        return
    try:
        res = await fn(flow_id, code_or_url, state=str(msg.get("state") or ""))
    except Exception as e:
        _LOG.warning("cloud OAuth submit failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", f"OAuth login failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)
    if res.get("state") == "done" and not rt.reload_scheduled:
        rt.panel_push("cloud", rt.cloud_payload())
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
        connection.send_result(
            msg["id"],
            await rt.wizard.detect(msg.get("host"), msg.get("model"), probe_mqtt=True),
        )
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_attach",
    vol.Required("host"): str,
    vol.Optional("model"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_attach(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Directly register an already-rooted gateway whose MQTT port 1883 is open."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        row = await rt.wizard.attach_existing(msg.get("host"), msg.get("model"))
    except Exception as e:
        _fail(connection, msg, e)
        return
    saved_host = str(row["host"])
    gws = [g for g in rt.options.get("gateways") or [] if g.get("host") != saved_host]
    gws.append(row)
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "gateways": gws})
    connection.send_result(msg["id"], {"ok": True, "gateway": row})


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


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_ssh_probe",
    vol.Required("host"): str,
    vol.Optional("port", default=22): int,
    vol.Optional("user", default="root"): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("password", default=""): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_central_ssh_probe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Read-only SSH probe of a Xiaomi hardware central hub router."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig, probe_central_ssh

    from .redact import MASK

    stored = rt.option("central_ssh") or {}
    host = str(msg.get("host") or "").strip()
    pwd = str(msg.get("password") or "")
    if (not pwd or pwd == MASK) and host and host == str(stored.get("host") or ""):
        pwd = str(stored.get("password") or "")
    try:
        cfg = CentralSshConfig(
            enabled=True,
            host=host,
            port=int(msg.get("port", 22)),
            user=str(msg.get("user") or "root"),
            key_path=str(msg.get("key_path") or ""),
            password=pwd,
        ).validated()
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    try:
        res = await probe_central_ssh(cfg)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res.to_dict())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_ssh_save",
    vol.Optional("enabled", default=True): bool,
    vol.Required("host"): str,
    vol.Optional("port", default=22): int,
    vol.Optional("user", default="root"): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("password"): str,
    vol.Optional("keep_password", default=False): bool,
    vol.Optional("mode", default="ssh_tunnel"): vol.In(("ssh_tunnel", "lan_direct")),
    vol.Optional("remote_port", default=0): int,
    vol.Optional("lan_port", default=18889): int,
    vol.Optional("plaintext", default=True): bool,
})
@websocket_api.require_admin
@callback
def ws_central_ssh_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Validate and save hardware central hub SSH fast-link settings (never echoes password)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.transports.central_mips.ssh_bridge import CentralSshConfig

    from .redact import MASK

    stored = rt.option("central_ssh") or {}
    raw_pwd = msg.get("password")
    if raw_pwd == MASK or (not raw_pwd and msg.get("keep_password")):
        pwd = str(stored.get("password") or "")
    else:
        pwd = str(raw_pwd or "")
    try:
        cfg = CentralSshConfig(
            enabled=bool(msg.get("enabled", True)),
            host=str(msg.get("host") or "").strip(),
            port=int(msg.get("port", 22)),
            user=str(msg.get("user") or "root"),
            key_path=str(msg.get("key_path") or "").strip(),
            password=pwd,
            mode=str(msg.get("mode") or "ssh_tunnel"),
            remote_port=int(msg.get("remote_port", 0)),
            lan_port=int(msg.get("lan_port", 18889)),
            plaintext=bool(msg.get("plaintext", True)),
        ).validated()
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    saved = {
        "enabled": cfg.enabled,
        "host": cfg.host,
        "port": cfg.port,
        "user": cfg.user,
        "key_path": cfg.key_path,
        "password": cfg.password,
        "mode": cfg.mode,
        "remote_port": cfg.remote_port,
        "lan_port": cfg.lan_port,
        "plaintext": cfg.plaintext,
    }
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "central_ssh": saved})
    connection.send_result(msg["id"], {"central_ssh": rt.central_ssh_payload({"central_ssh": saved})})


@websocket_api.websocket_command({vol.Required("type"): "unihome/central_ssh_clear"})
@websocket_api.require_admin
@callback
def ws_central_ssh_clear(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Disable and remove saved hardware central hub SSH fast-link credentials."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    import copy

    from .const import DEFAULT_OPTIONS

    blank = copy.deepcopy(DEFAULT_OPTIONS["central_ssh"])
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "central_ssh": blank})
    connection.send_result(msg["id"], {"ok": True, "central_ssh": rt.central_ssh_payload({"central_ssh": blank})})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_host_save",
    vol.Required("host"): str,
    vol.Optional("port", default=18883): int,
    vol.Optional("name"): str,
})
@websocket_api.require_admin
@callback
def ws_central_host_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save a manual non-SSH Xiaomi central hub host/port (for mTLS when mDNS cannot cross subnets)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    import ipaddress
    from .settings import _HOSTNAME

    host = str(msg.get("host") or "").strip()
    port = msg.get("port", 18883)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        connection.send_error(msg["id"], "invalid_settings", "port must be 1..65535")
        return
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not host or not _HOSTNAME.match(host):
            connection.send_error(msg["id"], "invalid_settings", "invalid central hub host")
            return
    name = str(msg.get("name") or host).strip()[:80]
    hosts = [dict(h) for h in (rt.option("central_hosts") or []) if isinstance(h, dict) and h.get("host") != host]
    hosts.append({"host": host, "port": port, "name": name, "manual": True})
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "central_hosts": hosts})
    connection.send_result(msg["id"], {"ok": True, "central_hosts": hosts})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/central_host_clear",
    vol.Optional("host"): str,
})
@websocket_api.require_admin
@callback
def ws_central_host_clear(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Remove saved central hub host entries (all or one)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    target = str(msg.get("host") or "").strip()
    if target:
        hosts = [dict(h) for h in (rt.option("central_hosts") or []) if isinstance(h, dict) and h.get("host") != target]
    else:
        hosts = []
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "central_hosts": hosts})
    connection.send_result(msg["id"], {"ok": True, "central_hosts": hosts})


@websocket_api.websocket_command({vol.Required("type"): "unihome/ecosystems"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_ecosystems(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return ESPHome :6060 nodes plus multi-ecosystem appliances and cameras."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from .ecosystems import async_build_ecosystems_payload

    connection.send_result(msg["id"], await async_build_ecosystems_payload(hass, rt.esphome, rt.options))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/esphome_action",
    vol.Required("action"): vol.In((
        "connect",
        "disconnect",
        "switch",
        "save_config",
        "ota_update",
        "upgrade_core",
    )),
    vol.Optional("node_id", default=""): str,
    vol.Optional("entity", default="A1.开关"): str,
    vol.Optional("state"): bool,
    vol.Optional("enabled"): bool,
    vol.Optional("yaml_dir", default=""): str,
    vol.Optional("idle_ttl_s"): vol.Any(int, float),
    vol.Optional("persistent"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_esphome_action(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Control an ESPHome node, save settings, OTA-flash firmware, or upgrade core."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.platforms.esphome import ota_update_node, upgrade_esphome_core

    from .ecosystems import async_build_ecosystems_payload, async_sync_esphome_specs, is_esphome_enabled

    action = str(msg["action"])
    node_id = str(msg.get("node_id") or "").strip()

    if action == "save_config":
        esp_opt = dict(rt.option("esphome") or {})
        if "enabled" in msg:
            esp_opt["enabled"] = bool(msg["enabled"])
        esp_opt["yaml_dir"] = str(msg.get("yaml_dir") or "").strip()
        if "idle_ttl_s" in msg:
            esp_opt["idle_ttl_s"] = max(10, min(3600, int(msg["idle_ttl_s"])))
            rt.esphome._idle_ttl_s = float(esp_opt["idle_ttl_s"])
        if "persistent" in msg:
            esp_opt["persistent"] = bool(msg["persistent"])
            rt.esphome.persistent = bool(esp_opt["persistent"])
        hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "esphome": esp_opt})
        next_opts = {**rt.options, "esphome": esp_opt}
        if not bool(esp_opt.get("enabled", True)):
            await rt.esphome.async_close()
            rt.esphome.set_specs([])
        else:
            await async_sync_esphome_specs(
                hass,
                rt.esphome,
                yaml_dir=esp_opt["yaml_dir"],
                options=next_opts,
            )
            if rt.esphome.persistent:
                await rt.esphome.start_persistent()
        connection.send_result(
            msg["id"],
            await async_build_ecosystems_payload(hass, rt.esphome, next_opts),
        )
        return

    if not is_esphome_enabled(rt.options):
        connection.send_error(msg["id"], "esphome_disabled", "ESPHome integration is disabled")
        return

    if action == "upgrade_core":
        res = await upgrade_esphome_core()
        await rt.esphome_bridge.async_refresh_versions(force=True)
        if not res.get("ok"):
            connection.send_error(msg["id"], "upgrade_failed", str(res.get("error") or "upgrade failed"))
            return
        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "result": res,
                "payload": await async_build_ecosystems_payload(hass, rt.esphome, rt.options),
            },
        )
        return

    if not node_id:
        connection.send_error(msg["id"], "invalid_args", "node_id is required")
        return

    try:
        esp_opt = rt.option("esphome") or {}
        await async_sync_esphome_specs(
            hass,
            rt.esphome,
            yaml_dir=str(esp_opt.get("yaml_dir") or ""),
            options=rt.options,
        )
        if action == "connect":
            node = await rt.esphome.connect(node_id)
        elif action == "disconnect":
            node = await rt.esphome.disconnect(node_id)
        elif action == "ota_update":
            spec = rt.esphome.get_spec(node_id)
            if spec is None or not spec.yaml_path:
                raise KeyError(f"yaml_path_missing:{node_id}")
            res = await ota_update_node(spec.yaml_path, host=spec.host)
            if not res.get("ok"):
                raise RuntimeError(str(res.get("error") or "ota_failed"))
            await rt.esphome_bridge.async_refresh_versions(force=True)
            node = rt.esphome.snapshot_node(node_id)
        else:
            if "state" not in msg:
                connection.send_error(msg["id"], "invalid_args", "state is required")
                return
            node = await rt.esphome.set_switch(node_id, str(msg.get("entity") or "A1.开关"), bool(msg["state"]))
    except KeyError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    except PermissionError as err:
        connection.send_error(msg["id"], "forbidden", str(err))
        return
    except Exception as err:
        connection.send_error(msg["id"], "esphome_failed", str(err))
        return

    connection.send_result(msg["id"], {"ok": True, "node": node})


@websocket_api.websocket_command({vol.Required("type"): "unihome/sgcc_status"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_sgcc_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return redacted State Grid (95598) status, budget, and cached Energy summaries."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    connection.send_result(msg["id"], await rt.sgcc.async_status_payload())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/sgcc_save",
    vol.Optional("enabled", default=False): bool,
    vol.Optional("account", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("keep_password", default=False): bool,
    vol.Optional("tariff_override", default=""): str,
    vol.Optional("daily_budget", default=2): int,
    vol.Optional("fresh_hours", default=8): int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_sgcc_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save State Grid settings without echoing passwords."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from .redact import MASK

    stored = dict(rt.option("sgcc") or {})
    acct = str(msg.get("account") or "").strip() or str(stored.get("account") or "")
    raw_pwd = str(msg.get("password") or "")
    if raw_pwd == MASK or (not raw_pwd and msg.get("keep_password")):
        pwd = str(stored.get("password") or "")
    else:
        pwd = raw_pwd
    saved = {
        "enabled": bool(msg.get("enabled", False)),
        "account": acct,
        "password": pwd,
        "tariff_override": str(msg.get("tariff_override") or "").strip(),
        "daily_budget": max(1, min(5, int(msg.get("daily_budget", 2)))),
        "fresh_hours": max(1, min(48, int(msg.get("fresh_hours", 8)))),
    }
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "sgcc": saved})
    rt.sgcc.start()
    connection.send_result(msg["id"], {"ok": True, "sgcc": await rt.sgcc.async_status_payload()})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/sgcc_sync",
    vol.Optional("force", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_sgcc_sync(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Trigger an in-process State Grid sync and import HA Energy statistics."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        res = await rt.sgcc.async_sync(force=bool(msg.get("force", False)))
    except Exception as err:
        connection.send_error(msg["id"], "sgcc_sync_failed", str(err))
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/haier_probe",
    vol.Required("host"): str,
    vol.Optional("port", default=56800): int,
    vol.Optional("mac", default=""): str,
    vol.Optional("key", default=""): str,
    vol.Optional("model", default="LHPA200-1.0HU1"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_haier_probe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Read-only LAN probe for a Haier uHome TCP 56800 appliance."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.platforms.haier import probe_haier_lan

    from .redact import MASK

    host = str(msg.get("host") or "").strip()
    if not host:
        connection.send_error(msg["id"], "invalid_args", "host is required")
        return
    raw_key = str(msg.get("key") or "")
    if raw_key == MASK or not raw_key:
        for d in (rt.option("haier") or {}).get("devices") or []:
            if isinstance(d, dict) and d.get("host") == host and d.get("key"):
                raw_key = str(d["key"])
                break
    res = await probe_haier_lan(
        host=host,
        port=int(msg.get("port", 56800)),
        mac=str(msg.get("mac") or "").strip(),
        key=raw_key,
        model=str(msg.get("model") or "LHPA200-1.0HU1").strip(),
    )
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/haier_save",
    vol.Optional("enabled", default=True): bool,
    vol.Required("host"): str,
    vol.Optional("port", default=56800): int,
    vol.Optional("mac", default=""): str,
    vol.Optional("key", default=""): str,
    vol.Optional("keep_key", default=False): bool,
    vol.Optional("model", default="LHPA200-1.0HU1"): str,
    vol.Optional("name", default=""): str,
})
@websocket_api.require_admin
@callback
def ws_haier_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save or update a Haier local LAN appliance without echoing its AES key."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from .ecosystems import redact_haier_devices
    from .redact import MASK

    host = str(msg.get("host") or "").strip()
    if not host:
        connection.send_error(msg["id"], "invalid_args", "host is required")
        return
    cur = dict(rt.option("haier") or {})
    devs = [dict(d) for d in (cur.get("devices") or []) if isinstance(d, dict)]
    existing = next((d for d in devs if d.get("host") == host), None)
    raw_key = str(msg.get("key") or "")
    if (raw_key == MASK or (not raw_key and msg.get("keep_key"))) and existing is not None:
        final_key = str(existing.get("key") or "")
    else:
        final_key = raw_key
    rec = {
        "host": host,
        "port": max(1, min(65535, int(msg.get("port", 56800)))),
        "mac": str(msg.get("mac") or "").strip(),
        "key": final_key,
        "model": str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        "name": str(msg.get("name") or "").strip() or (existing.get("name") if existing else ""),
        "enabled": bool(msg.get("enabled", True)),
    }
    if existing is not None:
        existing.update(rec)
    else:
        devs.append(rec)
    saved = {"enabled": bool(cur.get("enabled", False) or rec["enabled"]), "devices": devs}
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "haier": saved})
    connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(devs)})


@websocket_api.websocket_command({vol.Required("type"): "unihome/customizes_get"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return shipped/market model catalog summary, loaded models with spec links, and user rules."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.core.customizes.catalog import market_catalog_summary
    from unihome.core.customizes.store import get_user_customizes, load_customizes, shipped_summary
    from unihome.core.spec import spec_page_url

    opt_user = dict(rt.option("customizes") or {})

    def _load() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], Any]:
        u = get_user_customizes() or opt_user
        return shipped_summary(), market_catalog_summary(), u, load_customizes(u)

    summary, market, user, cz = await _run_blocking(hass, _load)
    by_model: dict[str, dict[str, Any]] = {}
    for _did, info in rt.hub.devices.items():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = by_model.setdefault(model, {
            "model": model,
            "name": str(getattr(info, "name", "") or model),
            "count": 0,
            "spec_url": spec_page_url(model, getattr(info, "urn", None)) or f"https://home.miot-spec.com/spec/{model}",
            "has_shipped": model in set(summary["models"]) or cz.has_model(model),
            "has_user": model in user or any(k.startswith(f"{model}:") for k in user),
            "effective": cz.model_options(model),
        })
        rec["count"] += 1
    connection.send_result(msg["id"], {
        "shipped": summary,
        "market": market,
        "user": user,
        "loaded_models": sorted(by_model.values(), key=lambda x: x["model"]),
    })


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/customizes_search",
    vol.Optional("query", default=""): str,
    vol.Optional("limit", default=60): int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_search(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Search across the full bundled MIoT market model catalog and shipped/user rules."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.core.customizes.catalog import search_market_models
    from unihome.core.customizes.store import get_user_customizes, shipped_summary

    query = str(msg.get("query") or "")
    raw_limit = msg.get("limit", 60)
    limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 60
    limit = max(1, min(limit, 200))
    opt_user = dict(rt.option("customizes") or {})
    loaded: dict[str, dict[str, Any]] = {}
    for _did, info in rt.hub.devices.items():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = loaded.setdefault(model, {"count": 0, "name": str(getattr(info, "name", "") or model)})
        rec["count"] += 1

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

    res = await _run_blocking(hass, _search)
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/customizes_set",
    vol.Required("customizes"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Validate and apply per-model user customizes rules live."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    raw = msg.get("customizes")
    if not isinstance(raw, dict) or len(raw) > 512:
        connection.send_error(msg["id"], "invalid_settings", "customizes must be a mapping (<= 512 entries)")
        return
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or len(key) > 128 or not isinstance(v, dict):
            connection.send_error(msg["id"], "invalid_settings", f"invalid customizes rule for {k!r}")
            return
        if v:
            clean[key] = dict(v)
    hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "customizes": clean})
    rebuilt = await rt.async_apply_customizes(clean)
    connection.send_result(msg["id"], {"ok": True, "user": clean, "rebuilt": rebuilt})


COMMANDS = (
    ws_devices, ws_status, ws_cloud_login_start, ws_cloud_login_poll, ws_cloud_oauth_submit, ws_root_detect,
    ws_root_attach, ws_root_plan, ws_root_execute, ws_settings_get, ws_settings_set, ws_logs, ws_subscribe,
    ws_path_set, ws_filters_get, ws_filters_preview, ws_filters_set,
    ws_spec_refresh, ws_display_set, ws_gateway_control,
    ws_central_ssh_probe, ws_central_ssh_save, ws_central_ssh_clear,
    ws_central_host_save, ws_central_host_clear,
    ws_ecosystems, ws_esphome_action,
    ws_sgcc_status, ws_sgcc_save, ws_sgcc_sync,
    ws_haier_probe, ws_haier_save,
    ws_customizes_get, ws_customizes_search, ws_customizes_set,
)


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("ws_registered"):
        return
    for cmd in COMMANDS:
        websocket_api.async_register_command(hass, cmd)
    data["ws_registered"] = True
