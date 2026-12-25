# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import archive as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _VideoClipArchiveSplitMixin1:
    __slots__ = ()

    def config(self) -> dict[str, Any]:
        """Return normalized archive sub-options from ``VideoManager``."""
        return dict(self.manager.config().get("archive") or DEFAULT_ARCHIVE_OPTIONS)
    def _spawn(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
    def _cancel_timers(self) -> None:
        for attr in ("_init_handle", "_poll_handle"):
            h = getattr(self, attr)
            if h is not None:
                h.cancel()
                setattr(self, attr, None)
        for h in self._event_handles.values():
            h.cancel()
        self._event_handles.clear()
        self._pending_sync_dids.clear()
        self._pending_sync_all = False
    def _arm_poll_timer(self, interval_s: int) -> None:
        if self._poll_handle is not None:
            self._poll_handle.cancel()
            self._poll_handle = None
        if interval_s <= 0 or self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _on_poll() -> None:
            self._poll_handle = None
            if self._stopped:
                return
            self._spawn(self._async_bg_sync(did=None), name="unihome_video_archive_poll")
            self._arm_poll_timer(int(self.config().get("poll_interval_s") or 0))

        self._poll_handle = loop.call_later(float(interval_s), _on_poll)
    def _sync_dir_key(self, cur_dir: str) -> None:
        if self._last_dir_key is None:
            self._last_dir_key = cur_dir
        elif self._last_dir_key != cur_dir:
            self._seen.clear()
            self._deleted_fids.clear()
            self._last_clip_by_did.clear()
            self._seen_loaded = False
            self._dir_gen += 1
            self._last_dir_key = cur_dir
    def start(self) -> None:
        """Arm periodic/initial event clip backfill when enabled."""
        self._stopped = False
        cfg = self.config()
        self._sync_dir_key(str(cfg.get("storage_dir") or ""))
        if not cfg["enabled"]:
            return
        ensure_clip_view_registered(self.hass)
        if self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._init_handle is None:
            def _kick() -> None:
                self._init_handle = None
                if not self._stopped and self.config()["enabled"]:
                    self._spawn(self._async_initial_sync(), name="unihome_video_archive_init")

            self._init_handle = loop.call_later(_INITIAL_SYNC_DELAY_S, _kick)
        self._arm_poll_timer(int(cfg["poll_interval_s"]))
    def apply_options(self) -> None:
        """Re-apply changed archive settings cleanly without duplicating timers."""
        self._cancel_timers()
        cfg = self.config()
        self._sync_dir_key(str(cfg.get("storage_dir") or ""))
        if cfg["enabled"] and not self._stopped:
            self.start()
    async def async_stop(self) -> None:
        """Cancel timers and active tasks cleanly on unload/shutdown."""
        self._stopped = True
        self._cancel_timers()
        for proc in list(self._active_procs):
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        tasks = list(self._tasks)
        for t in tasks:
            if not t.done():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active_procs.clear()
    def _eligible_entries(self) -> list[tuple[str, str, str]]:
        hub = getattr(self.runtime, "hub", None)
        devices = getattr(hub, "devices", None) if hub is not None else None
        if not isinstance(devices, Mapping):
            return []
        excluded = getattr(self.runtime, "excluded", ()) or ()
        src_fn = getattr(hub, "sources", None)
        spec_fn = getattr(hub, "spec_for", None)
        out: list[tuple[str, str, str]] = []
        for did, info in devices.items():
            did_s = str(did or "").strip()
            if not did_s or did_s in excluded:
                continue
            srcs = src_fn(did_s) if callable(src_fn) else None
            spec = spec_fn(did_s) if callable(spec_fn) else None
            if is_xiaomi_archive_candidate(did_s, info, srcs, spec):
                name = str(getattr(info, "name", "") or did_s)
                model = str(getattr(info, "model", "") or "")
                out.append((did_s, name, model))
        out.sort(key=lambda r: (r[1].lower(), r[0]))
        return out
    def eligible_devices(self) -> list[dict[str, str]]:
        """Return candidate Xiaomi camera/doorbell/cateye devices for UI selection."""
        return [
            {
                "did": did,
                "sanitized_did": sanitize_did(did),
                "name": name,
                "model": model,
                "entity_id": self._find_camera_entity_id(did),
            }
            for did, name, model in self._eligible_entries()
        ]
    def _target_entries(self, only_did: str | None = None) -> list[tuple[str, str, str]]:
        cfg = self.config()
        eligible = {did: (did, name, model) for did, name, model in self._eligible_entries()}
        selected = cfg.get("devices") or []
        mode = str(cfg.get("selection_mode") or ("selected" if selected else "all")).strip().lower()
        if only_did:
            hit = eligible.get(only_did)
            if hit is not None:
                return [hit]
            hub = getattr(self.runtime, "hub", None)
            info = getattr(hub, "devices", {}).get(only_did) if hub is not None else None
            if info is not None:
                src_fn = getattr(hub, "sources", None)
                spec_fn = getattr(hub, "spec_for", None)
                srcs_raw = src_fn(only_did) if callable(src_fn) else None
                srcs = srcs_raw if isinstance(srcs_raw, Iterable) else None
                spec = spec_fn(only_did) if callable(spec_fn) else None
                if is_xiaomi_archive_candidate(only_did, info, srcs, spec):
                    return [(only_did, str(getattr(info, "name", "") or only_did), str(getattr(info, "model", "") or ""))]
            return []
        if mode == "selected":
            return [eligible[d] for d in selected if d in eligible]
        return list(eligible.values())
    def _schedule_debounced_sync(self, did: str, delay_s: float) -> None:
        if self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        prev = self._event_handles.pop(did, None)
        if prev is not None:
            prev.cancel()

        def _fire() -> None:
            self._event_handles.pop(did, None)
            if self._stopped or not self.config()["enabled"]:
                return
            self._spawn(self._async_bg_sync(did=did), name=f"unihome_video_archive_ev:{did}")

        self._event_handles[did] = loop.call_later(delay_s, _fire)
    def note_device_event(self, did: str) -> None:
        """Schedule a debounced event-clip download when a camera/doorbell event arrives."""
        if self._stopped or not did:
            return
        cfg = self.config()
        if not cfg["enabled"]:
            return
        targets = {d for d, _n, _m in self._target_entries()}
        if did not in targets:
            return
        self._schedule_debounced_sync(did, _EVENT_DEBOUNCE_S)
    async def _async_initial_sync(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            root = await run_blocking(self.hass, resolve_archive_dir, self.hass, self.config()["storage_dir"])
            await run_blocking(self.hass, _cleanup_stale_tmp_sync, root)
            await self._ensure_seen_loaded(root)
            for did in list(self._last_clip_by_did):
                self._notify_camera_state(did)
        await self._async_bg_sync(did=None)
    def _record_seen(self, sdid: str, fid: str, dur_s: float, is_over: bool) -> None:
        key = (sdid, fid)
        self._seen.pop(key, None)
        self._seen[key] = (dur_s, is_over)
        while len(self._seen) > _MAX_SEEN_CLIPS:
            self._seen.pop(next(iter(self._seen)))
    def _set_last_clip_for_did(self, did: str, newest: dict[str, Any] | None) -> None:
        sdid = sanitize_did(did)
        keys = [did, sdid]
        for e_did, _n, _m in self._eligible_entries():
            if sanitize_did(e_did) == sdid and e_did not in keys:
                keys.append(e_did)
        for k in keys:
            if newest is not None:
                self._last_clip_by_did[k] = newest
            else:
                self._last_clip_by_did.pop(k, None)
        self._notify_camera_state(did)
    def _schedule_followup_sync(self, delay_s: float = 0.05) -> None:
        if self._stopped or self.hass is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if _FOLLOWUP_HANDLE_KEY in self._event_handles and delay_s > 0.0:
            return
        prev = self._event_handles.pop(_FOLLOWUP_HANDLE_KEY, None)
        if prev is not None:
            prev.cancel()

        def _fire() -> None:
            self._event_handles.pop(_FOLLOWUP_HANDLE_KEY, None)
            if self._stopped or not self.config()["enabled"]:
                self._pending_sync_dids.clear()
                self._pending_sync_all = False
                return
            if self._lock.locked():
                self._schedule_followup_sync(delay_s=0.5)
                return
            self._spawn(self._async_drain_pending_sync(), name="unihome_video_archive_followup")

        self._event_handles[_FOLLOWUP_HANDLE_KEY] = loop.call_later(max(0.0, delay_s), _fire)
    async def _async_drain_pending_sync(self) -> None:
        if self._stopped or self._lock.locked():
            return
        run_all = self._pending_sync_all
        dids = sorted(self._pending_sync_dids)
        self._pending_sync_all = False
        self._pending_sync_dids.clear()
        if run_all or len(dids) > 1:
            await self._async_bg_sync(did=None)
        elif dids:
            await self._async_bg_sync(did=dids[0])
    async def _async_bg_sync(self, *, did: str | None) -> None:
        if self._lock.locked():
            if did is None:
                self._pending_sync_all = True
                self._pending_sync_dids.clear()
            elif not self._pending_sync_all:
                self._pending_sync_dids.add(did)
            self._schedule_followup_sync(delay_s=0.05)
            return
        try:
            await self.async_sync(did=did, skip_if_busy=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
    async def _ensure_seen_loaded(self, root: Path) -> None:
        if self._seen_loaded:
            return
        existing = await run_blocking(self.hass, _scan_clips_sync, root)
        eligible_by_sdid = {sanitize_did(did): did for did, _n, _m in self._eligible_entries()}
        for c in existing:
            sdid = sanitize_did(str(c.get("did") or ""))
            if sdid:
                summary = {
                    "create_time_ms": c.get("create_time_ms") or 0,
                    "event_type": c.get("event_type") or "Event",
                    "media_content_id": c.get("media_content_id") or "",
                    "duration_s": c.get("duration_s") or 0.0,
                }
                self._last_clip_by_did.setdefault(sdid, summary)
                raw_did = eligible_by_sdid.get(sdid)
                if raw_did and raw_did != sdid:
                    self._last_clip_by_did.setdefault(raw_did, summary)
        for c in reversed(existing[:_MAX_SEEN_CLIPS]):
            fid = str(c.get("file_id") or "")
            if fid:
                sdid = sanitize_did(str(c.get("did") or ""))
                self._record_seen(
                    sdid,
                    fid,
                    float(c.get("duration_s") or 0.0),
                    bool(c.get("is_over", True)),
                )
        self._seen_loaded = True
    async def _resolve_key_bytes(
        self,
        sess: Any,
        key_uri: str,
        endpoints: CloudEndpoints,
        cache: dict[str, bytes],
    ) -> bytes:
        cached = cache.get(key_uri)
        if cached is not None:
            return cached
        if key_uri.startswith("data:"):
            head, _, b64_part = key_uri.partition(",")
            if ";base64" not in head.lower() or not b64_part:
                raise ValueError("unsupported HLS key data URI")
            kb = base64.b64decode(b64_part)
        else:
            if not _is_allowed_xiaomi_url(key_uri, endpoints):
                raise ValueError("disallowed HLS key host")
            async with sess.get(
                key_uri,
                allow_redirects=False,
                timeout=ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    raise ValueError(f"HLS key HTTP {resp.status}")
                kb = await read_bounded_response(resp, _MAX_KEY_BYTES)
        if kb is None:
            raise ValueError("empty or unreadable HLS key response")
        if len(kb) != 16:
            raise ValueError(f"unexpected HLS AES key length {len(kb)}")
        cache[key_uri] = kb
        return kb
    async def _concat_with_ffmpeg(
        self,
        ffmpeg_bin: str,
        work_dir: Path,
        part_paths: list[Path],
        out_mp4: Path,
        *,
        is_ts: bool,
    ) -> None:
        list_file = work_dir / "concat.txt"
        await run_blocking(
            self.hass,
            list_file.write_text,
            "\n".join(f"file '{p.name}'" for p in part_paths) + "\n",
            "utf-8",
        )

        async def _run(use_adtstoasc: bool) -> tuple[int, str]:
            cmd = [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c",
                "copy",
            ]
            if use_adtstoasc:
                cmd.extend(["-bsf:a", "aac_adtstoasc"])
            cmd.extend(["-movflags", "+faststart", str(out_mp4)])
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._active_procs.add(proc)
            try:
                async with asyncio.timeout(_FFMPEG_TIMEOUT_S):
                    _out, err = await proc.communicate()
                return int(proc.returncode or 0), err.decode("utf-8", errors="replace").strip()
            except BaseException:
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(BaseException):
                    await proc.wait()
                raise
            finally:
                self._active_procs.discard(proc)

        rc, stderr = await _run(is_ts)
        if rc != 0 and is_ts:
            rc, stderr = await _run(False)
        if rc != 0 or not await run_blocking(self.hass, out_mp4.is_file):
            raise RuntimeError(f"ffmpeg concat failed (rc={rc}): {scrub_media_url(stderr)[:160]}")
    async def _download_and_save_clip(
        self,
        *,
        root: Path,
        ev: Mapping[str, Any],
        name: str,
        endpoints: CloudEndpoints,
        ffmpeg_bin: str | None,
        max_clip_bytes: int,
        save_thumb: bool,
        sess: Any,
    ) -> dict[str, Any]:
        did = str(ev["did"])
        model = str(ev["model"])
        file_id = str(ev["file_id"])
        is_alarm = bool(ev.get("is_alarm", True))
        create_ms = int(ev.get("create_time_ms") or 0)
        dur_s = float(ev.get("duration_s") or 0.0)
        event_type = str(ev.get("event_type") or "Event")

        m3u8_text: str | None = None
        for codec in ("H264", "H265"):
            m3u8_text = await self.manager.xiaomi.async_fetch_cloud_event_m3u8(
                did, model, file_id, is_alarm=is_alarm, video_codec=codec
            )
            if m3u8_text:
                break
        if not m3u8_text:
            raise RuntimeError("empty SmartCamera m3u8 playlist")

        segs = parse_hls_playlist(m3u8_text, base_url=endpoints.smartcamera_api_base)
        if not segs:
            raise RuntimeError("SmartCamera m3u8 contained zero segments")

        tmp_root = root / ".tmp"
        await run_blocking(self.hass, lambda: tmp_root.mkdir(parents=True, exist_ok=True))
        work_dir = Path(
            await run_blocking(
                self.hass,
                tempfile.mkdtemp,
                prefix="uh_clip_",
                dir=str(tmp_root),
            )
        )

        key_cache: dict[str, bytes] = {}
        part_paths: list[Path] = []
        ts_segments_mem: list[bytes] = []
        total_dl = 0
        is_ts = False
        stream_remuxer = (
            _NATIVE_HLS_REMUXER_CLS(str(work_dir), True)
            if _NATIVE_HLS_REMUXER_CLS is not None
            else None
        )
        try:
            for idx, seg in enumerate(segs):
                if not _is_allowed_xiaomi_url(seg.url, endpoints):
                    raise ValueError("disallowed HLS segment host")
                async with sess.get(
                    seg.url,
                    allow_redirects=False,
                    timeout=ClientTimeout(total=20),
                ) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"segment {idx} HTTP {resp.status}")
                    raw_seg = await read_bounded_response(resp, _MAX_SEGMENT_BYTES)
                if raw_seg is None:
                    raise RuntimeError(f"segment {idx} unreadable")
                if len(raw_seg) > _MAX_SEGMENT_BYTES:
                    raise ValueError(f"segment {idx} exceeded max segment size")
                if not raw_seg:
                    raise ValueError(f"segment {idx} is empty")
                total_dl += len(raw_seg)
                if total_dl > max_clip_bytes:
                    raise ValueError("clip exceeded archive capacity bound")
                if stream_remuxer is not None:
                    if seg.key_method == "AES-128" and seg.key_uri:
                        key_bytes = await self._resolve_key_bytes(sess, seg.key_uri, endpoints, key_cache)
                        iv_bytes: bytes | None = seg.iv
                    elif seg.key_method == "NONE":
                        key_bytes = None
                        iv_bytes = None
                    else:
                        raise ValueError(f"unsupported HLS key method {seg.key_method}")
                    await run_blocking(
                        self.hass,
                        stream_remuxer.push_segment,
                        raw_seg,
                        key_bytes,
                        iv_bytes,
                    )
                    continue

                if seg.key_method == "AES-128" and seg.key_uri:
                    key_bytes = await self._resolve_key_bytes(sess, seg.key_uri, endpoints, key_cache)
                    plain_seg = await run_blocking(self.hass, decrypt_aes_cbc_pkcs7, raw_seg, key_bytes, seg.iv)
                elif seg.key_method == "NONE":
                    plain_seg = raw_seg
                else:
                    raise ValueError(f"unsupported HLS key method {seg.key_method}")

                if not plain_seg:
                    raise ValueError(f"segment {idx} is empty")
                if idx == 0 and plain_seg[:1] == b"\x47":
                    is_ts = True
                if is_ts and _NATIVE_REMUX_TS_TO_MP4 is not None:
                    ts_segments_mem.append(plain_seg)
                else:
                    ext = ".ts" if is_ts else ".mp4"
                    seg_path = work_dir / f"s{idx:03d}{ext}"
                    await run_blocking(self.hass, _write_segment_file_sync, seg_path, plain_seg)
                    part_paths.append(seg_path)

            out_mp4 = work_dir / "out.mp4"
            remuxed_in_rust = False
            if stream_remuxer is not None:
                outcome = await run_blocking(self.hass, stream_remuxer.finish_to_path, str(out_mp4))
                if outcome[0] == "native_mp4":
                    remuxed_in_rust = True
                else:
                    _, is_ts, fb_paths, fb_reason = outcome
                    part_paths = [Path(p) for p in fb_paths]
                    _LOG.debug("native streaming HLS remux fell back to ffmpeg: %s", fb_reason)
            elif is_ts and ts_segments_mem and _NATIVE_REMUX_TS_TO_MP4 is not None:
                try:
                    mp4_bytes = await run_blocking(self.hass, _NATIVE_REMUX_TS_TO_MP4, ts_segments_mem)
                    await run_blocking(self.hass, _write_segment_file_sync, out_mp4, mp4_bytes)
                    remuxed_in_rust = True
                except ValueError as remux_err:
                    _LOG.debug("native MPEG-TS remux fell back to ffmpeg: %s", remux_err)
                    for s_idx, s_buf in enumerate(ts_segments_mem):
                        seg_path = work_dir / f"s{s_idx:03d}.ts"
                        await run_blocking(self.hass, _write_segment_file_sync, seg_path, s_buf)
                        part_paths.append(seg_path)
                finally:
                    ts_segments_mem.clear()

            if not remuxed_in_rust:
                if len(part_paths) == 1 and not is_ts and not ffmpeg_bin:
                    out_mp4 = part_paths[0]
                else:
                    if not ffmpeg_bin:
                        raise RuntimeError("ffmpeg binary unavailable")
                    await self._concat_with_ffmpeg(ffmpeg_bin, work_dir, part_paths, out_mp4, is_ts=is_ts)

            thumb_bytes: bytes | None = None
            img_store_id = str(ev.get("img_store_id") or "").strip()
            if save_thumb and img_store_id:
                thumb_bytes = await self.manager.xiaomi.async_download_cloud_still_by_id(
                    did, file_id, img_store_id
                )

            safe_did = sanitize_did(did)
            stem = build_clip_stem(create_ms, file_id)
            dst_dir = root / safe_did
            dst_mp4 = dst_dir / f"{stem}.mp4"
            dst_thumb = dst_dir / f"{stem}.jpg"
            dst_json = dst_dir / f"{stem}.json"

            sidecar = {
                "did": did,
                "name": name,
                "model": model,
                "file_id": file_id,
                "event_type": event_type,
                "create_time_ms": create_ms,
                "duration_s": round(dur_s, 1),
                "is_over": bool(ev.get("is_over", True)),
            }
            skey = (safe_did, file_id)
            async with self._io_lock:
                if skey in self._deleted_fids:
                    raise _ClipDeletedError()
                total_bytes = await run_blocking(
                    self.hass,
                    _replace_clip_outputs_sync,
                    out_mp4,
                    dst_mp4,
                    thumb_bytes,
                    dst_thumb,
                    sidecar,
                    dst_json,
                )
            return {
                "did": safe_did,
                "raw_did": did,
                "name": name,
                "model": model,
                "file_id": file_id,
                "event_type": event_type,
                "create_time_ms": create_ms,
                "duration_s": round(dur_s, 1),
                "is_over": bool(ev.get("is_over", True)),
                "size_bytes": total_bytes,
                "filename": dst_mp4.name,
                "stem": stem,
                "has_thumb": bool(thumb_bytes),
                "path": str(dst_mp4),
                "media_content_id": f"media-source://{DOMAIN}/clips/{safe_did}/{dst_mp4.name}",
                "thumbnail_url": f"{CLIP_VIEW_URL_PREFIX}/{safe_did}/{dst_thumb.name}" if thumb_bytes else "",
            }
        finally:
            cleanup_task = asyncio.ensure_future(run_blocking(self.hass, shutil.rmtree, work_dir, True))
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                cleanup_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
                raise
    def _find_camera_entity(self, did: str) -> tuple[Any | None, str]:
        mgr = getattr(self.runtime, "manager", None)
        objs = getattr(mgr, "objects", None)
        by_did = getattr(mgr, "_known_by_did", None)
        if isinstance(by_did, Mapping) and isinstance(objs, Mapping):
            for uid in by_did.get(did, ()):
                ent = objs.get(uid)
                eid = str(getattr(ent, "entity_id", "") or "")
                if eid.startswith("camera."):
                    return ent, eid
        if isinstance(objs, Mapping):
            for ent in objs.values():
                if getattr(ent, "did", None) == did:
                    eid = str(getattr(ent, "entity_id", "") or "")
                    if eid.startswith("camera."):
                        return ent, eid
        if self.hass is not None:
            with contextlib.suppress(Exception):
                dev_reg = dr.async_get(self.hass)
                ent_reg = er.async_get(self.hass)
                dev = get_device_by_did(dev_reg, did)
                dev_id = getattr(dev, "id", None) if dev is not None else None
                if dev_id:
                    for ent in iter_entity_entries(ent_reg):
                        eid = str(getattr(ent, "entity_id", "") or "")
                        if eid.startswith("camera.") and getattr(ent, "device_id", None) == dev_id:
                            return None, eid
        return None, ""
    def _find_camera_entity_id(self, did: str) -> str:
        return self._find_camera_entity(did)[1]
    def _notify_camera_state(self, did: str) -> None:
        ent, _eid = self._find_camera_entity(did)
        write_state = getattr(ent, "async_write_ha_state", None) if ent is not None else None
        if callable(write_state):
            with contextlib.suppress(Exception):
                write_state()
