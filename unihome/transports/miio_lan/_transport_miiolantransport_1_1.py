# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiioLanTransportSplitMixin1:
    __slots__ = ()

    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest per-device wire RTT (ms) measured for ``did``."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return self.subscribe
    def has_push(self, did: str) -> bool:
        """Push is live for this device right now (else it still needs polling)."""
        dev = self._devs.get(did)
        if dev is not None:
            return bool(dev.subscribed and dev.online is not False)
        child = self._children.get(did)
        if child is not None:
            parent = self._devs.get(child.parent_did)
            return bool(
                child.uplink_seen
                and parent is not None
                and parent.subscribed
                and parent.online is not False
            )
        return False
    def has_verified_push(self, did: str) -> bool:
        """Return True only when LAN subscription is active AND an uplink push was actually observed."""
        dev = self._devs.get(did)
        if dev is not None:
            return bool(dev.subscribed and dev.uplink_seen and dev.online is not False)
        return self.has_push(did)
    def _record_pushed_key(self, did: str, siid: int, piid: int, now: float) -> None:
        key_ts = getattr(self, "_pushed_key_ts", None)
        if key_ts is None:
            key_ts = self._pushed_key_ts = {}
        dmap = key_ts.get(did)
        if dmap is None:
            if len(key_ts) >= 4096:
                return
            dmap = key_ts[did] = {}
        if (siid, piid) in dmap or len(dmap) < 128:
            dmap[(siid, piid)] = now
    def _clear_pushed_keys(self, did: str) -> None:
        key_ts = getattr(self, "_pushed_key_ts", None)
        if key_ts is None:
            return
        key_ts.pop(did, None)
        children = getattr(self, "_children", None)
        if children:
            for cdid, child in children.items():
                if child.parent_did == did:
                    key_ts.pop(cdid, None)
    def has_pushed_key(
        self, did: str, siid: int, piid: int, *, max_age_s: float | None = None
    ) -> bool:
        """Return True when LAN push is active and *(siid, piid)* was pushed on uplink."""
        if not self.has_push(did):
            return False
        key_ts = getattr(self, "_pushed_key_ts", None)
        if not key_ts:
            return False
        ts = (key_ts.get(did) or {}).get((siid, piid))
        if ts is None:
            return False
        if max_age_s is not None and (time.monotonic() - ts) > max_age_s:
            return False
        return True
    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._udp is not None:
            return
        from unihome.core.customizes import miio2miot

        if (
            not miio2miot._use_rodata()
            and miio2miot._data.cache_info().currsize == 0
            and any(
                not i.extra.get("miio_legacy_map") and not is_roborock_miio(i.model) and i.model
                for i in self._configured
            )
        ):
            await asyncio.to_thread(miio2miot._data)
        from unihome.net.io_hub import get_io_hub, io_hub_enabled

        loop = asyncio.get_running_loop()
        self._loop = loop
        self._native_hub = None
        self._native_bus_id = None
        if (
            io_hub_enabled("miio_lan")
            and "create_datagram_endpoint" not in getattr(loop, "__dict__", {})
        ):
            hub = get_io_hub()
            if hub is not None:
                try:
                    bid, local_addr = hub.open_miio_bus(
                        self.bind_host,
                        0,
                        subscriber=self.subscriber if self.subscribe else None,
                        on_hello=self._on_native_miio_hello,
                        on_msg=self._on_native_miio_msg,
                        on_raw=self._on_native_miio_raw,
                        on_closed=self._on_native_miio_closed,
                    )
                    self._native_hub = hub
                    self._native_bus_id = bid
                    self._udp = _IoHubMiioDatagramTransport(hub, bid, local_addr)
                except (NotImplementedError, OSError, RuntimeError):
                    self._native_hub = None
                    self._native_bus_id = None
                    self._udp = None
        if self._udp is None:
            self._udp, _ = await loop.create_datagram_endpoint(
                lambda: _Proto(self), local_addr=(self.bind_host, 0))
        if self._unsub_devices is None:
            self._unsub_devices = self.bus.subscribe(DEVICES, self._on_bus_devices)
        for info in self._configured:
            self.add_device(info)
        self._configured.clear()
        for sub in self._configured_children:
            self.add_subdevice(sub)
        self._configured_children.clear()
        self.health.connected = True
        self.health.state = "connected"
        if self.subscribe:
            child_parents = {c.parent_did for c in self._children.values()}
            for idx, dev in enumerate(self._devs.values()):
                delay = 0.0 if dev.info.did in child_parents else min(0.5, idx * 0.02)
                self._start_keepalive(dev, delay=delay)
        if self._ip_missing:
            self._spawn(self.rediscover_stale(min_interval=60.0))
    async def stop(self) -> None:
        await finish_cleanup(self._stop())
    async def _stop(self) -> None:
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        tasks = [t for t in self._tasks if not t.done()]
        for dev in self._devs.values():
            if dev.ka_task is not None:
                tasks.append(dev.ka_task)
                dev.ka_task = None
            if dev.map_task is not None:
                tasks.append(dev.map_task)
                dev.map_task = None
            dev.subscribed = False
            dev.uplink_seen = False
            self._clear_pushed_keys(dev.info.did)
        await cancel_tasks(tasks, exclude_current=False)
        self._tasks.clear()
        self._native_hub = None
        self._native_bus_id = None
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        for fut in (*self._pending.values(), *self._hello_wait.values()):
            if not fut.done():
                fut.set_exception(TransportError("transport stopped"))
        self._pending.clear()
        self._hello_wait.clear()
        self._rehome_probes.clear()
        self._ip_missing.clear()
        self._seen_uplink.clear()
        self._last_uplink_prune = 0.0
        self._last_rediscover = 0.0
        self._rediscover_step = 0
        self._last_subnet_wake.clear()
        self._last_subnet_wake_offline.clear()
        self._last_op_rtt_ms.clear()
        self._loop = None
        self.health.connected = False
        self.health.state = "idle"
    @property
    def local_addr(self) -> tuple[str, int] | None:
        return self._udp.get_extra_info("sockname")[:2] if self._udp else None
    # ------------------------------------------------------------ devices
    def add_device(self, info: DeviceInfo) -> bool:
        """Register a configured device. Returns False if ip/token unusable."""
        if self._udp is None:
            self._configured.append(info)
            return True
        if (
            info.did.startswith("blt.")
            or info.parent_did
            or (info.protocol or "").strip().lower() in ("ble", "bt", "mesh", "zigbee", "subdevice")
        ):
            return False
        ip = normalize_ip(info.ip)
        if ip is None:
            if info.token and info.did.isdigit():
                try:
                    token_bytes(info.token)
                except ValueError:
                    _LOG.warning("miio %s: invalid token (redacted)", info.did)
                    return False
                self._ip_missing[int(info.did)] = info
            return False
        if not info.token:
            return False
        try:
            codec = Codec(info.token)
        except ValueError:
            _LOG.warning("miio %s: invalid token (redacted)", info.did)
            return False
        addr = (ip, int(info.extra.get("miio_port", PORT)))
        saved_children: dict[str, _ChildDev] = {}
        saved_pending: list[DeviceInfo] = []
        existing = self._devs.get(info.did)
        if existing is not None:
            if info.did.isdigit():
                self._ip_missing.pop(int(info.did), None)
            if existing.codec._token == codec._token:
                if addr != existing.addr and (
                    existing.last_seen == 0.0
                    or existing.online is False
                    or existing.fails > 0
                    or existing.rpc_fails > 0
                    or existing.dead_until > 0.0
                ):
                    self._rehome_dev(existing, addr)
                keep_ip = existing.addr[0]
                existing.info = replace(info, ip=keep_ip)
                if info.extra.get("miio_legacy"):
                    existing.legacy = True
                existing.is_roborock = is_roborock_miio(info.model)
                explicit_map = _legacy_map(info)
                if explicit_map:
                    existing.legacy_map = explicit_map
                if info.model:
                    self._populate_legacy_map(existing)
                else:
                    self._apply_read_hints(existing, None)
                if self.subscribe and info.did not in self._excluded and (
                    existing.ka_task is None or existing.ka_task.done()
                ):
                    self._start_keepalive(existing)
                self._attach_pending_children(info.did)
                self._rediscover_step = 0
                return True
            saved_children = {
                c_did: c for c_did, c in self._children.items() if c.parent_did == info.did
            }
            saved_pending = list(self._pending_children.get(info.did, ()))
            self.remove_device(info.did)
        elif info.did.isdigit():
            self._ip_missing.pop(int(info.did), None)
        dev = _Dev(info=info, codec=codec, addr=addr,
                   sem=_PrioritySemaphore(self.max_inflight),
                   legacy=True if info.extra.get("miio_legacy") else None,
                   legacy_map=_legacy_map(info) or None,
                   is_roborock=is_roborock_miio(info.model))
        if info.model:
            self._populate_legacy_map(dev)
        else:
            self._apply_read_hints(dev, None)
        self._devs[info.did] = dev
        self._by_addr.setdefault(addr, []).append(dev)
        if info.did.isdigit():
            self._by_did_int[int(info.did)] = dev
        self._sync_native_miio_peer(dev)
        if self.subscribe and info.did not in self._excluded:
            self._start_keepalive(dev)
        if saved_children and not (info.model or "").strip().lower().startswith(_CHILD_UNSUPPORTED_GW_PREFIXES):
            for c_did, child in saved_children.items():
                self._children.setdefault(c_did, child)
        if saved_pending:
            self._pending_children.setdefault(info.did, []).extend(saved_pending)
        self._attach_pending_children(info.did)
        self._rediscover_step = 0
        return True
    def _attach_pending_children(self, parent_did: str) -> None:
        for child in self._pending_children.pop(parent_did, ()):
            self.add_subdevice(child)
    def add_subdevice(self, info: DeviceInfo) -> bool:
        """Register a child device reachable over its Wi-Fi gateway's miio MIoT RPC."""
        if self._udp is None:
            self._configured_children.append(info)
            return True
        if (
            not info.parent_did
            or info.did.startswith("blt.")
            or (info.protocol or "").strip().lower() in ("ble", "bt", "mesh")
            or info.did in self._devs
        ):
            return False
        parent = self._devs.get(info.parent_did)
        if parent is None:
            pending = self._pending_children.setdefault(info.parent_did, [])
            if all(existing.did != info.did for existing in pending):
                pending.append(info)
            return False
        if (parent.info.model or "").strip().lower().startswith(_CHILD_UNSUPPORTED_GW_PREFIXES):
            return False
        existing_child = self._children.get(info.did)
        if existing_child is not None and existing_child.parent_did == info.parent_did:
            existing_child.info = info
            existing_child.hints_applied = False
            self._populate_child_hints(existing_child)
            return True
        child = _ChildDev(info=info, parent_did=info.parent_did)
        self._populate_child_hints(child)
        self._children[info.did] = child
        if self.subscribe and parent.info.did not in self._excluded and (
            parent.ka_task is None or parent.ka_task.done()
        ):
            self._start_keepalive(parent, delay=0.0)
        return True
    @staticmethod
    def _apply_mm_rules(
        dev: _Dev,
        mm: Any,
        cache: dict[
            str,
            tuple[
                Mapping[tuple[int, int], str] | None,
                Mapping[tuple[int, int], Any] | None,
                Mapping[tuple[int, int], Any] | None,
            ],
        ] | None = None,
    ) -> None:
        if mm is None:
            return
        model = mm.model
        entry = cache.get(model) if cache is not None and model else None
        if entry is None:
            lrules = MappingProxyType(mm.rules) if mm.rules else None
            lmap = MappingProxyType({k: r.prop for k, r in mm.rules.items()}) if mm.rules else None
            arules = MappingProxyType(mm.actions) if mm.actions else None
            entry = (lmap, lrules, arules)
            if cache is not None and model:
                if len(cache) >= 512:
                    cache.clear()
                cache[model] = entry
        lmap, lrules, arules = entry
        if not dev.legacy_map and not dev.is_roborock and lmap is not None:
            dev.legacy_rules = lrules
            dev.legacy_map = lmap
        if not dev.action_rules and arules is not None:
            dev.action_rules = arules
    @staticmethod
    def _apply_read_hints(target: _Dev | _ChildDev, opts: Mapping[str, Any] | None) -> None:
        extra = getattr(target.info, "extra", None)
        raw_cp = extra.get("chunk_properties") if isinstance(extra, Mapping) else None
        if raw_cp is None and isinstance(opts, Mapping):
            raw_cp = opts.get("chunk_properties")
        prev_batch = target.batch_size
        if raw_cp is not None and not isinstance(raw_cp, bool):
            with contextlib.suppress(TypeError, ValueError):
                cp_val = int(raw_cp)
                if cp_val >= 1:
                    target.batch_size = min(BATCH, cp_val)
        if target.batch_size < prev_batch:
            target.rpc_fails = 0
            target.rpc_backoff_until = 0.0
        if hasattr(target, "parallel_ok"):
            if target.batch_size <= 1:
                target.parallel_ok = False
            elif isinstance(opts, Mapping):
                pu = opts.get("parallel_updates")
                if isinstance(pu, int) and not isinstance(pu, bool) and pu == 1:
                    target.parallel_ok = False
    @staticmethod
    def _resolve_model_bundle(model: str) -> tuple[Any, dict[str, Any]]:
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes.store import load_customizes

        return miio2miot.for_model(model), load_customizes().model_options(model)
    def _populate_child_hints(self, child: _ChildDev) -> None:
        from unihome.core.customizes import store as customizes_store

        self._apply_read_hints(child, None)
        if not child.info.model:
            child.hints_applied = True
            return
        if customizes_store._shipped.cache_info().currsize > 0:
            self._apply_read_hints(child, customizes_store.load_customizes().model_options(child.info.model))
            child.hints_applied = True
    async def _load_child_hints(self, child: _ChildDev) -> None:
        from unihome.core.customizes import store as customizes_store

        if child.info.model:
            if customizes_store._shipped.cache_info().currsize > 0:
                opts = customizes_store.load_customizes().model_options(child.info.model)
            else:
                _, opts = await asyncio.to_thread(self._resolve_model_bundle, child.info.model)
            self._apply_read_hints(child, opts)
        else:
            self._apply_read_hints(child, None)
        child.hints_applied = True
    def _populate_legacy_map(self, dev: _Dev) -> None:
        """Resolve shipped miio2miot mapping & customizes hints; offloads cold JSON load off-loop."""
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes import store as customizes_store

        self._apply_read_hints(dev, None)
        if (
            (miio2miot._use_rodata() or miio2miot._data.cache_info().currsize > 0)
            and (customizes_store._use_rodata() or customizes_store._shipped.cache_info().currsize > 0)
        ):
            mm, opts = self._resolve_model_bundle(dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            mm, opts = self._resolve_model_bundle(dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
            return
        if dev.map_task is None or dev.map_task.done():
            dev.map_task = loop.create_task(self._apply_miio2miot(dev))
    async def _apply_miio2miot(self, dev: _Dev) -> None:
        try:
            mm, opts = await asyncio.to_thread(self._resolve_model_bundle, dev.info.model)
            self._apply_mm_rules(dev, mm, self._shared_mm_rules)
            self._apply_read_hints(dev, opts)
        finally:
            dev.map_task = None
    async def async_refresh_model_hints(self) -> None:
        """Re-apply per-model read hints and miio2miot maps across active devices."""
        from unihome.core.customizes import miio2miot
        from unihome.core.customizes import store as customizes_store

        self._shared_mm_rules.clear()
        for dev in list(self._devs.values()):
            if dev.info.model:
                if (
                    (miio2miot._use_rodata() or miio2miot._data.cache_info().currsize > 0)
                    and (customizes_store._use_rodata() or customizes_store._shipped.cache_info().currsize > 0)
                ):
                    mm, opts = self._resolve_model_bundle(dev.info.model)
                else:
                    mm, opts = await asyncio.to_thread(self._resolve_model_bundle, dev.info.model)
                explicit_lmap = _legacy_map(dev.info)
                dev.legacy_map = explicit_lmap or None
                if not explicit_lmap:
                    dev.legacy_rules = None
                dev.action_rules = None
                self._apply_mm_rules(dev, mm, self._shared_mm_rules)
                self._apply_read_hints(dev, opts)
            else:
                self._apply_read_hints(dev, None)
        for child in list(self._children.values()):
            await self._load_child_hints(child)
    async def _ensure_legacy_map(self, dev: _Dev) -> None:
        task = dev.map_task
        if task is not None and not task.done():
            await asyncio.shield(task)
    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Stop LAN push probing for excluded DIDs and resume for newly included ones."""
        self._excluded = normalize_excluded(excluded)
        for did, dev in list(self._devs.items()):
            if did in self._excluded:
                dev.subscribed = False
                dev.uplink_seen = False
                self._clear_pushed_keys(did)
                if dev.ka_task is not None and not dev.ka_task.done():
                    dev.ka_task.cancel()
                dev.ka_task = None
            elif self.subscribe and self._udp is not None and (dev.ka_task is None or dev.ka_task.done()):
                self._start_keepalive(dev)
        self._refresh_transport_rtt()
    def remove_device(self, did: str) -> None:
        if did.isdigit():
            self._ip_missing.pop(int(did), None)
        self._last_op_rtt_ms.pop(did, None)
        self._children.pop(did, None)
        self._pending_children.pop(did, None)
        for child_did in [c_did for c_did, c in self._children.items() if c.parent_did == did]:
            del self._children[child_did]
            self._last_op_rtt_ms.pop(child_did, None)
        if self._native_hub is not None and self._native_bus_id is not None:
            self._native_hub.miio_remove_peer(self._native_bus_id, did)
        dev = self._devs.pop(did, None)
        if dev is not None:
            if did.isdigit():
                self._by_did_int.pop(int(did), None)
            peers = self._by_addr.get(dev.addr)
            if peers is not None:
                peers[:] = [d for d in peers if d is not dev]
                if not peers:
                    self._by_addr.pop(dev.addr, None)
                    for pk in [pk for pk in self._pending if pk[0] == dev.addr]:
                        fut = self._pending.pop(pk)
                        if not fut.done():
                            fut.set_exception(NotSupported(f"miio: device {did} removed"))
            hfut = self._hello_wait.pop((dev.addr, did), None)
            if hfut is not None and not hfut.done():
                hfut.set_exception(NotSupported(f"miio: device {did} removed"))
            for uk in [uk for uk in self._seen_uplink if uk[0] == did]:
                del self._seen_uplink[uk]
            if dev.ka_task is not None:
                dev.ka_task.cancel()
                dev.ka_task = None
            if dev.map_task is not None:
                dev.map_task.cancel()
                dev.map_task = None
            self._refresh_transport_rtt()
    def _rehome_dev(self, dev: _Dev, new_addr: tuple[str, int]) -> None:
        """Update device IP/port in-place when its DID answers HELLO from a new DHCP IP."""
        old_addr = dev.addr
        if old_addr == new_addr:
            return
        peers = self._by_addr.get(old_addr)
        if peers is not None:
            peers[:] = [d for d in peers if d is not dev]
            if not peers:
                self._by_addr.pop(old_addr, None)
                for pk in [pk for pk in self._pending if pk[0] == old_addr]:
                    fut = self._pending.pop(pk)
                    self._pending.setdefault((new_addr, pk[1]), fut)
        hfut = self._hello_wait.pop((old_addr, dev.info.did), None)
        if hfut is not None and not hfut.done():
            self._hello_wait.setdefault((new_addr, dev.info.did), hfut)
        dev.addr = new_addr
        dev.info.ip = new_addr[0]
        dev.last_hello = None
        dev.dev_stamp = 0
        dev.stamp_base = 0.0
        dev.subscribed = False
        dev.uplink_seen = False
        self._clear_pushed_keys(dev.info.did)
        dev.sub_ts = 0
        dev.sub_unsupported = False
        dev.plain_hellos = 0
        dev.sub_retry_after = 0.0
        dev.dead_until = 0.0
        dev.fails = 0
        dev.rpc_unsupported = False
        dev.rpc_unsupported_until = 0.0
        dev.rpc_fails = 0
        dev.rpc_backoff_until = 0.0
        self._by_addr.setdefault(new_addr, []).append(dev)
        self._sync_native_miio_peer(dev)
        _LOG.info("miio %s (%s): re-homed LAN IP %s -> %s", dev.info.did, dev.info.model, old_addr[0], new_addr[0])
    def _sync_native_miio_peer(self, dev: _Dev) -> None:
        hub = getattr(self, "_native_hub", None)
        bid = getattr(self, "_native_bus_id", None)
        if hub is None or bid is None:
            return
        with contextlib.suppress(Exception):
            hub.miio_upsert_peer(
                bid,
                dev.info.did,
                int(dev.did_int or 0) & 0xFFFFFFFFFFFFFFFF,
                dev.addr[0],
                dev.addr[1],
                dev.codec._token,
                auto_ack_uplink=bool(self.subscribe),
                prop_diff_enabled=True,
            )
    def _on_bus_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        src, infos = parsed
        if src is self.kind:
            return
        for info in infos:
            did = getattr(info, "did", None)
            ip = normalize_ip(getattr(info, "ip", None))
            if not did or ip is None:
                continue
            if did.isdigit() and int(did) in self._ip_missing:
                pending_info = self._ip_missing[int(did)]
                tok = getattr(info, "token", None) or pending_info.token
                self.add_device(replace(pending_info, ip=ip, token=tok))
                continue
            existing = self._devs.get(did)
            if existing is None:
                continue
            extra = getattr(info, "extra", None) or {}
            port = int(extra.get("miio_port", existing.addr[1]))
            new_addr = (ip, port)
            if new_addr != existing.addr and (
                existing.last_seen == 0.0
                or existing.online is False
                or existing.fails > 0
                or existing.rpc_fails > 0
                or existing.dead_until > 0.0
            ):
                self._rehome_dev(existing, new_addr)
                if self.subscribe and did not in self._excluded and (
                    existing.ka_task is None or existing.ka_task.done()
                ):
                    self._start_keepalive(existing)
    def _broadcast_targets(
        self, extra_addr: str = "255.255.255.255", *, include_global: bool = True
    ) -> list[str]:
        """Subnet ``/24`` broadcast addresses for known private IPv4 devices, or ``extra_addr`` when none."""
        targets: list[str] = []
        seen: set[str] = set()
        for d in self._devs.values():
            try:
                addr = ipaddress.ip_address(str(d.addr[0]).strip())
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Address) and addr.is_private and not addr.is_loopback:
                bcast = str(ipaddress.IPv4Network(f"{addr}/24", strict=False).broadcast_address)
                if bcast not in seen:
                    seen.add(bcast)
                    targets.append(bcast)
        if (
            extra_addr
            and (include_global or not targets or extra_addr != "255.255.255.255")
            and extra_addr not in seen
        ):
            targets.append(extra_addr)
        return targets
    def _rediscover_cooldown(self, min_interval: float) -> float:
        if min_interval <= 0.0:
            return 0.0
        if self._rediscover_step > 0:
            idx = min(self._rediscover_step - 1, len(_REDISCOVER_BACKOFF) - 1)
            return max(min_interval, _REDISCOVER_BACKOFF[idx])
        return min_interval
    def _enable_broadcast(self) -> None:
        if self._udp is None:
            return
        sock = self._udp.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError, AttributeError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    def _maybe_send_subnet_wake(self, dev: _Dev, *, offline_recovery: bool = False) -> bool:
        """Send a rate-limited directed ``/24`` broadcast probe to bypass expired/incomplete ARP."""
        if self._udp is None or dev.last_seen <= 0.0:
            return False
        target = _dev_broadcast_addr(dev)
        if target is None:
            return False
        bcast_ip = target[0]
        now = time.monotonic()
        if offline_recovery:
            last = max(
                self._last_subnet_wake.get(bcast_ip, 0.0),
                self._last_subnet_wake_offline.get(bcast_ip, 0.0),
            )
            if last > 0.0 and (now - last) < _SUBNET_WAKE_OFFLINE_COOLDOWN_S:
                return False
            table = self._last_subnet_wake_offline
        else:
            last = self._last_subnet_wake.get(bcast_ip, 0.0)
            if last > 0.0 and (now - last) < _SUBNET_WAKE_COOLDOWN_S:
                return False
            table = self._last_subnet_wake
        if len(table) >= 64 and bcast_ip not in table:
            table.clear()
        table[bcast_ip] = now
        self._enable_broadcast()
        with contextlib.suppress(TransportError, OSError):
            self._send(self._probe, target)
        return True
