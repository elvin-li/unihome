"""Panel WebSocket commands for the Xiaomi cloud login (QR and OAuth)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import CLOUD_REGIONS
from .common import _activate_cloud_after_login, _LOG, _need_cloud_flow, _need_rt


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
    region = msg.get("region") or rt.option("cloud_region") or "cn"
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
    rt.pending_region = region if region != (rt.option("cloud_region") or "cn") else None
    if method == "oauth":
        rt.account.on_oauth_webhook_done = lambda: (
            not rt.reload_scheduled and _activate_cloud_after_login(hass, rt)
        )
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/cloud_login_poll",
    vol.Required("flow_id"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_cloud_login_poll(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    found = _need_cloud_flow(hass, connection, msg)
    if found is None:
        return
    rt, flow_id = found
    try:
        res = await rt.account.async_login_poll(flow_id)
    except Exception as e:
        _LOG.warning("cloud login poll failed: %s", type(e).__name__)
        connection.send_error(msg["id"], "failed", f"cloud login failed: {type(e).__name__}")
        return
    connection.send_result(msg["id"], res)
    if res.get("state") == "done" and not rt.reload_scheduled:
        _activate_cloud_after_login(hass, rt)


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
    found = _need_cloud_flow(hass, connection, msg)
    if found is None:
        return
    rt, flow_id = found
    code_or_url = msg.get("code_or_url")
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
        _activate_cloud_after_login(hass, rt)
