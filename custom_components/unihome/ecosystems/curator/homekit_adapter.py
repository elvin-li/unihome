"""Apple HomeKit Bridge curation adapter (zero-repair whitelist update, Setup Sheet, multi-bridge)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from unihome.net import jsonwire
from typing import Any

from ..bridges import HOMEKIT_MAX_ACCESSORIES, _state_needs_accessory_mode, inspect_homekit_bridges
from .engine import (
    CurateOptions,
    EntityRecord,
    clean_entity_name,
    curate_entities,
    is_blocked_by_registry,
)
from .mapping_rules import apply_user_overrides as _apply_user_overrides
from .room_mapping import build_room_mapping_with_prefs
from .store import CuratorStore, _clone_json

SAFE_BRIDGE_CAP = HOMEKIT_MAX_ACCESSORIES - 1  # Reserve 1 slot for the bridge accessory itself


def _find_homekit_entry(hass: Any, entry_id: str = "") -> Any:
    ce = getattr(hass, "config_entries", None)
    if ce is None or not hasattr(ce, "async_entries"):
        return None
    try:
        entries = [
            e
            for e in (ce.async_entries("homekit") or ())
            if getattr(e, "source", None) != "ignore"
        ]
    except Exception:
        return None
    if not entries:
        return None
    target_id = str(entry_id or "").strip()
    if target_id:
        for e in entries:
            if str(getattr(e, "entry_id", "") or "") == target_id:
                return e
        return None
    return entries[0]


def _resolve_current_homekit_eids(
    hass: Any,
    entry: Any,
    bridges: list[dict[str, Any]],
) -> list[str]:
    if entry is not None:
        eid_target = str(getattr(entry, "entry_id", "") or "")
        for br in bridges:
            if br.get("entry_id") == eid_target:
                return sorted({str(x).strip() for x in (br.get("entity_ids") or ()) if str(x).strip()})
    return []


def _stale_in_homekit_filter(
    entry: Any,
    records: Mapping[str, EntityRecord],
) -> list[dict[str, str]]:
    """Detect explicit filter entities that no longer exist or are blocked by registry."""
    if entry is None:
        return []
    opts = getattr(entry, "options", None)
    flt = opts.get("filter") if isinstance(opts, Mapping) else None
    if not isinstance(flt, Mapping):
        return []
    inc = [str(x).strip() for x in (flt.get("include_entities") or ()) if str(x).strip()]
    stale: list[dict[str, str]] = []
    for eid in inc:
        rec = records.get(eid)
        if rec is None:
            stale.append({"entity_id": eid, "reason": "missing"})
        else:
            blk = is_blocked_by_registry(rec)
            if blk is not None:
                stale.append({"entity_id": eid, "reason": blk})
    return stale


def _build_homekit_yaml_snippet(
    *,
    title: str,
    mode: str,
    entity_ids: Iterable[str],
    entity_config: Mapping[str, Mapping[str, Any]],
) -> str:
    lines = [
        "homekit:",
        f"  - name: {jsonwire.dumps_compact(title or 'HASS Bridge', ensure_ascii=False)}",
        f"    mode: {mode or 'bridge'}",
        "    filter:",
        "      include_entities:",
    ]
    for eid in sorted(entity_ids):
        lines.append(f"        - {eid}")
    if entity_config:
        lines.append("    entity_config:")
        for eid in sorted(entity_config):
            cfg = entity_config[eid]
            if not isinstance(cfg, Mapping) or not cfg:
                continue
            lines.append(f"      {eid}:")
            for k in sorted(cfg):
                v = cfg[k]
                if isinstance(v, (list, tuple)):
                    lines.append(f"        {k}: {jsonwire.dumps_compact(list(v), ensure_ascii=False)}")
                elif isinstance(v, bool):
                    lines.append(f"        {k}: {'true' if v else 'false'}")
                elif isinstance(v, str):
                    lines.append(f"        {k}: {jsonwire.dumps_compact(v, ensure_ascii=False)}")
                else:
                    lines.append(f"        {k}: {v}")
    return "\n".join(lines) + "\n"


_HOMEKIT_EXPLICIT_SWITCH_OR_FAN_TYPES = frozenset({
    "outlet",
    "valve",
    "faucet",
    "sprinkler",
    "shower",
    "air_purifier",
})


def _build_entity_config_updates(
    final_eids: Iterable[str],
    records: Mapping[str, EntityRecord],
    current_set: set[str],
    existing_entity_config: Mapping[str, Any],
    room_mapping_by_id: Mapping[str, Mapping[str, Any]],
    *,
    name_prefix_policy: str = "",
) -> tuple[dict[str, Any], list[str]]:
    merged = _clone_json(dict(existing_entity_config))
    type_changed: list[str] = []

    for eid in final_eids:
        rec = records.get(eid)
        if rec is None:
            continue
        cur_ec = dict(merged.get(eid) or {}) if isinstance(merged.get(eid), Mapping) else {}
        changed = False
        rmap = rec.mapping if isinstance(rec.mapping, Mapping) else {}
        cfg_type = str(rmap.get("config_type") or rec.recommended_type or "").strip()

        # Write type for switch (outlet/valve/faucet/sprinkler/shower) and fan (air_purifier);
        # preserve existing climate routing unless explicitly overridden in entity_config.
        if (
            (rec.domain == "switch" and cfg_type in ("outlet", "valve", "faucet", "sprinkler", "shower"))
            or (rec.domain == "fan" and cfg_type == "air_purifier")
        ):
            if cur_ec.get("type") != cfg_type:
                if eid in current_set:
                    type_changed.append(eid)
                cur_ec["type"] = cfg_type
                changed = True

        # Attach HA HomeKit CONF_LINKED_* sensors without clobbering existing user settings
        linked = rmap.get("linked_sensors")
        if isinstance(linked, Mapping):
            for lk_key, lk_eid in linked.items():
                if lk_key and lk_eid and lk_key not in cur_ec:
                    cur_ec[lk_key] = lk_eid
                    changed = True

        is_new = eid not in current_set
        policy = name_prefix_policy or (
            str((room_mapping_by_id.get(rec.area_id) or {}).get("name_prefix_policy") or "")
            if rec.area_id
            else ""
        )
        if is_new and rec.ha_area_name and policy in ("strip_for_hk_keep_for_voice", "keep"):
            prefixed = clean_entity_name(
                rec.name,
                rec.ha_area_name,
                rec.target_room,
                policy=policy,
                target="homekit",
                is_new_for_hk=True,
            )
            if prefixed and "name" not in cur_ec:
                cur_ec["name"] = prefixed
                changed = True
        if changed and cur_ec:
            merged[eid] = cur_ec
    return merged, sorted(type_changed)


def build_multi_bridge_plan(
    final_eids: Iterable[str],
    records: Mapping[str, EntityRecord],
    room_mapping_by_id: Mapping[str, Mapping[str, Any]],
    *,
    cap: int = SAFE_BRIDGE_CAP,
    one_per_room: bool = False,
) -> list[dict[str, Any]]:
    """Group curated HomeKit entities into Per-Room / Per-Zone bridges each ``<= cap``."""
    by_room: dict[str, list[str]] = {}
    for eid in sorted(final_eids):
        rec = records.get(eid)
        if rec is None:
            continue
        rm = rec.target_room or (
            str((room_mapping_by_id.get(rec.area_id) or {}).get("homekit_room") or "")
            if rec.area_id
            else ""
        ) or rec.ha_area_name or "未分区"
        by_room.setdefault(rm, []).append(eid)

    # Pack smaller rooms together into zone bridges when total is moderate, or split oversized/per-room bridges
    bridges: list[dict[str, Any]] = []
    cur_rooms: list[str] = []
    cur_eids: list[str] = []
    max_rooms_per_bridge = 1 if one_per_room else 4

    def _flush() -> None:
        nonlocal cur_rooms, cur_eids
        if not cur_eids:
            return
        label = cur_rooms[0] if len(cur_rooms) == 1 else f"{cur_rooms[0]}等{len(cur_rooms)}区"
        bridges.append({
            "bridge_name": f"UniHome {label}",
            "rooms": list(cur_rooms),
            "entity_count": len(cur_eids),
            "entity_ids": list(cur_eids),
            "within_cap": len(cur_eids) <= cap,
        })
        cur_rooms = []
        cur_eids = []

    for room, eids in sorted(by_room.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(eids) > cap:
            _flush()
            for idx in range(0, len(eids), cap):
                chunk = eids[idx : idx + cap]
                part = (idx // cap) + 1
                bridges.append({
                    "bridge_name": f"UniHome {room} #{part}",
                    "rooms": [room],
                    "entity_count": len(chunk),
                    "entity_ids": chunk,
                    "within_cap": len(chunk) <= cap,
                })
            continue
        if len(cur_eids) + len(eids) > cap or len(cur_rooms) >= max_rooms_per_bridge:
            _flush()
        cur_rooms.append(room)
        cur_eids.extend(eids)
    _flush()
    return bridges


def build_setup_sheet(
    final_eids: Iterable[str],
    records: Mapping[str, EntityRecord],
    current_set: set[str],
    type_changed_set: set[str],
    room_mapping_by_id: Mapping[str, Mapping[str, Any]],
    states_mgr: Any = None,
) -> list[dict[str, Any]]:
    """Build HomeKit room-grouped Setup Sheet separating kept vs newly added/reset items."""
    grouped: dict[str, dict[str, Any]] = {}
    for eid in sorted(final_eids):
        rec = records.get(eid)
        if rec is None:
            continue
        room = rec.target_room or (
            str((room_mapping_by_id.get(rec.area_id) or {}).get("homekit_room") or "")
            if rec.area_id
            else ""
        ) or rec.ha_area_name or "Unassigned"
        st = states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None
        needs_acc = _state_needs_accessory_mode(st) if st is not None else (rec.domain in ("camera", "lock"))
        status = "kept_in_place"
        if eid not in current_set:
            status = "newly_added"
        elif eid in type_changed_set:
            status = "optional_reset_for_icon"
        bucket = grouped.setdefault(
            room,
            {
                "room": room,
                "area_id": rec.area_id,
                "entities": [],
                "kept_count": 0,
                "new_or_reset_count": 0,
            },
        )
        rmap = rec.mapping if isinstance(rec.mapping, Mapping) else {}
        bucket["entities"].append({
            "entity_id": eid,
            "name": rec.clean_name or rec.name,
            "domain": rec.domain,
            "status": status,
            "needs_accessory_mode": bool(rmap.get("needs_accessory_mode", needs_acc)),
            "recommended_type": rec.recommended_type or rec.domain,
            "accessory_type": str(rmap.get("accessory_type") or ""),
            "hap_service": str(rmap.get("hap_service") or ""),
            "linked_sensors": dict(rmap.get("linked_sensors") or {}),
            "display_label": str(rmap.get("display_label") or ""),
        })
        if status == "kept_in_place":
            bucket["kept_count"] += 1
        else:
            bucket["new_or_reset_count"] += 1

    return sorted(grouped.values(), key=lambda r: (r["room"] == "Unassigned", r["room"]))


async def _async_plan_homekit_internal(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    include_multi_bridge_plan: bool = False,
) -> tuple[dict[str, Any], dict[str, EntityRecord], dict[str, Any], Any]:
    """Build HomeKit plan alongside reusable curation context for apply."""
    saved_rm = await store.async_get_room_mapping()
    prefs = await store.async_get_prefs()
    rm_data = build_room_mapping_with_prefs(hass, saved_rm, prefs)
    rm_by_id = rm_data["by_area_id"]

    curated = curate_entities(hass, options, rm_by_id)
    records: dict[str, EntityRecord] = curated["records"]
    included: list[EntityRecord] = curated["included"]
    excluded: list[EntityRecord] = curated["excluded"]

    entry = _find_homekit_entry(hass, options.entry_id)
    bridges = inspect_homekit_bridges(hass)
    current_eids = _resolve_current_homekit_eids(hass, entry, bridges)
    current_set = set(current_eids)

    rec_eids = sorted(r.entity_id for r in included)
    rec_set = set(rec_eids)
    kept = sorted(current_set & rec_set)
    added = sorted(rec_set - current_set)
    removed = sorted(current_set - rec_set)

    opts_map = dict(getattr(entry, "options", None) or {}) if entry is not None else {}
    existing_ec = opts_map.get("entity_config") if isinstance(opts_map.get("entity_config"), Mapping) else {}
    merged_ec, type_changed = _build_entity_config_updates(
        rec_eids,
        records,
        current_set,
        existing_ec,
        rm_by_id,
        name_prefix_policy=options.name_prefix_policy,
    )

    is_yaml_import = bool(entry is not None and getattr(entry, "source", None) == "import")
    mode = str(opts_map.get("mode") or "bridge").strip().lower()
    title = str(getattr(entry, "title", None) or "HASS Bridge")
    entry_id = str(getattr(entry, "entry_id", "") or "")

    states_mgr = getattr(hass, "states", None) if hass is not None else None
    needs_acc_eids = [
        eid
        for eid in rec_eids
        if (st := (states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None)) is not None
        and _state_needs_accessory_mode(st)
    ]

    setup_sheet = build_setup_sheet(
        rec_eids, records, current_set, set(type_changed), rm_by_id, states_mgr
    )
    multi_bridge: list[dict[str, Any]] = []
    if include_multi_bridge_plan or len(rec_eids) > 120:
        multi_bridge = build_multi_bridge_plan(rec_eids, records, rm_by_id)

    yaml_preview = _build_homekit_yaml_snippet(
        title=title,
        mode=mode,
        entity_ids=rec_eids,
        entity_config=merged_ec,
    )
    stale = _stale_in_homekit_filter(entry, records)
    snapshots = await store.async_list_snapshots("homekit")

    plan = {
        "ok": True,
        "target": "homekit",
        "entry_id": entry_id,
        "bridge_title": title,
        "mode": mode,
        "is_yaml_import": is_yaml_import,
        "can_hot_apply": bool(entry is not None and not is_yaml_import),
        "before_count": len(current_eids),
        "after_count": len(rec_eids),
        "budget_max": SAFE_BRIDGE_CAP,
        "over_budget": len(rec_eids) > SAFE_BRIDGE_CAP,
        "current_entity_ids": current_eids,
        "recommended_entity_ids": rec_eids,
        "diff": {
            "kept": kept,
            "added": added,
            "removed": removed,
        },
        "items": [r.to_dict() for r in included] + [r.to_dict() for r in excluded],
        "included_items": [r.to_dict() for r in included],
        "excluded_items": [r.to_dict() for r in excluded],
        "counts": curated["counts"],
        "entity_config": merged_ec,
        "type_changed_entities": type_changed,
        "needs_accessory_mode": needs_acc_eids,
        "critical_power_items": curated["critical_power_items"],
        "device_class_warnings": curated["device_class_warnings"],
        "switch_as_x_warnings": curated["switch_as_x_warnings"],
        "stale_in_filter": stale,
        "setup_sheet": setup_sheet,
        "multi_bridge_plan": multi_bridge,
        "yaml_preview": yaml_preview,
        "room_mapping": rm_data["rooms"],
        "google_room_lang": rm_data["google_room_lang"],
        "homekit_room_lang": rm_data["homekit_room_lang"],
        "matter_room_lang": rm_data["matter_room_lang"],
        "prefs": prefs,
        "snapshots": snapshots,
    }
    return plan, records, rm_by_id, entry


async def async_plan_homekit(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    include_multi_bridge_plan: bool = False,
) -> dict[str, Any]:
    """Build a complete dry-run curation plan for Apple HomeKit Bridge."""
    plan, _, _, _ = await _async_plan_homekit_internal(
        hass, options, store, include_multi_bridge_plan=include_multi_bridge_plan
    )
    return plan


async def _sync_smartcore_hap_after_entry_update(
    hass: Any,
    entry_id: str,
    *,
    filter_cfg: Mapping[str, Any] | None,
    entity_config: Mapping[str, Any] | None,
) -> bool:
    """Propagate HomeKit filter/entity_config updates to live SmartCore HAP if taken over."""
    ce = getattr(hass, "config_entries", None)
    if ce is None or not hasattr(ce, "async_entries"):
        return False
    try:
        from ...const import DOMAIN
    except Exception:
        DOMAIN = "unihome"
    synced = False
    for ue in ce.async_entries(DOMAIN) or ():
        rt = getattr(ue, "runtime_data", None)
        sc = getattr(rt, "smartcore", None)
        hap = getattr(sc, "hap", None) if sc is not None else None
        fn: Any = getattr(hap, "async_apply_config_update", None)
        if not callable(fn):
            continue
        try:
            res = await fn(
                entry_id=entry_id,
                filter_cfg=filter_cfg,
                entity_config=entity_config,
            )
            if isinstance(res, Mapping) and res.get("synced"):
                synced = True
        except Exception as err:
            import logging

            logging.getLogger(__name__).warning("SmartCore HAP sync failed for %s: %s", entry_id, err)
    return synced


async def async_apply_homekit(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    dry_run: bool = True,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply (or dry-run) HomeKit whitelist update preserving paired_clients & existing entity_config."""
    plan, records, rm_by_id, entry = await _async_plan_homekit_internal(
        hass, options, store, include_multi_bridge_plan=True
    )

    final_eids, rejected_overrides = _apply_user_overrides(
        plan["recommended_entity_ids"], records, overrides
    )
    current_set = set(plan["current_entity_ids"])
    opts_map = _clone_json(dict(getattr(entry, "options", None) or {})) if entry is not None else {}
    existing_ec = opts_map.get("entity_config") if isinstance(opts_map.get("entity_config"), Mapping) else {}
    merged_ec, type_changed = _build_entity_config_updates(
        final_eids,
        records,
        current_set,
        existing_ec,
        rm_by_id,
        name_prefix_policy=options.name_prefix_policy,
    )

    new_options = dict(opts_map)
    new_options["filter"] = {
        "include_domains": [],
        "include_entities": final_eids,
        "exclude_domains": [],
        "exclude_entities": [],
    }
    new_options["entity_config"] = merged_ec

    is_yaml_import = bool(entry is not None and getattr(entry, "source", None) == "import")
    yaml_preview = _build_homekit_yaml_snippet(
        title=plan["bridge_title"],
        mode=plan["mode"],
        entity_ids=final_eids,
        entity_config=merged_ec,
    )

    states_mgr = getattr(hass, "states", None) if hass is not None else None
    setup_sheet = build_setup_sheet(
        final_eids,
        records,
        current_set,
        set(type_changed),
        rm_by_id,
        states_mgr=states_mgr,
    )
    result_base = {
        **plan,
        "dry_run": bool(dry_run),
        "after_count": len(final_eids),
        "over_budget": len(final_eids) > SAFE_BRIDGE_CAP,
        "recommended_entity_ids": final_eids,
        "diff": {
            "kept": sorted(current_set & set(final_eids)),
            "added": sorted(set(final_eids) - current_set),
            "removed": sorted(current_set - set(final_eids)),
        },
        "entity_config": merged_ec,
        "type_changed_entities": type_changed,
        "setup_sheet": setup_sheet,
        "proposed_options": new_options,
        "rejected_overrides": rejected_overrides,
        "yaml_preview": yaml_preview,
        "reset_executed": [],
    }

    if dry_run:
        result_base["applied"] = False
        result_base["reason"] = "dry_run"
        return result_base

    if entry is None:
        return {
            **result_base,
            "ok": False,
            "applied": False,
            "reason": "homekit_entry_not_found",
        }

    if is_yaml_import:
        return {
            **result_base,
            "ok": True,
            "applied": False,
            "mode_applied": "yaml_only",
            "reason": "yaml_import_read_only",
        }

    snap = await store.async_save_snapshot(
        "homekit",
        entry_id=str(getattr(entry, "entry_id", "") or ""),
        mode="options",
        previous_data=opts_map,
        summary={
            "before_count": plan["before_count"],
            "after_count": len(final_eids),
            "title": plan["bridge_title"],
        },
    )
    # Reset paired accessories before async_update_entry triggers a HomeKit reload;
    # otherwise HomeKit leaves STATUS_RUNNING during reload and skips reset_accessory.
    reset_executed: list[str] = []
    if options.reset_changed_types and type_changed:
        svcs = getattr(hass, "services", None)
        if svcs is not None and hasattr(svcs, "has_service") and svcs.has_service("homekit", "reset_accessory"):
            await svcs.async_call("homekit", "reset_accessory", {"entity_id": type_changed}, blocking=True)
            reset_executed = list(type_changed)

    hass.config_entries.async_update_entry(entry, options=new_options)
    entry_id_str = str(getattr(entry, "entry_id", "") or "")
    sc_synced = await _sync_smartcore_hap_after_entry_update(
        hass,
        entry_id_str,
        filter_cfg=new_options.get("filter"),
        entity_config=new_options.get("entity_config"),
    )

    result_base["applied"] = True
    result_base["mode_applied"] = "config_entry_options"
    result_base["snapshot_id"] = snap["snapshot_id"]
    result_base["reset_executed"] = reset_executed
    result_base["smartcore_hap_synced"] = sc_synced
    result_base["snapshots"] = await store.async_list_snapshots("homekit")
    return result_base


async def async_rollback_homekit(
    hass: Any,
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Restore previous HomeKit Bridge ``entry.options`` from *snapshot*."""
    entry_id = str(snapshot.get("entry_id") or "").strip()
    entry = _find_homekit_entry(hass, entry_id)
    if entry is None:
        return {"ok": False, "reason": "homekit_entry_not_found", "snapshot_id": snapshot.get("snapshot_id")}
    if getattr(entry, "source", None) == "import":
        return {"ok": False, "reason": "yaml_import_read_only", "snapshot_id": snapshot.get("snapshot_id")}
    prev = snapshot.get("previous_data")
    if not isinstance(prev, Mapping):
        return {"ok": False, "reason": "invalid_snapshot_data", "snapshot_id": snapshot.get("snapshot_id")}
    restored_opts = _clone_json(dict(prev))
    hass.config_entries.async_update_entry(entry, options=restored_opts)
    resolved_eid = str(getattr(entry, "entry_id", "") or "")
    sc_synced = await _sync_smartcore_hap_after_entry_update(
        hass,
        resolved_eid,
        filter_cfg=restored_opts.get("filter") if isinstance(restored_opts.get("filter"), Mapping) else {},
        entity_config=restored_opts.get("entity_config") if isinstance(restored_opts.get("entity_config"), Mapping) else {},
    )
    return {
        "ok": True,
        "target": "homekit",
        "entry_id": resolved_eid,
        "snapshot_id": snapshot.get("snapshot_id"),
        "smartcore_hap_synced": sc_synced,
    }
