# ruff: noqa: E402, F401, F811, F821, F822
"""SSH-assisted coexisting BLE proxy for rooted Xiaomi routers (RN01 / RP03 / RD08).

Uses a zero-flash, RAM-only Lua + ``posix`` PTY tap in ``/tmp`` on the router so
``/usr/sbin/miio_bt`` continues operating normally as the official Xiaomi sub-Bluetooth
Mesh gateway while UniHome receives a live stream of raw HCI H4 LE Advertising Reports
over SSH.

Lifecycle & safety invariants:
* Zero files written to router flash (everything lives in ``/tmp`` and ``/dev`` tmpfs).
* ``miio_bt`` is never blocked by UniHome: bytes flow UART <-> PTY first; tap frames are
  enqueued non-blockingly and dropped on slow readers.
* On HA restart, the detached router tap keeps running and the new SSH session re-attaches
  to ``/tmp/unihome_bt_tap.sock`` without restarting ``miio_bt``.
* On explicit remove/restore (or unexpected tap exit), a shell ``trap`` restores the real
  UART device symlink back to ``/dev/tty*`` and restarts ``miio_bt``.
* Host/user/port/key_path/known_hosts are strictly validated via ``ssh_bridge`` helpers;
  passwords are delivered only via ephemeral 0600 ``SSH_ASKPASS`` files and never logged.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
import shlex
import socket
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.ble.ad import Advertisement
from unihome.core.native import get_native_core
from unihome.net.engine import finish_cleanup, kill_process, validate_host
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshConfig,
    _base_ssh_argv,
    _prepare_ssh_env,
    _remove_askpass,
    needs_legacy_rsa,
    validate_port,
    validate_user,
)
_load_split_part('_router_ssh_proxy_part_3', globals())
_load_split_part('_router_ssh_proxy_part_4', globals())
_load_split_part('_router_ssh_proxy_part_5', globals())
_load_split_part('_router_ssh_proxy_part_6', globals())


async def restore_router_ble_ssh(
    config: RouterBleProxyConfig | Mapping[str, Any],
    *,
    runner: CmdRunner = _exec_ssh_cmd,
) -> dict[str, Any]:
    """Stop the RAM tap on the router, restore real UART symlink, and restart miio_bt."""
    cfg = config if isinstance(config, RouterBleProxyConfig) else RouterBleProxyConfig.from_dict(config)
    v = cfg.validated()
    try:
        rc, out, err, _ = await _run_ssh_oneshot(
            v, _ROUTER_RESTORE_SH, runner=runner, timeout=max(12.0, v.connect_timeout + 8.0)
        )
    except (TimeoutError, OSError) as err:
        return {"ok": False, "host": v.host, "error": str(err)}
    pid = 0
    for line in out.splitlines():
        if line.startswith("RESTORED"):
            for tok in line.split():
                if tok.startswith("miio_bt="):
                    with contextlib.suppress(ValueError):
                        pid = int(tok.split("=", 1)[1])
    if rc != 0:
        return {"ok": False, "host": v.host, "error": (err or out).strip()[:200], "miio_bt_pid": pid}
    return {"ok": True, "host": v.host, "miio_bt_pid": pid}


_load_split_part('_router_ssh_proxy_routerbleproxyclient_1_1', globals())
_load_split_part('_router_ssh_proxy_routerbleproxyclient_2_2', globals())
class RouterBleProxyClient(_RouterBleProxyClientSplitMixin1, _RouterBleProxyClientSplitMixin2):
    """Persistent coexisting BLE advertisement stream from one SSH router."""
    def __init__(
        self,
        config: RouterBleProxyConfig,
        on_adv: Callable[[Advertisement, str], Any],
        *,
        spawn_fn: Callable[..., Awaitable[Any]] | None = None,
        restore_fn: Callable[[RouterBleProxyConfig], Awaitable[dict[str, Any]]] | None = None,
        tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None = None,
    ) -> None:
        self.config = config.validated()
        self._on_adv = on_adv
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn or restore_router_ble_ssh
        self._tracked_macs = tracked_macs
        self._last_pushed_macs: tuple[str, ...] = ()
        self._task: asyncio.Task[None] | None = None
        self._proc: Any = None
        self._direct_writer: Any = None
        self._direct_token: str = ""
        self._io_hub: Any = None
        self._native_tap_id: int = 0
        self._askpass: str | None = None
        self._stop_ev = asyncio.Event()
        self._legacy_rsa = False
        self._err_tail = ""
        self.connected = False
        self.active_mode = ""
        self.adv_count = 0
        self.last_adv_ts = 0.0
        self.last_heartbeat_ts = 0.0
        self.last_rssi: int | None = None
        self.miio_bt_pid = 0
        self.reused_tap = False
        self.last_error = ""


class RouterBleProxyManager:
    """Manages a dynamic set of coexisting SSH router BLE proxies."""

    def __init__(
        self,
        on_adv: Callable[[Advertisement, str], Any],
        *,
        known_hosts: str = "",
        spawn_fn: Callable[..., Awaitable[Any]] | None = None,
        restore_fn: Callable[[RouterBleProxyConfig], Awaitable[dict[str, Any]]] | None = None,
        tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None = None,
    ) -> None:
        self._on_adv = on_adv
        self._known_hosts = known_hosts
        self._spawn_fn = spawn_fn
        self._restore_fn = restore_fn
        self._tracked_macs = tracked_macs
        self._configs: dict[str, RouterBleProxyConfig] = {}
        self._clients: dict[str, RouterBleProxyClient] = {}
        self._stop_tasks: set[asyncio.Task[Any]] = set()
        self._pending_stop_by_pid: dict[str, asyncio.Task[Any]] = {}
        self._running = False

    def set_tracked_macs(self, tracked_macs: Callable[[], Iterable[str]] | Iterable[str] | None) -> None:
        self._tracked_macs = tracked_macs
        for cli in self._clients.values():
            cli.set_tracked_macs(tracked_macs)

    def push_tracked_macs(self, *, force: bool = False) -> int:
        pushed = 0
        for cli in tuple(self._clients.values()):
            if cli.push_tracked_macs(force=force):
                pushed += 1
        return pushed

    def set_proxies(self, rows: Sequence[RouterBleProxyConfig | Mapping[str, Any]]) -> None:
        parsed: dict[str, RouterBleProxyConfig] = {}
        for item in rows or ():
            cfg = (
                item
                if isinstance(item, RouterBleProxyConfig)
                else RouterBleProxyConfig.from_dict(item, known_hosts=self._known_hosts)
            )
            if not cfg.host:
                continue
            if not cfg.known_hosts and self._known_hosts:
                cfg.known_hosts = self._known_hosts
            try:
                v = cfg.validated()
            except ValueError as err:
                _LOG.warning("Ignoring invalid router BLE proxy config (%s): %s", cfg.host, err)
                continue
            parsed[v.effective_id] = v
        self._configs = parsed
        if self._running:
            self._reconcile_sync_hint()

    def _track_pid_task(self, pid: str, task: asyncio.Task[Any]) -> None:
        self._stop_tasks.add(task)
        self._pending_stop_by_pid[pid] = task

        def _done(done_task: asyncio.Task[Any]) -> None:
            self._stop_tasks.discard(done_task)
            if self._pending_stop_by_pid.get(pid) is done_task:
                self._pending_stop_by_pid.pop(pid, None)

        task.add_done_callback(_done)

    def _reconcile_sync_hint(self) -> None:
        # Remove/stop any proxy removed or disabled while running, then start newly enabled ones.
        to_stop: list[tuple[str, RouterBleProxyClient, bool]] = []
        to_restart: list[tuple[str, RouterBleProxyConfig, RouterBleProxyClient, bool]] = []
        for pid in list(self._clients):
            cfg = self._configs.get(pid)
            if cfg is None or not cfg.enabled or self._clients[pid].config.listen_key() != cfg.listen_key():
                old = self._clients.pop(pid)
                do_restore = cfg is None or not cfg.enabled
                if cfg is not None and cfg.enabled:
                    to_restart.append((pid, cfg, old, do_restore))
                else:
                    to_stop.append((pid, old, do_restore))
            else:
                self._clients[pid].config = cfg

        async def _stop_after_prev(
            prev: asyncio.Task[Any] | None,
            old: RouterBleProxyClient,
            do_restore: bool,
        ) -> None:
            if prev is not None and not prev.done():
                with contextlib.suppress(Exception):
                    await prev
            await old.stop(restore_router=do_restore)

        async def _swap_and_start(
            pid: str,
            cfg: RouterBleProxyConfig,
            prev: asyncio.Task[Any] | None,
            old: RouterBleProxyClient | None,
            do_restore: bool,
        ) -> None:
            if prev is not None and not prev.done():
                with contextlib.suppress(Exception):
                    await prev
            if old is not None:
                await old.stop(restore_router=do_restore)
            if self._running and pid not in self._clients and self._configs.get(pid) == cfg:
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
                    tracked_macs=self._tracked_macs,
                )
                self._clients[pid] = cli
                cli.start()

        for pid, old, do_restore in to_stop:
            prev = self._pending_stop_by_pid.get(pid)
            t = asyncio.create_task(_stop_after_prev(prev, old, do_restore))
            self._track_pid_task(pid, t)

        for pid, cfg, old, do_restore in to_restart:
            prev = self._pending_stop_by_pid.get(pid)
            t = asyncio.create_task(_swap_and_start(pid, cfg, prev, old, do_restore))
            self._track_pid_task(pid, t)

        for pid, cfg in self._configs.items():
            if cfg.enabled and pid not in self._clients and not any(p == pid for p, *_ in to_restart):
                prev = self._pending_stop_by_pid.get(pid)
                if prev is not None and not prev.done():
                    t = asyncio.create_task(_swap_and_start(pid, cfg, prev, None, False))
                    self._track_pid_task(pid, t)
                else:
                    cli = RouterBleProxyClient(
                        cfg,
                        self._on_adv,
                        spawn_fn=self._spawn_fn,
                        restore_fn=self._restore_fn,
                        tracked_macs=self._tracked_macs,
                    )
                    self._clients[pid] = cli
                    cli.start()

    async def async_apply(
        self,
        rows: Sequence[RouterBleProxyConfig | Mapping[str, Any]],
        *,
        restore_removed: bool = True,
    ) -> None:
        parsed: dict[str, RouterBleProxyConfig] = {}
        for item in rows or ():
            cfg = (
                item
                if isinstance(item, RouterBleProxyConfig)
                else RouterBleProxyConfig.from_dict(item, known_hosts=self._known_hosts)
            )
            if not cfg.host:
                continue
            if not cfg.known_hosts and self._known_hosts:
                cfg.known_hosts = self._known_hosts
            v = cfg.validated()
            parsed[v.effective_id] = v
        self._configs = parsed

        to_stop: list[tuple[RouterBleProxyClient, bool]] = []
        for pid in list(self._clients):
            cfg = self._configs.get(pid)
            if cfg is None or not cfg.enabled or self._clients[pid].config.listen_key() != cfg.listen_key():
                old = self._clients.pop(pid)
                do_restore = restore_removed and (cfg is None or not cfg.enabled)
                to_stop.append((old, do_restore))
            else:
                self._clients[pid].config = cfg
        pending = [t for t in tuple(self._stop_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for old, do_restore in to_stop:
            await old.stop(restore_router=do_restore)

        if self._running:
            for pid, cfg in self._configs.items():
                if cfg.enabled and pid not in self._clients:
                    cli = RouterBleProxyClient(
                        cfg,
                        self._on_adv,
                        spawn_fn=self._spawn_fn,
                        restore_fn=self._restore_fn,
                        tracked_macs=self._tracked_macs,
                    )
                    self._clients[pid] = cli
                    cli.start()

    async def start(self) -> None:
        self._running = True
        for pid, cfg in self._configs.items():
            if cfg.enabled and pid not in self._clients:
                cli = RouterBleProxyClient(
                    cfg,
                    self._on_adv,
                    spawn_fn=self._spawn_fn,
                    restore_fn=self._restore_fn,
                    tracked_macs=self._tracked_macs,
                )
                self._clients[pid] = cli
                cli.start()

    async def stop(self, *, restore_router: bool = False) -> None:
        self._running = False
        pending = [t for t in tuple(self._stop_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._stop_tasks.clear()
        clients = list(self._clients.values())
        self._clients.clear()
        if clients:
            await asyncio.gather(*(c.stop(restore_router=restore_router) for c in clients), return_exceptions=True)

    def proxy_ids(self) -> set[str]:
        """Return configured and active router BLE proxy identifiers."""
        return set(self._configs) | set(self._clients)

    def label_for(self, proxy_id: str) -> str:
        """Return human-readable label for a configured router BLE proxy."""
        cfg = self._configs.get(proxy_id)
        return (cfg.name or proxy_id) if cfg is not None else ""

    def room_for(self, proxy_id: str) -> str:
        cfg = self._configs.get(proxy_id)
        return cfg.room if cfg is not None else ""

    def host_for(self, proxy_id: str) -> str:
        cfg = self._configs.get(proxy_id)
        return cfg.host if cfg is not None else ""

    def snapshot(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for pid, cfg in self._configs.items():
            cli = self._clients.get(pid)
            if cli is not None:
                rows.append(cli.snapshot())
            else:
                rows.append({
                    **cfg.redacted_dict(),
                    "connected": False,
                    "adv_count": 0,
                    "last_adv_ts": 0.0,
                    "last_heartbeat_ts": 0.0,
                    "last_rssi": None,
                    "miio_bt_pid": 0,
                    "reused_tap": False,
                    "last_error": "",
                })
        return rows
