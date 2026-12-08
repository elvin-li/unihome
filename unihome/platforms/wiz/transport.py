"""UniHome local UDP transport for WiZ Smart Lighting."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Sequence
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import (
    BaseLanPlatformTransport,
    ManagedLanDevice,
    norm_mac_colon,
    norm_mac_compact,
)

from . import converter as C
from .client import WizConfig, WizLanClient


class WizTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending UDP 38899 transport for WiZ lights."""

    kind = TransportKind.MIIO_LAN
    platform_name = "wiz"

    def __init__(
        self,
        bus: EventBus,
        configs: WizConfig | Sequence[WizConfig],
        *,
        spec_loader: Any = None,
        create_datagram_endpoint: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, WizConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"wiz:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "wiz:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 4.0,
            clock=clock,
        )
        self._converter = C.WizConverter()
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        for cfg in cfg_list:
            client = WizLanClient(cfg, create_datagram_endpoint=create_datagram_endpoint)
            did = C.make_did(cfg.device_id or cfg.mac or cfg.host)
            info = C.device_info(
                did,
                host=cfg.host,
                mac=cfg.mac,
                model=cfg.model,
                name=cfg.name,
            )
            self._register_device(info, meta={"client": client, "config": cfg})

    async def start(self) -> None:
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: WizLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: WizLanClient = dev.meta["client"]
        t0 = self._clock()
        pilot = await client.get_pilot()
        if not client.system_config:
            with contextlib.suppress(Exception):
                await client.get_system_config()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        raw_mac = client.mac or str(pilot.get("mac") or "")
        if raw_mac:
            dev.info.mac = norm_mac_colon(raw_mac)
            dev.info.extra["mac"] = norm_mac_compact(raw_mac).lower()
        if client.model:
            dev.info.extra["module_name"] = client.model
        if client.fw_version:
            dev.info.extra["fw_version"] = client.fw_version

        prop_values, _events = self._converter.decode(pilot, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values}
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: WizLanClient = dev.meta["client"]
        params = self._converter.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        await client.set_pilot(**params)
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return diagnostics summary for all configured WiZ lights."""
        devices = []
        for dev in self._devices.values():
            cfg: WizConfig = dev.meta["config"]
            client: WizLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "mac": dev.info.mac or client.mac,
                    "module_name": client.model or cfg.model,
                    "fw_version": client.fw_version,
                    "online": dev.online,
                }
            )
        return {"devices": devices}
