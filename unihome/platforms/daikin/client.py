"""Daikin LAN-direct UDP 30050 discovery and raw asyncio HTTP/1.1 client."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field
import ssl
from typing import Any
from urllib.parse import urlencode

from unihome.net.engine import safe_close_writer
from unihome.platforms._lan_common import (
    cached_insecure_ssl_context,
    format_http_base_url,
    make_lan_http_session,
    norm_mac_compact,
    udp_broadcast_collect,
)

from . import converter as C
from . import protocol as P


@dataclass(slots=True)
class DaikinConfig:
    """Connection and polling configuration for one Daikin LAN adapter."""

    host: str
    port: int = P.DEFAULT_HTTP_PORT
    mac: str = ""
    name: str = ""
    variant: str | None = None
    uuid: str = field(default="", repr=False)
    key: str = field(default="", repr=False)
    use_ssl: bool | None = None
    timeout: float = 5.0
    poll_interval: float = 4.0
    confirm_window: float = 6.0


@dataclass(frozen=True, slots=True)
class DaikinDiscoveryInfo:
    """One Daikin adapter discovered via UDP port 30050."""

    host: str
    port: int
    mac: str
    name: str
    ver: str = ""
    protocol: str = ""
    variant: str = P.VARIANT_BRP069
    unsupported: bool = False
    raw: dict[str, str] = field(default_factory=dict)


async def async_discover_daikin(
    hosts: Iterable[str] = (),
    timeout: float = 1.5,
    *,
    port: int = P.UDP_DISCOVERY_PORT,
    include_broadcast: bool | None = None,
) -> list[DaikinDiscoveryInfo]:
    """Discover Daikin LAN adapters by sending ``DAIKIN_UDP/common/basic_info`` to UDP 30050."""
    del include_broadcast
    replies = await udp_broadcast_collect(
        (P.UDP_DISCOVERY_PAYLOAD,),
        port=int(port),
        hosts=hosts,
        timeout=timeout,
    )

    found: dict[str, DaikinDiscoveryInfo] = {}
    for data, addr in replies:
        parsed = P.parse_daikin_response(data, strict=False)
        if parsed.get("ret") != "OK":
            continue
        mac = norm_mac_compact(parsed.get("mac", ""))
        key = mac or addr[0]
        if not mac and "name" not in parsed and "type" not in parsed:
            continue
        variant = (
            P.VARIANT_BRP072C
            if parsed.get("protocol") == "DGC"
            else (
                P.VARIANT_AIRBASE
                if parsed.get("type") == "airbase"
                else P.VARIANT_BRP069
            )
        )
        found[key] = DaikinDiscoveryInfo(
            host=addr[0],
            port=int(addr[1]),
            mac=mac,
            name=parsed.get("name", ""),
            ver=parsed.get("ver", ""),
            protocol=parsed.get("protocol", ""),
            variant=variant,
            unsupported=P.is_onecta_unsupported(parsed),
            raw=parsed,
        )
    return list(found.values())


class DaikinLanClient:
    """Async HTTP/1.1 client for Daikin BRP069, BRP072, BRP072C, and SkyFi/Airbase adapters."""

    __slots__ = (
        "_base_url",
        "_external_session",
        "_open_connection",
        "_reg_lock",
        "_registered",
        "_req_lock",
        "_sensor_supported",
        "_session",
        "_ssl_context",
        "_static_headers",
        "_variant",
        "basic_info",
        "cfg",
        "last_control_state",
        "last_sensor_state",
    )

    def __init__(
        self,
        cfg: DaikinConfig,
        *,
        open_connection: Callable[..., Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
        session: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self._open_connection = open_connection
        self._ssl_context = ssl_context
        self._external_session = session
        self._session = session
        self._variant: str | None = cfg.variant
        self._reg_lock = asyncio.Lock()
        # BRP069/BRP072 HTTP stacks drop or blank concurrent requests; hold this
        # around exactly one HTTP exchange (innermost lock, never held across
        # other awaits) so poll, write and register traffic is strictly serial.
        self._req_lock = asyncio.Lock()
        self._registered = False
        self._sensor_supported: bool | None = None
        self._base_url = format_http_base_url(cfg.host, cfg.port, tls=self.use_ssl)
        self._static_headers: dict[str, str] | None = (
            {"X-Daikin-uuid": cfg.uuid} if cfg.uuid else None
        )
        self.basic_info: dict[str, str] = {}
        self.last_control_state: dict[str, str] = {}
        self.last_sensor_state: dict[str, str] = {}

    @property
    def variant(self) -> str:
        return self._variant or P.VARIANT_BRP069

    @property
    def use_ssl(self) -> bool:
        if self.cfg.use_ssl is not None:
            return bool(self.cfg.use_ssl)
        return self.cfg.port == P.DEFAULT_HTTPS_PORT

    def _headers(self) -> dict[str, str] | None:
        return self._static_headers

    def _ensure_session(self) -> Any:
        if self._session is None or self._session.closed:
            self._session = make_lan_http_session(timeout=self.cfg.timeout)
        return self._session

    async def close(self) -> None:
        """Close owned HTTP session, if any."""
        if self._session is not None and self._session is not self._external_session:
            sess = self._session
            self._session = None
            with contextlib.suppress(Exception):
                await sess.close()

    async def _http_get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        async with self._req_lock:
            return await self._http_get_locked(path)

    async def _http_get_locked(self, path: str) -> tuple[int, dict[str, str], bytes]:
        if self._open_connection is not None:
            return await self._raw_get(path)
        import aiohttp

        sess = self._ensure_session()
        kwargs: dict[str, Any] = {}
        hdrs = self._headers()
        if hdrs:
            kwargs["headers"] = hdrs
        if sess is self._external_session:
            kwargs["timeout"] = aiohttp.ClientTimeout(total=max(0.5, float(self.cfg.timeout)))
        if self.use_ssl:
            kwargs["ssl"] = self._ssl_context or cached_insecure_ssl_context()
        async with sess.get(f"{self._base_url}{path}", **kwargs) as resp:
            from unihome.net.engine import read_bounded_response

            if getattr(resp, "content", None) is not None:
                body = await read_bounded_response(resp, 262_144) or b""
            else:
                body = await resp.read()
            if len(body) > 262_144:
                raise P.DaikinProtocolError("Daikin HTTP response exceeded 256 KiB limit")
            return resp.status, {}, body

    async def _raw_get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        assert self._open_connection is not None
        connect_kwargs: dict[str, Any] = {}
        if self.use_ssl:
            connect_kwargs["ssl"] = self._ssl_context or cached_insecure_ssl_context()
        reader, writer = await asyncio.wait_for(
            self._open_connection(self.cfg.host, self.cfg.port, **connect_kwargs),
            timeout=self.cfg.timeout,
        )
        try:
            req = P.build_http_get_request(
                self.cfg.host,
                path,
                port=self.cfg.port,
                headers=self._headers(),
            )
            writer.write(req)
            await asyncio.wait_for(writer.drain(), timeout=self.cfg.timeout)
            return await asyncio.wait_for(
                P.read_http_response(reader),
                timeout=self.cfg.timeout,
            )
        finally:
            await safe_close_writer(writer, timeout=0.5)

    async def _request(self, path: str, *, strict: bool = True) -> tuple[int, dict[str, str]]:
        status, _headers, body = await self._http_get(path)
        if status == 403 and self.cfg.uuid and self.cfg.key and not self._registered:
            async with self._reg_lock:
                if not self._registered:
                    await self.register_terminal()
                    self._registered = True
            status, _headers, body = await self._http_get(path)
        if status in (403, 404) and not strict:
            return status, {}
        if status == 403:
            raise P.DaikinProtocolError(
                f"HTTP 403 Forbidden for {path} (verify X-Daikin-uuid / BRP072C key)"
            )
        if status != 200:
            raise P.DaikinProtocolError(f"unexpected HTTP {status} for {path}")
        return status, P.parse_daikin_response(body, strict=strict)

    async def register_terminal(
        self,
        *,
        key: str | None = None,
        uuid: str | None = None,
    ) -> dict[str, str]:
        """Register a client UUID with a BRP072C adapter via ``/common/register_terminal``."""
        reg_key = key if key is not None else self.cfg.key
        reg_uuid = uuid if uuid is not None else self.cfg.uuid
        query = urlencode({"key": reg_key, "uuid": reg_uuid})
        path = f"{P.PATH_REGISTER_TERMINAL}?{query}"
        status, _headers, body = await self._http_get(path)
        if status == 403:
            raise P.DaikinProtocolError(
                f"HTTP 403 Forbidden for {P.PATH_REGISTER_TERMINAL} (verify X-Daikin-uuid / BRP072C key)"
            )
        if status != 200:
            raise P.DaikinProtocolError(f"unexpected HTTP {status} for {P.PATH_REGISTER_TERMINAL}")
        return P.parse_daikin_response(body, strict=True)

    async def get_basic_info(self) -> dict[str, str]:
        """Fetch adapter identity and auto-detect BRP069 vs Airbase ``/skyfi/`` vs BRP072C."""
        if self._variant is None:
            status, data = await self._request(P.BRP069_ENDPOINTS.basic_info, strict=False)
            if status == 404:
                status, data = await self._request(P.AIRBASE_ENDPOINTS.basic_info, strict=True)
                self._variant = P.VARIANT_AIRBASE
            elif status == 403:
                raise P.DaikinProtocolError(
                    f"HTTP 403 Forbidden for {P.BRP069_ENDPOINTS.basic_info} (verify X-Daikin-uuid / BRP072C key)"
                )
            else:
                if data.get("ret") != "OK":
                    raise P.DaikinProtocolError(
                        f"Daikin adapter returned ret={data.get('ret')!r}"
                    )
                self._variant = (
                    P.VARIANT_BRP072C
                    if (self.cfg.uuid or self.use_ssl or data.get("protocol") == "DGC")
                    else P.VARIANT_BRP069
                )
        else:
            _, data = await self._request(P.endpoint_paths(self._variant).basic_info, strict=True)
        self.basic_info = data
        return data

    async def get_control_info(self) -> dict[str, str]:
        """Fetch current AC control parameters (``pow``, ``mode``, ``stemp``, ``shum``, ``f_rate``, ``f_dir``)."""
        if self._variant is None:
            await self.get_basic_info()
        _, data = await self._request(P.endpoint_paths(self.variant).control_info, strict=True)
        self.last_control_state = data
        return data

    async def get_sensor_info(self) -> dict[str, str]:
        """Fetch indoor/outdoor temperature and humidity sensor readings."""
        if self._sensor_supported is False:
            return {}
        if self._variant is None:
            await self.get_basic_info()
        status, data = await self._request(
            P.endpoint_paths(self.variant).sensor_info,
            strict=False,
        )
        if status in (403, 404):
            self._sensor_supported = False
            self.last_sensor_state = {}
            return {}
        self._sensor_supported = True
        if data.get("ret") != "OK":
            raise P.DaikinProtocolError(f"Daikin sensor_info error ret={data.get('ret')!r}")
        self.last_sensor_state = data
        return data

    async def refresh(self) -> dict[str, str]:
        """Fetch basic (once), control, and sensor info and return a merged state mapping."""
        if not self.basic_info or self._variant is None:
            await self.get_basic_info()
        if self._sensor_supported is False:
            ctrl = await self.get_control_info()
            sensor: dict[str, str] = {}
        else:
            ctrl = await self.get_control_info()
            sensor = await self.get_sensor_info()
        return {**self.basic_info, **sensor, **ctrl, "_variant": self.variant}

    async def set_control_info(self, updates: Mapping[str, Any]) -> dict[str, str]:
        """Send a full six-field ``set_control_info`` request preserving sibling parameters."""
        if not self.last_control_state:
            await self.get_control_info()
        params = P.build_set_control_params(
            self.last_control_state,
            updates,
            variant=self.variant,
        )
        path = P.encode_set_control_path(params, variant=self.variant)
        await self._request(path, strict=True)
        self.last_control_state.update(params)
        return params


async def probe_daikin_lan(
    host: str,
    port: int = P.DEFAULT_HTTP_PORT,
    timeout: float = 2.0,
    *,
    uuid: str = "",
    key: str = "",
    use_ssl: bool | None = None,
    variant: str | None = None,
    open_connection: Callable[..., Any] | None = None,
    ssl_context: ssl.SSLContext | None = None,
) -> dict[str, Any]:
    """Probe a Daikin LAN adapter over HTTP/HTTPS and return normalized discovery metadata."""
    cfg = DaikinConfig(
        host=host,
        port=port,
        uuid=uuid,
        key=key,
        use_ssl=use_ssl,
        variant=variant,
        timeout=timeout,
    )
    client = DaikinLanClient(
        cfg,
        open_connection=open_connection,
        ssl_context=ssl_context,
    )
    try:
        basic = await client.get_basic_info()
        ctrl: dict[str, str] = {}
        sensor: dict[str, str] = {}
        with contextlib.suppress(P.DaikinProtocolError, OSError, TimeoutError):
            ctrl = await client.get_control_info()
        with contextlib.suppress(P.DaikinProtocolError, OSError, TimeoutError):
            sensor = await client.get_sensor_info()
    except Exception as exc:
        return {
            "reachable": False,
            "host": host,
            "port": port,
            "error": str(exc),
        }
    finally:
        await client.close()

    return {
        "reachable": True,
        "host": host,
        "port": port,
        "variant": client.variant,
        "mac": norm_mac_compact(basic.get("mac", "")),
        "name": basic.get("name", ""),
        "model": C.MODEL,
        "ver": basic.get("ver", ""),
        "protocol": basic.get("protocol", ""),
        "unsupported": P.is_onecta_unsupported(basic),
        "basic_info": basic,
        "control_info": ctrl,
        "sensor_info": sensor,
    }
