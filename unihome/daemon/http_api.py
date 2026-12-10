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


class HttpApi:
    __slots__ = ("__dict__", "_app", "_auth_header", "_health", "_runner", "cfg", "hub", "metrics", "port")

    def __init__(self, cfg: HttpConfig, hub: HubLike, metrics: Metrics,
                 health: Callable[[], dict[str, Any]] | None = None) -> None:
        self.cfg, self.hub, self.metrics = cfg, hub, metrics
        self._health = health or dict
        self._runner: Any = None
        self.port: int = cfg.port
        self._app: Any = None
        self._auth_header: bytes | None = f"Bearer {cfg.token}".encode() if cfg.token else None

    @property
    def app(self) -> web.Application:
        if self._app is None:
            @web.middleware
            async def _mw(
                request: web.Request,
                handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
            ) -> web.StreamResponse:
                return await self._middleware(request, handler)

            app = web.Application(middlewares=[_mw], client_max_size=64 * 1024)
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
        if not self.cfg.token and not is_loopback(self.cfg.host):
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
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    # ---- auth + errors ----
    async def _middleware(self, request: web.Request,
                          handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
        t0 = time.monotonic()
        try:
            if self._auth_header is not None and request.path != "/healthz":
                supplied = request.headers.get("Authorization", "")
                if not hmac.compare_digest(supplied.encode(), self._auth_header):
                    raise ApiError(401, "unauthorized")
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
        route = request.match_info.route.resource.canonical if request.match_info.route.resource else "unmatched"
        self.metrics.inc("unihome_http_requests_total", {"path": route, "status": str(status)})
        self.metrics.observe("unihome_http_request_seconds", time.monotonic() - t0)
        return resp

    async def _body(self, request: web.Request) -> dict[str, Any]:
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
        if not isinstance(params, list):
            raise ApiError(400, "params must be a list")
        call = ActionCall(_did(body.get("did")), _int(body.get("siid"), "siid"),
                          _int(body.get("aiid"), "aiid"), tuple(params))
        t0 = time.monotonic()
        try:
            result = await self.hub.call_action(call)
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
