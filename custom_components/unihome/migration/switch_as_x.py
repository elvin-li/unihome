"""Safe in-place migration from HA ``switch_as_x`` light wrappers to native UniHome lights."""
from __future__ import annotations



import contextlib
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import shutil
from typing import Any
import uuid

from .._util import (
    enum_str,
    get_entity_entry,
    ha_config_dir,
    iter_entity_entries,
    iter_pairs,
    maybe_await,
    run_blocking,
    update_entry_options,
)
from ..bridges._common import atomic_write_json
from ..const import DOMAIN
from ..core import display as disp
from ..core.light_groups import normalize_light_groups
_LOG = logging.getLogger(__name__)
_BACKUP_DIRNAME = "unihome_backups"
_STORAGE_DIRNAME = ".storage"
_CORE_STORAGE_FILES = ("core.config_entries", "core.entity_registry")
def _config_dir_of(hass: Any) -> Path:
    resolved = ha_config_dir(hass)
    if resolved is not None:
        return resolved
    raise RuntimeError("Unable to determine Home Assistant config directory")
def _resolve_entity_ref(ent_reg: Any, er_mod: Any, raw_ref: str) -> Any | None:
    if not raw_ref:
        return None
    ent = get_entity_entry(ent_reg, raw_ref)
    if ent is not None:
        return ent
    validate_fn = getattr(er_mod, "async_validate_entity_id", None)
    if callable(validate_fn):
        with contextlib.suppress(Exception):
            resolved = validate_fn(ent_reg, raw_ref)
            if isinstance(resolved, str) and resolved:
                ent = get_entity_entry(ent_reg, resolved)
                if ent is not None:
                    return ent
    for cand in iter_entity_entries(ent_reg):
        if getattr(cand, "id", None) == raw_ref:
            return cand
    return None
def _resolve_did(hass: Any, uh_entry: Any, src_ent: Any, target_uid: str) -> str:
    rt = getattr(uh_entry, "runtime_data", None)
    mgr = getattr(rt, "manager", None) if rt is not None else None
    objs = getattr(mgr, "objects", None) if mgr is not None else None
    if isinstance(objs, Mapping):
        live = objs.get(target_uid)
        if live is not None and getattr(live, "did", None):
            return str(live.did)

    dev_id = getattr(src_ent, "device_id", None)
    if dev_id:
        with contextlib.suppress(Exception):
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(hass)
            dev = dev_reg.async_get(dev_id)
            if dev is not None:
                for dom, val in iter_pairs(getattr(dev, "identifiers", ())):
                    if dom == DOMAIN and val:
                        return val

    hub = getattr(rt, "hub", None) if rt is not None else None
    devices = getattr(hub, "devices", None) if hub is not None else None
    if isinstance(devices, Mapping):
        matches = [str(d) for d in devices if target_uid.startswith(f"{d}_")]
        if matches:
            return max(matches, key=len)

    return target_uid.split("_", 1)[0] if "_" in target_uid else target_uid
def _wrapper_entities_for_entry(ent_reg: Any, er_mod: Any, entry_id: str) -> list[Any]:
    fn = getattr(er_mod, "async_entries_for_config_entry", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return list(fn(ent_reg, entry_id))
    return [
        e
        for e in iter_entity_entries(ent_reg)
        if getattr(e, "config_entry_id", None) == entry_id
    ]
def _light_groups_referencing(
    light_groups: Mapping[str, Mapping[str, Any]],
    entity_id: str,
) -> list[dict[str, str]]:
    want = entity_id.strip().lower()
    hits: list[dict[str, str]] = []
    for gid, row in light_groups.items():
        members = [str(x).strip().lower() for x in (row.get("entities") or ())]
        if want in members:
            hits.append({"group_id": str(gid), "group_name": str(row.get("name") or gid)})
    return hits
def _serialize_registry_fallback(hass: Any, ent_reg: Any) -> dict[str, dict[str, Any]]:
    cfg_entries = getattr(hass, "config_entries", None)
    entries_payload = []
    if cfg_entries is not None and hasattr(cfg_entries, "async_entries"):
        for ce in cfg_entries.async_entries():
            entries_payload.append(
                {
                    "entry_id": getattr(ce, "entry_id", None),
                    "domain": getattr(ce, "domain", None),
                    "title": getattr(ce, "title", None),
                    "data": dict(getattr(ce, "data", None) or {}),
                    "options": dict(getattr(ce, "options", None) or {}),
                    "disabled_by": enum_str(getattr(ce, "disabled_by", None)) or None,
                }
            )
    entities_payload = []
    for e in iter_entity_entries(ent_reg):
        entities_payload.append(
            {
                "entity_id": getattr(e, "entity_id", None),
                "unique_id": getattr(e, "unique_id", None),
                "platform": getattr(e, "platform", None),
                "config_entry_id": getattr(e, "config_entry_id", None),
                "device_id": getattr(e, "device_id", None),
                "disabled_by": enum_str(getattr(e, "disabled_by", None)) or None,
                "hidden_by": enum_str(getattr(e, "hidden_by", None)) or None,
                "options": dict(getattr(e, "options", None) or {}),
            }
        )
    return {
        "core.config_entries": {"version": 1, "data": {"entries": entries_payload}},
        "core.entity_registry": {"version": 1, "data": {"entities": entities_payload}},
    }
def _write_storage_backups(
    config_dir: Path,
    fallback_docs: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    storage_dir = config_dir / _STORAGE_DIRNAME
    backups_root = storage_dir / _BACKUP_DIRNAME
    backups_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    tag = f"switch_as_x_{ts}_{uuid.uuid4().hex[:8]}"
    dest_dir = backups_root / tag
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    written: dict[str, str] = {}
    for fname in _CORE_STORAGE_FILES:
        src = storage_dir / fname
        dst = dest_dir / f"{fname}.json"
        if src.is_file():
            shutil.copy2(src, dst)
            with contextlib.suppress(OSError):
                os.chmod(dst, 0o600)
        else:
            atomic_write_json(dst, fallback_docs.get(fname, {}), mode=0o600)
        written[fname] = str(dst)

    return {"backup_id": tag, "backup_dir": str(dest_dir), "files": written}
async def _async_unload_sax_entry(cfg_entries: Any, sax_entry: Any) -> bool:
    if cfg_entries is None or sax_entry is None:
        return True
    unload_fn = getattr(cfg_entries, "async_unload", None)
    if not callable(unload_fn):
        return True
    state = getattr(sax_entry, "state", None)
    state_val = str(getattr(state, "value", state) or "").strip().lower()
    if state_val in ("failed_unload", "configentrystate.failed_unload"):
        return False
    if state_val not in (
        "loaded",
        "configentrystate.loaded",
        "setup_in_progress",
        "configentrystate.setup_in_progress",
    ):
        return True
    try:
        res = await maybe_await(unload_fn(sax_entry.entry_id))
    except Exception as err:
        _LOG.warning(
            "Failed to unload switch_as_x entry %s: %s",
            getattr(sax_entry, "entry_id", ""),
            err,
        )
        return False
    if res is False:
        _LOG.warning(
            "switch_as_x entry %s async_unload returned False",
            getattr(sax_entry, "entry_id", ""),
        )
        return False
    return True
async def _async_remove_sax_entry(cfg_entries: Any, entry_id: str) -> None:
    if cfg_entries is None:
        return
    rm_fn = getattr(cfg_entries, "async_remove", None)
    if callable(rm_fn):
        await maybe_await(rm_fn(entry_id))
        return
    entries_map = getattr(cfg_entries, "entries", None)
    if isinstance(entries_map, dict):
        entries_map.pop(entry_id, None)
async def async_scan_switch_as_x(hass: Any, uh_entry: Any) -> dict[str, Any]:
    """Scan HA ``switch_as_x`` light wrappers targeting ``uh_entry`` UniHome switches."""
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    cfg_entries = getattr(hass, "config_entries", None)
    sax_entries = (
        list(cfg_entries.async_entries("switch_as_x") or ())
        if cfg_entries is not None and hasattr(cfg_entries, "async_entries")
        else []
    )
    uh_options = dict(getattr(uh_entry, "options", None) or {})
    light_groups = normalize_light_groups(uh_options.get("light_groups"))

    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for sax_entry in sax_entries:
        opts = dict(getattr(sax_entry, "options", None) or {})
        target_domain = str(opts.get("target_domain") or "").strip().lower()
        if target_domain != "light":
            skipped.append(
                {
                    "sax_entry_id": str(sax_entry.entry_id),
                    "reason": f"target_domain_not_light:{target_domain or 'unknown'}",
                }
            )
            continue

        raw_src_ref = str(opts.get("entity_id") or "").strip()
        src_ent = _resolve_entity_ref(ent_reg, er, raw_src_ref)
        if src_ent is None:
            skipped.append(
                {
                    "sax_entry_id": str(sax_entry.entry_id),
                    "source_ref": raw_src_ref,
                    "reason": "missing_source_entity",
                }
            )
            continue

        src_platform = getattr(src_ent, "platform", None)
        src_ceid = getattr(src_ent, "config_entry_id", None)
        if src_platform != DOMAIN or src_ceid not in (uh_entry.entry_id, None):
            skipped.append(
                {
                    "sax_entry_id": str(sax_entry.entry_id),
                    "source_entity_id": src_ent.entity_id,
                    "reason": "not_owned_by_unihome_entry",
                }
            )
            continue

        target_uid = str(getattr(src_ent, "unique_id", "") or "")
        if not target_uid:
            skipped.append(
                {
                    "sax_entry_id": str(sax_entry.entry_id),
                    "source_entity_id": src_ent.entity_id,
                    "reason": "missing_source_unique_id",
                }
            )
            continue

        wrappers = _wrapper_entities_for_entry(ent_reg, er, str(sax_entry.entry_id))
        sax_light_ent = next(
            (w for w in wrappers if getattr(w, "domain", None) == "light" or str(w.entity_id).startswith("light.")),
            None,
        )
        sax_light_eid = str(sax_light_ent.entity_id) if sax_light_ent is not None else None

        entry_disabled_by = enum_str(getattr(sax_entry, "disabled_by", None)) or None
        wrapper_disabled_by = (
            (enum_str(getattr(sax_light_ent, "disabled_by", None)) or None)
            if sax_light_ent is not None
            else None
        )
        is_disabled = bool(entry_disabled_by or wrapper_disabled_by)
        existing_target = ent_reg.async_get_entity_id("light", DOMAIN, target_uid)
        did = _resolve_did(hass, uh_entry, src_ent, target_uid)
        lg_hits = _light_groups_referencing(light_groups, src_ent.entity_id)

        items.append(
            {
                "sax_entry_id": str(sax_entry.entry_id),
                "sax_title": str(getattr(sax_entry, "title", "") or ""),
                "source_entity_id": str(src_ent.entity_id),
                "unique_id": target_uid,
                "did": did,
                "device_id": getattr(src_ent, "device_id", None),
                "sax_light_entity_id": sax_light_eid,
                "invert": bool(opts.get("invert", False)),
                "disabled": is_disabled,
                "entry_disabled_by": entry_disabled_by,
                "wrapper_disabled_by": wrapper_disabled_by,
                "target_exists": existing_target,
                "light_groups": [h["group_id"] for h in lg_hits],
                "light_group_rewrites": [
                    {**h, "from": str(src_ent.entity_id), "to": sax_light_eid}
                    for h in lg_hits
                    if sax_light_eid
                ],
                "duplicate_kind": None,
                "canonical": True,
                "migratable": bool(sax_light_eid and existing_target is None),
            }
        )

    by_source: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_source.setdefault(it["source_entity_id"], []).append(it)

    duplicates: list[dict[str, Any]] = []
    ambiguous_duplicates: list[dict[str, Any]] = []
    all_lg_rewrites: list[dict[str, str]] = []
    disabled_dup_count = 0

    for src_eid, group in by_source.items():
        if len(group) == 1:
            all_lg_rewrites.extend(group[0]["light_group_rewrites"])
            continue
        active = [g for g in group if not g["disabled"]]
        disabled = [g for g in group if g["disabled"]]
        if len(active) >= 2:
            kind = "active_split_brain"
            for g in group:
                g["duplicate_kind"] = kind
                g["canonical"] = False
                g["migratable"] = False
            dup_rec = {
                "source_entity_id": src_eid,
                "unique_id": group[0]["unique_id"],
                "kind": kind,
                "entry_ids": [g["sax_entry_id"] for g in group],
                "active_entry_ids": [g["sax_entry_id"] for g in active],
                "disabled_entry_ids": [g["sax_entry_id"] for g in disabled],
                "canonical_entry_id": None,
            }
            duplicates.append(dup_rec)
            ambiguous_duplicates.append(dup_rec)
        elif len(active) == 1:
            kind = "disabled_duplicate"
            winner = active[0]
            winner["duplicate_kind"] = kind
            winner["canonical"] = True
            for g in disabled:
                g["duplicate_kind"] = kind
                g["canonical"] = False
                g["migratable"] = False
                disabled_dup_count += 1
            all_lg_rewrites.extend(winner["light_group_rewrites"])
            duplicates.append(
                {
                    "source_entity_id": src_eid,
                    "unique_id": winner["unique_id"],
                    "kind": kind,
                    "entry_ids": [g["sax_entry_id"] for g in group],
                    "active_entry_id": winner["sax_entry_id"],
                    "active_entry_ids": [winner["sax_entry_id"]],
                    "disabled_entry_ids": [g["sax_entry_id"] for g in disabled],
                    "canonical_entry_id": winner["sax_entry_id"],
                }
            )
        else:
            kind = "disabled_duplicate"
            for g in group:
                g["duplicate_kind"] = kind
                g["canonical"] = False
                g["migratable"] = False
            disabled_dup_count += len(group)
            dup_rec = {
                "source_entity_id": src_eid,
                "unique_id": group[0]["unique_id"],
                "kind": kind,
                "entry_ids": [g["sax_entry_id"] for g in group],
                "active_entry_ids": [],
                "disabled_entry_ids": [g["sax_entry_id"] for g in disabled],
                "canonical_entry_id": None,
            }
            duplicates.append(dup_rec)
            ambiguous_duplicates.append(dup_rec)

    return {
        "ok": True,
        "entry_id": str(uh_entry.entry_id),
        "items": items,
        "duplicates": duplicates,
        "ambiguous_duplicates": ambiguous_duplicates,
        "light_group_rewrites": all_lg_rewrites,
        "skipped": skipped,
        "counts": {
            "total_sax_entries": len(sax_entries),
            "unihome_candidates": len(items),
            "migratable": sum(1 for it in items if it["migratable"]),
            "disabled_duplicates": disabled_dup_count,
            "ambiguous_active_duplicates": sum(
                1 for d in ambiguous_duplicates if d["kind"] == "active_split_brain"
            ),
            "light_group_rewrites": len(all_lg_rewrites),
        },
    }
def _rewrite_light_groups(
    raw_groups: Any,
    switch_to_light: Mapping[str, str],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    if not isinstance(raw_groups, Mapping) or not switch_to_light:
        return (dict(raw_groups) if isinstance(raw_groups, Mapping) else {}), []
    rewrites: list[dict[str, str]] = []
    norm = normalize_light_groups(raw_groups)
    out: dict[str, dict[str, Any]] = {}
    for gid, row in norm.items():
        new_entities: list[str] = []
        seen: set[str] = set()
        for eid in row.get("entities") or ():
            low = str(eid).strip().lower()
            mapped = switch_to_light.get(low, eid)
            if mapped != eid:
                rewrites.append(
                    {
                        "group_id": gid,
                        "group_name": str(row.get("name") or gid),
                        "from": eid,
                        "to": mapped,
                    }
                )
            ml = mapped.strip().lower()
            if ml not in seen:
                seen.add(ml)
                new_entities.append(mapped)
        new_row = dict(row)
        new_row["entities"] = new_entities
        did_map = row.get("member_did_map")
        if isinstance(did_map, Mapping) and did_map:
            new_did_map: dict[str, str] = {}
            for k, v in did_map.items():
                kl = str(k).strip().lower()
                new_did_map[switch_to_light.get(kl, kl)] = str(v)
            new_row["member_did_map"] = new_did_map
        out[gid] = new_row
    return out, rewrites
async def async_migrate_switch_as_x(
    hass: Any,
    uh_entry: Any,
    *,
    entry_ids: Iterable[str] | None = None,
    keep_canonical_map: Mapping[str, str] | None = None,
    apply_changes: bool = True,
) -> dict[str, Any]:
    """Plan or execute safe in-place migration of ``switch_as_x`` lights into UniHome."""
    from homeassistant.helpers import entity_registry as er

    scan = await async_scan_switch_as_x(hass, uh_entry)
    selected_ids = {str(x) for x in entry_ids} if entry_ids is not None else None
    keep_map = {str(k): str(v) for k, v in (keep_canonical_map or {}).items()}

    selected_items = [
        dict(it)
        for it in scan["items"]
        if selected_ids is None or it["sax_entry_id"] in selected_ids
    ]

    by_source: dict[str, list[dict[str, Any]]] = {}
    for it in selected_items:
        by_source.setdefault(it["source_entity_id"], []).append(it)

    # Also check full scan groups if user selected only one of two active entries in a split-brain
    full_active_by_src: dict[str, list[dict[str, Any]]] = {}
    for it in scan["items"]:
        if not it["disabled"]:
            full_active_by_src.setdefault(it["source_entity_id"], []).append(it)

    winners: list[dict[str, Any]] = []
    losers: list[dict[str, Any]] = []
    ambiguous_sources: list[dict[str, Any]] = []

    for src_eid, group in by_source.items():
        uid = group[0]["unique_id"]
        full_active = full_active_by_src.get(src_eid, [])
        active_in_group = [g for g in group if not g["disabled"]]
        explicit_winner = keep_map.get(src_eid) or keep_map.get(uid)

        if len(full_active) >= 2:
            if not explicit_winner or explicit_winner not in {g["sax_entry_id"] for g in full_active}:
                ambiguous_sources.append(
                    {
                        "source_entity_id": src_eid,
                        "unique_id": uid,
                        "active_entry_ids": [g["sax_entry_id"] for g in full_active],
                    }
                )
                continue
            win = next((g for g in group if g["sax_entry_id"] == explicit_winner), None)
            if win is not None:
                winners.append(win)
            for g in group:
                if g["sax_entry_id"] != explicit_winner:
                    losers.append(g)
        elif len(group) == 1:
            winners.append(group[0])
        elif len(active_in_group) == 1 and explicit_winner is None:
            win = active_in_group[0]
            winners.append(win)
            for g in group:
                if g["sax_entry_id"] != win["sax_entry_id"]:
                    losers.append(g)
        elif explicit_winner and explicit_winner in {g["sax_entry_id"] for g in group}:
            win = next(g for g in group if g["sax_entry_id"] == explicit_winner)
            winners.append(win)
            for g in group:
                if g["sax_entry_id"] != explicit_winner:
                    losers.append(g)
        else:
            ambiguous_sources.append(
                {
                    "source_entity_id": src_eid,
                    "unique_id": uid,
                    "entry_ids": [g["sax_entry_id"] for g in group],
                }
            )

    if ambiguous_sources:
        return {
            "ok": False,
            "applied": False,
            "error": "ambiguous_active_duplicate",
            "message": "Multiple switch_as_x entries target the same source switch; specify winner in keep_canonical_map",
            "ambiguous_sources": ambiguous_sources,
            "scan": scan,
        }

    planned_switch_to_light = {
        w["source_entity_id"].strip().lower(): w["sax_light_entity_id"]
        for w in winners
        if w.get("sax_light_entity_id") and w.get("target_exists") is None
    }
    _, planned_lg_rewrites = _rewrite_light_groups(
        (getattr(uh_entry, "options", None) or {}).get("light_groups"),
        planned_switch_to_light,
    )
    planned_display_updates = {
        w["unique_id"]: {
            "expose_as_light": True,
            **({"invert": True} if w.get("invert") else {}),
        }
        for w in winners
        if w.get("sax_light_entity_id") and w.get("target_exists") is None
    }

    if not apply_changes:
        return {
            "ok": True,
            "applied": False,
            "dry_run": True,
            "plan": {
                "migrate": winners,
                "remove_duplicates": losers,
                "light_group_rewrites": planned_lg_rewrites,
                "display_updates": planned_display_updates,
            },
            "scan": scan,
        }

    if not winners and not losers:
        return {
            "ok": True,
            "applied": False,
            "migrated": [],
            "removed_duplicates": [],
            "conflicts": [],
            "light_group_rewrites": [],
            "scan": scan,
        }

    ent_reg = er.async_get(hass)
    cfg_entries = getattr(hass, "config_entries", None)
    backup_info = await run_blocking(
        hass,
        _write_storage_backups,
        _config_dir_of(hass),
        _serialize_registry_fallback(hass, ent_reg),
    )

    migrated: list[dict[str, Any]] = []
    removed_duplicates: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    affected_dids: set[str] = set()
    cur_display = disp.stored(getattr(uh_entry, "options", None))
    applied_switch_to_light: dict[str, str] = {}
    from homeassistant.helpers import entity as ha_entity

    entity_sources_fn = getattr(ha_entity, "entity_sources", None)
    winner_entries_to_remove: list[str] = []

    for w in winners:
        sax_entry_id = w["sax_entry_id"]
        sax_light_eid = w.get("sax_light_entity_id")
        target_uid = w["unique_id"]
        src_eid = w["source_entity_id"]
        if not sax_light_eid:
            conflicts.append({"sax_entry_id": sax_entry_id, "reason": "missing_wrapper_entity"})
            continue
        if ent_reg.async_get_entity_id("light", DOMAIN, target_uid) is not None:
            conflicts.append(
                {
                    "sax_entry_id": sax_entry_id,
                    "unique_id": target_uid,
                    "reason": "target_unique_id_exists",
                }
            )
            continue

        sax_entry = cfg_entries.async_get_entry(sax_entry_id) if cfg_entries and hasattr(cfg_entries, "async_get_entry") else None
        if not await _async_unload_sax_entry(cfg_entries, sax_entry):
            conflicts.append(
                {
                    "sax_entry_id": sax_entry_id,
                    "light_entity_id": sax_light_eid,
                    "reason": "unload_failed",
                }
            )
            continue
        if callable(entity_sources_fn) and sax_light_eid in (entity_sources_fn(hass) or {}):
            conflicts.append(
                {
                    "sax_entry_id": sax_entry_id,
                    "light_entity_id": sax_light_eid,
                    "reason": "entity_still_loaded",
                }
            )
            continue

        if ent_reg.async_get_entity_id("light", DOMAIN, target_uid) is not None:
            conflicts.append(
                {
                    "sax_entry_id": sax_entry_id,
                    "unique_id": target_uid,
                    "reason": "target_unique_id_exists",
                }
            )
            continue

        src_ent = get_entity_entry(ent_reg, src_eid)
        device_id = getattr(src_ent, "device_id", None) if src_ent is not None else w.get("device_id")

        try:
            ent_reg.async_update_entity_platform(
                sax_light_eid,
                DOMAIN,
                new_config_entry_id=uh_entry.entry_id,
                new_unique_id=target_uid,
                new_device_id=device_id,
            )
        except Exception as err:
            _LOG.warning(
                "Failed to update platform for switch_as_x entity %s (%s): %s",
                sax_light_eid,
                sax_entry_id,
                err,
            )
            conflicts.append(
                {
                    "sax_entry_id": sax_entry_id,
                    "unique_id": target_uid,
                    "light_entity_id": sax_light_eid,
                    "reason": "platform_update_failed",
                    "error": str(err),
                }
            )
            continue
        ent_reg.async_update_entity_options(sax_light_eid, "switch_as_x", None)
        winner_entries_to_remove.append(sax_entry_id)

        body: dict[str, Any] = {"expose_as_light": True}
        if w.get("invert"):
            body["invert"] = True
        cur_display[target_uid] = body
        applied_switch_to_light[src_eid.strip().lower()] = sax_light_eid
        affected_dids.add(w["did"])
        migrated.append(
            {
                "sax_entry_id": sax_entry_id,
                "source_entity_id": src_eid,
                "light_entity_id": sax_light_eid,
                "unique_id": target_uid,
                "did": w["did"],
                "invert": bool(w.get("invert")),
            }
        )

    opt_updates: dict[str, Any] = {}
    if migrated:
        opt_updates["display"] = cur_display
    raw_lg = (getattr(uh_entry, "options", None) or {}).get("light_groups")
    new_lg, applied_lg_rewrites = _rewrite_light_groups(raw_lg, applied_switch_to_light)
    if applied_lg_rewrites:
        opt_updates["light_groups"] = new_lg
    rt = getattr(uh_entry, "runtime_data", None)
    if opt_updates:
        if rt is not None and migrated and isinstance(getattr(rt, "applied_options", None), dict):
            # Coalesce display rebuild into the explicit per-DID _rebuild_entities loop below.
            rt.applied_options = {**rt.applied_options, "display": dict(cur_display)}
        update_entry_options(hass, uh_entry, **opt_updates)

    for sax_entry_id in winner_entries_to_remove:
        await _async_remove_sax_entry(cfg_entries, sax_entry_id)

    for loser in losers:
        loser_id = loser["sax_entry_id"]
        loser_entry = cfg_entries.async_get_entry(loser_id) if cfg_entries and hasattr(cfg_entries, "async_get_entry") else None
        if not await _async_unload_sax_entry(cfg_entries, loser_entry):
            conflicts.append(
                {
                    "sax_entry_id": loser_id,
                    "light_entity_id": loser.get("sax_light_entity_id"),
                    "reason": "unload_failed",
                }
            )
            continue
        await _async_remove_sax_entry(cfg_entries, loser_id)
        loser_light = loser.get("sax_light_entity_id")
        if loser_light:
            reg_e = get_entity_entry(ent_reg, loser_light)
            if (
                reg_e is not None
                and getattr(reg_e, "platform", None) == "switch_as_x"
                and getattr(reg_e, "config_entry_id", None) == loser_id
            ):
                ent_reg.async_remove(loser_light)
        removed_duplicates.append(
            {
                "sax_entry_id": loser_id,
                "source_entity_id": loser["source_entity_id"],
                "light_entity_id": loser_light,
            }
        )

    rebuilt_dids: list[str] = []
    if rt is not None and affected_dids:
        rebuild_fn = getattr(rt, "_rebuild_entities", None)
        if callable(rebuild_fn):
            for did in sorted(affected_dids):
                await maybe_await(rebuild_fn(did))
                rebuilt_dids.append(did)

    smartcore_refreshed = False
    sc = getattr(rt, "attached_smartcore", None) if rt is not None else None
    if sc is not None and (migrated or removed_duplicates):
        sync_fn = getattr(sc, "sync_all_to_switchboard", None)
        if callable(sync_fn):
            sync_fn("ha")
            smartcore_refreshed = True
        for attr in ("_hap", "_matter"):
            bridge = getattr(sc, attr, None)
            if bridge is not None and getattr(bridge, "_running", False):
                ref_fn = getattr(bridge, "async_refresh_devices", None)
                if callable(ref_fn):
                    await maybe_await(ref_fn())
                    smartcore_refreshed = True

    return {
        "ok": True,
        "applied": bool(migrated or removed_duplicates),
        "backup": backup_info,
        "migrated": migrated,
        "removed_duplicates": removed_duplicates,
        "conflicts": conflicts,
        "light_group_rewrites": applied_lg_rewrites,
        "rebuilt_dids": rebuilt_dids,
        "smartcore_refreshed": smartcore_refreshed,
        "scan": scan,
    }


__all__ = ["async_migrate_switch_as_x", "async_scan_switch_as_x"]
