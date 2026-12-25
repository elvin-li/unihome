# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'hub' == '__init__' else _il.import_module('.hub', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_MAX_TRACKED_PROP_KEYS = 16384
_UNCONFIRMED_DEFAULT_MAX_AGE_S = 300.0
_UNCONFIRMED_SWEEP_INTERVAL_S = 30.0
_DURATION_PROP_NAMES = ("no-one-duration", "has-someone-duration")
_UNOCCUPIED_VALS = frozenset({0, False, "0", "No One", "no one", "no_one", "none", "无人"})


class _HubSplitMixin2:
    __slots__ = ()

    def _on_event(self, ev: Any) -> None:
        did = getattr(ev, "did", None)
        if not did:
            return
        ev_siid = getattr(ev, "siid", None)
        ev_eiid = getattr(ev, "eiid", None)
        if ev_siid == _BLE_BUTTON_VIRTUAL_SIID and ev_eiid == _BLE_BUTTON_VIRTUAL_EIID:
            self._bridge_ble_button_event(did, ev)
            return
        if ev_siid != S400_EVENT_SIID or ev_eiid != S400_EVENT_EIID:
            return
        rec = self._devices.get(did)
        if rec is None or not is_s400_model(rec.info.model):
            return
        raw = extract_s400_event_raw(getattr(ev, "args", None))
        decoded = decode_s400_packed(raw)
        if not decoded:
            return
        ts = getattr(ev, "ts", None)
        eff_ts = time.monotonic() if ts is None else float(ts)
        source = getattr(ev, "source", None)
        origin = getattr(ev, "origin", None)
        for piid, val in decoded.items():
            pv = PropValue(
                key=PropKey(did, S400_VIRTUAL_SIID, piid),
                value=val,
                code=0,
                ts=eff_ts,
                source=source,
                origin=origin,
            )
            if not self._unsubs:
                self._store(pv)
            self.bus.publish(topics.PROP, pv)
    def _on_prop(self, pv: Any) -> None:
        if type(pv) is not PropValue and not isinstance(pv, PropValue):
            return
        if pv.code != 0:
            return
        key = pv.key
        if self._bridging and key in self._bridging:
            self._store(pv)
            return
        siid = key.siid
        did = key.did
        if self._write_fail_count:
            self._write_fail_count.pop(did, None)
        if siid == _VIRTUAL_SENSOR_SIID:
            dmap = self._did_values.get(did)
            prev = dmap.get((siid, key.piid)) if dmap is not None else None
            if self._store(pv):
                if prev is not None and prev.code == 0:
                    dmap_after = self._did_values.get(did)
                    stored = dmap_after.get((siid, key.piid)) if dmap_after is not None else pv
                    if (
                        stored is not None
                        and type(prev.value) is type(stored.value)
                        and prev.value == stored.value
                        and stored.ts <= prev.ts
                    ):
                        return
                self._bridge_virtual_prop(pv, key.piid)
            return
        if _is_ble_virtual_pv(pv):
            vpiid = _BLE_TO_VIRTUAL_PIID.get((siid, key.piid))
            if vpiid is not None:
                spec = self._dev_specs.get(did)
                if spec is None:
                    self._store(pv, _spec=None)
                    return
                val_raw = pv.value
                ble_adapter_val = (
                    isinstance(val_raw, bool)
                    if vpiid in (5, 6, 8, 9, 20, 33, 34)
                    else (isinstance(val_raw, (int, float)) and not isinstance(val_raw, bool))
                )
                if ble_adapter_val:
                    hit = self._virtual_target(spec, vpiid)
                    if hit is not None:
                        if hit[0] == siid and hit[1] == key.piid:
                            self._store(pv, _spec=spec)
                        else:
                            self._bridge_virtual_prop(pv, vpiid)
                        return
                    p = spec.prop(siid, key.piid)
                    if p is not None and (p.format != "bool" or isinstance(val_raw, bool)):
                        self._store(pv, _spec=spec)
                    elif p is None:
                        self._store(pv, _spec=None)
                    return
            else:
                spec = self._dev_specs.get(did)
                if spec is not None and spec.prop(siid, key.piid) is None:
                    self._store(pv, _spec=None)
                    return
        did_values = self._did_values
        dmap = did_values.get(did)
        sp_key = (siid, key.piid)
        cur = dmap.get(sp_key) if dmap is not None else None
        ts = pv.ts
        if cur is not None and cur.ts > ts:
            if _LOG.isEnabledFor(logging.DEBUG):
                _LOG.debug(
                    "hub prop drop stale %s %d:%d=%r src=%s",
                    did,
                    siid,
                    key.piid,
                    pv.value,
                    getattr(pv.source, "value", pv.source),
                )
            return
        val = pv.value
        dev_specs = self._dev_specs
        if dev_specs:
            spec = dev_specs.get(did)
            if spec is not None:
                pv, _ = _decode_pv_with_spec(spec, key, pv, val)
        if _LOG.isEnabledFor(logging.DEBUG):
            _LOG.debug(
                "hub prop %s %d:%d=%r src=%s",
                did,
                siid,
                key.piid,
                pv.value,
                getattr(pv.source, "value", pv.source),
            )
        if dmap is None:
            did_values[did] = {sp_key: pv}
        else:
            dmap[sp_key] = pv
        if ts >= self._last_device_ts.get(key, 0.0):
            self._last_device_ts[key] = ts
            if len(self._last_device_ts) > _MAX_TRACKED_PROP_KEYS:
                self._prune_prop_tracking()
        if self._unconfirmed_writes:
            self._discard_unconfirmed(key)
        if dev_specs:
            self._backfill_occupancy_from_duration_prop(pv)
    def _backfill_occupancy_from_duration_prop(self, pv: PropValue) -> None:
        val = pv.value
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            return
        did = pv.key.did
        spec = self._dev_specs.get(did)
        if spec is None:
            return
        prop = spec.prop(pv.key.siid, pv.key.piid)
        if prop is None or prop.name not in _DURATION_PROP_NAMES:
            return
        dmap = self._did_values.get(did)
        if dmap is None:
            return
        is_occupied = prop.name == "has-someone-duration"
        opp_name = "no-one-duration" if is_occupied else "has-someone-duration"
        occ_prop = None
        opp_prop = None
        for p in spec.iter_props():
            if p.siid != pv.key.siid:
                continue
            if p.name == "occupancy-status" and occ_prop is None:
                occ_prop = p
            elif p.name == opp_name and opp_prop is None:
                opp_prop = p
        if occ_prop is None:
            hit_occ = self._virtual_target(spec, 23) or self._virtual_target(spec, 6)
            if hit_occ is not None and hit_occ[2].name == "occupancy-status":
                occ_prop = hit_occ[2]
        if opp_prop is None:
            hit_opp = self._virtual_target(spec, 21 if opp_name == "no-one-duration" else 22)
            if hit_opp is not None:
                opp_prop = hit_opp[2]
        if occ_prop is not None:
            cur_occ = dmap.get((occ_prop.siid, occ_prop.piid))
            need_occ = (
                cur_occ is None
                or cur_occ.code != 0
                or (
                    pv.ts >= cur_occ.ts
                    and (
                        (cur_occ.value in _UNOCCUPIED_VALS)
                        if is_occupied
                        else (cur_occ.value not in _UNOCCUPIED_VALS)
                    )
                )
            )
            if need_occ:
                raw_occ: Any = is_occupied if occ_prop.is_bool else (1 if is_occupied else 0)
                tkey = PropKey(did, occ_prop.siid, occ_prop.piid)
                synth = PropValue(
                    key=tkey,
                    value=raw_occ,
                    code=0,
                    ts=pv.ts,
                    source=pv.source,
                    origin=pv.origin,
                )
                self._bridging.add(tkey)
                try:
                    self.bus.publish(topics.PROP, synth)
                finally:
                    self._bridging.discard(tkey)
        if opp_prop is not None:
            cur_opp = dmap.get((opp_prop.siid, opp_prop.piid))
            if cur_opp is None or cur_opp.code != 0:
                opp_key = PropKey(did, opp_prop.siid, opp_prop.piid)
                synth_opp = PropValue(
                    key=opp_key,
                    value=0,
                    code=0,
                    ts=pv.ts,
                    source=pv.source,
                    origin=pv.origin,
                )
                self._bridging.add(opp_key)
                try:
                    self.bus.publish(topics.PROP, synth_opp)
                finally:
                    self._bridging.discard(opp_key)
    def _backfill_occupancy_from_durations(self, did: str) -> None:
        dmap = self._did_values.get(did)
        spec = self._dev_specs.get(did)
        if not dmap or spec is None:
            return
        candidates: list[PropValue] = []
        for (s, p), pv in list(dmap.items()):
            if pv.code != 0 or isinstance(pv.value, bool) or not isinstance(pv.value, (int, float)) or pv.value <= 0:
                continue
            prop = spec.prop(s, p)
            if prop is not None and prop.name in _DURATION_PROP_NAMES:
                candidates.append(pv)
        candidates.sort(key=lambda item: item.ts)
        for pv in candidates:
            self._backfill_occupancy_from_duration_prop(pv)
    def _virtual_target(self, spec: DeviceSpec, vpiid: int) -> tuple[int, int, Any] | None:
        sid = id(spec)
        entry = self._virtual_index.get(sid)
        if entry is not None and entry[0] is spec:
            self._virtual_index.move_to_end(sid)
        if entry is None or entry[0] is not spec:
            self._virtual_index.pop(sid, None)
            while len(self._virtual_index) >= 512:
                self._virtual_index.popitem(last=False)
            by_name: dict[str, Any] = {}
            for p in spec.iter_props():
                if (p.readable or p.notifiable) and p.name not in by_name:
                    by_name[p.name] = p
            is_occ_spec = ("occupancy-status" in by_name) or any(
                s.name == "occupancy-sensor" for s in spec.services.values()
            )
            idx: dict[int, tuple[int, int, Any]] = {}
            for k, names in _VIRTUAL_PROP_NAMES.items():
                for want in names:
                    if k in (20, 24) and want in ("customized-property-1", "customized-property-2") and not is_occ_spec:
                        continue
                    p = by_name.get(want)
                    if p is None:
                        continue
                    if k in (23, 24) and not (p.is_numeric and not p.is_bool):
                        continue
                    idx[k] = (p.siid, p.piid, p)
                    break
            self._virtual_index[sid] = (spec, idx)
        else:
            idx = entry[1]
        return idx.get(vpiid)
    def _bridge_virtual_prop(self, pv: PropValue, vpiid: int | None = None) -> None:
        spec = self._dev_specs.get(pv.key.did)
        if spec is None:
            return
        eff_vpiid = pv.key.piid if vpiid is None else vpiid
        hit = self._virtual_target(spec, eff_vpiid)
        if hit is None:
            return
        siid, piid, prop = hit
        val = pv.value
        if eff_vpiid == 7 and prop.unit == "minutes" and isinstance(val, (int, float)) and not isinstance(val, bool):
            val = int(round(val / 60.0))
        elif eff_vpiid in (21, 22) and prop.unit == "seconds" and isinstance(val, (int, float)) and not isinstance(val, bool):
            val = int(val) * 60
        if isinstance(val, bool) and not prop.is_bool and prop.is_numeric:
            val = int(val)
        elif isinstance(val, int) and not isinstance(val, bool) and prop.is_bool:
            val = bool(val)
        target_key = PropKey(pv.key.did, siid, piid)
        bridged = PropValue(
            key=target_key,
            value=val,
            code=0,
            ts=pv.ts,
            source=pv.source,
        )
        self._bridging.add(target_key)
        try:
            self.bus.publish(topics.PROP, bridged)
        finally:
            self._bridging.discard(target_key)
    def _replay_virtual_props(self, did: str) -> None:
        dmap = self._did_values.get(did)
        if not dmap:
            return
        spec = self._dev_specs.get(did)
        vkeys: list[tuple[PropKey, int]] = []
        for s, p in dmap:
            if s == _VIRTUAL_SENSOR_SIID:
                vkeys.append((PropKey(did, s, p), p))
            elif 2 <= s <= 5:
                vpiid = _BLE_TO_VIRTUAL_PIID.get((s, p))
                if vpiid is not None:
                    vkeys.append((PropKey(did, s, p), vpiid))
        for vk, vpiid in sorted(vkeys, key=lambda item: (item[0].siid, item[0].piid)):
            pv = dmap.get((vk.siid, vk.piid))
            if pv is None or pv.code != 0:
                continue
            if vk.siid != _VIRTUAL_SENSOR_SIID:
                if not _is_ble_virtual_pv(pv):
                    continue
                hit = self._virtual_target(spec, vpiid) if spec is not None else None
                if hit is None:
                    if spec is not None and spec.prop(vk.siid, vk.piid) is None:
                        continue
                    dmap.pop((vk.siid, vk.piid), None)
                    continue
                if (hit[0], hit[1]) != (vk.siid, vk.piid):
                    dmap.pop((vk.siid, vk.piid), None)
                else:
                    continue
            self._bridge_virtual_prop(pv, vpiid)
        self._backfill_occupancy_from_durations(did)
    def _prune_write_ts(self, now: float) -> None:
        wts = self._write_ts
        if len(wts) == 1:
            k, t = next(iter(wts.items()))
            if now - t >= 2.5:
                del wts[k]
        else:
            for k in [k for k, t in wts.items() if now - t >= 2.5]:
                del wts[k]
    def _store(
        self,
        pv: PropValue,
        *,
        kind: str = "push",
        _spec: Any = _UNSET,
        read_t0: float | None = None,
    ) -> bool:
        if pv.code != 0:
            return False
        key = pv.key
        did = key.did
        sp_key = (key.siid, key.piid)
        did_values = self._did_values
        dmap = did_values.get(did)
        cur = dmap.get(sp_key) if dmap is not None else None
        is_push = kind == "push"
        if not is_push and kind == "read":
            if read_t0 is not None and cur is not None and cur.ts >= read_t0:
                return False
            if self._write_ts:
                self._prune_write_ts(time.monotonic())
                if key in self._write_ts:
                    return False
        ts = pv.ts
        if cur is not None and cur.ts > ts:
            return False  # out of order: keep the newer value
        val = pv.value
        spec = (self._dev_specs.get(did) if self._dev_specs else None) if _spec is _UNSET else _spec
        if spec is not None:
            pv, _ = _decode_pv_with_spec(spec, key, pv, val)
        if dmap is None:
            did_values[did] = {sp_key: pv}
        else:
            dmap[sp_key] = pv
        if kind != "write" or pv.origin != CLIENT_FILLED_ORIGIN:
            prev_dev_ts = self._last_device_ts.get(key, 0.0)
            if ts >= prev_dev_ts:
                self._last_device_ts[key] = ts
                if len(self._last_device_ts) > _MAX_TRACKED_PROP_KEYS:
                    self._prune_prop_tracking()
        if self._unconfirmed_writes:
            if is_push:
                self._discard_unconfirmed(key)
            elif kind == "read":
                uw = self._unconfirmed_writes.get(key)
                if uw is not None and (read_t0 is None or read_t0 >= uw[0]):
                    self._discard_unconfirmed(key)
        return True

    def _prune_prop_tracking(self, max_keys: int = _MAX_TRACKED_PROP_KEYS) -> None:
        devices = self._devices
        keep_target = max(1, (max_keys * 3) // 4)
        for store_map in (self._last_device_ts, self._last_write_seq):
            if len(store_map) <= max_keys:
                continue
            orphans = [k for k in store_map if k.did not in devices]
            for k in orphans:
                store_map.pop(k, None)
            if len(store_map) > max_keys:
                drop_n = len(store_map) - keep_target
                oldest = sorted(store_map.items(), key=lambda item: item[1])[:drop_n]
                for k, _ in oldest:
                    store_map.pop(k, None)

    def _sweep_unconfirmed(self, now: float, max_age_s: float = _UNCONFIRMED_DEFAULT_MAX_AGE_S) -> None:
        self._last_unconfirmed_sweep_ts = now
        stale_all = [k for k, (wts, _) in self._unconfirmed_writes.items() if (now - wts) > max_age_s]
        for sk in stale_all:
            self._discard_unconfirmed(sk)

    def _discard_unconfirmed(self, key: PropKey) -> None:
        if self._unconfirmed_writes.pop(key, None) is not None:
            s = self._unconfirmed_by_did.get(key.did)
            if s is not None:
                s.discard(key)
                if not s:
                    self._unconfirmed_by_did.pop(key.did, None)
            self._unconfirmed_indexed_len = len(self._unconfirmed_writes)
    # ---------------------------------------------------------------- state

    def _get_pv(self, key: PropKey) -> PropValue | None:
        dmap = self._did_values.get(key.did)
        return dmap.get((key.siid, key.piid)) if dmap is not None else None
    def cached(self, key: PropKey) -> PropValue | None:
        return self._get_pv(key)
    def cached_value(self, did: str, siid: int, piid: int) -> Any:
        dmap = self._did_values.get(did)
        pv = dmap.get((siid, piid)) if dmap is not None else None
        return pv.value if pv is not None else None
    def state(self, did: str) -> dict[tuple[int, int], Any]:
        dmap = self._did_values.get(did)
        return {k: pv.value for k, pv in dmap.items()} if dmap else {}
    # ----------------------------------------------------------------- spec

    async def ensure_spec(self, did: str) -> DeviceSpec | None:
        spec = self._dev_specs.get(did)
        if spec is not None:
            return spec
        # One resolve per did even when many batches ask at once.
        tasks = self._spec_tasks
        task = tasks.get(did)
        if task is None:
            task = asyncio.ensure_future(self._resolve_spec(did))
            tasks[did] = task

            def _cleanup(t: asyncio.Future[DeviceSpec | None], d: str = did) -> None:
                if tasks.get(d) is t:
                    tasks.pop(d, None)

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)
    async def _resolve_spec(self, did: str) -> DeviceSpec | None:
        info = self.device(did)
        if info is None or self.specs is None:
            return None
        try:
            spec = await self.specs.resolve(info.urn or None, info.model or None)
        except SpecError as e:
            _LOG.warning("no spec for %s (%s): %s", did, info.model, e)
            self.spec_errors[did] = str(e)[:200]
            return None
        except Exception as e:     # a fetcher bug must not stop the device from being created
            _LOG.warning("no spec for %s (%s): %s", did, info.model, type(e).__name__)
            self.spec_errors[did] = type(e).__name__
            return None
        self.spec_errors.pop(did, None)
        if not info.urn:
            info.urn = sys.intern(spec.type) if type(spec.type) is str else spec.type
        if (rec := self._devices.get(did)) is not None:
            rec.identity.seed_urn_from_spec(info.urn or "")
            rec.capabilities.spec_loaded = True
            if info.urn and not rec.capabilities.urn:
                rec.capabilities.urn = info.urn
        self._dev_specs[did] = spec
        self._replay_virtual_props(did)
        self._emit_spec(did, spec)
        return spec
    def set_spec(self, did: str, spec: DeviceSpec) -> None:
        self._dev_specs[did] = spec
        if (rec := self._devices.get(did)) is not None:
            rec.capabilities.spec_loaded = True
        self.spec_errors.pop(did, None)
        self._replay_virtual_props(did)
        self._emit_spec(did, spec)
    def _emit_spec(self, did: str, spec: DeviceSpec) -> None:
        for cb in self._spec_listeners:
            try:
                cb(did, spec)
            except Exception:
                _LOG.exception("spec listener failed")
    def spec_for(self, did: str) -> DeviceSpec | None:
        return self._dev_specs.get(did)
    async def entities(self, did: str) -> list[EntityDesc]:
        spec = self._dev_specs.get(did)
        if spec is None:
            spec = await self.ensure_spec(did)
            if spec is None:
                return []
        from unihome.core.customizes.store import _shipped as _shipped_customizes, _use_rodata
        from unihome.core.entities import build_entities

        rec = self._devices.get(did)
        if (
            self.overrides is None
            and not _use_rodata()
            and _shipped_customizes.cache_info().currsize == 0
        ):
            await asyncio.to_thread(_shipped_customizes)
        return build_entities(spec, rec.info.model if rec else "", self.overrides)
    # -------------------------------------------------------------- control

    async def get_props(
        self, keys: Iterable[PropKey], *, max_age: float | None = None
    ) -> list[PropValue]:
        """Read props. With ``max_age`` fresh enough cache entries skip the router."""
        if not isinstance(keys, list):
            keys = list(keys)
        result: dict[PropKey, PropValue] = {}
        if max_age is None:
            need = keys
        else:
            now = time.monotonic()
            need = []
            for k in keys:
                cur = self._get_pv(k)
                if cur is not None and now - cur.ts <= max_age:
                    result[k] = cur
                else:
                    need.append(k)
        if need:
            if self.validate:
                dev_specs = self._dev_specs
                specs_by_did: dict[str, DeviceSpec | None] = {}
                for k in need:
                    did = k.did
                    spec = dev_specs.get(did)
                    if spec is None:
                        if did not in specs_by_did:
                            specs_by_did[did] = await self.ensure_spec(did)
                        spec = specs_by_did[did]
                    p = spec.prop(k.siid, k.piid) if spec else None
                    if p is not None:
                        check_readable(p)
            read_t0 = time.monotonic()
            fetched = await self.router.get_props(need)
            for pv in fetched:
                self._store(pv, kind="read", read_t0=read_t0)
                result[pv.key] = (self._get_pv(pv.key) or pv) if pv.code == 0 else pv
            if _LOG.isEnabledFor(logging.DEBUG):
                dids = list(dict.fromkeys(k.did for k in need))[:6]
                errs = [
                    (pv.key.did, pv.key.siid, pv.key.piid, pv.code)
                    for pv in fetched
                    if pv.code != 0
                ][:6]
                _LOG.debug(
                    "hub get_props n=%d %.0fms dids=%s errs=%s",
                    len(need),
                    (time.monotonic() - read_t0) * 1000.0,
                    dids,
                    errs,
                )
        return [result.get(k) or PropValue(key=k, value=None, code=-1) for k in keys]
    async def get(self, did: str, siid: int, piid: int, *, max_age: float | None = None) -> Any:
        pv = (await self.get_props([PropKey(did, siid, piid)], max_age=max_age))[0]
        if pv.code != 0:
            raise HubError(f"get {did} {siid}.{piid} failed: code {pv.code}")
        return pv.value
    async def set_props(
        self,
        did: str,
        values: Mapping[tuple[int, int], Any],
        *,
        clamp: bool = False,
    ) -> list[PropValue]:
        """Set ``{(siid, piid): value}`` on one device after spec validation."""
        spec = await self.ensure_spec(did) if self.validate else None
        is_mgl03_gw: bool | None = None
        out: list[PropValue] = []
        for (siid, piid), v in values.items():
            if spec is not None:
                p = spec.prop(siid, piid)
                if p is None:
                    if is_mgl03_gw is None:
                        dev = self.device(did)
                        is_mgl03_gw = bool(dev and str(dev.model or "").lower().startswith("lumi.gateway.mgl03"))
                    # Synthetic lumi keys (>= 0x10000) and rooted mgl03 buzzer/LED controls bypass spec checks.
                    if siid >= 0x10000 or (is_mgl03_gw and (siid, piid) in ((3, 22), (6, 6))):
                        out.append(PropValue(key=PropKey(did, siid, piid), value=v))
                        continue
                    raise SpecValueError(f"{did}: no property {siid}.{piid} in spec")
                check_writable(p)
                v = coerce_value(p, v, clamp=clamp)
            out.append(PropValue(key=PropKey(did, siid, piid), value=v))
        if not out:
            return []
        self._write_seq += 1
        write_seq = self._write_seq
        t0 = time.monotonic()
        try:
            res = await self.router.set_props(out)
        except DeviceOffline:
            self._write_fail_count.pop(did, None)
            if not self._has_live_local_online(did):
                self._mark_write_offline(did)
            raise
        except TransportError:
            if not self._has_live_local_online(did):
                cnt = self._write_fail_count.get(did, 0) + 1
                if cnt >= 2:
                    self._write_fail_count.pop(did, None)
                    self._mark_write_offline(did)
                else:
                    self._write_fail_count[did] = cnt
            raise
        if any(r.code in (0, 1) for r in res):
            self._write_fail_count.pop(did, None)
        elif res and all(r.code in DEVICE_OFFLINE_CODES for r in res) and not self._has_live_local_online(did):
            self._write_fail_count.pop(did, None)
            self._mark_write_offline(did)
        if _LOG.isEnabledFor(logging.DEBUG):
            _LOG.debug(
                "hub set_props %s n=%d %.0fms res=%s",
                did,
                len(out),
                (time.monotonic() - t0) * 1000.0,
                [(r.key.siid, r.key.piid, r.code, getattr(r.source, "value", r.source)) for r in res],
            )
        sent = {pv.key: pv for pv in out}
        now = time.monotonic()
        if self._write_ts:
            self._prune_write_ts(now)
        for r in res:
            if r.key not in sent:
                continue
            rk = r.key
            if r.code in (0, 1):
                if r.origin == SUPERSEDED_WRITE_ORIGIN:
                    continue
                if write_seq < self._last_write_seq.get(rk, 0):
                    continue
                self._last_write_seq[rk] = write_seq
                self._write_ts[rk] = now
                echoed = r.code == 0 and r.value is not None and r.origin != CLIENT_FILLED_ORIGIN
                val = r.value if echoed else sent[rk].value
                self._unconfirmed_writes[rk] = (now, val)
                self._unconfirmed_by_did.setdefault(rk.did, set()).add(rk)
                self._unconfirmed_indexed_len = len(self._unconfirmed_writes)
                last_dev_ts = self._last_device_ts.get(rk, 0.0)
                if echoed or last_dev_ts < t0:
                    self._store(
                        PropValue(
                            key=rk,
                            value=val,
                            source=r.source,
                            ts=now,
                            origin=r.origin if echoed else CLIENT_FILLED_ORIGIN,
                        ),
                        kind="write",
                    )
        if self._unconfirmed_writes and not (0.0 <= (now - self._last_unconfirmed_sweep_ts) < _UNCONFIRMED_SWEEP_INTERVAL_S):
            self._sweep_unconfirmed(now, _UNCONFIRMED_DEFAULT_MAX_AGE_S)
        if len(self._last_write_seq) > _MAX_TRACKED_PROP_KEYS or len(self._last_device_ts) > _MAX_TRACKED_PROP_KEYS:
            self._prune_prop_tracking()
        return res
    # ------------------------------------------------- push catch-up state

    def has_fresh_confirmed_online(
        self,
        did: str,
        *,
        exclude_source: TransportKind | None = None,
        max_age_s: float = 60.0,
        now: float | None = None,
    ) -> bool:
        """Return True when an independent transport reports *did* freshly confirmed online."""
        rec = self._devices.get(did)
        if rec is None:
            return False
        cur_now = time.monotonic() if now is None else float(now)
        for key, online in rec.availability.items():
            if online is not True:
                continue
            k_src = key[0] if isinstance(key, tuple) else key
            if exclude_source is not None and k_src is exclude_source:
                continue
            if not isinstance(k_src, TransportKind):
                continue
            orig = self._avail_origins.get(key[1]) if isinstance(key, tuple) else None
            if orig is not None and not orig.is_device_confirmed_online(did):
                continue
            seen_ts = rec.availability_state.source_last_seen.get(k_src)
            if seen_ts is not None and (cur_now - seen_ts) <= max_age_s:
                return True
        return False
    def _has_live_local_online(self, did: str, *, max_age_s: float = 90.0) -> bool:
        """Return True when a connected local transport actively confirms *did* is alive."""
        rec = self._devices.get(did)
        if rec is None:
            return False
        cur_now = time.monotonic()
        for key, online in rec.availability.items():
            if online is not True or not isinstance(key, tuple):
                continue
            k_src, oid = key
            if k_src in (TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT):
                continue
            orig = self._all_origins.get(oid)
            if orig is None or not getattr(getattr(orig, "health", None), "connected", True):
                continue
            if k_src is TransportKind.MIIO_LAN:
                dev = (getattr(orig, "_devs", None) or {}).get(did)
                if (
                    dev is not None
                    and getattr(dev, "online", None) is True
                    and float(getattr(dev, "last_seen", 0.0) or 0.0) > 0.0
                    and (cur_now - float(dev.last_seen)) <= max_age_s
                ):
                    return True
                continue
            if k_src is TransportKind.CENTRAL_MIPS:
                c_dev = (getattr(orig, "_devices", None) or {}).get(did)
                if c_dev is not None and getattr(c_dev, "online", None) is not False:
                    return True
            chk = getattr(orig, "is_device_confirmed_online", None)
            if callable(chk) and bool(chk(did)):
                return True
        return False
    def _mark_write_offline(self, did: str) -> None:
        rec = self._devices.get(did)
        if rec is None or rec.info.online is False:
            return
        for k in list(rec.availability):
            rec.availability[k] = False
        now = time.monotonic()
        rec.info.online = False
        rec.availability_state.set_merged_online(False, now)
        rec.control.recompute_roles(rec.availability)
        if self._device_listeners:
            self._emit_device(rec.info, False)
        self.bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, None))
    def mark_recovery_needed(self, did: str) -> None:
        """Mark *did* for a targeted catch-up read after disconnect/offline recovery."""
        if did:
            self._recovery_dirty[did] = time.monotonic()
    def needs_recovery_read(self, did: str) -> bool:
        return did in self._recovery_dirty
    def clear_recovery_needed(self, did: str) -> None:
        self._recovery_dirty.pop(did, None)
    def unconfirmed_write_keys(
        self,
        did: str,
        *,
        grace_s: float = 3.0,
        max_age_s: float = 300.0,
        now: float | None = None,
    ) -> list[PropKey]:
        """Return write keys on *did* that have not received a confirming push or read yet."""
        if not self._unconfirmed_writes:
            return []
        cur_now = time.monotonic() if now is None else float(now)
        uw_len = len(self._unconfirmed_writes)
        if uw_len != self._unconfirmed_indexed_len:
            idx_map: dict[str, set[PropKey]] = {}
            for uk in self._unconfirmed_writes:
                idx_map.setdefault(uk.did, set()).add(uk)
            self._unconfirmed_by_did = idx_map
            self._unconfirmed_indexed_len = uw_len
        if not (0.0 <= (cur_now - self._last_unconfirmed_sweep_ts) < _UNCONFIRMED_SWEEP_INTERVAL_S):
            self._sweep_unconfirmed(cur_now, max_age_s)
        keys_for_did = self._unconfirmed_by_did.get(did)
        if not keys_for_did:
            return []
        out: list[PropKey] = []
        expired: list[PropKey] = []
        for k in tuple(keys_for_did):
            entry = self._unconfirmed_writes.get(k)
            if entry is None:
                keys_for_did.discard(k)
                continue
            age = cur_now - entry[0]
            if age > max_age_s:
                expired.append(k)
            elif age >= grace_s:
                out.append(k)
        if expired:
            for k in expired:
                self._unconfirmed_writes.pop(k, None)
                keys_for_did.discard(k)
            self._unconfirmed_indexed_len = len(self._unconfirmed_writes)
        if not keys_for_did:
            self._unconfirmed_by_did.pop(did, None)
        return out
