# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'uss' == '__init__' else _il.import_module('.uss', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaierUssSessionSplitMixin1:
    __slots__ = ()

    @property
    def connected(self) -> bool:
        return self._connected
    @property
    def attrs(self) -> dict[str, Any]:
        return dict(self._attrs)
    @property
    def localkey_version(self) -> int:
        return self._localkey_version
    @property
    def last_rtt_ms(self) -> float | None:
        return self._last_rtt_ms
    def start(self) -> None:
        """Start background uSS v2 session supervisor without blocking."""
        self._stopped = False
        self._last_error = None
        if not self._attrs:
            self._ready_ev.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._supervisor(), name=f"haier_uss:{self.host}")
    async def stop(self) -> None:
        """Close the persistent session and stop background reconnects."""
        self._stopped = True
        tasks = [t for t in (self._ka_task, self._task) if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        closed_err = HaierProtocolError("haier uSS session closed")
        self._last_error = closed_err
        self._fail_waiters(closed_err)
        self._ready_ev.set()
        await self._close_writer()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._ka_task = None
        self._task = None
        if self._connected:
            self._connected = False
            self._emit_state(False, None)
    async def request_reconnect(self) -> None:
        """Close the active socket so the supervisor reconnects immediately with updated key."""
        await self._close_writer()
    async def wait_ready(self, timeout: float = 3.0) -> dict[str, Any]:
        """Wait for initial appliance status frame on this persistent session."""
        if self._attrs:
            return dict(self._attrs)
        if self._stopped:
            raise self._last_error or HaierProtocolError("haier uSS session closed")
        try:
            await asyncio.wait_for(self._ready_ev.wait(), timeout=max(0.1, float(timeout)))
        except TimeoutError as err:
            if self._last_error is not None:
                raise self._last_error from err
            raise
        if self._stopped and not self._attrs:
            raise self._last_error or HaierProtocolError("haier uSS session closed")
        return dict(self._attrs)
    def _emit_state(self, up: bool, err: Exception | None) -> None:
        if self._on_state is not None:
            with contextlib.suppress(Exception):
                self._on_state(up, err)
    def _notify_biz_waiters(self) -> None:
        for fut in self._biz_waiters:
            if not fut.done():
                fut.set_result(None)
        self._biz_waiters.clear()
    def _fail_waiters(self, err: Exception) -> None:
        if self._cmd_fut is not None and not self._cmd_fut.done():
            self._cmd_fut.set_exception(err)
        if self._hb_fut is not None and not self._hb_fut.done():
            self._hb_fut.set_exception(err)
        self._notify_biz_waiters()
    async def _close_writer(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
    async def _send_biz_epp(self, epp_frame: bytes) -> None:
        async with self._send_lock:
            writer = self._writer
            if writer is None:
                raise HaierProtocolError("haier uSS session not connected")
            cae = build_cae_op_request(epp_frame, self._resolved_did, counter=self._op_counter)
            self._op_counter += 1
            ct = biz_encrypt(self._biz_sn, cae, self.local_key)
            self._biz_sn += 1
            frame = encode_uss(
                INFO_BIZ,
                0,
                ct,
                type_byte=self._speak,
                flag=FLAG_BIZ_ENCRYPTED,
                session=self._session_id,
            )
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=self.timeout)
    async def probe_heartbeat(self, *, timeout_s: float = 1.5, record_rtt: bool = True) -> float | None:
        if self._stopped or self._writer is None:
            return None
        async with self._hb_lock:
            if self._stopped or self._writer is None:
                return None
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[float] = loop.create_future()
            self._hb_fut = fut
            try:
                async with self._send_lock:
                    writer = self._writer
                    if writer is None:
                        return None
                    sn = self._hb_sn
                    self._hb_sn += 1
                    t0 = self._clock()
                    idle_s = max(0.0, t0 - self._last_rx_at) if self._last_rx_at > 0.0 else 0.0
                    writer.write(encode_uss(INFO_HEARTBEAT, sn, b"", type_byte=self._speak, session=self._session_id))
                    await asyncio.wait_for(writer.drain(), timeout=min(self.timeout, timeout_s))
                t1 = await asyncio.wait_for(fut, timeout=timeout_s)
                rtt_ms = max(0.05, (t1 - t0) * 1000.0)
                had_rtt = self._last_rtt_ms is not None
                if record_rtt:
                    self._last_rtt_ms = rtt_ms
                is_idle_wake = had_rtt and idle_s >= 0.8 and rtt_ms >= 40.0
                if record_rtt and not is_idle_wake and self._on_rtt is not None:
                    with contextlib.suppress(Exception):
                        self._on_rtt(rtt_ms)
                return rtt_ms
            except Exception:
                return None
            finally:
                if self._hb_fut is fut:
                    self._hb_fut = None
    async def send_command(self, attr: str, value: Any, *, timeout: float | None = None) -> dict[str, Any]:
        """Send an EPP control write over the live TCP session, falling back if disconnected."""
        epp = _encode_command_for_target(attr, value, model=self.model, category=self.category)
        op_timeout = max(0.3, float(self.timeout if timeout is None else timeout))
        async with self._cmd_lock:
            if not self._connected or self._writer is None:
                try:
                    attrs, kv = await uss_set_property(
                        self.host,
                        self._resolved_did,
                        self.local_key,
                        attr,
                        value,
                        port=self.port,
                        timeout=op_timeout,
                        expected_version=self.expected_version,
                        model=self.model,
                        category=self.category,
                    )
                except Exception as err:
                    _reraise_redacted(err, self.host)
                self._localkey_version = kv
                self._attrs.update(attrs)
                return dict(attrs)

            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._cmd_fut = fut
            try:
                await self._send_biz_epp(epp)
                attrs = await asyncio.wait_for(fut, timeout=op_timeout)
                return attrs or {attr: value}
            except Exception as err:
                _reraise_redacted(err, self.host)
            finally:
                if self._cmd_fut is fut:
                    self._cmd_fut = None
    async def _query_4d01(self) -> bool:
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._biz_waiters.append(fut)
        try:
            await self._send_biz_epp(_EPP_GET_ALL_FRAME)
            await asyncio.wait_for(fut, timeout=min(self.timeout, 4.0))
            return True
        except TimeoutError:
            return False
        finally:
            if fut in self._biz_waiters:
                self._biz_waiters.remove(fut)
    async def _probe_heartbeat_warm(self, *, record_rtt: bool = True) -> float | None:
        hb_to = min(self.timeout, 1.5)
        rtt = await self.probe_heartbeat(timeout_s=hb_to, record_rtt=False)
        if rtt is None:
            return None
        if rtt >= 40.0 and not self._stopped and self._writer is not None:
            warm = await self.probe_heartbeat(timeout_s=hb_to, record_rtt=False)
            if warm is not None and warm < rtt:
                rtt = warm
        if record_rtt:
            self._last_rtt_ms = rtt
            if self._on_rtt is not None:
                with contextlib.suppress(Exception):
                    self._on_rtt(rtt)
        return rtt
    async def _keepalive_loop(self, initial_ev: asyncio.Event) -> None:
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(initial_ev.wait(), timeout=0.5)
            if not initial_ev.is_set() and not self._stopped and self._writer is not None:
                await self._query_4d01()
            await self._probe_heartbeat_warm(record_rtt=True)

            next_sleep = self.keepalive_s
            hb_every = max(1, round(60.0 / self.keepalive_s))
            cycle = 0
            while not self._stopped and self._writer is not None:
                await asyncio.sleep(next_sleep)
                if self._stopped or self._writer is None:
                    break
                cycle_t0 = self._clock()
                since_biz = cycle_t0 - self._last_biz_at
                if since_biz < self.keepalive_s:
                    next_sleep = max(min(0.1, self.keepalive_s), self.keepalive_s - since_biz)
                    continue
                cycle += 1
                # 4D01 refreshes all attributes and resets the module's 17s INFO_BIZ watchdog.
                ok = await self._query_4d01()
                if (self._clock() - self._last_rx_at) > (self.keepalive_s + max(self.timeout, 6.0)):
                    await self._close_writer()
                    break
                if (
                    self._last_rtt_ms is None
                    or self._last_rtt_ms >= 40.0
                    or not ok
                    or (cycle % hb_every == 0)
                ):
                    await self._probe_heartbeat_warm(record_rtt=ok)
                elapsed = max(0.0, self._clock() - cycle_t0)
                next_sleep = max(min(0.1, self.keepalive_s), self.keepalive_s - elapsed)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._close_writer()
    async def _read_loop(self, reader: asyncio.StreamReader, buf: bytearray, initial_ev: asyncio.Event) -> None:
        while not self._stopped:
            for msg in _drain_uss_frames(buf):
                self._last_rx_at = self._clock()
                if msg.info_type == INFO_HEARTBEAT_RESP:
                    if self._hb_fut is not None and not self._hb_fut.done():
                        self._hb_fut.set_result(self._last_rx_at)
                    continue
                if msg.info_type != INFO_BIZ or len(msg.payload) < 48:
                    continue
                _, body = biz_decrypt(msg.payload, self.local_key)
                self._last_biz_at = self._last_rx_at
                if self._biz_waiters:
                    self._notify_biz_waiters()
                parts = _epp_frame_parts(body)
                if parts is not None and parts[0] == EPP_FRAME_TYPE_REFUSED:
                    if self._cmd_fut is not None and not self._cmd_fut.done():
                        self._cmd_fut.set_exception(
                            HaierProtocolError("haier appliance refused outbound command")
                        )
                    continue
                decoded = _decode_status_for_target(
                    body, model=self.model, category=self.category, _parts=parts
                )
                if decoded is not None:
                    ft = parts[0] if parts is not None else 0
                    self._attrs.update(decoded)
                    self._ready_ev.set()
                    initial_ev.set()
                    if self._on_status is not None:
                        with contextlib.suppress(Exception):
                            self._on_status(decoded, ft)
                    if self._cmd_fut is not None and not self._cmd_fut.done() and (ft == 0x02 or ft != 0x06):
                        self._cmd_fut.set_result(dict(decoded) if self._on_status is not None else decoded)
            if not buf and buf.__sizeof__() > 8192:
                buf = bytearray()

            chunk = await reader.read(4096)
            if not chunk:
                raise HaierProtocolError("haier uSS peer closed connection")
            buf.extend(chunk)
            if len(buf) > _MAX_USS_BUF:
                raise HaierProtocolError("uSS receive buffer exceeded limit")
    async def _try_refresh_key(self) -> bool:
        if self._on_key_refresh is None:
            return False
        now = self._clock()
        if now - self._last_key_refresh_at < 120.0:
            return False
        self._last_key_refresh_at = now
        with contextlib.suppress(Exception):
            res = self._on_key_refresh(self._resolved_did)
            if asyncio.iscoroutine(res):
                res = await res
            if (
                isinstance(res, tuple)
                and len(res) == 2
                and isinstance(res[0], str)
                and res[0].strip()
            ):
                new_key, new_vers = res[0].strip(), res[1]
                changed = new_key != self.local_key or new_vers != self.expected_version
                self.local_key = new_key
                self.expected_version = new_vers
                return changed
        return False
    async def _supervisor(self) -> None:
        backoff = 1.0
        fail_streak = 0
        transient_drops = 0
        had_silent_retry = False
        connected_at = 0.0
        try:
            while not self._stopped:
                err_out: Exception | None = None
                silent_retry = False
                try:
                    if not self._resolved_did:
                        uinfo = await async_udiscovery_query(self.host, timeout=min(self.timeout, 2.0))
                        if uinfo is not None and uinfo.device_id:
                            self._resolved_did = norm_mac_compact(uinfo.device_id)
                    if not self._resolved_did:
                        raise HaierProtocolError("haier uSS requires mac/device_id (UDISCOVERY returned none)")
                    if not self.local_key or not self.local_key.strip():
                        await self._try_refresh_key()
                    if not self.local_key or not self.local_key.strip():
                        raise HaierProtocolError("haier uSS requires localKey")

                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(self.host, self.port), timeout=self.timeout
                    )
                    configure_tcp_socket(writer)
                    buf = bytearray()
                    self._writer = writer
                    self._reader = reader

                    session, speak, biz_sn, kv = await _perform_uss_handshake(
                        reader,
                        writer,
                        buf,
                        self._resolved_did,
                        self.local_key,
                        self.timeout,
                        expected_version=self.expected_version,
                    )

                    self._session_id = session
                    self._speak = speak
                    self._biz_sn = biz_sn
                    self._op_counter = 1
                    self._hb_sn = 3
                    self._localkey_version = kv
                    now = self._clock()
                    self._last_rx_at = now
                    self._last_biz_at = now
                    self._last_error = None
                    backoff = 1.0
                    fail_streak = 0
                    connected_at = now
                    self._connected = True
                    had_silent_retry = False
                    self._emit_state(True, None)

                    initial_ev = asyncio.Event()
                    self._ka_task = asyncio.create_task(
                        self._keepalive_loop(initial_ev), name=f"haier_uss_ka:{self.host}"
                    )
                    await self._read_loop(reader, buf, initial_ev)
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    err_out = err
                    self._last_error = err
                finally:
                    if self._ka_task is not None and not self._ka_task.done():
                        self._ka_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await self._ka_task
                    self._ka_task = None
                    self._fail_waiters(err_out or HaierProtocolError("haier uSS session disconnected"))
                    await self._close_writer()
                    # Clear transient session state so reconnects renegotiate cleanly.
                    self._session_id = 0
                    self._speak = TYPE_BYTE_V2
                    self._biz_sn = 0
                    self._op_counter = 1
                    self._hb_sn = 3
                    was_up = self._connected
                    self._connected = False
                    if was_up and not self._stopped and _is_transient_peer_drop(err_out):
                        if self._clock() - connected_at >= 30.0:
                            transient_drops = 0
                        transient_drops += 1
                        if transient_drops <= 2:
                            silent_retry = True
                            had_silent_retry = True
                            _LOG.debug(
                                "haier uSS: transient peer disconnect (%s); reconnecting immediately",
                                _redact_host_in_error(err_out, self.host),
                            )
                    if not silent_retry and (was_up or had_silent_retry or err_out is not None):
                        had_silent_retry = False
                        self._emit_state(False, err_out)

                if self._stopped:
                    break
                if silent_retry:
                    await asyncio.sleep(0.2)
                    continue
                msg = str(err_out or "")
                key_err = (
                    isinstance(err_out, LocalKeyRotatedError)
                    or "localKey" in msg
                    or "rejected handshake" in msg
                )
                refreshed = False
                if key_err and await self._try_refresh_key():
                    backoff = 1.0
                    fail_streak = 0
                    refreshed = True
                else:
                    fail_streak += 1
                max_backoff = 60.0 if fail_streak >= 4 else 30.0
                delay = 0.2 if refreshed else (max_backoff if key_err else backoff)
                if not refreshed:
                    backoff = min(max_backoff, max(1.0, backoff * 2.0))
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
