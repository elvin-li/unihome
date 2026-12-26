"""UniHome BaseLanPlatformTransport implementation for Philips Hue Bridge CLIP v2/v1 + SSE."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import time
from typing import Any

import aiohttp

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.net.engine import record_connected
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.transports.base import TransportError

from . import converter as C
from .client import HueBridgeClient, HueConfig

_SSE_RESYNC_OUTAGE_S = 60.0


class HueTransport(BaseLanPlatformTransport):
    """Local LAN transport for one or more Philips Hue Bridges (CLIP v2/v1 + EventStream SSE)."""

    kind = TransportKind.MIIO_LAN
    platform_name = "hue"

    def __init__(
        self,
        bus: EventBus,
        configs: HueConfig | Sequence[HueConfig],
        *,
        spec_loader: Any = None,
        session: aiohttp.ClientSession | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = self._init_configs(
            bus, configs, HueConfig, spec_loader=spec_loader, default_poll=15.0, clock=clock
        )
        self._converter = C.CONVERTER
        self._register_spec(C.URN, C.get_spec_doc, C.MODEL)
        self._bridge_locks: list[asyncio.Lock] = []
        self._last_sync_at = 0.0
        self._external_session = session
        self._bridges: list[tuple[HueConfig, HueBridgeClient]] = []
        self._bridge_sync: list[tuple[int, float]] = []
        self._bridge_sse_down_since: list[float | None] = []
        for idx, cfg in enumerate(cfg_list):
            client = HueBridgeClient(
                cfg,
                session=session,
                on_connect=lambda _i=idx: self._on_bridge_sse_connect(_i),
                on_disconnect=lambda _i=idx: self._on_bridge_sse_disconnect(_i),
            )
            self._bridges.append((cfg, client))
            self._bridge_locks.append(asyncio.Lock())
            self._bridge_sync.append((0, 0.0))
            self._bridge_sse_down_since.append(None)

    def _upsert_light(
        self,
        cfg: HueConfig,
        client: HueBridgeClient,
        light: Mapping[str, Any],
    ) -> ManagedLanDevice | None:
        light_id = str(light.get("id") or "").strip()
        if not light_id:
            return None
        did = C.make_did(light_id)
        dev = self._devices.get(did)
        if dev is None:
            info = C.light_device_info(light, host=cfg.host, bridge_id=cfg.bridge_id)
            dev = self._register_device(
                info,
                meta={
                    "cfg": cfg,
                    "client": client,
                    "light_id": light_id,
                },
            )
        reported = self._converter.decode_map(light, device=dev.info)
        if reported:
            self._apply_reported(dev, reported)
        else:
            self._set_online(dev, True)
            record_connected(self.health, clock=self._clock)
        return dev

    async def _on_bridge_events(
        self,
        cfg: HueConfig,
        client: HueBridgeClient,
        events: list[dict[str, Any]],
    ) -> None:
        if not self._started:
            return
        for event in events:
            if not isinstance(event, Mapping):
                continue
            etype = str(event.get("type") or "")
            items = event.get("data") if isinstance(event.get("data"), list) else [event]
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                if item.get("type") != "light":
                    continue
                light_id = str(item.get("id") or "").strip()
                if not light_id:
                    continue
                did = C.make_did(light_id)
                if etype == "delete":
                    dev = self._devices.get(did)
                    if dev is not None:
                        self._set_online(dev, False)
                    continue
                dev = self._devices.get(did)
                try:
                    if dev is None:
                        self._upsert_light(cfg, client, item)
                    else:
                        reported = self._converter.decode_map(item, device=dev.info)
                        if reported:
                            self._apply_reported(dev, reported)
                except Exception as exc:
                    self._record_error(exc, disconnect=False)

    async def _sync_bridge(self, cfg: HueConfig, client: HueBridgeClient) -> None:
        t0 = self._clock()
        lights = await client.get_lights()
        self._record_rtt_since(t0)
        record_connected(self.health, clock=self._clock)
        for light in lights:
            self._upsert_light(cfg, client, light)
        if (
            self._started
            and client.api_version == "v2"
            and client.sse_supported is not False
            and not client.listening
        ):
            client.start_eventstream(
                lambda evs, _cfg=cfg, _cli=client: self._on_bridge_events(_cfg, _cli, evs)
            )

    def _bridge_has_pending(self, client: HueBridgeClient) -> bool:
        return any(
            dev.pending for dev in self._devices.values() if dev.meta.get("client") is client
        )

    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        if not dev.pending:
            return False
        client: HueBridgeClient | None = dev.meta.get("client")
        return not (client is not None and client.listening)

    def _set_bridge_next_poll_at(self, client: HueBridgeClient, next_at: float) -> None:
        for dev in self._devices.values():
            if dev.meta.get("client") is client and not dev.pending:
                dev.next_poll_at = next_at

    async def _sync_one_bridge(self, idx: int, cfg: HueConfig, client: HueBridgeClient) -> None:
        async with self._bridge_locks[idx]:
            if not self._started:
                return
            now = self._clock()
            fail_streak, next_sync_at = self._bridge_sync[idx]
            if next_sync_at > now and (
                fail_streak > 0 or (client.listening and not self._bridge_has_pending(client))
            ):
                self._set_bridge_next_poll_at(client, next_sync_at)
                return
            try:
                await self._sync_bridge(cfg, client)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                fail_streak += 1
                base = max(0.5, self._poll_interval)
                backoff = min(base * (2 ** min(fail_streak - 1, 5)), base * 6.0)
                next_at = self._clock() + backoff
                self._bridge_sync[idx] = (fail_streak, next_at)
                for dev in self._devices.values():
                    if dev.meta.get("client") is client:
                        dev.next_poll_at = next_at
                        self._set_online(dev, False)
                self._record_error(exc, disconnect=False)
            else:
                if client.listening and not self._bridge_has_pending(client):
                    next_at = self._clock() + max(self._poll_interval, 300.0)
                else:
                    next_at = 0.0
                self._bridge_sync[idx] = (0, next_at)
                self._set_bridge_next_poll_at(client, next_at)

    async def _sync_all_bridges(self) -> None:
        if not self._bridges:
            return
        if len(self._bridges) == 1:
            cfg, client = self._bridges[0]
            await self._sync_one_bridge(0, cfg, client)
        else:
            await asyncio.gather(
                *(
                    self._sync_one_bridge(idx, cfg, client)
                    for idx, (cfg, client) in enumerate(self._bridges)
                )
            )
        self._last_sync_at = self._clock()

    async def start(self) -> None:
        await self._attach_owned_http_session(
            [(client, cfg.timeout) for cfg, client in self._bridges],
            external_attr=True,
        )
        await super().start()
        if self._bridges:
            from unihome.net.engine import spawn_bg_task

            tasks = [
                t
                for idx, (cfg, client) in enumerate(self._bridges)
                if (t := spawn_bg_task(self._bg_tasks, self._sync_one_bridge(idx, cfg, client))) is not None
            ]
            budget = min(0.8, max((float(cfg.timeout) for cfg, _ in self._bridges), default=0.8))
            try:
                if tasks:
                    await asyncio.wait(tasks, timeout=budget)
            except asyncio.CancelledError:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                raise
            self._last_sync_at = self._clock()

    def _on_bridge_sse_disconnect(self, idx: int) -> None:
        if 0 <= idx < len(self._bridge_sse_down_since) and self._bridge_sse_down_since[idx] is None:
            self._bridge_sse_down_since[idx] = self._clock()

    def _on_bridge_sse_connect(self, idx: int) -> None:
        if not (0 <= idx < len(self._bridge_sse_down_since)):
            return
        down_at = self._bridge_sse_down_since[idx]
        self._bridge_sse_down_since[idx] = None
        if down_at is not None and self._started and (self._clock() - down_at) >= _SSE_RESYNC_OUTAGE_S:
            from unihome.net.engine import spawn_bg_task

            cfg, client = self._bridges[idx]
            self._bridge_sync[idx] = (0, 0.0)
            spawn_bg_task(self._bg_tasks, self._sync_one_bridge(idx, cfg, client))

    async def stop(self) -> None:
        await super().stop()
        clients: list[HueBridgeClient] = []
        for idx, (_cfg, client) in enumerate(self._bridges):
            self._bridge_sync[idx] = (0, 0.0)
            self._bridge_sse_down_since[idx] = None
            clients.append(client)
        await self._close_clients(clients, clear_external=True)

    async def _run_poll_cycle(self) -> None:
        now = self._clock()
        if now - self._last_sync_at >= 0.5:
            await self._sync_all_bridges()
        for (_cfg, client), (_streak, next_sync_at) in zip(self._bridges, self._bridge_sync, strict=False):
            if next_sync_at > now:
                self._set_bridge_next_poll_at(client, next_sync_at)

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: HueBridgeClient = dev.meta["client"]
        light_id: str = dev.meta["light_id"]
        t0 = self._clock()
        light = await client.get_light(light_id)
        self._record_rtt_since(t0)
        reported = self._converter.decode_map(light, device=dev.info)
        if reported:
            self._apply_reported(dev, reported)
        else:
            self._set_online(dev, True)
            record_connected(self.health, clock=self._clock)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: HueBridgeClient = dev.meta["client"]
        light_id: str = dev.meta["light_id"]
        try:
            body = self._converter.encode_set(
                dev.info.did,
                items,
                device=dev.info,
                api_version=client.api_version or str(dev.info.extra.get("api_version") or "v2"),
            )
        except ValueError as exc:
            raise TransportError(str(exc)) from None
        t0 = self._clock()
        await client.set_light_state(light_id, body)
        self._record_rtt_since(t0)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for Hue bridges and lights."""
        return {
            "bridges": [
                {
                    "host": cfg.host,
                    "port": cfg.port,
                    "use_ssl": cfg.use_ssl,
                    "bridge_id": cfg.bridge_id,
                    "has_key": bool(cfg.key),
                    "api_version": client.api_version,
                    "listening": client.listening,
                }
                for cfg, client in self._bridges
            ],
            "devices": [
                {
                    "did": dev.info.did,
                    "name": dev.info.name,
                    "light_id": dev.meta.get("light_id", ""),
                    "online": dev.online,
                }
                for dev in self._devices.values()
            ],
        }
