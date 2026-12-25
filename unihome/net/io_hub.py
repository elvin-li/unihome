# ruff: noqa: E402, F401, F811, F821, F822
"""Shared asyncio wrapper around ``unihome_core.SmartCoreIoHub``."""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part

import asyncio
import contextlib
import logging
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from unihome.core.native import get_native_core

_LOG = logging.getLogger(__name__)

_DRAIN_BATCH_SIZE = 256
_MAX_DRAIN_BATCHES = 4
_TRUTHY = ("1", "true", "yes", "on")

TrackedProvider = Callable[[], Iterable[str | int] | None]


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


_load_split_part('_io_hub_asynciohub_1_1', globals())
_load_split_part('_io_hub_asynciohub_2_2', globals())
class AsyncIoHub(_AsyncIoHubSplitMixin1, _AsyncIoHubSplitMixin2):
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
    await asyncio.to_thread(hub._native.shutdown)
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
