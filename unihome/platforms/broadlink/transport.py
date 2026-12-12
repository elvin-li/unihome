"""UniHome transport for Broadlink / AUX local LAN devices (UDP port 80)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice

from . import converter as C
from . import protocol as P
from .client import BroadlinkConfig, BroadlinkLanClient


class BroadlinkTransport(BaseLanPlatformTransport):
    """Polled + optimistic-pending LAN transport for AUX / Broadlink AC & Smart Plugs."""

    kind = TransportKind.MIIO_LAN
    platform_name = "broadlink"
    _close_on_offline = True

    def __init__(
        self,
        bus: EventBus,
        configs: BroadlinkConfig | Sequence[BroadlinkConfig],
        *,
        spec_loader: Any = None,
        clock: Callable[[], float] = time.monotonic,
        create_endpoint: Callable[..., Any] | None = None,
    ) -> None:
        cfg_list = self._init_configs(bus, configs, BroadlinkConfig, spec_loader=spec_loader, clock=clock)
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

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: BroadlinkLanClient = dev.meta["client"]
        cfg: BroadlinkConfig = dev.meta["config"]
        t0 = self._clock()
        if not client.mac:
            await client.hello()
        payload = await client.refresh()
        self._record_rtt_since(t0)

        self._update_dev_mac(dev, client.mac)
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
            self._record_rtt_since(t0)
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
        self._record_rtt_since(t0)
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
