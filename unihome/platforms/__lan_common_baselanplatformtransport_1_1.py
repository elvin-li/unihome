# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if '_lan_common' == '__init__' else _il.import_module('._lan_common', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BaseLanPlatformTransportSplitMixin1:
    __slots__ = ()

    def _init_configs(
        self,
        bus: EventBus,
        configs: Any,
        cfg_cls: type[Any],
        *,
        spec_loader: Any = None,
        default_confirm: float = 6.0,
        default_poll: float = 4.0,
        confirm_window: float | None = None,
        poll_interval: float | None = None,
        readback_delay: float = 0.8,
        clock: Callable[[], float] = time.monotonic,
        multi_suffix: str = ":lan",
    ) -> list[Any]:
        cfg_list = [configs] if isinstance(configs, cfg_cls) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"{self.platform_name}:{first.host}:{first.port}"
            if (len(cfg_list) == 1 or multi_suffix == "") and first is not None
            else f"{self.platform_name}{multi_suffix}"
        )
        BaseLanPlatformTransport.__init__(
            self,
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=(
                confirm_window
                if confirm_window is not None
                else (getattr(first, "confirm_window", default_confirm) if first is not None else default_confirm)
            ),
            poll_interval=(
                poll_interval
                if poll_interval is not None
                else (getattr(first, "poll_interval", default_poll) if first is not None else default_poll)
            ),
            post_write_readback_delay=readback_delay,
            clock=clock,
        )
        return cfg_list
    def _record_rtt_since(self, t0: float) -> float:
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return rtt_ms
    @staticmethod
    def _update_dev_mac(dev: ManagedLanDevice, raw_mac: str, *, lower_compact: bool = False) -> None:
        if raw_mac:
            compact = norm_mac_compact(raw_mac)
            dev.info.mac = norm_mac_colon(raw_mac)
            dev.info.extra["mac"] = compact.lower() if lower_compact else compact
    async def _attach_owned_http_session(
        self,
        clients_and_timeouts: Sequence[tuple[Any, float]],
        *,
        external_attr: bool = False,
    ) -> None:
        if self._external_session is not None or self._owned_session is not None or not clients_and_timeouts:
            return
        max_timeout = max(max(0.5, float(t)) for _, t in clients_and_timeouts)
        self._owned_session = make_lan_http_session(timeout=max_timeout)
        for client, _ in clients_and_timeouts:
            sess = getattr(client, "_session", None)
            if external_attr:
                if sess is not None and sess is not getattr(client, "_external_session", None) and not sess.closed:
                    with contextlib.suppress(Exception):
                        await sess.close()
                client._external_session = self._owned_session
                client._session = self._owned_session
            else:
                owns = bool(getattr(client, "_owns_session", False))
                if owns and sess is not None and not sess.closed:
                    with contextlib.suppress(Exception):
                        await sess.close()
                if sess is None or sess.closed or owns:
                    client._session = self._owned_session
                    client._owns_session = False
    async def _close_clients(
        self,
        clients: Iterable[Any] | None = None,
        *,
        clear_external: bool = False,
    ) -> None:
        target_clients = (
            [dev.meta.get("client") for dev in self._devices.values()]
            if clients is None
            else list(clients)
        )
        for client in target_clients:
            if client is None:
                continue
            with contextlib.suppress(Exception):
                await client.close()
            if self._owned_session is not None and getattr(client, "_session", None) is self._owned_session:
                client._session = None
                if clear_external:
                    client._external_session = None
        if self._owned_session is not None:
            sess = self._owned_session
            self._owned_session = None
            with contextlib.suppress(Exception):
                await sess.close()
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return True
    def has_push(self, did: str) -> bool:
        dev = self._devices.get(did)
        return bool(self._started and dev is not None and dev.online)
    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devices
    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devices.values()]
    def _register_spec(
        self,
        urn: str,
        doc: Mapping[str, Any] | Callable[[], Mapping[str, Any]],
        model: str,
    ) -> None:
        register_platform_spec(self._spec_loader, urn, doc, model)
    async def _on_device_offline(self, dev: ManagedLanDevice) -> None:
        if self._close_on_offline:
            client = dev.meta.get("client")
            if client is not None:
                await client.close()
    def _wake_poller(self) -> None:
        if self._wake_poll is not None:
            self._wake_poll.set()
    def _register_device(self, info: DeviceInfo, *, meta: Mapping[str, Any] | None = None) -> ManagedLanDevice:
        dev = self._devices.get(info.did)
        if dev is None:
            dev = ManagedLanDevice(info=info, meta=dict(meta or {}))
            self._devices[info.did] = dev
            if self._started:
                self.bus.publish(DEVICES, DevicesEvent(self.kind, [info], origin=self))
                self._wake_poller()
        else:
            dev.info = info
            if meta:
                dev.meta.update(meta)
        return dev
    def _set_online(self, dev: ManagedLanDevice, online: bool) -> None:
        if dev.online is not online:
            dev.online = online
            self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, online, self.kind, origin=self))
    def _publish_prop(self, did: str, prop: tuple[int, int], value: Any) -> None:
        self.bus.publish(
            PROP,
            PropValue(PropKey(did, prop[0], prop[1]), value, source=self.kind),
        )
    def _expire_pending(self, dev: ManagedLanDevice) -> None:
        dev.timer = None
        now = self._clock()
        expired = [p for p, (_, until) in dev.pending.items() if now >= until]
        for p in expired:
            pend_val, _ = dev.pending.pop(p)
            if p in dev.values and dev.values[p] != pend_val:
                self._publish_prop(dev.info.did, p, dev.values[p])
        self._arm_pending(dev)
    def _arm_pending(self, dev: ManagedLanDevice) -> None:
        if dev.timer is not None or not dev.pending:
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            soonest = min(until for _, until in dev.pending.values())
            delay = max(0.0, soonest - self._clock())
            dev.timer = loop.call_at(loop.time() + delay, self._expire_pending, dev)
    def _apply_reported(self, dev: ManagedLanDevice, props: Mapping[tuple[int, int], Any]) -> None:
        now = self._clock()
        dev.fail_streak = 0
        self._set_online(dev, True)
        record_connected(self.health, clock=self._clock)
        changed = False
        for prop, val in props.items():
            pend = dev.pending.get(prop)
            old_shown = pend[0] if pend is not None else dev.values.get(prop)
            was_known = prop in dev.values
            dev.values[prop] = val
            if pend is not None:
                if pend[0] == val or now >= pend[1]:
                    del dev.pending[prop]
                else:
                    continue
            if not was_known or val != old_shown:
                changed = True
                self._publish_prop(dev.info.did, prop, val)
        if changed:
            dev.idle_polls = 0
            dev.last_activity_at = now
            dev.next_poll_at = 0.0
        if not dev.pending and dev.timer is not None:
            dev.timer.cancel()
            dev.timer = None
    def _schedule_bg(self, coro: Any) -> None:
        spawn_bg_task(self._bg_tasks, coro)
    async def _poll_device(self, dev: ManagedLanDevice) -> None: ...
    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]: ...
    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        """Return True when a post-write confirmation readback poll is needed."""
        return bool(dev.pending)
    def _schedule_readback(self, dev: ManagedLanDevice) -> None:
        if not self._started or not self._should_schedule_readback(dev):
            return
        if dev.readback_timer is not None:
            dev.readback_timer.cancel()
            dev.readback_timer = None
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            dev.readback_timer = loop.call_at(
                loop.time() + self._readback_delay, self._trigger_readback, dev
            )
    def _trigger_readback(self, dev: ManagedLanDevice) -> None:
        dev.readback_timer = None
        if not self._started or dev.info.did not in self._devices:
            return
        self._schedule_bg(self._poll_one(dev, force=True))
    async def _poll_one(
        self, dev: ManagedLanDevice, sem: asyncio.Semaphore | None = None, *, force: bool = False
    ) -> None:
        if not self._started:
            return
        now = self._clock()
        if not force and (dev.next_poll_at > now or dev.readback_timer is not None):
            return
        async with dev.poll_lock:
            if not self._started:
                return
            now = self._clock()
            if not force and (dev.next_poll_at > now or dev.readback_timer is not None):
                return
            prev_activity = dev.last_activity_at
            was_online = dev.online
            try:
                if sem is None:
                    await self._poll_device(dev)
                else:
                    async with sem:
                        if not self._started:
                            return
                        await self._poll_device(dev)
                dev.fail_streak = 0
                if dev.last_activity_at > prev_activity or was_online is not True or dev.pending:
                    dev.idle_polls = 0
                    dev.next_poll_at = 0.0
                else:
                    dev.idle_polls += 1
                    is_off = dev.values.get((2, 1)) is False
                    cap = self._max_off_idle_poll if is_off else self._max_idle_poll
                    if cap > self._poll_interval and dev.idle_polls >= 3:
                        step = min(dev.idle_polls - 2, 6 if is_off else 4)
                        delay = min(cap, self._poll_interval * (2 ** step))
                        dev.next_poll_at = self._clock() + delay
                    else:
                        dev.next_poll_at = 0.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                dev.fail_streak += 1
                base = max(0.5, self._poll_interval)
                cap = max(base * 6.0, self._max_idle_poll, min(120.0, base * 30.0))
                backoff = min(base * (2 ** min(dev.fail_streak - 1, 5)), cap)
                dev.next_poll_at = self._clock() + backoff
                self._set_online(dev, False)
                self._record_error(exc, disconnect=False)
                if dev.fail_streak == 3:
                    with contextlib.suppress(Exception):
                        await self._on_device_offline(dev)
    async def _run_poll_cycle(self) -> None:
        devs = list(self._devices.values())
        if len(devs) <= 1 or self._poll_concurrency <= 1:
            for dev in devs:
                if not self._started:
                    break
                await self._poll_one(dev)
            return
        sem = asyncio.Semaphore(self._poll_concurrency)
        await asyncio.gather(*(self._poll_one(dev, sem) for dev in devs))
    async def _poll_loop(self) -> None:
        while self._started:
            if self._wake_poll is not None:
                self._wake_poll.clear()
            await self._run_poll_cycle()
            if not self._started:
                break
            now = self._clock()
            due = [d.next_poll_at for d in self._devices.values() if d.next_poll_at > now]
            sleep_s = (
                (min(due) - now)
                if (self._devices and len(due) == len(self._devices))
                else self._poll_interval
            )
            wait_s = max(0.2, sleep_s)
            ev = self._wake_poll
            if ev is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(ev.wait(), timeout=wait_s)
            else:
                await asyncio.sleep(wait_s)
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.health.state = "connecting"
        self.health.connected = False
        if self._devices:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devices.values()], origin=self),
            )
        self._wake_poll = asyncio.Event()
        self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())
    async def stop(self) -> None:
        self._started = False
        self._wake_poller()
        await cancel_task(self._poll_task)
        self._poll_task = None
        self._wake_poll = None
        tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        await cancel_tasks(tasks, exclude_current=False)
        for dev in self._devices.values():
            if dev.timer is not None:
                dev.timer.cancel()
                dev.timer = None
            if dev.readback_timer is not None:
                dev.readback_timer.cancel()
                dev.readback_timer = None
            dev.pending.clear()
            dev.fail_streak = 0
            dev.next_poll_at = 0.0
            dev.idle_polls = 0
            dev.last_activity_at = 0.0
            dev.online = None
        self._last_op_rtt_ms.clear()
        self.health.state = "disabled"
        self.health.connected = False
        await self._close_clients(clear_external=self._clear_external_on_stop)
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        key_list = list(keys)
        for k in key_list:
            if k.did not in self._devices:
                raise NotSupported(f"{self.platform_name}: unknown device {k.did}")
        polled: set[str] = set()
        out: list[PropValue] = []
        for k in key_list:
            dev = self._devices[k.did]
            prop = (k.siid, k.piid)
            if (
                not dev.values
                and not dev.pending
                and k.did not in polled
                and (dev.online is not False or self._clock() >= dev.next_poll_at)
            ):
                polled.add(k.did)
                async with dev.poll_lock:
                    if not dev.values and not dev.pending:
                        with contextlib.suppress(Exception):
                            await self._poll_device(dev)
                            if self.health.rtt_ms_ewma is not None:
                                self._last_op_rtt_ms[k.did] = float(self.health.rtt_ms_ewma)
            val = dev.shown(prop)
            if val is None and prop not in dev.values:
                out.append(PropValue(k, None, code=CODE_NO_DATA, source=self.kind))
            else:
                out.append(PropValue(k, val, source=self.kind))
        return out
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        items = list(values)
        by_did: dict[str, list[PropValue]] = {}
        for pv in items:
            if pv.key.did not in self._devices:
                raise NotSupported(f"{self.platform_name}: unknown device {pv.key.did}")
            by_did.setdefault(pv.key.did, []).append(pv)
        codes: dict[tuple[str, int, int], int] = {}
        now = self._clock()

        async def _write_did(did: str, group: list[PropValue]) -> None:
            dev = self._devices[did]
            before: dict[tuple[int, int], Any] = {}
            was_known: dict[tuple[int, int], bool] = {}
            for pv in group:
                p = (pv.key.siid, pv.key.piid)
                known = p in dev.values or p in dev.pending
                was_known[p] = known
                before[p] = dev.shown(p)
                dev.pending[p] = (pv.value, now + self._confirm_window)
                if known and before[p] != pv.value:
                    self._publish_prop(did, p, pv.value)
            t_wire = self._clock()
            try:
                per_prop = await self._write_props(dev, group)
            except asyncio.CancelledError:
                for pv in group:
                    p = (pv.key.siid, pv.key.piid)
                    dev.pending.pop(p, None)
                    if p in dev.values and dev.shown(p) != pv.value:
                        self._publish_prop(did, p, dev.shown(p))
                raise
            except Exception as exc:
                self._record_error(exc)
                for pv in group:
                    p = (pv.key.siid, pv.key.piid)
                    dev.pending.pop(p, None)
                    if p in dev.values and dev.shown(p) != pv.value:
                        self._publish_prop(did, p, dev.shown(p))
                    codes[(did, p[0], p[1])] = CODE_TIMEOUT
                return
            self._last_op_rtt_ms[did] = max(0.0, (self._clock() - t_wire) * 1000.0)
            accepted = False
            for pv in group:
                p = (pv.key.siid, pv.key.piid)
                code = per_prop.get(p) if isinstance(per_prop, Mapping) else 0
                if code:
                    dev.pending.pop(p, None)
                    if p in dev.values and dev.shown(p) != pv.value:
                        self._publish_prop(did, p, dev.shown(p))
                    codes[(did, p[0], p[1])] = int(code)
                else:
                    if not was_known[p]:
                        self._publish_prop(did, p, pv.value)
                    codes[(did, p[0], p[1])] = 0
                    accepted = True
            self._arm_pending(dev)
            if accepted:
                dev.idle_polls = 0
                dev.last_activity_at = now
                if self._should_schedule_readback(dev):
                    if self._poll_task is None:
                        dev.next_poll_at = 0.0
                    self._schedule_readback(dev)
                elif self._poll_task is None:
                    dev.next_poll_at = 0.0

        if len(by_did) == 1:
            did, group = next(iter(by_did.items()))
            await _write_did(did, group)
        elif by_did:
            did_items = list(by_did.items())
            results = await asyncio.gather(
                *(_write_did(did, group) for did, group in did_items),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, asyncio.CancelledError):
                    raise res
            for (did, group), res in zip(did_items, results, strict=True):
                if isinstance(res, BaseException):
                    self._record_error(res)
                    dev = self._devices[did]
                    for pv in group:
                        p = (pv.key.siid, pv.key.piid)
                        dev.pending.pop(p, None)
                        if p in dev.values and dev.shown(p) != pv.value:
                            self._publish_prop(did, p, dev.shown(p))
                        codes[(did, p[0], p[1])] = CODE_TIMEOUT
        return [
            PropValue(
                pv.key,
                pv.value,
                code=codes.get((pv.key.did, pv.key.siid, pv.key.piid), CODE_TIMEOUT),
                source=self.kind,
            )
            for pv in items
        ]
    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        raise NotSupported(f"{self.platform_name}: no action {call.siid}.{call.aiid}")
    async def ping(self, did: str | None = None) -> float:
        if did is not None and did not in self._devices:
            raise NotSupported(f"{self.platform_name}: unknown device {did}")
        if did is not None:
            await self._poll_device(self._devices[did])
        elif not self.health.connected:
            raise TransportError(f"{self.platform_name} not connected")
        return float(self.health.rtt_ms_ewma or 0.0)
