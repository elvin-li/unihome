# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import manager as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _VideoManagerSplitMixin4:
    __slots__ = ()

    async def async_handle_ws_action(self, action: str, msg: Mapping[str, Any]) -> dict[str, Any]:
        """Execute a panel ``protocol='video'`` action and return safe JSON payload."""
        raw_cfg = dict(msg.get("config") or {})
        cfg = self.config()
        sources = dict(cfg["sources"])

        if action == "hibernate":
            if self.provider is not None:
                await self.provider.async_close_all_sessions()
            await self.supervisor.async_stop()
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "refresh_still":
            cam_eid = str(raw_cfg.get("entity_id") or "").strip()
            if not cam_eid:
                raise ValueError("entity_id is required")
            inval_direct = False
            for dsid, ent in self._direct_entities.items():
                if getattr(ent, "entity_id", "") == cam_eid:
                    self._invalidate_direct_still(dsid)
                    inval_direct = True
            inval_did = False
            is_third_party = False
            if self.hass is not None:
                with contextlib.suppress(Exception):
                    from homeassistant.helpers import device_registry as dr, entity_registry as er

                    ereg = er.async_get(self.hass)
                    reg_e = ereg.async_get(cam_eid)
                    uid = str(getattr(reg_e, "unique_id", "") or "")
                    if uid.startswith("unihome_video_"):
                        self._invalidate_direct_still(uid.removeprefix("unihome_video_"))
                        inval_direct = True
                    if reg_e is not None:
                        plat = str(getattr(reg_e, "platform", "") or "")
                        if plat and plat != DOMAIN:
                            is_third_party = True
                    dev_id = getattr(reg_e, "device_id", None) if reg_e is not None else None
                    if dev_id:
                        dev = dr.async_get(self.hass).async_get(dev_id)
                        for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                            if ns == DOMAIN and ident and not ident.startswith("video_"):
                                self.xiaomi.invalidate_still(ident)
                                inval_did = True
            if not inval_did and not inval_direct and not is_third_party:
                self.xiaomi.clear_still_cache()
            if self.hass is None:
                return {"ok": True, "entity_id": cam_eid, "has_image": False}
            try:
                from homeassistant.components.camera import async_get_image

                img = await async_get_image(self.hass, cam_eid, timeout=8)
                has_img = bool(getattr(img, "content", None))
                return {"ok": has_img, "entity_id": cam_eid, "has_image": has_img}
            except Exception as err:
                return {"ok": False, "entity_id": cam_eid, "has_image": False, "error": scrub_media_url(str(err))}

        if action == "scan":
            await self.async_scan(timeout=1.8)
            return {"ok": True, "video": await self.async_build_panel_summary(force_probe=False)}

        if action == "xm_qr_start":
            reg = str(raw_cfg.get("region") or self.runtime.option("cloud_region") or "cn")
            res = await self.xiaomi.async_qr_start(reg)
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_qr_poll":
            lid = str(raw_cfg.get("login_id") or "")
            res = await self.xiaomi.async_qr_poll(lid)
            if res.get("status") == "pending":
                return res
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_pwd_login":
            reg = str(raw_cfg.get("region") or self.runtime.option("cloud_region") or "cn")
            res = await self.xiaomi.async_password_login(
                str(raw_cfg.get("username") or ""),
                str(raw_cfg.get("password") or ""),
                reg,
            )
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_verify_2fa":
            res = await self.xiaomi.async_verify_2fa(
                str(raw_cfg.get("verify_id") or ""),
                str(raw_cfg.get("code") or ""),
            )
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "xm_logout":
            res = await self.xiaomi.async_logout()
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "pair_lock":
            lock_did = str(raw_cfg.get("lock_did") or "").strip()
            cam_eid = str(raw_cfg.get("camera_entity_id") or "").strip()
            if not lock_did:
                raise ValueError("lock_did is required")
            lc = dict(cfg["lock_cameras"])
            if cam_eid and cam_eid.startswith("camera."):
                if lc.get(lock_did) != cam_eid:
                    lc[lock_did] = cam_eid
                    cfg["lock_cameras"] = lc
                    self._save_config(cfg)
            elif lock_did in lc:
                lc.pop(lock_did, None)
                cfg["lock_cameras"] = lc
                self._save_config(cfg)
            return {"ok": True, "lock_cameras": lc, "video": await self.async_build_panel_summary()}

        if action == "delete_source":
            sid = str(raw_cfg.get("id") or "").strip()
            if not sid:
                raise ValueError("source id is required")
            self._invalidate_direct_still(sid)
            if sid in sources:
                sources.pop(sid, None)
                cfg["sources"] = sources
                self._save_config(cfg)
            self._ir_state_by_sid.pop(sid, None)
            self._stream_codecs_by_cam.pop(sid, None)
            return {"ok": True, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "save_source":
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {}) if sid else {}
            merged_in = {**cand, **existing, **raw_cfg}
            kind = str(merged_in.get("kind") or "rtsp").strip().lower()
            host = _norm_host(str(merged_in.get("host") or ""))
            if not host:
                raise ValueError("摄像头 IP/主机地址不能为空")
            if sid not in sources and kind in ("g2h_ram", "aqara_rtsp"):
                matched_saved = _find_matching_saved_g2h_sid(
                    sources,
                    kind=kind,
                    host=host,
                    mac=str(merged_in.get("mac") or ""),
                )
                if matched_saved:
                    sid = matched_saved
                    existing = sources.get(sid) or {}
                    merged_in = {**cand, **existing, **raw_cfg}
            if not sid:
                port_val = int(merged_in.get("port") or _default_port(kind))
                path_val = str(merged_in.get("path") or _default_path(kind)).strip()
                base_id = f"{kind}_{slug_source_id(str(merged_in.get('mac') or host))}"
                if base_id in sources or port_val not in (554, 8554) or path_val not in ("", "/14", "/1080p", "/stream1"):
                    cand_sid = f"{base_id}_{port_val}_{slug_source_id(path_val)}"
                    if cand_sid in sources:
                        idx = 2
                        while f"{cand_sid}_{idx}" in sources:
                            idx += 1
                        cand_sid = f"{cand_sid}_{idx}"
                    sid = cand_sid
                else:
                    sid = base_id
            raw_pw = str(raw_cfg.get("password") or "")
            if raw_pw == MASK or (not raw_pw and bool(raw_cfg.get("keep_password", True))):
                final_pw = str(existing.get("password") or cand.get("password") or "")
            else:
                final_pw = raw_pw
            self._invalidate_direct_still(sid)
            merged = normalize_video_options({
                **cfg,
                "sources": {
                    **sources,
                    sid: {
                        **merged_in,
                        "id": sid,
                        "kind": kind if kind in _ALLOWED_KINDS else existing.get("kind", "rtsp"),
                        "host": host,
                        "password": final_pw,
                        "enabled": bool(raw_cfg.get("enabled", True)),
                    },
                },
            })
            self._save_config(merged)
            return {"ok": True, "source_id": sid, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "probe_source":
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {}) if sid else {}
            base_src = {**cand, **existing}
            host = _norm_host(str(raw_cfg.get("host") or base_src.get("host") or ""))
            if not host:
                raise ValueError("host is required")
            kind = str(raw_cfg.get("kind") or base_src.get("kind") or "rtsp")
            port = int(raw_cfg.get("port") or base_src.get("port") or _default_port(kind))
            path = str(raw_cfg.get("path") or base_src.get("path") or _default_path(kind))
            user = str(raw_cfg.get("username") if "username" in raw_cfg else base_src.get("username") or "")
            raw_pw = str(raw_cfg.get("password") or "")
            saved_host = _norm_host(str(base_src.get("host") or ""))
            same_host = not saved_host or host == saved_host
            if same_host and (raw_pw == MASK or (not raw_pw and bool(raw_cfg.get("keep_password", True)))):
                pw = str(existing.get("password") or base_src.get("password") or "")
            else:
                pw = "" if raw_pw == MASK else raw_pw
            url = build_rtsp_url(host=host, port=port, path=path, username=user, password=pw)
            res = await async_probe_rtsp(url, timeout=3.0, method="DESCRIBE")
            if res.get("status") == 404 and (fb_path := ezviz_fallback_path(path)):
                fb_url = build_rtsp_url(host=host, port=port, path=fb_path, username=user, password=pw)
                fb_res = await async_probe_rtsp(fb_url, timeout=2.5, method="DESCRIBE")
                if fb_res.get("ok") or fb_res.get("auth_required"):
                    return {**fb_res, "url": scrub_media_url(fb_url), "resolved_path": fb_path}
            return {**res, "url": scrub_media_url(url)}

        if action in ("g2h_enable", "g2h_restore"):
            sid = str(raw_cfg.get("id") or "").strip()
            existing = sources.get(sid) or {}
            cand = next((c for c in self._discovered_candidates() if c["id"] == sid), {})
            host = _norm_host(str(raw_cfg.get("host") or existing.get("host") or cand.get("host") or ""))
            if sid not in sources:
                matched_saved = _find_matching_saved_g2h_sid(
                    sources,
                    kind="g2h_ram",
                    host=host,
                    mac=str(raw_cfg.get("mac") or cand.get("mac") or ""),
                )
                if matched_saved:
                    sid = matched_saved
                    existing = sources.get(sid) or {}
                    if not host:
                        host = _norm_host(str(existing.get("host") or ""))
            if not host:
                raise ValueError("未找到 G2H 局域网地址")
            if sid:
                self._invalidate_direct_still(sid)
            if action == "g2h_enable":
                chan = str(raw_cfg.get("path") or existing.get("path") or "/14").lstrip("/") or "14"
                res = await async_enable_g2h_ram_rtsp(
                    host,
                    user=str(raw_cfg.get("telnet_user") or existing.get("telnet_user") or "root"),
                    channel=chan,
                )
                if res.get("ok") and sid:
                    self._g2h_rtsp_ready_until[host] = time.monotonic() + _G2H_RTSP_READY_TTL_S
                    self._record_host_ports(host, {23, 554})
                    saved_row = {
                        **cand,
                        **existing,
                        "id": sid,
                        "kind": "g2h_ram",
                        "host": host,
                        "port": 554,
                        "path": f"/{chan}",
                        "sub_path": "/15",
                        "enabled": True,
                        "auto_ram_rtsp": bool(raw_cfg.get("auto_ram_rtsp", True)),
                    }
                    if raw_cfg.get("name"):
                        saved_row["name"] = str(raw_cfg["name"])
                    if "room" in raw_cfg:
                        saved_row["room"] = str(raw_cfg["room"])
                    cfg["sources"] = {**sources, sid: saved_row}
                    self._save_config(normalize_video_options(cfg))
                return {**res, "video": await self.async_build_panel_summary(force_probe=True)}

            self._g2h_rtsp_ready_until.pop(host, None)
            res = await async_restore_g2h_ram_binary(
                host,
                user=str(raw_cfg.get("telnet_user") or existing.get("telnet_user") or "root"),
            )
            if res.get("ok"):
                self._record_host_ports(host, {23}, replace_ports=(554,))
            if sid in sources and sources[sid].get("enabled", True):
                sources[sid] = {**sources[sid], "enabled": False}
                cfg["sources"] = sources
                self._save_config(normalize_video_options(cfg))
            return {**res, "video": await self.async_build_panel_summary(force_probe=True)}

        if action == "g2h_ir_led":
            sid = str(raw_cfg.get("id") or "").strip()
            if not sid:
                raise ValueError("source id is required")
            res = await self.async_set_source_ir_led(sid, bool(raw_cfg.get("enabled", True)))
            return {**res, "video": await self.async_build_panel_summary()}

        if action == "archive_save":
            next_arc = normalize_archive_options(raw_cfg)
            await run_blocking(
                self.hass,
                resolve_archive_dir,
                self.hass,
                next_arc["storage_dir"],
                validate_writable=bool(next_arc["enabled"]),
            )
            self._save_config({**cfg, "archive": next_arc})
            if next_arc["enabled"]:
                await self.archive.async_prune()
            return {"ok": True, "video": await self.async_build_panel_summary()}

        if action == "archive_device_save":
            did_s = str(raw_cfg.get("did") or "").strip()[:64]
            if not did_s:
                raise ValueError("did is required")
            cur_arc = normalize_archive_options(cfg.get("archive"))
            eligible_dids = [e["did"] for e in self.archive.eligible_devices()]
            mode = str(cur_arc.get("selection_mode") or "all")
            devs = list(cur_arc.get("devices") or [])
            ov_map = {k: dict(v) for k, v in (cur_arc.get("device_overrides") or {}).items()}
            next_enabled = bool(cur_arc.get("enabled", False))

            has_toggle = "selected" in raw_cfg or "enabled" in raw_cfg
            if has_toggle:
                want = bool(raw_cfg.get("selected") if "selected" in raw_cfg else raw_cfg.get("enabled"))
                if want:
                    if did_s not in eligible_dids:
                        raise ValueError("device is not eligible for Xiaomi event clip archiving")
                    if not next_enabled and not devs and mode == "all":
                        # Turning on a specific camera when global archive was off selects just this camera.
                        next_enabled = True
                        mode = "selected"
                        devs = [did_s]
                    else:
                        next_enabled = True
                        if mode == "selected" and did_s not in devs:
                            devs.append(did_s)
                else:
                    if mode == "all":
                        mode = "selected"
                        devs = [d for d in eligible_dids if d != did_s]
                    else:
                        devs = [d for d in devs if d != did_s]

            if "override" in raw_cfg:
                raw_ov = raw_cfg.get("override")
                if isinstance(raw_ov, Mapping):
                    ov_map[did_s] = dict(raw_ov)
                else:
                    ov_map.pop(did_s, None)
            elif any(k in raw_cfg for k in ("max_mb", "max_days", "max_files")):
                dev_ov = dict(ov_map.get(did_s) or {})
                for k in ("max_mb", "max_days", "max_files"):
                    if k in raw_cfg:
                        val = raw_cfg.get(k)
                        if val in (None, "") or (k == "max_mb" and val in (0, "0")):
                            dev_ov.pop(k, None)
                        else:
                            dev_ov[k] = val
                if dev_ov:
                    ov_map[did_s] = dev_ov
                else:
                    ov_map.pop(did_s, None)

            next_arc = normalize_archive_options({
                **cur_arc,
                "enabled": next_enabled,
                "selection_mode": mode,
                "devices": devs,
                "device_overrides": ov_map,
            })
            await run_blocking(
                self.hass,
                resolve_archive_dir,
                self.hass,
                next_arc["storage_dir"],
                validate_writable=bool(next_arc["enabled"]),
            )
            self._save_config({**cfg, "archive": next_arc})
            if next_arc["enabled"]:
                await self.archive.async_prune()
            return {
                "ok": True,
                "video": await self.async_build_panel_summary(),
                "device": await self.archive.async_device_summary(did_s),
            }

        if action == "archive_sync":
            did_s = str(raw_cfg.get("did") or "").strip() or None
            filter_did = str(raw_cfg.get("filter_did") or "").strip() or None
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError):
                lim = 60
            res = await self.archive.async_sync(did=did_s)
            out: dict[str, Any] = {
                **res,
                "video": await self.async_build_panel_summary(),
                "clips": await self.archive.async_list_clips(did=filter_did, limit=lim),
            }
            if did_s:
                out["device"] = await self.archive.async_device_summary(did_s)
            elif filter_did:
                out["device"] = await self.archive.async_device_summary(filter_did)
            return out

        if action == "archive_list":
            did_s = str(raw_cfg.get("filter_did") or raw_cfg.get("did") or "").strip() or None
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError):
                lim = 60
            out_list: dict[str, Any] = {
                "ok": True,
                "clips": await self.archive.async_list_clips(did=did_s, limit=lim),
            }
            if did_s:
                out_list["device"] = await self.archive.async_device_summary(did_s)
            return out_list

        if action == "archive_delete":
            did_s = str(raw_cfg.get("did") or "").strip()
            fn_s = str(raw_cfg.get("filename") or "").strip()
            filter_did = str(raw_cfg.get("filter_did") or "").strip() or None
            if not did_s or not fn_s:
                raise ValueError("did and filename are required")
            try:
                lim = min(200, max(1, int(raw_cfg.get("limit") or 60)))
            except (TypeError, ValueError):
                lim = 60
            deleted = await self.archive.async_delete_clip(did_s, fn_s)
            return {
                "ok": deleted,
                "video": await self.async_build_panel_summary(),
                "clips": await self.archive.async_list_clips(did=filter_did, limit=lim),
                "device": await self.archive.async_device_summary(filter_did or did_s),
            }

        raise ValueError(f"unsupported video action: {action}")
