"""UniHome LAN transport for Shelly Gen1, Gen2, and Gen3 devices."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import time
from typing import Any

import aiohttp

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import (
    CODE_NO_DATA,
    BaseLanPlatformTransport,
    ManagedLanDevice,
    norm_mac_colon,
    norm_mac_compact,
)

from . import converter as C
from . import protocol as P
from .client import ShellyConfig, ShellyLanClient

_SUPPORTED_PLUG_PROPS = frozenset({C.PLUG_ON})
_SUPPORTED_LIGHT_PROPS = frozenset({C.LIGHT_ON, C.LIGHT_BRIGHTNESS, C.LIGHT_CT, C.LIGHT_COLOR})


class ShellyTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending LAN transport for Shelly Gen1/Gen2/Gen3 devices."""

    kind = TransportKind.MIIO_LAN
    platform_name = "shelly"

    def __init__(
        self,
        bus: EventBus,
        configs: ShellyConfig | Sequence[ShellyConfig],
        *,
        spec_loader: Any = None,
        session: aiohttp.ClientSession | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, ShellyConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"shelly:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "shelly:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 4.0,
            clock=clock,
        )
        self._converter = C.ShellyConverter()
        self._external_session = session
        self._owned_session: aiohttp.ClientSession | None = None
        self._register_specs()
        for cfg in cfg_list:
            client = ShellyLanClient(cfg, session=session)
            kind = P.infer_shelly_kind(model=cfg.model)
            did = C.make_did(cfg.device_id or cfg.mac or cfg.host)
            info = C.device_info(
                did,
                host=cfg.host,
                device_id=cfg.device_id,
                mac=cfg.mac,
                name=cfg.name,
                hw_model=cfg.model,
                gen=cfg.gen,
                kind=kind,
            )
            self._register_device(info, meta={"client": client, "config": cfg})

    def _register_specs(self) -> None:
        self._register_spec(C.URN_PLUG, C.PLUG_SPEC_DOC, C.MODEL_PLUG)
        self._register_spec(C.URN_LIGHT, C.LIGHT_SPEC_DOC, C.MODEL_LIGHT)

    async def start(self) -> None:
        self._register_specs()
        if self._external_session is None and self._owned_session is None and self._devices:
            max_timeout = max(
                max(0.5, float(dev.meta["config"].timeout))
                for dev in self._devices.values()
            )
            self._owned_session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=max_timeout)
            )
            for dev in self._devices.values():
                client: ShellyLanClient = dev.meta["client"]
                if client._session is None or client._session.closed:
                    client._session = self._owned_session
                    client._owns_session = False
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: ShellyLanClient = dev.meta["client"]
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
        client: ShellyLanClient = dev.meta["client"]
        cfg: ShellyConfig = dev.meta["config"]
        t0 = self._clock()
        payload = await client.refresh()
        self._record_rtt(max(0.0, (self._clock() - t0) * 1000.0), alpha=0.3, clock=self._clock)

        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        status = payload.get("status") if isinstance(payload.get("status"), dict) else {}
        raw_mac = str(info.get("mac") or "")
        if raw_mac:
            dev.info.mac = norm_mac_colon(raw_mac)
            dev.info.extra["mac"] = norm_mac_compact(raw_mac)
        raw_name = str(info.get("name") or "")
        if raw_name and not cfg.name:
            dev.info.name = raw_name

        kind = P.infer_shelly_kind(
            model=str(info.get("model") or ""),
            app=str(info.get("app") or ""),
            profile=str(info.get("profile") or ""),
            status=status,
        )
        model, urn = C.model_for_kind(kind)
        dev.info.model = model
        dev.info.urn = urn
        dev.info.extra.update(
            {
                "gen": int(payload.get("gen") or client.gen),
                "kind": kind,
                "device_id": str(info.get("device_id") or dev.info.extra.get("device_id") or ""),
                "hw_model": str(info.get("model") or dev.info.extra.get("hw_model") or ""),
                "app": str(info.get("app") or ""),
                "fw_id": str(info.get("fw_id") or ""),
            }
        )

        prop_values, _ = self._converter.decode(payload, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values}
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: ShellyLanClient = dev.meta["client"]
        if client.gen == 0:
            await client.get_device_info()

        steps = self._converter.encode_set(dev.info.did, items, device=dev.info)
        if not steps:
            return {(pv.key.siid, pv.key.piid): CODE_NO_DATA for pv in items}

        t0 = self._clock()
        for kind, channel, params in steps:
            if kind == "light":
                await client.set_light(
                    channel,
                    on=params.get("on"),
                    brightness=params.get("brightness"),
                    rgb=params.get("rgb"),
                    color_temp=params.get("color_temp"),
                )
            else:
                await client.set_switch(channel, on=bool(params.get("on")))
        self._record_rtt(max(0.0, (self._clock() - t0) * 1000.0), alpha=0.3, clock=self._clock)

        valid_set = (
            _SUPPORTED_LIGHT_PROPS
            if steps[0][0] == "light"
            else _SUPPORTED_PLUG_PROPS
        )
        return {
            (pv.key.siid, pv.key.piid): (0 if (pv.key.siid, pv.key.piid) in valid_set else CODE_NO_DATA)
            for pv in items
        }

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        devices = []
        for dev in self._devices.values():
            cfg: ShellyConfig = dev.meta["config"]
            client: ShellyLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "gen": client.gen or cfg.gen,
                    "model": dev.info.model,
                    "has_password": bool(cfg.password),
                    "online": dev.online,
                }
            )
        return {"devices": devices}
