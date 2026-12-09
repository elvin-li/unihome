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
    "auto_half_load": "智能半载",
    "intensiv70": "超净强洗 70°",
    "intensive70": "超净强洗 70°",
    "intensiv45": "强洗 45°",
    "intensive45": "强洗 45°",
    "intensiv_power": "强力洗",
    "kurz60": "超快洗 60°",
    "express60": "超快洗 60°",
    "quick65": "快洗 65°",
    "quick45": "快洗 45°",
    "expresssparkle65": "晶亮快洗 65°",
    "glas40": "晶柔洗 40°",
    "glass40": "晶柔洗 40°",
    "glass_care": "玻璃护理",
    "machine_care": "自清洁 70°",
    "machinecare": "自清洁",
    "pre_rinse": "预冲洗",
    "prerinse": "预冲洗",
    "night_wash": "静音夜洗",
    "nightwash": "静音夜洗",
    "magic_daily": "日常洗",
    "magicdaily": "日常洗",
    "steam_fresh": "蒸汽除菌洗",
    "steamfresh": "蒸汽除菌洗",
    "maximum_cleaning": "超净洗",
    "maximumcleaning": "超净洗",
    "quick_d": "智能快洗",
    "quickd": "智能快洗",
    "favorite_001": "收藏程序",
    "favorite001": "收藏程序",
    "001": "收藏程序",
    "mixed_load": "混合洗",
    "normal45": "常规洗 45°",
    "normal65": "常规洗 65°",
    "super60": "超级洗 60°",
    "learning_dishwasher": "智能学习洗",
    "cotton": "棉麻洗",
    "synthetics": "化纤洗",
    "mix": "混合洗",
    "delicates_silk": "轻柔洗",
    "delicate": "轻柔洗",
    "wool": "羊毛洗",
    "quick_wash": "快速洗",
    "bedding": "大件/床品",
    "hygiene": "除菌洗",
    "baby_care": "婴童洗",
    "sportswear": "运动服",
    "shirts": "衬衫",
    "towels": "毛巾",
    "duvet": "羽绒/被褥",
    "allergie_plus": "除敏洗",
    "eco_40_60": "节能 40-60°",
    "cupboard_dry": "即穿烘干",
    "cupboard_dry_plus": "超干即穿",
    "extra_dry": "超干",
    "iron_dry": "微潮熨烫",
    "super15": "超快 15 分钟",
    "super30": "超快 30 分钟",
    "rinse": "单漂洗",
    "spin": "单脱水",
    "drain": "排水",
    "hot_air": "热风烘干",
    "dry": "烘干",
    "espresso": "浓缩咖啡",
    "cappuccino": "卡布奇诺",
    "caffe_latte": "拿铁",
    "latte_macchiato": "拿铁玛奇朵",
    "americano": "美式咖啡",
    "ristretto": "精萃浓缩",
    "hot_water": "热水",
    "warm_milk": "温牛奶",
    "milk_froth": "奶泡",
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


_UNDERSCORE_PROG_RE = re.compile(
    r"^(?:dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|cooking_oven|"
    r"cooking_common|consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot|"
    r"b_?s_?h_common)_program_(?:(?:beverage|cleaning|basic)_)?",
    re.I,
)
_UNDERSCORE_ENUM_RE = re.compile(
    r"^(?:b_?s_?h_common|dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|"
    r"consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot)_enum_?type_"
    r"(?:operation_state|door_state|program_phase|drying_target|spin_speed|temperature|"
    r"ambient_light_color|bean_amount|cleaning_mode|fan_level|water_hardness|[a-z]+)_",
    re.I,
)


def _strip_enum_prefix(text: str) -> tuple[str, bool, bool]:
    """Return ``(leaf, had_dot, had_underscore_prefix)`` for dot or HA translation-key enums."""
    if "." in text and re.match(r"^[a-zA-Z_][a-zA-Z0-9_.]*$", text):
        parts = text.split(".")
        if len(parts) >= 2 and parts[-2].lower() == "favorite":
            return f"favorite_{parts[-1]}", True, False
        return parts[-1], True, False
    for rx in (_UNDERSCORE_PROG_RE, _UNDERSCORE_ENUM_RE):
        stripped = rx.sub("", text, count=1)
        if stripped != text and stripped:
            return stripped, False, True
    return text, False, False


def localize_appliance_value(raw: Any, *, is_zh: bool = True) -> str:
    """Return a friendly localized state/program label when known."""
    text = str(raw or "").strip()
    if not text:
        return ""
    leaf, had_dot, had_us = _strip_enum_prefix(text)
    norm = leaf.lower().replace("-", "_").replace(" ", "_")
    compact = norm.replace("_", "")
    if is_zh:
        for cand in (norm, compact):
            if cand in APPLIANCE_STATE_ZH:
                return APPLIANCE_STATE_ZH[cand]
            if cand in APPLIANCE_PROGRAM_ZH:
                return APPLIANCE_PROGRAM_ZH[cand]
    if had_us:
        return " ".join(w.capitalize() for w in leaf.replace("_", " ").split())
    return text.rsplit(".", 1)[-1] if had_dot else text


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


def _is_mac_or_ip(val: str) -> bool:
    s = val.strip()
    return bool(s) and (bool(norm_mac_colon(s)) or "." in s or ":" in s)


def _native_strong_ha_id(row: Mapping[str, Any]) -> str:
    ha_id = str(row.get("ha_id") or "").strip().lower()
    if ha_id:
        return ha_id
    did_s = str(row.get("did") or "").strip()
    if did_s.lower().startswith("homeconnect:") and ":" in did_s:
        suf = did_s.split(":", 1)[1].strip()
        if suf and not _is_mac_or_ip(suf):
            return suf.lower()
    return ""


def _native_mac(row: Mapping[str, Any]) -> str:
    mac_s = norm_mac_colon(str(row.get("mac") or ""))
    if mac_s:
        return mac_s
    did_s = str(row.get("did") or "").strip()
    if ":" in did_s:
        return norm_mac_colon(did_s.split(":", 1)[1].strip())
    return ""


def _ext_strong_ids(dev: Any) -> set[str]:
    out: set[str] = set()
    for item in getattr(dev, "identifiers", ()) or ():
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        ns = item[0]
        if not isinstance(ns, str) or not ns or ns == "unihome":
            continue
        ident = str(item[1] or "").strip().lower()
        if ident and not _is_mac_or_ip(ident):
            out.add(ident)
    return out


def _strong_ids_conflict(
    native_row: Mapping[str, Any],
    dev_mac: str,
    dev_strong_ids: set[str],
) -> bool:
    if dev_mac:
        nat_mac = _native_mac(native_row)
        if nat_mac and dev_mac != nat_mac:
            return True
    if dev_strong_ids:
        nat_ha = _native_strong_ha_id(native_row)
        if nat_ha:
            nat_comp = re.sub(r"[:\-]", "", nat_ha)
            if not any(
                ext_id == nat_ha or re.sub(r"[:\-]", "", ext_id) == nat_comp
                for ext_id in dev_strong_ids
            ):
                return True
    return False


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
    existing_dids: set[str] = set()
    native_by_mac: dict[str, dict[str, Any]] = {}
    native_by_did: dict[str, dict[str, Any]] = {}
    native_by_vib: dict[str, list[dict[str, Any]]] = {}
    native_by_model: dict[tuple[str, str], list[dict[str, Any]]] = {}
    native_vib_counts: dict[str, int] = {}
    native_model_counts: dict[tuple[str, str], int] = {}
    _generic_tokens = frozenset({"hc", "lan", "v1", "v2", "ac", "indoor", "plug", "light", "switch", "device"})
    for r in existing_rows:
        if r.get("removed"):
            continue
        r_dict = r if isinstance(r, dict) else None
        row_vibs: set[str] = set()
        did_s = str(r.get("did") or "").strip().lower()
        if did_s:
            existing_dids.add(did_s)
            if r_dict is not None:
                native_by_did.setdefault(did_s, r_dict)
            if ":" in did_s:
                suf = did_s.split(":", 1)[1].strip()
                if suf:
                    existing_dids.add(suf)
                    if r_dict is not None:
                        native_by_did.setdefault(suf, r_dict)
                    comp = re.sub(r"[:\-]", "", suf)
                    if comp:
                        existing_dids.add(comp)
                        if r_dict is not None:
                            native_by_did.setdefault(comp, r_dict)
                    mac_from_did = norm_mac_colon(suf)
                    if mac_from_did:
                        existing_macs.add(mac_from_did)
                        if r_dict is not None:
                            native_by_mac.setdefault(mac_from_did, r_dict)
        ha_id_s = str(r.get("ha_id") or "").strip().lower()
        if ha_id_s:
            existing_dids.add(ha_id_s)
            if r_dict is not None:
                native_by_did.setdefault(ha_id_s, r_dict)
            parts = ha_id_s.split("-")
            if len(parts) >= 3 and len(parts[1]) >= 4 and parts[1] not in _generic_tokens:
                row_vibs.add(parts[1])
        mac_s = norm_mac_colon(str(r.get("mac") or ""))
        if mac_s:
            existing_macs.add(mac_s)
            if r_dict is not None:
                native_by_mac.setdefault(mac_s, r_dict)
        m_s = str(r.get("model") or "").strip().lower()
        n_s = str(r.get("name") or "").strip().lower()
        vib_s = str(r.get("vib") or "").strip().lower()
        if vib_s and vib_s not in _generic_tokens:
            row_vibs.add(vib_s)
        if m_s:
            parts = m_s.split(".")
            if len(parts) >= 3 and len(parts[-1]) >= 4 and parts[-1] not in _generic_tokens:
                row_vibs.add(parts[-1])
        if n_s:
            m_vib = re.search(r"([a-z0-9]{5,})$", n_s)
            if m_vib and any(c.isdigit() for c in m_vib.group(1)):
                tok = m_vib.group(1)
                if tok not in _generic_tokens:
                    row_vibs.add(tok)
        for vtok in row_vibs:
            native_vib_counts[vtok] = native_vib_counts.get(vtok, 0) + 1
            if r_dict is not None:
                native_by_vib.setdefault(vtok, []).append(r_dict)
        if m_s and n_s:
            mkey = (m_s, n_s)
            native_model_counts[mkey] = native_model_counts.get(mkey, 0) + 1
            if r_dict is not None:
                native_by_model.setdefault(mkey, []).append(r_dict)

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

    def _dev_room(dev_obj: Any) -> str:
        aid = getattr(dev_obj, "area_id", None)
        if not aid:
            return ""
        area_obj = areas.get(aid) if isinstance(areas, Mapping) else None
        if area_obj is None:
            get_area = getattr(area_reg, "async_get_area", None)
            if callable(get_area):
                area_obj = get_area(aid)
        return str(getattr(area_obj, "name", "") or "") if area_obj is not None else ""

    cand_devs: list[tuple[Any, str, str, str, str, list[str]]] = []
    ext_vib_counts: dict[str, int] = {}
    ext_model_counts: dict[tuple[str, str], int] = {}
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
        dev_name = str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or getattr(dev, "model", None) or dev.id)
        dev_model = str(getattr(dev, "model", None) or "").strip()
        dev_model_low = dev_model.lower()
        id_vibs: list[str] = []
        dev_vibs: set[str] = set()
        if dev_model_low and dev_model_low not in _generic_tokens:
            dev_vibs.add(dev_model_low)
        for item in getattr(dev, "identifiers", ()) or ():
            if not isinstance(item, (tuple, list)) or len(item) < 2:
                continue
            id_low = str(item[1] or "").strip().lower()
            if "-" in id_low:
                parts = id_low.split("-")
                if len(parts) >= 3 and len(parts[1]) >= 4 and parts[1] not in _generic_tokens:
                    if parts[1] not in id_vibs:
                        id_vibs.append(parts[1])
                    dev_vibs.add(parts[1])
        for vtok in dev_vibs:
            ext_vib_counts[vtok] = ext_vib_counts.get(vtok, 0) + 1
        if dev_model_low:
            mkey = (dev_model_low, dev_name.lower())
            ext_model_counts[mkey] = ext_model_counts.get(mkey, 0) + 1
        cand_devs.append((dev, dom, dev_name, dev_model, dev_model_low, id_vibs))

    for dev, dom, dev_name, dev_model, dev_model_low, id_vibs in cand_devs:
        dev_mac = norm_mac_colon(
            next(
                (
                    str(c[1])
                    for c in (getattr(dev, "connections", ()) or ())
                    if isinstance(c, (tuple, list)) and len(c) >= 2 and c[0] == "mac" and c[1]
                ),
                "",
            )
        )
        matched_strong = False
        matched_native: dict[str, Any] | None = None
        if dev_mac and dev_mac in existing_macs:
            matched_strong = True
            matched_native = native_by_mac.get(dev_mac)
        else:
            for item in getattr(dev, "identifiers", ()) or ():
                if not isinstance(item, (tuple, list)) or len(item) < 2:
                    continue
                id_low = str(item[1] or "").strip().lower()
                if not id_low:
                    continue
                id_comp = re.sub(r"[:\-]", "", id_low)
                cand_mac = norm_mac_colon(id_low)
                if id_low in existing_dids:
                    matched_strong = True
                    matched_native = native_by_did.get(id_low)
                    break
                if f"{dom}:{id_low}" in existing_dids:
                    matched_strong = True
                    matched_native = native_by_did.get(f"{dom}:{id_low}")
                    break
                if id_comp in existing_dids:
                    matched_strong = True
                    matched_native = native_by_did.get(id_comp)
                    break
                if cand_mac and cand_mac in existing_macs:
                    matched_strong = True
                    matched_native = native_by_mac.get(cand_mac)
                    break

        if not matched_strong:
            dev_strong_ids = _ext_strong_ids(dev)
            mkey = (dev_model_low, dev_name.lower())
            if dev_model_low and native_model_counts.get(mkey, 0) == 1 and ext_model_counts.get(mkey, 0) == 1:
                cands = native_by_model.get(mkey) or ()
                if len(cands) == 1 and not _strong_ids_conflict(cands[0], dev_mac, dev_strong_ids):
                    matched_native = cands[0]
            if matched_native is None:
                vib_cands = [v for v in ([dev_model_low] + id_vibs) if v and v not in _generic_tokens]
                for vtok in dict.fromkeys(vib_cands):
                    if native_vib_counts.get(vtok, 0) == 1 and ext_vib_counts.get(vtok, 0) == 1:
                        cands = native_by_vib.get(vtok) or ()
                        if len(cands) == 1 and not _strong_ids_conflict(cands[0], dev_mac, dev_strong_ids):
                            matched_native = cands[0]
                            break

        if matched_strong or matched_native is not None:
            if matched_native is not None and not matched_native.get("room"):
                ha_room = _dev_room(dev)
                if ha_room:
                    matched_native["room"] = ha_room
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
            s_hint = f"{e_key} {e_row['translation_key']} {e_name}".lower()
            if any(k in s_hint for k in ("child_lock", "power_on", "indicator", "beep", "reset", "restart")):
                e_row["settings_group"] = "device"
            elif any(
                k in s_hint
                for k in (
                    "option_", "extra_dry", "hygiene_plus", "intensiv_zone",
                    "silence_on_demand", "start_in_relative", "delay", "eco", "schedule", "no_disturb",
                )
            ):
                e_row["settings_group"] = "feature"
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
            _op_plats = (
                "climate", "water_heater", "vacuum", "media_player", "light",
                "fan", "humidifier", "cover", "lock", "switch", "select",
            )
            prim_ent = next(
                (
                    er_row for er_row in sorted_ents
                    if er_row.get("platform") in _op_plats
                    and er_row.get("entity_category") not in ("config", "diagnostic")
                ),
                sorted_ents[0],
            )
            prim_ent["primary"] = True
            if dev_cat == "fridge" and not prim_ent.get("device_class"):
                prim_ent["device_class"] = "fridge"
        grp_counts = {"control": 0, "sensor": 0, "config": 0, "diagnostic": 0}
        for er_row in sorted_ents:
            ec = er_row.get("entity_category")
            if ec in ("config", "diagnostic"):
                grp_counts[ec] += 1
            elif er_row.get("platform") in ("sensor", "binary_sensor"):
                grp_counts["sensor"] += 1
            else:
                grp_counts["control"] += 1

        room = _dev_room(dev)
        did = f"ha_{dom}:{dev.id}"
        brand_lbl = _BRAND_LABELS.get(dom) or str(getattr(dev, "manufacturer", None) or dom.replace("_", " ").title())
        hero = build_appliance_hero(sorted_ents)
        is_local = dom in ("homeconnect_ws", "homeconnect_local", "haier", "midea_ac_lan", "gree", "daikin", "roborock", "webostv", "apple_tv", "sonos")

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
            "local": is_local,
            "path": dom,
            "paths": [{"name": dom, "kind": dom, "available": True, "p50_ms": None, "history": []}],
            "p50_ms": None,
            "p95_ms": None,
            "badge": {
                "locality": "local" if is_local else "cloud",
                "code": "only_path",
                "why": None,
                "order": [dom],
                "p50_ms": None,
            },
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
