# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'io_hub' == '__init__' else _il.import_module('.io_hub', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _AsyncIoHubSplitMixin2:
    __slots__ = ()

    async def open_ws(
        self,
        host: str,
        port: int,
        *,
        path: str = "/",
        psk_identity: str | None = None,
        psk_bytes: bytes | None = None,
        sni_host: str | None = None,
        connect_timeout: float = 8.0,
        max_message_bytes: int = 4_194_304,
        on_msg: Callable[[bool, bytes], Any],
        on_pong: Callable[[float], Any] | None = None,
        on_closed: Callable[[str], Any],
    ) -> int:
        native_open = self._require_native("open_ws")
        cid = self._alloc_id()
        conn_fut: asyncio.Future[int] = self._loop.create_future()
        self._wss[cid] = _WsEntry(
            conn_fut=conn_fut,
            on_msg=on_msg,
            on_pong=on_pong,
            on_closed=on_closed,
        )
        timeout_ms = int(max(0.2, float(connect_timeout)) * 1000.0)
        try:
            native_open(
                cid,
                str(host),
                int(port),
                str(path or "/"),
                psk_identity,
                psk_bytes,
                sni_host,
                timeout_ms,
                int(max_message_bytes),
            )
            res_cid = await asyncio.wait_for(conn_fut, timeout=float(connect_timeout) + 1.0)
            _LOG.info(
                "SmartCoreIoHub opened native ws conn#%d (%s:%d, tls_psk=%s)",
                cid,
                host,
                port,
                bool(psk_bytes),
            )
            return res_cid
        except BaseException:
            self.close_ws(cid)
            raise
    def send_ws(self, conn_id: int, kind: str, data: bytes | None = None) -> None:
        fn = self._require_native("send_ws")
        fn(int(conn_id), str(kind), data)
    def close_ws(self, conn_id: int) -> None:
        cid = int(conn_id)
        entry = self._wss.pop(cid, None)
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        fn = getattr(self._native, "close_ws", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(cid)
    def ws_rtt_ms(self, conn_id: int) -> float | None:
        fn = self._require_native("ws_rtt_ms")
        return fn(int(conn_id))
    async def open_link(
        self,
        *,
        is_unix: bool,
        address: str,
        port: int = 0,
        is_local: bool = True,
        key: bytes = b"",
        client_name: str = "unihome",
        connect_timeout: float = 1.0,
        keepalive: float = 15.0,
        write_timeout: float = 5.0,
        on_frame: Callable[[int, int, bytes], Any],
        on_ping_rtt: Callable[[float], Any] | None = None,
        on_closed: Callable[[str], Any],
    ) -> tuple[int, str, bool, bool]:
        native_open = self._require_native("open_link")
        cid = self._alloc_id()
        conn_fut: asyncio.Future[tuple[int, str, bool, bool]] = self._loop.create_future()
        self._links[cid] = _LinkEntry(
            conn_fut=conn_fut,
            on_frame=on_frame,
            on_ping_rtt=on_ping_rtt,
            on_closed=on_closed,
        )
        timeout_ms = int(max(0.05, float(connect_timeout)) * 1000.0)
        keepalive_ms = int(max(0.0, float(keepalive)) * 1000.0)
        write_timeout_ms = int(max(0.1, float(write_timeout)) * 1000.0)
        try:
            native_open(
                cid,
                bool(is_unix),
                str(address),
                int(port),
                bool(is_local),
                bytes(key) if key else None,
                str(client_name or "unihome"),
                timeout_ms,
                keepalive_ms,
                write_timeout_ms,
            )
            res = await asyncio.wait_for(conn_fut, timeout=float(connect_timeout) + 1.0)
            _LOG.info(
                "SmartCoreIoHub opened native LINK-01 conn#%d (%s, auth=%s, frame_auth=%s)",
                cid,
                f"unix:{address}" if is_unix else f"tcp:{address}:{port}",
                res[2],
                res[3],
            )
            return res
        except BaseException:
            self.close_link(cid, graceful_bye=False)
            raise
    def send_link(self, conn_id: int, inner: bytes) -> None:
        fn = self._require_native("send_link")
        fn(int(conn_id), inner)
    def close_link(self, conn_id: int, *, graceful_bye: bool = True) -> None:
        cid = int(conn_id)
        entry = self._links.pop(cid, None)
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        fn = getattr(self._native, "close_link", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(cid, bool(graceful_bye))
    def link_set_prop_diff(self, conn_id: int, enabled: bool = True) -> None:
        fn = self._require_native("link_set_prop_diff")
        fn(int(conn_id), bool(enabled))
    def link_invalidate_prop(
        self,
        conn_id: int,
        siid: int,
        piid: int,
        *,
        dev_ref: int | None = None,
        did: str | None = None,
    ) -> None:
        fn = self._require_native("link_invalidate_prop")
        fn(int(conn_id), int(siid), int(piid), dev_ref, did)
    def link_clear_prop_diff(self, conn_id: int) -> None:
        fn = self._require_native("link_clear_prop_diff")
        fn(int(conn_id))
    def link_rtt_ms(self, conn_id: int) -> float | None:
        fn = self._require_native("link_rtt_ms")
        return fn(int(conn_id))
    def open_miio_bus(
        self,
        bind_host: str = "0.0.0.0",
        port: int = 0,
        *,
        subscriber: int | None = None,
        on_hello: Callable[[tuple[str, int], int, int, bool, float | None, bytes], Any],
        on_msg: Callable[[str, tuple[str, int], int, int, bool, bytes], Any],
        on_raw: Callable[[tuple[str, int], bytes], Any],
        on_closed: Callable[[str], Any],
    ) -> tuple[int, tuple[str, int]]:
        native_open = self._require_native("open_miio_bus")
        bid = self._alloc_id()
        self._miios[bid] = _MiioBusEntry(
            on_hello=on_hello,
            on_msg=on_msg,
            on_raw=on_raw,
            on_closed=on_closed,
        )
        sub_u64 = (int(subscriber) & 0xFFFFFFFFFFFFFFFF) if subscriber is not None else None
        try:
            ip_s, port_n = native_open(bid, str(bind_host or "0.0.0.0"), int(port), sub_u64)
        except BaseException:
            self._miios.pop(bid, None)
            raise
        local_addr = (str(ip_s), int(port_n))
        _LOG.info("SmartCoreIoHub opened native MiIO UDP bus#%d (%s:%d)", bid, local_addr[0], local_addr[1])
        return bid, local_addr
    def close_miio_bus(self, bus_id: int) -> None:
        bid = int(bus_id)
        self._miios.pop(bid, None)
        if self._closed:
            return
        fn = getattr(self._native, "close_miio_bus", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(bid)
    def miio_upsert_peer(
        self,
        bus_id: int,
        did: str,
        did_int: int,
        host: str,
        port: int,
        token: bytes,
        *,
        auto_ack_uplink: bool = True,
        prop_diff_enabled: bool = True,
    ) -> None:
        fn = self._require_native("miio_upsert_peer")
        fn(
            int(bus_id),
            str(did),
            int(did_int) & 0xFFFFFFFFFFFFFFFF,
            str(host),
            int(port),
            token,
            bool(auto_ack_uplink),
            bool(prop_diff_enabled),
        )
    def miio_remove_peer(self, bus_id: int, did: str) -> None:
        if self._closed:
            return
        fn = getattr(self._native, "miio_remove_peer", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(int(bus_id), str(did))
    def miio_send_raw(
        self,
        bus_id: int,
        host: str,
        port: int,
        data: bytes,
        *,
        is_broadcast: bool = False,
        track_probe: bool = False,
    ) -> None:
        fn = self._require_native("miio_send_raw")
        fn(int(bus_id), str(host), int(port), data, bool(is_broadcast), bool(track_probe))
    def miio_invalidate_prop(self, bus_id: int, did: str, siid: int, piid: int) -> None:
        if self._closed:
            return
        fn = getattr(self._native, "miio_invalidate_prop", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(int(bus_id), str(did), int(siid), int(piid))
    def miio_peer_rtt_ms(self, bus_id: int, did: str) -> float | None:
        if self._closed:
            return None
        fn = getattr(self._native, "miio_peer_rtt_ms", None)
        return fn(int(bus_id), str(did)) if callable(fn) else None
    def refresh_tracked_macs(self) -> None:
        if self._closed:
            return
        total_sources = len(self._conns) + len(self._taps)
        has_unfiltered = total_sources > len(self._tracked_providers)
        merged: set[int] = set()
        for provider in tuple(self._tracked_providers.values()):
            try:
                items = provider()
            except Exception:
                continue
            if items is None:
                has_unfiltered = True
                continue
            if not items:
                if isinstance(items, tuple) and _is_unfiltered_empty_provider(provider):
                    has_unfiltered = True
                continue
            for item in items:
                mac_int = _mac_to_int(item)
                if mac_int is not None:
                    merged.add(mac_int)
        if has_unfiltered != self._last_allow_untracked:
            self._last_allow_untracked = has_unfiltered
            with contextlib.suppress(Exception):
                self._native.set_allow_untracked(has_unfiltered)
        frozen = frozenset(merged)
        if frozen == self._last_tracked_macs:
            return
        self._last_tracked_macs = frozen
        with contextlib.suppress(Exception):
            self._native.set_tracked_macs(merged)
    def set_allow_discovery_ads(self, allow: bool) -> None:
        """Allow or drop untracked BLE discovery ads (BTHome, MiBeacon, SwitchBot)."""
        if self._closed:
            return
        flag = bool(allow)
        if flag == getattr(self, "_last_allow_discovery_ads", None):
            return
        self._last_allow_discovery_ads = flag
        with contextlib.suppress(Exception):
            self._native.set_allow_discovery_ads(flag)
    def metrics(self) -> dict[str, int]:
        if self._closed:
            return {}
        return dict(self._native.metrics())
    def close(self, *, shutdown_native: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        if self._wakeup_fd is not None and self._wakeup_fd >= 0 and not self._loop.is_closed():
            with contextlib.suppress(Exception):
                self._loop.remove_reader(self._wakeup_fd)
        self._wakeup_fd = None
        callbacks: list[Callable[[str], Any]] = []
        for entry in list(self._conns.values()):
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("io_hub closed"))
            else:
                callbacks.append(entry.on_disconnected)
        for pending_entry in (
            *self._mqtts.values(),
            *self._tcps.values(),
            *self._wss.values(),
            *self._links.values(),
        ):
            fut = pending_entry.conn_fut
            pending_entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("io_hub closed"))
            else:
                callbacks.append(pending_entry.on_closed)
        for passive_entry in (*self._taps.values(), *self._udps.values(), *self._miios.values()):
            callbacks.append(passive_entry.on_closed)
        self._conns.clear()
        self._taps.clear()
        self._mqtts.clear()
        self._tcps.clear()
        self._udps.clear()
        self._wss.clear()
        self._links.clear()
        self._miios.clear()
        self._tracked_providers.clear()
        self._last_tracked_macs = None
        self._last_allow_untracked = None
        self._last_allow_discovery_ads = None
        for cb in callbacks:
            try:
                cb("io_hub closed")
            except Exception:
                _LOG.debug("io_hub close callback failed", exc_info=True)
        if shutdown_native:
            with contextlib.suppress(Exception):
                self._native.shutdown()
            owned_sb, self._owned_switchboard = self._owned_switchboard, None
            if owned_sb is not None:
                with contextlib.suppress(Exception):
                    owned_sb.shutdown()
