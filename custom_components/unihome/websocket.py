"""HA WebSocket commands that back the UniHome panel."""
from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from . import stack_adapter as sa
from .const import (
    CLOUD_REGIONS,
    DOMAIN,
    LOG_LEVELS,
    ROOT_CONFIRM_WORD,
    SECRET_SETTING_KEYS,
    SETTING_KEYS,
    TRANSPORT_KINDS,
    merged_options,
)

_LOG = logging.getLogger(__name__)
MASK = "***"
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?$")
_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
_HEX32 = re.compile(r"^[0-9A-Fa-f]{32}$")


class SettingsError(ValueError):
    pass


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


def _wizard_result(connection: Any, msg: dict, fn: Any) -> None:
    from .wizard import WizardError

    try:
        res = fn()
    except WizardError as e:
        connection.send_error(msg["id"], e.code, str(e))
        return
    except Exception as e:
        _LOG.warning("%s failed: %s", msg.get("type"), type(e).__name__)
        connection.send_error(msg["id"], "failed", f"failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)


# ------------------------------------------------------------------ settings

def _host_ok(h: str) -> bool:
    if not h:
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return bool(_HOSTNAME.match(h))


def _port(v: Any, allow_zero: bool = True) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not (0 if allow_zero else 1) <= v <= 65535:
        raise SettingsError("invalid port")
    return v


def redact_settings(options: dict[str, Any]) -> dict[str, Any]:
    out = merged_options(options)
    out["bindkeys"] = {mac: MASK for mac in (out.get("bindkeys") or {})}
    return out


def validate_settings(new: Any, current: dict[str, Any]) -> dict[str, Any]:
    """Validate a partial settings dict and return the full new options."""
    if not isinstance(new, dict):
        raise SettingsError("settings must be an object")
    out = merged_options(current)
    for k, v in new.items():
        if k not in SETTING_KEYS:
            raise SettingsError(f"unknown setting {k}")
        if k == "transports":
            if not isinstance(v, dict):
                raise SettingsError("transports must be an object")
            for kind, tv in v.items():
                if kind not in TRANSPORT_KINDS or not isinstance(tv, dict) \
                        or not (tv.get("enabled") is None or isinstance(tv.get("enabled"), bool)):
                    raise SettingsError(f"invalid transport {kind}")
                out["transports"][kind] = {"enabled": tv.get("enabled")}
        elif k == "cloud_region":
            if v not in CLOUD_REGIONS:
                raise SettingsError("invalid region")
            out[k] = v
        elif k == "poll_interval":
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 3600:
                raise SettingsError("poll_interval must be 0..3600")
            out[k] = v
        elif k == "xiaomihub":
            if not isinstance(v, dict):
                raise SettingsError("xiaomihub must be an object")
            host = str(v.get("host", out[k]["host"]) or "").strip()
            if not _host_ok(host):
                raise SettingsError("invalid xiaomihub host")
            out[k] = {"host": host, "mqtt_port": _port(v.get("mqtt_port", out[k]["mqtt_port"]))}
        elif k == "central_hosts":
            if not isinstance(v, list) or len(v) > 16:
                raise SettingsError("central_hosts must be a list")
            hosts = []
            for h in v:
                if not isinstance(h, dict) or not _host_ok(str(h.get("host", ""))) or not h.get("host"):
                    raise SettingsError("invalid central host")
                hosts.append({"host": str(h["host"]), "port": _port(h.get("port", 8883), allow_zero=False)})
            out[k] = hosts
        elif k == "bindkeys":
            if not isinstance(v, dict) or len(v) > 512:
                raise SettingsError("bindkeys must be an object")
            old = current.get("bindkeys") or {}
            keys: dict[str, str] = {}
            for mac, key in v.items():
                if not isinstance(mac, str) or not _MAC.match(mac):
                    raise SettingsError("invalid mac")
                norm = mac.replace("-", ":").upper()
                if key == MASK:
                    if norm not in old and mac not in old:
                        raise SettingsError("unknown bindkey")
                    keys[norm] = old.get(norm, old.get(mac))
                elif isinstance(key, str) and _HEX32.match(key):
                    keys[norm] = key.lower()
                else:
                    raise SettingsError("bindkey must be 32 hex digits")
            out[k] = keys
        elif k == "gateways":
            if not isinstance(v, list) or len(v) > 16:
                raise SettingsError("gateways must be a list")
            gws = []
            for g in v:
                if not isinstance(g, dict) or not g.get("host") or not _host_ok(str(g["host"])):
                    raise SettingsError("invalid gateway host")
                gws.append({"host": str(g["host"]), "port": _port(g.get("port", 1883), allow_zero=False),
                            "model_class": str(g.get("model_class") or "")[:32]})
            out[k] = gws
        elif k == "ble_local_radio":
            if not isinstance(v, bool):
                raise SettingsError("ble_local_radio must be true or false")
            out[k] = v
        elif k == "log_level":
            if v not in LOG_LEVELS:
                raise SettingsError("invalid log level")
            out[k] = v
    return out


# ------------------------------------------------------------------ commands

@websocket_api.websocket_command({vol.Required("type"): "unihome/devices"})
@callback
def ws_devices(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    connection.send_result(msg["id"], {"devices": [rt.device_payload(d) for d in rt.hub.devices]})


@websocket_api.websocket_command({vol.Required("type"): "unihome/status"})
@callback
def ws_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    connection.send_result(msg["id"], rt.status())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_login_start",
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
    try:
        res = await rt.account.async_login_start(region)
    except Exception as e:
        _LOG.warning("cloud login start failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", str(e) if type(e).__name__ == "LoginError" else
                              f"cloud login failed: {type(e).__name__}")
        return
    if region != rt.options["cloud_region"]:
        rt.pending_region = region
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_login_poll",
    vol.Required("session"): str,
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
    try:
        res = await rt.account.async_login_poll(msg["session"])
    except Exception as e:
        _LOG.warning("cloud login poll failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", f"cloud login failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)
    if res.get("done") and not getattr(rt, "reload_scheduled", False):
        # new tokens / rooms / bindkeys: rebuild the stack so every transport sees them
        rt.reload_scheduled = True
        region = getattr(rt, "pending_region", None)
        if region:
            hass.config_entries.async_update_entry(
                rt.entry, options={**rt.entry.options, "cloud_region": region})
        else:
            hass.async_create_task(hass.config_entries.async_reload(rt.entry.entry_id))


@websocket_api.websocket_command({vol.Required("type"): "unihome/root_detect"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_detect(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    _wizard_result(connection, msg, lambda: rt.wizard.detect())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_plan",
    vol.Required("host"): str,
    vol.Optional("model"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_plan(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    _wizard_result(connection, msg, lambda: rt.wizard.plan(msg["host"], msg.get("model")))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/root_execute",
    vol.Required("host"): str,
    vol.Optional("model"): str,
    vol.Required("confirm"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_root_execute(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    if msg["confirm"] != ROOT_CONFIRM_WORD:
        connection.send_error(msg["id"], "confirm_required",
                              f"type {ROOT_CONFIRM_WORD} to run the plan on the gateway")
        return
    from .wizard import WizardError, gateway_entry

    try:
        res = await rt.wizard.execute(msg["host"], msg.get("model"), msg["confirm"])
    except WizardError as e:
        connection.send_error(msg["id"], e.code, str(e))
        return
    except Exception as e:
        _LOG.warning("root_execute failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", f"root_execute failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)
    if res.get("ok"):
        gws = [g for g in rt.options.get("gateways") or [] if g.get("host") != msg["host"]]
        gws.append(gateway_entry(msg["host"], res.get("plan") or {}))
        hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options, "gateways": gws})


@websocket_api.websocket_command({vol.Required("type"): "unihome/settings_get"})
@callback
def ws_settings_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    connection.send_result(msg["id"], {
        "mode": rt.entry.data.get("mode"),
        "settings": redact_settings(dict(rt.entry.options)),
        "secret_keys": list(SECRET_SETTING_KEYS),
        "choices": {"cloud_region": list(CLOUD_REGIONS), "log_level": list(LOG_LEVELS),
                    "transports": list(TRANSPORT_KINDS)},
    })


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/settings_set",
    vol.Required("settings"): dict,
})
@websocket_api.require_admin
@callback
def ws_settings_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        new = validate_settings(msg["settings"], dict(rt.entry.options))
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    # update listener reloads the entry so transports pick up the change
    hass.config_entries.async_update_entry(rt.entry, options=new)
    connection.send_result(msg["id"], {"settings": redact_settings(new)})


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
    limit = max(1, min(int(msg.get("limit") or 200), 500))
    connection.send_result(msg["id"], {"logs": list(rt.logs.records)[-limit:]})


@websocket_api.websocket_command({vol.Required("type"): "unihome/subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    is_admin = bool(getattr(getattr(connection, "user", None), "is_admin", False))

    @callback
    def _push(payload: dict[str, Any]) -> None:
        if payload.get("type") == "log" and not is_admin:
            return
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    connection.subscriptions[msg["id"]] = rt.panel_subscribe(_push)
    connection.send_result(msg["id"])
    _push({"type": "snapshot", "devices": [rt.device_payload(d) for d in rt.hub.devices],
           "status": rt.status()})


COMMANDS = (
    ws_devices, ws_status, ws_cloud_login_start, ws_cloud_login_poll, ws_root_detect,
    ws_root_plan, ws_root_execute, ws_settings_get, ws_settings_set, ws_logs, ws_subscribe,
)


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("ws_registered"):
        return
    for cmd in COMMANDS:
        websocket_api.async_register_command(hass, cmd)
    data["ws_registered"] = True
