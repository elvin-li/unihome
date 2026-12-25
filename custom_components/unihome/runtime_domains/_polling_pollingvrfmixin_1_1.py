# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import polling as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _PollingVrfMixinSplitMixin1:
    __slots__ = ()

    def _invalidate_vrf_group_cache(self, did: str | None = None) -> None:
        cache = getattr(self, "_vrf_group_cache", None)
        if not isinstance(cache, dict):
            return
        if did is None:
            cache.clear()
        else:
            cache.pop(did, None)
    def _resolve_vrf_groups_cached(
        self,
        did: str,
        model: str,
        spec: Any,
        poll_interval: int,
        active_keys_fn: Any = None,
    ) -> tuple[tuple[tuple[int, int], ...], float, tuple[tuple[int, int], ...], float]:
        if spec is None or "_active_refresh_keys" in getattr(self, "__dict__", {}):
            return _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        mgr = getattr(self, "manager", None)
        descs = (getattr(mgr, "descs", None) or {}).get(did)
        if descs and any(self._is_diagnostic_text_desc(d) for d in descs if getattr(d, "props", None)):
            return _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        from unihome.core.customizes.store import get_user_customizes

        ckey = (
            id(spec),
            model,
            int(poll_interval),
            id(descs),
            int(getattr(self, "_ext_reg_gen", 0)),
            id(get_user_customizes()),
            id(_vrf_poll.resolve_groups),
        )
        cache = getattr(self, "_vrf_group_cache", None)
        if not isinstance(cache, dict):
            cache = self._vrf_group_cache = {}
        hit = cache.get(did)
        if hit is not None and hit[0] == ckey:
            return hit[1]
        res = _vrf_poll.resolve_groups(did, model, spec, poll_interval, active_keys_fn)
        if len(cache) >= 256 and did not in cache:
            cache.pop(next(iter(cache)), None)
        cache[did] = (ckey, res)
        return res
    @callback
    def _on_auth_error(self, exc: BaseException) -> None:
        """The cloud rejected the saved session: repair issue + HA reauth (QR). Local paths keep going."""
        self.supervisor.issues.raise_issue(ISSUE_LOGIN)
        if self.reauth_started:
            return
        self.reauth_started = True
        start = getattr(self.entry, "async_start_reauth", None)
        if callable(start):
            try:
                start(self.hass)
            except Exception:
                _base.rt._LOG.exception("could not start the reauth flow")
    def invalidate_ble_cache(self) -> None:
        """Clear cached BLE bindkeys and MiBeacon cipher state after settings/account updates."""
        checked = getattr(self, "_ble_checked_unknown_macs", None)
        if isinstance(checked, dict):
            checked.clear()
        ble = getattr(getattr(self, "stack", None), "ble", None)
        fn = getattr(ble, "forget_cache", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn()
    async def _async_apply_account(self, acct: Any = None) -> bool:
        apply_acc = getattr(getattr(self, "stack", None), "apply_account", None)
        if not callable(apply_acc):
            return False
        cloud_fn = getattr(acct, "cloud", None) if acct is not None else None
        session = cloud_fn() if callable(cloud_fn) else None
        try:
            n_params = len(inspect.signature(apply_acc).parameters)
        except (TypeError, ValueError):
            n_params = 2
        if n_params >= 2 or _util.accepts_kw(apply_acc, "session"):
            await sa.maybe_await(apply_acc(None, session))
        elif n_params >= 1:
            await sa.maybe_await(apply_acc(None))
        else:
            await sa.maybe_await(apply_acc())
        return True
    @callback
    def _on_auth_ok(self) -> None:
        self.reauth_started = False
        self.invalidate_ble_cache()
        self.supervisor.issues.clear(ISSUE_LOGIN)
        if getattr(self, "reload_scheduled", False):
            return
        self._spawn(self.async_cloud_resumed())
    async def async_cloud_resumed(self) -> int:
        """A fresh session is in place: add cloud paths that were missing, refresh the cloud ones."""
        try:
            if not await self._async_apply_account(self.account):
                await sa.maybe_await(self.stack.rescan())
        except Exception as e:
            _base.rt._LOG.warning("rescan after cloud login failed: %s", type(e).__name__)
        self.supervisor.look_soon()          # subscribe to the health of paths the rescan added
        n = 0
        for _name, t in self._router_transports():
            if sa.kind_str(t.kind) not in ("cloud_http", "cloud_mqtt"):
                continue
            lister = getattr(t, "list_devices", None)
            if sa.kind_str(t.kind) == "cloud_http" and callable(lister):
                try:
                    await lister()
                except Exception as e:
                    _base.rt._LOG.debug("cloud device list after login failed: %s", type(e).__name__)
            self.supervisor.on_path_back(t)
            n += 1
        await self.async_sync_scenes()
        consume_removed = getattr(self.account, "consume_removed_dids", None)
        if callable(consume_removed):
            pending_removed = consume_removed()
            if pending_removed:
                with contextlib.suppress(Exception):
                    await self.async_sync_cloud_removed_devices(pending_removed)
        with contextlib.suppress(Exception):
            await self.async_reconcile_cloud_deleted_devices()
        self.reconfigure_cloud_room_sync()
        return n
    def register_scenes(self, add: Callable[[list[Any]], None]) -> None:
        self._scene_adder = add
    async def async_sync_scenes(self) -> int:
        """Create or update HA scene entities from the account snapshot; remove vanished ones."""
        if self._scene_adder is None or self.account is None:
            return 0
        lock = getattr(self, "_scene_sync_lock", None)
        if lock is None:
            lock = self._scene_sync_lock = _base.rt.asyncio.Lock()
        async with lock:
            scenes_fn = getattr(self.account, "scenes", None)
            rows = list(scenes_fn()) if callable(scenes_fn) else []
            from ..scene import UniHomeScene

            wanted = {str(r["id"]): r for r in rows if r.get("id") and r.get("name")}
            removed = [sid for sid in list(self._scene_entities) if sid not in wanted]
            for sid in removed:
                ent = self._scene_entities.pop(sid)
                rm = getattr(ent, "async_remove", None)
                if callable(rm):
                    try:
                        await rm(force_remove=True)
                    except Exception:
                        _base.rt._LOG.debug("scene removal failed for %s", sid)
            to_add: list[Any] = []
            for sid, row in wanted.items():
                if sid in self._scene_entities:
                    ent = self._scene_entities[sid]
                    new_name = str(row["name"])
                    new_home = str(row.get("home_id") or "")
                    changed = (
                        getattr(ent, "_attr_name", None) != new_name
                        or getattr(ent, "home_id", None) != new_home
                    )
                    ent._attr_name = new_name
                    ent.home_id = new_home
                    if changed and getattr(ent, "hass", None) is not None:
                        write_state = getattr(ent, "async_write_ha_state", None)
                        if callable(write_state):
                            write_state()
                    continue
                ent = UniHomeScene(self, row)
                self._scene_entities[sid] = ent
                to_add.append(ent)
            if to_add:
                self._scene_adder(to_add)
            return len(self._scene_entities)
    def start_polling(self) -> None:
        """Refresh devices that have no push transport every ``poll_interval`` s (0 = off)."""
        interval = int(self.option("poll_interval") or 0)
        self._poll_interval = interval
        cur_task = getattr(self, "_poll_task", None)
        if interval > 0 and (cur_task is None or cur_task.done()) and not getattr(self, "_stopped", False):
            bg = getattr(self.hass, "async_create_background_task", None)
            if callable(bg):
                task = bg(self._poll_loop(interval), name="unihome_poll")
            else:
                loop = getattr(self.hass, "loop", None)
                if loop is not None:
                    task = loop.create_task(self._poll_loop(interval))
                else:
                    task = _base.rt.asyncio.create_task(self._poll_loop(interval))
            self._poll_task = task

            def _clear_poll_task(done_task: _base.rt.asyncio.Task[Any]) -> None:
                if getattr(self, "_poll_task", None) is done_task:
                    self._poll_task = None

            task.add_done_callback(_clear_poll_task)
    def _restart_polling(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None and not task.done():
            task.cancel()
        if not getattr(self, "_stopped", False):
            self.start_polling()
    async def _poll_loop(self, interval: int) -> None:
        def _advance(cur: float, t0: float, slept: float = 0.0) -> float:
            dt = max(0.0, _base.rt.time.monotonic() - t0)
            return cur + (max(slept, dt) if slept > 0.0 else dt)

        while not getattr(self, "_stopped", False):
            try:
                loop_now = _base.rt.time.monotonic()
                full_due = loop_now + interval * _base.rt.random.uniform(0.9, 1.1)
                has_occ = (
                    interval > _base.rt.FAST_OCCUPANCY_POLL_S and self._has_fast_occupancy_targets()
                )
                has_vrf = self._has_fast_vrf_targets()
                if not has_occ and not has_vrf:
                    await _base.rt.asyncio.sleep(max(0.0, full_due - loop_now))
                else:
                    occ_due: float | None = (
                        loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        if has_occ
                        else None
                    )
                    while loop_now < full_due and not getattr(self, "_stopped", False):
                        has_occ = (
                            interval > _base.rt.FAST_OCCUPANCY_POLL_S
                            and self._has_fast_occupancy_targets()
                        )
                        has_vrf = self._has_fast_vrf_targets()
                        if not has_occ and not has_vrf:
                            await _base.rt.asyncio.sleep(max(0.0, full_due - loop_now))
                            break
                        if not has_occ:
                            occ_due = None
                        elif occ_due is None:
                            occ_due = loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        vrf_due = (
                            loop_now + max(0.0, float(self._next_fast_vrf_delay()))
                            if has_vrf
                            else None
                        )
                        next_due = min(d for d in (full_due, occ_due, vrf_due) if d is not None)
                        step = max(0.0, next_due - loop_now)
                        t0 = _base.rt.time.monotonic()
                        await _base.rt.asyncio.sleep(step)
                        loop_now = _advance(loop_now, t0, step)
                        if getattr(self, "_stopped", False):
                            break
                        if (full_due - loop_now) <= 1.0:
                            rem = full_due - loop_now
                            if rem > 0.0:
                                await _base.rt.asyncio.sleep(rem)
                            break
                        occ_ready = (
                            has_occ
                            and occ_due is not None
                            and loop_now >= occ_due - 1e-6
                        )
                        vrf_ready = (
                            has_vrf
                            and vrf_due is not None
                            and loop_now >= vrf_due - 1e-6
                        )
                        if occ_ready:
                            t_occ = _base.rt.time.monotonic()
                            await self.async_poll_fast_occupancy_once()
                            loop_now = _advance(loop_now, t_occ)
                            occ_due = loop_now + _base.rt.FAST_OCCUPANCY_POLL_S * _base.rt.random.uniform(0.9, 1.1)
                        if (
                            vrf_ready
                            and not getattr(self, "_stopped", False)
                            and (full_due - loop_now) > 1.0
                        ):
                            t_vrf = _base.rt.time.monotonic()
                            await self.async_poll_fast_vrf_once()
                            loop_now = _advance(loop_now, t_vrf)
                if getattr(self, "_stopped", False):
                    break
                await self.async_poll_once()
            except _base.rt.asyncio.CancelledError:
                raise
            except Exception:
                _base.rt._LOG.exception("poll loop iteration failed")
                if not getattr(self, "_stopped", False):
                    await _base.rt.asyncio.sleep(min(float(interval), 5.0))
    def _poll_transport_context(
        self,
    ) -> tuple[
        list[Any],
        dict[str, list[Any]],
        list[Any],
        list[Any],
        Any,
        Callable[[Any, str], bool],
        Callable[[str, set[str]], bool],
        Callable[[str], bool],
        Callable[[str], bool],
        Callable[[str], bool],
        bool,
    ]:
        wide_push: list[Any] = []
        per_device: dict[str, list[Any]] = {}
        push_only_per_device: list[Any] = []
        local_transports: list[Any] = []
        stack = getattr(self, "stack", None)
        transports = getattr(stack, "transports", ()) if stack is not None else ()
        for t in transports or ():
            kind = sa.kind_str(t.kind)
            if kind in _base.rt.LOCAL_KINDS:
                local_transports.append(t)
            if not getattr(t, "supports_push", False):
                continue
            h = getattr(t, "health", None)
            if h is not None and getattr(h, "connected", True) is False:
                continue
            if callable(getattr(t, "has_push", None)):
                per_device.setdefault(kind, []).append(t)
                if kind == "cloud_mqtt":
                    push_only_per_device.append(t)
            else:
                wide_push.append(t)

        router = getattr(stack, "router", None) if stack is not None else None
        is_push_active = getattr(router, "is_push_active_for", None)

        def _push_active(t: Any, did: str) -> bool:
            is_sb = getattr(t, "is_standby_for", None)
            if callable(is_sb):
                with contextlib.suppress(Exception):
                    if is_sb(did):
                        return False
            if callable(is_push_active):
                with contextlib.suppress(Exception):
                    return bool(is_push_active(t, did))
            return True

        def _wide_push_covers(did: str, srcs: set[str]) -> bool:
            for t in wide_push:
                if not _push_active(t, did):
                    continue
                can_reach = getattr(t, "can_reach", None)
                if callable(can_reach):
                    with contextlib.suppress(Exception):
                        if can_reach(did):
                            return True
                elif sa.kind_str(t.kind) in srcs:
                    return True
            return False

        def _has_active_local_read_reach(did: str) -> bool:
            for t in local_transports:
                is_sb = getattr(t, "is_standby_for", None)
                if callable(is_sb):
                    with contextlib.suppress(Exception):
                        if is_sb(did):
                            continue
                push_only = getattr(t, "is_push_only_read", None)
                if callable(push_only):
                    with contextlib.suppress(Exception):
                        if push_only(did):
                            continue
                with contextlib.suppress(Exception):
                    if t.can_reach(did):
                        return True
            return False

        def _is_push_only_local(did: str) -> bool:
            return not _has_active_local_read_reach(did) and any(
                callable(getattr(t, "is_push_only_read", None))
                and t.is_push_only_read(did)
                and _push_active(t, did)
                and (not callable(getattr(t, "can_reach", None)) or t.can_reach(did))
                for t in (*local_transports, *(t for ts in per_device.values() for t in ts))
            )

        def _has_active_mesh_reader(did: str) -> bool:
            for t in local_transports:
                if not getattr(t, "supports_active_mesh_read", False):
                    continue
                if not _push_active(t, did):
                    continue
                with contextlib.suppress(Exception):
                    if t.can_reach(did):
                        return True
            return False

        poll_only_if_no_local = False
        opt_fn = getattr(self, "option", None)
        if callable(opt_fn):
            try:
                poll_only_if_no_local = bool(opt_fn("poll_only_if_no_local", False))
            except AttributeError:
                poll_only_if_no_local = False

        return (
            wide_push,
            per_device,
            push_only_per_device,
            local_transports,
            router,
            _push_active,
            _wide_push_covers,
            _has_active_local_read_reach,
            _is_push_only_local,
            _has_active_mesh_reader,
            poll_only_if_no_local,
        )
    def _fast_occupancy_plan(self) -> list[tuple[str, list[Any]]]:
        """Return ``[(did, [occupancy PropKey, ...])]`` for unpushed mains-powered occupancy sensors."""
        hub = getattr(self, "hub", None)
        stack = getattr(self, "stack", None)
        if hub is None or stack is None:
            return []
        devices_map = getattr(hub, "devices", None)
        if not isinstance(devices_map, Mapping) or not devices_map:
            return []
        get_sources = getattr(hub, "sources_view", None)
        if not callable(get_sources):
            get_sources = getattr(hub, "sources", None)
        if not callable(get_sources):
            return []
        spec_for = getattr(hub, "spec_for", None)
        excluded = getattr(self, "excluded", ()) or ()
        (
            _wide_push,
            per_device,
            push_only_per_device,
            _local_transports,
            router,
            _push_active,
            _wide_push_covers,
            _has_active_local_read_reach,
            _is_push_only_local,
            _has_active_mesh_reader,
            poll_only_if_no_local,
        ) = self._poll_transport_context()
        pins_map = getattr(router, "_pins", None) if router is not None else None
        backoff_map = getattr(self, "_fast_occ_backoff", None)
        now = _base.rt.time.monotonic()

        from unihome.core.types import PropKey

        def _cloud_push_active(t: Any, tdid: str, tpin: Any) -> bool:
            if tpin is not None and sa.kind_str(tpin).split("#", 1)[0] == "cloud_http":
                is_sb = getattr(t, "is_standby_for", None)
                if callable(is_sb):
                    with contextlib.suppress(Exception):
                        if is_sb(tdid):
                            return False
                if router is not None:
                    stats_name = getattr(router, "stats_name", None)
                    breakers = getattr(router, "_transport_breakers", None)
                    if callable(stats_name) and isinstance(breakers, Mapping):
                        tbr = breakers.get(stats_name(t))
                        if tbr is not None and str(getattr(getattr(tbr, "state", None), "name", "") or "") == "OPEN":
                            return False
                return True
            return _push_active(t, tdid)

        def _key_pushed(tdid: str, k: Any, tsrcs: set[str], tpin: Any) -> bool:
            siid, piid = k.siid, k.piid
            for src_kind in tsrcs & per_device.keys():
                for t in per_device[src_kind]:
                    if not _push_active(t, tdid):
                        continue
                    has_pk = getattr(t, "has_pushed_key", None)
                    if callable(has_pk):
                        if has_pk(tdid, siid, piid):
                            return True
                    else:
                        has_vp = getattr(t, "has_verified_push", None)
                        if callable(has_vp):
                            if has_vp(tdid):
                                return True
                        elif t.has_push(tdid):
                            return True
            if ("cloud_http" in tsrcs or "cloud_mqtt" in tsrcs) and (
                tpin is None or sa.kind_str(tpin).split("#", 1)[0] in ("cloud_http", "cloud_mqtt")
            ):
                for t in push_only_per_device:
                    if not _cloud_push_active(t, tdid, tpin):
                        continue
                    has_pk = getattr(t, "has_pushed_key", None)
                    if callable(has_pk):
                        if has_pk(tdid, siid, piid):
                            return True
                    else:
                        has_vp = getattr(t, "has_verified_push", None)
                        if callable(has_vp) and has_vp(tdid):
                            return True
            return False

        plan: list[tuple[str, list[Any]]] = []
        for did, info in list(devices_map.items()):
            raw_srcs = get_sources(did)
            if not raw_srcs or did in excluded or info is None:
                continue
            proto = str(getattr(info, "protocol", "") or "").strip().lower()
            model_low = str(getattr(info, "model", "") or "").strip().lower()
            if did.startswith("blt.") and not (
                proto in ("mesh", "ble_mesh") and model_low in _base.rt._MAINS_OCCUPANCY_MODELS
            ):
                continue
            if _base.rt._is_sleepy_or_passive_device(hub, did, info):
                continue
            if proto in ("ble", "bt"):
                continue
            spec = spec_for(did) if callable(spec_for) else None
            svc_names: set[str] = set()
            if spec is not None:
                services = getattr(spec, "services", None)
                if isinstance(services, Mapping):
                    svc_names = {
                        str(getattr(s, "name", "") or "").lower()
                        for s in services.values()
                    }
                if "battery" in svc_names:
                    continue
                if any(
                    str(getattr(getattr(p, "urn", None), "name", "") or "").lower() == "battery-level"
                    for p in spec.iter_props()
                ):
                    continue
            is_mains_occ = model_low in _base.rt._MAINS_OCCUPANCY_MODELS or (
                spec is not None
                and "occupancy-sensor" in svc_names
                and proto in ("mesh", "ble_mesh", "wifi", "zigbee")
            )
            if not is_mains_occ:
                continue
            if isinstance(backoff_map, Mapping):
                bo = backoff_map.get(did)
                if bo is not None and now < bo[1]:
                    continue
            srcs = {sa.kind_str(s) for s in raw_srcs}
            if _wide_push_covers(did, srcs):
                continue
            if poll_only_if_no_local and _has_active_local_read_reach(did) and not _is_push_only_local(did):
                continue

            occ_keys: list[Any] = []
            if spec is not None:
                pairs = sorted(
                    {
                        (int(p.siid), int(p.piid))
                        for p in spec.iter_props()
                        if p.readable
                        and (
                            str(getattr(getattr(p, "urn", None), "name", "") or "").lower() in _base.rt._OCCUPANCY_PROP_NAMES
                            or str(getattr(p, "name", "") or "").lower() in _base.rt._OCCUPANCY_PROP_NAMES
                        )
                    }
                )
                occ_keys = [PropKey(did, s, p) for s, p in pairs]
            if not occ_keys and model_low in _base.rt._MAINS_OCCUPANCY_MODELS:
                fs, fp = _base.rt._MAINS_OCCUPANCY_FALLBACK_KEY.get(model_low, (2, 1))
                occ_keys = [PropKey(did, fs, fp)]
            if not occ_keys:
                continue

            pin = pins_map.get(did) if isinstance(pins_map, Mapping) else None
            missing_keys = [k for k in occ_keys if not _key_pushed(did, k, srcs, pin)]
            if missing_keys:
                plan.append((did, missing_keys))
        return plan
    def _has_fast_occupancy_targets(self) -> bool:
        return bool(self._fast_occupancy_plan())
