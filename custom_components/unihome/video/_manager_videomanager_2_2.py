# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import manager as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _VideoManagerSplitMixin2:
    __slots__ = ()

    def _sync_direct_registries(self) -> None:
        """Align HA device names/areas and prune deleted ``video_*`` registry leftovers."""
        if self.hass is None or self._is_stopped():
            return
        cfg = self.config()
        want = self.enabled_direct_sources()
        kept = set(cfg["sources"]) | set(want)
        entry_id = getattr(self.entry, "entry_id", None)
        sig = (
            entry_id,
            tuple(
                (
                    sid,
                    str((cfg["sources"].get(sid) or want.get(sid) or {}).get("kind") or ""),
                    str((want.get(sid) or {}).get("name") or ""),
                    str((want.get(sid) or {}).get("room") or ""),
                    sid in want,
                )
                for sid in sorted(kept)
            ),
            tuple(sorted((sid, getattr(ent, "entity_id", None)) for sid, ent in self._direct_entities.items())),
        )
        if sig == self._last_reg_sync_sig:
            return
        try:
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            dreg = dr.async_get(self.hass)
            ereg = er.async_get(self.hass)
            areg = ar.async_get(self.hass)

            # 1. Prune only deleted/migrated unihome_video_* entities and video_* devices; keep disabled ones.
            valid_uids = {f"unihome_video_{sid}" for sid in kept}
            for sid in kept:
                src_cfg = cfg["sources"].get(sid) or want.get(sid) or {}
                if src_cfg.get("kind") == "g2h_ram":
                    valid_uids.add(f"unihome_video_ir_{sid}")
            valid_dev_idents = {f"video_{sid}" for sid in kept}

            ent_for_entry = getattr(er, "async_entries_for_config_entry", None)
            ent_entries = (
                list(ent_for_entry(ereg, entry_id))
                if callable(ent_for_entry) and entry_id
                else list(iter_entity_entries(ereg))
            )
            for reg_e in ent_entries:
                if getattr(reg_e, "platform", "") != DOMAIN:
                    continue
                if entry_id and getattr(reg_e, "config_entry_id", None) != entry_id:
                    continue
                uid = str(getattr(reg_e, "unique_id", "") or "")
                if uid.startswith("unihome_video_") and uid not in valid_uids:
                    ereg.async_remove(reg_e.entity_id)

            dev_for_entry = getattr(dr, "async_entries_for_config_entry", None)
            dev_entries = (
                list(dev_for_entry(dreg, entry_id))
                if callable(dev_for_entry) and entry_id
                else list(iter_device_entries(dreg))
            )
            rm_dev = getattr(dreg, "async_remove_device", None)
            for dev in dev_entries:
                for item in getattr(dev, "identifiers", ()) or ():
                    if not isinstance(item, (tuple, list)) or len(item) < 2:
                        continue
                    ns, ident = item[0], item[1]
                    if ns == DOMAIN and isinstance(ident, str) and ident.startswith("video_"):
                        if ident not in valid_dev_idents and callable(rm_dev):
                            rm_dev(dev.id)
                        break

            # 2. Update active video_* device names, areas, and clean entity_id slugs.
            upd_dev = getattr(dreg, "async_update_device", None)
            upd_ent = getattr(ereg, "async_update_entity", None)
            room_to_area = {name: aid for aid, name in self._area_name_map(areg).items()}
            for sid, row in want.items():
                dev = get_device_by_did(dreg, f"video_{sid}", entry_id)
                if dev is not None and callable(upd_dev):
                    kwargs: dict[str, Any] = {}
                    want_name = str(row.get("name") or sid)
                    if getattr(dev, "name", None) != want_name:
                        kwargs["name"] = want_name
                    want_area = room_to_area.get(str(row.get("room") or "").strip())
                    if want_area and not getattr(dev, "area_id", None):
                        kwargs["area_id"] = want_area
                    if kwargs:
                        upd_dev(dev.id, **kwargs)
                uid = f"unihome_video_{sid}"
                cur_eid = ereg.async_get_entity_id("camera", DOMAIN, uid)
                if cur_eid and callable(upd_ent):
                    reg_e = ereg.async_get(cur_eid)
                    if reg_e is not None and not getattr(reg_e, "name", None):
                        want_eid = re.sub(r"_(?:[0-9a-f]{2}_){5}[0-9a-f]{2}$", "", cur_eid)
                        if want_eid != cur_eid and ereg.async_get(want_eid) is None:
                            with contextlib.suppress(Exception):
                                upd_ent(cur_eid, new_entity_id=want_eid)
                                ent = self._direct_entities.get(sid)
                                if ent is not None:
                                    ent.entity_id = want_eid
            self._last_reg_sync_sig = sig
        except Exception:
            self._last_reg_sync_sig = None
            _LOG.warning("direct camera registry sync failed", exc_info=True)
    def collect_panel_device_rows(
        self,
        *,
        allow_recheck: bool = True,
        hosts: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return managed direct cameras formatted as UniHome main ``设备`` rows."""
        want = self.enabled_direct_sources()
        if hosts is not None:
            want_hosts = {h for h in hosts if h}
            if not want_hosts:
                return []
            want = {
                sid: row
                for sid, row in want.items()
                if _norm_host(str(row.get("host") or "")) in want_hosts
            }
        if not want:
            return []
        dreg = ereg = areg = None
        area_map: dict[str, str] = {}
        states = getattr(self.hass, "states", None)
        if self.hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

                dreg = dr.async_get(self.hass)
                ereg = er.async_get(self.hass)
                areg = ar.async_get(self.hass)
                area_map = self._area_name_map(areg)

        mdns_by_host = {_norm_host(str(c.get("host") or "")): c for c in self._mdns_cache if c.get("host")}
        spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        now = time.monotonic()
        rows: list[dict[str, Any]] = []
        excluded = getattr(self.runtime, "excluded", set())
        entry_id = getattr(self.entry, "entry_id", None)
        for sid, row in want.items():
            ha_dev = get_device_by_did(dreg, f"video_{sid}", entry_id) if dreg is not None else None
            custom_name = str(getattr(ha_dev, "name_by_user", None) or "").strip() if ha_dev is not None else ""
            room = (
                area_map.get(str(getattr(ha_dev, "area_id", "") or ""))
                if ha_dev is not None
                else ""
            ) or str(row.get("room") or "").strip()
            disp_name = custom_name or str(row.get("name") or sid)
            ent = self._direct_entities.get(sid)
            eid = str(getattr(ent, "entity_id", "") or "")
            if not eid and ereg is not None:
                with contextlib.suppress(Exception):
                    eid = ereg.async_get_entity_id("camera", DOMAIN, f"unihome_video_{sid}") or ""
            st_obj = states.get(eid) if (states is not None and eid) else None
            state_val = str(getattr(st_obj, "state", None) or ("idle" if eid else "unavailable"))
            kind = str(row.get("kind") or "rtsp")
            host = str(row.get("host") or "")
            norm_h = _norm_host(host)
            cfg_port = int(row.get("port") or _default_port(kind))
            mdns_hit = mdns_by_host.get(norm_h, {})
            live_ports = self._host_open_ports.get(norm_h)
            g2h_ready = bool(norm_h and now < self._g2h_rtsp_ready_until.get(norm_h, 0.0))
            if live_ports is not None:
                telnet_open: Any = 23 in live_ports
                rtsp_open: Any = (cfg_port in live_ports) or g2h_ready
            else:
                telnet_open = mdns_hit.get("telnet_open")
                rtsp_open = True if g2h_ready else mdns_hit.get("rtsp_open")
            peer_ha_online = False
            row_mac = _norm_mac_colon(str(row.get("mac") or ""))
            if row_mac and dreg is not None and ereg is not None and states is not None:
                with contextlib.suppress(Exception):
                    for d_entry in iter_device_entries(dreg):
                        if getattr(d_entry, "id", None) == getattr(ha_dev, "id", None):
                            continue
                        conns = getattr(d_entry, "connections", None) or ()
                        if any(_norm_mac_colon(str(cv or "")) == row_mac for _ck, cv in conns):
                            peer_ents = [
                                e
                                for e in iter_entity_entries(ereg)
                                if getattr(e, "device_id", None) == d_entry.id
                            ]
                            if any(
                                str(getattr(states.get(pe.entity_id), "state", "") or "").lower()
                                not in ("", "unavailable", "unknown")
                                for pe in peer_ents
                                if getattr(pe, "disabled_by", None) is None and getattr(pe, "entity_id", None)
                            ):
                                peer_ha_online = True
                                break
            if live_ports is None:
                is_online = True
            elif kind == "rtsp":
                is_online = bool(rtsp_open)
            else:
                is_online = bool(
                    rtsp_open
                    or telnet_open
                    or self._host_alive.get(norm_h, False)
                    or bool(mdns_hit)
                    or peer_ha_online
                )
            if kind == "g2h_ram":
                is_ready = bool(rtsp_open or telnet_open or (rtsp_open is None and telnet_open is None))
                path_lbl = "G2H 内存直通" if is_ready else "G2H (待开启 Telnet)"
            elif kind == "aqara_rtsp":
                is_ready = bool(row.get("password") or telnet_open)
                path_lbl = "G2H Pro 直通" if is_ready else "G2H Pro (待开启 Telnet)"
            else:
                path_lbl = "RTSP 直通"
            if (
                allow_recheck
                and not self._is_stopped()
                and norm_h
                and (
                    (kind in ("g2h_ram", "aqara_rtsp") and (live_ports is None or not (rtsp_open or telnet_open)))
                    or (kind == "rtsp" and live_ports is not None and not rtsp_open)
                )
                and callable(spawn)
                and now >= self._port_recheck_next_ts.get(norm_h, 0.0)
                and (norm_h not in self._port_recheck_ts or now - self._port_recheck_ts[norm_h] >= 15.0)
                and norm_h not in self._port_recheck_inflight
            ):
                self._port_recheck_ts[norm_h] = now
                self._port_recheck_inflight.add(norm_h)
                try:
                    task = spawn(self._async_recheck_host_ports(norm_h, cfg_port))
                except Exception:
                    self._port_recheck_inflight.discard(norm_h)
                else:
                    if isinstance(task, asyncio.Task):
                        self._port_recheck_tasks[norm_h] = task

                        def _recheck_done(done_task: asyncio.Task[None], _nh: str = norm_h) -> None:
                            if self._port_recheck_tasks.get(_nh) is done_task:
                                self._port_recheck_tasks.pop(_nh, None)
                            if not done_task.cancelled():
                                done_task.exception()

                        task.add_done_callback(_recheck_done)
            ir_eid = ""
            if kind == "g2h_ram":
                ir_sw = self._ir_switches.get(sid)
                ir_eid = str(getattr(ir_sw, "entity_id", "") or "")
                if not ir_eid and ereg is not None:
                    with contextlib.suppress(Exception):
                        ir_eid = ereg.async_get_entity_id("switch", DOMAIN, f"unihome_video_ir_{sid}") or ""
            def _is_reg_disabled(entity_id: str) -> bool:
                if not entity_id or ereg is None:
                    return False
                with contextlib.suppress(Exception):
                    entry_obj = ereg.async_get(entity_id)
                    return entry_obj is not None and getattr(entry_obj, "disabled_by", None) is not None
                return False

            ent_list = [{
                "key": "camera",
                "entity_id": eid,
                "name": disp_name,
                "platform": "camera",
                "domain": "camera",
                "primary": True,
                "disabled": _is_reg_disabled(eid),
                "cur_val": state_val,
                "state": state_val,
            }] if eid else []
            if ir_eid:
                ir_st_obj = states.get(ir_eid) if states is not None else None
                ir_val = getattr(ir_st_obj, "state", None)
                if ir_val is None and sid in self._ir_state_by_sid:
                    ir_val = "on" if self._ir_state_by_sid[sid] else "off"
                ir_val = str(ir_val or "unknown")
                ir_row: dict[str, Any] = {
                    "key": "ir_led",
                    "entity_id": ir_eid,
                    "name": "红外夜视补光",
                    "platform": "switch",
                    "domain": "switch",
                    "primary": False,
                    "disabled": _is_reg_disabled(ir_eid),
                    "cur_val": ir_val,
                    "state": ir_val,
                }
                if kind == "g2h_ram":
                    ir_row["video_sid"] = sid
                ent_list.append(ir_row)
            did = f"video_{sid}"
            rows.append({
                "did": did,
                "ha_device_id": str(getattr(ha_dev, "id", "") or ""),
                "name": disp_name,
                "model": str(row.get("model") or row.get("brand") or "RTSP"),
                "model_name": str(row.get("brand") or "UniHome Video"),
                "room": room or None,
                "protocol": "webrtc_direct",
                "parent_did": "",
                "category": "camera",
                "online": is_online,
                "local": True,
                "path": path_lbl,
                "paths": [{"name": path_lbl, "kind": "webrtc_direct", "available": is_online, "p50_ms": None, "history": []}],
                "p50_ms": None,
                "p95_ms": None,
                "badge": {
                    "locality": "local",
                    "code": "only_path",
                    "why": None,
                    "order": [path_lbl],
                    "p50_ms": None,
                },
                "fallbacks": [],
                "entity_groups": {"control": len(ent_list), "sensor": 0, "config": 0, "diagnostic": 0},
                "entities": ent_list,
                "entity_count": len(ent_list),
                "excluded": did in excluded,
                "bridged_ha": True,
            })
        return rows
    def _prune_source_tracking(self, cfg: Mapping[str, Any]) -> None:
        sources = cfg.get("sources") or {}
        active_sids = set(sources)
        for sid in list(self._ir_state_by_sid):
            if sid not in active_sids:
                self._ir_state_by_sid.pop(sid, None)
        for sid in list(self._direct_still_gen):
            if sid not in active_sids and sid not in self._direct_still_inflight:
                self._direct_still_gen.pop(sid, None)
        for sid in list(self._stream_codecs_by_cam):
            if sid in self._direct_still_source_sigs and sid not in active_sids:
                self._stream_codecs_by_cam.pop(sid, None)
        known_hosts = {
            _norm_host(str(r.get("host") or ""))
            for r in sources.values()
            if isinstance(r, Mapping) and r.get("host")
        } | {
            _norm_host(str(c.get("host") or ""))
            for c in self._mdns_cache
            if c.get("host")
        }
        known_hosts.discard("")
        for host_map in (
            self._g2h_rtsp_ready_until,
            self._host_open_ports,
            self._host_alive,
            self._port_recheck_ts,
            self._port_recheck_next_ts,
            self._port_recheck_failures,
            self._g2h_auto_heal_cooldown,
            self._g2h_auto_heal_failures,
        ):
            for nh in list(host_map):
                if nh not in known_hosts:
                    host_map.pop(nh, None)
        for nh, lock in list(self._g2h_activate_locks.items()):
            if nh not in known_hosts and not lock.locked():
                self._g2h_activate_locks.pop(nh, None)
        for key in list(self._host_probe_ts):
            if key[0] not in known_hosts:
                self._host_probe_ts.pop(key, None)
        for key in list(self._aqara_pro_urls_cache):
            if key[0] not in known_hosts:
                self._aqara_pro_urls_cache.pop(key, None)
    def _invalidate_source_stream_caches(self, row: Mapping[str, Any] | None) -> None:
        if not isinstance(row, Mapping):
            return
        host = _norm_host(str(row.get("host") or ""))
        if host:
            self._g2h_rtsp_ready_until.pop(host, None)
            for key in list(self._aqara_pro_urls_cache):
                if key[0] == host:
                    self._aqara_pro_urls_cache.pop(key, None)
        for url in self.build_source_stream_urls(row):
            self._rtsp_codecs_cache.pop(scrub_media_url(url), None)
    def apply_options(self) -> None:
        """Apply live changes under ``options['video']`` without rebuilding MIoT stack."""
        self._config_epoch += 1
        self._host_probe_ts.clear()
        cfg = self.config()
        new_sigs = {
            sid: self._direct_source_still_sig(row) for sid, row in cfg["sources"].items()
        }
        prev_sigs = self._direct_still_source_sigs
        prev_sources = (self._last_applied_cfg or {}).get("sources") or {}
        if not cfg["enabled"]:
            for sid in set(self._direct_still_cache) | set(self._direct_still_inflight) | set(prev_sigs):
                self._invalidate_direct_still(sid)
            self._rtsp_codecs_cache.clear()
            self._aqara_pro_urls_cache.clear()
            self._g2h_rtsp_ready_until.clear()
        else:
            for sid in set(prev_sigs) | set(new_sigs) | set(self._direct_still_cache) | set(self._direct_still_inflight):
                if prev_sigs.get(sid) != new_sigs.get(sid):
                    self._invalidate_direct_still(sid)
                    self._invalidate_source_stream_caches(prev_sources.get(sid))
                    self._invalidate_source_stream_caches(cfg["sources"].get(sid))
        self._prune_source_tracking(cfg)
        self._direct_still_source_sigs = new_sigs
        self.supervisor.idle_ttl_s = _effective_supervisor_idle_ttl(cfg["idle_ttl_s"])
        self.sync_direct_cameras()
        self.archive.apply_options()
        self._last_applied_cfg = cfg
    def note_device_event(self, did: str) -> None:
        """Notify the event clip archive when a camera/doorbell event arrives."""
        self.archive.note_device_event(did)
    def apply_options_if_needed(self) -> None:
        """Apply live video options only when normalized config has changed since last application."""
        if self.config() == self._last_applied_cfg:
            return
        self.apply_options()
    def attach_camera_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        """Called once by ``camera.async_setup_entry`` to register managed local RTSP entities."""
        self._camera_adder = async_add_entities
        self._try_register_provider()
        self.sync_direct_cameras()
    def enabled_direct_sources(self) -> dict[str, dict[str, Any]]:
        cfg = self.config()
        if not cfg["enabled"]:
            return {}
        return {
            sid: row
            for sid, row in cfg["sources"].items()
            if row.get("enabled") and row.get("host")
        }
    def _sync_direct_pool(
        self,
        adder: Callable[[list[Any]], None] | None,
        pool: dict[str, Any],
        want: Mapping[str, dict[str, Any]],
        factory: Callable[[str, dict[str, Any]], Any],
    ) -> bool:
        if adder is None:
            return False
        to_add: list[Any] = []
        for sid, row in want.items():
            ent = pool.get(sid)
            if ent is None:
                ent = factory(sid, row)
                pool[sid] = ent
                to_add.append(ent)
            else:
                ent.update_source_config(row)
        for sid, ent in list(pool.items()):
            if sid not in want:
                pool.pop(sid, None)
                ent.mark_disabled()
                rem = getattr(ent, "async_remove", None)
                if callable(rem) and getattr(ent, "hass", None) is not None and self.hass is not None:
                    spawn = getattr(self.hass, "async_create_task", None)
                    if callable(spawn):
                        with contextlib.suppress(Exception):
                            spawn(rem(force_remove=True))
        if to_add:
            adder(to_add)
        return True
    def sync_direct_cameras(self) -> None:
        """Add or update ``UniHomeDirectCamera`` entities cleanly via HA entity adder."""
        if self._camera_adder is None:
            return
        from ..camera import UniHomeDirectCamera

        if self._sync_direct_pool(
            self._camera_adder,
            self._direct_entities,
            self.enabled_direct_sources(),
            lambda sid, row: UniHomeDirectCamera(self.runtime, sid, row),
        ):
            self.sync_direct_switches()
            self._sync_direct_registries()
    def attach_switch_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        """Called once by ``switch.async_setup_entry`` to register G2H IR LED switches."""
        self._switch_adder = async_add_entities
        self.sync_direct_switches()
    def sync_direct_switches(self) -> None:
        """Add or update ``UniHomeG2hIrSwitch`` entities for enabled ``g2h_ram`` cameras."""
        if self._switch_adder is None:
            return
        from ..switch import UniHomeG2hIrSwitch

        want = {sid: row for sid, row in self.enabled_direct_sources().items() if row.get("kind") == "g2h_ram"}
        self._sync_direct_pool(
            self._switch_adder,
            self._ir_switches,
            want,
            lambda sid, row: UniHomeG2hIrSwitch(self.runtime, sid, row),
        )
    async def _async_probe_ports_resilient(
        self,
        host: str,
        ports: tuple[int, ...],
        *,
        first_timeout: float = 0.9,
        retry_timeout: float = 1.5,
    ) -> set[int]:
        """Probe TCP ports twice to absorb Wi-Fi DTIM wakeup jitter on G2H/G2H Pro."""
        open_p = set(await async_probe_host_ports(host, ports, timeout=first_timeout))
        if not open_p:
            open_p = set(await async_probe_host_ports(host, ports, timeout=retry_timeout))
        return open_p
    async def async_get_source_ir_led(self, sid: str, *, quiet: bool = False) -> dict[str, Any]:
        """Read G2H 940nm IR LED state over Telnet on demand."""
        row = self.enabled_direct_sources().get(sid) or self.config()["sources"].get(sid) or {}
        host = _norm_host(str(row.get("host") or ""))
        if not host or row.get("kind") != "g2h_ram":
            return {"ok": False, "error": "not_g2h"}
        open_p = await self._async_probe_ports_resilient(host, (23,))
        if 23 not in open_p:
            if quiet:
                return {"ok": False, "error": "telnet_closed"}
            raise HomeAssistantError(f"G2H ({host}) 尚未开启 Telnet (:23)")
        res = await async_get_g2h_ir_led(host, user=str(row.get("telnet_user") or "root"))
        if res.get("ok"):
            self._ir_state_by_sid[sid] = bool(res.get("ir_on"))
            self._record_host_ports(host, {23})
        return res
    async def async_set_source_ir_led(self, sid: str, enabled: bool) -> dict[str, Any]:
        """Turn G2H 940nm IR night-vision LEDs on or off over Telnet."""
        row = self.enabled_direct_sources().get(sid) or self.config()["sources"].get(sid) or {}
        host = _norm_host(str(row.get("host") or ""))
        if not host or row.get("kind") != "g2h_ram":
            raise HomeAssistantError("仅 G2H 摄像头支持通过 Telnet 控制红外夜视补光灯")
        open_p = await self._async_probe_ports_resilient(host, (23,))
        if 23 not in open_p:
            raise HomeAssistantError(f"G2H ({host}) 尚未开启 Telnet (:23)")
        res = await async_set_g2h_ir_led(host, enabled, user=str(row.get("telnet_user") or "root"))
        if res.get("ok") and not self._is_stopped():
            ir_on = bool(res.get("ir_on"))
            self._ir_state_by_sid[sid] = ir_on
            sw = self._ir_switches.get(sid)
            if sw is not None and callable(getattr(sw, "set_cached_state", None)):
                sw.set_cached_state(ir_on)
            self._record_host_ports(host, {23}, push=False)
            self._push_panel_rows_for_host(host)
        return res
    def build_source_stream_urls(self, row: Mapping[str, Any]) -> list[str]:
        """Return prioritized native producer URLs for a managed local video source."""
        kind = str(row.get("kind") or "rtsp")
        host = str(row.get("host") or "").strip()
        if not host:
            return []
        port = int(row.get("port") or _default_port(kind))
        path = str(row.get("path") or _default_path(kind))
        user = str(row.get("username") or "")
        pw = str(row.get("password") or "")
        urls = [build_rtsp_url(host=host, port=port, path=path, username=user, password=pw)]
        sub = str(row.get("sub_path") or "").strip()
        if sub and sub != path:
            urls.append(build_rtsp_url(host=host, port=port, path=sub, username=user, password=pw))
        return urls
    @staticmethod
    def _cam_cache_key(camera: Any) -> str:
        return str(
            getattr(camera, "entity_id", "")
            or getattr(camera, "source_id", "")
            or getattr(camera, "did", "")
            or id(camera)
        )
    def get_last_stream_codecs(self, camera: Any) -> tuple[str, ...]:
        return self._stream_codecs_by_cam.get(self._cam_cache_key(camera), ())
    def _prune_rtsp_codecs_cache(self, now: float) -> None:
        for key, (exp, _codecs, _status) in list(self._rtsp_codecs_cache.items()):
            if now >= exp:
                self._rtsp_codecs_cache.pop(key, None)
    def _cache_rtsp_codecs(
        self,
        cache_key: str,
        exp: float,
        codecs: tuple[str, ...],
        status: int,
        now: float,
    ) -> None:
        self._prune_rtsp_codecs_cache(now)
        self._rtsp_codecs_cache.pop(cache_key, None)
        while len(self._rtsp_codecs_cache) >= _RTSP_CODECS_CACHE_MAX_ENTRIES:
            self._rtsp_codecs_cache.popitem(last=False)
        self._rtsp_codecs_cache[cache_key] = (exp, codecs, status)
    def _prune_aqara_pro_urls_cache(self, now: float) -> None:
        for key, (exp, _urls) in list(self._aqara_pro_urls_cache.items()):
            if now >= exp:
                self._aqara_pro_urls_cache.pop(key, None)
    def _cache_aqara_pro_urls(self, key: tuple[str, str], urls: list[str], now: float) -> None:
        self._prune_aqara_pro_urls_cache(now)
        self._aqara_pro_urls_cache.pop(key, None)
        while len(self._aqara_pro_urls_cache) >= _AQARA_PRO_URL_MAX_ENTRIES:
            self._aqara_pro_urls_cache.popitem(last=False)
        self._aqara_pro_urls_cache[key] = (now + _AQARA_PRO_URL_TTL_S, list(urls))
    async def _async_refresh_rtsp_codecs(self, url: str) -> tuple[tuple[str, ...], int]:
        stop_epoch = self._stop_epoch
        cache_key = scrub_media_url(url)
        with contextlib.suppress(Exception):
            res = await async_probe_rtsp(url, timeout=1.0, method="DESCRIBE")
            status = int(res.get("status") or (200 if res.get("ok") else 0))
            if res.get("ok"):
                codecs = tuple(str(c).upper() for c in (res.get("codecs") or ()))
                ttl = _RTSP_CODECS_TTL_S if codecs else 60.0
                if not self._is_stopped(stop_epoch):
                    done_now = time.monotonic()
                    self._cache_rtsp_codecs(cache_key, done_now + ttl, codecs, status, done_now)
                return codecs, status
            return (), status
        return (), 0
    def _schedule_bg_refresh(self, key: Any, factory: Callable[[], Any]) -> None:
        if not self._started or self._is_stopped() or self.hass is None:
            return
        cur = self._bg_refresh_tasks.get(key)
        if cur is not None and not cur.done():
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            return
        coro = factory()
        try:
            task = spawn(coro)
        except Exception:
            with contextlib.suppress(Exception):
                coro.close()
            return
        if isinstance(task, asyncio.Task):
            self._bg_refresh_tasks[key] = task

            def _done(done_task: asyncio.Task[Any], _k: Any = key) -> None:
                if self._bg_refresh_tasks.get(_k) is done_task:
                    self._bg_refresh_tasks.pop(_k, None)
                if not done_task.cancelled():
                    done_task.exception()

            task.add_done_callback(_done)
        elif hasattr(task, "add_done_callback"):
            task.add_done_callback(lambda d: None if d.cancelled() else d.exception())
    async def _async_get_rtsp_codecs(self, url: str) -> tuple[tuple[str, ...], int]:
        now = time.monotonic()
        self._prune_rtsp_codecs_cache(now)
        cache_key = scrub_media_url(url)
        cached = self._rtsp_codecs_cache.get(cache_key)
        if cached is not None and now < cached[0]:
            self._rtsp_codecs_cache.move_to_end(cache_key)
            if cached[1] and (cached[0] - now) < (_RTSP_CODECS_TTL_S - _RTSP_CODECS_REFRESH_S):
                self._schedule_bg_refresh(
                    ("rtsp", cache_key),
                    lambda: self._async_refresh_rtsp_codecs(url),
                )
            return cached[1], cached[2]
        return await self._async_refresh_rtsp_codecs(url)
