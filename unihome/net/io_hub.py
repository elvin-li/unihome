"""Shared asyncio wrapper around ``unihome_core.SmartCoreIoHub``."""
from __future__ import annotations


import asyncio
import contextlib
import logging
import math
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from unihome.core.native import get_native_core

_LOG = logging.getLogger(__name__)

_DRAIN_BATCH_SIZE = 256
_MAX_DRAIN_BATCHES = 4
_TRUTHY = ("1", "true", "yes", "on")

TrackedProvider = Callable[[], Iterable[str | int] | None]


def _timeout_s_and_ms(val: float, floor_s: float) -> tuple[float, int]:
    if isinstance(val, bool):
        raise ValueError(f"invalid timeout: {val!r}")
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"non-finite timeout: {val!r}")
    return f, int(max(floor_s, f) * 1000.0)


def _port_int(port: int) -> int:
    if isinstance(port, bool):
        raise ValueError(f"invalid port: {port!r}")
    return int(port)


def io_hub_enabled(kind: str | None = None) -> bool:
    """Return True if SmartCoreIoHub (and optional transport *kind*) is enabled."""
    flag = str(os.environ.get("UNIHOME_DISABLE_IO_HUB", "") or "").strip().lower()
    if flag in _TRUTHY:
        return False
    if kind:
        raw_disabled = str(os.environ.get("UNIHOME_DISABLE_IO_HUB_TRANSPORTS", "") or "").strip()
        if raw_disabled:
            disabled = {tok.strip().lower() for tok in raw_disabled.split(",") if tok.strip()}
            if kind.strip().lower() in disabled:
                return False
    return True


def _is_unfiltered_empty_provider(provider: TrackedProvider) -> bool:
    """Detect ``RouterBleProxyClient._resolve_tracked_macs()`` empty-tuple return when unfiltered."""
    owner = getattr(provider, "__self__", None)
    if owner is None or not hasattr(owner, "_tracked_macs"):
        return False
    if getattr(provider, "__name__", "") != "_resolve_tracked_macs":
        return False
    src = getattr(owner, "_tracked_macs", None)
    if src is None:
        return True
    if callable(src):
        try:
            return src() is None
        except Exception:
            return True
    return False


def _connect_exc(reason: str) -> OSError:
    if "connection refused" in reason.lower():
        return ConnectionRefusedError(reason)
    return OSError(reason)


def _discard_conn_fut(fut: asyncio.Future[Any]) -> None:
    if not fut.done():
        fut.cancel()
    elif not fut.cancelled():
        fut.exception()


def _mac_to_int(val: str | int) -> int | None:
    """Convert an integer or colon/dash-separated 48-bit MAC string into a positive int."""
    if isinstance(val, int) and not isinstance(val, bool):
        return val if 0 < val <= 0xFFFFFFFFFFFF else None
    if not isinstance(val, str):
        return None
    cleaned = val.strip().replace(":", "").replace("-", "").replace(" ", "")
    if len(cleaned) != 12:
        return None
    try:
        parsed = int(cleaned, 16)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


@dataclass(slots=True)
class _ConnEntry:
    conn_fut: asyncio.Future[int] | None
    on_frame: Callable[[int, bytes], Any]
    on_ble_adv: Callable[[int, int, int, bytes], Any]
    on_disconnected: Callable[[str], Any]
    connected: bool = False


@dataclass(slots=True)
class _TapEntry:
    on_adv: Callable[[tuple[Any, ...]], Any]
    on_hb: Callable[[], Any] | None
    on_closed: Callable[[str], Any]


@dataclass(slots=True)
class _MqttEntry:
    conn_fut: asyncio.Future[bytes] | None
    on_frame: Callable[[int, int, str | None, int | None, bytes, bytes], Any]
    on_ping_rtt: Callable[[float], Any] | None
    on_closed: Callable[[str], Any]
    connected: bool = False


@dataclass(slots=True)
class _TcpEntry:
    conn_fut: asyncio.Future[int] | None
    on_data: Callable[[bytes], Any]
    on_closed: Callable[[str], Any]
    connected: bool = False


@dataclass(slots=True)
class _UdpEntry:
    on_datagram: Callable[[bytes], Any]
    on_closed: Callable[[str], Any]


@dataclass(slots=True)
class _WsEntry:
    conn_fut: asyncio.Future[int] | None
    on_msg: Callable[[bool, bytes], Any]
    on_pong: Callable[[float], Any] | None
    on_closed: Callable[[str], Any]
    connected: bool = False


@dataclass(slots=True)
class _LinkEntry:
    conn_fut: asyncio.Future[tuple[int, str, bool, bool]] | None
    on_frame: Callable[[int, int, bytes], Any]
    on_ping_rtt: Callable[[float], Any] | None
    on_closed: Callable[[str], Any]
    connected: bool = False


@dataclass(slots=True)
class _MiioBusEntry:
    on_hello: Callable[[tuple[str, int], int, int, bool, float | None, bytes], Any]
    on_msg: Callable[[str, tuple[str, int], int, int, bool, bytes], Any]
    on_raw: Callable[[tuple[str, int], bytes], Any]
    on_closed: Callable[[str], Any]


class AsyncIoHub:
    """Per-event-loop coordinator for Tokio-hosted transports and BLE taps."""
    def __init__(self, loop: asyncio.AbstractEventLoop, switchboard: Any = None) -> None:
        core = get_native_core()
        hub_cls = getattr(core, "SmartCoreIoHub", None)
        if hub_cls is None:
            raise RuntimeError("unihome_core.SmartCoreIoHub is unavailable")
        self._loop = loop
        self._switchboard: Any = switchboard
        self._owned_switchboard: Any = None
        self._native = hub_cls(switchboard, 1500, 15)
        self._wakeup_fd: int | None = self._native.wakeup_fd()
        self._closed = False
        self._next_id = 1
        self._conns: dict[int, _ConnEntry] = {}
        self._taps: dict[int, _TapEntry] = {}
        self._mqtts: dict[int, _MqttEntry] = {}
        self._tcps: dict[int, _TcpEntry] = {}
        self._udps: dict[int, _UdpEntry] = {}
        self._wss: dict[int, _WsEntry] = {}
        self._links: dict[int, _LinkEntry] = {}
        self._miios: dict[int, _MiioBusEntry] = {}
        self._tracked_providers: dict[tuple[str, int], TrackedProvider] = {}
        self._last_tracked_macs: frozenset[int] | None = None
        self._last_allow_untracked: bool | None = None
        self._last_allow_discovery_ads: bool | None = False
        if _allow_discovery_ads:
            self.set_allow_discovery_ads(True)
        if self._wakeup_fd is not None and self._wakeup_fd >= 0:
            loop.add_reader(self._wakeup_fd, self._on_wakeup)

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
                except Exception as exc:
                    now_m = time.monotonic()
                    if now_m - getattr(self, "_last_cb_warn_ts", 0.0) >= 60.0:
                        self._last_cb_warn_ts = now_m
                        _LOG.warning("io_hub event dispatch error (%s): %s", type(exc).__name__, exc)
                    _LOG.debug("io_hub event dispatch traceback", exc_info=True)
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
        native_open = self._require_native("open_esphome")
        port_i = _port_int(port)
        ct_s, timeout_ms = _timeout_s_and_ms(connect_timeout, 0.5)
        psk = noise_psk.strip() if isinstance(noise_psk, str) and noise_psk.strip() else None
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
        try:
            native_open(cid, str(host), port_i, psk, timeout_ms)
            return await asyncio.wait_for(conn_fut, timeout=ct_s + 1.0)
        except BaseException:
            _discard_conn_fut(conn_fut)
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
        port_i = _port_int(port)
        ct_s, timeout_ms = _timeout_s_and_ms(connect_timeout, 0.2)
        _, keepalive_ms = _timeout_s_and_ms(keepalive, 0.0)
        _, ping_tick_ms = _timeout_s_and_ms(ping_tick, 0.0)
        ping_idle_ms = _timeout_s_and_ms(ping_idle, 0.0)[1] if ping_idle is not None else None
        dead_after_ms = _timeout_s_and_ms(dead_after, 0.0)[1] if dead_after is not None else None
        _, ack_timeout_ms = _timeout_s_and_ms(ack_timeout, 1.0)
        pins_list = list(pins_sha256) if pins_sha256 is not None else None
        proto_i = int(protocol_version)
        max_pkt_i = int(max_packet)
        cid = self._alloc_id()
        conn_fut: asyncio.Future[bytes] = self._loop.create_future()
        self._mqtts[cid] = _MqttEntry(
            conn_fut=conn_fut,
            on_frame=on_frame,
            on_ping_rtt=on_ping_rtt,
            on_closed=on_closed,
        )
        try:
            native_open(
                cid,
                str(host),
                port_i,
                tls_mode,
                cert_pem,
                key_pem,
                pins_list,
                sni_host,
                timeout_ms,
                proto_i,
                max_pkt_i,
                keepalive_ms,
                ping_tick_ms,
                ping_idle_ms,
                dead_after_ms,
                ack_timeout_ms,
            )
            peer_der = await asyncio.wait_for(conn_fut, timeout=ct_s + 1.0)
            _LOG.info("SmartCoreIoHub opened native mqtt conn#%d (%s:%d, tls=%s)", cid, host, port_i, tls_mode)
            return cid, peer_der
        except BaseException:
            _discard_conn_fut(conn_fut)
            self.close_mqtt(cid)
            raise
    def send_mqtt(self, conn_id: int, data: bytes) -> None:
        native_send = self._require_native("send_mqtt")
        native_send(int(conn_id), data)
    def _close_entry(self, table: dict[int, Any], conn_id: int, native_method: str, *extra: Any) -> None:
        cid = int(conn_id)
        entry = table.pop(cid, None)
        if entry is not None:
            fut = entry.conn_fut
            entry.conn_fut = None
            if fut is not None and not fut.done():
                fut.set_exception(OSError("connection closed"))
        if self._closed:
            return
        fn = getattr(self._native, native_method, None)
        if callable(fn):
            with contextlib.suppress(Exception):
                fn(cid, *extra)

    def close_mqtt(self, conn_id: int) -> None:
        self._close_entry(self._mqtts, conn_id, "close_mqtt")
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
        port_i = _port_int(port)
        ct_s, timeout_ms = _timeout_s_and_ms(connect_timeout, 0.2)
        cid = self._alloc_id()
        conn_fut: asyncio.Future[int] = self._loop.create_future()
        self._tcps[cid] = _TcpEntry(conn_fut=conn_fut, on_data=on_data, on_closed=on_closed)
        try:
            native_open(cid, str(host), port_i, timeout_ms)
            res_cid = await asyncio.wait_for(conn_fut, timeout=ct_s + 1.0)
            _LOG.info("SmartCoreIoHub opened native tcp conn#%d (%s:%d)", cid, host, port_i)
            return res_cid
        except BaseException:
            _discard_conn_fut(conn_fut)
            self.close_tcp(cid)
            raise
    def send_tcp(self, conn_id: int, data: bytes) -> None:
        fn = self._require_native("send_tcp")
        fn(int(conn_id), data)
    def close_tcp(self, conn_id: int) -> None:
        self._close_entry(self._tcps, conn_id, "close_tcp")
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
        port_i = _port_int(port)
        ct_s, timeout_ms = _timeout_s_and_ms(connect_timeout, 0.2)
        max_msg_i = int(max_message_bytes)
        cid = self._alloc_id()
        conn_fut: asyncio.Future[int] = self._loop.create_future()
        self._wss[cid] = _WsEntry(
            conn_fut=conn_fut,
            on_msg=on_msg,
            on_pong=on_pong,
            on_closed=on_closed,
        )
        try:
            native_open(
                cid,
                str(host),
                port_i,
                str(path or "/"),
                psk_identity,
                psk_bytes,
                sni_host,
                timeout_ms,
                max_msg_i,
            )
            res_cid = await asyncio.wait_for(conn_fut, timeout=ct_s + 1.0)
            _LOG.info(
                "SmartCoreIoHub opened native ws conn#%d (%s:%d, tls_psk=%s)",
                cid,
                host,
                port,
                bool(psk_bytes),
            )
            return res_cid
        except BaseException:
            _discard_conn_fut(conn_fut)
            self.close_ws(cid)
            raise
    def send_ws(self, conn_id: int, kind: str, data: bytes | None = None) -> None:
        fn = self._require_native("send_ws")
        fn(int(conn_id), str(kind), data)
    def close_ws(self, conn_id: int) -> None:
        self._close_entry(self._wss, conn_id, "close_ws")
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
        port_i = _port_int(port)
        ct_s, timeout_ms = _timeout_s_and_ms(connect_timeout, 0.05)
        _, keepalive_ms = _timeout_s_and_ms(keepalive, 0.0)
        _, write_timeout_ms = _timeout_s_and_ms(write_timeout, 0.1)
        key_b = bytes(key) if key else None
        cid = self._alloc_id()
        conn_fut: asyncio.Future[tuple[int, str, bool, bool]] = self._loop.create_future()
        self._links[cid] = _LinkEntry(
            conn_fut=conn_fut,
            on_frame=on_frame,
            on_ping_rtt=on_ping_rtt,
            on_closed=on_closed,
        )
        try:
            native_open(
                cid,
                bool(is_unix),
                str(address),
                port_i,
                bool(is_local),
                key_b,
                str(client_name or "unihome"),
                timeout_ms,
                keepalive_ms,
                write_timeout_ms,
            )
            res = await asyncio.wait_for(conn_fut, timeout=ct_s + 1.0)
            _LOG.info(
                "SmartCoreIoHub opened native LINK-01 conn#%d (%s, auth=%s, frame_auth=%s)",
                cid,
                f"unix:{address}" if is_unix else f"tcp:{address}:{port}",
                res[2],
                res[3],
            )
            return res
        except BaseException:
            _discard_conn_fut(conn_fut)
            self.close_link(cid, graceful_bye=False)
            raise
    def send_link(self, conn_id: int, inner: bytes) -> None:
        fn = self._require_native("send_link")
        fn(int(conn_id), inner)
    def close_link(self, conn_id: int, *, graceful_bye: bool = True) -> None:
        self._close_entry(self._links, conn_id, "close_link", bool(graceful_bye))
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
        port_i = _port_int(port)
        if isinstance(subscriber, bool):
            raise ValueError(f"invalid subscriber: {subscriber!r}")
        sub_u64 = (int(subscriber) & 0xFFFFFFFFFFFFFFFF) if subscriber is not None else None
        bid = self._alloc_id()
        self._miios[bid] = _MiioBusEntry(
            on_hello=on_hello,
            on_msg=on_msg,
            on_raw=on_raw,
            on_closed=on_closed,
        )
        try:
            ip_s, port_n = native_open(bid, str(bind_host or "0.0.0.0"), port_i, sub_u64)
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


_bound_switchboard: Any = None
_singleton: AsyncIoHub | None = None
_allow_discovery_ads: bool = False


def set_allow_discovery_ads(allow: bool) -> None:
    """Configure whether untracked BLE discovery ads pass ``SmartCoreIoHub`` filtering."""
    global _allow_discovery_ads
    _allow_discovery_ads = bool(allow)
    cur = _singleton
    if cur is not None and not cur._closed:
        cur.set_allow_discovery_ads(_allow_discovery_ads)


def bind_switchboard(switchboard: Any | None) -> None:
    """Bind a shared ``OmniSwitchboard`` so new ``AsyncIoHub`` instances share its Tokio runtime."""
    global _bound_switchboard
    _bound_switchboard = switchboard


def unbind_switchboard(switchboard: Any) -> None:
    """Clear the bound switchboard reference if it still points to ``switchboard``."""
    global _bound_switchboard
    if _bound_switchboard is switchboard:
        _bound_switchboard = None


def get_io_hub() -> AsyncIoHub | None:
    """Return the active per-loop ``AsyncIoHub`` singleton, or ``None`` if unavailable/disabled."""
    global _singleton
    if not io_hub_enabled():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    if loop.is_closed():
        return None
    cur = _singleton
    if cur is not None:
        if not cur._closed and cur._loop is loop and not cur._loop.is_closed():
            return cur
        cur.close()
        _singleton = None
    try:
        _singleton = AsyncIoHub(loop, _bound_switchboard)
    except Exception:
        _LOG.debug("SmartCoreIoHub initialization failed; falling back to Python asyncio", exc_info=True)
        return None
    return _singleton


async def async_close_io_hub(*, switchboard: Any = None, reset_discovery_ads: bool = True) -> None:
    """Shut down and discard the singleton ``AsyncIoHub`` cleanly."""
    global _singleton, _allow_discovery_ads
    if reset_discovery_ads:
        _allow_discovery_ads = False
    if switchboard is not None:
        unbind_switchboard(switchboard)
    hub, _singleton = _singleton, None
    if hub is None or hub._closed:
        return
    # Remove wakeup reader on the event loop thread before shutting down Rust threads.
    hub.close(shutdown_native=False)
    try:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(hub._native.shutdown)
    finally:
        owned_sb, hub._owned_switchboard = hub._owned_switchboard, None
        if owned_sb is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(owned_sb.shutdown)


async def async_release_switchboard(switchboard: Any) -> bool:
    """Release *switchboard* from the singleton ``AsyncIoHub``.

    If active native transport sessions still share the switchboard's Tokio runtime,
    ownership transfers to the hub so transports keep running until ``async_close_io_hub()``.
    Returns True if the caller may shut down *switchboard* immediately.
    """
    unbind_switchboard(switchboard)
    hub = _singleton
    if hub is not None and not hub._closed and hub._switchboard is switchboard:
        if hub.has_active_sessions():
            hub._owned_switchboard = switchboard
            return False
        await async_close_io_hub(switchboard=switchboard, reset_discovery_ads=False)
        return True
    return True
