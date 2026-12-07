"""UniHome local LAN transport for Gree Wi-Fi air conditioners and commercial panels."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterable
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.transports.base import TransportError

from . import converter as C
from .client import GreeConfig, GreeLanClient
from .protocol import SUB_GATEWAY_MIDS, norm_mac_compact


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
        cfg_list = [configs] if isinstance(configs, GreeConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = f"gree:{first.host}:{first.port}" if first is not None else "gree"
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=confirm_window,
            poll_interval=poll_interval,
            clock=clock,
        )
        self._confirm_delay = max(0.0, float(confirm_delay))
        self._clients: list[GreeLanClient] = [GreeLanClient(cfg) for cfg in cfg_list]
        self._confirm_tasks: dict[str, asyncio.Task[Any]] = {}
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)

        for client in self._clients:
            if client.mac and client.mid not in SUB_GATEWAY_MIDS:
                info = C.make_device_info(
                    client.mac,
                    host=client.cfg.host,
                    name=client.name,
                    model_name=client.model,
                    mid=client.mid,
                    ver=client.ver,
                )
                self._register_device(
                    info,
                    meta={"client": client, "target_mac": client.mac, "is_sub": False},
                )

    def _register_client_devices(self, client: GreeLanClient) -> list[ManagedLanDevice]:
        registered: list[ManagedLanDevice] = []
        if client.sub_devices:
            placeholder_did = C.make_did(client.mac)
            sub_dids = {C.make_did(sub.mac) for sub in client.sub_devices}
            if placeholder_did in self._devices and placeholder_did not in sub_dids:
                self._devices.pop(placeholder_did, None)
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
            cols = list(client.active_cols.get(target, ()))
            if cols:
                info.extra["active_cols"] = cols
            dev = self._register_device(
                info,
                meta={"client": client, "target_mac": target, "is_sub": False},
            )
            registered.append(dev)
        return registered

    def _apply_initial_statuses(self, client: GreeLanClient, devs: list[ManagedLanDevice]) -> None:
        for dev in devs:
            target_mac = str(dev.meta.get("target_mac") or "")
            raw = client.initial_statuses.get(target_mac)
            if not raw:
                continue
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
            if props:
                self._apply_reported(dev, props)

    async def _connect_client(self, client: GreeLanClient) -> list[ManagedLanDevice]:
        await client.connect()
        return self._register_client_devices(client)

    async def start(self) -> None:
        if self._started:
            return
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        connected_pairs: list[tuple[GreeLanClient, list[ManagedLanDevice]]] = []
        for client in self._clients:
            try:
                devs = await self._connect_client(client)
                connected_pairs.append((client, devs))
            except Exception as exc:
                self._record_error(exc, disconnect=False)
        await super().start()
        for client, devs in connected_pairs:
            self._apply_initial_statuses(client, devs)

    async def stop(self) -> None:
        self._confirm_tasks.clear()
        await super().stop()
        for client in self._clients:
            with contextlib.suppress(Exception):
                await client.close()

    async def _run_poll_cycle(self) -> None:
        for client in self._clients:
            if not self._started:
                break
            if not client.bound:
                try:
                    devs = await self._connect_client(client)
                    self._apply_initial_statuses(client, devs)
                except Exception as exc:
                    self._record_error(exc, disconnect=False)
        await super()._run_poll_cycle()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: GreeLanClient = dev.meta["client"]
        target_mac: str = dev.meta["target_mac"]
        if not client.bound:
            await self._connect_client(client)
        t0 = self._clock()
        raw = await client.get_status(target_mac)
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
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
        cols = list(client.active_cols.get(target_mac, ()))
        if cols:
            dev.info.extra["active_cols"] = cols
        self._apply_reported(dev, props)

    async def _confirm_after_write(self, dev: ManagedLanDevice) -> None:
        try:
            if self._confirm_delay > 0:
                await asyncio.sleep(self._confirm_delay)
            if not self._started:
                return
            with contextlib.suppress(Exception):
                await self._poll_device(dev)
        finally:
            cur = asyncio.current_task()
            if self._confirm_tasks.get(dev.info.did) is cur:
                self._confirm_tasks.pop(dev.info.did, None)

    def _schedule_post_write_confirm(self, dev: ManagedLanDevice) -> None:
        prev = self._confirm_tasks.pop(dev.info.did, None)
        if prev is not None and not prev.done():
            prev.cancel()
        with contextlib.suppress(RuntimeError):
            task = asyncio.get_running_loop().create_task(self._confirm_after_write(dev))
            self._confirm_tasks[dev.info.did] = task
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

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
        self._schedule_post_write_confirm(dev)
        return {}
