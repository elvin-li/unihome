# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import catalog_filters as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _CatalogFiltersBusMixinSplitMixin2:
    __slots__ = ()

    async def async_drop_device(self, did: str, *, keep_hub_device: bool = True) -> int:
        """Remove the HA device and entities of an excluded (or cloud-deleted) device."""
        from homeassistant.helpers import device_registry as dr

        self._drop_vrf_device(did)
        n = 0
        for ent in self.manager.forget(did):
            n += 1
            remove = getattr(ent, "async_remove", None)
            try:
                if callable(remove):
                    await remove(force_remove=True)
            except Exception:
                _base.rt._LOG.debug("entity removal failed for one excluded device")
        self._refreshed.discard(did)
        self._refreshing.discard(did)
        self._refresh_failed_at.pop(did, None)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at:
            for hk in [hk for hk in heavy_read_at if hk[0] == did]:
                del heavy_read_at[hk]
        poll_backoff = getattr(self, "_poll_backoff", None)
        if poll_backoff is not None:
            poll_backoff.pop(did, None)
        fast_bo = getattr(self, "_fast_occ_backoff", None)
        if fast_bo is not None:
            fast_bo.pop(did, None)
        healer = getattr(self, "_mesh_self_healer", None)
        forget_fn = getattr(healer, "forget_device", None) if healer is not None else None
        if callable(forget_fn):
            info = self.hub.device(did)
            forget_fn(did=did, mac=str(getattr(info, "mac", "") or ""))
        dirty = getattr(self, "_dirty", None)
        if dirty is not None:
            dirty.discard(did)
        state_only = getattr(self, "_dirty_state_only", None)
        if state_only is not None:
            state_only.discard(did)
        last_seen = getattr(self, "last_seen", None)
        if last_seen is not None:
            last_seen.pop(did, None)
        pins = getattr(self, "pins", None)
        if isinstance(pins, dict):
            pins.pop(did, None)
        pending_pins = getattr(self, "pending_pins", None)
        if pending_pins is not None:
            pending_pins.pop(did, None)
        room_handles = getattr(self, "_room_assign_handles", None)
        if isinstance(room_handles, dict):
            rh = room_handles.pop(did, None)
            if rh is not None:
                rh.cancel()
        listeners = getattr(self, "_listeners", None)
        if listeners is not None and not listeners.get(did):
            listeners.pop(did, None)
        ent_listeners = getattr(self, "_ent_listeners", None)
        if ent_listeners is not None:
            ent_listeners.pop(did, None)
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        if ent_prop_idx is not None:
            ent_prop_idx.pop(did, None)
        pprops = getattr(self, "_pending_props", None)
        if pprops:
            pprops.pop(did, None)
        cloud_stat_specs = getattr(self, "_cloud_stat_specs", None)
        if cloud_stat_specs is not None:
            cloud_stat_specs.pop(did, None)
        cloud_stats = getattr(self, "_cloud_stats", None)
        if cloud_stats is not None:
            cloud_stats.pop(did, None)
        meter_at = getattr(self, "_meter_poll_at", None)
        if meter_at is not None:
            meter_at.pop(did, None)
        unpushed_at = getattr(self, "_unpushed_poll_at", None)
        if unpushed_at is not None:
            unpushed_at.pop(did, None)
        catchup_at = getattr(self, "_catchup_poll_at", None)
        if catchup_at is not None:
            catchup_at.pop(did, None)
        er_handles = getattr(self, "_enable_refresh_handles", None)
        if er_handles is not None:
            handle = er_handles.pop(did, None)
            if handle is not None:
                handle.cancel()
        reads = getattr(getattr(self, "supervisor", None), "reads", None)
        forget_reads = getattr(reads, "forget", None)
        if callable(forget_reads):
            forget_reads(did)
        forget = getattr(getattr(self.stack, "router", None), "forget_device", None)
        if callable(forget):
            forget(did)
        forget_hub = getattr(getattr(self, "hub", None), "forget_device", None)
        if callable(forget_hub):
            forget_hub(did, keep_device=keep_hub_device)
        dev_reg_sig = getattr(self, "_dev_reg_sig", None)
        if dev_reg_sig is not None:
            dev_reg_sig.pop(did, None)
        dev_reg = dr.async_get(self.hass)
        dev = self._lookup_ha_device(dev_reg, did)
        if dev is not None:
            rm = getattr(dev_reg, "async_remove_device", None)
            if callable(rm):
                rm(dev.id)
            self._invalidate_reg_cache()
            n = max(n, 1)
        return n
    async def async_add_device(self, did: str, *, force_retry: bool = False) -> int:
        """Device registry entry (room -> area), its entities, one initial read."""
        info = self.hub.device(did)
        if info is None:
            return 0
        deleted_set = getattr(self, "_cloud_deleted_dids", None)
        if deleted_set and did in deleted_set:
            cloud_dids = self._authoritative_cloud_dids()
            if cloud_dids is not None and did in cloud_dids:
                deleted_set.discard(did)
            else:
                await self.async_drop_device(did, keep_hub_device=False)
                return 0
        if self._judge(did):
            if did in self.manager.descs:     # drop entities when filters exclude an active device
                await self.async_drop_device(did)
            return 0
        self.async_register_device(info)
        n = await self.manager.async_add_device(did)
        if (
            did not in self._refreshed
            and did not in self._refreshing
            and self.hub.spec_for(did) is not None
            and (force_retry or _base.rt.time.monotonic() - self._refresh_failed_at.get(did, -999.0) >= 10.0)
        ):
            self._refreshing.add(did)
            self._spawn(self._initial_refresh(did))
        if (
            not force_retry
            and not getattr(self, "_bulk_adding", False)
            and getattr(self, "entry", None) is not None
            and self.option("auto_enable_switch_flex_mode", False)
            and did not in (self._flex_applied or ())
            and did not in (getattr(self, "_flex_inflight", None) or ())
        ):
            self.schedule_switch_flex_mode([did])
        if (
            not force_retry
            and getattr(self, "entry", None) is not None
            and self.option("auto_assign_ble_mesh_room", True)
            and not _base.rt.room_of(info)
        ):
            if _proximity_room.is_ble_or_mesh_device(info):
                self.schedule_ble_mesh_room_assign([did], delay_s=6.0)
        return n
    @staticmethod
    def _is_diagnostic_text_desc(desc: Any) -> bool:
        if sa.kind_str(getattr(desc, "platform", "")) != "text":
            return False
        opts = getattr(desc, "options", None) or {}
        if opts.get("entity_category") == "diagnostic" or opts.get("diagnostic"):
            return True
        cat = getattr(desc, "entity_category", None)
        return cat is not None and str(getattr(cat, "value", cat)).lower() == "diagnostic"
    def _active_refresh_keys(self, did: str, keys: list[Any], *, stamp_heavy: bool = True) -> list[Any]:
        """Filter initial/periodic refresh keys to active (non-disabled) entity props,
        throttling heavy router/diagnostic text properties once cached."""
        if not keys:
            return keys
        mgr = getattr(self, "manager", None)
        descs = (getattr(mgr, "descs", None) or {}).get(did)
        diag_text_props: set[tuple[int, int]] = set()
        if descs:
            reg = self._ent_reg_lookup()
            resolve_state = getattr(mgr, "resolved_entity_state", None)
            wanted: set[tuple[int, int]] = set()
            for d in descs:
                props = getattr(d, "props", None)
                if not props:
                    continue
                is_diag_text = self._is_diagnostic_text_desc(d)
                d_refs = [(int(ref.siid), int(ref.piid)) for ref in props.values()]
                if is_diag_text:
                    diag_text_props.update(d_refs)
                opts = getattr(d, "options", None) or {}
                platform = "sensor" if opts.get("binary_text") else sa.kind_str(d.platform)
                if callable(resolve_state):
                    _eid, is_disabled = resolve_state(did, d, platform, reg)
                else:
                    is_disabled = bool(getattr(d, "disabled", False))
                    if reg is not None:
                        try:
                            eid = reg.async_get_entity_id(platform, DOMAIN, f"{did}_{d.key}")
                            re_entry = reg.async_get(eid) if eid else None
                            if re_entry is not None:
                                is_disabled = getattr(re_entry, "disabled_by", None) is not None
                        except Exception:
                            pass
                if is_disabled:
                    continue
                wanted.update(d_refs)
            filtered = [k for k in keys if (k.siid, k.piid) in wanted] or list(keys)
        else:
            filtered = list(keys)

        hub = getattr(self, "hub", None)
        device_fn = getattr(hub, "device", None)
        info = device_fn(did) if callable(device_fn) else None
        model = str(getattr(info, "model", "") or "").lower()
        heavy_props: set[tuple[int, int]] = set(diag_text_props)
        if ".router." in model:
            heavy_props.update(_base.rt._ROUTER_HEAVY_PROPS)
        if not heavy_props:
            return filtered

        cached_fn = getattr(hub, "cached", None)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at is None:
            heavy_read_at = self._heavy_read_at = {}
        now = _base.rt.time.monotonic()
        out: list[Any] = []
        for k in filtered:
            pair = (int(k.siid), int(k.piid))
            if pair in heavy_props:
                pv = cached_fn(k) if callable(cached_fn) else None
                hkey = (did, pair[0], pair[1])
                last_at = heavy_read_at.get(hkey)
                if (
                    pv is not None
                    and getattr(pv, "code", -1) == 0
                    and last_at is not None
                    and (now - last_at) < _base.rt.HEAVY_PROP_TTL_S
                ):
                    continue
                if stamp_heavy:
                    heavy_read_at[hkey] = now
            out.append(k)
        return out
    def _has_pending_local_boot(self, did: str) -> bool:
        started_at = getattr(self, "_started_at", 0.0)
        if started_at <= 0.0 or (_base.rt.time.monotonic() - started_at) >= self._LOCAL_BOOT_WAIT_WINDOW_S:
            return False
        router = getattr(getattr(self, "stack", None), "router", None)
        transports = getattr(router, "transports", None)
        if not transports:
            return False
        local_kinds = ("miio_lan", "central_mips", "gateway_root", "xiaomihub")
        for t in transports:
            if sa.kind_str(getattr(t, "kind", "")) not in local_kinds:
                continue
            can_reach = getattr(t, "can_reach", None)
            if callable(can_reach):
                with contextlib.suppress(Exception):
                    if can_reach(did):
                        return False
        is_non_xiaomi = did.startswith(self._NON_XIAOMI_LOCAL_PREFIXES)
        for t in transports:
            kind = sa.kind_str(getattr(t, "kind", ""))
            if getattr(t, "_stopping", False) or getattr(t, "_stopped", False):
                continue
            if kind == "miio_lan":
                devs = getattr(t, "_devs", None)
                dev = devs.get(did) if isinstance(devs, Mapping) else None
                if dev is None:
                    children = getattr(t, "_children", None)
                    child = children.get(did) if isinstance(children, Mapping) else None
                    parent_did = getattr(child, "parent_did", None) if child is not None else None
                    if parent_did and isinstance(devs, Mapping):
                        dev = devs.get(parent_did)
                if dev is not None and getattr(dev, "online", None) is None and getattr(dev, "last_seen", 0.0) == 0.0:
                    return True
                if dev is None and not is_non_xiaomi and did not in (getattr(t, "_excluded", None) or ()):
                    info_fn = getattr(getattr(self, "hub", None), "device", None)
                    info = info_fn(did) if callable(info_fn) else None
                    if info is not None and getattr(info, "ip", None) and getattr(info, "token", None):
                        return True
            elif kind in ("central_mips", "gateway_root", "xiaomihub") and not is_non_xiaomi:
                if getattr(t, "connected", True) is False:
                    return True
        return False
    async def _await_local_boot_ready(self, did: str, timeout: float = 2.5) -> None:
        if timeout <= 0.0 or not self._has_pending_local_boot(did):
            return
        deadline = _base.rt.time.monotonic() + timeout
        while not getattr(self, "_stopped", False):
            remaining = deadline - _base.rt.time.monotonic()
            if remaining <= 0.0:
                break
            ev = getattr(self, "_local_ready_ev", None)
            if ev is None or ev.is_set():
                ev = _base.rt.asyncio.Event()
                self._local_ready_ev = ev
            if not self._has_pending_local_boot(did) or getattr(self, "_stopped", False):
                break
            with contextlib.suppress(TimeoutError):
                await _base.rt.asyncio.wait_for(ev.wait(), timeout=min(0.25, remaining))
    async def _initial_refresh(self, did: str) -> None:
        is_sleepy = _base.rt._is_sleepy_or_passive_device(self.hub, did)
        if is_sleepy:
            dev_fn = getattr(self.hub, "device", None)
            info = dev_fn(did) if callable(dev_fn) else None
            sources_view = getattr(self.hub, "sources_view", None)
            get_sources = sources_view if callable(sources_view) else getattr(self.hub, "sources", None)
            raw_srcs = get_sources(did) if callable(get_sources) else ()
            srcs: Iterable[Any] = raw_srcs if isinstance(raw_srcs, Iterable) else ()
            spec_fn = getattr(self.hub, "spec_for", None)
            sleepy_spec = (
                spec_fn(did)
                if did.startswith("blt.") and callable(spec_fn)
                else None
            )
            eff_sleepy_srcs = (
                self._sleepy_blt_effective_srcs(did, srcs)
                if did.startswith("blt.")
                else srcs
            )
            pollable = _base.rt._sleepy_wifi_cloud_pollable(info, eff_sleepy_srcs, sleepy_spec)
            has_push = self._has_active_verified_push(did, srcs)
            if not pollable or has_push:
                self._refreshing.discard(did)
                self._refreshed.add(did)
                self._notify(did, "prop", None)
                return
            if not self._sleepy_cloud_http_available(did):
                self._refreshing.discard(did)
                self._notify(did, "prop", None)
                return
        ok = False
        try:
            await self._async_ensure_seeds()
            await self._await_local_boot_ready(did)
            async with self._init_sem:
                res = await self.hub.refresh(did)
            if any(getattr(pv, "code", -1) == 0 for pv in res or ()):
                ok = True
                self._refreshed.add(did)
                self._refresh_failed_at.pop(did, None)
                self.supervisor.reads.mark_read(did)    # a path coming up right after skips it
                if is_sleepy:
                    sleepy_at = getattr(self, "_sleepy_cloud_poll_at", None)
                    if sleepy_at is None:
                        sleepy_at = self._sleepy_cloud_poll_at = {}
                    sleepy_at[did] = _base.rt.time.monotonic()
        except Exception as e:
            _base.rt._LOG.debug("initial read of %s failed: %s", did, type(e).__name__)
        finally:
            self._refreshing.discard(did)
            if not ok:
                self._refreshed.discard(did)
                self._refresh_failed_at[did] = _base.rt.time.monotonic()
        self._notify(did, "prop", None)
    # ------------------------------------------------------------ bus input

    @callback
    def _on_prop(self, pv: Any) -> None:
        if self._stopped:
            return
        key = getattr(pv, "key", None)
        if key is None or getattr(pv, "code", 0) != 0 or key.did in self.excluded:
            return
        did = key.did
        if _base.rt._LOG.isEnabledFor(logging.DEBUG):
            _base.rt._LOG.debug(
                "rt prop %s %d:%d=%r src=%s",
                did,
                key.siid,
                key.piid,
                getattr(pv, "value", None),
                getattr(getattr(pv, "source", None), "value", getattr(pv, "source", None)),
            )
        if self._poll_backoff:
            self._poll_backoff.pop(did, None)
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is not None and getattr(healer, "_pending_reset_macs", None):
            healer.note_live_device_activity(did=did, source=sa.kind_str(getattr(pv, "source", "")))
        if did.startswith("proxy."):
            hub_ref = getattr(self, "hub", None)
            dev_fn = getattr(hub_ref, "device", None) if hub_ref is not None else None
            info = dev_fn(did) if callable(dev_fn) else None
            if _vrf_poll.is_pilot_vrf(did, info):
                tracker = self._vrf_tracker()
                core_pairs: tuple[tuple[int, int], ...] = ()
                spec_fn = getattr(hub_ref, "spec_for", None) if hub_ref is not None else None
                spec = spec_fn(did) if callable(spec_fn) else None
                if spec is not None:
                    core_pairs, _, _, _ = self._resolve_vrf_groups_cached(
                        did,
                        str(getattr(info, "model", "") or ""),
                        spec,
                        int(getattr(self, "_poll_interval", 60) or 60),
                        getattr(self, "_active_refresh_keys", None),
                    )
                if tracker.record_push(
                    did,
                    (key.siid, key.piid),
                    getattr(pv, "value", None),
                    _base.rt.time.monotonic(),
                    core_pairs=core_pairs,
                ):
                    self._cancel_vrf_confirm_timers(did)
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = _base.rt.time.time()
        if len(self.last_seen) > 4096:
            devs = self.hub.devices
            for stale in [k for k in self.last_seen if k not in devs]:
                self.last_seen.pop(stale, None)
        # call_soon: the core Hub may be subscribed after us; let it store first
        pprops = self._pending_props
        if pprops is None:
            pprops = self._pending_props = {}
        pair = (key.siid, key.piid)
        cur = pprops.get(did)
        if cur is None:
            pprops[did] = pair
        elif type(cur) is list:
            if pair not in cur:
                cur.append(pair)
        elif cur != pair:
            pprops[did] = [cur, pair]
        if not self._prop_notify_scheduled:
            self._prop_notify_scheduled = True
            self.hass.loop.call_soon(self._drain_prop_notifies)
    @callback
    def _drain_prop_notifies(self) -> None:
        self._prop_notify_scheduled = False
        pprops = getattr(self, "_pending_props", None)
        if not pprops:
            return
        if self._stopped:
            pprops.clear()
            return
        if len(pprops) == 1:
            did, val = pprops.popitem()
            if type(val) is list:
                self._notify_props_batch(did, val)
            else:
                self._notify(did, "prop", val)
            return
        items = list(pprops.items())
        pprops.clear()
        for did, val in items:
            if type(val) is list:
                self._notify_props_batch(did, val)
            else:
                self._notify(did, "prop", val)
    @callback
    def _on_event(self, ev: Any) -> None:
        if getattr(self, "_stopped", False):
            return
        did = getattr(ev, "did", None)
        if did is None or did in self.excluded or not self.supervisor.events.admit(ev):
            return
        self.supervisor.reads.note_push(did)
        self.last_seen[did] = _base.rt.time.time()
        if len(self.last_seen) > 4096:
            devs = self.hub.devices
            for stale in [k for k in self.last_seen if k not in devs]:
                self.last_seen.pop(stale, None)
        self._notify(did, "event", ev)
        if (vid := self.attached_video) is not None:
            vid.note_device_event(did)
    @callback
    def _on_avail(self, payload: Any) -> None:
        if getattr(self, "_stopped", False):
            return
        try:
            did = payload[0]
        except (TypeError, IndexError):
            return
        if did in self.excluded:
            return
        online = len(payload) > 1 and payload[1] is True
        if online:
            local_ev = getattr(self, "_local_ready_ev", None)
            if local_ev is not None:
                local_ev.set()
            poll_backoff = getattr(self, "_poll_backoff", None)
            if poll_backoff is not None:
                poll_backoff.pop(did, None)
            healer = getattr(self, "_mesh_self_healer", None)
            if healer is not None and getattr(healer, "_pending_reset_macs", None):
                avail_src = payload[2] if len(payload) > 2 else getattr(payload, "source", "")
                healer.note_live_device_activity(did=did, source=sa.kind_str(avail_src))
            if did in self.pending_pins:
                self.hass.loop.call_soon(self._retry_pin, did)
            if (
                did not in self._refreshed
                and did not in self._refreshing
                and self.hub.spec_for(did) is not None
            ):
                self._refreshing.add(did)
                self._spawn(self._initial_refresh(did))
            else:
                src = payload[2] if len(payload) > 2 else getattr(payload, "source", None)
                if (
                    sa.kind_str(src) in ("miio_lan", "central_mips", "gateway_root", "xiaomihub")
                    and self.supervisor.reads.has_only_cloud_state(did)
                ):
                    self.supervisor.reads.last_read.pop(did, None)
                    self.supervisor.reads.boot_read.pop(did, None)
                    self.supervisor.reads.request([did], delay=0.1)
        self.supervisor.wake()
        self.hass.loop.call_soon(self._notify, did, "avail", None)
    @callback
    def _on_devices_refresh(self, payload: Any) -> None:
        if getattr(self, "_stopped", False) or not isinstance(payload, tuple) or len(payload) < 2:
            return
        _source, infos = payload[0], payload[1]
        self.supervisor.wake()
        now = _base.rt.time.monotonic()
        for info in infos or ():
            did = getattr(info, "did", None)
            if (
                did
                and did not in self._refreshed
                and did not in self._refreshing
                and did not in self.excluded
                and self.hub.spec_for(did) is not None
                and now - self._refresh_failed_at.get(did, -999.0) >= 10.0
            ):
                self._refreshing.add(did)
                self._spawn(self._initial_refresh(did))
    @callback
    def _on_spec(self, did: str, _spec: Any = None) -> None:
        if getattr(self, "_stopped", False) or not did:
            return
        if getattr(self, "_initial_sync_done", True):
            self._spawn(self.async_add_device(did))
    @callback
    def _on_device(self, info: Any, is_new: bool) -> None:
        if getattr(self, "_stopped", False):
            return
        # Excluded devices are neither added nor pushed entity updates.
        self.supervisor.wake()
        if info.did in self.pending_pins:
            self.hass.loop.call_soon(self._retry_pin, info.did)
        if getattr(self, "_initial_sync_done", True):
            self._spawn(self.async_add_device(info.did))
        if (
            self.account is not None
            and not self._product_names_warming
            and getattr(info, "model", None)
        ):
            m_str = str(info.model).strip()
            known_models = getattr(self, "_known_catalog_models", None)
            if (
                m_str
                and m_str not in self._product_names
                and not (known_models and m_str in known_models)
            ):
                from unihome.core.customizes.product_names import (
                    _use_rodata_product_names,
                    is_queryable_miot_model,
                    load_product_names,
                    product_name as _pname,
                )

                if is_queryable_miot_model(m_str):
                    if _use_rodata_product_names():
                        hit = _pname(m_str, lang="zh", allow_io=True)
                    else:
                        allow_io = self._allow_product_names_io()
                        zh_map = load_product_names(allow_io=allow_io)[0]
                        hit = zh_map.get(m_str, "")
                    if hit:
                        if known_models is None:
                            known_models = self._known_catalog_models = set()
                        known_models.add(m_str)
                    else:
                        self._spawn(self._async_warm_product_names())
        self._notify(info.did, "device", None)
    def register_trigger_did(self, did: str) -> Callable[[], None]:
        """Track a device id with an active HA device trigger so push dispatch skips idle devices."""
        d = self._trigger_dids
        d[did] = d.get(did, 0) + 1
        removed = False

        def _unreg() -> None:
            nonlocal removed
            if removed:
                return
            removed = True
            cur = d.get(did, 0)
            if cur <= 1:
                d.pop(did, None)
            else:
                d[did] = cur - 1

        return _unreg
    def subscribe(self, did: str, cb: _base.rt.DeviceCb) -> Callable[[], None]:
        self._listeners[did] = (*self._listeners.get(did, ()), cb)
        return _base.rt._DidUnsub(self._listeners, did, cb)
