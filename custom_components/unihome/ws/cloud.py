"""Panel WebSocket commands for the Xiaomi cloud login (QR and OAuth)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import update_entry_options
from ..const import CLOUD_REGIONS, CONF_CENTRAL_CLIENT_ID
from ..core.redact import scrub
from .common import (
    _LOG,
    _activate_cloud_after_login,
    _fail,
    _need_cloud_flow,
    _need_cloud_rt,
    make_ws_cmd,
)


@make_ws_cmd("unihome/cloud_login_start", {
    vol.Optional("method"): vol.In(("qr", "oauth")),
    vol.Optional("region"): vol.In(CLOUD_REGIONS),
})
async def ws_cloud_login_start(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_cloud_rt(hass, connection, msg)
    if rt is None:
        return
    region = msg.get("region") or rt.option("cloud_region") or "cn"
    method = msg.get("method") or "qr"
    if region not in CLOUD_REGIONS or method not in ("qr", "oauth"):
        connection.send_error(msg["id"], "invalid_format", "unknown region or login method")
        return
    try:
        res = await rt.account.async_login_start(region, method)
    except Exception as e:
        if type(e).__name__ == "LoginError":
            _LOG.warning("cloud login start failed: %s", type(e).__name__)
            connection.send_error(msg["id"], "failed", scrub(str(e))[:200])
            return
        _fail(connection, msg, e, prefix="cloud login failed", log_label="cloud login start")
        return
    rt.pending_region = region if region != (rt.option("cloud_region") or "cn") else None
    if method == "oauth":
        rt.account.on_oauth_webhook_done = lambda: (
            not rt.reload_scheduled and _activate_cloud_after_login(hass, rt)
        )
    connection.send_result(msg["id"], res)


@make_ws_cmd("unihome/cloud_login_poll", {
    vol.Required("flow_id"): str,
})
async def ws_cloud_login_poll(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    found = _need_cloud_flow(hass, connection, msg)
    if found is None:
        return
    rt, flow_id = found
    try:
        res = await rt.account.async_login_poll(flow_id)
    except Exception as e:
        _fail(connection, msg, e, prefix="cloud login failed", log_label="cloud login poll")
        return
    connection.send_result(msg["id"], res)
    if res.get("state") == "done" and not rt.reload_scheduled:
        _activate_cloud_after_login(hass, rt)


@make_ws_cmd("unihome/cloud_oauth_submit", {
    vol.Required("flow_id"): str,
    vol.Required("code_or_url"): str,
    vol.Optional("state"): str,
})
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
        _fail(connection, msg, e, prefix="OAuth login failed", log_label="cloud OAuth submit")
        return
    connection.send_result(msg["id"], res)
    if res.get("state") == "done" and not rt.reload_scheduled:
        _activate_cloud_after_login(hass, rt)


@make_ws_cmd("unihome/cloud_xh_accounts", {}, pass_rt=True)
async def ws_cloud_xh_accounts(
    hass: HomeAssistant, connection: Any, msg: dict, _rt: Any
) -> None:
    """List discoverable ``xiaomi_home`` accounts stored on this HA host (secret-free)."""
    from ..core.cloud import mask_user
    from ..migration.import_xh import async_discover_all_from_ha

    items = await async_discover_all_from_ha(hass)
    connection.send_result(
        msg["id"],
        {
            "accounts": [
                {
                    "user_id": item.user_id,
                    "user": mask_user(item.user_id),
                    "region": item.region,
                    "nick_name": item.nick_name,
                    "active": bool(item.active),
                }
                for item in items
            ]
        },
    )


@make_ws_cmd("unihome/cloud_logout", {})
async def ws_cloud_logout(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Sign out of the current Xiaomi cloud account and disable xiaomi_home auto-import."""
    rt = _need_cloud_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        await rt.account.async_logout()
    except Exception as err:
        _fail(connection, msg, err, prefix="cloud logout failed", log_label="cloud logout")
        return
    rt.reload_scheduled = True
    if isinstance(getattr(rt, "applied_options", None), dict):
        rt.applied_options["auto_import_xh"] = False
    update_entry_options(hass, rt.entry, auto_import_xh=False)
    from .. import async_locked_reload

    rt.panel_push("cloud", rt.cloud_payload())

    async def _reload() -> None:
        try:
            await async_locked_reload(hass, rt.entry.entry_id)
        except Exception as err:
            _LOG.debug("cloud logout reload failed: %s", scrub(str(err))[:200])

    hass.async_create_task(_reload())
    connection.send_result(msg["id"], {"logged_in": False})


@make_ws_cmd("unihome/cloud_import_xh", {
    vol.Required("user_id"): str,
    vol.Required("region"): vol.In(CLOUD_REGIONS),
})
async def ws_cloud_import_xh(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Import a chosen ``xiaomi_home`` account and reload the entry."""
    rt = _need_cloud_rt(hass, connection, msg)
    if rt is None:
        return
    uid = str(msg.get("user_id") or "").strip()
    region = str(msg.get("region") or "").strip().lower()
    if not uid or region not in CLOUD_REGIONS:
        connection.send_error(msg["id"], "invalid_format", "valid user_id and region are required")
        return
    try:
        ok = await rt.account.async_import_xiaomi_home(user_id=uid, region=region)
    except Exception as err:
        _fail(connection, msg, err, prefix="xiaomi_home import failed", log_label="cloud import_xh")
        return
    if not ok:
        connection.send_error(msg["id"], "failed", "xiaomi_home account import failed")
        return
    extra_opts: dict[str, Any] = {"auto_import_xh": True}
    cid = str(getattr(rt.account, "client_id", "") or "")
    if cid:
        extra_opts[CONF_CENTRAL_CLIENT_ID] = cid
    _activate_cloud_after_login(hass, rt, region=region, extra_options=extra_opts)
    connection.send_result(msg["id"], {"ok": True, "summary": rt.account.summary()})
