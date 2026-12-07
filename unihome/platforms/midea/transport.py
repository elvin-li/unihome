"""UniHome LAN-direct transport for Midea 0xAC and 0xCC air conditioners."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import contextlib
import time
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

from . import converter as C
from . import protocol as P
from .client import MideaConfig, MideaLanClient


class MideaTransport(BaseLanPlatformTransport):
    """Polled + 0.4s post-write readback LAN transport for Midea V2/V3 devices."""

    kind = TransportKind.MIIO_LAN
    platform_name = "midea"

    def __init__(
        self,
        bus: EventBus,
        configs: MideaConfig | Sequence[MideaConfig],
        *,
        spec_loader: Any = None,
        poll_interval: float = 4.0,
        readback_delay: float = 0.4,
        confirm_window: float = 6.0,
        open_connection: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, MideaConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"midea:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "midea:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=confirm_window,
            poll_interval=poll_interval,
            clock=clock,
        )
        self._readback_delay = max(0.0, float(readback_delay))
        self._register_spec(C.URN_AC, C.SPEC_DOC_AC, C.MODEL_AC)
        self._register_spec(C.URN_CC, C.SPEC_DOC_CC, C.MODEL_CC)

        for cfg in cfg_list:
            client = MideaLanClient(
                cfg.host,
                cfg.port,
                device_id=cfg.device_id,
                device_type=cfg.device_type,
                version=cfg.version,
                token=cfg.token,
                key=cfg.key,
                timeout=cfg.timeout,
                is_fe=cfg.is_fe,
                open_connection=open_connection,
            )
            info = C.device_info(
                cfg.device_id,
                device_type=cfg.device_type,
                host=cfg.host,
                name=cfg.name,
                sn=cfg.sn,
                ssid=cfg.ssid,
                version=client.version,
            )
            self._register_device(
                info,
                meta={"client": client, "config": cfg, "last_state": None},
            )

    async def start(self) -> None:
        self._register_spec(C.URN_AC, C.SPEC_DOC_AC, C.MODEL_AC)
        self._register_spec(C.URN_CC, C.SPEC_DOC_CC, C.MODEL_CC)
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: MideaLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: MideaLanClient = dev.meta["client"]
        t0 = self._clock()
        state = await client.query_state()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        dev.meta["last_state"] = state
        if isinstance(state, P.CCState):
            dev.info.extra["is_fe"] = state.is_fe_format
            reported = C.cc_state_to_props(state)
        else:
            reported = C.ac_state_to_props(state)
        self._apply_reported(dev, reported)

    async def _delayed_readback(self, dev: ManagedLanDevice) -> None:
        if self._readback_delay > 0:
            await asyncio.sleep(self._readback_delay)
        if not self._started:
            return
        with contextlib.suppress(Exception):
            await self._poll_device(dev)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: MideaLanClient = dev.meta["client"]
        last_state = dev.meta.get("last_state")
        if last_state is None and not dev.values:
            with contextlib.suppress(Exception):
                last_state = await client.query_state()
                dev.meta["last_state"] = last_state

        updates = {(pv.key.siid, pv.key.piid): pv.value for pv in items}
        base = last_state if last_state is not None else dev.values

        if client.device_type == P.DeviceType.COMMERCIAL_AC:
            is_fe = bool(client.is_fe_format)
            frame = C.encode_cc_set(updates, current=base, is_fe=is_fe)
        else:
            frame = C.encode_ac_set(updates, current=base)

        t0 = self._clock()
        responses = await client.send_frame(frame)
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        for raw in reversed(responses):
            with contextlib.suppress(Exception):
                if client.device_type == P.DeviceType.COMMERCIAL_AC:
                    st = P.decode_cc_state(raw)
                    client.is_fe_format = st.is_fe_format
                    dev.meta["last_state"] = st
                    dev.info.extra["is_fe"] = st.is_fe_format
                else:
                    dev.meta["last_state"] = P.decode_ac_state(raw)
                break

        self._schedule_bg(self._delayed_readback(dev))
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        devices = []
        for dev in self._devices.values():
            cfg: MideaConfig = dev.meta["config"]
            client: MideaLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "device_id": cfg.device_id,
                    "device_type": cfg.device_type,
                    "version": client.version,
                    "has_token": bool(cfg.token),
                    "has_key": bool(cfg.key),
                    "is_fe": client.is_fe_format,
                    "online": dev.online,
                }
            )
        return {"devices": devices}
