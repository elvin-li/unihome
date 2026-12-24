# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import ecosystems as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


@make_ws_cmd("unihome/esphome_action", {
    vol.Required("action"): vol.In((
        "connect",
        "disconnect",
        "switch",
        "save_config",
        "refresh",
        "ota_update",
        "upgrade_core",
        "scan_nodes",
        "add_node",
        "remove_node",
        "yaml_list",
        "yaml_read",
        "yaml_save",
        "yaml_validate",
        "yaml_delete",
        "scan_proxies",
        "add_proxy",
        "enable_proxy",
        "update_proxy",
        "remove_proxy",
        "test_proxy",
        "mesh_sync_keys",
        "ble_discover_join",
        "ble_discover",
        "ble_self_heal",
        "mesh_rotate_addr",
        "mesh_reconnect_gatt",
        "probe_router_ble",
        "save_router_ble",
        "remove_router_ble",
        "restore_router_ble",
    )),
    vol.Optional("node_id", default=""): str,
    vol.Optional("entity", default="A1.开关"): str,
    vol.Optional("state"): bool,
    vol.Optional("enabled"): bool,
    vol.Optional("control_enabled"): bool,
    vol.Optional("mode"): str,
    vol.Optional("lan_port"): vol.Any(int, None),
    vol.Optional("yaml_dir", default=""): str,
    vol.Optional("idle_ttl_s"): vol.Any(int, float),
    vol.Optional("persistent"): bool,
    vol.Optional("host", default=""): str,
    vol.Optional("port"): vol.Any(int, None),
    vol.Optional("user", default=""): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("room", default=""): str,
    vol.Optional("name", default=""): str,
    vol.Optional("friendly_name", default=""): str,
    vol.Optional("noise_psk", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("mac", default=""): str,
    vol.Optional("did", default=""): str,
    vol.Optional("proxy_id", default=""): str,
    vol.Optional("config", default=dict): dict,
    vol.Optional("filename", default=""): str,
    vol.Optional("content", default=""): str,
    vol.Optional("template", default=""): str,
    vol.Optional("create_only", default=False): bool,
}, pass_rt=True)
async def ws_esphome_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Control an ESPHome node, save settings, OTA-flash firmware, manage YAML configs & proxies, or upgrade core."""
    from unihome.platforms.esphome import (
        delete_yaml_config,
        get_esphome_versions,
        list_yaml_configs,
        ota_update_node,
        read_yaml_config,
        render_yaml_template,
        save_yaml_config,
        upgrade_esphome_core,
        validate_yaml_config,
    )

    from ..ecosystems import is_esphome_enabled

    action = str(msg["action"])
    if action in _ESPHOME_PROXY_MESH_ACTIONS:
        try:
            await _handle_esphome_proxy_or_mesh(hass, connection, msg, rt, action)
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

    node_id = str(msg.get("node_id") or "").strip()

    if action == "save_config":
        esp_opt = dict(rt.option("esphome") or {})
        if "enabled" in msg:
            esp_opt["enabled"] = bool(msg["enabled"])
        try:
            raw_req_dir = str(msg.get("yaml_dir") or "").strip()
            raw_prev_dir = str(esp_opt.get("yaml_dir") or "").strip()

            def _resolve_save_dir() -> str:
                if (
                    raw_req_dir
                    and raw_prev_dir
                    and Path(raw_req_dir).is_absolute()
                    and Path(raw_prev_dir).is_absolute()
                    and Path(raw_req_dir).resolve() == Path(raw_prev_dir).resolve()
                ):
                    return _validate_saved_esphome_yaml_dir(hass, raw_prev_dir)
                return _validate_esphome_yaml_dir(hass, raw_req_dir)

            esp_opt["yaml_dir"] = await run_blocking(hass, _resolve_save_dir)
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
            return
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
        try:
            update_entry_options(hass, rt.entry, esphome=esp_opt)
            next_opts = {**rt.options, "esphome": esp_opt}
            if not bool(esp_opt.get("enabled", True)):
                prev_specs = _snapshot_esphome_specs(rt)
                await rt.esphome.async_close()
                rt.esphome.set_specs([])
                bridge = getattr(rt, "_esphome_bridge", None)
                cleanup_fn = getattr(bridge, "cleanup_removed_node", None) if bridge is not None else None
                if prev_specs and callable(cleanup_fn):
                    for nid, sp in prev_specs.items():
                        with contextlib.suppress(Exception):
                            cleanup_fn(nid, sp)
                _push_panel_after_esphome_sync(rt)
            else:
                await _sync_esphome_and_attach(hass, rt, esp_opt["yaml_dir"], next_opts)
                if rt.esphome.persistent:
                    await rt.esphome.start_persistent()
            payload = await _ecosystems_payload(hass, rt, next_opts)
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
            return
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], payload)
        return

    if not is_esphome_enabled(rt.options):
        connection.send_error(msg["id"], "esphome_disabled", "ESPHome integration is disabled")
        return

    if action == "refresh":
        try:
            esp_opt = rt.option("esphome") or {}
            if hasattr(rt, "esphome_bridge") and rt.esphome_bridge is not None:
                await rt.esphome_bridge.async_refresh_versions(force=True)
            else:
                await get_esphome_versions(force=True)
            await _sync_esphome_and_attach(hass, rt, str(esp_opt.get("yaml_dir") or ""), rt.options)
            if rt.esphome.persistent:
                with contextlib.suppress(Exception):
                    await rt.esphome.start_persistent()
            payload = await _ecosystems_payload(hass, rt)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "payload": payload})
        return

    if action == "upgrade_core":
        try:
            res = await upgrade_esphome_core()
            await rt.esphome_bridge.async_refresh_versions(force=True)
            if not res.get("ok"):
                connection.send_error(
                    msg["id"],
                    "upgrade_failed",
                    scrub(str(res.get("error") or "upgrade failed"))[:200],
                )
                return
            payload = await _ecosystems_payload(hass, rt)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "result": res, "payload": payload})
        return

    if action in ("yaml_list", "yaml_read", "yaml_save", "yaml_validate", "yaml_delete"):
        esp_opt = rt.option("esphome") or {}
        raw_msg_dir = str(msg.get("yaml_dir") or "").strip()
        filename = str(msg.get("filename") or "").strip()
        try:
            yaml_dir = await run_blocking(hass, _resolve_esphome_yaml_action_dir, hass, esp_opt, raw_msg_dir)
            if action == "yaml_list":
                files = await list_yaml_configs(yaml_dir)
                connection.send_result(msg["id"], {"ok": True, "yaml_dir": yaml_dir, "files": files})
                return
            _reject_ha_core_yaml_filename(filename)
            if action == "yaml_read":
                res = await read_yaml_config(yaml_dir, filename)
                connection.send_result(msg["id"], res)
                return
            if action == "yaml_validate":
                res = await validate_yaml_config(yaml_dir, filename)
                connection.send_result(msg["id"], res)
                return
            if action == "yaml_save":
                raw_content = str(msg.get("content") or "")
                tpl_id = str(msg.get("template") or "").strip()
                create_only = bool(msg.get("create_only"))
                if create_only and not raw_content and tpl_id:
                    raw_content = render_yaml_template(
                        tpl_id,
                        filename,
                        friendly_name=str(msg.get("friendly_name") or "").strip(),
                    )
                res = await save_yaml_config(
                    yaml_dir, filename, raw_content, create_only=create_only
                )
                if not res.get("ok"):
                    connection.send_result(msg["id"], res)
                    return
                if create_only:
                    res["content"] = raw_content
            else:
                res = await delete_yaml_config(yaml_dir, filename)
                if not res.get("ok"):
                    connection.send_result(msg["id"], res)
                    return
            sync_dir = yaml_dir
            raw_saved_dir = str(esp_opt.get("yaml_dir") or "").strip()
            if raw_saved_dir:
                with contextlib.suppress(ValueError):
                    sync_dir = (await run_blocking(hass, _validate_saved_esphome_yaml_dir, hass, raw_saved_dir)) or yaml_dir
            next_opts = rt.options
            if action == "yaml_save" and isinstance(esp_opt, Mapping) and esp_opt.get("ignored_nodes"):
                stem_key = Path(filename).stem.strip().lower()
                prune_keys = {k for k in (stem_key, _node_id_slug(stem_key).lower()) if k}
                prev_ign = [str(x).strip() for x in (esp_opt.get("ignored_nodes") or ()) if str(x).strip()]
                next_ign = [x for x in prev_ign if x.lower() not in prune_keys]
                if len(next_ign) != len(prev_ign):
                    upd_esp = dict(esp_opt)
                    if next_ign:
                        upd_esp["ignored_nodes"] = next_ign
                    else:
                        upd_esp.pop("ignored_nodes", None)
                    update_entry_options(hass, rt.entry, esphome=upd_esp)
                    next_opts = {**rt.options, "esphome": upd_esp}
            await _sync_esphome_and_attach(hass, rt, sync_dir, next_opts)
            files = await list_yaml_configs(yaml_dir)
            payload = await _ecosystems_payload(hass, rt, next_opts)
            connection.send_result(
                msg["id"], {**res, "files": files, "payload": payload}
            )
        except (ValueError, FileNotFoundError) as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

    if action == "scan_nodes":
        try:
            candidates = await _scan_esphome_nodes(hass, rt)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "candidates": candidates, "count": len(candidates)})
        return

    if action == "add_node":
        raw_cfg = msg.get("config") or {}
        try:
            host, port = _parse_esphome_host_port(msg, raw_cfg, "esphome host")
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
            return
        friendly = str(msg.get("friendly_name") or raw_cfg.get("friendly_name") or msg.get("name") or "").strip()
        nid = str(msg.get("node_id") or raw_cfg.get("node_id") or _node_id_slug(friendly or host)).strip()
        esp_opt = dict(rt.option("esphome") or {})
        nodes_cfg = [dict(n) for n in (esp_opt.get("nodes") or ()) if isinstance(n, dict)]
        existing = next(
            (n for n in nodes_cfg if str(n.get("node_id") or "") == nid or str(n.get("host") or "") == host),
            None,
        )
        row = dict(existing or {})
        row["node_id"] = str(row.get("node_id") or nid)
        row["name"] = str(msg.get("name") or row.get("name") or row["node_id"])
        row["friendly_name"] = friendly or str(row.get("friendly_name") or row["name"])
        row["host"] = host
        row["port"] = port
        mac_val = str(msg.get("mac") or raw_cfg.get("mac") or row.get("mac") or "").strip().upper()
        if mac_val:
            row["mac"] = mac_val
        _apply_esphome_secrets(row, msg, raw_cfg)
        if existing is None:
            nodes_cfg.append(row)
        else:
            existing.update(row)
        esp_opt["nodes"] = nodes_cfg
        if esp_opt.get("ignored_nodes"):
            unignore = {row["node_id"].lower(), row["name"].lower()}
            next_ign = [
                str(x).strip()
                for x in (esp_opt.get("ignored_nodes") or ())
                if str(x).strip() and str(x).strip().lower() not in unignore
            ]
            if next_ign:
                esp_opt["ignored_nodes"] = next_ign
            else:
                esp_opt.pop("ignored_nodes", None)
        esp_opt.setdefault("enabled", True)
        try:
            update_entry_options(hass, rt.entry, esphome=esp_opt)
            next_opts = {**rt.options, "esphome": esp_opt}
            await _sync_esphome_and_attach(hass, rt, str(esp_opt.get("yaml_dir") or ""), next_opts)
            if rt.esphome.persistent:
                with contextlib.suppress(Exception):
                    await rt.esphome.connect(row["node_id"])
            payload = await _ecosystems_payload(hass, rt, next_opts)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "node_id": row["node_id"], "payload": payload})
        return

    if action == "remove_node":
        host_raw = str(msg.get("host") or "").strip()
        if not node_id and not host_raw:
            connection.send_error(msg["id"], "invalid_args", "node_id or host is required")
            return
        esp_opt = dict(rt.option("esphome") or {})
        existing_spec = rt.esphome.get_spec(node_id) if node_id else None
        nodes_cfg = [dict(n) for n in (esp_opt.get("nodes") or ()) if isinstance(n, dict)]
        next_nodes = [
            n
            for n in nodes_cfg
            if (not node_id or str(n.get("node_id") or "") != node_id)
            and (not host_raw or str(n.get("host") or "") != host_raw)
        ]
        dirty = False
        removed_manual = len(next_nodes) != len(nodes_cfg)
        if removed_manual:
            esp_opt["nodes"] = next_nodes
            dirty = True
        had_yaml = bool(existing_spec and getattr(existing_spec, "yaml_path", ""))
        if node_id and (had_yaml or not removed_manual):
            ignored = {
                str(x).strip().lower()
                for x in (esp_opt.get("ignored_nodes") or ())
                if str(x).strip()
            }
            ignored.add(node_id.lower())
            spec_name = str(getattr(existing_spec, "name", "") or "").strip().lower() if existing_spec else ""
            if spec_name:
                ignored.add(spec_name)
            esp_opt["ignored_nodes"] = sorted(ignored)
            dirty = True
        if dirty:
            update_entry_options(hass, rt.entry, esphome=esp_opt)
        next_opts = {**rt.options, "esphome": esp_opt}
        try:
            if node_id and node_id in rt.esphome.node_ids():
                with contextlib.suppress(Exception):
                    await rt.esphome.disconnect(node_id)
            await _sync_esphome_and_attach(hass, rt, str(esp_opt.get("yaml_dir") or ""), next_opts)
            payload = await _ecosystems_payload(hass, rt, next_opts)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "removed": node_id or host_raw, "payload": payload})
        return

    if not node_id:
        connection.send_error(msg["id"], "invalid_args", "node_id is required")
        return

    try:
        esp_opt = rt.option("esphome") or {}
        if action == "ota_update" or rt.esphome.get_spec(node_id) is None:
            await _sync_esphome_and_attach(
                hass, rt, str(esp_opt.get("yaml_dir") or ""), rt.options, push_panel=False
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
        connection.send_error(msg["id"], "not_found", scrub(str(err))[:200])
        return
    except PermissionError as err:
        connection.send_error(msg["id"], "forbidden", scrub(str(err))[:200])
        return
    except Exception as err:
        _fail(connection, msg, err)
        return

    connection.send_result(msg["id"], {"ok": True, "node": node})
@make_ws_cmd("unihome/sgcc_status", pass_rt=True)
async def ws_sgcc_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return redacted State Grid (95598) status, budget, and cached Energy summaries."""
    await _answer(connection, msg, rt.sgcc.async_status_payload)
@make_ws_cmd("unihome/sgcc_save", {
    vol.Optional("enabled", default=False): bool,
    vol.Optional("provider"): vol.In(("sgcc", "csg")),
    vol.Optional("account", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("keep_password", default=False): bool,
    vol.Optional("sgcc_session", default=""): str,
    vol.Optional("auth_token", default=""): str,
    vol.Optional("keep_token"): bool,
    vol.Optional("tariff_override", default=""): str,
    vol.Optional("daily_budget"): int,
    vol.Optional("fresh_hours", default=8): int,
}, pass_rt=True)
async def ws_sgcc_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Save State Grid / CSG settings without echoing secrets."""
    stored = dict(rt.option("sgcc") or {})
    provider = str(msg.get("provider") or stored.get("provider") or "sgcc").strip().lower()
    if provider not in ("sgcc", "csg"):
        provider = "sgcc"
    acct = str(msg.get("account") or "").strip() or str(stored.get("account") or "")
    pwd = _resolve_masked_secret(msg.get("password"), stored.get("password"), keep=bool(msg.get("keep_password")))
    raw_sgcc_session = str(msg.get("sgcc_session") or "").strip()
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
    try:
        explicit_pwd = bool(str(msg.get("password") or ""))
        creds_changed = acct != stored.get("account") or pwd != stored.get("password")
        if raw_sgcc_session:
            await rt.sgcc.async_import_sgcc_session(raw_sgcc_session, account=acct)
        if saved != stored:
            update_entry_options(hass, rt.entry, sgcc=saved)
            rt.sgcc.start()
        elif raw_sgcc_session and saved["enabled"]:
            rt.sgcc.start()
        if explicit_pwd or creds_changed:
            await rt.sgcc.async_clear_bad_password_cache()
        status = await rt.sgcc.async_status_payload()
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"ok": True, "sgcc": status})
@make_ws_cmd("unihome/sgcc_sync", {vol.Optional("force", default=False): bool}, pass_rt=True)
async def ws_sgcc_sync(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Trigger an in-process State Grid / CSG sync and import HA Energy statistics."""
    from unihome.platforms.sgcc.client import ApiError

    await _answer_scrubbed(
        connection,
        msg,
        lambda: rt.sgcc.async_sync(force=bool(msg.get("force", False))),
        ((ApiError, "sgcc_sync_failed"),),
    )
def _save_csg_token(hass: HomeAssistant, rt: Any, token: str) -> None:
    stored = dict(rt.option("sgcc") or {})
    stored["provider"] = "csg"
    stored["auth_token"] = token
    update_entry_options(hass, rt.entry, sgcc=stored)
    rt.sgcc.start()
@make_ws_cmd("unihome/csg_qr_start", {
    vol.Optional("channel", default="app"): vol.In(("app", "wechat", "alipay")),
}, pass_rt=True)
async def ws_csg_qr_start(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Start China Southern Power Grid QR login flow."""
    from unihome.platforms.sgcc.client import ApiError

    await _answer_scrubbed(
        connection,
        msg,
        lambda: rt.sgcc.async_csg_qr_start(str(msg.get("channel") or "app")),
        ((ApiError, "csg_auth_failed"),),
    )
@make_ws_cmd("unihome/csg_qr_poll", {vol.Required("login_id"): str}, pass_rt=True)
async def ws_csg_qr_poll(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Poll CSG QR login status and store auth_token once confirmed."""
    from unihome.platforms.sgcc.client import ApiError

    try:
        done, token = await rt.sgcc.async_csg_qr_poll(str(msg["login_id"]))
    except ApiError as err:
        connection.send_error(msg["id"], "csg_auth_failed", _scrub_err_msg(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    if not done:
        connection.send_result(msg["id"], {"done": False})
        return
    try:
        _save_csg_token(hass, rt, token)
        status = await rt.sgcc.async_status_payload()
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"done": True, "sgcc": status})
@make_ws_cmd("unihome/csg_sms_send", {vol.Required("phone"): str}, pass_rt=True)
async def ws_csg_sms_send(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Send CSG SMS verification code."""
    from unihome.platforms.sgcc.client import ApiError

    async def _work() -> dict[str, Any]:
        return {"ok": bool(await rt.sgcc.async_csg_sms_send(str(msg["phone"])))}

    await _answer_scrubbed(connection, msg, _work, ((ApiError, "csg_auth_failed"),))
@make_ws_cmd("unihome/csg_sms_login", {
    vol.Required("phone"): str,
    vol.Required("code"): str,
    vol.Optional("password", default=""): str,
}, pass_rt=True)
async def ws_csg_sms_login(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Complete CSG SMS (or password+SMS) login and store auth_token."""
    from unihome.platforms.sgcc.client import ApiError

    try:
        token = await rt.sgcc.async_csg_sms_login(
            str(msg["phone"]),
            str(msg["code"]),
            str(msg.get("password") or ""),
        )
    except ApiError as err:
        connection.send_error(msg["id"], "csg_auth_failed", _scrub_err_msg(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    try:
        _save_csg_token(hass, rt, token)
        status = await rt.sgcc.async_status_payload()
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"ok": True, "sgcc": status})
@make_ws_cmd("unihome/sgcc_sms_send", {vol.Required("phone"): str}, pass_rt=True)
async def ws_sgcc_sms_send(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Send 95598 native App SMS verification code."""
    from unihome.platforms.sgcc.client import ApiError

    async def _work() -> dict[str, Any]:
        res = await rt.sgcc.async_sgcc_sms_send(str(msg["phone"]))
        return {"ok": True, **res}

    await _answer_scrubbed(connection, msg, _work, ((ApiError, "sgcc_auth_failed"),))
