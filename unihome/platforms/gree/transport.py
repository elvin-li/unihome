"""UniHome local LAN transport for Gree Wi-Fi air conditioners and commercial panels."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.net.engine import finish_cleanup
from unihome.platforms._lan_common import (
    BaseLanPlatformTransport,
    ManagedLanDevice,
    norm_mac_compact,
)
from unihome.transports.base import TransportError

from . import converter as C
from .client import GreeConfig, GreeLanClient
from .protocol import SUB_GATEWAY_MIDS


class GreeTransport(BaseLanPlatformTransport):
    """Polling + fast post-write readback transport for Gree LAN devices."""

    kind = TransportKind.MIIO_LAN
    platform_name = "gree"
    read_batch = 32

    def __init__(
        self,
        bus: EventBus,
        configs: Iterable[GreeConfig] | GreeConfig = (),
        *,
        spec_loader: Any = None,
        confirm_window: float = 6.0,
        poll_interval: float = 4.0,
        confirm_delay: float = 0.4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = self._init_configs(
            bus,
            configs,
            GreeConfig,
            spec_loader=spec_loader,
            confirm_window=confirm_window,
            poll_interval=poll_interval,
            readback_delay=confirm_delay,
            clock=clock,
            multi_suffix="",
        )
        self._clients: list[GreeLanClient] = [GreeLanClient(cfg) for cfg in cfg_list]
        self._placeholder_dids: dict[int, str] = {}
        self._register_spec(C.URN, C._build_spec_doc, C.MODEL)

        for client in self._clients:
            target = client.mac or norm_mac_compact(client.cfg.host).lower()
            info = C.make_device_info(
                target,
                host=client.cfg.host,
                name=client.name,
                model_name=client.model,
                mid=client.mid,
                ver=client.ver,
            )
            self._register_device(
                info,
                meta={"client": client, "target_mac": target, "is_sub": False},
            )
            if not client.mac or client.mid in SUB_GATEWAY_MIDS:
                self._placeholder_dids[id(client)] = info.did

    def _pop_device(self, did: str | None) -> None:
        if not did:
            return
        popped = self._devices.pop(did, None)
        if popped is not None:
            if popped.timer is not None:
                popped.timer.cancel()
                popped.timer = None
            if popped.readback_timer is not None:
                popped.readback_timer.cancel()
                popped.readback_timer = None

    def _register_client_devices(self, client: GreeLanClient) -> list[ManagedLanDevice]:
        registered: list[ManagedLanDevice] = []
        placeholder_did = self._placeholder_dids.pop(id(client), None)
        if client.sub_devices:
            mac_did = C.make_did(client.mac) if client.mac else None
            sub_dids = {C.make_did(sub.mac) for sub in client.sub_devices}
            if placeholder_did and placeholder_did not in sub_dids:
                self._pop_device(placeholder_did)
            if mac_did and mac_did != placeholder_did and mac_did not in sub_dids:
                self._pop_device(mac_did)
            for sub in client.sub_devices:
                info = C.make_device_info(
                    sub.mac,
                    host=client.cfg.host,
                    name=sub.name or client.name,
                    model_name=sub.model or client.model,
                    mid=sub.mid or client.mid,
                    ver=sub.ver or client.ver,
                    parent_mac=client.mac,
                )
                cols = list(client.active_cols.get(sub.mac, ()))
                if cols:
                    info.extra["active_cols"] = cols
                dev = self._register_device(
                    info,
                    meta={"client": client, "target_mac": sub.mac, "is_sub": True},
                )
                registered.append(dev)
        else:
            target = client.mac or norm_mac_compact(client.cfg.host).lower()
            info = C.make_device_info(
                target,
                host=client.cfg.host,
                name=client.name,
                model_name=client.model,
                mid=client.mid,
                ver=client.ver,
            )
            if placeholder_did and placeholder_did != info.did:
                self._pop_device(placeholder_did)
            cols = list(client.active_cols.get(target, ()))
            if cols:
                info.extra["active_cols"] = cols
            dev = self._register_device(
                info,
                meta={"client": client, "target_mac": target, "is_sub": False},
            )
            registered.append(dev)
        return registered

    def _apply_raw_status(
        self,
        client: GreeLanClient,
        dev: ManagedLanDevice,
        target_mac: str,
        raw: Mapping[str, Any],
        *,
        always_apply: bool = False,
    ) -> None:
        props, next_off, next_un = C.decode_status_with_state(
            raw,
            tem_offset=client.tem_offsets.get(target_mac),
            tem_un=client.tem_units.get(target_mac),
        )
        if next_off is not None:
            client.tem_offsets[target_mac] = next_off
        if next_un is not None:
            client.tem_units[target_mac] = next_un
            dev.info.extra["tem_un"] = next_un
        if props or always_apply:
            self._apply_reported(dev, props)

    def _apply_initial_statuses(self, client: GreeLanClient, devs: list[ManagedLanDevice]) -> None:
        for dev in devs:
            target_mac = str(dev.meta.get("target_mac") or "")
            raw = client.initial_statuses.pop(target_mac, None)
            if raw:
                self._apply_raw_status(client, dev, target_mac, raw)
        client.initial_statuses.clear()

    async def _connect_client(self, client: GreeLanClient) -> list[ManagedLanDevice]:
        async with client._connect_lock:
            if not client.bound:
                await client.connect()
            return self._register_client_devices(client)

    async def _connect_and_apply(self, client: GreeLanClient) -> tuple[GreeLanClient, list[ManagedLanDevice]]:
        devs = await self._connect_client(client)
        return client, devs

    async def start(self) -> None:
        if self._started:
            return
        self._register_spec(C.URN, C._build_spec_doc, C.MODEL)
        connected_pairs: list[tuple[GreeLanClient, list[ManagedLanDevice]]] = []
        pending_tasks: set[asyncio.Task[tuple[GreeLanClient, list[ManagedLanDevice]]]] = set()
        if self._clients:
            loop = asyncio.get_running_loop()
            tasks = [loop.create_task(self._connect_and_apply(client)) for client in self._clients]
            try:
                done, pending_tasks = await asyncio.wait(tasks, timeout=0.8)
            except asyncio.CancelledError:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            for task in done:
                try:
                    connected_pairs.append(task.result())
                except Exception as exc:
                    self._record_error(exc, disconnect=False)
        for task in pending_tasks:
            self._bg_tasks.add(task)

            def _on_bg_done(done_task: asyncio.Task[tuple[GreeLanClient, list[ManagedLanDevice]]]) -> None:
                self._bg_tasks.discard(done_task)
                if done_task.cancelled() or not self._started:
                    return
                try:
                    client, devs = done_task.result()
                except Exception as exc:
                    self._record_error(exc, disconnect=False)
                    return
                self._apply_initial_statuses(client, devs)

            task.add_done_callback(_on_bg_done)
        await super().start()
        for client, devs in connected_pairs:
            self._apply_initial_statuses(client, devs)

    async def stop(self) -> None:
        self._started = False
        parent_stop = super().stop

        async def _teardown() -> None:
            try:
                await parent_stop()
            finally:
                await self._close_clients(self._clients)

        await finish_cleanup(_teardown())

    async def _on_device_offline(self, dev: ManagedLanDevice) -> None:
        client: GreeLanClient | None = dev.meta.get("client")
        if client is None:
            return
        if any(
            other is not dev and other.meta.get("client") is client and other.online is True
            for other in self._devices.values()
        ):
            return
        await client.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: GreeLanClient = dev.meta["client"]
        target_mac: str = dev.meta["target_mac"]
        if not client.bound:
            t0 = self._clock()
            devs = await self._connect_client(client)
            self._record_rtt_since(t0)
            self._apply_initial_statuses(client, devs)
            for real_dev in devs:
                if real_dev.online is not True:
                    self._apply_reported(real_dev, {})
            return
        t0 = self._clock()
        raw = await client.get_status(target_mac)
        self._record_rtt_since(t0)
        cols = list(client.active_cols.get(target_mac, ()))
        if cols:
            dev.info.extra["active_cols"] = cols
        self._apply_raw_status(client, dev, target_mac, raw, always_apply=True)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: GreeLanClient = dev.meta["client"]
        target_mac: str = dev.meta["target_mac"]
        is_sub: bool = bool(dev.meta.get("is_sub"))
        active_cols = client.active_cols.get(target_mac, ())
        tem_un = client.tem_units.get(target_mac, 0)
        try:
            opts, vals = C.encode_commands(items, active_cols=active_cols, tem_un=tem_un)
        except ValueError as exc:
            raise TransportError(f"gree: {exc}") from exc
        if not opts:
            return {}
        await client.send_command(opts, vals, sub_mac=target_mac if is_sub else None)
        return {}
