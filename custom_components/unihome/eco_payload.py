"""Build the panel's ecosystems payload and keep ESPHome specs in sync."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import re
from typing import Any

from unihome.platforms.esphome import (
    EspHomeManager,
    EspHomeNodeSpec,
    merge_esphome_specs,
    scan_yaml_dir,
)

from ._util import device_config_entry_ids, iter_device_entries
from .aqara import hub_rows
from .eco_config import (
    _MAX_PROTO_DEVICES, is_protocol_enabled, normalize_ecosystems_config, PROTOCOL_IDS,
)
from .eco_collect import _collect_ha_ecosystem_data, _dev_mac


_HEX_RE = re.compile(r"[^0-9a-f]")
_HOST_SUFFIX_RE = re.compile(r"\.(?:local|lan)\.?$", re.IGNORECASE)
_PAREN_SLUG_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")
_NAME_SEP_RE = re.compile(r"[\s_\-]+")


def _norm_host(raw: Any) -> str:
    h = str(raw or "").strip().lower().rstrip(".")
    return _HOST_SUFFIX_RE.sub("", h)


def _name_variants(*raws: Any) -> set[str]:
    out: set[str] = set()
    for raw in raws:
        text = str(raw or "").strip()
        if not text:
            continue
        cands = [text]
        m = _PAREN_SLUG_RE.match(text)
        if m:
            if m.group(1).strip():
                cands.append(m.group(1).strip())
            if m.group(2).strip():
                cands.append(m.group(2).strip())
        for cand in cands:
            norm = _NAME_SEP_RE.sub("-", cand.lower()).strip("-")
            if norm:
                out.add(norm)
    return out


def _norm_mac_colon(raw: str) -> str:
    h = _HEX_RE.sub("", str(raw or "").lower())
    if len(h) != 12:
        return ""
    return ":".join(h[i : i + 2] for i in range(0, 12, 2))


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
        entry_dev_mac: dict[str, str] = {}
        try:
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(hass)
            for dev in iter_device_entries(dev_reg):
                mac_s = _norm_mac_colon(_dev_mac(dev))
                if not mac_s:
                    continue
                for eid in device_config_entry_ids(dev):
                    if eid and eid not in entry_dev_mac:
                        entry_dev_mac[eid] = mac_s
        except Exception:
            pass
        try:
            entries = hass.config_entries.async_entries("esphome")
        except Exception:
            entries = ()
        for entry in entries:
            if getattr(entry, "source", None) == "ignore":
                continue
            data = getattr(entry, "data", {}) or {}
            host = str(data.get("host") or "").strip()
            port = int(data.get("port") or 6053)
            noise_psk = data.get("noise_psk") or None
            password = str(data.get("password") or "")
            entry_title = str(getattr(entry, "title", "") or "")
            raw_name = str(data.get("device_name") or entry_title or "")
            entry_id = str(getattr(entry, "entry_id", "") or "")
            entry_mac = (
                _norm_mac_colon(str(getattr(entry, "unique_id", "") or data.get("mac") or ""))
                or entry_dev_mac.get(entry_id, "")
            )
            node_id = (
                _match_spec_id(by_id, raw_name, host, entry_mac, entry_title=entry_title)
                or (raw_name or entry_id)
            )
            existing = by_id.get(node_id)
            if existing is not None:
                if host:
                    existing.host = host
                existing.port = port
                if noise_psk:
                    existing.noise_psk = str(noise_psk)
                if password:
                    existing.password = password
                if entry_mac and not existing.mac:
                    existing.mac = entry_mac
                existing.ha_entry_id = entry_id
            elif node_id and host:
                by_id[node_id] = EspHomeNodeSpec(
                    node_id=node_id,
                    name=node_id,
                    friendly_name=str(getattr(entry, "title", "") or node_id),
                    host=host,
                    port=port,
                    mac=entry_mac,
                    noise_psk=str(noise_psk) if noise_psk else None,
                    password=password,
                    ha_entry_id=entry_id,
                )

    specs = sorted(by_id.values(), key=lambda s: s.friendly_name or s.node_id)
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
    if want_host:
        for node_id, spec in by_id.items():
            if _norm_host(getattr(spec, "host", "")) == want_host:
                return node_id
    if want_mac:
        for node_id, spec in by_id.items():
            if _norm_mac_colon(getattr(spec, "mac", "")) == want_mac:
                return node_id
    return None


def redact_haier_devices(devices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return configured Haier LAN devices with key replaced by ``has_key``."""
    return [
        {
            "host": str(d.get("host") or ""),
            "mac": str(d.get("mac") or ""),
            "model": str(d.get("model") or "LHPA200-1.0HU1"),
            "name": str(d.get("name") or ""),
            "port": int(d.get("port") or 56800),
            "enabled": bool(d.get("enabled", True)),
            "has_key": bool(d.get("key")),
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
        if str(e.get("state") or "").strip().lower() not in ("", "unavailable", "unknown")
    )
    return (avail, int(rec.get("entity_count") or len(ents)))


def build_ecosystems_payload(
    hass: Any,
    esphome_manager: EspHomeManager,
    options: dict[str, Any] | None = None,
    *,
    yaml_specs: Iterable[EspHomeNodeSpec] | None = None,
    versions: dict[str, Any] | None = None,
    built_platforms: Iterable[Mapping[str, Any]] | None = None,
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
        for node in nodes:
            hit = (
                ha_esp_by_mac.get((node.get("mac") or "").upper())
                or ha_esp_by_name.get((node["friendly_name"] or "").lower())
                or ha_esp_by_name.get((node["name"] or "").lower())
            )
            matched = hit[1] if hit is not None else None
            matched_avail = hit[0][0] if hit is not None else 0
            if matched is not None and matched_avail > 0:
                node["ha_entities"] = matched["entities"]
                node["ha_entity_count"] = matched["entity_count"]
            elif node.get("live_entities"):
                node["ha_entities"] = node["live_entities"]
                node["ha_entity_count"] = max(int(node.get("entity_count") or 0), len(node["live_entities"]))
            elif matched is not None:
                node["ha_entities"] = matched["entities"]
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
        protocols[pid] = rec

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
        "protocols": protocols,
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
            "thread": len(proto_devices["thread"]),
            "zigbee": len(proto_devices["zigbee"]),
            "aqara": len(proto_devices["aqara"]) or len(aq_hubs),
            "matter": len(proto_devices["matter"]),
            "homekit": len(proto_devices["homekit"]),
            "lan_iot": len(proto_devices["lan_iot"]),
        },
    }
