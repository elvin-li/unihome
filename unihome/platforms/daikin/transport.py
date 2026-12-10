"""UniHome transport for Daikin LAN-direct air conditioners."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import ssl
import time
from typing import Any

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
from . import protocol as P
from .client import DaikinConfig, DaikinLanClient


class DaikinTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending LAN transport for Daikin BRP069/BRP072/BRP072C/Airbase units."""

    kind = TransportKind.MIIO_LAN
    platform_name = "daikin"

    def __init__(
        self,
        bus: EventBus,
        configs: DaikinConfig | Sequence[DaikinConfig],
        *,
        spec_loader: Any = None,
        open_connection: Callable[..., Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, DaikinConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"daikin:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "daikin:lan"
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
        self._open_connection = open_connection
        self._owned_session: Any | None = None
        self._register_spec(C.URN, C._build_spec_doc, C.MODEL)
        for cfg in cfg_list:
            client = DaikinLanClient(
                cfg,
                open_connection=open_connection,
                ssl_context=ssl_context,
            )
            did = C.make_did(cfg.mac or cfg.host)
            info = C.device_info(
                did,
                host=cfg.host,
                mac=cfg.mac,
                name=cfg.name,
                variant=cfg.variant or P.VARIANT_BRP069,
            )
            self._register_device(info, meta={"client": client, "config": cfg})

    async def start(self) -> None:
        self._register_spec(C.URN, C._build_spec_doc, C.MODEL)
        if self._open_connection is None and self._owned_session is None and self._devices:
            max_timeout = max(
                max(0.5, float(dev.meta["config"].timeout))
                for dev in self._devices.values()
            )
            self._owned_session = make_lan_http_session(timeout=max_timeout)
            for dev in self._devices.values():
                client: DaikinLanClient = dev.meta["client"]
                if (
                    client._session is not None
                    and client._session is not client._external_session
                    and not client._session.closed
                ):
                    with contextlib.suppress(Exception):
                        await client._session.close()
                client._external_session = self._owned_session
                client._session = self._owned_session
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: DaikinLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()
            if self._owned_session is not None and client._session is self._owned_session:
                client._session = None
                client._external_session = None
        if self._owned_session is not None:
            sess = self._owned_session
            self._owned_session = None
            with contextlib.suppress(Exception):
                await sess.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: DaikinLanClient = dev.meta["client"]
        cfg: DaikinConfig = dev.meta["config"]
        t0 = self._clock()
        payload = await client.refresh()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        dev.info.extra["variant"] = client.variant
        raw_mac = payload.get("mac") or ""
        if raw_mac:
            dev.info.mac = norm_mac_colon(raw_mac)
            dev.info.extra["mac"] = norm_mac_compact(raw_mac)
        raw_name = payload.get("name") or ""
        if raw_name and not cfg.name:
            dev.info.name = raw_name

        prop_values, _events = self._converter.decode(payload, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values}
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: DaikinLanClient = dev.meta["client"]
        if not client.last_control_state:
            await client.get_control_info()
            dev.info.extra["variant"] = client.variant
        updates = self._converter.encode_set(
            dev.info.did,
            items,
            device=dev.info,
            last_state=client.last_control_state,
        )
        t0 = self._clock()
        await client.set_control_info(updates)
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        devices = []
        for dev in self._devices.values():
            cfg: DaikinConfig = dev.meta["config"]
            client: DaikinLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "variant": client.variant,
                    "has_uuid": bool(cfg.uuid),
                    "has_key": bool(cfg.key),
                    "online": dev.online,
                }
            )
        return {"devices": devices}
