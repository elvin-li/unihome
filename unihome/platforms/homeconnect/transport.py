"""UniHome LAN WebSocket transport for Home Connect appliances."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
import contextlib
import time
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropValue, TransportKind
from unihome.net.engine import record_connected
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.transports.base import NotSupported, TransportError

from . import converter as C
from .client import HomeConnectConfig, HomeConnectLanClient


class HomeConnectTransport(BaseLanPlatformTransport):
    """Persistent WebSocket TLS-PSK/AES transport for Bosch / Siemens Home Connect appliances."""

    kind = TransportKind.MIIO_LAN
    platform_name = "homeconnect"

    def __init__(
        self,
        bus: EventBus,
        configs: HomeConnectConfig | Sequence[HomeConnectConfig],
        *,
        spec_loader: Any = None,
        ws_connect: Callable[..., Awaitable[Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = [configs] if isinstance(configs, HomeConnectConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"homeconnect:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "homeconnect:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 8.0,
            poll_interval=first.poll_interval if first is not None else 120.0,
            clock=clock,
        )
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        for cfg in cfg_list:
            did = C.make_did(cfg.ha_id or cfg.mac or cfg.host)
            dev_progs = [
                {"value": str(meta["name"]), "description": str(meta["name"]).rsplit(".", 1)[-1]}
                for meta in cfg.features.values()
                if isinstance(meta, dict) and meta.get("kind") == "program" and meta.get("name")
            ] if isinstance(cfg.features, dict) and cfg.features else []
            if dev_progs:
                slug = "".join(ch for ch in (cfg.vib or did.split(":", 1)[-1]).lower() if ch.isalnum() or ch == "-") or "hc"
                dev_urn = f"urn:miot-spec-v2:device:dishwasher:0000A034:bsh-hc-{slug}:1"
            else:
                dev_urn = C.URN
            info = C.device_info(
                did,
                host=cfg.host,
                ha_id=cfg.ha_id,
                mac=cfg.mac,
                name=cfg.name,
                brand=cfg.brand,
                appliance_type=cfg.appliance_type,
                vib=cfg.vib,
                urn=dev_urn,
            )
            conv = C.HomeConnectConverter(cfg.features)
            dev_ref: dict[str, ManagedLanDevice] = {}

            async def _on_vals(rows: list[dict[str, Any]], _conv: C.HomeConnectConverter = conv, _ref: dict[str, ManagedLanDevice] = dev_ref) -> None:
                mdev = _ref.get("dev")
                if mdev is None:
                    return
                pvs, _ = _conv.decode(rows, device=mdev.info)
                if pvs:
                    self._apply_reported(mdev, {(pv.key.siid, pv.key.piid): pv.value for pv in pvs})

            def _on_disc(_ref: dict[str, ManagedLanDevice] = dev_ref) -> None:
                mdev = _ref.get("dev")
                if mdev is not None and self._started:
                    self._set_online(mdev, False)

            client = HomeConnectLanClient(
                cfg,
                on_values=_on_vals,
                on_disconnect=_on_disc,
                ws_connect=ws_connect,
            )
            if dev_progs:
                spec_doc = C.build_spec_doc(model=info.model, urn=dev_urn, programs=dev_progs)
                self._register_spec(dev_urn, spec_doc, info.model)
            else:
                self._register_spec(C.URN, C.SPEC_DOC, info.model)
                prime = getattr(self._spec_loader, "prime", None)
                if callable(prime):
                    prime(C.URN, C.SPEC_DOC, model=info.model)
            mdev = self._register_device(
                info,
                meta={"client": client, "config": cfg, "converter": conv},
            )
            dev_ref["dev"] = mdev

    async def start(self) -> None:
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: HomeConnectLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()

    async def _ensure_connected(self, dev: ManagedLanDevice) -> list[dict[str, Any]]:
        client: HomeConnectLanClient = dev.meta["client"]
        conv: C.HomeConnectConverter = dev.meta["converter"]
        vals = await client.connect()
        if isinstance(dev.info.extra, dict) and isinstance(client.device_info, dict):
            iz_ha = str(client.device_info.get("haId") or "").strip()
            iz_vib = str(client.device_info.get("vib") or "").strip()
            if iz_ha and not dev.info.extra.get("ha_id"):
                dev.info.extra["ha_id"] = iz_ha
            if iz_vib and not dev.info.extra.get("vib"):
                dev.info.extra["vib"] = iz_vib
        if vals:
            pvs, _ = conv.decode(vals, device=dev.info)
            reported = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
            self._apply_reported(dev, reported)
        self._set_online(dev, True)
        record_connected(self.health, clock=self._clock)
        return vals

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: HomeConnectLanClient = dev.meta["client"]
        ping_tmo = min(3.0, max(1.0, dev.meta["config"].timeout))
        if client.connected:
            idle_s = client.idle_seconds
            if idle_s < max(10.0, self._poll_interval * 0.85):
                self._set_online(dev, True)
                record_connected(self.health, clock=self._clock)
                return
            rtt_ms = await client.ping(timeout=ping_tmo, warm_probe=False)
            if not (idle_s >= 0.8 and rtt_ms >= 40.0 and self.health.rtt_ms_ewma is not None):
                self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
            self._set_online(dev, True)
            record_connected(self.health, clock=self._clock)
            return
        await self._ensure_connected(dev)
        with contextlib.suppress(Exception):
            rtt_ms = await client.ping(timeout=ping_tmo, warm_probe=False)
            self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

    async def ping(self, did: str | None = None) -> float:
        """Measure live WebSocket PING/PONG RTT for the connected appliance link."""
        if did is not None and did not in self._devices:
            raise NotSupported(f"{self.platform_name}: unknown device {did}")
        targets = (
            [self._devices[did]]
            if did is not None
            else [d for d in self._devices.values() if d.meta["client"].connected]
        )
        if not targets:
            raise TransportError(f"{self.platform_name} not connected")
        dev = targets[0]
        rtt_ms = await dev.meta["client"].ping(timeout=min(3.0, max(1.0, dev.meta["config"].timeout)))
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return float(self.health.rtt_ms_ewma if self.health.rtt_ms_ewma is not None else rtt_ms)

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        client: HomeConnectLanClient = dev.meta["client"]
        conv: C.HomeConnectConverter = dev.meta["converter"]
        if not client.connected:
            await self._ensure_connected(dev)
        steps = conv.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        for kind, uid, wire_val in steps:
            if kind == "select_program":
                await client.select_program(uid, wire_val)
            else:
                await client.set_value(uid, wire_val)
        if steps:
            wire_ms = max(0.0, (self._clock() - t0) * 1000.0)
            self._record_rtt(wire_ms, alpha=0.3, clock=self._clock)
            self._last_op_rtt_ms[dev.info.did] = wire_ms
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        dev = self._devices.get(call.did)
        if dev is None:
            raise NotSupported(f"{self.platform_name}: unknown device {call.did}")
        client: HomeConnectLanClient = dev.meta["client"]
        conv: C.HomeConnectConverter = dev.meta["converter"]
        step = conv.encode_action(call, device=dev.info)
        if step is None:
            raise NotSupported(f"{self.platform_name}: unknown action {call.siid}.{call.aiid}")
        if not client.connected:
            await self._ensure_connected(dev)
        kind, uid, arg = step
        t0 = self._clock()
        if kind == "start_program":
            await client.start_program(uid, arg)
        else:
            await client.run_command(uid, arg)
        wire_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(wire_ms, alpha=0.3, clock=self._clock)
        self._last_op_rtt_ms[dev.info.did] = wire_ms
        return {"ok": True}

    def snapshot(self) -> dict[str, Any]:
        devices = []
        for dev in self._devices.values():
            cfg: HomeConnectConfig = dev.meta["config"]
            client: HomeConnectLanClient = dev.meta["client"]
            devices.append({
                "did": dev.info.did,
                "host": cfg.host,
                "port": cfg.port,
                "tls": cfg.tls,
                "ha_id": cfg.ha_id,
                "has_key": bool(cfg.psk),
                "connected": client.connected,
                "online": dev.online,
            })
        return {"devices": devices}
