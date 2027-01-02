"""UniHome BaseLanPlatformTransport implementation for Tuya Local LAN devices."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import time
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue
from unihome.net.engine import record_connected
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.transports.base import TransportError

from . import converter as C
from .client import TuyaDeviceConfig, TuyaLanClient


class TuyaTransport(BaseLanPlatformTransport):
    """Persistent TCP push + poll transport for one or more Tuya Local LAN devices."""

    platform_name = "tuya"

    def __init__(
        self,
        bus: EventBus,
        configs: Sequence[TuyaDeviceConfig],
        *,
        spec_loader: Any = None,
        confirm_window: float = 6.0,
        poll_interval: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        open_connection: Callable[..., Any] | None = None,
    ) -> None:
        cfg_list = self._init_configs(
            bus,
            configs,
            TuyaDeviceConfig,
            spec_loader=spec_loader,
            confirm_window=confirm_window,
            poll_interval=poll_interval,
            clock=clock,
        )
        self._configs: dict[str, TuyaDeviceConfig] = {}
        self._clients: dict[str, TuyaLanClient] = {}
        for cfg in cfg_list:
            model = C.normalize_model(cfg.model)
            urn, spec_factory = C.spec_factory_for_model(model)
            self._register_spec(urn, spec_factory, model)
            info = C.device_info(
                cfg.device_id,
                model=model,
                host=cfg.host,
                name=cfg.name,
                version=cfg.version,
                product_key=cfg.product_key,
                dp_map=cfg.dp_map,
                temp_scale=cfg.temp_scale,
            )
            dev = self._register_device(info, meta={"config": cfg})
            self._configs[info.did] = cfg
            self._clients[info.did] = TuyaLanClient(
                cfg,
                on_dps=lambda dps, pushed, d=dev: self._on_client_dps(d, dps, pushed),
                on_state=lambda conn, err, d=dev: self._on_client_state(d, conn, err),
                on_rtt=lambda ms: self._record_rtt(ms, alpha=0.3, clock=self._clock),
                clock=clock,
                open_connection=open_connection,
            )

    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        if not dev.pending:
            return False
        client = self._clients.get(dev.info.did)
        return not (client is not None and client.connected)

    async def start(self) -> None:
        if self._started:
            return
        started_clients: list[TuyaLanClient] = []
        try:
            for client in self._clients.values():
                await client.start()
                started_clients.append(client)
            if started_clients:
                await asyncio.gather(
                    *(
                        client.wait_ready(min(1.0, client.cfg.connect_timeout))
                        for client in started_clients
                    ),
                    return_exceptions=True,
                )
            await super().start()
        except BaseException:
            if self._started:
                await super().stop()
            if started_clients:
                await asyncio.gather(
                    *(client.stop() for client in started_clients),
                    return_exceptions=True,
                )
            raise

    async def stop(self) -> None:
        try:
            await super().stop()
        finally:
            if self._clients:
                await asyncio.gather(
                    *(client.stop() for client in self._clients.values()),
                    return_exceptions=True,
                )

    async def _poll_one(
        self,
        dev: ManagedLanDevice,
        sem: asyncio.Semaphore | None = None,
        *,
        force: bool = False,
    ) -> None:
        if not self._started:
            return
        if not force and dev.next_poll_at > self._clock():
            return
        client = self._clients.get(dev.info.did)
        if client is not None and not client.connected and dev.online is False:
            dev.fail_streak += 1
            base = max(0.5, self._poll_interval)
            cap = max(base * 6.0, self._max_idle_poll, min(120.0, base * 30.0))
            dev.next_poll_at = self._clock() + min(base * (2 ** min(dev.fail_streak - 1, 5)), cap)
            return
        await super()._poll_one(dev, sem, force=force)
        if client is not None and client.connected and dev.online is True and not dev.pending:
            dev.next_poll_at = max(dev.next_poll_at, self._clock() + max(self._poll_interval, 300.0))

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client = self._clients.get(dev.info.did)
        if client is None:
            raise TransportError(f"tuya: missing client for {dev.info.did}")
        if not client.connected:
            raise ConnectionError(f"tuya: {dev.info.did} not connected")
        dps = await client.dp_query()
        # A non-empty reply was already applied via on_dps in the client's read
        # loop; re-applying it here could overwrite a newer push with stale data.
        if not dps:
            self._apply_dps(dev, dps)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client = self._clients.get(dev.info.did)
        if client is None:
            raise TransportError(f"tuya: missing client for {dev.info.did}")
        if not client.connected:
            ready = await client.wait_ready(min(1.0, client.cfg.connect_timeout))
            if not ready:
                raise TransportError(f"tuya: {dev.info.did} not connected")
        conv = C.converter_for_model(dev.info.model)
        try:
            dps = conv.encode_set(dev.info.did, items, device=dev.info)
        except ValueError as exc:
            raise TransportError(f"tuya: {exc}") from None
        if not dps:
            return {}
        # The ack's dps (if any) were already applied via on_dps in the read loop.
        await client.set_dps(dps)
        return {}

    def _apply_dps(self, dev: ManagedLanDevice, dps: Mapping[str, Any]) -> None:
        if not dps:
            self._set_online(dev, True)
            record_connected(self.health, clock=self._clock)
            return
        conv = C.converter_for_model(dev.info.model)
        props = conv.decode_map(dps, device=dev.info)
        if props:
            self._apply_reported(dev, props)
        else:
            self._set_online(dev, True)
            record_connected(self.health, clock=self._clock)

    def _on_client_dps(self, dev: ManagedLanDevice, dps: dict[str, Any], _pushed: bool) -> None:
        self._apply_dps(dev, dps)

    def _on_client_state(self, dev: ManagedLanDevice, connected: bool, error: str) -> None:
        if connected:
            record_connected(self.health, clock=self._clock)
            self._set_online(dev, True)
            return
        if not self._started:
            return
        was_offline = dev.online is False
        self._set_online(dev, False)
        if error and not was_offline:
            any_up = any(c.connected for c in self._clients.values())
            self._record_error(error, disconnect=not any_up)

    def snapshot(self) -> dict[str, Any]:
        """Diagnostics snapshot with secrets redacted."""
        devs = []
        for did, cfg in self._configs.items():
            client = self._clients.get(did)
            devs.append({
                "did": did,
                "host": cfg.host,
                "port": cfg.port,
                "version": cfg.version,
                "model": C.normalize_model(cfg.model),
                "has_local_key": bool(cfg.local_key),
                "connected": bool(client and client.connected),
                "sessions": client.sessions if client else 0,
                "frames_rx": client.frames_rx if client else 0,
            })
        return {"devices": devs}
