"""Read the HA device and entity registries into per-ecosystem device summaries."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any


from .._util import device_config_entry_ids, iter_device_entries, iter_entity_entries, iter_pairs
from .config import (
    _CAMERA_BRANDS, _DOMAIN_LABELS, ECOSYSTEM_DOMAINS, homekit_direction, is_protocol_enabled,
    PROTOCOL_ENTRY_DOMAINS, PROTOCOL_IDS,
)
from .appliances import build_appliance_hero, sort_ecosystem_entities


_EMPTY_DICT: dict[str, Any] = {}
_MISSING = object()
_iter_pairs = iter_pairs


def _entity_entry_to_summary(
    hass: Any,
    ent: Any,
    *,
    states_by_eid: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    eid = ent.entity_id
    if states_by_eid is not None:
        state_obj = states_by_eid.get(eid)
    else:
        states = getattr(hass, "states", None)
        state_obj = states.get(eid) if states is not None else None
    if state_obj is not None:
        attrs = getattr(state_obj, "attributes", None) or _EMPTY_DICT
        sf = attrs.get("supported_features")
        state_val = state_obj.state
        unit = attrs.get("unit_of_measurement") or ""
        fname = attrs.get("friendly_name")
        dc = attrs.get("device_class") or ""
        opts = attrs.get("options") if isinstance(attrs.get("options"), list) else None
    else:
        sf = None
        state_val = "unavailable"
        unit = ""
        fname = None
        dc = ""
        opts = None
    if sf is None:
        sf = getattr(ent, "supported_features", 0)
    if not dc:
        dc = getattr(ent, "device_class", None) or getattr(ent, "original_device_class", None) or ""
    dom = getattr(ent, "domain", None)
    if not dom:
        dom = eid.partition(".")[0] if isinstance(eid, str) else str(eid).partition(".")[0]
    ec = getattr(ent, "entity_category", None)
    row: dict[str, Any] = {
        "entity_id": eid,
        "name": getattr(ent, "name", None) or getattr(ent, "original_name", None) or fname or eid,
        "domain": dom,
        "platform": str(getattr(ent, "platform", None) or ""),
        "state": state_val,
        "unit": unit,
        "device_class": str(dc or ""),
        "entity_category": str(ec or "") or None,
        "translation_key": str(getattr(ent, "translation_key", None) or ""),
        "supported_features": int(sf or 0),
    }
    if opts:
        row["options"] = list(opts)
    return row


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
        out.append(_entity_entry_to_summary(hass, ent))
    return out


def _is_z2m_device(dev: Any, mqtt_topic: str) -> bool:
    topic = mqtt_topic.strip().lower()
    for ns, ident in _iter_pairs(getattr(dev, "identifiers", ())):
        if str(ns) == "mqtt":
            low = str(ident).lower()
            if "zigbee2mqtt" in low or (topic and low.startswith((f"{topic}_", f"{topic}/"))):
                return True
    for field in (
        getattr(dev, "manufacturer", ""),
        getattr(dev, "model", ""),
        getattr(dev, "configuration_url", ""),
    ):
        if "zigbee2mqtt" in str(field or "").lower():
            return True
    return False


def _dev_mac(dev: Any) -> str:
    esphome_macs = sorted(
        str(ident).split(":", 1)[1].strip().upper()
        for ns, ident in _iter_pairs(getattr(dev, "identifiers", ()))
        if ns == "unihome" and str(ident).startswith("esphome:")
    )
    if esphome_macs:
        return esphome_macs[0]
    conn_macs = sorted(
        str(c_val).strip().upper()
        for c_kind, c_val in _iter_pairs(getattr(dev, "connections", ()))
        if c_kind == "mac" and c_val
    )
    return conn_macs[0] if conn_macs else ""


def _dev_record(
    dev: Any,
    *,
    brand: str,
    domain: str,
    dev_mac: str,
    ents: list[dict[str, Any]],
    sorted_ents: list[dict[str, Any]] | None = None,
    hero: Any = _MISSING,
) -> dict[str, Any]:
    ordered = sort_ecosystem_entities(ents) if sorted_ents is None else sorted_ents
    rec: dict[str, Any] = {
        "id": dev.id,
        "name": dev.name_by_user or dev.name or dev.model or dev.id,
        "mac": dev_mac,
        "brand": brand,
        "domain": domain,
        "manufacturer": dev.manufacturer or "",
        "model": dev.model or "",
        "sw_version": dev.sw_version or "",
        "entities": ordered[:24],
        "entity_count": len(ordered),
    }
    resolved_hero = build_appliance_hero(ordered) if hero is _MISSING else hero
    if resolved_hero is not None:
        rec["hero"] = dict(resolved_hero)
    return rec


def _deviceless_cam_record(eid: str, row: dict[str, Any], dom: str, brand: str) -> dict[str, Any]:
    return {
        "id": eid,
        "device_id": "",
        "entity_id": eid,
        "name": row["name"],
        "mac": "",
        "brand": brand,
        "domain": dom,
        "manufacturer": "",
        "model": "",
        "sw_version": "",
        "state": row["state"],
        "supported_features": row["supported_features"],
        "streams": [row],
        "entities": [row],
        "entity_count": 1,
        "subdevices": [],
    }


def _collect_ha_ecosystem_data(
    hass: Any,
    eco_cfg: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    include_entities: bool = True,
) -> dict[str, Any]:
    """Single O(N) pass over HA config entries + device registry without network I/O."""
    groups: dict[str, list[dict[str, Any]]] = {"esphome": [], "ble": [], "appliances": [], "cameras": []}
    ha_entries: dict[str, list[dict[str, Any]]] = {p: [] for p in PROTOCOL_IDS}
    proto_devices: dict[str, list[dict[str, Any]]] = {p: [] for p in PROTOCOL_IDS}
    hints: dict[str, dict[str, Any]] = {p: {} for p in PROTOCOL_IDS}
    cfg = eco_cfg or {}

    if hass is None or not hasattr(hass, "data"):
        return {"groups": groups, "ha_entries": ha_entries, "proto_devices": proto_devices, "hints": hints}

    def _proto_enabled(pid: str) -> bool:
        return is_protocol_enabled(pid, cfg.get(pid))

    entry_domain: dict[str, str] = {}
    for entry in hass.config_entries.async_entries():
        if getattr(entry, "source", None) == "ignore" or getattr(entry, "disabled_by", None) is not None:
            continue
        raw_dom = getattr(entry, "domain", "") or ""
        dom = raw_dom if isinstance(raw_dom, str) else str(raw_dom)
        raw_eid = getattr(entry, "entry_id", "") or ""
        eid = raw_eid if isinstance(raw_eid, str) else str(raw_eid)
        if eid:
            entry_domain[eid] = dom
        pid = PROTOCOL_ENTRY_DOMAINS.get(dom)
        if not pid:
            continue
        raw_title = getattr(entry, "title", "") or _DOMAIN_LABELS.get(dom, dom)
        title = raw_title if isinstance(raw_title, str) else str(raw_title)
        if pid == "homekit" and dom == "homekit" and not bool((cfg.get("homekit") or {}).get("include_bridges", True)):
            continue
        entry_row: dict[str, Any] = {
            "entry_id": eid,
            "domain": dom,
            "title": title,
            "label": _DOMAIN_LABELS.get(dom, dom),
        }
        if pid == "homekit":
            entry_row["direction"] = homekit_direction(dom)
        ha_entries[pid].append(entry_row)
        edata = getattr(entry, "data", None)
        if isinstance(edata, Mapping):
            if pid == "thread" and dom == "otbr" and edata.get("url") and not hints["thread"].get("otbr_url"):
                hints["thread"]["otbr_url"] = str(edata["url"]).rstrip("/")
            elif pid == "matter" and edata.get("url") and not hints["matter"].get("server_url"):
                hints["matter"]["server_url"] = str(edata["url"]).rstrip("/")
            elif pid == "lan_iot" and dom == "mqtt" and edata.get("broker") and not hints["lan_iot"].get("mqtt_host"):
                hints["lan_iot"]["mqtt_host"] = str(edata["broker"]).strip()
                if edata.get("port"):
                    with contextlib.suppress(TypeError, ValueError):
                        hints["lan_iot"]["mqtt_port"] = int(edata["port"])

    er_cams_by_dev: dict[str, list[Any]] = {}
    er_ents_by_dev: dict[str, list[Any]] = {}
    has_er_index = False
    deviceless_cams: list[Any] = []
    disabled_cam_eids: set[str] = set()
    if include_entities:
        try:
            from homeassistant.helpers import entity_registry as er

            reg = er.async_get(hass)
            for ent in iter_entity_entries(reg):
                has_er_index = True
                if getattr(ent, "disabled_by", None) is not None:
                    dom = getattr(ent, "domain", None)
                    if dom == "camera":
                        eid = getattr(ent, "entity_id", None)
                        if eid:
                            disabled_cam_eids.add(eid if isinstance(eid, str) else str(eid))
                    elif not dom:
                        eid = getattr(ent, "entity_id", None)
                        if isinstance(eid, str) and eid.startswith("camera."):
                            disabled_cam_eids.add(eid)
                    continue
                dev_id = getattr(ent, "device_id", None)
                dom = getattr(ent, "domain", None)
                if not dom:
                    eid = getattr(ent, "entity_id", None) or ""
                    dom = eid.partition(".")[0] if isinstance(eid, str) and "." in eid else ""
                if dev_id:
                    dev_key = dev_id if isinstance(dev_id, str) else str(dev_id)
                    er_ents_by_dev.setdefault(dev_key, []).append(ent)
                if dom != "camera":
                    continue
                eid = getattr(ent, "entity_id", None)
                if not eid:
                    continue
                if dev_id:
                    er_cams_by_dev.setdefault(dev_key, []).append(ent)
                else:
                    deviceless_cams.append(ent)
        except Exception:
            pass
        for cam_list in er_cams_by_dev.values():
            cam_list.sort(key=lambda e: str(getattr(e, "entity_id", "") or ""))

    dev_reg = None
    try:
        from homeassistant.helpers import device_registry as dr

        dev_reg = dr.async_get(hass)
    except Exception:
        dev_reg = None

    z2m_topic = str((cfg.get("zigbee") or {}).get("mqtt_topic") or "zigbee2mqtt")
    hk_include_bridges = bool((cfg.get("homekit") or {}).get("include_bridges", True))

    need_children = include_entities and bool(er_cams_by_dev or not has_er_index)
    children_by_parent: dict[str, list[Any]] = {}
    matched_devs: list[tuple[Any, list[str], str, str, str, str, str, str, bool, str]] = []

    if dev_reg is not None:
        for dev in iter_device_entries(dev_reg):
            if getattr(dev, "disabled_by", None) is not None:
                continue
            if need_children:
                parent_id = getattr(dev, "via_device_id", None)
                if parent_id:
                    children_by_parent.setdefault(
                        parent_id if isinstance(parent_id, str) else str(parent_id), []
                    ).append(dev)

            domains: list[str] = []
            for eid in sorted(device_config_entry_ids(dev)):
                d_dom = entry_domain.get(eid)
                if d_dom:
                    domains.append(d_dom)

            # 1) ECOSYSTEM_DOMAINS classification
            matched_cat = ""
            matched_dom = ""
            matched_label = ""
            uh_esp_mac = ""
            if include_entities:
                is_uh_esp = False
                idents = getattr(dev, "identifiers", None)
                if idents:
                    for item in idents:
                        if isinstance(item, (tuple, list)) and len(item) >= 2 and item[0] == "unihome":
                            val = item[1]
                            val_s = val if isinstance(val, str) else str(val)
                            if val_s.startswith("esphome:"):
                                is_uh_esp = True
                                uh_esp_mac = val_s.split(":", 1)[1].strip().upper()
                                break
                if is_uh_esp:
                    matched_cat, matched_label, matched_dom = "esphome", "ESPHome", "esphome"
                else:
                    for dom in domains:
                        if dom in ECOSYSTEM_DOMAINS:
                            matched_cat, matched_label = ECOSYSTEM_DOMAINS[dom]
                            matched_dom = dom
                            break

            # 2) Unified Protocol Hub classification (only if protocol is enabled)
            proto_pid = ""
            proto_dom = ""
            proto_label = ""
            for dom in domains:
                cand = PROTOCOL_ENTRY_DOMAINS.get(dom)
                if not cand:
                    continue
                if dom == "mqtt" and _is_z2m_device(dev, z2m_topic):
                    cand = "zigbee"
                    label = "Zigbee2MQTT"
                elif cand == "homekit" and dom == "homekit" and not hk_include_bridges:
                    continue
                else:
                    label = _DOMAIN_LABELS.get(dom, dom)
                if _proto_enabled(cand):
                    proto_pid, proto_dom, proto_label = cand, dom, label
                    break

            has_er_cam = include_entities and (dev.id in er_cams_by_dev)
            if matched_cat or proto_pid or has_er_cam:
                if not include_entities and proto_pid:
                    proto_rec: dict[str, Any] = {
                        "id": dev.id,
                        "name": dev.name_by_user or dev.name or dev.model or dev.id,
                        "brand": proto_label,
                        "domain": proto_dom,
                    }
                    if proto_pid == "homekit":
                        proto_rec["direction"] = homekit_direction(proto_dom)
                    proto_devices[proto_pid].append(proto_rec)
                    continue
                matched_devs.append((
                    dev, domains, matched_cat, matched_dom, matched_label,
                    proto_pid, proto_dom, proto_label, has_er_cam, uh_esp_mac,
                ))

    if not include_entities:
        for rows in proto_devices.values():
            rows.sort(key=lambda r: (str(r.get("name") or "").lower(), str(r.get("id") or "")))
        for rows in ha_entries.values():
            rows.sort(
                key=lambda r: (
                    str(r.get("title") or "").lower(),
                    str(r.get("domain") or ""),
                    str(r.get("entry_id") or ""),
                )
            )
        return {"groups": groups, "ha_entries": ha_entries, "proto_devices": proto_devices, "hints": hints}

    ents_by_dev: dict[str, list[dict[str, Any]]] = {}
    seen_cam_eids: set[str] = set(disabled_cam_eids)

    states_mgr = getattr(hass, "states", None)
    async_all = getattr(states_mgr, "async_all", None) if states_mgr is not None else None
    states_by_eid: dict[str, Any] | None = None
    cam_state_objs: list[Any] = []
    if callable(async_all):
        if not callable(getattr(states_mgr, "get", None)):
            states_by_eid = {}
            try:
                all_states = async_all()
            except Exception:
                all_states = ()
            for state_obj in all_states or ():
                s_eid = str(getattr(state_obj, "entity_id", "") or "")
                if not s_eid:
                    continue
                states_by_eid[s_eid] = state_obj
                if s_eid.startswith("camera."):
                    cam_state_objs.append(state_obj)
        else:
            try:
                cam_state_objs = list(async_all("camera") or ())
            except TypeError:
                try:
                    cam_state_objs = [
                        s
                        for s in (async_all() or ())
                        if str(getattr(s, "entity_id", "") or "").startswith("camera.")
                    ]
                except Exception:
                    cam_state_objs = []
            except Exception:
                cam_state_objs = []

    def _get_dev_ents(dev_id: str) -> list[dict[str, Any]]:
        cached = ents_by_dev.get(dev_id)
        if cached is not None:
            return cached
        if has_er_index:
            out_ents = [
                _entity_entry_to_summary(hass, ent, states_by_eid=states_by_eid)
                for ent in er_ents_by_dev.get(dev_id, ())
            ]
        else:
            out_ents = _entity_summary(hass, dev_id)
            if not out_ents and dev_id in er_cams_by_dev:
                out_ents = [
                    _entity_entry_to_summary(hass, ent, states_by_eid=states_by_eid)
                    for ent in er_cams_by_dev[dev_id]
                ]
        ents_by_dev[dev_id] = out_ents
        return out_ents

    for (
        dev, domains, matched_cat, matched_dom, matched_label,
        proto_pid, proto_dom, proto_label, has_er_cam, uh_esp_mac,
    ) in matched_devs:
        # Fetch entity summary, sort, and extract hero AT MOST ONCE per matched device.
        ents = _get_dev_ents(dev.id)
        sorted_ents = sort_ecosystem_entities(ents)
        hero = build_appliance_hero(sorted_ents)
        dev_mac = uh_esp_mac or _dev_mac(dev)

        cam_ents = [e for e in ents if e.get("domain") == "camera"] if (has_er_cam or not has_er_index) else []
        if cam_ents:
            first_er_cam = er_cams_by_dev.get(dev.id, [None])[0]
            cam_dom = (
                str(getattr(first_er_cam, "platform", "") or "")
                or matched_dom
                or (domains[0] if domains else "")
                or "camera"
            )
            cam_brand = (
                _CAMERA_BRANDS.get(cam_dom)
                or _DOMAIN_LABELS.get(cam_dom)
                or (dev.manufacturer or cam_dom.replace("_", " ").title())
            )
            subdevices: list[dict[str, Any]] = []
            for child in sorted(
                children_by_parent.get(dev.id, ()),
                key=lambda c: (
                    str(
                        getattr(c, "name_by_user", None)
                        or getattr(c, "name", None)
                        or getattr(c, "model", None)
                        or c.id
                    ).lower(),
                    str(c.id),
                ),
            ):
                c_ents = sort_ecosystem_entities(_get_dev_ents(child.id))
                subdevices.append({
                    "id": child.id,
                    "name": getattr(child, "name_by_user", None) or getattr(child, "name", None) or getattr(child, "model", None) or child.id,
                    "manufacturer": getattr(child, "manufacturer", None) or "",
                    "model": getattr(child, "model", None) or "",
                    "entity_count": len(c_ents),
                    "entities": c_ents[:8],
                })
            cam_rec = _dev_record(
                dev,
                brand=cam_brand,
                domain=cam_dom,
                dev_mac=dev_mac,
                ents=ents,
                sorted_ents=sorted_ents,
                hero=hero,
            )
            primary = cam_ents[0]
            cam_rec.update({
                "device_id": dev.id,
                "entity_id": primary["entity_id"],
                "state": primary.get("state", "unavailable"),
                "supported_features": int(primary.get("supported_features", 0) or 0),
                "streams": list(cam_ents),
                "subdevices": subdevices,
            })
            groups["cameras"].append(cam_rec)
            seen_cam_eids.update(e["entity_id"] for e in cam_ents)

        if matched_cat and matched_cat != "cameras":
            groups[matched_cat].append(
                _dev_record(
                    dev,
                    brand=matched_label,
                    domain=matched_dom,
                    dev_mac=dev_mac,
                    ents=ents,
                    sorted_ents=sorted_ents,
                    hero=hero,
                )
            )

        if proto_pid:
            if proto_pid == "ble" and matched_cat == "ble" and groups["ble"]:
                # Reuse the already-constructed record for BLE without duplicating dict work.
                proto_devices["ble"].append(groups["ble"][-1])
            else:
                proto_rec = _dev_record(
                    dev,
                    brand=proto_label,
                    domain=proto_dom,
                    dev_mac=dev_mac,
                    ents=ents,
                    sorted_ents=sorted_ents,
                    hero=hero,
                )
                if proto_pid == "homekit":
                    proto_rec["direction"] = homekit_direction(proto_dom)
                proto_devices[proto_pid].append(proto_rec)

    # Device-less camera.* entities from entity registry
    for ent in deviceless_cams:
        eid = str(ent.entity_id)
        if eid in seen_cam_eids:
            continue
        seen_cam_eids.add(eid)
        row = _entity_entry_to_summary(hass, ent, states_by_eid=states_by_eid)
        dom = str(getattr(ent, "platform", "") or entry_domain.get(str(getattr(ent, "config_entry_id", "") or ""), "") or "camera")
        brand = _CAMERA_BRANDS.get(dom) or _DOMAIN_LABELS.get(dom) or dom.replace("_", " ").title()
        groups["cameras"].append(_deviceless_cam_record(eid, row, dom, brand))

    # Fallback: camera.* entities present in hass.states but missing from entity_registry
    for state_obj in cam_state_objs:
        eid = str(getattr(state_obj, "entity_id", "") or "")
        if not eid.startswith("camera.") or eid in seen_cam_eids:
            continue
        seen_cam_eids.add(eid)
        attrs = getattr(state_obj, "attributes", None) or {}
        sf = int(attrs.get("supported_features") or 0)
        nm = str(attrs.get("friendly_name") or getattr(state_obj, "name", None) or eid)
        st = str(getattr(state_obj, "state", None) or "unavailable")
        row = {
            "entity_id": eid,
            "name": nm,
            "domain": "camera",
            "state": st,
            "unit": "",
            "supported_features": sf,
        }
        groups["cameras"].append(_deviceless_cam_record(eid, row, "camera", "Camera"))

    for rows in groups.values():
        rows.sort(key=lambda r: (str(r.get("name") or "").lower(), str(r.get("id") or "")))
    for rows in proto_devices.values():
        rows.sort(key=lambda r: (str(r.get("name") or "").lower(), str(r.get("id") or "")))
    for rows in ha_entries.values():
        rows.sort(
            key=lambda r: (
                str(r.get("title") or "").lower(),
                str(r.get("domain") or ""),
                str(r.get("entry_id") or ""),
            )
        )

    return {"groups": groups, "ha_entries": ha_entries, "proto_devices": proto_devices, "hints": hints}
