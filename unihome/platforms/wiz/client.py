"""Async UDP client and non-throwing LAN probe for WiZ Smart Lighting."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import norm_mac_compact

from . import protocol as P


@dataclass(slots=True)
class WizConfig:
    """Connection and polling configuration for one WiZ LAN light."""

    host: str
    port: int = P.DEFAULT_PORT
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    timeout: float = 3.0
    poll_interval: float = 4.0
    confirm_window: float = 6.0


class _WizUdpProtocol(asyncio.DatagramProtocol):
    __slots__ = ("inbox",)

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes | Exception] = asyncio.Queue(maxsize=32)

    def _enqueue(self, item: bytes | Exception) -> None:
        if self.inbox.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.inbox.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self.inbox.put_nowait(item)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        del addr
        self._enqueue(data)

    def error_received(self, exc: Exception) -> None:
        self._enqueue(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        self._enqueue(exc or ConnectionError("WiZ UDP socket closed"))


# Methods whose request is safe to resend unchanged: reads, and setPilot whose
# params are absolute values. Anything else is sent exactly once.
_IDEMPOTENT_METHODS = frozenset({"getPilot", "getSystemConfig", "setPilot"})
# Gaps between UDP resends of the same request, all within the one deadline.
_RESEND_GAPS: tuple[float, ...] = (0.5, 1.0)


class WizLanClient:
    """Async UDP 38899 JSON client for one WiZ smart bulb or fixture."""

    __slots__ = (
        "_closing",
        "_create_endpoint",
        "_lock",
        "_proto",
        "_req_id",
        "_transport",
        "cfg",
        "fw_version",
        "last_pilot",
        "mac",
        "model",
        "system_config",
    )

    def __init__(
        self,
        cfg: WizConfig,
        *,
        create_datagram_endpoint: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.mac: str = norm_mac_compact(cfg.mac).lower()
        self.model: str = cfg.model
        self.fw_version: str = ""
        self.last_pilot: dict[str, Any] = {}
        self.system_config: dict[str, Any] = {}
        self._create_endpoint = create_datagram_endpoint
        self._lock = asyncio.Lock()
        self._transport: asyncio.DatagramTransport | None = None
        self._proto: _WizUdpProtocol | None = None
        self._req_id = 0
        self._closing = False

    def _next_id(self) -> int:
        self._req_id = (self._req_id % 0x7FFFFFFF) + 1
        return self._req_id

    async def _ensure_endpoint(self) -> tuple[asyncio.DatagramTransport, _WizUdpProtocol]:
        if (
            self._transport is not None
            and not self._transport.is_closing()
            and self._proto is not None
        ):
            return self._transport, self._proto
        self._closing = False
        loop = asyncio.get_running_loop()
        endpoint_fn = self._create_endpoint or loop.create_datagram_endpoint
        proto = _WizUdpProtocol()
        transport, _ = await asyncio.wait_for(
            endpoint_fn(
                lambda: proto,
                remote_addr=(self.cfg.host.strip(), int(self.cfg.port)),
            ),
            timeout=max(0.1, float(self.cfg.timeout)),
        )
        if self._closing:
            with contextlib.suppress(Exception):
                transport.close()
            raise ConnectionError("WiZ client closed during connect")
        self._transport = transport
        self._proto = proto
        return transport, proto

    def _reset_endpoint(self) -> None:
        transport, self._transport = self._transport, None
        self._proto = None
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()

    async def close(self) -> None:
        """Close the underlying UDP datagram transport."""
        self._closing = True
        self._reset_endpoint()

    async def _rpc(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        req_id = self._next_id()
        payload = P.build_request(method, params, req_id=req_id)
        timeout = max(0.1, float(self.cfg.timeout))
        async with self._lock:
            transport, proto = await self._ensure_endpoint()
            while not proto.inbox.empty():
                proto.inbox.get_nowait()
            try:
                transport.sendto(payload)
            except Exception:
                self._reset_endpoint()
                raise

            now = time.monotonic()
            deadline = now + timeout
            gaps = list(_RESEND_GAPS) if method in _IDEMPOTENT_METHODS else []
            next_send = now + gaps.pop(0) if gaps else None
            while True:
                now = time.monotonic()
                remaining = deadline - now
                if remaining <= 0:
                    raise TimeoutError(f"WiZ {method} timed out after {timeout:.2f}s")
                if next_send is not None and now >= next_send:
                    try:
                        transport.sendto(payload)
                    except Exception:
                        self._reset_endpoint()
                        raise
                    next_send = now + gaps.pop(0) if gaps else None
                    continue
                wait = remaining if next_send is None else min(remaining, next_send - now)
                try:
                    item = await asyncio.wait_for(proto.inbox.get(), timeout=wait)
                except TimeoutError:
                    continue
                if isinstance(item, Exception):
                    self._reset_endpoint()
                    raise item
                try:
                    msg = P.decode_json_message(item)
                except P.WizProtocolError:
                    continue
                resp_method = msg.get("method")
                if resp_method is not None and resp_method != method:
                    continue
                resp_id = msg.get("id")
                if resp_id is not None and (isinstance(resp_id, bool) or resp_id != req_id):
                    continue
                P.validate_response(msg)
                result = msg.get("result")
                if not isinstance(result, Mapping):
                    raise P.WizProtocolError(f"WiZ {method} response missing 'result' object")
                return result if isinstance(result, dict) else dict(result)

    async def get_pilot(self) -> dict[str, Any]:
        """Fetch live bulb state via ``getPilot``."""
        result = await self._rpc("getPilot", {})
        if result.get("mac"):
            self.mac = norm_mac_compact(result["mac"]).lower()
        self.last_pilot = result
        return dict(result)

    async def get_system_config(self) -> dict[str, Any]:
        """Fetch hardware/firmware configuration via ``getSystemConfig``."""
        result = await self._rpc("getSystemConfig", {})
        if result.get("mac"):
            self.mac = norm_mac_compact(result["mac"]).lower()
        module_name = str(result.get("moduleName") or "").strip()
        if module_name:
            self.model = module_name
        fw_ver = str(result.get("fwVersion") or "").strip()
        if fw_ver:
            self.fw_version = fw_ver
        self.system_config = result
        return dict(result)

    async def set_pilot(self, **params: Any) -> dict[str, Any]:
        """Apply control parameters via ``setPilot`` and validate ``result.success``."""
        if not params:
            raise ValueError("set_pilot requires at least one parameter")
        result = await self._rpc("setPilot", params)
        if result.get("success") is False:
            raise P.WizProtocolError(f"WiZ setPilot failed: {result!r}")
        return dict(result)


async def probe_wiz_lan(
    host: str,
    port: int = P.DEFAULT_PORT,
    timeout: float = 2.5,
    *,
    create_datagram_endpoint: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Read-only UDP probe for one WiZ LAN light. Never raises."""
    host_clean = str(host or "").strip()
    port_i = int(port)
    if not host_clean:
        return {
            "ok": False,
            "reachable": False,
            "host": "",
            "port": port_i,
            "mac": "",
            "model": "",
            "fw_version": "",
            "home_id": None,
            "room_id": None,
            "pilot": {},
            "rtt_ms": None,
            "error": "missing host",
        }
    client = WizLanClient(
        WizConfig(host=host_clean, port=port_i, timeout=float(timeout)),
        create_datagram_endpoint=create_datagram_endpoint,
    )
    t0 = time.monotonic()
    try:
        pilot = await client.get_pilot()
        rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
        sys_cfg: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            sys_cfg = await client.get_system_config()
        return {
            "ok": True,
            "reachable": True,
            "host": host_clean,
            "port": port_i,
            "mac": client.mac,
            "model": client.model,
            "fw_version": client.fw_version,
            "home_id": sys_cfg.get("homeId"),
            "room_id": sys_cfg.get("roomId"),
            "pilot": pilot,
            "rtt_ms": rtt_ms,
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "reachable": False,
            "host": host_clean,
            "port": port_i,
            "mac": "",
            "model": "",
            "fw_version": "",
            "home_id": None,
            "room_id": None,
            "pilot": {},
            "rtt_ms": None,
            "error": str(exc) or type(exc).__name__,
        }
    finally:
        await client.close()
