"""Async aiohttp HTTP/RPC client for Shelly Gen1, Gen2, and Gen3 LAN devices."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping, Sequence
import contextlib
from dataclasses import dataclass
import hashlib
import json
from typing import Any
from urllib.parse import urlencode

import aiohttp

from unihome.platforms._lan_common import LanHttpSessionMixin, format_http_base_url

from . import protocol as P


def _basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


@dataclass(slots=True)
class ShellyConfig:
    """Connection and polling configuration for one Shelly LAN device."""

    host: str
    port: int = P.DEFAULT_PORT
    password: str = ""
    username: str = "admin"
    gen: int = 0
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    timeout: float = 4.0
    poll_interval: float = 4.0
    confirm_window: float = 6.0


class ShellyLanClient(LanHttpSessionMixin):
    """Async local LAN client supporting Shelly Gen2/Gen3 RPC and Gen1 REST APIs."""

    __slots__ = (
        "_auth_lock",
        "_base",
        "_basic_auth",
        "_digest_challenge",
        "_digest_ha1",
        "_gen",
        "_nc",
        "_owns_session",
        "_req_timeout",
        "_session",
        "cfg",
        "device_info",
        "last_status",
    )

    def __init__(
        self,
        cfg: ShellyConfig,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.cfg = cfg
        self._session = session
        self._owns_session = session is None
        self._base = format_http_base_url(cfg.host, cfg.port)
        self._gen = int(cfg.gen) if cfg.gen else 0
        self._digest_challenge: dict[str, str] | None = None
        self._digest_ha1: tuple[tuple[str, str, str], str] | None = None
        self._basic_auth: str | None = None
        self._nc = 0
        self._auth_lock = asyncio.Lock()
        self._req_timeout = aiohttp.ClientTimeout(total=max(0.5, float(cfg.timeout)))
        self.device_info: dict[str, Any] = {}
        self.last_status: dict[str, Any] = {}

    @property
    def gen(self) -> int:
        return self._gen

    def _base_url(self) -> str:
        return self._base

    def _cached_basic_auth(self, user: str) -> str:
        if self._basic_auth is None:
            self._basic_auth = _basic_auth_header(user, self.cfg.password)
        return self._basic_auth

    def _cached_digest_ha1(self, user: str, challenge: Mapping[str, str]) -> str:
        realm = str(challenge.get("realm") or "")
        alg_upper = str(challenge.get("algorithm") or "SHA-256").strip().upper()
        key = (user, realm, alg_upper)
        cached = self._digest_ha1
        if cached is not None and cached[0] == key:
            return cached[1]
        hash_fn = hashlib.md5 if alg_upper == "MD5" else hashlib.sha256
        ha1 = hash_fn(f"{user}:{realm}:{self.cfg.password}".encode()).hexdigest()
        self._digest_ha1 = (key, ha1)
        return ha1

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Mapping[str, Any] | None = None,
        allow_404: bool = False,
    ) -> tuple[int, Any]:
        session = self._get_session()
        uri = f"{path}?{urlencode(params)}" if params else path
        url = f"{self._base_url()}{uri}"
        user = self.cfg.username or "admin"

        headers: dict[str, str] = {}
        used_challenge: dict[str, str] | None = None
        if self.cfg.password:
            async with self._auth_lock:
                if self._digest_challenge is not None and (self._gen >= 2 or path.startswith("/rpc/")):
                    self._nc += 1
                    used_challenge = self._digest_challenge
                    headers["Authorization"] = P.build_digest_auth_header(
                        username=user,
                        password=self.cfg.password,
                        method=method,
                        uri=uri,
                        challenge=used_challenge,
                        nc=self._nc,
                        ha1=self._cached_digest_ha1(user, used_challenge),
                    )
                elif self._gen == 1:
                    headers["Authorization"] = self._cached_basic_auth(user)

        try:
            async with session.request(
                method,
                url,
                json=json_body,
                headers=headers or None,
                timeout=self._req_timeout,
            ) as resp:
                status = resp.status
                www_auth = resp.headers.get("WWW-Authenticate", "")
                probed_ok: tuple[int, Any] | None = None
                probed_err_text: str | None = None
                if status == 429 and used_challenge is not None:
                    async with self._auth_lock:
                        if self._digest_challenge is used_challenge:
                            self._digest_challenge = None
                            self._nc = 0
                    if P.parse_digest_challenge(www_auth):
                        status = 401
                    else:
                        async with session.request(
                            method,
                            url,
                            json=json_body,
                            timeout=self._req_timeout,
                        ) as probe_resp:
                            status = probe_resp.status
                            www_auth = probe_resp.headers.get("WWW-Authenticate", "")
                            if status != 401:
                                if status == 404 and allow_404:
                                    return 404, None
                                if status >= 400:
                                    probed_err_text = (await probe_resp.text())[:200]
                                else:
                                    probed_ok = (status, await probe_resp.json(content_type=None))
                if status != 401:
                    if probed_ok is not None:
                        return probed_ok
                    if status == 404 and allow_404:
                        return 404, None
                    if status >= 400:
                        text = probed_err_text if probed_err_text is not None else (await resp.text())[:200]
                        raise P.ShellyProtocolError(
                            f"HTTP {status} for {uri}: {text[:200]}"
                        )
                    return status, await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise P.ShellyProtocolError(f"HTTP request failed for {uri}: {exc}") from exc

        # HTTP 401 challenge handling
        if not self.cfg.password:
            raise P.ShellyAuthError(f"Shelly device at {self.cfg.host} requires authentication")

        retry_headers: dict[str, str] = {}
        challenge = P.parse_digest_challenge(www_auth)
        if challenge:
            async with self._auth_lock:
                if self._digest_challenge is not None and self._digest_challenge is not used_challenge:
                    active_challenge = self._digest_challenge
                    self._nc += 1
                else:
                    self._digest_challenge = challenge
                    self._nc = 1
                    active_challenge = challenge
                retry_headers["Authorization"] = P.build_digest_auth_header(
                    username=user,
                    password=self.cfg.password,
                    method=method,
                    uri=uri,
                    challenge=active_challenge,
                    nc=self._nc,
                    ha1=self._cached_digest_ha1(user, active_challenge),
                )
        else:
            retry_headers["Authorization"] = self._cached_basic_auth(user)

        try:
            async with session.request(
                method,
                url,
                json=json_body,
                headers=retry_headers,
                timeout=self._req_timeout,
            ) as resp:
                if resp.status == 401:
                    raise P.ShellyAuthError(
                        f"Shelly authentication failed for {self.cfg.host}"
                    )
                if resp.status == 404 and allow_404:
                    return 404, None
                if resp.status >= 400:
                    text = await resp.text()
                    raise P.ShellyProtocolError(
                        f"HTTP {resp.status} for {uri}: {text[:200]}"
                    )
                return resp.status, await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise P.ShellyProtocolError(f"HTTP retry failed for {uri}: {exc}") from exc

    async def get_device_info(self) -> dict[str, Any]:
        """Fetch device metadata and auto-detect Gen2/Gen3 RPC vs Gen1 REST."""
        if self._gen >= 2:
            _, doc = await self._request_json("GET", "/rpc/Shelly.GetDeviceInfo")
            info = P.parse_shelly_info(doc)
        elif self._gen == 1:
            _, doc = await self._request_json("GET", "/shelly")
            info = P.parse_shelly_info(doc)
        else:
            status, doc = await self._request_json(
                "GET", "/rpc/Shelly.GetDeviceInfo", allow_404=True
            )
            raw_gen = doc.get("gen") if isinstance(doc, Mapping) else None
            gen_num = 0
            if raw_gen is not None and not isinstance(raw_gen, bool):
                with contextlib.suppress(TypeError, ValueError, OverflowError):
                    gen_num = int(raw_gen)
            if status == 200 and isinstance(doc, Mapping) and gen_num >= 2:
                info = P.parse_shelly_info(doc)
            else:
                _, doc = await self._request_json("GET", "/shelly")
                info = P.parse_shelly_info(doc)
        self._gen = info["gen"]
        self.device_info = info
        return info

    async def get_status(self) -> dict[str, Any]:
        """Fetch live component/telemetry status via Gen2/3 RPC or Gen1 ``/status``."""
        if self._gen == 0:
            await self.get_device_info()
        path = "/rpc/Shelly.GetStatus" if self._gen >= 2 else "/status"
        _, doc = await self._request_json("GET", path)
        if not isinstance(doc, Mapping):
            raise P.ShellyProtocolError(f"unexpected non-object response from {path}")
        status = doc if isinstance(doc, dict) else dict(doc)
        self.last_status = status
        return status

    async def refresh(self) -> dict[str, Any]:
        """Refresh device info (if unknown) and current status into one payload dict."""
        if not self.device_info or self._gen == 0:
            await self.get_device_info()
        status = await self.get_status()
        return {
            "gen": self._gen,
            "info": self.device_info,
            "status": status,
        }

    async def set_switch(self, channel: int = 0, *, on: bool) -> Any:
        """Set relay/plug output state on Gen2/3 ``/rpc/Switch.Set`` or Gen1 ``/relay/{ch}``."""
        if self._gen == 0:
            await self.get_device_info()
        ch = int(channel)
        if self._gen >= 2:
            _, doc = await self._request_json(
                "POST", "/rpc/Switch.Set", json_body={"id": ch, "on": bool(on)}
            )
            return doc
        turn = "on" if on else "off"
        _, doc = await self._request_json("GET", f"/relay/{ch}", params={"turn": turn})
        return doc

    async def set_light(
        self,
        channel: int = 0,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        rgb: Sequence[int] | None = None,
        color_temp: int | None = None,
    ) -> Any:
        """Set light state on Gen2/3 ``/rpc/Light.Set`` or Gen1 ``/light/{ch}``."""
        if self._gen == 0:
            await self.get_device_info()
        ch = int(channel)
        if self._gen >= 2:
            body: dict[str, Any] = {"id": ch}
            if on is not None:
                body["on"] = bool(on)
            if brightness is not None:
                body["brightness"] = max(0, min(100, int(brightness)))
            if rgb is not None and len(rgb) >= 3:
                body["rgb"] = [int(rgb[0]), int(rgb[1]), int(rgb[2])]
            if color_temp is not None:
                body["temp"] = int(color_temp)
            _, doc = await self._request_json("POST", "/rpc/Light.Set", json_body=body)
            return doc

        params: dict[str, Any] = {}
        if on is not None:
            params["turn"] = "on" if on else "off"
        if brightness is not None:
            params["brightness"] = max(1, min(100, int(brightness)))
        if rgb is not None and len(rgb) >= 3:
            params["mode"] = "color"
            params["red"] = int(rgb[0])
            params["green"] = int(rgb[1])
            params["blue"] = int(rgb[2])
        if color_temp is not None:
            params["temp"] = int(color_temp)
        _, doc = await self._request_json("GET", f"/light/{ch}", params=params)
        return doc


async def probe_shelly_lan(
    host: str,
    port: int = P.DEFAULT_PORT,
    password: str = "",
    timeout: float = 3.0,
    *,
    username: str = "admin",
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Probe a Shelly Gen1/Gen2/Gen3 device on the LAN and return normalized metadata."""
    cfg = ShellyConfig(
        host=host,
        port=port,
        password=password,
        username=username,
        timeout=timeout,
    )
    client = ShellyLanClient(cfg, session=session)
    info: dict[str, Any] = {}
    try:
        info = await client.get_device_info()
        status = await client.get_status()
    except P.ShellyAuthError as exc:
        out: dict[str, Any] = {
            "reachable": False,
            "host": host,
            "port": port,
            "auth_required": True,
            "error": str(exc),
        }
        if info:
            out.update(
                {
                    "gen": info["gen"],
                    "device_id": info["device_id"],
                    "mac": info["mac"],
                    "model": info["model"],
                    "name": info["name"],
                }
            )
        return out
    except Exception as exc:
        return {
            "reachable": False,
            "host": host,
            "port": port,
            "error": str(exc),
        }
    finally:
        with contextlib.suppress(Exception):
            await client.close()

    kind = P.infer_shelly_kind(
        model=info.get("model", ""),
        app=info.get("app", ""),
        profile=info.get("profile", ""),
        status=status,
    )
    return {
        "reachable": True,
        "host": host,
        "port": port,
        "gen": info["gen"],
        "device_id": info["device_id"],
        "mac": info["mac"],
        "model": info["model"],
        "app": info["app"],
        "name": info["name"],
        "fw_id": info["fw_id"],
        "auth_en": info["auth_en"],
        "kind": kind,
        "info": info,
        "status": status,
    }
