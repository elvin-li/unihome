"""Async HTTP client and loopback detector for external Matter bridge daemons."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from unihome.core.values import safe_int
from unihome.net import jsonwire
import time
from typing import Any
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from .commissioning import compute_manual_pairing_code, format_manual_code, render_qr_svg

DEFAULT_HAMH_URL = "http://127.0.0.1:8482"
DEFAULT_MATTERBRIDGE_URL = "http://127.0.0.1:8283"

_SENSITIVE_FIELDS = frozenset({"auth_token", "token", "password", "secret", "passcode", "pin"})


def _redact_sensitive(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _redact_sensitive(v)
            for k, v in obj.items()
            if str(k).lower() not in _SENSITIVE_FIELDS
        }
    if isinstance(obj, list):
        return [_redact_sensitive(item) for item in obj]
    return obj


class MatterBridgeClientError(RuntimeError):
    """Raised when a bridge API request fails or returns invalid data."""

    __slots__ = ("status",)

    def __init__(self, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def normalize_bridge_url(url: str) -> str:
    """Validate and normalize an ``http://`` or ``https://`` bridge base URL."""
    raw = str(url or "").strip()
    if not raw:
        raise MatterBridgeClientError("bridge url is required")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise MatterBridgeClientError(f"invalid bridge url: {raw!r}")
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


@dataclass(slots=True)
class BridgeEndpointProbe:
    """Result of probing a candidate Matter bridge HTTP endpoint."""

    url: str
    reachable: bool
    backend: str = ""
    version: str = ""
    bridge_count: int = 0
    latency_ms: float = 0.0
    error: str = ""
    bridges: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "reachable": self.reachable,
            "backend": self.backend,
            "version": self.version,
            "bridge_count": self.bridge_count,
            "latency_ms": round(self.latency_ms, 1),
            "error": self.error,
            "bridges": list(self.bridges),
        }


def _normalize_bridge_record(raw: dict[str, Any], backend: str) -> dict[str, Any]:
    comm = raw.get("commissioning") if isinstance(raw.get("commissioning"), dict) else {}
    qr_code = str(
        comm.get("qrPairingCode")
        or comm.get("qr_pairing_code")
        or raw.get("qrPairingCode")
        or raw.get("qr_pairing_code")
        or ""
    ).strip()
    manual = str(
        comm.get("manualPairingCode")
        or comm.get("manual_pairing_code")
        or raw.get("manualPairingCode")
        or raw.get("manual_pairing_code")
        or ""
    ).strip()
    passcode = comm.get("passcode")
    if passcode is None:
        passcode = comm.get("pin")
    if passcode is None:
        passcode = raw.get("passcode")
    if passcode is None:
        passcode = raw.get("pin")
    discriminator = comm.get("discriminator")
    if discriminator is None:
        discriminator = raw.get("discriminator")
    if (
        not manual
        and isinstance(passcode, int)
        and not isinstance(passcode, bool)
        and isinstance(discriminator, int)
        and not isinstance(discriminator, bool)
    ):
        try:
            manual = compute_manual_pairing_code(passcode, discriminator)
        except ValueError:
            manual = ""
    qr_svg = ""
    if qr_code:
        try:
            qr_svg = render_qr_svg(qr_code)
        except ValueError:
            qr_svg = ""

    status_obj = raw.get("status") if isinstance(raw.get("status"), dict) else {}
    state = (
        status_obj.get("code")
        or status_obj.get("state")
        or raw.get("status")
        or ("running" if raw.get("running", True) else "stopped")
    )
    return {
        "id": str(raw.get("id") or raw.get("bridgeId") or raw.get("name") or "default"),
        "name": str(raw.get("name") or raw.get("id") or "Matter Bridge"),
        "backend": backend,
        "port": raw.get("port") or 5540,
        "status": str(state).lower() if not isinstance(state, dict) else "running",
        "device_count": raw["deviceCount"] if raw.get("deviceCount") is not None else (raw["device_count"] if raw.get("device_count") is not None else len(raw.get("devices") or ())),
        "commissioned": bool(comm.get("isCommissioned") or comm.get("commissioned") or raw.get("commissioned")),
        "fabric_count": len(comm.get("fabrics") or ()) if isinstance(comm.get("fabrics"), list) else max(0, safe_int(raw.get("fabric_count"), 0) or 0),
        "commissioning": {
            "discriminator": discriminator,
            "qr_payload": qr_code,
            "manual_code": manual,
            "manual_code_formatted": format_manual_code(manual) if manual else "",
            "qr_svg": qr_svg,
        },
        "filter": raw.get("filter") if isinstance(raw.get("filter"), dict) else {},
        "raw": _redact_sensitive(raw),
    }


def _flatten_devices(node: Any, out: list[dict[str, Any]], *, depth: int = 0) -> None:
    if isinstance(node, list):
        for item in node:
            _flatten_devices(item, out, depth=depth)
        return
    if not isinstance(node, dict):
        return
    eid = node.get("entityId") or node.get("entity_id")
    endpoints = node.get("endpoints")
    if eid or (node.get("id") and not isinstance(endpoints, list)):
        out.append(
            {
                "id": str(node.get("id") or eid or ""),
                "entity_id": str(eid or ""),
                "name": str(node.get("name") or node.get("label") or eid or ""),
                "device_type": str(node.get("deviceType") or node.get("device_type") or ""),
                "endpoint": node["endpoint"] if node.get("endpoint") is not None else node.get("number"),
            }
        )
    if isinstance(endpoints, list) and depth < 4:
        for child in endpoints:
            _flatten_devices(child, out, depth=depth + 1)


class MatterBridgeClient:
    """Async client supporting Home Assistant Matter Hub (HAMH) and Matterbridge APIs."""

    __slots__ = ("_auth_token", "_owned_session", "_session", "backend", "base_url", "timeout_s")

    def __init__(
        self,
        base_url: str = DEFAULT_HAMH_URL,
        *,
        backend: str = "auto",
        auth_token: str = "",
        timeout_s: float = 5.0,
        session: Any = None,
    ) -> None:
        self.base_url = normalize_bridge_url(base_url)
        kind = str(backend or "auto").strip().lower()
        self.backend = kind if kind in ("auto", "hamh", "matterbridge") else "auto"
        self._auth_token = str(auth_token or "").strip()
        self.timeout_s = max(0.5, float(timeout_s))
        self._session = session
        self._owned_session: Any = None

    async def close(self) -> None:
        """Close the client-owned aiohttp session, if any."""
        sess = self._owned_session
        self._owned_session = None
        if sess is not None and not getattr(sess, "closed", False):
            await sess.close()

    async def __aenter__(self) -> MatterBridgeClient:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.close()

    def __del__(self) -> None:
        sess = getattr(self, "_owned_session", None)
        if sess is not None and not getattr(sess, "closed", False):
            import warnings

            warnings.warn(
                "MatterBridgeClient had an unclosed aiohttp.ClientSession; use 'async with' or call 'await client.close()'",
                ResourceWarning,
                stacklevel=2,
            )

    def _headers(self, *, has_body: bool = False) -> dict[str, str]:
        hdrs: dict[str, str] = {"Accept": "application/json"}
        if has_body:
            hdrs["Content-Type"] = "application/json"
        if self._auth_token:
            hdrs["Authorization"] = f"Bearer {self._auth_token}"
        return hdrs

    async def _request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        timeout_s: float | None = None,
    ) -> tuple[int, Any]:
        url = self.base_url + path
        to = float(timeout_s or self.timeout_s)
        hdrs = self._headers(has_body=payload is not None)
        body_bytes = jsonwire.dumps_bytes(payload) if payload is not None else None

        if self._session is not None:
            try:
                import aiohttp

                client_to = aiohttp.ClientTimeout(total=to)
                async with self._session.request(
                    method, url, data=body_bytes, headers=hdrs, timeout=client_to
                ) as resp:
                    text = await resp.text()
                    try:
                        data = jsonwire.loads(text) if text.strip() else None
                    except ValueError:
                        data = text
                    return int(resp.status), data
            except Exception as exc:
                raise MatterBridgeClientError(str(exc)) from exc

        try:
            import aiohttp

            sess = self._owned_session
            if sess is None or getattr(sess, "closed", False):
                sess = aiohttp.ClientSession()
                self._owned_session = sess
            client_to = aiohttp.ClientTimeout(total=to)
            async with sess.request(
                method, url, data=body_bytes, headers=hdrs, timeout=client_to
            ) as resp:
                text = await resp.text()
                try:
                    data = jsonwire.loads(text) if text.strip() else None
                except ValueError:
                    data = text
                return int(resp.status), data
        except ImportError:
            pass
        except Exception as exc:
            raise MatterBridgeClientError(str(exc)) from exc

        def _sync_req() -> tuple[int, Any]:
            req = Request(url, data=body_bytes, headers=hdrs, method=method.upper())
            try:
                with urlopen(req, timeout=to) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    try:
                        return int(resp.status), jsonwire.loads(raw) if raw.strip() else None
                    except ValueError:
                        return int(resp.status), raw
            except Exception as exc:
                try:
                    code = getattr(exc, "code", 0)
                    if code:
                        raw = ""
                        with contextlib.suppress(Exception):
                            raw = exc.read().decode("utf-8", errors="replace")
                        try:
                            return int(code), jsonwire.loads(raw) if raw.strip() else raw
                        except Exception:
                            return int(code), raw
                    raise MatterBridgeClientError(str(exc)) from exc
                finally:
                    close_fn = getattr(exc, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()

        return await asyncio.to_thread(_sync_req)

    async def _req_json(self, method: str, path: str, payload: Any = None) -> Any:
        status, data = await self._request(method, path, payload)
        if status >= 400:
            detail = (
                data.get("message") or data.get("error")
                if isinstance(data, dict)
                else str(data or "")
            )
            raise MatterBridgeClientError(detail or f"HTTP {status}", status=status)
        return data

    async def _detect_and_probe(
        self,
    ) -> tuple[str, dict[str, Any] | None, Any, dict[str, Any] | None]:
        """Detect backend and preserve fetched payloads so probe_health avoids duplicate GETs."""
        if self.backend in ("hamh", "matterbridge"):
            return self.backend, None, None, None
        health_data: dict[str, Any] | None = None
        tried_bridges = False
        try:
            st, data = await self._request("GET", "/api/health", timeout_s=min(2.0, self.timeout_s))
            if st < 400 and isinstance(data, dict):
                health_data = data
                if (
                    "version" in data
                    or "bridges" in data
                    or "matter" in data
                    or b"matter" in jsonwire.dumps_bytes(data).lower()
                ):
                    tried_bridges = True
                    st2, bdata = await self._request("GET", "/api/matter/bridges", timeout_s=1.5)
                    if st2 < 400 and isinstance(bdata, (list, dict)):
                        self.backend = "hamh"
                        return "hamh", health_data, bdata, None
        except MatterBridgeClientError:
            pass
        if not tried_bridges:
            try:
                st, bdata = await self._request("GET", "/api/matter/bridges", timeout_s=min(2.0, self.timeout_s))
                if st < 400 and isinstance(bdata, (list, dict)):
                    self.backend = "hamh"
                    return "hamh", health_data, bdata, None
            except MatterBridgeClientError:
                pass
        try:
            st, sdata = await self._request("GET", "/api/settings", timeout_s=min(2.0, self.timeout_s))
            if st < 400 and isinstance(sdata, dict):
                self.backend = "matterbridge"
                return "matterbridge", None, None, sdata
        except MatterBridgeClientError:
            pass
        return "hamh", health_data, None, None

    async def detect_backend(self) -> str:
        """Detect whether the remote server exposes HAMH or Matterbridge routes."""
        kind, _, _, _ = await self._detect_and_probe()
        return kind

    async def probe_health(self) -> BridgeEndpointProbe:
        """Probe daemon health, version, and existing bridges without raising."""
        t0 = time.monotonic()
        try:
            kind, hdata, bdata, sdata = await self._detect_and_probe()
            version = ""
            bridges: list[dict[str, Any]] = []
            if kind == "hamh":
                if hdata is None:
                    _st_h, hraw = await self._request("GET", "/api/health")
                    hdata = hraw if isinstance(hraw, dict) else None
                if isinstance(hdata, dict):
                    version = str(hdata.get("version") or hdata.get("appVersion") or "")
                if bdata is None:
                    bdata = await self._req_json("GET", "/api/matter/bridges")
                items = bdata.get("bridges") if isinstance(bdata, dict) else bdata
                if isinstance(items, list):
                    bridges = [
                        _normalize_bridge_record(item, "hamh")
                        for item in items
                        if isinstance(item, dict)
                    ]
            else:
                if sdata is None:
                    st_s, sraw = await self._request("GET", "/api/settings")
                    if st_s >= 400:
                        raise MatterBridgeClientError(f"HTTP {st_s}", status=st_s)
                    sdata = sraw if isinstance(sraw, dict) else None
                if isinstance(sdata, dict):
                    version = str(sdata.get("matterbridgeVersion") or sdata.get("version") or "")
                    info = sdata.get("matterbridgeInformation") or {}
                    if isinstance(info, dict):
                        version = version or str(info.get("matterbridgeVersion") or "")
                        bridges = [_normalize_bridge_record(info, "matterbridge")]
            return BridgeEndpointProbe(
                url=self.base_url,
                reachable=True,
                backend=kind,
                version=version,
                bridge_count=len(bridges),
                latency_ms=(time.monotonic() - t0) * 1000.0,
                bridges=bridges,
            )
        except Exception as exc:
            return BridgeEndpointProbe(
                url=self.base_url,
                reachable=False,
                backend=self.backend if self.backend != "auto" else "",
                latency_ms=(time.monotonic() - t0) * 1000.0,
                error=str(exc),
            )

    async def list_bridges(self) -> list[dict[str, Any]]:
        """List all bridges registered on the target daemon."""
        kind = await self.detect_backend()
        if kind == "matterbridge":
            data = await self._req_json("GET", "/api/settings")
            if isinstance(data, dict):
                info = data.get("matterbridgeInformation")
                if isinstance(info, dict):
                    return [_normalize_bridge_record(info, "matterbridge")]
                return [_normalize_bridge_record(data, "matterbridge")]
            return []
        data = await self._req_json("GET", "/api/matter/bridges")
        items = data.get("bridges") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        return [_normalize_bridge_record(item, "hamh") for item in items if isinstance(item, dict)]

    async def get_bridge(self, bridge_id: str) -> dict[str, Any]:
        """Fetch detailed state and commissioning metadata for *bridge_id*."""
        kind = await self.detect_backend()
        if kind == "matterbridge":
            bridges = await self.list_bridges()
            return bridges[0] if bridges else {}
        data = await self._req_json("GET", f"/api/matter/bridges/{quote(str(bridge_id), safe='')}")
        if not isinstance(data, dict):
            return {}
        return _normalize_bridge_record(data, "hamh")

    async def create_bridge(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a new Matter bridge instance on HAMH."""
        kind = await self.detect_backend()
        if kind != "hamh":
            raise MatterBridgeClientError("create_bridge requires HAMH backend")
        data = await self._req_json("POST", "/api/matter/bridges", payload)
        return _normalize_bridge_record(data, "hamh") if isinstance(data, dict) else {"raw": data}

    async def update_bridge(self, bridge_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Update filter/settings of an existing HAMH bridge."""
        kind = await self.detect_backend()
        if kind != "hamh":
            raise MatterBridgeClientError("update_bridge requires HAMH backend")
        bid = quote(str(bridge_id), safe="")
        data = await self._req_json("PATCH", f"/api/matter/bridges/{bid}", payload)
        return _normalize_bridge_record(data, "hamh") if isinstance(data, dict) else {"raw": data}

    async def delete_bridge(self, bridge_id: str) -> bool:
        """Delete an existing HAMH bridge."""
        kind = await self.detect_backend()
        if kind != "hamh":
            raise MatterBridgeClientError("delete_bridge requires HAMH backend")
        bid = quote(str(bridge_id), safe="")
        await self._req_json("DELETE", f"/api/matter/bridges/{bid}")
        return True

    async def control_bridge(self, bridge_id: str, action: str) -> dict[str, Any]:
        """Start, stop, or restart a bridge daemon."""
        act = str(action or "").strip().lower()
        if act not in ("start", "stop", "restart"):
            raise MatterBridgeClientError(f"unsupported bridge action: {action}")
        kind = await self.detect_backend()
        if kind == "matterbridge":
            if act == "restart":
                return await self._req_json("POST", "/api/restart", {}) or {"ok": True}
            raise MatterBridgeClientError(f"Matterbridge only supports restart via API (got {act})")
        bid = quote(str(bridge_id), safe="")
        data = await self._req_json("POST", f"/api/matter/bridges/{bid}/actions/{act}", {})
        return _normalize_bridge_record(data, "hamh") if isinstance(data, dict) else {"ok": True, "action": act}

    async def get_bridge_devices(self, bridge_id: str) -> list[dict[str, Any]]:
        """List bridged endpoints/devices for *bridge_id*."""
        kind = await self.detect_backend()
        if kind == "matterbridge":
            data = await self._req_json("GET", "/api/devices")
            out: list[dict[str, Any]] = []
            _flatten_devices(data, out)
            return out
        bid = quote(str(bridge_id), safe="")
        data = await self._req_json("GET", f"/api/matter/bridges/{bid}/devices")
        out = []
        _flatten_devices(data, out)
        return out

    async def preview_filter(self, filter_payload: dict[str, Any]) -> Any:
        """Invoke HAMH server-side ``/api/matter/filter-preview`` when available."""
        kind = await self.detect_backend()
        if kind != "hamh":
            raise MatterBridgeClientError("server filter-preview requires HAMH backend")
        return await self._req_json("POST", "/api/matter/filter-preview", {"filter": filter_payload})


async def detect_local_bridge_servers(
    candidates: tuple[str, ...] | list[str] = (DEFAULT_HAMH_URL, DEFAULT_MATTERBRIDGE_URL),
    *,
    timeout_s: float = 1.5,
    session: Any = None,
) -> list[BridgeEndpointProbe]:
    """Probe local/Supervisor bridge endpoints concurrently without raising."""
    urls: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        try:
            norm = normalize_bridge_url(raw)
        except MatterBridgeClientError:
            continue
        if norm not in seen:
            seen.add(norm)
            urls.append(norm)

    if not urls:
        return []

    async def _probe_with(sess: Any) -> list[BridgeEndpointProbe]:
        async def _probe_one(url: str) -> BridgeEndpointProbe:
            client = MatterBridgeClient(url, timeout_s=timeout_s, session=sess)
            return await client.probe_health()

        return list(await asyncio.gather(*(_probe_one(u) for u in urls)))

    if session is not None:
        return await _probe_with(session)
    try:
        import aiohttp

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=max(0.5, float(timeout_s)))
        ) as owned_sess:
            return await _probe_with(owned_sess)
    except ImportError:
        return await _probe_with(None)


__all__ = [
    "DEFAULT_HAMH_URL",
    "DEFAULT_MATTERBRIDGE_URL",
    "BridgeEndpointProbe",
    "MatterBridgeClient",
    "MatterBridgeClientError",
    "detect_local_bridge_servers",
    "normalize_bridge_url",
]
