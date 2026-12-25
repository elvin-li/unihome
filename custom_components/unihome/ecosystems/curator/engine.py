"""Layer 2 shared device clustering, primary election, and safety curation engine."""

from __future__ import annotations



from collections.abc import Mapping
from dataclasses import dataclass, field
import re
from typing import Any

from ..._util import enum_str, iter_area_entries, iter_device_entries, iter_entity_entries, iter_pairs, norm_mac_colon
from .mapping_rules import (
    CLIMATE_SENSOR_CLASSES_BY_TARGET,
    PLUG_HINT_RE,
    SAFETY_BINARY_CLASSES_BY_TARGET,
    resolve_ecosystem_mapping,
)
from .room_mapping import (
    _EN_ALIAS_TO_CN,
    bilingual_en_for_cn,
    build_switch_as_x_maps,
    resolve_target_room,
)
DOMAIN_PRIORITY: dict[str, int] = {
    "climate": 100,
    "water_heater": 95,
    "humidifier": 90,
    "cover": 85,
    "fan": 80,
    "vacuum": 75,
    "valve": 72,
    "lock": 70,
    "alarm_control_panel": 70,
    "light": 60,
    "switch": 50,
    "media_player": 30,
    "remote": 10,
    "camera": 20,
    "binary_sensor": 15,
    "sensor": 10,
}
CONTROLLABLE_DOMAINS = frozenset({
    "alarm_control_panel",
    "camera",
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
SECURITY_DOMAINS = frozenset({"lock", "alarm_control_panel"})
SAFETY_BINARY_CLASSES = frozenset({
    "smoke",
    "gas",
    "moisture",
    "door",
    "window",
    "opening",
    "carbon_monoxide",
    "safety",
})
CLIMATE_SENSOR_CLASSES = frozenset({
    "temperature",
    "humidity",
    "pm25",
    "carbon_dioxide",
    "aqi",
    "volatile_organic_compounds",
})
HOMEKIT_LINKED_PRIMARY_DOMAINS = frozenset({
    "climate",
    "humidifier",
    "fan",
    "camera",
    "lock",
})
_INDICATOR_LIGHT_RE = re.compile(
    r"(?:^|[\s._-])(?:l[1-9]\b.*指示灯|indicator(?:[_ -]?light)?|status[_ -]?led|backlight|"
    r"power[_ -]?led|wifi[_ -]?led)|指示灯|状态灯|背光灯|按键灯",
    re.I,
)
_AUX_SWITCH_RE = re.compile(
    r"指示灯|状态灯|背光|\bled\b|"
    r"按键锁|童锁|锁定禁止|双源速热|预约\d+(?:启停|循环)?|按需静音|超干|卫生\s*\+|强化区|"
    r"延时|专注模式|灯唤醒模式|灯助眠模式|唤醒模式|助眠模式|假期模式|红外夜视补光|"
    r"提示音|提壶记忆|自动保温|自动息屏|污水箱提示|音量开.?关|静音|开始.?停止(?:加水|自清洁)|自清洁|加水|"
    r"勿扰|物理控制锁|翻盖熄灯|灯光编辑|喂食保护|温度提醒|提醒开关|推送开关|"
    r"indicator|led[_ -]?(?:switch|指示灯)|child[_ -]?lock|key[_ -]?lock|btn[_ -]?lock|"
    r"physical[_ -]?controls?[_ -]?locked|silence[_ -]?on[_ -]?demand|extra[_ -]?dry|"
    r"hygiene|intensive[_ -]?zone|holiday[_ -]?mode|vacation[_ -]?mode|focus[_ -]?mode|"
    r"sleep[_ -]?aid|wake[_ -]?up|night[_ -]?vision|ir[_ -]?led|delay(?:[_ -]?time)?$|"
    r"buzzer|beep|sound[_ -]?prompt|keep[_ -]?warm|screen[_ -]?off|auto[_ -]?off|self[_ -]?clean|"
    r"do[_ -]?not[_ -]?disturb|feeding[_ -]?protect",
    re.I,
)
_OCCUPANCY_LIGHT_RE = re.compile(r"sensor_occupy|sensor_motion|sensor_presence|存在传感器|人体存在", re.I)
_CRITICAL_POWER_RE = re.compile(
    r"冰箱|fridge|refrigerator|路由器|router|光猫|modem|\bont\b|\bnas\b|服务器|server|鱼缸|"
    r"fish[_ -]?tank|aquarium|主电源|总电源",
    re.I,
)
_PLUG_RE = PLUG_HINT_RE
_LIGHT_NAME_RE = re.compile(r"灯带|灯|射灯|筒灯|吊灯|台灯|吸顶灯|落地灯|lamp|light|strip", re.I)
_NON_LIGHT_NAME_RE = re.compile(r"电源|插座|插线板|插排|排插|指示灯|indicator|switch_?as_?x", re.I)
_APPLIANCE_POWER_RE = re.compile(
    r"dishwasher|洗碗机|sjs\d|washer|洗衣机|dryer|烘干机|干衣机|cooker|电饭煲|电压力锅|oven|烤箱|蒸烤|"
    r"microwave|微波炉|coffee|咖啡机|净水器|waterpuri|饮水机|养生壶|电水壶|水壶|kettle|health[_ -]?pot|"
    r"洗地机|擦地机|scrubber|空气炸锅|airfryer|破壁机|blender|计时器|hoto\.timer",
    re.I,
)
_APPLIANCE_INTERNAL_SENSOR_RE = re.compile(
    r"热水器.*(?:水箱|目标)|hotwater_(?:tank|target)_temperature|养生壶.*温|净水器.*温|"
    r"waterpuri.*(?:temp|wen_du)|鱼缸.*温|kettle.*(?:temp|wen_du)|洗碗机.*(?:门|温)|"
    r"洗衣机.*(?:门|温)|电饭煲.*(?:温|wen_du)|烤箱.*温|微波炉.*温|咖啡机.*温|"
    r"aquarium.*temp|fish[_ -]?tank.*temp",
    re.I,
)
_NON_HARDWARE_SENSOR_PLATFORMS = frozenset({
    "mobile_app",
    "sun",
    "weather",
    "systemmonitor",
    "glances",
    "uptime",
    "backup",
    "hacs",
    "time_date",
    "workday",
    "hass",
    "updater",
    "version",
})
_LOCK_DEVICE_RE = re.compile(r"\.lock\.|door[_ -]?lock|门锁", re.I)
_HUB_DEVICE_RE = re.compile(r"gateway|hub|router|bridge|中枢|网关|路由器", re.I)
_GENERIC_ENTITY_TITLE_RE = re.compile(r"^(?:开关|电源|switch|power|light|灯|main)$", re.I)
_LONG_MODEL_TOK_RE = re.compile(r"[a-z0-9]{6,}")
_EN_WORD_TYPE_MAP: tuple[tuple[str, str], ...] = (
    ("插线板", "Power Strip"),
    ("插座", "Outlet"),
    ("电源", "Power Outlet"),
    ("打印机", "Printer"),
    ("电视", "TV Outlet"),
    ("洗碗机", "Dishwasher"),
    ("洗衣机", "Washer"),
    ("空气净化器", "Air Purifier"),
    ("新风机", "Fresh Air"),
    ("空调", "AC"),
    ("除湿机", "Dehumidifier"),
    ("加湿器", "Humidifier"),
    ("热水器", "Water Heater"),
    ("浴霸", "Bath Heater"),
    ("凉霸", "Ceiling Fan"),
    ("扫地机器人", "Vacuum"),
    ("灯带", "Light Strip"),
    ("阳台灯", "Balcony Light"),
    ("射灯", "Spotlight"),
    ("吊灯", "Chandelier"),
    ("落地灯", "Floor Lamp"),
    ("右台灯", "Desk Lamp"),
    ("台灯", "Desk Lamp"),
    ("廊灯", "Hall Light"),
    ("背景灯", "Accent Light"),
    ("阅读灯", "Reading Light"),
    ("开关", "Switch"),
    ("灯", "Light"),
    ("风扇", "Fan"),
    ("窗帘", "Curtain"),
    ("循环泵", "Water Pump"),
    ("清理器", "Disposal"),
)
@dataclass(slots=True)
class CurateOptions:
    target: str = "homekit"
    entry_id: str = ""
    light_group_policy: str = "prefer_individual"  # prefer_individual | prefer_group | keep_both
    include_safety_sensors: bool = False
    include_climate_sensors: bool = False
    include_security_domains: bool = False
    include_cameras: bool = False
    include_media_players: bool = False
    include_appliance_switches: bool = False
    critical_power_guard: bool = True
    bilingual_aliases: bool = True
    name_prefix_policy: str = ""
    reset_changed_types: bool = False

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None, *, default_target: str = "homekit") -> CurateOptions:
        d = raw if isinstance(raw, Mapping) else {}
        target = str(d.get("target") or default_target).strip().lower()
        if target not in ("homekit", "google_assistant", "matter_bridge"):
            target = default_target
        lgp = str(d.get("light_group_policy") or "prefer_individual").strip().lower()
        if lgp not in ("prefer_individual", "prefer_group", "keep_both"):
            lgp = "prefer_individual"
        return cls(
            target=target,
            entry_id=str(d.get("entry_id") or "").strip(),
            light_group_policy=lgp,
            include_safety_sensors=bool(d.get("include_safety_sensors", False)),
            include_climate_sensors=bool(d.get("include_climate_sensors", False)),
            include_security_domains=bool(d.get("include_security_domains", False)),
            include_cameras=bool(d.get("include_cameras", False)),
            include_media_players=bool(d.get("include_media_players", False)),
            include_appliance_switches=bool(d.get("include_appliance_switches", False)),
            critical_power_guard=bool(d.get("critical_power_guard", True)),
            bilingual_aliases=bool(d.get("bilingual_aliases", True)),
            name_prefix_policy=str(d.get("name_prefix_policy") or "").strip(),
            reset_changed_types=bool(d.get("reset_changed_types", False)),
        )
@dataclass(slots=True)
class EntityRecord:
    entity_id: str
    domain: str
    platform: str
    name: str
    raw_name: str
    device_id: str
    via_device_id: str
    device_name: str
    manufacturer: str
    model: str
    area_id: str
    ha_area_name: str
    device_class: str
    entity_category: str
    disabled_by: str
    hidden_by: str
    mac: str
    strong_ids: tuple[str, ...]
    unique_id: str
    capabilities: Mapping[str, Any]
    attributes: Mapping[str, Any]
    existing_aliases: tuple[str, ...] = ()
    state: str = ""
    orphaned_restored: bool = False
    cluster_id: str = ""
    decision: str = "include"
    reason: str = "primary_control"
    flags: list[str] = field(default_factory=list)
    advisory: str = ""
    recommended_type: str = ""
    risk_level: str = "normal"
    clean_name: str = ""
    target_room: str = ""
    aliases: list[str] = field(default_factory=list)
    mapping: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "domain": self.domain,
            "platform": self.platform,
            "name": self.name,
            "clean_name": self.clean_name or self.name,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "area_id": self.area_id,
            "ha_area_name": self.ha_area_name,
            "target_room": self.target_room,
            "device_class": self.device_class,
            "entity_category": self.entity_category,
            "decision": self.decision,
            "reason": self.reason,
            "flags": list(self.flags),
            "advisory": self.advisory,
            "recommended_type": self.recommended_type,
            "risk_level": self.risk_level,
            "aliases": list(self.aliases),
            "cluster_id": self.cluster_id,
            "mapping": dict(self.mapping),
        }
def is_blocked_by_registry(rec: EntityRecord) -> str | None:
    """Return block reason if entity MUST NEVER be included in any whitelist."""
    if rec.orphaned_restored:
        return "orphaned_restored_entity"
    if rec.disabled_by:
        return "disabled"
    if rec.hidden_by:
        return "hidden"
    if rec.entity_category in ("config", "diagnostic"):
        return "entity_category"
    return None
def _extract_strong_ids(dev: Any) -> tuple[str, tuple[str, ...]]:
    if dev is None:
        return "", ()
    mac = ""
    for ctype, cval in iter_pairs(getattr(dev, "connections", ())):
        if ctype.lower() == "mac":
            nm = norm_mac_colon(cval)
            if nm:
                mac = nm
                break
    sids: list[str] = []
    for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
        if not ident:
            continue
        low_ident = ident.lower()
        if not mac:
            if low_ident.startswith("esphome:"):
                nm = norm_mac_colon(low_ident.split(":", 1)[1])
                if nm:
                    mac = nm
            elif low_ident.startswith("haier:"):
                nm = norm_mac_colon(low_ident.split(":", 1)[1])
                if nm:
                    mac = nm
            else:
                nm = norm_mac_colon(low_ident)
                if nm and len(low_ident) <= 20:
                    mac = nm
        tok = low_ident.split(":", 1)[1] if ":" in low_ident and ns == "unihome" else low_ident
        if tok and len(tok) >= 6 and not norm_mac_colon(tok):
            if tok not in sids:
                sids.append(tok)
    return mac, tuple(sids)
def _display_name_for_entity(
    eid: str,
    raw_ent_name: str,
    dev_name: str,
    attrs: Mapping[str, Any],
) -> str:
    fn = str(attrs.get("friendly_name") or "").strip()
    if fn and fn != eid:
        return fn
    if raw_ent_name:
        if dev_name and _GENERIC_ENTITY_TITLE_RE.match(raw_ent_name) and raw_ent_name.lower() not in dev_name.lower():
            return dev_name
        if dev_name and raw_ent_name not in dev_name and dev_name not in raw_ent_name:
            # Keep compact entity names like L1.白色指示灯 / 延时 directly visible alongside device name
            return f"{dev_name} {raw_ent_name}"
        return raw_ent_name
    return dev_name or eid
def clean_entity_name(
    raw_name: str,
    ha_area_name: str,
    target_room: str,
    *,
    policy: str = "strip_for_hk_keep_for_voice",
    target: str = "homekit",
    is_new_for_hk: bool = False,
) -> str:
    """Deduplicate repeated room prefixes and apply ecosystem naming policy."""
    text = re.sub(r"\s+", " ", str(raw_name or "").strip())
    if not text:
        return text
    if ha_area_name:
        # Collapse duplicate consecutive room prefixes like "客厅 客厅落地灯" or "客厅客厅落地灯"
        dup_sp = f"{ha_area_name} {ha_area_name}"
        if text.startswith(dup_sp):
            text = text[len(ha_area_name) :].strip()
        elif text.startswith(ha_area_name * 2):
            text = text[len(ha_area_name) :].strip()

    if policy == "strip" and ha_area_name and text.startswith(ha_area_name) and len(text) > len(ha_area_name) + 1:
        text = text[len(ha_area_name) :].lstrip(" -_")
    elif target == "homekit" and policy == "strip_for_hk_keep_for_voice":
        if is_new_for_hk and ha_area_name and not text.startswith(ha_area_name):
            text = f"{ha_area_name} {text}".strip()
        elif not is_new_for_hk and ha_area_name and text.startswith(f"{ha_area_name} ") and len(text) > len(ha_area_name) + 1:
            # Strip explicit space-separated duplicate prefix for already-assigned HK bridge entities
            text = text[len(ha_area_name) :].strip()
    return text or raw_name
def generate_voice_aliases(
    clean_name: str,
    ha_area_name: str,
    target_room: str,
    *,
    bilingual: bool = True,
    existing_aliases: tuple[str, ...] = (),
) -> list[str]:
    """Generate clean, non-redundant CN + EN colloquial aliases for Google/Gemini Home."""
    out: list[str] = []
    seen_low: set[str] = set()

    def _add(val: str) -> None:
        v = re.sub(r"\s+", " ", str(val or "").strip())
        if not v or len(v) > 48:
            return
        low = v.lower()
        if low in seen_low or low == clean_name.lower():
            return
        seen_low.add(low)
        out.append(v)

    for a in existing_aliases:
        _add(a)

    if ha_area_name:
        if clean_name.startswith(ha_area_name) and len(clean_name) > len(ha_area_name) + 1:
            short = clean_name[len(ha_area_name) :].lstrip(" -_")
            if len(short) > 1:
                _add(short)
        elif ha_area_name not in clean_name:
            _add(f"{ha_area_name}{clean_name}")

    if bilingual:
        en_room = ""
        if target_room and target_room.isascii():
            en_room = target_room
        elif ha_area_name:
            en_room = bilingual_en_for_cn(ha_area_name)
        en_type = ""
        for zh_kw, en_kw in _EN_WORD_TYPE_MAP:
            if zh_kw in clean_name:
                en_type = en_kw
                break
        if en_room and en_type:
            en_alias = en_type if en_type.lower().startswith(en_room.lower()) else f"{en_room} {en_type}"
            num_m = re.search(r"(\d+)$", clean_name)
            if num_m and not en_alias.endswith(num_m.group(1)):
                en_alias = f"{en_alias} {num_m.group(1)}"
            _add(en_alias)
            # Also handle secondary room token in bilingual dict reverse lookup if needed
            norm_r = en_room.lower()
            if norm_r in _EN_ALIAS_TO_CN and _EN_ALIAS_TO_CN[norm_r] != ha_area_name:
                _add(f"{_EN_ALIAS_TO_CN[norm_r]}{clean_name}")

    return out[:5]
def _discover_light_groups(
    hass: Any,
    records_by_eid: Mapping[str, EntityRecord],
    switch_to_light: Mapping[str, str],
) -> dict[str, set[str]]:
    """Map ``group_light_eid -> set(resolved_member_entity_ids)``."""
    groups: dict[str, set[str]] = {}

    # 1. HA group/light entities whose attributes expose member entity_id list
    states_mgr = getattr(hass, "states", None)
    if states_mgr is not None and hasattr(states_mgr, "async_all"):
        for st in states_mgr.async_all():
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid.startswith("light."):
                continue
            attrs = getattr(st, "attributes", None)
            if isinstance(attrs, Mapping):
                mem = attrs.get("entity_id")
                if isinstance(mem, (list, tuple, set)):
                    mset = {str(x).strip() for x in mem if str(x).strip()}
                    if mset:
                        groups[eid] = mset

    # 2. UniHome configured light_groups (resolve raw switch members AND switch_as_x lights!)
    ce = getattr(hass, "config_entries", None)
    if ce is not None and hasattr(ce, "async_entries"):
        try:
            uh_entries = list(ce.async_entries("unihome") or ())
        except Exception:
            uh_entries = []
        # Index member_did -> entity_ids on that device
        did_to_eids: dict[str, set[str]] = {}
        for rec in records_by_eid.values():
            for sid in rec.strong_ids:
                did_to_eids.setdefault(sid, set()).add(rec.entity_id)

        for entry in uh_entries:
            opts = getattr(entry, "options", None)
            if not isinstance(opts, Mapping):
                continue
            lg_map = opts.get("light_groups")
            if not isinstance(lg_map, Mapping):
                continue
            for gid, cfg in lg_map.items():
                if not isinstance(cfg, Mapping):
                    continue
                target_uid = f"unihome_lg_{gid}"
                group_eid = ""
                for rec in records_by_eid.values():
                    if rec.unique_id == target_uid:
                        group_eid = rec.entity_id
                        break
                if not group_eid:
                    continue
                resolved: set[str] = set()
                dev_ids_touched: set[str] = set()
                for meid in cfg.get("entities") or ():
                    sm = str(meid or "").strip()
                    if not sm:
                        continue
                    resolved.add(sm)
                    if sm in switch_to_light:
                        resolved.add(switch_to_light[sm])
                    mrec = records_by_eid.get(sm)
                    if mrec and mrec.device_id:
                        dev_ids_touched.add(mrec.device_id)
                for mdid in cfg.get("member_dids") or ():
                    for deid in did_to_eids.get(str(mdid), ()):
                        resolved.add(deid)
                        if deid in switch_to_light:
                            resolved.add(switch_to_light[deid])
                        drec = records_by_eid.get(deid)
                        if drec and drec.device_id:
                            dev_ids_touched.add(drec.device_id)
                # Include light entities living on the same device as a group member switch
                for rec in records_by_eid.values():
                    if rec.device_id in dev_ids_touched and rec.domain in ("light", "switch") and rec.entity_id != group_eid:
                        resolved.add(rec.entity_id)
                if resolved:
                    groups[group_eid] = resolved
    return groups
def _collect_entity_records(hass: Any) -> dict[str, EntityRecord]:
    areas: dict[str, str] = {}
    devs: dict[str, Any] = {}
    ents: list[Any] = []
    if hass is not None:
        try:
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            for a in iter_area_entries(ar.async_get(hass)):
                aid = str(getattr(a, "id", "") or "").strip()
                aname = str(getattr(a, "name", "") or "").strip()
                if aid and aname:
                    areas[aid] = aname
            for d in iter_device_entries(dr.async_get(hass)):
                did = str(getattr(d, "id", "") or "").strip()
                if did:
                    devs[did] = d
            ents = list(iter_entity_entries(er.async_get(hass)))
        except Exception:
            pass

    states_mgr = getattr(hass, "states", None) if hass is not None else None
    records: dict[str, EntityRecord] = {}

    for ent in ents:
        eid = str(getattr(ent, "entity_id", "") or "").strip()
        if not eid or "." not in eid:
            continue
        dom = eid.split(".", 1)[0].lower()
        dev_id = str(getattr(ent, "device_id", "") or "").strip()
        dev = devs.get(dev_id)
        via_did = str(getattr(dev, "via_device_id", "") or "").strip() if dev is not None else ""
        # Never collapse devices through a gateway/hub/router parent
        if via_did and via_did in devs:
            p_dev = devs[via_did]
            p_txt = f"{getattr(p_dev, 'model', '') or ''} {getattr(p_dev, 'name', '') or ''} {getattr(p_dev, 'entry_type', '') or ''}"
            if _HUB_DEVICE_RE.search(p_txt) or str(getattr(p_dev, "entry_type", "") or "").lower() == "service":
                via_did = ""

        e_area = str(getattr(ent, "area_id", "") or "").strip()
        d_area = str(getattr(dev, "area_id", "") or "").strip() if dev is not None else ""
        area_id = e_area or d_area
        ha_area_name = areas.get(area_id, area_id) if area_id else ""

        dev_name = str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or "").strip() if dev is not None else ""
        mfr = str(getattr(dev, "manufacturer", None) or "").strip() if dev is not None else ""
        model = str(getattr(dev, "model", None) or "").strip() if dev is not None else ""
        st = states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None
        caps = dict(getattr(ent, "capabilities", None) or {}) if isinstance(getattr(ent, "capabilities", None), Mapping) else {}
        ent_sf = getattr(ent, "supported_features", None)
        attrs: dict[str, Any] = dict(caps)
        if ent_sf is not None:
            attrs.setdefault("supported_features", ent_sf)
        if st is not None and isinstance(getattr(st, "attributes", None), Mapping):
            attrs.update(st.attributes)
        raw_name = str(getattr(ent, "name", None) or getattr(ent, "original_name", None) or "").strip()
        display_name = _display_name_for_entity(eid, raw_name, dev_name, attrs)

        dc = str(
            getattr(ent, "device_class", None)
            or getattr(ent, "original_device_class", None)
            or attrs.get("device_class")
            or ""
        ).strip().lower()
        ec = enum_str(getattr(ent, "entity_category", None))
        dis = enum_str(getattr(ent, "disabled_by", None))
        hid = enum_str(getattr(ent, "hidden_by", None))
        mac, strong_ids = _extract_strong_ids(dev)
        ex_aliases = tuple(str(a).strip() for a in (getattr(ent, "aliases", None) or ()) if str(a).strip())
        st_val = str(getattr(st, "state", "") or "").strip().lower() if st is not None else ""

        records[eid] = EntityRecord(
            entity_id=eid,
            domain=dom,
            platform=str(getattr(ent, "platform", "") or "").strip().lower(),
            name=display_name,
            raw_name=raw_name,
            device_id=dev_id,
            via_device_id=via_did,
            device_name=dev_name,
            manufacturer=mfr,
            model=model,
            area_id=area_id,
            ha_area_name=ha_area_name,
            device_class=dc,
            entity_category=ec,
            disabled_by=dis,
            hidden_by=hid,
            mac=mac,
            strong_ids=strong_ids,
            unique_id=str(getattr(ent, "unique_id", "") or ""),
            capabilities=caps,
            attributes=attrs,
            existing_aliases=ex_aliases,
            state=st_val,
        )

    # Also include state-only entities (tests / YAML groups; mark restored/dead orphans)
    if states_mgr is not None and hasattr(states_mgr, "async_all"):
        for st in states_mgr.async_all():
            eid = str(getattr(st, "entity_id", "") or "").strip()
            if not eid or "." not in eid or eid in records:
                continue
            dom = eid.split(".", 1)[0].lower()
            attrs = dict(getattr(st, "attributes", None) or {}) if isinstance(getattr(st, "attributes", None), Mapping) else {}
            fname = str(attrs.get("friendly_name") or eid).strip()
            st_val = str(getattr(st, "state", "") or "").strip().lower()
            is_orphan = bool(attrs.get("restored") or st_val in ("unavailable", "unknown"))
            records[eid] = EntityRecord(
                entity_id=eid,
                domain=dom,
                platform=str(attrs.get("platform") or "").strip().lower(),
                name=fname,
                raw_name=fname,
                device_id="",
                via_device_id="",
                device_name="",
                manufacturer="",
                model="",
                area_id=str(attrs.get("area_id") or "").strip(),
                ha_area_name=str(attrs.get("area_name") or "").strip(),
                device_class=str(attrs.get("device_class") or "").strip().lower(),
                entity_category=enum_str(attrs.get("entity_category")),
                disabled_by="",
                hidden_by="",
                mac="",
                strong_ids=(),
                unique_id="",
                capabilities={},
                attributes=attrs,
                state=st_val,
                orphaned_restored=is_orphan,
            )
    return records
_NATIVE_CURATOR_CLUSTERS: Any = False
def _assign_clusters(
    records: Mapping[str, EntityRecord],
    light_to_switch: Mapping[str, str],
) -> dict[str, list[EntityRecord]]:
    """Dual-level clustering: device_id + switch_as_x + MAC / strong_id / area+model via Rust DSU."""
    global _NATIVE_CURATOR_CLUSTERS
    if not records:
        return {}
    if _NATIVE_CURATOR_CLUSTERS is False:
        try:
            from ...native import get_native_core

            _NATIVE_CURATOR_CLUSTERS = getattr(get_native_core(), "curator_assign_clusters_py", None)
        except Exception:
            _NATIVE_CURATOR_CLUSTERS = None
        if not callable(_NATIVE_CURATOR_CLUSTERS):
            _NATIVE_CURATOR_CLUSTERS = None
    if _NATIVE_CURATOR_CLUSTERS is not None:
        inputs = [
            (
                eid,
                rec.platform,
                rec.device_id,
                rec.via_device_id,
                rec.mac,
                list(rec.strong_ids),
                rec.area_id,
                rec.model,
                rec.manufacturer,
                rec.device_name,
                bool(rec.disabled_by or rec.hidden_by),
            )
            for eid, rec in records.items()
        ]
        pairs = _NATIVE_CURATOR_CLUSTERS(inputs, list(light_to_switch.items()))
        clusters_out: dict[str, list[EntityRecord]] = {}
        for eid, root in pairs:
            rec = records[eid]
            rec.cluster_id = root
            clusters_out.setdefault(root, []).append(rec)
        return clusters_out
    # Disjoint-set union by entity_id
    parent: dict[str, str] = {eid: eid for eid in records}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # Map device_id -> effective root device_id (single-level parent collapse only for non-hub parents)
    dev_owner: dict[str, str] = {}
    mac_owner: dict[str, str] = {}
    sid_owner: dict[str, str] = {}
    model_area_cands: dict[tuple[str, str], list[tuple[str, EntityRecord]]] = {}
    name_mfr_area_cands: dict[tuple[str, str, str], list[tuple[str, EntityRecord]]] = {}

    for eid, rec in records.items():
        if rec.disabled_by or rec.hidden_by:
            continue
        eff_dev = rec.via_device_id or rec.device_id
        if eff_dev:
            if eff_dev in dev_owner:
                union(dev_owner[eff_dev], eid)
            else:
                dev_owner[eff_dev] = eid
        if rec.mac:
            if rec.mac in mac_owner:
                union(mac_owner[rec.mac], eid)
            else:
                mac_owner[rec.mac] = eid
        for sid in rec.strong_ids:
            if sid in sid_owner:
                union(sid_owner[sid], eid)
            else:
                sid_owner[sid] = eid
        if rec.area_id and rec.model:
            for tok in _LONG_MODEL_TOK_RE.findall(rec.model.lower()):
                if tok in ("sensor", "switch", "xiaomi", "yeelink", "espressif", "esp12e", "gwagl02"):
                    continue
                model_area_cands.setdefault((rec.area_id, tok), []).append((eid, rec))
        if rec.area_id and rec.manufacturer and rec.device_name:
            mkey = (rec.area_id, rec.manufacturer.lower(), rec.device_name.lower())
            name_mfr_area_cands.setdefault(mkey, []).append((eid, rec))

    def _union_cross_integration(buckets: Mapping[Any, list[tuple[str, EntityRecord]]]) -> None:
        for group in buckets.values():
            if len(group) < 2:
                continue
            for idx, (eid_a, rec_a) in enumerate(group):
                if not rec_a.platform or rec_a.platform == "switch_as_x":
                    continue
                for eid_b, rec_b in group[idx + 1 :]:
                    if not rec_b.platform or rec_b.platform == "switch_as_x":
                        continue
                    # Strictly cross-integration dedup; never merge distinct same-platform devices
                    if rec_a.platform == rec_b.platform:
                        continue
                    if rec_a.mac and rec_b.mac and rec_a.mac != rec_b.mac:
                        continue
                    if rec_a.strong_ids and rec_b.strong_ids and set(rec_a.strong_ids).isdisjoint(rec_b.strong_ids):
                        continue
                    union(eid_a, eid_b)

    _union_cross_integration(model_area_cands)
    _union_cross_integration(name_mfr_area_cands)

    # Bind switch_as_x light wrapper to underlying switch
    for light_eid, src_eid in light_to_switch.items():
        if light_eid in records and src_eid in records:
            union(light_eid, src_eid)

    clusters: dict[str, list[EntityRecord]] = {}
    for eid, rec in records.items():
        root = find(eid)
        rec.cluster_id = root
        clusters.setdefault(root, []).append(rec)
    return clusters
def _is_auxiliary_entity(rec: EntityRecord) -> str | None:
    """Return auxiliary exclusion reason if entity is a non-primary helper/fake light/noise."""
    txt = f"{rec.name} {rec.raw_name} {rec.entity_id}"
    if rec.domain == "remote":
        return "auxiliary_remote"
    if rec.domain == "light":
        if _INDICATOR_LIGHT_RE.search(txt):
            return "auxiliary_indicator_light"
        if _OCCUPANCY_LIGHT_RE.search(f"{rec.model} {rec.device_name} {rec.name} {rec.entity_id}"):
            return "occupancy_fake_light"
    if rec.domain == "switch":
        if _AUX_SWITCH_RE.search(txt):
            return "auxiliary_setting_switch"
        if rec.model and "camera" in rec.model.lower():
            return "auxiliary_camera_switch"
    return None
def _media_exclusion_reason(rec: EntityRecord, target: str, options: CurateOptions) -> str | None:
    if rec.domain != "media_player":
        return None
    if rec.platform == "music_assistant":
        return "duplicate_music_assistant_player"
    mfr = rec.manufacturer.lower()
    if rec.platform == "apple_tv" or mfr == "apple":
        if target == "homekit":
            return "native_homekit_media"
        return None if options.include_media_players else "redundant_media_player"
    if rec.platform == "cast":
        if target == "google_assistant":
            return "native_google_media"
        return None if (options.include_media_players and rec.area_id) else "unassigned_or_redundant_media"
    return None if options.include_media_players else "media_player_opt_in"
def curate_entities(
    hass: Any,
    options: CurateOptions,
    room_mapping_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Run the unified Layer 2 curation engine and return categorized decisions + metadata."""
    records = _collect_entity_records(hass)
    light_to_switch, switch_to_light = build_switch_as_x_maps(hass)
    clusters = _assign_clusters(records, light_to_switch)
    light_groups = _discover_light_groups(hass, records, switch_to_light)

    # First pass: hard block + cluster-level primary election
    active_by_cluster: dict[str, list[EntityRecord]] = {}
    for cid, members in clusters.items():
        # Propagate shared area_id within cross-integration merged cluster if one side lacks area
        cluster_areas = [m.area_id for m in members if m.area_id]
        cluster_ha_names = [m.ha_area_name for m in members if m.ha_area_name]
        if cluster_areas:
            for m in members:
                if not m.area_id:
                    m.area_id = cluster_areas[0]
                    m.ha_area_name = cluster_ha_names[0] if cluster_ha_names else cluster_areas[0]

        for m in members:
            blk = is_blocked_by_registry(m)
            if blk is not None:
                m.decision = "exclude"
                m.reason = blk
                continue
            active_by_cluster.setdefault(cid, []).append(m)

    # Second pass: elect primary control(s) inside each cluster
    cluster_primary_domains: dict[str, set[str]] = {}
    for cid, members in active_by_cluster.items():
        # Controllable entities first; track primary appliance domains
        controllables = [m for m in members if m.domain in CONTROLLABLE_DOMAINS]
        if not controllables:
            continue

        # Identify whether cluster has a higher-level appliance domain (>= fan/cover/climate/water_heater/humidifier/vacuum)
        high_domains = {m.domain for m in controllables if DOMAIN_PRIORITY.get(m.domain, 0) >= 75}
        has_light = any(
            m.domain == "light" and _aux is None
            for m in controllables
            if (_aux := _is_auxiliary_entity(m)) is None
        )
        cluster_primary_domains[cid] = {m.domain for m in controllables}

        # Deduplicate duplicate cross-integration switches (e.g. home_connect + unihome Bosch)
        real_switches: list[EntityRecord] = []
        for m in controllables:
            aux = _is_auxiliary_entity(m)
            if aux is not None:
                m.decision = "exclude"
                m.reason = aux
                continue

            if m.domain in SECURITY_DOMAINS and not options.include_security_domains:
                m.decision = "exclude"
                m.reason = "security_opt_in"
                m.flags.append("security_opt_in")
                m.advisory = "安全敏感实体（门锁/安防）默认不自动暴露，需手动勾选并按需走独立模式。"
                continue

            if m.domain == "camera" and not options.include_cameras:
                m.decision = "exclude"
                if options.target == "homekit":
                    m.reason = "camera_needs_accessory_mode"
                    m.advisory = "摄像头需走 HomeKit 独立 Accessory Mode（且原生 G2H 已支持 HomeKit 直连），默认不混入 Bridge。"
                else:
                    m.reason = "camera_opt_in"
                    m.advisory = "摄像头默认不自动推给语音生态，可按需手动勾选。"
                m.flags.append("needs_accessory_mode")
                continue

            if m.domain == "media_player":
                m_reason = _media_exclusion_reason(m, options.target, options)
                if m_reason is not None:
                    m.decision = "exclude"
                    m.reason = m_reason
                    continue

            if m.domain == "switch":
                if m.entity_id in switch_to_light:
                    m.decision = "exclude"
                    m.reason = "wrapped_by_switch_as_x"
                    continue
                if high_domains:
                    m.decision = "exclude"
                    m.reason = "secondary_to_primary_domain"
                    continue
                if has_light and not _PLUG_RE.search(f"{m.name} {m.device_name} {m.model}"):
                    m.decision = "exclude"
                    m.reason = "secondary_to_primary_light"
                    continue
                if (
                    _APPLIANCE_POWER_RE.search(f"{m.model} {m.device_name} {m.name}")
                    and not _PLUG_RE.search(f"{m.device_name} {m.model}")
                    and not _CRITICAL_POWER_RE.search(f"{m.name} {m.raw_name} {m.device_name} {m.entity_id}")
                ):
                    real_switches.append(m)
                    continue

            # Keep non-auxiliary primary candidate
            m.decision = "include"
            m.reason = "primary_control"

        if real_switches:
            # Elect at most 1 switch (preferring unihome) for multi-integration appliance like Bosch dishwasher
            real_switches.sort(key=lambda r: (r.platform != "unihome", r.entity_id))
            keeper = real_switches[0]
            keeper.decision = "include"
            keeper.reason = "primary_control"
            for dup in real_switches[1:]:
                dup.decision = "exclude"
                dup.reason = "cross_integration_duplicate"
                dup.flags.append("cross_integration_duplicate")
            if not options.include_appliance_switches:
                keeper.decision = "exclude"
                keeper.reason = "appliance_power_switch"
                keeper.advisory = "大型家电单电源开关默认折叠，可在下方手动勾选加入。"

    # Resolve target mappings for primary controllables & track HomeKit linked/native companion sensors
    cluster_linked_eids: dict[str, set[str]] = {}
    cluster_covered_classes: dict[str, set[str]] = {}
    for cid, members in active_by_cluster.items():
        all_members = clusters.get(cid, members)
        linked_set: set[str] = set()
        covered_cls: set[str] = set()
        for m in members:
            if m.domain not in CONTROLLABLE_DOMAINS:
                continue
            rmap = resolve_ecosystem_mapping(m, all_members, options.target)
            m.mapping = rmap
            if not rmap.get("supported", True) and m.decision == "include":
                m.decision = "exclude"
                m.reason = str(rmap.get("unsupported_reason") or "unsupported_by_target")
                if "unsupported_by_target" not in m.flags:
                    m.flags.append("unsupported_by_target")
            if options.target == "homekit" and m.decision == "include":
                linked_set.update(str(v) for v in (rmap.get("linked_sensors") or {}).values() if v)
                covered_cls.update(str(c) for c in (rmap.get("natively_covered_sensor_classes") or ()))
        cluster_linked_eids[cid] = linked_set
        cluster_covered_classes[cid] = covered_cls

    # Third pass: process sensors & binary_sensors + target capability checks & HomeKit linked folding
    safety_classes = SAFETY_BINARY_CLASSES_BY_TARGET.get(options.target, SAFETY_BINARY_CLASSES)
    climate_classes = CLIMATE_SENSOR_CLASSES_BY_TARGET.get(options.target, CLIMATE_SENSOR_CLASSES)
    for cid, members in active_by_cluster.items():
        all_members = clusters.get(cid, members)
        p_domains = cluster_primary_domains.get(cid, set())
        has_hk_linked = options.target == "homekit" and bool(p_domains & HOMEKIT_LINKED_PRIMARY_DOMAINS)
        linked_eids = cluster_linked_eids.get(cid, set())
        covered_cls = cluster_covered_classes.get(cid, set())
        for m in members:
            if m.domain in CONTROLLABLE_DOMAINS:
                continue
            rmap = resolve_ecosystem_mapping(m, all_members, options.target)
            m.mapping = rmap
            s_txt = f"{m.entity_id} {m.name} {m.raw_name} {m.device_name} {m.model}"
            if m.domain in ("sensor", "binary_sensor"):
                if m.platform in _NON_HARDWARE_SENSOR_PLATFORMS:
                    m.decision = "exclude"
                    m.reason = "non_home_hardware_platform"
                    continue
                if _APPLIANCE_INTERNAL_SENSOR_RE.search(s_txt):
                    m.decision = "exclude"
                    m.reason = "appliance_internal_sensor"
                    continue
                if (
                    _LOCK_DEVICE_RE.search(f"{m.model} {m.device_name}")
                    and m.device_class not in ("door", "lock", "battery", "battery_charging", "doorbell")
                    and m.state == "unknown"
                ):
                    m.decision = "exclude"
                    m.reason = "phantom_unreported_sensor"
                    continue
            if m.domain == "binary_sensor":
                if options.include_safety_sensors and m.device_class in safety_classes:
                    if m.device_class == "door" and _APPLIANCE_POWER_RE.search(f"{m.model} {m.device_name}"):
                        m.decision = "exclude"
                        m.reason = "appliance_internal_sensor"
                    elif options.target == "homekit" and (
                        m.entity_id in linked_eids
                        or (has_hk_linked and m.device_class in ("motion", "occupancy") and (not covered_cls or m.device_class in covered_cls))
                    ):
                        m.decision = "exclude"
                        m.reason = "folded_by_homekit_linked_sensor"
                    elif not rmap.get("supported", True):
                        m.decision = "exclude"
                        m.reason = str(rmap.get("unsupported_reason") or "unsupported_by_target")
                        if "unsupported_by_target" not in m.flags:
                            m.flags.append("unsupported_by_target")
                    else:
                        m.decision = "include"
                        m.reason = "safety_sensor_pack"
                else:
                    m.decision = "exclude"
                    m.reason = (
                        str(rmap.get("unsupported_reason") or "sensor_not_selected")
                        if (options.include_safety_sensors and not rmap.get("supported", True))
                        else "sensor_not_selected"
                    )
            elif m.domain == "sensor":
                if options.include_climate_sensors and m.device_class in climate_classes:
                    if options.target == "homekit" and (
                        m.entity_id in linked_eids
                        or (has_hk_linked and m.device_class in covered_cls)
                    ):
                        m.decision = "exclude"
                        m.reason = "folded_by_homekit_linked_sensor"
                    elif not rmap.get("supported", True):
                        m.decision = "exclude"
                        m.reason = str(rmap.get("unsupported_reason") or "unsupported_by_target")
                        if "unsupported_by_target" not in m.flags:
                            m.flags.append("unsupported_by_target")
                    else:
                        m.decision = "include"
                        m.reason = "climate_sensor_pack"
                else:
                    m.decision = "exclude"
                    m.reason = (
                        str(rmap.get("unsupported_reason") or "sensor_not_selected")
                        if (options.include_climate_sensors and not rmap.get("supported", True))
                        else "sensor_not_selected"
                    )
            else:
                m.decision = "exclude"
                m.reason = "non_primary_domain"

    # Fourth pass: light_group_policy deduplication
    if light_groups:
        policy = options.light_group_policy
        for group_eid, member_eids in sorted(light_groups.items()):
            g_rec = records.get(group_eid)
            if g_rec is None or is_blocked_by_registry(g_rec):
                continue
            if policy == "prefer_individual":
                g_rec.decision = "exclude"
                g_rec.reason = "light_group_prefer_individual"
                g_rec.flags.append("light_group_overlap")
            elif policy == "prefer_group":
                g_rec.decision = "include"
                g_rec.reason = "light_group_primary"
                for meid in member_eids:
                    mrec = records.get(meid)
                    if mrec is not None and mrec.decision == "include":
                        mrec.decision = "exclude"
                        mrec.reason = "light_group_prefer_group"
                        mrec.flags.append("light_group_overlap")
            else:  # keep_both
                g_rec.flags.append("light_group_overlap")
                for meid in member_eids:
                    mrec = records.get(meid)
                    if mrec is not None and "light_group_overlap" not in mrec.flags:
                        mrec.flags.append("light_group_overlap")

    # Fifth pass: critical_power_guard, device_class/switch_as_x advisories, room mapping & aliases
    included: list[EntityRecord] = []
    excluded: list[EntityRecord] = []
    critical_power_items: list[dict[str, Any]] = []
    device_class_warnings: list[dict[str, Any]] = []
    switch_as_x_warnings: list[dict[str, Any]] = []

    for rec in sorted(records.values(), key=lambda r: (r.domain, r.entity_id)):
        mapped_room, room_policy = resolve_target_room(
            rec.area_id, rec.ha_area_name, room_mapping_by_id, options.target
        )
        eff_policy = options.name_prefix_policy or room_policy
        rec.target_room = mapped_room
        rec.clean_name = clean_entity_name(
            rec.name,
            rec.ha_area_name,
            mapped_room,
            policy=eff_policy,
            target=options.target,
        )
        rec.aliases = generate_voice_aliases(
            rec.clean_name,
            rec.ha_area_name,
            mapped_room,
            bilingual=options.bilingual_aliases,
            existing_aliases=rec.existing_aliases,
        )

        # Critical load guard on any switch (even if excluded by another reason, surface flag when relevant)
        crit_txt = f"{rec.name} {rec.raw_name} {rec.device_name} {rec.entity_id}"
        if rec.domain == "switch" and rec.reason not in ("disabled", "hidden", "entity_category", "auxiliary_setting_switch"):
            if _CRITICAL_POWER_RE.search(crit_txt):
                rec.risk_level = "high"
                if "critical_power" not in rec.flags:
                    rec.flags.append("critical_power")
                rec.advisory = "高危常电负载保护：默认不暴露以防语音或「关闭全部」误断电。"
                critical_power_items.append({
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "area": rec.ha_area_name,
                    "guarded": bool(options.critical_power_guard),
                })
                if options.critical_power_guard and rec.decision == "include":
                    rec.decision = "exclude"
                    rec.reason = "critical_power_guard"

        # Advisories for plug switches, general device_class fixes, & convertible switch lights
        if rec.reason not in ("disabled", "hidden", "entity_category", "auxiliary_setting_switch"):
            if not rec.mapping:
                rec.mapping = resolve_ecosystem_mapping(rec, clusters.get(rec.cluster_id, (rec,)), options.target)
            cfg_type = str(rec.mapping.get("config_type") or "").strip()
            sw_txt = f"{rec.name} {rec.raw_name} {rec.device_name} {rec.model} {rec.entity_id}"
            is_plug = rec.domain == "switch" and _PLUG_RE.search(sw_txt)
            if cfg_type:
                rec.recommended_type = cfg_type
            elif is_plug:
                rec.recommended_type = "outlet"

            dc_fix = str(rec.mapping.get("device_class_fix") or ("outlet" if is_plug else "")).strip()
            if rec.decision == "include" and dc_fix and rec.device_class != dc_fix:
                if dc_fix == "outlet":
                    rec.flags.append("missing_outlet_device_class")
                    rec.advisory = "插座实体未设置 device_class: outlet（Google Home 强依赖此属性识别为插座）。"
                else:
                    rec.flags.append(f"missing_{dc_fix}_device_class")
                    rec.advisory = f"建议补充 device_class: {dc_fix} 以获得准确生态图标与语义。"
                device_class_warnings.append({
                    "entity_id": rec.entity_id,
                    "name": rec.clean_name or rec.name,
                    "area": rec.ha_area_name,
                    "current_device_class": rec.device_class or "none",
                    "recommended_device_class": dc_fix,
                })
            elif rec.domain == "switch" and rec.decision == "include" and _LIGHT_NAME_RE.search(sw_txt) and not _NON_LIGHT_NAME_RE.search(sw_txt):
                rec.flags.append("switch_light_needs_switch_as_x")
                rec.advisory = "照明负载仍以 switch 暴露，建议在 UniHome 中开启原生「作为灯光暴露 (expose_as_light)」直接转为 light。"
                switch_as_x_warnings.append({
                    "entity_id": rec.entity_id,
                    "name": rec.clean_name or rec.name,
                    "area": rec.ha_area_name,
                })

        if rec.decision == "include" and not rec.area_id and rec.domain in CONTROLLABLE_DOMAINS:
            rec.flags.append("unassigned_area")

        if rec.decision == "include":
            included.append(rec)
        else:
            excluded.append(rec)

    by_reason: dict[str, int] = {}
    for r in excluded:
        by_reason[r.reason] = by_reason.get(r.reason, 0) + 1

    by_domain_in: dict[str, int] = {}
    for r in included:
        by_domain_in[r.domain] = by_domain_in.get(r.domain, 0) + 1

    return {
        "records": records,
        "included": included,
        "excluded": excluded,
        "critical_power_items": critical_power_items,
        "device_class_warnings": device_class_warnings,
        "switch_as_x_warnings": switch_as_x_warnings,
        "counts": {
            "total_records": len(records),
            "included": len(included),
            "excluded": len(excluded),
            "by_domain": dict(sorted(by_domain_in.items())),
            "excluded_by_reason": dict(sorted(by_reason.items())),
        },
    }
