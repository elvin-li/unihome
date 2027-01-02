"""Mainland China Panasonic Smart Cloud (``app.psmartcloud.com``) single-session HTTP client.

Implements:
- Pinned SHA-256 TLS certificate fingerprint for ``app.psmartcloud.com``.
- Triple-MD5 authentication flow (``UsrGetToken`` -> ``UsrLogin`` -> ``UsrGetBindDevInfo``).
- Shared single-session ``SSID`` across all appliances on the account with a 300-second
  re-login cooldown on auth errors (``4102`` / ``3003`` / ``3004``) to avoid kicking the user's phone app.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass, field
import hashlib
import inspect
import time
from typing import Any
from urllib.parse import quote

from unihome.net.engine import finish_cleanup
from unihome.platforms._lan_common import make_lan_http_session

from .china_protocols import (
    ChinaProtocol,
    build_control_request,
    build_status_request,
    filter_invalid_sentinels,
)

PSMARTCLOUD_CERT_SHA256 = "a03226da8dd2ef0ea7e390232eed88d27d36c9e1a3208439f20a4c37eec35948"
URL_GET_TOKEN = "https://app.psmartcloud.com/App/UsrGetToken"
URL_LOGIN = "https://app.psmartcloud.com/App/UsrLogin"
URL_GET_DEV = "https://app.psmartcloud.com/App/UsrGetBindDevInfo"

AUTH_ERROR_CODES = frozenset({"4102", "3003", "3004"})
RELOGIN_COOLDOWN_SECONDS = 300.0

_FINGERPRINT_OBJ: Any = None


def psmartcloud_ssl() -> Any:
    """Return pinned ``aiohttp.Fingerprint`` for ``app.psmartcloud.com``."""
    global _FINGERPRINT_OBJ
    if _FINGERPRINT_OBJ is None:
        import aiohttp

        _FINGERPRINT_OBJ = aiohttp.Fingerprint(bytes.fromhex(PSMARTCLOUD_CERT_SHA256))
    return _FINGERPRINT_OBJ


def triple_md5_password(username: str, password: str, token_start: str) -> str:
    """Compute Panasonic Smart China triple-MD5 uppercase login token."""
    pwd_md5 = hashlib.md5(password.encode("utf-8")).hexdigest().upper()
    inter_md5 = hashlib.md5((pwd_md5 + username).encode("utf-8")).hexdigest().upper()
    return hashlib.md5((inter_md5 + token_start).encode("utf-8")).hexdigest().upper()


def _mask_account(raw: str) -> str:
    s = str(raw or "").strip()
    if len(s) <= 4:
        return "***" if s else ""
    return f"{s[:3]}****{s[-2:]}"


def _response_error_code(data: Any) -> str:
    if not isinstance(data, Mapping):
        return ""
    ec = data.get("errorCode")
    if ec not in (None, ""):
        return str(ec)
    err = data.get("error")
    if isinstance(err, Mapping):
        nc = err.get("code")
        if nc not in (None, ""):
            return str(nc)
    return ""


@dataclass(slots=True)
class PanasonicChinaCredentials:
    """Stored credentials & session state for one Panasonic China account."""

    username: str = ""
    password: str = ""
    usr_id: str = ""
    ss_id: str = ""
    family_id: str = ""
    real_family_id: str = ""
    account_hint: str = ""
    device_tokens: dict[str, str] = field(default_factory=dict)

    @property
    def has_session(self) -> bool:
        return bool(self.usr_id and self.ss_id)

    @property
    def has_login_creds(self) -> bool:
        return bool(self.username and self.password)

    def to_store(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "password": self.password,
            "usr_id": self.usr_id,
            "ss_id": self.ss_id,
            "family_id": self.family_id,
            "real_family_id": self.real_family_id,
            "account_hint": self.account_hint or _mask_account(self.username or self.usr_id),
            "device_tokens": dict(self.device_tokens),
        }

    @classmethod
    def from_store(cls, raw: Mapping[str, Any] | None) -> PanasonicChinaCredentials:
        if not isinstance(raw, Mapping):
            return cls()
        raw_toks = raw.get("device_tokens")
        toks = (
            {str(k): str(v) for k, v in raw_toks.items() if k and v}
            if isinstance(raw_toks, Mapping)
            else {}
        )
        return cls(
            username=str(raw.get("username") or "").strip(),
            password=str(raw.get("password") or ""),
            usr_id=str(raw.get("usr_id") or raw.get("usrId") or "").strip(),
            ss_id=str(raw.get("ss_id") or raw.get("ssId") or "").strip(),
            family_id=str(raw.get("family_id") or raw.get("familyId") or "").strip(),
            real_family_id=str(raw.get("real_family_id") or raw.get("realFamilyId") or "").strip(),
            account_hint=str(raw.get("account_hint") or "").strip(),
            device_tokens=toks,
        )


class PanasonicChinaSession:
    """Shared single-session HTTP client for Panasonic Smart China cloud."""

    def __init__(
        self,
        session: Any = None,
        creds: PanasonicChinaCredentials | None = None,
        *,
        on_update: Callable[[PanasonicChinaCredentials], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        relogin_cooldown_s: float = RELOGIN_COOLDOWN_SECONDS,
        timeout: float = 10.0,
    ) -> None:
        self._session = session
        self._owns_session = False
        self.creds = creds or PanasonicChinaCredentials()
        self._on_update = on_update
        self._clock = clock
        self._cooldown_s = float(relogin_cooldown_s)
        self._timeout = float(timeout)
        self._refresh_lock = asyncio.Lock()
        self._generation = 0
        self._last_relogin_at: float | None = None

    @property
    def generation(self) -> int:
        return self._generation

    def _get_session(self) -> Any:
        if self._session is None or getattr(self._session, "closed", False):
            self._session = make_lan_http_session(timeout=max(1.0, self._timeout))
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        sess = self._session if self._owns_session else None
        if self._owns_session:
            self._session = None
            self._owns_session = False
        if sess is not None and not getattr(sess, "closed", False):
            await finish_cleanup(sess.close())

    async def __aenter__(self) -> PanasonicChinaSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    def request_headers(
        self,
        *,
        use_xtoken: bool = False,
        referer: str = "",
    ) -> dict[str, str]:
        headers = {
            "User-Agent": "SmartApp",
            "Content-Type": "application/json",
        }
        if self.creds.ss_id:
            cookie_val = f"SSID={self.creds.ss_id}"
            headers["Cookie"] = cookie_val
            if use_xtoken:
                headers["xtoken"] = cookie_val
        if referer:
            headers["Referer"] = referer
        return headers

    async def _post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
        allow_non_json: bool = False,
    ) -> Any:
        import json as _json
        from unihome.net.engine import read_bounded_response

        sess = self._get_session()
        hdrs = dict(headers) if headers is not None else self.request_headers()
        async with asyncio.timeout(self._timeout):
            async with sess.post(
                url,
                json=payload,
                headers=hdrs,
                ssl=psmartcloud_ssl(),
            ) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if status >= 400:
                    raise RuntimeError(f"Panasonic Smart Cloud HTTP {status}")
                if getattr(resp, "content", None) is not None:
                    raw = await read_bounded_response(resp, 524_288) or b""
                    if len(raw) > 524_288:
                        raise RuntimeError("Panasonic Smart Cloud response exceeded 512 KiB")
                    try:
                        return _json.loads(raw.decode("utf-8", errors="replace"))
                    except Exception:
                        if allow_non_json:
                            return {}
                        raise
                try:
                    return await resp.json()
                except Exception:
                    if allow_non_json:
                        return {}
                    raise

    async def _emit_update(self) -> None:
        if self._on_update is None:
            return
        res = self._on_update(self.creds)
        if inspect.isawaitable(res):
            await res

    async def async_login(
        self,
        username: str,
        password: str,
    ) -> tuple[PanasonicChinaCredentials, dict[str, dict[str, Any]]]:
        """Run ``UsrGetToken`` -> ``UsrLogin`` -> ``UsrGetBindDevInfo`` and update session."""
        user = str(username or "").strip()
        if not user or not password:
            raise ValueError("username and password are required")

        tok_res = await self._post_json(
            URL_GET_TOKEN,
            {"id": 1, "uiVersion": 4.0, "params": {"usrId": user}},
            headers={"User-Agent": "SmartApp", "Content-Type": "application/json"},
        )
        results = tok_res.get("results") if isinstance(tok_res, Mapping) else None
        if not isinstance(results, Mapping) or not results.get("token"):
            raise RuntimeError(f"Panasonic GetToken failed: {tok_res}")

        pwd_hash = triple_md5_password(user, password, str(results["token"]))
        login_res = await self._post_json(
            URL_LOGIN,
            {
                "id": 2,
                "uiVersion": 4.0,
                "params": {
                    "telId": "00:00:00:00:00:00",
                    "checkFailCount": 0,
                    "usrId": user,
                    "pwd": pwd_hash,
                },
            },
            headers={"User-Agent": "SmartApp", "Content-Type": "application/json"},
        )
        lres = login_res.get("results") if isinstance(login_res, Mapping) else None
        if not isinstance(lres, Mapping) or not lres.get("ssId"):
            raise RuntimeError(f"Panasonic UsrLogin failed: {login_res}")

        self.creds = PanasonicChinaCredentials(
            username=user,
            password=password,
            usr_id=str(lres.get("usrId") or user),
            ss_id=str(lres.get("ssId") or ""),
            family_id=str(lres.get("familyId") or ""),
            real_family_id=str(lres.get("realFamilyId") or ""),
            account_hint=_mask_account(user),
            device_tokens=dict(self.creds.device_tokens),
        )
        devices = await self.async_list_bound_devices() or {}
        for dev_id, params in devices.items():
            tok = str(params.get("token") or "").strip()
            if tok:
                self.creds.device_tokens[dev_id] = tok
        self._generation += 1
        self._last_relogin_at = self._clock()
        await self._emit_update()
        return self.creds, devices

    async def async_list_bound_devices(self) -> dict[str, dict[str, Any]] | None:
        """Fetch bound-device metadata via ``UsrGetBindDevInfo`` using current ``SSID``."""
        if not self.creds.has_session:
            return None
        dev_res = await self._post_json(
            URL_GET_DEV,
            {
                "id": 3,
                "uiVersion": 4.0,
                "params": {
                    "realFamilyId": self.creds.real_family_id,
                    "familyId": self.creds.family_id,
                    "usrId": self.creds.usr_id,
                },
            },
        )
        if not isinstance(dev_res, Mapping):
            return None
        ec = _response_error_code(dev_res)
        if ec and ec != "0":
            return None
        results = dev_res.get("results")
        if not isinstance(results, Mapping):
            return None
        dev_list = results.get("devList")
        if not isinstance(dev_list, list):
            return None
        devices: dict[str, dict[str, Any]] = {}
        for dev in dev_list:
            if not isinstance(dev, Mapping) or not dev.get("deviceId"):
                continue
            did = str(dev["deviceId"])
            params = dict(dev.get("params") or {}) if isinstance(dev.get("params"), Mapping) else {}
            for k in ("deviceName", "devSubTypeId", "brandName"):
                if dev.get(k) and k not in params:
                    params[k] = dev[k]
            devices[did] = params
        return devices

    async def async_refresh_session(self, seen_generation: int) -> bool:
        """Re-authenticate silently when session expired, honoring cooldown and lock."""
        if not self.creds.has_login_creds:
            return False
        async with self._refresh_lock:
            if self._generation != seen_generation:
                return True
            now = self._clock()
            if self._last_relogin_at is not None and (now - self._last_relogin_at) < self._cooldown_s:
                return False
            self._last_relogin_at = now
            await self.async_login(self.creds.username, self.creds.password)
            return True

    def _build_referer(self, protocol: ChinaProtocol, *, device_id: str, dev_sub_type_id: str = "", device_name: str = "") -> str:
        if not protocol.referer_template:
            return ""
        dev_type = str(dev_sub_type_id or "CABINET").upper()
        return protocol.referer_template.format(
            dev_type=dev_type,
            device_id=quote(str(device_id or ""), safe=""),
            usr_id=quote(str(self.creds.usr_id or ""), safe=""),
            ssid=quote(str(self.creds.ss_id or ""), safe=""),
            device_name=quote(str(device_name or ""), safe=""),
        )

    async def async_fetch_device_status(
        self,
        device_id: str,
        token: str,
        protocol: ChinaProtocol,
        *,
        dev_sub_type_id: str = "",
        device_name: str = "",
        _retried: bool = False,
    ) -> dict[str, Any]:
        """Poll one Panasonic Smart China appliance status endpoint."""
        seen_gen = self._generation
        payload = build_status_request(
            protocol,
            usr_id=self.creds.usr_id,
            device_id=device_id,
            token=token,
        )
        raw = await self._post_json(
            protocol.get_url,
            payload,
            headers=self.request_headers(use_xtoken=protocol.use_xtoken_header),
        )
        ec = _response_error_code(raw)
        if ec in AUTH_ERROR_CODES and not _retried:
            if await self.async_refresh_session(seen_gen):
                return await self.async_fetch_device_status(
                    device_id,
                    token,
                    protocol,
                    dev_sub_type_id=dev_sub_type_id,
                    device_name=device_name,
                    _retried=True,
                )
        if ec and ec != "0":
            raise RuntimeError(f"Panasonic status error {ec} for {device_id}")

        results = dict(raw.get("results") or {}) if isinstance(raw, Mapping) and isinstance(raw.get("results"), Mapping) else {}
        if protocol.status_all_field_map:
            mapped: dict[str, Any] = {}
            for ext_k, int_k in protocol.status_all_field_map.items():
                if ext_k in results:
                    mapped[int_k] = results[ext_k]
            merged = {k: v for k, v in results.items() if k not in protocol.status_all_field_map}
            merged.update(mapped)
            results = merged

        if protocol.uses_status_all:
            with contextlib.suppress(Exception):
                all_devs = await self.async_list_bound_devices() or {}
                sa = (all_devs.get(device_id) or {}).get("statusAll")
                if isinstance(sa, Mapping):
                    for ext_k, val in sa.items():
                        int_k = protocol.status_all_field_map.get(ext_k, ext_k)
                        if isinstance(val, bool):
                            results[int_k] = val
                        else:
                            try:
                                results[int_k] = int(val)
                            except (TypeError, ValueError, OverflowError):
                                results[int_k] = val

        if protocol.aux_get_url and protocol.aux_sensor_keys:
            with contextlib.suppress(Exception):
                aux_res = await self._post_json(
                    protocol.aux_get_url,
                    {
                        "id": protocol.status_request_id,
                        "params": {"token": token, "deviceId": device_id, "usrId": self.creds.usr_id},
                    },
                    headers=self.request_headers(),
                )
                ar = aux_res.get("results") if isinstance(aux_res, Mapping) else None
                if isinstance(ar, Mapping):
                    for ak in protocol.aux_sensor_keys:
                        if ak in ar:
                            results[ak] = ar[ak]

        merged_state = dict(protocol.default_params)
        merged_state.update(filter_invalid_sentinels(results))
        return merged_state

    async def async_send_device_command(
        self,
        device_id: str,
        token: str,
        protocol: ChinaProtocol,
        changes: Mapping[str, Any],
        *,
        current_state: Mapping[str, Any] | None = None,
        command_cache: Mapping[str, Any] | None = None,
        dev_sub_type_id: str = "",
        device_name: str = "",
        _retried: bool = False,
    ) -> dict[str, Any]:
        """Send control changes to a Panasonic Smart China appliance."""
        seen_gen = self._generation
        latest_state = current_state
        if protocol.merge_current_status_for_control and latest_state is None:
            latest_state = await self.async_fetch_device_status(
                device_id,
                token,
                protocol,
                dev_sub_type_id=dev_sub_type_id,
                device_name=device_name,
            )

        body, applied = build_control_request(
            protocol,
            usr_id=self.creds.usr_id,
            device_id=device_id,
            token=token,
            changes=changes,
            current_state=latest_state,
            command_cache=command_cache,
        )
        referer = self._build_referer(
            protocol,
            device_id=device_id,
            dev_sub_type_id=dev_sub_type_id,
            device_name=device_name,
        )
        raw = await self._post_json(
            protocol.set_url,
            body,
            headers=self.request_headers(use_xtoken=protocol.use_xtoken_header, referer=referer),
            allow_non_json=protocol.allow_non_json_set_response,
        )
        ec = _response_error_code(raw)
        if ec in AUTH_ERROR_CODES and not _retried:
            if await self.async_refresh_session(seen_gen):
                return await self.async_send_device_command(
                    device_id,
                    token,
                    protocol,
                    changes,
                    current_state=latest_state,
                    command_cache=command_cache,
                    dev_sub_type_id=dev_sub_type_id,
                    device_name=device_name,
                    _retried=True,
                )
        if ec and ec != "0":
            raise RuntimeError(f"Panasonic command error {ec} for {device_id}: {raw}")
        return applied
