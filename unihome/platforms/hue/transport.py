"""UniHome BaseLanPlatformTransport implementation for Philips Hue Bridge CLIP v2/v1 + SSE."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import contextlib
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
        cfg_list = [configs] if isinstance(configs, HueConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"hue:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "hue:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 15.0,
            clock=clock,
        )
        self._converter = C.HueConverter()
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        self._sync_lock = asyncio.Lock()
        self._last_sync_at = 0.0
        self._bridges: list[tuple[HueConfig, HueBridgeClient]] = []
        for cfg in cfg_list:
            client = HueBridgeClient(cfg, session=session)
            self._bridges.append((cfg, client))

    def _upsert_light(
        self,
        cfg: HueConfig,
        client: HueBridgeClient,
        light: Mapping[str, Any],
    ) -> ManagedLanDevice | None:
        light_id = str(light.get("id") or "").strip()
        if not light_id:
            return None
        info = C.light_device_info(light, host=cfg.host, bridge_id=cfg.bridge_id)
        dev = self._register_device(
            info,
            meta={
                "cfg": cfg,
                "client": client,
                "light_id": light_id,
            },
        )
        pvs, _ = self._converter.decode(light, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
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
                if dev is None:
                    self._upsert_light(cfg, client, item)
                else:
                    pvs, _ = self._converter.decode(item, device=dev.info)
                    if pvs:
                        self._apply_reported(
                            dev, {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
                        )

    async def _sync_bridge(self, cfg: HueConfig, client: HueBridgeClient) -> None:
        t0 = self._clock()
        lights = await client.get_lights()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        record_connected(self.health, clock=self._clock)
        for light in lights:
            self._upsert_light(cfg, client, light)
        if self._started and client.api_version == "v2" and not client.listening:
            client.start_eventstream(
                lambda evs, _cfg=cfg, _cli=client: self._on_bridge_events(_cfg, _cli, evs)
            )

    async def _sync_all_bridges(self) -> None:
        async with self._sync_lock:
            for cfg, client in self._bridges:
                if not self._started:
                    break
                try:
                    await self._sync_bridge(cfg, client)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._record_error(exc, disconnect=False)
            self._last_sync_at = self._clock()

    async def start(self) -> None:
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        await super().start()
        await self._sync_all_bridges()

    async def stop(self) -> None:
        await super().stop()
        for _cfg, client in self._bridges:
            with contextlib.suppress(Exception):
                await client.close()

    async def _run_poll_cycle(self) -> None:
        if self._clock() - self._last_sync_at < 0.5:
            return
        await self._sync_all_bridges()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: HueBridgeClient = dev.meta["client"]
        light_id: str = dev.meta["light_id"]
        t0 = self._clock()
        light = await client.get_light(light_id)
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        pvs, _ = self._converter.decode(light, device=dev.info)
        if pvs:
            self._apply_reported(dev, {(pv.key.siid, pv.key.piid): pv.value for pv in pvs})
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
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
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
