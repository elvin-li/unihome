"""Philips Hue Bridge CLIP v2/v1 HTTP/HTTPS client, EventStream SSE, pairing, and probe."""
from __future__ import annotations

import asyncio
import codecs
from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass, field
import inspect
import re
import ssl
from typing import Any
from urllib.parse import quote

import aiohttp

from unihome.net import jsonwire as _jsonwire
from unihome.net.engine import finish_cleanup

from unihome.platforms._lan_common import (
    cached_insecure_ssl_context,
    format_http_base_url,
    make_lan_http_session,
    norm_mac_colon,
)

from . import protocol as P

MAX_SSE_BUF = 65536
MAX_SSE_EVENT_BYTES = MAX_SSE_BUF
_V1_KEY_PATH_RE = re.compile(r"(/api/)[^/\s?#]+(?=/)")


def _redact_hue_secret(text: str, key: str = "") -> str:
    """Redact CLIP v1 ``/api/<key>/...`` segments and literal key occurrences."""
    if not text:
        return text
    out = _V1_KEY_PATH_RE.sub(r"\1<redacted>", text)
    if key:
        key_q = quote(key, safe="")
        if key_q and key_q in out:
            out = out.replace(key_q, "<redacted>")
        if key in out:
            out = out.replace(key, "<redacted>")
    return out


@dataclass(slots=True)
class HueConfig:
    """Connection and polling configuration for one Philips Hue Bridge."""

    host: str
    port: int = P.DEFAULT_PORT
    key: str = field(default="", repr=False)
    bridge_id: str = ""
    mac: str = ""
    model: str = ""
    name: str = ""
    use_ssl: bool = True
    timeout: float = 5.0
    poll_interval: float = 15.0
    confirm_window: float = 6.0


def _ssl_candidates(port: int, use_ssl: bool | None) -> tuple[bool, ...]:
    if use_ssl is not None:
        return (bool(use_ssl),)
    if int(port) == P.DEFAULT_HTTP_PORT:
        return (False,)
    if int(port) == P.DEFAULT_PORT:
        return (True,)
    return (True, False)


def _check_v1_errors(payload: Any) -> None:
    if isinstance(payload, list) and payload and isinstance(payload[0], Mapping):
        err = payload[0].get("error")
        if isinstance(err, Mapping):
            etype = err.get("type")
            desc = str(err.get("description") or "Hue v1 error")
            if not isinstance(etype, bool) and etype in (1, 4):
                raise P.HueAuthError(desc)
            raise P.HueProtocolError(f"Hue v1 error {etype}: {desc}")


async def _maybe_await(res: Any) -> None:
    if inspect.isawaitable(res):
        await res


class HueBridgeClient:
    """Async CLIP v2/v1 + EventStream SSE client for a local Philips Hue Bridge."""

    __slots__ = (
        "_api_version",
        "_base",
        "_external_session",
        "_on_connect",
        "_on_disconnect",
        "_on_events",
        "_session",
        "_sse_stop",
        "_sse_supported",
        "_sse_task",
        "_ssl_context",
        "_timeout",
        "config",
    )

    def __init__(
        self,
        config: HueConfig,
        *,
        session: aiohttp.ClientSession | None = None,
        on_events: Callable[[list[dict[str, Any]]], Any] | None = None,
        on_connect: Callable[[], Any] | None = None,
        on_disconnect: Callable[[], Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.config = config
        self._external_session = session
        self._session: aiohttp.ClientSession | None = session
        self._on_events = on_events
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._ssl_context = ssl_context
        self._base = format_http_base_url(config.host, config.port, tls=config.use_ssl)
        self._timeout = aiohttp.ClientTimeout(total=max(0.5, float(config.timeout)))
        self._api_version: str | None = None
        self._sse_task: asyncio.Task[Any] | None = None
        self._sse_stop = False
        self._sse_supported: bool | None = None

    @property
    def api_version(self) -> str | None:
        return self._api_version

    @property
    def sse_supported(self) -> bool | None:
        return self._sse_supported

    @property
    def listening(self) -> bool:
        return self._sse_task is not None and not self._sse_task.done()

    def _ssl_arg(self) -> ssl.SSLContext | None:
        if not self.config.use_ssl:
            return None
        return self._ssl_context or cached_insecure_ssl_context()

    def _url(self, path: str) -> str:
        return f"{self._base}{path}"

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self.config.key:
            hdrs["hue-application-key"] = self.config.key
        if extra:
            hdrs.update(extra)
        return hdrs

    def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = make_lan_http_session(timeout=self.config.timeout)
        return self._session

    async def close(self) -> None:
        """Stop EventStream listener and close owned HTTP session."""
        sess = self._session if self._session is not self._external_session else None
        if sess is not None:
            self._session = None

        async def _teardown() -> None:
            try:
                await self.stop_eventstream()
            finally:
                if sess is not None:
                    with contextlib.suppress(Exception):
                        await sess.close()

        await finish_cleanup(_teardown())

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
        allow_404: bool = False,
    ) -> tuple[int, Any]:
        sess = self._ensure_session()
        kwargs: dict[str, Any] = {
            "headers": self._headers(headers),
        }
        if sess is self._external_session:
            kwargs["timeout"] = self._timeout
        if json_body is not None:
            kwargs["json"] = json_body
        ssl_ctx = self._ssl_arg()
        if ssl_ctx is not None:
            kwargs["ssl"] = ssl_ctx

        async with sess.request(method, self._url(path), **kwargs) as resp:
            raw = await resp.read()
            if resp.status in (401, 403):
                raise P.HueAuthError(f"Hue Bridge rejected application key (HTTP {resp.status})")
            if allow_404 and resp.status in (404, 405, 501):
                return resp.status, None
            if resp.status >= 400:
                safe_path = _redact_hue_secret(path, self.config.key)
                detail = ""
                if raw:
                    with contextlib.suppress(ValueError, TypeError):
                        err_doc = _jsonwire.loads(raw)
                        if isinstance(err_doc, Mapping) and isinstance(err_doc.get("errors"), list):
                            descs = [
                                str(e.get("description") or "").strip()
                                for e in err_doc["errors"]
                                if isinstance(e, Mapping)
                            ]
                            detail = "; ".join(d for d in descs if d)
                msg = f"Hue HTTP {resp.status} for {method} {safe_path}"
                raise P.HueProtocolError(
                    f"{msg}: {_redact_hue_secret(detail, self.config.key)}" if detail else msg
                )
            if not raw:
                return resp.status, None
            try:
                return resp.status, _jsonwire.loads(raw)
            except ValueError as exc:
                if allow_404:
                    return resp.status, None
                raise P.HueProtocolError(f"invalid JSON from Hue Bridge: {exc}") from exc

    async def get_bridge_config(self) -> dict[str, Any]:
        """Fetch unauthenticated ``GET /api/config`` bridge metadata."""
        _, data = await self._request_json("GET", "/api/config", headers={})
        if not isinstance(data, Mapping):
            raise P.HueProtocolError("expected JSON object from /api/config")
        return dict(data)

    async def _get_lights_v1(self) -> list[dict[str, Any]]:
        if not self.config.key:
            raise P.HueAuthError("Hue application key is required")
        key_q = quote(self.config.key, safe="")
        _, data = await self._request_json("GET", f"/api/{key_q}/lights")
        _check_v1_errors(data)
        if not isinstance(data, Mapping):
            raise P.HueProtocolError("expected JSON object from CLIP v1 /lights")
        self._api_version = "v1"
        lights: list[dict[str, Any]] = []
        for lid, item in data.items():
            if not isinstance(item, Mapping):
                continue
            rec = dict(item)
            rec["id"] = str(lid)
            rec["_api_version"] = "v1"
            lights.append(rec)
        return lights

    async def get_lights(self) -> list[dict[str, Any]]:
        """Fetch all lights via CLIP v2, falling back to CLIP v1 on unsupported bridges."""
        if not self.config.key:
            raise P.HueAuthError("Hue application key is required")
        if self._api_version != "v1":
            status, data = await self._request_json("GET", "/clip/v2/resource/light", allow_404=True)
            if status == 200 and isinstance(data, Mapping) and isinstance(data.get("data"), list):
                self._api_version = "v2"
                return [dict(item) for item in data["data"] if isinstance(item, Mapping)]
            if status not in (404, 405, 501) and data is not None:
                raise P.HueProtocolError("unexpected CLIP v2 light response")
        return await self._get_lights_v1()

    async def get_light(self, light_id: str) -> dict[str, Any]:
        """Fetch a single light resource by CLIP v2 UUID or CLIP v1 numeric ID."""
        if not self.config.key:
            raise P.HueAuthError("Hue application key is required")
        lid_q = quote(str(light_id), safe="")
        if self._api_version != "v1":
            status, data = await self._request_json(
                "GET", f"/clip/v2/resource/light/{lid_q}", allow_404=True
            )
            if status == 200 and isinstance(data, Mapping) and isinstance(data.get("data"), list):
                items = data["data"]
                if items and isinstance(items[0], Mapping):
                    self._api_version = "v2"
                    return dict(items[0])
                raise P.HueProtocolError(f"light {light_id!r} not found in CLIP v2 response")
        key_q = quote(self.config.key, safe="")
        _, v1_data = await self._request_json("GET", f"/api/{key_q}/lights/{lid_q}")
        _check_v1_errors(v1_data)
        if not isinstance(v1_data, Mapping):
            raise P.HueProtocolError(f"invalid CLIP v1 response for light {light_id!r}")
        self._api_version = "v1"
        rec = dict(v1_data)
        rec["id"] = str(light_id)
        rec["_api_version"] = "v1"
        return rec

    async def set_light_state(self, light_id: str, state: Mapping[str, Any]) -> Any:
        """Update light state via CLIP v2 ``PUT`` or CLIP v1 ``/state`` fallback."""
        if not self.config.key:
            raise P.HueAuthError("Hue application key is required")
        lid_q = quote(str(light_id), safe="")
        body = dict(state)
        if self._api_version is None:
            status, data = await self._request_json("GET", "/clip/v2/resource/light", allow_404=True)
            if status == 200 and isinstance(data, Mapping) and isinstance(data.get("data"), list):
                self._api_version = "v2"
            elif status in (404, 405, 501):
                self._api_version = "v1"
        if self._api_version != "v1":
            status, data = await self._request_json(
                "PUT",
                f"/clip/v2/resource/light/{lid_q}",
                json_body=body,
                allow_404=True,
            )
            if status not in (404, 405, 501):
                self._api_version = "v2"
                return data
            self._api_version = "v1"
        if (
            isinstance(body.get("on"), Mapping)
            or "dimming" in body
            or "color_temperature" in body
            or isinstance(body.get("color"), Mapping)
        ):
            raise P.HueProtocolError("CLIP v2 payload cannot be sent to CLIP v1 bridge")
        key_q = quote(self.config.key, safe="")
        _, v1_data = await self._request_json(
            "PUT",
            f"/api/{key_q}/lights/{lid_q}/state",
            json_body=body,
        )
        _check_v1_errors(v1_data)
        self._api_version = "v1"
        return v1_data

    async def listen_eventstream(
        self,
        callback: Callable[[list[dict[str, Any]]], Any] | None = None,
        *,
        on_connect: Callable[[], Any] | None = None,
    ) -> None:
        """Stream CLIP v2 SSE events from ``/eventstream/clip/v2`` until EOF or close."""
        if not self.config.key:
            raise P.HueAuthError("Hue application key is required")
        cb = callback or self._on_events
        sess = self._ensure_session()
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=self.config.timeout, sock_read=None)
        kwargs: dict[str, Any] = {
            "headers": self._headers({"Accept": "text/event-stream"}),
            "timeout": timeout,
        }
        ssl_ctx = self._ssl_arg()
        if ssl_ctx is not None:
            kwargs["ssl"] = ssl_ctx

        async with sess.get(self._url("/eventstream/clip/v2"), **kwargs) as resp:
            if resp.status in (401, 403):
                raise P.HueAuthError(f"Hue EventStream rejected key (HTTP {resp.status})")
            if resp.status in (404, 405, 501):
                self._sse_supported = False
                raise P.HueProtocolError(f"Hue EventStream unsupported (HTTP {resp.status})")
            if resp.status >= 400:
                raise P.HueProtocolError(f"Hue EventStream HTTP {resp.status}")
            self._sse_supported = True
            cb_conn = on_connect if on_connect is not None else self._on_connect
            if cb_conn is not None:
                await _maybe_await(cb_conn())

            data_lines: list[str] = []
            data_bytes = 0

            async def _flush() -> None:
                nonlocal data_bytes
                if not data_lines:
                    data_bytes = 0
                    return
                raw_json = "\n".join(data_lines).strip()
                data_lines.clear()
                data_bytes = 0
                if not raw_json:
                    return
                try:
                    parsed = _jsonwire.loads(raw_json)
                except ValueError:
                    return
                events = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else None)
                if events and cb is not None:
                    await _maybe_await(cb(events))

            buf = bytearray()

            async def _process_line(raw_line: bytes | memoryview) -> None:
                nonlocal data_bytes
                if not raw_line or raw_line == b"\r":
                    await _flush()
                    return
                if raw_line[0] == 58:  # ':' comment line
                    return
                line = codecs.utf_8_decode(raw_line, "replace")[0].rstrip("\r\n")
                if not line:
                    await _flush()
                elif line.startswith("data:"):
                    val = line[5:]
                    if val.startswith(" "):
                        val = val[1:]
                    data_bytes += len(val.encode("utf-8")) + (1 if data_lines else 0)
                    if data_bytes > MAX_SSE_EVENT_BYTES:
                        data_lines.clear()
                        data_bytes = 0
                        raise P.HueProtocolError("Hue EventStream event exceeded limit")
                    data_lines.append(val)

            async for chunk in resp.content.iter_any():
                if self._sse_stop:
                    break
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > MAX_SSE_BUF:
                    raise P.HueProtocolError("Hue EventStream buffer exceeded limit")
                start = 0
                with memoryview(buf) as mv:
                    while not self._sse_stop:
                        nl = buf.find(b"\n", start)
                        if nl < 0:
                            break
                        await _process_line(mv[start:nl])
                        start = nl + 1
                if start:
                    del buf[:start]
                    if not buf and buf.__sizeof__() > 16384:
                        buf = bytearray()
                if self._sse_stop:
                    break

            if not self._sse_stop:
                if buf:
                    with memoryview(buf) as mv:
                        await _process_line(mv)
                await _flush()

    def start_eventstream(
        self,
        callback: Callable[[list[dict[str, Any]]], Any] | None = None,
    ) -> asyncio.Task[Any]:
        """Start background CLIP v2 EventStream SSE listener with reconnect backoff."""
        if self._sse_task is not None and not self._sse_task.done():
            return self._sse_task
        self._sse_stop = False
        cb = callback or self._on_events

        async def _runner() -> None:
            if self._sse_supported is False:
                return
            backoff = 1.0
            disconnected_notified = False

            async def _handle_connected() -> None:
                nonlocal backoff, disconnected_notified
                backoff = 1.0
                disconnected_notified = False
                if self._on_connect is not None:
                    await _maybe_await(self._on_connect())

            async def _notify_disconnect_once() -> None:
                nonlocal disconnected_notified
                if not disconnected_notified:
                    disconnected_notified = True
                    if self._on_disconnect is not None:
                        await _maybe_await(self._on_disconnect())

            while not self._sse_stop:
                try:
                    await self.listen_eventstream(cb, on_connect=_handle_connected)
                    if not self._sse_stop:
                        await _notify_disconnect_once()
                except asyncio.CancelledError:
                    raise
                except P.HueAuthError:
                    await _notify_disconnect_once()
                    return
                except P.HueProtocolError as exc:
                    if "unsupported" in str(exc):
                        return
                    await _notify_disconnect_once()
                except Exception:
                    await _notify_disconnect_once()
                if self._sse_stop:
                    break
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)

        self._sse_task = asyncio.get_running_loop().create_task(_runner())
        return self._sse_task

    async def stop_eventstream(self) -> None:
        """Cancel and await the background EventStream SSE listener task."""
        self._sse_stop = True
        task = self._sse_task
        self._sse_task = None
        if task is not None:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            elif not task.cancelled():
                task.exception()


async def _run_with_auto_ssl(
    host: str,
    port: int,
    use_ssl: bool | None,
    timeout: float,
    session: aiohttp.ClientSession | None,
    fn: Callable[[HueBridgeClient], Any],
) -> tuple[bool, Any]:
    candidates = _ssl_candidates(port, use_ssl)
    last_exc: Exception | None = None
    for idx, ssl_flag in enumerate(candidates):
        cfg = HueConfig(host=host, port=int(port), use_ssl=ssl_flag, timeout=timeout)
        client = HueBridgeClient(cfg, session=session)
        try:
            res = await fn(client)
            return ssl_flag, res
        except (
            aiohttp.ClientConnectorSSLError,
            aiohttp.ClientConnectorError,
            aiohttp.ClientOSError,
            aiohttp.ServerDisconnectedError,
            ssl.SSLError,
        ) as exc:
            last_exc = exc
            if idx + 1 < len(candidates):
                continue
            raise
        finally:
            await client.close()
    assert last_exc is not None
    raise last_exc


async def async_pair_hue_bridge(
    host: str,
    *,
    port: int = P.DEFAULT_PORT,
    devicetype: str = "unihome#ha",
    timeout: float = 5.0,
    session: aiohttp.ClientSession | None = None,
    use_ssl: bool | None = None,
) -> dict[str, Any]:
    """Pair with a Hue Bridge via ``POST /api`` after the user presses the physical link button."""
    clean_host = str(host or "").strip()
    if not clean_host:
        return {"paired": False, "error": "host is required"}

    async def _pair(client: HueBridgeClient) -> Any:
        _, data = await client._request_json(
            "POST",
            "/api",
            json_body={"devicetype": devicetype, "generateclientkey": True},
            headers={},
        )
        return data

    try:
        resolved_ssl, data = await _run_with_auto_ssl(
            clean_host, int(port), use_ssl, timeout, session, _pair
        )
    except Exception as exc:
        return {
            "paired": False,
            "host": clean_host,
            "port": int(port),
            "error": str(exc) or type(exc).__name__,
        }

    items = data if isinstance(data, list) else [data]
    for item in items:
        if not isinstance(item, Mapping):
            continue
        succ = item.get("success")
        if isinstance(succ, Mapping):
            key = str(succ.get("username") or "")
            clientkey = str(succ.get("clientkey") or "")
            return {
                "paired": True,
                "host": clean_host,
                "port": int(port),
                "use_ssl": resolved_ssl,
                "key": key,
                "username": key,
                "clientkey": clientkey,
            }
        err = item.get("error")
        if isinstance(err, Mapping):
            etype = err.get("type")
            desc = str(err.get("description") or "")
            if etype == 101:
                return {
                    "paired": False,
                    "host": clean_host,
                    "port": int(port),
                    "use_ssl": resolved_ssl,
                    "error": "link_button_not_pressed",
                    "error_type": 101,
                    "description": desc or "link button not pressed",
                }
            return {
                "paired": False,
                "host": clean_host,
                "port": int(port),
                "use_ssl": resolved_ssl,
                "error": desc or f"error_{etype}",
                "error_type": etype,
            }
    return {
        "paired": False,
        "host": clean_host,
        "port": int(port),
        "use_ssl": resolved_ssl,
        "error": "unexpected_pairing_response",
    }


async def probe_hue_lan(
    host: str,
    port: int = P.DEFAULT_PORT,
    key: str = "",
    timeout: float = 3.5,
    use_ssl: bool | None = None,
    *,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Probe a Hue Bridge via ``/api/config`` and validate *key* when non-empty."""
    clean_host = str(host or "").strip()
    if not clean_host:
        return {"reachable": False, "host": clean_host, "port": int(port), "error": "host is required"}

    async def _probe(client: HueBridgeClient) -> tuple[dict[str, Any], bool | None, str | None]:
        cfg_data = await client.get_bridge_config()
        key_valid: bool | None = None
        api_version: str | None = None
        if key:
            client.config.key = key
            try:
                await client.get_lights()
                key_valid = True
                api_version = client.api_version
            except P.HueAuthError:
                key_valid = False
        return cfg_data, key_valid, api_version

    try:
        resolved_ssl, (cfg_data, key_valid, api_version) = await _run_with_auto_ssl(
            clean_host, int(port), use_ssl, timeout, session, _probe
        )
    except Exception as exc:
        err_msg = _redact_hue_secret(str(exc) or type(exc).__name__, key)
        return {
            "reachable": False,
            "host": clean_host,
            "port": int(port),
            "error": err_msg,
        }

    return {
        "reachable": True,
        "host": clean_host,
        "port": int(port),
        "use_ssl": resolved_ssl,
        "bridge_id": str(cfg_data.get("bridgeid") or ""),
        "mac": norm_mac_colon(cfg_data.get("mac") or ""),
        "model": str(cfg_data.get("modelid") or ""),
        "name": str(cfg_data.get("name") or ""),
        "sw_version": str(cfg_data.get("swversion") or ""),
        "api_version": api_version,
        "key_valid": key_valid,
    }
