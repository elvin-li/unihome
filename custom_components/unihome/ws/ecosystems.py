"""Panel WebSocket commands for other ecosystems: overview, ESPHome, SGCC and Haier."""

from __future__ import annotations

import math
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import accepts_kw, maybe_await, update_entry_options
from .common import _fail, _is_valid_port, _LOG, _resolve_masked_secret, make_ws_cmd


@make_ws_cmd("unihome/ecosystems", pass_rt=True)
async def ws_ecosystems(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return ESPHome :6060 nodes plus multi-ecosystem appliances and cameras."""
    from ..ecosystems import async_build_ecosystems_payload

    built = list(getattr(getattr(rt, "stack", None), "platforms", None) or [])
    try:
        payload = await async_build_ecosystems_payload(
            hass, rt.esphome, rt.options, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
        )
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], payload)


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
        "xm_qr_start",
        "xm_qr_poll",
        "xm_pwd_login",
        "xm_verify_2fa",
        "xm_logout",
        "pair_lock",
        "hibernate",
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
    built = list(getattr(getattr(rt, "stack", None), "platforms", None) or [])
    cur_opts = getattr(rt, "options", None)
    rt_opts = cur_opts if isinstance(cur_opts, dict) else {}

    if protocol in ("ble", "esphome") and action == "ble_self_heal":
        fn = getattr(rt, "async_self_heal_ble_mesh", None)
        res = await fn(force=True) if callable(fn) else {
            "ok": True,
            "scanned_unprovisioned": 0,
            "healed_count": 0,
            "healed": [],
            "history": [],
        }
        connection.send_result(msg["id"], {"ok": True, **(res if isinstance(res, dict) else {})})
        return

    if protocol == "video":
        video = getattr(rt, "video", None)
        if video is None:
            connection.send_error(msg["id"], "not_supported", "video subsystem is not initialized")
            return
        try:
            connection.send_result(msg["id"], await video.async_handle_ws_action(action, msg))
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

    if protocol == "lan_brands":
        from ..ecosystems.lan_brands import async_handle_lan_brands_action

        try:
            connection.send_result(
                msg["id"],
                await async_handle_lan_brands_action(hass, rt.entry, rt, action, msg),
            )
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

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
                        hass, rt.esphome, rt_opts, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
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
            if action == "quick_setup":
                preset = str(msg.get("preset") or raw_cfg.get("preset") or "google_safe")
                areas = msg.get("areas") if "areas" in msg else raw_cfg.get("areas")
                connection.send_result(msg["id"], await mgr.async_quick_setup(preset=preset, areas=areas))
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
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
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
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return

    full_opts = {**rt_opts, **next_opts} if rt_opts else next_opts
    try:
        payload = await async_build_ecosystems_payload(
            hass, rt.esphome, full_opts, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
        )
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], payload)


def _find_mesh_pool_and_transport(rt: Any) -> tuple[Any, Any]:
    """Locate optional BLE Mesh proxy pool and ble_mesh transport defensively."""
    stack = getattr(rt, "stack", None)
    pool = getattr(rt, "mesh_pool", None) or getattr(stack, "mesh_pool", None)
    mesh_tr = None
    transports = getattr(stack, "transports", None)
    t_iter = transports.values() if isinstance(transports, dict) else (transports or ())
    for tr in t_iter:
        kind = str(getattr(getattr(tr, "kind", None), "value", getattr(tr, "kind", "")) or "").lower()
        if kind in ("ble_mesh", "esphome_mesh") or (mesh_tr is None and hasattr(tr, "mesh_pool")):
            mesh_tr = tr
        if pool is None:
            cand = getattr(tr, "mesh_pool", None) or getattr(tr, "pool", None)
            if cand is not None:
                pool = cand
    return pool, mesh_tr


def _redact_proxy_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in ("noise_psk", "password")}
    out["has_noise_psk"] = bool(row.get("noise_psk"))
    out["has_password"] = bool(row.get("password"))
    return out


def _collect_proxies(hass: HomeAssistant, rt: Any) -> list[dict[str, Any]]:
    """Collect known ESPHome Bluetooth proxy entries without returning secrets."""
    esp_opt = dict(rt.option("esphome") or {})
    by_key: dict[str, dict[str, Any]] = {}

    for raw in esp_opt.get("proxies") or ():
        if not isinstance(raw, dict):
            continue
        host = str(raw.get("host") or "").strip()
        pid = str(raw.get("proxy_id") or raw.get("node_id") or host).strip()
        if not pid:
            continue
        by_key[pid] = {
            **_redact_proxy_row(raw),
            "proxy_id": pid,
            "node_id": str(raw.get("node_id") or pid),
            "host": host,
            "port": int(raw.get("port") or 6053),
            "source": "configured",
        }

    for node in rt.esphome.snapshot_all():
        nid = str(node.get("node_id") or "")
        if not nid:
            continue
        row = {
            "proxy_id": nid,
            "node_id": nid,
            "name": str(node.get("friendly_name") or node.get("name") or nid),
            "host": str(node.get("host") or ""),
            "port": int(node.get("port") or 6053),
            "mac": str(node.get("mac") or ""),
            "connected": bool(node.get("connected")),
            "source": "esphome",
        }
        if nid in by_key:
            by_key[nid] = {**by_key[nid], **row}
        else:
            by_key[nid] = row

    pool, _ = _find_mesh_pool_and_transport(rt)
    if pool is not None:
        raw_pool_proxies = getattr(pool, "proxies", None)
        iter_p = raw_pool_proxies.values() if isinstance(raw_pool_proxies, dict) else (raw_pool_proxies or ())
        for p in iter_p:
            pid = str(getattr(p, "proxy_id", None) or getattr(p, "node_id", None) or getattr(p, "host", "") or "")
            if not pid:
                continue
            by_key[pid] = {
                **by_key.get(pid, {}),
                "proxy_id": pid,
                "node_id": str(getattr(p, "node_id", pid) or pid),
                "host": str(getattr(p, "host", "") or by_key.get(pid, {}).get("host", "")),
                "port": int(getattr(p, "port", 6053) or 6053),
                "connected": bool(getattr(p, "connected", False)),
                "source": "mesh_pool",
            }

    try:
        for entry in hass.config_entries.async_entries("esphome") or ():
            if getattr(entry, "source", None) == "ignore":
                continue
            data = getattr(entry, "data", {}) or {}
            host = str(data.get("host") or "").strip()
            nid = str(data.get("device_name") or getattr(entry, "title", "") or host).strip()
            if not nid or nid in by_key:
                continue
            by_key[nid] = {
                "proxy_id": nid,
                "node_id": nid,
                "name": str(getattr(entry, "title", "") or nid),
                "host": host,
                "port": int(data.get("port") or 6053),
                "ha_entry_id": str(getattr(entry, "entry_id", "") or ""),
                "source": "ha_esphome",
            }
    except Exception:
        pass

    return list(by_key.values())


async def _handle_esphome_proxy_or_mesh(
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    rt: Any,
    action: str,
) -> bool:
    """Handle proxy CRUD/testing and BLE Mesh pool maintenance actions."""
    from ..ecosystems.config import _clean_host

    raw_cfg = dict(msg.get("config") or {})
    pool, mesh_tr = _find_mesh_pool_and_transport(rt)

    if action == "scan_proxies":
        scan_fn = getattr(pool, "scan_proxies", None) or getattr(pool, "async_scan_proxies", None)
        if callable(scan_fn):
            try:
                await maybe_await(scan_fn())
            except Exception as err:
                _LOG.debug("mesh_pool scan_proxies skipped: %s", err)
        proxies = _collect_proxies(hass, rt)
        connection.send_result(msg["id"], {"ok": True, "proxies": proxies, "count": len(proxies)})
        return True

    if action in ("add_proxy", "update_proxy", "remove_proxy"):
        esp_opt = dict(rt.option("esphome") or {})
        proxies_cfg = [dict(p) for p in (esp_opt.get("proxies") or ()) if isinstance(p, dict)]
        host_raw = msg.get("host") or raw_cfg.get("host") or ""
        try:
            host = _clean_host(host_raw, "proxy host") if str(host_raw).strip() else ""
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
            return True
        port = msg.get("port") if "port" in msg else raw_cfg.get("port", 6053)
        if not _is_valid_port(port):
            connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
            return True
        pid = str(
            msg.get("proxy_id")
            or raw_cfg.get("proxy_id")
            or msg.get("node_id")
            or raw_cfg.get("node_id")
            or host
        ).strip()

        if action == "remove_proxy":
            if not pid and not host:
                connection.send_error(msg["id"], "invalid_args", "proxy_id or host is required")
                return True
            next_proxies = [
                p
                for p in proxies_cfg
                if str(p.get("proxy_id") or p.get("node_id") or p.get("host") or "") != pid
                and (not host or str(p.get("host") or "") != host)
            ]
            esp_opt["proxies"] = next_proxies
            update_entry_options(hass, rt.entry, esphome=esp_opt)
            rm_fn = getattr(pool, "remove_proxy", None) or getattr(pool, "async_remove_proxy", None)
            if callable(rm_fn):
                with_id = pid or host
                try:
                    await maybe_await(rm_fn(with_id))
                except Exception as err:
                    _LOG.debug("mesh_pool remove_proxy skipped: %s", err)
            connection.send_result(
                msg["id"],
                {"ok": True, "removed": pid or host, "proxies": [_redact_proxy_row(p) for p in next_proxies]},
            )
            return True

        if action == "add_proxy" and not host:
            connection.send_error(msg["id"], "invalid_args", "host is required")
            return True
        if not pid:
            connection.send_error(msg["id"], "invalid_args", "proxy_id or host is required")
            return True

        existing = next(
            (
                p
                for p in proxies_cfg
                if str(p.get("proxy_id") or p.get("node_id") or p.get("host") or "") == pid
                or (host and str(p.get("host") or "") == host)
            ),
            None,
        )
        if action == "update_proxy" and existing is None:
            connection.send_error(msg["id"], "not_found", f"unknown proxy {pid}")
            return True

        row = dict(existing or {})
        row["proxy_id"] = pid
        row["node_id"] = str(msg.get("node_id") or raw_cfg.get("node_id") or row.get("node_id") or pid)
        if host:
            row["host"] = host
        row["port"] = int(port)
        name_val = str(msg.get("friendly_name") or msg.get("name") or raw_cfg.get("name") or row.get("name") or pid)
        row["name"] = name_val
        mac_val = str(msg.get("mac") or raw_cfg.get("mac") or row.get("mac") or "").strip().upper()
        if mac_val:
            row["mac"] = mac_val
        psk = _resolve_masked_secret(
            msg.get("noise_psk") if "noise_psk" in msg else raw_cfg.get("noise_psk"),
            row.get("noise_psk"),
            keep=True,
        )
        if psk:
            row["noise_psk"] = psk
        pwd = _resolve_masked_secret(
            msg.get("password") if "password" in msg else raw_cfg.get("password"),
            row.get("password"),
            keep=True,
        )
        if pwd:
            row["password"] = pwd
        if existing is None:
            proxies_cfg.append(row)
        else:
            existing.update(row)
        esp_opt["proxies"] = proxies_cfg
        update_entry_options(hass, rt.entry, esphome=esp_opt)

        pool_fn = getattr(
            pool,
            "add_proxy" if action == "add_proxy" else "update_proxy",
            None,
        ) or getattr(
            pool,
            "async_add_proxy" if action == "add_proxy" else "async_update_proxy",
            None,
        )
        if callable(pool_fn):
            try:
                await maybe_await(pool_fn(dict(row)))
            except Exception as err:
                _LOG.debug("mesh_pool %s skipped: %s", action, err)

        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "proxy": _redact_proxy_row(row),
                "proxies": [_redact_proxy_row(p) for p in proxies_cfg],
            },
        )
        return True

    if action == "test_proxy":
        from unihome.net.engine import tcp_probe

        host_raw = msg.get("host") or raw_cfg.get("host") or ""
        port = msg.get("port") if "port" in msg else raw_cfg.get("port", 6053)
        pid = str(msg.get("proxy_id") or msg.get("node_id") or raw_cfg.get("proxy_id") or "").strip()
        if not str(host_raw).strip() and pid:
            hit = next((p for p in _collect_proxies(hass, rt) if p["proxy_id"] == pid), None)
            if hit is not None:
                host_raw = hit.get("host") or ""
                port = hit.get("port") or port
        try:
            host = _clean_host(host_raw, "proxy host")
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
            return True
        if not host:
            connection.send_error(msg["id"], "invalid_args", "host or known proxy_id is required")
            return True
        if not _is_valid_port(port):
            connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
            return True
        test_fn = getattr(pool, "test_proxy", None) or getattr(pool, "async_test_proxy", None)
        if callable(test_fn):
            try:
                res = await maybe_await(test_fn(host, int(port)))
                if isinstance(res, dict):
                    connection.send_result(msg["id"], {"ok": bool(res.get("reachable", True)), **res})
                    return True
            except Exception as err:
                _LOG.debug("mesh_pool test_proxy fallback: %s", err)
        rtt = await tcp_probe(host, int(port), timeout=2.0)
        connection.send_result(
            msg["id"],
            {
                "ok": rtt is not None,
                "reachable": rtt is not None,
                "host": host,
                "port": int(port),
                "rtt_ms": round(float(rtt), 1) if rtt is not None else None,
            },
        )
        return True

    if action == "mesh_sync_keys":
        key_count = 0
        cloud_synced = False
        acct = getattr(rt, "account", None)
        sync_fn = getattr(acct, "async_sync_ble_mesh_keys", None)
        if callable(sync_fn):
            try:
                res = await sync_fn()
                if isinstance(res, dict):
                    cloud_synced = bool(res.get("ok"))
                    key_count = int(res.get("count") or 0)
            except Exception as err:
                _LOG.debug("cloud mesh key sync skipped: %s", err)
        targets: list[Any] = []
        if mesh_tr is not None:
            targets.append(mesh_tr)
        if pool is not None and pool is not mesh_tr:
            targets.append(pool)
        pool_synced = False
        for target in targets:
            fn = (
                getattr(target, "sync_keys", None)
                or getattr(target, "async_sync_keys", None)
                or getattr(target, "refresh_keys", None)
            )
            if callable(fn):
                try:
                    await maybe_await(fn())
                    pool_synced = True
                except Exception as err:
                    _LOG.debug("mesh_sync_keys %s skipped: %s", type(target).__name__, err)
        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "cloud_synced": cloud_synced,
                "pool_synced": pool_synced,
                "key_count": key_count,
            },
        )
        return True

    if action == "ble_discover_join":
        fn = getattr(rt, "async_discover_and_join_ble_mesh", None)
        res = await fn(force=True) if callable(fn) else {
            "ok": True,
            "cloud_synced": False,
            "joined_count": 0,
            "joined_dids": [],
            "updated_keys": 0,
            "assigned_rooms": 0,
            "candidates": [],
        }
        connection.send_result(msg["id"], {"ok": True, **(res if isinstance(res, dict) else {})})
        return True

    if action == "ble_self_heal":
        fn = getattr(rt, "async_self_heal_ble_mesh", None)
        res = await fn(force=True) if callable(fn) else {
            "ok": True,
            "scanned_unprovisioned": 0,
            "healed_count": 0,
            "healed": [],
            "history": [],
        }
        connection.send_result(msg["id"], {"ok": True, **(res if isinstance(res, dict) else {})})
        return True

    if action == "mesh_rotate_addr":
        target = pool or mesh_tr
        fn = (
            getattr(target, "rotate_src_addr", None)
            or getattr(target, "rotate_addr", None)
            or getattr(target, "async_rotate_src_addr", None)
            or getattr(target, "async_rotate_addr", None)
        )
        if not callable(fn):
            connection.send_result(msg["id"], {"ok": True, "rotated": False, "reason": "mesh_pool_unavailable"})
            return True
        res = await maybe_await(fn())
        out = dict(res) if isinstance(res, dict) else {"result": res}
        connection.send_result(msg["id"], {"ok": True, "rotated": True, **out})
        return True

    if action == "mesh_reconnect_gatt":
        target = pool or mesh_tr
        fn = (
            getattr(target, "reconnect_gatt", None)
            or getattr(target, "async_reconnect_gatt", None)
            or getattr(target, "reconnect", None)
        )
        if not callable(fn):
            connection.send_result(msg["id"], {"ok": True, "reconnected": False, "reason": "mesh_pool_unavailable"})
            return True
        kw: dict[str, Any] = {}
        did = str(msg.get("did") or raw_cfg.get("did") or "").strip()
        mac = str(msg.get("mac") or raw_cfg.get("mac") or "").strip()
        if did and accepts_kw(fn, "did"):
            kw["did"] = did
        if mac and accepts_kw(fn, "mac"):
            kw["mac"] = mac
        res = await maybe_await(fn(**kw))
        out = dict(res) if isinstance(res, dict) else {"result": res}
        connection.send_result(msg["id"], {"ok": True, "reconnected": True, **out})
        return True

    return False


_ESPHOME_PROXY_MESH_ACTIONS = frozenset({
    "scan_proxies",
    "add_proxy",
    "update_proxy",
    "remove_proxy",
    "test_proxy",
    "mesh_sync_keys",
    "ble_discover_join",
    "ble_self_heal",
    "mesh_rotate_addr",
    "mesh_reconnect_gatt",
})


@make_ws_cmd("unihome/esphome_action", {
    vol.Required("action"): vol.In((
        "connect",
        "disconnect",
        "switch",
        "save_config",
        "ota_update",
        "upgrade_core",
        "scan_proxies",
        "add_proxy",
        "update_proxy",
        "remove_proxy",
        "test_proxy",
        "mesh_sync_keys",
        "ble_discover_join",
        "ble_self_heal",
        "mesh_rotate_addr",
        "mesh_reconnect_gatt",
    )),
    vol.Optional("node_id", default=""): str,
    vol.Optional("entity", default="A1.开关"): str,
    vol.Optional("state"): bool,
    vol.Optional("enabled"): bool,
    vol.Optional("yaml_dir", default=""): str,
    vol.Optional("idle_ttl_s"): vol.Any(int, float),
    vol.Optional("persistent"): bool,
    vol.Optional("host", default=""): str,
    vol.Optional("port", default=6053): int,
    vol.Optional("name", default=""): str,
    vol.Optional("friendly_name", default=""): str,
    vol.Optional("noise_psk", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("mac", default=""): str,
    vol.Optional("did", default=""): str,
    vol.Optional("proxy_id", default=""): str,
    vol.Optional("config", default=dict): dict,
}, pass_rt=True)
async def ws_esphome_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Control an ESPHome node, save settings, OTA-flash firmware, manage proxies, or upgrade core."""
    from unihome.platforms.esphome import ota_update_node, upgrade_esphome_core

    from ..ecosystems import async_build_ecosystems_payload, async_sync_esphome_specs, is_esphome_enabled

    action = str(msg["action"])
    built = list(getattr(getattr(rt, "stack", None), "platforms", None) or [])
    if action in _ESPHOME_PROXY_MESH_ACTIONS:
        try:
            await _handle_esphome_proxy_or_mesh(hass, connection, msg, rt, action)
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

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
        try:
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
            payload = await async_build_ecosystems_payload(
                hass, rt.esphome, next_opts, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
            )
        except (ValueError, TypeError) as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
            return
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], payload)
        return

    if not is_esphome_enabled(rt.options):
        connection.send_error(msg["id"], "esphome_disabled", "ESPHome integration is disabled")
        return

    if action == "upgrade_core":
        try:
            res = await upgrade_esphome_core()
            await rt.esphome_bridge.async_refresh_versions(force=True)
            if not res.get("ok"):
                connection.send_error(msg["id"], "upgrade_failed", str(res.get("error") or "upgrade failed"))
                return
            payload = await async_build_ecosystems_payload(
                hass, rt.esphome, rt.options, built_platforms=built, entry=getattr(rt, "entry", None), runtime=rt
            )
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "result": res, "payload": payload})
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


@make_ws_cmd("unihome/sgcc_status", pass_rt=True)
async def ws_sgcc_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return redacted State Grid (95598) status, budget, and cached Energy summaries."""
    try:
        status = await rt.sgcc.async_status_payload()
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], status)


@make_ws_cmd("unihome/sgcc_save", {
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
}, pass_rt=True)
async def ws_sgcc_save(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Save State Grid / CSG settings without echoing secrets."""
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
    try:
        update_entry_options(hass, rt.entry, sgcc=saved)
        rt.sgcc.start()
        status = await rt.sgcc.async_status_payload()
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"ok": True, "sgcc": status})


@make_ws_cmd("unihome/sgcc_sync", {vol.Optional("force", default=False): bool}, pass_rt=True)
async def ws_sgcc_sync(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Trigger an in-process State Grid / CSG sync and import HA Energy statistics."""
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


@make_ws_cmd("unihome/csg_qr_start", {
    vol.Optional("channel", default="app"): vol.In(("app", "wechat", "alipay")),
}, pass_rt=True)
async def ws_csg_qr_start(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Start China Southern Power Grid QR login flow."""
    try:
        res = await rt.sgcc.async_csg_qr_start(str(msg.get("channel") or "app"))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    connection.send_result(msg["id"], res)


@make_ws_cmd("unihome/csg_qr_poll", {vol.Required("login_id"): str}, pass_rt=True)
async def ws_csg_qr_poll(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Poll CSG QR login status and store auth_token once confirmed."""
    try:
        done, token = await rt.sgcc.async_csg_qr_poll(str(msg["login_id"]))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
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
    try:
        ok = await rt.sgcc.async_csg_sms_send(str(msg["phone"]))
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    connection.send_result(msg["id"], {"ok": bool(ok)})


@make_ws_cmd("unihome/csg_sms_login", {
    vol.Required("phone"): str,
    vol.Required("code"): str,
    vol.Optional("password", default=""): str,
}, pass_rt=True)
async def ws_csg_sms_login(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Complete CSG SMS (or password+SMS) login and store auth_token."""
    try:
        token = await rt.sgcc.async_csg_sms_login(
            str(msg["phone"]),
            str(msg["code"]),
            str(msg.get("password") or ""),
        )
    except Exception as err:
        connection.send_error(msg["id"], "csg_auth_failed", str(err))
        return
    try:
        _save_csg_token(hass, rt, token)
        status = await rt.sgcc.async_status_payload()
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"ok": True, "sgcc": status})


CSG_COMMANDS = (ws_csg_qr_start, ws_csg_qr_poll, ws_csg_sms_send, ws_csg_sms_login)


@make_ws_cmd("unihome/bridge_overview", pass_rt=True)
async def ws_bridge_overview(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return unified HomeKit Bridges, Matter Bridge, HA exposure, and cross-bridge overlaps."""
    from ..ecosystems.bridges import async_bridge_overview

    try:
        connection.send_result(msg["id"], await async_bridge_overview(hass, rt.entry))
    except Exception as err:
        _fail(connection, msg, err)


@make_ws_cmd("unihome/homekit_action", {
    vol.Required("action"): vol.In(("reset_accessory", "setup_sheet")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("entity_ids"): [str],
}, pass_rt=True)
async def ws_homekit_action(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Run an Apple HomeKit bridge helper action (reset_accessory or setup_sheet)."""
    from ..ecosystems.bridges import async_homekit_action

    try:
        res = await async_homekit_action(
            hass,
            str(msg["action"]),
            entry_id=str(msg.get("entry_id") or ""),
            entity_ids=msg.get("entity_ids"),
        )
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
    except Exception as err:
        _fail(connection, msg, err)


@make_ws_cmd("unihome/expose_apply", {
    vol.Optional("preset", default="unihome_primary_safe"): str,
    vol.Optional("assistants"): [str],
    vol.Optional("entry_id"): str,
    vol.Optional("dry_run", default=False): bool,
}, pass_rt=True)
async def ws_expose_apply(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Apply safe assistant exposure preset without auto-exposing locks/alarms/config."""
    from ..ecosystems.bridges import async_apply_exposure_preset

    try:
        res = await async_apply_exposure_preset(
            hass,
            preset=str(msg.get("preset") or "unihome_primary_safe"),
            assistants=msg.get("assistants"),
            entry_id=msg.get("entry_id"),
            dry_run=bool(msg.get("dry_run", False)),
        )
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
    except Exception as err:
        _fail(connection, msg, err)


BRIDGE_COMMANDS = (ws_bridge_overview, ws_homekit_action, ws_expose_apply)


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
    vol.Optional("app_source", default="app"): str,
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
