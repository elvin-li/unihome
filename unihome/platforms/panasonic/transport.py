"""UniHome transports, LAN discovery, and probing for Panasonic (Local + China Cloud)."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
import contextlib
from dataclasses import dataclass, field
import time
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.engine import finish_cleanup
from unihome.platforms._lan_common import (
    CODE_NO_DATA,
    CODE_TIMEOUT,
    BaseLanPlatformTransport,
    ManagedLanDevice,
    coerce_finite_float,
    register_platform_spec,
)
from unihome.transports.base import NotSupported, Transport, TransportError

from .china_cloud import PanasonicChinaSession
from .china_protocols import (
    DEVICE_SUBTYPE_AUTO,
    DEVICE_SUBTYPE_UNSUPPORTED,
    detect_device_subtype,
    extract_device_category,
    model_for_china_subtype,
    resolve_protocol,
)
from .converter import (
    CONVERTERS,
    MODEL_AC_LAN,
    URN_BY_MODEL,
    PanasonicConverter,
    device_info,
    make_did,
    spec_doc_for,
)
from .echonet import (
    ECHONET_PORT,
    EchonetClient,
    EchonetDiscoveryInfo,
    async_discover_echonet,
    encode_eoj_command,
    model_for_eoj,
)
from .taiseia import (
    TAISEIA_PORT,
    TaiseiaClient,
    TaiseiaDiscoveryInfo,
    async_discover_taiseia,
    encode_taiseia_commands,
    model_for_type_id,
)

# China cloud status lags commands by several seconds; a polled value that
# disagrees with a just-sent command is treated as stale for this long.
COMMAND_CONFIRM_WINDOW_S = 20.0
# Cloud devices are marked offline once the account session has been
# unresolvable (signed out / token invalid) for this long.
SESSION_OFFLINE_GRACE_S = 120.0
# Per-prop code for a value the ECHONET encoder cannot represent (not sent).
CODE_UNENCODABLE = -4005


@dataclass(frozen=True, slots=True)
class PanasonicDiscoveryInfo:
    """Unified discovery record across ECHONET Lite and TaiSEIA 101 LAN protocols."""

    host: str
    port: int
    protocol: str
    mac: str
    device_id: str
    model: str
    name: str
    eoj: tuple[int, int, int] | None = None
    type_id: int | None = None


@dataclass(slots=True)
class PanasonicLanConfig:
    """Configuration for one overseas local Panasonic device."""

    host: str
    port: int | None = None
    protocol: str = "auto"  # auto | echonet | taiseia
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    eoj: tuple[int, int, int] | None = None
    type_id: int | None = None
    timeout: float = 3.0
    poll_interval: float = 5.0
    confirm_window: float = 6.0


@dataclass(slots=True)
class PanasonicCloudDeviceConfig:
    """Configuration for one Mainland China Panasonic cloud device."""

    device_id: str
    name: str = ""
    subtype: str = DEVICE_SUBTYPE_AUTO
    dev_sub_type_id: str = ""
    model: str = ""
    token: str = ""


def _coerce_eoj(raw: Any) -> tuple[int, int, int] | None:
    if isinstance(raw, (tuple, list)) and len(raw) == 3:
        return (int(raw[0]) & 0xFF, int(raw[1]) & 0xFF, int(raw[2]) & 0xFF)
    if isinstance(raw, str) and len(raw.strip()) == 6:
        try:
            b = bytes.fromhex(raw.strip())
            return (b[0], b[1], b[2])
        except ValueError:
            return None
    return None


async def async_discover_panasonic(
    *,
    timeout: float = 1.6,
    hosts: Iterable[str] = (),
    echonet_fn: Callable[..., Awaitable[list[EchonetDiscoveryInfo]]] | None = None,
    taiseia_fn: Callable[..., Awaitable[list[TaiseiaDiscoveryInfo]]] | None = None,
) -> list[PanasonicDiscoveryInfo]:
    """Concurrently discover overseas Panasonic units via ECHONET Lite and TaiSEIA 101."""
    echo_call = (
        echonet_fn()
        if echonet_fn is not None
        else async_discover_echonet(timeout=min(timeout, 1.5), hosts=hosts)
    )
    tai_call = (
        taiseia_fn()
        if taiseia_fn is not None
        else async_discover_taiseia(timeout=min(timeout, 1.5))
    )
    echo_res, tai_res = await asyncio.gather(echo_call, tai_call, return_exceptions=True)

    found: dict[tuple[str, str, str], PanasonicDiscoveryInfo] = {}
    if isinstance(echo_res, list):
        for item in echo_res:
            did = item.uid or item.host
            rec = PanasonicDiscoveryInfo(
                host=item.host,
                port=int(item.port or ECHONET_PORT),
                protocol="echonet",
                mac="",
                device_id=did,
                model=item.model,
                name=item.name,
                eoj=item.primary_eoj,
            )
            found[(rec.host, rec.protocol, rec.device_id)] = rec
    if isinstance(tai_res, list):
        for item in tai_res:
            did = item.device_id or item.mac or item.host
            rec = PanasonicDiscoveryInfo(
                host=item.host,
                port=int(item.port or TAISEIA_PORT),
                protocol="taiseia",
                mac=item.mac,
                device_id=did,
                model=item.model,
                name=item.name,
                type_id=item.type_id,
            )
            found[(rec.host, rec.protocol, rec.device_id)] = rec
    return sorted(found.values(), key=lambda d: (d.host, d.protocol, d.device_id))


async def probe_panasonic_lan(
    host: str,
    *,
    port: int | None = None,
    protocol: str = "auto",
    timeout: float = 2.5,
    eoj: tuple[int, int, int] | None = None,
    type_id: int | None = None,
    create_datagram_endpoint: Callable[..., Any] | None = None,
    open_connection: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Actively probe one Panasonic LAN host over ECHONET Lite and/or TaiSEIA 101."""
    clean_host = str(host or "").strip()
    if not clean_host:
        raise ValueError("host is required")
    proto = str(protocol or "auto").strip().lower()
    if proto == "auto" and port == TAISEIA_PORT:
        order = ("taiseia", "echonet")
    elif proto in ("echonet", "taiseia"):
        order = (proto,)
    else:
        order = ("echonet", "taiseia")

    last_err = ""
    for candidate in order:
        t0 = time.monotonic()
        if candidate == "echonet":
            ep = int(port or ECHONET_PORT)
            cli = EchonetClient(
                clean_host,
                ep,
                timeout=timeout,
                eoj=eoj or (0x01, 0x30, 0x01),
                create_datagram_endpoint=create_datagram_endpoint,
            )
            try:
                info = await cli.probe()
                return {
                    "reachable": True,
                    "protocol": "echonet",
                    "host": clean_host,
                    "port": ep,
                    "mac": "",
                    "device_id": info.uid,
                    "model": info.model,
                    "name": info.name,
                    "eoj": list(info.primary_eoj),
                    "manufacturer_code": info.manufacturer_code,
                    "rtt_ms": round((time.monotonic() - t0) * 1000.0, 1),
                }
            except Exception as exc:
                last_err = str(exc) or type(exc).__name__
        else:
            tp = int(port if (port and port != ECHONET_PORT) else TAISEIA_PORT)
            cli_t = TaiseiaClient(
                clean_host,
                tp,
                timeout=timeout,
                type_id=type_id,
                open_connection=open_connection,
            )
            try:
                info_t = await cli_t.probe()
                return {
                    "reachable": True,
                    "protocol": "taiseia",
                    "host": clean_host,
                    "port": tp,
                    "mac": info_t.mac,
                    "device_id": info_t.device_id,
                    "model": info_t.model,
                    "name": info_t.name,
                    "type_id": info_t.type_id,
                    "sw_version": info_t.sw_version,
                    "rtt_ms": round((time.monotonic() - t0) * 1000.0, 1),
                }
            except Exception as exc:
                last_err = str(exc) or type(exc).__name__

    return {
        "reachable": False,
        "protocol": proto,
        "host": clean_host,
        "port": int(port or (TAISEIA_PORT if proto == "taiseia" else ECHONET_PORT)),
        "error": last_err or "probe failed",
    }


class PanasonicLanTransport(BaseLanPlatformTransport):
    """UniHome local LAN transport supporting ECHONET Lite UDP 3610 and TaiSEIA 101 TCP 57223."""

    kind = TransportKind.MIIO_LAN
    platform_name = "panasonic"

    def __init__(
        self,
        bus: EventBus,
        configs: PanasonicLanConfig | Sequence[PanasonicLanConfig],
        *,
        spec_loader: Any = None,
        create_datagram_endpoint: Callable[..., Any] | None = None,
        open_connection: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg_list = self._init_configs(
            bus,
            configs,
            PanasonicLanConfig,
            spec_loader=spec_loader,
            default_poll=5.0,
            clock=clock,
        )
        self._endpoint_factory = create_datagram_endpoint
        self._open_connection = open_connection
        for cfg in cfg_list:
            proto = str(cfg.protocol or "auto").strip().lower()
            if proto == "auto" and cfg.port == TAISEIA_PORT:
                proto = "taiseia"
            elif proto == "auto" and cfg.eoj is not None:
                proto = "echonet"
            init_model = cfg.model or (
                model_for_type_id(cfg.type_id)[0]
                if proto == "taiseia"
                else model_for_eoj(cfg.eoj)[0]
            )
            self._ensure_model_spec(init_model)
            did = make_did(cfg.device_id or cfg.mac or cfg.host)
            info = device_info(
                did,
                host=cfg.host,
                mac=cfg.mac,
                name=cfg.name or f"Panasonic ({cfg.host})",
                model=init_model,
                transport_kind=TransportKind.MIIO_LAN,
                extra={"protocol": proto},
            )
            client = self._build_client(cfg, proto)
            self._register_device(
                info,
                meta={
                    "config": cfg,
                    "protocol": proto,
                    "client": client,
                    "converter": CONVERTERS.get(init_model, PanasonicConverter(init_model)),
                },
            )

    def _ensure_model_spec(self, model: str) -> None:
        urn = URN_BY_MODEL.get(model, URN_BY_MODEL[MODEL_AC_LAN])
        register_platform_spec(self._spec_loader, urn, lambda: spec_doc_for(model), model)

    def _build_client(self, cfg: PanasonicLanConfig, proto: str) -> EchonetClient | TaiseiaClient | None:
        if proto == "taiseia":
            return TaiseiaClient(
                cfg.host,
                int(cfg.port or TAISEIA_PORT),
                timeout=cfg.timeout,
                type_id=cfg.type_id,
                open_connection=self._open_connection,
            )
        if proto == "echonet":
            return EchonetClient(
                cfg.host,
                int(cfg.port or ECHONET_PORT),
                timeout=cfg.timeout,
                eoj=_coerce_eoj(cfg.eoj) or (0x01, 0x30, 0x01),
                create_datagram_endpoint=self._endpoint_factory,
            )
        return None

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        cfg: PanasonicLanConfig = dev.meta["config"]
        t0 = self._clock()
        if dev.meta["client"] is None:
            res = await probe_panasonic_lan(
                cfg.host,
                port=cfg.port,
                protocol="auto",
                timeout=cfg.timeout,
                eoj=cfg.eoj,
                type_id=cfg.type_id,
                create_datagram_endpoint=self._endpoint_factory,
                open_connection=self._open_connection,
            )
            if not res.get("reachable"):
                raise ConnectionError(str(res.get("error") or "Panasonic LAN probe failed"))
            detected_proto = str(res["protocol"])
            dev.meta["protocol"] = detected_proto
            dev.meta["client"] = self._build_client(
                PanasonicLanConfig(
                    host=cfg.host,
                    port=int(res["port"]),
                    protocol=detected_proto,
                    eoj=_coerce_eoj(res.get("eoj")),
                    type_id=res.get("type_id"),
                    timeout=cfg.timeout,
                ),
                detected_proto,
            )
            if res.get("mac"):
                self._update_dev_mac(dev, str(res["mac"]))
            if res.get("model"):
                self._switch_device_model(dev, str(res["model"]))

        client = dev.meta["client"]
        state = await client.get_state()
        self._record_rtt_since(t0)

        if isinstance(client, EchonetClient):
            detected_model = model_for_eoj(client.eoj)[0]
            if not cfg.model and dev.info.model != detected_model:
                self._switch_device_model(dev, detected_model)
        elif isinstance(client, TaiseiaClient):
            detected_model = model_for_type_id(client.type_id)[0]
            if not cfg.model and dev.info.model != detected_model:
                self._switch_device_model(dev, detected_model)

        conv: PanasonicConverter = dev.meta["converter"]
        prop_values, _ = conv.decode(state, device=dev.info)
        reported = {(pv.key.siid, pv.key.piid): pv.value for pv in prop_values}
        self._apply_reported(dev, reported)

    def _switch_device_model(self, dev: ManagedLanDevice, new_model: str) -> None:
        new_urn = URN_BY_MODEL.get(new_model, URN_BY_MODEL[MODEL_AC_LAN])
        if dev.info.model == new_model and dev.info.urn == new_urn:
            return
        dev.info.model = new_model
        dev.info.urn = new_urn
        dev.meta["converter"] = CONVERTERS.get(new_model, PanasonicConverter(new_model))
        self._ensure_model_spec(new_model)
        if self._started:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devices.values()], origin=self),
            )

    async def _write_props(
        self,
        dev: ManagedLanDevice,
        items: list[PropValue],
    ) -> dict[tuple[int, int], int | None]:
        if dev.meta["client"] is None:
            await self._poll_device(dev)
        client = dev.meta["client"]
        conv: PanasonicConverter = dev.meta["converter"]
        changes = conv.encode_set(dev.info.did, items, device=dev.info)
        t0 = self._clock()
        if isinstance(client, EchonetClient):
            pairs = encode_eoj_command(client.eoj, changes)
            dropped = {k for k in changes if not encode_eoj_command(client.eoj, {k: changes[k]})}
            if pairs:
                ok = await client.set_properties(pairs)
                if not ok:
                    raise TransportError(f"ECHONET write rejected by {dev.info.did}")
            item_keys_by_pv = [set(conv.encode_set(dev.info.did, [pv], device=dev.info)) for pv in items]
            if dropped or any(not keys for keys in item_keys_by_pv):
                # Report items the encoder skipped (no mapping for this model, or a
                # value it cannot represent) as failed so the optimistic value is
                # rolled back instead of sticking with nothing sent.
                self._record_rtt_since(t0)
                out: dict[tuple[int, int], int | None] = {}
                for pv, item_keys in zip(items, item_keys_by_pv, strict=True):
                    unsent = not pairs or not item_keys or item_keys <= dropped
                    out[(pv.key.siid, pv.key.piid)] = CODE_UNENCODABLE if unsent else 0
                return out
        elif isinstance(client, TaiseiaClient):
            tid = client.type_id or 1
            for sid, val in encode_taiseia_commands(tid, changes):
                await client.write_register(sid, val, type_id=tid)
        self._record_rtt_since(t0)
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}


@dataclass(slots=True)
class _ManagedCloudDev:
    cfg: PanasonicCloudDeviceConfig
    info: DeviceInfo
    subtype: str
    token: str
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    raw_state: dict[str, Any] = field(default_factory=dict)
    command_cache: dict[str, Any] = field(default_factory=dict)
    command_ts: dict[str, float] = field(default_factory=dict)
    online: bool | None = None


class PanasonicChinaCloudTransport(Transport):
    """Single-session polled cloud transport for Mainland China Panasonic appliances."""

    kind = TransportKind.CLOUD_HTTP

    def __init__(
        self,
        bus: EventBus,
        devices: Sequence[PanasonicCloudDeviceConfig],
        *,
        session_provider: Callable[[], Awaitable[tuple[PanasonicChinaSession, Mapping[str, str]] | None]] | None = None,
        session: PanasonicChinaSession | None = None,
        spec_loader: Any = None,
        poll_interval: float = 30.0,
    ) -> None:
        super().__init__(bus)
        self._session_provider = session_provider
        self._static_session = session
        self._spec_loader = spec_loader
        self._poll_interval = coerce_finite_float(poll_interval, 30.0, min_value=5.0, name="panasonic poll_interval")
        self._started = False
        self._poll_task: asyncio.Task[Any] | None = None
        self._devs: dict[str, _ManagedCloudDev] = {}
        self._clock: Callable[[], float] = time.monotonic
        self._session_fail_since: float | None = None

        for cfg in devices:
            cat = extract_device_category(cfg.device_id)
            sub = cfg.subtype or detect_device_subtype(cfg.device_id, {"devSubTypeId": cfg.dev_sub_type_id})
            model = cfg.model or model_for_china_subtype(sub, cat)
            did = make_did(cfg.device_id)
            self._ensure_spec(model)
            info = device_info(
                did,
                name=cfg.name or cfg.device_id,
                model=model,
                transport_kind=TransportKind.CLOUD_HTTP,
                extra={"subtype": sub, "dev_sub_type_id": cfg.dev_sub_type_id, "device_id": cfg.device_id},
            )
            self._devs[did] = _ManagedCloudDev(
                cfg=cfg,
                info=info,
                subtype=sub,
                token=cfg.token,
            )

    def _ensure_spec(self, model: str) -> None:
        urn = URN_BY_MODEL.get(model, URN_BY_MODEL["panasonic.ac.cloud"])
        register_platform_spec(self._spec_loader, urn, lambda: spec_doc_for(model), model)

    async def _resolve_session(self) -> tuple[PanasonicChinaSession, Mapping[str, str]]:
        if self._static_session is not None:
            return self._static_session, self._static_session.creds.device_tokens
        if self._session_provider is not None:
            res = await self._session_provider()
            if res is not None:
                return res
        raise TransportError("Panasonic Smart China account is not signed in")

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.health.state = "connecting"
        self.health.connected = False
        if self._devs:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devs.values()], origin=self),
            )
        self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())

    async def stop(self) -> None:
        self._started = False
        task, self._poll_task = self._poll_task, None
        for md in self._devs.values():
            md.online = None
        self.health.state = "disabled"
        self.health.connected = False
        if task is not None:
            task.cancel()
        sess = (
            self._static_session
            if self._static_session is not None and getattr(self._static_session, "_owns_session", False)
            else None
        )

        async def _teardown() -> None:
            try:
                if task is not None:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            finally:
                if sess is not None:
                    with contextlib.suppress(Exception):
                        await sess.close()

        await finish_cleanup(_teardown())

    async def _poll_loop(self) -> None:
        while self._started:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error(exc, disconnect=False)
            if not self._started:
                break
            await asyncio.sleep(self._poll_interval)

    async def poll_once(self) -> None:
        try:
            sess, tokens = await self._resolve_session()
        except Exception as exc:
            self._record_error(exc, disconnect=True)
            now = self._clock()
            if self._session_fail_since is None:
                self._session_fail_since = now
            elif now - self._session_fail_since >= SESSION_OFFLINE_GRACE_S:
                for md in self._devs.values():
                    if md.online:
                        self._set_dev_online(md, False)
            return
        self._session_fail_since = None

        any_ok = False
        for md in self._devs.values():
            if not self._started and self._poll_task is not None:
                break
            if md.subtype == DEVICE_SUBTYPE_UNSUPPORTED:
                continue
            tok = md.token or str(tokens.get(md.cfg.device_id) or "")
            if not tok:
                continue
            t0 = time.monotonic()
            try:
                proto = resolve_protocol(
                    md.cfg.device_id,
                    None if md.subtype == DEVICE_SUBTYPE_AUTO else md.subtype,
                    {"devSubTypeId": md.cfg.dev_sub_type_id},
                )
                raw = await sess.async_fetch_device_status(
                    md.cfg.device_id,
                    tok,
                    proto,
                    dev_sub_type_id=md.cfg.dev_sub_type_id,
                    device_name=md.info.name,
                )
                self._record_rtt((time.monotonic() - t0) * 1000.0)
                any_ok = True
                md.token = tok
                raw = self._reconcile_command_cache(md, raw)
                md.raw_state = raw
                if md.subtype == DEVICE_SUBTYPE_AUTO:
                    md.subtype = detect_device_subtype(
                        md.cfg.device_id,
                        {"devSubTypeId": md.cfg.dev_sub_type_id, **raw},
                    )
                    md.info.extra["subtype"] = md.subtype
                self._set_dev_online(md, True)
                conv = CONVERTERS.get(md.info.model, PanasonicConverter(md.info.model))
                pvs, _ = conv.decode(raw, device=md.info)
                for pv in pvs:
                    k = (pv.key.siid, pv.key.piid)
                    if md.values.get(k) != pv.value:
                        md.values[k] = pv.value
                        self.bus.publish(PROP, pv)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._set_dev_online(md, False)
                self._record_error(exc, disconnect=False)
                continue

        if any_ok:
            self.health.connected = True
            self.health.state = "connected"

    def _reconcile_command_cache(self, md: _ManagedCloudDev, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Drop confirmed/expired command_cache entries; overlay pending ones on ``raw``.

        A pending entry (younger than COMMAND_CONFIRM_WINDOW_S and not yet echoed
        by the cloud) wins over the polled value, so a lagging or in-flight stale
        fetch can neither revert md.values nor feed the next full-snapshot command.
        """
        merged = dict(raw)
        now = self._clock()
        for k in list(md.command_cache):
            v = md.command_cache[k]
            ts = md.command_ts.get(k)
            if ts is None or now - ts > COMMAND_CONFIRM_WINDOW_S or (k in raw and raw[k] == v):
                md.command_cache.pop(k, None)
                md.command_ts.pop(k, None)
            else:
                merged[k] = v
        for k in list(md.command_ts):
            if k not in md.command_cache:
                md.command_ts.pop(k, None)
        return merged

    def _set_dev_online(self, md: _ManagedCloudDev, online: bool) -> None:
        if md.online is online:
            return
        md.online = online
        self.bus.publish(AVAILABILITY, AvailEvent(md.info.did, online, self.kind, origin=self))

    async def list_devices(self) -> list[DeviceInfo]:
        return [md.info for md in self._devs.values()]

    def can_reach(self, did: str) -> bool:
        return did in self._devs

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        out: list[PropValue] = []
        for k in keys:
            md = self._devs.get(k.did)
            if md is None:
                raise NotSupported(f"panasonic: unknown device {k.did}")
            t = (k.siid, k.piid)
            if t not in md.values:
                out.append(PropValue(k, None, code=CODE_NO_DATA, source=self.kind))
            else:
                out.append(PropValue(k, md.values[t], source=self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        items = list(values)
        by_did: dict[str, list[PropValue]] = {}
        for pv in items:
            if pv.key.did not in self._devs:
                raise NotSupported(f"panasonic: unknown device {pv.key.did}")
            by_did.setdefault(pv.key.did, []).append(pv)

        sess, tokens = await self._resolve_session()
        codes: dict[tuple[str, int, int], int] = {}
        for did, group in by_did.items():
            md = self._devs[did]
            tok = md.token or str(tokens.get(md.cfg.device_id) or "")
            if not tok:
                for pv in group:
                    codes[(did, pv.key.siid, pv.key.piid)] = CODE_TIMEOUT
                continue
            try:
                conv = CONVERTERS.get(md.info.model, PanasonicConverter(md.info.model))
                changes = conv.encode_set(did, group, device=md.info)
                proto = resolve_protocol(
                    md.cfg.device_id,
                    None if md.subtype == DEVICE_SUBTYPE_AUTO else md.subtype,
                    {"devSubTypeId": md.cfg.dev_sub_type_id},
                )
                applied = await sess.async_send_device_command(
                    md.cfg.device_id,
                    tok,
                    proto,
                    changes,
                    current_state=md.raw_state or None,
                    command_cache=md.command_cache,
                    dev_sub_type_id=md.cfg.dev_sub_type_id,
                    device_name=md.info.name,
                )
                md.command_cache.update(applied)
                sent_at = self._clock()
                for ck in applied:
                    md.command_ts[ck] = sent_at
                md.raw_state.update(applied)
                for pv in group:
                    k = (pv.key.siid, pv.key.piid)
                    md.values[k] = pv.value
                    self.bus.publish(PROP, PropValue(pv.key, pv.value, source=self.kind))
                    codes[(did, pv.key.siid, pv.key.piid)] = 0
            except Exception as exc:
                self._record_error(exc)
                for pv in group:
                    codes[(did, pv.key.siid, pv.key.piid)] = CODE_TIMEOUT

        return [
            PropValue(
                pv.key,
                pv.value,
                code=codes.get((pv.key.did, pv.key.siid, pv.key.piid), 0),
                source=self.kind,
            )
            for pv in items
        ]

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        raise NotSupported(f"panasonic: no action {call.siid}.{call.aiid}")

    async def ping(self, did: str | None = None) -> float:
        if did is not None and did not in self._devs:
            raise NotSupported(f"panasonic: unknown device {did}")
        return float(self.health.rtt_ms_ewma or 0.0)
