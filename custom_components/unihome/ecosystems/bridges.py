"""On-demand introspection & actions for HomeKit Bridges, Matter Bridge, and HA Assistant Exposure.

Zero startup overhead: no background timers, sockets, or listeners are created.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import logging
from typing import Any

from unihome.platforms.matter_bridge import BridgeFilter, build_filter_preview

from .._util import iter_device_entries, iter_entity_entries
from .matter_bridge import _area_name_map, _collect_ha_entities, _entity_category_str, matter_bridge_manager

_LOG = logging.getLogger(__name__)

HOMEKIT_MAX_ACCESSORIES = 150
KNOWN_EXPOSURE_ASSISTANTS: tuple[str, ...] = (
    "cloud.google_assistant",
    "cloud.alexa",
    "conversation",
)
_SAFE_PRIMARY_DOMAINS = frozenset({
    "light",
    "switch",
    "climate",
    "cover",
    "fan",
    "humidifier",
    "vacuum",
    "media_player",
    "valve",
})
_NEVER_AUTO_EXPOSE_DOMAINS = frozenset({
    "lock",
    "alarm_control_panel",
})
_TV_MEDIA_CLASSES = frozenset({"tv", "receiver", "projector"})


def _state_needs_accessory_mode(state: Any) -> bool:
    """Return True when an entity state requires HomeKit accessory mode."""
    if state is None:
        return False
    try:
        from homeassistant.components.homekit.util import state_needs_accessory_mode

        return bool(state_needs_accessory_mode(state))
    except Exception:
        pass
    eid = str(getattr(state, "entity_id", "") or "")
    dom = str(getattr(state, "domain", "") or (eid.split(".", 1)[0] if "." in eid else "")).lower()
    if dom in ("camera", "lock"):
        return True
    attrs = getattr(state, "attributes", None)
    attrs_map = attrs if isinstance(attrs, Mapping) else {}
    if dom == "media_player":
        dc = str(attrs_map.get("device_class") or "").strip().lower()
        return dc in _TV_MEDIA_CLASSES
    if dom == "remote":
        try:
            sf = int(attrs_map.get("supported_features") or 0)
        except (TypeError, ValueError):
            sf = 0
        return bool(sf & 4)
    return False


def _decode_pincode(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace").strip()
    return str(raw or "").strip()


def _safe_int(val: Any, default: int) -> int:
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _entry_loaded(entry: Any) -> bool:
    state = getattr(entry, "state", None)
    name = getattr(state, "name", None)
    if isinstance(name, str):
        return name == "LOADED"
    return str(state or "").lower() == "loaded"


def _extract_homekit_obj(entry: Any) -> Any:
    rt_data = getattr(entry, "runtime_data", None)
    if rt_data is None:
        return None
    if hasattr(rt_data, "homekit"):
        return getattr(rt_data, "homekit", None)
    if isinstance(rt_data, Mapping):
        return rt_data.get("homekit")
    return rt_data if hasattr(rt_data, "driver") or hasattr(rt_data, "bridge") else None


def _resolve_filter_entity_ids(hass: Any, hk: Any, options: Mapping[str, Any]) -> list[str]:
    if hass is None or not hasattr(hass, "states"):
        return []
    flt_obj = getattr(hk, "_filter", None)
    filter_fn = None
    if flt_obj is not None:
        get_flt = getattr(flt_obj, "get_filter", None)
        if callable(get_flt):
            try:
                filter_fn = get_flt()
            except Exception:
                filter_fn = None
        elif callable(flt_obj):
            filter_fn = flt_obj
    if callable(filter_fn):
        try:
            return sorted(
                str(st.entity_id)
                for st in hass.states.async_all()
                if getattr(st, "entity_id", None) and filter_fn(st.entity_id)
            )
        except Exception:
            return []
    raw_flt = options.get("filter")
    if isinstance(raw_flt, Mapping):
        inc_eids = {str(x) for x in (raw_flt.get("include_entities") or ()) if str(x)}
        inc_doms = {str(x) for x in (raw_flt.get("include_domains") or ()) if str(x)}
        exc_eids = {str(x) for x in (raw_flt.get("exclude_entities") or ()) if str(x)}
        exc_doms = {str(x) for x in (raw_flt.get("exclude_domains") or ()) if str(x)}
        if inc_eids or inc_doms or exc_eids or exc_doms:
            matched: list[str] = []
            try:
                all_states = hass.states.async_all()
            except Exception:
                return []
            for st in all_states:
                eid = str(getattr(st, "entity_id", "") or "")
                if not eid or "." not in eid or eid in exc_eids:
                    continue
                dom = eid.split(".", 1)[0]
                if inc_eids or inc_doms:
                    if eid in inc_eids or dom in inc_doms:
                        matched.append(eid)
                elif dom not in exc_doms:
                    matched.append(eid)
            return sorted(matched)
    return []


def inspect_homekit_bridges(hass: Any) -> list[dict[str, Any]]:
    """Inspect configured HomeKit Bridge / Accessory entries safely with zero network I/O."""
    if hass is None or not hasattr(hass, "config_entries"):
        return []
    try:
        entries = list(hass.config_entries.async_entries("homekit") or ())
    except Exception:
        return []

    states_mgr = getattr(hass, "states", None)
    bridges: list[dict[str, Any]] = []
    for entry in entries:
        if getattr(entry, "source", None) == "ignore":
            continue
        data = getattr(entry, "data", None)
        data_map = data if isinstance(data, Mapping) else {}
        opts = getattr(entry, "options", None)
        opts_map = opts if isinstance(opts, Mapping) else {}
        hk = _extract_homekit_obj(entry)

        entry_id = str(getattr(entry, "entry_id", "") or "")
        title = str(getattr(entry, "title", "") or getattr(hk, "_entry_title", "") or "HomeKit")
        mode = str(
            getattr(hk, "_homekit_mode", None)
            or opts_map.get("mode")
            or data_map.get("mode")
            or "bridge"
        ).strip().lower()
        port = _safe_int(
            getattr(hk, "_port", None) if hk is not None else data_map.get("port"),
            21063,
        )

        driver = getattr(hk, "driver", None) if hk is not None else None
        dstate = getattr(driver, "state", None) if driver is not None else None
        paired = bool(getattr(dstate, "paired", False))
        raw_clients = getattr(dstate, "paired_clients", None)
        if isinstance(raw_clients, Mapping):
            paired_clients = [str(k) for k in raw_clients]
        elif isinstance(raw_clients, Iterable) and not isinstance(raw_clients, (str, bytes)):
            paired_clients = [str(x) for x in raw_clients]
        else:
            paired_clients = []

        entity_ids: list[str] = []
        bridge_obj = getattr(hk, "bridge", None) if hk is not None else None
        accessories = getattr(bridge_obj, "accessories", None) if bridge_obj is not None else None
        if isinstance(accessories, Mapping):
            entity_ids = sorted(
                {
                    str(getattr(acc, "entity_id", "") or "")
                    for acc in accessories.values()
                    if getattr(acc, "entity_id", None)
                }
            )
            acc_count = len(accessories)
        elif mode == "accessory" and driver is not None and getattr(driver, "accessory", None) is not None:
            single_eid = str(getattr(driver.accessory, "entity_id", "") or "")
            entity_ids = [single_eid] if single_eid else []
            acc_count = 1 if single_eid or driver.accessory is not None else 0
        else:
            entity_ids = _resolve_filter_entity_ids(hass, hk, opts_map)
            acc_count = 1 if (mode == "accessory" and entity_ids) else len(entity_ids)

        needs_accessory_mode: list[str] = []
        if states_mgr is not None and hasattr(states_mgr, "get"):
            for eid in entity_ids:
                st = states_mgr.get(eid)
                if st is not None and _state_needs_accessory_mode(st):
                    needs_accessory_mode.append(eid)

        xhm_uri = ""
        pincode = ""
        if not paired:
            pincode = _decode_pincode(getattr(dstate, "pincode", ""))
            drv_acc = getattr(driver, "accessory", None) if driver is not None else None
            xhm_attr = getattr(drv_acc, "xhm_uri", None) if drv_acc is not None else None
            if callable(xhm_attr):
                try:
                    xhm_uri = str(xhm_attr() or "")
                except Exception:
                    xhm_uri = ""
            elif xhm_attr:
                xhm_uri = str(xhm_attr)

        bridges.append(
            {
                "entry_id": entry_id,
                "title": title,
                "mode": mode,
                "port": port,
                "paired": paired,
                "paired_clients": paired_clients,
                "accessory_count": acc_count,
                "budget_pct": round((acc_count / float(HOMEKIT_MAX_ACCESSORIES)) * 100.0, 1),
                "entity_ids": entity_ids,
                "needs_accessory_mode": needs_accessory_mode,
                "xhm_uri": xhm_uri,
                "pincode": pincode,
                "disabled": getattr(entry, "disabled_by", None) is not None,
                "loaded": _entry_loaded(entry),
            }
        )
    return bridges


def _integration_entry_status(hass: Any, domain: str) -> dict[str, Any]:
    entries: list[Any] = []
    try:
        entries = [
            e
            for e in (hass.config_entries.async_entries(domain) or ())
            if getattr(e, "source", None) != "ignore"
        ]
    except Exception:
        entries = []
    return {
        "configured": bool(entries),
        "loaded": sum(1 for e in entries if _entry_loaded(e)),
        "disabled": sum(1 for e in entries if getattr(e, "disabled_by", None) is not None),
    }


def inspect_native_exposure(hass: Any) -> dict[str, Any]:
    """Inspect HA native exposed_entities, Nabu Casa cloud, google_assistant, and alexa status."""
    assistants_info: dict[str, dict[str, Any]] = {
        name: {"exposed_count": 0, "entity_ids": [], "sensitive_exposed": []}
        for name in KNOWN_EXPOSURE_ASSISTANTS
    }
    exposed_available = False
    if hass is not None:
        try:
            from homeassistant.components.homeassistant import exposed_entities as ee

            data = getattr(hass, "data", None)
            data_key = getattr(ee, "DATA_EXPOSED_ENTITIES", "homeassistant.exposed_entities")
            has_store = isinstance(data, Mapping) and data_key in data
            if has_store:
                exposed_available = True
                states_mgr = getattr(hass, "states", None)
                live_eids: list[str] = []
                if states_mgr is not None and hasattr(states_mgr, "async_all"):
                    live_eids = [
                        eid
                        for st in states_mgr.async_all()
                        if (eid := str(getattr(st, "entity_id", "") or ""))
                    ]
                for assistant in KNOWN_EXPOSURE_ASSISTANTS:
                    settings = ee.async_get_assistant_settings(hass, assistant)
                    eids: list[str] = []
                    if isinstance(settings, Mapping):
                        for eid, opts in settings.items():
                            if isinstance(opts, Mapping) and opts.get("should_expose") is True:
                                eids.append(str(eid))
                    # Also evaluate live states via async_should_expose when states exist
                    if live_eids:
                        seen = set(eids)
                        for eid in live_eids:
                            if eid in seen:
                                continue
                            try:
                                if ee.async_should_expose(hass, assistant, eid):
                                    seen.add(eid)
                                    eids.append(eid)
                            except Exception:
                                continue
                    eids.sort()
                    sensitive = [
                        eid
                        for eid in eids
                        if eid.split(".", 1)[0] in _NEVER_AUTO_EXPOSE_DOMAINS
                    ]
                    assistants_info[assistant] = {
                        "exposed_count": len(eids),
                        "entity_ids": eids,
                        "sensitive_exposed": sensitive,
                    }
        except Exception as err:
            _LOG.debug("exposed_entities inspection skipped: %s", err)

    cloud_status = _integration_entry_status(hass, "cloud") if hass is not None else {
        "configured": False,
        "loaded": 0,
        "disabled": 0,
    }
    cloud_obj = (getattr(hass, "data", None) or {}).get("cloud") if hass is not None else None
    cloud_status["logged_in"] = bool(getattr(cloud_obj, "is_logged_in", False)) if cloud_obj is not None else False

    ga_status = _integration_entry_status(hass, "google_assistant") if hass is not None else {
        "configured": False,
        "loaded": 0,
        "disabled": 0,
    }
    alexa_status = _integration_entry_status(hass, "alexa") if hass is not None else {
        "configured": False,
        "loaded": 0,
        "disabled": 0,
    }
    svcs = getattr(hass, "services", None) if hass is not None else None
    ga_status["request_sync_service"] = bool(
        svcs is not None and hasattr(svcs, "has_service") and svcs.has_service("google_assistant", "request_sync")
    )
    alexa_status["smart_home_configured"] = alexa_status["configured"]

    return {
        "exposed_entities_available": exposed_available,
        "assistants": assistants_info,
        "cloud": cloud_status,
        "google_assistant": ga_status,
        "alexa": alexa_status,
    }


def detect_cross_bridge_overlaps(
    hass: Any,
    homekit_bridges: Sequence[Mapping[str, Any]],
    matter_bridge_summary: Mapping[str, Any] | None = None,
    *,
    matter_entity_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Detect duplicate Apple Home / Matter entity exposure across HomeKit & Matter bridges."""
    hk_by_eid: dict[str, list[str]] = {}
    for br in homekit_bridges:
        label = f"homekit:{br.get('title') or br.get('entry_id') or 'bridge'}"
        for eid in br.get("entity_ids") or ():
            s = str(eid or "").strip()
            if s:
                hk_by_eid.setdefault(s, []).append(label)

    mb_eids: set[str] = set()
    if matter_entity_ids is not None:
        mb_eids = {str(x).strip() for x in matter_entity_ids if str(x).strip()}
    elif isinstance(matter_bridge_summary, Mapping):
        mb_cfg = matter_bridge_summary.get("config")
        if isinstance(mb_cfg, Mapping) and mb_cfg.get("enabled"):
            flt = BridgeFilter.from_mapping(mb_cfg.get("filter") if isinstance(mb_cfg.get("filter"), Mapping) else None)
            snaps = _collect_ha_entities(hass, flt)
            preview = build_filter_preview(snaps, flt, sample_limit=2000)
            for ep in preview.get("endpoints") or ():
                eid = str(ep.get("entity_id") or "").strip()
                if eid:
                    mb_eids.add(eid)

    states_mgr = getattr(hass, "states", None) if hass is not None else None
    overlaps: list[dict[str, Any]] = []
    for eid in sorted(hk_by_eid):
        sources = list(hk_by_eid[eid])
        in_matter = eid in mb_eids
        if in_matter:
            sources.append("matter_bridge")
        if not in_matter and len(hk_by_eid[eid]) <= 1:
            continue
        st = states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None
        attrs = getattr(st, "attributes", None) if st is not None else None
        name = str(attrs.get("friendly_name") or eid) if isinstance(attrs, Mapping) else eid
        overlaps.append(
            {
                "entity_id": eid,
                "name": name,
                "domain": eid.split(".", 1)[0] if "." in eid else "",
                "bridges": sources,
                "warning": (
                    "duplicate_apple_home_tile"
                    if in_matter
                    else "duplicate_homekit_bridge_tile"
                ),
            }
        )
    return overlaps


def _entity_area_lookup(hass: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(entity_id -> area_id, area_id -> area_name)``."""
    area_names = _area_name_map(hass)
    ent_area: dict[str, str] = {}
    dev_area: dict[str, str] = {}
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        dev_reg = dr.async_get(hass)
        for dev in iter_device_entries(dev_reg):
            did = str(getattr(dev, "id", "") or "").strip()
            aid = str(getattr(dev, "area_id", "") or "").strip()
            if did and aid:
                dev_area[did] = aid
        ent_reg = er.async_get(hass)
        for ent in iter_entity_entries(ent_reg):
            eid = str(getattr(ent, "entity_id", "") or "").strip()
            did = str(getattr(ent, "device_id", "") or "").strip()
            aid = str(getattr(ent, "area_id", "") or "").strip() or dev_area.get(did, "")
            if eid and aid:
                ent_area[eid] = aid
    except Exception:
        pass
    return ent_area, area_names


async def async_homekit_action(
    hass: Any,
    action: str,
    *,
    entry_id: str = "",
    entity_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Execute a HomeKit bridge action: ``reset_accessory`` or ``setup_sheet``."""
    act = str(action or "").strip().lower()
    if act == "reset_accessory":
        clean_eids = [str(x).strip() for x in (entity_ids or ()) if str(x).strip()]
        if not clean_eids:
            raise ValueError("entity_ids is required for reset_accessory")
        svcs = getattr(hass, "services", None)
        if svcs is None or not hasattr(svcs, "has_service") or not svcs.has_service("homekit", "reset_accessory"):
            raise ValueError("homekit.reset_accessory service is not available")
        await svcs.async_call("homekit", "reset_accessory", {"entity_id": clean_eids}, blocking=True)
        return {"ok": True, "action": "reset_accessory", "entity_ids": clean_eids}

    if act == "setup_sheet":
        bridges = inspect_homekit_bridges(hass)
        if entry_id:
            bridges = [b for b in bridges if b["entry_id"] == entry_id]
        ent_area, area_names = _entity_area_lookup(hass)
        states_mgr = getattr(hass, "states", None)
        by_area: dict[str, dict[str, Any]] = {}
        seen_eids: set[str] = set()
        for br in bridges:
            need_acc_set = set(br.get("needs_accessory_mode") or ())
            for eid in br.get("entity_ids") or ():
                if eid in seen_eids:
                    continue
                seen_eids.add(eid)
                aid = ent_area.get(eid, "")
                aname = area_names.get(aid, aid) if aid else "Unassigned"
                st = states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None
                attrs = getattr(st, "attributes", None) if st is not None else None
                fname = str(attrs.get("friendly_name") or eid) if isinstance(attrs, Mapping) else eid
                bucket = by_area.setdefault(
                    aid,
                    {"area_id": aid, "area_name": aname, "entities": []},
                )
                bucket["entities"].append(
                    {
                        "entity_id": eid,
                        "name": fname,
                        "domain": eid.split(".", 1)[0] if "." in eid else "",
                        "bridge_entry_id": br["entry_id"],
                        "bridge_title": br["title"],
                        "needs_accessory_mode": eid in need_acc_set,
                    }
                )
        rooms = sorted(
            by_area.values(),
            key=lambda r: (r["area_id"] == "", r["area_name"].lower()),
        )
        for room in rooms:
            room["entities"].sort(key=lambda item: item["entity_id"])
        return {
            "ok": True,
            "action": "setup_sheet",
            "bridges": bridges,
            "rooms": rooms,
            "total_entities": len(seen_eids),
        }

    raise ValueError(f"unsupported homekit action: {action}")


async def async_apply_exposure_preset(
    hass: Any,
    *,
    preset: str = "unihome_primary_safe",
    assistants: Sequence[str] | None = None,
    entry_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Apply a safe HA assistant exposure preset without auto-exposing locks/alarms/config."""
    preset_key = str(preset or "unihome_primary_safe").strip().lower()
    if preset_key != "unihome_primary_safe":
        raise ValueError(f"unsupported exposure preset: {preset}")

    target_assistants = tuple(
        str(a).strip() for a in (assistants if assistants is not None else ("cloud.google_assistant",)) if str(a).strip()
    )
    if not target_assistants:
        raise ValueError("at least one assistant is required")
    for assistant in target_assistants:
        if assistant not in KNOWN_EXPOSURE_ASSISTANTS:
            raise ValueError(f"unsupported assistant: {assistant}")

    ent_meta: dict[str, Any] = {}
    has_unihome_entries = False
    try:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
        for ent in iter_entity_entries(ent_reg):
            eid = str(getattr(ent, "entity_id", "") or "").strip()
            if not eid:
                continue
            ent_meta[eid] = ent
            if getattr(ent, "platform", None) == "unihome":
                has_unihome_entries = True
    except Exception:
        pass

    states_mgr = getattr(hass, "states", None)
    all_states = list(states_mgr.async_all()) if states_mgr is not None and hasattr(states_mgr, "async_all") else []

    candidates: list[str] = []
    skipped: list[dict[str, str]] = []
    for st in all_states:
        eid = str(getattr(st, "entity_id", "") or "").strip()
        if not eid or "." not in eid:
            continue
        dom = eid.split(".", 1)[0].lower()
        ent = ent_meta.get(eid)
        if ent is not None:
            if entry_id and getattr(ent, "config_entry_id", None) != entry_id:
                continue
            if has_unihome_entries and getattr(ent, "platform", None) != "unihome":
                continue
            if getattr(ent, "disabled_by", None) is not None:
                skipped.append({"entity_id": eid, "reason": "disabled"})
                continue
            if getattr(ent, "hidden_by", None) is not None:
                skipped.append({"entity_id": eid, "reason": "hidden"})
                continue
            if _entity_category_str(getattr(ent, "entity_category", None)) in ("config", "diagnostic"):
                skipped.append({"entity_id": eid, "reason": "entity_category"})
                continue
        if dom in _NEVER_AUTO_EXPOSE_DOMAINS:
            skipped.append({"entity_id": eid, "reason": "security_domain"})
            continue
        if dom not in _SAFE_PRIMARY_DOMAINS:
            skipped.append({"entity_id": eid, "reason": "non_primary_domain"})
            continue
        if str(getattr(st, "state", "") or "").strip().lower() == "unavailable":
            skipped.append({"entity_id": eid, "reason": "unavailable"})
            continue
        candidates.append(eid)

    candidates.sort()
    if not dry_run and candidates:
        try:
            from homeassistant.components.homeassistant import exposed_entities as ee

            data = getattr(hass, "data", None)
            data_key = getattr(ee, "DATA_EXPOSED_ENTITIES", "homeassistant.exposed_entities")
            if not isinstance(data, Mapping) or data_key not in data:
                return {
                    "ok": False,
                    "reason": "exposed_entities_unavailable",
                    "preset": preset_key,
                    "dry_run": dry_run,
                    "assistants": list(target_assistants),
                    "exposed": [],
                    "skipped": skipped,
                    "counts": {"exposed": 0, "skipped": len(skipped)},
                }
            for assistant in target_assistants:
                for eid in candidates:
                    ee.async_expose_entity(hass, assistant, eid, True)
        except Exception as err:
            _LOG.debug("exposed_entities apply failed: %s", err)
            return {
                "ok": False,
                "reason": str(err) or type(err).__name__,
                "preset": preset_key,
                "dry_run": dry_run,
                "assistants": list(target_assistants),
                "exposed": [],
                "skipped": skipped,
                "counts": {"exposed": 0, "skipped": len(skipped)},
            }

    return {
        "ok": True,
        "preset": preset_key,
        "dry_run": dry_run,
        "assistants": list(target_assistants),
        "exposed": candidates,
        "skipped": skipped,
        "counts": {"exposed": len(candidates), "skipped": len(skipped)},
    }


def bridges_summary(hass: Any, entry: Any = None) -> dict[str, Any]:
    """Build synchronous, zero-network summary of HomeKit Bridges & HA exposure for payload."""
    hk_bridges = inspect_homekit_bridges(hass)
    exposure = inspect_native_exposure(hass)
    overlaps = detect_cross_bridge_overlaps(hass, hk_bridges)
    return {
        "homekit": {
            "count": len(hk_bridges),
            "paired": sum(1 for b in hk_bridges if b["paired"]),
            "total_accessories": sum(int(b["accessory_count"]) for b in hk_bridges),
            "over_budget": any(b["accessory_count"] >= HOMEKIT_MAX_ACCESSORIES for b in hk_bridges),
            "bridges": hk_bridges,
        },
        "exposure": exposure,
        "overlap_count": len(overlaps),
    }


async def async_bridge_overview(hass: Any, entry: Any = None) -> dict[str, Any]:
    """Return full bridge overview: HomeKit Bridges, Matter Bridge, HA Exposure, and Overlaps."""
    hk_bridges = inspect_homekit_bridges(hass)
    mb_summary = await matter_bridge_manager(hass, entry).async_summary(include_pairing_svg=True)
    exposure = inspect_native_exposure(hass)
    overlaps = detect_cross_bridge_overlaps(hass, hk_bridges, mb_summary)
    return {
        "homekit": {
            "count": len(hk_bridges),
            "paired": sum(1 for b in hk_bridges if b["paired"]),
            "total_accessories": sum(int(b["accessory_count"]) for b in hk_bridges),
            "over_budget": any(b["accessory_count"] >= HOMEKIT_MAX_ACCESSORIES for b in hk_bridges),
            "bridges": hk_bridges,
        },
        "matter_bridge": mb_summary,
        "exposure": exposure,
        "overlaps": overlaps,
        "overlap_count": len(overlaps),
    }


__all__ = [
    "HOMEKIT_MAX_ACCESSORIES",
    "KNOWN_EXPOSURE_ASSISTANTS",
    "async_apply_exposure_preset",
    "async_bridge_overview",
    "async_homekit_action",
    "bridges_summary",
    "detect_cross_bridge_overlaps",
    "inspect_homekit_bridges",
    "inspect_native_exposure",
]
