"""Panel WebSocket commands for other ecosystems: overview, ESPHome, SGCC and Haier."""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import Iterator, Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from unihome.ble.router_ssh_proxy import (
    RouterBleProxyConfig,
    probe_router_ble_ssh,
    restore_router_ble_ssh,
)

from .._util import accepts_kw, maybe_await, update_entry_options
from ..core.stack_adapter import central_ssh_known_hosts
from ..ecosystems.payload import find_mesh_pool_and_transport as _find_mesh_pool_and_transport
from .common import _answer, _fail, _is_valid_port, _LOG, _resolve_masked_secret, make_ws_cmd


def _first_callable(obj: Any, *names: str) -> Any:
    for name in names:
        if callable(fn := getattr(obj, name, None)):
            return fn
    return None


async def _sync_esphome_and_attach(hass: HomeAssistant, rt: Any, yaml_dir: str, options: dict[str, Any]) -> None:
    from ..ecosystems import async_sync_esphome_specs

    await async_sync_esphome_specs(hass, rt.esphome, yaml_dir=yaml_dir, options=options)
    _ensure_mesh_pool_attached(rt)


async def _ecosystems_payload(
    hass: HomeAssistant,
    rt: Any,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from ..ecosystems import async_build_ecosystems_payload

    built = list(getattr(getattr(rt, "stack", None), "platforms", None) or [])
    opts = rt.options if options is None else options
    return await async_build_ecosystems_payload(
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
        async_probe_protocol,
        normalize_ecosystems_config,
        validate_protocol_config,
    )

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
        from ..ecosystems.lan_brands import async_handle_lan_brands_action

        await _answer(
            connection,
            msg,
            lambda: async_handle_lan_brands_action(hass, rt.entry, rt, action, msg),
            ((ValueError, "invalid_args"),),
        )
        return

    if protocol == "matter_bridge":
        from unihome.platforms.matter_bridge import MatterBridgeClientError

        from ..ecosystems.matter_bridge import matter_bridge_manager

        mgr = matter_bridge_manager(hass, rt.entry)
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
        cur_cfg = normalize_ecosystems_config(rt_opts).get(protocol, {})
        cand_enabled = probe_cfg.get("enabled", cur_cfg.get("enabled", True))
        disabled = (cand_enabled == "off" or cand_enabled is False) if protocol == "aqara" else not bool(cand_enabled)
        if disabled:
            connection.send_error(msg["id"], "protocol_disabled", f"{protocol} is disabled")
            return
        try:
            res = await async_probe_protocol(hass, protocol, probe_cfg, rt_opts)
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
            next_opts = update_entry_options(hass, rt.entry, aqara=next_aq)
        else:
            save_cfg = dict(raw_cfg)
            if "enabled" in msg and msg["enabled"] is not None:
                save_cfg["enabled"] = bool(msg["enabled"])
            validated = validate_protocol_config(protocol, save_cfg, rt_opts)
            eco_all = dict(rt.option("ecosystems") or {})
            if eco_all.get(protocol) != validated:
                eco_all[protocol] = validated
                next_opts = update_entry_options(hass, rt.entry, ecosystems=eco_all)
            else:
                next_opts = dict(rt.entry.options)
    except (ValueError, TypeError) as err:
        connection.send_error(msg["id"], "invalid_args", str(err))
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
            str(data.get("mac") or ""),
        )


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
    from ..ecosystems.config import _clean_host

    host_raw = msg.get("host") or raw_cfg.get("host") or ""
    host = _clean_host(host_raw, label) if (not allow_empty_host or str(host_raw).strip()) else ""
    if not allow_empty_host and not host:
        raise ValueError("host is required")
    port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port", 6053)
    if not _is_valid_port(port):
        raise ValueError("port must be 1..65535")
    return host, int(port)


async def _scan_esphome_nodes(hass: Any, rt: Any) -> list[dict[str, Any]]:
    """Collect ESPHome module candidates from Zeroconf cache/mDNS, HA entries, and UniHome nodes."""
    from ..ecosystems.config import _clean_host

    esp_opt = dict(rt.option("esphome") or {})
    configured_keys: set[str] = set()
    configured_hosts: set[str] = set()
    for n in esp_opt.get("nodes") or ():
        if not isinstance(n, dict):
            continue
        if n.get("node_id"):
            configured_keys.add(str(n["node_id"]).strip().lower())
        if n.get("host"):
            configured_hosts.add(str(n["host"]).strip().lower())
    by_host: dict[str, dict[str, Any]] = {}

    def _add_cand(row: dict[str, Any]) -> None:
        host = str(row.get("host") or "").strip()
        nid = str(row.get("node_id") or row.get("name") or host).strip()
        if not host and not nid:
            return
        key = host.lower() or nid.lower()
        prev = by_host.get(key)
        if prev is None:
            by_host[key] = row
            return
        for k, v in row.items():
            if v not in (None, "", False):
                prev[k] = v

    for node in rt.esphome.snapshot_all():
        nid = str(node.get("node_id") or "")
        host = str(node.get("host") or "").strip()
        _add_cand({
            "node_id": nid,
            "name": str(node.get("friendly_name") or node.get("name") or nid),
            "host": host,
            "port": int(node.get("port") or 6053),
            "mac": str(node.get("mac") or ""),
            "project": str(node.get("project") or ""),
            "connected": bool(node.get("connected")),
            "ble_proxy_capable": int(node.get("bluetooth_proxy_feature_flags") or 0) > 0,
            "supports_mesh_service": bool(node.get("supports_mesh_service")),
            "already_added": True,
            "removable": nid.lower() in configured_keys or host.lower() in configured_hosts,
            "source": "unihome",
        })

    existing_node_ids = set(rt.esphome.node_ids())
    for _entry_id, title, nid, host, port, mac in _iter_ha_esphome_entries(hass):
        if not host and not nid:
            continue
        _add_cand({
            "node_id": nid,
            "name": title or nid,
            "host": host,
            "port": port,
            "mac": mac,
            "already_added": nid in existing_node_ids or host.lower() in configured_hosts,
            "source": "ha_esphome",
        })

    zc = getattr(rt.esphome, "_zeroconf_instance", None)
    if zc is not None:
        with contextlib.suppress(Exception):
            from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

            found_names: list[str] = []

            def _on_state_change(*_args: Any, **kwargs: Any) -> None:
                name = kwargs.get("name") or (_args[2] if len(_args) > 2 else "")
                if name and name not in found_names:
                    found_names.append(str(name))

            browser = AsyncServiceBrowser(zc, "_esphomelib._tcp.local.", handlers=[_on_state_change])
            try:
                await asyncio.sleep(0.35)
            finally:
                with contextlib.suppress(Exception):
                    await maybe_await(browser.async_cancel())
            for svc_name in found_names[:20]:
                info = AsyncServiceInfo("_esphomelib._tcp.local.", svc_name)
                loaded = await maybe_await(info.async_request(zc, 350))
                if not loaded:
                    continue
                addrs = info.parsed_addresses() if hasattr(info, "parsed_addresses") else []
                host_raw = str(addrs[0] if addrs else (getattr(info, "server", "") or "").rstrip(".")).strip()
                with contextlib.suppress(ValueError):
                    host = _clean_host(host_raw, "esphome host")
                    props = {
                        (k.decode() if isinstance(k, bytes) else str(k)): (
                            v.decode(errors="ignore") if isinstance(v, bytes) else str(v or "")
                        )
                        for k, v in (getattr(info, "properties", None) or {}).items()
                    }
                    raw_nid = svc_name.split("._esphomelib", 1)[0]
                    mac = str(props.get("mac") or "").strip().upper()
                    if len(mac) == 12 and ":" not in mac:
                        mac = ":".join(mac[i : i + 2] for i in range(0, 12, 2))
                    _add_cand({
                        "node_id": raw_nid,
                        "name": str(props.get("friendly_name") or raw_nid),
                        "host": host,
                        "port": int(getattr(info, "port", 6053) or 6053),
                        "mac": mac,
                        "project": str(props.get("project_name") or props.get("board") or ""),
                        "already_added": raw_nid.lower() in configured_keys or host.lower() in configured_hosts,
                        "source": "mdns",
                    })

    return list(by_host.values())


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
        ble_capable = int(node.get("bluetooth_proxy_feature_flags") or 0) > 0 or bool(
            node.get("supports_mesh_service")
        )
        if not ble_capable and nid not in by_key:
            continue
        row = {
            "proxy_id": nid,
            "node_id": nid,
            "name": str(node.get("friendly_name") or node.get("name") or nid),
            "host": str(node.get("host") or ""),
            "port": int(node.get("port") or 6053),
            "mac": str(node.get("mac") or ""),
            "connected": bool(node.get("connected")),
            "supports_adv_tx": bool(node.get("supports_mesh_service")),
            "connections_free": node.get("ble_slots_free"),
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

    for entry_id, title, nid, host, port, _mac in _iter_ha_esphome_entries(hass):
        if not nid or nid in by_key:
            continue
        by_key[nid] = {
            "proxy_id": nid,
            "node_id": nid,
            "name": title or nid,
            "host": host,
            "port": port,
            "ha_entry_id": entry_id,
            "source": "ha_esphome",
        }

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

    raw_cfg = msg.get("config") or {}
    pool, mesh_tr = _find_mesh_pool_and_transport(rt)

    if action == "scan_proxies":
        if (scan_fn := _first_callable(pool, "scan_proxies", "async_scan_proxies")) is not None:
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
        try:
            host, port = _parse_esphome_host_port(
                msg,
                raw_cfg,
                "proxy host",
                allow_empty_host=(action in ("update_proxy", "remove_proxy")),
            )
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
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
            if len(next_proxies) != len(proxies_cfg):
                esp_opt["proxies"] = next_proxies
                update_entry_options(hass, rt.entry, esphome=esp_opt)
            if (rm_fn := _first_callable(pool, "remove_proxy", "async_remove_proxy")) is not None:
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
        row["port"] = port
        name_val = str(msg.get("friendly_name") or msg.get("name") or raw_cfg.get("name") or row.get("name") or pid)
        row["name"] = name_val
        mac_val = str(msg.get("mac") or raw_cfg.get("mac") or row.get("mac") or "").strip().upper()
        if mac_val:
            row["mac"] = mac_val
        _apply_esphome_secrets(row, msg, raw_cfg)
        if existing is None:
            proxies_cfg.append(row)
        else:
            existing.update(row)
        esp_opt["proxies"] = proxies_cfg
        update_entry_options(hass, rt.entry, esphome=esp_opt)
        _ensure_mesh_pool_attached(rt)

        pool_fn = (
            _first_callable(pool, "add_proxy", "async_add_proxy")
            if action == "add_proxy"
            else _first_callable(pool, "update_proxy", "async_update_proxy")
        )
        if pool_fn is not None:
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
        port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port", 6053)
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
        if (test_fn := _first_callable(pool, "test_proxy", "async_test_proxy")) is not None:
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
            if (fn := _first_callable(target, "sync_keys", "async_sync_keys", "refresh_keys")) is not None:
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

    if action in ("ble_discover_join", "ble_discover"):
        try:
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
        except Exception as err:
            connection.send_result(msg["id"], {"ok": False, "error": str(err)})
        return True

    if action == "ble_self_heal":
        try:
            connection.send_result(msg["id"], await _ble_self_heal_result(rt))
        except Exception as err:
            connection.send_result(msg["id"], {"ok": False, "error": str(err)})
        return True

    if action == "mesh_rotate_addr":
        fn = _first_callable(pool or mesh_tr, "rotate_src_addr", "rotate_addr", "async_rotate_src_addr", "async_rotate_addr")
        if fn is None:
            connection.send_result(msg["id"], {"ok": True, "rotated": False, "reason": "mesh_pool_unavailable"})
            return True
        res = await maybe_await(fn())
        out = dict(res) if isinstance(res, dict) else {"result": res}
        connection.send_result(msg["id"], {"ok": True, "rotated": True, **out})
        return True

    if action == "mesh_reconnect_gatt":
        fn = _first_callable(pool or mesh_tr, "reconnect_gatt", "async_reconnect_gatt", "reconnect")
        if fn is None:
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

    if action in ("probe_router_ble", "save_router_ble", "remove_router_ble", "restore_router_ble"):
        return await _handle_router_ble_action(hass, connection, msg, rt, action)

    return False


async def _handle_router_ble_action(
    hass: HomeAssistant,
    connection: Any,
    msg: Mapping[str, Any],
    rt: Any,
    action: str,
) -> bool:
    raw_cfg = msg.get("config") or {}
    cfg_dir = getattr(getattr(hass, "config", None), "config_dir", None)
    kh = central_ssh_known_hosts(cfg_dir)
    rows = [dict(r) for r in (rt.option("ble_ssh_proxies") or ()) if isinstance(r, Mapping)]
    raw_host = str(msg.get("host") or raw_cfg.get("host") or "").strip()
    pid = str(msg.get("proxy_id") or raw_cfg.get("proxy_id") or "").strip()
    existing = next(
        (
            r
            for r in rows
            if (pid and str(r.get("proxy_id") or "").strip() == pid)
            or (raw_host and str(r.get("host") or "").strip() == raw_host)
        ),
        None,
    )

    def _merged_cfg(*, default_port: int = 22) -> RouterBleProxyConfig:
        base = dict(existing or {})
        raw_port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port")
        port = int(raw_port) if raw_port is not None else int(base.get("port") or default_port)
        raw_pw = msg.get("password") if "password" in msg else raw_cfg.get("password")
        pw = _resolve_masked_secret(raw_pw, base.get("password"), keep=True) or ""
        host = raw_host or str(base.get("host") or "").strip()
        eff_pid = pid or str(base.get("proxy_id") or (f"router_ble:{host}" if host else "")).strip()
        return RouterBleProxyConfig.from_dict(
            {
                "proxy_id": eff_pid,
                "host": host,
                "port": port,
                "user": str(msg.get("user") or raw_cfg.get("user") or base.get("user") or "root").strip(),
                "password": pw,
                "key_path": str(msg.get("key_path") or raw_cfg.get("key_path") or base.get("key_path") or "").strip(),
                "name": str(msg.get("friendly_name") or msg.get("name") or raw_cfg.get("name") or base.get("name") or eff_pid).strip(),
                "room": str(msg.get("room") or raw_cfg.get("room") or base.get("room") or "").strip(),
                "enabled": bool(msg["enabled"]) if "enabled" in msg else bool(raw_cfg.get("enabled", base.get("enabled", True))),
                "control_enabled": (
                    bool(msg["control_enabled"])
                    if "control_enabled" in msg
                    else bool(raw_cfg.get("control_enabled", base.get("control_enabled", True)))
                ),
            },
            known_hosts=kh,
        ).validated()

    def _snapshot() -> list[dict[str, Any]]:
        mgr = getattr(rt, "router_ble", None)
        if mgr is not None and callable(getattr(mgr, "snapshot", None)):
            return list(mgr.snapshot())
        return [RouterBleProxyConfig.from_dict(r, known_hosts=kh).redacted_dict() for r in rows]

    if action == "probe_router_ble":
        cfg = _merged_cfg()
        probe = await probe_router_ble_ssh(cfg)
        connection.send_result(msg["id"], probe.to_dict())
        return True

    if action == "save_router_ble":
        cfg = _merged_cfg()
        row = {
            "proxy_id": cfg.effective_id,
            "host": cfg.host,
            "port": cfg.port,
            "user": cfg.user,
            "password": cfg.password,
            "key_path": cfg.key_path,
            "name": cfg.name or cfg.effective_id,
            "room": cfg.room,
            "enabled": cfg.enabled,
            "control_enabled": cfg.control_enabled,
        }
        if existing is not None:
            idx = rows.index(existing)
            rows[idx] = row
        else:
            rows.append(row)
        update_entry_options(hass, rt.entry, ble_ssh_proxies=rows)
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            await reload_fn(rows)
        connection.send_result(
            msg["id"],
            {"ok": True, "proxy": cfg.redacted_dict(), "router_ble_proxies": _snapshot()},
        )
        return True

    if action == "remove_router_ble":
        if not pid and not raw_host:
            raise ValueError("proxy_id or host is required")
        next_rows = [
            r
            for r in rows
            if not (
                (pid and str(r.get("proxy_id") or "").strip() == pid)
                or (raw_host and str(r.get("host") or "").strip() == raw_host)
            )
        ]
        if len(next_rows) != len(rows):
            update_entry_options(hass, rt.entry, ble_ssh_proxies=next_rows)
            rows = next_rows
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            await reload_fn(rows)
        connection.send_result(
            msg["id"],
            {"ok": True, "removed": pid or raw_host, "router_ble_proxies": _snapshot()},
        )
        return True

    # restore_router_ble: disable proxy in config and restore stock miio_bt on the router
    cfg = _merged_cfg()
    if existing is not None:
        existing["enabled"] = False
        update_entry_options(hass, rt.entry, ble_ssh_proxies=rows)
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            try:
                await reload_fn(rows, restore_removed=False)
            except TypeError:
                await reload_fn(rows)
    res = await restore_router_ble_ssh(cfg)
    connection.send_result(msg["id"], {**res, "router_ble_proxies": _snapshot()})
    return True


_ESPHOME_PROXY_MESH_ACTIONS = frozenset({
    "scan_proxies",
    "add_proxy",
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
})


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
                await _sync_esphome_and_attach(hass, rt, esp_opt["yaml_dir"], next_opts)
                if rt.esphome.persistent:
                    await rt.esphome.start_persistent()
            payload = await _ecosystems_payload(hass, rt, next_opts)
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

    if action == "refresh":
        try:
            esp_opt = rt.option("esphome") or {}
            await get_esphome_versions(force=True)
            if hasattr(rt, "esphome_bridge") and rt.esphome_bridge is not None:
                await rt.esphome_bridge.async_refresh_versions(force=True)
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
                connection.send_error(msg["id"], "upgrade_failed", str(res.get("error") or "upgrade failed"))
                return
            payload = await _ecosystems_payload(hass, rt)
        except Exception as err:
            _fail(connection, msg, err)
            return
        connection.send_result(msg["id"], {"ok": True, "result": res, "payload": payload})
        return

    if action in ("yaml_list", "yaml_read", "yaml_save", "yaml_validate", "yaml_delete"):
        esp_opt = rt.option("esphome") or {}
        yaml_dir = str(msg.get("yaml_dir") or esp_opt.get("yaml_dir") or "").strip()
        filename = str(msg.get("filename") or "").strip()
        try:
            if action == "yaml_list":
                files = await list_yaml_configs(yaml_dir)
                connection.send_result(msg["id"], {"ok": True, "yaml_dir": yaml_dir, "files": files})
                return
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
            await _sync_esphome_and_attach(hass, rt, str(esp_opt.get("yaml_dir") or yaml_dir), rt.options)
            files = await list_yaml_configs(yaml_dir)
            payload = await _ecosystems_payload(hass, rt)
            connection.send_result(
                msg["id"], {**res, "files": files, "payload": payload}
            )
        except (ValueError, FileNotFoundError) as err:
            connection.send_error(msg["id"], "invalid_args", str(err))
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
            connection.send_error(msg["id"], "invalid_args", str(err))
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
        nodes_cfg = [dict(n) for n in (esp_opt.get("nodes") or ()) if isinstance(n, dict)]
        next_nodes = [
            n
            for n in nodes_cfg
            if (not node_id or str(n.get("node_id") or "") != node_id)
            and (not host_raw or str(n.get("host") or "") != host_raw)
        ]
        if len(next_nodes) != len(nodes_cfg):
            esp_opt["nodes"] = next_nodes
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
        await _sync_esphome_and_attach(hass, rt, str(esp_opt.get("yaml_dir") or ""), rt.options)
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
    await _answer(connection, msg, rt.sgcc.async_status_payload)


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
        explicit_pwd = bool(str(msg.get("password") or ""))
        creds_changed = acct != stored.get("account") or pwd != stored.get("password")
        if saved != stored:
            update_entry_options(hass, rt.entry, sgcc=saved)
            rt.sgcc.start()
        if explicit_pwd or creds_changed:
            await rt.sgcc.async_clear_bad_password_cache()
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
    await _answer(
        connection,
        msg,
        lambda: rt.sgcc.async_sync(force=bool(msg.get("force", False))),
        ((Exception, "sgcc_sync_failed"),),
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
    await _answer(
        connection,
        msg,
        lambda: rt.sgcc.async_csg_qr_start(str(msg.get("channel") or "app")),
        ((Exception, "csg_auth_failed"),),
    )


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
    async def _work() -> dict[str, Any]:
        return {"ok": bool(await rt.sgcc.async_csg_sms_send(str(msg["phone"])))}

    await _answer(connection, msg, _work, ((Exception, "csg_auth_failed"),))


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

    await _answer(connection, msg, lambda: async_bridge_overview(hass, rt.entry))


@make_ws_cmd("unihome/homekit_action", {
    vol.Required("action"): vol.In(("reset_accessory", "setup_sheet")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("entity_ids"): [str],
}, pass_rt=True)
async def ws_homekit_action(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Run an Apple HomeKit bridge helper action (reset_accessory or setup_sheet)."""
    from ..ecosystems.bridges import async_homekit_action

    await _answer(
        connection,
        msg,
        lambda: async_homekit_action(
            hass,
            str(msg["action"]),
            entry_id=str(msg.get("entry_id") or ""),
            entity_ids=msg.get("entity_ids"),
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/expose_apply", {
    vol.Optional("preset", default="unihome_primary_safe"): str,
    vol.Optional("assistants"): [str],
    vol.Optional("entry_id"): str,
    vol.Optional("dry_run", default=False): bool,
}, pass_rt=True)
async def ws_expose_apply(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Apply safe assistant exposure preset without auto-exposing locks/alarms/config."""
    from ..ecosystems.bridges import async_apply_exposure_preset

    await _answer(
        connection,
        msg,
        lambda: async_apply_exposure_preset(
            hass,
            preset=str(msg.get("preset") or "unihome_primary_safe"),
            assistants=msg.get("assistants"),
            entry_id=msg.get("entry_id"),
            dry_run=bool(msg.get("dry_run", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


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

    host = str(msg.get("host") or "").strip()
    if not host:
        connection.send_error(msg["id"], "invalid_args", "host is required")
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return
    stored_key = next(
        (
            d.get("key")
            for d in (rt.option("haier") or {}).get("devices") or []
            if isinstance(d, dict) and d.get("host") == host and d.get("key")
        ),
        "",
    )
    raw_key = _resolve_masked_secret(msg.get("key"), stored_key, keep=True)
    await _answer(
        connection,
        msg,
        lambda: probe_haier_lan(
            host=host,
            port=port,
            mac=str(msg.get("mac") or "").strip(),
            key=raw_key,
            model=str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        ),
    )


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
        next_devs = [d for d in devs if d.get("host") != del_host]
        saved = {"enabled": bool(next_devs) and bool(cur.get("enabled", True)), "devices": next_devs}
        if saved != cur:
            update_entry_options(hass, rt.entry, haier=saved)
        connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(next_devs)})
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
    if saved != cur:
        update_entry_options(hass, rt.entry, haier=saved)
    connection.send_result(msg["id"], {"ok": True, "haier_lan": redact_haier_devices(devs)})
