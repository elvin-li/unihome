"""HA area hygiene audit and cross-ecosystem bilingual room mapping."""

from __future__ import annotations



from collections.abc import Mapping, Sequence
import re
from typing import Any

from ..._util import enum_str, iter_area_entries, iter_device_entries, iter_entity_entries
PRIMARY_CONTROLLABLE_DOMAINS = frozenset({
    "alarm_control_panel",
    "climate",
    "cover",
    "fan",
    "humidifier",
    "light",
    "lock",
    "media_player",
    "remote",
    "switch",
    "vacuum",
    "valve",
    "water_heater",
})
VALID_GOOGLE_ROOM_LANGS = ("detected", "zh", "en")
VALID_HOMEKIT_ROOM_LANGS = ("zh", "en")
VALID_MATTER_ROOM_LANGS = ("ha", "google", "en")
ECOSYSTEM_ROOM_MODES: dict[str, str] = {
    "homekit": "manual_hap_sheet",
    "google_assistant": "auto_room_hint",
    "matter_bridge": "auto_area_sync",
}
BILINGUAL_ROOM_DICT: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("客厅", ("Living Room", "Lounge", "Parlor")),
    ("主卧", ("Master Bedroom", "Main Bedroom", "Primary Bedroom")),
    ("次卧", ("Secondary Bedroom", "Guest Room", "Guest Bedroom", "Second Bedroom", "Elder Room")),
    ("儿童房", ("Kids Room", "Children's Room", "Children Room", "Kid's Room", "Nursery")),
    ("餐厅", ("Dining Room", "Dining Area")),
    ("书房", ("Study", "Office", "Home Office", "Study Room", "Bookroom", "Den")),
    ("厨房", ("Kitchen",)),
    ("阳台", ("Balcony", "Terrace", "Patio")),
    ("走廊", ("Hallway", "Corridor", "Passage", "Hall")),
    ("过道", ("Hallway", "Corridor")),
    ("衣橱", ("Closet", "Walk-in Closet", "Wardrobe", "Dressing Room")),
    ("衣帽间", ("Walk-in Closet", "Dressing Room", "Closet")),
    ("主卫生间", ("Master Bathroom", "Master Bath", "Primary Bathroom")),
    ("次卫生间", ("Guest Bathroom", "Secondary Bathroom", "Guest Bath")),
    ("主卫", ("Master Bathroom", "Master Bath")),
    ("客卫", ("Guest Bathroom", "Guest Bath")),
    ("卫生间", ("Bathroom", "Restroom", "Washroom", "Toilet")),
    ("玄关", ("Entryway", "Foyer", "Entrance")),
    ("储藏室", ("Storage Room", "Pantry")),
    ("杂物间", ("Utility Room", "Storage Room")),
    ("露台", ("Terrace", "Patio")),
    ("地下室", ("Basement",)),
    ("茶室", ("Tea Room",)),
    ("影音室", ("Media Room", "Home Theater")),
    ("健身房", ("Gym",)),
    ("花园", ("Garden", "Yard")),
    ("楼梯", ("Stairs", "Stairway")),
    ("车库", ("Garage",)),
    ("卧室", ("Bedroom",)),
)
_CN_TO_EN_DEFAULT: dict[str, str] = {cn: en[0] for cn, en in BILINGUAL_ROOM_DICT}
_CN_TO_EN_ALL: dict[str, tuple[str, ...]] = {cn: en for cn, en in BILINGUAL_ROOM_DICT}
_SPECIFIC_BEDROOMS = frozenset({"主卧", "次卧", "儿童房", "客房", "老人房"})
_SPECIFIC_BATHROOMS = frozenset({"主卫生间", "次卫生间", "客卫", "主卫"})
_HOME_LIKE_AREA_RE = re.compile(r"(?:的家|home|house|apartment|residence)$", re.I)
_GOOGLE_DEVICE_RE = re.compile(r"google|nest|chromecast|cast", re.I)
_ECOSYSTEM_HINT_DOMAINS = frozenset({"cast", "nest", "google_assistant", "matter"})
_APOSTROPHE_RE = re.compile(r"[\u2018\u2019`]+")
_NON_WORD_SPACE_RE = re.compile(r"[\s_\-]+")
_DISPLAY_TAIL_RE = re.compile(r"\s+(?:display|hub|speaker|tv|nest|chromecast)\b.*$", re.I)
def _norm_room_token(text: str) -> str:
    s = _APOSTROPHE_RE.sub("'", str(text or "").strip().lower())
    return _NON_WORD_SPACE_RE.sub(" ", s).strip()
_EN_ALIAS_TO_CN: dict[str, str] = {}
_EN_ALIAS_CANONICAL: dict[str, str] = {}
for _cn, _ens in BILINGUAL_ROOM_DICT:
    for _en in _ens:
        _ntok = _norm_room_token(_en)
        _EN_ALIAS_TO_CN.setdefault(_ntok, _cn)
        _EN_ALIAS_CANONICAL.setdefault(_ntok, _en)
def bilingual_en_for_cn(ha_name: str) -> str:
    """Return recommended English room name for a Chinese HA area name, if known."""
    name = str(ha_name or "").strip()
    if name in _CN_TO_EN_DEFAULT:
        return _CN_TO_EN_DEFAULT[name]
    for cn, en in _CN_TO_EN_DEFAULT.items():
        if cn in name:
            return en
    return ""
def en_candidates_for_cn(ha_name: str) -> list[str]:
    """Return ordered list of English room candidates for a Chinese HA area name."""
    name = str(ha_name or "").strip()
    if name in _CN_TO_EN_ALL:
        return list(_CN_TO_EN_ALL[name])
    for cn, ens in _CN_TO_EN_ALL.items():
        if cn in name:
            return list(ens)
    return []
def infer_area_from_text(
    text: str,
    areas_by_id: Mapping[str, str],
) -> tuple[str, str, str]:
    """Infer ``(area_id, ha_name, detected_room_hint)`` from bilingual text tokens."""
    raw = str(text or "").strip()
    if not raw:
        return "", "", ""
    norm = _norm_room_token(raw)
    stripped = _DISPLAY_TAIL_RE.sub("", norm).strip()

    # Exact or prefix English match against dictionary (longer phrases first)
    for en_tok in sorted(_EN_ALIAS_TO_CN, key=len, reverse=True):
        if stripped == en_tok or norm.startswith(f"{en_tok} ") or f" {en_tok} " in f" {norm} ":
            cn = _EN_ALIAS_TO_CN[en_tok]
            canon_en = _EN_ALIAS_CANONICAL[en_tok]
            for aid, aname in areas_by_id.items():
                if aname == cn or cn in aname:
                    return aid, aname, canon_en
            return "", "", canon_en

    # Chinese area name match (longer first so 主卫生间 beats 卫生间)
    for aid, aname in sorted(areas_by_id.items(), key=lambda kv: len(kv[1]), reverse=True):
        if aname and (raw.startswith(aname) or aname in raw):
            return aid, aname, ""
    return "", "", ""
def build_switch_as_x_maps(hass: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(light_eid -> source_switch_eid, source_switch_eid -> light_eid)``."""
    ce = getattr(hass, "config_entries", None)
    if ce is None or not hasattr(ce, "async_entries"):
        return {}, {}
    try:
        sax_entries = list(ce.async_entries("switch_as_x") or ())
    except Exception:
        return {}, {}
    if not sax_entries:
        return {}, {}
    try:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None

    by_ce: dict[str, list[str]] = {}
    if ent_reg is not None:
        for ent in iter_entity_entries(ent_reg):
            ceid = str(getattr(ent, "config_entry_id", "") or "")
            eid = str(getattr(ent, "entity_id", "") or "")
            if ceid and eid and getattr(ent, "platform", None) == "switch_as_x":
                by_ce.setdefault(ceid, []).append(eid)

    light_to_switch: dict[str, str] = {}
    switch_to_light: dict[str, str] = {}
    for entry in sax_entries:
        opts = getattr(entry, "options", None)
        if not isinstance(opts, Mapping):
            continue
        src_eid = str(opts.get("entity_id") or "").strip()
        if not src_eid:
            continue
        for light_eid in by_ce.get(str(getattr(entry, "entry_id", "") or ""), ()):
            light_to_switch[light_eid] = src_eid
            switch_to_light[src_eid] = light_eid
    return light_to_switch, switch_to_light
def _build_switch_as_x_reverse_map(hass: Any) -> dict[str, str]:
    """Return ``light_entity_id -> source_switch_entity_id`` from switch_as_x entries."""
    return build_switch_as_x_maps(hass)[0]
def _collect_registry_context(hass: Any) -> tuple[dict[str, str], dict[str, Any], list[Any]]:
    areas: dict[str, str] = {}
    devs: dict[str, Any] = {}
    ents: list[Any] = []
    if hass is None:
        return areas, devs, ents
    try:
        from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

        for area in iter_area_entries(ar.async_get(hass)):
            aid = str(getattr(area, "id", "") or "").strip()
            name = str(getattr(area, "name", "") or "").strip()
            if aid and name:
                areas[aid] = name
        for dev in iter_device_entries(dr.async_get(hass)):
            did = str(getattr(dev, "id", "") or "").strip()
            if did:
                devs[did] = dev
        ents = list(iter_entity_entries(er.async_get(hass)))
    except Exception:
        pass
    return areas, devs, ents
def _dev_area(dev: Any) -> str:
    return str(getattr(dev, "area_id", "") or "").strip() if dev is not None else ""
def _dev_name(dev: Any) -> str:
    if dev is None:
        return ""
    return str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or "").strip()
def _ent_name(ent: Any, states_mgr: Any) -> str:
    eid = str(getattr(ent, "entity_id", "") or "")
    name = str(getattr(ent, "name", None) or getattr(ent, "original_name", None) or "").strip()
    if not name and states_mgr is not None and hasattr(states_mgr, "get"):
        st = states_mgr.get(eid)
        attrs = getattr(st, "attributes", None) if st is not None else None
        if isinstance(attrs, Mapping):
            name = str(attrs.get("friendly_name") or "").strip()
    return name or eid
def _is_ecosystem_room_hint_source(dev: Any, ent: Any = None) -> bool:
    """Return True if device or entity comes from Google/Cast/Nest/Matter room-sync sources."""
    if ent is not None and str(getattr(ent, "platform", "") or "").lower() in _ECOSYSTEM_HINT_DOMAINS:
        return True
    if dev is not None:
        for ident in getattr(dev, "identifiers", ()) or ():
            if isinstance(ident, (tuple, list)) and ident and str(ident[0]).lower() in _ECOSYSTEM_HINT_DOMAINS:
                return True
        mfr_model = f"{getattr(dev, 'manufacturer', '') or ''} {getattr(dev, 'model', '') or ''}"
        if _GOOGLE_DEVICE_RE.search(mfr_model):
            return True
    return False
def audit_ha_rooms(hass: Any) -> dict[str, Any]:
    """Run Step 0 HA Room Hygiene Audit before ecosystem curation."""
    areas, devs, ents = _collect_registry_context(hass)
    states_mgr = getattr(hass, "states", None) if hass is not None else None
    sax_src = _build_switch_as_x_reverse_map(hass)
    ent_by_id = {str(getattr(e, "entity_id", "") or ""): e for e in ents if getattr(e, "entity_id", None)}

    area_primary_counts: dict[str, int] = {aid: 0 for aid in areas}
    area_device_counts: dict[str, int] = {aid: 0 for aid in areas}
    for dev in devs.values():
        da = _dev_area(dev)
        if da and da in area_device_counts:
            area_device_counts[da] += 1

    unassigned_entities: list[dict[str, Any]] = []
    entity_device_area_mismatches: list[dict[str, Any]] = []
    name_area_mismatches: list[dict[str, Any]] = []
    detected_en_hints_by_area: dict[str, list[str]] = {}
    detected_zh_hints_by_area: dict[str, list[str]] = {}
    checked_name_devs: set[str] = set()

    # Scan ALL devices directly too (covers Google Nest / Cast devices with no active entities, e.g. Master Bedroom Display)
    for dev in devs.values():
        dname = _dev_name(dev)
        if not dname:
            continue
        is_eco_source = _is_ecosystem_room_hint_source(dev)
        d_area = _dev_area(dev)
        inf_aid, inf_ha, en_hint = infer_area_from_text(dname, areas)
        target_aid = d_area if (d_area and d_area in areas and not inf_aid) else inf_aid
        if en_hint and target_aid and is_eco_source:
            hints = detected_en_hints_by_area.setdefault(target_aid, [])
            if en_hint not in hints:
                hints.append(en_hint)
        elif not en_hint and is_eco_source:
            dev_mfr_model = f"{getattr(dev, 'manufacturer', '') or ''} {getattr(dev, 'model', '') or ''}"
            if _GOOGLE_DEVICE_RE.search(dev_mfr_model):
                zh_aid = d_area or inf_aid
                zh_name = areas.get(zh_aid, inf_ha) if zh_aid else inf_ha
                if zh_aid and zh_name:
                    zh_list = detected_zh_hints_by_area.setdefault(zh_aid, [])
                    if zh_name not in zh_list:
                        zh_list.append(zh_name)

    for ent in ents:
        eid = str(getattr(ent, "entity_id", "") or "").strip()
        if not eid or "." not in eid:
            continue
        if getattr(ent, "disabled_by", None) is not None or getattr(ent, "hidden_by", None) is not None:
            continue
        ec = enum_str(getattr(ent, "entity_category", None))
        if ec in ("config", "diagnostic"):
            continue
        dom = eid.split(".", 1)[0].lower()
        dev = devs.get(str(getattr(ent, "device_id", "") or ""))
        e_area = str(getattr(ent, "area_id", "") or "").strip()
        d_area = _dev_area(dev)
        eff_area = e_area or d_area
        ename = _ent_name(ent, states_mgr)
        dname = _dev_name(dev)

        # Detect English room hints only from Nest / Cast / Google / Matter sources
        if _is_ecosystem_room_hint_source(dev, ent):
            for probe in (dname, ename):
                inf_aid, _inf_ha, en_hint = infer_area_from_text(probe, areas)
                if en_hint and inf_aid:
                    hints = detected_en_hints_by_area.setdefault(inf_aid, [])
                    if en_hint not in hints:
                        hints.append(en_hint)

        if dom not in PRIMARY_CONTROLLABLE_DOMAINS:
            continue

        if eff_area and eff_area in area_primary_counts:
            area_primary_counts[eff_area] += 1

        if not eff_area:
            sug_aid, sug_name, sug_en = infer_area_from_text(f"{dname} {ename}", areas)
            unassigned_entities.append({
                "entity_id": eid,
                "name": dname or ename or eid,
                "domain": dom,
                "platform": str(getattr(ent, "platform", "") or ""),
                "device_name": dname,
                "suggested_area_id": sug_aid,
                "suggested_area_name": sug_name,
                "detected_google_room": sug_en,
            })

        # 3. Entity vs device area mismatch (or switch_as_x wrapper vs source switch mismatch)
        if e_area and d_area and e_area != d_area:
            entity_device_area_mismatches.append({
                "entity_id": eid,
                "name": ename,
                "kind": "entity_vs_device",
                "entity_area_id": e_area,
                "entity_area_name": areas.get(e_area, e_area),
                "device_area_id": d_area,
                "device_area_name": areas.get(d_area, d_area),
            })
        elif eid in sax_src:
            src_ent = ent_by_id.get(sax_src[eid])
            if src_ent is not None:
                src_dev = devs.get(str(getattr(src_ent, "device_id", "") or ""))
                src_area = str(getattr(src_ent, "area_id", "") or "").strip() or _dev_area(src_dev)
                if eff_area != src_area and (eff_area or src_area):
                    entity_device_area_mismatches.append({
                        "entity_id": eid,
                        "name": ename,
                        "kind": "switch_as_x_vs_source",
                        "entity_area_id": eff_area,
                        "entity_area_name": areas.get(eff_area, eff_area or "Unassigned"),
                        "device_area_id": src_area,
                        "device_area_name": areas.get(src_area, src_area or "Unassigned"),
                        "source_entity_id": sax_src[eid],
                    })

        # 4. Name vs area mismatch (check entity name and once per device name)
        if eff_area and eff_area in areas:
            cur_aname = areas[eff_area]
            probes: list[tuple[str, str]] = [("entity", ename)]
            did = str(getattr(ent, "device_id", "") or "")
            if dname and did and did not in checked_name_devs:
                checked_name_devs.add(did)
                probes.append(("device", dname))
            for _src_kind, pname in probes:
                if not pname or pname == eid:
                    continue
                for other_aid, other_name in sorted(areas.items(), key=lambda kv: len(kv[1]), reverse=True):
                    if other_aid == eff_area or not other_name or len(other_name) < 2:
                        continue
                    if cur_aname in other_name or other_name in cur_aname:
                        continue
                    if pname.startswith(other_name):
                        name_area_mismatches.append({
                            "entity_id": eid,
                            "name": pname,
                            "assigned_area_id": eff_area,
                            "assigned_area_name": cur_aname,
                            "name_mentions_area_id": other_aid,
                            "name_mentions_area_name": other_name,
                        })
                        break

    # 2. Redundant / ambiguous / empty areas
    area_names_set = set(areas.values())
    redundant_areas: list[dict[str, Any]] = []
    for aid, aname in sorted(areas.items(), key=lambda kv: kv[1]):
        ent_cnt = area_primary_counts.get(aid, 0)
        dev_cnt = area_device_counts.get(aid, 0)
        reasons: list[str] = []
        if ent_cnt == 0 and dev_cnt == 0:
            reasons.append("empty_area")
        if _HOME_LIKE_AREA_RE.search(aname):
            reasons.append("home_level_area")
        if aname == "卧室" and any(sp in area_names_set for sp in _SPECIFIC_BEDROOMS):
            reasons.append("ambiguous_with_specific_bedrooms")
        if aname == "卫生间" and any(sp in area_names_set for sp in _SPECIFIC_BATHROOMS):
            reasons.append("ambiguous_with_specific_bathrooms")
        if reasons:
            redundant_areas.append({
                "area_id": aid,
                "ha_name": aname,
                "entity_count": ent_cnt,
                "device_count": dev_cnt,
                "reasons": reasons,
            })

    return {
        "unassigned_entities": sorted(unassigned_entities, key=lambda x: x["entity_id"]),
        "redundant_or_ambiguous_areas": redundant_areas,
        "entity_device_area_mismatches": entity_device_area_mismatches,
        "name_area_mismatches": name_area_mismatches,
        "detected_en_hints_by_area": detected_en_hints_by_area,
        "detected_zh_hints_by_area": detected_zh_hints_by_area,
        "area_primary_counts": area_primary_counts,
        "area_device_counts": area_device_counts,
        "counts": {
            "areas": len(areas),
            "unassigned": len(unassigned_entities),
            "redundant_areas": len(redundant_areas),
            "area_mismatches": len(entity_device_area_mismatches),
            "name_mismatches": len(name_area_mismatches),
        },
    }
def build_room_mapping(
    hass: Any,
    saved_mapping: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    audit: dict[str, Any] | None = None,
    google_room_lang: str = "detected",
    homekit_room_lang: str = "zh",
    matter_room_lang: str = "ha",
) -> dict[str, Any]:
    """Build unified HA ``area_id`` -> ecosystem room mapping table with Step 0 audit."""
    lang = str(google_room_lang or "detected").strip().lower()
    if lang not in VALID_GOOGLE_ROOM_LANGS:
        lang = "detected"
    hk_lang = str(homekit_room_lang or "zh").strip().lower()
    if hk_lang not in VALID_HOMEKIT_ROOM_LANGS:
        hk_lang = "zh"
    mt_lang = str(matter_room_lang or "ha").strip().lower()
    if mt_lang not in VALID_MATTER_ROOM_LANGS:
        mt_lang = "ha"
    areas, _devs, _ents = _collect_registry_context(hass)
    audit_res = audit if audit is not None else audit_ha_rooms(hass)
    saved = saved_mapping if isinstance(saved_mapping, Mapping) else {}
    hints = audit_res.get("detected_en_hints_by_area") or {}
    zh_hints = audit_res.get("detected_zh_hints_by_area") or {}
    ent_counts = audit_res.get("area_primary_counts") or {}
    dev_counts = audit_res.get("area_device_counts") or {}
    redundant_by_id = {
        r["area_id"]: r["reasons"]
        for r in (audit_res.get("redundant_or_ambiguous_areas") or ())
    }

    rooms: list[dict[str, Any]] = []
    by_area_id: dict[str, dict[str, Any]] = {}

    for aid, ha_name in sorted(areas.items(), key=lambda kv: (kv[0] in redundant_by_id, kv[1])):
        row_saved = saved.get(aid) if isinstance(saved.get(aid), Mapping) else {}
        area_hints = hints.get(aid) or []
        area_zh_hints = zh_hints.get(aid) or []
        dict_en = bilingual_en_for_cn(ha_name)
        detected_en = area_hints[0] if area_hints else ""
        detected_zh = area_zh_hints[0] if area_zh_hints else ""
        recommended_en = detected_en or dict_en
        en_cands: list[str] = []
        for cand in [detected_en, *en_candidates_for_cn(ha_name)]:
            c = str(cand or "").strip()
            if c and c not in en_cands:
                en_cands.append(c)

        flags = list(redundant_by_id.get(aid, ()))
        if detected_en:
            flags.append("bilingual_detected_in_google_devices")
        elif detected_zh:
            flags.append("zh_detected_in_google_devices")

        default_google_detected = detected_en or ha_name
        default_google_en = recommended_en or ha_name
        if lang == "zh":
            default_google = ha_name
        elif lang == "en":
            default_google = default_google_en
        else:
            default_google = default_google_detected
        google_room = str(row_saved.get("google_room") or default_google).strip() or ha_name
        default_homekit = (recommended_en or ha_name) if hk_lang == "en" else ha_name
        if mt_lang == "google":
            default_matter = google_room
        elif mt_lang == "en":
            default_matter = recommended_en or ha_name
        else:
            default_matter = ha_name
        homekit_room = str(row_saved.get("homekit_room") or default_homekit).strip() or ha_name
        matter_room = str(row_saved.get("matter_room") or default_matter).strip() or ha_name
        policy = str(row_saved.get("name_prefix_policy") or "strip_for_hk_keep_for_voice").strip()
        if policy not in ("strip_for_hk_keep_for_voice", "keep", "strip"):
            policy = "strip_for_hk_keep_for_voice"

        saved_hk = str(row_saved.get("homekit_room") or "").strip()
        saved_gg = str(row_saved.get("google_room") or "").strip()
        saved_mt = str(row_saved.get("matter_room") or "").strip()
        entry = {
            "area_id": aid,
            "ha_name": ha_name,
            "homekit_room": homekit_room,
            "google_room": google_room,
            "matter_room": matter_room,
            "default_homekit": default_homekit,
            "default_google_detected": default_google_detected,
            "default_google_en": default_google_en,
            "default_matter": default_matter,
            "recommended_google_en": recommended_en,
            "en_candidates": en_cands,
            "detected_google_hint": detected_en,
            "detected_google_zh_hint": detected_zh,
            "name_prefix_policy": policy,
            "entity_count": int(ent_counts.get(aid, 0)),
            "device_count": int(dev_counts.get(aid, 0)),
            "flags": flags,
            "has_saved_override": aid in saved,
            "has_hk_override": bool(saved_hk and saved_hk != default_homekit),
            "has_gg_override": bool(saved_gg and saved_gg != default_google),
            "has_mt_override": bool(saved_mt and saved_mt != default_matter),
        }
        rooms.append(entry)
        by_area_id[aid] = entry

    return {
        "rooms": rooms,
        "by_area_id": by_area_id,
        "audit": audit_res,
        "google_room_lang": lang,
        "homekit_room_lang": hk_lang,
        "matter_room_lang": mt_lang,
        "ecosystem_room_modes": dict(ECOSYSTEM_ROOM_MODES),
    }
def build_room_mapping_with_prefs(
    hass: Any,
    saved_mapping: Mapping[str, Mapping[str, Any]] | None = None,
    prefs: Mapping[str, Any] | None = None,
    *,
    audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve room mapping using persisted per-ecosystem language preferences."""
    pm = prefs if isinstance(prefs, Mapping) else {}
    return build_room_mapping(
        hass,
        saved_mapping,
        audit=audit,
        google_room_lang=str(pm.get("google_room_lang") or "detected"),
        homekit_room_lang=str(pm.get("homekit_room_lang") or "zh"),
        matter_room_lang=str(pm.get("matter_room_lang") or "ha"),
    )
def _find_area_by_name(area_reg: Any, name: str) -> Any:
    by_name = getattr(area_reg, "async_get_area_by_name", None)
    if callable(by_name):
        found = by_name(name)
        if found is not None:
            return found
    low = name.strip().lower()
    for a in iter_area_entries(area_reg):
        if str(getattr(a, "name", "") or "").strip().lower() == low:
            return a
    return None
async def async_create_ha_area(
    hass: Any,
    store: Any,
    name: str,
    *,
    aliases: tuple[str, ...] | list[str] = (),
    icon: str = "",
    homekit_room: str = "",
    google_room: str = "",
    matter_room: str = "",
    floor_id: str = "",
) -> dict[str, Any]:
    """Create a new Home Assistant area and initialize its multi-ecosystem room mapping."""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("Area name is required")
    from homeassistant.helpers import area_registry as ar

    area_reg = ar.async_get(hass)
    if _find_area_by_name(area_reg, clean_name) is not None:
        raise ValueError(f"Area '{clean_name}' already exists")

    clean_aliases = {str(a).strip() for a in aliases if str(a).strip()}
    kw: dict[str, Any] = {}
    if clean_aliases:
        kw["aliases"] = clean_aliases
    if icon.strip():
        kw["icon"] = icon.strip()
    if floor_id.strip():
        kw["floor_id"] = floor_id.strip()
    area = area_reg.async_create(clean_name, **kw)

    prefs = await store.async_get_prefs()
    gg_lang = str(prefs.get("google_room_lang") or "detected")
    def_gg = google_room.strip() or (bilingual_en_for_cn(clean_name) if gg_lang == "en" else "") or clean_name
    await store.async_upsert_room_entry(area.id, {
        "ha_name": clean_name,
        "homekit_room": homekit_room.strip() or clean_name,
        "google_room": def_gg,
        "matter_room": matter_room.strip() or clean_name,
        "name_prefix_policy": "strip_for_hk_keep_for_voice",
    })
    return {
        "area_id": area.id,
        "name": area.name,
    }
async def async_rename_ha_area(
    hass: Any,
    store: Any,
    area_id: str,
    name: str,
    *,
    aliases: tuple[str, ...] | list[str] | None = None,
    icon: str | None = None,
) -> dict[str, Any]:
    """Rename an existing HA area and keep ``CuratorStore`` ``ha_name`` synced."""
    aid = str(area_id or "").strip()
    clean_name = str(name or "").strip()
    if not aid or not clean_name:
        raise ValueError("area_id and non-empty name are required")
    from homeassistant.helpers import area_registry as ar

    area_reg = ar.async_get(hass)
    if area_reg.async_get_area(aid) is None:
        raise ValueError(f"Unknown area_id: {aid}")
    dup = _find_area_by_name(area_reg, clean_name)
    if dup is not None and str(getattr(dup, "id", "") or "") != aid:
        raise ValueError(f"Area '{clean_name}' already exists")

    kw: dict[str, Any] = {"name": clean_name}
    if aliases is not None:
        kw["aliases"] = {str(a).strip() for a in aliases if str(a).strip()}
    if icon is not None:
        kw["icon"] = icon.strip() or None
    area = area_reg.async_update(aid, **kw)
    await store.async_upsert_room_entry(aid, {"ha_name": clean_name})
    return {"area_id": area.id, "name": area.name}
async def async_delete_ha_area(
    hass: Any,
    store: Any,
    area_id: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Delete an empty HA area (unless *force* is True) and prune its curator row."""
    aid = str(area_id or "").strip()
    if not aid:
        raise ValueError("area_id is required")
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    area_reg = ar.async_get(hass)
    if area_reg.async_get_area(aid) is None:
        raise ValueError(f"Unknown area_id: {aid}")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    if not force:
        dev_cnt = sum(1 for dev in iter_device_entries(dev_reg) if getattr(dev, "area_id", None) == aid)
        ent_cnt = sum(1 for ent in iter_entity_entries(ent_reg) if getattr(ent, "area_id", None) == aid)
        if ent_cnt > 0 or dev_cnt > 0:
            raise ValueError(f"Area '{aid}' is not empty ({dev_cnt} devices, {ent_cnt} entities)")

    # Mirror HA Core cleanup for tests/stubs that lack automatic clearing
    for dev in iter_device_entries(dev_reg):
        if getattr(dev, "area_id", None) == aid:
            dev_reg.async_update_device(dev.id, area_id=None)
    for ent in iter_entity_entries(ent_reg):
        if getattr(ent, "area_id", None) == aid:
            ent_reg.async_update_entity(ent.entity_id, area_id=None)

    area_reg.async_delete(aid)
    await store.async_remove_room_entry(aid)
    return {"deleted_area_id": aid}


async def async_assign_ha_area(
    hass: Any,
    _store: Any,
    area_id: str,
    *,
    entity_ids: tuple[str, ...] | list[str] = (),
    device_ids: tuple[str, ...] | list[str] = (),
    sync_device: bool = True,
) -> dict[str, Any]:
    """Assign *entity_ids* and/or *device_ids* to *area_id* (empty clears assignment)."""
    aid = str(area_id or "").strip()
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    area_reg = ar.async_get(hass)
    if aid and area_reg.async_get_area(aid) is None:
        raise ValueError(f"Unknown area_id: {aid}")
    target_val: str | None = aid or None
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    updated_entities: list[str] = []
    devs_to_update: set[str] = {str(d).strip() for d in device_ids if str(d).strip()}
    for raw_eid in entity_ids:
        eid = str(raw_eid or "").strip()
        if not eid:
            continue
        ent = ent_reg.async_get(eid) if hasattr(ent_reg, "async_get") else None
        if ent is None:
            for item in iter_entity_entries(ent_reg):
                if getattr(item, "entity_id", None) == eid:
                    ent = item
                    break
        if ent is None:
            continue
        ent_reg.async_update_entity(eid, area_id=target_val)
        updated_entities.append(eid)
        if sync_device and getattr(ent, "device_id", None):
            devs_to_update.add(str(ent.device_id))

    updated_devices: list[str] = []
    for did in sorted(devs_to_update):
        dev = dev_reg.async_get(did) if hasattr(dev_reg, "async_get") else None
        if dev is None:
            continue
        dev_reg.async_update_device(did, area_id=target_val)
        updated_devices.append(did)

    return {
        "area_id": aid,
        "updated_entities": updated_entities,
        "updated_devices": updated_devices,
    }


async def async_batch_assign_ha_areas(
    hass: Any,
    store: Any,
    assignments: Sequence[Mapping[str, Any]],
    *,
    sync_device: bool = True,
) -> dict[str, Any]:
    """Batch-assign multiple entities/devices to target HA areas in a single call."""
    grouped: dict[str, list[str]] = {}
    for item in assignments:
        if not isinstance(item, Mapping):
            continue
        aid = str(item.get("area_id") or "").strip()
        if not aid:
            continue
        raw_eids = item.get("entity_ids")
        if raw_eids is None and item.get("entity_id"):
            raw_eids = [item.get("entity_id")]
        bucket = grouped.setdefault(aid, [])
        for raw in raw_eids or ():
            eid = str(raw or "").strip()
            if eid and eid not in bucket:
                bucket.append(eid)

    all_entities: list[str] = []
    all_devices: list[str] = []
    for aid, eids in grouped.items():
        if not eids:
            continue
        res = await async_assign_ha_area(hass, store, aid, entity_ids=eids, sync_device=sync_device)
        all_entities.extend(res["updated_entities"])
        all_devices.extend(res["updated_devices"])

    return {
        "updated_entities": sorted(set(all_entities)),
        "updated_devices": sorted(set(all_devices)),
        "assigned_count": len(set(all_entities)),
    }


def resolve_target_room(
    area_id: str,
    ha_area_name: str,
    room_mapping_by_id: Mapping[str, Mapping[str, Any]],
    target: str,
) -> tuple[str, str]:
    """Return ``(mapped_room_name, name_prefix_policy)`` for *area_id* and *target*."""
    row = room_mapping_by_id.get(area_id) if area_id else None
    tkey = str(target or "").strip().lower()
    if isinstance(row, Mapping):
        if tkey == "google_assistant":
            room = str(row.get("google_room") or row.get("ha_name") or ha_area_name).strip()
        elif tkey == "matter_bridge":
            room = str(row.get("matter_room") or row.get("ha_name") or ha_area_name).strip()
        else:
            room = str(row.get("homekit_room") or row.get("ha_name") or ha_area_name).strip()
        policy = str(row.get("name_prefix_policy") or "strip_for_hk_keep_for_voice").strip()
        return room, policy
    return str(ha_area_name or "").strip(), "strip_for_hk_keep_for_voice"
