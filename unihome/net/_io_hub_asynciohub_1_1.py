# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'io_hub' == '__init__' else _il.import_module('.io_hub', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _AsyncIoHubSplitMixin1:
    __slots__ = ()
    _closes_tap_fd = True

    def has_active_sessions(self) -> bool:
        """Return True while any native transport or tap session is registered on this hub."""
        return bool(
            self._conns
            or self._taps
            or self._mqtts
            or self._tcps
            or self._udps
            or self._wss
            or self._links
            or self._miios
        )
    def _alloc_id(self) -> int:
        ident = self._next_id
        self._next_id += 1
        return ident
    def _dispatch_event(self, ev: tuple[Any, ...]) -> None:
        kind = ev[0]
        if kind == "connected":
            cid = int(ev[1])
            entry = self._conns.get(cid)
            if entry is None:
                return
            entry.connected = True
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_result(cid)
            return

        if kind == "frame":
            cid, msg_type, payload = int(ev[1]), int(ev[2]), ev[3]
            entry = self._conns.get(cid)
            if entry is not None:
                entry.on_frame(msg_type, payload)
            return

        if kind == "ble_adv":
            cid, mac_int, rssi, addr_type, raw_ad = (
                int(ev[1]),
                int(ev[2]),
                int(ev[3]),
                int(ev[4]),
                ev[5],
            )
            entry = self._conns.get(cid)
            if entry is not None:
                entry.on_ble_adv(mac_int, rssi, addr_type, raw_ad)
            return

        if kind == "hci_adv":
            tap_id, adv_tuple = int(ev[1]), ev[2]
            tap = self._taps.get(tap_id)
            if tap is not None:
                tap.on_adv(adv_tuple)
            return

        if kind == "hci_hb":
            tap_id = int(ev[1])
            tap = self._taps.get(tap_id)
            if tap is not None and tap.on_hb is not None:
                tap.on_hb()
            return

        if kind == "disconnected":
            cid, reason = int(ev[1]), str(ev[2] or "disconnected")
            entry = self._conns.pop(cid, None)
            self._tracked_providers.pop(("conn", cid), None)
            self.refresh_tracked_macs()
            if entry is None:
                return
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError(reason))
            else:
                entry.on_disconnected(reason)
            return

        if kind == "tap_closed":
            tap_id, reason = int(ev[1]), str(ev[2] or "eof")
            tap = self._taps.pop(tap_id, None)
            self._tracked_providers.pop(("tap", tap_id), None)
            self.refresh_tracked_macs()
            if tap is not None:
                tap.on_closed(reason)
            return

        if kind == "mqtt_connected":
            cid = int(ev[1])
            peer_der = bytes(ev[2]) if ev[2] else b""
            m_entry = self._mqtts.get(cid)
            if m_entry is None:
                return
            m_entry.connected = True
            fut = m_entry.conn_fut
            m_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_result(peer_der)
            return

        if kind == "mqtt_frame":
            cid = int(ev[1])
            m_entry = self._mqtts.get(cid)
            if m_entry is not None:
                m_entry.on_frame(int(ev[2]), int(ev[3]), ev[4], ev[5], ev[6], ev[7])
            return

        if kind == "mqtt_ping_rtt":
            cid = int(ev[1])
            m_entry = self._mqtts.get(cid)
            if m_entry is not None and m_entry.on_ping_rtt is not None:
                m_entry.on_ping_rtt(float(ev[2]))
            return

        if kind == "mqtt_closed":
            cid, reason = int(ev[1]), str(ev[2] or "closed")
            m_entry = self._mqtts.pop(cid, None)
            if m_entry is None:
                return
            fut = m_entry.conn_fut
            m_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(_connect_exc(reason))
            else:
                m_entry.on_closed(reason)
            return

        if kind == "tcp_connected":
            cid = int(ev[1])
            t_entry = self._tcps.get(cid)
            if t_entry is None:
                return
            t_entry.connected = True
            fut = t_entry.conn_fut
            t_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_result(cid)
            return

        if kind == "tcp_data":
            cid = int(ev[1])
            t_entry = self._tcps.get(cid)
            if t_entry is not None:
                t_entry.on_data(ev[2])
            return

        if kind == "tcp_closed":
            cid, reason = int(ev[1]), str(ev[2] or "eof")
            t_entry = self._tcps.pop(cid, None)
            if t_entry is None:
                return
            fut = t_entry.conn_fut
            t_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(_connect_exc(reason))
            else:
                t_entry.on_closed(reason)
            return

        if kind == "udp_datagram":
            sid = int(ev[1])
            u_entry = self._udps.get(sid)
            if u_entry is not None:
                u_entry.on_datagram(ev[2])
            return

        if kind == "udp_closed":
            sid, reason = int(ev[1]), str(ev[2] or "closed")
            u_entry = self._udps.pop(sid, None)
            if u_entry is not None:
                u_entry.on_closed(reason)
            return

        if kind == "ws_connected":
            cid = int(ev[1])
            w_entry = self._wss.get(cid)
            if w_entry is None:
                return
            w_entry.connected = True
            fut = w_entry.conn_fut
            w_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_result(cid)
            return

        if kind == "ws_msg":
            cid = int(ev[1])
            w_entry = self._wss.get(cid)
            if w_entry is not None:
                w_entry.on_msg(bool(ev[2]), ev[3])
            return

        if kind == "ws_pong":
            cid = int(ev[1])
            w_entry = self._wss.get(cid)
            if w_entry is not None and w_entry.on_pong is not None:
                w_entry.on_pong(float(ev[2]) if ev[2] is not None else 0.0)
            return

        if kind == "ws_closed":
            cid, reason = int(ev[1]), str(ev[2] or "closed")
            w_entry = self._wss.pop(cid, None)
            if w_entry is None:
                return
            fut = w_entry.conn_fut
            w_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(_connect_exc(reason))
            else:
                w_entry.on_closed(reason)
            return

        if kind == "link_connected":
            cid = int(ev[1])
            l_entry = self._links.get(cid)
            if l_entry is None:
                return
            l_entry.connected = True
            fut = l_entry.conn_fut
            l_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_result((cid, str(ev[2] or ""), bool(ev[3]), bool(ev[4])))
            return

        if kind == "link_frame":
            cid = int(ev[1])
            l_entry = self._links.get(cid)
            if l_entry is not None:
                l_entry.on_frame(int(ev[2]), int(ev[3]), ev[4])
            return

        if kind == "link_ping_rtt":
            cid = int(ev[1])
            l_entry = self._links.get(cid)
            if l_entry is not None and l_entry.on_ping_rtt is not None:
                l_entry.on_ping_rtt(float(ev[2]))
            return

        if kind == "link_closed":
            cid, reason = int(ev[1]), str(ev[2] or "closed")
            l_entry = self._links.pop(cid, None)
            if l_entry is None:
                return
            fut = l_entry.conn_fut
            l_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(_connect_exc(reason))
            else:
                l_entry.on_closed(reason)
            return

        if kind == "miio_hello":
            bid = int(ev[1])
            mb = self._miios.get(bid)
            if mb is not None:
                addr = (str(ev[2][0]), int(ev[2][1]))
                rtt = float(ev[6]) if ev[6] is not None else None
                mb.on_hello(addr, int(ev[3]), int(ev[4]), bool(ev[5]), rtt, ev[7])
            return

        if kind == "miio_msg":
            bid = int(ev[1])
            mb = self._miios.get(bid)
            if mb is not None:
                addr = (str(ev[3][0]), int(ev[3][1]))
                mb.on_msg(str(ev[2]), addr, int(ev[4]), int(ev[5]), bool(ev[6]), ev[7])
            return

        if kind == "miio_raw":
            bid = int(ev[1])
            mb = self._miios.get(bid)
            if mb is not None:
                addr = (str(ev[2][0]), int(ev[2][1]))
                mb.on_raw(addr, ev[3])
            return

        if kind == "miio_closed":
            bid, reason = int(ev[1]), str(ev[2] or "closed")
            mb = self._miios.pop(bid, None)
            if mb is not None:
                mb.on_closed(reason)
    def _on_wakeup(self) -> None:
        if self._closed:
            return
        with contextlib.suppress(Exception):
            self._native.drain_wakeup()
        for batch in range(_MAX_DRAIN_BATCHES):
            events = self._native.drain_events(_DRAIN_BATCH_SIZE)
            if not events:
                break
            for ev in events:
                try:
                    self._dispatch_event(ev)
                except Exception:
                    _LOG.debug("io_hub event dispatch error", exc_info=True)
                if self._closed:
                    return
            if len(events) < _DRAIN_BATCH_SIZE:
                break
            if batch == _MAX_DRAIN_BATCHES - 1 and not self._loop.is_closed():
                self._loop.call_soon(self._on_wakeup)
    async def open_esphome(
        self,
        host: str,
        port: int,
        *,
        noise_psk: str | None = None,
        connect_timeout: float = 10.0,
        on_frame: Callable[[int, bytes], Any],
        on_ble_adv: Callable[[int, int, int, bytes], Any],
        on_disconnected: Callable[[str], Any],
        tracked_provider: TrackedProvider | None = None,
    ) -> int:
        if self._closed:
            raise RuntimeError("io_hub closed")
        cid = self._alloc_id()
        conn_fut: asyncio.Future[int] = self._loop.create_future()
        self._conns[cid] = _ConnEntry(
            conn_fut=conn_fut,
            on_frame=on_frame,
            on_ble_adv=on_ble_adv,
            on_disconnected=on_disconnected,
        )
        if tracked_provider is not None:
            self._tracked_providers[("conn", cid)] = tracked_provider
        self.refresh_tracked_macs()
        timeout_ms = int(max(0.5, float(connect_timeout)) * 1000.0)
        psk = noise_psk.strip() if isinstance(noise_psk, str) and noise_psk.strip() else None
        try:
            self._native.open_esphome(cid, str(host), int(port), psk, timeout_ms)
            return await asyncio.wait_for(conn_fut, timeout=float(connect_timeout) + 1.0)
        except BaseException:
            self.close_esphome(cid)
            raise
    def send_esphome(self, conn_id: int, msg_type: int, payload: bytes) -> None:
        if self._closed:
            raise RuntimeError("io_hub closed")
        self._native.send_esphome(int(conn_id), int(msg_type), payload)
    def close_esphome(self, conn_id: int) -> None:
        cid = int(conn_id)
        entry = self._conns.pop(cid, None)
        had_provider = self._tracked_providers.pop(("conn", cid), None) is not None
        if entry is None and not had_provider:
            return
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        with contextlib.suppress(Exception):
            self._native.close_esphome(cid)
        self.refresh_tracked_macs()
    def attach_hci_tap_fd(
        self,
        raw_fd: int,
        initial_bytes: bytes | None,
        heartbeat_timeout_ms: int,
        *,
        on_adv: Callable[[tuple[Any, ...]], Any],
        on_hb: Callable[[], Any] | None = None,
        on_closed: Callable[[str], Any],
        tracked_provider: TrackedProvider | None = None,
    ) -> int:
        fd_int = int(raw_fd)
        if self._closed:
            if fd_int >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd_int)
            raise RuntimeError("io_hub closed")
        tap_id = self._alloc_id()
        added = False
        try:
            if fd_int < 0:
                raise ValueError(f"invalid raw_fd {fd_int}")
            init = bytes(initial_bytes) if initial_bytes else None
            hb_ms = int(heartbeat_timeout_ms)
            if hb_ms < 0:
                raise ValueError(f"invalid heartbeat_timeout_ms {hb_ms}")
            os.set_blocking(fd_int, False)
            self._taps[tap_id] = _TapEntry(on_adv=on_adv, on_hb=on_hb, on_closed=on_closed)
            if tracked_provider is not None:
                self._tracked_providers[("tap", tap_id)] = tracked_provider
            added = True
            self.refresh_tracked_macs()
            # Rust duplicates the fd via F_DUPFD_CLOEXEC; Python always closes its own fd_int.
            self._native.attach_hci_tap_fd(tap_id, fd_int, init, hb_ms)
        except BaseException:
            if added:
                self._taps.pop(tap_id, None)
                self._tracked_providers.pop(("tap", tap_id), None)
                self.refresh_tracked_macs()
            raise
        finally:
            if fd_int >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd_int)
        return tap_id
    def close_hci_tap(self, tap_id: int) -> None:
        tid = int(tap_id)
        tap = self._taps.pop(tid, None)
        had_provider = self._tracked_providers.pop(("tap", tid), None) is not None
        if tap is None and not had_provider:
            return
        if self._closed:
            return
        with contextlib.suppress(Exception):
            self._native.close_hci_tap(tid)
        self.refresh_tracked_macs()
    def open_hci_tap_tcp(
        self,
        host: str,
        port: int,
        auth_token: str | None = None,
        heartbeat_timeout_ms: int = 90_000,
        *,
        on_adv: Callable[[tuple[Any, ...]], Any],
        on_hb: Callable[[], Any] | None = None,
        on_closed: Callable[[str], Any],
        tracked_provider: TrackedProvider | None = None,
    ) -> int:
        if self._closed:
            raise RuntimeError("io_hub closed")
        native_open = getattr(self._native, "open_hci_tap_tcp", None)
        if not callable(native_open):
            raise NotImplementedError("open_hci_tap_tcp unavailable in native library")
        tap_id = self._alloc_id()
        tok = auth_token.strip() if isinstance(auth_token, str) and auth_token.strip() else None
        hb_ms = int(heartbeat_timeout_ms)
        if hb_ms < 0:
            raise ValueError(f"invalid heartbeat_timeout_ms {hb_ms}")
        self._taps[tap_id] = _TapEntry(on_adv=on_adv, on_hb=on_hb, on_closed=on_closed)
        if tracked_provider is not None:
            self._tracked_providers[("tap", tap_id)] = tracked_provider
        self.refresh_tracked_macs()
        try:
            native_open(tap_id, str(host), int(port), tok, hb_ms)
        except BaseException:
            self._taps.pop(tap_id, None)
            self._tracked_providers.pop(("tap", tap_id), None)
            self.refresh_tracked_macs()
            raise
        return tap_id
    def send_hci_tap(self, tap_id: int, data: bytes) -> None:
        if self._closed:
            raise RuntimeError("io_hub closed")
        send_fn = getattr(self._native, "send_hci_tap", None)
        if callable(send_fn):
            send_fn(int(tap_id), data)
    def esphome_rtt_ms(self, conn_id: int) -> float | None:
        if self._closed:
            return None
        fn: Any = getattr(self._native, "esphome_rtt_ms", None)
        return fn(int(conn_id)) if callable(fn) else None
    def rssi_snapshot(self, max_age_ms: int = 180_000) -> list[tuple[Any, ...]]:
        if self._closed:
            return []
        fn: Any = getattr(self._native, "rssi_snapshot", None)
        return list(fn(int(max_age_ms))) if callable(fn) else []
    def ingest_external_ble(self, source_id: int, mac_u64: int, rssi: int, raw_ad: bytes) -> bool:
        if self._closed:
            return False
        fn = getattr(self._native, "ingest_external_ble", None)
        if not callable(fn):
            return False
        return bool(fn(int(source_id), int(mac_u64), int(rssi), raw_ad))
    def _require_native(self, method: str) -> Any:
        if self._closed:
            raise RuntimeError("io_hub closed")
        if self._wakeup_fd is None or self._wakeup_fd < 0:
            raise NotImplementedError("io_hub wakeup fd unavailable")
        fn = getattr(self._native, method, None)
        if not callable(fn):
            raise NotImplementedError(f"{method} unavailable in native library")
        return fn
    async def open_mqtt(
        self,
        host: str,
        port: int,
        *,
        tls_mode: str = "plain",
        cert_pem: bytes | None = None,
        key_pem: bytes | None = None,
        pins_sha256: Iterable[str | bytes] | None = None,
        sni_host: str | None = None,
        connect_timeout: float = 5.0,
        protocol_version: int = 4,
        max_packet: int = 1_048_576,
        keepalive: float = 60.0,
        ping_tick: float = 30.0,
        ping_idle: float | None = None,
        dead_after: float | None = None,
        ack_timeout: float = 5.0,
        on_frame: Callable[[int, int, str | None, int | None, bytes, bytes], Any],
        on_ping_rtt: Callable[[float], Any] | None = None,
        on_closed: Callable[[str], Any],
    ) -> tuple[int, bytes]:
        native_open = self._require_native("open_mqtt")
        cid = self._alloc_id()
        conn_fut: asyncio.Future[bytes] = self._loop.create_future()
        self._mqtts[cid] = _MqttEntry(
            conn_fut=conn_fut,
            on_frame=on_frame,
            on_ping_rtt=on_ping_rtt,
            on_closed=on_closed,
        )
        timeout_ms = int(max(0.2, float(connect_timeout)) * 1000.0)
        keepalive_ms = int(max(0.0, float(keepalive)) * 1000.0)
        ping_tick_ms = int(max(0.0, float(ping_tick)) * 1000.0)
        ping_idle_ms = int(max(0.0, float(ping_idle)) * 1000.0) if ping_idle is not None else None
        dead_after_ms = int(max(0.0, float(dead_after)) * 1000.0) if dead_after is not None else None
        ack_timeout_ms = int(max(1.0, float(ack_timeout)) * 1000.0)
        pins_list = list(pins_sha256) if pins_sha256 is not None else None
        try:
            native_open(
                cid,
                str(host),
                int(port),
                tls_mode,
                cert_pem,
                key_pem,
                pins_list,
                sni_host,
                timeout_ms,
                int(protocol_version),
                int(max_packet),
                keepalive_ms,
                ping_tick_ms,
                ping_idle_ms,
                dead_after_ms,
                ack_timeout_ms,
            )
            peer_der = await asyncio.wait_for(conn_fut, timeout=float(connect_timeout) + 1.0)
            _LOG.info("SmartCoreIoHub opened native mqtt conn#%d (%s:%d, tls=%s)", cid, host, port, tls_mode)
            return cid, peer_der
        except BaseException:
            self.close_mqtt(cid)
            raise
    def send_mqtt(self, conn_id: int, data: bytes) -> None:
        native_send = self._require_native("send_mqtt")
        native_send(int(conn_id), data)
    def close_mqtt(self, conn_id: int) -> None:
        cid = int(conn_id)
        entry = self._mqtts.pop(cid, None)
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        fn = getattr(self._native, "close_mqtt", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(cid)
    def mqtt_rtt_ms(self, conn_id: int) -> float | None:
        fn = self._require_native("mqtt_rtt_ms")
        return fn(int(conn_id))
    def mqtt_set_prop_diff(
        self,
        conn_id: int,
        mode: str = "off",
        client_id: str = "",
        local_bus: bool = False,
        eligible_dids: Iterable[str] | None = None,
        excluded_dids: Iterable[str] | None = None,
    ) -> None:
        fn = self._require_native("mqtt_set_prop_diff")
        fn(
            int(conn_id),
            str(mode),
            str(client_id),
            bool(local_bus),
            list(eligible_dids) if eligible_dids is not None else None,
            list(excluded_dids) if excluded_dids is not None else None,
        )
    def mqtt_invalidate_prop(self, conn_id: int, did: str, siid: int, piid: int) -> None:
        fn = self._require_native("mqtt_invalidate_prop")
        fn(int(conn_id), str(did), int(siid), int(piid))
    def mqtt_clear_prop_diff(self, conn_id: int) -> None:
        fn = self._require_native("mqtt_clear_prop_diff")
        fn(int(conn_id))
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        connect_timeout: float = 5.0,
        on_data: Callable[[bytes], Any],
        on_closed: Callable[[str], Any],
    ) -> int:
        native_open = self._require_native("open_tcp")
        cid = self._alloc_id()
        conn_fut: asyncio.Future[int] = self._loop.create_future()
        self._tcps[cid] = _TcpEntry(conn_fut=conn_fut, on_data=on_data, on_closed=on_closed)
        timeout_ms = int(max(0.2, float(connect_timeout)) * 1000.0)
        try:
            native_open(cid, str(host), int(port), timeout_ms)
            res_cid = await asyncio.wait_for(conn_fut, timeout=float(connect_timeout) + 1.0)
            _LOG.info("SmartCoreIoHub opened native tcp conn#%d (%s:%d)", cid, host, port)
            return res_cid
        except BaseException:
            self.close_tcp(cid)
            raise
    def send_tcp(self, conn_id: int, data: bytes) -> None:
        fn = self._require_native("send_tcp")
        fn(int(conn_id), data)
    def close_tcp(self, conn_id: int) -> None:
        cid = int(conn_id)
        entry = self._tcps.pop(cid, None)
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        fn = getattr(self._native, "close_tcp", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(cid)
    def open_udp(
        self,
        host: str,
        port: int,
        *,
        on_datagram: Callable[[bytes], Any],
        on_closed: Callable[[str], Any],
    ) -> int:
        native_open = self._require_native("open_udp")
        sid = self._alloc_id()
        self._udps[sid] = _UdpEntry(on_datagram=on_datagram, on_closed=on_closed)
        try:
            native_open(sid, str(host), int(port))
        except BaseException:
            self._udps.pop(sid, None)
            raise
        _LOG.info("SmartCoreIoHub opened native udp sock#%d (%s:%d)", sid, host, port)
        return sid
    def send_udp(self, sock_id: int, data: bytes, *, expect_reply: bool = False) -> None:
        fn = self._require_native("send_udp")
        fn(int(sock_id), data, bool(expect_reply))
    def configure_udp_poll(
        self,
        sock_id: int,
        *,
        dedup_enabled: bool = False,
        interval_ms: int | None = None,
        primary_payload: bytes | None = None,
        secondary_every: int = 0,
        secondary_payload: bytes | None = None,
        probe_timeout_ms: int = 1000,
        max_failures: int = 3,
    ) -> None:
        fn = self._require_native("configure_udp_poll")
        fn(
            int(sock_id),
            bool(dedup_enabled),
            int(interval_ms) if interval_ms is not None else None,
            primary_payload,
            int(secondary_every),
            secondary_payload,
            int(probe_timeout_ms),
            int(max_failures),
        )
    def close_udp(self, sock_id: int) -> None:
        sid = int(sock_id)
        self._udps.pop(sid, None)
        if self._closed:
            return
        fn = getattr(self._native, "close_udp", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(sid)
    def udp_rtt_ms(self, sock_id: int) -> float | None:
        fn = self._require_native("udp_rtt_ms")
        return fn(int(sock_id))
