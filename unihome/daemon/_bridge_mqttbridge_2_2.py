# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'bridge' == '__init__' else _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MqttBridgeSplitMixin2:
    __slots__ = ()

    def _on_prop(self, pv: Any) -> None:
        """Bus handler: only encodes and queues, O(routes) work, no task per prop."""
        if (type(pv) is not PropValue and not isinstance(pv, PropValue)) or pv.code != 0:
            return
        key = pv.key
        routes = self._state_routes.get(key)
        if not routes:
            return
        if key in self._rich_keys:
            self._prop_cache[key] = pv.value
        try:
            for spec, role, topic in routes:
                if type(spec) is _RichEntity:
                    for rich_topic, payload in self._rich_updates(key.did, spec, role, base=topic):
                        self._queue_state(rich_topic, payload)
                    continue
                if role == "main":
                    self._queue_state(topic, encode_state(spec, pv.value))
                else:
                    self._queue_state(topic, encode_plain(pv.value))
        except Exception:
            _LOG.exception("encoding state for %s failed", key.did)
    def _prop_val(self, did: str, spec: _RichEntity, role: str) -> Any:
        ref = spec.props.get(role)
        return None if ref is None else self._prop_cache.get(PropKey(did, ref[0], ref[1]))
    def _climate_hvac_state(self, did: str, spec: _RichEntity) -> str | None:
        on_val = self._prop_val(did, spec, "on")
        if "on" in spec.props and _is_false_value(on_val, spec.off_value):
            return "off"
        mode_val = self._prop_val(did, spec, "mode")
        if mode_val is not None:
            if mode_val in spec.mode_rev:
                return spec.mode_rev[mode_val]
            k = _opt_key(mode_val)
            if k in spec.mode_rev:
                return spec.mode_rev[k]
        if "mode" not in spec.props and "on" in spec.props and _is_truthy_value(
            on_val, spec.on_value, spec.off_value
        ):
            return spec.default_hvac_mode
        return None
    def _fan_pct_state(self, did: str, spec: _RichEntity) -> str | None:
        if "on" in spec.props:
            on_val = self._prop_val(did, spec, "on")
            if on_val is not None and _is_false_value(on_val, spec.off_value):
                return "0"
        if "speed" in spec.props and spec.speed_range is not None:
            fsp = _finite_float(self._prop_val(did, spec, "speed"))
            if fsp is None:
                return None
            lo, hi, _step = spec.speed_range
            if fsp <= 0 and lo <= 0:
                return "0"
            if lo > 0:
                denom = hi - lo + 1
                pct = 100 if denom <= 0 else max(1, min(100, round(100 * (fsp - lo + 1) / denom)))
            else:
                pct = max(0, min(100, round(_scale(fsp, (lo, hi), (0.0, 100.0)))))
            return str(pct)
        if spec.fan_levels:
            lv = self._prop_val(did, spec, "fan_level")
            if lv is None:
                return None
            for idx, (dev_val, _label) in enumerate(spec.fan_levels):
                if dev_val == lv or _opt_key(dev_val) == _opt_key(lv):
                    return str(round(100 * (idx + 1) / len(spec.fan_levels)))
        return None
    def _cover_position(self, did: str, spec: _RichEntity) -> int | None:
        pos_f = _finite_float(self._prop_val(did, spec, "position"))
        if pos_f is not None:
            pct = round(_scale(pos_f, spec.pos_range, (0.0, 100.0)))
        else:
            tgt_f = _finite_float(self._prop_val(did, spec, "target_position"))
            if tgt_f is None:
                return None
            pct = round(_scale(tgt_f, spec.target_pos_range, (0.0, 100.0)))
        pct = max(0, min(100, pct))
        return (100 - pct) if spec.position_reverse else pct
    def _cover_state(self, did: str, spec: _RichEntity, pos: int | None) -> str | None:
        st_val = self._prop_val(did, spec, "status")
        if st_val is not None:
            desc = (_lookup_option(spec.status_options, st_val) or (st_val if isinstance(st_val, str) else "")).lower()
            rev = spec.position_reverse
            if any(w in desc for w in ("closing", "lowering", "going down")):
                return "opening" if rev else "closing"
            if any(w in desc for w in ("opening", "rising", "going up")):
                return "closing" if rev else "opening"
            if any(w in desc for w in ("closed", "lower limit", "lowest", "floor")):
                return "open" if rev else "closed"
            if "opened" in desc or desc == "open" or any(w in desc for w in ("upper limit", "highest", "ceiling")):
                return "closed" if rev else "open"
            if any(w in desc for w in ("stop", "pause", "idle")):
                if pos is not None:
                    return "closed" if pos <= 0 else "open"
                return "stopped"
        if pos is not None:
            return "closed" if pos <= 0 else "open"
        return None
    def _vacuum_state_json(self, did: str, spec: _RichEntity) -> str | None:
        # Insert keys in sorted order so dumps_compact matches sort_keys=True directly.
        payload: dict[str, Any] = {}
        if "battery" in spec.props:
            bat = self._prop_val(did, spec, "battery")
            if bat is not None:
                payload["battery_level"] = bat
        if "fan_level" in spec.props and spec.fan_options:
            fl_val = self._prop_val(did, spec, "fan_level")
            if fl_val is not None:
                label = _lookup_option(spec.fan_options, fl_val)
                if label is not None:
                    payload["fan_speed"] = label
        st_val = self._prop_val(did, spec, "status")
        if st_val is not None:
            desc = _lookup_option(spec.status_options, st_val)
            if desc is None and isinstance(st_val, str):
                desc = st_val
            if desc:
                low = desc.strip().lower()
                st = low if low in _VACUUM_STATES else vacuum_state_from_text(desc)
                if st:
                    payload["state"] = st
        return dumps_compact(payload) if payload else None
    def _rich_updates(
        self, did: str, spec: _RichEntity, role: str, *, base: str | None = None
    ) -> list[tuple[str, str]]:
        if base is None:
            base = self._t(did, spec.object_id)
        c = spec.component
        out: list[tuple[str, str]] = []
        if c == "climate":
            if role in ("on", "mode"):
                st = self._climate_hvac_state(did, spec)
                if st is not None:
                    out.append((f"{base}/mode", st))
            elif role == "target_temperature":
                v = self._prop_val(did, spec, "target_temperature")
                if v is not None:
                    out.append((f"{base}/temperature", encode_plain(v)))
            elif role == "current_temperature":
                v = self._prop_val(did, spec, "current_temperature")
                if v is not None:
                    out.append((f"{base}/current_temperature", encode_plain(v)))
            elif role == "current_humidity":
                v = self._prop_val(did, spec, "current_humidity")
                if v is not None:
                    out.append((f"{base}/current_humidity", encode_plain(v)))
            elif role == "fan_level":
                v = self._prop_val(did, spec, "fan_level")
                label = _lookup_option(spec.fan_options, v)
                if label is not None:
                    out.append((f"{base}/fan_mode", label))
            elif role == "swing":
                v = self._prop_val(did, spec, "swing")
                if v is not None:
                    label = _lookup_option(spec.swing_options, v) if spec.swing_options else ("on" if bool(v) and v != 0 else "off")
                    if label is not None:
                        out.append((f"{base}/swing_mode", label))
        elif c == "fan":
            if role == "on":
                v = self._prop_val(did, spec, "on")
                if v is not None:
                    out.append((f"{base}/state", "ON" if _is_truthy_value(v, spec.on_value, spec.off_value) else "OFF"))
                if "speed" in spec.props or ("fan_level" in spec.props and spec.fan_levels):
                    pct = self._fan_pct_state(did, spec)
                    if pct is not None:
                        out.append((f"{base}/percentage", pct))
            elif role == "speed":
                pct = self._fan_pct_state(did, spec)
                if pct is not None:
                    out.append((f"{base}/percentage", pct))
            elif role == "fan_level":
                if "speed" not in spec.props and spec.fan_levels:
                    pct = self._fan_pct_state(did, spec)
                    if pct is not None:
                        out.append((f"{base}/percentage", pct))
                if spec.preset_role == "fan_level":
                    v = self._prop_val(did, spec, "fan_level")
                    label = _lookup_option(spec.preset_options, v)
                    if label is not None:
                        out.append((f"{base}/preset_mode", label))
            elif role == "mode" and spec.preset_role == "mode":
                v = self._prop_val(did, spec, "mode")
                label = _lookup_option(spec.preset_options, v)
                if label is not None:
                    out.append((f"{base}/preset_mode", label))
            elif role == "swing":
                v = self._prop_val(did, spec, "swing")
                if v is not None:
                    out.append((f"{base}/oscillation", "ON" if bool(v) and v != 0 else "OFF"))
        elif c == "cover":
            pos = self._cover_position(did, spec)
            if pos is not None and (
                role == "position"
                or (role == "target_position" and ("position" not in spec.props or self._prop_val(did, spec, "position") is None))
            ):
                out.append((f"{base}/position", str(pos)))
            st = self._cover_state(did, spec, pos)
            if st is not None:
                out.append((f"{base}/state", st))
        elif c == "vacuum":
            js = self._vacuum_state_json(did, spec)
            if js is not None:
                out.append((f"{base}/state", js))
        return out
    def _queue_state(self, topic: str, payload: str) -> None:
        if self._last.get(topic) == payload:
            self._pending.pop(topic, None)
            return
        self._pending[topic] = payload
        if getattr(self.mqtt, "connected", True) and (self._flusher is None or self._flusher.done()):
            self._flusher = asyncio.get_running_loop().create_task(self._flush_states())
    async def _flush_states(self) -> None:
        while self._pending:
            items = list(itertools.islice(self._pending.items(), self.FLUSH_CHUNK))
            prev: list[str | None] = []
            for topic, payload in items:
                del self._pending[topic]
                prev.append(self._last.get(topic))
                self._last[topic] = payload   # what is about to be retained (see _pub_state)
            ok = False
            try:
                async with self._state_lock:
                    ok = await self._publish_batch(items)
            finally:
                if not ok:
                    for (topic, payload), old in zip(items, prev, strict=True):
                        if self._last.get(topic) == payload:
                            if old is None:
                                self._last.pop(topic, None)
                            else:
                                self._last[topic] = old
                            self._pending.setdefault(topic, payload)
            if not ok:
                # Disconnected: restore unsent topics into _pending unless a newer
                # value arrives while in flight; they flush on the next run or reconnect.
                return
            self.metrics.inc("unihome_state_publishes_total", by=len(items))
            await asyncio.sleep(0)
    async def _publish_batch(self, items: list[tuple[str, str]]) -> bool:
        many = getattr(self.mqtt, "publish_many", None)
        if many is not None:
            return bool(await many(items, retain=True))
        ok = True
        for topic, payload in items:
            ok = bool(await self.mqtt.publish(topic, payload, retain=True)) and ok
        return ok
    async def _refresh(self, dids: list[str]) -> None:
        async def one(did: str) -> None:
            keys = list(dict.fromkeys(
                k for s in self._specs.get(did, ()) for k in s.watched_keys(did)
            ))
            async with self._sem:
                for i in range(0, len(keys), BATCH):
                    try:
                        res = await asyncio.wait_for(self.hub.get_props(keys[i:i + BATCH]), 15)
                    except Exception as exc:
                        _LOG.info("initial refresh of %s failed: %s", did, type(exc).__name__)
                        return
                    for pv in res:
                        self._on_prop(pv)

        await asyncio.gather(*(one(d) for d in dids), return_exceptions=True)
    # ---- commands ---------------------------------------------------------
    def _on_ha_status(self, msg: Message) -> None:
        p = msg.payload
        if p == b"online" or p.strip().lower() == b"online":
            if not self._started or (self._ha_status_task is not None and not self._ha_status_task.done()):
                return
            _LOG.info("Home Assistant came online; republishing discovery")

            async def _republish() -> None:
                try:
                    await asyncio.sleep(0.2)
                    if not self._started:
                        return
                    self._reset_on_next_sync = True
                    await self.sync(force_refresh=True)
                finally:
                    self._ha_status_task = None

            self._ha_status_task = asyncio.get_running_loop().create_task(_republish())
    def _on_command(self, msg: Message) -> None:
        """Queue a command for its device. Synchronous on purpose: the MQTT
        client calls handlers in arrival order, so enqueueing here keeps the
        order of commands per device (ON then OFF never lands as OFF, ON)."""
        if msg.retain:  # a retained command would re-fire on every reconnect
            return
        route = self._cmd_routes.get(msg.topic)
        if route is None or len(msg.payload) > MAX_COMMAND_BYTES:
            return
        q = self._cmd_queues.get(route.did)
        if q is None:
            q = self._cmd_queues[route.did] = asyncio.Queue()
        if q.qsize() >= self._MAX_QUEUED:
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
            self.metrics.inc("unihome_commands_total", {"result": "dropped"})
            now = time.monotonic()
            if now - self._drop_warn_at.get(route.did, -1e9) >= 30.0:
                if len(self._drop_warn_at) >= 1024:
                    self._drop_warn_at.clear()
                self._drop_warn_at[route.did] = now
                _LOG.warning(
                    "device %s command queue full (%d); dropped oldest command",
                    route.did,
                    self._MAX_QUEUED,
                )
        q.put_nowait((msg.topic, route, msg.text))
        w = self._cmd_workers.get(route.did)
        if w is None or w.done():
            w = asyncio.get_running_loop().create_task(self._cmd_worker(route.did, q))
            self._cmd_workers[route.did] = w
    async def _cmd_worker(self, did: str, q: asyncio.Queue) -> None:
        cur = asyncio.current_task()
        try:
            while not q.empty():
                topic, route, text = q.get_nowait()
                await self._run_command(topic, route, text)
        finally:
            if self._cmd_workers.get(did) is cur:
                del self._cmd_workers[did]
            if q.empty() and self._cmd_queues.get(did) is q:
                del self._cmd_queues[did]
    async def _run_command(self, topic: str, route: _Route, text: str) -> None:
        t0 = time.monotonic()
        result = "ok"
        try:
            await self._execute(route, text)
        except asyncio.CancelledError:
            raise
        except EntityError as exc:
            result = "invalid"
            _LOG.warning("rejected command on %s: %s", topic, exc)
        except Exception as exc:
            result = "error"
            _LOG.warning("command on %s failed: %s", topic, exc or type(exc).__name__)
        self.metrics.inc("unihome_commands_total", {"result": result})
        self.metrics.observe("unihome_command_seconds", time.monotonic() - t0)
    async def _write_props(self, pairs: list[tuple[PropKey, Any]]) -> bool:
        res = await self.hub.set_props([PropValue(k, v) for k, v in pairs])
        if not res:
            raise RuntimeError("no result from hub")
        for r in res:
            if not is_write_ok(r.code):
                raise RuntimeError(f"set failed, MIoT code {r.code}")
        if any(r.code != 0 for r in res):
            return False  # code == 1 (WRITE_ACCEPTED): let device push confirm
        for k, v in pairs:
            if k in self._rich_keys:
                self._prop_cache[k] = v
        return True
    async def _execute(self, route: _Route, text: str) -> None:
        spec, did = route.spec, route.did
        if isinstance(spec, _RichEntity):
            await self._execute_rich(did, spec, route.role, text)
            return
        if route.role == "press":
            call = spec.action_call(did)
            assert call is not None
            await self.hub.call_action(call)
            return
        if route.role == "brightness":
            key = spec.bright_key(did)
            value: Any = decode_int(text, 0, spec.bright_max)
        elif route.role == "color_temp":
            key = spec.ct_key(did)
            value = decode_int(text, 1000, 20000)
        else:
            key = spec.command_key(did)
            value = decode_command(spec, text)
        assert key is not None
        if not await self._write_props([(key, value)]):
            return
        # Echo immediately; a later push from the device overwrites it.
        base = self._t(did, spec.object_id)
        if route.role == "main":
            await self._pub_state(f"{base}/state", encode_state(spec, value))
        else:
            await self._pub_state(f"{base}/{route.role}", encode_plain(value))
    async def _execute_rich(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        c = spec.component
        if c == "climate":
            await self._exec_climate(did, spec, role, text)
        elif c == "fan":
            await self._exec_fan(did, spec, role, text)
        elif c == "cover":
            await self._exec_cover(did, spec, role, text)
        elif c == "vacuum":
            await self._exec_vacuum(did, spec, role, text)
    async def _echo_rich(self, did: str, spec: _RichEntity, roles: Iterable[str]) -> None:
        base = self._t(did, spec.object_id)
        seen: set[str] = set()
        for r in roles:
            for topic, payload in self._rich_updates(did, spec, r, base=base):
                if topic not in seen:
                    seen.add(topic)
                    await self._pub_state(topic, payload)
    async def _exec_climate(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        writes: list[tuple[PropKey, Any]] = []
        echo_roles: list[str] = []
        if role == "mode":
            mode = text.strip().lower()
            if mode == "off":
                on_key = spec.prop_key(did, "on")
                if on_key is not None:
                    writes.append((on_key, spec.off_value))
                elif "off" in spec.mode_map:
                    mkey = spec.prop_key(did, "mode")
                    assert mkey is not None
                    writes.append((mkey, spec.mode_map["off"]))
                else:
                    raise EntityError("climate does not support off")
            elif mode in spec.mode_map:
                on_key = spec.prop_key(did, "on")
                if on_key is not None:
                    writes.append((on_key, spec.on_value))
                mkey = spec.prop_key(did, "mode")
                if mkey is not None:
                    writes.append((mkey, spec.mode_map[mode]))
            elif "mode" not in spec.props and "on" in spec.props and mode == spec.default_hvac_mode:
                on_key = spec.prop_key(did, "on")
                assert on_key is not None
                writes.append((on_key, spec.on_value))
            else:
                raise EntityError(f"unknown hvac mode {text.strip()!r}")
            echo_roles.append("mode")
        elif role == "power":
            on = _parse_bool_payload(text)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.on_value if on else spec.off_value))
            echo_roles.append("on")
        elif role == "temperature":
            raw_text = text.strip()
            try:
                num = float(raw_text)
            except ValueError:
                raise EntityError(f"bad temperature {raw_text!r}") from None
            if not math.isfinite(num):
                raise EntityError("temperature is not finite")
            if spec.temp_range is not None:
                lo, hi, _step = spec.temp_range
                if num < lo or num > hi:
                    raise EntityError(f"temperature {raw_text} outside {lo}..{hi}")
            val: Any = round(num) if spec.temp_is_int else (int(num) if num.is_integer() else num)
            tkey = spec.prop_key(did, "target_temperature")
            assert tkey is not None
            writes.append((tkey, val))
            echo_roles.append("target_temperature")
        elif role == "fan_mode":
            val = _match_option_value(spec.fan_options, text)
            fkey = spec.prop_key(did, "fan_level")
            assert fkey is not None
            writes.append((fkey, val))
            echo_roles.append("fan_level")
        elif role == "swing_mode":
            val = _match_option_value(spec.swing_options, text) if spec.swing_options else _parse_bool_payload(text)
            skey = spec.prop_key(did, "swing")
            assert skey is not None
            writes.append((skey, val))
            echo_roles.append("swing")
        if writes and await self._write_props(writes):
            await self._echo_rich(did, spec, echo_roles)
    async def _exec_fan(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        writes: list[tuple[PropKey, Any]] = []
        echo_roles: list[str] = []
        if role == "power":
            on = _parse_bool_payload(text)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.on_value if on else spec.off_value))
            echo_roles.append("on")
        elif role == "percentage":
            pct = decode_int(text, 0, 100)
            on_key = spec.prop_key(did, "on")
            assert on_key is not None
            writes.append((on_key, spec.off_value if pct == 0 else spec.on_value))
            echo_roles.append("on")
            if pct > 0:
                if "speed" in spec.props and spec.speed_range is not None:
                    lo, hi, step = spec.speed_range
                    if not math.isfinite(step) or step <= 0:
                        raise EntityError("invalid speed_range step")
                    steps = max(1.0, (hi - lo) / step + 1.0)
                    raw = min(hi, max(lo, lo + (math.ceil(pct / 100.0 * steps) - 1) * step))
                    raw_val: Any = round(raw) if float(step).is_integer() and float(lo).is_integer() else round(raw, 2)
                    skey = spec.prop_key(did, "speed")
                    assert skey is not None
                    writes.append((skey, raw_val))
                    echo_roles.append("speed")
                elif spec.fan_levels:
                    idx = max(0, min(len(spec.fan_levels) - 1, math.ceil(pct / 100.0 * len(spec.fan_levels)) - 1))
                    flkey = spec.prop_key(did, "fan_level")
                    assert flkey is not None
                    writes.append((flkey, spec.fan_levels[idx][0]))
                    echo_roles.append("fan_level")
        elif role == "oscillation":
            on = _parse_bool_payload(text, extra_on=("oscillate_on",), extra_off=("oscillate_off",))
            skey = spec.prop_key(did, "swing")
            assert skey is not None
            writes.append((skey, on))
            echo_roles.append("swing")
        elif role == "preset_mode":
            assert spec.preset_role is not None
            val = _match_option_value(spec.preset_options, text)
            pkey = spec.prop_key(did, spec.preset_role)
            assert pkey is not None
            writes.append((pkey, val))
            echo_roles.append(spec.preset_role)
        if writes and await self._write_props(writes):
            await self._echo_rich(did, spec, echo_roles)
    async def _exec_cover(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        if role == "cover":
            cmd = text.strip().upper()
            if cmd not in ("OPEN", "CLOSE", "STOP"):
                raise EntityError(f"unknown cover command {text.strip()!r}")
            eff = {"OPEN": "close", "CLOSE": "open"}.get(cmd, "stop") if spec.motor_reverse else cmd.lower()
            if eff in spec.motor_values and "motor" in spec.props:
                mkey = spec.prop_key(did, "motor")
                assert mkey is not None
                if (
                    await self._write_props([(mkey, spec.motor_values[eff])])
                    and not any(k in spec.props for k in ("status", "position", "target_position"))
                ):
                    state = {"OPEN": "open", "CLOSE": "closed", "STOP": "stopped"}[cmd]
                    await self._pub_state(self._t(did, spec.object_id, "state"), state)
                return
            if cmd in ("OPEN", "CLOSE") and "target_position" in spec.props:
                pct = 100 if cmd == "OPEN" else 0
            else:
                raise EntityError(f"cover does not support {cmd}")
        else:
            pct = decode_int(text, 0, 100)
        eff_pct = (100 - pct) if spec.position_reverse else pct
        raw = round(_scale(float(eff_pct), (0.0, 100.0), spec.target_pos_range))
        tkey = spec.prop_key(did, "target_position")
        assert tkey is not None
        if await self._write_props([(tkey, raw)]):
            await self._echo_rich(did, spec, ("target_position",))
    async def _exec_vacuum(self, did: str, spec: _RichEntity, role: str, text: str) -> None:
        if role == "vacuum":
            cmd = text.strip().lower()
            if cmd not in _VACUUM_COMMANDS:
                raise EntityError(f"unknown vacuum command {text.strip()!r}")
            call = spec.action_call(did, cmd)
            if call is None:
                raise EntityError(f"vacuum does not support {cmd}")
            await self.hub.call_action(call)
            return
        if role == "fan_speed":
            val = _match_option_value(spec.fan_options, text)
            fkey = spec.prop_key(did, "fan_level")
            assert fkey is not None
            if await self._write_props([(fkey, val)]):
                await self._echo_rich(did, spec, ("fan_level",))
