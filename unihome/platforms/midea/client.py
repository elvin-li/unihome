"""Async TCP LAN client (V2 0x5A5A & V3 0x8370) and UDP discovery for Midea appliances."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from unihome.net.engine import configure_tcp_socket, safe_close_writer
from unihome.platforms._lan_common import udp_broadcast_collect

from . import converter as C
from . import protocol as P
from . import security as S


@dataclass(slots=True)
class MideaConfig:
    """Connection settings for one Midea LAN device."""

    host: str
    port: int = S.DEFAULT_PORT
    device_id: int = 0
    device_type: int = P.DeviceType.AIR_CONDITIONER
    version: int | None = None
    token: str = ""
    key: str = ""
    name: str = ""
    sn: str = ""
    ssid: str = ""
    is_fe: bool | None = None
    timeout: float = 2.5
    mac: str = ""
    ble_gateway: str = ""


def _hex_or_bytes(value: str | bytes | None) -> bytes:
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    text = value.strip()
    if not text:
        return b""
    return bytes.fromhex(text)


def _decodes(decoder: Callable[[bytes], Any]) -> Callable[[bytes], bool]:
    """Response matcher: True when *decoder* accepts the frame (skips status pushes)."""

    def _match(frame: bytes) -> bool:
        try:
            decoder(frame)
        except S.MideaProtocolError:
            return False
        return True

    return _match


def _compat_endpoint_factory(fn: Callable[..., Any]) -> Callable[..., Any]:
    async def _factory(
        proto_factory: Any,
        *,
        local_addr: Any = None,
        allow_broadcast: bool = True,
    ) -> Any:
        try:
            return await fn(
                proto_factory,
                local_addr=local_addr,
                allow_broadcast=allow_broadcast,
            )
        except TypeError:
            return await fn(proto_factory, local_addr=local_addr)

    return _factory


async def async_discover_midea(
    hosts: Iterable[str] = (),
    timeout: float = 1.6,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Broadcast/unicast Midea ``DISCOVERY_MSG`` to UDP 6445 & 20086 and decode responses."""
    ep_factory = (
        _compat_endpoint_factory(create_datagram_endpoint)
        if create_datagram_endpoint is not None
        else None
    )
    host_list = tuple(hosts)
    per_port = await asyncio.gather(
        *(
            udp_broadcast_collect(
                (S.DISCOVERY_MSG,),
                port=port,
                hosts=host_list,
                timeout=timeout,
                create_datagram_endpoint=ep_factory,
            )
            for port in S.DISCOVERY_PORTS
        )
    )
    results: dict[tuple[str, int], dict[str, Any]] = {}
    for replies in per_port:
        for data, addr in replies:
            try:
                info = S.decode_discovery_response(data, ip=addr[0])
            except S.MideaProtocolError:
                continue
            results[(info["ip"], int(info["device_id"]))] = info
    return list(results.values())


class MideaLanClient:
    """Async TCP client supporting Midea V2 (0x5A5A) and V3 (0x8370) LAN protocols."""

    __slots__ = (
        "_io_lock",
        "_key",
        "_local_key",
        "_open_connection",
        "_packet_id",
        "_reader",
        "_rx_buf",
        "_token",
        "_writer",
        "device_id",
        "device_type",
        "host",
        "is_fe_format",
        "port",
        "timeout",
        "version",
    )

    def __init__(
        self,
        host: str,
        port: int = S.DEFAULT_PORT,
        *,
        device_id: int = 0,
        device_type: int = P.DeviceType.AIR_CONDITIONER,
        version: int | None = None,
        token: str | bytes = "",
        key: str | bytes = "",
        timeout: float = 2.5,
        is_fe: bool | None = None,
        open_connection: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.device_id = int(device_id)
        self.device_type = int(device_type)
        self._token = _hex_or_bytes(token)
        self._key = _hex_or_bytes(key)
        self.version = (
            int(version)
            if version in (2, 3)
            else (3 if (self._token and self._key) else 2)
        )
        self.timeout = float(timeout)
        self.is_fe_format: bool | None = is_fe
        self._open_connection = open_connection or asyncio.open_connection

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._rx_buf = bytearray()
        self._packet_id = 0
        self._local_key: bytes | None = None
        self._io_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    @property
    def authenticated(self) -> bool:
        if self.version != 3:
            return self.connected
        return self.connected and self._local_key is not None

    def _next_packet_id(self) -> int:
        pid = self._packet_id
        self._packet_id = (self._packet_id + 1) & 0xFFF
        return pid

    async def connect(self) -> None:
        """Open TCP connection and authenticate if protocol version is 3."""
        if self.connected and self.authenticated:
            return
        await self.close()
        try:
            reader, writer = await asyncio.wait_for(
                self._open_connection(self.host, self.port),
                timeout=self.timeout,
            )
        except TimeoutError as exc:
            raise TimeoutError(f"Midea connect timeout to {self.host}:{self.port}") from exc
        except OSError as exc:
            raise ConnectionError(f"Midea connect failed to {self.host}:{self.port}: {exc}") from exc

        try:
            configure_tcp_socket(writer)
        except BaseException:
            await safe_close_writer(writer)
            raise
        self._reader = reader
        self._writer = writer
        self._rx_buf.clear()

        if self.version == 3:
            try:
                await self.authenticate()
            except BaseException:
                await self.close()
                raise

    def _maybe_shrink_rx(self) -> None:
        if not self._rx_buf and self._rx_buf.__sizeof__() > 16384:
            self._rx_buf = bytearray()

    async def close(self) -> None:
        """Close the TCP socket and reset V3 session state."""
        writer = self._writer
        self._reader = None
        self._writer = None
        self._local_key = None
        self._rx_buf.clear()
        self._maybe_shrink_rx()
        await safe_close_writer(writer)

    async def _read_packet_bytes(self) -> bytes:
        assert self._reader is not None
        extractor = S.extract_v3_packet if self.version == 3 else S.extract_v2_packet
        pkt = extractor(self._rx_buf)
        while pkt is None:
            chunk = await asyncio.wait_for(self._reader.read(4096), timeout=self.timeout)
            if not chunk:
                raise ConnectionError(f"Midea peer {self.host}:{self.port} closed connection")
            if len(self._rx_buf) + len(chunk) > 65536:
                self._rx_buf.clear()
                raise S.MideaProtocolError("Midea TCP receive buffer exceeded 64 KiB without valid frame")
            self._rx_buf.extend(chunk)
            pkt = extractor(self._rx_buf)
        self._maybe_shrink_rx()
        return pkt

    async def authenticate(self) -> None:
        """Perform V3 0x8370 handshake using configured token and key."""
        if not self._token or not self._key:
            raise S.MideaAuthError("V3 authentication requires non-empty token and key")
        if not self.connected or self._writer is None:
            raise ConnectionError("Cannot authenticate without an active TCP connection")

        hs = S.encode_v3_handshake(self._next_packet_id(), self._token)
        self._writer.write(hs)
        await asyncio.wait_for(self._writer.drain(), timeout=self.timeout)

        raw = await self._read_packet_bytes()
        ptype, payload = S.decode_v3_packet(raw)
        if ptype != S.V3PacketType.HANDSHAKE_RESPONSE:
            raise S.MideaAuthError(f"Expected V3 handshake response, got {ptype!r}")
        self._local_key = S.derive_local_key(self._key, payload)

    def _encode_wire_packet(self, uart_frame: bytes) -> bytes:
        v2_pkt = S.encode_v2_packet(self.device_id, uart_frame)
        if self.version == 3:
            if self._local_key is None:
                raise S.MideaAuthError("V3 session is not authenticated")
            return S.encode_v3_encrypted(self._next_packet_id(), v2_pkt, self._local_key)
        return v2_pkt

    def _decode_wire_packet(self, raw_pkt: bytes) -> bytes:
        if self.version == 3:
            ptype, inner = S.decode_v3_packet(raw_pkt, local_key=self._local_key)
            if ptype != S.V3PacketType.ENCRYPTED_RESPONSE:
                raise S.MideaProtocolError(f"Unexpected V3 packet type: {ptype!r}")
            v2_pkt = inner
        else:
            v2_pkt = raw_pkt
        return S.decode_v2_packet(v2_pkt)

    async def _discard_pending(self) -> None:
        """Drop complete packets already received (unsolicited pushes) without blocking."""
        assert self._reader is not None
        while len(self._rx_buf) <= 65536:
            try:
                # Deadline "now": returns only if data is already buffered, never waits.
                async with asyncio.timeout(0):
                    chunk = await self._reader.read(4096)
            except TimeoutError:
                break
            if not chunk:
                break
            self._rx_buf.extend(chunk)
        if len(self._rx_buf) > 65536:
            self._rx_buf.clear()
        extractor = S.extract_v3_packet if self.version == 3 else S.extract_v2_packet
        while extractor(self._rx_buf) is not None:
            pass
        self._maybe_shrink_rx()

    async def send_frame(
        self,
        uart_frame: bytes,
        *,
        expect: Callable[[bytes], bool] | None = None,
    ) -> list[bytes]:
        """Send one 0xAA UART frame and return decoded 0xAA response frames.

        With *expect*, frames it rejects (e.g. 0xA0/0xA1 status pushes) are skipped
        and reading continues until a matching frame arrives within ``timeout``.
        """
        async with self._io_lock:
            if not self.connected or not self.authenticated:
                await self.connect()
            assert self._writer is not None

            wire_pkt = self._encode_wire_packet(uart_frame)
            try:
                await self._discard_pending()
                self._writer.write(wire_pkt)
                await asyncio.wait_for(self._writer.drain(), timeout=self.timeout)
                first = self._decode_wire_packet(await self._read_packet_bytes())
                if expect is not None and not expect(first):
                    async with asyncio.timeout(self.timeout):
                        while not expect(first):
                            first = self._decode_wire_packet(await self._read_packet_bytes())
                responses = [first]

                extractor = S.extract_v3_packet if self.version == 3 else S.extract_v2_packet
                while (extra := extractor(self._rx_buf)) is not None:
                    frame = self._decode_wire_packet(extra)
                    if expect is None or expect(frame):
                        responses.append(frame)
                self._maybe_shrink_rx()
                return responses
            except BaseException:
                await self.close()
                raise

    async def query_state(self) -> P.ACState | P.CCState:
        """Query current device state and return decoded :class:`ACState` or :class:`CCState`."""
        if self.device_type == P.DeviceType.COMMERCIAL_AC:
            frames = await self.send_frame(P.build_cc_query(), expect=_decodes(P.decode_cc_state))
            state = P.decode_cc_state(frames[-1])
            self.is_fe_format = state.is_fe_format
            return state
        frames = await self.send_frame(P.build_ac_query(), expect=_decodes(P.decode_ac_state))
        return P.decode_ac_state(frames[-1])

    async def set_ac_state(self, **kwargs: Any) -> P.ACState | None:
        """Send an 0xAC 0x40 control frame and decode any returned 0xC0 state."""
        frames = await self.send_frame(P.build_ac_set(**kwargs))
        for raw in reversed(frames):
            try:
                return P.decode_ac_state(raw)
            except S.MideaProtocolError:
                continue
        return None


async def probe_midea_lan(
    host: str,
    port: int = S.DEFAULT_PORT,
    device_id: int = 0,
    token: str = "",
    key: str = "",
    device_type: int = P.DeviceType.AIR_CONDITIONER,
    timeout: float = 2.5,
    *,
    version: int | None = None,
    mac: str = "",
    open_connection: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Probe a single Midea LAN/HomLux-BLE device and return reachability + decoded state."""
    if int(device_type) == P.DeviceType.HOMLUX_BLE:
        from .homlux_ble import normalize_mac

        try:
            norm = normalize_mac(mac or host)
        except ValueError as exc:
            return {
                "reachable": False,
                "host": host,
                "port": int(port),
                "device_id": int(device_id),
                "device_type": int(device_type),
                "error": f"{type(exc).__name__}: {exc}",
            }
        return {
            "reachable": True,
            "host": host or "ble",
            "port": int(port),
            "device_id": int(device_id),
            "device_type": int(device_type),
            "mac": norm,
            "protocol": "homlux_ble",
        }
    client = MideaLanClient(
        host,
        port,
        device_id=device_id,
        device_type=device_type,
        version=version,
        token=token,
        key=key,
        timeout=timeout,
        open_connection=open_connection,
    )
    try:
        state = await client.query_state()
        return {
            "reachable": True,
            "host": host,
            "port": int(port),
            "device_id": int(device_id),
            "device_type": int(device_type),
            "version": client.version,
            "is_fe": client.is_fe_format,
            "state": C.state_to_dict(state),
        }
    except Exception as exc:
        return {
            "reachable": False,
            "host": host,
            "port": int(port),
            "device_id": int(device_id),
            "device_type": int(device_type),
            "version": client.version,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        await client.close()
