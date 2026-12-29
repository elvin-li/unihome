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
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from unihome.core.types import DeviceInfo

if TYPE_CHECKING:
    import aiohttp
from unihome.net.engine import read_bounded_response
from unihome.net.jsonwire import dumps_compact, loads
from unihome.transports.cloud import rc4
from http.cookies import CookieError, SimpleCookie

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
_ALLOWED_XIAOMI_HOST_SUFFIXES: tuple[str, ...] = (
    "account.xiaomi.com",
    "id.mi.com",
    "api.io.mi.com",
    "fds.api.xiaomi.com",
)
_INVALID_TOKEN_VALUES = frozenset({"", "expired", "deleted", "null", "none"})
_TERMINAL_QR_EXPIRED_CODES = frozenset({70016, 87001, 10002, 20003, 21327})
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_QR_REDIRECTS = 5


def _is_valid_token_val(val: str) -> bool:
    v = str(val or "").strip().strip('"')
    return len(v) >= 4 and v.lower() not in _INVALID_TOKEN_VALUES


def _host_matches_suffix(host: str, suffixes: tuple[str, ...]) -> bool:
    h = host.strip().lstrip(".").rstrip(".").lower()
    return bool(h) and any(h == suffix or h.endswith(f".{suffix}") for suffix in suffixes if suffix)


def _is_allowed_xiaomi_url(url: str, endpoints: CloudEndpoints) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not host:
        return False
    for base in (endpoints.account_base, endpoints.legacy_api_base):
        if not base:
            continue
        bp = urlparse(base)
        bhost = (bp.hostname or "").strip().lower()
        if bhost and (parsed.scheme, host, parsed.port) == (bp.scheme, bhost, bp.port):
            return True
    return parsed.scheme == "https" and _host_matches_suffix(host, _ALLOWED_XIAOMI_HOST_SUFFIXES)


def _validated_notification_url(raw: Any, endpoints: CloudEndpoints) -> str:
    notif = str(raw or "").strip()
    if notif.startswith("/"):
        notif = urljoin(endpoints.account_base, notif)
    if not _is_allowed_xiaomi_url(notif, endpoints):
        raise AuthError("2FA notification URL rejected")
    return notif


def _extract_sts_cookies(
    resp: Any,
    current_host: str,
    preferred_hosts: tuple[str, ...],
) -> tuple[list[tuple[int, str]], str, str, str]:
    """Collect candidate ``serviceToken``/``yetAnotherServiceToken`` plus user/pass cookies."""
    candidates: list[tuple[int, str]] = []
    pass_token = ""
    cookie_uid = ""
    cookie_c_uid = ""

    def _consider_morsel(name: str, val: str, domain: str) -> None:
        nonlocal pass_token, cookie_uid, cookie_c_uid
        clean = str(val or "").strip().strip('"')
        if not clean or clean.lower() in _INVALID_TOKEN_VALUES:
            return
        if name == "passToken":
            pass_token = clean
        elif name == "userId":
            cookie_uid = clean
        elif name == "cUserId":
            cookie_c_uid = clean
        elif name in ("serviceToken", "yetAnotherServiceToken") and _is_valid_token_val(clean):
            eff_host = (domain or current_host).strip().lstrip(".").lower()
            pref_dom = _host_matches_suffix(eff_host, preferred_hosts)
            is_st = name == "serviceToken"
            tier = 4 if (pref_dom and is_st) else 3 if pref_dom else 2 if is_st else 1
            candidates.append((tier, clean))

    cookies = getattr(resp, "cookies", None)
    if isinstance(cookies, Mapping):
        for cname, morsel in cookies.items():
            val = getattr(morsel, "value", morsel)
            dom = morsel.get("domain", "") if hasattr(morsel, "get") else ""
            _consider_morsel(str(cname), str(val or ""), str(dom or ""))

    headers = getattr(resp, "headers", None)
    getall = getattr(headers, "getall", None) if headers is not None else None
    raw_set_cookies = getall("Set-Cookie", ()) if callable(getall) else ()
    for hdr in raw_set_cookies or ():
        jar: SimpleCookie[str] = SimpleCookie()
        try:
            jar.load(str(hdr))
        except CookieError:
            continue
        for cname, morsel in jar.items():
            _consider_morsel(str(cname), str(morsel.value or ""), str(morsel.get("domain") or ""))

    return candidates, pass_token, cookie_uid, cookie_c_uid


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
                step1 = _strip((await read_bounded_response(r, 262_144) or b"").decode("utf-8", "replace"))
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
                step2 = _strip((await read_bounded_response(r, 262_144) or b"").decode("utf-8", "replace"))
            if step2.get("notificationUrl"):
                raise TwoFactorRequired(_validated_notification_url(step2["notificationUrl"], self.endpoints))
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
                step1 = _strip((await read_bounded_response(r, 262_144) or b"").decode("utf-8", "replace"))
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
        api_host = (urlparse(self.endpoints.legacy_api_base).hostname or "").strip().lower()
        preferred_hosts = (
            (api_host, "api.io.mi.com") if api_host and api_host != "api.io.mi.com" else ("api.io.mi.com",)
        )
        best_token: tuple[int, int, str] | None = None
        seq = 0
        pass_token = str(step2.get("passToken") or fallback_pass_token or "")
        cookie_uid = ""
        cookie_c_uid = ""
        sess = self.session()
        followed_skip = False
        for _ in range(8):
            parsed = urlparse(url)
            if not _is_allowed_xiaomi_url(url, self.endpoints):
                raise AuthError("STS redirect targeted disallowed host")
            async with sess.get(url, headers=hdr, allow_redirects=False) as r:
                cands, pt, uid_ck, cuid_ck = _extract_sts_cookies(
                    r, parsed.hostname or "", preferred_hosts
                )
                if pt:
                    pass_token = pt
                if uid_ck:
                    cookie_uid = uid_ck
                if cuid_ck:
                    cookie_c_uid = cuid_ck
                for tier, val in cands:
                    seq += 1
                    cand = (tier, seq, val)
                    if best_token is None or (cand[0], cand[1]) > (best_token[0], best_token[1]):
                        best_token = cand
                if best_token is not None and best_token[0] >= 3:
                    break
                loc = r.headers.get("Location")
                if 300 <= r.status < 400 and loc:
                    next_url = urljoin(url, loc)
                    if not _is_allowed_xiaomi_url(next_url, self.endpoints):
                        raise AuthError("STS redirect targeted disallowed host")
                    url = next_url
                    continue
                if not followed_skip:
                    skip_vals = parse_qs(parsed.query).get("skipUrl")
                    if skip_vals and skip_vals[0]:
                        followed_skip = True
                        next_url = urljoin(url, skip_vals[0])
                        if not _is_allowed_xiaomi_url(next_url, self.endpoints):
                            raise AuthError("STS redirect targeted disallowed host")
                        url = next_url
                        continue
                break
        service_token = best_token[2] if best_token is not None else ""
        if not service_token:
            raise AuthError("STS step returned no serviceToken")
        tok: dict[str, Any] = {
            "kind": "legacy",
            "user_id": str(step2.get("userId") or cookie_uid or ""),
            "c_user_id": str(step2.get("cUserId") or cookie_c_uid or ""),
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
                body = _strip((await read_bounded_response(r, 262_144) or b"").decode("utf-8", "replace"))
        except (TimeoutError, aiohttp.ClientError) as e:
            raise CloudError(f"QR login unreachable: {type(e).__name__}") from e
        if body.get("code", 0) != 0 or not body.get("lp") or not body.get("loginUrl"):
            raise CloudError("QR login: server sent no QR", code=body.get("code"))
        return {"qr": str(body.get("qr") or ""), "login_url": str(body["loginUrl"]),
                "lp": str(body["lp"])}

    async def qr_wait(self, lp: str, *, deadline: float, poll_timeout: float = 30.0) -> None:
        """Long-poll until the user confirms in the app or ``deadline`` (monotonic)."""
        import aiohttp

        if not _is_allowed_xiaomi_url(lp, self.endpoints):
            raise AuthError("QR login poll URL rejected")
        hdr = {"User-Agent": self.user_agent}
        transient_disconnects = 0
        redirects = 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AuthError("QR login expired")
            try:
                async with self.session().get(
                    lp,
                    headers=hdr,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=min(poll_timeout, left)),
                ) as r:
                    transient_disconnects = 0
                    if 300 <= r.status < 400:
                        loc = r.headers.get("Location")
                        redirects += 1
                        if not loc or redirects > _MAX_QR_REDIRECTS:
                            raise AuthError(f"QR login redirect rejected (HTTP {r.status})", status=r.status)
                        next_url = urljoin(lp, loc)
                        if not _is_allowed_xiaomi_url(next_url, self.endpoints):
                            raise AuthError("QR login redirect targeted disallowed host")
                        lp = next_url
                        continue
                    if r.status in (408, 429, 500, 502, 503, 504):
                        await asyncio.sleep(min(1.0, max(0.0, left)))
                        continue
                    if 400 <= r.status < 500:
                        if r.status in (401, 404, 410):
                            raise AuthError("QR login expired", status=r.status)
                        raise AuthError(f"QR login rejected (HTTP {r.status})", status=r.status)
                    if r.status != 200:
                        await asyncio.sleep(min(1.0, max(0.0, left)))
                        continue
                    body = _strip((await read_bounded_response(r, 262_144) or b"").decode("utf-8", "replace"))
            except TimeoutError:
                continue  # normal: nobody scanned yet
            except aiohttp.ServerDisconnectedError as e:
                transient_disconnects += 1
                if transient_disconnects <= 8 and (deadline - time.monotonic()) > 0:
                    await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
                    continue
                raise CloudError(f"QR login poll failed: {type(e).__name__}") from e
            except aiohttp.ClientError as e:
                raise CloudError(f"QR login poll failed: {type(e).__name__}") from e
            notif = str(body.get("notificationUrl") or "").strip()
            if notif:
                raise TwoFactorRequired(_validated_notification_url(notif, self.endpoints))
            code = body.get("code")
            desc = str(body.get("desc") or body.get("description") or "").strip()
            low_desc = desc.lower()
            if code in _TERMINAL_QR_EXPIRED_CODES or "expired" in low_desc or "timeout" in low_desc:
                raise AuthError(f"QR login expired (code={code})", code=code)
            if code not in (0, 1, None):
                raise CloudError(f"QR login failed (code={code})", code=code)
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
    path_home_devices = "/v2/home/home_device_list"
    path_device_list_page = "/v2/home/device_list_page"
    _known_homes: tuple[tuple[int, int], ...] | list[tuple[int, int]] = ()
    # False when the last device_list() could not fetch every shared-home page, so a
    # device missing from it may still exist (callers must not treat it as gone).
    last_device_list_complete = True

    def __init__(self, auth: LegacyAuth, *, clock: Callable[[], float] | None = None) -> None:
        self.auth = auth
        self._clock = clock
        self._headers_cache: dict[str, str] | None = None
        self._cookies_cache: tuple[str, str, str, dict[str, str]] | None = None
        self._known_homes: list[tuple[int, int]] = []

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
        method: str = "POST",
        raw_bytes: bool = False,
        decrypted_bytes: bool = False,
        extra_params: Mapping[str, str] | None = None,
    ):
        http_method = method.upper()
        now = self._clock() if self._clock else None
        nonce = rc4.make_nonce(now, self.auth._rand)
        params, sn = rc4.encrypt_params(
            http_method, path, tok["ssecurity"], nonce,
            {"data": dumps_compact(payload)})
        if extra_params:
            params = {**params, **extra_params}
        uid = str(tok.get("user_id") or "")
        c_uid = str(tok.get("c_user_id") or "")
        svc_tok = tok["service_token"]
        cached = self._cookies_cache
        if cached is None or cached[0] != uid or cached[1] != c_uid or cached[2] != svc_tok:
            cookies = {
                **_BASE_COOKIES,
                "yetAnotherServiceToken": svc_tok,
                "serviceToken": svc_tok,
            }
            if uid or not c_uid:
                cookies["userId"] = uid
            if c_uid:
                cookies["cUserId"] = c_uid
            self._cookies_cache = (uid, c_uid, svc_tok, cookies)
        else:
            cookies = cached[3]
        url = (base_url.rstrip("/") if base_url else self.auth.endpoints.legacy_api_base) + path
        hdrs = self._headers(plain=plain_headers)
        sess = self.auth.session()
        if http_method == "GET":
            req_hdrs = {k: v for k, v in hdrs.items() if k.lower() != "content-type"} if "Content-Type" in hdrs else hdrs
            req_ctx = sess.get(url, params=params, headers=req_hdrs, cookies=cookies, allow_redirects=False)
        else:
            req_ctx = sess.post(url, data=params, headers=hdrs, cookies=cookies, allow_redirects=False)
        async with req_ctx as r:
            if r.status in (401, 403, 426):
                return r.status, None
            if r.status != 200:
                raise CloudError(f"{path}: HTTP {r.status}", status=r.status)
            raw = await read_bounded_response(r, _MAX_RESPONSE_BYTES)
            if raw is None or len(raw) > _MAX_RESPONSE_BYTES:
                raise CloudError(f"{path}: reply exceeded {_MAX_RESPONSE_BYTES} bytes")
        if raw_bytes:
            return 200, raw
        try:
            plain = rc4.decrypt(sn, raw)
            if decrypted_bytes:
                return 200, plain
            return 200, loads(plain)
        except ValueError as e:
            raise CloudError(f"{path}: undecodable reply") from e

    async def _call_raw_json_bytes(self, path: str, payload: dict[str, Any]) -> bytes | None:
        if (
            "_call" in self.__dict__
            or "_post" in self.__dict__
            or type(self)._call is not LegacyApi._call
            or type(self)._post is not LegacyApi._post
        ):
            return None

        raw_plain = await self._call_with_refresh(
            path,
            lambda tok: self._post_to(path, payload, tok, decrypted_bytes=True),
            self.auth.session_token,
            self._refresh_token,
            rejected_msg="session rejected after re-login",
        )
        return bytes(raw_plain) if isinstance(raw_plain, (bytes, bytearray, memoryview)) else None

    def _refresh_token(self, tok: dict[str, Any]) -> Any:
        if isinstance(self.auth, LegacyAuth):
            return self.auth.session_token(relogin=True, failed_token=tok.get("service_token"))
        return self.auth.session_token(relogin=True)

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        return await self._call_with_refresh(
            path,
            lambda tok: self._post(path, payload, tok),
            self.auth.session_token,
            self._refresh_token,
            rejected_msg="session rejected after re-login",
        )

    async def request_base(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
        plain_headers: bool = False,
        method: str = "POST",
        raw_bytes: bool = False,
        extra_params: Mapping[str, str] | None = None,
    ) -> Any:
        """Invoke an RC4-signed Xiaomi API endpoint with optional custom base URL and HTTP method."""
        return await self._call_with_refresh(
            path,
            lambda tok: self._post_to(
                path,
                payload,
                tok,
                base_url=base_url,
                plain_headers=plain_headers,
                method=method,
                raw_bytes=raw_bytes,
                extra_params=extra_params,
            ),
            self.auth.session_token,
            self._refresh_token,
            rejected_msg="session rejected after re-login",
        )

    async def _fetch_home_tuples(self, home_pairs: list[tuple[int, int]]) -> tuple[list[DeviceInfo], bool]:
        """Devices of the given homes and whether every page was fetched (AuthError propagates)."""
        out: list[DeviceInfo] = []
        complete = True
        for uid_int, hid_int in home_pairs[:16]:
            start_did = ""
            for _ in range(20):
                payload: dict[str, Any] = {
                    "home_owner": uid_int,
                    "home_id": hid_int,
                    "limit": 300,
                    "start_did": start_did,
                    "get_split_device": True,
                    "support_smart_home": True,
                    "get_cariot_device": True,
                    "get_third_device": True,
                }
                try:
                    raw_b = await self._call_raw_json_bytes(self.path_home_devices, payload)
                    if raw_b is not None:
                        page_devs, has_more, nxt_cur = self.parse_device_list_page_bytes(raw_b, fold=False)
                        out.extend(page_devs)
                        nxt_s = (nxt_cur or "").strip()
                        if not has_more or not nxt_s or nxt_s == start_did:
                            break
                        start_did = nxt_s
                        continue
                    res = _result(await self._call(self.path_home_devices, payload), "home_device_list")
                except AuthError:
                    raise
                except CloudError:
                    complete = False
                    break
                if not isinstance(res, dict):
                    break
                raw_list = res.get("device_info")
                if not isinstance(raw_list, list):
                    raw_list = res.get("list")
                if isinstance(raw_list, list):
                    for row in raw_list:
                        if isinstance(row, dict):
                            dev = parse_device(row)
                            if dev is not None:
                                out.append(dev)
                nxt = str(res.get("max_did") or res.get("next_start_did") or "").strip()
                if not res.get("has_more") or not nxt or nxt == start_did:
                    break
                start_did = nxt
        return out, complete

    async def home_devices(self, homes: Any) -> list[DeviceInfo]:
        pairs: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        default_uid = str(self.account_uid() or "").strip() if hasattr(self, "auth") else ""
        for h in homes or ():
            raw_hid = h.get("id") if isinstance(h, Mapping) else getattr(h, "id", "")
            raw_uid = (h.get("uid") if isinstance(h, Mapping) else getattr(h, "uid", "")) or default_uid
            hid_s = str(raw_hid or "").strip()
            uid_s = str(raw_uid or "").strip()
            if not (hid_s.isascii() and hid_s.isdigit()) or not (uid_s.isascii() and uid_s.isdigit()):
                continue
            pair = (int(uid_s), int(hid_s))
            if pair[0] > 0 and pair[1] > 0 and pair not in seen:
                seen.add(pair)
                pairs.append(pair)
        if pairs:
            self._known_homes = pairs
        devs = fold_split_devices((await self._fetch_home_tuples(pairs))[0]) if pairs else []
        if devs:
            self.register_device_models(devs)
        return devs

    async def devices_by_dids(self, dids: list[str]) -> list[DeviceInfo]:
        wanted = [str(d) for d in dict.fromkeys(dids) if d]
        if not wanted:
            return []
        out: list[DeviceInfo] = []
        for i in range(0, len(wanted), 150):
            chunk = wanted[i : i + 150]
            start: str | None = None
            for _ in range(50):
                payload: dict[str, Any] = {
                    "limit": 200,
                    "get_split_device": True,
                    "get_third_device": True,
                    "dids": chunk,
                }
                if start:
                    payload["start_did"] = start
                raw_b = await self._call_raw_json_bytes(self.path_device_list_page, payload)
                if raw_b is not None:
                    page_devs, has_more, nxt = self.parse_device_list_page_bytes(raw_b, fold=False)
                    out.extend(page_devs)
                    if not has_more or not nxt or nxt == start:
                        break
                    start = str(nxt)
                    continue
                res = _result(await self._call(self.path_device_list_page, payload), "device_list")
                for row in device_rows(res, "device_list"):
                    dev = parse_device(row)
                    if dev is not None:
                        out.append(dev)
                if not isinstance(res, dict):
                    break
                nxt = res.get("next_start_did")
                if not res.get("has_more") or not nxt or nxt == start:
                    break
                start = str(nxt)
        devs = fold_split_devices(out)
        if devs:
            self.register_device_models(devs)
        return devs

    async def device_list(self) -> list[DeviceInfo]:
        payload = {
            "getVirtualModel": True,
            "getHuamiDevices": 1,
            "get_split_device": True,
            "support_smart_home": True,
            "get_third_device": True,
            "get_cariot_device": True,
        }
        raw_b = await self._call_raw_json_bytes(self.path_devices, payload)
        if raw_b is not None:
            raw_devs = self.parse_device_list_bytes(raw_b, fold=False)
        else:
            res = _result(await self._call(self.path_devices, payload), "device_list")
            raw_devs = [d for d in (parse_device(x) for x in device_rows(res, "device_list")) if d]
        known_homes = getattr(self, "_known_homes", ())
        complete = True
        if known_homes:
            by_did = {d.did: d for d in raw_devs}
            home_devs, complete = await self._fetch_home_tuples(list(known_homes))
            for hd in home_devs:
                if hd.did not in by_did:
                    by_did[hd.did] = hd
                    raw_devs.append(hd)
        devs = fold_split_devices(raw_devs)
        self.register_device_models(devs)
        self.last_device_list_complete = complete
        return devs
