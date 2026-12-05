"""Haier local LAN (uHome TCP 56800) client, probe helper, and UniHome transport."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import contextlib
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, Transport, TransportError

from .profiles import HaierProfile, profile_for, profile_spec_doc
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
    LocalKeyRotatedError,
    async_udiscovery_query,
    uss_read_status,
    uss_set_property,
)

_LOG = logging.getLogger(__name__)
MAX_RECV_BUF = 65536
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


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


@dataclass(slots=True)
class _HaierDev:
    info: DeviceInfo
    cfg: HaierLanConfig
    attrs: dict[str, Any] = field(default_factory=dict)
    online: bool | None = None
    resolved_proto: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _prime_spec(loader: Any, prof: HaierProfile) -> None:
    """Prime *loader* with the synthesized MIoT spec document for *prof* (no I/O)."""
    if loader is None:
        return
    doc = profile_spec_doc(prof)
    prime = getattr(loader, "prime", None)
    if callable(prime):
        prime(prof.urn, doc, model=prof.model)
        return
    cached = getattr(loader, "cached", None)
    if callable(cached) and cached(prof.urn) is not None:
        return
    add = getattr(loader, "add", None)
    if callable(add):
        add(doc, model=prof.model)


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
        self._resolved_mac = cfg.mac.replace(":", "").replace("-", "").strip().upper()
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
                mac = uinfo.device_id.replace(":", "").replace("-", "").strip().upper()
                self._resolved_mac = mac
        attrs, kv = await uss_read_status(
            self.cfg.host,
            mac,
            self.cfg.key,
            port=self.cfg.port,
            timeout=self.cfg.timeout,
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
                    and any(
                        tok in msg
                        for tok in ("plaintext", "CRC16", "invalid frame", "encrypted frame", "unsupported frame", "unexpected haier")
                    )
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
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)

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
            )
            self._uss_attrs = dict(attrs)
            self._localkey_version = kv
            return dict(attrs)
        rsp = await self._exchange(MSG_STATUS_REQ, build_status_payload(self.cfg.mac), expect=MSG_STATUS_RSP)
        attrs = rsp.get("attrs")
        return dict(attrs) if isinstance(attrs, dict) else dict(rsp)

    async def set_property(self, attr: str, value: Any) -> dict[str, Any]:
        """Write a writable attribute and return updated appliance state."""
        prof = profile_for(self.cfg.model)
        spec = next((a for a in prof.attrs if a.key == attr), None)
        if spec is None or not spec.writable:
            raise NotSupported(f"haier attribute not writable: {attr}")
        if not isinstance(value, bool) and isinstance(value, (int, float)):
            fval = float(value)
            if spec.min_value is not None:
                fval = max(spec.min_value, fval)
            if spec.max_value is not None:
                fval = min(spec.max_value, fval)
            value = fval
        if self._proto == "uss":
            attrs, kv = await uss_set_property(
                self.cfg.host,
                self._resolved_mac or self.cfg.mac,
                self.cfg.key,
                attr,
                value,
                port=self.cfg.port,
                timeout=self.cfg.timeout,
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
                try:
                    frame, consumed = unpack_frame(bytes(self._recv_buf), aes_key=self._aes_key)
                except HaierProtocolError as err:
                    if "incomplete" not in str(err) and "truncated" not in str(err):
                        self._recv_buf.clear()
                        raise TransportError(str(err)) from err
                else:
                    del self._recv_buf[:consumed]
                    if frame.msg_type != expect:
                        raise TransportError(f"unexpected haier reply type 0x{frame.msg_type:02x}")
                    if frame.seq not in (0, seq):
                        continue
                    try:
                        return decode_json_payload(frame)
                    except HaierProtocolError as err:
                        raise TransportError(str(err)) from err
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
    supports_push = False
    read_batch = 64

    def __init__(
        self,
        bus: EventBus,
        configs: Iterable[HaierLanConfig] = (),
        *,
        spec_loader: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(bus)
        self._spec_loader = spec_loader
        self._clock = clock
        self._devs: dict[str, _HaierDev] = {}
        first_cfg: HaierLanConfig | None = None
        for cfg in configs:
            if first_cfg is None:
                first_cfg = cfg
            did = f"haier:{cfg.mac or cfg.host}"
            prof = profile_for(cfg.model)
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
            self._devs[did] = _HaierDev(info=info, cfg=cfg)
        if first_cfg is not None:
            self.health.instance_id = f"haier:{first_cfg.host}:{first_cfg.port}"
        self._started = False

    async def start(self) -> None:
        self._started = True
        for dev in self._devs.values():
            _prime_spec(self._spec_loader, profile_for(dev.cfg.model))
        self.health.state = "connected" if self._devs else "idle"
        self.health.connected = bool(self._devs)
        if self._devs:
            self.bus.publish(
                DEVICES,
                DevicesEvent(self.kind, [d.info for d in self._devs.values()], origin=self),
            )

    async def stop(self) -> None:
        self._started = False
        self.health.state = "disabled"
        self.health.connected = False

    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devs.values()]

    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devs

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        keys_list = list(keys)
        by_did: dict[str, dict[str, Any]] = {}
        for did in {k.did for k in keys_list}:
            dev = self._devs.get(did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {did}")
            async with dev.lock:
                cfg = HaierLanConfig(
                    host=dev.cfg.host,
                    port=dev.cfg.port,
                    mac=dev.cfg.mac,
                    key=dev.cfg.key,
                    model=dev.cfg.model,
                    name=dev.cfg.name,
                    timeout=dev.cfg.timeout,
                    protocol=dev.resolved_proto or dev.cfg.protocol,
                )
                client = HaierLanClient(cfg)
                try:
                    t0 = self._clock()
                    await client.connect()
                    attrs = await client.get_status()
                    if client._proto:
                        dev.resolved_proto = client._proto
                    if client._resolved_mac and not dev.cfg.mac:
                        dev.cfg.mac = client._resolved_mac
                    self._record_rtt(
                        (self._clock() - t0) * 1000.0,
                        alpha=0.3,
                        preserve_existing=False,
                        clock=self._clock,
                    )
                    dev.attrs = attrs
                    by_did[did] = attrs
                    if dev.online is not True:
                        dev.online = True
                        self.bus.publish(AVAILABILITY, AvailEvent(did, True, self.kind, origin=self))
                except Exception as err:
                    if dev.online is not False:
                        dev.online = False
                        self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))
                    self._record_error(err)
                    raise TransportError(str(err)) from err
                finally:
                    await client.close()

        out: list[PropValue] = []
        for k in keys_list:
            dev = self._devs[k.did]
            prof = profile_for(dev.cfg.model)
            idx = k.piid - 1
            val = None
            if k.siid in (1, 2) and 0 <= idx < len(prof.attrs):
                val = by_did[k.did].get(prof.attrs[idx].key)
            pv = PropValue(key=k, value=val, code=0, source=self.kind)
            out.append(pv)
        return out

    async def set_props(self, values: Iterable[PropValue | tuple[PropKey, Any]]) -> list[PropValue]:
        if not self._started:
            raise TransportError("haier LAN transport not started")
        parsed: list[tuple[PropKey, Any, _HaierDev, str]] = []
        for item in values:
            key, value = (item.key, item.value) if isinstance(item, PropValue) else item
            dev = self._devs.get(key.did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {key.did}")
            prof = profile_for(dev.cfg.model)
            idx = key.piid - 1
            if key.siid not in (1, 2) or not (0 <= idx < len(prof.attrs)):
                raise NotSupported(f"haier: invalid property index {key.siid}.{key.piid}")
            parsed.append((key, value, dev, prof.attrs[idx].key))

        by_did: dict[str, list[tuple[PropKey, Any, _HaierDev, str]]] = {}
        for entry in parsed:
            by_did.setdefault(entry[0].did, []).append(entry)

        results: dict[PropKey, PropValue] = {}
        for did, items in by_did.items():
            dev = self._devs[did]
            async with dev.lock:
                cfg = HaierLanConfig(
                    host=dev.cfg.host,
                    port=dev.cfg.port,
                    mac=dev.cfg.mac,
                    key=dev.cfg.key,
                    model=dev.cfg.model,
                    name=dev.cfg.name,
                    timeout=dev.cfg.timeout,
                    protocol=dev.resolved_proto or dev.cfg.protocol,
                )
                client = HaierLanClient(cfg)
                try:
                    await client.connect()
                    if client._proto:
                        dev.resolved_proto = client._proto
                    if client._resolved_mac and not dev.cfg.mac:
                        dev.cfg.mac = client._resolved_mac
                    for key, value, _, attr_name in items:
                        rsp = await client.set_property(attr_name, value)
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
                        dev.attrs[attr_name] = dev.attrs.get(attr_name, value) if client._proto == "uss" else value
                        pv = PropValue(key=key, value=dev.attrs[attr_name], code=0, source=self.kind)
                        self.bus.publish(PROP, pv)
                        results[key] = pv
                except NotSupported:
                    raise
                except Exception as err:
                    if dev.online is not False:
                        dev.online = False
                        self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))
                    self._record_error(err)
                    raise TransportError(str(err)) from err
                finally:
                    await client.close()
        return [results[key] for key, _, _, _ in parsed]

    async def call_action(self, call: ActionCall) -> Any:
        raise NotSupported(f"haier: action {call.siid}.{call.aiid} not supported")
