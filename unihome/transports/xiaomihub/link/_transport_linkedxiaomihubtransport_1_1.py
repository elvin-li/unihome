# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _LinkedXiaomiHubTransportSplitMixin1:
    __slots__ = ()

    def is_device_confirmed_online(self, did: str) -> bool:
        """Return True once *did* has live push/read/write/avail confirmation within TTL."""
        if self._hub_did and (did == self._hub_did or self._resolve(did) == self._hub_did):
            return self._link() is not None and self._bridge_online is not False
        ts = self._confirmed_online_dids.get(did)
        return ts is not None and (time.monotonic() - ts) < _CONFIRMED_ONLINE_TTL_S
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return False for passive BLE ``blt.*``, proxy ``proxy.*``, disconnected links, or an offline bridge."""
        if did.startswith(("blt.", "proxy.")):
            return False
        if self._active == "mqtt" and self._fallback is not None:
            return self._fallback.is_device_offline_authoritative(did)
        return bool(self.health.connected) and self._active == "link" and self._bridge_online is not False
    def _mark_confirmed_online(self, did: str, *, emit: bool = True) -> bool:
        now = time.monotonic()
        dev = self._devs.get(did)
        was_offline = dev is not None and dev.online is False
        was_confirmed = self.is_device_confirmed_online(did)
        if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = now
        if was_offline and dev is not None and self._bridge_online is not False:
            dev.online = True
        if was_confirmed and not was_offline:
            return False
        if emit and not self._is_excluded(did):
            if dev is not None and self._bridge_online is not False:
                self._publish_avail(did, True, force=True)
        return True
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        rtt = self._last_op_rtt_ms.pop(did, None)
        if rtt is not None:
            return rtt
        if self._fallback is not None:
            return self._fallback.pop_op_rtt_ms(did)
        return None
    # ---- lifecycle ----------------------------------------------------
    @property
    def supports_push(self) -> bool:
        return True
    def is_local_mips_push(self, did: str) -> bool:
        """True when the local link (or MQTT bridge fallback) is actively pushing for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did)
            dev = self._devs.get(real) if real is not None else None
            return dev is not None and dev.extra.get("writable") is not False
        fb = self._fb_connected()
        return bool(fb and fb.is_local_mips_push(did))
    def _is_link_ble(self, real: str, dev: DeviceInfo | None) -> bool:
        if dev is not None and dev.extra.get("local_hub") is True:
            return True
        return real.startswith("blt.") or (
            dev is not None and str(getattr(dev, "protocol", "") or "").strip().lower() in ("ble", "bt")
        )
    def is_push_only_read(self, did: str) -> bool:
        """True when reads for *did* only consult local push cache."""
        if self._link() is not None:
            real = self._resolve(did)
            if real is None:
                return did.startswith("blt.")
            return self._is_link_ble(real, self._devs.get(real))
        fb = self._fb_connected()
        if fb is not None:
            return fb.is_push_only_read(did)
        return did.startswith("blt.")
    def has_push(self, did: str) -> bool:
        """True when push updates can deliver state for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did) or did
            dev = self._devs.get(real)
            if dev is not None and dev.extra.get("local_hub") is True:
                return self._link_online(dev)
            if self._is_link_ble(real, dev):
                return bool(
                    (dev is not None and self._link_online(dev))
                    or self._pushed_keys.get(real)
                    or real in self._pushed_event_dids
                )
            return True
        fb = self._fb_connected()
        return bool(fb and fb.has_push(did))
    def has_verified_push(self, did: str) -> bool:
        """True when live online push state or events have been received for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did) or did
            dev = self._devs.get(real)
            if dev is not None and dev.extra.get("local_hub") is True:
                return self._link_online(dev)
            if self._is_link_ble(real, dev):
                return bool(
                    dev is not None
                    and self._link_online(dev)
                    and (bool(self._pushed_keys.get(real)) or real in self._pushed_event_dids)
                )
            return True
        fb = self._fb_connected()
        return bool(fb and fb.has_verified_push(did))
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        """True when a local link push or snapshot recently populated ``(did, siid, piid)``."""
        if not self.can_reach(did):
            return False
        real = self._resolve(did) or did
        kmap = self._pushed_keys.get(real)
        if kmap:
            ts = kmap.get((siid, piid))
            if ts is not None and (max_age_s is None or (time.monotonic() - ts) <= float(max_age_s)):
                return True
        fb = self._fb_connected()
        return bool(fb and fb.has_pushed_key(did, siid, piid, max_age_s=max_age_s))
    async def start(self) -> None:
        if (
            self._tasks
            or self._unsub is not None
            or self._fb_task is not None
            or self._fallback is not None
            or not self.cfg.enabled
        ):
            return
        self._stopping = False
        self._state = "searching"
        self.health.state = "searching"
        self._unsub = self.bus.subscribe(busmod.DEVICES, self._on_outer_devices)
        try:
            if self._link_auto_discover and self.link_cfg.enabled:
                self._link_auto_discover = False
                self.link_cfg = await self.link_cfg.async_with_local_discovery(self._link_config_path)
            if self.link_cfg.enabled:
                self._tasks.append(asyncio.create_task(self._link_loop(), name="xhub-link"))
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self.link_cfg.first_wait_s):
                        await self._link_ready.wait()
            if not self._link_ready.is_set():
                # MQTT first sweep is bounded by the fallback; a link that comes up meanwhile wins
                fb_task = self._spawn_fallback()
                waiter = asyncio.ensure_future(self._link_ready.wait())
                try:
                    await asyncio.wait({fb_task, waiter}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    waiter.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await waiter
        except asyncio.CancelledError:
            await self.stop()
            raise
    async def stop(self) -> None:
        await finish_cleanup(self._stop())
    async def _stop(self) -> None:
        self._stopping = True
        if self._unsub:
            self._unsub()
            self._unsub = None
        await cancel_tasks((*self._tasks, self._fb_task), exclude_current=False)
        self._tasks, self._fb_task = [], None
        if self._grace:
            self._grace.cancel()
            self._grace = None
        client, self._client = self._client, None
        if client:
            await client.close()
        self._link_ready.clear()
        self._buffering_pushes = False
        self._early_pushes.clear()
        await self._stop_fallback()
        self._online.clear()
        self._known_dids.clear()
        self._did_by_nid.clear()
        self._pushed_keys.clear()
        self._pushed_event_dids.clear()
        self._hub_did = ""
        self._hub_meta.clear()
        self._active = None
        self._last_op_rtt_ms.clear()
        self.health.connected = False
        self.health.state = "idle"
        self._state = "stopped"
    @property
    def channel(self) -> str | None:
        """``link-unix`` / ``link-tcp`` / ``mqtt`` / None: the channel a request sent now uses.

        The router keys its latency and failure windows by it (``TransportRouter.stats_name``),
        so link and MQTT learn apart. A link that dropped but is not yet noticed by the session
        loop already reports MQTT (or None), since requests go to the fallback then."""
        link = self._link()
        if link is not None:
            return f"link-{link.endpoint.kind}"
        if self._fb_connected() is not None:
            return "mqtt"
        return None
    def status(self) -> dict[str, Any]:
        """Secret-free summary for the HA panel's link card."""
        fb = self._fallback
        fb_status = fb.status() if fb is not None else None
        is_link = self._active == "link"
        client = self._client
        return {
            "state": self._state,
            "channel": self.channel,
            "link": {
                "endpoint": client.endpoint.label if client and self._link_ready.is_set() else None,
                "server": client.server_name if client else None,
                "authenticated": bool(client and client.authenticated),
                "switches": self._switches,
            },
            "mqtt": fb_status,
            "bridge_online": self._bridge_online if is_link else (
                fb_status.get("bridge_online") if fb_status is not None else None
            ),
            "nodes": len(self._devs) if is_link else (
                fb_status.get("nodes", 0) if fb_status is not None else 0
            ),
            "error": self._last_error,
        }
    # ---- link session loop ---------------------------------------------
    def _endpoints(self) -> list[Endpoint]:
        lc = self.link_cfg
        out = [
            Endpoint("unix", p)
            for p in lc.socket_paths
            if len(p.encode("utf-8")) <= 103 and unix_socket_present(p)
        ]
        hosts: list[str] = []
        if lc.tcp_port:
            if lc.tcp_loopback:
                hosts.append("127.0.0.1")
            host_hint = (lc.host or self.cfg.host).strip("[]")
            if host_hint:
                hosts.append(host_hint)
            if lc.follow_mqtt_host and self._fallback is not None:
                broker = (self._fallback.status().get("broker") or "").rpartition(":")[0].strip("[]")
                if broker:
                    hosts.append(broker)
        seen: set[str] = set()
        for h in hosts:
            if h not in seen:
                seen.add(h)
                if not lc.key_bytes and not is_loopback_host(h):
                    continue
                out.append(Endpoint("tcp", h, lc.tcp_port))
        return out
    async def _connect_link(self) -> LinkClient | None:
        lc = self.link_cfg
        for ep in self._endpoints():
            client = LinkClient(ep, key=lc.key_bytes, connect_timeout=lc.connect_timeout_s,
                                keepalive=lc.keepalive_s, on_push=self._on_push,
                                on_ping=self._record_rtt)
            try:
                await client.connect()
            except LinkAuthError as exc:
                mark_error(self, f"link auth: {exc}")
                continue
            except LinkError:
                continue
            self._early_pushes.clear()
            self._buffering_pushes = True
            try:
                snap = await client.request(C.SUB, None, lc.request_timeout_s)
                # A malformed snapshot fails the attempt cleanly without aborting the retry loop.
                self._apply_snapshot(snap)
                client.set_prop_diff(True)
            except LinkError as exc:
                self._buffering_pushes = False
                self._early_pushes.clear()
                mark_error(self, f"link subscribe: {type(exc).__name__}")
                await client.close()
                continue
            except BaseException:            # cancelled: nothing else holds this client
                self._buffering_pushes = False
                self._early_pushes.clear()
                await finish_cleanup(client.close())
                raise
            self._client = client
            return client
        return None
    async def _link_loop(self) -> None:
        lc = self.link_cfg
        backoff = Backoff(lc.reconnect_min_s, lc.reconnect_max_s, jitter="spread")
        stable_s = stable_after(lc.reconnect_max_s)
        while not self._stopping:
            client = await self._connect_link()
            if client is None:
                if not self._stopping and self._fallback is None:
                    self._spawn_fallback()
                await asyncio.sleep(backoff.next())
                continue
            connected_at = time.monotonic()
            self._activate_link()
            await self._stop_fallback()
            await client.closed.wait()
            reason = client.close_reason
            self._client = None
            if self._stopping:
                return
            if reason is not None:
                detail = str(reason) if isinstance(reason, LinkError) and str(reason) else type(reason).__name__
                mark_error(self, f"link lost: {detail}")
            self._link_lost()
            await asyncio.sleep(after_session(backoff, time.monotonic() - connected_at, stable_s=stable_s,
                                              settle_s=lc.reconnect_min_s))
    def _activate_link(self) -> None:
        if self._active != "link":
            self._switches += 1
        self._active = "link"
        self._link_ready.set()
        self._state = "connected"
        mark_connected(self, state="connected")
        if self._grace:
            self._grace.cancel()
            self._grace = None
        self._emit_devices()
        for did, info in self._devs.items():
            if not self._is_excluded(did):
                self._publish_avail(did, self._link_online(info))
        for (did, siid, piid), (val, ts) in list(self._cache.items()):
            if siid == 0:
                continue
            if not self._is_excluded(did):
                self._publish_link_prop(did, siid, piid, val, ts)
        self._retire_missing()
        self._buffering_pushes = False
        if self._early_pushes:
            early, self._early_pushes = self._early_pushes, []
            for ftype, body, ts in early:
                self._dispatch_push(ftype, body, ts)
    def _retire_missing(self) -> None:
        """Devices that vanished go offline; ``xh_<hash>`` aliases of known DIDs are just dropped."""
        for did in [d for d in self._online if d not in self._devs]:
            was_on = self._online.pop(did)
            if did not in self._did_by_nid and was_on:
                self._publish_avail(did, False)
    def _link_lost(self) -> None:
        self._link_ready.clear()
        self._active = "mqtt"
        self._switches += 1
        self._state = "searching"
        self.health.connected = False
        self.health.state = "searching"
        self._spawn_fallback()
        loop = asyncio.get_running_loop()
        if self._grace:
            self._grace.cancel()
        self._grace = loop.call_later(self.link_cfg.failover_grace_s, self._grace_expired)
    def _grace_expired(self) -> None:
        self._grace = None
        if self._stopping or self._active == "link":
            return
        fb = self._fallback
        for did, online in list(self._online.items()):
            if online and not (fb is not None and fb.health.connected and fb.can_reach(did)):
                self._publish_avail(did, False)
    # ---- fallback management ------------------------------------------
    def _spawn_fallback(self) -> asyncio.Task[None]:
        task = self._fb_task
        if task is None or task.done():
            task = asyncio.create_task(self._ensure_fallback(), name="xhub-fallback")
            self._fb_task = task
        return task
    async def _ensure_fallback(self) -> None:
        async with self._fb_lock:
            if self._fallback is not None or self._stopping or self._link_ready.is_set():
                return
            fb = XiaomiHubTransport(self._ibus, self.cfg)
            if self._excluded:
                fb.set_excluded(self._excluded)
            self._fallback = fb
            if self._active is None:
                self._active = "mqtt"
            dids_seed = list(self._devs) + list(self._known_dids)
            if dids_seed:  # teach the fallback the real DIDs the link or Hub already knows
                fb.register_dids(dids_seed)
            await fb.start()
            if self._stopping or self._link_ready.is_set() or self._fallback is not fb:
                await fb.stop()
                return
            if self._active == "mqtt" and fb.health.connected:
                self._state = "connected"
                self.health.connected, self.health.state = True, "connected"
    async def _stop_fallback(self) -> None:
        if self._fb_task is not None and self._fb_task is not asyncio.current_task():
            self._fb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._fb_task
            self._fb_task = None
        async with self._fb_lock:
            fb, self._fallback = self._fallback, None
            if fb is not None:
                await fb.stop()
    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks and push decoding, including fallback."""
        self._excluded = normalize_excluded(excluded)
        self._excluded_nids = {P.nid_for_did(d) for d in self._excluded}
        if self._pushed_keys:
            for dk in [dk for dk in self._pushed_keys if self._is_excluded(dk)]:
                del self._pushed_keys[dk]
        if self._pushed_event_dids:
            self._pushed_event_dids = {dk for dk in self._pushed_event_dids if not self._is_excluded(dk)}
        if self._fallback is not None:
            self._fallback.set_excluded(self._excluded)
    def _is_excluded(self, did: str) -> bool:
        if not self._excluded:
            return False
        return did in self._excluded or P.nid_for_did(did) in self._excluded_nids
    # fallback private bus -> outer bus, only while MQTT is the active channel
    def _fb_prop(self, pv: PropValue) -> None:
        if self._active == "mqtt" and not self._is_excluded(pv.key.did):
            self.bus.publish(busmod.PROP, pv)
    def _fb_event(self, ev: Event) -> None:
        if self._active == "mqtt" and not self._is_excluded(ev.did):
            self.bus.publish(busmod.EVENT, ev)
    def _fb_avail(self, payload: Any) -> None:
        if self._active != "mqtt":
            return
        try:
            did, online, _src = payload
        except (TypeError, ValueError):
            return
        if self._is_excluded(did):
            return
        if online:
            self._state = "connected"
            self.health.connected, self.health.state = True, "connected"
            self._publish_avail(did, True)
        elif self._grace is None:
            self._publish_avail(did, False)
    def _fb_devices(self, payload: Any) -> None:
        if self._active == "mqtt" and payload and payload[0] == self.kind:
            self.bus.publish(busmod.DEVICES, busmod.DevicesEvent(self.kind, payload[1], origin=self))
    def _on_outer_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        source, infos = parsed
        if source != self.kind:
            for d in infos:
                did = getattr(d, "did", None)
                if did and len(self._known_dids) < _MAX_DEVICES:
                    self._known_dids.add(str(did))
            self._ibus.publish(busmod.DEVICES, payload)
    def _publish_avail(self, did: str, online: bool, *, force: bool = False) -> None:
        if not force and self._online.get(did) is online:
            return
        self._online[did] = online
        self.bus.publish(busmod.AVAILABILITY, busmod.AvailEvent(did, online, self.kind, origin=self))
    # ---- link inbound -------------------------------------------------
    def _link_online(self, info: DeviceInfo) -> bool:
        return self._bridge_online is not False and info.online is not False
    def _set_devices(self, recs: Any) -> None:
        if not isinstance(recs, list):
            return
        devs: dict[str, DeviceInfo] = {}
        by_ref: dict[int, str] = {}
        for rec in recs[:_MAX_DEVICES]:
            if not (isinstance(rec, list) and len(rec) >= 6 and isinstance(rec[0], int)
                    and isinstance(rec[1], str) and rec[1]):
                continue
            ref, did, model, name, proto, online = rec[:6]
            extra = rec[6] if len(rec) > 6 and isinstance(rec[6], dict) else {}
            raw_urn = extra.get("urn")
            info = DeviceInfo(did=did[:64], model=str(model or "xiaomi.unknown")[:128], name=str(name or "")[:128],
                              urn=str(raw_urn)[:128] if isinstance(raw_urn, str) and raw_urn else "",
                              protocol=str(proto or "")[:16],
                              online=online if isinstance(online, bool) else None, extra=dict(extra))
            nid = P.nid_for_did(info.did)
            info.extra.setdefault("node_id", nid)
            info.extra["channel"] = "link"
            devs[info.did] = info
            by_ref[ref] = info.did
        if self._hub_did and self._hub_did not in devs and len(devs) < _MAX_DEVICES:
            hm = self._hub_meta
            hnid = P.nid_for_did(self._hub_did)
            h_extra: dict[str, Any] = {
                "writable": False,
                "local_hub": True,
                "hub_role": hm.get("role") or "secondary",
                "node_id": hnid,
                "channel": "link",
            }
            if hm.get("room"):
                h_extra["room"] = hm["room"]
            devs[self._hub_did] = DeviceInfo(
                did=self._hub_did,
                model=hm.get("model") or "xiaomi.router.rd08",
                name=hm.get("name") or "",
                mac=hm.get("mac") or None,
                protocol="local_hub",
                online=self._bridge_online is not False,
                extra=h_extra,
            )
        self._devs = devs
        self._did_by_ref = by_ref
        self._ref_by_did = {d: r for r, d in by_ref.items()}
        self._did_by_nid = {str(i.extra["node_id"]): d for d, i in devs.items()}
        if self._cache:
            for k in [k for k in self._cache if k[0] not in devs]:
                del self._cache[k]
        if self._pushed_keys:
            for dk in [dk for dk in self._pushed_keys if dk not in devs]:
                del self._pushed_keys[dk]
        if self._pushed_event_dids:
            self._pushed_event_dids &= devs.keys()
        if self._confirmed_online_dids:
            self._confirmed_online_dids = {k: v for k, v in self._confirmed_online_dids.items() if k in devs}
    def _cache_set(self, did: str, siid: int, piid: int, val: Any, now: float) -> None:
        self._cache[(did, siid, piid)] = (val, now)
        kmap = self._pushed_keys.setdefault(did, {})
        if len(kmap) >= 128 and (siid, piid) not in kmap:
            kmap.pop(next(iter(kmap)), None)
        kmap[(siid, piid)] = now
        if len(self._cache) > 65536:
            for old_k, _ in sorted(self._cache.items(), key=lambda kv: kv[1][1])[:32768]:
                self._cache.pop(old_k, None)
                self._virtual_cache_keys.discard(old_k)
    def _apply_snapshot(self, snap: Any) -> None:
        if not isinstance(snap, dict):
            raise LinkError("bad snapshot")
        props = snap.get("props")
        if props is not None and not isinstance(props, (list, tuple)):
            raise LinkError("bad snapshot")
        b = snap.get("bridge_online")
        self._bridge_online = b if isinstance(b, bool) else None
        self._cache.clear()
        self._virtual_cache_keys.clear()
        self._pushed_keys.clear()
        self._pushed_event_dids.clear()
        self._confirmed_online_dids.clear()
        raw_hdid = snap.get("hub_did")
        hdid = raw_hdid.strip()[:64] if isinstance(raw_hdid, str) else ""
        if hdid and hdid not in ("0", "100000001"):
            self._hub_did = hdid
            self._hub_meta = {
                k: (str(snap.get(f"hub_{k}") or "").strip()[:128])
                for k in ("model", "mac", "name", "room", "role")
            }
        else:
            self._hub_did = ""
            self._hub_meta = {}
        self._set_devices(snap.get("devices") or [])
        now = time.monotonic()
        for rec in props or ():
            if isinstance(rec, (list, tuple)) and len(rec) >= 4:
                did = self._did_by_ref.get(rec[0]) if isinstance(rec[0], int) else None
                if did and isinstance(rec[1], int) and isinstance(rec[2], int):
                    if rec[1] == 0:
                        if 0 < rec[2] <= 0xFFFF:
                            readings = self._decode_siid0(did, rec[2], rec[3])
                            if readings:
                                for r in readings:
                                    if r.kind == "prop":
                                        ps, pp = r.spec_id
                                        self._virtual_cache_keys.add((did, ps, pp))
                                        self._cache_set(did, ps, pp, r.value, now)
                        continue
                    self._cache_set(did, rec[1], rec[2], rec[3], now)
    def _on_push(self, ftype: int, body: Any) -> None:
        if self._active != "link":
            if self._buffering_pushes:
                if len(self._early_pushes) < 1024:
                    self._early_pushes.append((ftype, body, time.monotonic()))
                return
            if ftype == C.DEVICES:
                self._set_devices(body)
            return
        self._dispatch_push(ftype, body, time.monotonic())
    def _dispatch_push(self, ftype: int, body: Any, now: float) -> None:
        if ftype == C.PROPS and isinstance(body, list):
            for rec in body:
                if not (isinstance(rec, list) and len(rec) >= 4 and isinstance(rec[1], int)
                        and isinstance(rec[2], int)):
                    continue
                did = self._did(rec[0])
                if did is None or self._is_excluded(did):
                    continue
                if rec[1] != 0:
                    self._cache_set(did, rec[1], rec[2], rec[3], now)
                self._mark_confirmed_online(did)
                self._publish_link_prop(did, rec[1], rec[2], rec[3], now)
            self.health.last_ok = now
        elif ftype == C.EVENT and isinstance(body, list) and len(body) >= 3:
            did = self._did(body[0])
            if (
                did is not None
                and not self._is_excluded(did)
                and isinstance(body[1], int)
                and isinstance(body[2], int)
            ):
                args = P.clean_event_args(body[3] if len(body) > 3 else None)
                if len(self._pushed_event_dids) < 8192:
                    self._pushed_event_dids.add(did)
                self._mark_confirmed_online(did)
                self.bus.publish(busmod.EVENT, Event(did, body[1], body[2], args, now, self.kind))
        elif ftype == C.AVAIL and isinstance(body, list):
            for rec in body:
                if isinstance(rec, list) and len(rec) >= 2 and isinstance(rec[1], bool):
                    did = self._did(rec[0])
                    dev = self._devs.get(did) if did is not None else None
                    if dev is not None:
                        dev.online = rec[1]
                        if rec[1]:
                            newly = self._mark_confirmed_online(did, emit=False)  # type: ignore[arg-type]
                            if not self._is_excluded(did):  # type: ignore[arg-type]
                                self._publish_avail(did, self._link_online(dev), force=newly)  # type: ignore[arg-type]
                        else:
                            self._confirmed_online_dids.pop(did, None)  # type: ignore[arg-type]
                            if not self._is_excluded(did):  # type: ignore[arg-type]
                                self._publish_avail(did, False)  # type: ignore[arg-type]
        elif ftype == C.BRIDGE and isinstance(body, list) and body and isinstance(body[0], bool):
            self._bridge_online = body[0]
            self._state = "connected" if body[0] else "hub_offline"
            for did, info in self._devs.items():
                if not self._is_excluded(did):
                    self._publish_avail(did, self._link_online(info))
        elif ftype == C.DEVICES:
            self._set_devices(body)
            self._emit_devices()
            for did, info in self._devs.items():
                if not self._is_excluded(did):
                    self._publish_avail(did, self._link_online(info))
            self._retire_missing()
