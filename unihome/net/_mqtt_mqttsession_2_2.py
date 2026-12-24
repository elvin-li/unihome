# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'mqtt' == '__init__' else _il.import_module('.mqtt', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MqttSessionSplitMixin2:
    __slots__ = ()

    async def publish(self, topic: str, payload: bytes, qos: int = 0, *, retain: bool = False,
                      check_topic: bool = False) -> None:
        v = self.version
        if qos == 0:
            await self.send(build_publish(topic, payload, 0, 0, retain, version=v,
                                          check_topic=check_topic))
            return
        delays = (0.05, 0.15, 0.35)
        for attempt in range(len(delays) + 1):
            sem = self._pub_sem
            if sem is not None:
                async with sem:
                    rc = await self._publish_once(topic, payload, qos, retain, v, check_topic)
            else:
                rc = await self._publish_once(topic, payload, qos, retain, v, check_topic)
            if rc < 0x80:
                return
            if rc == RC_QUOTA_EXCEEDED and attempt < len(delays):
                await asyncio.sleep(delays[attempt])
                continue
            raise MqttError(f"publish refused rc=0x{rc:02x}", code=rc)
    async def subscribe(self, filters: list[tuple[str, int]],
                        timeout: float | None = None) -> list[int]:
        """Returns the granted codes (0x80 and above mean refused; caller decides)."""
        pid = self.next_pid()
        body = await self.request(SUBACK, pid, build_subscribe(pid, filters, self.version), timeout)
        return ack_codes(body, self.version)
    async def ping(self, timeout: float = 5.0) -> float:
        """Send an MQTT PINGREQ and return measured link RTT in milliseconds."""
        if self._closed or not self._has_transport():
            raise MqttError("not connected")
        loop = asyncio.get_running_loop()
        if self._ping_wait is not None and not self._ping_wait.done():
            async with asyncio.timeout(timeout):
                return await asyncio.shield(self._ping_wait)
        fut: asyncio.Future[float] = loop.create_future()
        self._ping_wait = fut
        try:
            await self.send(_PINGREQ_PKT, on_write=self._stamp_ping)
            async with asyncio.timeout(timeout):
                return await fut
        finally:
            if self._ping_wait is fut:
                self._ping_wait = None
    async def unsubscribe(self, filters: list[str]) -> None:
        pid = self.next_pid()
        await self.request(UNSUBACK, pid, build_unsubscribe(pid, filters, self.version))
    # -- receiving
    async def _handle_rx_publish(self, msg: Publish) -> None:
        if msg.qos == 2:
            pid2 = msg.packet_id or 0
            ns = self._native_state
            if ns is not None and 1 <= pid2 <= 65535:
                fresh = ns.accept_inbound_qos2(pid2) and (pid2 not in self._rx_qos2)
            else:
                fresh = pid2 not in self._rx_qos2
            if fresh:
                if len(self._rx_qos2) >= 4096:
                    self._rx_qos2.pop(next(iter(self._rx_qos2)))
                self._rx_qos2[pid2] = None
                if self.on_message is not None:
                    await call_maybe_async(
                        self.on_message, msg, err_msg="mqtt message handler failed"
                    )
        elif self.on_message is not None:
            await call_maybe_async(
                self.on_message, msg, err_msg="mqtt message handler failed"
            )
        if msg.qos and not self._closed:
            await self._ack_inbound(msg)
    async def _handle_rx_control(
        self, loop: asyncio.AbstractEventLoop, kind: int, hdr: int, body: bytes
    ) -> None:
        if kind == PUBREL and len(body) >= 2:
            pid = _U16.unpack_from(body, 0)[0]
            self._rx_qos2.pop(pid, None)
            if self._native_state is not None and 1 <= pid <= 65535:
                self._native_state.release_inbound_qos2(pid)
            await self._send_ack(build_ack(PUBCOMP, pid))
        elif kind in (PUBACK, PUBREC, PUBCOMP, SUBACK, UNSUBACK) and len(body) >= 2:
            pid = _U16.unpack_from(body, 0)[0]
            if self._on_ack is not None and self._on_ack(kind, pid, body):
                return
            fut = self._pending.get((kind, pid))
            if fut is not None and not fut.done():
                fut.set_result(body)
        elif kind == PINGRESP:
            if self._ping_sent is not None:
                rtt = max(0.0, (loop.time() - self._ping_sent - self._ping_busy) * 1000.0)
                self.ping_rtt_ms = rtt if self.ping_rtt_ms is None else 0.7 * self.ping_rtt_ms + 0.3 * rtt
                self._ping_sent = None
                pw, self._ping_wait = self._ping_wait, None
                if pw is not None and not pw.done():
                    pw.set_result(rtt)
                if self._on_ping is not None:
                    await call_maybe_async(
                        self._on_ping, rtt, debug_only=True, err_msg="mqtt ping callback failed"
                    )
            elif self._ping_wait is not None and not self._ping_wait.done():
                pw, self._ping_wait = self._ping_wait, None
                pw.set_result(self.ping_rtt_ms or 0.0)
        elif kind == DISCONNECT:
            rc = body[0] if body else 0
            auth = self.version == 5 and rc in AUTH_RC_5
            raise MqttError(f"broker disconnect rc=0x{rc:02x}", auth=auth, code=rc)
        else:
            _LOG.debug("ignoring mqtt packet 0x%02x", hdr)
    def _send_ack_sync_native(self, data: bytes) -> None:
        if self._closed or self._native_hub is None or self._native_cid is None:
            return
        try:
            self._native_hub.send_mqtt(self._native_cid, data)
            self.last_tx = asyncio.get_running_loop().time()
        except (OSError, RuntimeError) as exc:
            self._lost(_normalize_native_send_exc(exc))
    def _enqueue_native_rx(self, item: Any) -> bool:
        if len(self._native_rx_q) >= _MAX_NATIVE_RX_QUEUE:
            if len(item) == 2 and item[0] == "await" and inspect.iscoroutine(item[1]):
                item[1].close()
            self._lost(MqttError("inbound native rx queue overflow"))
            return False
        self._native_rx_q.append(item)
        return True
    def _on_native_ping_rtt(self, rtt_ms: float) -> None:
        if self._closed:
            return
        self.last_rx = asyncio.get_running_loop().time()
        self.ping_rtt_ms = rtt_ms if self.ping_rtt_ms is None else 0.7 * self.ping_rtt_ms + 0.3 * rtt_ms
        self._ping_sent = None
        pw, self._ping_wait = self._ping_wait, None
        if pw is not None and not pw.done():
            pw.set_result(rtt_ms)
        if self._on_ping is not None:
            try:
                res = self._on_ping(rtt_ms)
                if res is not None and inspect.isawaitable(res):
                    if self._native_rx_task is not None and not self._native_rx_task.done():
                        self._enqueue_native_rx(("await", res))
                    elif self._native_rx_q:
                        if not self._enqueue_native_rx(("await", res)):
                            return
                        nxt = self._native_rx_q.popleft()
                        if len(nxt) == 2 and nxt[0] == "await":
                            self._start_native_awaitable(nxt[1], ack_msg=None)
                        else:
                            nxt_aw, nxt_ack = self._process_native_frame_sync(*nxt)
                            if nxt_aw is not None:
                                self._start_native_awaitable(nxt_aw, ack_msg=nxt_ack)
                            else:
                                self._start_native_awaitable(asyncio.sleep(0), ack_msg=None)
                    else:
                        self._start_native_awaitable(res, ack_msg=None)
            except Exception:
                _LOG.debug("mqtt ping callback failed")
    def _on_native_closed(self, reason: str) -> None:
        if self._closed:
            return
        self._lost(_native_close_exc(reason, default_cls=ConnectionError))
    def _start_native_awaitable(self, aw: Awaitable[Any], *, ack_msg: Publish | None) -> None:
        async def _runner() -> None:
            me = asyncio.current_task()
            try:
                try:
                    await aw
                except Exception:
                    _LOG.exception("mqtt message handler failed")
                if ack_msg is not None and not self._closed:
                    await self._ack_inbound(ack_msg)
                while self._native_rx_q and not self._closed:
                    nxt = self._native_rx_q.popleft()
                    if len(nxt) == 2 and nxt[0] == "await":
                        try:
                            await nxt[1]
                        except Exception:
                            _LOG.debug("mqtt ping callback failed")
                        continue
                    nxt_aw, nxt_ack = self._process_native_frame_sync(*nxt)
                    if nxt_aw is not None:
                        try:
                            await nxt_aw
                        except Exception:
                            _LOG.exception("mqtt message handler failed")
                    if nxt_ack is not None and not self._closed:
                        await self._ack_inbound(nxt_ack)
            finally:
                if self._native_rx_task is me:
                    self._native_rx_task = None
                if self._native_rx_q and not self._closed:
                    # Reschedule any items pushed while winding down.
                    first = self._native_rx_q.popleft()
                    if len(first) == 2 and first[0] == "await":
                        self._start_native_awaitable(first[1], ack_msg=None)
                    else:
                        nxt_aw, nxt_ack = self._process_native_frame_sync(*first)
                        if nxt_aw is not None:
                            self._start_native_awaitable(nxt_aw, ack_msg=nxt_ack)
                        elif nxt_ack is not None and not self._closed:
                            self._send_ack_sync_native(
                                build_ack(PUBACK if nxt_ack.qos == 1 else PUBREC, nxt_ack.packet_id or 0)
                            )
                            if self._native_rx_q and not self._closed:
                                self._start_native_awaitable(asyncio.sleep(0), ack_msg=None)
                        elif self._native_rx_q and not self._closed:
                            self._start_native_awaitable(asyncio.sleep(0), ack_msg=None)

        self._native_rx_task = asyncio.create_task(_runner(), name=f"{self.name}-native-rx")
    def _process_native_frame_sync(
        self,
        ptype: int,
        flags: int,
        topic: str | None,
        packet_id: int | None,
        payload: bytes,
        raw_remaining: bytes,
    ) -> tuple[Awaitable[Any] | None, Publish | None]:
        if self._closed:
            return None, None
        loop = asyncio.get_running_loop()
        self.last_rx = loop.time()
        kind = ptype << 4
        if kind == PUBLISH:
            msg = Publish(
                topic or "",
                payload,
                (flags >> 1) & 0x03,
                bool(flags & 1),
                bool(flags & 8),
                packet_id,
            )
            if msg.qos == 2:
                pid2 = msg.packet_id or 0
                ns = self._native_state
                if ns is not None and 1 <= pid2 <= 65535:
                    fresh = ns.accept_inbound_qos2(pid2) and (pid2 not in self._rx_qos2)
                else:
                    fresh = pid2 not in self._rx_qos2
                if not fresh:
                    self._send_ack_sync_native(build_ack(PUBREC, pid2))
                    return None, None
                if len(self._rx_qos2) >= 4096:
                    self._rx_qos2.pop(next(iter(self._rx_qos2)))
                self._rx_qos2[pid2] = None
            if self.on_message is not None:
                try:
                    res = self.on_message(msg)
                    if res is not None and inspect.isawaitable(res):
                        return res, (msg if msg.qos else None)
                except Exception:
                    _LOG.exception("mqtt message handler failed")
            if msg.qos and not self._closed:
                ack_kind = PUBACK if msg.qos == 1 else PUBREC
                self._send_ack_sync_native(build_ack(ack_kind, msg.packet_id or 0))
            return None, None

        if kind == PUBREL and len(raw_remaining) >= 2:
            pid = _U16.unpack_from(raw_remaining, 0)[0]
            self._rx_qos2.pop(pid, None)
            if self._native_state is not None and 1 <= pid <= 65535:
                self._native_state.release_inbound_qos2(pid)
            self._send_ack_sync_native(build_ack(PUBCOMP, pid))
        elif kind in (PUBACK, PUBREC, PUBCOMP, SUBACK, UNSUBACK) and len(raw_remaining) >= 2:
            pid = _U16.unpack_from(raw_remaining, 0)[0]
            if self._on_ack is not None and self._on_ack(kind, pid, raw_remaining):
                return None, None
            fut = self._pending.get((kind, pid))
            if fut is not None and not fut.done():
                fut.set_result(raw_remaining)
        elif kind == PINGRESP:
            self._on_native_ping_rtt(self.ping_rtt_ms or 0.0)
        elif kind == DISCONNECT:
            rc = raw_remaining[0] if raw_remaining else 0
            auth = self.version == 5 and rc in AUTH_RC_5
            self._lost(MqttError(f"broker disconnect rc=0x{rc:02x}", auth=auth, code=rc))
        else:
            _LOG.debug("ignoring mqtt packet 0x%02x", kind | flags)
        return None, None
    def _on_native_frame(
        self,
        ptype: int,
        flags: int,
        topic: str | None,
        packet_id: int | None,
        payload: bytes,
        raw_remaining: bytes,
    ) -> None:
        if self._closed:
            return
        item = (ptype, flags, topic, packet_id, payload, raw_remaining)
        if self._native_rx_task is not None and not self._native_rx_task.done():
            self._enqueue_native_rx(item)
            return
        if self._native_rx_q:
            if not self._enqueue_native_rx(item):
                return
            nxt = self._native_rx_q.popleft()
            if len(nxt) == 2 and nxt[0] == "await":
                self._start_native_awaitable(nxt[1], ack_msg=None)
                return
            aw, ack_msg = self._process_native_frame_sync(*nxt)
            if aw is not None:
                self._start_native_awaitable(aw, ack_msg=ack_msg)
            elif self._native_rx_q and not self._closed:
                self._start_native_awaitable(asyncio.sleep(0), ack_msg=None)
            return
        aw, ack_msg = self._process_native_frame_sync(*item)
        if aw is not None:
            self._start_native_awaitable(aw, ack_msg=ack_msg)
    async def _rx_loop(self) -> None:
        exc: BaseException | None = None
        reader = self.reader
        assert reader is not None
        loop = asyncio.get_running_loop()
        proc_start = loop.time()
        read_fn = getattr(reader, "read", None)
        use_stream_decoder = read_packet is _ORIG_READ_PACKET and callable(read_fn)
        try:
            if use_stream_decoder:
                decoder = _MQTT_STREAM_DECODER_CLS(self.max_packet)
                version = self.version
                while not self._closed:
                    ping_sent = self._ping_sent
                    read_start = loop.time() if ping_sent is not None else 0.0
                    chunk = await read_fn(65536)
                    if not chunk:
                        raise asyncio.IncompleteReadError(b"", 1)
                    self.last_rx = loop.time()
                    if self._ping_sent is not None and ping_sent is not None:
                        self._ping_busy += max(0.0, read_start - max(proc_start, self._ping_sent))
                    proc_start = self.last_rx
                    try:
                        frames = decoder.feed_bytes(chunk, version, True)
                    except ValueError as err:
                        raise MqttError(str(err)) from err
                    for pkt_type, flags, topic, packet_id, msg_payload, body in frames:
                        if self._closed:
                            break
                        kind = pkt_type << 4
                        if kind == PUBLISH:
                            msg = Publish(
                                topic or "",
                                msg_payload,
                                (flags >> 1) & 0x03,
                                bool(flags & 1),
                                bool(flags & 8),
                                packet_id,
                            )
                            await self._handle_rx_publish(msg)
                        else:
                            if kind == PINGRESP and self._ping_sent is not None:
                                self._ping_busy += max(0.0, loop.time() - max(proc_start, self._ping_sent))
                            await self._handle_rx_control(loop, kind, kind | flags, body)
            else:
                while not self._closed:
                    ping_sent = self._ping_sent
                    read_start = loop.time() if ping_sent is not None else 0.0
                    hdr, body = await read_packet(reader, self.max_packet)
                    self.last_rx = loop.time()
                    if self._ping_sent is not None and ping_sent is not None:
                        self._ping_busy += max(0.0, read_start - max(proc_start, self._ping_sent))
                    proc_start = self.last_rx
                    kind = hdr & 0xF0
                    if kind == PUBLISH:
                        try:
                            msg = parse_publish(hdr, body, self.version)
                        except MqttError as e:
                            _LOG.debug("dropping malformed PUBLISH: %s", e)
                            continue
                        await self._handle_rx_publish(msg)
                    else:
                        await self._handle_rx_control(loop, kind, hdr, body)
        except asyncio.CancelledError:
            raise
        except (*LINK_ERRORS, MqttError) as e:
            exc = e
        self._lost(exc)
    async def _ack_inbound(self, msg: Publish) -> bool:
        """Acknowledge an inbound QoS 1/2 PUBLISH; False for a QoS 2 resend already delivered."""
        if msg.qos == 1:
            await self._send_ack(build_ack(PUBACK, msg.packet_id))
            return True
        pid2 = msg.packet_id or 0
        fresh = pid2 not in self._rx_qos2   # a resend before PUBREL is a duplicate
        if len(self._rx_qos2) >= 4096 and pid2 not in self._rx_qos2:
            self._rx_qos2.pop(next(iter(self._rx_qos2)))
        self._rx_qos2[pid2] = None
        if self._native_state is not None and 1 <= pid2 <= 65535:
            self._native_state.accept_inbound_qos2(pid2)
        await self._send_ack(build_ack(PUBREC, pid2))
        return fresh
    def _stamp_ping(self) -> None:
        """Start the RTT clock for a PINGREQ as it is written (not while it waits for the
        write lock behind a large publish)."""
        if self._ping_sent is None:
            self._ping_sent = asyncio.get_running_loop().time()
            self._ping_busy = 0.0
    async def _ping_loop(self) -> None:
        if self.keepalive <= 0 or self.ping_tick <= 0:
            return
        loop = asyncio.get_running_loop()
        ping_limit = max(self.ack_timeout, 5.0)
        try:
            while not self._closed:
                now = loop.time()
                if self._ping_sent is not None and self.last_rx < self._ping_sent:
                    sleep_s = min(self.ping_tick, max(0.01, ping_limit - (now - self._ping_sent)))
                else:
                    sleep_s = self.ping_tick
                await asyncio.sleep(sleep_s)
                if self._closed:
                    return
                now = loop.time()
                if self.dead_after is not None and self.dead_after > 0 and now - self.last_rx > self.dead_after:
                    raise MqttError("keepalive timeout")
                if self._ping_sent is not None:
                    if self.last_rx < self._ping_sent:
                        if now - self._ping_sent >= ping_limit:
                            raise MqttError("ping timeout")
                    else:
                        self._ping_sent = None
                idle = self.ping_idle
                if self._ping_sent is None and (
                    idle is None or now - self.last_tx >= idle or now - self.last_rx >= idle
                ):
                    await self.send(_PINGREQ_PKT, on_write=self._stamp_ping)
        except asyncio.CancelledError:
            raise
        except (MqttError, OSError) as exc:
            self._lost(exc)
