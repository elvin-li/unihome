"""Offline (stopped Home Assistant) scan, backup, apply and restore on ``.storage`` files."""

from __future__ import annotations

import functools
from collections.abc import Container, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ._common import atomic_write_json, clone_json, read_json_file
from .migrate_backup import MigrationError, build_backup_payload, load_backup_file, save_backup_file
from .migrate_model import (
    ConfigEntrySnapshot,
    DeviceSnapshot,
    EntitySnapshot,
    SnapshotBuckets,
    SUPPORTED_SOURCES,
    TARGET_DOMAIN,
    is_parked_backup_entity_id,
)
from .migrate_plan import (
    _collect_affected_snapshots,
    assemble_migration_plan,
    assert_plan_entries_current,
    build_apply_result,
    build_device_metadata_patch,
    build_dry_run_result,
    build_entity_metadata_patch,
    build_restore_result,
    build_snapshot_identities,
    classify_matches,
    locate_match,
    next_parked_entity_id,
    occupied_conflict,
    restore_order,
    validate_plan_sources,
)


def _read_storage_doc(storage_dir: Path, name: str) -> dict[str, Any]:
    path = storage_dir / name
    if not path.is_file():
        raise MigrationError(f"Missing HA storage file: {path}")
    doc = read_json_file(path, error_cls=MigrationError, label="JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("data"), dict):
        raise MigrationError(f"Unexpected HA storage structure in {path}")
    return doc


def _read_storage_optional(storage_dir: Path, name: str) -> dict[str, Any]:
    path = storage_dir / name
    if not path.is_file():
        return {}
    try:
        doc = read_json_file(path, error_cls=MigrationError, label="JSON")
        return doc if isinstance(doc, dict) else {}
    except MigrationError:
        return {}


def _rows_by(rows: Iterable[Any], key: str) -> dict[str, dict[str, Any]]:
    """Index registry rows (dicts with a truthy ``key``) by ``str(row[key])``."""
    return {str(r.get(key)): r for r in rows if isinstance(r, dict) and r.get(key)}


def _name_map(doc: Mapping[str, Any], list_key: str, id_key: str) -> dict[str, str]:
    """``{id: name}`` of an optional area / label / floor registry document."""
    return {
        str(r.get(id_key)): str(r.get("name") or "")
        for r in ((doc.get("data") or {}).get(list_key) or [])
        if isinstance(r, dict) and r.get(id_key)
    }


def _read_core_registries(storage_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    return (
        _read_storage_doc(storage_dir, "core.entity_registry"),
        _read_storage_doc(storage_dir, "core.device_registry"),
        _read_storage_doc(storage_dir, "core.config_entries"),
    )


def _load_offline_snapshots(
    config_dir: str | Path,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    base = Path(config_dir)
    storage_dir = base / ".storage"
    if not storage_dir.is_dir():
        raise MigrationError(f"Not a Home Assistant config directory (missing .storage): {base}")

    active_sources = tuple(sources) if sources else SUPPORTED_SOURCES
    ent_doc, dev_doc, cfg_doc = _read_core_registries(storage_dir)
    area_doc = _read_storage_optional(storage_dir, "core.area_registry")
    label_doc = _read_storage_optional(storage_dir, "core.label_registry")
    floor_doc = _read_storage_optional(storage_dir, "core.floor_registry")

    buckets = SnapshotBuckets(frozenset(active_sources))
    for raw in (cfg_doc.get("data") or {}).get("entries") or []:
        if isinstance(raw, dict):
            buckets.add_entry(ConfigEntrySnapshot.from_storage_row(raw))
    for raw in (dev_doc.get("data") or {}).get("devices") or []:
        if isinstance(raw, dict):
            buckets.add_device(DeviceSnapshot.from_storage_row(raw))
    for raw in (ent_doc.get("data") or {}).get("entities") or []:
        if isinstance(raw, dict):
            buckets.add_entity(EntitySnapshot.from_storage_row(raw))

    return {
        "config_dir": str(base),
        "sources": list(active_sources),
        "ent_doc": ent_doc,
        "dev_doc": dev_doc,
        "cfg_doc": cfg_doc,
        **buckets.as_dict(),
        "areas": _name_map(area_doc, "areas", "id"),
        "labels": _name_map(label_doc, "labels", "label_id"),
        "floors": _name_map(floor_doc, "floors", "floor_id"),
    }


_PLAN_SNAP_KEYS = (
    "config_dir",
    "sources",
    "source_entries",
    "target_entries",
    "source_devices",
    "target_devices",
    "source_entities",
    "target_entities",
    "areas",
    "labels",
    "floors",
)


def _plan_from_snapshots(snap: Mapping[str, Any]) -> dict[str, Any]:
    return assemble_migration_plan(**{k: snap[k] for k in _PLAN_SNAP_KEYS})


def _write_offline_registries(
    storage_dir: Path,
    ent_doc: Mapping[str, Any],
    dev_doc: Mapping[str, Any],
    cfg_doc: Mapping[str, Any],
    dirty: Container[str] | None = None,
) -> None:
    targets = [
        (storage_dir / name, doc)
        for name, doc in (
            ("core.entity_registry", ent_doc),
            ("core.device_registry", dev_doc),
            ("core.config_entries", cfg_doc),
        )
        if dirty is None or name in dirty
    ]
    prior: list[tuple[Path, bytes | None]] = [
        (p, p.read_bytes() if p.is_file() else None) for p, _ in targets
    ]
    written = 0
    try:
        for p, doc in targets:
            atomic_write_json(p, doc)
            written += 1
    except BaseException:
        for p, prev_bytes in prior[:written]:
            try:
                if prev_bytes is None:
                    p.unlink(missing_ok=True)
                else:
                    p.write_bytes(prev_bytes)
            except OSError:
                pass
        raise


def offline_scan(config_dir: str | Path, sources: Sequence[str] | None = None) -> dict[str, Any]:
    return _plan_from_snapshots(_load_offline_snapshots(config_dir, sources))


def offline_create_backup(
    config_dir: str | Path,
    plan: Mapping[str, Any] | None = None,
    *,
    tag: str | None = None,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    snap = _load_offline_snapshots(config_dir, sources)
    if plan is None:
        plan = _plan_from_snapshots(snap)
    ents, devs, cfgs = _collect_affected_snapshots(
        plan, snap["all_entities_by_id"], snap["devices_by_id"], snap["entries_by_id"]
    )
    payload = build_backup_payload(
        sources=plan.get("sources") or snap["sources"],
        entity_snapshots=ents,
        device_snapshots=devs,
        entry_snapshots=cfgs,
        plan=plan,
        tag=tag,
    )
    save_backup_file(config_dir, payload)
    return payload


def _index_entity_rows(
    rows: Sequence[dict[str, Any]],
) -> tuple[dict[tuple[Any, Any], list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Pre-index entity registry rows by ``(platform, unique_id)`` and ``entity_id``."""
    by_plat_uid: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    by_eid: dict[str, dict[str, Any]] = {}
    for row in rows:
        plat, uid = row.get("platform"), row.get("unique_id")
        if plat and uid:
            by_plat_uid.setdefault((plat, uid), []).append(row)
        eid = row.get("entity_id")
        if eid:
            by_eid.setdefault(eid, row)
    return by_plat_uid, by_eid


def _find_offline_entity_row(
    rows: Sequence[dict[str, Any]],
    entity_id: str,
    platform: str | None = None,
    unique_id: str | None = None,
    *,
    registry_id: str | None = None,
) -> dict[str, Any] | None:
    """Strictly locate an entity row by ``(platform, unique_id)`` (and ``registry_id`` when recorded)."""
    if not platform or not unique_id:
        return None
    dom = entity_id.split(".", 1)[0] if "." in str(entity_id) else ""
    for row in rows:
        eid = str(row.get("entity_id") or "")
        if row.get("platform") != platform or row.get("unique_id") != unique_id:
            continue
        if dom and eid.split(".", 1)[0] != dom:
            continue
        if registry_id is not None and row.get("id") != registry_id:
            return None
        return row
    return None


def _get_offline_occupant(rows: list[dict[str, Any]], entity_id: str) -> dict[str, Any] | None:
    return next((row for row in rows if row.get("entity_id") == entity_id), None)


def _count_entity_ids(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        eid = str(row.get("entity_id") or "")
        if eid:
            counts[eid] = counts.get(eid, 0) + 1
    return counts


def _reassign_entity_id(
    row: dict[str, Any],
    old_eid: str,
    new_eid: str,
    existing_eids: set[str],
    by_eid: dict[str, dict[str, Any]] | None = None,
    *,
    eid_counts: dict[str, int] | None = None,
) -> None:
    actual_old = str(row.get("entity_id") or old_eid)
    if eid_counts is not None:
        rem = eid_counts.get(actual_old, 0) - 1
        if rem > 0:
            eid_counts[actual_old] = rem
        else:
            eid_counts.pop(actual_old, None)
            existing_eids.discard(actual_old)
        eid_counts[new_eid] = eid_counts.get(new_eid, 0) + 1
    elif by_eid is None:
        existing_eids.discard(actual_old)
    existing_eids.add(new_eid)
    row["entity_id"] = new_eid
    if by_eid is not None:
        if by_eid.get(actual_old) is row:
            by_eid.pop(actual_old, None)
        if eid_counts is None and actual_old not in by_eid:
            existing_eids.discard(actual_old)
        by_eid[new_eid] = row


def _park_entity_row(
    row: dict[str, Any],
    orig_eid: str,
    existing_eids: set[str],
    *,
    disable: bool = False,
    by_eid: dict[str, dict[str, Any]] | None = None,
    eid_counts: dict[str, int] | None = None,
) -> str:
    parked = next_parked_entity_id(orig_eid, existing_eids)
    _reassign_entity_id(row, orig_eid, parked, existing_eids, by_eid=by_eid, eid_counts=eid_counts)
    if disable:
        row["disabled_by"] = "user"
    return parked


def offline_apply_migration(
    config_dir: str | Path,
    plan: Mapping[str, Any] | None = None,
    *,
    backup: bool = True,
    disable_source_entries: bool = False,
    disable_source_entities: bool = True,
    rename_entity_ids: bool = True,
    copy_metadata: bool = True,
    dry_run: bool = False,
    tag: str | None = None,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    snap = _load_offline_snapshots(config_dir, sources)
    if plan is None:
        plan = _plan_from_snapshots(snap)
    else:
        validate_plan_sources(plan, sources)

    storage_dir = Path(config_dir) / ".storage"
    ent_doc, dev_doc, cfg_doc = snap["ent_doc"], snap["dev_doc"], snap["cfg_doc"]
    ent_rows: list[dict[str, Any]] = ent_doc["data"]["entities"]
    dev_rows: list[dict[str, Any]] = dev_doc["data"]["devices"]
    cfg_rows: list[dict[str, Any]] = cfg_doc["data"]["entries"]
    cfg_by_id = _rows_by(cfg_rows, "entry_id")

    assert_plan_entries_current(
        plan, lambda cid: ((row := cfg_by_id.get(cid)) is not None, (row or {}).get("domain"))
    )

    by_plat_uid, by_eid = _index_entity_rows(ent_rows)
    _locate = functools.partial(
        locate_match,
        find=lambda eid, platform, uid, reg_id: _find_offline_entity_row(
            by_plat_uid.get((platform, uid), ()), eid, platform, uid, registry_id=reg_id
        ),
        occupant=by_eid.get,
        found=lambda row: (str(row["entity_id"]), row.get("disabled_by")),
        occupant_ident=lambda row: (str(row.get("platform") or ""), str(row.get("unique_id") or "")),
    )
    classified, already_migrated, conflicts = classify_matches(
        plan.get("matches") or [],
        sources,
        _locate,
        rename_entity_ids=rename_entity_ids,
        disable_source_entities=disable_source_entities,
    )

    if dry_run:
        return build_dry_run_result(
            plan,
            backup=backup,
            disable_source_entries=disable_source_entries,
            disable_source_entities=disable_source_entities,
            rename_entity_ids=rename_entity_ids,
            copy_metadata=copy_metadata,
            already_migrated=already_migrated,
            conflicts=conflicts,
        )

    src_entry_ids_to_disable = (
        [
            str(e["entry_id"])
            for e in (plan.get("source_entries") or [])
            if e.get("entry_id") and cfg_by_id.get(str(e["entry_id"]), {}).get("disabled_by") is None
        ]
        if disable_source_entries
        else []
    )

    if not classified and not src_entry_ids_to_disable:
        return build_apply_result(plan, already_migrated=already_migrated, conflicts=conflicts)

    backup_id: str | None = None
    if backup:
        bkp = offline_create_backup(config_dir, plan, tag=tag, sources=sources)
        backup_id = bkp["backup_id"]
        load_backup_file(config_dir, backup_id)

    eid_counts = _count_entity_ids(ent_rows)
    existing_eids = set(eid_counts)
    handed_over: list[dict[str, str]] = []
    disabled_entities: list[str] = []
    metadata_copied: list[str] = []
    dirty: set[str] = set()

    for _m, src_row, tgt_row in classified:
        orig_src_eid = str(src_row["entity_id"])
        orig_tgt_eid = str(tgt_row["entity_id"])
        if is_parked_backup_entity_id(orig_src_eid):
            continue

        if copy_metadata:
            patch = build_entity_metadata_patch(src_row, tgt_row)
            if any(tgt_row.get(k) != v for k, v in patch.items()):
                tgt_row.update(patch)
                dirty.add("core.entity_registry")
            metadata_copied.append(orig_tgt_eid)

        if rename_entity_ids and orig_src_eid != orig_tgt_eid:
            parked = _park_entity_row(
                src_row,
                orig_src_eid,
                existing_eids,
                disable=disable_source_entities,
                by_eid=by_eid,
                eid_counts=eid_counts,
            )
            if disable_source_entities:
                disabled_entities.append(parked)
            _reassign_entity_id(
                tgt_row,
                orig_tgt_eid,
                orig_src_eid,
                existing_eids,
                by_eid=by_eid,
                eid_counts=eid_counts,
            )
            handed_over.append({"from": orig_tgt_eid, "to": orig_src_eid, "parked_source": parked})
            dirty.add("core.entity_registry")
        elif disable_source_entities:
            src_row["disabled_by"] = "user"
            disabled_entities.append(orig_src_eid)
            dirty.add("core.entity_registry")

    if copy_metadata and classified:
        dev_map = _rows_by(dev_rows, "id")
        for dm in plan.get("device_matches") or []:
            sd, td = dev_map.get(dm["source_device_id"]), dev_map.get(dm["target_device_id"])
            if sd and td:
                patch = build_device_metadata_patch(sd, td)
                if any(td.get(k) != v for k, v in patch.items()):
                    td.update(patch)
                    dirty.add("core.device_registry")

    disabled_entries: list[str] = []
    if src_entry_ids_to_disable:
        target_set = set(src_entry_ids_to_disable)
        for cfg in cfg_rows:
            if cfg.get("entry_id") in target_set:
                cfg["disabled_by"] = "user"
                disabled_entries.append(str(cfg["entry_id"]))
                dirty.add("core.config_entries")

    _write_offline_registries(storage_dir, ent_doc, dev_doc, cfg_doc, dirty)

    return build_apply_result(
        plan,
        already_migrated=already_migrated,
        conflicts=conflicts,
        backup_id=backup_id,
        handed_over=handed_over,
        metadata_copied=metadata_copied,
        disabled_entities=disabled_entities,
        disabled_entries=disabled_entries,
    )


_RESTORE_ENT_SCALARS = ("name", "icon", "area_id", "disabled_by", "hidden_by")


def _restore_indexed_rows(
    rows: list[dict[str, Any]],
    snaps: Sequence[Mapping[str, Any]],
    id_key: str,
    scalar_keys: Sequence[str],
    list_keys: Sequence[str] = (),
) -> list[str]:
    by_id = _rows_by(rows, id_key)
    restored: list[str] = []
    for snap in snaps:
        row = by_id.get(str(snap.get(id_key) or ""))
        if row is None:
            continue
        for k in scalar_keys:
            row[k] = snap.get(k)
        for k in list_keys:
            row[k] = list(snap.get(k) or [])
        restored.append(str(snap[id_key]))
    return restored


def offline_restore_backup(config_dir: str | Path, backup_id_or_path: str | Path) -> dict[str, Any]:
    payload = load_backup_file(config_dir, backup_id_or_path)
    snap_data = payload["snapshot"]
    ent_snaps = snap_data.get("entity_registry") or []
    dev_snaps = snap_data.get("device_registry") or []
    cfg_snaps = snap_data.get("config_entries") or []

    storage_dir = Path(config_dir) / ".storage"
    ent_doc, dev_doc, cfg_doc = _read_core_registries(storage_dir)
    ent_rows: list[dict[str, Any]] = ent_doc["data"]["entities"]
    dev_rows: list[dict[str, Any]] = dev_doc["data"]["devices"]
    cfg_rows: list[dict[str, Any]] = cfg_doc["data"]["entries"]
    eid_counts = _count_entity_ids(ent_rows)
    existing_eids = set(eid_counts)
    by_plat_uid, by_eid = _index_entity_rows(ent_rows)
    snapshot_identities = build_snapshot_identities(ent_snaps)

    restored_entities: list[str] = []
    conflicts: list[dict[str, Any]] = []

    for s in restore_order(ent_snaps):
        orig_eid = str(s["entity_id"])
        plat, uid = s.get("platform"), s.get("unique_id")
        row = _find_offline_entity_row(
            by_plat_uid.get((plat, uid), ()), orig_eid, plat, uid, registry_id=s.get("registry_id")
        )
        if row is None:
            continue
        cur_eid = str(row["entity_id"])
        if cur_eid != orig_eid:
            occupant = by_eid.get(orig_eid)
            if occupant is not None and occupant is not row:
                occ_ident = (str(occupant.get("platform") or ""), str(occupant.get("unique_id") or ""))
                if occ_ident not in snapshot_identities:
                    conflicts.append(occupied_conflict(s, orig_eid, occ_ident))
                    continue
                _park_entity_row(
                    occupant,
                    orig_eid,
                    existing_eids,
                    disable=(occupant.get("platform") == TARGET_DOMAIN),
                    by_eid=by_eid,
                    eid_counts=eid_counts,
                )
            _reassign_entity_id(row, cur_eid, orig_eid, existing_eids, by_eid=by_eid, eid_counts=eid_counts)
        for k in _RESTORE_ENT_SCALARS:
            row[k] = s.get(k)
        row["labels"] = list(s.get("labels") or [])
        row["aliases"] = list(s.get("aliases") or [])
        row["options"] = clone_json(s.get("options") or {})
        restored_entities.append(orig_eid)

    restored_devices = _restore_indexed_rows(
        dev_rows, dev_snaps, "id", ("area_id", "name_by_user"), ("labels",)
    )
    restored_entries = _restore_indexed_rows(cfg_rows, cfg_snaps, "entry_id", ("disabled_by",))

    dirty: set[str] = set()
    if restored_entities:
        dirty.add("core.entity_registry")
    if restored_devices:
        dirty.add("core.device_registry")
    if restored_entries:
        dirty.add("core.config_entries")
    _write_offline_registries(storage_dir, ent_doc, dev_doc, cfg_doc, dirty)

    return build_restore_result(
        backup_id=payload["backup_id"],
        conflicts=conflicts,
        restored_entities=restored_entities,
        restored_devices=restored_devices,
        restored_entries=restored_entries,
    )
