# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'mqtt' == '__init__' else _il.import_module('.mqtt', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MqttSessionSplitMixin1:
    __slots__ = ()

    # -- state
    @property
    def connected(self) -> bool:
        return not self._closed
    def pid_busy(self, pid: int) -> bool:
        return pid in self._busy_pids
    def next_pid(self) -> int:
        """A packet id not in flight. With ``pid_alloc`` the owner hands out ids, so one
        counter covers both its publishes and this session's subscribes (MQTT wants every
        in-flight id unique, whatever the packet type)."""
        if self._pid_alloc is not None:
            return self._pid_alloc(self.pid_busy)
        ns = self._native_state
        if ns is not None and "pid_busy" not in self.__dict__:
            for _ in range(len(self._busy_pids) + 2):
                cand = ns.alloc_packet_id()
                if cand is None:
                    break
                if cand not in self._busy_pids:
                    self._next_id = int(cand)
                    return self._next_id
        self._next_id = _alloc_free_pid(self._next_id, self.pid_busy)
        return self._next_id
    # -- open / close
    def _has_transport(self) -> bool:
        return self.writer is not None or (self._native_hub is not None and self._native_cid is not None)
    def set_prop_diff(
        self,
        mode: str = "off",
        *,
        client_id: str = "",
        local_bus: bool = False,
        eligible_dids: Iterable[str] = (),
        excluded_dids: Iterable[str] = (),
    ) -> None:
        if self._closed or self._native_hub is None or self._native_cid is None:
            return
        with contextlib.suppress(Exception):
            self._native_hub.mqtt_set_prop_diff(
                self._native_cid,
                mode=mode,
                client_id=client_id,
                local_bus=local_bus,
                eligible_dids=eligible_dids,
                excluded_dids=excluded_dids,
            )
    def invalidate_prop(self, did: str, siid: int, piid: int) -> None:
        if self._closed or self._native_hub is None or self._native_cid is None:
            return
        with contextlib.suppress(Exception):
            self._native_hub.mqtt_invalidate_prop(self._native_cid, did, siid, piid)
    def clear_prop_diff(self) -> None:
        if self._closed or self._native_hub is None or self._native_cid is None:
            return
        with contextlib.suppress(Exception):
            self._native_hub.mqtt_clear_prop_diff(self._native_cid)
    async def open(
        self,
        host: str,
        port: int,
        *,
        ssl: _ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        timeout: float = 5.0,
        username: str | None = None,
        password: str | None = None,
        expected_peer_sha256: str | Collection[str] | None = None,
        native_tls: str | None = None,
        native_cert_pem: bytes | None = None,
        native_key_pem: bytes | None = None,
        ssl_factory: Callable[[], Awaitable[_ssl.SSLContext]] | None = None,
    ) -> None:
        """Connect and wait for CONNACK.

        Link failures are raised as they come (OSError, TimeoutError, SSLError,
        IncompleteReadError); a refusal raises :class:`ConnectRefused`; a wrong
        first packet raises :class:`MqttError`. Nothing is left open on failure.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        self.peer_cert = None
        self.peer_cert_der = None

        port_int = int(port)
        native_mode: str | None = None
        cert_hash = ""
        pins_list: list[str] | None = None
        if can_use_native_mqtt():
            if ssl is None and native_tls is None:
                native_mode = "plain"
            elif native_tls == "system" and ssl is None:
                if _fallback_cache_has(_SYSTEM_TLS_FALLBACK, (host, port_int)):
                    if ssl_factory is not None:
                        ssl = await ssl_factory()
                else:
                    native_mode = "system"
            elif (
                native_tls == "pinned_mtls"
                and native_cert_pem
                and native_key_pem
                and expected_peer_sha256
            ):
                cert_hash = hashlib.sha256(native_cert_pem).hexdigest()
                if not _fallback_cache_has(_PINNED_MTLS_FALLBACK, (host, port_int, cert_hash)):
                    pins_list = (
                        [expected_peer_sha256.lower()]
                        if isinstance(expected_peer_sha256, str)
                        else [str(p).lower() for p in expected_peer_sha256 if p]
                    )
                    if pins_list:
                        native_mode = "pinned_mtls"

        if native_mode is not None:
            try:
                await self._open_native(
                    loop,
                    deadline,
                    host,
                    port_int,
                    native_mode=native_mode,
                    native_cert_pem=native_cert_pem,
                    native_key_pem=native_key_pem,
                    pins_sha256=pins_list,
                    server_hostname=server_hostname,
                    username=username,
                    password=password,
                )
                return
            except BaseException as exc:
                saved_peer_der = self.peer_cert_der
                await self._teardown()
                self.peer_cert = None
                self.peer_cert_der = None
                if isinstance(exc, (asyncio.CancelledError, ConnectRefused, MqttError)):
                    if saved_peer_der is not None and isinstance(exc, (ConnectRefused, MqttError)):
                        self.peer_cert_der = saved_peer_der
                    raise
                low = str(exc).lower()
                if native_mode == "pinned_mtls" and "tls_pin_mismatch:" in low:
                    raise _ssl.SSLCertVerificationError(
                        1, "pinned peer certificate fingerprint mismatch"
                    ) from None
                is_tcp_fail = "tcp:" in low or isinstance(exc, TimeoutError)
                can_fallback = False
                if isinstance(exc, NotImplementedError):
                    can_fallback = True
                elif native_mode in ("system", "pinned_mtls"):
                    can_fallback = isinstance(exc, OSError) and "tls:" in low and not is_tcp_fail
                if not can_fallback:
                    if saved_peer_der is not None and isinstance(
                        exc,
                        (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError),
                    ):
                        self.peer_cert_der = saved_peer_der
                    raise
                _LOG.debug(
                    "native mqtt %s:%d (%s) fallback to OpenSSL: %s",
                    host,
                    port_int,
                    native_mode,
                    exc,
                )
                if native_mode == "system" and ssl is None and ssl_factory is not None:
                    ssl = await ssl_factory()
                fb_timeout = max(deadline - loop.time(), min(float(timeout), 5.0))
                await self._open_python(
                    host,
                    port_int,
                    ssl=ssl,
                    server_hostname=server_hostname,
                    timeout=fb_timeout,
                    username=username,
                    password=password,
                    expected_peer_sha256=expected_peer_sha256,
                )
                if native_mode == "system":
                    _fallback_cache_put(_SYSTEM_TLS_FALLBACK, (host, port_int))
                elif native_mode == "pinned_mtls":
                    _fallback_cache_put(_PINNED_MTLS_FALLBACK, (host, port_int, cert_hash))
                return

        if native_tls == "system" and ssl is None and ssl_factory is not None:
            ssl = await ssl_factory()

        await self._open_python(
            host,
            port_int,
            ssl=ssl,
            server_hostname=server_hostname,
            timeout=timeout,
            username=username,
            password=password,
            expected_peer_sha256=expected_peer_sha256,
        )
    async def _open_python(
        self,
        host: str,
        port: int,
        *,
        ssl: _ssl.SSLContext | None = None,
        server_hostname: str | None = None,
        timeout: float = 5.0,
        username: str | None = None,
        password: str | None = None,
        expected_peer_sha256: str | Collection[str] | None = None,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        self.peer_cert = None
        self.peer_cert_der = None

        try:
            async with asyncio.timeout_at(deadline):
                self.reader, self.writer = await asyncio.open_connection(
                    host, port, ssl=ssl, server_hostname=server_hostname if ssl else None,
                )
                configure_tcp_socket(self.writer)
                ssl_obj = self.writer.get_extra_info("ssl_object")
                if ssl_obj is not None:
                    self.peer_cert = ssl_obj.getpeercert()
                    self.peer_cert_der = ssl_obj.getpeercert(binary_form=True)
                    if expected_peer_sha256:
                        allowed = (
                            {expected_peer_sha256.lower()}
                            if isinstance(expected_peer_sha256, str)
                            else {p.lower() for p in expected_peer_sha256 if p}
                        )
                        actual = (
                            hashlib.sha256(self.peer_cert_der).hexdigest().lower()
                            if self.peer_cert_der
                            else ""
                        )
                        if not actual or actual not in allowed:
                            raise _ssl.SSLCertVerificationError(1, "pinned peer certificate fingerprint mismatch")
                self.writer.write(build_connect(self.client_id, self.keepalive, username, password,
                                                clean=self.clean, version=self.version, will=self.will))
                await self.writer.drain()
                self.last_tx = loop.time()
                hdr, body = await read_packet(self.reader, self.max_packet)
            if hdr & 0xF0 != CONNACK or len(body) < 2 or (self.version == 4 and len(body) != 2):
                raise MqttError(f"unexpected packet 0x{hdr:02x} instead of CONNACK")
            if body[1] != 0:
                raise ConnectRefused(body[1], self.version)
            props = parse_connack_props(body, self.version)
            rmax = props.get(0x21)
            rmax_val = (
                rmax if isinstance(rmax, int) and not isinstance(rmax, bool) and rmax > 0 else 65535
            )
            self.receive_maximum = rmax_val
            self._pub_sem = asyncio.Semaphore(rmax_val) if rmax_val < 65535 else None
        except BaseException:
            await self._teardown()
            raise
        self.last_rx = loop.time()
        self._closed = False
        self.close_reason = None
        self._rx_task = asyncio.create_task(self._rx_loop(), name=f"{self.name}-rx")
        if self.keepalive > 0 and self.ping_tick > 0:
            self._ping_task = asyncio.create_task(self._ping_loop(), name=f"{self.name}-ping")
    async def _open_native(
        self,
        loop: asyncio.AbstractEventLoop,
        deadline: float,
        host: str,
        port: int,
        *,
        native_mode: str,
        native_cert_pem: bytes | None,
        native_key_pem: bytes | None,
        pins_sha256: list[str] | None,
        server_hostname: str | None,
        username: str | None,
        password: str | None,
    ) -> bool:
        hub = get_io_hub()
        if hub is None:
            raise NotImplementedError("io_hub unavailable")

        self.writer = None
        self.reader = None
        self._native_conn_fut = loop.create_future()
        self._native_pre_open_queue.clear()
        self._drain_and_close_native_rx_q()
        self._native_open_done = False
        self._native_early_closed_reason = None
        connack_received = False

        def _on_frame(
            ptype: int,
            flags: int,
            topic: str | None,
            packet_id: int | None,
            payload: bytes,
            raw_remaining: bytes,
        ) -> None:
            if not self._native_open_done:
                fut = self._native_conn_fut
                if fut is not None and not fut.done():
                    fut.set_result((ptype, flags, raw_remaining))
                else:
                    if len(self._native_pre_open_queue) >= _MAX_NATIVE_PRE_OPEN_QUEUE:
                        self._native_early_closed_reason = "pre-open queue overflow"
                        return
                    self._native_pre_open_queue.append(
                        (ptype, flags, topic, packet_id, payload, raw_remaining)
                    )
                return
            self._on_native_frame(ptype, flags, topic, packet_id, payload, raw_remaining)

        def _on_closed(reason: str) -> None:
            if not self._native_open_done:
                self._native_early_closed_reason = reason
                fut = self._native_conn_fut
                if fut is not None and not fut.done():
                    fut.set_exception(_native_close_exc(reason))
                return
            self._on_native_closed(reason)

        use_keepalive = self.keepalive > 0 and self.ping_tick > 0
        rem_connect = max(0.2, deadline - loop.time())
        cid, peer_der = await hub.open_mqtt(
            host,
            port,
            tls_mode=native_mode,
            cert_pem=native_cert_pem,
            key_pem=native_key_pem,
            pins_sha256=pins_sha256,
            sni_host=server_hostname or host,
            connect_timeout=rem_connect,
            protocol_version=self.version,
            max_packet=self.max_packet,
            keepalive=float(self.keepalive) if use_keepalive else 0.0,
            ping_tick=float(self.ping_tick) if use_keepalive else 0.0,
            ping_idle=self.ping_idle,
            dead_after=self.dead_after,
            ack_timeout=self.ack_timeout,
            on_frame=_on_frame,
            on_ping_rtt=self._on_native_ping_rtt,
            on_closed=_on_closed,
        )
        self._native_hub = hub
        self._native_cid = cid
        self._native_keepalive_active = use_keepalive
        self.peer_cert_der = bytes(peer_der) if peer_der else None
        if self._native_early_closed_reason is not None:
            raise _native_close_exc(self._native_early_closed_reason)

        conn_pkt = build_connect(
            self.client_id,
            self.keepalive,
            username,
            password,
            clean=self.clean,
            version=self.version,
            will=self.will,
        )
        try:
            hub.send_mqtt(cid, conn_pkt)
        except RuntimeError as exc:
            raise ConnectionResetError(str(exc)) from exc
        self.last_tx = loop.time()

        rem_wait = max(0.05, deadline - loop.time())
        ptype, flags, body = await asyncio.wait_for(self._native_conn_fut, timeout=rem_wait)
        self._native_conn_fut = None
        hdr = (ptype << 4) | (flags & 0x0F)
        if hdr & 0xF0 != CONNACK or len(body) < 2 or (self.version == 4 and len(body) != 2):
            raise MqttError(f"unexpected packet 0x{hdr:02x} instead of CONNACK")
        connack_received = True
        if body[1] != 0:
            raise ConnectRefused(body[1], self.version)
        props = parse_connack_props(body, self.version)
        rmax = props.get(0x21)
        rmax_val = (
            rmax if isinstance(rmax, int) and not isinstance(rmax, bool) and rmax > 0 else 65535
        )
        self.receive_maximum = rmax_val
        self._pub_sem = asyncio.Semaphore(rmax_val) if rmax_val < 65535 else None
        self.last_rx = loop.time()
        self._closed = False
        self.close_reason = None
        early_close = self._native_early_closed_reason
        self._native_early_closed_reason = None
        self._native_open_done = True
        while self._native_pre_open_queue and not self._closed:
            self._on_native_frame(*self._native_pre_open_queue.popleft())
        if early_close is not None and not self._closed:
            expected_cid = cid

            def _fire_early_close(reason: str = early_close, ecid: int = expected_cid) -> None:
                if not self._closed and self._native_cid == ecid:
                    self._on_native_closed(reason)

            loop.call_soon(_fire_early_close)
        return connack_received
    async def close(self, *, send_disconnect: bool = True) -> None:
        """Deliberate shutdown: DISCONNECT (best effort), then tear down. No on_close.
        A cancelled caller still gets the socket and tasks torn down."""
        await finish_cleanup(self._close(send_disconnect))
    async def _close(self, send_disconnect: bool) -> None:
        if not self._closed and send_disconnect:
            with contextlib.suppress(TimeoutError, MqttError):
                async with asyncio.timeout(1.0):
                    await self.send(_DISCONNECT_PKT)
        self._closed = True
        await self._teardown()
    def _drain_and_close_native_rx_q(self) -> None:
        q = self._native_rx_q
        while q:
            item = q.popleft()
            if len(item) == 2 and item[0] == "await" and inspect.iscoroutine(item[1]):
                item[1].close()
    async def _teardown(self) -> None:
        self._closed = True
        if self._ack_space is not None:
            self._ack_space.set()
        cfut, self._native_conn_fut = self._native_conn_fut, None
        if cfut is not None and not cfut.done():
            cfut.cancel()
        self._native_pre_open_queue.clear()
        self._drain_and_close_native_rx_q()
        self._native_open_done = False
        self._native_early_closed_reason = None
        self._native_keepalive_active = False
        await cancel_tasks((self._ping_task, self._rx_task, self._ack_task, self._native_rx_task))
        self._ping_task = self._rx_task = self._ack_task = self._native_rx_task = None
        self._ack_queue.clear()
        self._fail_pending(None)
        self._rx_qos2.clear()
        if self._native_state is not None:
            self._native_state.reset()
        nhub, ncid = self._native_hub, self._native_cid
        self._native_hub = None
        self._native_cid = None
        if nhub is not None and ncid is not None:
            with contextlib.suppress(Exception):
                nhub.close_mqtt(ncid)
        w, self.writer, self.reader = self.writer, None, None
        if w is not None:
            loop = getattr(w, "_loop", None)
            if loop is not None and getattr(loop, "is_closed", lambda: False)():
                with contextlib.suppress(Exception):
                    w.close()
                return
            await safe_close_writer(w, timeout=1.0)
            _cleanup_transport_fds(w)
    def _lost(self, exc: BaseException | None) -> None:
        """The link died under us: fail waiters, stop pinging, tell the owner once."""
        if self._closed:
            return
        self._closed = True
        if self._ack_space is not None:
            self._ack_space.set()
        self._ack_queue.clear()
        self._native_pre_open_queue.clear()
        self._drain_and_close_native_rx_q()
        self.close_reason = exc
        self._fail_pending(exc)
        me = asyncio.current_task()
        for t in (self._ping_task, self._rx_task, self._ack_task, self._native_rx_task):
            if t is not None and not t.done() and t is not me:
                t.cancel()
        nhub, ncid = self._native_hub, self._native_cid
        self._native_hub = None
        self._native_cid = None
        if nhub is not None and ncid is not None:
            with contextlib.suppress(Exception):
                nhub.close_mqtt(ncid)
        w, self.writer, self.reader = self.writer, None, None
        if w is not None:
            with contextlib.suppress(Exception):  # pragma: no cover - transport already gone
                w.close()
            _cleanup_transport_fds(w)
        if self.on_close is not None:
            try:
                self.on_close(exc)
            except Exception:
                _LOG.exception("mqtt close handler failed")
    def _fail_pending(self, exc: BaseException | None) -> None:
        why = type(exc).__name__ if exc else "closed"
        err = MqttError(f"connection lost: {why}")
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()
        self._busy_pids.clear()
        if self._native_state is not None:
            self._native_state.reset()
        pw, self._ping_wait = self._ping_wait, None
        if pw is not None and not pw.done():
            pw.set_exception(err)
    # -- sending
    async def send(self, data: bytes, *, on_write: Callable[[], None] | None = None) -> None:
        """Write one packet. ``on_write`` runs inside the write lock, right before the bytes
        go out, so a timing taken there leaves out the wait for the lock."""
        if self._closed or not self._has_transport():
            raise MqttError("not connected")
        if self._native_hub is not None and self._native_cid is not None:
            nhub, ncid = self._native_hub, self._native_cid
            try:
                if on_write is not None:
                    on_write()
                nhub.send_mqtt(ncid, data)
            except (OSError, RuntimeError) as exc:
                self._lost(_normalize_native_send_exc(exc))
                raise MqttError(f"send failed: {type(exc).__name__}") from exc
            self.last_tx = asyncio.get_running_loop().time()
            return
        async with self._wlock:
            w = self.writer
            if self._closed or w is None:
                raise MqttError("not connected")
            try:
                if on_write is not None:
                    on_write()
                w.write(data)
                if writer_needs_drain(w):
                    async with asyncio.timeout(self.write_timeout):
                        await w.drain()
            except (OSError, RuntimeError, TimeoutError) as exc:
                self._lost(exc)
                raise MqttError(f"send failed: {type(exc).__name__}") from exc
        self.last_tx = asyncio.get_running_loop().time()
    def _enqueue_ack(self, data: bytes) -> None:
        self._ack_queue.append(data)
        if self._ack_task is None or self._ack_task.done():
            self._ack_task = asyncio.create_task(self._ack_loop(), name=f"{self.name}-ack")
    async def _ack_loop(self) -> None:
        try:
            while self._ack_queue and not self._closed:
                async with self._wlock:
                    batch = bytearray()
                    while self._ack_queue and len(batch) < 4096:
                        item = self._ack_queue.popleft()
                        if item:
                            batch.extend(item)
                    if self._ack_space is not None and len(self._ack_queue) < _MAX_ACK_QUEUE:
                        self._ack_space.set()
                    w = self.writer
                    if self._closed or w is None:
                        break
                    try:
                        if batch:
                            w.write(bytes(batch))
                        if writer_needs_drain(w):
                            async with asyncio.timeout(self.write_timeout):
                                await w.drain()
                    except (OSError, RuntimeError, TimeoutError) as exc:
                        self._lost(exc)
                        raise MqttError(f"send failed: {type(exc).__name__}") from exc
                if batch:
                    self.last_tx = asyncio.get_running_loop().time()
        except asyncio.CancelledError:
            raise
        except (MqttError, OSError) as exc:
            self._lost(exc)
        finally:
            if self._ack_space is not None:
                self._ack_space.set()
    async def _send_ack(self, data: bytes) -> None:
        """Write an inbound ACK without blocking ``_rx_loop`` behind a contended ``_wlock``."""
        if self._closed or not self._has_transport():
            raise MqttError("not connected")
        if self._native_hub is not None and self._native_cid is not None:
            try:
                self._native_hub.send_mqtt(self._native_cid, data)
            except (OSError, RuntimeError) as exc:
                self._lost(_normalize_native_send_exc(exc))
                raise MqttError(f"send failed: {type(exc).__name__}") from exc
            self.last_tx = asyncio.get_running_loop().time()
            return
        w = self.writer
        if self._closed or w is None:
            raise MqttError("not connected")
        if not self._wlock.locked() and not self._ack_queue and not writer_needs_drain(w):
            try:
                w.write(data)
            except (OSError, RuntimeError) as exc:
                self._lost(_normalize_native_send_exc(exc))
                raise MqttError(f"send failed: {type(exc).__name__}") from exc
            self.last_tx = asyncio.get_running_loop().time()
            if writer_needs_drain(w):
                self._enqueue_ack(b"")
            return
        if len(self._ack_queue) >= _MAX_ACK_QUEUE:
            ev = self._ack_space
            if ev is None:
                ev = self._ack_space = asyncio.Event()
            while len(self._ack_queue) >= _MAX_ACK_QUEUE and not self._closed:
                ev.clear()
                await ev.wait()
            if self._closed:
                raise MqttError("not connected")
        self._enqueue_ack(data)
    async def request(self, kind: int, pid: int, data: bytes,
                      timeout: float | None = None) -> bytes:
        """Send ``data`` and wait for the ack of type ``kind`` with ``pid``."""
        fut = asyncio.get_running_loop().create_future()
        self._pending[(kind, pid)] = fut
        self._busy_pids.add(pid)
        try:
            await self.send(data)
            async with asyncio.timeout(self.ack_timeout if timeout is None else timeout):
                return await fut
        except TimeoutError as exc:
            raise MqttError(f"ack timeout for packet {pid}") from exc
        finally:
            self._pending.pop((kind, pid), None)
            self._busy_pids.discard(pid)
            if self._native_state is not None and 1 <= pid <= 65535:
                self._native_state.ack_packet_id(pid)
    async def _publish_once(self, topic: str, payload: bytes, qos: int, retain: bool,
                            version: int, check_topic: bool) -> int:
        pid = self.next_pid()
        data = build_publish(topic, payload, qos, pid, retain, version=version,
                             check_topic=check_topic)
        if qos == 1:
            body = await self.request(PUBACK, pid, data)
            return ack_reason(body)
        body = await self.request(PUBREC, pid, data)
        rc = ack_reason(body)
        if rc < 0x80:
            await self.request(PUBCOMP, pid, build_ack(PUBREL, pid))
        return rc
