"""UniHome persistent TCP + push transport for Yeelight Wi-Fi lights."""
from __future__ import annotations

import contextlib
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
        cfg_list = [configs] if isinstance(configs, YeelightConfig) else list(configs)
        first = cfg_list[0] if cfg_list else None
        instance_id = (
            f"yeelight:{first.host}:{first.port}"
            if len(cfg_list) == 1 and first is not None
            else "yeelight:lan"
        )
        super().__init__(
            bus,
            instance_id=instance_id,
            spec_loader=spec_loader,
            confirm_window=first.confirm_window if first is not None else 6.0,
            poll_interval=first.poll_interval if first is not None else 6.0,
            clock=clock,
        )
        self._converter = C.YeelightConverter()
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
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
            dev_ref: dict[str, ManagedLanDevice] = {}

            def _on_props(
                params: Mapping[str, Any],
                _ref: dict[str, ManagedLanDevice] = dev_ref,
            ) -> None:
                mdev = _ref.get("dev")
                if mdev is None:
                    return
                pvs, _ = self._converter.decode(params, device=mdev.info)
                if pvs:
                    self._apply_reported(
                        mdev, {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
                    )

            def _on_disconnect(_ref: dict[str, ManagedLanDevice] = dev_ref) -> None:
                mdev = _ref.get("dev")
                if mdev is not None and self._started:
                    self._set_online(mdev, False)

            client = YeelightLanClient(
                cfg,
                on_props=_on_props,
                on_disconnect=_on_disconnect,
                open_connection=open_connection,
            )
            mdev = self._register_device(info, meta={"client": client, "config": cfg})
            dev_ref["dev"] = mdev

    async def start(self) -> None:
        self._register_spec(C.URN, C.SPEC_DOC, C.MODEL)
        await super().start()

    async def stop(self) -> None:
        await super().stop()
        for dev in self._devices.values():
            client: YeelightLanClient = dev.meta["client"]
            with contextlib.suppress(Exception):
                await client.close()

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        client: YeelightLanClient = dev.meta["client"]
        cfg: YeelightConfig = dev.meta["config"]
        t0 = self._clock()
        props = await client.get_prop()
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)

        raw_name = str(props.get("name") or "").strip()
        if raw_name and not cfg.name:
            dev.info.name = raw_name

        pvs, _ = self._converter.decode(props, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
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
        rtt_ms = max(0.0, (self._clock() - t0) * 1000.0)
        self._record_rtt(rtt_ms, alpha=0.3, clock=self._clock)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        devices = []
        for dev in self._devices.values():
            cfg: YeelightConfig = dev.meta["config"]
            client: YeelightLanClient = dev.meta["client"]
            devices.append(
                {
                    "did": dev.info.did,
                    "host": cfg.host,
                    "port": cfg.port,
                    "device_id": cfg.device_id,
                    "connected": client.connected,
                    "online": dev.online,
                }
            )
        return {"devices": devices}
