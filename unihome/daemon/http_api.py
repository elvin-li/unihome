"""Small HTTP JSON API and Prometheus ``/metrics``.

GET  /healthz                       liveness, no auth
GET  /metrics                       Prometheus text
GET  /api/devices                   device list (tokens never included)
GET  /api/props?key=did:siid:piid   one or more ``key`` params
POST /api/props                     {"props": [{"did","siid","piid","value"}]}
POST /api/action                    {"did","siid","aiid","params":[...]}
GET  /api/latency                   per-transport health and RTT
Optional bearer token (``http.token``); bind address defaults to 127.0.0.1.
Binding a non-loopback address without a token is refused at start().
"""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any

from aiohttp import web

from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, is_write_ok

from .config import ConfigError, HttpConfig
from .interfaces import HubLike, health_rows, optional
from .metrics import Metrics

_LOG = logging.getLogger(__name__)
MAX_BATCH = 64
MAX_BODY_BYTES = 64 * 1024
MAX_IN_FLIGHT = 32
RATE_LIMIT_RPS = 40.0
RATE_LIMIT_BURST = 80.0
AUTH_FAIL_LIMIT = 10
AUTH_FAIL_WINDOW_S = 60.0
_MAX_TRACKED_CLIENTS = 256
REQUEST_TIMEOUT = 20.0


def device_json(d: DeviceInfo) -> dict[str, Any]:
    return {"did": d.did, "model": d.model, "name": d.name, "urn": d.urn, "ip": d.ip,
            "mac": d.mac, "parent_did": d.parent_did, "protocol": d.protocol, "online": d.online}


def prop_json(pv: PropValue) -> dict[str, Any]:
    return {"did": pv.key.did, "siid": pv.key.siid, "piid": pv.key.piid, "value": pv.value,
            "code": pv.code, "source": pv.source.value if pv.source else None}


class ApiError(Exception):
    __slots__ = ("message", "status")

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def _int(v: Any, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 0xFFFFFF:
        raise ApiError(400, f"{name} must be a non-negative integer")
    return v


def _did(v: Any) -> str:
    if not isinstance(v, (str, int)) or isinstance(v, bool) or not str(v) or len(str(v)) > 128:
        raise ApiError(400, "did must be a short string")
    return str(v)


def parse_key(text: str) -> PropKey:
    parts = text.split(":")
    if len(parts) != 3:
        raise ApiError(400, "key must be did:siid:piid")
    try:
        return PropKey(_did(parts[0]), _int(int(parts[1]), "siid"), _int(int(parts[2]), "piid"))
    except ValueError:
        raise ApiError(400, "siid and piid must be integers") from None


def is_loopback(host: str | None) -> bool:
    """True only for an address that cannot be reached from another machine."""
    if not host:
        return False  # empty = all interfaces
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def _is_loopback_host_header(host_header: str) -> bool:
    """Return True when an HTTP Host header names a loopback host (with optional port)."""
    s = host_header.strip()
    if not s:
        return False
    if s.startswith("["):
        end = s.find("]")
        if end < 0:
            return False
        rest = s[end + 1:]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return False
        host = s[1:end]
    elif s.count(":") == 1:
        host, port = s.split(":", 1)
        if not port.isdigit():
            return False
    else:
        host = s
    return is_loopback(host)


def _is_allowed_origin(origin: str) -> bool:
    """Return True only when an Origin header refers to an http(s) loopback origin."""
    try:
        parsed = urllib.parse.urlsplit(origin.strip())
        host = parsed.hostname
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and is_loopback(host)


class HttpApi:
    __slots__ = (
        "__dict__",
        "_app",
        "_auth_fails",
        "_auth_header",
        "_health",
        "_in_flight_sem",
        "_rate_buckets",
        "_runner",
        "cfg",
        "hub",
        "metrics",
        "port",
    )

    def __init__(self, cfg: HttpConfig, hub: HubLike, metrics: Metrics,
                 health: Callable[[], dict[str, Any]] | None = None) -> None:
        self.cfg, self.hub, self.metrics = cfg, hub, metrics
        self._health = health or dict
        self._runner: Any = None
        self.port: int = cfg.port
        self._app: Any = None
        raw_token = cfg.token if isinstance(cfg.token, str) else ""
        self._auth_header: bytes | None = f"Bearer {raw_token}".encode() if raw_token.strip() else None
        self._in_flight_sem = asyncio.Semaphore(MAX_IN_FLIGHT)
        self._rate_buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._auth_fails: OrderedDict[str, tuple[float, int]] = OrderedDict()

    @property
    def app(self) -> web.Application:
        if self._app is None:
            @web.middleware
            async def _mw(
                request: web.Request,
                handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
            ) -> web.StreamResponse:
                return await self._middleware(request, handler)

            app = web.Application(middlewares=[_mw], client_max_size=MAX_BODY_BYTES)
            r = app.router
            r.add_get("/healthz", self.healthz)
            r.add_get("/metrics", self.prom)
            r.add_get("/api/devices", self.devices)
            r.add_get("/api/props", self.get_props)
            r.add_post("/api/props", self.set_props)
            r.add_post("/api/action", self.action)
            r.add_get("/api/latency", self.latency)
            self._app = app
        return self._app

    # ---- lifecycle ----
    async def start(self) -> None:
        if self._auth_header is None and not is_loopback(self.cfg.host):
            raise ConfigError(
                f"http.host {self.cfg.host!r} is not loopback and http.token is empty; "
                "set http.token or bind to 127.0.0.1")
        self._runner = web.AppRunner(self.app, access_log=None)
        try:
            await self._runner.setup()
            site = web.TCPSite(self._runner, self.cfg.host, self.cfg.port)
            await site.start()
            socks = site._server.sockets if site._server else []  # type: ignore[union-attr]
            if socks:
                self.port = socks[0].getsockname()[1]
        except BaseException:
            await self.stop()
            raise
        _LOG.info("HTTP API on %s:%s", self.cfg.host, self.port)

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None:
            await runner.cleanup()

    # ---- auth + errors ----
    def _consume_rate_limit(self, client: str, now: float) -> bool:
        entry = self._rate_buckets.get(client)
        if entry is None:
            tokens = RATE_LIMIT_BURST
            if len(self._rate_buckets) >= _MAX_TRACKED_CLIENTS:
                self._rate_buckets.popitem(last=False)
        else:
            last_ts, last_tokens = entry
            tokens = min(RATE_LIMIT_BURST, last_tokens + max(0.0, now - last_ts) * RATE_LIMIT_RPS)
            self._rate_buckets.move_to_end(client)
        if tokens < 1.0:
            self._rate_buckets[client] = (now, tokens)
            return False
        self._rate_buckets[client] = (now, tokens - 1.0)
        return True

    def _auth_fail_blocked(self, client: str, now: float) -> bool:
        entry = self._auth_fails.get(client)
        if entry is None:
            return False
        win_start, count = entry
        if now - win_start >= AUTH_FAIL_WINDOW_S:
            self._auth_fails.pop(client, None)
            return False
        return count >= AUTH_FAIL_LIMIT

    def _record_auth_fail(self, client: str, now: float) -> None:
        entry = self._auth_fails.get(client)
        if entry is None or now - entry[0] >= AUTH_FAIL_WINDOW_S:
            if len(self._auth_fails) >= _MAX_TRACKED_CLIENTS and client not in self._auth_fails:
                self._auth_fails.popitem(last=False)
            self._auth_fails[client] = (now, 1)
        else:
            self._auth_fails[client] = (entry[0], entry[1] + 1)
            self._auth_fails.move_to_end(client)

    async def _middleware(self, request: web.Request,
                          handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
        t0 = time.monotonic()
        acquired = False
        try:
            client = request.remote or "unknown"
            if request.path != "/healthz" and not self._consume_rate_limit(client, t0):
                raise ApiError(429, "rate limit exceeded")
            if self._auth_header is None:
                host_hdr = request.headers.get("Host")
                if host_hdr is not None and not _is_loopback_host_header(host_hdr):
                    raise ApiError(403, "forbidden host")
                origin_hdr = request.headers.get("Origin")
                if origin_hdr is not None and not _is_allowed_origin(origin_hdr):
                    raise ApiError(403, "forbidden origin")
            elif request.path != "/healthz":
                if self._auth_fail_blocked(client, t0):
                    raise ApiError(429, "too many unauthorized attempts")
                supplied = request.headers.get("Authorization", "")
                if not hmac.compare_digest(supplied.encode(), self._auth_header):
                    self._record_auth_fail(client, t0)
                    raise ApiError(401, "unauthorized")
                self._auth_fails.pop(client, None)
            if self._in_flight_sem.locked():
                raise ApiError(429, "too many concurrent requests")
            await self._in_flight_sem.acquire()
            acquired = True
            resp = await asyncio.wait_for(handler(request), REQUEST_TIMEOUT)
            status = resp.status
        except ApiError as e:
            resp, status = web.json_response({"error": e.message}, status=e.status), e.status
        except web.HTTPException as e:
            resp, status = web.json_response({"error": e.reason}, status=e.status), e.status
        except TimeoutError:
            resp, status = web.json_response({"error": "timeout"}, status=504), 504
        except Exception:
            _LOG.exception("API error on %s", request.path)
            resp, status = web.json_response({"error": "internal error"}, status=500), 500
        finally:
            if acquired:
                self._in_flight_sem.release()
        route = request.match_info.route.resource.canonical if request.match_info.route.resource else "unmatched"
        self.metrics.inc("unihome_http_requests_total", {"path": route, "status": str(status)})
        self.metrics.observe("unihome_http_request_seconds", time.monotonic() - t0)
        return resp

    async def _body(self, request: web.Request) -> dict[str, Any]:
        if self._auth_header is None:
            if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
                raise ApiError(413, "request entity too large")
            if request.content_type != "application/json":
                raise ApiError(415, "Content-Type must be application/json")
        try:
            data = await request.json()
        except ValueError:
            raise ApiError(400, "body must be JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "body must be a JSON object")
        return data

    # ---- handlers ----
    async def healthz(self, _r: web.Request) -> web.Response:
        return web.json_response({"ok": True, **self._health()})

    async def prom(self, _r: web.Request) -> web.Response:
        return web.Response(text=self.metrics.render(), content_type="text/plain", charset="utf-8")

    async def devices(self, _r: web.Request) -> web.Response:
        return web.json_response({"devices": [device_json(d) for d in await self.hub.list_devices()]})

    async def get_props(self, request: web.Request) -> web.Response:
        raw = request.query.getall("key", [])
        if not raw or len(raw) > MAX_BATCH:
            raise ApiError(400, f"give 1..{MAX_BATCH} key=did:siid:piid parameters")
        res = await self.hub.get_props([parse_key(k) for k in raw])
        return web.json_response({"props": [prop_json(p) for p in res]})

    async def set_props(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        items = body.get("props")
        if not isinstance(items, list) or not 0 < len(items) <= MAX_BATCH:
            raise ApiError(400, f"props must be a list of 1..{MAX_BATCH} items")
        values: list[PropValue] = []
        for it in items:
            if not isinstance(it, dict) or "value" not in it:
                raise ApiError(400, "each prop needs did, siid, piid, value")
            key = PropKey(_did(it.get("did")), _int(it.get("siid"), "siid"), _int(it.get("piid"), "piid"))
            values.append(PropValue(key, it["value"]))
        t0 = time.monotonic()
        try:
            res = await self.hub.set_props(values)
        except ValueError as e:
            self.metrics.inc("unihome_commands_total", {"result": "error"})
            raise ApiError(400, str(e)) from None
        except Exception:
            self.metrics.inc("unihome_commands_total", {"result": "error"})
            raise
        self.metrics.observe("unihome_command_seconds", time.monotonic() - t0)
        ok = bool(res) and all(is_write_ok(p.code) for p in res)
        accepted = any(p.code == 1 for p in res)
        self.metrics.inc("unihome_commands_total", {"result": "ok" if ok else "error"})
        return web.json_response({"ok": ok, "accepted": accepted, "props": [prop_json(p) for p in res]})

    async def action(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        params = body.get("params", [])
        if not isinstance(params, list) or len(params) > MAX_BATCH:
            raise ApiError(400, f"params must be a list of at most {MAX_BATCH} items")
        call = ActionCall(_did(body.get("did")), _int(body.get("siid"), "siid"),
                          _int(body.get("aiid"), "aiid"), tuple(params))
        t0 = time.monotonic()
        try:
            result = await self.hub.call_action(call)
        except ValueError as e:
            self.metrics.inc("unihome_commands_total", {"result": "error"})
            raise ApiError(400, str(e)) from None
        except Exception:
            self.metrics.inc("unihome_commands_total", {"result": "error"})
            raise
        self.metrics.observe("unihome_command_seconds", time.monotonic() - t0)
        self.metrics.inc("unihome_commands_total", {"result": "ok"})
        return web.json_response({"result": result})

    async def latency(self, _r: web.Request) -> web.Response:
        out: dict[str, Any] = {}
        for h in health_rows(self.hub):
            row = asdict(h)
            row["kind"] = h.kind.value
            out[h.kind.value] = row
        extra = optional(self.hub, "latency")
        if extra:
            for name, stats in dict(extra()).items():
                out.setdefault(str(name), {}).update(stats)
        return web.json_response({"transports": out})
