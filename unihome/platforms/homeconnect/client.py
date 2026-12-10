"""Home Connect local LAN WebSocket client (TLS-PSK :443 & AES-CBC :80) and probe."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from unihome.net.engine import tcp_probe as _engine_tcp_probe

from .protocol import (
    DEFAULT_AES_PORT,
    DEFAULT_TLS_PORT,
    HCAesCipher,
    HCMessage,
    HomeConnectAuthError,
    HomeConnectProtocolError,
    build_psk_ssl_context,
    decode_b64_key,
    parse_hc_message,
)

_LOG = logging.getLogger(__name__)
_SSL_REPR_RE = re.compile(r"\s*ssl:<ssl\.SSLContext[^>]*>")


def _clean_conn_exc(exc: BaseException) -> str:
    return _SSL_REPR_RE.sub("", str(exc)).strip()


@dataclass(slots=True)
class HomeConnectConfig:
    """Configuration for one local Home Connect appliance."""

    host: str
    port: int = DEFAULT_TLS_PORT
    psk: str = ""
    iv: str = ""
    tls: bool = True
    ha_id: str = ""
    mac: str = ""
    name: str = ""
    brand: str = "Bosch"
    appliance_type: str = "Dishwasher"
    vib: str = ""
    app_name: str = "UniHome"
    app_id: str = "unihome-lan"
    features: dict[str, Any] = field(default_factory=dict)
    timeout: float = 8.0
    poll_interval: float = 120.0
    confirm_window: float = 8.0


class HomeConnectLanClient:
    """Async Home Connect local WebSocket client with handshake, push stream, and commands."""

    __slots__ = (
        "_aes",
        "_connect_lock",
        "_last_msg_id",
        "_last_rx_mono",
        "_on_disconnect",
        "_on_values",
        "_pending",
        "_ping_lock",
        "_pong_waiter",
        "_ready",
        "_recv_task",
        "_send_lock",
        "_session",
        "_sid",
        "_ws",
        "_ws_connect",
        "config",
        "device_info",
        "service_versions",
    )

    def __init__(
        self,
        config: HomeConnectConfig,
        *,
        on_values: Callable[[list[dict[str, Any]]], Awaitable[None] | None] | None = None,
        on_disconnect: Callable[[], Awaitable[None] | None] | None = None,
        ws_connect: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.config = config
        self._on_values = on_values
        self._on_disconnect = on_disconnect
        self._ws_connect = ws_connect
        self._session: aiohttp.ClientSession | None = None
        self._ws: Any = None
        self._aes: HCAesCipher | None = None
        self._recv_task: asyncio.Task[Any] | None = None
        self._sid: int | None = None
        self._last_msg_id: int = 0
        self.service_versions: dict[str, int] = {}
        self.device_info: dict[str, Any] = {}
        self._pending: dict[int, asyncio.Future[HCMessage]] = {}
        self._send_lock = asyncio.Lock()
        self._ping_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._ready = False
        self._last_rx_mono: float = 0.0
        self._pong_waiter: asyncio.Future[float] | None = None

    @property
    def _socket_open(self) -> bool:
        return self._ws is not None and not getattr(self._ws, "closed", False)

    @property
    def connected(self) -> bool:
        return bool(self._ready and self._socket_open)

    @property
    def idle_seconds(self) -> float:
        return (time.monotonic() - self._last_rx_mono) if self._last_rx_mono > 0.0 else float("inf")

    def _ws_url(self) -> str:
        use_tls = bool(self.config.tls and not self.config.iv)
        scheme = "wss" if use_tls else "ws"
        return f"{scheme}://{self.config.host}:{self.config.port}/homeconnect"

    async def _send_raw_msg(self, msg: HCMessage) -> None:
        if msg.action != "RESPONSE" and msg.resource and msg.resource != "/ci/services":
            svc = msg.resource.lstrip("/").split("/", 1)[0]
            if svc in self.service_versions:
                msg.version = self.service_versions[svc]
        if msg.sid is None:
            msg.sid = self._sid
        if msg.msg_id is None:
            self._last_msg_id += 1
            msg.msg_id = self._last_msg_id
        text = msg.dump()
        if self._aes is not None:
            await self._ws.send_bytes(self._aes.encrypt(text))
        else:
            await self._ws.send_str(text)

    async def _recv_raw_msg(self, timeout: float | None = None) -> HCMessage:
        while True:
            ws_msg = await self._ws.receive(timeout=timeout)
            if ws_msg.type == aiohttp.WSMsgType.PING:
                pong_fn = getattr(self._ws, "pong", None)
                if callable(pong_fn):
                    async with self._send_lock:
                        await pong_fn(ws_msg.data)
                continue
            if ws_msg.type == aiohttp.WSMsgType.PONG:
                self._last_rx_mono = time.monotonic()
                pw = self._pong_waiter
                if pw is not None and not pw.done():
                    pw.set_result(time.perf_counter())
                continue
            if ws_msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                raise ConnectionError("Home Connect WebSocket closed")
            if ws_msg.type == aiohttp.WSMsgType.ERROR:
                raise ConnectionError(f"Home Connect WebSocket error: {ws_msg.data}")
            self._last_rx_mono = time.monotonic()
            if self._aes is not None:
                if ws_msg.type != aiohttp.WSMsgType.BINARY:
                    raise HomeConnectProtocolError("expected binary AES frame from appliance")
                text = self._aes.decrypt(ws_msg.data)
            else:
                text = str(ws_msg.data)
            return parse_hc_message(text)

    async def _send_sync(self, msg: HCMessage, timeout: float | None = None) -> HCMessage:
        if not self._socket_open:
            raise ConnectionError("Home Connect socket not connected")
        fut: asyncio.Future[HCMessage] = asyncio.get_running_loop().create_future()
        async with self._send_lock:
            msg.sid = self._sid
            self._last_msg_id += 1
            msg.msg_id = self._last_msg_id
            mid = msg.msg_id
            self._pending[mid] = fut
            try:
                await self._send_raw_msg(msg)
            except Exception:
                self._pending.pop(mid, None)
                raise
        try:
            rsp = await asyncio.wait_for(fut, timeout or self.config.timeout)
        finally:
            self._pending.pop(mid, None)
        if rsp.code:
            raise HomeConnectProtocolError(f"{msg.resource} returned code {rsp.code}")
        return rsp

    async def connect(self, *, force: bool = False) -> list[dict[str, Any]]:
        """Open WebSocket, perform BSH handshake, and return initial values."""
        async with self._connect_lock:
            if not force and self.connected:
                return []
            await self.close()
            if not self.config.psk:
                raise HomeConnectAuthError("Home Connect PSK/key is required for LAN connection")

            psk_bytes = decode_b64_key(self.config.psk)
            ssl_ctx = None
            if self.config.iv:
                self._aes = HCAesCipher(self.config.psk, self.config.iv)
            elif self.config.tls:
                self._aes = None
                if self._ws_connect is None:
                    ssl_ctx = build_psk_ssl_context(psk_bytes)
            else:
                self._aes = None

            url = self._ws_url()
            if self._ws_connect is not None:
                self._ws = await self._ws_connect(url, ssl=ssl_ctx, autoping=False)
            else:
                self._session = aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver()),
                    timeout=aiohttp.ClientTimeout(total=None, sock_connect=self.config.timeout, sock_read=None),
                )
                try:
                    self._ws = await asyncio.wait_for(
                        self._session.ws_connect(url, ssl=ssl_ctx, autoping=False),
                        timeout=self.config.timeout,
                    )
                except aiohttp.ClientConnectorSSLError as exc:
                    await self.close()
                    raise HomeConnectAuthError(f"TLS-PSK auth failed on {self.config.host}: {_clean_conn_exc(exc)}") from exc
                except Exception as exc:
                    await self.close()
                    raise ConnectionError(f"connect failed to {url}: {_clean_conn_exc(exc)}") from exc
                with contextlib.suppress(Exception):
                    sock = self._ws._response.connection.transport.get_extra_info("socket")
                    if sock is not None:
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

            try:
                init_msg = await self._recv_raw_msg(timeout=self.config.timeout)
                if init_msg.resource != "/ei/initialValues" or not isinstance(init_msg.data, list) or not init_msg.data:
                    raise HomeConnectProtocolError(f"unexpected init frame: {init_msg.resource!r}")
                self._sid = init_msg.sid
                ed_msg_id = int(init_msg.data[0].get("edMsgID") or 1)
                self._last_msg_id = ed_msg_id - 1

                self._recv_task = asyncio.get_running_loop().create_task(self._recv_loop())

                # Reply to /ei/initialValues
                rsp_init = init_msg.respond({
                    "deviceType": 2 if init_msg.version == 1 else "Application",
                    "deviceName": self.config.app_name,
                    "deviceID": self.config.app_id,
                })
                async with self._send_lock:
                    await self._send_raw_msg(rsp_init)

                # Query service versions
                svc_rsp = await self._send_sync(HCMessage(resource="/ci/services", version=1, action="GET"))
                self.service_versions = {
                    str(s["service"]): int(s["version"])
                    for s in (svc_rsp.data or ())
                    if isinstance(s, Mapping) and "service" in s and "version" in s
                }

                if self.service_versions.get("ci", 1) < 3:
                    nonce = os.urandom(32).hex()[:32]
                    await self._send_sync(HCMessage(resource="/ci/authentication", action="GET", data={"nonce": nonce}))
                    if "iz" not in self.service_versions:
                        with contextlib.suppress(HomeConnectProtocolError):
                            ci_info = await self._send_sync(HCMessage(resource="/ci/info", action="GET"))
                            if isinstance(ci_info.data, list) and ci_info.data:
                                self.device_info.update(ci_info.data[0])

                if "iz" in self.service_versions:
                    with contextlib.suppress(HomeConnectProtocolError):
                        iz_info = await self._send_sync(HCMessage(resource="/iz/info", action="GET"))
                        if isinstance(iz_info.data, list) and iz_info.data:
                            self.device_info.update(iz_info.data[0])

                if self.service_versions.get("ei", 1) == 2:
                    async with self._send_lock:
                        await self._send_raw_msg(HCMessage(resource="/ei/deviceReady", action="NOTIFY"))

                all_vals: list[dict[str, Any]] = []
                mand_rsp = await self._send_sync(HCMessage(resource="/ro/allMandatoryValues", action="GET"))
                if isinstance(mand_rsp.data, list):
                    all_vals.extend(dict(x) for x in mand_rsp.data if isinstance(x, Mapping))
                if all_vals and self._on_values is not None:
                    res = self._on_values(all_vals)
                    if asyncio.iscoroutine(res):
                        await res
                self._last_rx_mono = time.monotonic()
                self._ready = True
                return all_vals
            except BaseException:
                await self.close()
                raise

    async def _recv_loop(self) -> None:
        ws = self._ws
        try:
            while self._ws is ws and self._socket_open:
                msg = await self._recv_raw_msg(timeout=None)
                if msg.action == "RESPONSE" and msg.msg_id is not None:
                    fut = self._pending.get(msg.msg_id)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                    continue
                if msg.action in ("GET", "POST") and msg.resource.startswith("/ei/") and msg.msg_id is not None:
                    rsp = HCMessage(
                        sid=msg.sid,
                        msg_id=msg.msg_id,
                        resource=msg.resource,
                        version=msg.version,
                        action="RESPONSE",
                        code=200,
                    )
                    async with self._send_lock:
                        await self._send_raw_msg(rsp)
                    continue
                if (
                    msg.action == "NOTIFY"
                    and msg.resource in ("/ro/values", "/ro/descriptionChange")
                    and isinstance(msg.data, list)
                    and self._on_values is not None
                ):
                    rows = [dict(x) for x in msg.data if isinstance(x, Mapping)]
                    if rows:
                        res = self._on_values(rows)
                        if asyncio.iscoroutine(res):
                            await res
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _LOG.debug("Home Connect receive loop ended (%s): %s", self.config.host, _clean_conn_exc(exc))
        finally:
            pw = self._pong_waiter
            self._pong_waiter = None
            if pw is not None and not pw.done():
                pw.set_exception(ConnectionError("Home Connect WebSocket disconnected"))
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("Home Connect WebSocket disconnected"))
            if self._ws is ws or self._ws is None:
                self._ready = False
                if self._on_disconnect is not None:
                    res = self._on_disconnect()
                    if asyncio.iscoroutine(res):
                        with contextlib.suppress(Exception):
                            await res

    async def _ping_once(
        self, ping_fn: Callable[[bytes], Awaitable[Any]], timeout: float
    ) -> float:
        fut = asyncio.get_running_loop().create_future()
        self._pong_waiter = fut
        t0 = time.perf_counter()
        try:
            async with self._send_lock:
                await ping_fn(b"uh")
            t1 = await asyncio.wait_for(fut, timeout=timeout)
            return max(0.0, (t1 - t0) * 1000.0)
        except (TimeoutError, OSError) as exc:
            await self.close()
            raise ConnectionError("Home Connect WebSocket ping timeout") from exc
        finally:
            if self._pong_waiter is fut:
                self._pong_waiter = None

    async def ping(self, timeout: float = 3.0, *, warm_probe: bool = True) -> float:
        """Measure WebSocket link RTT in milliseconds via RFC 6455 PING/PONG.

        If the idle link incurred a Wi-Fi PSM wakeup delay (>= 40 ms or >= 0.8 s idle),
        issues an immediate warm follow-up ping so ``min(rtt1, rtt2)`` captures true link RTT.
        """
        if not self.connected:
            raise ConnectionError("Home Connect WebSocket not connected")
        ping_fn = getattr(self._ws, "ping", None)
        if not callable(ping_fn):
            t0 = time.perf_counter()
            await self._send_sync(HCMessage(resource="/ci/services", version=1, action="GET"), timeout=timeout)
            return max(0.0, (time.perf_counter() - t0) * 1000.0)
        async with self._ping_lock:
            idle_s = (time.monotonic() - self._last_rx_mono) if self._last_rx_mono > 0.0 else 999.0
            rtt1 = await self._ping_once(ping_fn, timeout)
            if warm_probe and self.connected and (idle_s >= 0.8 or rtt1 >= 40.0):
                rem = max(0.4, timeout - rtt1 / 1000.0)
                with contextlib.suppress(Exception):
                    rtt2 = await self._ping_once(ping_fn, rem)
                    return min(rtt1, rtt2)
            return rtt1

    async def set_value(self, uid: int, value: Any) -> None:
        await self._send_sync(HCMessage(resource="/ro/values", action="POST", data={"uid": int(uid), "value": value}))

    async def _post_program(
        self,
        resource: str,
        program_uid: int,
        options: list[dict[str, Any]] | None = None,
    ) -> None:
        await self._send_sync(
            HCMessage(
                resource=resource,
                action="POST",
                data={"program": int(program_uid), "options": options or []},
            )
        )

    async def select_program(self, program_uid: int, options: list[dict[str, Any]] | None = None) -> None:
        await self._post_program("/ro/selectedProgram", program_uid, options)

    async def start_program(self, program_uid: int, options: list[dict[str, Any]] | None = None) -> None:
        await self._post_program("/ro/activeProgram", program_uid, options)

    async def run_command(self, uid: int, value: Any = True) -> None:
        await self.set_value(uid, value)

    async def close(self) -> None:
        self._ready = False
        self._last_rx_mono = 0.0
        self._sid = None
        self._last_msg_id = 0
        self.service_versions.clear()
        pw = self._pong_waiter
        self._pong_waiter = None
        if pw is not None and not pw.done():
            pw.cancel()
        t = self._recv_task
        self._recv_task = None
        if t is not None:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        ws = self._ws
        self._ws = None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        sess = self._session
        self._session = None
        if sess is not None:
            with contextlib.suppress(Exception):
                await sess.close()


async def probe_homeconnect_lan(
    *,
    host: str,
    port: int = DEFAULT_TLS_PORT,
    psk: str = "",
    iv: str = "",
    tls: bool = True,
    timeout: float = 2.5,
    ws_connect: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Probe a Home Connect appliance on LAN; verifies WebSocket handshake when PSK is supplied."""
    t0 = time.monotonic()
    clean_host = str(host or "").strip()
    if not clean_host:
        return {"reachable": False, "authenticated": False, "error": "host is required"}

    if not psk and ws_connect is None:
        rtt_ms = await _engine_tcp_probe(clean_host, int(port), timeout=timeout)
        return {
            "reachable": rtt_ms is not None,
            "authenticated": False,
            "needs_key": True,
            "rtt_ms": round(float(rtt_ms), 1) if rtt_ms is not None else None,
            "host": clean_host,
            "port": int(port or (DEFAULT_TLS_PORT if tls and not iv else DEFAULT_AES_PORT)),
            "tls": bool(tls and not iv),
        }

    cfg = HomeConnectConfig(
        host=clean_host,
        port=int(port or (DEFAULT_TLS_PORT if tls and not iv else DEFAULT_AES_PORT)),
        psk=psk,
        iv=iv,
        tls=bool(tls and not iv),
        timeout=timeout,
    )
    client = HomeConnectLanClient(cfg, ws_connect=ws_connect)
    try:
        vals = await client.connect()
        handshake_ms = round((time.monotonic() - t0) * 1000.0, 1)
        try:
            ping_ms = await client.ping(timeout=min(2.0, max(0.8, timeout)))
            rtt_ms = round(float(ping_ms), 1)
        except Exception:
            rtt_ms = handshake_ms
        return {
            "reachable": True,
            "authenticated": True,
            "rtt_ms": rtt_ms,
            "handshake_ms": handshake_ms,
            "host": clean_host,
            "port": cfg.port,
            "tls": cfg.tls,
            "values_count": len(vals),
            "info": dict(client.device_info),
        }
    except HomeConnectAuthError as exc:
        return {
            "reachable": True,
            "authenticated": False,
            "host": clean_host,
            "port": cfg.port,
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "reachable": False,
            "authenticated": False,
            "host": clean_host,
            "port": cfg.port,
            "error": str(exc) or type(exc).__name__,
        }
    finally:
        await client.close()
