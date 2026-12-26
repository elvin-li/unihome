"""UniHome local UDP transport for WiZ Smart Lighting."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Sequence
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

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
        cfg_list = self._init_configs(bus, configs, WizConfig, spec_loader=spec_loader, clock=clock)
        self._converter = C.CONVERTER
        self._register_spec(C.URN, C.get_spec_doc, C.MODEL)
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

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: WizLanClient = dev.meta["client"]
        t0 = self._clock()
        pilot = await client.get_pilot()
        if not client.system_config and t0 >= float(dev.meta.get("syscfg_next_at") or 0.0):
            with contextlib.suppress(Exception):
                await client.get_system_config()
            if client.system_config:
                dev.meta["syscfg_fail_streak"] = 0
                dev.meta["syscfg_next_at"] = 0.0
            else:
                streak = int(dev.meta.get("syscfg_fail_streak") or 0) + 1
                dev.meta["syscfg_fail_streak"] = streak
                delay = min(300.0, max(self._poll_interval, 15.0) * (2 ** min(streak - 1, 4)))
                dev.meta["syscfg_next_at"] = t0 + delay
        self._record_rtt_since(t0)

        self._update_dev_mac(dev, client.mac or str(pilot.get("mac") or ""), lower_compact=True)
        if client.model:
            dev.info.extra["module_name"] = client.model
        if client.fw_version:
            dev.info.extra["fw_version"] = client.fw_version

        reported = self._converter.decode_map(pilot, device=dev.info)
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
        self._record_rtt_since(t0)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return diagnostics summary for all configured WiZ lights."""
        return self._snapshot_devices(
            lambda dev, cfg, client: {
                "mac": dev.info.mac or client.mac,
                "module_name": client.model or cfg.model,
                "fw_version": client.fw_version,
            }
        )
