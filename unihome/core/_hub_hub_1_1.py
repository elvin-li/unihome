# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'hub' == '__init__' else _il.import_module('.hub', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HubSplitMixin1:
    __slots__ = ()

    @property
    def _state(self) -> MutableMapping[PropKey, PropValue]:
        return _HubStateView(self._did_values)
    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._unsubs:
            return
        self._unsubs = [
            self.bus.subscribe(topics.DEVICES, self._on_devices),
            self.bus.subscribe(topics.PROP, self._on_prop),
            self.bus.subscribe(topics.EVENT, self._on_event),
            self.bus.subscribe(topics.AVAILABILITY, self._on_avail),
        ]
    def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        for t in list(self._spec_tasks.values()):
            if not t.done():
                t.cancel()
        self._spec_tasks.clear()
        for t in list(self._lan_verify_tasks.values()):
            if not t.done():
                t.cancel()
        self._lan_verify_tasks.clear()
        self._lan_verify_last_ts.clear()
    def forget_device(self, did: str, *, keep_device: bool = False) -> None:
        """Prune cached state, push timestamps, write timestamps, and specs for *did*."""
        if not did:
            return
        self.forget_devices((did,), keep_device=keep_device)

    def forget_devices(self, dids: Iterable[str], *, keep_device: bool = False) -> None:
        """Batch-prune cached state, timestamps, unconfirmed writes, and specs in one pass."""
        did_set = {d for d in dids if d}
        if not did_set:
            return
        for did in did_set:
            self._did_values.pop(did, None)
            self._write_fail_count.pop(did, None)
            self._recovery_dirty.pop(did, None)
            self.spec_errors.pop(did, None)
            self._dev_specs.pop(did, None)
            vt = self._lan_verify_tasks.pop(did, None)
            if vt is not None and not vt.done():
                vt.cancel()
            self._lan_verify_last_ts.pop(did, None)
            t = self._spec_tasks.pop(did, None)
            if t is not None and not t.done():
                t.cancel()
            uw_keys = self._unconfirmed_by_did.pop(did, None)
            if uw_keys:
                for k in uw_keys:
                    self._unconfirmed_writes.pop(k, None)
        if self._unconfirmed_writes:
            for k in [k for k in self._unconfirmed_writes if k.did in did_set]:
                self._unconfirmed_writes.pop(k, None)
        self._unconfirmed_indexed_len = len(self._unconfirmed_writes)
        for store_map in (self._write_ts, self._last_write_seq, self._last_device_ts):
            if store_map:
                for k in [k for k in store_map if k.did in did_set]:
                    store_map.pop(k, None)
        if self._bridging:
            self._bridging = {k for k in self._bridging if k.did not in did_set}
        if not keep_device:
            removed_any = False
            for did in did_set:
                if self._devices.pop(did, None) is not None:
                    removed_any = True
            if removed_any:
                self._devices_view = None
                self._children_idx = None
    async def __aenter__(self) -> Hub:
        self.start()
        return self
    async def __aexit__(self, *exc: Any) -> None:
        self.stop()
    # ------------------------------------------------------------- registry

    def _add_listener(self, attr: str, cb: Any) -> Callable[[], None]:
        setattr(self, attr, (*getattr(self, attr), cb))

        def _unsub() -> None:
            cur = getattr(self, attr)
            try:
                idx = cur.index(cb)
            except ValueError:
                return
            setattr(self, attr, cur[:idx] + cur[idx + 1:])

        return _unsub
    def on_device(self, cb: Callable[[DeviceInfo, bool], None]) -> Callable[[], None]:
        """``cb(info, is_new)`` after a device is added or changed."""
        return self._add_listener("_device_listeners", cb)
    def on_spec(self, cb: Callable[[str, DeviceSpec], None]) -> Callable[[], None]:
        """``cb(did, spec)`` after a device's MIoT spec is resolved or set."""
        return self._add_listener("_spec_listeners", cb)
    def _emit_device(self, info: DeviceInfo, is_new: bool) -> None:
        for cb in self._device_listeners:
            try:
                cb(info, is_new)
            except Exception:
                _LOG.exception("device listener failed")
    @property
    def devices(self) -> Mapping[str, DeviceInfo]:
        view = self._devices_view
        if view is None:
            view = self._devices_view = MappingProxyType({did: r.info for did, r in self._devices.items()})
        return view
    def device(self, did: str) -> DeviceInfo | None:
        r = self._devices.get(did)
        return r.info if r else None
    def device_record(self, did: str) -> DeviceRecord | None:
        return self._devices.get(did)
    def device_capabilities(self, did: str) -> DeviceCapabilities | None:
        r = self._devices.get(did)
        return r.capabilities if r else None
    def control_authority(self, did: str) -> DeviceControlAuthority | None:
        r = self._devices.get(did)
        return r.control if r else None
    def sources(self, did: str) -> set[TransportKind]:
        r = self._devices.get(did)
        return set(r.sources) if r else set()
    def sources_view(self, did: str) -> AbstractSet[TransportKind]:
        """Return a read-only view of ``did``'s sources without copying."""
        r = self._devices.get(did)
        if r is None or not r.sources:
            return _EMPTY_FROZENSET
        frozen = r._sources_frozen
        if frozen is None or len(frozen) != len(r.sources):
            frozen = r._sources_frozen = frozenset(r.sources)
        return frozen
    def children(self, parent_did: str) -> list[DeviceInfo]:
        idx = self._children_idx
        if idx is None:
            idx = {}
            for r in self._devices.values():
                p = r.info.parent_did
                if p:
                    idx.setdefault(p, []).append(r.info)
            self._children_idx = idx
        return list(idx.get(parent_did, ()))
    def merge_devices(
        self, source: TransportKind | None, infos: Iterable[DeviceInfo], *, origin: Any = None
    ) -> None:
        now = time.monotonic()
        for info in infos:
            if not info.did:
                continue
            is_new, changed, merged_info = self._merge_one_rec(source, info, origin=origin, now=now)
            if changed and self._device_listeners:
                self._emit_device(merged_info, is_new)
    def _merge_one_rec(
        self, source: TransportKind | None, new: DeviceInfo, *, origin: Any = None, now: float
    ) -> tuple[bool, bool, DeviceInfo]:
        did = new.did
        rec = self._devices.get(did)
        writable_flag = new.extra.get("writable") if (new.extra and "writable" in new.extra) else None
        if rec is None:
            info = DeviceInfo(did=did, model="")
            rec = DeviceRecord(info=info, last_seen=now)
            self._devices[did] = rec
            self._devices_view = None
            self._children_idx = None
            if source is not None:
                rec.sources.add(source)
                rec._sources_frozen = None
            rec.availability_state.touch(source, now)
            rec.control.merge_transport_fields(info, new, source)
            rec.identity.merge(
                info,
                new,
                source,
                is_placeholder_model_fn=is_placeholder_model,
                is_placeholder_name_fn=is_placeholder_name,
            )
            rec.capabilities.merge(info, new, source)
            if new.extra:
                info_extra = info.extra
                for k, v in new.extra.items():
                    if k not in ("room", "home_id") and v is not None:
                        info_extra[k] = v
            if new.online is not None:
                self._set_avail(rec, source, new.online, origin=origin)
            rec.control.update_source(source, writable=writable_flag, availability=rec.availability)
            return True, True, info

        is_new, changed = False, False
        info = rec.info
        rec.last_seen = now
        rec.availability_state.touch(source, now)
        if source is not None and source not in rec.sources:
            rec.sources.add(source)
            rec._sources_frozen = None

        t_changed, parent_changed = rec.control.merge_transport_fields(info, new, source)
        changed |= t_changed
        if parent_changed:
            self._children_idx = None

        id_changed, urn_replaced = rec.identity.merge(
            info,
            new,
            source,
            is_placeholder_model_fn=is_placeholder_model,
            is_placeholder_name_fn=is_placeholder_name,
        )
        changed |= id_changed
        if urn_replaced:
            self._dev_specs.pop(did, None)
            rec.capabilities.spec_loaded = False

        changed |= rec.capabilities.merge(info, new, source)

        if new.online is not None:
            changed |= self._set_avail(rec, source, new.online, origin=origin)
        rec.control.update_source(source, writable=writable_flag, availability=rec.availability)

        if new.extra:
            info_extra = info.extra
            for k, v in new.extra.items():
                if k in ("room", "home_id") or v is None:
                    continue
                if k == "urn":
                    v_str = v.strip() if isinstance(v, str) else v
                    if not v_str or (info.urn and v_str != info.urn):
                        continue
                elif k == "writable":
                    if rec.control.writable_sources and not v:
                        continue
                if info_extra.get(k) != v:
                    info_extra[k] = v
                    changed = True
        return is_new, changed, info
    def _prune_origin_tokens(self) -> None:
        live = set(self._all_origins)
        dead = self._known_origin_tokens - live
        if not dead:
            return
        for rec in self._devices.values():
            for k in rec.availability:
                if isinstance(k, tuple) and k[1] in dead:
                    dead.discard(k[1])
                    if not dead:
                        return
        self._known_origin_tokens.difference_update(dead)
    def _origin_key(self, source: TransportKind | None, origin: Any) -> Any:
        if origin is None:
            return source
        try:
            oid = self._origin_tokens.get(origin)
            if oid is None:
                self._next_origin_token += 1
                oid = self._next_origin_token
                self._origin_tokens[origin] = oid
            self._all_origins[oid] = origin
            self._known_origin_tokens.add(oid)
            if len(self._known_origin_tokens) > len(self._all_origins) + 64:
                self._prune_origin_tokens()
        except TypeError:
            oid = id(origin)
        if callable(getattr(origin, "is_device_confirmed_online", None)):
            with contextlib.suppress(TypeError):
                self._avail_origins[oid] = origin
        return (source, oid)
    def _pick_liveness_key(self, did: str) -> PropKey:
        dmap = self._did_values.get(did)
        if dmap:
            pv_21 = dmap.get((2, 1))
            if pv_21 is not None and pv_21.code == 0:
                return PropKey(did, 2, 1)
            ok_keys = [(siid, piid) for (siid, piid), pv in dmap.items() if pv.code == 0]
            if ok_keys:
                for siid, piid in ok_keys:
                    if siid == 2:
                        return PropKey(did, siid, piid)
                siid, piid = ok_keys[0]
                return PropKey(did, siid, piid)
        spec = self._dev_specs.get(did)
        if spec is not None:
            p21 = spec.prop(2, 1)
            if p21 is not None and getattr(p21, "readable", False):
                return PropKey(did, 2, 1)
            fallback_key: PropKey | None = None
            services = getattr(spec, "services", None) or {}
            for svc in services.values():
                svc_siid = int(getattr(svc, "siid", 0) or 0)
                props = getattr(svc, "properties", None) or {}
                for p in props.values():
                    if not getattr(p, "readable", False):
                        continue
                    pk = PropKey(did, int(getattr(p, "siid", svc_siid)), int(getattr(p, "piid", 0)))
                    if pk.siid == 2:
                        return pk
                    if fallback_key is None:
                        fallback_key = pk
            if fallback_key is not None:
                return fallback_key
        return PropKey(did, 2, 1)
    def _has_connected_realtime_online(self, avail: Mapping[Any, bool]) -> bool:
        """Return True when a connected ``CENTRAL_MIPS`` or ``CLOUD_MQTT`` path votes online."""
        for k, v in avail.items():
            if v is not True:
                continue
            k_src = k[0] if isinstance(k, tuple) else k
            if k_src not in (TransportKind.CENTRAL_MIPS, TransportKind.CLOUD_MQTT):
                continue
            if isinstance(k, tuple):
                orig = self._all_origins.get(k[1])
                if (
                    orig is not None
                    and not getattr(orig, "_stopped", False)
                    and not getattr(orig, "_stopping", False)
                    and bool(
                        getattr(
                            orig,
                            "connected",
                            getattr(getattr(orig, "health", None), "connected", True),
                        )
                    )
                ):
                    return True
            else:
                trs = [
                    t
                    for t in (getattr(self.router, "transports", ()) or ())
                    if getattr(t, "kind", None) is k_src
                ]
                if not trs or any(
                    not getattr(t, "_stopped", False)
                    and not getattr(t, "_stopping", False)
                    and bool(
                        getattr(
                            t,
                            "connected",
                            getattr(getattr(t, "health", None), "connected", True),
                        )
                    )
                    for t in trs
                ):
                    return True
        return False
    def _lan_verify_candidates(self, did: str) -> list[Any]:
        cloud_trs: list[Any] = []
        for t in getattr(self.router, "transports", ()) or ():
            if getattr(t, "_stopping", False) or getattr(t, "_stopped", False):
                continue
            kind = getattr(t, "kind", None)
            can_reach = getattr(t, "can_reach", None)
            if not callable(can_reach):
                continue
            if (
                kind is TransportKind.CLOUD_HTTP
                and getattr(getattr(t, "health", None), "connected", False)
                and callable(getattr(t, "probe_device_live", None))
                and can_reach(did)
            ):
                cloud_trs.append(t)
        return cloud_trs
    def _sole_miio_lan_offline_origin(
        self, did: str, false_entries: list[tuple[Any, Any]]
    ) -> Any | None:
        if not false_entries:
            return None
        for k, _orig in false_entries:
            is_miio = k is TransportKind.MIIO_LAN or (
                isinstance(k, tuple) and k[0] is TransportKind.MIIO_LAN
            )
            if not is_miio:
                return None
        return false_entries[0][1]
    def _schedule_lan_offline_verify(self, did: str, miio_origin: Any) -> bool:
        cur = self._lan_verify_tasks.get(did)
        if cur is not None and not cur.done():
            return True
        if did in self._lan_verify_last_ts:
            self._lan_verify_last_ts.move_to_end(did)
        elif len(self._lan_verify_last_ts) >= 4096:
            self._lan_verify_last_ts.popitem(last=False)
        self._lan_verify_last_ts[did] = time.monotonic()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        task = loop.create_task(self._verify_lan_offline(did, miio_origin=miio_origin))
        self._lan_verify_tasks[did] = task

        def _cleanup(done: asyncio.Task[None]) -> None:
            if self._lan_verify_tasks.get(did) is done:
                self._lan_verify_tasks.pop(did, None)

        task.add_done_callback(_cleanup)
        return True
    def _finalize_lan_offline(self, did: str, miio_origin: Any) -> None:
        rec = self._devices.get(did)
        if rec is None or rec.info.online is False:
            return
        key = self._origin_key(TransportKind.MIIO_LAN, miio_origin)
        if rec.availability.get(key) is not False:
            return
        changed = self._set_avail(
            rec,
            TransportKind.MIIO_LAN,
            False,
            origin=miio_origin,
            _bypass_lan_verify=True,
        )
        if changed and rec.info.online is False:
            if self._device_listeners:
                self._emit_device(rec.info, False)
            self.bus.publish(
                topics.AVAILABILITY,
                topics.AvailEvent(did, False, TransportKind.MIIO_LAN, origin=miio_origin),
            )
    async def _verify_lan_offline(self, did: str, *, miio_origin: Any) -> None:
        key = self._pick_liveness_key(did)
        cloud_trs = self._lan_verify_candidates(did)
        for ct in cloud_trs:
            verdict: bool | None = None
            with contextlib.suppress(TimeoutError, Exception):
                verdict = await asyncio.wait_for(
                    ct.probe_device_live(did, key),
                    timeout=_LAN_VERIFY_TIMEOUT_S,
                )
            if verdict is True:
                reprobe = getattr(miio_origin, "probe_device_now", None)
                if callable(reprobe):
                    await asyncio.sleep(_LAN_VERIFY_REPROBE_DELAY_S)
                    with contextlib.suppress(Exception):
                        await reprobe(did, timeout=1.5)
                return
            if verdict is False:
                self._finalize_lan_offline(did, miio_origin)
                return
        self._finalize_lan_offline(did, miio_origin)
    def _set_avail(
        self,
        rec: DeviceRecord,
        source: TransportKind | None,
        online: bool,
        *,
        origin: Any = None,
        _bypass_lan_verify: bool = False,
    ) -> bool:
        key: Any = self._origin_key(source, origin)
        online = bool(online)
        avail = rec.availability
        cleared = avail.pop(None, None) is not None if source is not None else False
        if self._known_origin_tokens:
            stale = [
                k
                for k in avail
                if isinstance(k, tuple)
                and k[1] in self._known_origin_tokens
                and (
                    k[1] not in self._all_origins
                    or getattr(self._all_origins[k[1]], "_stopped", False) is True
                )
            ]
            for sk in stale:
                avail.pop(sk, None)
                cleared = True
            if stale and len(self._known_origin_tokens) > len(self._all_origins):
                self._prune_origin_tokens()
        if not cleared and avail.get(key) is online and rec.info.online is online:
            return False
        avail[key] = online
        if len(avail) == 1:
            merged = online
        else:
            has_confirmed = False
            has_unconfirmed_true = False
            has_active_false = False
            false_entries: list[tuple[Any, Any]] = []
            unconfirmed_mesh: list[Any] = []
            for k, v in avail.items():
                if v is True:
                    is_mesh = k is TransportKind.ESPHOME_MESH or (
                        isinstance(k, tuple) and k[0] is TransportKind.ESPHOME_MESH
                    )
                    orig = self._avail_origins.get(k[1]) if isinstance(k, tuple) else None
                    if orig is not None and not orig.is_device_confirmed_online(rec.info.did):
                        has_unconfirmed_true = True
                        if is_mesh:
                            unconfirmed_mesh.append(orig)
                    else:
                        has_confirmed = True
                elif v is False:
                    orig_all = self._all_origins.get(k[1]) if isinstance(k, tuple) else None
                    if _offline_vote_is_authoritative(orig_all, rec.info.did):
                        has_active_false = True
                        false_entries.append((k, orig_all))
            if has_confirmed:
                merged = True
            elif has_active_false:
                deferred = False
                if (
                    not _bypass_lan_verify
                    and has_unconfirmed_true
                    and rec.info.online is not False
                ):
                    miio_orig = self._sole_miio_lan_offline_origin(rec.info.did, false_entries)
                    if miio_orig is not None:
                        if (
                            self._has_connected_realtime_online(avail)
                            or is_sleepy_device_info(rec.info)
                            or _is_battery_only_spec(self._dev_specs.get(rec.info.did))
                        ):
                            deferred = True
                        elif self._lan_verify_candidates(rec.info.did):
                            deferred = self._schedule_lan_offline_verify(rec.info.did, miio_orig)
                if deferred:
                    merged = True
                else:
                    merged = False
                    for orig in unconfirmed_mesh:
                        mark = getattr(orig, "mark_device_unreachable", None)
                        if callable(mark):
                            mark(rec.info.did, emit=False)
            elif has_unconfirmed_true:
                merged = True
            else:
                merged = False
        now = time.monotonic()
        rec.availability_state.touch(source, now)
        if merged is True:
            self._write_fail_count.pop(rec.info.did, None)
        if rec.info.online != merged:
            prev_online = rec.info.online
            rec.info.online = merged
            rec.availability_state.set_merged_online(merged, now)
            rec.control.recompute_roles(avail)
            if prev_online is False and merged is True:
                self._recovery_dirty[rec.info.did] = now
            return True
        rec.control.recompute_roles(avail)
        return False
    # ------------------------------------------------------------ bus input

    def _on_devices(self, payload: Any) -> None:
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        source, infos = payload
        self.merge_devices(source, infos, origin=origin)
    def _on_avail(self, payload: Any) -> None:
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        did, online, source = payload
        rec = self._devices.get(did)
        if rec is None:
            return
        if self._set_avail(rec, source, bool(online), origin=origin) and self._device_listeners:
            self._emit_device(rec.info, False)
    def _bridge_ble_button_event(self, did: str, ev: Any) -> None:
        ev_key = (did, _BLE_BUTTON_VIRTUAL_SIID, _BLE_BUTTON_VIRTUAL_EIID)
        if ev_key in self._bridging_events:
            return
        spec = self._dev_specs.get(did)
        if spec is None:
            return
        press: str | None = None
        button: int | None = None
        for a in getattr(ev, "args", None) or ():
            if not isinstance(a, Mapping):
                continue
            if press is None:
                raw_p = a.get("press") or a.get("action")
                if isinstance(raw_p, str) and raw_p.strip():
                    press = raw_p.strip().lower()
            if button is None:
                raw_b = a.get("button")
                if isinstance(raw_b, int) and not isinstance(raw_b, bool):
                    button = raw_b
        if not press:
            return
        want_names = _BLE_BUTTON_EVENT_NAMES.get(press)
        if want_names is None:
            return
        primary_svcs = [
            svc for svc in spec.services.values() if svc.name in ("switch-sensor-for-ble", "switch-sensor")
        ]
        other_svcs = [
            svc for svc in spec.services.values() if svc.name not in ("switch-sensor-for-ble", "switch-sensor")
        ]
        target = None
        for svc in (*primary_svcs, *other_svcs):
            for e in svc.events.values():
                if (e.siid, e.eiid) == (_BLE_BUTTON_VIRTUAL_SIID, _BLE_BUTTON_VIRTUAL_EIID):
                    continue
                if e.name.lower() in want_names:
                    target = e
                    break
            if target is not None:
                break
        if target is None:
            return
        bridged_args = (
            [{"piid": target.arguments[0], "value": button}]
            if target.arguments and button is not None
            else []
        )
        ts = getattr(ev, "ts", None)
        eff_ts = time.monotonic() if ts is None else float(ts)
        self._bridging_events.add(ev_key)
        try:
            self.bus.publish(
                topics.EVENT,
                Event(
                    did=did,
                    siid=target.siid,
                    eiid=target.eiid,
                    args=bridged_args,
                    ts=eff_ts,
                    source=getattr(ev, "source", None),
                ),
            )
        finally:
            self._bridging_events.discard(ev_key)
