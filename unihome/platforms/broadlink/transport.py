"""UniHome transport for Broadlink / AUX local LAN devices (UDP port 80)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import time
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
from . import protocol as P
from .client import BroadlinkConfig, BroadlinkLanClient


class BroadlinkTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending LAN transport for AUX / Broadlink AC & Smart Plugs."""

    kind = TransportKind.MIIO_LAN
    platform_name = "broadlink"

    def __init__(
        self,
        bus: EventBus,
        configs: BroadlinkConfig | Sequence[BroadlinkConfig],
        *,
        spec_loader: Any = None,
        clock: Callable[[], float] = time.monotonic,
        create_endpoint: Callable[..., Any] | None = None,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, BroadlinkConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"broadlink:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "broadlink:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 4.0,
            clock=clock,
        )
        self._ac_converter = C.CONVERTER_AC
        self._plug_converter = C.CONVERTER_PLUG
        self._register_specs()

        for cfg in cfg_list:
            client = BroadlinkLanClient(cfg, create_endpoint=create_endpoint)
            model = client.resolved_model
            did = C.make_did(cfg.mac or cfg.host)
            info = C.device_info(
                did,
                model=model,
                host=cfg.host,
                mac=cfg.mac,
                name=cfg.name,
                devtype=cfg.devtype,
            )
            self._register_device(
                info,
                meta={
                    "client": client,
                    "config": cfg,
                    "state": None,
                },
            )

    def _register_specs(self) -> None:
        self._register_spec(C.URN_AC, C._build_spec_doc_ac, C.MODEL_AC)
        self._register_spec(C.URN_PLUG, C._build_spec_doc_plug, C.MODEL_PLUG)

    async def start(self) -> None:
        self._register_specs()
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: BroadlinkLanClient | None = dev.meta.get("client")
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.close()

    async def _on_device_offline(self, dev: ManagedLanDevice) -> None:
        client: BroadlinkLanClient | None = dev.meta.get("client")
        if client is not None:
            await client.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: BroadlinkLanClient = dev.meta["client"]
        cfg: BroadlinkConfig = dev.meta["config"]
        t0 = self._clock()
        if not client.mac:
            await client.hello()
        payload = await client.refresh()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        if client.mac:
            dev.info.mac = norm_mac_colon(client.mac)
            dev.info.extra["mac"] = norm_mac_compact(client.mac)
        if client.name and not cfg.name:
            dev.info.name = client.name
        dev.info.extra["devtype"] = client.devtype
        dev.info.extra["kind"] = P.devtype_kind(client.devtype)
        dev.info.extra["is_locked"] = client.is_locked

        if client.resolved_model == C.MODEL_AC:
            if payload.get("state") is not None:
                dev.meta["state"] = payload["state"]
            prop_values, _events = self._ac_converter.decode(payload, device=dev.info)
        else:
            if payload.get("plug") is not None:
                dev.meta["state"] = payload["plug"]
            prop_values, _events = self._plug_converter.decode(payload, device=dev.info)

        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values}
        self._apply_reported(dev, reported)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: BroadlinkLanClient = dev.meta["client"]
        if client.resolved_model == C.MODEL_AC:
            current_state = dev.meta.get("state")
            if not isinstance(current_state, P.AuxHvacState):
                current_state = await client.get_ac_state()
                dev.meta["state"] = current_state
            next_state = self._ac_converter.encode_set(
                dev.info.did,
                items,
                device=dev.info,
                current_state=current_state,
            )
            t0 = self._clock()
            applied = await client.set_ac_state(next_state)
            rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
            self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
            dev.meta["state"] = applied
            prop_values, _ = self._ac_converter.decode(applied, device=dev.info)
            self._apply_reported(
                dev,
                {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values},
            )
            return {(pv.key.siid, pv.key.piid): 0 for pv in items}

        cmd = self._plug_converter.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        plug = await client.set_power(bool(cmd["power"]))
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        dev.meta["state"] = plug
        prop_values, _ = self._plug_converter.decode(plug, device=dev.info)
        self._apply_reported(
            dev,
            {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values},
        )
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return diagnostics summary for all configured Broadlink / AUX devices."""
        devices = []
        for dev in self._devices.values():
            cfg: BroadlinkConfig = dev.meta["config"]
            client: BroadlinkLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "devtype": hex(client.devtype),
                    "kind": P.devtype_kind(client.devtype),
                    "model": dev.info.model,
                    "authenticated": client.authenticated,
                    "is_locked": client.is_locked,
                    "online": dev.online,
                }
            )
        return {"devices": devices}
