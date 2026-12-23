# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaierLanTransportSplitMixin1:
    __slots__ = ()

    def _profile_for_dev(self, dev: _HaierDev) -> HaierProfile:
        return self._profiles.get(dev.info.did) or profile_for(dev.cfg.model)
    def _is_lhpa200(self, dev: _HaierDev) -> bool:
        return self._profile_for_dev(dev).model == "LHPA200-1.0HU1"
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return any(d.session is not None for d in self._devs.values()) or (
            self._cloud_ws is not None and self._cloud_ws.connected
        )
    def has_push(self, did: str) -> bool:
        dev = self._devs.get(did)
        if not self._started or dev is None:
            return False
        return bool(
            (dev.session is not None and dev.session.connected)
            or (self._cloud_ws is not None and self._cloud_ws.connected)
        )
    def _publish_attr(self, dev: _HaierDev, attr: str, value: Any) -> None:
        hit = profile_key_index(self._profile_for_dev(dev)).get(attr)
        if hit is not None:
            self.bus.publish(
                PROP,
                PropValue(key=PropKey(dev.info.did, 2, hit[0]), value=value, code=0, source=self.kind),
            )
    def _sync_paired_attrs(
        self, dev: _HaierDev, attr_name: str, value: Any, *, publish: bool
    ) -> None:
        prof = self._profile_for_dev(dev)
        hit = profile_key_index(prof).get(attr_name)
        spec = hit[1] if hit is not None else None
        if spec is None or not spec.cloud_key:
            return
        for sib in cloud_attr_index(prof).get(spec.cloud_key, ()):
            if sib.key == attr_name:
                continue
            if sib.key == "mode" and attr_name == "dual_heater":
                sval: Any = "dual_heat" if bool(value) else "heat_pump"
            elif sib.key == "dual_heater" and attr_name == "mode":
                sval = _is_dual_heat_value("mode", value)
            else:
                sval = value
            dev.attrs[sib.key] = sval
            if publish:
                self._publish_attr(dev, sib.key, sval)
    def _spawn_bg_task(self, coro: Any) -> None:
        spawn_bg_task(self._bg_tasks, coro)
    def _publish_and_sync_prop(
        self, dev: _HaierDev, key: PropKey, attr_name: str, val: Any
    ) -> PropValue:
        pv = PropValue(key=key, value=val, code=0, source=self.kind)
        self.bus.publish(PROP, pv)
        self._sync_paired_attrs(dev, attr_name, val, publish=True)
        return pv
    @staticmethod
    async def _drain_tasks(task_set: set[asyncio.Task[Any]]) -> None:
        tasks = list(task_set)
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        task_set.clear()
    def _set_dev_online(self, dev: _HaierDev, online: bool) -> None:
        if dev.online is not online:
            dev.online = online
            self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, online, self.kind, origin=self))
    def _mark_health_connected(self, *, now: float | None = None) -> None:
        if now is not None:
            self.health.last_ok = now
        self.health.connected = True
        self.health.state = "connected"
        self.health.last_error = ""
        self.health.last_error_type = ""
    def _reset_dual_heater_state(self, dev: _HaierDev) -> None:
        dev.pending.pop("dual_heater", None)
        dev.pending.pop("mode", None)
        dev.attrs["dual_heater"] = False
        dev.attrs["mode"] = "heat_pump"
        self._publish_attr(dev, "dual_heater", False)
        self._publish_attr(dev, "mode", "heat_pump")
    def _schedule_lock_enforce(self, dev: _HaierDev) -> None:
        spawn_bg_task(self._enforce_tasks, self._enforce_dual_heater_off(dev))
    async def _send_dual_heater_off_locked(self, dev: _HaierDev) -> None:
        cloud_id = dev.cfg.mac or dev.info.did.removeprefix("haier:")
        sent = False
        if dev.session is not None:
            try:
                attrs = await dev.session.send_command("dual_heater", False, timeout=dev.cfg.timeout)
                if isinstance(attrs, Mapping):
                    dev.attrs.update(attrs)
                sent = True
            except Exception:
                sent = False
        else:
            eff_proto = (dev.resolved_proto or dev.cfg.protocol).strip().lower()
            if eff_proto == "uss" or (dev.cfg.key and dev.cfg.host and eff_proto != "uhome_json"):
                try:
                    attrs, _kv = await uss_set_property(
                        dev.cfg.host,
                        dev.cfg.mac,
                        dev.cfg.key,
                        "dual_heater",
                        False,
                        port=dev.cfg.port,
                        timeout=dev.cfg.timeout,
                        model=dev.cfg.model,
                    )
                    dev.attrs.update(attrs)
                    sent = True
                except Exception:
                    sent = False
            elif dev.cfg.host and eff_proto == "uhome_json":
                client, reusable = await self._acquire_lan_client_locked(dev)
                try:
                    await client.set_property("dual_heater", False)
                    sent = True
                except Exception:
                    if reusable:
                        await self._drop_json_client_locked(dev)
                    sent = False
                finally:
                    if not reusable:
                        with contextlib.suppress(Exception):
                            await client.close()
        if not sent and self._cloud_ws is not None and self._cloud_ws.connected:
            with contextlib.suppress(Exception):
                await self._cloud_ws.send_command(cloud_id, {"dualHeaterMode": False})
        self._reset_dual_heater_state(dev)
    async def _enforce_dual_heater_off(self, dev: _HaierDev) -> None:
        if not self._started or not dev.cfg.dual_heater_lock:
            return
        async with dev.lock:
            if not self._started or not dev.cfg.dual_heater_lock:
                return
            with contextlib.suppress(Exception):
                await self._send_dual_heater_off_locked(dev)
    def _expire(self, dev: _HaierDev) -> None:
        dev.timer = None
        now = self._clock()
        expired = [k for k, (_, until) in dev.pending.items() if now >= until]
        for k in expired:
            pending_val, _ = dev.pending.pop(k)
            if k in dev.attrs and dev.attrs[k] != pending_val:
                self._publish_attr(dev, k, dev.attrs[k])
        self._arm(dev)
    def _arm(self, dev: _HaierDev) -> None:
        if dev.timer is not None or not dev.pending:
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            soonest = min(until for _, until in dev.pending.values())
            delay = max(0.0, soonest - self._clock())
            dev.timer = loop.call_at(loop.time() + delay, self._expire, dev)
    def _apply_attr_updates(
        self, dev: _HaierDev, attrs: Mapping[str, Any], *, now: float, publish: bool = True
    ) -> None:
        incoming = {k: v for k, v in attrs.items() if k != "dual_heater_lock"}
        if self._is_lhpa200(dev):
            if "dual_heater" in incoming and "mode" not in incoming:
                incoming["mode"] = "dual_heat" if bool(incoming["dual_heater"]) else "heat_pump"
            elif "mode" in incoming and "dual_heater" not in incoming:
                incoming["dual_heater"] = _is_dual_heat_value("mode", incoming["mode"])
        for attr, val in incoming.items():
            p = dev.pending.get(attr)
            old_shown = p[0] if p is not None else dev.attrs.get(attr)
            dev.attrs[attr] = val
            if p is not None:
                if p[0] == val or now >= p[1]:
                    del dev.pending[attr]
                else:
                    continue
            if publish and (val != old_shown or old_shown is None):
                self._publish_attr(dev, attr, val)
        if not dev.pending and dev.timer is not None:
            dev.timer.cancel()
            dev.timer = None
        if dev.cfg.dual_heater_lock and (
            bool(incoming.get("dual_heater")) or incoming.get("mode") == "dual_heat"
        ):
            last = self._lock_enforce_at.get(dev.info.did, -1e9)
            if now - last >= _LOCK_DEBOUNCE_S:
                self._lock_enforce_at[dev.info.did] = now
                self._schedule_lock_enforce(dev)
    def _on_session_status(self, dev: _HaierDev, attrs: dict[str, Any], _ft: int) -> None:
        now = self._clock()
        self._mark_health_connected(now=now)
        if dev.online is not True:
            self._set_dev_online(dev, True)
            if "dual_heater_lock" in dev.attrs:
                self._publish_attr(dev, "dual_heater_lock", bool(dev.attrs["dual_heater_lock"]))
        self._apply_attr_updates(dev, attrs, now=now)
    def _on_session_state(self, dev: _HaierDev, up: bool, err: Exception | None) -> None:
        if up:
            self._mark_health_connected()
            self._set_dev_online(dev, True)
            return
        if err is not None:
            self._set_dev_online(dev, False)
            self._record_error(err)
        if not self._started:
            return
        any_up = any(
            (d.session.connected if d.session is not None else True)
            for d in self._devs.values()
        ) or (self._cloud_ws is not None and self._cloud_ws.connected)
        self.health.connected = any_up
        self.health.state = "connected" if any_up else "reconnecting"
        if not any_up:
            self._rtt_spike_pending = False
    def _dev_for_cloud_id(self, cloud_did: str) -> _HaierDev | None:
        return self._by_cloud_id.get(norm_mac_compact(cloud_did))
    async def _drop_json_client_locked(self, dev: _HaierDev) -> None:
        client, dev.json_client = dev.json_client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()
    async def _acquire_lan_client_locked(self, dev: _HaierDev) -> tuple[HaierLanClient, bool]:
        """Return ``(connected_client, is_reusable)``, reusing ``dev.json_client`` for ``uhome_json``."""
        client = dev.json_client
        if client is not None:
            if client._proto == "uhome_json" and client._writer is not None:
                return client, True
            await self._drop_json_client_locked(dev)
        client = _client_for_dev(dev)
        await client.connect()
        if client._proto == "uhome_json":
            dev.json_client = client
            return client, True
        return client, False
    def _note_resolved_client(self, dev: _HaierDev, client: HaierLanClient) -> None:
        if client._proto:
            dev.resolved_proto = client._proto
        if client._resolved_mac and not dev.cfg.mac:
            dev.cfg.mac = client._resolved_mac
            cid = norm_mac_compact(dev.cfg.mac)
            if cid:
                self._by_cloud_id.setdefault(cid, dev)
    def _on_cloud_schema(self, cloud_did: str, raw_attrs: list[dict[str, Any]]) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None or not raw_attrs:
            return
        if not any("valueRange" in a or "desc" in a for a in raw_attrs if isinstance(a, Mapping)):
            return
        prev_prof = self._profile_for_dev(dev)
        healed_model = False
        if dev.cfg.model == "LHPA200-1.0HU1" and not is_lhpa200_digital_model(
            raw_attrs, dev.info.name or ""
        ):
            clean_id = _clean_haier_id(cloud_did)
            dev.cfg.model = f"haier-{clean_id[-6:].lower()}" if clean_id else "haier-appliance"
            healed_model = True
        elif dev.cfg.model == "LHPA200-1.0HU1":
            return
        schema_attrs = [
            {k: v for k, v in a.items() if k not in _VOLATILE_DM_KEYS}
            for a in raw_attrs
            if isinstance(a, Mapping)
        ]
        dm_sig = hashlib.sha256(
            json.dumps(schema_attrs, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).digest()[:16]
        if not healed_model and dev.info.did in self._profiles and self._last_dm_sig.get(dev.info.did) == dm_sig:
            return
        prof = profile_from_digital_model(dev.cfg.model, dev.info.name or dev.cfg.model, schema_attrs)
        cached_fn = getattr(self._spec_loader, "cached", None)
        cached_spec = cached_fn(prof.urn) if callable(cached_fn) else None
        cached_prop_cnt = (
            len(cached_spec.services[2].properties)
            if (cached_spec is not None and 2 in getattr(cached_spec, "services", ()))
            else -1
        )
        schema_changed = (
            prev_prof.attrs != prof.attrs
            or prev_prof.actions != prof.actions
            or (cached_spec is not None and cached_prop_cnt != len(prof.attrs))
        )
        if (
            not healed_model
            and dev.info.did in self._profiles
            and not schema_changed
        ):
            self._last_dm_sig[dev.info.did] = dm_sig
            return
        register_profile(prof)
        self._profiles[dev.info.did] = prof
        self._last_dm_sig[dev.info.did] = dm_sig
        if dev.session is not None:
            dev.session.model = dev.cfg.model
            dev.session.category = prof.category
        if prof.category != "water_heater":
            for stale_k in ("tank_temp", "coil_temp", "dual_heater", "defrost", "heating", "odd_hot_water"):
                dev.attrs.pop(stale_k, None)
                dev.pending.pop(stale_k, None)
        changed = schema_changed or dev.info.urn != prof.urn or dev.info.model != dev.cfg.model
        dev.info = replace(dev.info, model=dev.cfg.model, urn=prof.urn)
        _prime_spec(self._spec_loader, prof, overwrite=True)
        if callable(self._persist):
            if healed_model:
                res = self._persist("haier_models", {dev.info.did: dev.cfg.model})
                if inspect.isawaitable(res):
                    self._spawn_bg_task(res)
            dm_res = self._persist(
                "haier_digital_model",
                {
                    "did": dev.info.did,
                    "model": dev.cfg.model,
                    "title": dev.info.name or dev.cfg.model,
                    "attrs": schema_attrs,
                    "schema_changed": schema_changed,
                },
            )
            if inspect.isawaitable(dm_res):
                self._spawn_bg_task(dm_res)
        if changed:
            self.bus.publish(DEVICES, DevicesEvent(self.kind, [dev.info], origin=self))
    def _on_cloud_attrs(self, cloud_did: str, raw_attrs: Mapping[str, Any]) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None:
            return
        now = self._clock()
        self.health.last_ok = now
        if not self.health.connected:
            self.health.connected = True
            self.health.state = "connected"
        lan_up = dev.session is not None and dev.session.connected
        prof = self._profile_for_dev(dev)
        is_lhpa200 = prof.model == "LHPA200-1.0HU1"
        by_cloud = cloud_attr_index(prof)
        mapped: dict[str, Any] = {}
        for ckey, raw_val in raw_attrs.items():
            specs = by_cloud.get(ckey)
            if not specs:
                continue
            for spec in specs:
                if lan_up and is_lhpa200 and spec.key in _USS_NATIVE_ATTRS and spec.key in dev.attrs:
                    continue
                val = decode_cloud_value(spec, raw_val)
                if val is not None:
                    mapped[spec.key] = val
        if "targetTemperature" in raw_attrs and "scourTargetTemp" not in raw_attrs:
            for scour_spec in by_cloud.get("scourTargetTemp") or ():
                scour_val = decode_cloud_value(scour_spec, raw_attrs["targetTemperature"])
                if scour_val is not None:
                    mapped.setdefault(scour_spec.key, scour_val)
        if mapped:
            self._apply_attr_updates(dev, mapped, now=now)
    def _on_cloud_online(self, cloud_did: str, online: bool) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None:
            return
        self._cloud_online[dev.info.did] = online
        if dev.session is None or not dev.session.connected:
            if online and not self.health.connected:
                self.health.connected = True
                self.health.state = "connected"
            self._set_dev_online(dev, online)
    def _on_session_rtt(self, rtt_ms: float) -> None:
        sample, self._rtt_spike_pending = clamp_rtt_spike(
            self.health.rtt_ms_ewma,
            rtt_ms,
            self._rtt_spike_pending,
        )
        self._record_rtt(sample, alpha=0.3, preserve_existing=False, clock=self._clock)
    async def _refresh_key_for(self, dev: _HaierDev, device_id: str) -> tuple[str, int | None] | None:
        refresher = self._key_refresher
        if refresher is None:
            return None
        res = refresher(device_id or dev.cfg.mac or dev.cfg.host)
        if asyncio.iscoroutine(res):
            res = await res
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], str) and res[0].strip():
            dev.cfg.key = res[0].strip()
            dev.cfg.localkey_version = res[1]
            return dev.cfg.key, dev.cfg.localkey_version
        return None
    def hot_update_key(self, device_id_or_host: str, key: str, version: int | None = None) -> bool:
        """Apply a fresh ``localKey`` to a matching live Haier device session immediately."""
        raw_want = str(device_id_or_host or "").strip().upper()
        want_id = norm_mac_compact(raw_want)
        for dev in self._devs.values():
            mac_u = norm_mac_compact(dev.cfg.mac or "")
            if (want_id and want_id == mac_u) or raw_want in (
                dev.cfg.host.strip().upper(),
                dev.info.did.upper(),
            ):
                dev.cfg.key = key
                dev.cfg.localkey_version = version
                if dev.json_client is not None:
                    dev.json_client.cfg.key = key
                    dev.json_client._aes_key = derive_aes_key(key)
                if dev.session is not None:
                    key_changed = key != dev.session.local_key or version != dev.session.expected_version
                    dev.session.local_key = key
                    dev.session.expected_version = version
                    if key_changed and dev.session.connected:
                        try:
                            asyncio.get_running_loop()
                        except RuntimeError:
                            pass
                        else:
                            self._spawn_bg_task(dev.session.request_reconnect())
                return True
        return False
    async def send_raw_attrs(self, did: str, attrs: Mapping[str, Any]) -> list[PropValue]:
        """Map raw Haier attribute key/value writes onto the device profile."""
        dev = self._devs.get(did)
        if dev is None:
            raise NotSupported(f"haier: unknown device {did}")
        by_key = profile_key_index(self._profile_for_dev(dev))
        pairs: list[tuple[PropKey, Any]] = []
        for k, v in attrs.items():
            hit = by_key.get(str(k))
            if hit is None:
                raise NotSupported(f"haier attribute not mapped: {k}")
            pairs.append((PropKey(did, 2, hit[0]), v))
        return await self.set_props(pairs)
    async def start(self) -> None:
        self._started = True
        has_sessions = False
        for dev in self._devs.values():
            _prime_spec(self._spec_loader, self._profile_for_dev(dev))
            if _should_use_persistent_uss(dev.cfg, has_refresher=self._key_refresher is not None):
                has_sessions = True
                if dev.session is None:
                    dev.session = HaierUssSession(
                        dev.cfg.host,
                        dev.cfg.mac,
                        dev.cfg.key,
                        port=dev.cfg.port,
                        timeout=dev.cfg.timeout,
                        keepalive_s=self._keepalive_s,
                        expected_version=dev.cfg.localkey_version,
                        model=dev.cfg.model,
                        category=self._profile_for_dev(dev).category,
                        on_status=lambda attrs, ft, d=dev: self._on_session_status(d, attrs, ft),
                        on_state=lambda up, err, d=dev: self._on_session_state(d, up, err),
                        on_rtt=self._on_session_rtt,
                        on_key_refresh=lambda did, d=dev: self._refresh_key_for(d, did),
                        clock=self._clock,
                    )
                dev.session.start()
        if self._cloud_bridge is not None and self._devs and self._cloud_ws is None:
            cloud_dids = [
                (d.cfg.mac or d.info.did.removeprefix("haier:"))
                for d in self._devs.values()
                if d.cfg.mac or d.info.did.startswith("haier:")
            ]
            if cloud_dids:
                self._cloud_ws = HaierCloudWsSession(
                    self._cloud_bridge,
                    cloud_dids,
                    on_attrs=self._on_cloud_attrs,
                    on_schema=self._on_cloud_schema,
                    on_online=self._on_cloud_online,
                    on_creds_updated=self._on_creds_updated,
                )
                self._cloud_ws.start()
        self.health.state = "connecting" if has_sessions else ("connected" if self._devs else "idle")
        self.health.connected = bool(self._devs) and not has_sessions
        if self._devs:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devs.values()], origin=self),
            )
    async def stop(self) -> None:
        self._started = False
        await self._drain_tasks(self._enforce_tasks)
        await self._drain_tasks(self._bg_tasks)
        cws, self._cloud_ws = self._cloud_ws, None
        stop_fn = getattr(cws, "stop", None)
        if callable(stop_fn):
            await stop_fn()
        self._cloud_online.clear()
        self._last_op_rtt_ms.clear()
        self._rtt_spike_pending = False
        self._last_dm_sig.clear()
        for dev in self._devs.values():
            if dev.timer is not None:
                dev.timer.cancel()
                dev.timer = None
            dev.pending.clear()
            if dev.json_client is not None:
                with contextlib.suppress(Exception):
                    await dev.json_client.close()
                dev.json_client = None
            if dev.session is not None:
                await dev.session.stop()
                dev.session = None
        self.health.state = "disabled"
        self.health.connected = False
    async def ping(self, did: str | None = None) -> float:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        if did is not None and did not in self._devs:
            raise NotSupported(f"haier: unknown device {did}")
        devs = [self._devs[did]] if did is not None else list(self._devs.values())
        for dev in devs:
            if dev.session is not None and dev.session.connected:
                probe_fn = getattr(dev.session, "_probe_heartbeat_warm", None)
                rtt = (
                    await probe_fn(record_rtt=True)
                    if callable(probe_fn)
                    else await dev.session.probe_heartbeat(timeout_s=min(dev.cfg.timeout, 1.5))
                )
                if rtt is not None:
                    return float(rtt)
                if dev.session.last_rtt_ms is not None:
                    return float(dev.session.last_rtt_ms)
        return float(self.health.rtt_ms_ewma or 0.0)
    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devs.values()]
    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devs
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        keys_list = list(keys)
        by_did: dict[str, dict[str, Any]] = {}
        now = self._clock()
        for did in {k.did for k in keys_list}:
            dev = self._devs.get(did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {did}")
            if dev.session is not None:
                if not dev.attrs and not dev.session.connected and not self._cloud_online.get(did):
                    try:
                        await dev.session.wait_ready(timeout=dev.cfg.timeout)
                    except Exception as err:
                        self._record_error(err)
                        raise TransportError(str(err) or type(err).__name__) from err
                if not dev.session.connected and not dev.attrs:
                    raise TransportError("haier uSS session not connected")
                link_rtt = (
                    self.health.rtt_ms_ewma
                    if self.health.rtt_ms_ewma is not None
                    else getattr(dev.session, "last_rtt_ms", None)
                )
                if isinstance(link_rtt, (int, float)) and link_rtt > 0.0:
                    self._last_op_rtt_ms[did] = float(link_rtt)
                merged = dict(dev.attrs)
                for attr, (val, until) in list(dev.pending.items()):
                    if now < until:
                        merged[attr] = val
                    else:
                        dev.pending.pop(attr, None)
                by_did[did] = merged
                continue
            async with dev.lock:
                client: HaierLanClient | None = None
                reusable = False
                try:
                    t0 = self._clock()
                    was_cached = dev.json_client is not None and dev.json_client._writer is not None
                    client, reusable = await self._acquire_lan_client_locked(dev)
                    try:
                        attrs = await client.get_status()
                    except Exception:
                        if not (reusable and was_cached):
                            raise
                        await self._drop_json_client_locked(dev)
                        t0 = self._clock()
                        client, reusable = await self._acquire_lan_client_locked(dev)
                        attrs = await client.get_status()
                    self._note_resolved_client(dev, client)
                    wire_ms = max(0.0, (self._clock() - t0) * 1000.0)
                    self._last_op_rtt_ms[did] = wire_ms
                    self._record_rtt(
                        wire_ms,
                        alpha=0.3,
                        preserve_existing=False,
                        clock=self._clock,
                    )
                    if "dual_heater_lock" in profile_key_index(self._profile_for_dev(dev)):
                        dev.attrs["dual_heater_lock"] = bool(dev.cfg.dual_heater_lock)
                    self._apply_attr_updates(dev, attrs, now=self._clock(), publish=False)
                    by_did[did] = dict(dev.attrs)
                    self._set_dev_online(dev, True)
                except Exception as err:
                    if reusable:
                        await self._drop_json_client_locked(dev)
                    self._set_dev_online(dev, False)
                    self._record_error(err)
                    raise TransportError(str(err)) from err
                finally:
                    if client is not None and not reusable:
                        await client.close()

        out: list[PropValue] = []
        for k in keys_list:
            dev = self._devs[k.did]
            prof = self._profile_for_dev(dev)
            idx = k.piid - 1
            val = None
            if k.siid in (1, 2) and 0 <= idx < len(prof.attrs):
                val = by_did[k.did].get(prof.attrs[idx].key)
            pv = PropValue(key=k, value=val, code=0, source=self.kind)
            out.append(pv)
        return out
