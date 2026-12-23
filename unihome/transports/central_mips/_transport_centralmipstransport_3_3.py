# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _CentralMipsTransportSplitMixin3:
    __slots__ = ()

    def _mark_confirmed_online(self, did: str, *, emit: bool = True) -> bool:
        if not did:
            return False
        now = time.monotonic()
        dev = self._devices.get(did)
        was_offline = dev is not None and dev.online is False
        was_confirmed = self.is_device_confirmed_online(did)
        if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = now
        if was_offline and dev is not None:
            dev.online = True
        if was_confirmed and not was_offline:
            return False
        if emit and did not in self._excluded and dev is not None:
            self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, True, self.kind, origin=self))
        return True
    def _publish_devices(self, old: dict[str, DeviceInfo], new: dict[str, DeviceInfo]) -> None:
        devs = list(new.values())
        for d in devs:
            prev = old.get(d.did)
            if d.online is False:
                self._confirmed_online_dids.pop(d.did, None)
            elif prev is not None and prev.online is False and d.online is True:
                self._mark_confirmed_online(d.did, emit=False)
            if d.online is not None and (prev is None or prev.online != d.online):
                self.bus.publish(B.AVAILABILITY, B.AvailEvent(d.did, d.online, self.kind, origin=self))
        for did in old.keys() - new.keys():
            self._confirmed_online_dids.pop(did, None)
            self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, False, self.kind, origin=self))
        self.bus.publish(B.DEVICES, B.DevicesEvent(self.kind, list(devs), origin=self))
    async def set_excluded(self, excluded: Iterable[str]) -> None:
        """Stop MQTT subscriptions for excluded DIDs and re-subscribe newly included ones."""
        self._excluded = normalize_excluded(excluded)
        self._sync_native_prop_diff()
        if self._mqtt is not None and self.connected:
            try:
                await self._sync_subscriptions()
            except (TransportError, MqttError) as exc:
                _LOG.debug("central_mips exclusion sync deferred: %s", exc)
    async def _sync_subscriptions(self) -> None:
        client = self._mqtt
        if client is None:
            return
        # push only for non-excluded devices the hub says it can push for
        want = {
            did for did, d in self._devices.items()
            if did not in self._excluded and _flag_enabled(d.extra.get("pushAvailable"))
        }
        new = [did for did in want if did not in self._subscribed]
        for chunk in chunked(new, max(1, _SUB_CHUNK // 2)):
            filters = []
            for did in chunk:
                filters += [
                    (P.prop_filter(did, local_bus=self._local_bus), P.QOS),
                    (P.event_filter(did, local_bus=self._local_bus), P.QOS),
                ]
            try:
                await client.subscribe(filters)
            except MqttError:
                if len(chunk) <= 1 or client is not self._mqtt:
                    raise
                for did in chunk:
                    per_did = [
                        (P.prop_filter(did, local_bus=self._local_bus), P.QOS),
                        (P.event_filter(did, local_bus=self._local_bus), P.QOS),
                    ]
                    try:
                        await client.subscribe(per_did)
                        self._subscribed.add(did)
                    except MqttError as exc:
                        _LOG.debug("central_mips: skipped rejected push subscription for %s (%s)", did, exc)
                continue
            self._subscribed.update(chunk)
        gone = [did for did in self._subscribed if did not in want]
        for chunk in chunked(gone, max(1, _SUB_CHUNK // 2)):
            filters = []
            for did in chunk:
                filters += [
                    P.prop_filter(did, local_bus=self._local_bus),
                    P.event_filter(did, local_bus=self._local_bus),
                ]
            await client.unsubscribe(filters)
            self._subscribed.difference_update(chunk)
    def has_push(self, did: str) -> bool:
        """Push is live for this device now: link up, its push subscribed, device online.
        A device the hub cannot push for (``pushAvailable: false``) still needs polling."""
        if not self.connected or did not in self._subscribed:
            return False
        dev = self._devices.get(did)
        return dev is not None and dev.online is not False
    def is_local_mips_push(self, did: str) -> bool:
        """True when *did* is actively covered by local MIPS push on this central hub."""
        return self.has_push(did)
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        """Return True if a live MIPS property push for ``(did, siid, piid)`` was observed."""
        if not self.has_push(did):
            return False
        kmap = self._pushed_keys.get(did)
        if not kmap:
            return False
        ts = kmap.get((siid, piid))
        if ts is None:
            return False
        if max_age_s is not None and (time.monotonic() - ts) > float(max_age_s):
            return False
        return True
    def can_reach(self, did: str) -> bool:
        if not self.connected or did in self._excluded:
            return False
        dev = self._devices.get(did)
        # the hub controls a device only when it is online and spec-v2 capable
        return (dev is not None and dev.online is not False
                and _flag_enabled(dev.extra.get("specV2Access")))
    def _record_did_rtts(self, rtt_by_did: dict[str, list[float]]) -> None:
        link_ms = (
            float(self.health.rtt_ms_ewma)
            if self.health.rtt_ms_ewma is not None and not self._rtt_seed
            else None
        )
        for did, samples in rtt_by_did.items():
            med_ms = statistics.median(samples)
            dev_info = self._devices.get(did)
            if link_ms is not None and dev_info is not None and dev_info.parent_did:
                self._last_op_rtt_ms[did] = min(med_ms, link_ms)
            else:
                self._last_op_rtt_ms[did] = med_ms
    # ------------------------------------------------------------------ control
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        for k in keys:
            self._check(k.did)

        rtt_by_did: dict[str, list[float]] = {}
        batch_rids: set[int] = set()
        countable_errs: list[BaseException] = []

        async def one(k: PropKey) -> PropValue | BaseException:
            # Hub protocol fact (docs/central-protocol.md): reads are serialised per device
            lock = self._did_locks.setdefault(k.did, asyncio.Lock())
            is_ble_passive = k.did.startswith("blt.") or k.piid >= 1000
            to = min(self.request_timeout, 1.2) if is_ble_passive else None
            rtt_box: list[float] = []
            try:
                # Acquire device lock first so waiting for a single device does not occupy
                # a hub-wide read slot during full refresh.
                async with lock, self._read_inflight:
                    res = await self._request(
                        P.M_GET, P.get_payload(k.did, k.siid, k.piid, local_bus=self._local_bus),
                        timeout=to, count_error=False, rtt_out=rtt_box,
                        rid_sink=batch_rids,
                    )
            except TransportError as exc:
                if not is_ble_passive:
                    countable_errs.append(exc)
                return exc
            finally:
                if self._devlist_known and k.did not in self._devices and not lock.locked():
                    self._did_locks.pop(k.did, None)
            if not isinstance(res, dict):
                return PropValue(key=k, value=None, code=CODE_NO_RESULT, source=self.kind)
            item = _unwrap_get_item(res, k)
            code = P.result_code(item) if item is not res else 0
            if code == 0:
                code = P.result_code(res)
            if code == 0 and rtt_box:
                rtt_by_did.setdefault(k.did, []).append(rtt_box[0])
            value = item.get("value") if code == 0 and isinstance(item, dict) else None
            return PropValue(key=k, value=value, code=code, source=self.kind)

        try:
            results = await asyncio.gather(*(one(k) for k in keys))
        finally:
            self._drain_stale_pending(batch_rids)
        self._record_did_rtts(rtt_by_did)
        if keys and all(isinstance(r, BaseException) for r in results):
            if countable_errs:
                first_msg = str(countable_errs[0])
                self._record_error(f"{P.M_GET} timeout" if "timed out" in first_msg else first_msg)
            first_err = results[0]
            if isinstance(first_err, BaseException):
                raise TransportError(f"get_props failed: {first_err}") from first_err
            raise TransportError(f"get_props failed: {first_err}")
        out = [
            r if isinstance(r, PropValue)
            else PropValue(key=k, value=None, code=CODE_TIMEOUT, source=self.kind)
            for k, r in zip(keys, results, strict=True)
        ]
        if out and all(o.code in (-4003, -4004) for o in out):
            raise NotSupported("central_mips: property not supported on hub")
        if out and all(o.code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036) for o in out):
            if countable_errs:
                raise TransportError("get_props failed: hub could not reach device") from countable_errs[0]
            raise TransportError("get_props failed: hub could not reach device")
        for pv in out:
            if pv.code == 0:
                self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
                self._invalidate_native_prop(pv.key.did, pv.key.siid, pv.key.piid)
        return out
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        for v in values:
            self._check(v.key.did)
            self._prop_diff.invalidate_key(v.key.did, v.key.siid, v.key.piid)
            self._invalidate_native_prop(v.key.did, v.key.siid, v.key.piid)

        rtt_by_did: dict[str, list[float]] = {}
        batch_rids: set[int] = set()
        errs: list[BaseException] = []

        async def one(v: PropValue) -> PropValue:
            k = v.key
            rtt_box: list[float] = []
            try:
                res = await self._request(
                    P.M_SET,
                    P.set_payload(k.did, k.siid, k.piid, v.value, self._next_rpc_id(),
                                  local_bus=self._local_bus),
                    count_error=False,
                    rtt_out=rtt_box,
                    rid_sink=batch_rids,
                )
            except TransportError as exc:
                errs.append(exc)
                return PropValue(key=k, value=v.value, code=CODE_TIMEOUT, source=self.kind)
            code = _set_code(res, k.did)
            if code == 0 and rtt_box:
                rtt_by_did.setdefault(k.did, []).append(rtt_box[0])
            return PropValue(key=k, value=v.value, code=code, source=self.kind)

        try:
            out = list(await asyncio.gather(*(one(v) for v in values)))
        finally:
            self._drain_stale_pending(batch_rids)
        if values and len(errs) == len(values):
            first_msg = str(errs[0])
            self._record_error(f"{P.M_SET} timeout" if "timed out" in first_msg else first_msg)
        self._record_did_rtts(rtt_by_did)
        if out and all(o.code in (-4003, -4004) for o in out):
            raise NotSupported("central_mips: device not bound to hub")
        if out and all(o.code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036) for o in out):
            all_offline_codes = all(o.code in (-704042011, -704083036) for o in out)
            for did in {o.key.did for o in out}:
                self._confirmed_online_dids.pop(did, None)
                if all_offline_codes:
                    dev = self._devices.get(did)
                    if dev is not None:
                        dev.online = False
                    if did not in self._excluded:
                        self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, False, self.kind, origin=self))
            if errs:
                ambig = next((e for e in errs if isinstance(e, AmbiguousTransportError)), None)
                cause = ambig or errs[0]
                msg = str(cause)
                is_to = "timeout" in msg.lower() or "timed out" in msg.lower()
                if ambig is not None:
                    raise AmbiguousTransportError(
                        f"set_props {'timed out' if is_to else 'failed'}: {msg}"
                    ) from cause
                if is_to:
                    raise TransportError(f"set_props timed out: {msg}") from cause
                raise TransportError(f"set_props failed: {msg}") from cause
            raise TransportError("set_props timed out: hub could not reach device")
        for pv in out:
            if pv.code in (0, 1):
                self._mark_confirmed_online(pv.key.did)
        return out
    async def call_action(self, call: ActionCall) -> dict:
        self._check(call.did)
        dev = self._devices.get(call.did)
        if dev is not None and any(isinstance(p, str) for p in call.params):
            model_low = str(dev.model or "").strip().lower()
            if ".wifispeaker." in model_low or model_low.startswith("xiaomi.wifispeaker"):
                # Speaker TTS / NLP text directives depend on Xiaomi Cloud MiBrain synthesis;
                # local Central Hub MIPS action either returns a silent no-op or times out (-10006).
                raise NotSupported("central_mips: speaker text action requires cloud MiBrain")
        res = await self._request(
            P.M_RPC,
            P.action_payload(call.did, call.siid, call.aiid, list(call.params),
                             self._next_rpc_id(), local_bus=self._local_bus),
        )
        if isinstance(res, dict) and isinstance(res.get("result"), dict) and "code" in res["result"]:
            body = dict(res["result"])
            if body.get("code") == 0:
                self._mark_confirmed_online(call.did)
            return body
        if isinstance(res, dict) and isinstance(res.get("error"), dict):
            err = dict(res["error"])
            err.setdefault("code", CODE_NO_RESULT)
            return err
        return {"code": CODE_NO_RESULT, "message": "invalid result"}
    # ------------------------------------------------------------------ scenes
    async def list_scenes(self) -> list[Any]:
        """Hub-local scenes (Mijia action groups)."""
        res = await self._request(P.M_SCENES, {})
        if not isinstance(res, dict) or "result" not in res:
            raise TransportError("getMijiaActionGroupList: invalid result")
        return res["result"] if isinstance(res["result"], list) else []
    async def run_scene(self, scene_id: str) -> dict:
        res = await self._request(P.M_SCENE_RUN, P.scene_run_payload(scene_id))
        if isinstance(res, dict):
            for k in ("result", "error"):
                if k in res:
                    body = res[k]
                    return dict(body) if isinstance(body, dict) else {"code": 0, "result": body}
        return {"code": CODE_NO_RESULT, "message": "invalid result"}
    def _on_bus_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue) and pv.code == 0 and pv.source is not self.kind:
            self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
            self._invalidate_native_prop(pv.key.did, pv.key.siid, pv.key.piid)
    # ------------------------------------------------------------------ push
    def _on_message(self, topic: str, payload: bytes) -> None:
        if self._topic_cid != self.client_id:
            self._update_topic_cache()
        if topic == self._reply_topic:
            rep = P.decode_reply(payload)
            if rep is None:
                return
            fut = self._pending.pop(rep[0], None)
            if fut is not None and not fut.done():
                fut.set_result(rep[1])
            return
        if topic in self._devlist_topics:
            dids = P.parse_devlist_change(payload)
            if dids:
                self._schedule_refresh(dids)
            return
        for n in P.parse_notifies(self.client_id, topic, payload, local_bus=self._local_bus):
            if n.did in self._excluded:
                continue
            if n.kind == "property":
                raw_code = n.body.get("code")
                if is_strict_int(raw_code) and raw_code != 0:
                    continue
                kmap = self._pushed_keys.setdefault(n.did, {})
                if len(kmap) >= 128 and (n.siid, n.iid) not in kmap:
                    kmap.pop(next(iter(kmap)), None)
                kmap[(n.siid, n.iid)] = time.monotonic()
                val = n.body["value"]
                dev = self._devices.get(n.did)
                if not should_emit_prop(
                    self._prop_diff,
                    n.did,
                    n.siid,
                    n.iid,
                    val,
                    model=dev.model if dev is not None else None,
                    allow_none=True,
                ):
                    continue
                self.bus.publish(B.PROP, PropValue(key=PropKey(n.did, n.siid, n.iid),
                                                   value=val, source=self.kind))
                self._mark_confirmed_online(n.did)
            else:
                args = n.body.get("arguments", [])
                self.bus.publish(B.EVENT, Event(did=n.did, siid=n.siid, eiid=n.iid,
                                                args=args if isinstance(args, list) else [],
                                                source=self.kind))
                self._mark_confirmed_online(n.did)
    def _schedule_refresh(self, dids: list[str]) -> None:
        self._changed.update(dids)
        if self._refresh_task is not None and not self._refresh_task.done():
            return

        async def run() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts
            fails = 0
            while self._changed and not self._stopping:
                batch, self._changed = sorted(self._changed), set()
                try:
                    await self._refresh_changed(batch)
                    fails = 0
                except (TransportError, MqttError, TimeoutError, OSError) as exc:
                    if not self.connected:
                        # the reconnect reads the whole list (and subscribes) anyway
                        self._changed.clear()
                        return
                    # keep the change: a device added now would otherwise stay unsubscribed
                    # (no push, never polled) until the next reconnect
                    self._changed.update(batch)
                    fails += 1
                    if fails == 1:
                        _LOG.debug("central_mips device list refresh failed: %s", exc)
                    else:
                        _LOG.debug("central_mips device list refresh failed (%d): %s", fails, exc)
                    await asyncio.sleep(capped_doubling(_REFRESH_RETRY_MIN, _REFRESH_RETRY_MAX, fails - 1))

        rtask = asyncio.get_running_loop().create_task(run(), name="central-mips-devlist-refresh")
        self._refresh_task = rtask

        def _on_refresh_done(t: asyncio.Task[None]) -> None:
            if self._refresh_task is t:
                self._refresh_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    exc = t.exception()
                    if exc is not None:
                        _LOG.debug("central_mips device list refresh task failed: %s", exc)

        rtask.add_done_callback(_on_refresh_done)
