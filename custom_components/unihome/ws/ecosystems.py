"""Panel WebSocket commands for other ecosystems: overview, ESPHome, SGCC and Haier."""

from __future__ import annotations



import asyncio
import contextlib
import math
from pathlib import Path
import sys
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from unihome.platforms import haier as _haier_platform
from unihome.platforms.haier.cloud import HaierCloudError
from unihome.platforms.matter_bridge import MatterBridgeClientError
from unihome.platforms.sgcc.client import ApiError

from .. import ecosystems as _eco_mod
from .._util import accepts_kw, ha_config_dir, maybe_await, run_blocking, update_entry_options
from ..core.redact import scrub
from ..core.stack_adapter import central_ssh_known_hosts
from ..ecosystems import (
    bridges as _bridges_mod,
    config as _eco_cfg_mod,
    curator as _curator_mod,
    haier_cloud as _haier_cloud_mod,
    lan_brands as _lan_brands_mod,
    matter_bridge as _matter_bridge_mod,
    router_wan as _router_wan_mod,
)
from ..ecosystems.payload import find_mesh_pool_and_transport as _find_mesh_pool_and_transport
from .common import _answer, _fail, _is_valid_port, _LOG, _resolve_masked_secret, make_ws_cmd

if TYPE_CHECKING:
    from unihome.ble.router_ssh_proxy import RouterBleProxyConfig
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
            "removable": (
                nid.lower() in configured_keys
                or host.lower() in configured_hosts
                or (bool(node.get("yaml_path")) and not bool(node.get("ha_entry_id")))
            ),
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
            async def _resolve_mdns_one(svc_name: str) -> tuple[str, Any, bool]:
                info = AsyncServiceInfo("_esphomelib._tcp.local.", svc_name)
                loaded = await maybe_await(info.async_request(zc, 350))
                return svc_name, info, bool(loaded)

            resolved_mdns = await asyncio.gather(
                *(_resolve_mdns_one(svc_name) for svc_name in found_names[:20]),
                return_exceptions=True,
            )
            for item in resolved_mdns:
                if isinstance(item, BaseException):
                    continue
                svc_name, info, loaded = item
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
            "connections_limit": node.get("ble_slots_limit"),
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
            if isinstance(p, Mapping):
                pid = str(p.get("proxy_id") or p.get("node_id") or p.get("host") or "").strip()
                if not pid:
                    continue
                prev = by_key.get(pid, {})
                row = {
                    **prev,
                    "proxy_id": pid,
                    "node_id": str(p.get("node_id") or pid),
                    "name": str(p.get("name") or prev.get("name") or pid),
                    "host": str(p.get("host") or prev.get("host") or ""),
                    "port": int(p.get("port") or prev.get("port") or 6053),
                    "connected": bool(p.get("connected", False)),
                    "source": "mesh_pool",
                }
                for opt_k in (
                    "role",
                    "supports_adv_tx",
                    "connections_free",
                    "connections_limit",
                    "rssi",
                    "ema_rssi",
                    "ema_ack_ms",
                    "assigned_devices",
                    "subscription_conflict",
                    "subscription_confirmed",
                    "scanner_state",
                    "scanner_mode",
                    "breaker",
                ):
                    if p.get(opt_k) is not None:
                        row[opt_k] = p[opt_k]
                if row.get("rssi") is None and row.get("ema_rssi") is not None:
                    row["rssi"] = row["ema_rssi"]
                by_key[pid] = row
            else:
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

    for entry_id, title, nid, host, port, mac in _iter_ha_esphome_entries(hass):
        if not nid or nid in by_key:
            continue
        by_key[nid] = {
            "proxy_id": nid,
            "node_id": nid,
            "name": title or nid,
            "host": host,
            "port": port,
            "mac": mac,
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

    if action in ("add_proxy", "update_proxy", "enable_proxy", "remove_proxy"):
        esp_opt = dict(rt.option("esphome") or {})
        proxies_cfg = [dict(p) for p in (esp_opt.get("proxies") or ()) if isinstance(p, dict)]
        try:
            host, port = _parse_esphome_host_port(
                msg,
                raw_cfg,
                "proxy host",
                allow_empty_host=(action in ("update_proxy", "enable_proxy", "remove_proxy")),
            )
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
            return True
        pid = str(
            msg.get("proxy_id")
            or raw_cfg.get("proxy_id")
            or msg.get("node_id")
            or raw_cfg.get("node_id")
            or host
        ).strip()
        enable_hit: dict[str, Any] | None = None
        if action == "enable_proxy" and pid:
            enable_hit = next(
                (p for p in _collect_proxies(hass, rt) if p.get("proxy_id") == pid or p.get("node_id") == pid),
                None,
            )
            if enable_hit is not None and not host:
                host = str(enable_hit.get("host") or "").strip()
                port = int(enable_hit.get("port") or port or 6053)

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
        row["enabled"] = True
        name_val = str(msg.get("friendly_name") or msg.get("name") or raw_cfg.get("name") or row.get("name") or pid)
        row["name"] = name_val
        mac_val = str(
            msg.get("mac")
            or raw_cfg.get("mac")
            or row.get("mac")
            or (enable_hit.get("mac") if enable_hit is not None else "")
            or ""
        ).strip().upper()
        if mac_val:
            row["mac"] = mac_val
        _apply_esphome_secrets(row, msg, raw_cfg)
        if action == "enable_proxy" and (not row.get("noise_psk") or not row.get("password")):
            for sk, sv in _ha_esphome_secrets_for(hass, pid, row.get("host", host)).items():
                row.setdefault(sk, sv)
        if existing is None:
            proxies_cfg.append(row)
        else:
            existing.update(row)
        esp_opt["proxies"] = proxies_cfg
        update_entry_options(hass, rt.entry, esphome=esp_opt)
        ensure_fn = getattr(rt, "async_ensure_esphome_mesh_ready", None)
        if callable(ensure_fn):
            try:
                await ensure_fn(sync_keys=True, replay_bt=True)
            except Exception as err:
                _LOG.debug("ensure esphome mesh ready on %s skipped: %s", action, err)
        _ensure_mesh_pool_attached(rt)

        pool, mesh_tr = _find_mesh_pool_and_transport(rt)
        pool_fn = (
            _first_callable(pool, "add_proxy", "async_add_proxy")
            if action in ("add_proxy", "enable_proxy")
            else _first_callable(pool, "update_proxy", "async_update_proxy")
        )
        if pool_fn is not None:
            try:
                await maybe_await(pool_fn(dict(row)))
            except Exception as err:
                _LOG.debug("mesh_pool %s skipped: %s", action, err)
        if action == "enable_proxy" and pool is not None and not getattr(pool, "connected", False):
            start_fn = _first_callable(pool, "start", "async_start")
            if start_fn is not None:
                try:
                    await maybe_await(start_fn())
                except Exception as err:
                    _LOG.debug("mesh_pool start skipped: %s", err)

        from ..ecosystems.payload import _mesh_pool_status

        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "proxy": _redact_proxy_row(row),
                "proxies": _collect_proxies(hass, rt),
                "mesh_pool": _mesh_pool_status(hass, runtime=rt),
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
            connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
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
        sync_reason = ""
        acct = getattr(rt, "account", None)
        sync_fn = getattr(acct, "async_sync_ble_mesh_keys", None)
        if callable(sync_fn):
            try:
                res = await sync_fn()
                if isinstance(res, dict):
                    cloud_synced = bool(res.get("ok"))
                    key_count = int(res.get("count") or 0)
                    sync_reason = str(res.get("reason") or "")
            except Exception as err:
                _LOG.debug("cloud mesh key sync skipped: %s", err)
        ensured_sync = False
        ensure_fn = getattr(rt, "async_ensure_esphome_mesh_ready", None)
        if callable(ensure_fn):
            try:
                pool, mesh_tr = await ensure_fn(sync_keys=True, replay_bt=True)
                ensured_sync = mesh_tr is not None
            except Exception as err:
                _LOG.debug("ensure esphome mesh ready failed: %s", err)
        targets: list[Any] = []
        if mesh_tr is not None and not ensured_sync:
            targets.append(mesh_tr)
        if pool is not None and pool is not mesh_tr:
            targets.append(pool)
        pool_synced = bool(ensured_sync)
        for target in targets:
            if (fn := _first_callable(target, "sync_keys", "async_sync_keys", "refresh_keys")) is not None:
                try:
                    await maybe_await(fn())
                    pool_synced = True
                except Exception as err:
                    _LOG.debug("mesh_sync_keys %s skipped: %s", type(target).__name__, err)
        from ..ecosystems.payload import _mesh_pool_status

        status_snap = _mesh_pool_status(hass, runtime=rt)
        keys_ready = bool(status_snap.get("keys_ready"))
        acct_data = getattr(acct, "data", None)
        auth_style = str(
            (acct_data.get("auth_style") if isinstance(acct_data, Mapping) else "")
            or getattr(getattr(acct, "api", None), "style", "")
            or ""
        ).lower()
        reason = ""
        if not keys_ready:
            has_stored_mesh_keys = False
            bmk_fn = getattr(acct, "ble_mesh_keys", None) if acct is not None else None
            if callable(bmk_fn):
                try:
                    has_stored_mesh_keys = any(
                        isinstance(v, Mapping) and v.get("net_key") and v.get("app_key")
                        for v in (bmk_fn() or {}).values()
                    )
                except Exception:
                    has_stored_mesh_keys = False
            if sync_reason:
                reason = sync_reason
            elif acct is None or getattr(acct, "api", None) is None:
                reason = "not_logged_in"
            elif auth_style == "oauth":
                reason = "oauth_requires_qr"
            elif mesh_tr is None and has_stored_mesh_keys:
                reason = "transport_disabled"
            else:
                reason = "no_mesh_keys"
        connection.send_result(
            msg["id"],
            {
                "ok": True,
                "cloud_synced": cloud_synced,
                "pool_synced": pool_synced,
                "key_count": key_count,
                "keys_ready": keys_ready,
                "reason": reason,
                "auth_style": auth_style,
                "mesh_device_count": int(status_snap.get("mesh_device_count") or 0),
                "channel": str(status_snap.get("channel") or "passive"),
                "connected": bool(status_snap.get("connected")),
                "candidate_count": int(status_snap.get("candidate_count") or 0),
                "nearby_1828_count": int(status_snap.get("nearby_1828_count") or 0),
                "mesh_pool": status_snap,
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
            _fail(connection, msg, err)
        return True

    if action == "ble_self_heal":
        try:
            connection.send_result(msg["id"], await _ble_self_heal_result(rt))
        except Exception as err:
            _fail(connection, msg, err)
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

    ws_mod = sys.modules[__name__]
    cfg_cls: Any = ws_mod.RouterBleProxyConfig

    def _merged_cfg(*, default_port: int = 22) -> RouterBleProxyConfig:
        base = dict(existing or {})
        raw_port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port")
        port = int(raw_port) if raw_port is not None else int(base.get("port") or default_port)
        raw_pw = msg.get("password") if "password" in msg else raw_cfg.get("password")
        pw = _resolve_masked_secret(raw_pw, base.get("password"), keep=True) or ""
        host = raw_host or str(base.get("host") or "").strip()
        eff_pid = pid or str(base.get("proxy_id") or (f"router_ble:{host}" if host else "")).strip()
        raw_mode = msg.get("mode") if msg.get("mode") is not None else raw_cfg.get("mode")
        mode = str(raw_mode if raw_mode is not None else (base.get("mode") or "ssh_tunnel")).strip() or "ssh_tunnel"
        raw_lan_port = msg.get("lan_port") if msg.get("lan_port") is not None else raw_cfg.get("lan_port")
        lan_port = int(raw_lan_port) if raw_lan_port is not None else int(base.get("lan_port") or 18890)
        return cfg_cls.from_dict(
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
                "mode": mode,
                "lan_port": lan_port,
            },
            known_hosts=kh,
        ).validated()

    def _snapshot() -> list[dict[str, Any]]:
        mgr = getattr(rt, "router_ble", None)
        if mgr is not None and callable(getattr(mgr, "snapshot", None)):
            return list(mgr.snapshot())
        return [cfg_cls.from_dict(r, known_hosts=kh).redacted_dict() for r in rows]

    if action == "probe_router_ble":
        cfg = _merged_cfg()
        probe = await ws_mod.probe_router_ble_ssh(cfg)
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
            "mode": cfg.mode,
            "lan_port": cfg.lan_port,
        }
        if existing is not None:
            idx = rows.index(existing)
            rows[idx] = row
        else:
            rows.append(row)
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in rows]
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
            if isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in next_rows]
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
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in rows]
        update_entry_options(hass, rt.entry, ble_ssh_proxies=rows)
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            try:
                await reload_fn(rows, restore_removed=False)
            except TypeError:
                await reload_fn(rows)
    res = await ws_mod.restore_router_ble_ssh(cfg)
    connection.send_result(msg["id"], {**res, "router_ble_proxies": _snapshot()})
    return True
_ESPHOME_PROXY_MESH_ACTIONS = frozenset({
    "scan_proxies",
    "enable_proxy",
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
_HA_CORE_CONFIG_NAMES = frozenset({
    "configuration.yaml",
    "automations.yaml",
    "scripts.yaml",
    "scenes.yaml",
    "customize.yaml",
    "secrets.yaml",
    "secrets.yml",
    "known_devices.yaml",
    "ui-lovelace.yaml",
})
_HA_RESERVED_SUBDIRS = frozenset({
    ".storage",
    "custom_components",
    "blueprints",
    "deps",
    "tts",
    "www",
})
_FORBIDDEN_EXTERNAL_YAML_ROOTS = (
    "/etc",
    "/private/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/System",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
)
_FORBIDDEN_HOME_SUBDIRS = (".ssh", ".gnupg", ".aws", ".kube")
_RESOLVED_FORBIDDEN_ROOTS_CACHE: tuple[Path, ...] | None = None
def _resolved_forbidden_yaml_roots() -> tuple[Path, ...]:
    global _RESOLVED_FORBIDDEN_ROOTS_CACHE
    if _RESOLVED_FORBIDDEN_ROOTS_CACHE is not None:
        return _RESOLVED_FORBIDDEN_ROOTS_CACHE
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw_root in _FORBIDDEN_EXTERNAL_YAML_ROOTS:
        lit = Path(raw_root)
        if lit not in seen:
            seen.add(lit)
            roots.append(lit)
        try:
            if lit.exists():
                res_root = lit.resolve()
                if res_root not in seen:
                    seen.add(res_root)
                    roots.append(res_root)
        except (OSError, RuntimeError):
            continue
    _RESOLVED_FORBIDDEN_ROOTS_CACHE = tuple(roots)
    return _RESOLVED_FORBIDDEN_ROOTS_CACHE
def _check_external_yaml_dir_safe(resolved: Path) -> None:
    if resolved == resolved.parent:
        raise ValueError("yaml_dir_outside_config_dir")
    try:
        home_resolved = Path.home().resolve()
    except (OSError, RuntimeError):
        home_resolved = None
    if home_resolved is not None:
        if resolved == home_resolved:
            raise ValueError("yaml_dir_outside_config_dir")
        for sub in _FORBIDDEN_HOME_SUBDIRS:
            forbidden_sub = (home_resolved / sub).resolve()
            if resolved == forbidden_sub or resolved.is_relative_to(forbidden_sub):
                raise ValueError("yaml_dir_outside_config_dir")
    for root in _resolved_forbidden_yaml_roots():
        if resolved == root or resolved.is_relative_to(root):
            raise ValueError("yaml_dir_outside_config_dir")
def _ha_allowlisted_external_dirs(hass: HomeAssistant) -> tuple[Path, ...]:
    raw = getattr(getattr(hass, "config", None), "allowlist_external_dirs", None)
    if not isinstance(raw, (set, frozenset, list, tuple)):
        return ()
    allowed: list[Path] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        try:
            allowed.append(Path(text).resolve())
        except (OSError, RuntimeError):
            continue
    return tuple(allowed)
def _validate_esphome_yaml_dir(hass: HomeAssistant, raw_dir: str) -> str:
    raw = str(raw_dir or "").strip()
    if not raw:
        return ""
    cfg_dir = ha_config_dir(hass)
    if cfg_dir is None:
        raise ValueError("ha_config_dir_unavailable")
    root_resolved = cfg_dir.resolve()
    cand = Path(raw)
    resolved = cand.resolve() if cand.is_absolute() else (root_resolved / cand).resolve()
    if resolved == root_resolved:
        raise ValueError("yaml_dir_outside_config_dir")
    if not resolved.is_relative_to(root_resolved):
        allowed = _ha_allowlisted_external_dirs(hass)
        if not (
            cand.is_absolute()
            and any(resolved == p or resolved.is_relative_to(p) for p in allowed)
        ):
            raise ValueError("yaml_dir_outside_config_dir")
        _check_external_yaml_dir_safe(resolved)
        return str(resolved)
    rel = resolved.relative_to(root_resolved)
    if rel.parts and rel.parts[0] in _HA_RESERVED_SUBDIRS:
        raise ValueError("yaml_dir_reserved_ha_dir")
    return str(resolved)
def _validate_saved_esphome_yaml_dir(hass: HomeAssistant, raw_saved: str) -> str:
    """Validate an already-persisted ``esphome.yaml_dir``, permitting safe external dirs."""
    try:
        return _validate_esphome_yaml_dir(hass, raw_saved)
    except ValueError as err:
        if str(err) != "yaml_dir_outside_config_dir":
            raise
    raw = str(raw_saved or "").strip()
    cand = Path(raw)
    if not cand.is_absolute():
        raise ValueError("yaml_dir_outside_config_dir")
    cfg_dir = ha_config_dir(hass)
    if cfg_dir is None:
        raise ValueError("ha_config_dir_unavailable")
    root_resolved = cfg_dir.resolve()
    resolved = cand.resolve()
    if resolved == root_resolved or resolved.is_relative_to(root_resolved) or not resolved.is_dir():
        raise ValueError("yaml_dir_outside_config_dir")
    _check_external_yaml_dir_safe(resolved)
    return str(resolved)
def _resolve_esphome_yaml_action_dir(hass: HomeAssistant, esp_opt: Mapping[str, Any], raw_msg_dir: str) -> str:
    raw_saved = str(esp_opt.get("yaml_dir") or "").strip()
    saved_dir = ""
    saved_in_cfg = True
    if raw_saved:
        try:
            saved_dir = _validate_esphome_yaml_dir(hass, raw_saved)
        except ValueError as err:
            if str(err) != "yaml_dir_outside_config_dir":
                raise
            saved_dir = _validate_saved_esphome_yaml_dir(hass, raw_saved)
            saved_in_cfg = False
    req_raw = str(raw_msg_dir or "").strip()
    if saved_dir:
        if not req_raw:
            return saved_dir
        if saved_in_cfg:
            req_dir = _validate_esphome_yaml_dir(hass, req_raw)
            if not Path(req_dir).resolve().is_relative_to(Path(saved_dir).resolve()):
                raise ValueError("yaml_dir_outside_configured_dir")
            return req_dir
        cand = Path(req_raw)
        saved_resolved = Path(saved_dir).resolve()
        req_resolved = cand.resolve() if cand.is_absolute() else (saved_resolved / cand).resolve()
        if not req_resolved.is_relative_to(saved_resolved):
            raise ValueError("yaml_dir_outside_configured_dir")
        return str(req_resolved)
    yaml_dir = _validate_esphome_yaml_dir(hass, req_raw)
    if not yaml_dir:
        raise ValueError("yaml_dir_missing")
    return yaml_dir
def _reject_ha_core_yaml_filename(filename: str) -> None:
    name = Path(str(filename or "").strip()).name.lower()
    if name in _HA_CORE_CONFIG_NAMES:
        raise ValueError("ha_core_config_forbidden")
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
    await _answer_scrubbed(
        connection,
        msg,
        lambda: rt.sgcc.async_csg_qr_start(str(msg.get("channel") or "app")),
        ((ApiError, "csg_auth_failed"),),
    )
@make_ws_cmd("unihome/csg_qr_poll", {vol.Required("login_id"): str}, pass_rt=True)
async def ws_csg_qr_poll(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Poll CSG QR login status and store auth_token once confirmed."""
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
    async def _work() -> dict[str, Any]:
        res = await rt.sgcc.async_sgcc_sms_send(str(msg["phone"]))
        return {"ok": True, **res}

    await _answer_scrubbed(connection, msg, _work, ((ApiError, "sgcc_auth_failed"),))
@make_ws_cmd("unihome/sgcc_sms_login", {
    vol.Required("phone"): str,
    vol.Required("code"): str,
    vol.Optional("code_key", default=""): str,
    vol.Optional("business_type", default=""): str,
}, pass_rt=True)
async def ws_sgcc_sms_login(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Verify 95598 native App SMS OTP and persist session token."""
    phone = str(msg["phone"]).strip()
    try:
        res = await rt.sgcc.async_sgcc_sms_login(
            phone,
            str(msg["code"]),
            code_key=str(msg.get("code_key") or ""),
            business_type=str(msg.get("business_type") or ""),
        )
    except ApiError as err:
        connection.send_error(msg["id"], "sgcc_auth_failed", _scrub_err_msg(err))
        return
    except Exception as err:
        _fail(connection, msg, err)
        return
    try:
        stored = dict(rt.option("sgcc") or {})
        stored["provider"] = "sgcc"
        if phone:
            stored["account"] = phone
        update_entry_options(hass, rt.entry, sgcc=stored)
        rt.sgcc.start()
        status = await rt.sgcc.async_status_payload()
    except Exception as err:
        _fail(connection, msg, err)
        return
    connection.send_result(msg["id"], {"ok": True, "sgcc": status, **res})


CSG_COMMANDS = (ws_csg_qr_start, ws_csg_qr_poll, ws_csg_sms_send, ws_csg_sms_login, ws_sgcc_sms_send, ws_sgcc_sms_login)


@make_ws_cmd("unihome/bridge_overview", pass_rt=True)
async def ws_bridge_overview(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return unified HomeKit Bridges, Matter Bridge, HA exposure, and cross-bridge overlaps."""
    await _answer(connection, msg, lambda: _bridges_mod.async_bridge_overview(hass, rt.entry))


@make_ws_cmd("unihome/homekit_action", {
    vol.Required("action"): vol.In(("reset_accessory", "setup_sheet")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("entity_ids"): [str],
}, pass_rt=True)
async def ws_homekit_action(hass: HomeAssistant, connection: Any, msg: dict, _rt: Any) -> None:
    """Run an Apple HomeKit bridge helper action (reset_accessory or setup_sheet)."""
    await _answer(
        connection,
        msg,
        lambda: _bridges_mod.async_homekit_action(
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
    await _answer(
        connection,
        msg,
        lambda: _bridges_mod.async_apply_exposure_preset(
            hass,
            preset=str(msg.get("preset") or "unihome_primary_safe"),
            assistants=msg.get("assistants"),
            entry_id=msg.get("entry_id"),
            dry_run=bool(msg.get("dry_run", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


def _curate_options_from_msg(msg: dict[str, Any]) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    for key in (
        "target",
        "entry_id",
        "light_group_policy",
        "include_safety_sensors",
        "include_climate_sensors",
        "include_security_domains",
        "include_cameras",
        "include_media_players",
        "include_appliance_switches",
        "critical_power_guard",
        "bilingual_aliases",
        "name_prefix_policy",
        "reset_changed_types",
    ):
        if key in msg and msg[key] is not None:
            opts[key] = msg[key]
    return opts


@make_ws_cmd("unihome/room_mapping_get", {})
async def ws_room_mapping_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return Step 0 HA room hygiene audit and cross-ecosystem room mapping table."""
    await _answer(connection, msg, lambda: _curator_mod.async_get_room_mapping(hass))


@make_ws_cmd("unihome/room_mapping_set", {
    vol.Required("mapping"): dict,
    vol.Optional("google_room_lang"): vol.In(("detected", "zh", "en")),
    vol.Optional("homekit_room_lang"): vol.In(("zh", "en")),
    vol.Optional("matter_room_lang"): vol.In(("ha", "google", "en")),
    vol.Optional("scope", default="all"): vol.In(("all", "homekit", "google_assistant", "matter_bridge")),
})
async def ws_room_mapping_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Save cross-ecosystem room mapping overrides (all or per-ecosystem scope)."""
    raw_map = msg.get("mapping") or {}
    await _answer(
        connection,
        msg,
        lambda: _curator_mod.async_set_room_mapping(
            hass,
            raw_map,
            google_room_lang=msg.get("google_room_lang"),
            homekit_room_lang=msg.get("homekit_room_lang"),
            matter_room_lang=msg.get("matter_room_lang"),
            scope=str(msg.get("scope") or "all"),
        ),
    )


@make_ws_cmd("unihome/room_manage", {
    vol.Required("action"): vol.In(("create_area", "rename_area", "delete_area", "assign_area", "batch_assign")),
    vol.Optional("area_id", default=""): str,
    vol.Optional("name", default=""): str,
    vol.Optional("aliases"): [str],
    vol.Optional("icon", default=""): str,
    vol.Optional("homekit_room", default=""): str,
    vol.Optional("google_room", default=""): str,
    vol.Optional("matter_room", default=""): str,
    vol.Optional("floor_id", default=""): str,
    vol.Optional("entity_ids"): [str],
    vol.Optional("device_ids"): [str],
    vol.Optional("assignments"): list,
    vol.Optional("sync_device", default=True): bool,
    vol.Optional("force", default=False): bool,
})
async def ws_room_manage(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Create, rename, delete, or assign HA areas directly from Curator."""
    await _answer(
        connection,
        msg,
        lambda: _curator_mod.async_manage_room(
            hass,
            str(msg["action"]),
            area_id=msg.get("area_id", ""),
            name=msg.get("name", ""),
            aliases=msg.get("aliases"),
            icon=msg.get("icon", ""),
            homekit_room=msg.get("homekit_room", ""),
            google_room=msg.get("google_room", ""),
            matter_room=msg.get("matter_room", ""),
            floor_id=msg.get("floor_id", ""),
            entity_ids=msg.get("entity_ids") or (),
            device_ids=msg.get("device_ids") or (),
            assignments=msg.get("assignments") or (),
            sync_device=bool(msg.get("sync_device", True)),
            force=bool(msg.get("force", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


_CURATE_COMMON_SCHEMA: dict[Any, Any] = {
    vol.Optional("target", default="homekit"): vol.In(("homekit", "google_assistant", "matter_bridge")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("light_group_policy", default="prefer_individual"): vol.In(("prefer_individual", "prefer_group", "keep_both")),
    vol.Optional("include_safety_sensors", default=False): bool,
    vol.Optional("include_climate_sensors", default=False): bool,
    vol.Optional("include_security_domains", default=False): bool,
    vol.Optional("include_cameras", default=False): bool,
    vol.Optional("include_media_players", default=False): bool,
    vol.Optional("include_appliance_switches", default=False): bool,
    vol.Optional("critical_power_guard", default=True): bool,
    vol.Optional("bilingual_aliases", default=True): bool,
    vol.Optional("name_prefix_policy", default=""): str,
    vol.Optional("reset_changed_types", default=False): bool,
}


@make_ws_cmd("unihome/ecosystem_curate_plan", {
    **_CURATE_COMMON_SCHEMA,
    vol.Optional("include_multi_bridge_plan", default=False): bool,
}, pass_rt=True)
async def ws_ecosystem_curate_plan(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Preview curated entities, quotas, room mappings, and warnings for one ecosystem."""
    target = str(msg.get("target") or "homekit")
    opts = _curate_options_from_msg(msg)
    include_mb = bool(msg.get("include_multi_bridge_plan", False))
    await _answer(
        connection,
        msg,
        lambda: _curator_mod.async_curate_plan(
            hass,
            target,
            entry=rt.entry,
            options=opts,
            include_multi_bridge_plan=include_mb,
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/ecosystem_curate_apply", {
    **_CURATE_COMMON_SCHEMA,
    vol.Optional("dry_run", default=True): bool,
    vol.Optional("overrides", default={}): dict,
    vol.Optional("sync_aliases", default=False): bool,
    vol.Optional("auto_request_sync", default=False): bool,
}, pass_rt=True)
async def ws_ecosystem_curate_apply(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Dry-run or apply curated whitelist/config to HomeKit, Google Assistant, or Matter Bridge."""
    target = str(msg.get("target") or "homekit")
    opts = _curate_options_from_msg(msg)
    await _answer(
        connection,
        msg,
        lambda: _curator_mod.async_curate_apply(
            hass,
            target,
            entry=rt.entry,
            options=opts,
            dry_run=bool(msg.get("dry_run", True)),
            overrides=msg.get("overrides") or {},
            sync_aliases=bool(msg.get("sync_aliases", False)),
            auto_request_sync=bool(msg.get("auto_request_sync", False)),
        ),
        ((ValueError, "invalid_args"),),
    )


@make_ws_cmd("unihome/ecosystem_curate_rollback", {
    vol.Required("snapshot_id"): str,
}, pass_rt=True)
async def ws_ecosystem_curate_rollback(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Restore a previously saved ecosystem curation snapshot."""
    snapshot_id = str(msg.get("snapshot_id") or "").strip()
    await _answer(
        connection,
        msg,
        lambda: _curator_mod.async_curate_rollback(hass, snapshot_id, entry=rt.entry),
        ((ValueError, "invalid_args"),),
    )


BRIDGE_COMMANDS = (
    ws_bridge_overview,
    ws_homekit_action,
    ws_expose_apply,
    ws_room_mapping_get,
    ws_room_mapping_set,
    ws_room_manage,
    ws_ecosystem_curate_plan,
    ws_ecosystem_curate_apply,
    ws_ecosystem_curate_rollback,
)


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
    vol.Optional("app_source", default=""): str,
}, pass_rt=True)
async def ws_haier_probe(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Probe a Haier LAN appliance, sweep UDP 7083, or manage Haier cloud account & sync."""
    action = str(msg.get("action") or "probe")
    if action != "probe":
        mgr = _haier_cloud_mod.haier_manager(hass, rt.entry)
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
                    app_source=str(msg.get("app_source") or ""),
                )
                try:
                    synced = await mgr.async_sync_devices(rt)
                except Exception as sync_err:
                    cur_devs = list((rt.option("haier") or {}).get("devices") or ())
                    connection.send_result(
                        msg["id"],
                        {
                            "ok": True,
                            "haier_account": acct,
                            "haier_lan": _eco_mod.redact_haier_devices(cur_devs),
                            "discovered": [],
                            "cloud_devices": [],
                            "sync_error": _scrub_err_msg(sync_err),
                            "sync_error_code": getattr(sync_err, "code", type(sync_err).__name__),
                        },
                    )
                else:
                    connection.send_result(msg["id"], {**synced, "haier_account": acct})
            else:
                connection.send_result(msg["id"], await mgr.async_sync_devices(rt))
        except HaierCloudError as err:
            connection.send_error(msg["id"], err.code, _scrub_err_msg(err))
        except Exception as err:
            _fail(connection, msg, err)
        return

    try:
        host = _eco_cfg_mod._clean_host(msg.get("host"), "haier host")
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return

    stored_key = next(
        (
            _haier_cloud_mod.resolve_haier_local_key(hass, mac=d.get("mac"), host=d.get("host"), fallback=d.get("key"))
            for d in (rt.option("haier") or {}).get("devices") or []
            if isinstance(d, dict) and d.get("host") == host
        ),
        "",
    )
    raw_key = _resolve_masked_secret(msg.get("key"), stored_key, keep=True)
    await _answer(
        connection,
        msg,
        lambda: _haier_platform.probe_haier_lan(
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
    del_host = str(msg.get("delete_host") or "").strip()
    cur = dict(rt.option("haier") or {})
    devs = [dict(d) for d in (cur.get("devices") or []) if isinstance(d, dict)]
    if del_host:
        next_devs = [d for d in devs if d.get("host") != del_host]
        saved = {"enabled": bool(next_devs) and bool(cur.get("enabled", True)), "devices": next_devs}
        if saved != cur:
            update_entry_options(hass, rt.entry, haier=saved)
        connection.send_result(msg["id"], {"ok": True, "haier_lan": _eco_mod.redact_haier_devices(next_devs)})
        return

    try:
        host = _eco_cfg_mod._clean_host(msg.get("host"), "haier host")
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_args", _scrub_err_msg(err))
        return
    port = msg.get("port", 56800)
    if not _is_valid_port(port):
        connection.send_error(msg["id"], "invalid_args", "port must be 1..65535")
        return

    existing = next((d for d in devs if d.get("host") == host), None)
    existing_secret = (
        _haier_cloud_mod.resolve_haier_local_key(
            hass, mac=existing.get("mac"), host=existing.get("host"), fallback=existing.get("key")
        )
        if existing is not None
        else ""
    )
    final_key = (
        _resolve_masked_secret(msg.get("key"), existing_secret, keep=bool(msg.get("keep_key")))
        if existing is not None
        else str(msg.get("key") or "")
    )
    mac_val = str(msg.get("mac") or "").strip() or (
        str(existing.get("mac") or "").strip() if existing else ""
    )
    rec = {
        "host": host,
        "port": port,
        "mac": mac_val,
        "key": final_key,
        "model": str(msg.get("model") or "LHPA200-1.0HU1").strip(),
        "name": str(msg.get("name") or "").strip() or (existing.get("name") if existing else ""),
        "enabled": bool(msg.get("enabled", True)),
    }
    vers = msg.get("localkey_version")
    vers_int: int | None = None
    if isinstance(vers, int) and not isinstance(vers, bool):
        rec["localkey_version"] = vers
        vers_int = vers
    elif existing is not None and "localkey_version" in existing:
        rec["localkey_version"] = existing["localkey_version"]
        ev = existing["localkey_version"]
        if isinstance(ev, int) and not isinstance(ev, bool):
            vers_int = ev
    if final_key:
        _haier_cloud_mod.cache_haier_local_key(hass, mac=mac_val, host=host, key=final_key, vers=vers_int)
        if hasattr(hass, "async_create_task") and getattr(rt, "entry", None) is not None:
            ident_k = mac_val or host
            mgr = _haier_cloud_mod.haier_manager(hass, rt.entry)
            hass.async_create_task(mgr.async_save_local_keys({ident_k: (final_key, vers_int)}))
    if existing is not None:
        existing.update(rec)
    else:
        devs.append(rec)
    saved = {"enabled": bool(cur.get("enabled", False) or rec["enabled"]), "devices": devs}
    if saved != cur:
        update_entry_options(hass, rt.entry, haier=saved)
    connection.send_result(msg["id"], {"ok": True, "haier_lan": _eco_mod.redact_haier_devices(devs)})


@make_ws_cmd("unihome/router_wan_status", {}, pass_rt=True)
async def ws_router_wan_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return current RouterWanCoordinator status and resolved target host."""
    opts = getattr(rt.entry, "options", None) or {}
    rw_opt = opts.get("router_wan") if isinstance(opts.get("router_wan"), Mapping) else {}
    coord = getattr(rt, "attached_router_wan", None)
    data = getattr(coord, "data", None) if coord is not None else None
    connection.send_result(msg["id"], {
        "enabled": bool(rw_opt.get("enabled", False)),
        "host": _router_wan_mod.resolve_router_wan_host(rt.entry),
        "running": coord is not None,
        "last_update_success": bool(getattr(coord, "last_update_success", False)) if coord is not None else False,
        "data": dict(data) if isinstance(data, Mapping) else None,
    })


@make_ws_cmd(
    "unihome/router_wan_adopt",
    {
        vol.Optional("enabled"): bool,
        vol.Optional("host"): str,
        vol.Optional("adopt", default=True): bool,
    },
    pass_rt=True,
)
async def ws_router_wan_adopt(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Adopt existing HA ``upnp`` WAN entities and optionally toggle/configure ``router_wan``."""
    async def _work() -> dict[str, Any]:
        opts = dict(getattr(rt.entry, "options", None) or {})
        cur_rw = dict(opts["router_wan"]) if isinstance(opts.get("router_wan"), Mapping) else {}
        changed = False
        if "enabled" in msg:
            cur_rw["enabled"] = bool(msg["enabled"])
            changed = True
        if "host" in msg:
            h = str(msg.get("host") or "").strip()
            if h:
                cur_rw["host"] = h
            else:
                cur_rw.pop("host", None)
            changed = True
        if changed:
            update_entry_options(hass, rt.entry, router_wan=cur_rw)
            if cur_rw.get("enabled"):
                ensure = getattr(rt, "async_ensure_router_wan", None)
                if callable(ensure):
                    await ensure()
            else:
                coord = getattr(rt, "attached_router_wan", None)
                if coord is not None:
                    shut = getattr(coord, "async_shutdown", None)
                    if callable(shut):
                        await shut()
                    rt._router_wan = None

        adopted: list[str] = []
        if bool(msg.get("adopt", True)):
            adopted = await _router_wan_mod.async_adopt_upnp_router_entities(hass, rt.entry)
            if adopted and not cur_rw.get("enabled") and "enabled" not in msg:
                cur_rw["enabled"] = True
                update_entry_options(hass, rt.entry, router_wan=cur_rw)
                ensure = getattr(rt, "async_ensure_router_wan", None)
                if callable(ensure):
                    await ensure()

        coord = getattr(rt, "attached_router_wan", None)
        data = getattr(coord, "data", None) if coord is not None else None
        return {
            "adopted": adopted,
            "count": len(adopted),
            "enabled": bool(cur_rw.get("enabled", False)),
            "host": _router_wan_mod.resolve_router_wan_host(rt.entry),
            "running": coord is not None,
            "last_update_success": bool(getattr(coord, "last_update_success", False)) if coord is not None else False,
            "data": dict(data) if isinstance(data, Mapping) else None,
        }

    await _answer(connection, msg, _work)
