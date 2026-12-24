# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import manager as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _VideoManagerSplitMixin3:
    __slots__ = ()

    async def async_resolve_live_stream(self, camera: Any, offer_sdp: str = "") -> list[str]:
        """Resolve an active producer URL list when the user clicks Play on a WebRTC player."""
        cam_key = self._cam_cache_key(camera)
        self._stream_codecs_by_cam.pop(cam_key, None)
        sid_pre = getattr(camera, "source_id", "")
        if sid_pre:
            # Yield camera RTSP/ffmpeg capacity immediately to live WebRTC if a cold snapshot is inflight.
            self._direct_still.cancel_inflight_only(sid_pre)
        raw_uri = await camera.stream_source()
        if not raw_uri:
            return []
        if raw_uri.startswith("unihome-g2h://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                host = _norm_host(urlsplit(raw_uri).hostname or "")
            chan = str(row.get("path") or "/14").lstrip("/") or "14"
            if time.monotonic() >= self._g2h_rtsp_ready_until.get(host, 0.0):
                lock = self._g2h_activate_locks.setdefault(host, asyncio.Lock())
                async with lock:
                    now = time.monotonic()
                    if now >= self._g2h_rtsp_ready_until.get(host, 0.0):
                        open_p = await self._async_probe_ports_resilient(host, (23, 554))
                        self._record_host_ports(host, open_p, replace_ports=(23, 554))
                        if 554 in open_p:
                            self._g2h_rtsp_ready_until[host] = now + _G2H_RTSP_READY_TTL_S
                        else:
                            if 23 not in open_p:
                                raise HomeAssistantError(
                                    f"G2H ({host}) 尚未开启 Telnet (:23)；开启 Telnet 后点击播放即可自动激活纯内存无损 RTSP（不影响 HomeKit）"
                                )
                            if not row.get("auto_ram_rtsp", False):
                                raise HomeAssistantError(
                                    f"G2H ({host}) 尚未激活内存 RTSP；请在视频面板显式点击「启用」后再播放"
                                )
                            res = await async_enable_g2h_ram_rtsp(
                                host,
                                user=str(row.get("telnet_user") or "root"),
                                channel=chan,
                            )
                            if not res.get("ok"):
                                raise HomeAssistantError(f"G2H 内存 RTSP 激活失败: {res.get('error') or '未知错误'}")
                            self._g2h_rtsp_ready_until[host] = time.monotonic() + _G2H_RTSP_READY_TTL_S
                            self._record_host_ports(host, {23, 554})
            self._stream_codecs_by_cam[cam_key] = ("H264", "AAC")
            urls = self.build_source_stream_urls({**row, "host": host, "port": 554, "path": f"/{chan}"})
            return [urls[0]] if urls else []

        if raw_uri.startswith("unihome-aqara-rtsp://"):
            sid = getattr(camera, "source_id", "")
            row = self.enabled_direct_sources().get(sid) or {}
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                host = _norm_host(urlsplit(raw_uri).hostname or "")
            port = int(row.get("port") or 8554)
            chan = str(row.get("path") or "/1080p").lstrip("/") or "1080p"
            if row.get("username") or row.get("password"):
                urls = self.build_source_stream_urls({**row, "host": host, "port": port, "path": f"/{chan}"})
                codecs, status = await self._async_get_rtsp_codecs(urls[0])
                if status == 200:
                    self._record_host_ports(host, {port})
                    self._stream_codecs_by_cam[cam_key] = codecs
                    return urls
            cache_key = (host, chan)
            now_pro = time.monotonic()
            self._prune_aqara_pro_urls_cache(now_pro)
            cached_pro = self._aqara_pro_urls_cache.get(cache_key)
            if cached_pro is not None and now_pro < cached_pro[0]:
                self._aqara_pro_urls_cache.move_to_end(cache_key)
                if (cached_pro[0] - now_pro) < (_AQARA_PRO_URL_TTL_S - _AQARA_PRO_URL_REFRESH_S):
                    t_user = str(row.get("telnet_user") or "root")
                    self._schedule_bg_refresh(
                        ("aqara_pro", host, chan),
                        lambda: self._async_refresh_aqara_pro_urls(host, chan, t_user),
                    )
                self._stream_codecs_by_cam[cam_key] = ("H264", "PCMA")
                return list(cached_pro[1])
            open_p = await self._async_probe_ports_resilient(host, (23,))
            if 23 in open_p:
                urls = await async_fetch_aqara_pro_rtsp_urls(
                    host,
                    user=str(row.get("telnet_user") or "root"),
                    channel=chan,
                )
                if urls:
                    if not self._is_stopped():
                        self._cache_aqara_pro_urls(cache_key, urls, time.monotonic())
                        self._record_host_ports(host, {23, port})
                        self._stream_codecs_by_cam[cam_key] = ("H264", "PCMA")
                    return urls
            raise HomeAssistantError(
                f"G2H Pro ({host}) 机身 8554 端口使用系统动态密钥（Aqara App 不显示该密码）；为 G2H Pro 开启 Telnet (:23) 后无需填密码即可自动读取密钥无损直通，HomeKit 不受影响"
            )

        if raw_uri.startswith("unihome-xiaomi://"):
            did = str(getattr(camera, "did", "") or "")
            info = getattr(camera, "info", None)
            model = str(getattr(info, "model", "") or "")
            ip = str(getattr(info, "ip", "") or "")
            act_fn = getattr(camera, "action", None)
            p2p_action = (act_fn("start_p2p_stream") or act_fn("start_p2p")) if callable(act_fn) else None
            p2p_tuple = (p2p_action.siid, p2p_action.aiid) if p2p_action is not None else None
            has_fn = getattr(camera, "has", None)
            is_battery = is_battery_p2p_model(model) or bool(callable(has_fn) and has_fn("battery_level"))
            p2p_kwargs: dict[str, Any] = {
                "did": did,
                "model": model,
                "host": ip,
                "p2p_start_action": p2p_tuple,
            }
            if accepts_kw(self.xiaomi.async_build_live_p2p_url, "is_battery"):
                p2p_kwargs["is_battery"] = is_battery
            p2p_url = await self.xiaomi.async_build_live_p2p_url(**p2p_kwargs)
            return [p2p_url]

        sid = getattr(camera, "source_id", "")
        row = self.enabled_direct_sources().get(sid) if sid else None
        if row is not None and raw_uri.startswith(("rtsp://", "rtsps://")):
            urls = self.build_source_stream_urls(row)
            if urls:
                offer_low = str(offer_sdp or "").lower()
                need_h264_probe = len(urls) >= 2 and bool(offer_low) and "h265/90000" not in offer_low
                if need_h264_probe:
                    (c0, st0), (c1, _st1) = await asyncio.gather(
                        self._async_get_rtsp_codecs(urls[0]),
                        self._async_get_rtsp_codecs(urls[1]),
                    )
                else:
                    c0, st0 = await self._async_get_rtsp_codecs(urls[0])
                    c1 = ()
                if not c0 and st0 == 404 and (fb_path := ezviz_fallback_path(str(row.get("path") or ""))):
                    fb_urls = self.build_source_stream_urls({**row, "path": fb_path, "sub_path": infer_rtsp_sub_path(fb_path)})
                    if fb_urls:
                        urls = fb_urls
                        if len(urls) >= 2 and offer_low and "h265/90000" not in offer_low:
                            (c0, st0), (c1, _st1) = await asyncio.gather(
                                self._async_get_rtsp_codecs(urls[0]),
                                self._async_get_rtsp_codecs(urls[1]),
                            )
                        else:
                            c0, st0 = await self._async_get_rtsp_codecs(urls[0])
                            c1 = ()
                host_s = str(row.get("host") or "")
                cfg_port = int(row.get("port") or _default_port(str(row.get("kind") or "rtsp")))
                if host_s:
                    if c0 or st0 > 0:
                        self._record_host_ports(host_s, {cfg_port})
                    else:
                        self._record_host_ports(host_s, set(), replace_ports=(cfg_port,))
                if (
                    len(urls) >= 2
                    and offer_low
                    and "h265/90000" not in offer_low
                    and "H265" in c0
                    and "H264" not in c0
                    and "H264" in c1
                ):
                    self._stream_codecs_by_cam[cam_key] = c1
                    return [urls[1]]
                if c0:
                    self._stream_codecs_by_cam[cam_key] = c0
                return urls

        return [raw_uri]
    async def async_on_stream_closed(self, camera: Any) -> None:
        """Send stop-stream to sleeping Xiaomi devices when WebRTC viewers disconnect."""
        did = str(getattr(camera, "did", "") or "")
        info = getattr(camera, "info", None)
        model = str(getattr(info, "model", "") or "")
        act_fn = getattr(camera, "action", None)
        if not did or not callable(act_fn):
            return
        has_fn = getattr(camera, "has", None)
        if is_battery_p2p_model(model) or bool(callable(has_fn) and has_fn("battery_level")):
            stop_act = act_fn("stop_stream") or act_fn("stop_p2p_stream") or act_fn("stop_p2p")
            if stop_act is not None:
                await self.xiaomi.async_stop_p2p_stream(did=did, stop_action=(stop_act.siid, stop_act.aiid))
    async def async_get_provider_still(
        self,
        camera: Any,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        if hasattr(camera, "did") and hasattr(camera, "info"):
            return await self.async_get_xiaomi_still(str(camera.did), str(getattr(camera.info, "model", "") or ""))
        sid = getattr(camera, "source_id", "")
        if sid:
            return await self.async_get_direct_still(sid)
        return None
    async def async_get_xiaomi_still(self, did: str, model: str) -> bytes | None:
        return await self.xiaomi.async_get_cloud_event_still(did, model)
    def _drop_direct_still(self, source_id: str) -> None:
        self._direct_still.drop(source_id)
    def _clear_direct_still_cache(self) -> None:
        self._direct_still.clear_entries()
    def _invalidate_direct_still(self, source_id: str, *, cancel_inflight: bool = True) -> None:
        if not source_id:
            return
        self._direct_still.invalidate(source_id, cancel_inflight=cancel_inflight)
    def _prune_direct_still_cache(self, now: float) -> None:
        self._direct_still.prune(now)
    def _cache_direct_still(self, source_id: str, data: bytes | None, now: float) -> None:
        self._direct_still.put(source_id, data, now, reject_empty=True)
    def _direct_still_result_valid(
        self,
        source_id: str,
        *,
        stop_epoch: int | None,
        gen: int | None,
    ) -> bool:
        if self._is_stopped(stop_epoch):
            return False
        if not self._direct_still.is_gen_current(source_id, gen):
            return False
        return source_id in self.enabled_direct_sources()
    async def _async_fetch_direct_still(
        self,
        source_id: str,
        row: Mapping[str, Any],
        *,
        stop_epoch: int | None = None,
        gen: int | None = None,
    ) -> bytes | None:
        if stop_epoch is None:
            stop_epoch = self._stop_epoch
        if gen is None:
            gen = self._direct_still_gen.get(source_id, 0)
        ent = self._direct_entities.get(source_id)
        eid = str(getattr(ent, "entity_id", "") or "")
        if eid:
            live_stream_id = _STREAM_ID_RE.sub("_", eid)
            live_fn = getattr(self.supervisor, "async_get_live_snapshot", None)
            if callable(live_fn):
                live_data = await live_fn(live_stream_id)
                if live_data:
                    if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                        self._cache_direct_still(source_id, live_data, time.monotonic())
                    return live_data
        if is_battery_p2p_model(str(row.get("model") or "")):
            if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                self._cache_direct_still(source_id, None, time.monotonic())
            return None
        kind = str(row.get("kind") or "rtsp")
        host = str(row.get("host") or "")
        chan = str(row.get("path") or _default_path(kind))
        urls: list[str] = []
        if kind == "aqara_rtsp" and not (row.get("username") or row.get("password")):
            norm_h = _norm_host(host)
            pro_chan = chan.lstrip("/") or "1080p"
            now_pro = time.monotonic()
            self._prune_aqara_pro_urls_cache(now_pro)
            cached_pro = self._aqara_pro_urls_cache.get((norm_h, pro_chan))
            if cached_pro is not None and now_pro < cached_pro[0]:
                self._aqara_pro_urls_cache.move_to_end((norm_h, pro_chan))
                urls = list(cached_pro[1])
            else:
                open_p = await self._async_probe_ports_resilient(
                    norm_h, (23,), first_timeout=0.5, retry_timeout=0.9
                )
                if 23 in open_p and not self._is_stopped(stop_epoch):
                    with contextlib.suppress(Exception):
                        urls = await async_fetch_aqara_pro_rtsp_urls(
                            norm_h,
                            user=str(row.get("telnet_user") or "root"),
                            channel=pro_chan,
                        )
                        if urls and not self._is_stopped(stop_epoch):
                            self._cache_aqara_pro_urls((norm_h, pro_chan), urls, time.monotonic())
        if not urls:
            # Quick preflight check avoids blocking if a camera is unreachable or lacks credentials.
            cfg_port = int(row.get("port") or _default_port(kind))
            probe = await async_probe_rtsp(
                build_rtsp_url(
                    host=host,
                    port=cfg_port,
                    path=chan,
                    username=str(row.get("username") or ""),
                    password=str(row.get("password") or ""),
                ),
                timeout=1.2,
                method="DESCRIBE",
            )
            eff_row: Mapping[str, Any] = row
            if not probe.get("ok") and probe.get("status") == 404 and (fb_path := ezviz_fallback_path(chan)):
                fb_probe = await async_probe_rtsp(
                    build_rtsp_url(
                        host=host,
                        port=cfg_port,
                        path=fb_path,
                        username=str(row.get("username") or ""),
                        password=str(row.get("password") or ""),
                    ),
                    timeout=1.2,
                    method="DESCRIBE",
                )
                if fb_probe.get("ok"):
                    probe = fb_probe
                    eff_row = {**row, "path": fb_path, "sub_path": infer_rtsp_sub_path(fb_path)}
            if host and not self._is_stopped(stop_epoch):
                if probe.get("ok") or probe.get("status"):
                    self._record_host_ports(host, {cfg_port}, invalidate_still=False)
                else:
                    self._record_host_ports(host, set(), replace_ports=(cfg_port,), invalidate_still=False)
            if not probe.get("ok"):
                if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                    self._cache_direct_still(source_id, None, time.monotonic())
                return None
            urls = self.build_source_stream_urls(eff_row)
        if not urls or self._is_stopped(stop_epoch):
            if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
                self._cache_direct_still(source_id, None, time.monotonic())
            return None
        data = await self.supervisor.async_get_snapshot(f"still_{source_id}", urls)
        if self._direct_still_result_valid(source_id, stop_epoch=stop_epoch, gen=gen):
            self._cache_direct_still(source_id, data or None, time.monotonic())
        return data
    async def async_get_direct_still(self, source_id: str) -> bytes | None:
        if self._is_stopped():
            return None
        row = self.enabled_direct_sources().get(source_id)
        if not row:
            return None
        hit, cached_val = self._direct_still.get(source_id, time.monotonic())
        if hit:
            return cached_val
        inflight = self._direct_still_inflight.get(source_id)
        if inflight is not None and not inflight.done():
            return await asyncio.shield(inflight)
        stop_epoch = self._stop_epoch
        gen = self._direct_still.current_gen(source_id)
        task = asyncio.create_task(
            self._async_fetch_direct_still(source_id, row, stop_epoch=stop_epoch, gen=gen)
        )
        self._direct_still.track_task(source_id, task)
        return await asyncio.shield(task)
    def _iter_camera_states(self) -> list[Any]:
        states = getattr(self.hass, "states", None)
        all_fn = getattr(states, "async_all", None) if states is not None else None
        if not callable(all_fn):
            return []
        try:
            return list(all_fn("camera"))
        except TypeError:
            return [
                st for st in all_fn()
                if str(getattr(st, "entity_id", "") or "").startswith("camera.")
            ]
    def resolve_lock_camera_entity(self, lock_did: str, lock_room: str | None = None) -> str:
        """Return configured or same-room camera entity_id paired with a door lock."""
        cfg = self.config()
        explicit = cfg["lock_cameras"].get(lock_did)
        if explicit:
            return explicit
        if not lock_room or self.hass is None:
            return ""
        # Auto-match same-room Xiaomi cateye / video doorbell / doorway camera.
        room_norm = str(lock_room or "").strip()
        if not room_norm:
            return ""
        with contextlib.suppress(Exception):
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            dreg = dr.async_get(self.hass)
            ereg = er.async_get(self.hass)
            areg = ar.async_get(self.hass)
            candidates: list[tuple[int, str]] = []
            for state in self._iter_camera_states():
                eid = str(getattr(state, "entity_id", "") or "")
                if not eid.startswith("camera."):
                    continue
                ent = ereg.async_get(eid)
                dev = dreg.async_get(ent.device_id) if ent and ent.device_id else None
                area_id = (ent.area_id if ent else None) or (dev.area_id if dev else None)
                area = areg.async_get_area(area_id) if area_id else None
                if not area or str(area.name or "").strip() != room_norm:
                    continue
                model = str(getattr(dev, "model", "") or "").lower()
                score = 0 if ("cateye" in model or "doorbell" in model or "猫眼" in eid or "mao_yan" in eid) else 1
                candidates.append((score, eid))
            if candidates:
                candidates.sort()
                return candidates[0][1]
        return ""
    def list_camera_choices(self) -> list[dict[str, str]]:
        """Return all available ``camera.*`` entity choices in HA for lock pairing UI."""
        if self.hass is None:
            return []
        out: list[dict[str, str]] = []
        with contextlib.suppress(Exception):
            for state in self._iter_camera_states():
                eid = str(getattr(state, "entity_id", "") or "")
                if not eid.startswith("camera."):
                    continue
                attrs = getattr(state, "attributes", None) or {}
                out.append({
                    "entity_id": eid,
                    "name": str(attrs.get("friendly_name") or eid),
                    "state": str(getattr(state, "state", "") or "unknown"),
                })
        out.sort(key=lambda r: (r["name"].lower(), r["entity_id"]))
        return out
    async def async_build_panel_summary(self, *, force_probe: bool = False) -> dict[str, Any]:
        """Assemble redacted ``video`` block for ``unihome/ecosystems`` with live port reachability."""
        if not self._scan_done and self.hass is not None:
            with contextlib.suppress(Exception):
                await self.async_scan(timeout=1.4)
        cfg = self.config()
        discovered = self._discovered_candidates()
        merged: dict[str, dict[str, Any]] = {}
        for row in discovered:
            sid = row["id"]
            merged[sid] = {**_strip_source_password(row), "configured": False, "enabled": False}

        for sid, row in cfg["sources"].items():
            clean = _strip_source_password(row)
            disc_sid = _match_unconfigured_sid(merged, sid, clean)
            prev = merged.pop(disc_sid, {}) if disc_sid else merged.get(sid, {})
            merged_row = dict(prev)
            for mk, mv in clean.items():
                if mk == "name":
                    val_name = str(mv or "")
                    prev_name = str(prev.get("name") or "")
                    if val_name and (
                        not prev_name
                        or not _RAW_G2H_NAME_RE.match(val_name)
                        or _RAW_G2H_NAME_RE.match(prev_name)
                    ):
                        merged_row["name"] = val_name
                elif mv not in (None, "") or not merged_row.get(mk):
                    merged_row[mk] = mv
            merged_row["id"] = sid
            merged_row["configured"] = True
            merged[sid] = merged_row

        # Singleflight + short-TTL TCP checks so UI renders fast without N-request probe amplification.
        ports_needed: dict[str, set[int]] = {}
        raw_host_by_norm: dict[str, str] = {}
        for item in merged.values():
            host_str = str(item.get("host") or "")
            if not host_str:
                continue
            if item.get("ha_disabled") or (item.get("configured") and not item.get("enabled", True)):
                continue
            if is_battery_p2p_model(str(item.get("model") or "")):
                continue
            kind = str(item.get("kind") or "rtsp")
            cfg_port = 0
            with contextlib.suppress(TypeError, ValueError):
                p_val = int(item.get("port") or 0)
                if 1 <= p_val <= 65535:
                    cfg_port = p_val
            eff_port = cfg_port or _default_port(kind)
            norm_h = _norm_host(host_str)
            raw_host_by_norm.setdefault(norm_h, host_str)
            pset = ports_needed.setdefault(norm_h, set())
            if kind in ("g2h_ram", "aqara_rtsp"):
                pset.update((23, eff_port))
            else:
                pset.add(eff_port)

        ports_by_host: dict[str, set[int]] = {}
        to_probe: list[tuple[str, tuple[int, ...]]] = []
        now = time.monotonic()
        spawn = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        for norm_h in sorted(ports_needed):
            ptuple = tuple(sorted(ports_needed[norm_h]))
            key = (norm_h, ptuple)
            ts = self._host_probe_ts.get(key)
            if not force_probe and ts is not None and norm_h in self._host_open_ports:
                cached_ports = set(self._host_open_ports[norm_h]) & set(ptuple)
                ports_by_host[norm_h] = cached_ports
                if (now - ts) >= _PANEL_PORT_CACHE_TTL_S and self._started and callable(spawn):
                    with contextlib.suppress(Exception):
                        spawn(self._async_probe_host_ports_shared(raw_host_by_norm[norm_h], ptuple, timeout=0.65))
                elif (now - ts) >= _PANEL_PORT_CACHE_TTL_S and not self._started:
                    to_probe.append((norm_h, ptuple))
            else:
                to_probe.append((norm_h, ptuple))

        if to_probe:
            prev_ports = {
                nh: (set(self._host_open_ports[nh]) if nh in self._host_open_ports else None)
                for nh, _pt in to_probe
            }
            checks = await asyncio.gather(
                *(
                    self._async_probe_host_ports_shared(
                        raw_host_by_norm[nh],
                        pt,
                        timeout=0.65,
                        push=False,
                    )
                    for nh, pt in to_probe
                ),
                return_exceptions=True,
            )
            changed_hosts: set[str] = set()
            for (nh, _pt), chk in zip(to_probe, checks, strict=True):
                ports_by_host[nh] = set(chk) if isinstance(chk, set) else set()
                if nh in self._host_open_ports and prev_ports.get(nh) != self._host_open_ports.get(nh):
                    changed_hosts.add(nh)
            if changed_hosts:
                self._push_panel_rows_for_hosts(changed_hosts)

        for item in merged.values():
            open_p = ports_by_host.get(_norm_host(str(item.get("host") or "")), set())
            kind = str(item.get("kind") or "rtsp")
            eff_port = int(item.get("port") or _default_port(kind))
            if kind in ("g2h_ram", "aqara_rtsp"):
                item["telnet_open"] = 23 in open_p
            item["rtsp_open"] = eff_port in open_p

        # Attach bound HA camera entity_id if present.
        if self.hass is not None:
            for sid, item in merged.items():
                ent = self._direct_entities.get(sid)
                if ent is not None and getattr(ent, "entity_id", None):
                    item["entity_id"] = ent.entity_id

        xm_status = await self.xiaomi.async_status()
        arc_status = await self.archive.async_status()
        return {
            "enabled": cfg["enabled"],
            "engine": self.supervisor.status_dict(),
            "xiaomi_auth": xm_status,
            "sources": sorted(merged.values(), key=lambda r: (str(r.get("kind") or ""), str(r.get("name") or "").lower())),
            "lock_cameras": dict(cfg["lock_cameras"]),
            "camera_choices": self.list_camera_choices(),
            "archive": arc_status,
        }
    def _save_config(self, cfg: dict[str, Any]) -> None:
        norm_cfg = normalize_video_options(cfg)
        if norm_cfg == self.config():
            return
        update_entry_options(self.hass, self.entry, video=norm_cfg)
        self.apply_options_if_needed()
