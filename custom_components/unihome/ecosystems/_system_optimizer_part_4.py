# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import system_optimizer as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


async def async_apply_ha_optimization(
    hass: Any,
    rt: Any,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute requested safe memory trim, orphan registry purge, stubs, archival, or takeovers."""
    data = payload or {}
    out: dict[str, Any] = {"ok": True}
    config_dir = ha_config_dir(hass)

    do_trim = bool(data.get("trim_memory", False))
    do_purge = bool(data.get("purge_deleted_registry", False))
    req_disable = [str(x).strip() for x in (data.get("disable_entry_ids") or ()) if str(x).strip()]
    req_enable = [str(x).strip() for x in (data.get("enable_entry_ids") or ()) if str(x).strip()]
    req_install_stubs = [str(x).strip() for x in (data.get("install_stub_domains") or ()) if str(x).strip()]
    req_remove_stubs = [str(x).strip() for x in (data.get("remove_stub_domains") or ()) if str(x).strip()]
    req_archive_cc = [str(x).strip() for x in (data.get("archive_custom_components") or ()) if str(x).strip()]

    if bool(data.get("apply_recommended_safe", False)):
        scan = await async_scan_ha_system(hass, rt)
        do_trim = True
        do_purge = True
        seen_dis = set(req_disable)
        for item in (*scan.get("redundant_entries", ()), *scan.get("idle_entries", ())):
            if not item.get("safe"):
                continue
            if item.get("domain") in _SAFE_IDLE_AUTO_EXCLUDE:
                continue
            eid = str(item.get("entry_id") or "").strip()
            if eid and eid not in seen_dis:
                seen_dis.add(eid)
                req_disable.append(eid)
        plan_ids = {p.get("id") for p in scan.get("takeover_plan", ())}
        if "install_esphome_stub" in plan_ids and "esphome" not in req_install_stubs:
            req_install_stubs.append("esphome")
        out["apply_recommended_safe"] = True

    if bool(data.get("adopt_switch_as_x", False)):
        def _load_sax() -> Any:
            from ..migration.switch_as_x import async_migrate_switch_as_x

            return async_migrate_switch_as_x

        migrate_sax = await run_blocking(hass, _load_sax)
        out["adopt_switch_as_x"] = await migrate_sax(hass, getattr(rt, "entry", None), apply_changes=True)

    if bool(data.get("adopt_router_wan", False)):
        from .router_wan import async_adopt_upnp_router_entities

        adopted = await async_adopt_upnp_router_entities(hass, getattr(rt, "entry", None))
        out["adopt_router_wan"] = {"adopted": adopted, "count": len(adopted)}

    if req_install_stubs or req_remove_stubs:
        stub_res: dict[str, str] = {}
        restart_req = False
        for dom in dict.fromkeys(req_install_stubs):
            status = await run_blocking(hass, _install_override_stub, config_dir, dom)
            stub_res[dom] = status
            if status == "installed":
                restart_req = True
        for dom in dict.fromkeys(req_remove_stubs):
            if dom in stub_res:
                continue
            status = await run_blocking(hass, _remove_override_stub, config_dir, dom)
            stub_res[dom] = status
            if status == "removed":
                restart_req = True
        out["stub_actions"] = stub_res
        if restart_req:
            out["restart_required"] = True

    if req_archive_cc:
        protected = {
            str(getattr(e, "domain", "") or "")
            for e in _entry_list(hass)
            if getattr(e, "domain", None)
            and getattr(e, "disabled_by", None) is None
            and not _is_entry_ignored(e)
        }
        protected.add(DOMAIN)
        out["archived_custom_components"] = await run_blocking(
            hass,
            _archive_custom_components_sync,
            config_dir,
            req_archive_cc,
            protected,
        )

    if do_trim:
        before = await run_blocking(hass, read_process_memory_info)
        trim_fn = getattr(rt, "async_trim_memory", None)
        if callable(trim_fn):
            allocator_info = await trim_fn()
        else:
            def _load_trim() -> tuple[Any, Any]:
                from ..runtime import _gc_and_trim_os_allocator, _trim_all_caches

                return _gc_and_trim_os_allocator, _trim_all_caches

            gc_trim_fn, trim_caches_fn = await run_blocking(hass, _load_trim)
            trim_caches_fn(getattr(getattr(rt, "stack", None), "spec_loader", None))
            allocator_info = await run_blocking(hass, gc_trim_fn)
        after = await run_blocking(hass, read_process_memory_info)
        before_rss = before.get("rss_mb")
        after_rss = after.get("rss_mb")
        freed_mb = (
            round(max(0.0, float(before_rss) - float(after_rss)), 2)
            if isinstance(before_rss, (int, float)) and isinstance(after_rss, (int, float))
            else 0.0
        )
        out["trim_memory"] = {
            "rss_before_mb": before_rss,
            "rss_after_mb": after_rss,
            "freed_mb": freed_mb,
            "allocator_info": allocator_info,
        }

    if do_purge:
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        all_entry_ids: set[str] = {
            str(getattr(e, "entry_id", "") or "")
            for e in _entry_list(hass)
            if getattr(e, "entry_id", None)
        }

        purged_entities = 0
        deleted_entities = getattr(ent_reg, "deleted_entities", None)
        if isinstance(deleted_entities, MutableMapping):
            ent_keys = [
                k for k, item in list(deleted_entities.items())
                if _is_orphaned_deleted_entity(item, all_entry_ids)
            ]
            for k in ent_keys:
                if deleted_entities.pop(k, None) is not None:
                    purged_entities += 1
            if purged_entities > 0:
                sched = getattr(ent_reg, "async_schedule_save", None)
                if callable(sched):
                    sched()

        purged_devices = 0
        deleted_devices = getattr(dev_reg, "_deleted_devices", None)
        if deleted_devices is None:
            deleted_devices = getattr(dev_reg, "deleted_devices", None)
        if isinstance(deleted_devices, MutableMapping):
            dev_keys = [
                k for k, item in list(deleted_devices.items())
                if _is_orphaned_deleted_device(item, all_entry_ids)
            ]
            for k in dev_keys:
                if deleted_devices.pop(k, None) is not None:
                    purged_devices += 1
            if purged_devices > 0:
                sched = getattr(dev_reg, "async_schedule_save", None)
                if callable(sched):
                    sched()

        out["purge_deleted_registry"] = {
            "purged_entities": purged_entities,
            "purged_devices": purged_devices,
        }

    disabled_ids: list[str] = []
    enabled_ids: list[str] = []
    skipped_entries: list[dict[str, str]] = []

    set_disabled = getattr(getattr(hass, "config_entries", None), "async_set_disabled_by", None)
    if (req_disable or req_enable) and callable(set_disabled):
        for eid in req_disable:
            entry = _find_entry(hass, eid)
            if entry is None:
                skipped_entries.append({"entry_id": eid, "reason": "not_found"})
                continue
            if getattr(entry, "domain", None) == DOMAIN:
                skipped_entries.append({"entry_id": eid, "reason": "cannot_disable_unihome"})
                continue
            await maybe_await(set_disabled(eid, ConfigEntryDisabler.USER))
            disabled_ids.append(eid)

        for eid in req_enable:
            entry = _find_entry(hass, eid)
            if entry is None:
                skipped_entries.append({"entry_id": eid, "reason": "not_found"})
                continue
            await maybe_await(set_disabled(eid, None))
            enabled_ids.append(eid)

    if req_disable or req_enable:
        out["disabled_entry_ids"] = disabled_ids
        out["enabled_entry_ids"] = enabled_ids
        out["skipped_entries"] = skipped_entries

    return out
