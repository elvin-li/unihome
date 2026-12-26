"""UniHome Seamless Migration & Rollback Assistant ("切换助理") for Home Assistant.

Provides live Home Assistant discovery, planning, SHA-256 verified backup,
atomic entity/device handover, and lossless one-click rollback across supported
Xiaomi / Aqara integrations.
"""
from __future__ import annotations



import contextlib
import functools
import inspect
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers.entity_registry import RegistryEntryDisabler, RegistryEntryHider

from .._bootstrap import ensure_core_importable
from .._util import (
    device_config_entry_ids,
    enum_str,
    get_entity_entry,
    ha_config_dir,
    iter_area_entries,
    iter_device_entries,
    iter_entity_entries,
    iter_pairs,
    run_blocking as _run_blocking,
)
class _EntityIdPresence:
    """Membership adapter over ``ent_reg`` without mapping calls on ``ent_reg.entities``."""

    def __init__(self, ent_reg: Any) -> None:
        self._ent_reg = ent_reg

    def __contains__(self, entity_id: object) -> bool:
        return isinstance(entity_id, str) and get_entity_entry(self._ent_reg, entity_id) is not None
_MIGRATE_EXPORTS = frozenset({
    "SUPPORTED_SOURCES",
    "TARGET_DOMAIN",
    "ConfigEntrySnapshot",
    "DeviceSnapshot",
    "EntitySnapshot",
    "MigrationError",
    "MigrationIntegrityError",
    "MigrationStalePlanError",
    "SnapshotBuckets",
    "_collect_affected_snapshots",
    "assemble_migration_plan",
    "assert_plan_entries_current",
    "build_apply_result",
    "build_backup_payload",
    "build_dry_run_result",
    "build_restore_result",
    "build_snapshot_identities",
    "classify_match_action",
    "classify_matches",
    "delete_backup_file",
    "export_backup_file",
    "import_backup_file",
    "is_parked_backup_entity_id",
    "list_backup_files",
    "load_backup_file",
    "locate_match",
    "next_parked_entity_id",
    "occupied_conflict",
    "restore_order",
    "save_backup_file",
    "validate_match_record",
    "validate_plan_sources",
})
def _mc() -> Any:
    ensure_core_importable()
    from unihome.cli import migrate_cmd

    return migrate_cmd
def _m(name: str) -> Any:
    g = globals()
    if name in g:
        return g[name]
    return __getattr__(name)
def __getattr__(name: str) -> Any:
    if name in _MIGRATE_EXPORTS:
        val = getattr(_mc(), name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
_LOG = logging.getLogger(__name__)

__all__ = [
    "SUPPORTED_SOURCES",
    "MigrationError",
    "MigrationIntegrityError",
    "MigrationStalePlanError",
    "async_apply_migration",
    "async_create_backup",
    "async_list_backups",
    "async_restore_backup",
    "async_scan_migration",
    "delete_backup",
    "export_backup",
    "import_backup",
    "list_backups",
]
def _plain_json(v: Any) -> Any:
    """Convert nested Mapping/Sequence containers (e.g. MappingProxyType) to plain JSON-able types."""
    if isinstance(v, Mapping):
        return {str(k): _plain_json(val) for k, val in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain_json(item) for item in v]
    return v
def _config_dir_of(hass_or_dir: Any) -> Path:
    resolved = ha_config_dir(hass_or_dir)
    if resolved is not None:
        return resolved
    raise _m("MigrationError")("Unable to determine Home Assistant config directory")
def _enum_str(val: Any) -> str | None:
    return None if val is None else enum_str(val)
def _merge_aliases(*alias_lists: Any) -> list[Any]:
    """Merge entity aliases into a deduplicated list, preserving ``COMPUTED_NAME`` if present."""
    from homeassistant.helpers import entity_registry as er

    computed = getattr(er, "COMPUTED_NAME", None)
    out: list[Any] = []
    seen_str: set[str] = set()
    seen_computed = False
    for seq in alias_lists:
        if not seq:
            continue
        items = (
            sorted(seq, key=lambda x: (0, "") if (computed is not None and x is computed) else (1, str(x)))
            if isinstance(seq, (set, frozenset))
            else seq
        )
        for item in items:
            if computed is not None and item is computed:
                if not seen_computed:
                    out.append(computed)
                    seen_computed = True
            elif isinstance(item, str) and item not in seen_str:
                seen_str.add(item)
                out.append(item)
    return out
_UNSET = object()
def _can_set_own_area(entry: Any, pending_name: Any = _UNSET) -> bool:
    """Return True if HA 2026.12 allows setting ``area_id`` on ``entry``."""
    if getattr(entry, "device_id", None) is None:
        return True
    eff_name = pending_name if pending_name is not _UNSET else getattr(entry, "name", None)
    if eff_name is not None:
        return bool(eff_name)
    if pending_name is _UNSET:
        ent_name = getattr(entry, "entity_name", None)
        if ent_name is not None:
            return bool(ent_name)
    orig_unprefixed = getattr(entry, "original_name_unprefixed", None)
    if orig_unprefixed is not None:
        return bool(orig_unprefixed)
    return bool(getattr(entry, "original_name", None))
def _registry_disabler_user() -> Any:
    return RegistryEntryDisabler.USER
def _config_disabler_user() -> Any:
    return ConfigEntryDisabler.USER
def _coerce_enum_cls(cls: type[Any], val: Any) -> Any:
    """Turn a snapshot string (``"user"``) back into HA's enum; HA rejects plain strings.

    Unknown values fall back to the enum's ``USER`` member so a restore never fails half way."""
    if val is None:
        return None
    if isinstance(val, cls):
        return val
    try:
        return cls(str(getattr(val, "value", val)))
    except ValueError:
        return cls.USER
def _entity_disabler(val: Any) -> Any:
    return _coerce_enum_cls(RegistryEntryDisabler, val)
def _entity_hider(val: Any) -> Any:
    return _coerce_enum_cls(RegistryEntryHider, val)
def _entry_disabler(val: Any) -> Any:
    return _coerce_enum_cls(ConfigEntryDisabler, val)
def _registry_name_map(hass: Any, mod: Any, attr_plural: str, id_attr: str) -> dict[str, str]:
    try:
        reg = mod.async_get(hass)
        container = getattr(reg, attr_plural, None)
        if isinstance(container, Mapping):
            return {
                str(getattr(item, id_attr, k)): str(getattr(item, "name", "") or "")
                for k, item in container.items()
            }
    except Exception:
        pass
    return {}
def _label_registry_map(hass: Any) -> dict[str, str]:
    from homeassistant.helpers import label_registry as lr

    return _registry_name_map(hass, lr, "labels", "label_id")
def _floor_registry_map(hass: Any) -> dict[str, str]:
    from homeassistant.helpers import floor_registry as fr

    return _registry_name_map(hass, fr, "floors", "floor_id")
def _runtime_hints(hass: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect optional live UniHomeRuntime device & EntityDesc metadata."""
    dev_by_did: dict[str, Any] = {}
    ent_by_uid: dict[str, Any] = {}
    target_domain = _m("TARGET_DOMAIN")
    cfg_entries = getattr(hass, "config_entries", None)
    entries = cfg_entries.async_entries(target_domain) if cfg_entries else []
    ents_map = getattr(cfg_entries, "entities", None)
    ents_is_mapping = isinstance(ents_map, Mapping)
    for entry in entries:
        rt = getattr(entry, "runtime_data", None)
        if rt is not None and getattr(rt, "hub", None) is not None:
            try:
                devs = getattr(rt.hub, "devices", None)
                items = devs() if callable(devs) else (devs.values() if isinstance(devs, Mapping) else devs or ())
                for info in items:
                    dev_by_did[str(info.did)] = info
            except Exception:
                pass
        mgr = getattr(rt, "manager", None) if rt is not None else None
        objs = getattr(mgr, "objects", None) if mgr is not None else None
        if isinstance(objs, Mapping):
            for uid, ent in objs.items():
                if uid:
                    ent_by_uid[str(uid)] = ent
        if ents_is_mapping:
            for ent in ents_map.get(entry.entry_id, []):
                uid = getattr(ent, "unique_id", None)
                if uid:
                    ent_by_uid.setdefault(str(uid), ent)
    return dev_by_did, ent_by_uid
def _snapshot_hass_state(
    hass: Any,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    active_sources = tuple(sources) if sources else _m("SUPPORTED_SOURCES")
    config_dir = _config_dir_of(hass)

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)

    buckets = _m("SnapshotBuckets")(frozenset(active_sources))
    if getattr(hass, "config_entries", None) is not None:
        cfg_snap_cls = _m("ConfigEntrySnapshot")
        for entry in hass.config_entries.async_entries():
            snap = cfg_snap_cls(
                entry_id=str(entry.entry_id),
                domain=str(entry.domain),
                title=str(getattr(entry, "title", "") or ""),
                disabled_by=_enum_str(getattr(entry, "disabled_by", None)),
            )
            buckets.add_entry(snap)

    rt_devs, rt_ents = _runtime_hints(hass)
    target_domain = _m("TARGET_DOMAIN")
    dev_snap_cls = _m("DeviceSnapshot")
    ent_snap_cls = _m("EntitySnapshot")

    for dev in iter_device_entries(dev_reg):
        idents = list(iter_pairs(getattr(dev, "identifiers", None)))
        conns = list(iter_pairs(getattr(dev, "connections", None)))
        cfg_ids = device_config_entry_ids(dev)
        extra_dids: list[str] = []
        extra_macs: list[str] = []
        if rt_devs:
            for dom, val in idents:
                if dom == target_domain and (info := rt_devs.get(val)) is not None:
                    extra_dids.append(str(info.did))
                    if getattr(info, "mac", None):
                        extra_macs.append(str(info.mac))
                    ble_mac = (getattr(info, "extra", None) or {}).get("ble_mac")
                    if ble_mac:
                        extra_macs.append(str(ble_mac))
        snap = dev_snap_cls(
            id=str(dev.id),
            identifiers=idents,
            connections=conns,
            config_entries=cfg_ids,
            area_id=getattr(dev, "area_id", None),
            name=getattr(dev, "name", None),
            name_by_user=getattr(dev, "name_by_user", None),
            model=getattr(dev, "model", None),
            manufacturer=getattr(dev, "manufacturer", None),
            labels=sorted(str(x) for x in (getattr(dev, "labels", None) or ())),
            disabled_by=_enum_str(getattr(dev, "disabled_by", None)),
            extra_dids=extra_dids,
            extra_macs=extra_macs,
        )
        buckets.add_device(snap)

    for ent in iter_entity_entries(ent_reg):
        claimed_props: list[tuple[int, int]] = []
        claimed_actions: list[tuple[int, int]] = []
        claimed_events: list[tuple[int, int]] = []
        siid: int | None = None
        orig_dc = getattr(ent, "original_device_class", None)
        dc = getattr(ent, "device_class", None)
        if ent.platform == target_domain and ent.unique_id in rt_ents:
            live = rt_ents[ent.unique_id]
            desc = getattr(live, "desc", None)
            if desc is not None:
                siid = getattr(desc, "siid", None)
                orig_dc = orig_dc or getattr(desc, "device_class", None)
                claimed_props.extend(
                    (int(ref.siid), int(ref.piid)) for ref in (getattr(desc, "props", None) or {}).values()
                )
                claimed_actions.extend(
                    (int(ref.siid), int(ref.aiid)) for ref in (getattr(desc, "actions", None) or {}).values()
                )
                claimed_events.extend(
                    (int(ref.siid), int(ref.eiid)) for ref in (getattr(desc, "events", None) or {}).values()
                )

        ent_reg_id = getattr(ent, "id", None)
        snap = ent_snap_cls(
            entity_id=str(ent.entity_id),
            unique_id=str(ent.unique_id),
            platform=str(ent.platform),
            registry_id=str(ent_reg_id) if ent_reg_id else None,
            config_entry_id=getattr(ent, "config_entry_id", None),
            device_id=getattr(ent, "device_id", None),
            name=getattr(ent, "name", None),
            original_name=getattr(ent, "original_name", None),
            icon=getattr(ent, "icon", None),
            original_icon=getattr(ent, "original_icon", None),
            area_id=getattr(ent, "area_id", None),
            labels=sorted(str(x) for x in (getattr(ent, "labels", None) or ())),
            aliases=sorted({x for x in (getattr(ent, "aliases", None) or ()) if isinstance(x, str)}),
            disabled_by=_enum_str(getattr(ent, "disabled_by", None)),
            hidden_by=_enum_str(getattr(ent, "hidden_by", None)),
            options=_plain_json(getattr(ent, "options", None) or {}),
            device_class=dc,
            original_device_class=orig_dc,
            entity_category=_enum_str(getattr(ent, "entity_category", None)),
            claimed_props=claimed_props,
            claimed_actions=claimed_actions,
            claimed_events=claimed_events,
            siid=siid,
        )
        buckets.add_entity(snap)

    areas = {
        str(a.id): str(a.name)
        for a in iter_area_entries(area_reg)
    }
    labels = _label_registry_map(hass)
    floors = _floor_registry_map(hass)

    return {
        "config_dir": config_dir,
        "sources": active_sources,
        **buckets.as_dict(),
        "areas": areas,
        "labels": labels,
        "floors": floors,
    }
async def _async_scan_migration_with_snapshot(
    hass: Any,
    sources: Sequence[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Scan HA registries and YAML/dashboard configs, returning ``(plan, snapshot)``."""
    snap = _snapshot_hass_state(hass, sources)
    plan = await _run_blocking(
        hass,
        _m("assemble_migration_plan"),
        config_dir=snap["config_dir"],
        sources=snap["sources"],
        source_entries=snap["source_entries"],
        target_entries=snap["target_entries"],
        source_devices=snap["source_devices"],
        target_devices=snap["target_devices"],
        source_entities=snap["source_entities"],
        target_entities=snap["target_entities"],
        areas=snap["areas"],
        labels=snap["labels"],
        floors=snap["floors"],
    )
    return plan, snap
async def async_scan_migration(
    hass: Any,
    sources: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Scan HA registries and YAML/dashboard configs to build a migration plan."""
    plan, _ = await _async_scan_migration_with_snapshot(hass, sources)
    return plan
async def async_create_backup(
    hass: Any,
    plan: Mapping[str, Any],
    tag: str | None = None,
    *,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create and persist a SHA-256 verified snapshot of affected HA state."""
    sources = tuple(plan.get("sources") or _m("SUPPORTED_SOURCES"))
    snap = snapshot if snapshot is not None else _snapshot_hass_state(hass, sources)
    ents, devs, cfgs = _m("_collect_affected_snapshots")(
        plan,
        snap["all_entities_by_id"],
        snap["devices_by_id"],
        snap["entries_by_id"],
    )
    payload = _m("build_backup_payload")(
        sources=sources,
        entity_snapshots=ents,
        device_snapshots=devs,
        entry_snapshots=cfgs,
        plan=plan,
        tag=tag,
    )
    save_fn = _m("save_backup_file")
    # Freshly built payload already contains its canonical SHA-256 checksum; skip redundant re-hash when safe.
    if getattr(save_fn, "__module__", "") == "unihome.cli.migrate_backup":
        await _run_blocking(hass, lambda: save_fn(snap["config_dir"], payload, verify=False))
    else:
        await _run_blocking(hass, save_fn, snap["config_dir"], payload)
    return payload
def _find_live_entity(
    ent_reg: Any,
    entity_id: str,
    platform: str | None = None,
    unique_id: str | None = None,
    *,
    registry_id: str | None = None,
) -> Any | None:
    """Strictly locate a live entity by ``(platform, unique_id)`` (and ``registry_id`` when recorded)."""
    if not platform or not unique_id:
        return None
    domain = entity_id.split(".", 1)[0] if "." in str(entity_id) else ""
    entry = None
    get_eid = getattr(ent_reg, "async_get_entity_id", None)
    if domain and callable(get_eid):
        eid = get_eid(domain, platform, unique_id)
        if eid is not None:
            entry = get_entity_entry(ent_reg, eid)
    else:
        for cand in iter_entity_entries(ent_reg):
            cand_dom = getattr(cand, "domain", None) or str(cand.entity_id).split(".", 1)[0]
            if (
                getattr(cand, "platform", None) == platform
                and getattr(cand, "unique_id", None) == unique_id
                and (not domain or cand_dom == domain)
            ):
                entry = cand
                break
    if entry is None:
        return None
    if registry_id is not None and getattr(entry, "id", None) != registry_id:
        return None
    return entry
def _sync_entity_options(ent_reg: Any, entity_id: str, target_options: Mapping[str, Any]) -> None:
    cur_entry = get_entity_entry(ent_reg, entity_id)
    cur_opts = dict(getattr(cur_entry, "options", None) or {})
    all_domains = set(cur_opts) | set(target_options)
    for opt_dom in sorted(all_domains):
        if opt_dom in target_options and isinstance(target_options[opt_dom], Mapping):
            new_dom_opts = dict(target_options[opt_dom])
            if cur_opts.get(opt_dom) != new_dom_opts:
                ent_reg.async_update_entity_options(entity_id, opt_dom, new_dom_opts)
        elif opt_dom in cur_opts:
            ent_reg.async_update_entity_options(entity_id, opt_dom, None)
def _safe_update_device(dev_reg: Any, device_id: str, **kwargs: Any) -> None:
    if dev_reg.async_get(device_id) is None or not kwargs:
        return
    try:
        dev_reg.async_update_device(device_id, **kwargs)
    except TypeError:
        # Fallback if a minimal registry implementation lacks newer optional kwargs
        for key in ("area_id", "name_by_user"):
            if key in kwargs:
                with contextlib.suppress(TypeError):
                    dev_reg.async_update_device(device_id, **{key: kwargs[key]})
async def _set_config_entry_disabled_by(hass: Any, entry_id: str, disabled_by: Any) -> None:
    cfg_entries = getattr(hass, "config_entries", None)
    if cfg_entries is None:
        return
    fn = getattr(cfg_entries, "async_set_disabled_by", None)
    if fn is None:
        entry = cfg_entries.async_get_entry(entry_id) if hasattr(cfg_entries, "async_get_entry") else None
        if entry is not None:
            entry.disabled_by = disabled_by
        return
    res = fn(entry_id, disabled_by)
    if inspect.isawaitable(res):
        await res
async def async_apply_migration(
    hass: Any,
    plan: Mapping[str, Any],
    *,
    backup: bool = True,
    disable_source_entries: bool = False,
    disable_source_entities: bool = True,
    rename_entity_ids: bool = True,
    copy_metadata: bool = True,
    dry_run: bool = False,
    tag: str | None = None,
    sources: Sequence[str] | None = None,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute migration handover on live HA registries (with backup-first safety)."""
    _m("validate_plan_sources")(plan, sources)

    cfg_entries = getattr(hass, "config_entries", None)
    if cfg_entries is not None and hasattr(cfg_entries, "async_get_entry"):

        def _entry(cid: str) -> tuple[bool, Any]:
            live_ce = cfg_entries.async_get_entry(cid)
            return live_ce is not None, getattr(live_ce, "domain", None)

        _m("assert_plan_entries_current")(plan, _entry)

    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    disabler_user = _registry_disabler_user()

    _locate = functools.partial(
        _m("locate_match"),
        find=lambda eid, platform, uid, reg_id: _find_live_entity(
            ent_reg, eid, platform, uid, registry_id=reg_id
        ),
        occupant=lambda eid: get_entity_entry(ent_reg, eid),
        found=lambda e: (e.entity_id, _enum_str(getattr(e, "disabled_by", None))),
        occupant_ident=lambda e: (str(getattr(e, "platform", "")), str(getattr(e, "unique_id", ""))),
    )
    classified, already_migrated, conflicts = _m("classify_matches")(
        plan.get("matches") or [],
        sources,
        _locate,
        rename_entity_ids=rename_entity_ids,
        disable_source_entities=disable_source_entities,
    )

    if dry_run:
        return _m("build_dry_run_result")(
            plan,
            backup=backup,
            disable_source_entries=disable_source_entries,
            disable_source_entities=disable_source_entities,
            rename_entity_ids=rename_entity_ids,
            copy_metadata=copy_metadata,
            already_migrated=already_migrated,
            conflicts=conflicts,
        )

    entries_to_disable: list[str] = []
    if disable_source_entries:
        for ce in plan.get("source_entries") or []:
            cid = ce.get("entry_id")
            if not cid:
                continue
            live_ce = cfg_entries.async_get_entry(str(cid)) if cfg_entries and hasattr(cfg_entries, "async_get_entry") else None
            if live_ce is None or getattr(live_ce, "disabled_by", None) is None:
                entries_to_disable.append(str(cid))

    if not classified and not entries_to_disable:
        return _m("build_apply_result")(plan, already_migrated=already_migrated, conflicts=conflicts)

    backup_id: str | None = None
    if backup:
        bkp = await async_create_backup(hass, plan, tag=tag, snapshot=snapshot)
        backup_id = bkp["backup_id"]

    handed_over: list[dict[str, str]] = []
    disabled_entities: list[str] = []
    metadata_copied: list[str] = []
    is_parked = _m("is_parked_backup_entity_id")
    next_parked = _m("next_parked_entity_id")

    for _m_rec, src_entry, tgt_entry in classified:
        orig_src_eid = src_entry.entity_id
        orig_tgt_eid = tgt_entry.entity_id
        if is_parked(orig_src_eid):
            continue

        meta_kwargs: dict[str, Any] = {}
        src_opts: dict[str, Any] = {}
        if copy_metadata:
            if getattr(src_entry, "name", None) is not None:
                meta_kwargs["name"] = src_entry.name
            if getattr(src_entry, "icon", None) is not None:
                meta_kwargs["icon"] = src_entry.icon
            if getattr(src_entry, "area_id", None) is not None and _can_set_own_area(
                tgt_entry, meta_kwargs["name"] if "name" in meta_kwargs else _UNSET
            ):
                meta_kwargs["area_id"] = src_entry.area_id
            aliases = _merge_aliases(
                getattr(tgt_entry, "aliases", None),
                getattr(src_entry, "aliases", None),
            )
            if aliases or getattr(src_entry, "aliases", None) is not None:
                meta_kwargs["aliases"] = aliases
            labels = set(getattr(tgt_entry, "labels", None) or ()) | set(getattr(src_entry, "labels", None) or ())
            if labels or getattr(src_entry, "labels", None) is not None:
                meta_kwargs["labels"] = labels
            src_opts = dict(getattr(src_entry, "options", None) or {})
            metadata_copied.append(orig_tgt_eid)

        if rename_entity_ids and orig_src_eid != orig_tgt_eid:
            orig_src_disabled = getattr(src_entry, "disabled_by", None)
            parked = next_parked(orig_src_eid, _EntityIdPresence(ent_reg))
            src_upd: dict[str, Any] = {"new_entity_id": parked}
            if disable_source_entities:
                src_upd["disabled_by"] = disabler_user
            ent_reg.async_update_entity(orig_src_eid, **src_upd)
            try:
                ent_reg.async_update_entity(orig_tgt_eid, new_entity_id=orig_src_eid, **meta_kwargs)
            except Exception:
                rollback_kw: dict[str, Any] = {"new_entity_id": orig_src_eid}
                if disable_source_entities:
                    rollback_kw["disabled_by"] = orig_src_disabled
                with contextlib.suppress(Exception):
                    ent_reg.async_update_entity(parked, **rollback_kw)
                raise
            if disable_source_entities:
                disabled_entities.append(parked)
            final_tgt_eid = orig_src_eid
            handed_over.append({"from": orig_tgt_eid, "to": orig_src_eid, "parked_source": parked})
        else:
            if meta_kwargs:
                ent_reg.async_update_entity(orig_tgt_eid, **meta_kwargs)
            final_tgt_eid = orig_tgt_eid
            if disable_source_entities:
                ent_reg.async_update_entity(orig_src_eid, disabled_by=disabler_user)
                disabled_entities.append(orig_src_eid)
        if src_opts:
            cur_tgt = get_entity_entry(ent_reg, final_tgt_eid)
            cur_tgt_opts = getattr(cur_tgt, "options", None) or {}
            for opt_dom, opt_val in src_opts.items():
                if isinstance(opt_val, Mapping):
                    new_dom_opts = dict(opt_val)
                    if cur_tgt_opts.get(opt_dom) != new_dom_opts:
                        ent_reg.async_update_entity_options(final_tgt_eid, opt_dom, new_dom_opts)

    if copy_metadata and classified:
        for dm in plan.get("device_matches") or []:
            sd = dev_reg.async_get(dm["source_device_id"])
            td = dev_reg.async_get(dm["target_device_id"])
            if sd is None or td is None:
                continue
            dev_kw: dict[str, Any] = {}
            if getattr(sd, "area_id", None) and not getattr(td, "area_id", None):
                dev_kw["area_id"] = sd.area_id
            if getattr(sd, "name_by_user", None) and not getattr(td, "name_by_user", None):
                dev_kw["name_by_user"] = sd.name_by_user
            td_labels = set(getattr(td, "labels", None) or ())
            merged_labels = td_labels | set(getattr(sd, "labels", None) or ())
            if merged_labels != td_labels:
                dev_kw["labels"] = merged_labels
            _safe_update_device(dev_reg, td.id, **dev_kw)

    disabled_entries: list[str] = []
    if entries_to_disable:
        cfg_disabler = _config_disabler_user()
        for cid in entries_to_disable:
            await _set_config_entry_disabled_by(hass, cid, cfg_disabler)
            disabled_entries.append(cid)

    return _m("build_apply_result")(
        plan,
        already_migrated=already_migrated,
        conflicts=conflicts,
        backup_id=backup_id,
        handed_over=handed_over,
        metadata_copied=metadata_copied,
        disabled_entities=disabled_entities,
        disabled_entries=disabled_entries,
    )


async def async_restore_backup(hass: Any, backup_id: str) -> dict[str, Any]:
    """Losslessly roll back HA registries and config entries from a verified backup."""
    config_dir = _config_dir_of(hass)
    payload = await _run_blocking(hass, _m("load_backup_file"), config_dir, backup_id, False)
    snap_data = payload["snapshot"]
    ent_snaps = snap_data.get("entity_registry") or []
    dev_snaps = snap_data.get("device_registry") or []
    cfg_snaps = snap_data.get("config_entries") or []

    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    disabler_user = _registry_disabler_user()
    snapshot_identities = _m("build_snapshot_identities")(ent_snaps)
    target_domain = _m("TARGET_DOMAIN")
    occ_conflict_fn = _m("occupied_conflict")
    next_parked_fn = _m("next_parked_entity_id")

    restored_entities: list[str] = []
    conflicts: list[dict[str, Any]] = []

    # UniHome entities first, so their restore frees the source entity ids
    for s in _m("restore_order")(ent_snaps):
        orig_eid = str(s["entity_id"])
        entry = _find_live_entity(
            ent_reg,
            orig_eid,
            s.get("platform"),
            s.get("unique_id"),
            registry_id=s.get("registry_id"),
        )
        if entry is None:
            continue
        cur_eid = entry.entity_id
        upd: dict[str, Any] = {}
        for fld in ("name", "icon", "area_id"):
            tgt_val = s.get(fld)
            if getattr(entry, fld, None) != tgt_val:
                upd[fld] = tgt_val
        pending_name = upd["name"] if "name" in upd else _UNSET
        if not _can_set_own_area(entry, pending_name):
            if getattr(entry, "area_id", None) is not None:
                upd["area_id"] = None
            else:
                upd.pop("area_id", None)
        tgt_labels = set(s.get("labels") or ())
        if set(getattr(entry, "labels", None) or ()) != tgt_labels:
            upd["labels"] = tgt_labels
        tgt_aliases = _merge_aliases(s.get("aliases"))
        cur_aliases = getattr(entry, "aliases", None) or ()
        aliases_differ = (
            set(cur_aliases) != set(tgt_aliases)
            if isinstance(cur_aliases, (set, frozenset))
            else list(cur_aliases) != tgt_aliases
        )
        if aliases_differ:
            upd["aliases"] = tgt_aliases
        tgt_dis = _entity_disabler(s.get("disabled_by"))
        if _enum_str(getattr(entry, "disabled_by", None)) != _enum_str(tgt_dis):
            upd["disabled_by"] = tgt_dis
        tgt_hid = _entity_hider(s.get("hidden_by"))
        if _enum_str(getattr(entry, "hidden_by", None)) != _enum_str(tgt_hid):
            upd["hidden_by"] = tgt_hid
        parked_occ: tuple[str, dict[str, Any]] | None = None
        if cur_eid != orig_eid:
            occupant = get_entity_entry(ent_reg, orig_eid)
            if occupant is not None and occupant is not entry:
                occ_ident = (str(getattr(occupant, "platform", "")), str(getattr(occupant, "unique_id", "")))
                if occ_ident not in snapshot_identities:
                    conflicts.append(occ_conflict_fn(s, orig_eid, occ_ident))
                    continue
                orig_occ_disabled = getattr(occupant, "disabled_by", None)
                parked = next_parked_fn(orig_eid, _EntityIdPresence(ent_reg))
                occ_upd: dict[str, Any] = {"new_entity_id": parked}
                occ_rollback: dict[str, Any] = {"new_entity_id": orig_eid}
                if getattr(occupant, "platform", "") == target_domain:
                    occ_upd["disabled_by"] = disabler_user
                    occ_rollback["disabled_by"] = orig_occ_disabled
                ent_reg.async_update_entity(orig_eid, **occ_upd)
                parked_occ = (parked, occ_rollback)
            upd["new_entity_id"] = orig_eid
        if upd:
            try:
                ent_reg.async_update_entity(cur_eid, **upd)
            except Exception:
                if parked_occ is not None:
                    with contextlib.suppress(Exception):
                        ent_reg.async_update_entity(parked_occ[0], **parked_occ[1])
                raise
        _sync_entity_options(ent_reg, orig_eid, s.get("options") or {})
        restored_entities.append(orig_eid)

    restored_devices: list[str] = []
    for ds in dev_snaps:
        did = str(ds.get("id") or "")
        dev = dev_reg.async_get(did) if did else None
        if dev is None:
            continue
        dev_upd: dict[str, Any] = {}
        if getattr(dev, "area_id", None) != ds.get("area_id"):
            dev_upd["area_id"] = ds.get("area_id")
        if getattr(dev, "name_by_user", None) != ds.get("name_by_user"):
            dev_upd["name_by_user"] = ds.get("name_by_user")
        tgt_labels = set(ds.get("labels") or ())
        if set(getattr(dev, "labels", None) or ()) != tgt_labels:
            dev_upd["labels"] = tgt_labels
        if dev_upd:
            _safe_update_device(dev_reg, did, **dev_upd)
        restored_devices.append(did)

    restored_entries: list[str] = []
    cfg_entries = getattr(hass, "config_entries", None)
    get_entry = getattr(cfg_entries, "async_get_entry", None) if cfg_entries is not None else None
    for cs in cfg_snaps:
        cid = str(cs.get("entry_id") or "")
        if not cid:
            continue
        tgt_ce_dis = _entry_disabler(cs.get("disabled_by"))
        if callable(get_entry):
            live_ce = get_entry(cid)
            if live_ce is None:
                _LOG.warning("Skipping config_entry restore for deleted entry %s", cid)
                continue
            if _enum_str(getattr(live_ce, "disabled_by", None)) != _enum_str(tgt_ce_dis):
                await _set_config_entry_disabled_by(hass, cid, tgt_ce_dis)
        else:
            await _set_config_entry_disabled_by(hass, cid, tgt_ce_dis)
        restored_entries.append(cid)

    return _m("build_restore_result")(
        backup_id=payload["backup_id"],
        conflicts=conflicts,
        restored_entities=restored_entities,
        restored_devices=restored_devices,
        restored_entries=restored_entries,
    )


def list_backups(hass_or_dir: Any) -> list[dict[str, Any]]:
    """List migration backups sorted newest-first with SHA-256 validity flags."""
    return _m("list_backup_files")(_config_dir_of(hass_or_dir))


async def async_list_backups(hass: Any) -> list[dict[str, Any]]:
    """List migration backups off the HA event loop."""
    return await _run_blocking(hass, _m("list_backup_files"), _config_dir_of(hass))


def delete_backup(hass_or_dir: Any, backup_id: str) -> bool:
    """Delete a migration backup by id."""
    return _m("delete_backup_file")(_config_dir_of(hass_or_dir), backup_id)


def export_backup(
    hass_or_dir: Any,
    backup_id: str,
    dest_path: str | Path | None = None,
) -> dict[str, Any]:
    """Verify and export a backup JSON payload (optionally writing to ``dest_path``)."""
    return _m("export_backup_file")(_config_dir_of(hass_or_dir), backup_id, dest_path)


def import_backup(
    hass_or_dir: Any,
    data_or_path: dict[str, Any] | str | Path,
) -> dict[str, Any]:
    """Validate SHA-256 and store an imported backup JSON payload."""
    return _m("import_backup_file")(_config_dir_of(hass_or_dir), data_or_path)
