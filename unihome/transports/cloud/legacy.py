"""Legacy Xiaomi-account login and RC4-signed api.io.mi.com requests.

Login is the three-step ``serviceLogin`` -> ``serviceLoginAuth2`` -> STS
redirect that yields ``ssecurity`` and a ``serviceToken`` cookie. Requests are
signed and encrypted with :mod:`unihome.transports.cloud.rc4`.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import string
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from unihome.core.types import DeviceInfo

if TYPE_CHECKING:
    import aiohttp
from unihome.net.jsonwire import dumps_compact, loads
from unihome.transports.cloud import rc4
from unihome.transports.cloud.api import (
    AuthError,
    CloudApi,
    CloudError,
    TwoFactorRequired,
    _result,
    device_rows,
    fold_split_devices,
    parse_device,
)
from unihome.transports.cloud.oauth import _SessionOwner
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.cloud.tokens import TokenStore

SID = "xiaomiio"
STS_CALLBACK = "https://sts.api.io.mi.com/sts"
_JSON_PREFIX = "&&&START&&&"
_UA_ALPHABET = string.ascii_uppercase
_BASE_COOKIES = {
    "locale": "en_GB",
    "timezone": "GMT+00:00",
    "is_daylight": "0",
    "dst_offset": "0",
    "channel": "MI_APP_STORE",
}


def _strip(text: str) -> dict[str, Any]:
    text = text.removeprefix(_JSON_PREFIX)
    try:
        v = loads(text)
    except ValueError as e:
        raise CloudError("account server sent non-JSON reply") from e
    if not isinstance(v, dict):
        raise CloudError("account server sent unexpected reply")
    return v


class LegacyAuth(_SessionOwner):
    """Session state for the legacy cloud. Password is held only in memory and
    only if the caller passes it; the store keeps ``ssecurity`` + ``serviceToken``."""

    _TOKEN_KIND = "legacy"

    def __init__(
        self,
        endpoints: CloudEndpoints,
        store: TokenStore,
        *,
        username: str | None = None,
        password: str | None = None,
        session: aiohttp.ClientSession | None = None,
        rand: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        super().__init__(session)
        self.endpoints = endpoints
        self.store = store
        self.username = username
        self._password = password
        self._rand = rand
        self._token: dict[str, Any] | None = None
        self._loaded = False
        self._lock = asyncio.Lock()
        self.client_id = "".join(_UA_ALPHABET[b % 26] for b in rand(6))
        self.user_agent = (
            f"Android-7.1.1-1.0.0-ONEPLUS A3010-136-{self.client_id} APP/xiaomi.smarthome APPV/62830"
        )

    async def session_token(self, *, relogin: bool = False, failed_token: str | None = None) -> dict[str, Any]:
        async with self._lock:
            await self._load()
            if (
                relogin
                and failed_token is not None
                and self._token is not None
                and self._token.get("service_token") != failed_token
            ):
                return self._token
            if relogin or not self._token:
                await self._login()
            assert self._token is not None
            return self._token

    async def login(self) -> None:
        async with self._lock:
            await self._login()

    async def _login(self) -> None:
        tok = self._token if isinstance(self._token, dict) else {}
        uid = str(tok.get("user_id") or self.username or "")
        pt = str(tok.get("pass_token") or "")
        if uid and pt and await self._login_with_pass_token(uid, pt):
            return
        if not self.username or not self._password:
            raise AuthError("legacy cloud session expired and no credentials were supplied")
        import aiohttp

        base = self.endpoints.account_base
        s = self.session()
        cookies = {"sdkVersion": "accountsdk-18.8.15", "deviceId": self.client_id, "userId": self.username}
        hdr = {"User-Agent": self.user_agent}
        try:
            async with s.get(f"{base}/pass/serviceLogin", params={"sid": SID, "_json": "true"},
                             headers=hdr, cookies=cookies) as r:
                step1 = _strip(await r.text())
            form = {
                "sid": SID,
                "hash": hashlib.md5(self._password.encode()).hexdigest().upper(),
                "callback": STS_CALLBACK,
                "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
                "user": self.username,
                "_json": "true",
            }
            if step1.get("_sign"):
                form["_sign"] = step1["_sign"]
            async with s.post(f"{base}/pass/serviceLoginAuth2", data=form, headers=hdr,
                              cookies=cookies) as r:
                if r.status != 200:
                    raise AuthError(f"account login HTTP {r.status}", status=r.status)
                step2 = _strip(await r.text())
            if step2.get("notificationUrl"):
                url = step2["notificationUrl"]
                if url.startswith("/"):
                    url = base + url
                raise TwoFactorRequired(url)
            await self._finish(step2, hdr)
        except (TimeoutError, aiohttp.ClientError) as e:
            raise CloudError(f"account login unreachable: {type(e).__name__}") from e

    async def _login_with_pass_token(self, user_id: str, pass_token: str) -> bool:
        """Refresh ``ssecurity`` and ``serviceToken`` using a saved ``passToken``."""
        import aiohttp

        base = self.endpoints.account_base
        s = self.session()
        hdr = {"User-Agent": self.user_agent}
        try:
            async with s.get(
                f"{base}/pass/serviceLogin",
                params={"sid": SID, "_json": "true"},
                headers=hdr,
                cookies={"userId": user_id, "passToken": pass_token},
            ) as r:
                if r.status != 200:
                    return False
                step1 = _strip(await r.text())
            if not step1.get("location") or not step1.get("ssecurity"):
                return False
            if not step1.get("userId"):
                step1["userId"] = user_id
            await self._finish(step1, hdr, fallback_pass_token=pass_token)
            return True
        except (AuthError, TimeoutError, aiohttp.ClientError):
            return False

    async def _finish(
        self,
        step2: dict[str, Any],
        hdr: dict[str, str],
        *,
        fallback_pass_token: str = "",
    ) -> None:
        """Follow the STS ``location`` redirect chain for a serviceToken and persist the session."""
        from urllib.parse import parse_qs

        if step2.get("code", 0) != 0 or not step2.get("ssecurity") or not step2.get("location"):
            raise AuthError("account login rejected", code=step2.get("code"))
        url = str(step2["location"])
        service_token = ""
        pass_token = str(step2.get("passToken") or fallback_pass_token or "")
        sess = self.session()
        followed_skip = False
        for _ in range(8):
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise AuthError("STS redirect returned invalid location")
            async with sess.get(url, headers=hdr, allow_redirects=False) as r:
                pt_ck = r.cookies.get("passToken")
                if pt_ck is not None and pt_ck.value:
                    pass_token = pt_ck.value
                st = r.cookies.get("serviceToken")
                if st is not None and st.value:
                    service_token = st.value
                    break
                loc = r.headers.get("Location")
                if 300 <= r.status < 400 and loc:
                    url = urljoin(url, loc)
                    continue
                if not followed_skip:
                    skip_vals = parse_qs(parsed.query).get("skipUrl")
                    if skip_vals and skip_vals[0]:
                        followed_skip = True
                        url = urljoin(url, skip_vals[0])
                        continue
                break
        if not service_token:
            raise AuthError("STS step returned no serviceToken")
        tok: dict[str, Any] = {
            "kind": "legacy",
            "user_id": str(step2.get("userId", "")),
            "c_user_id": str(step2.get("cUserId", "")),
            "ssecurity": step2["ssecurity"],
            "service_token": service_token,
        }
        if pass_token:
            tok["pass_token"] = pass_token
        self._token = tok
        self._loaded = True
        await self.store.save(tok)

    # ---- QR-code login (scan with the Mi Home app) ----
    async def qr_start(self) -> dict[str, str]:
        """Ask the account server for a login QR. Returns ``qr`` (image URL),
        ``login_url`` (what the QR encodes) and ``lp`` (long-poll URL)."""
        import aiohttp

        base = self.endpoints.account_base
        params = {
            "_qrsize": "240", "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue", "callback": STS_CALLBACK,
            "_hasLogo": "false", "sid": SID, "serviceParam": "", "_locale": "en_GB",
            "_dc": str(int(time.time() * 1000)),
        }
        try:
            async with self.session().get(f"{base}/longPolling/loginUrl", params=params,
                                          headers={"User-Agent": self.user_agent}) as r:
                if r.status != 200:
                    raise CloudError(f"QR login HTTP {r.status}", status=r.status)
                body = _strip(await r.text())
        except (TimeoutError, aiohttp.ClientError) as e:
            raise CloudError(f"QR login unreachable: {type(e).__name__}") from e
        if body.get("code", 0) != 0 or not body.get("lp") or not body.get("loginUrl"):
            raise CloudError("QR login: server sent no QR", code=body.get("code"))
        return {"qr": str(body.get("qr") or ""), "login_url": str(body["loginUrl"]),
                "lp": str(body["lp"])}

    async def qr_wait(self, lp: str, *, deadline: float, poll_timeout: float = 30.0) -> None:
        """Long-poll until the user confirms in the app or ``deadline`` (monotonic)."""
        import aiohttp

        hdr = {"User-Agent": self.user_agent}
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AuthError("QR login expired")
            try:
                async with self.session().get(
                    lp, headers=hdr,
                    timeout=aiohttp.ClientTimeout(total=min(poll_timeout, left)),
                ) as r:
                    if r.status != 200:
                        await asyncio.sleep(min(1.0, max(0.0, left)))
                        continue
                    body = _strip(await r.text())
            except TimeoutError:
                continue  # normal: nobody scanned yet
            except aiohttp.ClientError as e:
                raise CloudError(f"QR login poll failed: {type(e).__name__}") from e
            if not body.get("location") or not body.get("ssecurity"):
                await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
                continue  # poll answered "not yet"
            try:
                async with self._lock:
                    await self._finish(body, hdr)
            except (TimeoutError, aiohttp.ClientError) as e:
                raise CloudError(f"QR login finish failed: {type(e).__name__}") from e
            return

    async def close(self) -> None:
        await self.close_session()

    def __repr__(self) -> str:
        return f"LegacyAuth(region={self.endpoints.region!r}, logged_in={self._token is not None})"


class LegacyApi(CloudApi):
    style = "legacy"
    path_prop_get = "/miotspec/prop/get"
    path_prop_set = "/miotspec/prop/set"
    path_action = "/miotspec/action"
    path_devices = "/home/device_list"

    def __init__(self, auth: LegacyAuth, *, clock: Callable[[], float] | None = None) -> None:
        self.auth = auth
        self._clock = clock
        self._headers_cache: dict[str, str] | None = None
        self._cookies_cache: tuple[str, str, dict[str, str]] | None = None

    def _headers(self, *, plain: bool = False) -> dict[str, str]:
        if plain:
            return {"Content-Type": "application/x-www-form-urlencoded"}
        if self._headers_cache is None:
            self._headers_cache = {
                "User-Agent": getattr(self.auth, "user_agent", "Dalvik/2.1.0 (Linux; U; Android 13)"),
                "Accept-Encoding": "identity",
                "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
                "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
                "Content-Type": "application/x-www-form-urlencoded",
            }
        return self._headers_cache

    async def close(self) -> None:
        await self.auth.close()

    async def _post(self, path: str, payload: dict[str, Any], tok: dict[str, Any]):
        return await self._post_to(path, payload, tok)

    async def _post_to(
        self,
        path: str,
        payload: dict[str, Any],
        tok: dict[str, Any],
        *,
        base_url: str | None = None,
        plain_headers: bool = False,
    ):
        now = self._clock() if self._clock else None
        nonce = rc4.make_nonce(now, self.auth._rand)
        params, sn = rc4.encrypt_params(
            "POST", path, tok["ssecurity"], nonce,
            {"data": dumps_compact(payload)})
        uid = tok.get("user_id", "")
        svc_tok = tok["service_token"]
        cached = self._cookies_cache
        if cached is None or cached[0] != uid or cached[1] != svc_tok:
            cookies = {
                **_BASE_COOKIES,
                "userId": uid,
                "yetAnotherServiceToken": svc_tok,
                "serviceToken": svc_tok,
            }
            self._cookies_cache = (uid, svc_tok, cookies)
        else:
            cookies = cached[2]
        url = (base_url.rstrip("/") if base_url else self.auth.endpoints.legacy_api_base) + path
        async with self.auth.session().post(
            url,
            data=params,
            headers=self._headers(plain=plain_headers),
            cookies=cookies,
        ) as r:
            if r.status in (401, 403, 426):
                return r.status, None
            if r.status != 200:
                raise CloudError(f"{path}: HTTP {r.status}", status=r.status)
            raw = await r.read()
        try:
            return 200, loads(rc4.decrypt(sn, raw))
        except ValueError as e:
            raise CloudError(f"{path}: undecodable reply") from e

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        def _refresh(tok: dict[str, Any]) -> Any:
            if isinstance(self.auth, LegacyAuth):
                return self.auth.session_token(relogin=True, failed_token=tok.get("service_token"))
            return self.auth.session_token(relogin=True)

        return await self._call_with_refresh(
            path,
            lambda tok: self._post(path, payload, tok),
            self.auth.session_token,
            _refresh,
            rejected_msg="session rejected after re-login",
        )

    async def request_base(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
        plain_headers: bool = False,
    ) -> Any:
        """Invoke an RC4-signed Xiaomi API endpoint with optional custom base URL and plain headers."""
        def _refresh(tok: dict[str, Any]) -> Any:
            if isinstance(self.auth, LegacyAuth):
                return self.auth.session_token(relogin=True, failed_token=tok.get("service_token"))
            return self.auth.session_token(relogin=True)

        return await self._call_with_refresh(
            path,
            lambda tok: self._post_to(path, payload, tok, base_url=base_url, plain_headers=plain_headers),
            self.auth.session_token,
            _refresh,
            rejected_msg="session rejected after re-login",
        )

    async def device_list(self) -> list[DeviceInfo]:
        payload = {"getVirtualModel": True, "getHuamiDevices": 1, "get_split_device": True,
                   "support_smart_home": True}
        res = _result(await self._call(self.path_devices, payload), "device_list")
        devs = fold_split_devices([d for d in (parse_device(x) for x in device_rows(res, "device_list")) if d])
        self.register_device_models(devs)
        return devs
