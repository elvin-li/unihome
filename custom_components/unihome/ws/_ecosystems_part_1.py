# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import ecosystems as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


_ROUTER_BLE_LAZY = frozenset({
    "RouterBleProxyConfig",
    "probe_router_ble_ssh",
    "restore_router_ble_ssh",
})
def __getattr__(name: str) -> Any:
    if name in _ROUTER_BLE_LAZY:
        from unihome.ble import router_ssh_proxy as _rsp

        val = getattr(_rsp, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
def _scrub_err_msg(err: BaseException) -> str:
    """Scrub secrets/tokens from exception messages before returning to WebSocket clients."""
    return scrub(str(err))[:200]
async def _answer_scrubbed(
    connection: Any,
    msg: dict,
    work: Any,
    errors: tuple[tuple[type[BaseException], str | None], ...] = (),
) -> None:
    """Run ``await work()`` and scrub mapped exception messages before sending WS errors."""
    try:
        res = await work()
    except Exception as err:
        for etype, code in errors:
            if isinstance(err, etype):
                connection.send_error(msg["id"], code or getattr(err, "code", "failed"), _scrub_err_msg(err))
                return
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], res)
def _first_callable(obj: Any, *names: str) -> Any:
    for name in names:
        if callable(fn := getattr(obj, name, None)):
            return fn
    return None
def _push_panel_after_esphome_sync(rt: Any) -> None:
    if getattr(rt, "_stopped", False):
        return
    push = getattr(rt, "panel_push", None)
    if not callable(push):
        return
    has_subs_fn = getattr(rt, "_has_panel_subs", None)
    has_subs = has_subs_fn() if callable(has_subs_fn) else bool(getattr(rt, "_panel_subs", None))
    if not has_subs:
        return
    devs_fn = getattr(rt, "devices_payload", None)
    if callable(devs_fn):
        with contextlib.suppress(Exception):
            push("devices", devs_fn())
    rows_fn = getattr(rt, "transport_rows", None)
    counts_fn = getattr(rt, "counts", None)
    hubs_fn = getattr(rt, "hubs_payload", None)
    if callable(rows_fn) and callable(counts_fn) and callable(hubs_fn):
        with contextlib.suppress(Exception):
            rows = rows_fn()
            esp_px_fn = getattr(rt, "esphome_ble_proxies_payload", None)
            push("status", {
                "counts": counts_fn(),
                "transports": rows,
                "hubs": hubs_fn(rows),
                "esphome_ble_proxies": esp_px_fn() if callable(esp_px_fn) else [],
                "excluded": len(getattr(rt, "excluded", ()) or ()),
            })
def _snapshot_esphome_specs(rt: Any) -> dict[str, Any]:
    mgr = getattr(rt, "esphome", None)
    node_ids_fn = getattr(mgr, "node_ids", None)
    get_spec_fn = getattr(mgr, "get_spec", None)
    if not (callable(node_ids_fn) and callable(get_spec_fn)):
        return {}
    try:
        return {nid: get_spec_fn(nid) for nid in node_ids_fn()}
    except Exception:
        return {}
async def _sync_esphome_and_attach(
    hass: HomeAssistant,
    rt: Any,
    yaml_dir: str,
    options: dict[str, Any],
    *,
    push_panel: bool = True,
) -> None:
    prev_specs = _snapshot_esphome_specs(rt)
    await _eco_mod.async_sync_esphome_specs(hass, rt.esphome, yaml_dir=yaml_dir, options=options)
    _ensure_mesh_pool_attached(rt)
    mgr = getattr(rt, "esphome", None)
    node_ids_fn = getattr(mgr, "node_ids", None)
    next_nids = set(node_ids_fn()) if callable(node_ids_fn) else set()
    bridge = getattr(rt, "_esphome_bridge", None)
    cleanup_fn = getattr(bridge, "cleanup_removed_node", None) if bridge is not None else None
    if prev_specs and callable(cleanup_fn):
        for nid, sp in prev_specs.items():
            if nid not in next_nids:
                with contextlib.suppress(Exception):
                    cleanup_fn(nid, sp)
    if push_panel:
        _push_panel_after_esphome_sync(rt)
async def _ecosystems_payload(
    hass: HomeAssistant,
    rt: Any,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    built = list(getattr(getattr(rt, "stack", None), "platforms", None) or [])
    await run_blocking(hass, _bridges_mod.warm_homekit_storage_paired_cache, hass)
    opts = rt.options if options is None else options
    return await _eco_mod.async_build_ecosystems_payload(
        hass, rt.esphome, opts, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
    )
async def _ble_self_heal_result(rt: Any) -> dict[str, Any]:
    fn = getattr(rt, "async_self_heal_ble_mesh", None)
    res = await fn(force=True) if callable(fn) else {
        "ok": True,
        "scanned_unprovisioned": 0,
        "healed_count": 0,
        "healed": [],
        "history": [],
    }
    return {"ok": True, **(res if isinstance(res, dict) else {})}
@make_ws_cmd("unihome/ecosystems", pass_rt=True)
async def ws_ecosystems(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return ESPHome :6060 nodes plus multi-ecosystem appliances and cameras."""
    await _answer(
        connection,
        msg,
        lambda: _ecosystems_payload(hass, rt),
        ((ValueError, "invalid_args"), (TypeError, "invalid_args")),
    )
@make_ws_cmd("unihome/ecosystem_action", {
    vol.Required("protocol"): vol.In((
        "thread",
        "zigbee",
        "aqara",
        "matter",
        "homekit",
        "ble",
        "lan_iot",
        "matter_bridge",
        "lan_brands",
        "esphome",
        "video",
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
        "quick_setup",
        "scan",
        "connect_ready",
        "import_ha",
        "hc_oauth_start",
        "hc_oauth_submit",
        "hc_import_profile",
        "hue_pair",
        "g2h_enable",
        "g2h_restore",
        "g2h_ir_led",
        "save_source",
        "delete_source",
        "probe_source",
        "refresh_still",
        "xm_qr_start",
        "xm_qr_poll",
        "xm_pwd_login",
        "xm_verify_2fa",
        "xm_logout",
        "pair_lock",
        "hibernate",
        "archive_save",
        "archive_device_save",
        "archive_sync",
        "archive_list",
        "archive_delete",
        "ble_self_heal",
    )),
    vol.Optional("brand", default=""): str,
    vol.Optional("enabled"): vol.Any(bool, str, None),
    vol.Optional("config", default=dict): dict,
    vol.Optional("bridge_id", default=""): str,
    vol.Optional("bridge_action", default=""): str,
    vol.Optional("target", default="hamh"): str,
    vol.Optional("preset", default="google_safe"): str,
    vol.Optional("areas"): vol.Any(None, [str]),
}, pass_rt=True)
async def ws_ecosystem_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Toggle, configure, or probe a multi-ecosystem protocol or Matter bridge."""
    protocol = str(msg["protocol"])
    action = str(msg["action"])
    raw_cfg = msg.get("config") or {}
    cur_opts = getattr(rt, "options", None)
    rt_opts = cur_opts if isinstance(cur_opts, dict) else {}

    if protocol in ("ble", "esphome") and action == "ble_self_heal":
        connection.send_result(msg["id"], await _ble_self_heal_result(rt))
        return

    if protocol == "video":
        video = getattr(rt, "video", None)
        if video is None:
            connection.send_error(msg["id"], "not_supported", "video subsystem is not initialized")
            return
        await _answer(
            connection,
            msg,
            lambda: video.async_handle_ws_action(action, msg),
            ((ValueError, "invalid_args"),),
        )
        return

    if protocol == "lan_brands":
        await _answer(
            connection,
            msg,
            lambda: _lan_brands_mod.async_handle_lan_brands_action(hass, rt.entry, rt, action, msg),
            ((ValueError, "invalid_args"),),
        )
        return

    if protocol == "matter_bridge":
        mgr = _matter_bridge_mod.matter_bridge_manager(hass, rt.entry)
        async def _mb_work() -> dict[str, Any]:
            bid = str(msg.get("bridge_id") or raw_cfg.get("bridge_id") or "")
            if action == "status":
                return await mgr.async_summary(include_pairing_svg=True)
            if action in ("toggle", "save"):
                patch = dict(raw_cfg)
                if "enabled" in msg and msg["enabled"] is not None:
                    patch["enabled"] = bool(msg["enabled"])
                await mgr.async_save_config(patch)
                return await _ecosystems_payload(hass, rt, rt_opts)
            if action == "detect":
                return await mgr.async_detect_servers()
            if action == "probe":
                return await mgr.async_probe()
            if action == "preview":
                return await mgr.async_preview_filter(raw_cfg.get("filter") if "filter" in raw_cfg else (raw_cfg or None))
            if action == "export":
                return await mgr.async_export(str(msg.get("target") or raw_cfg.get("target") or "hamh"))
            if action in ("create", "update", "delete"):
                pl = raw_cfg.get("payload") if isinstance(raw_cfg.get("payload"), dict) else None
                return await mgr.async_bridge_crud(action, bridge_id=bid, payload=pl)
            if action == "control":
                return await mgr.async_bridge_crud(
                    str(msg.get("bridge_action") or raw_cfg.get("bridge_action") or "restart"),
                    bridge_id=bid,
                )
            if action == "google_sync":
                return await mgr.async_google_sync()
            if action == "quick_setup":
                areas = msg.get("areas") if "areas" in msg else raw_cfg.get("areas")
                return await mgr.async_quick_setup(
                    preset=str(msg.get("preset") or raw_cfg.get("preset") or "google_safe"),
                    areas=areas,
                )
            raise ValueError(f"unsupported action {action} for {protocol}")

        await _answer(
            connection,
            msg,
            _mb_work,
            ((ValueError, "invalid_args"), (MatterBridgeClientError, "invalid_args")),
        )
        return

    if action not in ("toggle", "save", "probe"):
        connection.send_error(msg["id"], "invalid_args", f"unsupported action {action} for {protocol}")
        return

    if action == "probe":
        probe_cfg = dict(raw_cfg)
        if "enabled" in msg and msg["enabled"] is not None:
            probe_cfg["enabled"] = msg["enabled"]
        cur_cfg = _eco_mod.normalize_ecosystems_config(rt_opts).get(protocol, {})
        cand_enabled = probe_cfg.get("enabled", cur_cfg.get("enabled", True))
        disabled = (cand_enabled == "off" or cand_enabled is False) if protocol == "aqara" else not bool(cand_enabled)
        if disabled:
            connection.send_error(msg["id"], "protocol_disabled", f"{protocol} is disabled")
            return
        try:
            res = await _eco_mod.async_probe_protocol(hass, protocol, probe_cfg, rt_opts)
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
            return
        except Exception as err:
            _fail(connection, msg, err)
            return
        if res.get("error") == "protocol_disabled":
            connection.send_error(msg["id"], "protocol_disabled", f"{protocol} is disabled")
            return
        connection.send_result(msg["id"], res)
        return

    try:
        if protocol == "aqara":
            next_aq = _eco_mod.apply_aqara_update(
                rt.option("aqara"),
                raw_cfg,
                enabled_override=msg.get("enabled"),
                has_enabled_override=("enabled" in msg),
            )
            next_opts = update_entry_options(hass, rt.entry, aqara=next_aq)
        else:
            save_cfg = dict(raw_cfg)
            if "enabled" in msg and msg["enabled"] is not None:
                save_cfg["enabled"] = bool(msg["enabled"])
            validated = _eco_mod.validate_protocol_config(protocol, save_cfg, rt_opts)
            eco_all = dict(rt.option("ecosystems") or {})
            if eco_all.get(protocol) != validated:
                eco_all[protocol] = validated
                next_opts = update_entry_options(hass, rt.entry, ecosystems=eco_all)
            else:
                next_opts = dict(rt.entry.options)
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return

    full_opts = {**rt_opts, **next_opts} if rt_opts else next_opts
    try:
        payload = await _ecosystems_payload(hass, rt, full_opts)
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], payload)
def _redact_proxy_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in ("noise_psk", "password")}
    out["has_noise_psk"] = bool(row.get("noise_psk"))
    out["has_password"] = bool(row.get("password"))
    return out
def _ensure_mesh_pool_attached(rt: Any) -> None:
    """Attach *rt.mesh_pool* to *rt.esphome* if not already attached."""
    pool = getattr(rt, "mesh_pool", None)
    if pool is not None and getattr(rt, "_mesh_mgr_detach", None) is None:
        attach = getattr(pool, "attach_esphome_manager", None)
        if callable(attach):
            rt._mesh_mgr_detach = attach(rt.esphome)
def _node_id_slug(name_or_host: str) -> str:
    raw = str(name_or_host or "").strip().lower()
    slug = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in raw).strip("-_")
    return slug or "esphome-node"
def _extract_ha_esphome_mac(entry: Any, data: Any) -> str:
    rd = getattr(entry, "runtime_data", None)
    dinfo = getattr(rd, "device_info", None) if rd is not None else None
    raw_candidates: list[Any] = []
    if dinfo is not None:
        if isinstance(dinfo, Mapping):
            raw_candidates.extend((dinfo.get("bluetooth_mac_address"), dinfo.get("mac_address")))
        else:
            raw_candidates.extend(
                (getattr(dinfo, "bluetooth_mac_address", None), getattr(dinfo, "mac_address", None))
            )
    if isinstance(data, Mapping):
        raw_candidates.extend((data.get("bluetooth_mac_address"), data.get("mac")))
    uid = str(getattr(entry, "unique_id", "") or "").strip()
    if uid:
        raw_candidates.append(uid)
    for raw in raw_candidates:
        hex_only = str(raw or "").strip().replace(":", "").replace("-", "").replace(".", "")
        if len(hex_only) == 12:
            try:
                int(hex_only, 16)
                return ":".join(hex_only[i:i + 2].upper() for i in range(0, 12, 2))
            except ValueError:
                pass
    return ""
def _iter_ha_esphome_entries(
    hass: Any,
) -> Iterator[tuple[str, str, str, str, int, str]]:
    try:
        entries = hass.config_entries.async_entries("esphome") or ()
    except Exception:
        return
    for entry in entries:
        if getattr(entry, "source", None) == "ignore":
            continue
        data = getattr(entry, "data", None) or {}
        host = str(data.get("host") or "").strip()
        title = str(getattr(entry, "title", "") or "")
        nid = str(data.get("device_name") or title or host).strip()
        yield (
            str(getattr(entry, "entry_id", "") or ""),
            title,
            nid,
            host,
            int(data.get("port") or 6053),
            _extract_ha_esphome_mac(entry, data),
        )
def _ha_esphome_secrets_for(hass: Any, proxy_id: str, host: str) -> dict[str, str]:
    """Return ``noise_psk``/``password`` from an HA official ESPHome entry matching *proxy_id* or *host*."""
    ce = getattr(hass, "config_entries", None) if hass is not None else None
    if ce is None or not hasattr(ce, "async_entries"):
        return {}
    want_pid = str(proxy_id or "").strip().lower()
    want_host = str(host or "").strip().lower()
    try:
        entries = ce.async_entries("esphome") or ()
    except Exception:
        return {}
    for entry in entries:
        if getattr(entry, "source", None) == "ignore":
            continue
        data = getattr(entry, "data", None) or {}
        if not isinstance(data, Mapping):
            continue
        e_host = str(data.get("host") or "").strip().lower()
        e_nid = str(data.get("device_name") or getattr(entry, "title", "") or e_host).strip().lower()
        e_id = str(getattr(entry, "entry_id", "") or "").strip().lower()
        if (want_host and e_host == want_host) or (want_pid and want_pid in (e_nid, e_id)):
            out: dict[str, str] = {}
            if data.get("noise_psk"):
                out["noise_psk"] = str(data["noise_psk"])
            if data.get("password"):
                out["password"] = str(data["password"])
            return out
    return {}
def _apply_esphome_secrets(
    row: dict[str, Any],
    msg: Mapping[str, Any],
    raw_cfg: Mapping[str, Any],
) -> None:
    for field in ("noise_psk", "password"):
        val = _resolve_masked_secret(
            msg.get(field) if field in msg else raw_cfg.get(field),
            row.get(field),
            keep=True,
        )
        if val:
            row[field] = val
def _parse_esphome_host_port(
    msg: Mapping[str, Any],
    raw_cfg: Mapping[str, Any],
    label: str,
    *,
    allow_empty_host: bool = False,
) -> tuple[str, int]:
    host_raw = msg.get("host") or raw_cfg.get("host") or ""
    host = _eco_cfg_mod._clean_host(host_raw, label) if (not allow_empty_host or str(host_raw).strip()) else ""
    if not allow_empty_host and not host:
        raise ValueError("host is required")
    port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port", 6053)
    if not _is_valid_port(port):
        raise ValueError("port must be 1..65535")
    return host, int(port)
