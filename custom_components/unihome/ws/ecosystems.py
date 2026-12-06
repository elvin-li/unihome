"""Panel WebSocket commands for other ecosystems: overview, ESPHome, SGCC and Haier."""

from __future__ import annotations

import math
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .._util import update_entry_options
from .common import _fail, _is_valid_port, _need_rt, _resolve_masked_secret


@websocket_api.websocket_command({vol.Required("type"): "unihome/ecosystems"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_ecosystems(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return ESPHome :6060 nodes plus multi-ecosystem appliances and cameras."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from ..ecosystems import async_build_ecosystems_payload

    built = list(getattr(rt.stack, "platforms", None) or [])
    connection.send_result(
        msg["id"],
        await async_build_ecosystems_payload(
            hass, rt.esphome, rt.options, built_platforms=built, entry=rt.entry
        ),
    )


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/ecosystem_action",
    vol.Required("protocol"): vol.In((
        "thread",
        "zigbee",
        "aqara",
        "matter",
        "homekit",
        "ble",
        "lan_iot",
        "matter_bridge",
    )),
    vol.Required("action"): vol.In((
        "toggle",
        "save",
        "probe",
        "detect",
        "preview",
        "create",
        "update",
        "delete",
        "control",
        "export",
        "google_sync",
        "status",
    )),
    vol.Optional("enabled"): vol.Any(bool, str, None),
    vol.Optional("config", default=dict): dict,
    vol.Optional("bridge_id", default=""): str,
    vol.Optional("bridge_action", default=""): str,
    vol.Optional("target", default="hamh"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_ecosystem_action(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Toggle, configure, or probe a multi-ecosystem protocol or Matter bridge."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from ..ecosystems import (
        apply_aqara_update,
        async_build_ecosystems_payload,
        async_probe_protocol,
        normalize_ecosystems_config,
        validate_protocol_config,
    )

    protocol = str(msg["protocol"])
    action = str(msg["action"])
    raw_cfg = dict(msg.get("config") or {})
    built = list(getattr(rt.stack, "platforms", None) or [])
    cur_opts = getattr(rt, "options", None)
    rt_opts = cur_opts if isinstance(cur_opts, dict) else {}

    if protocol == "matter_bridge":
        from unihome.platforms.matter_bridge import MatterBridgeClientError

        from ..ecosystems.matter_bridge import matter_bridge_manager

        mgr = matter_bridge_manager(hass, rt.entry)
        try:
            if action == "status":
                connection.send_result(msg["id"], await mgr.async_summary(include_pairing_svg=True))
                return
            if action in ("toggle", "save"):
                patch = dict(raw_cfg)
                if "enabled" in msg and msg["enabled"] is not None:
                    patch["enabled"] = bool(msg["enabled"])
                await mgr.async_save_config(patch)
                connection.send_result(
                    msg["id"],
                    await async_build_ecosystems_payload(
                        hass, rt.esphome, rt_opts, built_platforms=built, entry=rt.entry
                    ),
                )
                return
            if action == "detect":
                connection.send_result(msg["id"], await mgr.async_detect_servers())
                return
            if action == "probe":
                connection.send_result(msg["id"], await mgr.async_probe())
                return
            if action == "preview":
                flt = raw_cfg.get("filter") if "filter" in raw_cfg else (raw_cfg or None)
                connection.send_result(msg["id"], await mgr.async_preview_filter(flt))
                return
            if action == "export":
                tgt = str(msg.get("target") or raw_cfg.get("target") or "hamh")
                connection.send_result(msg["id"], await mgr.async_export(tgt))
                return
            if action in ("create", "update", "delete"):
                bid = str(msg.get("bridge_id") or raw_cfg.get("bridge_id") or "")
                pl = raw_cfg.get("payload") if isinstance(raw_cfg.get("payload"), dict) else None
                connection.send_result(msg["id"], await mgr.async_bridge_crud(action, bridge_id=bid, payload=pl))
                return
            if action == "control":
                bact = str(msg.get("bridge_action") or raw_cfg.get("bridge_action") or "restart")
                bid = str(msg.get("bridge_id") or raw_cfg.get("bridge_id") or "")
                connection.send_result(msg["id"], await mgr.async_bridge_crud(bact, bridge_id=bid))
                return
            if action == "google_sync":
                connection.send_result(msg["id"], await mgr.async_google_sync())
                return
        except (ValueError, MatterBridgeClientError) as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
            return
        except Exception as err:
            _fail(connection, msg, err)
            return

    if action not in ("toggle", "save", "probe"):
        connection.send_error(msg["id"], "invalid_args", f"unsupported action {action} for {protocol}")
        return

    if action == "probe":
        if "enabled" in msg and msg["enabled"] is not None:
            raw_cfg["enabled"] = msg["enabled"]
        cur_cfg = normalize_ecosystems_config(rt_opts).get(protocol, {})
        cand_enabled = raw_cfg.get("enabled", cur_cfg.get("enabled", True))
        disabled = (cand_enabled == "off" or cand_enabled is False) if protocol == "aqara" else not bool(cand_enabled)
        if disabled:
            connection.send_error(msg["id"], "protocol_disabled", f"{protocol} is disabled")
            return
        try:
            res = await async_probe_protocol(hass, protocol, raw_cfg, rt_opts)
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
            return
        if res.get("error") == "protocol_disabled":
            connection.send_error(msg["id"], "protocol_disabled", f"{protocol} is disabled")
            return
        connection.send_result(msg["id"], res)
        return

    try:
        if protocol == "aqara":
            next_aq = apply_aqara_update(
                rt.option("aqara"),
                raw_cfg,
                enabled_override=msg.get("enabled"),
                has_enabled_override=("enabled" in msg),
            )
            next_opts = {**rt.entry.options, "aqara": next_aq}
            hass.config_entries.async_update_entry(rt.entry, options=next_opts)
        else:
            if "enabled" in msg and msg["enabled"] is not None:
                raw_cfg["enabled"] = bool(msg["enabled"])
            validated = validate_protocol_config(protocol, raw_cfg, rt_opts)
            eco_all = dict(rt.option("ecosystems") or {})
            eco_all[protocol] = validated
            next_opts = {**rt.entry.options, "ecosystems": eco_all}
            hass.config_entries.async_update_entry(rt.entry, options=next_opts)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
        return

    full_opts = {**rt_opts, **next_opts} if rt_opts else next_opts
    connection.send_result(
        msg["id"],
        await async_build_ecosystems_payload(
            hass, rt.esphome, full_opts, built_platforms=built, entry=rt.entry
        ),
    )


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

    from ..ecosystems import async_build_ecosystems_payload, async_sync_esphome_specs, is_esphome_enabled

    action = str(msg["action"])
    node_id = str(msg.get("node_id") or "").strip()

    if action == "save_config":
        esp_opt = dict(rt.option("esphome") or {})
        if "enabled" in msg:
            esp_opt["enabled"] = bool(msg["enabled"])
        esp_opt["yaml_dir"] = str(msg.get("yaml_dir") or "").strip()
        if "idle_ttl_s" in msg:
            raw_ttl = msg["idle_ttl_s"]
            if isinstance(raw_ttl, bool) or not isinstance(raw_ttl, (int, float)) or not math.isfinite(raw_ttl):
                connection.send_error(msg["id"], "invalid_args", "idle_ttl_s must be a finite number")
                return
            esp_opt["idle_ttl_s"] = max(10, min(3600, int(raw_ttl)))
            rt.esphome._idle_ttl_s = float(esp_opt["idle_ttl_s"])
        if "persistent" in msg:
            esp_opt["persistent"] = bool(msg["persistent"])
            rt.esphome.persistent = bool(esp_opt["persistent"])
        update_entry_options(hass, rt.entry, esphome=esp_opt)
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
        try:
            res = await upgrade_esphome_core()
        except Exception as err:
            _fail(connection, msg, err)
            return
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
    vol.Optional("provider"): vol.In(("sgcc", "csg")),
    vol.Optional("account", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("keep_password", default=False): bool,
    vol.Optional("auth_token", default=""): str,
    vol.Optional("keep_token", default=False): bool,
    vol.Optional("tariff_override", default=""): str,
    vol.Optional("daily_budget"): int,
    vol.Optional("fresh_hours", default=8): int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_sgcc_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save State Grid / CSG settings without echoing secrets."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    stored = dict(rt.option("sgcc") or {})
    provider = str(msg.get("provider") or stored.get("provider") or "sgcc").strip().lower()
    if provider not in ("sgcc", "csg"):
        provider = "sgcc"
    acct = str(msg.get("account") or "").strip() or str(stored.get("account") or "")
    pwd = _resolve_masked_secret(msg.get("password"), stored.get("password"), keep=bool(msg.get("keep_password")))
    tok = _resolve_masked_secret(
        msg.get("auth_token"),
        stored.get("auth_token"),
        keep=bool(msg.get("keep_token", True) if not msg.get("auth_token") else False),
    )
    raw_budget = msg["daily_budget"] if "daily_budget" in msg else stored.get("daily_budget", 2)
    if raw_budget is None and "daily_budget" not in msg:
        raw_budget = 2
    raw_fresh = msg.get("fresh_hours", 8)
    if (
        isinstance(raw_budget, bool)
        or not isinstance(raw_budget, int)
        or isinstance(raw_fresh, bool)
        or not isinstance(raw_fresh, int)
    ):
        connection.send_error(msg["id"], "invalid_args", "daily_budget and fresh_hours must be integers")
        return
    saved = {
        "enabled": bool(msg.get("enabled", False)),
        "provider": provider,
        "account": acct,
        "password": pwd,
        "auth_token": tok,
        "tariff_override": str(msg.get("tariff_override") or "").strip(),
        "daily_budget": max(1, min(5, raw_budget)),
        "fresh_hours": max(1, min(48, raw_fresh)),
    }
    update_entry_options(hass, rt.entry, sgcc=saved)
    rt.sgcc.start()
    connection.send_result(msg["id"], {"ok": True, "sgcc": await rt.sgcc.async_status_payload()})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/sgcc_sync",
    vol.Optional("force", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_sgcc_sync(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Trigger an in-process State Grid / CSG sync and import HA Energy statistics."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        res = await rt.sgcc.async_sync(force=bool(msg.get("force", False)))
    except Exception as err:
        connection.send_error(msg["id"], "sgcc_sync_failed", str(err))
        return
    connection.send_result(msg["id"], res)


def _save_csg_token(hass: HomeAssistant, rt: Any, token: str) -> None:
    stored = dict(rt.option("sgcc") or {})
    stored["provider"] = "csg"
    stored["auth_token"] = token
    update_entry_options(hass, rt.entry, sgcc=stored)
    rt.sgcc.start()


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/csg_qr_start",
    vol.Optional("channel", default="app"): vol.In(("app", "wechat", "alipay")),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_csg_qr_start(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Start China Southern Power Grid QR login flow."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        res = await rt.sgcc.async_csg_qr_start(str(msg.get("channel") or "app"))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/csg_qr_poll",
    vol.Required("login_id"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_csg_qr_poll(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Poll CSG QR login status and store auth_token once confirmed."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        done, token = await rt.sgcc.async_csg_qr_poll(str(msg["login_id"]))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    if not done:
        connection.send_result(msg["id"], {"done": False})
        return
    _save_csg_token(hass, rt, token)
    connection.send_result(msg["id"], {"done": True, "sgcc": await rt.sgcc.async_status_payload()})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/csg_sms_send",
    vol.Required("phone"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_csg_sms_send(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Send CSG SMS verification code."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        ok = await rt.sgcc.async_csg_sms_send(str(msg["phone"]))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    connection.send_result(msg["id"], {"ok": bool(ok)})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/csg_sms_login",
    vol.Required("phone"): str,
    vol.Required("code"): str,
    vol.Optional("password", default=""): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_csg_sms_login(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Complete CSG SMS (or password+SMS) login and store auth_token."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        token = await rt.sgcc.async_csg_sms_login(
            str(msg["phone"]),
            str(msg["code"]),
            str(msg.get("password") or ""),
        )
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    _save_csg_token(hass, rt, token)
    connection.send_result(msg["id"], {"ok": True, "sgcc": await rt.sgcc.async_status_payload()})


CSG_COMMANDS = (ws_csg_qr_start, ws_csg_qr_poll, ws_csg_sms_send, ws_csg_sms_login)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/haier_probe",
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
    vol.Optional("app_source", default="app"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_haier_probe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Probe a Haier LAN appliance, sweep UDP 7083, or manage Haier cloud account & sync."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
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
                    app_source=str(msg.get("app_source") or "app"),
                )
                synced = await mgr.async_sync_devices(rt)
                connection.send_result(msg["id"], {**synced, "haier_account": acct})
            else:
                connection.send_result(msg["id"], await mgr.async_sync_devices(rt))
        except HaierCloudError as err:
            connection.send_error(msg["id"], err.code, str(err)[:200])
        except Exception as err:
            _fail(connection, msg, err)
        return

    from unihome.platforms.haier import probe_haier_lan

    from ..core.redact import MASK

    host = str(msg.get("host") or "").strip()
    if not host:
        connection.send_error(msg["id"], "invalid_args", "host is required")
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return
    raw_key = str(msg.get("key") or "")
    if raw_key == MASK or not raw_key:
        for d in (rt.option("haier") or {}).get("devices") or []:
            if isinstance(d, dict) and d.get("host") == host and d.get("key"):
                raw_key = str(d["key"])
                break
    try:
        res = await probe_haier_lan(
            host=host,
            port=port,
            mac=str(msg.get("mac") or "").strip(),
            key=raw_key,
            model=str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        )
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/haier_save",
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
})
@websocket_api.require_admin
@callback
def ws_haier_save(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save, update, or remove a Haier local LAN appliance without echoing its key."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from ..ecosystems import redact_haier_devices

    del_host = str(msg.get("delete_host") or "").strip()
    cur = dict(rt.option("haier") or {})
    devs = [dict(d) for d in (cur.get("devices") or []) if isinstance(d, dict)]
    if del_host:
        devs = [d for d in devs if d.get("host") != del_host]
        saved = {"enabled": bool(devs) and bool(cur.get("enabled", True)), "devices": devs}
        update_entry_options(hass, rt.entry, haier=saved)
        connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(devs)})
        return

    host = str(msg.get("host") or "").strip()
    if not host:
        connection.send_error(msg["id"], "invalid_args", "host is required")
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return
    existing = next((d for d in devs if d.get("host") == host), None)
    final_key = (
        _resolve_masked_secret(msg.get("key"), existing.get("key"), keep=bool(msg.get("keep_key")))
        if existing is not None
        else str(msg.get("key") or "")
    )
    rec = {
        "host": host,
        "port": port,
        "mac": str(msg.get("mac") or "").strip(),
        "key": final_key,
        "model": str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        "name": str(msg.get("name") or "").strip() or (existing.get("name") if existing else ""),
        "enabled": bool(msg.get("enabled", True)),
    }
    vers = msg.get("localkey_version")
    if isinstance(vers, int) and not isinstance(vers, bool):
        rec["localkey_version"] = vers
    elif existing is not None and "localkey_version" in existing:
        rec["localkey_version"] = existing["localkey_version"]
    if existing is not None:
        existing.update(rec)
    else:
        devs.append(rec)
    saved = {"enabled": bool(cur.get("enabled", False) or rec["enabled"]), "devices": devs}
    update_entry_options(hass, rt.entry, haier=saved)
    connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(devs)})
