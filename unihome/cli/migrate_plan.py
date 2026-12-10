"""Migration plan assembly plus the apply/restore steps shared by live and offline runs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._common import clone_json, dedup_lookup, merge_unique_sorted
from .migrate_backup import BACKUP_SCHEMA_VERSION, MigrationStalePlanError
from .migrate_model import (
    ConfigEntrySnapshot,
    DeviceSnapshot,
    EntitySnapshot,
    TARGET_DOMAIN,
    is_parked_backup_entity_id,
    strip_migrated_backup_suffix,
)
from .migrate_match import match_devices, _match_entities_for_devices
from .migrate_refs import evaluate_references_for_options, scan_references_report


def assemble_migration_plan(
    *,
    config_dir: str | Path,
    sources: Sequence[str],
    source_entries: Sequence[ConfigEntrySnapshot],
    target_entries: Sequence[ConfigEntrySnapshot],
    source_devices: Sequence[DeviceSnapshot],
    target_devices: Sequence[DeviceSnapshot],
    source_entities: Sequence[EntitySnapshot],
    target_entities: Sequence[EntitySnapshot],
    areas: Mapping[str, str] | None = None,
    labels: Mapping[str, str] | None = None,
    floors: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build a complete migration plan dict from normalized snapshots."""
    target_devices_by_id = {d.id: d for d in target_devices}
    dev_matches, unmatched_devs = match_devices(source_devices, target_devices)
    matches, cross_domain, unmatched_ents = _match_entities_for_devices(
        source_entities,
        target_entities,
        dev_matches,
        target_devices_by_id,
        sources=sources,
    )

    matches_by_src = {m["source_entity_id"]: m for m in matches}
    cross_by_src = {m["source_entity_id"]: m for m in cross_domain}
    references, unscanned = scan_references_report(
        config_dir,
        [e.entity_id for e in source_entities],
        matches_by_source=matches_by_src,
        cross_by_source=cross_by_src,
        source_entities=source_entities,
        device_matches=dev_matches,
        rename_entity_ids=True,
        disable_source_entities=True,
        disable_source_entries=False,
    )
    _, preserved_refs, manual_refs = evaluate_references_for_options(
        references,
        rename_entity_ids=True,
        disable_source_entities=True,
        disable_source_entries=False,
    )

    by_source: dict[str, dict[str, int]] = {}
    for s in sources:
        by_source[s] = {
            "devices": 0,
            "matched_devices": 0,
            "entities": 0,
            "exact_matches": 0,
            "cross_domain": 0,
            "unmatched": 0,
        }
    for sd in source_devices:
        dom = sd.primary_domain()
        if dom in by_source:
            by_source[dom]["devices"] += 1
            if sd.id in dev_matches:
                by_source[dom]["matched_devices"] += 1
    for se in source_entities:
        if se.platform in by_source:
            by_source[se.platform]["entities"] += 1
    for m in matches:
        p = m["source_platform"]
        if p in by_source:
            by_source[p]["exact_matches"] += 1
    for c in cross_domain:
        p = c["source_platform"]
        if p in by_source:
            by_source[p]["cross_domain"] += 1
    for u in unmatched_ents:
        p = u["platform"]
        if p in by_source:
            by_source[p]["unmatched"] += 1

    device_pairs = []
    for sd in source_devices:
        if sd.id in dev_matches:
            td, by, conf = dev_matches[sd.id]
            device_pairs.append({
                "source_device_id": sd.id,
                "source_domain": sd.primary_domain(),
                "source_name": sd.name_by_user or sd.name or sd.id,
                "source_model": sd.model or "",
                "target_device_id": td.id,
                "target_name": td.name_by_user or td.name or td.id,
                "target_model": td.model or "",
                "match_by": by,
                "confidence": conf,
            })

    warnings = [c["warning"] for c in cross_domain]
    warnings.extend(
        ref["warning"]
        for ref in references
        if ref["status"] == "rename_warning" and ref.get("warning")
    )

    return {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "scanned_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "config_dir": str(config_dir),
        "sources": list(sources),
        "source_entries": [e.to_dict() for e in source_entries],
        "target_entries": [e.to_dict() for e in target_entries],
        "device_matches": device_pairs,
        "unmatched_devices": [d.to_dict() for d in unmatched_devs],
        "matches": matches,
        "cross_domain": cross_domain,
        "unmatched": unmatched_ents,
        "references": references,
        "preserved": preserved_refs,
        "needs_manual_update": manual_refs,
        "unscanned": unscanned,
        "warnings": warnings,
        "by_source": by_source,
        "registries": {
            "areas": len(areas or {}),
            "labels": len(labels or {}),
            "floors": len(floors or {}),
        },
        "counts": {
            "source_devices": len(source_devices),
            "matched_devices": len(device_pairs),
            "source_entities": len(source_entities),
            "matched_entities": len(matches),
            "already_migrated": sum(1 for se in source_entities if is_parked_backup_entity_id(se.entity_id)),
            "cross_domain": len(cross_domain),
            "unmatched_entities": len(unmatched_ents),
            "references_total": len(references),
            "references_preserved": len(preserved_refs),
            "references_warn": len(manual_refs),
            "references_needs_manual_update": len(manual_refs),
            "references_unscanned": len(unscanned),
        },
    }


def _collect_affected_snapshots(
    plan: Mapping[str, Any],
    all_entities_by_id: Mapping[str, EntitySnapshot],
    devices_by_id: Mapping[str, DeviceSnapshot],
    entries_by_id: Mapping[str, ConfigEntrySnapshot],
) -> tuple[list[EntitySnapshot], list[DeviceSnapshot], list[ConfigEntrySnapshot]]:
    ent_ids: list[str] = []
    dev_ids: list[str] = []
    entry_ids: list[str] = []

    for m in plan.get("matches") or []:
        ent_ids.extend([m["source_entity_id"], m["target_entity_id"]])
        if m.get("source_device_id"):
            dev_ids.append(m["source_device_id"])
        if m.get("target_device_id"):
            dev_ids.append(m["target_device_id"])
        if m.get("source_config_entry_id"):
            entry_ids.append(m["source_config_entry_id"])
        if m.get("target_config_entry_id"):
            entry_ids.append(m["target_config_entry_id"])
    for dm in plan.get("device_matches") or []:
        dev_ids.extend([dm["source_device_id"], dm["target_device_id"]])
    entry_ids.extend(ce["entry_id"] for ce in (plan.get("source_entries") or []) if ce.get("entry_id"))
    entry_ids.extend(ce["entry_id"] for ce in (plan.get("target_entries") or []) if ce.get("entry_id"))

    return (
        dedup_lookup(ent_ids, all_entities_by_id),
        dedup_lookup(dev_ids, devices_by_id),
        dedup_lookup(entry_ids, entries_by_id),
    )


def next_parked_entity_id(entity_id: str, existing_ids: Mapping[str, Any] | set[str]) -> str:
    """Choose a collision-free ``<entity_id>_migrated_backup`` name without stacking suffixes."""
    base = strip_migrated_backup_suffix(entity_id) or str(entity_id)
    candidate = f"{base}_migrated_backup"
    if candidate not in existing_ids:
        return candidate
    idx = 2
    while f"{candidate}_{idx}" in existing_ids:
        idx += 1
    return f"{candidate}_{idx}"


def validate_plan_sources(plan: Mapping[str, Any], sources: Sequence[str] | None) -> None:
    """Raise ``MigrationStalePlanError`` if explicitly passed ``sources`` differs from the plan."""
    if sources is None:
        return
    plan_sources = plan.get("sources") or ()
    if set(sources) != set(plan_sources):
        raise MigrationStalePlanError(
            f"Migration plan sources {sorted(plan_sources)} do not match requested sources {sorted(sources)}"
        )


def validate_match_record(match: Mapping[str, Any], sources: Sequence[str] | None = None) -> None:
    """Validate that a plan match contains required identity fields and matching sources."""
    if not match.get("source_platform") or not match.get("source_unique_id") or not match.get("target_unique_id"):
        raise MigrationStalePlanError(
            f"Migration plan match for {match.get('source_entity_id')!r} is missing identity fields; please re-scan."
        )
    if (
        sources is not None
        and match.get("sources") is not None
        and match.get("sources") != []
        and set(sources) != set(match["sources"])
    ):
        raise MigrationStalePlanError(
            "Migration plan match sources do not match requested sources; please re-scan."
        )


def classify_match_action(
    match: Mapping[str, Any],
    src_found: tuple[str, Any] | None,
    tgt_found: tuple[str, Any] | None,
    occ_found: tuple[str, str] | None,
    *,
    rename_entity_ids: bool,
    disable_source_entities: bool,
) -> tuple[str, dict[str, Any] | None]:
    """Classify a plan match as ``'apply'``, ``'already_migrated'``, or ``'conflict'``, or raise ``MigrationStalePlanError``."""
    want_src_eid = str(match["source_entity_id"])
    want_tgt_eid = str(match["target_entity_id"])
    if src_found is None or tgt_found is None:
        raise MigrationStalePlanError(
            f"Plan entity {want_src_eid} -> {want_tgt_eid} no longer matches current registry identities; please re-scan."
        )

    src_eid, src_disabled = src_found
    tgt_eid, tgt_disabled = tgt_found

    if is_parked_backup_entity_id(src_eid) or (
        rename_entity_ids and is_parked_backup_entity_id(want_src_eid)
    ):
        return "already_migrated", None

    if tgt_eid == want_src_eid and tgt_disabled is None and (src_eid != want_src_eid or src_disabled is not None):
        return "already_migrated", None
    if (
        not rename_entity_ids
        and tgt_eid == want_tgt_eid
        and tgt_disabled is None
        and disable_source_entities
        and src_disabled is not None
    ):
        return "already_migrated", None

    if occ_found is not None:
        occ_plat, occ_uid = occ_found
        is_src = occ_plat == match.get("source_platform") and occ_uid == match.get("source_unique_id")
        is_tgt = occ_plat == TARGET_DOMAIN and occ_uid == match.get("target_unique_id")
        if not is_src and not is_tgt:
            return "conflict", {
                "reason": "occupied_by_third_party",
                "entity_id": want_src_eid,
                "source_entity_id": want_src_eid,
                "target_entity_id": want_tgt_eid,
                "occupant_platform": occ_plat,
                "occupant_unique_id": occ_uid,
            }

    if src_eid != want_src_eid and occ_found is None:
        raise MigrationStalePlanError(
            f"Source entity {want_src_eid} moved to {src_eid}; please re-scan."
        )
    if tgt_eid != want_tgt_eid and tgt_eid != want_src_eid:
        raise MigrationStalePlanError(
            f"Target entity {want_tgt_eid} moved to {tgt_eid}; please re-scan."
        )

    return "apply", None


def build_dry_run_result(
    plan: Mapping[str, Any],
    *,
    backup: bool,
    disable_source_entries: bool,
    disable_source_entities: bool,
    rename_entity_ids: bool,
    copy_metadata: bool,
    already_migrated: Sequence[str] = (),
    conflicts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Assemble a dry-run preview dict with dynamically evaluated reference categories."""
    matches = list(plan.get("matches") or [])
    skipped = list(plan.get("cross_domain") or [])
    handovers = [
        {
            "source_entity_id": m["source_entity_id"],
            "target_entity_id": m["target_entity_id"],
            "would_rename": bool(rename_entity_ids and m["source_entity_id"] != m["target_entity_id"]),
            "would_disable_source": bool(disable_source_entities),
            "would_copy_metadata": bool(copy_metadata),
        }
        for m in matches
    ]
    entries_to_disable = (
        [e["entry_id"] for e in (plan.get("source_entries") or []) if e.get("entry_id")]
        if disable_source_entries
        else []
    )
    eval_refs, preserved_refs, manual_refs = evaluate_references_for_options(
        plan.get("references") or [],
        rename_entity_ids=rename_entity_ids,
        disable_source_entities=disable_source_entities,
        disable_source_entries=disable_source_entries,
    )
    unscanned = list(plan.get("unscanned") or [])
    return {
        "applied": False,
        "dry_run": True,
        "would_backup": bool(backup),
        "backup_id": None,
        "entity_handovers": handovers,
        "skipped_cross_domain": skipped,
        "config_entries_to_disable": entries_to_disable,
        "already_migrated": bool(already_migrated) and len(already_migrated) == len(matches) and not conflicts,
        "already_migrated_count": len(already_migrated),
        "conflicts": [dict(c) for c in conflicts],
        "references": eval_refs,
        "preserved": preserved_refs,
        "needs_manual_update": manual_refs,
        "unscanned": unscanned,
        "reference_counts": {
            "total": len(eval_refs),
            "preserved": len(preserved_refs),
            "needs_manual_update": len(manual_refs),
            "unscanned": len(unscanned),
        },
        "warnings": list(plan.get("warnings") or []),
    }


def build_snapshot_identities(ent_snaps: Sequence[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """Return ``{(platform, unique_id)}`` for all entities captured in a backup snapshot."""
    return {
        (str(s.get("platform") or ""), str(s.get("unique_id") or ""))
        for s in ent_snaps
        if s.get("platform") and s.get("unique_id")
    }


def assert_plan_entries_current(
    plan: Mapping[str, Any], lookup: Callable[[str], tuple[bool, Any]]
) -> None:
    """Raise ``MigrationStalePlanError`` when a planned config entry is gone or changed domain.

    ``lookup(entry_id)`` returns ``(exists, domain)`` for the current registry.
    """
    for ce in list(plan.get("source_entries") or []) + list(plan.get("target_entries") or []):
        cid = ce.get("entry_id")
        if not cid:
            continue
        exists, domain = lookup(str(cid))
        if not exists or (ce.get("domain") and domain != ce.get("domain")):
            raise MigrationStalePlanError(f"Config entry {cid} no longer matches plan; please re-scan.")


def classify_matches(
    matches: Iterable[Mapping[str, Any]],
    sources: Sequence[str] | None,
    locate: Callable[[Mapping[str, Any]], tuple[Any, Any, Any, Any, Any]],
    *,
    rename_entity_ids: bool,
    disable_source_entities: bool,
) -> tuple[list[tuple[Mapping[str, Any], Any, Any]], list[str], list[dict[str, Any]]]:
    """Sort plan matches into ``(to_apply, already_migrated_ids, conflicts)``.

    ``locate(match)`` returns ``(src, tgt, src_found, tgt_found, occ_found)``: the
    registry rows (or ``None``) and the identity tuples ``classify_match_action`` reads.
    """
    classified: list[tuple[Mapping[str, Any], Any, Any]] = []
    already_migrated: list[str] = []
    conflicts: list[dict[str, Any]] = []
    for m in matches:
        validate_match_record(m, sources)
        src, tgt, src_found, tgt_found, occ_found = locate(m)
        action, conflict = classify_match_action(
            m,
            src_found,
            tgt_found,
            occ_found,
            rename_entity_ids=rename_entity_ids,
            disable_source_entities=disable_source_entities,
        )
        if action == "already_migrated":
            already_migrated.append(str(m["source_entity_id"]))
        elif action == "conflict" and conflict is not None:
            conflicts.append(conflict)
        elif src is not None and tgt is not None:
            classified.append((m, src, tgt))
    return classified, already_migrated, conflicts


def locate_match(
    m: Mapping[str, Any],
    *,
    find: Callable[[str, Any, Any, Any], Any],
    occupant: Callable[[str], Any],
    found: Callable[[Any], tuple[str, Any]],
    occupant_ident: Callable[[Any], tuple[str, str]],
) -> tuple[Any, Any, Any, Any, Any]:
    """``classify_matches`` locator built from registry accessors.

    ``find(entity_id, platform, unique_id, registry_id)`` returns a registry row or
    ``None``; ``found(row)`` gives ``(entity_id, disabled_by)`` and
    ``occupant_ident(row)`` gives ``(platform, unique_id)``.
    """
    src = find(
        m["source_entity_id"],
        m.get("source_platform"),
        m.get("source_unique_id"),
        m.get("source_registry_id"),
    )
    tgt = find(
        m["target_entity_id"],
        TARGET_DOMAIN,
        m.get("target_unique_id"),
        m.get("target_registry_id"),
    )
    occ = occupant(m["source_entity_id"])
    return (
        src,
        tgt,
        found(src) if src is not None else None,
        found(tgt) if tgt is not None else None,
        occupant_ident(occ) if occ is not None else None,
    )


def build_apply_result(
    plan: Mapping[str, Any],
    *,
    already_migrated: list[str],
    conflicts: list[dict[str, Any]],
    backup_id: str | None = None,
    handed_over: list[dict[str, str]] | None = None,
    metadata_copied: list[str] | None = None,
    disabled_entities: list[str] | None = None,
    disabled_entries: list[str] | None = None,
) -> dict[str, Any]:
    """Result dict of a (non dry-run) apply, shared by the live and offline paths."""
    handed_over = [] if handed_over is None else handed_over
    metadata_copied = [] if metadata_copied is None else metadata_copied
    disabled_entities = [] if disabled_entities is None else disabled_entities
    disabled_entries = [] if disabled_entries is None else disabled_entries
    did_mutate = bool(handed_over or disabled_entities or metadata_copied or disabled_entries)
    return {
        "applied": did_mutate,
        "dry_run": False,
        "already_migrated": bool(already_migrated) and not did_mutate and not conflicts,
        "already_migrated_count": len(already_migrated),
        "already_migrated_entities": already_migrated,
        "conflicts": conflicts,
        "backup_id": backup_id,
        "handed_over": handed_over,
        "metadata_copied": metadata_copied,
        "disabled_entities": disabled_entities,
        "disabled_entries": disabled_entries,
        "skipped_cross_domain": list(plan.get("cross_domain") or []),
        "warnings": list(plan.get("warnings") or []),
    }


def build_entity_metadata_patch(
    src_row: Mapping[str, Any], tgt_row: Mapping[str, Any]
) -> dict[str, Any]:
    """Build a registry update dict copying entity metadata from *src_row* to *tgt_row*."""
    patch: dict[str, Any] = {}
    for k in ("name", "icon", "area_id"):
        if src_row.get(k) is not None:
            patch[k] = src_row[k]
    for list_key in ("aliases", "labels"):
        patch[list_key] = merge_unique_sorted(tgt_row.get(list_key), src_row.get(list_key))
    src_opts = src_row.get("options") or {}
    if src_opts:
        merged_opts = dict(tgt_row.get("options") or {})
        merged_opts.update({k: clone_json(v) for k, v in src_opts.items() if isinstance(v, Mapping)})
        patch["options"] = merged_opts
    return patch


def build_device_metadata_patch(
    src_row: Mapping[str, Any], tgt_row: Mapping[str, Any]
) -> dict[str, Any]:
    """Build a registry update dict copying non-empty device metadata from *src_row* to *tgt_row*."""
    patch: dict[str, Any] = {}
    for k in ("area_id", "name_by_user"):
        if src_row.get(k) and not tgt_row.get(k):
            patch[k] = src_row[k]
    patch["labels"] = merge_unique_sorted(tgt_row.get("labels"), src_row.get("labels"))
    return patch


def restore_order(ent_snaps: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """UniHome entities first, so their restore frees the source entity ids."""
    target = [s for s in ent_snaps if s.get("platform") == TARGET_DOMAIN]
    source = [s for s in ent_snaps if s.get("platform") != TARGET_DOMAIN]
    return target + source


def occupied_conflict(
    snap: Mapping[str, Any], entity_id: str, occupant: tuple[str, str]
) -> dict[str, Any]:
    """Conflict record for a restore blocked by an entity outside the backup."""
    return {
        "reason": "occupied_by_third_party",
        "entity_id": entity_id,
        "expected_platform": snap.get("platform"),
        "expected_unique_id": snap.get("unique_id"),
        "occupant_platform": occupant[0],
        "occupant_unique_id": occupant[1],
    }


def build_restore_result(
    *,
    backup_id: Any,
    conflicts: list[dict[str, Any]],
    restored_entities: list[str],
    restored_devices: list[str],
    restored_entries: list[str],
) -> dict[str, Any]:
    """Result dict of a restore, shared by the live and offline paths."""
    return {
        "restored": len(conflicts) == 0,
        "partial": bool(conflicts and restored_entities),
        "conflicts": conflicts,
        "backup_id": backup_id,
        "restored_entities": restored_entities,
        "restored_devices": restored_devices,
        "restored_config_entries": restored_entries,
    }
