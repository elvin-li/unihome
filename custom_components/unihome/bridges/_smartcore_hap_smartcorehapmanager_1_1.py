# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import smartcore_hap as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _SmartCoreHapManagerSplitMixin1:
    __slots__ = ()

    @property
    def bridge_id(self) -> str:
        return "smartcore_hap"
    @property
    def is_bridge_running(self) -> bool:
        return bool(self._running)
    def _get_save_lock(self) -> asyncio.Lock:
        if self._save_lock is None:
            self._save_lock = asyncio.Lock()
        return self._save_lock
    async def _async_load_store(self, *, need_import_state: bool = False) -> dict[str, Any]:
        if self._config and not (need_import_state and self._trimmed_import_state):
            return self._config
        if self._store is None:
            self._config = {
                "enabled": False,
                "bridges": {},
                "backups": {},
                "room_bridges_enabled": False,
                "pause_primary_for_room_bridges": True,
            }
            self._last_saved_json = None
            self._trimmed_import_state = False
            return self._config
        loaded = await self._store.async_load()
        if isinstance(loaded, dict):
            self._config = loaded
            self._config.setdefault("bridges", {})
            self._config.setdefault("backups", {})
            self._config.setdefault("room_bridges_enabled", False)
            self._config.setdefault("pause_primary_for_room_bridges", True)
            self._last_saved_json = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
        else:
            self._config = {
                "enabled": False,
                "bridges": {},
                "backups": {},
                "room_bridges_enabled": False,
                "pause_primary_for_room_bridges": True,
            }
            self._last_saved_json = None
        self._trimmed_import_state = False
        return self._config
    def _release_heavy_ram(self) -> None:
        active = self._config.get("active")
        if isinstance(active, dict) and active.get("import_state") is not None:
            self._config["active"] = {k: v for k, v in active.items() if k != "import_state"}
            self._trimmed_import_state = True
        self._bridge_meta.pop("setup_qr_svg", None)
        for meta in self._sub_meta.values():
            meta.pop("setup_qr_svg", None)
    async def _async_save_store(self) -> None:
        if self._store is None:
            return
        async with self._get_save_lock():
            to_save = self._config
            if self._trimmed_import_state and isinstance(self._config.get("active"), Mapping):
                disk = await self._store.async_load()
                if isinstance(disk, Mapping) and isinstance(disk.get("active"), Mapping) and "import_state" in disk["active"]:
                    to_save = dict(self._config)
                    active_copy = dict(self._config["active"])
                    active_copy["import_state"] = disk["active"]["import_state"]
                    to_save["active"] = active_copy
            serialized = _json_dumps(to_save, sort_keys=True, ensure_ascii=False)
            if serialized == self._last_saved_json:
                return
            await self._store.async_save(to_save)
            self._last_saved_json = serialized
    def _recompute_bridged_eids(self) -> None:
        self._running = bool(self._server is not None or self._sub_servers)
        sets: list[frozenset[str]] = []
        unbounded = False
        if self._server is not None:
            if self._primary_bridged is None:
                unbounded = True
            else:
                sets.append(self._primary_bridged)
        for bid in self._sub_servers:
            bset = self._sub_bridged.get(bid)
            if bset is None:
                unbounded = True
            else:
                sets.append(bset)
        if not self._running:
            self._bridged_eids = None
        elif unbounded:
            self._bridged_eids = None
        else:
            combined: set[str] = set()
            for s in sets:
                combined.update(s)
            self._bridged_eids = frozenset(combined)
        self.omni.recompute_tracked_entities()
    async def async_scan_legacy(self, homebridge_dir: str | None = None) -> dict[str, Any]:
        def _scan() -> dict[str, Any]:
            ha_bridges = parse_ha_homekit_storage(self.hass, include_secrets=False)
            hb_bridges = parse_homebridge_persist(homebridge_dir, include_secrets=False)
            return {
                "homeassistant_homekit": ha_bridges,
                "homebridge": hb_bridges,
                "total": len(ha_bridges) + len(hb_bridges),
            }

        return await run_blocking(self.hass, _scan)
    async def _wait_port_free(self, port: int, timeout_s: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if _is_tcp_port_bindable(port):
                return True
            await asyncio.sleep(0.15)
        return False
    async def async_takeover(
        self,
        *,
        entry_id: str | None = None,
        source: str = "homeassistant_homekit",
        homebridge_dir: str | None = None,
        port_override: int | None = None,
    ) -> dict[str, Any]:
        """Losslessly import existing HA HomeKit / Homebridge state & start Rust HAP on same port."""
        await self._async_load_store()

        def _load_full() -> dict[str, Any] | None:
            if source == "homebridge":
                items = parse_homebridge_persist(homebridge_dir, include_secrets=True)
            else:
                items = parse_ha_homekit_storage(self.hass, include_secrets=True)
            if not items:
                return None
            if entry_id:
                for it in items:
                    if it.get("entry_id") == entry_id:
                        return it
                return None
            return items[0]

        target = await run_blocking(self.hass, _load_full)
        if target is None:
            if entry_id:
                return {"ok": False, "error": "entry_not_found", "entry_id": entry_id}
            return {"ok": False, "error": "no_legacy_bridge_found"}

        tid = str(target["entry_id"])

        def _backup_files() -> str:
            storage_dir = resolve_storage_dir(self.hass)
            backup_dir = storage_dir / "unihome_hap_backups" / tid
            backup_dir.mkdir(parents=True, exist_ok=True)
            if source == "homeassistant_homekit":
                for suf in ("state", "aids", "iids"):
                    src = storage_dir / f"homekit.{tid}.{suf}"
                    if src.is_file():
                        shutil.copy2(src, backup_dir / src.name)
            else:
                pdir = Path(str(target.get("persist_dir") or ""))
                if pdir.is_dir():
                    for f in pdir.glob("*.json"):
                        shutil.copy2(f, backup_dir / f.name)
            atomic_write_json(
                backup_dir / "takeover_meta.json",
                {"entry_id": tid, "source": source, "port": target.get("port"), "ts": int(time.time())},
                mode=0o600,
            )
            return str(backup_dir)

        bpath = await run_blocking(self.hass, _backup_files)
        self._config.setdefault("backups", {})[tid] = {
            "source": source,
            "backup_dir": bpath,
            "title": target.get("title"),
            "port": target.get("port"),
            "mac": target.get("mac"),
        }

        raw_client_props = target.get("client_properties") or target.get("paired_clients_permission") or {}
        raw_aids = {str(k): int(v) for k, v in (target.get("aid_allocations") or {}).items()}
        if source == "homeassistant_homekit":
            reg_records = collect_ha_entity_registry_records(self.hass)
            if reg_records:
                resolved_aids = resolve_ha_aid_aliases(raw_aids, records=reg_records)
            else:
                resolved_aids = await run_blocking(
                    self.hass,
                    resolve_ha_aid_aliases,
                    raw_aids,
                    storage_dir=target.get("storage_dir"),
                )
        else:
            resolved_aids = raw_aids
        import_state = {
            "mac": target.get("mac") or "02:00:00:00:00:01",
            "config_version": int(target.get("config_version") or 1),
            "private_key_hex": target.get("private_key") or "",
            "public_key_hex": target.get("public_key") or "",
            "paired_clients": target.get("paired_clients") or {},
            "client_properties": {
                str(k): _parse_client_permission(v)
                for k, v in raw_client_props.items()
                if str(k).strip()
            }
            if isinstance(raw_client_props, Mapping)
            else {},
            "setup_id": target.get("setup_id") or _random_setup_id(),
            "pincode": target.get("pincode") or _random_pincode(),
            "aid_allocations": resolved_aids,
            "iid_allocations": {
                str(aid_k): {str(ik): int(iv) for ik, iv in imap.items()}
                for aid_k, imap in (target.get("iid_allocations") or {}).items()
                if isinstance(imap, Mapping)
            },
        }
        bind_port = int(
            port_override if port_override is not None else target.get("port") or 21063
        )
        hap_cfg = {
            "bridge_name": str(target.get("title") or "UniHome SmartCore Bridge"),
            "bind_ip": "0.0.0.0",
            "port": bind_port,
            "mac": import_state["mac"],
            "pincode": import_state["pincode"],
            "setup_id": import_state["setup_id"],
            "category": 2,
            "config_version": import_state["config_version"],
            "import_state": import_state,
            "filter": dict(target.get("filter") or {}) if isinstance(target.get("filter"), Mapping) else {},
            "entity_config": _sanitize_entity_config(target.get("entity_config")),
            "takeover_entry_id": tid,
        }

        disabled_ha_entry = False
        prev_disabled_by: Any = None
        try:
            # Disable HA official homekit config entry cleanly so it releases its TCP port
            if source == "homeassistant_homekit" and getattr(self.hass, "config_entries", None) is not None:
                ce = self.hass.config_entries
                get_entry = getattr(ce, "async_get_entry", None)
                existing = get_entry(tid) if callable(get_entry) else None
                if existing is not None:
                    prev_disabled_by = getattr(existing, "disabled_by", None)
                if prev_disabled_by is None:
                    with suppress(Exception):
                        from homeassistant.config_entries import ConfigEntryDisabler

                        await ce.async_set_disabled_by(tid, ConfigEntryDisabler.USER)
                        disabled_ha_entry = True

            if port_override is None and hap_cfg["port"] > 0:
                await self._wait_port_free(int(hap_cfg["port"]), timeout_s=3.5)

            start_res = await self.async_start(hap_cfg, _prefer_config_import=True)
        except Exception as err:
            _LOG.warning("SmartCore HAP takeover failed for %s: %s: %s", tid, type(err).__name__, err)
            if disabled_ha_entry:
                with suppress(Exception):
                    await self.hass.config_entries.async_set_disabled_by(tid, prev_disabled_by)
            self._config["enabled"] = False
            await self._async_save_store()
            return {
                "ok": False,
                "error": type(err).__name__,
                "detail": str(err),
                "takeover_entry_id": tid,
            }

        if not start_res.get("ok"):
            if disabled_ha_entry:
                with suppress(Exception):
                    await self.hass.config_entries.async_set_disabled_by(tid, prev_disabled_by)
            self._config["enabled"] = False
            await self._async_save_store()
            return {
                "ok": False,
                "takeover_entry_id": tid,
                **start_res,
            }

        self._config["enabled"] = True
        self._config["active"] = hap_cfg
        self._trimmed_import_state = False
        await self._async_save_store()
        self._release_heavy_ram()

        self.omni.update_module_options(
            "hap",
            {
                "enabled": True,
                "port": start_res.get("port", bind_port),
                "takeover_entry_id": tid,
                "bridge_name": hap_cfg["bridge_name"],
                "room_bridges_enabled": bool(self._config.get("room_bridges_enabled", False)),
            },
        )
        return {
            "ok": True,
            "takeover_entry_id": tid,
            "source": source,
            "backup_dir": bpath,
            "imported_paired_clients": len(import_state["paired_clients"]),
            "imported_aids": len(raw_aids),
            "resolved_entity_aids": len(resolved_aids) - len(raw_aids),
            **start_res,
        }
    async def async_rollback(self, entry_id: str | None = None) -> dict[str, Any]:
        """Stop Rust HAP, sync/restore original HA HomeKit files, and re-enable HA HomeKit entry."""
        await self._async_load_store()
        backups = self._config.get("backups") or {}
        tid = entry_id or (next(iter(backups), "") if backups else "")
        binfo = backups.get(tid) if tid else None
        if not tid or not isinstance(binfo, Mapping):
            return {"ok": False, "error": "no_backup_found", "running": self._running}
        bdir_str = str(binfo.get("backup_dir") or "")
        if not bdir_str or not await run_blocking(self.hass, lambda: Path(bdir_str).is_dir()):
            return {"ok": False, "error": "backup_dir_missing", "running": self._running}
        source = str(binfo.get("source") or "homeassistant_homekit")

        exported_raw = ""
        if self._server is not None:
            with suppress(Exception):
                exported_raw = await run_blocking(self.hass, self._server.export_state_json)
        await self.async_stop()

        def _restore_files() -> None:
            storage_dir = resolve_storage_dir(self.hass)
            bdir = Path(bdir_str)
            if source == "homeassistant_homekit":
                for suf in ("state", "aids", "iids"):
                    bak = bdir / f"homekit.{tid}.{suf}"
                    if bak.is_file():
                        shutil.copy2(bak, storage_dir / bak.name)
                st_path = storage_dir / f"homekit.{tid}.state"
                if exported_raw and st_path.is_file():
                    try:
                        exp = _json_loads(exported_raw)
                        cur_st = read_json_file(st_path, dict_only=True)
                        if cur_st and isinstance(exp.get("paired_clients"), dict):
                            target_st = cur_st["data"] if isinstance(cur_st.get("data"), dict) else cur_st
                            target_st["paired_clients"] = exp["paired_clients"]
                            target_st["config_version"] = int(
                                exp.get("config_version") or target_st.get("config_version") or 1
                            )
                            atomic_write_json(st_path, cur_st, mode=0o600)
                    except Exception:
                        pass

        await run_blocking(self.hass, _restore_files)

        ce = getattr(self.hass, "config_entries", None)
        if source != "homebridge" and ce is not None:
            with suppress(Exception):
                await ce.async_set_disabled_by(tid, None)

        self._config["enabled"] = False
        self._config["room_bridges_enabled"] = False
        await self._async_save_store()
        self.omni.update_module_options("hap", {"enabled": False, "room_bridges_enabled": False})

        return {"ok": True, "rolled_back_entry_id": tid, "running": False}
    def _reserved_ports(self, *, exclude_bridge_id: str = "") -> set[int]:
        used: set[int] = set()
        active = self._config.get("active")
        if isinstance(active, Mapping):
            with suppress(TypeError, ValueError):
                p = int(active.get("port") or 0)
                if p > 0:
                    used.add(p)
        for bid, bcfg in (self._config.get("bridges") or {}).items():
            if bid == exclude_bridge_id or not isinstance(bcfg, Mapping):
                continue
            with suppress(TypeError, ValueError):
                p = int(bcfg.get("port") or 0)
                if p > 0:
                    used.add(p)
        for bid, meta in self._sub_meta.items():
            if bid == exclude_bridge_id:
                continue
            with suppress(TypeError, ValueError):
                p = int(meta.get("port") or 0)
                if p > 0:
                    used.add(p)
        return used
    def _reserved_names(self, *, exclude_bridge_id: str = "") -> set[str]:
        used: set[str] = set()
        active = self._config.get("active")
        if isinstance(active, Mapping):
            bn = str(active.get("bridge_name") or "").strip()
            if bn:
                used.add(bn)
        for bid, bcfg in (self._config.get("bridges") or {}).items():
            if bid == exclude_bridge_id or not isinstance(bcfg, Mapping):
                continue
            bn = str(bcfg.get("bridge_name") or "").strip()
            if bn:
                used.add(bn)
        return used
    async def async_create_bridge(
        self,
        *,
        bridge_name: str = "UniHome SmartCore Bridge",
        port: int | None = None,
        pincode: str = "",
        room: str = "",
        filter_cfg: Mapping[str, Any] | None = None,
        entity_config: Mapping[str, Any] | None = None,
        as_sub_bridge: bool = False,
    ) -> dict[str, Any]:
        """Create a primary bridge (if none exists) or add a non-destructive sub-bridge."""
        await self._async_load_store()
        has_active = isinstance(self._config.get("active"), Mapping)
        has_subs = bool(self._config.get("bridges"))

        if not has_active and not has_subs and not as_sub_bridge:
            eff_port = 21065 if port is None else int(port)
            cfg = {
                "bridge_name": bridge_name.strip() or "UniHome SmartCore Bridge",
                "bind_ip": "0.0.0.0",
                "port": eff_port,
                "mac": _random_mac(),
                "pincode": pincode.strip() or _random_pincode(),
                "setup_id": _random_setup_id(),
                "category": 2,
                "config_version": 1,
                "import_state": None,
                "filter": dict(filter_cfg) if isinstance(filter_cfg, Mapping) else {},
                "entity_config": _sanitize_entity_config(entity_config),
            }
            res = await self.async_start(cfg, _fresh_bridge=True)
            if res.get("ok"):
                bound_port = int(res.get("port") or eff_port)
                if bound_port > 0:
                    cfg["port"] = bound_port
                self._config["enabled"] = True
                self._config["active"] = cfg
                self._trimmed_import_state = False
                await self._async_save_store()
                self.omni.update_module_options(
                    "hap",
                    {
                        "enabled": True,
                        "port": cfg["port"],
                        "bridge_name": cfg["bridge_name"],
                    },
                )
            return res

        # Active primary bridge or sub-bridges already exist -> create an independent sub-bridge
        reserved_ports = self._reserved_ports()
        desired_port = 0 if port is None else int(port)
        if desired_port > 0 and (desired_port in reserved_ports or not _is_tcp_port_bindable(desired_port)):
            return {"ok": False, "error": "port_in_use", "port": desired_port}
        bind_port = desired_port

        bid = f"sub_{secrets.token_hex(4)}"
        clean_name = _unique_bridge_name(
            bridge_name.strip() or (f"UniHome {room}" if room.strip() else "UniHome Sub Bridge"),
            self._reserved_names(),
        )
        sub_cfg: dict[str, Any] = {
            "bridge_id": bid,
            "bridge_name": clean_name,
            "bind_ip": "0.0.0.0",
            "port": bind_port,
            "mac": _random_mac(),
            "pincode": pincode.strip() or _random_pincode(),
            "setup_id": _random_setup_id(),
            "category": 2,
            "config_version": 1,
            "room": room.strip(),
            "enabled": True,
            "managed_by_room_split": False,
            "filter": dict(filter_cfg) if isinstance(filter_cfg, Mapping) else {},
            "entity_config": _sanitize_entity_config(entity_config),
        }
        bridges = self._config.setdefault("bridges", {})
        bridges[bid] = sub_cfg
        res = await self._async_start_sub_bridge(bid, sub_cfg, _fresh_bridge=True)
        if res.get("ok"):
            if res.get("port"):
                sub_cfg["port"] = int(res["port"])
            self._config["enabled"] = True
            await self._async_save_store()
            self._release_heavy_ram()
        else:
            bridges.pop(bid, None)
        return {**self.status(), **res, "ok": bool(res.get("ok")), "bridge_id": bid}
    async def async_remove_bridge(self, bridge_id: str) -> dict[str, Any]:
        """Stop and permanently remove a non-primary HAP sub-bridge."""
        await self._async_load_store()
        bid = str(bridge_id or "").strip()
        bridges = self._config.get("bridges")
        if not bid or not isinstance(bridges, dict) or bid not in bridges:
            return {"ok": False, "error": "bridge_not_found", "bridge_id": bid}
        await self._async_stop_sub_bridge(bid)
        bridges.pop(bid, None)
        await self._async_save_store()
        return {"ok": True, "removed_bridge_id": bid, **self.status()}
    def _active_source_filter_and_ec(self) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        active = self._config.get("active")
        flt: dict[str, Any] = {}
        ec: dict[str, dict[str, str]] = {}
        if isinstance(active, Mapping):
            if isinstance(active.get("filter"), Mapping):
                flt = dict(active["filter"])
            ec = _sanitize_entity_config(active.get("entity_config"))
        tid = str((active or {}).get("takeover_entry_id") or "") if isinstance(active, Mapping) else ""
        if tid and self.hass is not None and not flt:
            ce = getattr(self.hass, "config_entries", None)
            hk_entry = ce.async_get_entry(tid) if ce is not None and callable(getattr(ce, "async_get_entry", None)) else None
            if hk_entry is not None and isinstance(getattr(hk_entry, "options", None), Mapping):
                opts = hk_entry.options
                if isinstance(opts.get("filter"), Mapping):
                    flt = dict(opts["filter"])
                if not ec and isinstance(opts.get("entity_config"), Mapping):
                    ec = _sanitize_entity_config(opts["entity_config"])
        return flt, ec
    async def _async_load_curator_hk_rooms(self) -> dict[str, str]:
        if self.hass is None:
            return {}
        try:
            from ..ecosystems.curator.store import CuratorStore

            saved = await CuratorStore(self.hass).async_get_room_mapping()
            out: dict[str, str] = {}
            for area_id, item in (saved or {}).items():
                if isinstance(item, Mapping):
                    hk_rm = str(item.get("homekit_room") or "").strip()
                    if area_id and hk_rm:
                        out[str(area_id)] = hk_rm
            return out
        except Exception:
            return {}
    def _group_snapshots_by_room(
        self,
        snaps: list[dict[str, Any]],
        hk_room_by_area: Mapping[str, str],
    ) -> list[dict[str, Any]]:
        by_room: dict[str, list[str]] = {}
        for snap in snaps:
            eid = str(snap.get("entity_id") or "").strip()
            if not eid:
                continue
            area_id = str(snap.get("area_id") or "").strip()
            room = (
                hk_room_by_area.get(area_id)
                or str(snap.get("room") or snap.get("area_name") or "").strip()
                or "未分区"
            )
            by_room.setdefault(room, []).append(eid)

        groups: list[dict[str, Any]] = []
        for room, eids in sorted(by_room.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            sorted_eids = sorted(set(eids))
            if len(sorted_eids) <= _ROOM_BRIDGE_SAFE_CAP:
                groups.append({
                    "room_key": room,
                    "room": room,
                    "bridge_id": _room_bridge_id(room),
                    "bridge_name": f"UniHome {room}",
                    "entity_ids": sorted_eids,
                })
            else:
                for idx in range(0, len(sorted_eids), _ROOM_BRIDGE_SAFE_CAP):
                    part = (idx // _ROOM_BRIDGE_SAFE_CAP) + 1
                    chunk = sorted_eids[idx : idx + _ROOM_BRIDGE_SAFE_CAP]
                    rkey = f"{room}#{part}"
                    groups.append({
                        "room_key": rkey,
                        "room": room,
                        "bridge_id": _room_bridge_id(rkey),
                        "bridge_name": f"UniHome {room} #{part}",
                        "entity_ids": chunk,
                    })
        return groups
