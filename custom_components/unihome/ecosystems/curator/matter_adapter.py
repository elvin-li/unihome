"""Local Matter Bridge curation adapter & 3-way cross-ecosystem overlap detector."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from unihome.platforms.matter_bridge import (
    BridgeFilter,
    EntitySnapshot,
    build_filter_preview,
    map_entity_to_matter,
)

from ..matter_bridge import _collect_ha_entities, matter_bridge_manager
from .engine import CurateOptions, EntityRecord, curate_entities
from .mapping_rules import apply_user_overrides
from .room_mapping import build_room_mapping_with_prefs
from .store import CuratorStore, _clone_json


def resolve_matter_exposed_eids(
    hass: Any,
    entry: Any = None,
    *,
    matter_summary: Mapping[str, Any] | None = None,
) -> set[str]:
    """Return entity IDs currently included by an enabled Matter Bridge filter."""
    cfg: Mapping[str, Any] | None = None
    if isinstance(matter_summary, Mapping):
        raw_cfg = matter_summary.get("config")
        if isinstance(raw_cfg, Mapping):
            cfg = raw_cfg
    if cfg is None and hass is not None:
        try:
            mgr = matter_bridge_manager(hass, entry)
            cached = getattr(mgr, "_config", None)
            if isinstance(cached, Mapping):
                cfg = cached
        except Exception:
            cfg = None
    if not isinstance(cfg, Mapping) or not cfg.get("enabled"):
        return set()
    flt = BridgeFilter.from_mapping(cfg.get("filter") if isinstance(cfg.get("filter"), Mapping) else None)
    snaps = _collect_ha_entities(hass, flt)
    preview = build_filter_preview(snaps, flt, sample_limit=2000)
    return {
        str(ep.get("entity_id") or "").strip()
        for ep in (preview.get("endpoints") or ())
        if str(ep.get("entity_id") or "").strip()
    }


def detect_three_way_overlaps(
    hass: Any,
    *,
    homekit_bridges: Iterable[Mapping[str, Any]] | None = None,
    homekit_eids: Iterable[str] | None = None,
    google_eids: Iterable[str] | None = None,
    matter_eids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Detect duplicate tiles when Matter overlaps HomeKit and/or Google Assistant."""
    hk_sources: dict[str, list[str]] = {}
    for br in homekit_bridges or ():
        label = f"homekit:{br.get('title') or br.get('entry_id') or 'bridge'}"
        for eid in br.get("entity_ids") or ():
            s = str(eid or "").strip()
            if s:
                hk_sources.setdefault(s, []).append(label)
    for eid in homekit_eids or ():
        s = str(eid or "").strip()
        if s and s not in hk_sources:
            hk_sources[s] = ["homekit"]

    ga_set = {str(x).strip() for x in (google_eids or ()) if str(x).strip()}
    mb_set = {str(x).strip() for x in (matter_eids or ()) if str(x).strip()}
    all_eids = sorted(set(hk_sources) | ga_set | mb_set)
    states_mgr = getattr(hass, "states", None) if hass is not None else None

    overlaps: list[dict[str, Any]] = []
    for eid in all_eids:
        in_hk = hk_sources.get(eid, [])
        in_ga = eid in ga_set
        in_mb = eid in mb_set

        # HomeKit + Google Assistant alone are distinct ecosystems (Apple vs Google), NOT a duplicate tile.
        multi_hk = len(in_hk) > 1
        hk_mb = bool(in_hk) and in_mb
        ga_mb = in_ga and in_mb
        if not (multi_hk or hk_mb or ga_mb):
            continue

        sources = list(in_hk)
        if in_ga:
            sources.append("google_assistant")
        if in_mb:
            sources.append("matter_bridge")

        if hk_mb and ga_mb:
            warning = "duplicate_multi_ecosystem_tile"
        elif hk_mb:
            warning = "duplicate_apple_home_tile"
        elif ga_mb:
            warning = "duplicate_google_home_tile"
        else:
            warning = "duplicate_homekit_bridge_tile"

        st = states_mgr.get(eid) if states_mgr is not None and hasattr(states_mgr, "get") else None
        attrs = getattr(st, "attributes", None) if st is not None else None
        name = str(attrs.get("friendly_name") or eid) if isinstance(attrs, Mapping) else eid

        overlaps.append({
            "entity_id": eid,
            "name": name,
            "domain": eid.split(".", 1)[0] if "." in eid else "",
            "bridges": sources,
            "warning": warning,
            "duplicate_tile": True,
        })
    return overlaps


async def _async_plan_matter_internal(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    entry: Any = None,
) -> tuple[dict[str, Any], dict[str, EntityRecord]]:
    """Build Matter Bridge plan alongside reusable curation records for apply."""
    saved_rm = await store.async_get_room_mapping()
    prefs = await store.async_get_prefs()
    rm_data = build_room_mapping_with_prefs(hass, saved_rm, prefs)
    rm_by_id = rm_data["by_area_id"]

    curated = curate_entities(hass, options, rm_by_id)
    included: list[EntityRecord] = curated["included"]
    excluded: list[EntityRecord] = curated["excluded"]

    mgr = matter_bridge_manager(hass, entry)
    cur_cfg = await mgr.async_load()
    cur_flt = BridgeFilter.from_mapping(cur_cfg.get("filter") if isinstance(cur_cfg.get("filter"), Mapping) else None)
    cur_snaps = _collect_ha_entities(hass, cur_flt)
    cur_prev = build_filter_preview(cur_snaps, cur_flt, sample_limit=2000)
    current_eids = sorted({str(ep.get("entity_id") or "") for ep in (cur_prev.get("endpoints") or ()) if ep.get("entity_id")})
    current_set = set(current_eids)

    mappable: list[str] = []
    unmappable: list[dict[str, str]] = []
    matter_preview_items: list[dict[str, Any]] = []
    for rec in included:
        snap = EntitySnapshot.from_mapping({
            "entity_id": rec.entity_id,
            "domain": rec.domain,
            "name": rec.clean_name or rec.name,
            "state": "on",
            "device_class": rec.device_class,
            "device_id": rec.device_id,
            "area_id": rec.target_room or rec.area_id,
            "attributes": rec.attributes,
        })
        spec = map_entity_to_matter(snap)
        if spec is None:
            unmappable.append({"entity_id": rec.entity_id, "domain": rec.domain, "reason": "unsupported_matter_domain"})
            continue
        mappable.append(rec.entity_id)
        matter_preview_items.append({
            "entity_id": rec.entity_id,
            "name": rec.clean_name or rec.name,
            "room": rec.target_room or rec.ha_area_name,
            "matter": spec.to_dict(),
        })

    proposed_filter = {
        "mode": "include",
        "domains": [],
        "areas": sorted({r.area_id for r in included if r.area_id}),
        "labels": [],
        "include_entities": mappable,
        "exclude_entities": [],
        "merge_companion_sensors": True,
        "expose_unavailable": False,
    }

    from ..bridges import inspect_homekit_bridges, inspect_native_exposure

    hk_bridges = inspect_homekit_bridges(hass)
    exposure = inspect_native_exposure(hass)
    ga_eids = set((exposure.get("assistants") or {}).get("cloud.google_assistant", {}).get("entity_ids") or ())
    three_way = detect_three_way_overlaps(
        hass,
        homekit_bridges=hk_bridges,
        google_eids=ga_eids,
        matter_eids=mappable,
    )

    rec_set = set(mappable)
    snapshots = await store.async_list_snapshots("matter_bridge")

    plan = {
        "ok": True,
        "target": "matter_bridge",
        "enabled": bool(cur_cfg.get("enabled", False)),
        "before_count": len(current_eids),
        "after_count": len(mappable),
        "current_entity_ids": current_eids,
        "recommended_entity_ids": mappable,
        "diff": {
            "kept": sorted(current_set & rec_set),
            "added": sorted(rec_set - current_set),
            "removed": sorted(current_set - rec_set),
        },
        "items": [r.to_dict() for r in included] + [r.to_dict() for r in excluded],
        "included_items": [r.to_dict() for r in included],
        "excluded_items": [r.to_dict() for r in excluded],
        "matter_endpoints": matter_preview_items,
        "unmappable": unmappable,
        "proposed_filter": proposed_filter,
        "counts": curated["counts"],
        "critical_power_items": curated["critical_power_items"],
        "device_class_warnings": curated["device_class_warnings"],
        "switch_as_x_warnings": curated["switch_as_x_warnings"],
        "three_way_overlaps": three_way,
        "can_hot_apply": True,
        "room_mapping": rm_data["rooms"],
        "google_room_lang": rm_data["google_room_lang"],
        "homekit_room_lang": rm_data["homekit_room_lang"],
        "matter_room_lang": rm_data["matter_room_lang"],
        "prefs": prefs,
        "snapshots": snapshots,
    }
    return plan, curated["records"]


async def async_plan_matter(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    entry: Any = None,
) -> dict[str, Any]:
    """Build dry-run plan for UniHome local Matter Bridge using unified curation."""
    plan, _ = await _async_plan_matter_internal(hass, options, store, entry=entry)
    return plan


async def async_apply_matter(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    entry: Any = None,
    dry_run: bool = True,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    plan, records = await _async_plan_matter_internal(hass, options, store, entry=entry)

    final_eids, rejected = apply_user_overrides(plan["recommended_entity_ids"], records, overrides)
    proposed_filter = dict(plan["proposed_filter"])
    proposed_filter["include_entities"] = final_eids
    current_set = set(plan["current_entity_ids"])

    out = {
        **plan,
        "dry_run": bool(dry_run),
        "after_count": len(final_eids),
        "recommended_entity_ids": final_eids,
        "diff": {
            "kept": sorted(current_set & set(final_eids)),
            "added": sorted(set(final_eids) - current_set),
            "removed": sorted(current_set - set(final_eids)),
        },
        "proposed_filter": proposed_filter,
        "rejected_overrides": rejected,
    }
    if dry_run:
        out["applied"] = False
        out["reason"] = "dry_run"
        return out

    mgr = matter_bridge_manager(hass, entry)
    prev_cfg = _clone_json(await mgr.async_load())
    snap = await store.async_save_snapshot(
        "matter_bridge",
        entry_id="",
        mode="matter_filter",
        previous_data=prev_cfg,
        summary={"before_count": plan["before_count"], "after_count": len(final_eids)},
    )
    await mgr.async_save_config({"filter": proposed_filter})
    out["applied"] = True
    out["mode_applied"] = "matter_bridge_filter"
    out["snapshot_id"] = snap["snapshot_id"]
    out["snapshots"] = await store.async_list_snapshots("matter_bridge")
    return out


async def async_rollback_matter(
    hass: Any,
    snapshot: Mapping[str, Any],
    *,
    entry: Any = None,
) -> dict[str, Any]:
    prev = snapshot.get("previous_data")
    if not isinstance(prev, Mapping):
        return {"ok": False, "reason": "invalid_snapshot_data", "snapshot_id": snapshot.get("snapshot_id")}
    mgr = matter_bridge_manager(hass, entry)
    await mgr.async_save_config(dict(prev))
    return {
        "ok": True,
        "target": "matter_bridge",
        "snapshot_id": snapshot.get("snapshot_id"),
    }
