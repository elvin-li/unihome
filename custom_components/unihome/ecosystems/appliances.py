"""Smart appliance localization, entity priority sorting, and unified HA bridging."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .._util import (
    device_config_entry_ids,
    iter_device_entries,
    norm_mac_colon,
)
from .config import _DOMAIN_LABELS

BRIDGE_HA_DOMAINS: tuple[str, ...] = (
    "home_connect",
    "homeconnect_ws",
    "homeconnect_local",
    "smartthings",
    "smartthinq_sensors",
    "lg_thinq",
    "miele",
    "haier",
    "midea_ac_lan",
    "midea_ac",
    "gree",
    "daikin",
    "roborock",
    "dreame_vacuum",
    "ecovacs",
    "webostv",
    "samsungtv",
    "braviatv",
    "apple_tv",
    "sonos",
)

APPLIANCE_STATE_ZH: dict[str, str] = {
    "inactive": "关机/待命",
    "ready": "待机就绪",
    "delayed_start": "预约延时中",
    "delayedstart": "预约延时中",
    "run": "运行中",
    "running": "运行中",
    "pause": "已暂停",
    "paused": "已暂停",
    "action_required": "需人工干预",
    "actionrequired": "需人工干预",
    "finished": "已完成",
    "aborting": "正在终止",
    "error": "故障报警",
    "open": "开启",
    "closed": "关闭",
    "on": "开启",
    "off": "关闭",
    "idle": "空闲",
    "standby": "待机",
    "washing": "洗涤中",
    "rinsing": "漂洗中",
    "drying": "烘干中",
    "spinning": "脱水中",
    "cooling": "制冷中",
    "heating": "加热中",
    "preheating": "预热中",
    "cleaning": "清洁中",
    "returning": "返回充电座",
    "docked": "回充待命",
    "charging": "充电中",
    "playing": "播放中",
}

APPLIANCE_PROGRAM_ZH: dict[str, str] = {
    "eco50": "节能洗 50°",
    "auto1": "智能洗 35-45°",
    "auto2": "智能洗 45-65°",
    "auto3": "智能洗 65-75°",
    "intensiv70": "超净强洗 70°",
    "intensive70": "超净强洗 70°",
    "kurz60": "超快洗 60°",
    "quick65": "快洗 65°",
    "quick45": "快洗 45°",
    "expresssparkle65": "晶亮快洗 65°",
    "glas40": "晶柔洗 40°",
    "glass40": "晶柔洗 40°",
    "machine_care": "自清洁 70°",
    "machinecare": "自清洁",
    "pre_rinse": "预冲洗",
    "prerinse": "预冲洗",
    "night_wash": "静音夜洗",
    "nightwash": "静音夜洗",
    "cotton": "棉麻洗",
    "synthetics": "化纤洗",
    "mix": "混合洗",
    "delicates_silk": "轻柔洗",
    "wool": "羊毛洗",
    "super15": "超快 15 分钟",
    "super30": "超快 30 分钟",
    "rinse": "单漂洗",
    "spin": "单脱水",
    "drain": "排水",
    "hot_air": "热风烘干",
    "dry": "烘干",
}

_BRAND_LABELS: dict[str, str] = {
    **_DOMAIN_LABELS,
    "home_connect": "Bosch / Home Connect",
    "homeconnect_ws": "Bosch / Home Connect",
    "homeconnect_local": "Bosch / Home Connect",
    "smartthings": "Samsung SmartThings",
    "smartthinq_sensors": "LG ThinQ",
    "lg_thinq": "LG ThinQ",
    "miele": "Miele",
    "haier": "Haier",
    "midea_ac_lan": "Midea",
    "midea_ac": "Midea",
    "gree": "Gree",
    "daikin": "Daikin",
    "roborock": "Roborock",
    "dreame_vacuum": "Dreame",
    "ecovacs": "Ecovacs",
    "webostv": "LG webOS TV",
    "samsungtv": "Samsung TV",
    "braviatv": "Sony Bravia",
    "apple_tv": "Apple TV",
    "sonos": "Sonos",
}

_PRIMARY_DOMAINS = frozenset({"climate", "water_heater", "vacuum", "humidifier", "media_player", "fan"})
_CONTROL_DOMAINS = frozenset({"switch", "light", "lock", "cover", "valve"})
_INTERACTIVE_DOMAINS = frozenset({"button", "select", "number"})

_OP_STATE_RE = re.compile(r"(operation_state|op_state|machine_state|job_state|run_state|status|运行状态)", re.I)
_PROGRAM_RE = re.compile(r"(active_program|selected_program|program\b|course|模式|程序)", re.I)
_PROGRESS_RE = re.compile(r"(program_progress|progress|remaining.*time|finish_time|completion_time|进度|剩余时间|完成时间)", re.I)
_POWER_CTL_RE = re.compile(r"(\bpower\b|\bstart\b|\bpause\b|\bresume\b|\bstop\b|电源|开关|启动|暂停|停止)", re.I)
_ALERT_RE = re.compile(r"(\bdoor\b|child_lock|childlock|\bsalt\b|rinse_aid|fault|problem|error|alarm|leak|moisture|门|童锁|软水盐|光亮剂|故障)", re.I)
_TELEM_RE = re.compile(r"(temperature|humidity|watt|power|energy|battery|water|温度|湿度|功率|电量|水位)", re.I)
_DIAG_RE = re.compile(r"(remote_control|remote_start|local_control|connectivity|\brssi\b|\bip\b|遥控|远程启动|连通性)", re.I)


def localize_appliance_value(raw: Any, *, is_zh: bool = True) -> str:
    """Return a friendly localized state/program label when known."""
    text = str(raw or "").strip()
    if not text:
        return ""
    leaf = text.rsplit(".", 1)[-1] if ("." in text and re.match(r"^[a-zA-Z_][a-zA-Z0-9_.]*$", text)) else text
    norm = leaf.lower().replace("-", "_").replace(" ", "_")
    compact = norm.replace("_", "")
    if is_zh:
        for cand in (norm, compact):
            if cand in APPLIANCE_STATE_ZH:
                return APPLIANCE_STATE_ZH[cand]
            if cand in APPLIANCE_PROGRAM_ZH:
                return APPLIANCE_PROGRAM_ZH[cand]
    return leaf if "." in text else text


def entity_priority_key(ent: Mapping[str, Any]) -> tuple[int, int, str]:
    """Compute a deterministic priority tuple so key appliance states sort first."""
    dom = str(ent.get("domain") or ent.get("platform") or "").lower()
    eid = str(ent.get("entity_id") or "").lower()
    name = str(ent.get("name") or "").lower()
    key = str(ent.get("key") or ent.get("translation_key") or "").lower()
    dc = str(ent.get("device_class") or "").lower()
    ec = str(ent.get("entity_category") or "").lower()
    state = str(ent.get("state") if ent.get("state") is not None else ent.get("cur_val") or "").strip().lower()
    txt = f"{eid} {key} {name}"

    is_missing_state = state in ("unavailable", "unknown", "")
    if is_missing_state and dom not in ("button", *_PRIMARY_DOMAINS, *_CONTROL_DOMAINS):
        return (9, 0, eid or name)

    if _OP_STATE_RE.search(txt) or (dom in _PRIMARY_DOMAINS and ec not in ("config", "diagnostic")):
        tier = 0
    elif dom != "button" and _PROGRAM_RE.search(txt):
        tier = 1
    elif dc == "timestamp" or (dom != "button" and _PROGRESS_RE.search(txt)):
        tier = 2
    elif _POWER_CTL_RE.search(txt) or dom in _CONTROL_DOMAINS:
        tier = 3
    elif _ALERT_RE.search(txt):
        tier = 4
    elif dc in ("temperature", "humidity", "power", "energy", "battery") or _TELEM_RE.search(txt):
        tier = 5
    elif dom in _INTERACTIVE_DOMAINS and not _DIAG_RE.search(txt):
        tier = 6
    elif ec == "diagnostic" or _DIAG_RE.search(txt):
        tier = 7
    else:
        tier = 8

    # Prefer active/selected over passive or unknown within tier
    sub = 0
    if "active_program" in txt:
        sub = 0
    elif "selected_program" in txt:
        sub = 1
    elif "progress" in txt or "进度" in txt:
        sub = 0
    elif dc == "timestamp" or "finish" in txt or "完成时间" in txt:
        sub = 1
    elif dom == "switch" and "power" in txt:
        sub = 0
    elif dom == "button" and "start" in txt:
        sub = 1
    elif dom == "button":
        sub = 2
    if ec in ("config", "diagnostic"):
        sub += 3
    return (tier, sub, eid or name)


def sort_ecosystem_entities(ents: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return entities copied and ordered by :func:`entity_priority_key`."""
    items = [dict(e) for e in ents if isinstance(e, Mapping)]
    items.sort(key=entity_priority_key)
    return items


def build_appliance_hero(ents: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Extract a concise hero summary dict (state/program/progress/finish/door/power)."""
    hero: dict[str, Any] = {}
    items = list(ents)
    for e in items:
        txt = f"{e.get('entity_id') or ''} {e.get('translation_key') or ''} {e.get('key') or ''} {e.get('name') or ''}".lower()
        dc = str(e.get("device_class") or "").lower()
        dom = str(e.get("domain") or e.get("platform") or "").lower()
        raw_val = e.get("state") if e.get("state") is not None else e.get("cur_val")
        s_raw = str(raw_val or "").strip()
        s_low = s_raw.lower()
        valid = s_low not in ("", "unknown", "unavailable", "none")

        if "state" not in hero and _OP_STATE_RE.search(txt) and valid:
            hero["state"] = localize_appliance_value(s_raw, is_zh=True)
            hero["state_raw"] = s_raw
        elif "program" not in hero and "active_program" in txt and valid:
            hero["program"] = localize_appliance_value(s_raw, is_zh=True)
            hero["program_raw"] = s_raw
        elif "program" not in hero and _PROGRAM_RE.search(txt) and valid:
            hero["program"] = localize_appliance_value(s_raw, is_zh=True)
            hero["program_raw"] = s_raw
        elif "progress" not in hero and ("progress" in txt or "进度" in txt) and valid:
            try:
                pct = float(s_raw)
                if 0.0 <= pct <= 100.0:
                    hero["progress"] = round(pct, 1) if pct % 1 else int(pct)
            except (TypeError, ValueError):
                pass
        elif "finish_time" not in hero and (dc == "timestamp" or "finish_time" in txt or "completion_time" in txt or "完成时间" in txt) and valid:
            hero["finish_time"] = s_raw
        elif "door" not in hero and dom == "binary_sensor" and ("door" in txt or "门" in txt) and valid:
            hero["door"] = localize_appliance_value(s_raw, is_zh=True)
            hero["door_raw"] = s_raw
        elif "power" not in hero and dom == "switch" and ("power" in txt or "电源" in txt) and valid:
            hero["power"] = s_low == "on"

    if not any(k in hero for k in ("state", "program", "progress")):
        return None
    return hero


def _infer_bridged_category(name: str, model: str, ents: list[Mapping[str, Any]]) -> str:
    txt = f"{name} {model}".lower()
    if any(k in txt for k in ("dishwash", "洗碗", "sjs", "sms", "smv", "sn6", "sgv")):
        return "dishwasher"
    if any(k in txt for k in ("washer", "washing", "洗衣", "烘干", "dryer")):
        return "washer"
    if any(k in txt for k in ("oven", "cook", "hood", "hob", "蒸", "烤", "烟机", "灶")):
        return "oven"
    if any(k in txt for k in ("fridge", "freezer", "冰箱", "冷柜")):
        return "fridge"
    for e in ents:
        dom = str(e.get("domain") or e.get("platform") or "").lower()
        if dom in ("climate", "water_heater", "vacuum", "media_player", "humidifier", "fan", "light", "switch"):
            return dom
    return "appliance"


def collect_bridged_ha_devices(
    hass: Any,
    existing_rows: Iterable[Mapping[str, Any]],
    *,
    excluded: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Collect active external HA appliance/media/vacuum devices for the main 设备 tab.

    Returns ``[]`` immediately with zero registry lookups if none of
    :data:`BRIDGE_HA_DOMAINS` has an enabled config entry.
    """
    if hass is None or not hasattr(hass, "config_entries"):
        return []
    entries_fn = getattr(hass.config_entries, "async_entries", None)
    if not callable(entries_fn):
        return []

    active_entries: dict[str, tuple[str, Any]] = {}
    for dom in BRIDGE_HA_DOMAINS:
        try:
            entries = entries_fn(dom) or ()
        except Exception:
            continue
        for entry in entries:
            if getattr(entry, "disabled_by", None) is not None:
                continue
            if getattr(entry, "source", None) == "ignore":
                continue
            eid = str(getattr(entry, "entry_id", "") or "")
            if eid:
                active_entries[eid] = (dom, entry)

    if not active_entries:
        return []

    try:
        from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
        area_reg = ar.async_get(hass)
    except Exception:
        return []

    # Build deduplication index from native UniHome rows
    existing_macs: set[str] = set()
    existing_ips: set[str] = set()
    existing_dids: set[str] = set()
    existing_models: set[tuple[str, str]] = set()
    for r in existing_rows:
        if r.get("removed"):
            continue
        did_s = str(r.get("did") or "").strip().lower()
        if did_s:
            existing_dids.add(did_s)
            if ":" in did_s:
                existing_dids.add(did_s.split(":", 1)[1])
        mac_s = norm_mac_colon(str(r.get("mac") or ""))
        if mac_s:
            existing_macs.add(mac_s)
        ip_s = str(r.get("ip") or "").strip()
        if ip_s:
            existing_ips.add(ip_s)
        m_s = str(r.get("model") or "").strip().lower()
        n_s = str(r.get("name") or "").strip().lower()
        if m_s and n_s:
            existing_models.add((m_s, n_s))

    # Index enabled entity registry entries by device_id in a single O(E) pass
    ents_by_dev: dict[str, list[Any]] = {}
    raw_ents = getattr(getattr(ent_reg, "entities", None), "values", None)
    all_ents = raw_ents() if callable(raw_ents) else ()
    for ent in all_ents:
        if getattr(ent, "disabled_by", None) is not None:
            continue
        did_ref = getattr(ent, "device_id", None)
        if did_ref:
            ents_by_dev.setdefault(str(did_ref), []).append(ent)

    areas = getattr(area_reg, "areas", None)
    states = getattr(hass, "states", None)
    excluded_set = set(excluded)
    bridged: list[dict[str, Any]] = []

    for dev in iter_device_entries(dev_reg):
        if getattr(dev, "disabled_by", None) is not None:
            continue
        dev_eids = device_config_entry_ids(dev) & active_entries.keys()
        if not dev_eids:
            continue
        first_eid = min(
            dev_eids,
            key=lambda eid: (BRIDGE_HA_DOMAINS.index(active_entries[eid][0]), eid),
        )
        dom, _entry = active_entries[first_eid]

        dev_mac = norm_mac_colon(
            next((str(v) for k, v in (getattr(dev, "connections", ()) or ()) if k == "mac" and v), "")
        )
        if dev_mac and dev_mac in existing_macs:
            continue

        ident_hit = False
        for _ns, ident in getattr(dev, "identifiers", ()) or ():
            id_low = str(ident or "").strip().lower()
            if id_low and (id_low in existing_dids or f"{dom}:{id_low}" in existing_dids):
                ident_hit = True
                break
        if ident_hit:
            continue

        dev_name = str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or getattr(dev, "model", None) or dev.id)
        dev_model = str(getattr(dev, "model", None) or "").strip()
        if dev_model and (dev_model.lower(), dev_name.lower()) in existing_models:
            continue

        raw_dev_ents = ents_by_dev.get(str(dev.id), [])
        ent_rows_raw: list[dict[str, Any]] = []
        any_avail = False
        for ent in raw_dev_ents:
            eid = str(ent.entity_id)
            st = states.get(eid) if states is not None else None
            attrs = getattr(st, "attributes", None) or {}
            st_val = getattr(st, "state", "unavailable") if st is not None else "unavailable"
            if str(st_val).lower() not in ("", "unavailable"):
                any_avail = True
            e_dom = str(getattr(ent, "domain", None) or eid.partition(".")[0])
            e_key = eid.split(".", 1)[-1]
            e_name = str(getattr(ent, "name", None) or getattr(ent, "original_name", None) or attrs.get("friendly_name") or eid)
            e_row: dict[str, Any] = {
                "entity_id": eid,
                "platform": e_dom,
                "domain": e_dom,
                "name": e_name,
                "key": e_key,
                "translation_key": str(getattr(ent, "translation_key", None) or ""),
                "device_class": str(attrs.get("device_class") or getattr(ent, "device_class", None) or getattr(ent, "original_device_class", None) or ""),
                "entity_category": str(getattr(ent, "entity_category", None) or "") or None,
                "unit": str(attrs.get("unit_of_measurement") or ""),
                "cur_val": st_val,
                "state": st_val,
                "disabled": False,
                "supported_features": int(attrs.get("supported_features") or getattr(ent, "supported_features", 0) or 0),
            }
            if isinstance(attrs.get("options"), list) and attrs["options"]:
                e_row["options"] = list(attrs["options"])
                e_row["choices"] = [{"v": opt, "l": str(opt)} for opt in attrs["options"]]
            if e_dom == "number":
                mn, mx, step = attrs.get("min"), attrs.get("max"), attrs.get("step", 1)
                if mn is not None and mx is not None:
                    e_row["vrange"] = [mn, mx, step]
            ent_rows_raw.append(e_row)

        sorted_ents = sort_ecosystem_entities(ent_rows_raw)
        dev_cat = _infer_bridged_category(dev_name, dev_model, sorted_ents)
        if sorted_ents:
            sorted_ents[0]["primary"] = True
            if dev_cat == "fridge" and not sorted_ents[0].get("device_class"):
                sorted_ents[0]["device_class"] = "fridge"
        grp_counts = {"control": 0, "sensor": 0, "config": 0, "diagnostic": 0}
        for er_row in sorted_ents:
            ec = er_row.get("entity_category")
            if ec in ("config", "diagnostic"):
                grp_counts[ec] += 1
            elif er_row.get("platform") in ("sensor", "binary_sensor"):
                grp_counts["sensor"] += 1
            else:
                grp_counts["control"] += 1

        area_id = getattr(dev, "area_id", None)
        area_obj = areas.get(area_id) if (area_id and isinstance(areas, Mapping)) else None
        room = str(getattr(area_obj, "name", "") or "") if area_obj is not None else ""
        did = f"ha_{dom}:{dev.id}"
        brand_lbl = _BRAND_LABELS.get(dom) or str(getattr(dev, "manufacturer", None) or dom.replace("_", " ").title())
        hero = build_appliance_hero(sorted_ents)

        row: dict[str, Any] = {
            "did": did,
            "name": dev_name,
            "model": dev_model or brand_lbl,
            "model_name": brand_lbl,
            "room": room,
            "protocol": dom,
            "parent_did": "",
            "category": _infer_bridged_category(dev_name, dev_model, sorted_ents),
            "online": any_avail or bool(sorted_ents),
            "local": dom in ("homeconnect_ws", "homeconnect_local", "haier", "midea_ac_lan", "gree", "daikin", "roborock", "webostv", "apple_tv", "sonos"),
            "path": dom,
            "paths": [{"name": dom, "kind": dom, "available": True, "p50_ms": 0.0, "history": []}],
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "fallbacks": [],
            "entity_groups": grp_counts,
            "entities": sorted_ents[:32],
            "entity_count": len(sorted_ents),
            "excluded": did in excluded_set,
            "bridged_ha": True,
            "ha_device_id": str(dev.id),
            "ha_domain": dom,
            "brand": brand_lbl,
        }
        if dev_mac:
            row["mac"] = dev_mac
        if getattr(dev, "sw_version", None):
            row["fw_version"] = str(dev.sw_version)
        if hero:
            row["hero"] = hero
        bridged.append(row)

    bridged.sort(key=lambda r: (str(r.get("name") or "").lower(), str(r.get("did") or "")))
    return bridged
