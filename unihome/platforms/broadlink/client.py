"""Async UDP port 80 discovery, probe, and session client for Broadlink / AUX LAN devices."""
from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import build_discovery_targets, norm_mac_compact

from . import converter as C
from . import protocol as P


@dataclass(slots=True)
class BroadlinkConfig:
    """Connection and polling configuration for one Broadlink / AUX LAN device."""

    host: str
    port: int = P.BROADLINK_PORT
    mac: str = ""
    devtype: int = 0x4E2A
    name: str = ""
    model: str = ""
    timeout: float = 2.2
    poll_interval: float = 4.0
    confirm_window: float = 6.0


@dataclass(frozen=True, slots=True)
class BroadlinkDiscoveryInfo:
    """One Broadlink / AUX device discovered via UDP ``0x30``-byte hello."""

    host: str
    port: int
    devtype: int
    mac: str
    name: str
    is_locked: bool
    model: str
    kind: str


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.replies: list[tuple[bytes, tuple[str, int]]] = []

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.replies.append((bytes(data), (str(addr[0]), int(addr[1]))))


class _RpcDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.transport: asyncio.DatagramTransport | None = None
        self.waiter: asyncio.Future[bytes] | None = None
        self.error: Exception | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.waiter is not None and not self.waiter.done():
            self.waiter.set_result(bytes(data))

    def error_received(self, exc: Exception) -> None:
        self.error = exc
        if self.waiter is not None and not self.waiter.done():
            self.waiter.set_exception(exc)


def _model_for_devtype(devtype: int, explicit_model: str = "") -> str:
    if explicit_model:
        return explicit_model
    return C.MODEL_AC if P.is_hvac_devtype(devtype) else C.MODEL_PLUG


async def async_discover_broadlink(
    hosts: Iterable[str] = (),
    timeout: float = 1.6,
    *,
    port: int = P.BROADLINK_PORT,
    include_broadcast: bool | None = None,
) -> list[BroadlinkDiscoveryInfo]:
    """Discover Broadlink / AUX LAN devices by sending the ``0x30``-byte hello to UDP 80."""
    explicit: list[str] = []
    seen_hosts: set[str] = set()
    for raw_host in hosts:
        hs = str(raw_host or "").strip()
        if hs and hs not in seen_hosts:
            seen_hosts.add(hs)
            explicit.append(hs)

    if explicit and include_broadcast is not True:
        targets = explicit
    else:
        targets = build_discovery_targets(explicit)

    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        _DiscoveryProtocol,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        sockname = transport.get_extra_info("sockname") or ("0.0.0.0", 0)
        hello = P.build_hello_packet(local_ip=str(sockname[0]), local_port=int(sockname[1]))
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(hello, (target, int(port)))
        await asyncio.sleep(max(0.05, float(timeout)))
    finally:
        transport.close()

    found: dict[tuple[str, str, int], BroadlinkDiscoveryInfo] = {}
    for data, addr in proto.replies:
        try:
            parsed = P.parse_hello_response(data, host=addr[0], port=addr[1])
        except P.BroadlinkProtocolError:
            continue
        mac_hex = parsed.mac_hex
        key = (mac_hex, addr[0], parsed.devtype)
        found[key] = BroadlinkDiscoveryInfo(
            host=addr[0],
            port=addr[1],
            devtype=parsed.devtype,
            mac=mac_hex,
            name=parsed.name,
            is_locked=parsed.is_locked,
            model=_model_for_devtype(parsed.devtype),
            kind=P.devtype_kind(parsed.devtype),
        )
    return list(found.values())


class BroadlinkLanClient:
    """Async UDP client for Broadlink / AUX HVAC and Broadlink Smart Plug devices."""

    def __init__(
        self,
        cfg: BroadlinkConfig,
        *,
        create_endpoint: Callable[..., Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._create_endpoint = create_endpoint
        self.devtype: int = int(cfg.devtype)
        self.mac: str = norm_mac_compact(cfg.mac) if cfg.mac else ""
        self.name: str = cfg.name
        self.is_locked: bool = False
        self.session_id: int = 0
        self._session_key: bytes = P.INIT_KEY
        self._authenticated: bool = False
        self._count: int = random.randint(0x8000, 0xFFFF)
        self._lock = asyncio.Lock()

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    @property
    def resolved_model(self) -> str:
        return _model_for_devtype(self.devtype, self.cfg.model)

    def _next_count(self) -> int:
        self._count = ((self._count + 1) | 0x8000) & 0xFFFF
        return self._count

    async def _udp_exchange(
        self,
        packet_fn: Callable[[str, int], bytes],
    ) -> bytes:
        loop = asyncio.get_running_loop()
        if self._create_endpoint is not None:
            transport, proto = await self._create_endpoint(
                lambda: _RpcDatagramProtocol(loop),
                remote_addr=(self.cfg.host, int(self.cfg.port)),
            )
        else:
            transport, proto = await loop.create_datagram_endpoint(
                lambda: _RpcDatagramProtocol(loop),
                remote_addr=(self.cfg.host, int(self.cfg.port)),
            )
        try:
            sockname = transport.get_extra_info("sockname") or ("0.0.0.0", 0)
            payload = packet_fn(str(sockname[0]), int(sockname[1]))
            fut: asyncio.Future[bytes] = loop.create_future()
            proto.waiter = fut
            transport.sendto(payload)
            return await asyncio.wait_for(fut, timeout=max(0.1, float(self.cfg.timeout)))
        finally:
            transport.close()

    async def hello(self) -> P.HelloResponse:
        """Send a ``0x30``-byte UDP hello packet to the configured host and update metadata."""
        async with self._lock:
            resp = await self._udp_exchange(
                lambda lip, lport: P.build_hello_packet(local_ip=lip, local_port=lport)
            )
        parsed = P.parse_hello_response(resp, host=self.cfg.host, port=int(self.cfg.port))
        self.devtype = parsed.devtype
        self.mac = parsed.mac_hex
        if parsed.name:
            self.name = parsed.name
        self.is_locked = parsed.is_locked
        return parsed

    async def auth(self) -> P.AuthSession:
        """Execute ``0x0065`` zero-account local auth and capture session ID and AES key."""
        if not self.mac:
            await self.hello()
        async with self._lock:
            self.session_id = 0
            self._session_key = P.INIT_KEY
            self._authenticated = False
            req = P.pack_packet(
                self.devtype,
                P.PACKET_AUTH,
                self._next_count(),
                self.mac,
                0,
                P.build_auth_payload(),
                key=P.INIT_KEY,
                iv=P.INIT_IV,
            )
            resp = await self._udp_exchange(lambda _lip, _lport: req)
            pkt = P.unpack_packet(resp, key=P.INIT_KEY, iv=P.INIT_IV)
            session = P.parse_auth_payload(pkt.payload)
            self.session_id = session.device_id
            self._session_key = session.session_key
            self._authenticated = True
            return session

    async def _send_cmd(self, payload: bytes, *, retry_auth: bool = True) -> P.BroadlinkPacket:
        if not self._authenticated:
            await self.auth()
        try:
            async with self._lock:
                req = P.pack_packet(
                    self.devtype,
                    P.PACKET_CMD,
                    self._next_count(),
                    self.mac,
                    self.session_id,
                    payload,
                    key=self._session_key,
                    iv=P.INIT_IV,
                )
                resp = await self._udp_exchange(lambda _lip, _lport: req)
                return P.unpack_packet(resp, key=self._session_key, iv=P.INIT_IV)
        except P.BroadlinkProtocolError:
            if not retry_auth:
                raise
            self._authenticated = False
            await self.auth()
            return await self._send_cmd(payload, retry_auth=False)

    # ------------------------------------------------------------------ AUX HVAC

    async def get_ac_state(self) -> P.AuxHvacState:
        """Query AUX / Broadlink HVAC operating state (``cmd=1``)."""
        pkt = await self._send_cmd(P.build_aux_get_state())
        return P.parse_aux_state_response(pkt.payload)

    async def get_ac_info(self) -> P.AuxAcInfo:
        """Query AUX / Broadlink HVAC ambient temperature telemetry (``cmd=2``)."""
        pkt = await self._send_cmd(P.build_aux_get_ac_info())
        return P.parse_aux_ac_info_response(pkt.payload)

    async def set_ac_state(self, state: P.AuxHvacState) -> P.AuxHvacState:
        """Write AUX / Broadlink HVAC operating state (``cmd=0``) and parse echo."""
        pkt = await self._send_cmd(P.build_aux_set_state(state))
        return P.parse_aux_state_response(pkt.payload)

    # ------------------------------------------------------------------ Smart Plugs

    async def check_power(self) -> P.PlugState:
        """Query smart plug power state (and SP4/SP4B telemetry when included)."""
        pkt = await self._send_cmd(P.build_plug_check_power(self.devtype))
        return P.parse_plug_power_response(self.devtype, pkt.payload)

    async def set_power(
        self,
        power: bool,
        *,
        nightlight: bool = False,
        sid: int | None = None,
    ) -> P.PlugState:
        """Set smart plug power state (SP2/SP2S/SP3/SP3S/SP4/SP4B/MP1)."""
        pkt = await self._send_cmd(
            P.build_plug_set_power(self.devtype, power, nightlight=nightlight, sid=sid)
        )
        if P.devtype_kind(self.devtype) in ("sp4", "sp4b"):
            return P.parse_plug_power_response(self.devtype, pkt.payload)
        return P.PlugState(power=bool(power))

    async def get_energy(self) -> float | None:
        """Query instantaneous smart plug wattage in W (None when model has no meter)."""
        cmd = P.build_plug_get_energy(self.devtype)
        if cmd is None:
            return None
        pkt = await self._send_cmd(cmd)
        return P.parse_plug_energy_response(self.devtype, pkt.payload)

    async def refresh(self) -> dict[str, Any]:
        """Fetch full current state for either HVAC or smart plug devtypes."""
        if self.resolved_model == C.MODEL_AC:
            state = await self.get_ac_state()
            ac_info: P.AuxAcInfo | None = None
            with contextlib.suppress(P.BroadlinkProtocolError, TimeoutError, OSError):
                ac_info = await self.get_ac_info()
            return {"kind": "hvac", "state": state, "ac_info": ac_info}

        plug = await self.check_power()
        if plug.power_w is None and P.plug_has_energy(self.devtype):
            with contextlib.suppress(P.BroadlinkProtocolError, TimeoutError, OSError):
                watts = await self.get_energy()
                if watts is not None:
                    plug = P.PlugState(
                        power=plug.power,
                        power_w=watts,
                        nightlight=plug.nightlight,
                        sockets=plug.sockets,
                        raw=plug.raw,
                    )
        return {"kind": "plug", "plug": plug}


async def probe_broadlink_lan(
    host: str,
    port: int = P.BROADLINK_PORT,
    mac: str = "",
    devtype: int = 0x4E2A,
    timeout: float = 2.2,
) -> dict[str, Any]:
    """Probe a Broadlink / AUX LAN device over UDP port 80 and return metadata + state."""
    cfg = BroadlinkConfig(
        host=str(host).strip(),
        port=int(port),
        mac=str(mac or "").strip(),
        devtype=int(devtype),
        timeout=float(timeout),
    )
    client = BroadlinkLanClient(cfg)
    try:
        if not cfg.mac:
            await client.hello()
        await client.auth()
        state = await client.refresh()
    except Exception as exc:
        return {
            "reachable": False,
            "host": cfg.host,
            "port": cfg.port,
            "error": str(exc),
        }

    return {
        "reachable": True,
        "host": cfg.host,
        "port": cfg.port,
        "mac": client.mac,
        "devtype": client.devtype,
        "kind": P.devtype_kind(client.devtype),
        "model": client.resolved_model,
        "name": client.name,
        "is_locked": client.is_locked,
        "session_id": client.session_id,
        "state": state,
        "error": "",
    }
