# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'transport' == '__init__' else _il.import_module('.transport', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiioLanTransportSplitMixin2:
    __slots__ = ()

    async def rediscover_stale(
        self,
        broadcast_addr: str = "255.255.255.255",
        *,
        min_interval: float = 0.0,
    ) -> int:
        """Broadcast UDP HELLO packets when stale/offline or IP-missing devices need discovery."""
        if self._udp is None:
            return 0
        now = time.monotonic()
        if min_interval <= 0.0:
            self._rediscover_step = 0
        else:
            cooldown = self._rediscover_cooldown(min_interval)
            if self._last_rediscover > 0.0 and (now - self._last_rediscover) < cooldown:
                return 0
        stale = [d for d in self._devs.values() if d.online is False or d.last_seen == 0.0]
        count = len(stale) + len(self._ip_missing)
        if count == 0:
            return 0
        self._last_rediscover = now
        if min_interval > 0.0:
            self._rediscover_step = min(self._rediscover_step + 1, len(_REDISCOVER_BACKOFF))
        self._enable_broadcast()
        targets = self._broadcast_targets(broadcast_addr, include_global=False) or ("255.255.255.255",)
        for target in targets:
            with contextlib.suppress(OSError):
                self._udp.sendto(HELLO, (target, PORT))
        return count
    async def list_devices(self) -> list[DeviceInfo]:
        out = []
        for dev in self._devs.values():
            dev.info.online = dev.online
            out.append(dev.info)
        for child in self._children.values():
            parent = self._devs.get(child.parent_did)
            if parent is not None:
                child.info.online = parent.online
                out.append(child.info)
        return out
    @staticmethod
    def _rpc_ready(target: _Dev | _ChildDev, now: float) -> bool:
        if target.rpc_unsupported:
            if target.rpc_unsupported_until and now >= target.rpc_unsupported_until:
                target.rpc_unsupported = False
                target.rpc_unsupported_until = 0.0
                target.rpc_fails = 0
            else:
                return False
        return not (target.rpc_backoff_until and now < target.rpc_backoff_until)
    def can_reach(self, did: str) -> bool:
        if self._udp is None or did in self._excluded:
            return False
        now = time.monotonic()
        dev = self._devs.get(did)
        if dev is None:
            child = self._children.get(did)
            if child is None or not self._rpc_ready(child, now):
                return False
            return self.can_reach(child.parent_did)
        if not self._rpc_ready(dev, now):
            return False
        if self.subscribe and (dev.online is False or dev.last_seen == 0.0):
            return False
        return not (dev.dead_until and now < dev.dead_until)
    # ------------------------------------------------------------ socket
    def _match_dev(self, addr: tuple[str, int], hdr_did: int | None) -> _Dev | None:
        devs = self._by_addr.get(addr) or ()
        if not devs:
            return None
        if len(devs) == 1:
            return devs[0]
        if hdr_did is not None:
            for d in devs:
                if d.did_int == hdr_did:
                    return d
        return None
    def _on_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        dlen = len(data)
        if dlen == HEADER_LEN:
            reply = parse_hello_reply(data)
            if reply is None:
                return
            now = time.monotonic()
            dev: _Dev | None = None
            if reply.did in self._ip_missing and normalize_ip(addr[0]) is not None:
                pending_info = self._ip_missing.pop(reply.did)
                discovered = replace(pending_info, ip=addr[0])
                if self.add_device(discovered):
                    dev = self._devs.get(discovered.did)
                    if dev is not None:
                        if "miio_port" not in discovered.extra and dev.addr != addr:
                            self._rehome_dev(dev, addr)
                        dev.last_seen = now
                        dev.hdr_did = reply.did
                        dev.dev_stamp = reply.stamp
                        dev.stamp_base = now
                        dev.last_hello = now
                        dev.online = True
                        dev.last_avail_pub = now
                        dev.seen_ev.set()
                        self.bus.publish(DEVICES, DevicesEvent(self.kind, [discovered], origin=self))
                        if discovered.did not in self._excluded:
                            self.bus.publish(AVAILABILITY, AvailEvent(discovered.did, True, self.kind, origin=self))
            else:
                dev = self._match_dev(addr, reply.did)
                if dev is None:
                    cand = self._by_did_int.get(reply.did)
                    if (
                        cand is not None
                        and addr != cand.addr
                        and (addr[1] == cand.addr[1] or addr[1] == PORT)
                        and (
                            cand.last_seen == 0.0
                            or cand.online is False
                            or cand.fails > 0
                            or cand.rpc_fails > 0
                            or cand.dead_until > 0.0
                        )
                    ):
                        if cand.last_seen == 0.0:
                            self._rehome_dev(cand, addr)
                            dev = cand
                        else:
                            # Already-known device: never re-home on an unauthenticated HELLO alone.
                            self._send_rehome_probe(cand, addr, reply, now)
                            return
                if dev is not None:
                    dev.last_seen = now
                    dev.seen_ev.set()
                    if dev.info.did not in self._excluded:
                        if dev.online is False or (
                            dev.online is None
                            and dev.did_int is not None
                            and reply.did == dev.did_int
                        ):
                            self._mark(dev, True, now=now)
                        elif dev.online is True and (now - dev.last_avail_pub) >= 30.0:
                            dev.last_avail_pub = now
                            self.bus.publish(
                                AVAILABILITY,
                                AvailEvent(dev.info.did, True, self.kind, origin=self),
                            )
            fut = (
                self._hello_wait.get((addr, dev.info.did))
                if dev is not None
                else None
            )
            if fut is not None and not fut.done():
                fut.set_result(reply)
            if self.subscribe and dev is not None:
                self._on_probe_reply(dev, data, reply, now)
            return
        if dlen < HEADER_LEN:
            return
        devs = self._by_addr.get(addr)
        if not devs:
            probe = self._rehome_probes.get(addr)
            if probe is not None:
                self._verify_rehome_probe_reply(data, addr, probe)
            return
        if len(devs) == 1:
            dev = devs[0]
        else:
            dev = self._match_dev(addr, _U64_AT_4.unpack_from(data, 4)[0])
            if dev is None:
                return
        try:
            hdr_did, dev_stamp, plain = dev.codec.unpack(data)
        except FrameError as exc:
            dev.rpc_misses += 1
            if dev.rpc_misses >= 2:
                dev.last_hello = None
            _LOG.debug("miio %s: dropped frame (%s)", dev.info.did, exc)
            return
        try:
            msg = decode_json(plain)
        except FrameError as exc:
            now = time.monotonic()
            if hdr_did:
                dev.hdr_did = hdr_did
            if dev_stamp > 0:
                dev.dev_stamp = dev_stamp
                dev.stamp_base = now
                if dev.hdr_did:
                    dev.last_hello = now
            dev.last_seen = now
            dev.seen_ev.set()
            fut: asyncio.Future[Any] | None = None
            m = _CORRUPT_ID_RE.search(plain)
            if m:
                raw_id = m.group(1)
                if len(raw_id) <= 20:
                    with contextlib.suppress(ValueError):
                        fut = self._pending.get((addr, int(raw_id)))
            if fut is None:
                active = list(dict.fromkeys(
                    f for (p_addr, _), f in self._pending.items()
                    if p_addr == addr and not f.done()
                ))
                if len(active) == 1:
                    fut = active[0]
            if fut is not None and not fut.done():
                fut.set_exception(_InvalidJsonReplyError(f"miio {dev.info.did}: invalid JSON reply ({exc})"))
            _LOG.debug("miio %s: invalid JSON reply (%s)", dev.info.did, exc)
            return
        mid = msg.get("id")
        if type(mid) is not int:
            return  # ids are ints we chose; anything else is noise or spoofed
        now = time.monotonic()
        need_rehello = False
        if hdr_did:
            if dev.hdr_did and hdr_did != dev.hdr_did:
                dev.last_hello = None
                need_rehello = True
            dev.hdr_did = hdr_did
        if dev_stamp > 0:
            dev.dev_stamp = dev_stamp
            dev.stamp_base = now
            if dev.hdr_did and not need_rehello:
                dev.last_hello = now
        dev.rpc_misses = 0
        if self.subscribe and PU.is_uplink(msg):
            self._on_uplink(dev, mid, msg, now=now)
            return
        dev.last_seen = now
        dev.seen_ev.set()
        fut = self._pending.get((addr, mid))
        if fut is not None and not fut.done():
            fut.set_result(msg)
    def _send_rehome_probe(self, cand: _Dev, addr: tuple[str, int], reply: Any, now: float) -> None:
        if self._udp is None or normalize_ip(addr[0]) is None:
            return
        existing = self._rehome_probes.get(addr)
        if existing is not None and existing[2] > now:
            return
        if len(self._rehome_probes) >= 64:
            expired = [k for k, v in self._rehome_probes.items() if v[2] <= now]
            for k in expired:
                del self._rehome_probes[k]
            if len(self._rehome_probes) >= 64:
                self._rehome_probes.pop(next(iter(self._rehome_probes)), None)
        probe_mid = random.randint(1, 0x7FFF_FFFF)
        self._rehome_probes[addr] = (cand.info.did, probe_mid, now + 5.0)
        try:
            payload = f'{{"id":{probe_mid},"method":"miIO.info","params":[]}}'.encode()
            pkt = cand.codec.pack(reply.did, reply.stamp + 1, payload)
            self._send(pkt, addr)
        except (TransportError, OSError):
            self._rehome_probes.pop(addr, None)
    def _verify_rehome_probe_reply(
        self,
        data: bytes,
        addr: tuple[str, int],
        probe: tuple[str, int, float],
    ) -> None:
        did, probe_mid, deadline = probe
        now = time.monotonic()
        if now > deadline:
            self._rehome_probes.pop(addr, None)
            return
        cand = self._devs.get(did)
        if cand is None:
            self._rehome_probes.pop(addr, None)
            return
        try:
            hdr_did, dev_stamp, plain = cand.codec.unpack(data)
            msg = decode_json(plain)
        except FrameError:
            return
        if cand.did_int is not None and hdr_did != cand.did_int:
            return
        if type(msg.get("id")) is not int or msg.get("id") != probe_mid:
            return
        self._rehome_probes.pop(addr, None)
        self._rehome_dev(cand, addr)
        cand.hdr_did = hdr_did
        cand.dev_stamp = dev_stamp
        cand.stamp_base = now
        cand.last_hello = now
        cand.last_seen = now
        cand.seen_ev.set()
        if cand.info.did not in self._excluded:
            self._mark(cand, True, now=now)
    def _send(self, pkt: bytes, addr: tuple[str, int]) -> None:
        if self._udp is None:
            raise TransportError("transport not started")
        self._udp.sendto(pkt, addr)
    # ------------------------------------------------------------ LAN push
    def _spawn(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        t = loop.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
    def _start_keepalive(self, dev: _Dev, *, delay: float = 0.0) -> None:
        if dev.ka_task is None or dev.ka_task.done():
            dev.ka_task = asyncio.get_running_loop().create_task(self._keepalive(dev, initial_delay=delay))
    def _on_probe_reply(self, dev: _Dev, data: bytes, reply: Any, now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        dev.last_seen = now
        dev.seen_ev.set()
        # keep the stamp fresh for the next request (the device clock moves on)
        dev.hdr_did, dev.dev_stamp, dev.stamp_base = reply.did, reply.stamp, now
        if reply.did and (not dev.info.did or dev.info.did.startswith(('miio-', 'lan-'))):
            dev.did_json = f'"{reply.did}"'
        dev.last_hello = now
        st = PU.parse_sub_status(data)
        if st is None:
            if self._last_rediscover == 0.0 or (now - self._last_rediscover) > _REDISCOVER_PLAIN_GRACE_S:
                dev.plain_hellos += 1
            return
        dev.plain_hellos = 0
        dev.wildcard = st.wildcard
        if (
            dev.info.did not in self._excluded
            and st.needs_subscribe(dev.sub_ts, dev.subscribed)
            and not dev.sub_busy
            and not dev.sub_unsupported
            and now >= dev.sub_retry_after
        ):
            if dev.subscribed:
                _LOG.debug("miio %s: LAN subscription lapsed, renewing", dev.info.did)
            dev.subscribed = False
            dev.uplink_seen = False
            self._clear_pushed_keys(dev.info.did)
            self._spawn(self._subscribe(dev))
    async def _subscribe(self, dev: _Dev) -> bool:
        if dev.sub_busy or dev.sub_unsupported:
            return False
        dev.sub_busy = True
        try:
            ts = int(time.time())
            try:
                res = await self._request(dev, PU.M_SUB, PU.sub_params(self.subscriber, ts), count_error=False)
            except MiioError as exc:
                _LOG.debug("miio %s: subscribe unsupported (%s)", dev.info.did, exc)
                dev.sub_unsupported = True
                return False
            except TransportError as exc:
                _LOG.debug("miio %s: subscribe temporary failure (%s); retrying later", dev.info.did, exc)
                dev.sub_retry_after = time.monotonic() + 60.0
                return False
            if not PU.sub_ok(res):
                _LOG.debug("miio %s: subscribe refused", dev.info.did)
                dev.sub_unsupported = True
                return False
            dev.subscribed, dev.sub_ts = True, ts
            dev.sub_retry_after = 0.0
            if not dev.ever_subscribed:
                dev.ever_subscribed = True
                _LOG.info("miio %s: LAN push subscribed", dev.info.did)
            else:
                _LOG.debug("miio %s: LAN push subscribed", dev.info.did)
            return True
        finally:
            dev.sub_busy = False
    def _on_native_miio_hello(
        self,
        addr: tuple[str, int],
        _did: int,
        _stamp: int,
        _token_present: bool,
        rtt_ms: float | None,
        raw_header: bytes,
    ) -> None:
        self._on_datagram(raw_header, addr)
        if rtt_ms is not None and rtt_ms >= 0.0:
            dev = self._match_dev(addr, _did)
            if dev is not None:
                dev.rtt_warm = True
                self._rtt(rtt_ms / 1000.0, dev)
    def _on_native_miio_raw(self, addr: tuple[str, int], data: bytes) -> None:
        self._on_datagram(data, addr)
    def _on_native_miio_closed(self, reason: str) -> None:
        if self._udp is not None:
            _LOG.debug("native MiIO UDP bus closed: %s", reason)
    def _on_native_miio_msg(
        self,
        did: str,
        addr: tuple[str, int],
        hdr_did: int,
        dev_stamp: int,
        acked_uplink: bool,
        plain_json: bytes,
    ) -> None:
        dev = self._devs.get(did) or self._match_dev(addr, hdr_did)
        if dev is None:
            return
        try:
            msg = decode_json(plain_json)
        except FrameError:
            return
        mid = msg.get("id")
        if type(mid) is not int:
            return
        now = time.monotonic()
        need_rehello = False
        if hdr_did:
            if dev.hdr_did and hdr_did != dev.hdr_did:
                dev.last_hello = None
                need_rehello = True
            dev.hdr_did = hdr_did
        if dev_stamp > 0:
            dev.dev_stamp = dev_stamp
            dev.stamp_base = now
            if dev.hdr_did and not need_rehello:
                dev.last_hello = now
        dev.rpc_misses = 0
        if self.subscribe and PU.is_uplink(msg):
            self._on_uplink(dev, mid, msg, now=now, already_acked=acked_uplink, skip_dup_check=acked_uplink)
            return
        dev.last_seen = now
        dev.seen_ev.set()
        fut = self._pending.get((dev.addr, mid)) or self._pending.get((addr, mid))
        if fut is not None and not fut.done():
            fut.set_result(msg)
    def _on_uplink(
        self,
        dev: _Dev,
        mid: int,
        msg: dict,
        now: float | None = None,
        *,
        already_acked: bool = False,
        skip_dup_check: bool = False,
    ) -> None:
        if now is None:
            now = _loop_time()
        dev.last_seen = now
        dev.seen_ev.set()
        excluded = dev.info.did in self._excluded
        if not excluded:
            self._mark(dev, True, now=now)
        dup = False
        if not skip_dup_check:
            if (
                len(self._seen_uplink) > UPLINK_PRUNE_THRESHOLD
                or (now - self._last_uplink_prune) >= PU.DUP_WINDOW
            ):
                self._last_uplink_prune = now
                expired = [k for k, t in self._seen_uplink.items() if now - t > PU.DUP_WINDOW]
                for k in expired:
                    del self._seen_uplink[k]
            key = (dev.info.did, mid)
            prev_ts = self._seen_uplink.pop(key, None)
            dup = prev_ts is not None and (now - prev_ts) <= PU.DUP_WINDOW
            self._seen_uplink[key] = now
            while len(self._seen_uplink) > UPLINK_DEDUP_MAX:
                del self._seen_uplink[next(iter(self._seen_uplink))]
        if not already_acked:
            try:
                pkt = dev.codec.pack(dev.hdr_did, dev.stamp(now), f'{{"id":{mid},"result":{{"code":0}}}}'.encode())
                self._send(pkt, dev.addr)
            except (TransportError, OSError):
                pass
        if dup or excluded:
            return
        props, events = PU.parse_uplink(dev.info.did, msg, self.kind)
        for pv in props:
            if pv.key.did == dev.info.did:
                dev.uplink_seen = True
            if pv.key.did in self._children:
                self._children[pv.key.did].uplink_seen = True
            if pv.code == 0:
                self._record_pushed_key(pv.key.did, pv.key.siid, pv.key.piid, now)
            self.bus.publish(PROP, pv)
        for ev in events:
            if ev.did == dev.info.did:
                dev.uplink_seen = True
            if ev.did in self._children:
                self._children[ev.did].uplink_seen = True
            self.bus.publish(EVENT, ev)
    async def _wait_probe_wake(self, dev: _Dev, limit_s: float) -> float | None:
        """Send one 32-byte probe and return probe RTT in seconds, -1.0 if woken by other traffic, or None on timeout."""
        before = dev.last_seen
        prev_hello = dev.last_hello
        t_probe = time.monotonic()
        dev.seen_ev.clear()
        with contextlib.suppress(TransportError, OSError):
            self._send(self._probe, dev.addr)
        deadline = t_probe + limit_s
        while dev.last_seen == before:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(remaining):
                    await dev.seen_ev.wait()
            if dev.last_seen == before:
                dev.seen_ev.clear()
        if dev.last_seen == before:
            return None
        if dev.last_hello is not None and dev.last_hello != prev_hello:
            rtt_s = dev.last_hello - t_probe
            if 0.0 <= rtt_s < limit_s:
                return rtt_s
        return -1.0
    async def _keepalive(self, dev: _Dev, *, initial_delay: float = 0.0) -> None:
        """Probe the device; mark it offline (subscription lapsed) after 1 + 3 silent probes."""
        if initial_delay > 0.0:
            await asyncio.sleep(initial_delay)
        interval = PU.KA_MIN
        while dev.info.did not in self._excluded:
            answered = False
            attempts = 1 if dev.online is False else (1 + PU.FAST_PINGS)
            for probe_try in range(attempts):
                dtim_idle = probe_try == 0 and dev.last_seen > 0.0 and (time.monotonic() - dev.last_seen) >= 2.0
                if dev.last_seen > 0.0 and (
                    (attempts > 1 and probe_try >= attempts - 2)
                    or dev.online is False
                ):
                    self._maybe_send_subnet_wake(dev, offline_recovery=dev.online is False)
                rtt_s = await self._wait_probe_wake(dev, PU.FAST_PING)
                if rtt_s is not None:
                    if rtt_s >= 0.0:
                        if probe_try == 0 and rtt_s > _WAKE_PROBE_THRESHOLD_S:
                            if dev.rtt_ms_ewma is None or not dev.rtt_warm:
                                warm_s = await self._wait_probe_wake(dev, min(self.timeout, 0.5))
                                if warm_s is not None and warm_s >= 0.0:
                                    if not dev.rtt_warm and warm_s < rtt_s:
                                        dev.rtt_ms_ewma = None
                                    rtt_s = warm_s
                                    dev.rtt_warm = True
                                self._rtt(rtt_s, dev)
                            elif not dtim_idle:
                                self._rtt(rtt_s, dev)
                        else:
                            dev.rtt_warm = True
                            self._rtt(rtt_s, dev)
                    answered = True
                    break
            now = time.monotonic()
            if answered:
                self._mark(dev, True, now=now)
                if self._ip_missing and (now - self._last_rediscover) >= self._rediscover_cooldown(60.0):
                    self._spawn(self.rediscover_stale(min_interval=60.0))
                if dev.sub_unsupported or dev.plain_hellos >= 2:
                    interval = max(300.0, interval)
                else:
                    interval = PU.next_keepalive(interval)
                # uplink traffic also proves liveness: wait from the last packet seen
                while True:
                    wait = dev.last_seen + interval - time.monotonic()
                    if wait <= 0:
                        break
                    await asyncio.sleep(wait)
            else:
                if dev.subscribed:
                    _LOG.debug("miio %s: no keepalive answer; LAN push off until it returns", dev.info.did)
                was_offline = dev.online is False
                dev.subscribed = False
                dev.uplink_seen = False
                self._clear_pushed_keys(dev.info.did)
                if dev.last_seen == 0.0:
                    dev.dead_until = max(dev.dead_until, now + 300.0)
                    dev.fails = max(dev.fails, self.offline_after)
                    if not was_offline:
                        dev.online = False
                    if (now - self._last_rediscover) >= self._rediscover_cooldown(30.0):
                        self._spawn(self.rediscover_stale(min_interval=30.0))
                else:
                    dev.fails = max(dev.fails, self.offline_after - 1)
                    if not was_offline:
                        self._mark(dev, False, "keepalive: no answer", now=now)
                if was_offline:
                    interval = min(300.0, max(PU.KA_MIN, interval * 2))
                elif dev.sub_unsupported or dev.plain_hellos >= 2:
                    interval = 300.0
                else:
                    interval = PU.KA_MIN
                await asyncio.sleep(interval)
    async def _probe_dev(
        self,
        dev: _Dev,
        timeout: float,
        *,
        record_rtt: bool = True,
    ) -> float:
        loop = self._loop or asyncio.get_running_loop()
        key = (dev.addr, dev.info.did)
        fut = loop.create_future()
        self._hello_wait[key] = fut
        try:
            t0 = time.monotonic()
            self._send(self._probe, dev.addr)
            async with asyncio.timeout(timeout):
                reply = await fut
        finally:
            if self._hello_wait.get(key) is fut:
                del self._hello_wait[key]
        now = time.monotonic()
        elapsed = now - t0
        dev.hdr_did = reply.did
        dev.dev_stamp = reply.stamp
        dev.stamp_base = now
        dev.last_hello = now
        if record_rtt:
            self._rtt(elapsed, dev)
        return elapsed
    async def _hello(self, dev: _Dev, timeout: float) -> None:
        async with dev.hello_lock:
            if dev.last_hello is not None and time.monotonic() - dev.last_hello < HELLO_MAX_AGE:
                return
            elapsed = await self._probe_dev(dev, timeout, record_rtt=False)
            if not self.subscribe or dev.rtt_ms_ewma is None:
                if elapsed <= _WAKE_PROBE_THRESHOLD_S:
                    dev.rtt_warm = True
                self._rtt(elapsed, dev)
    async def probe_device_now(self, did: str, *, timeout: float = 1.5, attempts: int = 2) -> bool:
        """Send bounded direct UDP wake probes to *did* without mutating failure counters."""
        if self._udp is None or did in self._excluded:
            return False
        dev = self._devs.get(did)
        if dev is None:
            return False
        tries = max(1, int(attempts))
        per_try = max(0.2, float(timeout) / tries)
        for i in range(tries):
            if i > 0:
                await asyncio.sleep(0.25)
            rtt_s = await self._wait_probe_wake(dev, per_try)
            if rtt_s is not None:
                if rtt_s >= 0.0:
                    self._rtt(rtt_s, dev)
                self._mark(dev, True, now=time.monotonic())
                return True
        return False
    async def ping(self, did: str | None = None) -> float:
        """Cheap 32-byte UDP probe; follows up once past DTIM sleep threshold and returns RTT in ms."""
        if self._udp is None:
            raise TransportError("transport not started")
        if did is not None:
            dev, _ = self._resolve_target(did)
        else:
            dev = next(
                (
                    d for d in self._devs.values()
                    if d.info.did not in self._excluded and d.online is not False
                ),
                None,
            ) or next(
                (d for d in self._devs.values() if d.info.did not in self._excluded),
                None,
            )
            if dev is None:
                raise NotSupported("miio: no devices")
        try:
            async with dev.hello_lock:
                elapsed = await self._probe_dev(dev, min(self.timeout, 1.0), record_rtt=False)
                if elapsed > _WAKE_PROBE_THRESHOLD_S:
                    with contextlib.suppress(TimeoutError, OSError):
                        warm_elapsed = await self._probe_dev(dev, min(self.timeout, 0.5), record_rtt=False)
                        if not dev.rtt_warm and warm_elapsed < elapsed:
                            dev.rtt_ms_ewma = None
                        elapsed = warm_elapsed
                dev.rtt_warm = True
                self._rtt(elapsed, dev)
        except (TimeoutError, OSError) as exc:
            raise TransportError(f"miio {dev.info.did}: ping {type(exc).__name__}") from exc
        self._mark(dev, True)
        return elapsed * 1000.0
    def _refresh_transport_rtt(self) -> None:
        """Expose median active device RTT so one sleeping outlier does not skew transport health."""
        samples = [
            d.rtt_ms_ewma
            for did, d in self._devs.items()
            if d.rtt_ms_ewma is not None and did not in self._excluded and d.online is not False
        ]
        if not samples:
            samples = [
                d.rtt_ms_ewma
                for did, d in self._devs.items()
                if d.rtt_ms_ewma is not None and did not in self._excluded
            ]
        if not samples:
            return
        samples.sort()
        mid = len(samples) // 2
        self.health.rtt_ms_ewma = (
            samples[mid] if len(samples) % 2 else (samples[mid - 1] + samples[mid]) * 0.5
        )
    def _rtt(self, seconds: float, dev: _Dev | None = None) -> None:
        ms = max(0.0, float(seconds) * 1000.0)
        if dev is None:
            self._record_rtt(ms, alpha=EWMA_ALPHA, clock=None)
            return
        dev.rtt_ms_ewma = compute_ewma(dev.rtt_ms_ewma, ms, EWMA_ALPHA)
        self._refresh_transport_rtt()
    def _record_rpc_rtt(self, seconds: float, dev: _Dev) -> None:
        """Track RPC roundtrip for adaptive timeouts; isolate UART waits when keepalive probes LAN RTT."""
        ms = max(0.0, float(seconds) * 1000.0)
        dev.rpc_rtt_ms_ewma = compute_ewma(dev.rpc_rtt_ms_ewma, ms, EWMA_ALPHA)
        if not self.subscribe or dev.rtt_ms_ewma is None:
            self._rtt(seconds, dev)
    def _propagate_parent_rtt(self, parent: _Dev, child_did: str) -> None:
        parent_wire_ms = (
            parent.rtt_ms_ewma
            if parent.rtt_ms_ewma is not None
            else self._last_op_rtt_ms.get(parent.info.did)
        )
        if parent_wire_ms is not None:
            self._last_op_rtt_ms[child_did] = parent_wire_ms
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return True only when connected, *did* was seen on LAN, and *did* is not sleepy."""
        if not self.health.connected:
            return False
        dev = self._devs.get(did)
        if dev is None:
            return False
        return dev.last_seen > 0.0 and not is_sleepy_device_info(dev.info)
    def _mark(self, dev: _Dev, ok: bool, err: str = "", *, now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        if ok:
            dev.fails = 0
            dev.dead_until = 0.0
            self.health.last_ok = now   # shared monotonic clock with all transports
            if dev.rpc_ok > 0:
                self.health.last_error = ""
            if dev.online is not True:
                dev.online = True
                dev.last_avail_pub = now
                self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, True, self.kind, origin=self))
                if dev.rtt_ms_ewma is not None:
                    self._refresh_transport_rtt()
            return
        dev.fails += 1
        self.health.last_error = err
        if dev.fails >= self.offline_after:
            if dev.last_seen == 0.0:
                dev.dead_until = now + 300.0
            if dev.online is not False:
                dev.online = False
                if dev.last_seen > 0.0:
                    self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, False, self.kind, origin=self))
                self._refresh_transport_rtt()
                if self._udp is not None and (now - self._last_rediscover) >= self._rediscover_cooldown(60.0):
                    self._spawn(self.rediscover_stale(min_interval=60.0))
    def _detach_pending_keys(
        self,
        pending_keys: list[tuple[tuple[str, int], int]],
        shared_fut: asyncio.Future | None,
    ) -> None:
        for pk in pending_keys:
            if self._pending.get(pk) is shared_fut:
                del self._pending[pk]
        pending_keys.clear()
    async def request(self, did: str, method: str, params: Any = None) -> Any:
        """Send one miio RPC and return its ``result``. Retries on timeout."""
        dev = self._devs.get(did)
        if dev is None:
            raise NotSupported(f"miio: unknown device {did}")
        high_prio = method not in ("get_properties", "get_prop", "get_status", PU.M_SUB)
        return await self._request(dev, method, [] if params is None else params, high_prio=high_prio)
