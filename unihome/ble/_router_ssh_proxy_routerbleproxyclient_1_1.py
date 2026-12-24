# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'router_ssh_proxy' == '__init__' else _il.import_module('.router_ssh_proxy', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterBleProxyClientSplitMixin1:
    __slots__ = ()

    def set_tracked_macs(self, tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None) -> None:
        self._tracked_macs = tracked_macs
        self.push_tracked_macs()
        if self._native_tap_id and self._io_hub is not None:
            self._io_hub.refresh_tracked_macs()
    def _resolve_tracked_macs(self) -> tuple[str, ...]:
        src = self._tracked_macs
        if src is None:
            return ()
        try:
            raw = src() if callable(src) else src
            return _normalize_mac_filter(raw)
        except Exception:
            return ()
    def _resolve_tracked_macs_or_none(self) -> tuple[str, ...] | None:
        src = self._tracked_macs
        if src is None:
            return None
        try:
            raw = src() if callable(src) else src
            if raw is None:
                return None
            return _normalize_mac_filter(raw)
        except Exception:
            return None
    def push_tracked_macs(self, *, force: bool = False) -> bool:
        """Push updated tracked-MAC allowlist over live stream stdin/socket when changed."""
        if self._native_tap_id and self._io_hub is not None:
            self._io_hub.refresh_tracked_macs()
        macs = self._resolve_tracked_macs()
        if not force and macs == self._last_pushed_macs:
            return False
        if not self.connected:
            return False
        if self.active_mode == "lan_direct" and self._direct_writer is None and self._native_tap_id and self._io_hub is not None:
            send_fn = getattr(self._io_hub, "send_hci_tap", None)
            if callable(send_fn):
                try:
                    send_fn(self._native_tap_id, f"M {','.join(macs)}\n".encode("ascii"))
                    self._last_pushed_macs = macs
                    return True
                except Exception:
                    return False
        target = (
            self._direct_writer
            if self.active_mode == "lan_direct" and self._direct_writer is not None
            else getattr(self._proc, "stdin", None) if self._proc is not None else None
        )
        if target is None or not callable(getattr(target, "write", None)):
            return False
        is_closing = getattr(target, "is_closing", None)
        if callable(is_closing) and is_closing():
            return False
        try:
            target.write(f"M {','.join(macs)}\n".encode("ascii"))
            self._last_pushed_macs = macs
            return True
        except Exception:
            return False
    @property
    def proxy_id(self) -> str:
        return self.config.effective_id
    def start(self) -> None:
        if not self.config.enabled:
            return
        if self._task is not None and not self._task.done():
            return
        self._stop_ev.clear()
        self._task = asyncio.create_task(self._run_loop(), name=f"unihome_router_ble_{self.proxy_id}")
    async def stop(self, *, restore_router: bool = False) -> None:
        self._stop_ev.set()
        task, self._task = self._task, None
        try:
            w, self._direct_writer = self._direct_writer, None
            if w is not None:
                with contextlib.suppress(Exception):
                    w.close()
                    await finish_cleanup(w.wait_closed(), grace=1.5)
            await self._kill_proc()
        finally:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await finish_cleanup(task, grace=2.5)
            await self._kill_proc()
            ap, self._askpass = self._askpass, None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            self.connected = False
            self.active_mode = ""
            if restore_router:
                with contextlib.suppress(Exception):
                    await self._restore_fn(self.config)
    async def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            await finish_cleanup(kill_process(proc))
    @staticmethod
    async def _reap_proc_and_err(proc: Any, err_task: asyncio.Task[None] | None) -> None:
        try:
            if proc is not None:
                await kill_process(proc)
        finally:
            if err_task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(err_task, timeout=0.5)
                if not err_task.done():
                    err_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await err_task
    async def _drain_stderr(self, stream: Any) -> None:
        with contextlib.suppress(Exception):
            while chunk := await stream.read(1024):
                self._err_tail = (self._err_tail + chunk.decode("utf-8", "replace"))[-2048:]
    def _parse_ready_line(self, line: str) -> bool:
        if line == "TAP_READY_STREAM":
            return True
        if not line.startswith("TAP_READY"):
            return False
        for tok in line.split()[1:]:
            k, _, val = tok.partition("=")
            if k == "miio_bt":
                with contextlib.suppress(ValueError):
                    self.miio_bt_pid = int(val)
            elif k == "reused":
                self.reused_tap = val == "1"
        return True
    async def _ensure_tap_oneshot(self) -> None:
        rc, out, err, legacy = await _run_ssh_oneshot(
            self.config,
            "sh -s",
            stdin_bytes=_build_ensure_tap_sh().encode("utf-8"),
            timeout=self.config.connect_timeout + 15.0,
            legacy_rsa=self._legacy_rsa,
        )
        if legacy:
            self._legacy_rsa = True
        for line in (out or "").splitlines():
            if self._parse_ready_line(line.strip()):
                return
        msg = (err or out or f"tap setup exited {rc}").strip().splitlines()[-1][:240]
        raise ConnectionError(msg)
    async def _upload_stream_oneshot(self) -> None:
        rc, out, err, legacy = await _run_ssh_oneshot(
            self.config,
            "sh -s",
            stdin_bytes=_build_upload_stream_sh().encode("utf-8"),
            timeout=self.config.connect_timeout + 10.0,
            legacy_rsa=self._legacy_rsa,
        )
        if legacy:
            self._legacy_rsa = True
        for line in (out or "").splitlines():
            if line.strip() == "STREAM_UPLOADED":
                return
        msg = (err or out or f"stream upload exited {rc}").strip().splitlines()[-1][:240]
        raise ConnectionError(msg)
    async def _ensure_direct_oneshot(self, token: str) -> None:
        for _step in range(3):
            rc, out, err, legacy = await _run_ssh_oneshot(
                self.config,
                "sh -s",
                stdin_bytes=_build_ensure_direct_sh(self.config.lan_port, token).encode("utf-8"),
                timeout=self.config.connect_timeout + 15.0,
                legacy_rsa=self._legacy_rsa,
            )
            if legacy:
                self._legacy_rsa = True
            lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
            if any(ln.startswith("DIRECT_READY") for ln in lines):
                return
            if "TAP_NOT_READY" in lines:
                await self._ensure_tap_oneshot()
                continue
            if "STREAM_NOT_READY" in lines:
                await self._upload_stream_oneshot()
                continue
            msg = (err or out or f"direct setup exited {rc}").strip().splitlines()[-1][:240]
            raise ConnectionError(msg)
        raise ConnectionError("router BLE direct setup retries exhausted")
    async def _stream_hci(
        self,
        reader: Any,
        *,
        pause_transport: Any = None,
        raw_fd: int = -1,
        eof_label: str = "ssh stream EOF",
        use_native: bool = True,
    ) -> None:
        from unihome.net.io_hub import get_io_hub

        hub = get_io_hub() if use_native else None
        attached_native = False
        if hub is not None and pause_transport is not None and raw_fd >= 0:
            pause_transport.pause_reading()
            dup_fd = -1
            handed_to_closing_hub = False
            try:
                dup_fd = os.dup(raw_fd)
                buf = getattr(reader, "_buffer", None)
                leftover = bytes(buf) if buf else b""
                if buf is not None:
                    buf.clear()
                closed_fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()

                def _on_native_adv(adv_tuple: tuple[Any, ...]) -> None:
                    now = time.monotonic()
                    mac, rssi, atype, name, svc, mfr, mesh_msgs, mesh_bcns = adv_tuple
                    self.last_heartbeat_ts = now
                    adv = Advertisement(
                        mac=mac,
                        rssi=rssi,
                        address_type=atype,
                        name=name,
                        service_data=svc,
                        manufacturer_data=mfr,
                        mesh_messages=mesh_msgs,
                        mesh_beacons=mesh_bcns,
                        source_node=self.proxy_id,
                        rx_mono=now,
                    )
                    self.adv_count += 1
                    self.last_adv_ts = now
                    self.last_rssi = rssi
                    self._on_adv(adv, self.proxy_id)

                def _on_native_hb() -> None:
                    self.last_heartbeat_ts = time.monotonic()

                def _on_native_closed(reason: str) -> None:
                    if not closed_fut.done():
                        closed_fut.set_result(reason)

                handed_to_closing_hub = bool(getattr(hub, "_closes_tap_fd", False))
                tap_id = hub.attach_hci_tap_fd(
                    dup_fd,
                    leftover,
                    int(_HEARTBEAT_TIMEOUT_S * 1000),
                    on_adv=_on_native_adv,
                    on_hb=_on_native_hb,
                    on_closed=_on_native_closed,
                    tracked_provider=self._resolve_tracked_macs_or_none,
                )
            except BaseException:
                if dup_fd >= 0 and not handed_to_closing_hub:
                    with contextlib.suppress(OSError):
                        os.close(dup_fd)
                with contextlib.suppress(Exception):
                    pause_transport.resume_reading()
                raise
            self._io_hub = hub
            self._native_tap_id = tap_id
            attached_native = True
            stop_task = asyncio.create_task(self._stop_ev.wait())
            try:
                await asyncio.wait(
                    {closed_fut, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not stop_task.done():
                    stop_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await stop_task
                hub.close_hci_tap(tap_id)
                self._native_tap_id = 0
                self._io_hub = None
            if closed_fut.done() and not self._stop_ev.is_set():
                reason = closed_fut.result() or eof_label
                if "timeout" in reason.lower():
                    raise TimeoutError(reason)
                raise ConnectionError(self._err_tail.strip() or reason or eof_label)

        if not attached_native:
            decoder = _HCI_TAP_DECODER()
            hb_tail = b""
            while not self._stop_ev.is_set():
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=_HEARTBEAT_TIMEOUT_S)
                except TimeoutError:
                    raise TimeoutError("router BLE tap heartbeat timeout") from None
                if not chunk:
                    raise ConnectionError(self._err_tail.strip() or eof_label)
                now = time.monotonic()
                adv_tuples = decoder.feed_adv_reports(chunk, True)
                hb_window = hb_tail + chunk if hb_tail else chunk
                hb_tail = hb_window[-3:]
                if adv_tuples or b"UH\x00\x00" in hb_window:
                    self.last_heartbeat_ts = now
                for mac, rssi, atype, name, svc, mfr, mesh_msgs, mesh_bcns in adv_tuples:
                    adv = Advertisement(
                        mac=mac,
                        rssi=rssi,
                        address_type=atype,
                        name=name,
                        service_data=svc,
                        manufacturer_data=mfr,
                        mesh_messages=mesh_msgs,
                        mesh_beacons=mesh_bcns,
                        source_node=self.proxy_id,
                        rx_mono=now,
                    )
                    self.adv_count += 1
                    self.last_adv_ts = now
                    self.last_rssi = rssi
                    self._on_adv(adv, self.proxy_id)
    async def _run_once_lan_direct(self) -> None:
        cfg = self.config
        reached_connected = False

        async def _try_connect(token: str) -> tuple[Any, Any]:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(cfg.host, cfg.lan_port),
                timeout=cfg.connect_timeout,
            )
            try:
                transport = getattr(writer, "transport", None)
                sock = transport.get_extra_info("socket") if transport is not None else None
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                writer.write(f"AUTH {token}\n".encode("ascii"))
                drain = getattr(writer, "drain", None)
                if callable(drain):
                    await asyncio.wait_for(drain(), timeout=cfg.connect_timeout)
                banner_deadline = time.monotonic() + cfg.connect_timeout + 5.0
                while not self._stop_ev.is_set():
                    rem = banner_deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError("router BLE direct handshake timeout")
                    raw_line = await asyncio.wait_for(reader.readline(), timeout=rem)
                    if not raw_line:
                        raise ConnectionError("router BLE direct closed before TAP_READY")
                    text = raw_line.decode("utf-8", "replace").strip()
                    if self._parse_ready_line(text):
                        return reader, writer
                    if text.startswith("ERR") or text == "TAP_NOT_READY":
                        raise ConnectionError(text)
                raise asyncio.CancelledError()
            except Exception:
                with contextlib.suppress(Exception):
                    writer.close()
                    wc: Any = getattr(writer, "wait_closed", None)
                    if callable(wc):
                        await asyncio.wait_for(wc(), timeout=1.0)
                raise

        reader: Any = None
        writer: Any = None
        try:
            use_native_tcp = self._spawn_fn is None and sys.platform != "win32"
            hub: Any = None
            if use_native_tcp:
                with contextlib.suppress(Exception):
                    from unihome.net.io_hub import get_io_hub

                    hub = get_io_hub()
            if hub is not None and callable(getattr(hub, "open_hci_tap_tcp", None)):
                async def _run_native_direct(token: str) -> None:
                    nonlocal reached_connected
                    closed_fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()

                    def _on_native_adv(adv_tuple: tuple[Any, ...]) -> None:
                        now = time.monotonic()
                        mac, rssi, atype, name, svc, mfr, mesh_msgs, mesh_bcns = adv_tuple
                        self.last_heartbeat_ts = now
                        adv = Advertisement(
                            mac=mac,
                            rssi=rssi,
                            address_type=atype,
                            name=name,
                            service_data=svc,
                            manufacturer_data=mfr,
                            mesh_messages=mesh_msgs,
                            mesh_beacons=mesh_bcns,
                            source_node=self.proxy_id,
                            rx_mono=now,
                        )
                        self.adv_count += 1
                        self.last_adv_ts = now
                        self.last_rssi = rssi
                        self._on_adv(adv, self.proxy_id)

                    def _on_native_hb() -> None:
                        nonlocal reached_connected
                        self.last_heartbeat_ts = time.monotonic()
                        if not reached_connected:
                            reached_connected = True
                            self.active_mode = "lan_direct"
                            self.connected = True
                            self._last_pushed_macs = ()
                            self.last_error = ""
                            self.push_tracked_macs()

                    def _on_native_closed(reason: str) -> None:
                        if not closed_fut.done():
                            closed_fut.set_result(reason)

                    tap_id = hub.open_hci_tap_tcp(
                        cfg.host,
                        cfg.lan_port,
                        auth_token=token,
                        heartbeat_timeout_ms=int(_HEARTBEAT_TIMEOUT_S * 1000),
                        on_adv=_on_native_adv,
                        on_hb=_on_native_hb,
                        on_closed=_on_native_closed,
                        tracked_provider=self._resolve_tracked_macs_or_none,
                    )
                    self._io_hub = hub
                    self._native_tap_id = tap_id
                    stop_task = asyncio.create_task(self._stop_ev.wait())
                    try:
                        await asyncio.wait(
                            {closed_fut, stop_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        if not stop_task.done():
                            stop_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await stop_task
                        hub.close_hci_tap(tap_id)
                        self._native_tap_id = 0
                        self._io_hub = None
                    if closed_fut.done() and not self._stop_ev.is_set():
                        reason = closed_fut.result() or "lan_direct stream EOF"
                        if "timeout" in reason.lower():
                            raise TimeoutError(reason)
                        raise ConnectionError(self._err_tail.strip() or reason or "lan_direct stream EOF")

                native_ok = True
                try:
                    if self._direct_token:
                        try:
                            await _run_native_direct(self._direct_token)
                        except NotImplementedError:
                            raise
                        except Exception:
                            if reached_connected:
                                raise
                    if not reached_connected and not self._stop_ev.is_set():
                        if not self._direct_token:
                            self._direct_token = secrets.token_hex(24)
                        try:
                            await self._ensure_direct_oneshot(self._direct_token)
                            await _run_native_direct(self._direct_token)
                        except Exception:
                            self._direct_token = secrets.token_hex(24)
                            raise
                except NotImplementedError:
                    native_ok = False
                if native_ok:
                    return

            if self._direct_token:
                with contextlib.suppress(Exception):
                    reader, writer = await _try_connect(self._direct_token)
            if writer is None:
                if not self._direct_token:
                    self._direct_token = secrets.token_hex(24)
                try:
                    await self._ensure_direct_oneshot(self._direct_token)
                    reader, writer = await _try_connect(self._direct_token)
                except Exception:
                    self._direct_token = secrets.token_hex(24)
                    raise
            assert reader is not None and writer is not None
            self._direct_writer = writer
            self.active_mode = "lan_direct"
            self.connected = True
            reached_connected = True
            self._last_pushed_macs = ()
            self.last_error = ""
            self.last_heartbeat_ts = time.monotonic()
            self.push_tracked_macs()

            transport = getattr(writer, "transport", None)
            sock = transport.get_extra_info("socket") if transport is not None else None
            raw_fd = -1
            if sock is not None:
                with contextlib.suppress(Exception):
                    raw_fd = int(sock.fileno())
            await self._stream_hci(
                reader,
                pause_transport=transport,
                raw_fd=raw_fd,
                eof_label="lan_direct stream EOF",
                use_native=self._spawn_fn is None and sys.platform != "win32",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not reached_connected and not self._stop_ev.is_set():
                raise _LanDirectFallbackError(str(exc)) from exc
            raise
        finally:
            self.connected = False
            self.active_mode = ""
            self._last_pushed_macs = ()
            w, self._direct_writer = self._direct_writer, None
            if w is not None:
                with contextlib.suppress(Exception):
                    w.close()
                    wc: Any = getattr(w, "wait_closed", None)
                    if callable(wc):
                        await finish_cleanup(wc(), grace=1.5)
