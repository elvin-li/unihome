"""Haier local LAN (uHome TCP 56800) client, probe helper, and UniHome transport."""

from __future__ import annotations



import asyncio
from collections.abc import Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field, replace
import hashlib
import inspect
import json
import logging
import math
import time
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.net.engine import clamp_rtt_spike, configure_tcp_socket, finish_cleanup, safe_close_writer, spawn_bg_task
from unihome.platforms._lan_common import norm_mac_compact
from unihome.transports.base import NotSupported, Transport, TransportError

from .cloud import HaierCloudWsSession, HaierCredentials
from .codecs import supports_model_epp_write
from .profiles import (
    HaierAttrSpec,
    HaierProfile,
    cloud_attr_index,
    decode_cloud_value,
    encode_cloud_value,
    is_lhpa200_digital_model,
    profile_for,
    profile_from_digital_model,
    profile_key_index,
    profile_spec_doc,
    register_profile,
)
from .protocol import (
    MSG_HELLO,
    MSG_HELLO_ACK,
    MSG_SET_REQ,
    MSG_SET_RSP,
    MSG_STATUS_REQ,
    MSG_STATUS_RSP,
    UHOME_PORT,
    HaierProtocolError,
    build_command_payload,
    build_hello_payload,
    build_status_payload,
    decode_json_payload,
    derive_aes_key,
    pack_frame,
    unpack_frame,
)
from .uss import (
    DUAL_HEAT_MODES as _DUAL_HEAT_VALUES,
    HaierUssSession,
    LocalKeyRotatedError,
    async_udiscovery_query,
    uss_read_status,
    uss_set_property,
)

_LOG = logging.getLogger(__name__)
MAX_RECV_BUF = 65536
_LOCK_DEBOUNCE_S = 5.0
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_USS_WRITABLE_ATTRS = frozenset({"power", "target_temp", "mode", "dual_heater"})
_USS_NATIVE_ATTRS = frozenset(
    {
        "power",
        "mode",
        "target_temp",
        "current_temp",
        "ambient_temp",
        "heating",
        "work_status",
        "defrost",
        "power_w",
        "energy_kwh",
        "dual_heater",
        "odd_hot_water",
    }
)


_MIRROR_CLOUD_KEYS: dict[str, str] = {
    "windSpeedL": "windSpeedR",
    "windDirectionVerticalL": "windDirectionVerticalR",
    "windDirectionHorizontalL": "windDirectionHorizontalR",
}
_MIRROR_ATTR_KEYS: dict[str, str] = {
    "wind_speed_l": "wind_speed_r",
    "wind_direction_vertical_l": "wind_direction_vertical_r",
    "wind_direction_horizontal_l": "wind_direction_horizontal_r",
}
_VOLATILE_DM_KEYS = frozenset({"value", "timestamp", "ts", "updateTime", "update_time", "timeStamp"})
_UHOME_FATAL_TOKENS = ("plaintext", "CRC16", "invalid frame", "encrypted frame", "unsupported frame", "unexpected haier")

_clean_haier_id = norm_mac_compact


def _clamp_spec_value(spec: HaierAttrSpec, value: Any) -> Any:
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError(f"non-finite attribute value: {value!r}")
        if spec.min_value is not None:
            fval = max(spec.min_value, fval)
        if spec.max_value is not None:
            fval = min(spec.max_value, fval)
        return fval
    return value


def _norm_mode_value(is_lhpa200: bool, attr_name: str, value: Any) -> Any:
    if is_lhpa200 and attr_name == "mode":
        return "dual_heat" if _is_dual_heat_value("mode", value) else "heat_pump"
    return value


def _is_dual_heat_value(attr_name: str, value: Any) -> bool:
    if attr_name == "dual_heater":
        if isinstance(value, str):
            b = safe_bool(value)
            return bool(b) if b is not None else False
        return bool(value)
    if attr_name == "mode":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return math.isfinite(value) and int(value) == 1
        return str(value or "").strip().lower() in _DUAL_HEAT_VALUES
    return False


@dataclass(slots=True)
class HaierLanConfig:
    """Connection config for one Haier LAN appliance."""

    host: str
    port: int = UHOME_PORT
    mac: str = ""
    key: str = ""
    model: str = "LHPA200-1.0HU1"
    name: str = ""
    timeout: float = 3.0
    protocol: str = "auto"
    localkey_version: int | None = None
    dual_heater_lock: bool = False


@dataclass(slots=True)
class _HaierDev:
    info: DeviceInfo
    cfg: HaierLanConfig
    attrs: dict[str, Any] = field(default_factory=dict)
    online: bool | None = None
    resolved_proto: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    session: HaierUssSession | None = None
    json_client: HaierLanClient | None = None
    pending: dict[str, tuple[Any, float]] = field(default_factory=dict)
    timer: asyncio.TimerHandle | None = None


def _client_for_dev(dev: _HaierDev) -> HaierLanClient:
    return HaierLanClient(
        HaierLanConfig(
            host=dev.cfg.host,
            port=dev.cfg.port,
            mac=dev.cfg.mac,
            key=dev.cfg.key,
            model=dev.cfg.model,
            name=dev.cfg.name,
            timeout=dev.cfg.timeout,
            protocol=dev.resolved_proto or dev.cfg.protocol,
        )
    )


def _should_use_persistent_uss(cfg: HaierLanConfig, *, has_refresher: bool = False) -> bool:
    mode = (cfg.protocol or "auto").strip().lower()
    if mode == "uss":
        return True
    if mode != "auto" or (not (cfg.key or "").strip() and not has_refresher):
        return False
    return not (cfg.host.strip().lower() in _LOOPBACK_HOSTS and int(cfg.port) != UHOME_PORT)


def _prime_spec(loader: Any, prof: HaierProfile, *, overwrite: bool = False) -> Any:
    """Prime *loader* with the synthesized MIoT spec document for *prof* (no I/O)."""
    if loader is None:
        return None
    cached = getattr(loader, "cached", None)
    if not overwrite and callable(cached):
        existing = cached(prof.urn)
        if existing is not None:
            return existing
    doc = profile_spec_doc(prof)
    add = getattr(loader, "add", None)
    if overwrite and callable(add):
        return add(doc, model=prof.model)
    prime = getattr(loader, "prime", None)
    if callable(prime):
        prime(prof.urn, doc, model=prof.model)
        return cached(prof.urn) if callable(cached) else None
    if callable(add):
        return add(doc, model=prof.model)
    return None


class HaierLanClient:
    """Async TCP client speaking Haier uSS v2 or uHome JSON LAN packets on port 56800."""

    def __init__(self, cfg: HaierLanConfig) -> None:
        self.cfg = cfg
        self._aes_key = derive_aes_key(cfg.key)
        self._seq = 0
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._recv_buf = bytearray()
        self._proto = ""
        self._resolved_mac = _clean_haier_id(cfg.mac)
        self._uss_attrs: dict[str, Any] = {}
        self._uss_fetched = False
        self._localkey_version = 0

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFF
        return self._seq or 1

    def _protocol_order(self) -> tuple[str, ...]:
        mode = (self.cfg.protocol or "auto").strip().lower()
        if mode in ("uss", "uhome_json"):
            return (mode,)
        if not (self.cfg.key or "").strip():
            return ("uhome_json",)
        if self.cfg.host.strip().lower() in _LOOPBACK_HOSTS and self.cfg.port != UHOME_PORT:
            return ("uhome_json", "uss")
        return ("uss", "uhome_json")

    async def _connect_uhome_json(self) -> dict[str, Any]:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.cfg.host, self.cfg.port),
            timeout=self.cfg.timeout,
        )
        try:
            configure_tcp_socket(self._writer)
            hello = await self._exchange(
                MSG_HELLO, build_hello_payload(self.cfg.mac), expect=MSG_HELLO_ACK
            )
            self._proto = "uhome_json"
            return hello
        except BaseException:
            await self.close()
            raise

    async def _connect_uss(self) -> dict[str, Any]:
        mac = self._resolved_mac
        if not mac:
            uinfo = await async_udiscovery_query(
                self.cfg.host, timeout=min(float(self.cfg.timeout), 2.0)
            )
            if uinfo is not None and uinfo.device_id:
                mac = _clean_haier_id(uinfo.device_id)
                self._resolved_mac = mac
        attrs, kv = await uss_read_status(
            self.cfg.host,
            mac,
            self.cfg.key,
            port=self.cfg.port,
            timeout=self.cfg.timeout,
            model=self.cfg.model,
        )
        self._proto = "uss"
        self._uss_attrs = dict(attrs)
        self._uss_fetched = True
        self._localkey_version = kv
        return {
            "model": self.cfg.model,
            "mac": mac or self.cfg.mac,
            "protocol": "uss",
            "localkey_version": kv,
        }

    async def connect(self) -> dict[str, Any]:
        """Connect using configured or auto-detected Haier LAN protocol."""
        await self.close()
        order = self._protocol_order()
        last_err: Exception | None = None
        for idx, proto in enumerate(order):
            try:
                if proto == "uss":
                    return await self._connect_uss()
                return await self._connect_uhome_json()
            except LocalKeyRotatedError:
                raise
            except HaierProtocolError as err:
                if "localKey" in str(err) or "rejected handshake" in str(err):
                    raise
                last_err = err
            except TransportError as err:
                msg = str(err)
                if (
                    proto == "uhome_json"
                    and len(order) > 1
                    and idx == 0
                    and any(tok in msg for tok in _UHOME_FATAL_TOKENS)
                ):
                    raise
                last_err = err
            except TimeoutError as err:
                if proto == "uhome_json" and len(order) > 1 and idx == 0:
                    raise
                last_err = err
            except Exception as err:
                last_err = err
        assert last_err is not None
        raise last_err

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        self._recv_buf.clear()
        self._uss_fetched = False
        await safe_close_writer(writer, timeout=1.0)

    async def get_status(self) -> dict[str, Any]:
        """Request current appliance attribute map."""
        if self._proto == "uss":
            if self._uss_fetched:
                self._uss_fetched = False
                return dict(self._uss_attrs)
            attrs, kv = await uss_read_status(
                self.cfg.host,
                self._resolved_mac or self.cfg.mac,
                self.cfg.key,
                port=self.cfg.port,
                timeout=self.cfg.timeout,
                model=self.cfg.model,
            )
            self._uss_attrs = dict(attrs)
            self._localkey_version = kv
            return dict(attrs)
        rsp = await self._exchange(MSG_STATUS_REQ, build_status_payload(self.cfg.mac), expect=MSG_STATUS_RSP)
        attrs = rsp.get("attrs")
        return dict(attrs) if isinstance(attrs, dict) else dict(rsp)

    async def set_property(self, attr: str, value: Any, *, profile: Any = None) -> dict[str, Any]:
        """Write a writable attribute and return updated appliance state."""
        prof = profile if profile is not None else profile_for(self.cfg.model)
        hit = profile_key_index(prof).get(attr)
        spec = hit[1] if hit is not None else None
        if spec is None or not spec.writable:
            raise NotSupported(f"haier attribute not writable: {attr}")
        value = _clamp_spec_value(spec, value)
        if self._proto == "uss":
            attrs, kv = await uss_set_property(
                self.cfg.host,
                self._resolved_mac or self.cfg.mac,
                self.cfg.key,
                attr,
                value,
                port=self.cfg.port,
                timeout=self.cfg.timeout,
                model=self.cfg.model,
            )
            self._uss_attrs.update(attrs)
            self._localkey_version = kv
            return {"ok": True, "attrs": dict(self._uss_attrs)}
        return await self._exchange(
            MSG_SET_REQ,
            build_command_payload({attr: value}, self.cfg.mac),
            expect=MSG_SET_RSP,
        )

    async def _exchange(self, msg_type: int, payload: dict[str, Any], *, expect: int) -> dict[str, Any]:
        if self._writer is None or self._reader is None:
            raise TransportError("haier LAN socket not connected")
        seq = self._next_seq()
        frame_bytes = pack_frame(seq, msg_type, payload, aes_key=self._aes_key)
        self._writer.write(frame_bytes)
        await asyncio.wait_for(self._writer.drain(), timeout=self.cfg.timeout)

        deadline = time.monotonic() + max(0.05, float(self.cfg.timeout))
        while True:
            if self._recv_buf:
                pos = 0
                clear_buf = False
                mv = memoryview(self._recv_buf)
                try:
                    while pos < len(mv):
                        sub = mv[pos:]
                        try:
                            frame, consumed = unpack_frame(sub, aes_key=self._aes_key)
                        except HaierProtocolError as err:
                            if "incomplete" in str(err) or "truncated" in str(err):
                                break
                            clear_buf = True
                            raise TransportError(str(err)) from err
                        finally:
                            sub.release()
                        pos += consumed
                        if frame.msg_type != expect:
                            clear_buf = True
                            raise TransportError(f"unexpected haier reply type 0x{frame.msg_type:02x}")
                        if frame.seq not in (0, seq):
                            continue
                        try:
                            return decode_json_payload(frame)
                        except HaierProtocolError as err:
                            clear_buf = True
                            raise TransportError(str(err)) from err
                finally:
                    mv.release()
                    if clear_buf:
                        self._recv_buf.clear()
                    elif pos:
                        del self._recv_buf[:pos]
                        if not self._recv_buf and self._recv_buf.__sizeof__() > 16384:
                            self._recv_buf = bytearray()
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("haier response timed out")
            chunk = await asyncio.wait_for(self._reader.read(4096), timeout=rem)
            if not chunk:
                raise TransportError("haier peer closed TCP connection")
            self._recv_buf.extend(chunk)
            if len(self._recv_buf) > MAX_RECV_BUF:
                self._recv_buf.clear()
                raise TransportError("haier receive buffer exceeded limit")


async def probe_haier_lan(
    host: str,
    *,
    port: int = UHOME_PORT,
    mac: str = "",
    key: str = "",
    model: str = "LHPA200-1.0HU1",
    timeout: float = 3.0,
    protocol: str = "auto",
) -> dict[str, Any]:
    """Read-only probe of a Haier uHome/uSS LAN endpoint."""
    cfg = HaierLanConfig(
        host=host.strip(),
        port=int(port),
        mac=mac.strip(),
        key=key,
        model=model,
        timeout=timeout,
        protocol=protocol,
    )
    client = HaierLanClient(cfg)
    try:
        hello = await client.connect()
        status = await client.get_status()
        resolved_model = str(hello.get("model") or model)
        out: dict[str, Any] = {
            "reachable": True,
            "host": cfg.host,
            "port": cfg.port,
            "mac": str(hello.get("mac") or cfg.mac),
            "model": resolved_model,
            "protocol": str(hello.get("protocol") or client._proto or "uhome_json"),
            "attrs": status,
            "error": "",
        }
        if "localkey_version" in hello:
            out["localkey_version"] = hello["localkey_version"]
        return out
    except Exception as err:
        return {
            "reachable": False,
            "host": cfg.host,
            "port": cfg.port,
            "mac": cfg.mac,
            "model": cfg.model,
            "protocol": "",
            "attrs": {},
            "error": str(err) or type(err).__name__,
        }
    finally:
        await client.close()


class HaierLanTransport(Transport):
    """UniHome local LAN transport for Haier appliances on TCP 56800."""
    kind = TransportKind.MIIO_LAN
    read_batch = 64
    def __init__(
        self,
        bus: EventBus,
        configs: Iterable[HaierLanConfig] = (),
        *,
        spec_loader: Any = None,
        confirm_window: float = 8.0,
        keepalive_s: float = 9.0,
        key_refresher: Callable[[str], Any] | None = None,
        cloud_bridge: Callable[[], Any] | None = None,
        persist: Callable[[str, Any], Any] | None = None,
        on_creds_updated: Callable[[HaierCredentials], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(bus)
        self._spec_loader = spec_loader
        self._confirm_window = float(confirm_window)
        self._keepalive_s = float(keepalive_s)
        self._key_refresher = key_refresher
        self._cloud_bridge = cloud_bridge
        self._persist = persist
        self._on_creds_updated = on_creds_updated
        self._cloud_ws: HaierCloudWsSession | None = None
        self._cloud_online: dict[str, bool] = {}
        self._lock_enforce_at: dict[str, float] = {}
        self._enforce_tasks: set[asyncio.Task[Any]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._profiles: dict[str, HaierProfile] = {}
        self._last_dm_sig: dict[str, bytes] = {}
        self._clock = clock
        self._devs: dict[str, _HaierDev] = {}
        self._by_cloud_id: dict[str, _HaierDev] = {}
        self._last_op_rtt_ms: dict[str, float] = {}
        self._rtt_spike_pending: bool = False
        first_cfg: HaierLanConfig | None = None
        for cfg in configs:
            if first_cfg is None:
                first_cfg = cfg
            did = f"haier:{cfg.mac or cfg.host}"
            prof = profile_for(cfg.model)
            self._profiles[did] = prof
            info = DeviceInfo(
                did=did,
                model=cfg.model,
                name=cfg.name or prof.title,
                urn=prof.urn,
                ip=cfg.host,
                mac=cfg.mac,
                protocol="haier_lan",
                extra={"manufacturer": "Haier"},
            )
            dev = _HaierDev(info=info, cfg=cfg)
            if "dual_heater_lock" in profile_key_index(prof):
                dev.attrs["dual_heater_lock"] = bool(cfg.dual_heater_lock)
            self._devs[did] = dev
            for cid in (
                norm_mac_compact(cfg.mac or ""),
                norm_mac_compact(did.removeprefix("haier:")),
            ):
                if cid:
                    self._by_cloud_id.setdefault(cid, dev)
        if first_cfg is not None:
            self.health.instance_id = f"haier:{first_cfg.host}:{first_cfg.port}"
        self._started = False

    def _profile_for_dev(self, dev: _HaierDev) -> HaierProfile:
        return self._profiles.get(dev.info.did) or profile_for(dev.cfg.model)
    def _is_lhpa200(self, dev: _HaierDev) -> bool:
        return self._profile_for_dev(dev).model == "LHPA200-1.0HU1"
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)
    @property
    def supports_push(self) -> bool:
        return any(d.session is not None for d in self._devs.values()) or (
            self._cloud_ws is not None and self._cloud_ws.connected
        )
    def has_push(self, did: str) -> bool:
        dev = self._devs.get(did)
        if not self._started or dev is None:
            return False
        return bool(
            (dev.session is not None and dev.session.connected)
            or (self._cloud_ws is not None and self._cloud_ws.connected)
        )
    def _publish_attr(self, dev: _HaierDev, attr: str, value: Any) -> None:
        hit = profile_key_index(self._profile_for_dev(dev)).get(attr)
        if hit is not None:
            self.bus.publish(
                PROP,
                PropValue(key=PropKey(dev.info.did, 2, hit[0]), value=value, code=0, source=self.kind),
            )
    def _sync_paired_attrs(
        self, dev: _HaierDev, attr_name: str, value: Any, *, publish: bool
    ) -> None:
        prof = self._profile_for_dev(dev)
        hit = profile_key_index(prof).get(attr_name)
        spec = hit[1] if hit is not None else None
        if spec is None or not spec.cloud_key:
            return
        for sib in cloud_attr_index(prof).get(spec.cloud_key, ()):
            if sib.key == attr_name:
                continue
            if sib.key == "mode" and attr_name == "dual_heater":
                sval: Any = "dual_heat" if bool(value) else "heat_pump"
            elif sib.key == "dual_heater" and attr_name == "mode":
                sval = _is_dual_heat_value("mode", value)
            else:
                sval = value
            dev.attrs[sib.key] = sval
            if publish:
                self._publish_attr(dev, sib.key, sval)
    def _spawn_bg_task(self, coro: Any) -> None:
        spawn_bg_task(self._bg_tasks, coro)
    def _publish_and_sync_prop(
        self, dev: _HaierDev, key: PropKey, attr_name: str, val: Any
    ) -> PropValue:
        pv = PropValue(key=key, value=val, code=0, source=self.kind)
        self.bus.publish(PROP, pv)
        self._sync_paired_attrs(dev, attr_name, val, publish=True)
        return pv
    @staticmethod
    async def _drain_tasks(task_set: set[asyncio.Task[Any]]) -> None:
        tasks = list(task_set)
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        task_set.clear()
    def _set_dev_online(self, dev: _HaierDev, online: bool) -> None:
        if dev.online is not online:
            dev.online = online
            self.bus.publish(AVAILABILITY, AvailEvent(dev.info.did, online, self.kind, origin=self))
    def _mark_health_connected(self, *, now: float | None = None) -> None:
        if now is not None:
            self.health.last_ok = now
        self.health.connected = True
        self.health.state = "connected"
        self.health.last_error = ""
        self.health.last_error_type = ""
    def _reset_dual_heater_state(self, dev: _HaierDev) -> None:
        dev.pending.pop("dual_heater", None)
        dev.pending.pop("mode", None)
        dev.attrs["dual_heater"] = False
        dev.attrs["mode"] = "heat_pump"
        self._publish_attr(dev, "dual_heater", False)
        self._publish_attr(dev, "mode", "heat_pump")
    def _schedule_lock_enforce(self, dev: _HaierDev) -> None:
        spawn_bg_task(self._enforce_tasks, self._enforce_dual_heater_off(dev))
    async def _send_dual_heater_off_locked(self, dev: _HaierDev) -> None:
        cloud_id = dev.cfg.mac or dev.info.did.removeprefix("haier:")
        sent = False
        if dev.session is not None:
            try:
                attrs = await dev.session.send_command("dual_heater", False, timeout=dev.cfg.timeout)
                if isinstance(attrs, Mapping):
                    dev.attrs.update(attrs)
                sent = True
            except Exception:
                sent = False
        else:
            eff_proto = (dev.resolved_proto or dev.cfg.protocol).strip().lower()
            if eff_proto == "uss" or (dev.cfg.key and dev.cfg.host and eff_proto != "uhome_json"):
                try:
                    attrs, _kv = await uss_set_property(
                        dev.cfg.host,
                        dev.cfg.mac,
                        dev.cfg.key,
                        "dual_heater",
                        False,
                        port=dev.cfg.port,
                        timeout=dev.cfg.timeout,
                        model=dev.cfg.model,
                    )
                    dev.attrs.update(attrs)
                    sent = True
                except Exception:
                    sent = False
            elif dev.cfg.host and eff_proto == "uhome_json":
                client, reusable = await self._acquire_lan_client_locked(dev)
                try:
                    await client.set_property("dual_heater", False)
                    sent = True
                except Exception:
                    if reusable:
                        await self._drop_json_client_locked(dev)
                    sent = False
                finally:
                    if not reusable:
                        with contextlib.suppress(Exception):
                            await client.close()
        if not sent and self._cloud_ws is not None and self._cloud_ws.connected:
            with contextlib.suppress(Exception):
                await self._cloud_ws.send_command(cloud_id, {"dualHeaterMode": False})
        self._reset_dual_heater_state(dev)
    async def _enforce_dual_heater_off(self, dev: _HaierDev) -> None:
        if not self._started or not dev.cfg.dual_heater_lock:
            return
        async with dev.lock:
            if not self._started or not dev.cfg.dual_heater_lock:
                return
            with contextlib.suppress(Exception):
                await self._send_dual_heater_off_locked(dev)
    def _expire(self, dev: _HaierDev) -> None:
        dev.timer = None
        now = self._clock()
        expired = [k for k, (_, until) in dev.pending.items() if now >= until]
        for k in expired:
            pending_val, _ = dev.pending.pop(k)
            if k in dev.attrs and dev.attrs[k] != pending_val:
                self._publish_attr(dev, k, dev.attrs[k])
        self._arm(dev)
    def _arm(self, dev: _HaierDev) -> None:
        if dev.timer is not None or not dev.pending:
            return
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            soonest = min(until for _, until in dev.pending.values())
            delay = max(0.0, soonest - self._clock())
            dev.timer = loop.call_at(loop.time() + delay, self._expire, dev)
    def _apply_attr_updates(
        self, dev: _HaierDev, attrs: Mapping[str, Any], *, now: float, publish: bool = True
    ) -> None:
        incoming = {k: v for k, v in attrs.items() if k != "dual_heater_lock"}
        if self._is_lhpa200(dev):
            if "dual_heater" in incoming and "mode" not in incoming:
                incoming["mode"] = "dual_heat" if bool(incoming["dual_heater"]) else "heat_pump"
            elif "mode" in incoming and "dual_heater" not in incoming:
                incoming["dual_heater"] = _is_dual_heat_value("mode", incoming["mode"])
        for attr, val in incoming.items():
            p = dev.pending.get(attr)
            old_shown = p[0] if p is not None else dev.attrs.get(attr)
            dev.attrs[attr] = val
            if p is not None:
                if p[0] == val or now >= p[1]:
                    del dev.pending[attr]
                else:
                    continue
            if publish and (val != old_shown or old_shown is None):
                self._publish_attr(dev, attr, val)
        if not dev.pending and dev.timer is not None:
            dev.timer.cancel()
            dev.timer = None
        if dev.cfg.dual_heater_lock and (
            bool(incoming.get("dual_heater")) or incoming.get("mode") == "dual_heat"
        ):
            last = self._lock_enforce_at.get(dev.info.did, -1e9)
            if now - last >= _LOCK_DEBOUNCE_S:
                self._lock_enforce_at[dev.info.did] = now
                self._schedule_lock_enforce(dev)
    def _on_session_status(self, dev: _HaierDev, attrs: dict[str, Any], _ft: int) -> None:
        now = self._clock()
        self._mark_health_connected(now=now)
        if dev.online is not True:
            self._set_dev_online(dev, True)
            if "dual_heater_lock" in dev.attrs:
                self._publish_attr(dev, "dual_heater_lock", bool(dev.attrs["dual_heater_lock"]))
        self._apply_attr_updates(dev, attrs, now=now)
    def _on_session_state(self, dev: _HaierDev, up: bool, err: Exception | None) -> None:
        if up:
            self._mark_health_connected()
            self._set_dev_online(dev, True)
            return
        if err is not None:
            self._set_dev_online(dev, False)
            self._record_error(err)
        if not self._started:
            return
        any_up = any(
            (d.session.connected if d.session is not None else True)
            for d in self._devs.values()
        ) or (self._cloud_ws is not None and self._cloud_ws.connected)
        self.health.connected = any_up
        self.health.state = "connected" if any_up else "reconnecting"
        if not any_up:
            self._rtt_spike_pending = False
    def _dev_for_cloud_id(self, cloud_did: str) -> _HaierDev | None:
        return self._by_cloud_id.get(norm_mac_compact(cloud_did))
    async def _drop_json_client_locked(self, dev: _HaierDev) -> None:
        client, dev.json_client = dev.json_client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()
    async def _acquire_lan_client_locked(self, dev: _HaierDev) -> tuple[HaierLanClient, bool]:
        """Return ``(connected_client, is_reusable)``, reusing ``dev.json_client`` for ``uhome_json``."""
        client = dev.json_client
        if client is not None:
            if client._proto == "uhome_json" and client._writer is not None:
                return client, True
            await self._drop_json_client_locked(dev)
        client = _client_for_dev(dev)
        await client.connect()
        if client._proto == "uhome_json":
            dev.json_client = client
            return client, True
        return client, False
    def _note_resolved_client(self, dev: _HaierDev, client: HaierLanClient) -> None:
        if client._proto:
            dev.resolved_proto = client._proto
        if client._resolved_mac and not dev.cfg.mac:
            dev.cfg.mac = client._resolved_mac
            cid = norm_mac_compact(dev.cfg.mac)
            if cid:
                self._by_cloud_id.setdefault(cid, dev)
    def _on_cloud_schema(self, cloud_did: str, raw_attrs: list[dict[str, Any]]) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None or not raw_attrs:
            return
        if not any("valueRange" in a or "desc" in a for a in raw_attrs if isinstance(a, Mapping)):
            return
        prev_prof = self._profile_for_dev(dev)
        healed_model = False
        if dev.cfg.model == "LHPA200-1.0HU1" and not is_lhpa200_digital_model(
            raw_attrs, dev.info.name or ""
        ):
            clean_id = _clean_haier_id(cloud_did)
            dev.cfg.model = f"haier-{clean_id[-6:].lower()}" if clean_id else "haier-appliance"
            healed_model = True
        elif dev.cfg.model == "LHPA200-1.0HU1":
            return
        schema_attrs = [
            {k: v for k, v in a.items() if k not in _VOLATILE_DM_KEYS}
            for a in raw_attrs
            if isinstance(a, Mapping)
        ]
        dm_sig = hashlib.sha256(
            json.dumps(schema_attrs, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).digest()[:16]
        if not healed_model and dev.info.did in self._profiles and self._last_dm_sig.get(dev.info.did) == dm_sig:
            return
        prof = profile_from_digital_model(dev.cfg.model, dev.info.name or dev.cfg.model, schema_attrs)
        cached_fn = getattr(self._spec_loader, "cached", None)
        cached_spec = cached_fn(prof.urn) if callable(cached_fn) else None
        cached_prop_cnt = (
            len(cached_spec.services[2].properties)
            if (cached_spec is not None and 2 in getattr(cached_spec, "services", ()))
            else -1
        )
        schema_changed = (
            prev_prof.attrs != prof.attrs
            or prev_prof.actions != prof.actions
            or (cached_spec is not None and cached_prop_cnt != len(prof.attrs))
        )
        if (
            not healed_model
            and dev.info.did in self._profiles
            and not schema_changed
        ):
            self._last_dm_sig[dev.info.did] = dm_sig
            return
        register_profile(prof)
        self._profiles[dev.info.did] = prof
        self._last_dm_sig[dev.info.did] = dm_sig
        if dev.session is not None:
            dev.session.model = dev.cfg.model
            dev.session.category = prof.category
        if prof.category != "water_heater":
            for stale_k in ("tank_temp", "coil_temp", "dual_heater", "defrost", "heating", "odd_hot_water"):
                dev.attrs.pop(stale_k, None)
                dev.pending.pop(stale_k, None)
        changed = schema_changed or dev.info.urn != prof.urn or dev.info.model != dev.cfg.model
        dev.info = replace(dev.info, model=dev.cfg.model, urn=prof.urn)
        _prime_spec(self._spec_loader, prof, overwrite=True)
        if callable(self._persist):
            if healed_model:
                res = self._persist("haier_models", {dev.info.did: dev.cfg.model})
                if inspect.isawaitable(res):
                    self._spawn_bg_task(res)
            dm_res = self._persist(
                "haier_digital_model",
                {
                    "did": dev.info.did,
                    "model": dev.cfg.model,
                    "title": dev.info.name or dev.cfg.model,
                    "attrs": schema_attrs,
                    "schema_changed": schema_changed,
                },
            )
            if inspect.isawaitable(dm_res):
                self._spawn_bg_task(dm_res)
        if changed:
            self.bus.publish(DEVICES, DevicesEvent(self.kind, [dev.info], origin=self))
    def _on_cloud_attrs(self, cloud_did: str, raw_attrs: Mapping[str, Any]) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None:
            return
        now = self._clock()
        self.health.last_ok = now
        if not self.health.connected:
            self.health.connected = True
            self.health.state = "connected"
        lan_up = dev.session is not None and dev.session.connected
        prof = self._profile_for_dev(dev)
        is_lhpa200 = prof.model == "LHPA200-1.0HU1"
        by_cloud = cloud_attr_index(prof)
        mapped: dict[str, Any] = {}
        for ckey, raw_val in raw_attrs.items():
            specs = by_cloud.get(ckey)
            if not specs:
                continue
            for spec in specs:
                if lan_up and is_lhpa200 and spec.key in _USS_NATIVE_ATTRS and spec.key in dev.attrs:
                    continue
                val = decode_cloud_value(spec, raw_val)
                if val is not None:
                    mapped[spec.key] = val
        if "targetTemperature" in raw_attrs and "scourTargetTemp" not in raw_attrs:
            for scour_spec in by_cloud.get("scourTargetTemp") or ():
                scour_val = decode_cloud_value(scour_spec, raw_attrs["targetTemperature"])
                if scour_val is not None:
                    mapped.setdefault(scour_spec.key, scour_val)
        if mapped:
            self._apply_attr_updates(dev, mapped, now=now)
    def _on_cloud_online(self, cloud_did: str, online: bool) -> None:
        dev = self._dev_for_cloud_id(cloud_did)
        if dev is None:
            return
        self._cloud_online[dev.info.did] = online
        if dev.session is None or not dev.session.connected:
            if online and not self.health.connected:
                self.health.connected = True
                self.health.state = "connected"
            self._set_dev_online(dev, online)
    def _on_session_rtt(self, rtt_ms: float) -> None:
        sample, self._rtt_spike_pending = clamp_rtt_spike(
            self.health.rtt_ms_ewma,
            rtt_ms,
            self._rtt_spike_pending,
        )
        self._record_rtt(sample, alpha=0.3, preserve_existing=False, clock=self._clock)
    async def _refresh_key_for(self, dev: _HaierDev, device_id: str) -> tuple[str, int | None] | None:
        refresher = self._key_refresher
        if refresher is None:
            return None
        res = refresher(device_id or dev.cfg.mac or dev.cfg.host)
        if asyncio.iscoroutine(res):
            res = await res
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], str) and res[0].strip():
            dev.cfg.key = res[0].strip()
            dev.cfg.localkey_version = res[1]
            return dev.cfg.key, dev.cfg.localkey_version
        return None
    def hot_update_key(self, device_id_or_host: str, key: str, version: int | None = None) -> bool:
        """Apply a fresh ``localKey`` to a matching live Haier device session immediately."""
        raw_want = str(device_id_or_host or "").strip().upper()
        want_id = norm_mac_compact(raw_want)
        for dev in self._devs.values():
            mac_u = norm_mac_compact(dev.cfg.mac or "")
            if (want_id and want_id == mac_u) or raw_want in (
                dev.cfg.host.strip().upper(),
                dev.info.did.upper(),
            ):
                dev.cfg.key = key
                dev.cfg.localkey_version = version
                if dev.json_client is not None:
                    dev.json_client.cfg.key = key
                    dev.json_client._aes_key = derive_aes_key(key)
                if dev.session is not None:
                    key_changed = key != dev.session.local_key or version != dev.session.expected_version
                    dev.session.local_key = key
                    dev.session.expected_version = version
                    if key_changed:
                        dev.session._wake_ev.set()
                        if dev.session.connected:
                            try:
                                asyncio.get_running_loop()
                            except RuntimeError:
                                pass
                            else:
                                self._spawn_bg_task(dev.session.request_reconnect())
                return True
        return False
    async def send_raw_attrs(self, did: str, attrs: Mapping[str, Any]) -> list[PropValue]:
        """Map raw Haier attribute key/value writes onto the device profile."""
        dev = self._devs.get(did)
        if dev is None:
            raise NotSupported(f"haier: unknown device {did}")
        by_key = profile_key_index(self._profile_for_dev(dev))
        pairs: list[tuple[PropKey, Any]] = []
        for k, v in attrs.items():
            hit = by_key.get(str(k))
            if hit is None:
                raise NotSupported(f"haier attribute not mapped: {k}")
            pairs.append((PropKey(did, 2, hit[0]), v))
        return await self.set_props(pairs)
    async def start(self) -> None:
        self._started = True
        has_sessions = False
        for dev in self._devs.values():
            _prime_spec(self._spec_loader, self._profile_for_dev(dev))
            if _should_use_persistent_uss(dev.cfg, has_refresher=self._key_refresher is not None):
                has_sessions = True
                if dev.session is None:
                    dev.session = HaierUssSession(
                        dev.cfg.host,
                        dev.cfg.mac,
                        dev.cfg.key,
                        port=dev.cfg.port,
                        timeout=dev.cfg.timeout,
                        keepalive_s=self._keepalive_s,
                        expected_version=dev.cfg.localkey_version,
                        model=dev.cfg.model,
                        category=self._profile_for_dev(dev).category,
                        on_status=lambda attrs, ft, d=dev: self._on_session_status(d, attrs, ft),
                        on_state=lambda up, err, d=dev: self._on_session_state(d, up, err),
                        on_rtt=self._on_session_rtt,
                        on_key_refresh=lambda did, d=dev: self._refresh_key_for(d, did),
                        clock=self._clock,
                    )
                dev.session.start()
        if self._cloud_bridge is not None and self._devs and self._cloud_ws is None:
            cloud_dids = [
                (d.cfg.mac or d.info.did.removeprefix("haier:"))
                for d in self._devs.values()
                if d.cfg.mac or d.info.did.startswith("haier:")
            ]
            if cloud_dids:
                self._cloud_ws = HaierCloudWsSession(
                    self._cloud_bridge,
                    cloud_dids,
                    on_attrs=self._on_cloud_attrs,
                    on_schema=self._on_cloud_schema,
                    on_online=self._on_cloud_online,
                    on_creds_updated=self._on_creds_updated,
                )
                self._cloud_ws.start()
        self.health.state = "connecting" if has_sessions else ("connected" if self._devs else "idle")
        self.health.connected = bool(self._devs) and not has_sessions
        if self._devs:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devs.values()], origin=self),
            )
    async def stop(self) -> None:
        self._started = False
        cws, self._cloud_ws = self._cloud_ws, None
        self._cloud_online.clear()
        self._last_op_rtt_ms.clear()
        self._rtt_spike_pending = False
        self._last_dm_sig.clear()
        json_clients: list[Any] = []
        sessions: list[Any] = []
        for dev in self._devs.values():
            if dev.timer is not None:
                dev.timer.cancel()
                dev.timer = None
            dev.pending.clear()
            if dev.json_client is not None:
                json_clients.append(dev.json_client)
                dev.json_client = None
            if dev.session is not None:
                sessions.append(dev.session)
                dev.session = None
        self.health.state = "disabled"
        self.health.connected = False

        async def _teardown() -> None:
            try:
                await self._drain_tasks(self._enforce_tasks)
            finally:
                try:
                    await self._drain_tasks(self._bg_tasks)
                finally:
                    stop_fn = getattr(cws, "stop", None)
                    if callable(stop_fn):
                        with contextlib.suppress(Exception):
                            await stop_fn()
                    for jc in json_clients:
                        with contextlib.suppress(Exception):
                            await jc.close()
                    for sess in sessions:
                        with contextlib.suppress(Exception):
                            await sess.stop()

        await finish_cleanup(_teardown())
    async def ping(self, did: str | None = None) -> float:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        if did is not None and did not in self._devs:
            raise NotSupported(f"haier: unknown device {did}")
        devs = [self._devs[did]] if did is not None else list(self._devs.values())
        for dev in devs:
            if dev.session is not None and dev.session.connected:
                probe_fn = getattr(dev.session, "_probe_heartbeat_warm", None)
                rtt = (
                    await probe_fn(record_rtt=True)
                    if callable(probe_fn)
                    else await dev.session.probe_heartbeat(timeout_s=min(dev.cfg.timeout, 1.5))
                )
                if rtt is not None:
                    return float(rtt)
                if dev.session.last_rtt_ms is not None:
                    return float(dev.session.last_rtt_ms)
        return float(self.health.rtt_ms_ewma or 0.0)
    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devs.values()]
    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devs
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        keys_list = list(keys)
        by_did: dict[str, dict[str, Any]] = {}
        now = self._clock()
        for did in {k.did for k in keys_list}:
            dev = self._devs.get(did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {did}")
            if dev.session is not None:
                if not dev.attrs and not dev.session.connected and not self._cloud_online.get(did):
                    try:
                        await dev.session.wait_ready(timeout=dev.cfg.timeout)
                    except Exception as err:
                        self._record_error(err)
                        raise TransportError(str(err) or type(err).__name__) from err
                if not dev.session.connected and not dev.attrs:
                    raise TransportError("haier uSS session not connected")
                link_rtt = (
                    self.health.rtt_ms_ewma
                    if self.health.rtt_ms_ewma is not None
                    else getattr(dev.session, "last_rtt_ms", None)
                )
                if not isinstance(link_rtt, bool) and isinstance(link_rtt, (int, float)) and math.isfinite(float(link_rtt)) and link_rtt > 0.0:
                    self._last_op_rtt_ms[did] = float(link_rtt)
                merged = dict(dev.attrs)
                for attr, (val, until) in list(dev.pending.items()):
                    if now < until:
                        merged[attr] = val
                    else:
                        dev.pending.pop(attr, None)
                by_did[did] = merged
                continue
            async with dev.lock:
                client: HaierLanClient | None = None
                reusable = False
                try:
                    t0 = self._clock()
                    was_cached = dev.json_client is not None and dev.json_client._writer is not None
                    client, reusable = await self._acquire_lan_client_locked(dev)
                    try:
                        attrs = await client.get_status()
                    except Exception:
                        if not (reusable and was_cached):
                            raise
                        await self._drop_json_client_locked(dev)
                        t0 = self._clock()
                        client, reusable = await self._acquire_lan_client_locked(dev)
                        attrs = await client.get_status()
                    self._note_resolved_client(dev, client)
                    wire_ms = max(0.0, (self._clock() - t0) * 1000.0)
                    self._last_op_rtt_ms[did] = wire_ms
                    self._record_rtt(
                        wire_ms,
                        alpha=0.3,
                        preserve_existing=False,
                        clock=self._clock,
                    )
                    if "dual_heater_lock" in profile_key_index(self._profile_for_dev(dev)):
                        dev.attrs["dual_heater_lock"] = bool(dev.cfg.dual_heater_lock)
                    self._apply_attr_updates(dev, attrs, now=self._clock(), publish=False)
                    by_did[did] = dict(dev.attrs)
                    self._set_dev_online(dev, True)
                except Exception as err:
                    if reusable:
                        await self._drop_json_client_locked(dev)
                    self._set_dev_online(dev, False)
                    self._record_error(err)
                    raise TransportError(str(err)) from err
                finally:
                    if client is not None and not reusable:
                        await client.close()

        out: list[PropValue] = []
        for k in keys_list:
            dev = self._devs[k.did]
            prof = self._profile_for_dev(dev)
            idx = k.piid - 1
            val = None
            if k.siid in (1, 2) and 0 <= idx < len(prof.attrs):
                val = by_did[k.did].get(prof.attrs[idx].key)
            pv = PropValue(key=k, value=val, code=0, source=self.kind)
            out.append(pv)
        return out

    async def _handle_lock_or_guard_locked(
        self, dev: _HaierDev, key: PropKey, value: Any, spec: HaierAttrSpec
    ) -> PropValue | None:
        if spec.key == "dual_heater_lock":
            lock_on = bool(value)
            changed_lock = dev.cfg.dual_heater_lock != lock_on
            dev.cfg.dual_heater_lock = lock_on
            dev.attrs["dual_heater_lock"] = lock_on
            if changed_lock and callable(self._persist):
                res = self._persist("haier_locks", {dev.info.did: lock_on})
                if inspect.isawaitable(res):
                    await res
            pv = PropValue(key=key, value=lock_on, code=0, source=self.kind)
            self.bus.publish(PROP, pv)
            if lock_on and (
                bool(dev.attrs.get("dual_heater")) or dev.attrs.get("mode") == "dual_heat"
            ):
                with contextlib.suppress(Exception):
                    await self._send_dual_heater_off_locked(dev)
            return pv
        if dev.cfg.dual_heater_lock and _is_dual_heat_value(spec.key, value):
            self._reset_dual_heater_state(dev)
            coerced: Any = False if spec.key == "dual_heater" else "heat_pump"
            return PropValue(key=key, value=coerced, code=0, source=self.kind)
        return None
    def _mark_cloud_powered_on(self, dev: _HaierDev, prof: HaierProfile) -> None:
        for idx, attr_spec in enumerate(prof.attrs, 1):
            if attr_spec.key in ("on_off_status", "power"):
                dev.attrs[attr_spec.key] = True
                self.bus.publish(
                    PROP,
                    PropValue(
                        key=PropKey(dev.info.did, 2, idx),
                        value=True,
                        code=0,
                        source=self.kind,
                    ),
                )

    @staticmethod
    def _can_uss_write(dev: _HaierDev, attr_name: str, *, is_lhpa200: bool) -> bool:
        if is_lhpa200 and attr_name in _USS_WRITABLE_ATTRS:
            return True
        return bool(
            dev.session is not None
            and getattr(dev.session, "has_raw_baseline", False)
            and supports_model_epp_write(dev.cfg.model, attr_name)
        )

    async def _send_cloud_prop_locked(
        self,
        dev: _HaierDev,
        key: PropKey,
        spec: HaierAttrSpec,
        norm_val: Any,
        cloud_id: str,
        *,
        publish: bool = True,
    ) -> PropValue:
        if not spec.cloud_key or self._cloud_ws is None or not self._cloud_ws.connected:
            raise TransportError("haier cloud session not connected for digital-model control")
        prof = self._profile_for_dev(dev)
        by_cloud = cloud_attr_index(prof)
        on_specs = by_cloud.get("onOffStatus") or ()
        on_wire_val: Any = encode_cloud_value(on_specs[0], True) if on_specs else True
        is_off = dev.attrs.get("on_off_status") is False or dev.attrs.get("power") is False
        delay_s = 0
        merged_power_on = False
        if spec.cloud_key == "heatingMode" and is_off:
            on_ok = await self._cloud_ws.send_command(cloud_id, {"onOffStatus": on_wire_val})
            if on_ok:
                delay_s = 3
                self._mark_cloud_powered_on(dev, prof)
        cmd_args: dict[str, Any] = {spec.cloud_key: encode_cloud_value(spec, norm_val)}
        if spec.cloud_key == "operationMode" and is_off and str(norm_val).strip().lower() != "off":
            # Merge power-on + mode into one BatchCmdReq to avoid A00007 while device is off.
            cmd_args["onOffStatus"] = on_wire_val
            merged_power_on = True
        mirrored_spec: HaierAttrSpec | None = None
        mirror_ckey = _MIRROR_CLOUD_KEYS.get(spec.cloud_key)
        mirror_key = _MIRROR_ATTR_KEYS.get(spec.key)
        if mirror_ckey or mirror_key:
            if mirror_ckey and mirror_ckey in by_cloud:
                mirrored_spec = by_cloud[mirror_ckey][0]
            elif mirror_key:
                hit = profile_key_index(prof).get(mirror_key)
                if hit is not None and hit[1].cloud_key:
                    mirrored_spec = hit[1]
            if mirrored_spec is not None and mirrored_spec.writable and mirrored_spec.cloud_key:
                cmd_args[mirrored_spec.cloud_key] = encode_cloud_value(mirrored_spec, norm_val)
        if delay_s > 0 and (
            isinstance(self._cloud_ws, HaierCloudWsSession)
            or "delay_seconds" in inspect.signature(self._cloud_ws.send_command).parameters
        ):
            ok = await self._cloud_ws.send_command(cloud_id, cmd_args, delay_seconds=delay_s)
        else:
            ok = await self._cloud_ws.send_command(cloud_id, cmd_args)
        if not ok:
            raise TransportError("haier cloud command failed")
        if merged_power_on:
            self._mark_cloud_powered_on(dev, prof)
        dev.attrs[spec.key] = norm_val
        pv = PropValue(key=key, value=norm_val, code=0, source=self.kind)
        if publish:
            self.bus.publish(PROP, pv)
        self._sync_paired_attrs(dev, spec.key, norm_val, publish=True)
        if mirrored_spec is not None and mirrored_spec.cloud_key in cmd_args:
            dev.attrs[mirrored_spec.key] = norm_val
            self._publish_attr(dev, mirrored_spec.key, norm_val)
        return pv
    async def set_props(self, values: Iterable[PropValue | tuple[PropKey, Any]]) -> list[PropValue]:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        parsed: list[tuple[PropKey, Any, _HaierDev, Any]] = []
        for item in values:
            key, value = (item.key, item.value) if isinstance(item, PropValue) else item
            dev = self._devs.get(key.did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {key.did}")
            prof = self._profile_for_dev(dev)
            idx = key.piid - 1
            if key.siid not in (1, 2) or not (0 <= idx < len(prof.attrs)):
                raise NotSupported(f"haier: invalid property index {key.siid}.{key.piid}")
            spec = prof.attrs[idx]
            if not spec.writable:
                raise NotSupported(f"haier attribute not writable: {spec.key}")
            value = _clamp_spec_value(spec, value)
            parsed.append((key, value, dev, spec))

        by_did: dict[str, list[tuple[PropKey, Any, _HaierDev, Any]]] = {}
        for entry in parsed:
            by_did.setdefault(entry[0].did, []).append(entry)

        results: dict[PropKey, PropValue] = {}

        async def _write_did(did: str, items: list[tuple[PropKey, Any, _HaierDev, Any]]) -> None:
            dev = self._devs[did]
            cloud_id = dev.cfg.mac or did.removeprefix("haier:")
            is_lhpa200 = self._is_lhpa200(dev)
            if dev.session is not None:
                async with dev.lock:
                    for key, value, _, spec in items:
                        handled = await self._handle_lock_or_guard_locked(dev, key, value, spec)
                        if handled is not None:
                            results[key] = handled
                            continue
                        attr_name = spec.key
                        if (
                            attr_name == "power"
                            and dev.session.connected
                            and attr_name not in dev.pending
                            and attr_name in dev.attrs
                            and bool(dev.attrs[attr_name]) == bool(value)
                        ):
                            results[key] = PropValue(
                                key=key, value=bool(value), code=0, source=self.kind
                            )
                            continue
                        norm_val = _norm_mode_value(is_lhpa200, attr_name, value)
                        use_uss = self._can_uss_write(dev, attr_name, is_lhpa200=is_lhpa200)
                        if not use_uss:
                            if not spec.cloud_key or self._cloud_ws is None or not self._cloud_ws.connected:
                                raise TransportError("haier cloud session not connected for digital-model control")
                        dev.pending[attr_name] = (norm_val, self._clock() + self._confirm_window)
                        opt_pv = PropValue(key=key, value=norm_val, code=0, source=self.kind)
                        self.bus.publish(PROP, opt_pv)
                        self._arm(dev)
                        if not use_uss:
                            try:
                                results[key] = await self._send_cloud_prop_locked(
                                    dev, key, spec, norm_val, cloud_id, publish=False
                                )
                            except Exception as err:
                                dev.pending.pop(attr_name, None)
                                if attr_name in dev.attrs:
                                    self.bus.publish(
                                        PROP,
                                        PropValue(
                                            key=key, value=dev.attrs[attr_name], code=0, source=self.kind
                                        ),
                                    )
                                self._record_error(err)
                                raise TransportError(str(err)) from err
                            continue
                        try:
                            t_cmd = self._clock()
                            attrs = await dev.session.send_command(
                                attr_name, value, timeout=dev.cfg.timeout
                            )
                            cmd_ms = max(0.0, (self._clock() - t_cmd) * 1000.0)
                            link_rtt = (
                                self.health.rtt_ms_ewma
                                if self.health.rtt_ms_ewma is not None
                                else getattr(dev.session, "last_rtt_ms", None)
                            )
                            self._last_op_rtt_ms[did] = (
                                min(cmd_ms, float(link_rtt))
                                if (
                                    not isinstance(link_rtt, bool)
                                    and isinstance(link_rtt, (int, float))
                                    and math.isfinite(float(link_rtt))
                                    and link_rtt > 0.0
                                )
                                else cmd_ms
                            )
                            dev.attrs.update(attrs)
                            final_val = dev.attrs.get(attr_name, norm_val)
                            if final_val == norm_val:
                                dev.pending.pop(attr_name, None)
                            res_pv = PropValue(key=key, value=final_val, code=0, source=self.kind)
                            if final_val != norm_val:
                                self.bus.publish(PROP, res_pv)
                            self._sync_paired_attrs(dev, attr_name, final_val, publish=True)
                            results[key] = res_pv
                        except NotSupported:
                            dev.pending.pop(attr_name, None)
                            raise
                        except Exception as err:
                            if spec.cloud_key and self._cloud_ws is not None and self._cloud_ws.connected:
                                with contextlib.suppress(Exception):
                                    if await self._cloud_ws.send_command(
                                        cloud_id, {spec.cloud_key: encode_cloud_value(spec, norm_val)}
                                    ):
                                        dev.attrs[attr_name] = norm_val
                                        self._sync_paired_attrs(dev, attr_name, norm_val, publish=True)
                                        results[key] = opt_pv
                                        continue
                            dev.pending.pop(attr_name, None)
                            if attr_name in dev.attrs:
                                self.bus.publish(
                                    PROP,
                                    PropValue(
                                        key=key, value=dev.attrs[attr_name], code=0, source=self.kind
                                    ),
                                )
                            self._record_error(err)
                            raise TransportError(str(err)) from err
                return

            async with dev.lock:
                eff_proto = (dev.resolved_proto or dev.cfg.protocol).strip().lower()
                if eff_proto == "uss":
                    try:
                        for key, value, _, spec in items:
                            handled = await self._handle_lock_or_guard_locked(dev, key, value, spec)
                            if handled is not None:
                                results[key] = handled
                                continue
                            attr_name = spec.key
                            norm_val = _norm_mode_value(is_lhpa200, attr_name, value)
                            if not (is_lhpa200 and attr_name in _USS_WRITABLE_ATTRS):
                                results[key] = await self._send_cloud_prop_locked(
                                    dev, key, spec, norm_val, cloud_id
                                )
                                continue
                            attrs, _kv = await uss_set_property(
                                dev.cfg.host,
                                dev.cfg.mac,
                                dev.cfg.key,
                                attr_name,
                                value,
                                port=dev.cfg.port,
                                timeout=dev.cfg.timeout,
                                model=dev.cfg.model,
                            )
                            dev.attrs.update(attrs)
                            final_val = dev.attrs.get(attr_name, norm_val)
                            results[key] = self._publish_and_sync_prop(dev, key, attr_name, final_val)
                    except NotSupported:
                        raise
                    except Exception as err:
                        self._set_dev_online(dev, False)
                        self._record_error(err)
                        raise TransportError(str(err)) from err
                    return

                cloud_ready = bool(self._cloud_ws is not None and self._cloud_ws.connected)
                use_lan_json = (
                    eff_proto == "uhome_json"
                    or (dev.json_client is not None and dev.json_client._writer is not None)
                    or not cloud_ready
                )
                lan_items = []
                for key, value, _, spec in items:
                    handled = await self._handle_lock_or_guard_locked(dev, key, value, spec)
                    if handled is not None:
                        results[key] = handled
                        continue
                    attr_name = spec.key
                    norm_val = _norm_mode_value(is_lhpa200, attr_name, value)
                    if not use_lan_json and not (is_lhpa200 and attr_name in _USS_WRITABLE_ATTRS) and spec.cloud_key and cloud_ready:
                        results[key] = await self._send_cloud_prop_locked(
                            dev, key, spec, norm_val, cloud_id
                        )
                        continue
                    lan_items.append((key, value, attr_name, norm_val, spec))
                if not lan_items:
                    return

                dev_prof = self._profile_for_dev(dev)
                client: HaierLanClient | None = None
                reusable = False
                try:
                    was_cached = dev.json_client is not None and dev.json_client._writer is not None
                    client, reusable = await self._acquire_lan_client_locked(dev)
                    self._note_resolved_client(dev, client)
                    for idx_item, (key, value, attr_name, norm_val, _spec) in enumerate(lan_items):
                        t_cmd = self._clock()
                        try:
                            rsp = await client.set_property(attr_name, value, profile=dev_prof)
                        except NotSupported:
                            raise
                        except Exception:
                            if not (reusable and was_cached and idx_item == 0):
                                raise
                            await self._drop_json_client_locked(dev)
                            t_cmd = self._clock()
                            client, reusable = await self._acquire_lan_client_locked(dev)
                            self._note_resolved_client(dev, client)
                            rsp = await client.set_property(attr_name, value, profile=dev_prof)
                        self._last_op_rtt_ms[did] = max(0.0, (self._clock() - t_cmd) * 1000.0)
                        if isinstance(rsp, dict):
                            rc = rsp.get("code")
                            if (
                                rsp.get("ok") is False
                                or (isinstance(rc, int) and not isinstance(rc, bool) and rc != 0)
                                or rsp.get("error")
                            ):
                                raise TransportError(
                                    f"haier set rejected: {rsp.get('error') or rc or 'ok=False'}"
                                )
                            if isinstance(rsp.get("attrs"), dict):
                                dev.attrs.update(rsp["attrs"])
                        dev.attrs[attr_name] = (
                            dev.attrs.get(attr_name, norm_val) if client._proto == "uss" else norm_val
                        )
                        final_val = dev.attrs[attr_name]
                        results[key] = self._publish_and_sync_prop(dev, key, attr_name, final_val)
                except NotSupported:
                    raise
                except Exception as err:
                    if reusable:
                        await self._drop_json_client_locked(dev)
                    pending_items = [row for row in lan_items if row[0] not in results]
                    if (
                        cloud_ready
                        and pending_items
                        and all(bool(row[4].cloud_key) for row in pending_items)
                    ):
                        for key, _value, _attr_name, norm_val, spec in pending_items:
                            results[key] = await self._send_cloud_prop_locked(
                                dev, key, spec, norm_val, cloud_id
                            )
                    else:
                        self._set_dev_online(dev, False)
                        self._record_error(err)
                        raise TransportError(str(err)) from err
                finally:
                    if client is not None and not reusable:
                        await client.close()

        if len(by_did) == 1:
            did, items = next(iter(by_did.items()))
            await _write_did(did, items)
        elif by_did:
            outcomes = await asyncio.gather(
                *(_write_did(did, items) for did, items in by_did.items()),
                return_exceptions=True,
            )
            for err in outcomes:
                if isinstance(err, BaseException):
                    raise err
        return [results[key] for key, _, _, _ in parsed]
    async def call_action(self, call: ActionCall) -> Any:
        dev = self._devs.get(call.did)
        if dev is None:
            raise NotSupported(f"haier: unknown device {call.did}")
        if call.siid == 2:
            prof = self._profile_for_dev(dev)
            idx = call.aiid - 1
            if 0 <= idx < len(prof.actions):
                _akey, _aname, ckey = prof.actions[idx]
                if self._cloud_ws is not None and self._cloud_ws.connected:
                    cloud_id = dev.cfg.mac or call.did.removeprefix("haier:")
                    arg: Any = ckey if ckey == "stopCurrentAlarm" else True
                    if await self._cloud_ws.send_command(cloud_id, {ckey: arg}):
                        return {"ok": True}
                raise TransportError(f"haier cloud session not connected for action {ckey}")
        raise NotSupported(f"haier: action {call.siid}.{call.aiid} not supported")
