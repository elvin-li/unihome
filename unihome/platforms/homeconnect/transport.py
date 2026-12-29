"""UniHome LAN WebSocket transport for Home Connect appliances."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
import contextlib
import random
import time
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropValue, TransportKind
from unihome.net.backoff import Backoff
from unihome.net.engine import record_connected
from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
from unihome.transports.base import NotSupported, TransportError

from . import converter as C
from .client import HomeConnectConfig, HomeConnectLanClient

# First reconnect after a WebSocket drop (doubles per consecutive short-lived session, capped at
# the poll interval); a session that lasted this long counts as stable and resets the streak.
_DISC_RETRY_MIN_S = 3.0
_DISC_STABLE_S = 60.0
_JITTER_SPREAD = 0.4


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
        cfg_list = self._init_configs(
            bus,
            configs,
            HomeConnectConfig,
            spec_loader=spec_loader,
            default_confirm=8.0,
            default_poll=120.0,
            clock=clock,
        )
        self._reconnect_rng: Callable[[], float] = random.random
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
            if cfg.features:
                cfg.features = {}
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
                    self._schedule_reconnect(mdev)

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
                prime = getattr(self._spec_loader, "prime", None)
                if callable(prime):
                    prime(C.URN, C.SPEC_DOC, model=info.model)
            mdev = self._register_device(
                info,
                meta={"client": client, "config": cfg, "converter": conv},
            )
            dev_ref["dev"] = mdev

    def _schedule_reconnect(self, dev: ManagedLanDevice) -> None:
        """Pull the next poll in to a short, jittered delay and wake the poller after a WS drop."""
        now = self._clock()
        up_at = dev.meta.get("hc_up_at")
        streak = int(dev.meta.get("hc_disc_streak", 0))
        if up_at is not None and now - float(up_at) >= _DISC_STABLE_S:
            streak = 0
        cap = max(_DISC_RETRY_MIN_S, self._poll_interval)
        bo = Backoff(_DISC_RETRY_MIN_S, cap, jitter="spread", spread=_JITTER_SPREAD, rng=self._reconnect_rng)
        retry_at = now + min(cap, bo.delay(streak))
        dev.meta["hc_disc_streak"] = streak + 1
        dev.meta["hc_retry_at"] = retry_at
        if dev.next_poll_at > retry_at or dev.next_poll_at <= now:
            dev.next_poll_at = retry_at
        self._wake_poller()

    async def _poll_one(
        self, dev: ManagedLanDevice, sem: Any = None, *, force: bool = False
    ) -> None:
        streak = dev.fail_streak
        await super()._poll_one(dev, sem, force=force)
        if dev.fail_streak > streak:
            # Same doubling and cap as the base class, with jitter so appliances that dropped
            # together do not retry in lockstep.
            base = max(0.5, self._poll_interval)
            cap = max(base * 6.0, self._max_idle_poll, min(120.0, base * 30.0))
            bo = Backoff(base, cap, jitter="spread", spread=_JITTER_SPREAD / 2, rng=self._reconnect_rng)
            dev.next_poll_at = self._clock() + min(cap, bo.delay(dev.fail_streak - 1))
            return
        retry_at = dev.meta.get("hc_retry_at")
        if retry_at is not None and not dev.meta["client"].connected and dev.next_poll_at > retry_at:
            # The link dropped while this poll ran; keep the fast reconnect it asked for.
            dev.next_poll_at = retry_at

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
        dev.meta["hc_up_at"] = self._clock()
        dev.meta.pop("hc_retry_at", None)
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
            self._last_op_rtt_ms[dev.info.did] = self._record_rtt_since(t0)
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
        self._last_op_rtt_ms[dev.info.did] = self._record_rtt_since(t0)
        return {"ok": True}

    def _set_online(self, dev: ManagedLanDevice, online: bool) -> None:
        was_online = dev.online
        super()._set_online(dev, online)
        b = bool(online)
        if was_online is not online or dev.values.get(C.CONNECTIVITY) is not b:
            dev.values[C.CONNECTIVITY] = b
            self._publish_prop(dev.info.did, C.CONNECTIVITY, b)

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
