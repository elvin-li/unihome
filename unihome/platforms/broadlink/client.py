"""Async UDP port 80 discovery, probe, and session client for Broadlink / AUX LAN devices."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import (
    SingleWaiterDatagramProtocol,
    norm_mac_compact,
    udp_broadcast_collect,
)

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


async def async_discover_broadlink(
    hosts: Iterable[str] = (),
    timeout: float = 1.6,
    *,
    port: int = P.BROADLINK_PORT,
    include_broadcast: bool | None = None,
) -> list[BroadlinkDiscoveryInfo]:
    """Discover Broadlink / AUX LAN devices by sending the ``0x30``-byte hello to UDP 80."""
    del include_broadcast
    replies = await udp_broadcast_collect(
        (P.build_hello_packet(),),
        port=int(port),
        hosts=hosts,
        timeout=timeout,
    )

    found: dict[tuple[str, str, int], BroadlinkDiscoveryInfo] = {}
    for data, addr in replies:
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


def _model_for_devtype(devtype: int, explicit_model: str = "") -> str:
    if explicit_model:
        return explicit_model
    return C.MODEL_AC if P.is_hvac_devtype(devtype) else C.MODEL_PLUG


# Consecutive BroadlinkProtocolError replies to get_ac_info before giving up on it.
_AC_INFO_MAX_PROTO_ERRORS = 3
# Consecutive timeouts to get_ac_info, before it has ever answered, before giving up.
# Some AUX models silently drop cmd=2; without this every poll pays a UDP timeout.
_AC_INFO_MAX_UNANSWERED_TIMEOUTS = 3
# After that timeout streak, probe cmd=2 once per this many seconds in case it was UDP loss.
_AC_INFO_REPROBE_S = 3600.0
_monotonic = time.monotonic


class BroadlinkLanClient:
    """Async UDP client for Broadlink / AUX HVAC and Broadlink Smart Plug devices."""

    __slots__ = (
        "_ac_info_proto_errors",
        "_ac_info_reprobe_at",
        "_ac_info_supported",
        "_ac_info_timeouts",
        "_authenticated",
        "_count",
        "_create_endpoint",
        "_inbox",
        "_lock",
        "_mac_bytes",
        "_proto",
        "_session_key",
        "_transport",
        "cfg",
        "devtype",
        "is_locked",
        "mac",
        "name",
        "session_id",
    )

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
        try:
            self._mac_bytes: bytes | None = P.parse_mac_bytes(self.mac) if self.mac else None
        except P.BroadlinkProtocolError:
            self._mac_bytes = None
        self.name: str = cfg.name
        self.is_locked: bool = False
        self.session_id: int = 0
        self._session_key: bytes = P.INIT_KEY
        self._authenticated: bool = False
        self._ac_info_supported: bool | None = None
        self._ac_info_proto_errors: int = 0
        self._ac_info_timeouts: int = 0
        # set only when ac_info was disabled by the unanswered-timeout streak
        self._ac_info_reprobe_at: float | None = None
        self._count: int = random.randint(0x8000, 0xFFFF)
        self._lock = asyncio.Lock()
        self._transport: asyncio.DatagramTransport | None = None
        self._proto: SingleWaiterDatagramProtocol | None = None
        self._inbox: deque[bytes] = deque(maxlen=16)

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    @property
    def resolved_model(self) -> str:
        return _model_for_devtype(self.devtype, self.cfg.model)

    def _next_count(self) -> int:
        self._count = ((self._count + 1) | 0x8000) & 0xFFFF
        return self._count

    async def _ensure_endpoint(
        self,
    ) -> tuple[asyncio.DatagramTransport, SingleWaiterDatagramProtocol]:
        if (
            self._transport is not None
            and not getattr(self._transport, "is_closing", lambda: False)()
            and self._proto is not None
        ):
            return self._transport, self._proto
        loop = asyncio.get_running_loop()
        self._inbox.clear()
        proto = SingleWaiterDatagramProtocol(on_push=lambda data, _addr: self._inbox.append(data))
        factory = self._create_endpoint or loop.create_datagram_endpoint
        transport, _ = await asyncio.wait_for(
            factory(lambda: proto, remote_addr=(self.cfg.host, int(self.cfg.port))),
            timeout=max(0.1, float(self.cfg.timeout)),
        )
        self._transport = transport
        self._proto = proto
        return transport, proto

    async def close(self) -> None:
        """Close persistent UDP socket and reset session state."""
        transport, self._transport = self._transport, None
        proto, self._proto = self._proto, None
        self._inbox.clear()
        self._authenticated = False
        if proto is not None and proto._waiter is not None and not proto._waiter.done():
            proto._waiter.cancel()
        if transport is not None:
            transport.close()

    async def _udp_exchange(
        self,
        packet_fn: Callable[[str, int], bytes],
        *,
        expected_count: int | None = None,
    ) -> bytes:
        loop = asyncio.get_running_loop()
        transport, proto = await self._ensure_endpoint()
        sockname = transport.get_extra_info("sockname") or ("0.0.0.0", 0)
        payload = packet_fn(str(sockname[0]), int(sockname[1]))
        deadline = loop.time() + max(0.1, float(self.cfg.timeout))
        self._inbox.clear()
        sent = False
        while True:
            if sent and self._inbox:
                resp = self._inbox.popleft()
            else:
                remaining = deadline - loop.time()
                if remaining <= 0 and sent:
                    raise TimeoutError
                fut: asyncio.Future[bytes] = loop.create_future()
                proto.set_waiter(fut)
                try:
                    if not sent:
                        transport.sendto(payload)
                        sent = True
                    if self._inbox:
                        resp = self._inbox.popleft()
                    else:
                        resp = await asyncio.wait_for(fut, timeout=max(0.001, remaining))
                except TimeoutError:
                    raise
                except OSError:
                    await self.close()
                    raise
                finally:
                    if proto._waiter is fut:
                        proto.set_waiter(None)
            if (
                expected_count is not None
                and len(resp) >= 0x38
                and resp[:8] == P.PACKET_MAGIC
                and int.from_bytes(resp[0x28:0x2A], "little") != expected_count
            ):
                continue
            return resp

    async def _hello_locked(self) -> P.HelloResponse:
        resp = await self._udp_exchange(
            lambda lip, lport: P.build_hello_packet(local_ip=lip, local_port=lport)
        )
        parsed = P.parse_hello_response(resp, host=self.cfg.host, port=int(self.cfg.port))
        self.devtype = parsed.devtype
        self.mac = parsed.mac_hex
        self._mac_bytes = parsed.mac
        if parsed.name:
            self.name = parsed.name
        self.is_locked = parsed.is_locked
        return parsed

    async def hello(self) -> P.HelloResponse:
        """Send a ``0x30``-byte UDP hello packet to the configured host and update metadata."""
        async with self._lock:
            return await self._hello_locked()

    async def _auth_locked(self) -> P.AuthSession:
        if not self.mac:
            await self._hello_locked()
        self.session_id = 0
        self._session_key = P.INIT_KEY
        self._authenticated = False
        auth_count = self._next_count()
        req = P.pack_packet(
            self.devtype,
            P.PACKET_AUTH,
            auth_count,
            self._mac_bytes or self.mac,
            0,
            P.build_auth_payload(),
            key=P.INIT_KEY,
            iv=P.INIT_IV,
        )
        resp = await self._udp_exchange(lambda _lip, _lport: req, expected_count=auth_count)
        pkt = P.unpack_packet(resp, key=P.INIT_KEY, iv=P.INIT_IV)
        session = P.parse_auth_payload(pkt.payload)
        self.session_id = session.device_id
        self._session_key = session.session_key
        self._authenticated = True
        return session

    async def auth(self) -> P.AuthSession:
        """Execute ``0x0065`` zero-account local auth and capture session ID and AES key."""
        async with self._lock:
            return await self._auth_locked()

    async def _send_cmd_locked(self, payload: bytes) -> P.BroadlinkPacket:
        if not self._authenticated:
            await self._auth_locked()
        req_count = self._next_count()
        req = P.pack_packet(
            self.devtype,
            P.PACKET_CMD,
            req_count,
            self._mac_bytes or self.mac,
            self.session_id,
            payload,
            key=self._session_key,
            iv=P.INIT_IV,
        )
        resp = await self._udp_exchange(lambda _lip, _lport: req, expected_count=req_count)
        pkt = P.unpack_packet(resp, key=self._session_key, iv=P.INIT_IV)
        if pkt.count != req_count:
            raise P.BroadlinkProtocolError(
                f"unexpected response count {pkt.count:#06x} != {req_count:#06x}"
            )
        return pkt

    async def _send_cmd(self, payload: bytes, *, retry_auth: bool = True) -> P.BroadlinkPacket:
        async with self._lock:
            try:
                return await self._send_cmd_locked(payload)
            except P.BroadlinkProtocolError:
                if not retry_auth:
                    raise
                self._authenticated = False
                return await self._send_cmd_locked(payload)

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
            reprobe_at = self._ac_info_reprobe_at
            reprobe = (
                self._ac_info_supported is False
                and reprobe_at is not None
                and _monotonic() >= reprobe_at
            )
            if self._ac_info_supported is not False or reprobe:
                try:
                    ac_info = await self.get_ac_info()
                    self._ac_info_supported = True
                    self._ac_info_proto_errors = 0
                    self._ac_info_timeouts = 0
                    self._ac_info_reprobe_at = None
                except P.BroadlinkProtocolError:
                    # Only repeated explicit protocol/parse failures mean the unit
                    # lacks cmd=2; a single bad frame must not disable it forever.
                    self._ac_info_proto_errors += 1
                    if self._ac_info_proto_errors >= _AC_INFO_MAX_PROTO_ERRORS:
                        self._ac_info_supported = False
                    if reprobe:
                        self._ac_info_reprobe_at = _monotonic() + _AC_INFO_REPROBE_S
                except (TimeoutError, OSError):
                    # A unit that answered cmd=2 before treats this as transient UDP
                    # loss. One that never answered gives up after a timeout streak.
                    if self._ac_info_supported is None:
                        self._ac_info_timeouts += 1
                        if self._ac_info_timeouts >= _AC_INFO_MAX_UNANSWERED_TIMEOUTS:
                            self._ac_info_supported = False
                            self._ac_info_reprobe_at = _monotonic() + _AC_INFO_REPROBE_S
                    elif reprobe:
                        self._ac_info_reprobe_at = _monotonic() + _AC_INFO_REPROBE_S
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
    finally:
        await client.close()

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
