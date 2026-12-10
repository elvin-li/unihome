"""UniHome transport for TP-Link Kasa (TCP 9999 XOR) and Tapo (KLAP v2) LAN devices."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import time
from typing import Any

import aiohttp

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import (
    BaseLanPlatformTransport,
    ManagedLanDevice,
    make_lan_http_session,
    norm_mac_colon,
    norm_mac_compact,
)

from . import converter as C
from .client import TpLinkConfig, TpLinkLanClient


class TpLinkTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending LAN transport for TP-Link Kasa & Tapo devices."""

    kind = TransportKind.MIIO_LAN
    platform_name = "tplink"

    def __init__(
        self,
        bus: EventBus,
        configs: TpLinkConfig | Sequence[TpLinkConfig],
        *,
        spec_loader: Any = None,
        open_connection: Callable[..., Any] | None = None,
        session: aiohttp.ClientSession | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, TpLinkConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"tplink:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "tplink:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 4.0,
            clock=clock,
        )
        self._converter = C.CONVERTER
        self._external_session = session
        self._owned_session: aiohttp.ClientSession | None = None
        self._register_specs()
        for cfg in cfg_list:
            client = TpLinkLanClient(
                cfg,
                open_connection=open_connection,
                session=session,
            )
            model = C.normalize_model(cfg.model)
            did = C.make_did(cfg.mac or cfg.device_id or cfg.host)
            info = C.device_info(
                did,
                model=model,
                host=cfg.host,
                mac=cfg.mac,
                device_id=cfg.device_id,
                name=cfg.name,
                protocol=client.protocol,
            )
            self._register_device(info, meta={"client": client, "config": cfg})

    def _register_specs(self) -> None:
        self._register_spec(C.URN_PLUG, C.get_spec_doc_plug, C.MODEL_PLUG)
        self._register_spec(C.URN_BULB, C.get_spec_doc_bulb, C.MODEL_BULB)

    async def start(self) -> None:
        if self._external_session is None and self._owned_session is None:
            klap_devs = [
                dev for dev in self._devices.values() if dev.meta["client"].protocol == "klap"
            ]
            if klap_devs:
                max_timeout = max(
                    max(0.5, float(dev.meta["config"].timeout)) for dev in klap_devs
                )
                self._owned_session = make_lan_http_session(timeout=max_timeout)
                for dev in klap_devs:
                    client: TpLinkLanClient = dev.meta["client"]
                    if client._owns_session and client._session is not None and not client._session.closed:
                        with contextlib.suppress(Exception):
                            await client._session.close()
                    if client._session is None or client._session.closed or client._owns_session:
                        client._session = self._owned_session
                        client._owns_session = False
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: TpLinkLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()
            if self._owned_session is not None and client._session is self._owned_session:
                client._session = None
        if self._owned_session is not None:
            sess = self._owned_session
            self._owned_session = None
            with contextlib.suppress(Exception):
                await sess.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: TpLinkLanClient = dev.meta["client"]
        cfg: TpLinkConfig = dev.meta["config"]
        t0 = self._clock()
        payload = await client.query_status()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        if client.mac:
            dev.info.mac = norm_mac_colon(client.mac)
            dev.info.extra["mac"] = norm_mac_compact(client.mac)
        if client.device_id:
            dev.info.extra["device_id"] = client.device_id
        if client.model:
            dev.info.extra["hw_model"] = client.model
        if client.name and not cfg.name:
            dev.info.name = client.name

        if not cfg.model:
            resolved_model = C.normalize_model(client.model, is_bulb=bool(payload.get("is_bulb")))
            if resolved_model != dev.info.model:
                dev.info.model = resolved_model
                dev.info.urn = C.urn_for_model(resolved_model)

        reported = self._converter.decode_map(payload, device=dev.info)
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: TpLinkLanClient = dev.meta["client"]
        cmd = self._converter.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        if cmd.get("_kind") == "bulb":
            await client.set_light_state(
                on=cmd.get("on"),
                brightness=cmd.get("brightness"),
                color_temp=cmd.get("color_temp"),
                hue=cmd.get("hue"),
                saturation=cmd.get("saturation"),
            )
        else:
            await client.set_relay_state(bool(cmd["relay_state"]))
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for all configured TP-Link LAN devices."""
        devices = []
        for dev in self._devices.values():
            cfg: TpLinkConfig = dev.meta["config"]
            client: TpLinkLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "protocol": client.protocol,
                    "model": dev.info.model,
                    "has_credentials": bool(cfg.username or cfg.password),
                    "online": dev.online,
                }
            )
        return {"devices": devices}
