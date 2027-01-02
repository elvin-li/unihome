"""Clean-room Haier China SmartHome cloud auth, inventory, and uSDK localKey client.

No Home Assistant imports. Never logs passwords, access tokens, refresh tokens, or localKeys.
"""
from __future__ import annotations



from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
import inspect
import json
import re
import logging
import secrets
import time
from typing import Any
from unihome.core.native import get_native_core
from unihome.core.values import safe_float
from urllib.parse import urlsplit
import asyncio
import base64
import contextlib
import zlib

from unihome.net import jsonwire
from unihome.net.backoff import Backoff
from unihome.net.engine import finish_cleanup, read_bounded_response
from unihome.platforms._lan_common import norm_mac_compact
from unihome.platforms.haier.protocol import HaierProtocolError
from unihome.platforms.haier.uss import CHINA_GW_HOST, CHINA_GW_PORT, fetch_china_local_key
HAIER_ZJ_HOST = "https://zj.haier.net"
_LOG = logging.getLogger(__name__)
HAIER_OAUTH_HOST = "https://ha.haier.net"
HAIER_UWS_HOST = "https://uws.haier.net"
APP_SOURCE_WXAPP = "wxapp"
APP_SOURCE_APP = "app"
APP_SOURCE_OAUTH = "oauth"
DEFAULT_APP_SOURCE = APP_SOURCE_WXAPP
APP_SOURCES: dict[str, tuple[str, str]] = {
    APP_SOURCE_WXAPP: ("MB-SHEZJAPPWXXCX-0000", "79ce99cc7f9804663939676031b8a427"),
    APP_SOURCE_APP: ("MB-UZHSH-0001", "5dfca8714eb26e3a776e58a8273c8752"),
    APP_SOURCE_OAUTH: ("MB-SHEZJAPPWXXCX-0000", "79ce99cc7f9804663939676031b8a427"),
}
DEFAULT_APP_ID = APP_SOURCES[DEFAULT_APP_SOURCE][0]
OAUTH_REFRESH_APP_ID = "MB-ISP72111109101-0004"
OAUTH_REFRESH_APP_VERSION = "1.0.0"
TOKEN_REFRESH_MARGIN_S = 120.0
OAUTH_REFRESH_COOLDOWN_S = 300.0
_MAX_BODY_BYTES = 256_000
_HAIER_SENSITIVE_QS_RE = re.compile(
    r"((?:[?&]|\b)(?:access_token|refresh_token|client_secret|code|signature|sign|token|key|password)=)([^&\s\"']+)",
    re.IGNORECASE,
)
def scrub_haier_url(text: str) -> str:
    """Redact sensitive query parameters from Haier cloud URLs or error strings."""
    if not text:
        return ""
    return _HAIER_SENSITIVE_QS_RE.sub(r"\1***", str(text))
class HaierCloudError(Exception):
    """Error raised during Haier cloud authentication or inventory calls."""

    __slots__ = ("code",)

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(scrub_haier_url(message) or code)
        self.code = code
def _mask_account(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "@" in s:
        user, _, dom = s.partition("@")
        head = user[:2] if len(user) > 2 else user[:1]
        return f"{head}***@{dom}"
    if len(s) >= 7:
        return f"{s[:3]}****{s[-4:]}"
    return s[:1] + "***"
@dataclass(slots=True)
class HaierCredentials:
    """Private Store-backed Haier China SmartHome credentials (OAuth tokens + optional password)."""

    access_token: str = ""
    refresh_token: str = ""
    client_id: str = ""
    app_source: str = DEFAULT_APP_SOURCE
    expires_at: float = 0.0
    account_hint: str = ""
    username: str = ""
    password: str = ""
    detached_external: bool = False

    @property
    def has_auth(self) -> bool:
        return bool(self.refresh_token or self.access_token or (self.username and self.password))

    def to_store(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "client_id": self.client_id,
            "app_source": self.app_source,
            "expires_at": float(self.expires_at),
            "account_hint": self.account_hint,
            "username": self.username,
            "password": self.password,
            "detached_external": bool(self.detached_external),
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "logged_in": self.has_auth,
            "account_hint": self.account_hint,
            "client_id": self.client_id,
            "app_source": self.app_source,
            "has_refresh_token": bool(self.refresh_token),
            "has_password": bool(self.username and self.password),
            "expires_at": float(self.expires_at),
        }

    @classmethod
    def from_store(cls, raw: Any) -> HaierCredentials:
        if not isinstance(raw, Mapping):
            return cls()
        return cls(
            access_token=str(raw.get("access_token") or ""),
            refresh_token=str(raw.get("refresh_token") or ""),
            client_id=str(raw.get("client_id") or ""),
            app_source=str(raw.get("app_source") or DEFAULT_APP_SOURCE),
            expires_at=safe_float(raw.get("expires_at"), 0.0) or 0.0,
            account_hint=str(raw.get("account_hint") or ""),
            username=str(raw.get("username") or ""),
            password=str(raw.get("password") or ""),
            detached_external=bool(raw.get("detached_external", False)),
        )
@dataclass(frozen=True, slots=True)
class HaierCloudDevice:
    """One Haier cloud appliance inventory record."""

    device_id: str
    name: str
    model: str
    product_code: str = ""
    online: bool = False
    wifi_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "model": self.model,
            "product_code": self.product_code,
            "online": self.online,
            "wifi_type": self.wifi_type,
        }
def _app_creds(app_source: str, fallback_id: str = DEFAULT_APP_ID) -> tuple[str, str]:
    src = str(app_source or DEFAULT_APP_SOURCE).strip().lower()
    if src in APP_SOURCES:
        return APP_SOURCES[src]
    for aid, akey in APP_SOURCES.values():
        if aid == fallback_id:
            return aid, akey
    return APP_SOURCES[DEFAULT_APP_SOURCE]
_STRIP_WS_TRANS = str.maketrans("", "", " \t\r\n")
_OK_RET_CODES = frozenset({None, "00000", "0", 0, 200})
_AUTH_RET_CODES = frozenset({"401", "1001", "1002", "20001", "43005"})
_AUTH_RET_INFO_TOKENS = ("无效token", "token无效", "invalid token", "token expired", "授权异常", "未授权")
def _sign_request(app_id: str, app_key: str, timestamp: str, url: str, body: str = "") -> str:
    return get_native_core().haier_sign_cloud_request(
        str(app_id), str(app_key), str(timestamp), str(url), str(body or "")
    )
def _extract_data(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise HaierCloudError("haier_bad_reply", "unexpected cloud response")
    ret_code = doc.get("retCode")
    if ret_code not in _OK_RET_CODES:
        ret_info = str(doc.get("retInfo") or f"Haier API error {ret_code}")
        low_info = ret_info.lower()
        is_auth = str(ret_code) in _AUTH_RET_CODES or any(tok in low_info for tok in _AUTH_RET_INFO_TOKENS)
        code = "haier_auth" if is_auth else "haier_http"
        raise HaierCloudError(code, ret_info)
    inner = doc.get("data")
    if isinstance(inner, Mapping):
        return dict(inner)
    return dict(doc)
def _token_bundle(
    data: Mapping[str, Any],
    *,
    fallback_client_id: str = "",
    fallback_refresh: str = "",
    app_source: str = DEFAULT_APP_SOURCE,
    account_hint: str = "",
    username: str = "",
    password: str = "",
    now: float | None = None,
) -> HaierCredentials:
    tok_src: Mapping[str, Any] = data
    if isinstance(data.get("tokenInfo"), Mapping):
        tok_src = data["tokenInfo"]
    access = str(
        tok_src.get("accountToken")
        or tok_src.get("accessToken")
        or tok_src.get("access_token")
        or ""
    ).strip()
    refresh = str(
        tok_src.get("refreshToken")
        or tok_src.get("refresh_token")
        or fallback_refresh
    ).strip()
    cid = str(
        tok_src.get("clientId")
        or tok_src.get("client_id")
        or data.get("clientId")
        or fallback_client_id
    ).strip()
    default_ttl = 86400 if (app_source or DEFAULT_APP_SOURCE).strip().lower() == APP_SOURCE_OAUTH else 7200
    expires_raw = tok_src.get("expiresIn")
    if expires_raw is None or expires_raw == "":
        expires_raw = tok_src.get("expires_in")
    parsed_ttl = safe_float(expires_raw)
    ttl = max(60.0, float(default_ttl) if parsed_ttl is None or parsed_ttl <= 0 else parsed_ttl)
    if not access and not refresh:
        raise HaierCloudError("haier_auth", "cloud reply did not contain tokens")
    cur = time.time() if now is None else float(now)
    return HaierCredentials(
        access_token=access,
        refresh_token=refresh,
        client_id=cid,
        app_source=app_source or DEFAULT_APP_SOURCE,
        expires_at=cur + ttl,
        account_hint=account_hint or _mask_account(username),
        username=username,
        password=password,
        detached_external=False,
    )
class HaierCloudClient:
    """HTTP client for Haier China SmartHome tokens, device inventory, and uSDK localKey."""

    __slots__ = (
        "__dict__",
        "_refresh_cooldown_until",
        "_session",
        "account_host",
        "app_id",
        "gw_host",
        "gw_port",
        "oauth_host",
        "retries",
        "timeout",
        "uws_host",
    )

    def __init__(
        self,
        session: Any,
        *,
        account_host: str = HAIER_ZJ_HOST,
        oauth_host: str = HAIER_OAUTH_HOST,
        uws_host: str = HAIER_UWS_HOST,
        gw_host: str = CHINA_GW_HOST,
        gw_port: int = CHINA_GW_PORT,
        app_id: str = DEFAULT_APP_ID,
        timeout: float = 15.0,
        retries: int = 2,
    ) -> None:
        self._session = session
        self.account_host = account_host.rstrip("/")
        self.oauth_host = oauth_host.rstrip("/")
        self.uws_host = uws_host.rstrip("/")
        self.gw_host = gw_host
        self.gw_port = int(gw_port)
        self.app_id = app_id
        self.timeout = max(2.0, float(timeout))
        self.retries = max(1, int(retries))
        self._refresh_cooldown_until: dict[str, float] = {}

    async def _req_json(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
    ) -> Any:
        import aiohttp

        host = urlsplit(url).netloc or "haier cloud"
        connect_to = min(8.0, self.timeout)
        client_timeout = aiohttp.ClientTimeout(
            total=self.timeout,
            connect=connect_to,
            sock_connect=connect_to,
            sock_read=self.timeout,
        )
        raw = b""
        status = 0
        for attempt in range(self.retries):
            req_headers = dict(headers or {})
            if attempt > 0:
                await asyncio.sleep(0.25)
                req_headers["Connection"] = "close"
            try:
                async with asyncio.timeout(self.timeout):
                    async with self._session.request(
                        method,
                        url,
                        json=json_body,
                        headers=req_headers,
                        allow_redirects=False,
                        timeout=client_timeout,
                    ) as resp:
                        raw = await read_bounded_response(resp, _MAX_BODY_BYTES) or b""
                        status = resp.status
                        break
            except TimeoutError:
                if attempt + 1 >= self.retries:
                    raise HaierCloudError(
                        "haier_timeout",
                        f"Haier cloud request timed out ({host}; check network or proxy bypass for *.haier.net)",
                    ) from None
            except aiohttp.ClientError as err:
                if attempt + 1 >= self.retries:
                    raise HaierCloudError(
                        "haier_http",
                        f"Haier cloud unreachable ({host}): {type(err).__name__}",
                    ) from None
        if status in (401, 403):
            raise HaierCloudError("haier_auth", f"Haier auth rejected (HTTP {status})")
        if status >= 400:
            raise HaierCloudError("haier_http", f"Haier cloud returned HTTP {status}")
        if len(raw) > _MAX_BODY_BYTES:
            raise HaierCloudError("haier_bad_reply", "Haier cloud reply exceeded size cap")
        try:
            return jsonwire.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise HaierCloudError("haier_bad_reply", "Haier cloud reply is not valid JSON") from None

    def _auth_headers(
        self,
        url: str,
        client_id: str,
        *,
        app_source: str = DEFAULT_APP_SOURCE,
        access_token: str = "",
        body_text: str = "",
    ) -> dict[str, str]:
        app_id, app_key = _app_creds(app_source, self.app_id)
        ts = str(int(time.time() * 1000))
        seq = time.strftime("%Y%m%d%H%M%S") + f"{secrets.randbelow(900000) + 100000}"
        hdr = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "appId": app_id,
            "appKey": app_key,
            "clientId": client_id,
            "timestamp": ts,
            "sequenceId": seq,
            "sign": _sign_request(app_id, app_key, ts, url, body_text),
            "timezone": "+8",
            "language": "zh-CN",
            "User-Agent": "okhttp/4.9.3",
        }
        if access_token:
            hdr["accessToken"] = access_token
        return hdr

    async def login_password(
        self,
        username: str,
        password: str,
        *,
        client_id: str = "",
        app_source: str = APP_SOURCE_APP,
    ) -> HaierCredentials:
        """Sign in with Haier account username and password."""
        user = str(username or "").strip()
        pw = str(password or "")
        if not user or not pw:
            raise HaierCloudError("haier_config", "username and password are required")
        cid = client_id.strip() or f"unihome-{secrets.token_hex(8)}"
        raw_src = str(app_source or "").strip().lower()
        src = APP_SOURCE_APP if raw_src in ("", "haier") else raw_src
        url = f"{self.account_host}/api-gw/oauthserver/account/v1/login"
        body = {"username": user, "password": pw}
        raw = await self._req_json(
            "POST",
            url,
            headers=self._auth_headers(url, cid, app_source=src, body_text=json.dumps(body)),
            json_body=body,
        )
        return _token_bundle(
            _extract_data(raw),
            fallback_client_id=cid,
            app_source=src,
            account_hint=_mask_account(user),
            username=user,
            password=pw,
        )

    async def refresh_tokens(self, creds: HaierCredentials) -> HaierCredentials:
        """Exchange ``refresh_token`` for a fresh ``access_token``."""
        if not creds.refresh_token:
            raise HaierCloudError("haier_auth", "refresh_token is missing")
        cid = creds.client_id or f"unihome-{secrets.token_hex(8)}"
        src = str(creds.app_source or DEFAULT_APP_SOURCE).strip().lower() or DEFAULT_APP_SOURCE
        if src == APP_SOURCE_OAUTH:
            url = f"{self.oauth_host}/api-gw/ha/se/account/refresh/token"
            body = {
                "refreshToken": creds.refresh_token,
                "clientId": cid,
                "grantType": "refresh_token",
            }
            headers = {
                "Connection": "keep-alive",
                "Content-Type": "application/json;charset=utf-8",
                "User-Agent": "Apache-HttpClient/4.5.14 (Java/1.8.0_442)",
                "appId": OAUTH_REFRESH_APP_ID,
                "appVersion": OAUTH_REFRESH_APP_VERSION,
                "clientId": cid,
                "Accept-Language": "zh",
                "timestamp": str(int(time.time() * 1000)),
            }
        else:
            url = f"{self.account_host}/api-gw/oauthserver/account/v1/refreshToken"
            body = {"refreshToken": creds.refresh_token}
            headers = self._auth_headers(url, cid, app_source=src, body_text=json.dumps(body))
        raw = await self._req_json("POST", url, headers=headers, json_body=body)
        return _token_bundle(
            _extract_data(raw),
            fallback_client_id=cid,
            fallback_refresh=creds.refresh_token,
            app_source=src,
            account_hint=creds.account_hint,
            username=creds.username,
            password=creds.password,
        )

    async def ensure_access_token(
        self,
        creds: HaierCredentials,
        *,
        now: float | None = None,
    ) -> tuple[str, HaierCredentials, bool]:
        """Return a valid ``access_token``, refreshing or re-logging in with saved password."""
        cur = time.time() if now is None else float(now)
        if creds.access_token and (creds.expires_at <= 0.0 or cur + TOKEN_REFRESH_MARGIN_S < creds.expires_at):
            return creds.access_token, creds, False
        cooldown_key = creds.refresh_token or creds.client_id or creds.account_hint
        if (
            creds.access_token
            and cur < creds.expires_at
            and cur < self._refresh_cooldown_until.get(cooldown_key, 0.0)
        ):
            return creds.access_token, creds, False
        if creds.refresh_token:
            cur_src = str(creds.app_source or DEFAULT_APP_SOURCE).strip().lower() or DEFAULT_APP_SOURCE
            cand_srcs: list[str] = [cur_src]
            if not (creds.username and creds.password):
                for alt in (APP_SOURCE_OAUTH, APP_SOURCE_WXAPP, APP_SOURCE_APP):
                    if alt not in cand_srcs:
                        cand_srcs.append(alt)
            last_refresh_err: HaierCloudError | None = None
            for cand_src in cand_srcs:
                try:
                    req_creds = creds if cand_src == cur_src else replace(creds, app_source=cand_src)
                    updated = await self.refresh_tokens(req_creds)
                    self._refresh_cooldown_until.pop(cooldown_key, None)
                    return updated.access_token, updated, True
                except HaierCloudError as err:
                    if last_refresh_err is None:
                        last_refresh_err = err
                    if err.code != "haier_auth":
                        break
            assert last_refresh_err is not None
            if creds.username and creds.password:
                pass
            elif creds.access_token and cur < creds.expires_at and last_refresh_err.code != "haier_auth":
                self._refresh_cooldown_until[cooldown_key] = cur + OAUTH_REFRESH_COOLDOWN_S
                return creds.access_token, creds, False
            else:
                raise last_refresh_err
        if creds.username and creds.password:
            updated = await self.login_password(
                creds.username,
                creds.password,
                client_id=creds.client_id,
            )
            self._refresh_cooldown_until.pop(cooldown_key, None)
            return updated.access_token, updated, True
        if creds.access_token and cur < creds.expires_at:
            return creds.access_token, creds, False
        if creds.access_token and creds.expires_at <= 0.0:
            return creds.access_token, creds, False
        raise HaierCloudError("haier_auth", "Haier account credentials expired")

    async def list_devices(self, creds: HaierCredentials) -> list[HaierCloudDevice]:
        """Fetch registered Haier SmartHome devices for the signed-in account."""
        cid = creds.client_id or "unihome"
        token, upd, _chg = await self.ensure_access_token(creds)
        url = f"{self.uws_host}/uds/v1/protected/deviceinfos"
        raw = await self._req_json(
            "GET",
            url,
            headers=self._auth_headers(url, cid, app_source=upd.app_source, access_token=token),
        )
        items: Any = None
        if isinstance(raw, Mapping):
            ret_code = raw.get("retCode")
            if ret_code not in _OK_RET_CODES:
                raise HaierCloudError("haier_http", str(raw.get("retInfo") or ret_code))
            items = raw.get("deviceinfos") or raw.get("devices") or raw.get("data")
            if isinstance(items, Mapping):
                items = items.get("deviceinfos") or items.get("devices") or items.get("list")
        if not isinstance(items, list):
            return []
        out: list[HaierCloudDevice] = []
        for it in items:
            if not isinstance(it, Mapping):
                continue
            did = str(it.get("deviceId") or it.get("device_id") or it.get("devId") or "").strip().upper()
            if not did:
                continue
            base_info = it.get("baseInfo") if isinstance(it.get("baseInfo"), Mapping) else {}
            type_info = it.get("typeInfo") if isinstance(it.get("typeInfo"), Mapping) else {}
            pcode = str(
                it.get("productCodeT")
                or it.get("productCode")
                or it.get("product_code")
                or base_info.get("productCodeT")
                or base_info.get("productCode")
                or type_info.get("productCode")
                or ""
            ).strip()
            wtype = str(
                it.get("wifiType")
                or it.get("typeId")
                or type_info.get("typeId")
                or ""
            ).strip()
            dtype = str(it.get("deviceType") or type_info.get("name") or "").strip()
            raw_model = str(
                it.get("deviceModel")
                or it.get("model")
                or it.get("productNameT")
                or it.get("productName")
                or base_info.get("deviceModel")
                or base_info.get("productNameT")
                or type_info.get("model")
                or ""
            ).strip()
            if pcode.lower() == "gk0gxp009" or "lhpa200" in raw_model.lower():
                model = raw_model or "LHPA200-1.0HU1"
            else:
                model = raw_model or pcode or dtype or wtype or f"haier-{did[-6:].lower()}"
            name = str(
                it.get("deviceName") or it.get("name") or dtype or raw_model or model or did
            ).strip()
            online = bool(it.get("isOnline") or it.get("online"))
            out.append(HaierCloudDevice(did, name, model, pcode, online, wtype))
        return out

    async def fetch_local_key(self, creds: HaierCredentials, device_id: str) -> tuple[str, int | None]:
        """Fetch ``(local_key, version)`` for *device_id* over the uSDK MQTT gateway."""
        token, _upd, _chg = await self.ensure_access_token(creds)
        try:
            return await fetch_china_local_key(
                token,
                device_id,
                host=self.gw_host,
                port=self.gw_port,
                timeout=min(self.timeout, 10.0),
            )
        except (HaierProtocolError, TimeoutError, OSError) as err:
            raise HaierCloudError("haier_key", str(err) or type(err).__name__) from None

    async def fetch_digital_model(
        self, creds: HaierCredentials, device_id: str
    ) -> list[dict[str, Any]]:
        """Fetch cloud digital-model attribute list for *device_id*."""
        cid = creds.client_id or "unihome"
        token, upd, _chg = await self.ensure_access_token(creds)
        did = norm_mac_compact(device_id)
        url = f"{self.uws_host}/shadow/v1/devdigitalmodels"
        body = {"deviceInfoList": [{"deviceId": did}]}
        raw = await self._req_json(
            "POST",
            url,
            headers=self._auth_headers(
                url,
                cid,
                app_source=upd.app_source,
                access_token=token,
                body_text=json.dumps(body),
            ),
            json_body=body,
        )
        data = _extract_data(raw)
        det = data.get("detailInfo")
        if not isinstance(det, Mapping):
            return []
        blob = det.get(did) or det.get(did.lower())
        if blob is None and len(det) == 1:
            blob = next(iter(det.values()))
        if isinstance(blob, str):
            try:
                parsed = jsonwire.loads(blob)
            except ValueError:
                return []
        elif isinstance(blob, Mapping):
            parsed = blob
        else:
            return []
        attrs = parsed.get("attributes") if isinstance(parsed, Mapping) else None
        return [dict(a) for a in attrs if isinstance(a, Mapping)] if isinstance(attrs, list) else []

    async def fetch_wss_gateway(self, creds: HaierCredentials) -> str:
        """Assign the Haier SmartHome cloud WebSocket gateway URL."""
        cid = creds.client_id or "unihome"
        token, upd, _chg = await self.ensure_access_token(creds)
        url = f"{self.uws_host}/gmsWS/wsag/assign"
        body = {"clientId": cid, "token": token}
        raw = await self._req_json(
            "POST",
            url,
            headers=self._auth_headers(
                url,
                cid,
                app_source=upd.app_source,
                access_token=token,
                body_text=json.dumps(body),
            ),
            json_body=body,
        )
        data = _extract_data(raw)
        addr = str(data.get("agAddr") or "").strip()
        if addr.startswith("http://"):
            addr = "wss://" + addr[7:]
        elif addr.startswith("https://"):
            addr = "wss://" + addr[8:]
        scheme = urlsplit(addr).scheme.lower()
        if scheme not in ("ws", "wss"):
            raise HaierCloudError("haier_bad_reply", "unexpected Haier WSS gateway address")
        return addr.rstrip("/")
# Retry window after an auth failure or missing login: 5-30 min with +/-20 % jitter.
_WS_AUTH_RETRY_MIN_S = 300.0
_WS_AUTH_RETRY_MAX_S = 1800.0
# Close the socket when nothing arrives for this many heartbeat intervals (half-open TCP).
_WS_IDLE_HEARTBEATS = 3.0
# WS-level PING interval. aiohttp closes the socket when no PONG comes back within half of it,
# and every inbound frame (PONG included) restarts the idle window above, so a gateway that
# ignores the app-level HeartBeat but answers PING is not reconnected on a quiet home.
_WS_PING_INTERVAL_S = 30.0


class HaierCloudWsSession:
    """Persistent Haier cloud WebSocket companion for digital-model attributes and commands."""

    __slots__ = (
        "_client_id",
        "_connected",
        "_device_ids",
        "_force_refresh",
        "_get_creds",
        "_hb_task",
        "_heartbeat_s",
        "_last_cloud_attrs",
        "_last_fallback_fetch_at",
        "_on_attrs",
        "_on_creds_updated",
        "_on_online",
        "_on_schema",
        "_schema_synced",
        "_send_lock",
        "_stopped",
        "_task",
        "_ws",
    )

    def __init__(
        self,
        get_creds: Callable[[], Awaitable[tuple[HaierCloudClient, HaierCredentials] | None]],
        device_ids: list[str],
        *,
        on_attrs: Callable[[str, dict[str, Any]], None] | None = None,
        on_schema: Callable[[str, list[dict[str, Any]]], None] | None = None,
        on_online: Callable[[str, bool], None] | None = None,
        on_creds_updated: Callable[[HaierCredentials], Any] | None = None,
        heartbeat_s: float = 60.0,
    ) -> None:
        self._get_creds = get_creds
        self._device_ids = list(
            dict.fromkeys(
                norm_mac_compact(d)
                for d in device_ids
                if d
            )
        )
        self._on_attrs = on_attrs
        self._on_schema = on_schema
        self._on_online = on_online
        self._on_creds_updated = on_creds_updated
        self._heartbeat_s = max(5.0, float(heartbeat_s))
        self._stopped = False
        self._connected = False
        self._ws: Any = None
        self._client_id = ""
        self._task: asyncio.Task[None] | None = None
        self._hb_task: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        self._last_cloud_attrs: dict[str, dict[str, Any]] = {}
        self._schema_synced: set[str] = set()
        self._last_fallback_fetch_at = -1e9
        self._force_refresh = False

    @property
    def connected(self) -> bool:
        return self._connected and self._ws is not None

    def start(self) -> None:
        if not self._device_ids:
            return
        self._stopped = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="haier_cloud_ws")

    async def stop(self) -> None:
        self._stopped = True
        self._connected = False
        tasks = [t for t in (self._hb_task, self._task) if t is not None]
        self._hb_task = None
        self._task = None
        ws, self._ws = self._ws, None
        self._last_cloud_attrs.clear()
        self._schema_synced.clear()
        self._last_fallback_fetch_at = -1e9
        for t in tasks:
            if not t.done():
                t.cancel()

        async def _teardown() -> None:
            try:
                if ws is not None:
                    with contextlib.suppress(Exception):
                        await ws.close()
            finally:
                for t in tasks:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await t

        await finish_cleanup(_teardown())

    async def send_command(
        self,
        device_id: str,
        cmd_args: Mapping[str, Any],
        *,
        delay_seconds: int = 0,
    ) -> bool:
        """Send a ``BatchCmdReq`` command over the live cloud WebSocket."""
        ws = self._ws
        if ws is None or not self._connected or not cmd_args:
            return False
        did = norm_mac_compact(device_id)
        sn = secrets.token_hex(16)
        payload = {
            "agClientId": self._client_id or "unihome",
            "topic": "BatchCmdReq",
            "content": {
                "trace": secrets.token_hex(16),
                "sn": sn,
                "data": [
                    {
                        "sn": sn,
                        "index": 0,
                        "delaySeconds": max(0, int(delay_seconds)),
                        "subSn": f"{sn}:0",
                        "deviceId": did,
                        "cmdArgs": dict(cmd_args),
                    }
                ],
            },
        }
        async with self._send_lock:
            cur_ws = self._ws
            if cur_ws is None or not self._connected:
                return False
            await cur_ws.send_str(jsonwire.dumps_compact(payload))
        return True

    def _emit_raw_attrs(self, did: str, raw_attrs: list[dict[str, Any]]) -> None:
        if self._on_attrs is None:
            return
        prev = self._last_cloud_attrs.setdefault(did, {})
        out: dict[str, Any] = {}
        for attr in raw_attrs:
            if not isinstance(attr, Mapping) or "value" not in attr:
                continue
            name = attr.get("name")
            if not name:
                continue
            key = str(name)
            val = attr["value"]
            if key not in prev or type(prev[key]) is not type(val) or prev[key] != val:
                prev[key] = val
                out[key] = val
        if out:
            with contextlib.suppress(Exception):
                self._on_attrs(did, out)

    def _handle_text(self, raw_text: str) -> None:
        try:
            msg = jsonwire.loads(raw_text)
        except ValueError:
            return
        if not isinstance(msg, Mapping) or msg.get("topic") != "GenMsgDown":
            return
        content = msg.get("content")
        if not isinstance(content, Mapping):
            return
        btype = content.get("businType")
        bdata = content.get("data")
        if not isinstance(bdata, str) or not bdata:
            return
        try:
            inner = jsonwire.loads(base64.b64decode(bdata))
        except Exception:
            return
        if not isinstance(inner, Mapping):
            return
        if btype == "DigitalModel":
            did = norm_mac_compact(str(inner.get("dev") or ""))
            args_b64 = inner.get("args")
            if not did or not isinstance(args_b64, str):
                return
            try:
                raw_json = zlib.decompress(base64.b64decode(args_b64), 16 + zlib.MAX_WBITS)
                dm = jsonwire.loads(raw_json)
            except Exception:
                return
            attrs = dm.get("attributes") if isinstance(dm, Mapping) else None
            if isinstance(attrs, list):
                self._emit_raw_attrs(did, attrs)
        elif btype in ("DevOnlineNotify", "DevOfflineNotify"):
            online = btype == "DevOnlineNotify"
            for raw_did in inner.get("devs") or ():
                did = norm_mac_compact(str(raw_did or ""))
                if did and self._on_online is not None:
                    with contextlib.suppress(Exception):
                        self._on_online(did, online)

    async def _heartbeat_loop(self, ws: Any, cid: str) -> None:
        try:
            while not self._stopped and self._ws is ws:
                await asyncio.sleep(self._heartbeat_s)
                if self._stopped or self._ws is not ws:
                    break
                hb = {
                    "agClientId": cid,
                    "topic": "HeartBeat",
                    "content": {"sn": secrets.token_hex(16), "duration": 0},
                }
                async with self._send_lock:
                    if self._ws is ws:
                        await ws.send_str(jsonwire.dumps_compact(hb))
        except asyncio.CancelledError:
            raise
        except Exception:
            with contextlib.suppress(Exception):
                await ws.close()

    async def _connect_once(self) -> bool:
        ctx = await self._get_creds()
        if ctx is None:
            return False
        client, creds = ctx
        if not creds.has_auth:
            return False
        if self._force_refresh and creds.access_token:
            # The server rejected the current token: treat it as expired so it is refreshed.
            creds = replace(creds, expires_at=1.0)
        token, upd, chg = await client.ensure_access_token(creds)
        self._force_refresh = False
        if chg and self._on_creds_updated is not None:
            with contextlib.suppress(Exception):
                res = self._on_creds_updated(upd)
                if inspect.isawaitable(res):
                    await res
        cid = upd.client_id or f"unihome-{secrets.token_hex(8)}"
        self._client_id = cid
        dm_fetched = False

        async def _sync_digital_models(*, mark_online: bool = True) -> None:
            nonlocal dm_fetched
            dm_fetched = True
            for did in self._device_ids:
                with contextlib.suppress(Exception):
                    raw_attrs = await client.fetch_digital_model(upd, did)
                    if raw_attrs:
                        if did not in self._schema_synced:
                            self._schema_synced.add(did)
                            if self._on_schema is not None:
                                with contextlib.suppress(Exception):
                                    self._on_schema(did, raw_attrs)
                        self._emit_raw_attrs(did, raw_attrs)
                        if mark_online and self._on_online is not None:
                            with contextlib.suppress(Exception):
                                self._on_online(did, True)

        try:
            gw = await client.fetch_wss_gateway(upd)
            import aiohttp

            ws_to_cls = getattr(aiohttp, "ClientWSTimeout", None)
            ws_timeout = ws_to_cls(ws_close=15.0) if ws_to_cls is not None else 15.0
            async with client._session.ws_connect(
                f"{gw}/userag",
                params={"token": token, "agClientId": cid},
                timeout=ws_timeout,
                heartbeat=min(_WS_PING_INTERVAL_S, self._heartbeat_s * _WS_IDLE_HEARTBEATS / 3.0),
            ) as ws:
                self._ws = ws
                self._connected = True
                await ws.send_str(
                    jsonwire.dumps_compact(
                        {
                            "agClientId": cid,
                            "topic": "BoundDevs",
                            "content": {"devs": list(self._device_ids)},
                        }
                    )
                )
                self._hb_task = asyncio.create_task(self._heartbeat_loop(ws, cid))
                await _sync_digital_models()
                idle_s = self._heartbeat_s * _WS_IDLE_HEARTBEATS
                while True:
                    try:
                        msg = await ws.receive(timeout=idle_s)
                    except TimeoutError:
                        _LOG.debug("Haier cloud WS idle for %.0f s; reconnecting", idle_s)
                        break
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        self._handle_text(msg.data)
                    elif msg.type in (
                        aiohttp.WSMsgType.CLOSE,
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSING,
                        aiohttp.WSMsgType.ERROR,
                    ):
                        break
        except asyncio.CancelledError:
            raise
        except Exception:
            if not dm_fetched:
                now_m = time.monotonic()
                if now_m - self._last_fallback_fetch_at >= 60.0:
                    self._last_fallback_fetch_at = now_m
                    await _sync_digital_models(mark_online=False)
            raise
        return True

    async def _run(self) -> None:
        backoff = 5.0
        auth_backoff = Backoff(_WS_AUTH_RETRY_MIN_S, _WS_AUTH_RETRY_MAX_S, jitter="spread")
        auth_reported = False
        try:
            while not self._stopped:
                had_auth = True
                auth_failed = False
                t0 = time.monotonic()
                try:
                    had_auth = await self._connect_once()
                    if had_auth:
                        auth_backoff.reset()
                        auth_reported = False
                    if had_auth and (time.monotonic() - t0) >= 30.0:
                        backoff = 5.0
                except asyncio.CancelledError:
                    raise
                except HaierCloudError as err:
                    if err.code == "haier_auth":
                        auth_failed = True
                        self._force_refresh = True
                        if not auth_reported:
                            auth_reported = True
                            _LOG.warning("Haier cloud WS auth failed; retrying later: %s", err)
                        else:
                            _LOG.debug("Haier cloud WS auth still failing; retrying later")
                    else:
                        _LOG.debug("Haier cloud WS error (%s); retrying", err.code)
                except Exception as err:
                    _LOG.debug("Haier cloud WS connect error (%s); retrying", type(err).__name__)
                finally:
                    self._connected = False
                    self._ws = None
                    hb, self._hb_task = self._hb_task, None
                    if hb is not None:
                        if not hb.done():
                            hb.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await hb
                        elif not hb.cancelled():
                            hb.exception()
                if self._stopped:
                    break
                if auth_failed or not had_auth:
                    await asyncio.sleep(auth_backoff.next())
                    continue
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 2.0)
        except asyncio.CancelledError:
            raise


__all__ = [
    "APP_SOURCES",
    "APP_SOURCE_APP",
    "APP_SOURCE_OAUTH",
    "APP_SOURCE_WXAPP",
    "DEFAULT_APP_ID",
    "DEFAULT_APP_SOURCE",
    "HAIER_OAUTH_HOST",
    "HAIER_UWS_HOST",
    "HAIER_ZJ_HOST",
    "HaierCloudClient",
    "HaierCloudDevice",
    "HaierCloudError",
    "HaierCloudWsSession",
    "HaierCredentials",
]
