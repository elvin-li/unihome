"""UniHome local transport for Midea 0xAC/0xCC air conditioners and 0xFB HomLux BLE fan-lights."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropValue, TransportKind
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice, coerce_bool
from unihome.transports.base import NotSupported, TransportError

from . import converter as C
from . import protocol as P
from .client import MideaConfig, MideaLanClient, _decodes
from .homlux_ble import (
    HOMLUX_STALE_AFTER_S,
    HOMLUX_COMPANY_ID,
    MODEL_HOMLUX_FAN_LIGHT,
    SPEC_DOC_HOMLUX_FAN_LIGHT,
    URN_HOMLUX_FAN_LIGHT,
    HomluxBleFanLightController,
    homlux_state_to_props,
    is_homlux_toggle_cmd,
    midea_build_cmd,
    normalize_mac,
)

BleTxSender = Callable[[str, str], Awaitable[Any]]

# A HomLux device with no passive broadcast for this long is reported offline.
HOMLUX_OFFLINE_AFTER_S = HOMLUX_STALE_AFTER_S
# After transport start, a never-heard HomLux device stays available this long so
# a unit that only broadcasts on state change can still be commanded after a restart.
HOMLUX_STARTUP_GRACE_S = 300.0


def _tx_definitely_unsent(exc: BaseException) -> bool:
    """True when an ESPHome execute_service error proves the frame never left the node."""
    if isinstance(exc, (KeyError, ConnectionRefusedError)):
        return True
    return isinstance(exc, RuntimeError) and str(exc).startswith("esphome_node_disconnected")


class MideaTransport(BaseLanPlatformTransport):
    """Polled + 0.4s post-write readback LAN transport for Midea V2/V3 & HomLux BLE devices."""

    kind = TransportKind.MIIO_LAN
    platform_name = "midea"
    _close_on_offline = True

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
        ble_tx_sender: BleTxSender | None = None,
        esphome_manager: Any = None,
        ble_adapter: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = self._init_configs(
            bus,
            configs,
            MideaConfig,
            spec_loader=spec_loader,
            confirm_window=confirm_window,
            poll_interval=poll_interval,
            readback_delay=readback_delay,
            clock=clock,
        )
        self._ble_tx_sender = ble_tx_sender
        self._esphome_manager = esphome_manager
        self._ble_adapter = ble_adapter
        self._ble_unsub: Callable[[], None] | None = None
        self._homlux_by_mac: dict[str, ManagedLanDevice] = {}
        self._homlux_grace_until = clock() + HOMLUX_STARTUP_GRACE_S

        self._register_spec(C.URN_AC, C._build_spec_doc_ac, C.MODEL_AC)
        self._register_spec(C.URN_CC, C._build_spec_doc_cc, C.MODEL_CC)
        self._register_spec(URN_HOMLUX_FAN_LIGHT, lambda: SPEC_DOC_HOMLUX_FAN_LIGHT, MODEL_HOMLUX_FAN_LIGHT)

        for cfg in cfg_list:
            if int(cfg.device_type) == P.DeviceType.HOMLUX_BLE:
                raw_mac = cfg.mac or (f"{cfg.device_id:012X}" if cfg.device_id else cfg.host)
                norm_mac = normalize_mac(raw_mac)
                gateway_hint = cfg.ble_gateway or ("" if cfg.host.lower() in ("", "ble", "homlux") else cfg.host)
                ctrl = HomluxBleFanLightController(
                    mac=norm_mac,
                    name=cfg.name,
                    clock=clock,
                    tx_callback=lambda cmd_pair, gw=gateway_hint: self._dispatch_homlux_tx(cmd_pair, gw),
                )
                info = C.device_info(
                    cfg.device_id,
                    device_type=P.DeviceType.HOMLUX_BLE,
                    host=gateway_hint,
                    name=cfg.name,
                    sn=cfg.sn,
                    ssid=cfg.ssid,
                    version=1,
                    mac=norm_mac,
                )
                dev = self._register_device(
                    info,
                    meta={
                        "client": None,
                        "config": cfg,
                        "homlux": ctrl,
                        "gateway": gateway_hint,
                        "last_state": None,
                    },
                )
                self._homlux_by_mac[norm_mac] = dev
                continue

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
                mac=cfg.mac,
            )
            self._register_device(
                info,
                meta={"client": client, "config": cfg, "last_state": None},
            )

        if self._homlux_by_mac and ble_adapter is not None:
            add_listener = getattr(ble_adapter, "add_adv_listener", None)
            if callable(add_listener):
                self._ble_unsub = add_listener(self._on_ble_advertisement, relevant_only=True)

    def _mark_homlux_started(self) -> None:
        self._homlux_grace_until = self._clock() + HOMLUX_STARTUP_GRACE_S

    async def start(self) -> None:
        if not self._started:
            self._mark_homlux_started()
        await super().start()

    async def stop(self) -> None:
        if self._ble_unsub is not None:
            with contextlib.suppress(Exception):
                self._ble_unsub()
            self._ble_unsub = None
        await super().stop()

    def _on_ble_advertisement(self, adv: Any) -> None:
        mdata = getattr(adv, "manufacturer_data", None)
        if not isinstance(mdata, dict):
            return
        payload = mdata.get(HOMLUX_COMPANY_ID)
        if payload:
            self.ingest_homlux_adv(payload)

    def ingest_homlux_adv(self, raw_payload: bytes) -> bool:
        """Decode a passive ``0x06A8`` (``81 53 01``) HomLux broadcast and publish live props."""
        for dev in self._homlux_by_mac.values():
            ctrl: HomluxBleFanLightController | None = dev.meta.get("homlux")
            if ctrl is None:
                continue
            st = ctrl.apply_state_adv(raw_payload)
            if st is not None:
                dev.meta["last_state"] = st
                self._apply_reported(dev, homlux_state_to_props(ctrl))
                return True
        return False

    async def _dispatch_homlux_tx(self, cmd_pair: str, gateway_hint: str = "") -> None:
        if not cmd_pair:
            return
        if self._ble_tx_sender is not None:
            await self._ble_tx_sender(cmd_pair, gateway_hint)
            return
        mgr = self._esphome_manager
        exec_svc = getattr(mgr, "execute_service", None) if mgr is not None else None
        if not callable(exec_svc):
            raise TransportError("homlux_ble: no ESPHome BLE TX path")
        candidates: list[str] = []
        if gateway_hint:
            candidates.append(gateway_hint)
        nodes_attr = getattr(mgr, "_nodes", None) or getattr(mgr, "nodes", None)
        if isinstance(nodes_attr, dict):
            for nid in nodes_attr:
                if nid not in candidates:
                    candidates.append(nid)
        toggle = is_homlux_toggle_cmd(cmd_pair)
        # On-demand managers connect inside execute_service, so a connect failure there
        # looks like an uncertain send. Connect first so toggles can fail over safely.
        pre_connect = getattr(mgr, "connect", None) if toggle and not getattr(mgr, "persistent", True) else None
        is_conn = getattr(mgr, "is_connected", None)
        for nid in candidates:
            if callable(pre_connect) and callable(is_conn) and not is_conn(nid):
                try:
                    await pre_connect(nid)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue  # Failed before any frame was sent.
                if not is_conn(nid):
                    continue
            try:
                if await exec_svc(nid, "send_raw_hex", {"hex_data": cmd_pair}):
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if toggle and not _tx_definitely_unsent(exc):
                    # The node may already have broadcast it; a second node would flip it back.
                    raise TransportError(f"homlux_ble: toggle TX via {nid} uncertain: {exc!r}") from exc
        raise TransportError("homlux_ble: no ESPHome node accepted the BLE TX")

    def _should_schedule_readback(self, dev: ManagedLanDevice) -> bool:
        if dev.meta.get("homlux") is not None:
            return False
        return super()._should_schedule_readback(dev)

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        ctrl: HomluxBleFanLightController | None = dev.meta.get("homlux")
        if ctrl is not None:
            if not ctrl.is_live(HOMLUX_OFFLINE_AFTER_S):
                # Before the first broadcast, keep the device available during the
                # startup grace window, without publishing controller defaults.
                in_grace = not ctrl.ever_seen and self._clock() < self._homlux_grace_until
                self._set_online(dev, in_grace)
                return
            self._apply_reported(dev, ctrl.to_miot_props())
            return

        client: MideaLanClient = dev.meta["client"]
        t0 = self._clock()
        state = await client.query_state()
        self._record_rtt_since(t0)

        dev.meta["last_state"] = state
        if isinstance(state, P.CCState):
            dev.info.extra["is_fe"] = state.is_fe_format
            reported = C.cc_state_to_props(state)
        else:
            reported = C.ac_state_to_props(state)
        self._apply_reported(dev, reported)

    async def _write_homlux_props(
        self,
        ctrl: HomluxBleFanLightController,
        updates: dict[tuple[int, int], Any],
    ) -> None:
        if (3, 1) in updates and not coerce_bool(updates[(3, 1)]):
            await ctrl.set_light_on(False)
        else:
            if (3, 1) in updates and coerce_bool(updates[(3, 1)]):
                await ctrl.set_light_on(True)
            if (3, 2) in updates:
                if not ctrl.light_on:
                    await ctrl.set_light_on(True)
                await ctrl.set_brightness(int(updates[(3, 2)]))
            if (3, 3) in updates:
                if not ctrl.light_on:
                    await ctrl.set_light_on(True)
                await ctrl.set_color_temp(int(updates[(3, 3)]))
            if (3, 4) in updates:
                await ctrl.set_scene(updates[(3, 4)])

        if (2, 1) in updates and not coerce_bool(updates[(2, 1)]):
            await ctrl.set_fan_on(False)
        else:
            if (2, 2) in updates:
                await ctrl.set_fan_speed(int(updates[(2, 2)]))
            elif (2, 1) in updates and coerce_bool(updates[(2, 1)]):
                await ctrl.set_fan_on(True)
        if (2, 3) in updates:
            await ctrl.set_fan_nature(int(updates[(2, 3)]) == 1)
        if (2, 4) in updates:
            await ctrl.set_fan_reverse(coerce_bool(updates[(2, 4)]))
        if (2, 5) in updates:
            await ctrl.set_fan_delay_hours(int(updates[(2, 5)]))

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        updates = {(pv.key.siid, pv.key.piid): pv.value for pv in items}
        ctrl: HomluxBleFanLightController | None = dev.meta.get("homlux")
        if ctrl is not None:
            t0 = self._clock()
            await self._write_homlux_props(ctrl, updates)
            self._record_rtt_since(t0)
            if ctrl.is_live(HOMLUX_OFFLINE_AFTER_S):
                self._apply_reported(dev, ctrl.to_miot_props())
            return {(pv.key.siid, pv.key.piid): 0 for pv in items}

        client: MideaLanClient = dev.meta["client"]
        last_state = dev.meta.get("last_state")
        requires_baseline = not (
            client.device_type == P.DeviceType.COMMERCIAL_AC and bool(client.is_fe_format)
        )
        if last_state is None and not dev.values:
            if requires_baseline:
                last_state = await client.query_state()
                dev.meta["last_state"] = last_state
            else:
                with contextlib.suppress(Exception):
                    last_state = await client.query_state()
                    dev.meta["last_state"] = last_state

        base = last_state if last_state is not None else dev.values

        if client.device_type == P.DeviceType.COMMERCIAL_AC:
            is_fe = bool(client.is_fe_format)
            frame = C.encode_cc_set(updates, current=base, is_fe=is_fe)
            expect = _decodes(P.decode_cc_state)
        else:
            frame = C.encode_ac_set(updates, current=base)
            expect = _decodes(P.decode_ac_state)

        t0 = self._clock()
        responses = await client.send_frame(frame, expect=expect)
        self._record_rtt_since(t0)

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

        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        dev = self._devices.get(call.did)
        ctrl: HomluxBleFanLightController | None = dev.meta.get("homlux") if dev is not None else None
        if ctrl is not None and (call.siid, call.aiid) == (4, 1):
            pair_cmd = midea_build_cmd(ctrl.normalized_mac, (0x01,), 1, 2)
            await ctrl._send(pair_cmd)
            return {"code": 0, "out": []}
        raise NotSupported(f"{self.platform_name}: no action {call.siid}.{call.aiid}")

    def snapshot(self) -> dict[str, Any]:
        """Return redacted diagnostics summary for the transport."""
        def _extra(dev: ManagedLanDevice, cfg: MideaConfig, client: MideaLanClient | None) -> dict[str, Any]:
            ctrl: HomluxBleFanLightController | None = dev.meta.get("homlux")
            if ctrl is not None:
                return {
                    "device_id": cfg.device_id,
                    "device_type": int(cfg.device_type),
                    "mac": ctrl.normalized_mac,
                    "protocol": "homlux_ble",
                    "ever_seen": ctrl.ever_seen,
                }
            assert client is not None
            return {
                "device_id": cfg.device_id,
                "device_type": cfg.device_type,
                "version": client.version,
                "has_token": bool(cfg.token),
                "has_key": bool(cfg.key),
                "is_fe": client.is_fe_format,
            }

        return self._snapshot_devices(_extra)
