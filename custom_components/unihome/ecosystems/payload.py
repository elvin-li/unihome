"""Build the panel's ecosystems payload and keep ESPHome specs in sync."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from unihome.platforms.esphome import (
    EspHomeManager,
    EspHomeNodeSpec,
    merge_esphome_specs,
    scan_yaml_dir,
)

from .._util import (
    attached_sub,
    device_config_entry_ids,
    iter_device_entries,
    name_variants as _name_variants,
    norm_host as _norm_host,
    norm_mac_colon as _norm_mac_colon,
)
from .aqara import hub_rows
from .lan_brands import build_lan_brands_summary
from .config import (
    _MAX_PROTO_DEVICES, homekit_direction, is_protocol_enabled, normalize_ecosystems_config,
    PROTOCOL_IDS,
)
from .collect import _collect_ha_ecosystem_data, _dev_mac



def _router_wan_summary(options: Mapping[str, Any] | None, runtime: Any) -> dict[str, Any]:
    from .router_wan import resolve_router_wan_host

    opts = options or {}
    rw_opt = opts.get("router_wan") if isinstance(opts.get("router_wan"), Mapping) else {}
    entry = getattr(runtime, "entry", None) if runtime is not None else None
    host = resolve_router_wan_host(entry) if entry is not None else str(rw_opt.get("host") or "")
    coord = getattr(runtime, "attached_router_wan", None) if runtime is not None else None
    data = getattr(coord, "data", None) if coord is not None else None
    return {
        "enabled": bool(rw_opt.get("enabled", False)),
        "host": host,
        "running": coord is not None,
        "last_update_success": bool(getattr(coord, "last_update_success", False)) if coord is not None else False,
        "data": dict(data) if isinstance(data, Mapping) else None,
    }

_UNAVAIL_ESP_STATES = frozenset({"", "unavailable", "unknown"})
_ESP_AUX_TOKENS = ("led", "指示灯", "threshold", "告警", "阈值", "offset", "补偿", "微调", "校准", "model", "型号")


def _sort_esp_card_entities(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order fallback entities on ESPHome cards with primary non-LED sensors first."""
    def _key(e: dict[str, Any]) -> tuple[int, str]:
        name = str(e.get("name") or "").strip()
        eid = str(e.get("entity_id") or "").strip().lower()
        kind = str(e.get("kind") or "").strip()
        domain = eid.split(".", 1)[0] if "." in eid else ""
        low = f"{name.lower()} {eid}"
        is_aux = (
            domain in ("light", "select", "number", "button", "switch")
            or kind in ("LightInfo", "SelectInfo", "NumberInfo", "ButtonInfo", "SwitchInfo")
            or any(tok in low for tok in _ESP_AUX_TOKENS)
        )
        is_sensor = domain == "sensor" or kind == "SensorInfo"
        rank = 2 if is_aux else (0 if is_sensor else 1)
        return (rank, name.lower())

    return sorted(entities, key=_key)


def _has_explicit_yaml_host(spec: EspHomeNodeSpec) -> bool:
    if not getattr(spec, "yaml_path", ""):
        return False
    h = str(getattr(spec, "host", "") or "").strip()
    if not h or "${" in h or h.lower().endswith(".local"):
        return False
    return True


class _SpecIndex:
    """O(1) lookup index over ``by_id`` preserving first-match order of ``_match_spec_id``."""

    __slots__ = ("_count", "_fname", "_host", "_mac", "_name", "_spec_mac")

    def __init__(self, by_id: Mapping[str, EspHomeNodeSpec]) -> None:
        self._name: dict[str, tuple[int, str]] = {}
        self._fname: dict[str, tuple[int, str]] = {}
        self._host: dict[str, str] = {}
        self._mac: dict[str, str] = {}
        self._spec_mac: dict[str, str] = {}
        self._count = 0
        for node_id, spec in by_id.items():
            self.add(node_id, spec)

    def add(self, node_id: str, spec: EspHomeNodeSpec) -> None:
        idx = self._count
        self._count = idx + 1
        for v in _name_variants(node_id, getattr(spec, "name", "")):
            self._name.setdefault(v, (idx, node_id))
        for v in _name_variants(getattr(spec, "friendly_name", "")):
            self._fname.setdefault(v, (idx, node_id))
        nh = _norm_host(getattr(spec, "host", ""))
        if nh:
            self._host.setdefault(nh, node_id)
        nm = _norm_mac_colon(getattr(spec, "mac", ""))
        if nm:
            self._mac.setdefault(nm, node_id)
            self._spec_mac[node_id] = nm

    def match(self, title: str, host: str, mac: str = "", *, entry_title: str = "") -> str | None:
        want_names = _name_variants(title, entry_title)
        if want_names:
            hits = [self._name[v] for v in want_names if v in self._name]
            if hits:
                return min(hits)[1]
            hits = [self._fname[v] for v in want_names if v in self._fname]
            if hits:
                return min(hits)[1]
        want_mac = _norm_mac_colon(mac)
        if want_mac and want_mac in self._mac:
            return self._mac[want_mac]
        want_host = _norm_host(host)
        if want_host and want_host in self._host:
            cand_id = self._host[want_host]
            cand_mac = self._spec_mac.get(cand_id, "")
            if not (want_mac and cand_mac and want_mac != cand_mac):
                return cand_id
        return None


def find_mesh_pool_and_transport(rt: Any) -> tuple[Any, Any]:
    """Locate optional BLE Mesh proxy pool and ble_mesh transport defensively."""
    stack = getattr(rt, "stack", None)
    pool = getattr(rt, "mesh_pool", None) or getattr(stack, "mesh_pool", None)
    mesh_tr = None
    transports = getattr(stack, "transports", None)
    t_iter = transports.values() if isinstance(transports, Mapping) else (transports or ())
    for tr in t_iter:
        cand = getattr(tr, "mesh_pool", None) or getattr(tr, "pool", None)
        kind = str(getattr(getattr(tr, "kind", None), "value", getattr(tr, "kind", "")) or "").lower()
        if cand is not None:
            if mesh_tr is None:
                mesh_tr = tr
            if pool is None:
                pool = cand
            if kind in ("ble_mesh", "esphome_mesh"):
                mesh_tr = tr
                break
        elif kind in ("ble_mesh", "esphome_mesh"):
            mesh_tr = tr
    return pool, mesh_tr


def sync_esphome_specs(
    hass: Any,
    manager: EspHomeManager,
    yaml_dir: str = "",
    *,
    yaml_specs: Iterable[EspHomeNodeSpec] | None = None,
    options: dict[str, Any] | None = None,
) -> list[EspHomeNodeSpec]:
    """Merge HA ESPHome config/unihome nodes with local YAML specs and update *manager*."""
    specs_list = list(scan_yaml_dir(yaml_dir) if yaml_specs is None else yaml_specs)
    opts = dict(options or {})
    if not opts and hass is not None:
        try:
            u_entries = hass.config_entries.async_entries("unihome")
            if u_entries:
                opts = dict(getattr(u_entries[0], "options", {}) or {})
        except Exception:
            pass

    merged_list = merge_esphome_specs(opts, specs_list)
    by_id: dict[str, EspHomeNodeSpec] = {s.node_id: s for s in merged_list}

    if hass is not None:
        try:
            entries = [
                e
                for e in (hass.config_entries.async_entries("esphome") or ())
                if getattr(e, "source", None) != "ignore"
            ]
        except Exception:
            entries = []
        if entries:
            parsed_entries: list[tuple[Any, Mapping[str, Any], str, str]] = []
            entry_dev_mac: dict[str, str] = {}
            missing_mac_eids: list[str] = []
            for entry in entries:
                data = getattr(entry, "data", None) or {}
                entry_id = str(getattr(entry, "entry_id", "") or "")
                direct_mac = _norm_mac_colon(str(getattr(entry, "unique_id", "") or data.get("mac") or ""))
                parsed_entries.append((entry, data, entry_id, direct_mac))
                if not direct_mac and entry_id:
                    missing_mac_eids.append(entry_id)
            if missing_mac_eids:
                try:
                    from homeassistant.helpers import device_registry as dr

                    dev_reg = dr.async_get(hass)
                    for_ce = getattr(dr, "async_entries_for_config_entry", None)
                    if callable(for_ce):
                        for eid in missing_mac_eids:
                            for dev in for_ce(dev_reg, eid):
                                mac_s = _norm_mac_colon(_dev_mac(dev))
                                if mac_s:
                                    entry_dev_mac[eid] = mac_s
                                    break
                    else:
                        missing_set = set(missing_mac_eids)
                        for dev in iter_device_entries(dev_reg):
                            mac_s = _norm_mac_colon(_dev_mac(dev))
                            if not mac_s:
                                continue
                            for eid in device_config_entry_ids(dev):
                                if eid in missing_set and eid not in entry_dev_mac:
                                    entry_dev_mac[eid] = mac_s
                except Exception:
                    pass
            spec_idx = _SpecIndex(by_id)
            for entry, data, entry_id, direct_mac in parsed_entries:
                host = str(data.get("host") or "").strip()
                port = int(data.get("port") or 6053)
                noise_psk = data.get("noise_psk") or None
                password = str(data.get("password") or "")
                entry_title = str(getattr(entry, "title", "") or "")
                raw_name = str(data.get("device_name") or entry_title or "")
                entry_mac = direct_mac or entry_dev_mac.get(entry_id, "")
                node_id = (
                    spec_idx.match(raw_name, host, entry_mac, entry_title=entry_title)
                    or (raw_name or entry_id)
                )
                official_active = getattr(entry, "disabled_by", None) is None
                existing = by_id.get(node_id)
                if existing is not None:
                    if host and (official_active or not _has_explicit_yaml_host(existing)):
                        existing.host = host
                    if official_active or not existing.yaml_path:
                        existing.port = port
                    if noise_psk and (official_active or not existing.noise_psk):
                        existing.noise_psk = str(noise_psk)
                    if password and (official_active or not existing.password):
                        existing.password = password
                    if entry_mac and not existing.mac:
                        existing.mac = entry_mac
                    existing.ha_entry_id = entry_id
                    existing.official_active = official_active
                elif node_id and host:
                    new_spec = EspHomeNodeSpec(
                        node_id=node_id,
                        name=node_id,
                        friendly_name=entry_title or node_id,
                        host=host,
                        port=port,
                        mac=entry_mac,
                        noise_psk=str(noise_psk) if noise_psk else None,
                        password=password,
                        ha_entry_id=entry_id,
                        official_active=official_active,
                    )
                    by_id[node_id] = new_spec
                    spec_idx.add(node_id, new_spec)

    specs = sorted(by_id.values(), key=lambda s: ((s.friendly_name or s.node_id).lower(), s.node_id))
    manager.set_specs(specs)
    return specs


def _match_spec_id(
    by_id: dict[str, EspHomeNodeSpec],
    title: str,
    host: str,
    mac: str = "",
    *,
    entry_title: str = "",
) -> str | None:
    want_names = _name_variants(title, entry_title)
    want_host = _norm_host(host)
    want_mac = _norm_mac_colon(mac)
    for node_id, spec in by_id.items():
        if _name_variants(node_id, getattr(spec, "name", "")) & want_names:
            return node_id
    for node_id, spec in by_id.items():
        if _name_variants(getattr(spec, "friendly_name", "")) & want_names:
            return node_id
    if want_mac:
        for node_id, spec in by_id.items():
            if _norm_mac_colon(getattr(spec, "mac", "")) == want_mac:
                return node_id
    if want_host:
        for node_id, spec in by_id.items():
            if _norm_host(getattr(spec, "host", "")) == want_host:
                cand_mac = _norm_mac_colon(getattr(spec, "mac", ""))
                if not (want_mac and cand_mac and want_mac != cand_mac):
                    return node_id
    return None


def redact_haier_devices(devices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return configured Haier LAN devices with key replaced by ``has_key``."""
    from .haier_cloud import resolve_haier_local_key as _resolve_hk

    return [
        {
            "host": str(d.get("host") or ""),
            "mac": str(d.get("mac") or ""),
            "model": str(d.get("model") or "LHPA200-1.0HU1"),
            "name": str(d.get("name") or ""),
            "port": int(d.get("port") or 56800),
            "enabled": bool(d.get("enabled", True)),
            "has_key": bool(d.get("key") or d.get("has_key") or _resolve_hk(mac=d.get("mac"), host=d.get("host"))),
            **({"localkey_version": int(d["localkey_version"])} if d.get("localkey_version") not in (None, "") else {}),
        }
        for d in (devices or ())
        if isinstance(d, dict)
    ]


def is_esphome_enabled(options: dict[str, Any] | None) -> bool:
    """Return True unless the user explicitly disabled built-in ESPHome."""
    return bool(((options or {}).get("esphome") or {}).get("enabled", True))


def _ha_esp_score(rec: Mapping[str, Any] | None) -> tuple[int, int]:
    """Score an HA ESPHome device record by available entities then total entity count."""
    if not rec:
        return (0, 0)
    ents = rec.get("entities") or ()
    avail = sum(
        1
        for e in ents
        if str(e.get("state") or "").strip().lower() not in _UNAVAIL_ESP_STATES
    )
    return (avail, int(rec.get("entity_count") or len(ents)))


def _mesh_pool_status(hass: Any, *, runtime: Any = None) -> dict[str, Any]:
    """Read optional BLE Mesh proxy pool status defensively (zero network I/O)."""
    default: dict[str, Any] = {
        "available": False,
        "connected": False,
        "proxy_count": 0,
        "proxies": [],
        "active_proxy": "",
        "router_ble_proxies": [],
        "keys_ready": False,
        "mesh_device_count": 0,
        "channel": "passive",
        "candidate_count": 0,
        "nearby_1828_count": 0,
    }
    rts: list[Any] = []
    if runtime is not None:
        rts.append(runtime)
    elif hass is not None and hasattr(hass, "config_entries"):
        try:
            for entry in hass.config_entries.async_entries("unihome") or ():
                rt = getattr(entry, "runtime_data", None)
                if rt is not None:
                    rts.append(rt)
        except Exception:
            return default
    for rt in rts:
        pool, mesh_tr = find_mesh_pool_and_transport(rt)
        verify_extra: dict[str, Any] = {}
        if callable(getattr(mesh_tr, "verify_stats", None)):
            try:
                v_info = mesh_tr.verify_stats()
                if isinstance(v_info, Mapping):
                    verify_extra = dict(v_info)
            except Exception:
                pass
        opt_fn = getattr(rt, "option", None)
        cand_fn = getattr(rt, "ble_discovered_candidates", None)
        healer = attached_sub(rt, "_mesh_self_healer", "mesh_self_healer")
        hist_fn = getattr(healer, "history_list", None) if healer is not None else None
        rble = attached_sub(rt, "_router_ble", "router_ble")
        rble_rows = list(rble.snapshot() or ()) if rble is not None and callable(getattr(rble, "snapshot", None)) else []
        disc_extra: dict[str, Any] = {
            "auto_discover_join": bool(opt_fn("ble_auto_discover_join", True)) if callable(opt_fn) else True,
            "auto_assign_room": bool(opt_fn("auto_assign_ble_mesh_room", True)) if callable(opt_fn) else True,
            "ble_mesh_reset_self_heal": bool(opt_fn("ble_mesh_reset_self_heal", True)) if callable(opt_fn) else True,
            "ble_self_heal_history": list(hist_fn() or ()) if callable(hist_fn) else [],
            "ble_self_heal_pending": list(healer._pending_manual_rows() or ()) if healer is not None and callable(getattr(healer, "_pending_manual_rows", None)) else [],
            "discovered_candidates": list(cand_fn() or ()) if callable(cand_fn) else [],
            "router_ble_proxies": rble_rows,
        }
        if pool is None:
            return {**default, **verify_extra, **disc_extra}
        snap_fn = getattr(pool, "snapshot", None) or getattr(pool, "status", None)
        if callable(snap_fn):
            try:
                snap = snap_fn()
                if isinstance(snap, Mapping):
                    return {**default, "available": True, **dict(snap), **verify_extra, **disc_extra}
            except Exception:
                pass
        raw_proxies = getattr(pool, "proxies", None)
        if isinstance(raw_proxies, Mapping):
            proxies_list = list(raw_proxies.keys())
        elif isinstance(raw_proxies, (set, frozenset)):
            proxies_list = sorted(raw_proxies, key=lambda p: str(getattr(p, "node_id", p)))
        elif isinstance(raw_proxies, (list, tuple)):
            proxies_list = list(raw_proxies)
        else:
            proxies_list = []
        return {
            "available": True,
            "connected": bool(getattr(pool, "connected", bool(proxies_list))),
            "proxy_count": len(proxies_list),
            "proxies": [str(getattr(p, "node_id", p)) for p in proxies_list],
            "active_proxy": str(getattr(pool, "active_proxy", "") or ""),
            **verify_extra,
            **disc_extra,
        }
    return default


def _appliance_sources(
    hass: Any,
    appliance_rows: list[dict[str, Any]],
    haier_account: Mapping[str, Any] | None,
    haier_lan: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    entries_fn = getattr(getattr(hass, "config_entries", None), "async_entries", None) if hass is not None else None

    def _has_entries(*domains: str) -> bool:
        if not callable(entries_fn):
            return False
        for dom in domains:
            try:
                if any(getattr(e, "disabled_by", None) is None for e in entries_fn(dom)):
                    return True
            except Exception:
                continue
        return False

    hc_domains = ("home_connect", "homeconnect_ws", "homeconnect_local", "homeconnect")
    hc_count = sum(
        1 for d in appliance_rows if str(d.get("domain") or "").lower() in hc_domains
    )
    st_count = sum(1 for d in appliance_rows if str(d.get("domain") or "").lower() == "smartthings")
    haier_count = sum(1 for d in appliance_rows if str(d.get("domain") or "").lower() == "haier") or len(haier_lan)
    return {
        "home_connect": {"configured": bool(hc_count or _has_entries(*hc_domains)), "count": hc_count},
        "smartthings": {"configured": bool(st_count or _has_entries("smartthings")), "count": st_count},
        "haier": {
            "configured": bool(haier_count or (haier_account or {}).get("logged_in") or _has_entries("haier")),
            "count": haier_count,
        },
    }


def _safe_bridges_summary(
    hass: Any,
    *,
    matter_bridge: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if hass is None:
        return {
            "homekit": {"count": 0, "paired": 0, "total_accessories": 0, "over_budget": False, "bridges": []},
            "matter_bridge": dict(matter_bridge) if isinstance(matter_bridge, Mapping) else {"config": {"enabled": False}},
            "exposure": {},
            "overlap_count": 0,
        }
    try:
        from .bridges import bridges_summary

        return bridges_summary(hass, matter_bridge=matter_bridge)
    except Exception:
        return {
            "homekit": {"count": 0, "paired": 0, "total_accessories": 0, "over_budget": False, "bridges": []},
            "matter_bridge": dict(matter_bridge) if isinstance(matter_bridge, Mapping) else {"config": {"enabled": False}},
            "exposure": {},
            "overlap_count": 0,
        }


def build_ecosystems_payload(
    hass: Any,
    esphome_manager: EspHomeManager,
    options: dict[str, Any] | None = None,
    *,
    yaml_specs: Iterable[EspHomeNodeSpec] | None = None,
    versions: dict[str, Any] | None = None,
    built_platforms: Iterable[Mapping[str, Any]] | None = None,
    haier_account: dict[str, Any] | None = None,
    panasonic_account: dict[str, Any] | None = None,
    matter_bridge: dict[str, Any] | None = None,
    runtime: Any = None,
) -> dict[str, Any]:
    """Assemble full UniHome Ecosystems payload (ESPHome + Protocol Hub + HA devices)."""
    esp_cfg = (options or {}).get("esphome") or {}
    haier_cfg = (options or {}).get("haier") or {}
    yaml_dir = str(esp_cfg.get("yaml_dir") or "")
    enabled = is_esphome_enabled(options)
    eco_cfg = normalize_ecosystems_config(options)
    collected = _collect_ha_ecosystem_data(hass, eco_cfg)
    ha_groups = collected["groups"]
    ha_entries = collected["ha_entries"]
    proto_devices = collected["proto_devices"]
    hints = collected["hints"]

    nodes: list[dict[str, Any]] = []
    if enabled:
        sync_esphome_specs(hass, esphome_manager, yaml_dir=yaml_dir, yaml_specs=yaml_specs, options=options)
        ha_esp_by_mac: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        ha_esp_by_name: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        for d in ha_groups["esphome"]:
            d_score = _ha_esp_score(d)
            mac_k = (d.get("mac") or "").upper()
            if mac_k:
                prev = ha_esp_by_mac.get(mac_k)
                if prev is None or d_score > prev[0]:
                    ha_esp_by_mac[mac_k] = (d_score, d)
            name_k = (d.get("name") or "").lower()
            if name_k:
                prev = ha_esp_by_name.get(name_k)
                if prev is None or d_score > prev[0]:
                    ha_esp_by_name[name_k] = (d_score, d)
        nodes = esphome_manager.snapshot_all()
        manual_nids: set[str] = set()
        manual_hosts: set[str] = set()
        for n in esp_cfg.get("nodes") or ():
            if not isinstance(n, Mapping):
                continue
            if n.get("node_id"):
                manual_nids.add(str(n["node_id"]).strip())
            if n.get("host"):
                manual_hosts.add(_norm_host(str(n["host"])))
        rt_pool = None
        if runtime is not None:
            rt_pool, _ = find_mesh_pool_and_transport(runtime)
        elif hass is not None and hasattr(hass, "config_entries"):
            try:
                for entry in hass.config_entries.async_entries("unihome") or ():
                    rt_item = getattr(entry, "runtime_data", None)
                    if rt_item is not None:
                        rt_pool, _ = find_mesh_pool_and_transport(rt_item)
                        if rt_pool is not None:
                            break
            except Exception:
                rt_pool = None
        cluster_roles: dict[str, str] = {}
        role_by_host: dict[str, str] = {}
        role_by_name: dict[str, str] = {}
        if rt_pool is not None:
            elect_fn = getattr(rt_pool, "elect_cluster_roles", None)
            if callable(elect_fn):
                try:
                    elect_fn()
                except Exception:
                    pass
            snap_fn = getattr(rt_pool, "cluster_snapshot", None)
            cluster_snap = snap_fn() if callable(snap_fn) else {}
            if isinstance(cluster_snap, Mapping):
                raw_roles = cluster_snap.get("roles")
                if isinstance(raw_roles, Mapping):
                    cluster_roles = {str(k): str(v) for k, v in raw_roles.items() if k and v}
            raw_proxies = getattr(rt_pool, "proxies", None)
            if isinstance(raw_proxies, Mapping):
                for pkey, prow in raw_proxies.items():
                    if not isinstance(prow, Mapping):
                        continue
                    prole = str(prow.get("role") or cluster_roles.get(str(pkey)) or "").strip()
                    if not prole:
                        continue
                    phost = _norm_host(str(prow.get("host") or ""))
                    if phost and phost not in role_by_host:
                        role_by_host[phost] = prole
                    for alias in (pkey, prow.get("proxy_id"), prow.get("node_id"), prow.get("name")):
                        ak = str(alias or "").strip().lower()
                        if ak and ak not in role_by_name:
                            role_by_name[ak] = prole
        for node in nodes:
            nid = str(node.get("node_id") or "")
            nhost = _norm_host(str(node.get("host") or ""))
            node["ble_proxy_capable"] = int(node.get("bluetooth_proxy_feature_flags") or 0) > 0
            role = str(cluster_roles.get(nid) or "")
            if not role and nhost:
                role = role_by_host.get(nhost, "")
            if not role:
                for alias in (nid, node.get("name"), node.get("friendly_name")):
                    ak = str(alias or "").strip().lower()
                    if ak and ak in role_by_name:
                        role = role_by_name[ak]
                        break
            node["mesh_role"] = role
            is_manual = bool((nid and nid in manual_nids) or (nhost and nhost in manual_hosts))
            is_yaml_only = bool(node.get("yaml_path")) and not bool(node.get("ha_entry_id"))
            node["removable"] = is_manual or is_yaml_only
            hit = (
                ha_esp_by_mac.get((node.get("mac") or "").upper())
                or ha_esp_by_name.get((node["friendly_name"] or "").lower())
                or ha_esp_by_name.get((node["name"] or "").lower())
            )
            matched = hit[1] if hit is not None else None
            matched_avail = hit[0][0] if hit is not None else 0
            if matched is not None and matched_avail > 0:
                node["ha_entities"] = _sort_esp_card_entities(list(matched["entities"]))
                node["ha_entity_count"] = matched["entity_count"]
            elif node.get("live_entities"):
                node["ha_entities"] = _sort_esp_card_entities(list(node["live_entities"]))
                node["ha_entity_count"] = max(int(node.get("entity_count") or 0), len(node["live_entities"]))
            elif matched is not None:
                node["ha_entities"] = _sort_esp_card_entities(list(matched["entities"]))
                node["ha_entity_count"] = matched["entity_count"]
            else:
                node["ha_entities"] = []
                node["ha_entity_count"] = 0

    aq_hubs = hub_rows(options or {}, [dict(b) for b in (built_platforms or ())])
    protocols: dict[str, dict[str, Any]] = {}
    for pid in PROTOCOL_IDS:
        devs = proto_devices[pid]
        ents = ha_entries[pid]
        is_on = is_protocol_enabled(pid, eco_cfg[pid])
        detected = bool(ents or devs or (pid == "aqara" and aq_hubs))
        rec: dict[str, Any] = {
            "id": pid,
            "enabled": is_on,
            "ha_detected": detected,
            "ha_entries": ents,
            "config": eco_cfg[pid],
            "hints": hints[pid],
            "devices": devs[:_MAX_PROTO_DEVICES],
            "device_count": len(devs),
        }
        if pid == "aqara":
            rec["hubs"] = aq_hubs
        elif pid == "homekit":
            inbound_entries: list[dict[str, Any]] = []
            outbound_entries: list[dict[str, Any]] = []
            for e in ents:
                if homekit_direction(str(e.get("domain") or "")) == "inbound":
                    inbound_entries.append(e)
                else:
                    outbound_entries.append(e)
            inbound_devs: list[dict[str, Any]] = []
            outbound_devs: list[dict[str, Any]] = []
            for d in devs:
                if homekit_direction(str(d.get("domain") or "")) == "inbound":
                    inbound_devs.append(d)
                else:
                    outbound_devs.append(d)
            rec["inbound_entries"] = inbound_entries
            rec["outbound_entries"] = outbound_entries
            rec["inbound_devices"] = inbound_devs[:_MAX_PROTO_DEVICES]
            rec["outbound_devices"] = outbound_devs[:_MAX_PROTO_DEVICES]
            rec["inbound_count"] = len(inbound_devs)
            rec["outbound_count"] = len(outbound_entries)
        protocols[pid] = rec

    haier_lan = redact_haier_devices(haier_cfg.get("devices"))
    lan_brands = build_lan_brands_summary(hass, options, runtime=runtime)
    appliance_sources = _appliance_sources(hass, ha_groups["appliances"], haier_account, haier_lan)
    return {
        "esphome": {
            "enabled": enabled,
            "yaml_dir": yaml_dir,
            "persistent": esphome_manager.persistent,
            "idle_ttl_s": esphome_manager.idle_ttl_s,
            "versions": dict(versions or {}) if enabled else {},
            "nodes": nodes,
        },
        "protocols": protocols,
        "appliances": ha_groups["appliances"],
        "appliance_sources": appliance_sources,
        "ble": ha_groups["ble"],
        "haier_lan": haier_lan,
        "lan_brands": lan_brands,
        "haier_account": dict(haier_account or {"logged_in": False}),
        "panasonic_account": dict(panasonic_account or {"logged_in": False}),
        "matter_bridge": dict(matter_bridge or {"enabled": False}),
        "bridges_summary": _safe_bridges_summary(hass, matter_bridge=matter_bridge),
        "mesh_pool": _mesh_pool_status(hass, runtime=runtime),
        "router_wan": _router_wan_summary(options, runtime),
        "cameras": ha_groups["cameras"],
        "counts": {
            "esphome": len(nodes),
            "esphome_connected": sum(1 for n in nodes if n["connected"]),
            "appliances": len(ha_groups["appliances"]),
            "ble": len(ha_groups["ble"]),
            "haier_lan": len(haier_lan),
            "lan_brands": int(lan_brands.get("total_configured", 0)),
            "cameras": len(ha_groups["cameras"]),
            "thread": len(proto_devices["thread"]),
            "zigbee": len(proto_devices["zigbee"]),
            "aqara": len(proto_devices["aqara"]) or len(aq_hubs),
            "matter": len(proto_devices["matter"]),
            "homekit": len(proto_devices["homekit"]),
            "lan_iot": len(proto_devices["lan_iot"]),
        },
    }
