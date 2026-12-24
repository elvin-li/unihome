# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import manager as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _VideoManagerSplitMixin1:
    __slots__ = ()

    @property
    def _direct_still_cache_bytes(self) -> int:
        return self._direct_still.total_bytes

    @_direct_still_cache_bytes.setter
    def _direct_still_cache_bytes(self, value: int) -> None:
        self._direct_still.total_bytes = max(0, int(value))
    @staticmethod
    def _direct_source_still_sig(row: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            bool(row.get("enabled", True)),
            str(row.get("kind") or "rtsp"),
            _norm_host(str(row.get("host") or "")),
            int(row.get("port") or 0),
            str(row.get("path") or ""),
            str(row.get("sub_path") or ""),
            str(row.get("username") or ""),
            str(row.get("password") or ""),
            str(row.get("telnet_user") or "root"),
        )
    def _is_stopped(self, stop_epoch: int | None = None) -> bool:
        return (
            self._stopped
            or bool(getattr(self.runtime, "_stopped", False))
            or (stop_epoch is not None and self._stop_epoch != stop_epoch)
        )
    def config(self) -> dict[str, Any]:
        return normalize_video_options(self.runtime.option("video"))
    def start(self) -> None:
        if self._started:
            return
        self._stopped = False
        self._started = True
        self.supervisor.attach_stop_listener()
        self._try_register_provider()
        if self.hass is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                if self._preload_task is None or self._preload_task.done():
                    self._preload_task = asyncio.create_task(self.xiaomi.async_preload())
                if self.config().get("sources"):
                    def _kick() -> None:
                        self._initial_scan_handle = None
                        if self._started and not self._is_stopped():
                            self._initial_scan_task = asyncio.create_task(self._async_initial_scan())

                    self._initial_scan_handle = loop.call_later(0.05, _kick)
        self.archive.start()
    async def _async_initial_scan(self) -> None:
        stop_epoch = self._stop_epoch
        with contextlib.suppress(Exception):
            warmup_fn = getattr(self.supervisor, "async_warmup_binaries", None)
            if callable(warmup_fn):
                await warmup_fn()
        if self._is_stopped(stop_epoch):
            return
        with contextlib.suppress(Exception):
            await self.async_scan(timeout=1.6)
        if self._is_stopped(stop_epoch):
            return
        with contextlib.suppress(Exception):
            await self._async_prewarm_source_caches(stop_epoch)
    async def _async_prewarm_source_caches(self, stop_epoch: int) -> None:
        """Warm RTSP SDP codec cache and G2H Pro dynamic URLs off the Play click path."""
        if self._is_stopped(stop_epoch):
            return
        coros: list[Any] = []
        for row in self.enabled_direct_sources().values():
            if is_battery_p2p_model(str(row.get("model") or "")):
                continue
            kind = str(row.get("kind") or "rtsp")
            host = _norm_host(str(row.get("host") or ""))
            if not host:
                continue
            if kind == "rtsp":
                for url in self.build_source_stream_urls(row):
                    coros.append(self._async_get_rtsp_codecs(url))
            elif kind == "aqara_rtsp":
                if row.get("username") or row.get("password"):
                    urls = self.build_source_stream_urls(row)
                    if urls:
                        coros.append(self._async_get_rtsp_codecs(urls[0]))
                elif 23 in (self._host_open_ports.get(host) or ()):
                    chan = str(row.get("path") or "/1080p").lstrip("/") or "1080p"
                    coros.append(self._async_refresh_aqara_pro_urls(host, chan, str(row.get("telnet_user") or "root")))
        if coros:
            await asyncio.gather(*coros, return_exceptions=True)
    async def _async_refresh_aqara_pro_urls(self, host: str, chan: str, telnet_user: str) -> list[str]:
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch) or not host:
            return []
        with contextlib.suppress(Exception):
            urls = await async_fetch_aqara_pro_rtsp_urls(host, user=telnet_user, channel=chan)
            if urls and not self._is_stopped(stop_epoch):
                self._cache_aqara_pro_urls((host, chan), urls, time.monotonic())
                return urls
        return []
    def ensure_provider(self) -> UniHomeWebRTCProvider:
        if self.provider is None:
            self.provider = UniHomeWebRTCProvider(
                self.hass,
                self.supervisor,
                resolve_stream=self.async_resolve_live_stream,
                on_close=self.async_on_stream_closed,
                get_image=self.async_get_provider_still,
                get_stream_codecs=self.get_last_stream_codecs,
            )
        return self.provider
    def _try_register_provider(self) -> None:
        if self._provider_unsub is not None or self.hass is None:
            return
        if "camera" not in getattr(self.hass, "data", {}):
            return
        try:
            from homeassistant.components.camera import async_register_webrtc_provider

            provider = self.ensure_provider()
            self._provider_unsub = async_register_webrtc_provider(self.hass, provider)
        except Exception as err:
            _LOG.debug("deferred WebRTC provider registration (%s)", type(err).__name__)
    async def async_stop(self) -> None:
        self._stopped = True
        self._started = False
        self._stop_epoch += 1
        self._config_epoch += 1
        if self._initial_scan_handle is not None:
            self._initial_scan_handle.cancel()
            self._initial_scan_handle = None
        tasks_to_await: list[asyncio.Task[Any]] = []
        for task_attr in ("_initial_scan_task", "_preload_task"):
            task = getattr(self, task_attr)
            setattr(self, task_attr, None)
            if task is not None:
                if not task.done():
                    task.cancel()
                tasks_to_await.append(task)
        tasks_to_await.extend(self._direct_still.drain_tasks())
        for task in (
            *self._port_recheck_tasks.values(),
            *self._host_probe_inflight.values(),
            *self._g2h_auto_heal_tasks.values(),
            *self._bg_refresh_tasks.values(),
        ):
            if not task.done():
                task.cancel()
            tasks_to_await.append(task)
        self._port_recheck_tasks.clear()
        self._port_recheck_inflight.clear()
        self._host_probe_inflight.clear()
        self._g2h_auto_heal_tasks.clear()
        self._bg_refresh_tasks.clear()
        if tasks_to_await:
            await asyncio.gather(*tasks_to_await, return_exceptions=True)
        unsub, self._provider_unsub = self._provider_unsub, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
        if self.provider is not None:
            await self.provider.async_close_all_sessions()
        await self.supervisor.async_stop()
        await self.archive.async_stop()
        await self.xiaomi.async_close()
        self._direct_entities.clear()
        self._camera_adder = None
        self._ir_switches.clear()
        self._switch_adder = None
        self._ir_state_by_sid.clear()
        self._mdns_cache.clear()
        self._g2h_rtsp_ready_until.clear()
        self._g2h_activate_locks.clear()
        self._aqara_pro_urls_cache.clear()
        self._clear_direct_still_cache()
        self._direct_still_gen.clear()
        self._direct_still_source_sigs.clear()
        self._rtsp_codecs_cache.clear()
        self._stream_codecs_by_cam.clear()
        self._host_open_ports.clear()
        self._host_alive.clear()
        self._port_recheck_ts.clear()
        self._port_recheck_next_ts.clear()
        self._port_recheck_failures.clear()
        self._host_probe_ts.clear()
        self._host_probe_sem = None
        self._g2h_auto_heal_cooldown.clear()
        self._g2h_auto_heal_failures.clear()
        self._last_reg_sync_sig = None
        self._last_applied_cfg = None
        self._scan_done = False
    def _has_panel_subscribers(self) -> bool:
        has_subs_fn = getattr(self.runtime, "_has_panel_subs", None)
        if callable(has_subs_fn):
            return bool(has_subs_fn())
        if hasattr(self.runtime, "_panel_subs"):
            return bool(getattr(self.runtime, "_panel_subs", None))
        return callable(getattr(self.runtime, "panel_push", None))
    def _push_panel_rows_for_hosts(self, norm_hosts: set[str] | frozenset[str]) -> None:
        if self._is_stopped() or not norm_hosts:
            return
        want_hosts = {h for h in norm_hosts if h}
        if not want_hosts:
            return
        bridged_cache = getattr(self.runtime, "_bridged_ha_cache", None)
        has_cache_dict = isinstance(bridged_cache, dict)
        has_subs = self._has_panel_subscribers()
        if not has_subs:
            if has_cache_dict and bridged_cache:
                for sid, cfg_row in self.enabled_direct_sources().items():
                    if _norm_host(str(cfg_row.get("host") or "")) in want_hosts:
                        bridged_cache.pop(f"video_{sid}", None)
            return
        rows = self.collect_panel_device_rows(allow_recheck=False, hosts=want_hosts)
        if not rows:
            return
        push_fn = getattr(self.runtime, "panel_push", None)
        for row in rows:
            did = str(row.get("did") or "")
            if not did:
                continue
            if has_cache_dict:
                bridged_cache[did] = row
            if callable(push_fn):
                with contextlib.suppress(Exception):
                    push_fn("device", row)
    def _push_panel_rows_for_host(self, norm_h: str) -> None:
        if norm_h:
            self._push_panel_rows_for_hosts({norm_h})
    def _record_host_ports(
        self,
        host: str,
        open_ports: set[int],
        *,
        replace_ports: tuple[int, ...] = (),
        push: bool = True,
        invalidate_still: bool = True,
        host_alive: bool | None = None,
    ) -> bool:
        if self._is_stopped():
            return False
        norm_h = _norm_host(host)
        if not norm_h:
            return False
        prev = self._host_open_ports.get(norm_h)
        prev_alive = self._host_alive.get(norm_h)
        cur = ((set(prev) - set(replace_ports)) if prev is not None else set()) | set(open_ports)
        eff_alive = True if cur else (bool(host_alive) if host_alive is not None else bool(prev_alive))
        self._host_open_ports[norm_h] = cur
        self._host_alive[norm_h] = eff_alive
        for cand in self._mdns_cache:
            if _norm_host(str(cand.get("host") or "")) == norm_h:
                cand["telnet_open"] = 23 in cur
                cport = int(cand.get("port") or _default_port(str(cand.get("kind") or "rtsp")))
                cand["rtsp_open"] = cport in cur
        changed = (prev != cur) or (prev_alive != eff_alive)
        if 554 in cur:
            if any(
                str(r.get("kind") or "") == "g2h_ram" and _norm_host(str(r.get("host") or "")) == norm_h
                for r in self.enabled_direct_sources().values()
            ):
                ready_exp = time.monotonic() + _G2H_RTSP_READY_TTL_S
                if ready_exp > self._g2h_rtsp_ready_until.get(norm_h, 0.0):
                    self._g2h_rtsp_ready_until[norm_h] = ready_exp
        elif 554 in replace_ports:
            self._g2h_rtsp_ready_until.pop(norm_h, None)
        if cur:
            self._port_recheck_failures.pop(norm_h, None)
            self._port_recheck_next_ts.pop(norm_h, None)
        if changed:
            if invalidate_still:
                for sid, cfg_row in self.config()["sources"].items():
                    if _norm_host(str(cfg_row.get("host") or "")) == norm_h and (
                        sid in self._direct_still_cache or sid in self._direct_still_inflight
                    ):
                        self._invalidate_direct_still(sid, cancel_inflight=False)
            if push:
                self._push_panel_rows_for_host(norm_h)
        self._maybe_schedule_g2h_auto_heal(norm_h, cur)
        return changed
    async def _async_probe_host_ports_shared(
        self,
        host: str,
        ports: tuple[int, ...],
        *,
        timeout: float = 0.65,
        push: bool = True,
    ) -> set[int]:
        if self._is_stopped():
            return set()
        norm_h = _norm_host(host)
        ptuple = tuple(sorted(set(ports)))
        if not norm_h or not ptuple:
            return set()
        key = (norm_h, ptuple)
        inflight = self._host_probe_inflight.get(key)
        if inflight is not None and not inflight.done():
            return set(await asyncio.shield(inflight))
        epoch = self._config_epoch
        stop_epoch = self._stop_epoch

        async def _run_probe() -> set[int]:
            if self._host_probe_sem is None:
                self._host_probe_sem = asyncio.Semaphore(_HOST_PROBE_CONCURRENCY)
            async with self._host_probe_sem:
                if self._is_stopped(stop_epoch):
                    return set()
                if async_probe_host_ports is _ORIG_ASYNC_PROBE_HOST_PORTS:
                    found, alive = await async_probe_host_ports_with_liveness(host, ptuple, timeout=timeout)
                else:
                    found = await async_probe_host_ports(host, ptuple, timeout=timeout)
                    alive = bool(found)
            open_set = set(found) if isinstance(found, set) else set()
            if epoch == self._config_epoch and not self._is_stopped(stop_epoch):
                self._host_probe_ts[key] = time.monotonic()
                self._record_host_ports(
                    norm_h, open_set, replace_ports=ptuple, push=push, host_alive=bool(alive or open_set)
                )
            return open_set

        task = asyncio.create_task(_run_probe())
        self._host_probe_inflight[key] = task

        def _done(done_task: asyncio.Task[set[int]]) -> None:
            if self._host_probe_inflight.get(key) is done_task:
                self._host_probe_inflight.pop(key, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_done)
        return set(await asyncio.shield(task))
    def _maybe_schedule_g2h_auto_heal(self, norm_h: str, open_ports: set[int]) -> None:
        if (
            not self._started
            or self.hass is None
            or self._is_stopped()
            or not norm_h
            or 23 not in open_ports
            or 554 in open_ports
            or norm_h in self._g2h_auto_heal_tasks
            or time.monotonic() < self._g2h_auto_heal_cooldown.get(norm_h, 0.0)
        ):
            return
        target_row: dict[str, Any] | None = None
        for cfg_row in self.enabled_direct_sources().values():
            if (
                str(cfg_row.get("kind") or "") == "g2h_ram"
                and bool(cfg_row.get("auto_ram_rtsp", False))
                and _norm_host(str(cfg_row.get("host") or "")) == norm_h
            ):
                target_row = dict(cfg_row)
                break
        if target_row is None:
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            spawn = asyncio.create_task
        task = spawn(self._async_auto_heal_g2h_ram(norm_h, target_row))
        self._g2h_auto_heal_tasks[norm_h] = task

        def _done(done_task: asyncio.Task[None]) -> None:
            if self._g2h_auto_heal_tasks.get(norm_h) is done_task:
                self._g2h_auto_heal_tasks.pop(norm_h, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_done)
    async def _async_auto_heal_g2h_ram(self, norm_h: str, row: Mapping[str, Any]) -> None:
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch):
            return
        self._g2h_auto_heal_cooldown[norm_h] = time.monotonic() + _G2H_BACKOFF_STEPS[0]
        lock = self._g2h_activate_locks.setdefault(norm_h, asyncio.Lock())
        async with lock:
            if self._is_stopped(stop_epoch):
                return
            if time.monotonic() < self._g2h_rtsp_ready_until.get(norm_h, 0.0):
                return
            chan = str(row.get("path") or "/14").lstrip("/") or "14"
            err_detail = ""
            res: dict[str, Any] = {}
            try:
                res = await async_enable_g2h_ram_rtsp(
                    norm_h,
                    user=str(row.get("telnet_user") or "root"),
                    channel=chan,
                )
            except Exception as err:
                err_detail = str(err) or type(err).__name__
            if res.get("ok") and not self._is_stopped(stop_epoch):
                now = time.monotonic()
                self._g2h_auto_heal_failures.pop(norm_h, None)
                self._g2h_auto_heal_cooldown[norm_h] = now + 60.0
                self._g2h_rtsp_ready_until[norm_h] = now + _G2H_RTSP_READY_TTL_S
                self._host_probe_ts[(norm_h, (23, 554))] = now
                self._record_host_ports(norm_h, {23, 554})
            elif not self._is_stopped(stop_epoch):
                fails = self._g2h_auto_heal_failures.get(norm_h, 0) + 1
                self._g2h_auto_heal_failures[norm_h] = fails
                backoff = _G2H_BACKOFF_STEPS[min(fails - 1, len(_G2H_BACKOFF_STEPS) - 1)]
                self._g2h_auto_heal_cooldown[norm_h] = time.monotonic() + backoff
                detail = err_detail or str(res.get("error") or "unknown error")
                _LOG.warning(
                    "G2H RAM RTSP auto-heal failed for %s (%s); next retry in %.0fs",
                    norm_h,
                    detail,
                    backoff,
                )
    async def _async_recheck_host_ports(self, norm_h: str, port: int) -> None:
        stop_epoch = self._stop_epoch
        try:
            if self._is_stopped(stop_epoch):
                return
            ports = tuple(sorted({23, 554, 8554, port}))
            open_p = await self._async_probe_host_ports_shared(norm_h, ports, timeout=0.35)
            if not self._is_stopped(stop_epoch):
                if 23 in open_p or port in open_p:
                    self._port_recheck_failures.pop(norm_h, None)
                    self._port_recheck_next_ts.pop(norm_h, None)
                else:
                    fails = self._port_recheck_failures.get(norm_h, 0) + 1
                    self._port_recheck_failures[norm_h] = fails
                    backoff = _G2H_BACKOFF_STEPS[min(fails - 1, len(_G2H_BACKOFF_STEPS) - 1)]
                    self._port_recheck_next_ts[norm_h] = time.monotonic() + backoff
        finally:
            self._port_recheck_inflight.discard(norm_h)
    def _area_name_map(self, areg: Any) -> dict[str, str]:
        return {
            str(aid): str(getattr(aobj, "name", "") or "").strip()
            for aid, aobj in (getattr(areg, "areas", None) or {}).items()
            if str(getattr(aobj, "name", "") or "").strip()
        }
    def _discovered_candidates(self) -> list[dict[str, Any]]:
        return discover_local_video_candidates(
            self.hass,
            self.runtime.options,
            self.runtime,
            extra_candidates=self._mdns_cache,
        )
    async def async_scan(self, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        """Run active mDNS + TCP :23/:554/:8554 scan and reconcile saved camera metadata."""
        stop_epoch = self._stop_epoch
        if self._is_stopped(stop_epoch):
            return []
        if self._scan_lock is None:
            self._scan_lock = asyncio.Lock()
        async with self._scan_lock:
            if self._is_stopped(stop_epoch):
                return []
            scanned = await async_scan_lan_video_candidates(self.hass, timeout=timeout)
            if self._is_stopped(stop_epoch):
                return []
            self._mdns_cache = scanned
            self._scan_done = True
            self._reconcile_saved_sources()
            self._sync_direct_registries()
            now_scan = time.monotonic()
            changed_hosts: set[str] = set()
            for cand in self._mdns_cache:
                ch = str(cand.get("host") or "")
                if not ch:
                    continue
                open_p: set[int] = set()
                if cand.get("telnet_open"):
                    open_p.add(23)
                ckind = str(cand.get("kind") or "rtsp")
                cport = int(cand.get("port") or _default_port(ckind))
                if cand.get("rtsp_open"):
                    open_p.add(cport)
                norm_h = _norm_host(ch)
                if norm_h and not is_battery_p2p_model(str(cand.get("model") or "")):
                    ptuple = tuple(sorted({23, cport})) if ckind in ("g2h_ram", "aqara_rtsp") else (cport,)
                    self._host_probe_ts[(norm_h, ptuple)] = now_scan
                if self._record_host_ports(
                    ch,
                    open_p,
                    replace_ports=tuple(sorted({23, 554, 8554, cport})),
                    push=False,
                    host_alive=True,
                ):
                    if norm_h:
                        changed_hosts.add(norm_h)
            if changed_hosts and not self._is_stopped(stop_epoch):
                self._push_panel_rows_for_hosts(changed_hosts)
            return list(self._mdns_cache)
    def _reconcile_saved_sources(self) -> None:
        """Migrate legacy IP-keyed G2H sources and align saved camera metadata."""
        if self._is_stopped():
            return
        orig_cfg = self.config()
        cfg = {**orig_cfg, "sources": dict(orig_cfg["sources"])}
        sources = cfg["sources"]
        discovered = self._discovered_candidates()
        by_id = {c["id"]: c for c in discovered}
        by_kind_mac = {
            (c.get("kind"), _norm_mac_colon(str(c.get("mac") or ""))): c
            for c in discovered
            if c.get("mac")
        }
        by_kind_host = {(c.get("kind"), _norm_host(str(c.get("host") or ""))): c for c in discovered if c.get("host")}
        hex4_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in discovered:
            ck = str(c.get("kind") or "")
            if ck in ("g2h_ram", "aqara_rtsp"):
                ch4 = extract_g2h_hex4(c, sid=str(c.get("id") or ""))
                if ch4:
                    hex4_buckets.setdefault((ck, ch4), []).append(c)
        by_kind_hex4 = {k: rows[0] for k, rows in hex4_buckets.items() if len(rows) == 1}
        changed = False
        new_sources: dict[str, dict[str, Any]] = {}
        for sid, row in sources.items():
            cur = dict(row)
            cur_kind = str(cur.get("kind") or "")
            cur_mac = _norm_mac_colon(str(cur.get("mac") or ""))
            cur_host = _norm_host(str(cur.get("host") or ""))
            cand = (
                by_id.get(sid)
                or (by_kind_mac.get((cur_kind, cur_mac)) if cur_mac else None)
                or (by_kind_host.get((cur_kind, cur_host)) if cur_host else None)
            )
            if cand is None and cur_kind in ("g2h_ram", "aqara_rtsp"):
                cur_hex4 = extract_g2h_hex4(cur, sid=sid)
                if cur_hex4:
                    h_cand = by_kind_hex4.get((cur_kind, cur_hex4))
                    if h_cand is not None:
                        hc_host = _norm_host(str(h_cand.get("host") or ""))
                        hc_mac = _norm_mac_colon(str(h_cand.get("mac") or ""))
                        if not (cur_host and hc_host and cur_host != hc_host) and not (
                            cur_mac and hc_mac and cur_mac != hc_mac
                        ):
                            cand = h_cand
            target_sid = sid
            if cand is not None:
                cand_id = str(cand.get("id") or "")
                cand_mac = _norm_mac_colon(str(cand.get("mac") or ""))
                # Upgrade legacy host-keyed g2h_* entries once mDNS provides stable MAC.
                if cand_id and cand_id != sid and cand_mac and cur.get("kind") == "g2h_ram":
                    target_sid = cand_id
                    cur["id"] = cand_id
                    cur["mac"] = cand_mac
                    changed = True
                elif cand_mac and not cur.get("mac"):
                    cur["mac"] = cand_mac
                    changed = True
                cand_room = str(cand.get("room") or "").strip()
                if cand_room and not cur.get("room"):
                    cur["room"] = cand_room
                    changed = True
                cand_host = _norm_host(str(cand.get("host") or ""))
                mac_verified = bool(cand_mac and cur_mac and cand_mac == cur_mac)
                if cand_host and cand_host != cur.get("host") and (cur.get("kind") == "g2h_ram" or mac_verified):
                    cur["host"] = cand_host
                    changed = True
                cand_name = str(cand.get("name") or "").strip()
                cur_name = str(cur.get("name") or "")
                cleaned_cur = clean_camera_name(
                    cur_name,
                    kind=cur_kind,
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                cand_is_raw = bool(cand_name and _RAW_G2H_NAME_RE.match(cand_name))
                cur_is_raw = bool(not cur_name or _RAW_G2H_NAME_RE.match(cur_name))
                next_name = ""
                if cand_name and not cand_is_raw and cur_is_raw:
                    next_name = cand_name
                elif cur_is_raw and cleaned_cur != cur_name:
                    next_name = cleaned_cur
                if next_name and next_name != cur_name:
                    cur["name"] = next_name
                    changed = True
            else:
                cleaned_cur = clean_camera_name(
                    str(cur.get("name") or ""),
                    kind=cur_kind,
                    mac=str(cur.get("mac") or ""),
                    model=str(cur.get("model") or ""),
                )
                if cleaned_cur and cleaned_cur != cur.get("name"):
                    cur["name"] = cleaned_cur
                    changed = True
            prev_saved = new_sources.get(target_sid)
            if prev_saved is not None:
                merged_dup = dict(prev_saved)
                for mk, mv in cur.items():
                    if mk == "name":
                        mv_str = str(mv or "")
                        pv_str = str(merged_dup.get("name") or "")
                        if mv_str and (
                            not pv_str
                            or not _RAW_G2H_NAME_RE.match(mv_str)
                            or _RAW_G2H_NAME_RE.match(pv_str)
                        ):
                            merged_dup["name"] = mv_str
                    elif mv not in (None, "") or not merged_dup.get(mk):
                        merged_dup[mk] = mv
                merged_dup["id"] = target_sid
                new_sources[target_sid] = merged_dup
                changed = True
            else:
                new_sources[target_sid] = cur

        if changed and self.hass is not None and self.entry is not None:
            norm_next = normalize_video_options({**cfg, "sources": new_sources})
            if norm_next != orig_cfg:
                self._save_config(norm_next)
