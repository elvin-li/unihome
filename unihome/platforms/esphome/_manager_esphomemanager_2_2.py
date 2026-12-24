# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'manager' == '__init__' else _il.import_module('.manager', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeManagerSplitMixin2:
    __slots__ = ()

    async def connect(self, node_id: str) -> dict[str, Any]:
        """Connect to *node_id* on demand (or restart persistent connection) and load states."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        if self._persistent and not rt.spec.official_active:
            if self.is_connected(node_id):
                return self.snapshot_node(node_id)
            async with rt.lock:
                if self.is_connected(node_id):
                    return self.snapshot_node(node_id)
                self._persistent_started = True
                rt.connected_event.clear()
                if rt.reconnect_logic is not None:
                    old_rl = rt.reconnect_logic
                    rt.reconnect_logic = None
                    with contextlib.suppress(Exception):
                        await old_rl.stop()
                if (
                    "start_persistent" in self.__dict__
                    or type(self).start_persistent is not EspHomeManager.start_persistent
                ):
                    started = await self.start_persistent()
                    ok = node_id in started
                else:
                    ok = await self._start_node_persistent(node_id, rt)
            if ok:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        rt.connected_event.wait(),
                        timeout=CONNECT_TIMEOUT_S,
                    )
            return self.snapshot_node(node_id)

        async with rt.lock:
            rt.last_active = time.monotonic()
            if self._client_is_alive(rt):
                self._ensure_reaper()
                return self.snapshot_node(node_id)
            if rt.reconnect_logic is not None:
                old_rl = rt.reconnect_logic
                rt.reconnect_logic = None
                with contextlib.suppress(Exception):
                    await old_rl.stop()

            if is_fake_ip(rt.spec.host):
                rt.last_error = f"fake_ip_rejected:{rt.spec.host}"
                raise ValueError(rt.last_error)

            client = self._resolve_client(rt.spec)
            try:
                await asyncio.wait_for(client.connect(login=True), timeout=CONNECT_TIMEOUT_S)
                await self._populate_runtime(node_id, rt, client)
            except BaseException as err:
                if isinstance(err, Exception):
                    rt.last_error = str(err)
                if rt.client is client:
                    self._clear_unsubs(rt)
                    rt.client = None
                    rt.connected = False
                    rt.connected_event.clear()

                async def _cleanup() -> None:
                    with contextlib.suppress(Exception):
                        await client.disconnect()

                await finish_cleanup(_cleanup())
                raise

            self._emit_node(node_id, True)
            # Brief yield so immediate state frames settle if client pushes synchronously/quickly.
            await asyncio.sleep(0.05)
            self._ensure_reaper()
            return self.snapshot_node(node_id)
    async def disconnect(self, node_id: str) -> dict[str, Any]:
        """Disconnect *node_id* immediately and release its client socket."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        rl = rt.reconnect_logic
        rt.reconnect_logic = None
        if rl is not None:
            try:
                await rl.stop()
            except Exception as err:
                _LOG.debug("esphome reconnect_logic stop %s failed: %s", node_id, err)
        async with rt.lock:
            self._clear_unsubs(rt)
            client = rt.client
            rt.client = None
            rt.connected = False
            rt.connected_event.clear()
            if client is not None:
                try:
                    await client.disconnect()
                except Exception as err:
                    _LOG.debug("esphome disconnect %s failed: %s", node_id, err)
            self._emit_node(node_id, False)
            return self.snapshot_node(node_id)
    async def _ensure_connected_for_cmd(self, node_id: str) -> _NodeRuntime:
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        if not self._client_is_alive(rt):
            if rt.reconnect_logic is not None:
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            await self.connect(node_id)
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
        return rt
    async def _run_client_cmd(self, node_id: str, fn: Callable[[Any], None]) -> None:
        rt = await self._ensure_connected_for_cmd(node_id)
        async with rt.lock:
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            rt.last_active = time.monotonic()
            fn(rt.client)
    async def set_switch(self, node_id: str, entity_name: str, state: bool) -> dict[str, Any]:
        """Toggle a discovered or allowlisted switch on *node_id* while blocking diagnostic/restart switches."""
        if _is_switch_blocked(entity_name, None):
            raise PermissionError(f"switch_not_allowed:{entity_name}")
        await self.connect(node_id)
        rt = self._nodes[node_id]
        async with rt.lock:
            rt.last_active = time.monotonic()
            target_key = self._entities_by_name(rt).get(entity_name)
            entity_items = rt.iter_entity_meta()
            if target_key is None:
                target_key = next(
                    (k for k, meta in entity_items if meta.get("object_id") == entity_name),
                    None,
                )
            target_meta = rt.entity_meta(target_key) if target_key is not None else None
            if not _is_switch_allowed(entity_name, target_meta):
                raise PermissionError(f"switch_not_allowed:{entity_name}")
            if target_key is None:
                raise KeyError(f"switch_entity_missing:{entity_name}")
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            rt.client.switch_command(target_key, bool(state))
            rt.raw_states[target_key] = _RawStateValue(key=target_key, state=bool(state))
            if rt._states_override is not None:
                rt._states_override[target_key] = bool(state)
            return self.snapshot_node(node_id)
    async def execute_service(
        self,
        node_id: str,
        service_name: str,
        data: dict[str, Any] | None = None,
    ) -> bool:
        """Invoke a discovered ESPHome user service on *node_id* over the shared client."""
        rt = await self._ensure_connected_for_cmd(node_id)
        src_data = data or {}
        send_adv_args: list[bytes] | bytes | None = None
        exec_fn: Any = None
        svc: Any = None
        payload: dict[str, Any] | None = None

        async with rt.lock:
            client = rt.client
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            svc = rt.services.get(service_name)
            if svc is None:
                return False
            rt.last_active = time.monotonic()
            if service_name == "send_mesh_pdu" and callable(getattr(client, "send_adv_mesh_pdu", None)):
                raw_pdus = src_data.get("net_pdus")
                if isinstance(raw_pdus, (list, tuple)) and raw_pdus:
                    send_adv_args = [p if type(p) is bytes else bytes(p) for p in raw_pdus]
                elif isinstance(src_data.get("net_pdu"), (bytes, bytearray)):
                    pdu_raw = src_data["net_pdu"]
                    send_adv_args = pdu_raw if type(pdu_raw) is bytes else bytes(pdu_raw)
                else:
                    pdu_hex = str(src_data.get("pdu_hex") or "")
                    if pdu_hex:
                        send_adv_args = bytes.fromhex(pdu_hex)
            if send_adv_args is None:
                exec_fn = getattr(client, "execute_service", None)
                if not callable(exec_fn):
                    return False
                arg_names = {
                    str(getattr(a, "name", "") or "")
                    for a in (getattr(svc, "args", None) or ())
                }
                synth_hex: str | None = None
                if service_name == "send_mesh_pdu" and "pdu_hex" not in src_data:
                    raw_pdus = src_data.get("net_pdus")
                    if isinstance(raw_pdus, (list, tuple)) and raw_pdus:
                        synth_hex = " ".join(
                            (p if type(p) is bytes else bytes(p)).hex() for p in raw_pdus
                        )
                    elif isinstance(src_data.get("net_pdu"), (bytes, bytearray)):
                        npdu = src_data["net_pdu"]
                        synth_hex = (npdu if type(npdu) is bytes else bytes(npdu)).hex()
                if arg_names:
                    payload = {k: v for k, v in src_data.items() if k in arg_names}
                    if synth_hex is not None and "pdu_hex" in arg_names:
                        payload["pdu_hex"] = synth_hex
                elif service_name == "send_mesh_pdu" and (synth_hex is not None or "pdu_hex" in src_data):
                    payload = {
                        k: v for k, v in src_data.items() if k not in ("net_pdu", "net_pdus")
                    }
                    if synth_hex is not None:
                        payload["pdu_hex"] = synth_hex
                else:
                    payload = dict(src_data)

        if send_adv_args is not None:
            if isinstance(send_adv_args, list):
                try:
                    return bool(await client.send_adv_mesh_pdu(send_adv_args))
                except TypeError:
                    ok_any = False
                    for item in send_adv_args:
                        if await client.send_adv_mesh_pdu(item):
                            ok_any = True
                    return ok_any
            return bool(await client.send_adv_mesh_pdu(send_adv_args))

        res = exec_fn(svc, payload)
        if asyncio.iscoroutine(res):
            res = await res
        return res if isinstance(res, bool) else True
    async def send_switch(self, node_id: str, key: int, state: bool) -> None:
        await self._run_client_cmd(node_id, lambda c: c.switch_command(int(key), bool(state)))
    async def send_number(self, node_id: str, key: int, value: float) -> None:
        await self._run_client_cmd(node_id, lambda c: c.number_command(int(key), float(value)))
    async def send_button(self, node_id: str, key: int) -> None:
        await self._run_client_cmd(node_id, lambda c: c.button_command(int(key)))
    async def send_light(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.light_command(int(key), **kwargs))
    async def send_select(self, node_id: str, key: int, option: str) -> None:
        await self._run_client_cmd(node_id, lambda c: c.select_command(int(key), str(option)))
    async def send_climate(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.climate_command(int(key), **kwargs))
    async def send_cover(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.cover_command(int(key), **kwargs))
    async def send_fan(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.fan_command(int(key), **kwargs))
    async def send_lock(self, node_id: str, key: int, command: Any, *, code: str | None = None) -> None:
        await self._run_client_cmd(node_id, lambda c: c.lock_command(int(key), command, code=code))
    async def send_text(self, node_id: str, key: int, state: str) -> None:
        await self._run_client_cmd(node_id, lambda c: c.text_command(int(key), str(state)))
    async def send_water_heater(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.water_heater_command(int(key), **kwargs))
    async def sweep_idle(self, now: float | None = None) -> list[str]:
        """Disconnect any node whose last_active exceeds idle_ttl_s (unless persistent)."""
        if self._persistent:
            return []
        ts = time.monotonic() if now is None else now
        closed: list[str] = []
        for node_id, rt in list(self._nodes.items()):
            if rt.connected and rt.reconnect_logic is None and (ts - rt.last_active) >= self._idle_ttl_s:
                await self.disconnect(node_id)
                closed.append(node_id)
        return closed
    def _ensure_reaper(self) -> None:
        if self._persistent:
            return
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reaper_task = loop.create_task(self._reaper_loop(), name="unihome_esphome_reaper")
    async def _reaper_loop(self) -> None:
        cur = asyncio.current_task()
        try:
            while not self._persistent and any(rt.connected for rt in self._nodes.values()):
                await asyncio.sleep(min(30.0, self._idle_ttl_s / 2))
                await self.sweep_idle()
        except asyncio.CancelledError:
            pass
        finally:
            if self._reaper_task is cur:
                self._reaper_task = None
    async def async_close(self) -> None:
        """Stop background reaper, reconnect loops, and disconnect every open ESPHome client."""
        self._persistent_started = False
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper_task
        self._reaper_task = None
        for node_id, rt in list(self._nodes.items()):
            if rt.connected or rt.reconnect_logic is not None or rt.client is not None:
                await self.disconnect(node_id)
        pending = [t for t in self._bg_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
    @staticmethod
    def _entities_by_name(rt: _NodeRuntime) -> dict[str, int]:
        if rt._entities_override is not None:
            if rt._by_name_keys is None or rt._by_name_keys != rt._entities_override.keys():
                rt._by_name = {meta["name"]: key for key, meta in rt._entities_override.items()}
                rt._by_name_keys = set(rt._entities_override)
            return rt._by_name
        if rt._by_name_keys is None or rt._by_name_keys != rt.raw_infos.keys():
            rt._by_name = {
                str(getattr(info, "name", "") or ""): key
                for key, info in rt.raw_infos.items()
            }
            rt._by_name_keys = set(rt.raw_infos)
        return rt._by_name
    def snapshot_node(self, node_id: str) -> dict[str, Any]:
        """Return JSON-serializable status & curated metrics for *node_id*."""
        rt = self._nodes[node_id]
        metrics: dict[str, Any] = {}
        switches: list[dict[str, Any]] = []
        by_name = self._entities_by_name(rt)
        entity_items = rt.iter_entity_meta()

        for raw_name, metric_key, unit, precision in ESP_FIELDS:
            key = by_name.get(raw_name)
            if key is None or not rt.has_state(key):
                continue
            val = rt.get_state(key)
            if isinstance(val, (int, float)) and precision >= 0:
                val = round(float(val), precision) if precision > 0 else round(float(val))
            metrics[metric_key] = {"name": raw_name, "value": val, "unit": unit}

        _AQ_TRIGGER_METRICS = ("co2", "pm25", "pm10", "tvoc", "ch2o", "aqi")
        curated_metrics: dict[str, Any] = {}
        for key, meta in entity_items:
            if not rt.has_state(key):
                continue
            raw_st = rt.raw_states.get(key)
            if raw_st is not None and bool(getattr(raw_st, "missing_state", False)):
                continue
            matched_metric = _match_curated_sensor_metric(meta)
            if matched_metric is None:
                continue
            metric_key, unit, precision = matched_metric
            if metric_key in metrics or metric_key in curated_metrics:
                continue
            val = rt.get_state(key)
            if val is None or (isinstance(val, float) and math.isnan(val)):
                continue
            if isinstance(val, (int, float)) and precision >= 0:
                val = round(float(val), precision) if precision > 0 else round(float(val))
            curated_metrics[metric_key] = {
                "name": meta["name"] or meta["object_id"] or str(key),
                "value": val,
                "unit": unit,
            }
        if any(k in curated_metrics for k in _AQ_TRIGGER_METRICS):
            metrics.update(curated_metrics)

        seen_sw_keys: set[int] = set()
        for sw_name in SWITCH_ALLOWED:
            key = by_name.get(sw_name)
            if key is not None:
                seen_sw_keys.add(key)
                switches.append({"name": sw_name, "state": bool(rt.get_state(key, False))})
        for key, meta in entity_items:
            if key in seen_sw_keys:
                continue
            sw_name = meta.get("name") or meta.get("object_id") or ""
            if sw_name and _is_card_power_switch(sw_name, meta):
                seen_sw_keys.add(key)
                switches.append({"name": sw_name, "state": bool(rt.get_state(key, False))})

        ranked_entities: list[tuple[tuple[int, str], dict[str, Any]]] = []
        for key, meta in entity_items:
            if not rt.has_state(key):
                continue
            raw_st = rt.raw_states.get(key)
            if raw_st is not None and bool(getattr(raw_st, "missing_state", False)):
                continue
            val = rt.get_state(key)
            if val is None or (isinstance(val, float) and math.isnan(val)):
                continue
            if isinstance(val, bool):
                state_str = "on" if val else "off"
            elif isinstance(val, float):
                dec = meta.get("accuracy_decimals")
                if isinstance(dec, int) and not isinstance(dec, bool) and 0 <= dec <= 6:
                    state_str = f"{val:.{dec}f}"
                else:
                    state_str = f"{round(val, 2):g}"
            else:
                state_str = str(val)
                if len(state_str) > 120:
                    state_str = state_str[:117] + "..."
            ranked_entities.append((
                _entity_card_priority(meta),
                {
                    "name": meta["name"] or meta["object_id"] or str(key),
                    "state": state_str,
                    "unit": meta.get("unit", ""),
                    "kind": meta["kind"],
                },
            ))
        ranked_entities.sort(key=lambda item: item[0])
        live_entities = [item[1] for item in ranked_entities[:16]]

        dinfo = rt.device_info
        return {
            "node_id": rt.spec.node_id,
            "name": rt.spec.name,
            "friendly_name": rt.spec.friendly_name,
            "host": rt.spec.host,
            "port": rt.spec.port,
            "mac": rt.spec.mac or str(dinfo.get("mac_address") or "").upper(),
            "esphome_version": str(dinfo.get("esphome_version") or ""),
            "model": str(dinfo.get("model") or ""),
            "manufacturer": str(dinfo.get("manufacturer") or ""),
            "project": rt.spec.project,
            "yaml_path": rt.spec.yaml_path,
            "ha_entry_id": rt.spec.ha_entry_id,
            "persistent": self._persistent,
            "connected": self._client_is_alive(rt),
            "last_error": rt.last_error,
            "entity_count": rt.entity_count(),
            "services": sorted(rt.services),
            "bluetooth_proxy_feature_flags": int(
                dinfo.get("bluetooth_proxy_feature_flags") or 0
            ),
            "ble_slots_free": rt.ble_slots_free,
            "ble_slots_limit": rt.ble_slots_limit,
            "adv_rx_per_s": round(rt.adv_rx_per_s, 2),
            "supports_mesh_service": rt.supports_mesh_service,
            "metrics": metrics,
            "switches": switches,
            "live_entities": live_entities,
        }
    def snapshot_all(self) -> list[dict[str, Any]]:
        return [self.snapshot_node(nid) for nid in self._nodes]
