"""UniHome persistent TCP + push transport for Yeelight Wi-Fi lights."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

from . import converter as C
from .client import YeelightConfig, YeelightLanClient


class YeelightTransport(BaseLanPlatformTransport):
    """Persistent TCP JSON-RPC + push transport for Yeelight Wi-Fi lights."""

    kind = TransportKind.MIIO_LAN
    platform_name = "yeelight"

    def __init__(
        self,
        bus: EventBus,
        configs: YeelightConfig | Sequence[YeelightConfig],
        *,
        spec_loader: Any = None,
        open_connection: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = self._init_configs(
            bus, configs, YeelightConfig, spec_loader=spec_loader, default_poll=6.0, clock=clock
        )
        self._converter = C.CONVERTER
        self._register_spec(C.URN, C.get_spec_doc, C.MODEL)
        for cfg in cfg_list:
            did = C.make_did(cfg.mac or cfg.device_id or cfg.host)
            info = C.device_info(
                did,
                host=cfg.host,
                mac=cfg.mac,
                device_id=cfg.device_id,
                model=cfg.model,
                name=cfg.name,
            )
            client = YeelightLanClient(
                cfg,
                on_props=lambda params, _did=did: self._on_client_props(_did, params),
                on_disconnect=lambda _did=did: self._on_client_disconnect(_did),
                open_connection=open_connection,
            )
            self._register_device(info, meta={"client": client, "config": cfg})

    def _on_client_props(self, did: str, params: Mapping[str, Any]) -> None:
        mdev = self._devices.get(did)
        if mdev is None:
            return
        reported = self._converter.decode_map(params, device=mdev.info)
        if reported:
            self._apply_reported(mdev, reported)

    def _on_client_disconnect(self, did: str) -> None:
        mdev = self._devices.get(did)
        if mdev is not None and self._started:
            mdev.next_poll_at = 0.0
            self._set_online(mdev, False)
            self._wake_poller()

    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        if not dev.pending:
            return False
        client: YeelightLanClient | None = dev.meta.get("client")
        return not (client is not None and client.connected)

    async def _poll_one(
        self,
        dev: ManagedLanDevice,
        sem: asyncio.Semaphore | None = None,
        *,
        force: bool = False,
    ) -> None:
        await super()._poll_one(dev, sem, force=force)
        client: YeelightLanClient | None = dev.meta.get("client")
        if client is not None and client.connected and dev.online is True and not dev.pending:
            dev.next_poll_at = max(dev.next_poll_at, self._clock() + max(self._poll_interval, 300.0))

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: YeelightLanClient = dev.meta["client"]
        cfg: YeelightConfig = dev.meta["config"]
        t0 = self._clock()
        props = await client.get_prop()
        self._record_rtt_since(t0)

        raw_name = str(props.get("name") or "").strip()
        if raw_name and not cfg.name:
            dev.info.name = raw_name

        reported = self._converter.decode_map(props, device=dev.info)
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: YeelightLanClient = dev.meta["client"]
        commands = self._converter.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        for method, args in commands:
            await client.call(method, args)
        self._record_rtt_since(t0)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        return self._snapshot_devices(
            lambda _dev, cfg, client: {
                "device_id": cfg.device_id,
                "connected": client.connected,
            }
        )
