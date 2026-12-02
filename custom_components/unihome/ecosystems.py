"""Multi-ecosystem aggregator for the UniHome Ecosystems panel."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from unihome.platforms.esphome import (
    EspHomeManager,
    EspHomeNodeSpec,
    get_esphome_versions,
    merge_esphome_specs,
    scan_yaml_dir,
)

ECOSYSTEM_DOMAINS: dict[str, tuple[str, str]] = {
    "esphome": ("esphome", "ESPHome"),
    "bthome": ("ble", "BTHome"),
    "xiaomi_ble": ("ble", "Xiaomi BLE"),
    "haier": ("appliances", "Haier"),
    "homeconnect_ws": ("appliances", "Bosch / Home Connect"),
    "home_connect": ("appliances", "Bosch / Home Connect"),
    "smartthings": ("appliances", "Samsung SmartThings"),
    "aqara_gateway": ("cameras", "Aqara"),
    "homekit_controller": ("cameras", "HomeKit"),
    "homekit": ("cameras", "HomeKit"),
    "onvif": ("cameras", "ONVIF"),
    "camera": ("cameras", "Camera"),
}


def _iter_pairs(items: Any) -> Iterable[tuple[Any, Any]]:
    """Yield (first, second) safely for 2- or 3-tuples in HA device registries."""
    for item in items or ():
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            yield item[0], item[1]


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
            entries = hass.config_entries.async_entries("esphome")
        except Exception:
            entries = ()
        for entry in entries:
            data = getattr(entry, "data", {}) or {}
            host = str(data.get("host") or "")
            port = int(data.get("port") or 6053)
            noise_psk = data.get("noise_psk") or None
            password = str(data.get("password") or "")
            raw_name = str(data.get("device_name") or getattr(entry, "title", "") or "")
            node_id = _match_spec_id(by_id, raw_name, host) or (raw_name or getattr(entry, "entry_id", ""))
            existing = by_id.get(node_id)
            if existing is not None:
                if host:
                    existing.host = host
                existing.port = port
                if noise_psk:
                    existing.noise_psk = str(noise_psk)
                if password:
                    existing.password = password
                existing.ha_entry_id = str(getattr(entry, "entry_id", "") or "")
            elif node_id:
                by_id[node_id] = EspHomeNodeSpec(
                    node_id=node_id,
                    name=node_id,
                    friendly_name=str(getattr(entry, "title", "") or node_id),
                    host=host,
                    port=port,
                    noise_psk=str(noise_psk) if noise_psk else None,
                    password=password,
                    ha_entry_id=str(getattr(entry, "entry_id", "") or ""),
                )

    specs = sorted(by_id.values(), key=lambda s: s.friendly_name or s.node_id)
    manager.set_specs(specs)
    return specs


def _match_spec_id(by_id: dict[str, EspHomeNodeSpec], title: str, host: str) -> str | None:
    norm_title = title.strip().lower().replace("_", "-")
    for node_id, spec in by_id.items():
        if node_id.lower().replace("_", "-") == norm_title:
            return node_id
        if spec.friendly_name and spec.friendly_name == title:
            return node_id
        if host and spec.host == host:
            return node_id
    return None


def _entity_summary(hass: Any, dev_id: str) -> list[dict[str, Any]]:
    try:
        from homeassistant.helpers import entity_registry as er
    except Exception:
        return []
    reg = er.async_get(hass)
    entries = er.async_entries_for_device(reg, dev_id)
    out: list[dict[str, Any]] = []
    for ent in entries:
        if getattr(ent, "disabled_by", None) is not None:
            continue
        state_obj = hass.states.get(ent.entity_id)
        out.append({
            "entity_id": ent.entity_id,
            "name": ent.name or ent.original_name or ent.entity_id,
            "domain": ent.domain,
            "state": state_obj.state if state_obj is not None else "unavailable",
            "unit": (state_obj.attributes.get("unit_of_measurement") if state_obj else None) or "",
        })
    return out


def _collect_ha_devices(hass: Any) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {"esphome": [], "ble": [], "appliances": [], "cameras": []}
    if hass is None or not hasattr(hass, "data"):
        return groups
    try:
        from homeassistant.helpers import device_registry as dr

        dev_reg = dr.async_get(hass)
    except Exception:
        return groups
    entry_domain: dict[str, str] = {}
    for entry in hass.config_entries.async_entries():
        entry_domain[entry.entry_id] = entry.domain

    for dev in dev_reg.devices.values():
        if getattr(dev, "disabled_by", None) is not None:
            continue
        domains: Iterable[str] = (entry_domain.get(eid, "") for eid in dev.config_entries)
        matched_cat = ""
        matched_dom = ""
        matched_label = ""
        if any(ns == "unihome" and str(ident).startswith("esphome:") for ns, ident in _iter_pairs(getattr(dev, "identifiers", ()))):
            matched_cat, matched_label = ("esphome", "ESPHome")
            matched_dom = "esphome"
        else:
            for dom in domains:
                if dom in ECOSYSTEM_DOMAINS:
                    matched_cat, matched_label = ECOSYSTEM_DOMAINS[dom]
                    matched_dom = dom
                    break
        if not matched_cat:
            continue

        ents = _entity_summary(hass, dev.id)
        # For generic camera/homekit integrations, only include devices that actually expose a camera entity.
        if matched_dom in {"homekit_controller", "homekit", "camera"} and not any(
            e["domain"] == "camera" for e in ents
        ):
            continue

        dev_mac = ""
        for ns, ident in _iter_pairs(getattr(dev, "identifiers", ())):
            if ns == "unihome" and str(ident).startswith("esphome:"):
                dev_mac = str(ident).split(":", 1)[1].strip().upper()
                break
        if not dev_mac:
            for c_kind, c_val in _iter_pairs(getattr(dev, "connections", ())):
                if c_kind == "mac" and c_val:
                    dev_mac = str(c_val).strip().upper()
                    break

        name = dev.name_by_user or dev.name or dev.model or dev.id
        groups[matched_cat].append({
            "id": dev.id,
            "name": name,
            "mac": dev_mac,
            "brand": matched_label,
            "domain": matched_dom,
            "manufacturer": dev.manufacturer or "",
            "model": dev.model or "",
            "sw_version": dev.sw_version or "",
            "entities": ents[:16],
            "entity_count": len(ents),
        })
    return groups


def redact_haier_devices(devices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return configured Haier LAN devices with key replaced by ``has_key``."""
    out: list[dict[str, Any]] = []
    for d in devices or []:
        if not isinstance(d, dict):
            continue
        out.append({
            "host": str(d.get("host") or ""),
            "port": int(d.get("port") or 56800),
            "mac": str(d.get("mac") or ""),
            "model": str(d.get("model") or "LHPA200-1.0HU1"),
            "name": str(d.get("name") or ""),
            "enabled": bool(d.get("enabled", True)),
            "has_key": bool(d.get("key")),
        })
    return out


def is_esphome_enabled(options: dict[str, Any] | None) -> bool:
    """Return True unless the user explicitly disabled built-in ESPHome."""
    return bool(((options or {}).get("esphome") or {}).get("enabled", True))


def build_ecosystems_payload(
    hass: Any,
    esphome_manager: EspHomeManager,
    options: dict[str, Any] | None = None,
    *,
    yaml_specs: Iterable[EspHomeNodeSpec] | None = None,
    versions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble full UniHome Ecosystems payload (ESPHome nodes + HA multi-brand devices)."""
    esp_cfg = (options or {}).get("esphome") or {}
    haier_cfg = (options or {}).get("haier") or {}
    yaml_dir = str(esp_cfg.get("yaml_dir") or "")
    enabled = is_esphome_enabled(options)
    ha_groups = _collect_ha_devices(hass)

    nodes: list[dict[str, Any]] = []
    if enabled:
        sync_esphome_specs(hass, esphome_manager, yaml_dir=yaml_dir, yaml_specs=yaml_specs, options=options)
        ha_esp_by_mac = {d["mac"].upper(): d for d in ha_groups["esphome"] if d.get("mac")}
        ha_esp_by_name = {d["name"].lower(): d for d in ha_groups["esphome"]}
        nodes = esphome_manager.snapshot_all()
        for node in nodes:
            matched = (
                ha_esp_by_mac.get((node.get("mac") or "").upper())
                or ha_esp_by_name.get((node["friendly_name"] or "").lower())
                or ha_esp_by_name.get((node["name"] or "").lower())
            )
            if matched is not None:
                node["ha_entities"] = matched["entities"]
                node["ha_entity_count"] = matched["entity_count"]
            else:
                node["ha_entities"] = []
                node["ha_entity_count"] = 0

    haier_lan = redact_haier_devices(haier_cfg.get("devices"))
    return {
        "esphome": {
            "enabled": enabled,
            "yaml_dir": yaml_dir,
            "persistent": esphome_manager.persistent,
            "idle_ttl_s": esphome_manager.idle_ttl_s,
            "versions": dict(versions or {}) if enabled else {},
            "nodes": nodes,
        },
        "appliances": ha_groups["appliances"],
        "ble": ha_groups["ble"],
        "haier_lan": haier_lan,
        "cameras": ha_groups["cameras"],
        "counts": {
            "esphome": len(nodes),
            "esphome_connected": sum(1 for n in nodes if n["connected"]),
            "appliances": len(ha_groups["appliances"]),
            "ble": len(ha_groups["ble"]),
            "haier_lan": len(haier_lan),
            "cameras": len(ha_groups["cameras"]),
        },
    }


async def _scan_yaml_offload(hass: Any, yaml_dir: str) -> list[EspHomeNodeSpec]:
    if not yaml_dir:
        return []
    exec_job = getattr(hass, "async_add_executor_job", None)
    if callable(exec_job):
        return await exec_job(scan_yaml_dir, yaml_dir)
    return await asyncio.to_thread(scan_yaml_dir, yaml_dir)


async def async_sync_esphome_specs(
    hass: Any,
    manager: EspHomeManager,
    yaml_dir: str = "",
    *,
    options: dict[str, Any] | None = None,
) -> list[EspHomeNodeSpec]:
    """Non-blocking wrapper that scans YAML files in executor before reading HA registries."""
    yaml_specs = await _scan_yaml_offload(hass, yaml_dir)
    return sync_esphome_specs(hass, manager, yaml_dir=yaml_dir, yaml_specs=yaml_specs, options=options)


async def async_build_ecosystems_payload(
    hass: Any,
    esphome_manager: EspHomeManager,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Non-blocking wrapper that scans YAML files off the event loop."""
    if not is_esphome_enabled(options):
        return build_ecosystems_payload(
            hass,
            esphome_manager,
            options,
            yaml_specs=[],
            versions={},
        )
    yaml_dir = str(((options or {}).get("esphome") or {}).get("yaml_dir") or "")
    yaml_specs, versions = await asyncio.gather(
        _scan_yaml_offload(hass, yaml_dir),
        get_esphome_versions(),
    )
    return build_ecosystems_payload(
        hass,
        esphome_manager,
        options,
        yaml_specs=yaml_specs,
        versions=versions,
    )
