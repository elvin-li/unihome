"""Haier local LAN (uHome TCP 56800) client, probe helper, and UniHome transport."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
import logging
import time
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, Transport, TransportError

from .profiles import profile_for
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

_LOG = logging.getLogger(__name__)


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


@dataclass(slots=True)
class _HaierDev:
    info: DeviceInfo
    cfg: HaierLanConfig
    attrs: dict[str, Any] = field(default_factory=dict)
    online: bool | None = None


class HaierLanClient:
    """Async TCP client speaking framed uHome LAN packets on port 56800."""

    def __init__(self, cfg: HaierLanConfig) -> None:
        self.cfg = cfg
        self._aes_key = derive_aes_key(cfg.key)
        self._seq = 0
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._recv_buf = bytearray()

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFF
        return self._seq or 1

    async def connect(self) -> dict[str, Any]:
        """Open TCP connection and execute hello/hello_ack handshake."""
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.cfg.host, self.cfg.port),
            timeout=self.cfg.timeout,
        )
        return await self._exchange(MSG_HELLO, build_hello_payload(self.cfg.mac), expect=MSG_HELLO_ACK)

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        self._reader = None
        self._recv_buf.clear()
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:
                pass

    async def get_status(self) -> dict[str, Any]:
        """Request current appliance attribute map."""
        rsp = await self._exchange(MSG_STATUS_REQ, build_status_payload(self.cfg.mac), expect=MSG_STATUS_RSP)
        attrs = rsp.get("attrs")
        return dict(attrs) if isinstance(attrs, dict) else dict(rsp)

    async def set_property(self, attr: str, value: Any) -> dict[str, Any]:
        """Write a writable attribute and return updated appliance state."""
        prof = profile_for(self.cfg.model)
        spec = next((a for a in prof.attrs if a.key == attr), None)
        if spec is None or not spec.writable:
            raise NotSupported(f"haier attribute not writable: {attr}")
        if spec.min_value is not None and isinstance(value, (int, float)):
            value = max(spec.min_value, min(spec.max_value or value, float(value)))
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

        deadline = time.monotonic() + self.cfg.timeout
        while True:
            rem = max(0.05, deadline - time.monotonic())
            chunk = await asyncio.wait_for(self._reader.read(4096), timeout=rem)
            if not chunk:
                raise TransportError("haier peer closed TCP connection")
            self._recv_buf.extend(chunk)
            try:
                frame, consumed = unpack_frame(bytes(self._recv_buf), aes_key=self._aes_key)
            except HaierProtocolError as err:
                if "incomplete" in str(err) or "truncated" in str(err):
                    continue
                self._recv_buf.clear()
                raise TransportError(str(err)) from err
            del self._recv_buf[:consumed]
            if frame.msg_type != expect:
                raise TransportError(f"unexpected haier reply type 0x{frame.msg_type:02x}")
            return decode_json_payload(frame)


async def probe_haier_lan(
    host: str,
    *,
    port: int = UHOME_PORT,
    mac: str = "",
    key: str = "",
    model: str = "LHPA200-1.0HU1",
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Read-only probe of a Haier uHome LAN endpoint."""
    cfg = HaierLanConfig(host=host.strip(), port=int(port), mac=mac.strip(), key=key, model=model, timeout=timeout)
    client = HaierLanClient(cfg)
    try:
        hello = await client.connect()
        status = await client.get_status()
        resolved_model = str(hello.get("model") or model)
        return {
            "reachable": True,
            "host": cfg.host,
            "port": cfg.port,
            "mac": str(hello.get("mac") or cfg.mac),
            "model": resolved_model,
            "attrs": status,
            "error": "",
        }
    except Exception as err:
        return {
            "reachable": False,
            "host": cfg.host,
            "port": cfg.port,
            "mac": cfg.mac,
            "model": cfg.model,
            "attrs": {},
            "error": str(err) or type(err).__name__,
        }
    finally:
        await client.close()


class HaierLanTransport(Transport):
    """UniHome local LAN transport for Haier appliances on TCP 56800."""

    kind = TransportKind.MIIO_LAN
    supports_push = False

    def __init__(self, bus: EventBus, configs: Iterable[HaierLanConfig] = ()) -> None:
        super().__init__(bus)
        self._devs: dict[str, _HaierDev] = {}
        for cfg in configs:
            did = f"haier:{cfg.mac or cfg.host}"
            info = DeviceInfo(
                did=did,
                model=cfg.model,
                name=cfg.name or profile_for(cfg.model).title,
                ip=cfg.host,
                mac=cfg.mac,
                protocol="haier_lan",
            )
            self._devs[did] = _HaierDev(info=info, cfg=cfg)
        self._started = False

    async def start(self) -> None:
        self._started = True
        self.health.state = "connected" if self._devs else "idle"
        self.health.connected = bool(self._devs)
        if self._devs:
            self.bus.publish(DEVICES, (self.kind, list(self._devs.values())))

    async def stop(self) -> None:
        self._started = False
        self.health.state = "disabled"
        self.health.connected = False

    async def list_devices(self) -> list[DeviceInfo]:
        return [d.info for d in self._devs.values()]

    def can_reach(self, did: str) -> bool:
        return self._started and did in self._devs

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys_list = list(keys)
        by_did: dict[str, dict[str, Any]] = {}
        for did in {k.did for k in keys_list}:
            dev = self._devs.get(did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {did}")
            client = HaierLanClient(dev.cfg)
            try:
                t0 = time.monotonic()
                await client.connect()
                attrs = await client.get_status()
                self.health.rtt_ms_ewma = (time.monotonic() - t0) * 1000.0
                self.health.last_ok = time.time()
                dev.attrs = attrs
                by_did[did] = attrs
                if dev.online is not True:
                    dev.online = True
                    self.bus.publish(AVAILABILITY, (did, True, self.kind))
            except Exception as err:
                self.health.errors += 1
                self.health.last_error = str(err)
                raise TransportError(str(err)) from err
            finally:
                await client.close()

        out: list[PropValue] = []
        for k in keys_list:
            dev = self._devs[k.did]
            prof = profile_for(dev.cfg.model)
            idx = k.piid - 1
            val = None
            if 0 <= idx < len(prof.attrs):
                val = by_did[k.did].get(prof.attrs[idx].key)
            pv = PropValue(key=k, value=val, code=0, source=self.kind)
            self.bus.publish(PROP, pv)
            out.append(pv)
        return out

    async def set_props(self, values: Iterable[PropValue | tuple[PropKey, Any]]) -> list[PropValue]:
        out: list[PropValue] = []
        for item in values:
            key, value = (item.key, item.value) if isinstance(item, PropValue) else item
            dev = self._devs.get(key.did)
            if dev is None:
                raise NotSupported(f"haier: unknown device {key.did}")
            prof = profile_for(dev.cfg.model)
            idx = key.piid - 1
            if not (0 <= idx < len(prof.attrs)):
                raise NotSupported(f"haier: invalid property index {key.piid}")
            attr_name = prof.attrs[idx].key
            client = HaierLanClient(dev.cfg)
            try:
                await client.connect()
                await client.set_property(attr_name, value)
                dev.attrs[attr_name] = value
                pv = PropValue(key=key, value=value, code=0, source=self.kind)
                self.bus.publish(PROP, pv)
                out.append(pv)
            finally:
                await client.close()
        return out

    async def call_action(self, call: ActionCall) -> Any:
        raise NotSupported(f"haier: action {call.siid}.{call.aiid} not supported")
