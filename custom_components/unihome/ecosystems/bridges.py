"""On-demand introspection & actions for HomeKit Bridges, Matter Bridge, and HA Assistant Exposure.

Zero startup overhead: no background timers, sockets, or listeners are created.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import logging
from typing import Any

from .._util import enum_str, iter_device_entries, iter_entity_entries, safe_int as _safe_int
from .matter_bridge import (
    _area_name_map,
    matter_bridge_manager,
    matter_bridge_summary,
)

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
        except (TypeError, ValueError, OverflowError):
            sf = 0
        return bool(sf & 4)
    return False


def _decode_pincode(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace").strip()
    return str(raw or "").strip()


def _entry_loaded(entry: Any) -> bool:
    state = getattr(entry, "state", None)
    name = getattr(state, "name", None)
    if isinstance(name, str):
        return name == "LOADED"
    return str(state or "").lower() == "loaded"


_HK_STORAGE_PAIRED_CACHE: dict[str, tuple[int, list[str]]] = {}


def _unwrap_hk_candidate(cand: Any) -> Any:
    if cand is None:
        return None
    if hasattr(cand, "driver") or hasattr(cand, "bridge"):
        return cand
    if hasattr(cand, "homekit"):
        inner = getattr(cand, "homekit", None)
        if inner is not None:
            return inner
    if isinstance(cand, Mapping):
        inner = cand.get("homekit")
        if inner is not None:
            return inner
        for val in cand.values():
            if hasattr(val, "driver") or hasattr(val, "bridge"):
                return val
    for attr in getattr(cand, "__dict__", {}).values():
        if hasattr(attr, "driver") or hasattr(attr, "bridge"):
            return attr
    return None


def _extract_homekit_obj(entry: Any, hass: Any = None) -> Any:
    hit = _unwrap_hk_candidate(getattr(entry, "runtime_data", None))
    if hit is not None:
        return hit
    entry_id = str(getattr(entry, "entry_id", "") or "")
    hass_data = getattr(hass, "data", None) if hass is not None else None
    if isinstance(hass_data, Mapping):
        hk_dom = hass_data.get("homekit")
        if isinstance(hk_dom, Mapping):
            if entry_id and entry_id in hk_dom:
                hit = _unwrap_hk_candidate(hk_dom.get(entry_id))
                if hit is not None:
                    return hit
            for val in hk_dom.values():
                unwrapped = _unwrap_hk_candidate(val)
                if unwrapped is not None and (
                    not entry_id
                    or str(getattr(unwrapped, "_entry_id", "") or "") == entry_id
                    or str(getattr(getattr(unwrapped, "config_entry", None), "entry_id", "") or "") == entry_id
                ):
                    return unwrapped
    return None


def warm_homekit_storage_paired_cache(hass: Any) -> None:
    """Populate ``_HK_STORAGE_PAIRED_CACHE`` from ``.storage/homekit.<entry_id>.state`` off-loop."""
    if hass is None:
        return
    try:
        from ..bridges._common import read_json_file
        from ..bridges.hap_storage import (
            _normalize_paired_clients,
            _strip_ha_storage_wrapper,
            resolve_storage_dir,
        )

        storage_dir = resolve_storage_dir(hass)
        if not storage_dir.is_dir():
            return
        for p in storage_dir.glob("homekit.*.state"):
            parts = p.name.split(".")
            if len(parts) != 3 or parts[0] != "homekit" or parts[2] != "state":
                continue
            eid = parts[1]
            try:
                mtime_ns = p.stat().st_mtime_ns
            except OSError:
                continue
            cached = _HK_STORAGE_PAIRED_CACHE.get(eid)
            if cached is not None and cached[0] == mtime_ns:
                continue
            raw = _strip_ha_storage_wrapper(read_json_file(p, dict_only=True))
            clients = _normalize_paired_clients(raw.get("paired_clients"))
            if not clients and isinstance(raw.get("client_properties"), Mapping):
                clients = {str(k): "1" for k in raw["client_properties"] if str(k).strip()}
            _HK_STORAGE_PAIRED_CACHE[eid] = (mtime_ns, sorted(clients))
    except Exception:
        return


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
        hk = _extract_homekit_obj(entry, hass)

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
        raw_clients = getattr(dstate, "paired_clients", None)
        if not raw_clients:
            raw_clients = getattr(dstate, "client_properties", None)
        if isinstance(raw_clients, Mapping):
            paired_clients = [str(k) for k in raw_clients if str(k).strip()]
        elif isinstance(raw_clients, Iterable) and not isinstance(raw_clients, (str, bytes)):
            paired_clients = [str(x) for x in raw_clients if str(x).strip()]
        else:
            paired_clients = []
        paired = bool(getattr(dstate, "paired", False)) or bool(paired_clients)
        if not paired and entry_id in _HK_STORAGE_PAIRED_CACHE:
            cached_clients = _HK_STORAGE_PAIRED_CACHE[entry_id][1]
            if cached_clients:
                paired_clients = list(cached_clients)
                paired = True
        if not paired:
            hass_data = getattr(hass, "data", None)
            uh_dom = hass_data.get("unihome") if isinstance(hass_data, Mapping) else None
            if isinstance(uh_dom, Mapping):
                for val in uh_dom.values():
                    sc = getattr(val, "smartcore", None)
                    hap_mgr = getattr(sc, "hap", None) if sc is not None else None
                    if hap_mgr is None:
                        continue
                    try:
                        st_hap = hap_mgr.status()
                        backups = (getattr(hap_mgr, "_config", None) or {}).get("backups") or {}
                        hap_paired = int((st_hap.get("metrics") or {}).get("paired_clients_count") or 0)
                        if hap_paired > 0 and (
                            (entry_id and entry_id in backups)
                            or int(st_hap.get("port") or 0) == port
                        ):
                            paired = True
                            break
                    except Exception:
                        continue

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
    google_entity_ids: Iterable[str] | None = None,
    exposure: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Detect duplicate Apple Home / Google Home / Matter entity tiles across bridges."""
    from .curator.matter_adapter import detect_three_way_overlaps, resolve_matter_exposed_eids

    mb_eids: set[str]
    if matter_entity_ids is not None:
        mb_eids = {str(x).strip() for x in matter_entity_ids if str(x).strip()}
    else:
        mb_eids = resolve_matter_exposed_eids(hass, matter_summary=matter_bridge_summary)

    ga_eids: set[str]
    if google_entity_ids is not None:
        ga_eids = {str(x).strip() for x in google_entity_ids if str(x).strip()}
    elif isinstance(exposure, Mapping):
        ga_eids = {
            str(x).strip()
            for x in ((exposure.get("assistants") or {}).get("cloud.google_assistant", {}).get("entity_ids") or ())
            if str(x).strip()
        }
    else:
        ga_eids = set()

    return detect_three_way_overlaps(
        hass,
        homekit_bridges=homekit_bridges,
        google_eids=ga_eids,
        matter_eids=mb_eids,
    )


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
            if enum_str(getattr(ent, "entity_category", None)) in ("config", "diagnostic"):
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


def bridges_summary(
    hass: Any,
    entry: Any = None,
    *,
    matter_bridge: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build synchronous, zero-network summary of HomeKit Bridges & HA exposure for payload."""
    hk_bridges = inspect_homekit_bridges(hass)
    exposure = inspect_native_exposure(hass)
    mb_summary = matter_bridge_summary(hass, entry, cached_summary=matter_bridge)
    overlaps = detect_cross_bridge_overlaps(hass, hk_bridges, mb_summary, exposure=exposure)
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
        "overlap_count": len(overlaps),
    }


async def async_bridge_overview(hass: Any, entry: Any = None) -> dict[str, Any]:
    """Return full bridge overview: HomeKit Bridges, Matter Bridge, HA Exposure, Overlaps, and Drift."""
    from .._util import run_blocking
    from .curator import compute_bridge_drift

    await run_blocking(hass, warm_homekit_storage_paired_cache, hass)
    hk_bridges = inspect_homekit_bridges(hass)
    mb_summary = await matter_bridge_manager(hass, entry).async_summary(include_pairing_svg=True)
    exposure = inspect_native_exposure(hass)
    overlaps = detect_cross_bridge_overlaps(hass, hk_bridges, mb_summary, exposure=exposure)
    drift = compute_bridge_drift(hass, hk_bridges, entry=entry)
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
        "stale_in_filter": drift["stale_in_filter"],
        "new_recommended": drift["new_recommended"],
        "room_hygiene_summary": drift["room_hygiene_counts"],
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
