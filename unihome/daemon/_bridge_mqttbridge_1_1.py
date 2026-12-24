# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'bridge' == '__init__' else _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MqttBridgeSplitMixin1:
    __slots__ = ()

    # ---- lifecycle --------------------------------------------------------
    def bind(self, mqtt: MqttClient) -> None:
        self.mqtt = mqtt
    def attach(self) -> None:
        """Wire handlers. Call before ``mqtt.start()`` so filters are subscribed on connect."""
        b = self._base
        for flt in (f"{b}/+/+/set", f"{b}/+/+/+/set", f"{b}/+/+/press"):
            self.mqtt.subscribe_handler(flt, self._on_command)
        self.mqtt.subscribe_handler(f"{self._prefix}/status", self._on_ha_status)
        self._unsubs += [
            self.bus.subscribe(busmod.PROP, self._on_prop),
            self.bus.subscribe(busmod.AVAILABILITY, self._on_avail),
            self.bus.subscribe(busmod.DEVICES, lambda _p: self.request_sync()),
        ]
        self._started = True
    async def on_connect(self) -> None:
        """Called by the MQTT client after each (re)connect."""
        await self.mqtt.publish(self.status_topic, "online", qos=1, retain=True)
        self._last.clear()
        self._disc.clear()
        self._synced_sig.clear()
        await self.sync(force_refresh=True)
        if self._pending and (self._flusher is None or self._flusher.done()):
            self._flusher = asyncio.get_running_loop().create_task(self._flush_states())
    async def stop(self) -> None:
        self._started = False
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        tasks = [
            t for t in (self._sync_task, self._ha_status_task, self._flusher, *self._bg, *self._cmd_workers.values()) if t
        ]
        for t in tasks:
            if not t.done():
                t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._sync_task = None
        self._ha_status_task = None
        self._reset_on_next_sync = False
        self._flusher = None
        self._bg.clear()
        self._cmd_workers.clear()
        self._cmd_queues.clear()
        self._drop_warn_at.clear()
        self._pending.clear()
        # a clean DISCONNECT suppresses the will, so say goodbye ourselves
        if self.mqtt is not None:
            await self.mqtt.publish(self.status_topic, "offline", qos=1, retain=True)
    # ---- topics -----------------------------------------------------------
    def _t(self, did: str, *parts: str) -> str:
        return "/".join((self._base, self._tdid[did], *parts))
    def _assign_tdid(self, did: str) -> bool:
        if did in self._tdid:
            return True
        if len(self._tdid_reverse) != len(self._tdid):
            self._tdid_reverse = set(self._tdid.values())
        cand = safe_id(did)
        if cand in self._tdid_reverse:
            _LOG.error("device id collision after sanitising %r; device skipped", did)
            return False
        self._tdid[did] = cand
        self._tdid_reverse.add(cand)
        return True
    # ---- sync devices -----------------------------------------------------
    def request_sync(self) -> None:
        if not self._started or self._sync_task and not self._sync_task.done():
            return

        async def _later() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts of DEVICES events
            await self.sync()

        self._sync_task = asyncio.create_task(_later())
    def _spec_for(self, did: str) -> DeviceSpec | None:
        for obj in (self.hub, getattr(self.hub, "hub", None)):
            if obj is None:
                continue
            fn = optional(obj, "spec_for")
            if fn is not None:
                try:
                    spec = fn(did)
                    if spec is not None:
                        return spec
                except Exception:
                    pass
        return None
    async def _resolve_entities(self, dev: DeviceInfo, ov: DeviceOverride | None) -> list[EntitySpec | _RichEntity]:
        dev_spec = self._spec_for(dev.did)
        raw: Iterable[Any] = ()
        if ov and ov.entities:
            raw = ov.entities
        else:
            fn = optional(self.hub, "entities_for")
            if fn is not None:
                try:
                    raw = fn(dev) or ()
                except Exception:
                    _LOG.exception("entities_for failed for %s", dev.did)
            else:
                for obj in (self.hub, getattr(self.hub, "hub", None)):
                    efn = optional(obj, "entities") if obj is not None else None
                    if efn is not None:
                        try:
                            raw = await efn(dev.did) or ()
                            if dev_spec is None:
                                dev_spec = self._spec_for(dev.did)
                        except Exception:
                            _LOG.exception("entities() failed for %s", dev.did)
                        break
        out: list[EntitySpec | _RichEntity] = []
        seen: set[str] = set()
        for r in raw:
            try:
                spec = _coerce_any_entity(r, dev_spec)
            except EntityError as exc:
                _LOG.warning("device %s: bad entity skipped: %s", dev.did, exc)
                continue
            if spec.object_id in seen:
                _LOG.warning("device %s: duplicate object_id %s skipped", dev.did, spec.object_id)
                continue
            seen.add(spec.object_id)
            out.append(spec)
        return out
    @staticmethod
    def _dev_sync_sig(dev: DeviceInfo, ov: DeviceOverride | None, spec: DeviceSpec | None) -> tuple[Any, ...]:
        extra = getattr(dev, "extra", None)
        extra_sig = (
            tuple(sorted((str(k), repr(v)) for k, v in extra.items()))
            if isinstance(extra, Mapping)
            else ()
        )
        ov_sig = (
            None
            if ov is None
            else (
                ov.name,
                ov.room,
                ov.ignore,
                repr(ov.entities) if ov.entities else "",
            )
        )
        return (
            dev.name,
            dev.model,
            getattr(dev, "urn", None),
            getattr(dev, "protocol", None),
            getattr(dev, "ip", None),
            getattr(dev, "mac", None),
            getattr(dev, "parent_did", None),
            extra_sig,
            ov_sig,
            id(spec) if spec is not None else 0,
        )
    async def sync(self, force_refresh: bool = False) -> None:
        async with self._sync_lock:
            try:
                devices = await self.hub.list_devices()
            except Exception:
                _LOG.exception("list_devices failed")
                return
            if self._reset_on_next_sync:
                self._reset_on_next_sync = False
                self._last.clear()
                self._disc.clear()
                self._synced_sig.clear()
            overrides = self.cfg.devices
            current = {d.did: d for d in devices if not (overrides.get(d.did) and overrides[d.did].ignore)}
            for did in [d for d in self._devices if d not in current]:
                await self._remove_device(did)
            if not self._disc:
                self._synced_sig.clear()
            fresh: list[str] = []
            for did in current:
                self._assign_tdid(did)
            for did, dev in current.items():
                if did not in self._tdid:
                    continue
                self._devices[did] = dev
                ov = overrides.get(did)
                dev_spec = self._spec_for(did)
                sig = self._dev_sync_sig(dev, ov, dev_spec)
                if not force_refresh and did in self._specs and self._synced_sig.get(did) == sig:
                    continue
                specs = await self._resolve_entities(dev, ov)
                old_specs = self._specs.get(did)
                new = old_specs is None
                self._specs[did] = specs
                self._index(did, specs)
                if old_specs is not None:
                    self._evict_orphaned_device_state(did, old_specs, specs)
                await self._publish_device(did, dev, specs)
                # Refresh spec reference after _resolve_entities in case entities() loads the spec.
                self._synced_sig[did] = self._dev_sync_sig(dev, ov, self._spec_for(did))
                if new or force_refresh:
                    fresh.append(did)
            if self.cfg.initial_refresh and fresh:
                self._spawn(self._refresh(fresh))
    def _evict_orphaned_device_state(
        self,
        did: str,
        old_specs: list[EntitySpec | _RichEntity],
        specs: list[EntitySpec | _RichEntity],
    ) -> None:
        new_disc = {self._disc_topic(did, s) for s in specs}
        for s in old_specs:
            t = self._disc_topic(did, s)
            if t not in new_disc:
                self._disc.pop(t, None)
        for k in [k for k in self._prop_cache if k.did == did and k not in self._rich_keys]:
            del self._prop_cache[k]
        prefix = f"{self._base}/{self._tdid[did]}/"
        valid_topics = {f"{prefix}availability"}
        rich_prefixes: list[str] = []
        for s in specs:
            ent_base = f"{prefix}{s.object_id}"
            if isinstance(s, _RichEntity):
                rich_prefixes.append(f"{ent_base}/")
            elif s.component != "button":
                valid_topics.add(f"{ent_base}/state")
                if s.component == "light":
                    if s.bright_siid is not None and s.bright_piid is not None:
                        valid_topics.add(f"{ent_base}/brightness")
                    if s.ct_siid is not None and s.ct_piid is not None:
                        valid_topics.add(f"{ent_base}/color_temp")
        rich_tup = tuple(rich_prefixes)
        for cache in (self._last, self._pending):
            for t in [
                t for t in cache
                if t.startswith(prefix) and t not in valid_topics and not (rich_tup and t.startswith(rich_tup))
            ]:
                del cache[t]
    def _clear_routes(self, did: str) -> None:
        for k in self._did_state_keys.pop(did, ()):
            self._state_routes.pop(k, None)
            self._rich_keys.discard(k)
        for t in self._did_cmd_topics.pop(did, ()):
            self._cmd_routes.pop(t, None)
    def _add_state_route(
        self,
        did: str,
        key: PropKey,
        entry: tuple[EntitySpec | _RichEntity, str, str],
        *,
        rich: bool = False,
    ) -> None:
        self._state_routes.setdefault(key, []).append(entry)
        self._did_state_keys.setdefault(did, set()).add(key)
        if rich:
            self._rich_keys.add(key)
    def _add_cmd_route(self, did: str, topic: str, spec: EntitySpec | _RichEntity, role: str) -> None:
        self._cmd_routes[topic] = _Route(did, spec, role)
        self._did_cmd_topics.setdefault(did, []).append(topic)
    def _index(self, did: str, specs: list[EntitySpec | _RichEntity]) -> None:
        self._clear_routes(did)
        for s in specs:
            base = self._t(did, s.object_id)
            if isinstance(s, _RichEntity):
                for role, (siid, piid) in s.props.items():
                    self._add_state_route(did, PropKey(did, siid, piid), (s, role, base), rich=True)
                self._index_rich(did, base, s)
                continue
            roles = (
                ("main", s.state_key(did), f"{base}/state"),
                ("brightness", s.bright_key(did), f"{base}/brightness"),
                ("color_temp", s.ct_key(did), f"{base}/color_temp"),
            )
            for role, key, topic in roles:
                if key is not None:
                    self._add_state_route(did, key, (s, role, topic))
            if s.component == "button":
                self._add_cmd_route(did, f"{base}/press", s, "press")
            elif s.component in ("switch", "light", "number", "select"):
                self._add_cmd_route(did, f"{base}/set", s, "main")
                if s.component == "light":
                    if s.bright_key(did):
                        self._add_cmd_route(did, f"{base}/brightness/set", s, "brightness")
                    if s.ct_key(did):
                        self._add_cmd_route(did, f"{base}/color_temp/set", s, "color_temp")
    def _index_rich(self, did: str, base: str, s: _RichEntity) -> None:
        c = s.component
        if c == "climate":
            self._add_cmd_route(did, f"{base}/mode/set", s, "mode")
            if "on" in s.props:
                self._add_cmd_route(did, f"{base}/power/set", s, "power")
            if "target_temperature" in s.props:
                self._add_cmd_route(did, f"{base}/temperature/set", s, "temperature")
            if "fan_level" in s.props and s.fan_options:
                self._add_cmd_route(did, f"{base}/fan_mode/set", s, "fan_mode")
            if "swing" in s.props:
                self._add_cmd_route(did, f"{base}/swing_mode/set", s, "swing_mode")
        elif c == "fan":
            self._add_cmd_route(did, f"{base}/set", s, "power")
            if "speed" in s.props or ("fan_level" in s.props and s.fan_levels):
                self._add_cmd_route(did, f"{base}/percentage/set", s, "percentage")
            if "swing" in s.props:
                self._add_cmd_route(did, f"{base}/oscillation/set", s, "oscillation")
            if s.preset_role and s.preset_options:
                self._add_cmd_route(did, f"{base}/preset_mode/set", s, "preset_mode")
        elif c == "cover":
            self._add_cmd_route(did, f"{base}/set", s, "cover")
            if "target_position" in s.props:
                self._add_cmd_route(did, f"{base}/position/set", s, "position")
        elif c == "vacuum":
            self._add_cmd_route(did, f"{base}/set", s, "vacuum")
            if "fan_level" in s.props and s.fan_options:
                self._add_cmd_route(did, f"{base}/fan_speed/set", s, "fan_speed")
    async def _remove_device(self, did: str) -> None:
        for spec in self._specs.get(did, []):
            topic = self._disc_topic(did, spec)
            await self.mqtt.publish(topic, b"", retain=True)
            self._disc.pop(topic, None)
        if did in self._tdid:
            await self.mqtt.publish(self._t(did, "availability"), b"", retain=True)
        for k in self._did_state_keys.get(did, ()):
            self._prop_cache.pop(k, None)
        self._clear_routes(did)
        prefix = f"{self._base}/{self._tdid[did]}/" if did in self._tdid else None
        if prefix:
            for t in [t for t in self._last if t.startswith(prefix)]:
                del self._last[t]
            for t in [t for t in self._pending if t.startswith(prefix)]:
                del self._pending[t]
        worker = self._cmd_workers.pop(did, None)
        if worker and not worker.done():
            worker.cancel()
        self._cmd_queues.pop(did, None)
        self._devices.pop(did, None)
        self._specs.pop(did, None)
        self._synced_sig.pop(did, None)
        self._avail_src.pop(did, None)
        removed_tdid = self._tdid.pop(did, None)
        if removed_tdid is not None:
            self._tdid_reverse.discard(removed_tdid)
    # ---- discovery --------------------------------------------------------
    def _disc_topic(self, did: str, spec: EntitySpec | _RichEntity) -> str:
        return f"{self._prefix}/{spec.component}/{self.cfg.node_id}_{self._tdid[did]}/{spec.object_id}/config"
    def _discovery_device_meta(self, dev: DeviceInfo) -> dict[str, Any]:
        did = dev.did
        ov = self.cfg.devices.get(did)
        dev_name = (ov.name if ov and ov.name else dev.name) or dev.model or did
        device: dict[str, Any] = {
            "identifiers": [f"unihome_{did}"],
            "name": dev_name,
            "model": dev.model,
            "manufacturer": "Xiaomi",
        }
        if ov and ov.room:
            device["suggested_area"] = ov.room
        if dev.parent_did and dev.parent_did in self._tdid:
            device["via_device"] = f"unihome_{dev.parent_did}"
        return device
    def _build_discovery_payload(
        self,
        spec: EntitySpec | _RichEntity,
        *,
        tdid: str,
        dev_base: str,
        device: dict[str, Any],
        availability: list[dict[str, str]],
        origin: dict[str, str],
    ) -> dict[str, Any]:
        ent_base = f"{dev_base}/{spec.object_id}"
        pl: dict[str, Any] = {
            "name": spec.name or spec.object_id.replace("_", " ").title(),
            "unique_id": f"{self.cfg.node_id}_{tdid}_{spec.object_id}",
            "default_entity_id": f"{spec.component}.{tdid}_{spec.object_id}",
            "device": device,
            "origin": origin,
            "availability": availability,
            "availability_mode": "all",
        }
        if spec.device_class:
            pl["device_class"] = spec.device_class
        if spec.icon:
            pl["icon"] = spec.icon
        if spec.entity_category:
            pl["entity_category"] = spec.entity_category
        if isinstance(spec, _RichEntity):
            if spec.disabled:
                pl["enabled_by_default"] = False
            self._populate_rich_discovery(pl, spec, ent_base)
            return pl
        c = spec.component
        if c == "button":
            pl["command_topic"] = f"{ent_base}/press"
            pl["payload_press"] = "PRESS"
            return pl
        pl["state_topic"] = f"{ent_base}/state"
        if c in ("sensor", "number") and spec.unit:
            pl["unit_of_measurement"] = spec.unit
        if c == "sensor" and spec.state_class:
            pl["state_class"] = spec.state_class
        if c in ("switch", "binary_sensor", "light"):
            pl["payload_on"] = "ON"
            pl["payload_off"] = "OFF"
            if c == "switch":
                pl["state_on"] = "ON"
                pl["state_off"] = "OFF"
        if c in ("switch", "light", "number", "select"):
            pl["command_topic"] = f"{ent_base}/set"
        if c == "number":
            pl["mode"] = "auto"
            if spec.min is not None:
                pl["min"] = spec.min
            if spec.max is not None:
                pl["max"] = spec.max
            if spec.step is not None:
                pl["step"] = spec.step
        elif c == "select":
            pl["options"] = list(spec.options.values())
        elif c == "light":
            if spec.bright_siid is not None and spec.bright_piid is not None:
                pl["brightness_state_topic"] = f"{ent_base}/brightness"
                pl["brightness_command_topic"] = f"{ent_base}/brightness/set"
                pl["brightness_scale"] = spec.bright_max
            if spec.ct_siid is not None and spec.ct_piid is not None:
                pl["color_temp_state_topic"] = f"{ent_base}/color_temp"
                pl["color_temp_command_topic"] = f"{ent_base}/color_temp/set"
                pl["color_temp_kelvin"] = True
                pl["min_kelvin"] = spec.ct_min
                pl["max_kelvin"] = spec.ct_max
        return pl
    def discovery_payload(self, dev: DeviceInfo, spec: EntitySpec | _RichEntity) -> dict[str, Any]:
        tdid = self._tdid[dev.did]
        dev_base = f"{self._base}/{tdid}"
        return self._build_discovery_payload(
            spec,
            tdid=tdid,
            dev_base=dev_base,
            device=self._discovery_device_meta(dev),
            availability=[{"topic": self.status_topic}, {"topic": f"{dev_base}/availability"}],
            origin={"name": "UniHome"},
        )
    def _populate_rich_discovery(
        self, pl: dict[str, Any], spec: _RichEntity, ent_base: str
    ) -> None:
        c = spec.component
        if c == "climate":
            pl["modes"] = list(spec.hvac_modes)
            pl["mode_state_topic"] = f"{ent_base}/mode"
            pl["mode_command_topic"] = f"{ent_base}/mode/set"
            if "on" in spec.props:
                pl["power_command_topic"] = f"{ent_base}/power/set"
                pl["payload_on"] = "ON"
                pl["payload_off"] = "OFF"
            if "target_temperature" in spec.props:
                pl["temperature_state_topic"] = f"{ent_base}/temperature"
                pl["temperature_command_topic"] = f"{ent_base}/temperature/set"
                if spec.temp_range is not None:
                    lo, hi, step = spec.temp_range
                    pl["min_temp"] = _num_json(lo)
                    pl["max_temp"] = _num_json(hi)
                    if step is not None:
                        pl["temp_step"] = _num_json(step)
                if spec.unit:
                    pl["temperature_unit"] = "F" if spec.unit in ("°F", "F", "fahrenheit") else "C"
            if "current_temperature" in spec.props:
                pl["current_temperature_topic"] = f"{ent_base}/current_temperature"
            if "current_humidity" in spec.props:
                pl["current_humidity_topic"] = f"{ent_base}/current_humidity"
            if "fan_level" in spec.props and spec.fan_options:
                pl["fan_mode_state_topic"] = f"{ent_base}/fan_mode"
                pl["fan_mode_command_topic"] = f"{ent_base}/fan_mode/set"
                pl["fan_modes"] = list(spec.fan_options.values())
            if "swing" in spec.props:
                pl["swing_mode_state_topic"] = f"{ent_base}/swing_mode"
                pl["swing_mode_command_topic"] = f"{ent_base}/swing_mode/set"
                pl["swing_modes"] = list(spec.swing_options.values()) if spec.swing_options else ["on", "off"]
        elif c == "fan":
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["payload_on"] = "ON"
            pl["payload_off"] = "OFF"
            pl["state_on"] = "ON"
            pl["state_off"] = "OFF"
            if "speed" in spec.props or ("fan_level" in spec.props and spec.fan_levels):
                pl["percentage_state_topic"] = f"{ent_base}/percentage"
                pl["percentage_command_topic"] = f"{ent_base}/percentage/set"
            if "swing" in spec.props:
                pl["oscillation_state_topic"] = f"{ent_base}/oscillation"
                pl["oscillation_command_topic"] = f"{ent_base}/oscillation/set"
                pl["payload_oscillation_on"] = "ON"
                pl["payload_oscillation_off"] = "OFF"
            if spec.preset_role and spec.preset_options:
                pl["preset_mode_state_topic"] = f"{ent_base}/preset_mode"
                pl["preset_mode_command_topic"] = f"{ent_base}/preset_mode/set"
                pl["preset_modes"] = list(spec.preset_options.values())
        elif c == "cover":
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["payload_open"] = "OPEN"
            pl["payload_close"] = "CLOSE"
            pl["state_open"] = "open"
            pl["state_opening"] = "opening"
            pl["state_closed"] = "closed"
            pl["state_closing"] = "closing"
            pl["state_stopped"] = "stopped"
            if "stop" in spec.motor_values:
                pl["payload_stop"] = "STOP"
            if "position" in spec.props or "target_position" in spec.props:
                pl["position_topic"] = f"{ent_base}/position"
                pl["position_open"] = 100
                pl["position_closed"] = 0
            if "target_position" in spec.props:
                pl["set_position_topic"] = f"{ent_base}/position/set"
        elif c == "vacuum":
            features: list[str] = []
            for cmd in _VACUUM_COMMANDS:
                if cmd in spec.actions:
                    features.append(_VACUUM_FEATURE_FOR_CMD[cmd])
                    pl[f"payload_{cmd}"] = cmd
            if "status" in spec.props:
                features.append("status")
            if "battery" in spec.props:
                features.append("battery")
            if "fan_level" in spec.props and spec.fan_options:
                features.append("fan_speed")
                pl["fan_speed_list"] = list(spec.fan_options.values())
                pl["set_fan_speed_topic"] = f"{ent_base}/fan_speed/set"
            pl["state_topic"] = f"{ent_base}/state"
            pl["command_topic"] = f"{ent_base}/set"
            pl["supported_features"] = features
    async def _publish_device(self, did: str, dev: DeviceInfo, specs: list[EntitySpec | _RichEntity]) -> None:
        tdid = self._tdid[did]
        dev_base = f"{self._base}/{tdid}"
        node_tdid = f"{self.cfg.node_id}_{tdid}"
        device = self._discovery_device_meta(dev)
        availability = [{"topic": self.status_topic}, {"topic": f"{dev_base}/availability"}]
        origin = {"name": "UniHome"}
        items: list[tuple[str, bytes]] = []
        digests: list[tuple[str, bytes]] = []
        for spec in specs:
            topic = f"{self._prefix}/{spec.component}/{node_tdid}/{spec.object_id}/config"
            pl = self._build_discovery_payload(
                spec,
                tdid=tdid,
                dev_base=dev_base,
                device=device,
                availability=availability,
                origin=origin,
            )
            body = dumps_bytes(pl, sort_keys=True)
            digest = hashlib.sha256(body).digest()[:16]
            if self._disc.get(topic) != digest:
                items.append((topic, body))
                digests.append((topic, digest))
        if items:
            if len(items) > 1 and getattr(self.mqtt, "publish_many", None) is not None:
                if await self.mqtt.publish_many(items, retain=True):
                    self._disc.update(digests)
            else:
                for (topic, body), (_t, digest) in zip(items, digests, strict=True):
                    if await self.mqtt.publish(topic, body, retain=True):
                        self._disc[topic] = digest
        await self._publish_avail(did)
    # ---- availability -----------------------------------------------------
    def _is_online(self, did: str) -> bool:
        src = self._avail_src.get(did)
        if src:
            return any(src.values())
        dev = self._devices.get(did)
        return dev is None or dev.online is not False
    async def _publish_avail(self, did: str) -> None:
        await self._pub_state(self._t(did, "availability"), "online" if self._is_online(did) else "offline")
    def _on_avail(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        if did not in self._tdid:
            return
        self._avail_src.setdefault(did, {})[source] = bool(online)
        self._queue_state(self._t(did, "availability"), "online" if self._is_online(did) else "offline")
    # ---- state ------------------------------------------------------------
    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)

        def _done(task: asyncio.Task) -> None:
            self._bg.discard(task)
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    _LOG.warning("bridge background task failed: %s", exc)

        t.add_done_callback(_done)
    async def _pub_state(self, topic: str, payload: str) -> None:
        # Record the payload before awaiting, so a later push compares against
        # what is about to be retained, not against an older value. Roll back
        # on failure unless a newer payload took over meanwhile.
        # this payload is newer than a queued push for the same topic
        self._pending.pop(topic, None)
        prev = self._last.get(topic)
        if prev == payload:
            return
        self._last[topic] = payload
        ok = False
        try:
            async with self._state_lock:
                ok = bool(await self.mqtt.publish(topic, payload, retain=True))
        finally:
            if not ok and self._last.get(topic) == payload:
                if prev is None:
                    self._last.pop(topic, None)
                else:
                    self._last[topic] = prev
        if ok:
            self.metrics.inc("unihome_state_publishes_total")
