"""Xiaomi P2P camera/cateye WebRTC signing, dedicated QR auth, and cloud event stills."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass
import json
import logging
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from .._util import close_obj as _close_obj
from ..core.cloud import StoreTokenStore, make_qr_fetcher
from unihome.transports.cloud.api import AuthError, CloudError, TwoFactorRequired
from unihome.transports.cloud.legacy import LegacyApi, LegacyAuth, _strip
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)

_VIDEO_TOKEN_KEY = "unihome.video_xiaomi_token"
_EVENT_STILL_TTL_S = 300.0
_EVENT_STILL_NEG_TTL_S = 60.0
_EVENT_STILL_MAX_ENTRIES = 12
_EVENT_STILL_MAX_BYTES = 4 * 1024 * 1024
_MAX_AUTH_SESSIONS = 4
_VENDOR_NAMES = {
    1: "tutk",
    3: "agora",
    4: "cs2",
    6: "mtp",
}


@dataclass(slots=True)
class _QrFlow:
    auth: Any
    lp: Any
    deadline: float
    login_url: str = ""
    state: str = "pending"
    error: str = ""
    task: asyncio.Task[Any] | None = None


@dataclass(slots=True)
class _TwoFactorFlow:
    auth: LegacyAuth
    flag: int
    identity_session: str
    target: str
    deadline: float


def generate_x25519_keypair_hex() -> tuple[str, str]:
    """Generate an ephemeral X25519 keypair and return ``(public_hex, private_hex)``."""
    priv = X25519PrivateKey.generate()
    pub_bytes = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    priv_bytes = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return pub_bytes.hex(), priv_bytes.hex()


def is_battery_p2p_model(model: str) -> bool:
    """True when *model* is a sleeping/battery doorbell, cateye, or smart lock camera."""
    ml = (model or "").lower()
    return ".cateye." in ml or "doorbell" in ml or ".lock." in ml


def _is_transient_p2p_wake_error(err: CloudError) -> bool:
    """True when ``miss_get_vendor`` reports sleeping/booting media core RPC failure."""
    msg = str(err).lower()
    if "no available vendor support" in msg or err.code == -8 or "-8" in msg:
        return False
    if err.code in (-2, -3, -5, -9999):
        return True
    return any(tok in msg for tok in ("rpc response", "device offline", "timeout", "timed out", "busy"))


def _unwrap_result(body: Any) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        return {}
    code = body.get("code", 0)
    if code not in (0, None, "0"):
        msg = str(body.get("message") or f"code {code}")
        raise CloudError(f"xiaomi p2p error: {msg}", code=code)
    res = body.get("result")
    return dict(res) if isinstance(res, Mapping) else dict(body)


def build_xiaomi_p2p_url(
    *,
    host: str,
    did: str,
    model: str,
    vendor_id: int | str = 0,
    uid: str = "",
    client_public: str = "",
    client_private: str = "",
    device_public: str = "",
    sign: str = "",
    password: str = "",
) -> str:
    """Format a pre-signed ``xiaomi://`` producer URI for go2rtc P2P dialing."""
    q: dict[str, str] = {"did": did, "model": model}
    if uid:
        q["uid"] = uid
    if sign:
        q["client_public"] = client_public
        q["client_private"] = client_private
        q["device_public"] = device_public
        q["sign"] = sign
    elif password:
        q["password"] = password
    if vendor_id:
        try:
            v_num = int(vendor_id)
            q["vendor"] = _VENDOR_NAMES.get(v_num, str(v_num))
        except (TypeError, ValueError):
            q["vendor"] = str(vendor_id)
    target = host or did
    return f"xiaomi://{target}?{urlencode(q)}"


class _DedupVideoTokenStore(StoreTokenStore):
    """Avoid redundant HA storage writes when the persisted token payload is unchanged."""

    __slots__ = ("_last_saved",)

    def __init__(self, store: Any) -> None:
        super().__init__(store)
        self._last_saved: dict[str, Any] | None = None

    async def load(self) -> dict[str, Any] | None:
        data = await super().load()
        self._last_saved = dict(data) if data is not None else {}
        return data

    async def save(self, data: dict[str, Any]) -> None:
        snap = dict(data)
        if self._last_saved == snap:
            return
        await super().save(snap)
        self._last_saved = snap

    async def clear(self) -> None:
        if self._last_saved == {}:
            return
        await super().clear()
        self._last_saved = {}


class XiaomiVideoAuth:
    """Non-disruptive RC4 session holder for Xiaomi P2P video (reuses legacy or private QR store)."""

    def __init__(
        self,
        hass: Any,
        runtime: Any,
        *,
        region: str = "cn",
        fetch_qr: Callable[[str], Awaitable[str]] | None = None,
        token_store: Any = None,
    ) -> None:
        self.hass = hass
        self.runtime = runtime
        self.region = region or "cn"
        self._fetch_qr = fetch_qr
        self._store: Any = token_store
        self._auth: LegacyAuth | None = None
        self._api: LegacyApi | None = None
        self._loaded = False
        self._no_dedicated_token = False
        self._session_seq = 0
        self._qr_sessions: dict[str, Any] = {}
        self._2fa_sessions: dict[str, _TwoFactorFlow] = {}
        self._still_cache: OrderedDict[str, tuple[bytes | None, float]] = OrderedDict()
        self._still_cache_bytes = 0
        self._wake_retry_interval_s = 1.0
        self._post_wake_settle_s = 0.8

    def _ensure_store(self) -> Any:
        if self._store is None and self.hass is not None and callable(getattr(getattr(self.hass, "config", None), "path", None)):
            from homeassistant.helpers.storage import Store

            self._store = _DedupVideoTokenStore(Store(self.hass, 1, _VIDEO_TOKEN_KEY, private=True))
        return self._store

    def _endpoints(self) -> CloudEndpoints:
        reg = str(getattr(getattr(self.runtime, "account", None), "region", "") or self.region or "cn")
        return CloudEndpoints.for_region(reg)

    async def _ensure_dedicated_api(self) -> LegacyApi | None:
        if self._api is not None:
            return self._api
        if self._no_dedicated_token:
            return None
        store = self._ensure_store()
        if store is None:
            return None
        if not self._loaded:
            self._loaded = True
            saved = await store.load()
            if (
                not isinstance(saved, Mapping)
                or saved.get("kind") != LegacyAuth._TOKEN_KIND
                or not saved.get("ssecurity")
                or not saved.get("service_token")
            ):
                self._no_dedicated_token = True
                return None
            auth = LegacyAuth(self._endpoints(), store)
            auth._token = dict(saved)
            auth._loaded = True
            self._auth = auth
            self._api = LegacyApi(auth)
            return self._api
        self._no_dedicated_token = True
        return None

    async def async_get_api(self) -> LegacyApi | None:
        """Return active RC4 ``LegacyApi`` from main runtime account or dedicated video store."""
        acct = getattr(self.runtime, "account", None)
        main_api = getattr(acct, "api", None)
        if main_api is not None and getattr(main_api, "style", "") == "legacy":
            return main_api
        return await self._ensure_dedicated_api()

    def is_ready(self) -> bool:
        """Fast synchronous readiness indicator (never performs network I/O)."""
        acct = getattr(self.runtime, "account", None)
        main_api = getattr(acct, "api", None)
        if main_api is not None and getattr(main_api, "style", "") == "legacy":
            return True
        return self._api is not None and bool(getattr(self._auth, "_token", None))

    async def async_status(self) -> dict[str, Any]:
        """Return safe P2P auth status without exposing any tokens."""
        await self._dispose_qr_sessions(only_done=True)
        await self._dispose_2fa_sessions(only_expired=True)
        api = await self.async_get_api()
        uid = api.account_uid() if api is not None and hasattr(api, "account_uid") else ""
        acct = getattr(self.runtime, "account", None)
        main_style = str(getattr(getattr(acct, "api", None), "style", "") or "")
        return {
            "ready": api is not None,
            "source": "main_legacy" if main_style == "legacy" else ("video_qr" if api is not None else "none"),
            "has_user": bool(uid),
            "region": self._endpoints().region,
        }

    async def _close_qr_entry(self, entry: Any) -> None:
        if isinstance(entry, _QrFlow):
            if entry.task is not None and not entry.task.done():
                entry.task.cancel()
                with contextlib.suppress(BaseException):
                    await entry.task
            await _close_obj(entry.auth)
        else:
            auth, _lp, _deadline = entry
            await _close_obj(auth)

    async def _dispose_qr_sessions(self, *, only_done: bool = False, max_keep: int | None = None) -> None:
        now = time.monotonic()
        for lid, entry in list(self._qr_sessions.items()):
            if isinstance(entry, _QrFlow):
                stale = entry.state in ("expired", "error") or now >= entry.deadline
                if only_done and not stale:
                    continue
            else:
                _auth, _lp, deadline = entry
                if only_done and now < float(deadline):
                    continue
            self._qr_sessions.pop(lid, None)
            await self._close_qr_entry(entry)
        if max_keep is not None:
            while len(self._qr_sessions) > max_keep:
                oldest_lid = next(iter(self._qr_sessions))
                oldest = self._qr_sessions.pop(oldest_lid)
                await self._close_qr_entry(oldest)

    async def _dispose_2fa_sessions(self, *, only_expired: bool = False, max_keep: int | None = None) -> None:
        now = time.monotonic()
        for vid, flow in list(self._2fa_sessions.items()):
            if only_expired and now < flow.deadline:
                continue
            self._2fa_sessions.pop(vid, None)
            await _close_obj(flow.auth)
        if max_keep is not None:
            while len(self._2fa_sessions) > max_keep:
                oldest_vid = next(iter(self._2fa_sessions))
                oldest = self._2fa_sessions.pop(oldest_vid)
                await _close_obj(oldest.auth)

    async def _run_qr_flow(self, flow: _QrFlow) -> None:
        try:
            await flow.auth.qr_wait(flow.lp, deadline=flow.deadline, poll_timeout=30.0)
        except asyncio.CancelledError:
            await _close_obj(flow.auth)
            raise
        except (AuthError, CloudError) as err:
            flow.state = "expired" if ("expired" in str(err).lower() or time.monotonic() >= flow.deadline) else "error"
            flow.error = str(err)[:200]
            await _close_obj(flow.auth)
        except Exception as err:
            flow.state = "error"
            flow.error = str(err)[:200] or type(err).__name__
            await _close_obj(flow.auth)
        else:
            flow.state = "confirmed"

    async def async_qr_start(self, region: str = "cn") -> dict[str, Any]:
        """Start an isolated Mi Home QR login with background long-polling for Xiaomi P2P video."""
        store = self._ensure_store()
        if store is None:
            raise RuntimeError("Home Assistant storage is not ready")
        await self._dispose_qr_sessions(only_done=True, max_keep=_MAX_AUTH_SESSIONS - 1)
        ep = CloudEndpoints.for_region(region or self._endpoints().region)
        auth = LegacyAuth(ep, store)
        try:
            started = await auth.qr_start()
            qr_raw = str(started.get("qr") or started.get("login_url") or "")
            if self._fetch_qr is not None:
                qr_data_url = await self._fetch_qr(qr_raw)
            elif started.get("qr"):
                qr_data_url = (await make_qr_fetcher(auth.session())(str(started["qr"]))) or ""
            else:
                qr_data_url = ""
        except BaseException:
            await _close_obj(auth)
            raise
        self._session_seq += 1
        login_id = f"xmv_{int(time.monotonic() * 1000)}_{self._session_seq}"
        ttl = min(300.0, max(120.0, float(started.get("timeout") or 240.0)))
        deadline = time.monotonic() + ttl
        login_url = str(started.get("login_url") or "")
        flow = _QrFlow(auth=auth, lp=str(started["lp"]), deadline=deadline, login_url=login_url)
        flow.task = asyncio.create_task(self._run_qr_flow(flow))
        self._qr_sessions[login_id] = flow
        return {
            "ok": True,
            "login_id": login_id,
            "qr": qr_data_url or str(started.get("qr") or ""),
            "login_url": login_url,
            "expires_in": int(ttl),
        }

    async def async_qr_poll(self, login_id: str) -> dict[str, Any]:
        """Check whether the background Xiaomi P2P QR long-poll has confirmed login."""
        await self._dispose_qr_sessions(only_done=True)
        entry = self._qr_sessions.get(login_id)
        if entry is None:
            return {"ok": False, "status": "expired", "error": "二维码会话已失效，请重新生成"}
        if isinstance(entry, tuple):
            auth, lp, deadline = entry
            entry = _QrFlow(auth=auth, lp=lp, deadline=float(deadline))
            entry.task = asyncio.create_task(self._run_qr_flow(entry))
            self._qr_sessions[login_id] = entry
        await asyncio.sleep(0)
        if entry.state == "pending":
            rem = entry.deadline - time.monotonic()
            if rem <= 0:
                self._qr_sessions.pop(login_id, None)
                if entry.task is not None and not entry.task.done():
                    entry.task.cancel()
                    with contextlib.suppress(BaseException):
                        await entry.task
                await _close_obj(entry.auth)
                return {"ok": False, "status": "expired", "error": "二维码已超时，请重新生成"}
            out: dict[str, Any] = {"ok": True, "status": "pending"}
            if entry.login_url:
                out["expires_in"] = int(max(1.0, rem))
            return out
        self._qr_sessions.pop(login_id, None)
        if entry.state != "confirmed":
            await _close_obj(entry.auth)
            return {
                "ok": False,
                "status": "expired" if entry.state == "expired" else "error",
                "error": entry.error or "扫码登录未通过，请重新生成二维码",
            }
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._auth = entry.auth
        self._api = LegacyApi(entry.auth)
        self._loaded = True
        self._no_dedicated_token = False
        return {"ok": True, "status": "confirmed", **(await self.async_status())}

    async def async_password_login(self, username: str, password: str, region: str = "cn") -> dict[str, Any]:
        """Sign into Xiaomi account directly (with SMS/Email 2FA support) for isolated P2P video."""
        user = str(username or "").strip()
        pwd = str(password or "")
        if not user or not pwd:
            raise ValueError("请输入小米账号与密码")
        store = self._ensure_store()
        if store is None:
            raise RuntimeError("Home Assistant storage is not ready")
        await self._dispose_2fa_sessions(only_expired=True)
        ep = CloudEndpoints.for_region(region or self._endpoints().region)
        auth = LegacyAuth(ep, store, username=user, password=pwd)
        try:
            await auth.login()
        except TwoFactorRequired as tf:
            auth._password = None
            try:
                return await self._start_2fa(auth, tf.url)
            except Exception as err:
                await _close_obj(auth)
                return {"ok": False, "status": "error", "error": f"二次验证初始化失败：{err}"}
        except (AuthError, CloudError) as err:
            await _close_obj(auth)
            return {"ok": False, "status": "error", "error": f"登录未通过：{err}"}
        except Exception:
            await _close_obj(auth)
            raise
        finally:
            auth._password = None
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._auth = auth
        self._api = LegacyApi(auth)
        self._loaded = True
        self._no_dedicated_token = False
        return {"ok": True, "status": "confirmed", **(await self.async_status())}

    async def _start_2fa(self, auth: LegacyAuth, notification_url: str) -> dict[str, Any]:
        sess = auth.session()
        hdr = {"User-Agent": auth.user_agent}
        list_url = notification_url.replace("/fe/service/identity/authStart", "/identity/list", 1)
        async with sess.get(list_url, headers=hdr) as r:
            v1 = _strip(await r.text())
            id_ck = r.cookies.get("identity_session") or sess.cookie_jar.filter_cookies(r.url).get("identity_session")
        identity_session = id_ck.value if id_ck is not None else ""
        flag = int(v1.get("flag") or 0)
        if flag not in (4, 8):
            await _close_obj(auth)
            return {"ok": False, "status": "error", "error": f"不支持的二次验证方式 ({flag})，请改用米家 App 扫码"}
        vname = "Phone" if flag == 4 else "Email"
        cookies = {"identity_session": identity_session} if identity_session else {}
        base = auth.endpoints.account_base
        async with sess.get(
            f"{base}/identity/auth/verify{vname}",
            params={"_flag": str(flag), "_json": "true"},
            headers=hdr,
            cookies=cookies,
        ) as r:
            info = _strip(await r.text())
            id_ck2 = r.cookies.get("identity_session") or sess.cookie_jar.filter_cookies(r.url).get("identity_session")
            if not identity_session and id_ck2 is not None:
                identity_session = id_ck2.value
                cookies = {"identity_session": identity_session}
        target = str(info.get("maskedPhone") or info.get("maskedEmail") or "")
        async with sess.post(
            f"{base}/identity/auth/send{vname}Ticket",
            data={"_json": "true", "icode": "", "retry": "0"},
            headers=hdr,
            cookies=cookies,
        ) as r:
            sent = _strip(await r.text())
        if sent.get("captchaURL"):
            await _close_obj(auth)
            return {
                "ok": False,
                "status": "captcha_required",
                "error": "账号触发安全图形验证，请先在浏览器打开 account.xiaomi.com 完成一次安全验证，再用「米家 App 扫一扫」或重试",
            }
        code = int(sent.get("code") or 0)
        if code not in (0, 70022):
            await _close_obj(auth)
            return {"ok": False, "status": "error", "error": f"发送验证码失败 (code {code})"}
        await self._dispose_2fa_sessions(only_expired=True, max_keep=_MAX_AUTH_SESSIONS - 1)
        self._session_seq += 1
        vid = f"xm2fa_{int(time.monotonic() * 1000)}_{self._session_seq}"
        self._2fa_sessions[vid] = _TwoFactorFlow(
            auth=auth,
            flag=flag,
            identity_session=identity_session,
            target=target,
            deadline=time.monotonic() + 300.0,
        )
        return {
            "ok": True,
            "status": "2fa_required",
            "verify_id": vid,
            "target": target,
            "channel": "sms" if flag == 4 else "email",
        }

    async def async_verify_2fa(self, verify_id: str, code: str) -> dict[str, Any]:
        """Submit SMS/Email 2FA ticket and finish STS session exchange for Xiaomi P2P video."""
        await self._dispose_2fa_sessions(only_expired=True)
        flow = self._2fa_sessions.get(verify_id)
        if flow is None or time.monotonic() >= flow.deadline:
            self._2fa_sessions.pop(verify_id, None)
            if flow is not None:
                await _close_obj(flow.auth)
            return {"ok": False, "status": "expired", "error": "验证码会话已过期，请重新点击登录"}
        ticket = str(code or "").strip()
        if not ticket:
            raise ValueError("请输入收到的验证码")
        vname = "Phone" if flow.flag == 4 else "Email"
        sess = flow.auth.session()
        hdr = {"User-Agent": flow.auth.user_agent}
        cookies = {"identity_session": flow.identity_session} if flow.identity_session else {}
        base = flow.auth.endpoints.account_base
        async with sess.post(
            f"{base}/identity/auth/verify{vname}?_flag={flow.flag}&ticket={quote(ticket)}&trust=false&_json=true",
            headers=hdr,
            cookies=cookies,
        ) as r:
            v1 = _strip(await r.text())
        if int(v1.get("code") or 0) != 0 or not v1.get("location"):
            return {"ok": False, "status": "error", "error": f"验证码校验失败 ({v1.get('desc') or v1.get('code')})"}

        url = str(v1["location"])
        user_id = c_user_id = pass_token = service_token = ssecurity = ""
        followed_skip = False
        for _ in range(8):
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                break
            async with sess.get(url, headers=hdr, allow_redirects=False) as r:
                for ck_name in ("userId", "cUserId", "passToken", "serviceToken"):
                    ck = r.cookies.get(ck_name)
                    if ck is None or not ck.value:
                        continue
                    if ck_name == "userId":
                        user_id = ck.value
                    elif ck_name == "cUserId":
                        c_user_id = ck.value
                    elif ck_name == "passToken":
                        pass_token = ck.value
                    elif ck_name == "serviceToken":
                        service_token = ck.value
                ext = r.headers.get("Extension-Pragma")
                if ext and not ssecurity:
                    with contextlib.suppress(ValueError, TypeError):
                        ssecurity = str(json.loads(ext).get("ssecurity") or "")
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

        self._2fa_sessions.pop(verify_id, None)
        if ssecurity and service_token:
            tok: dict[str, Any] = {
                "kind": "legacy",
                "user_id": user_id,
                "c_user_id": c_user_id,
                "ssecurity": ssecurity,
                "service_token": service_token,
            }
            if pass_token:
                tok["pass_token"] = pass_token
            flow.auth._token = tok
            flow.auth._loaded = True
            await flow.auth.store.save(tok)
        elif user_id and pass_token:
            ok = await flow.auth._login_with_pass_token(user_id, pass_token)
            if not ok:
                await _close_obj(flow.auth)
                return {"ok": False, "status": "error", "error": "二次验证通过但换取视频令牌失败"}
        else:
            await _close_obj(flow.auth)
            return {"ok": False, "status": "error", "error": "二次验证未返回完整视频会话凭据"}

        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._auth = flow.auth
        self._api = LegacyApi(flow.auth)
        self._loaded = True
        self._no_dedicated_token = False
        return {"ok": True, "status": "confirmed", **(await self.async_status())}

    async def async_logout(self) -> dict[str, Any]:
        """Clear dedicated Xiaomi video P2P QR session without touching the main account."""
        await self._dispose_qr_sessions()
        await self._dispose_2fa_sessions()
        self._still_cache.clear()
        self._still_cache_bytes = 0
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._api = None
        self._auth = None
        self._loaded = True
        self._no_dedicated_token = True
        store = self._ensure_store()
        if store is not None:
            await store.clear()
        return {"ok": True, **(await self.async_status())}

    async def async_close(self) -> None:
        await self._dispose_qr_sessions()
        await self._dispose_2fa_sessions()
        self._still_cache.clear()
        self._still_cache_bytes = 0
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._api = None
        self._auth = None
        self._loaded = False
        self._no_dedicated_token = False

    def _prune_still_cache(self, now: float) -> None:
        for did, (val, ts) in list(self._still_cache.items()):
            ttl = _EVENT_STILL_TTL_S if val is not None else _EVENT_STILL_NEG_TTL_S
            if (now - ts) >= ttl:
                self._still_cache.pop(did, None)
                if val is not None:
                    self._still_cache_bytes = max(0, self._still_cache_bytes - len(val))

    def _cache_still(self, did: str, data: bytes | None, now: float) -> None:
        self._prune_still_cache(now)
        prev = self._still_cache.pop(did, None)
        if prev is not None and prev[0] is not None:
            self._still_cache_bytes = max(0, self._still_cache_bytes - len(prev[0]))
        if data is not None and len(data) > _EVENT_STILL_MAX_BYTES:
            return
        data_len = len(data) if data is not None else 0
        while self._still_cache and (
            len(self._still_cache) >= _EVENT_STILL_MAX_ENTRIES
            or (data_len > 0 and self._still_cache_bytes + data_len > _EVENT_STILL_MAX_BYTES)
        ):
            _, (evicted, _) = self._still_cache.popitem(last=False)
            if evicted is not None:
                self._still_cache_bytes = max(0, self._still_cache_bytes - len(evicted))
        self._still_cache[did] = (data, now)
        self._still_cache_bytes += data_len

    def invalidate_still(self, did: str) -> None:
        popped = self._still_cache.pop(did, None)
        if popped is not None and popped[0] is not None:
            self._still_cache_bytes = max(0, self._still_cache_bytes - len(popped[0]))

    async def _post_plain(self, path: str, payload: dict[str, Any], *, base_url: str | None = None) -> dict[str, Any]:
        api = await self.async_get_api()
        if api is None:
            raise AuthError("请先在「多生态 -> 安防摄像」扫码授权米家视频 P2P（不影响现有中枢 OAuth 连接）")
        if hasattr(api, "request_base"):
            body = await api.request_base(path, payload, base_url=base_url, plain_headers=True)
        else:
            body = await api._call(path, payload)
        return _unwrap_result(body)

    async def _async_wake_p2p_device(
        self, did: str, p2p_start_action: tuple[int, int] | None
    ) -> None:
        """Push cloud wakeup + start-p2p-stream without blocking on sleeping LAN sockets."""

        async def _send(path: str, payload: dict[str, Any], timeout_s: float) -> None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(timeout_s):
                    await self._post_plain(path, payload)

        coros: list[Awaitable[Any]] = [
            _send(
                f"/home/rpc/{did}",
                {"id": 1, "method": "wakeup", "params": {"video": "1"}},
                3.5,
            )
        ]
        if p2p_start_action is not None:
            siid, aiid = p2p_start_action
            coros.append(
                _send(
                    "/miotspec/action",
                    {"params": {"did": did, "siid": int(siid), "aiid": int(aiid), "in": []}},
                    3.5,
                )
            )
        await asyncio.gather(*coros, return_exceptions=True)

    async def async_build_live_p2p_url(
        self,
        *,
        did: str,
        model: str,
        host: str = "",
        p2p_start_action: tuple[int, int] | None = None,
    ) -> str:
        """Wake battery cateye/lock on demand and mint an ephemeral X25519 ``xiaomi://`` URL."""
        battery_model = is_battery_p2p_model(model)
        if battery_model:
            await self._async_wake_p2p_device(did, p2p_start_action)

        pub_hex, priv_hex = generate_x25519_keypair_hex()
        max_attempts = 12
        miss: dict[str, Any] | None = None
        woke_attempts = 0
        legacy_fallback = False

        for attempt in range(max_attempts):
            try:
                miss = await self._post_plain(
                    "/v2/device/miss_get_vendor",
                    {"app_pubkey": pub_hex, "did": did, "support_vendors": "TUTK_CS2_MTP"},
                )
                woke_attempts = attempt
                break
            except CloudError as err:
                if "no available vendor support" in str(err).lower() or err.code == -8 or "-8" in str(err):
                    legacy_fallback = True
                    break
                if _is_transient_p2p_wake_error(err) and attempt + 1 < max_attempts:
                    if (attempt == 0 and not battery_model) or attempt == 4:
                        await self._async_wake_p2p_device(did, p2p_start_action)
                    await asyncio.sleep(self._wake_retry_interval_s)
                    continue
                raise

        if not legacy_fallback and miss is not None:
            if woke_attempts > 0 and self._post_wake_settle_s > 0:
                await asyncio.sleep(self._post_wake_settle_s)
            vendor = miss.get("vendor") if isinstance(miss.get("vendor"), Mapping) else {}
            v_params = vendor.get("vendor_params") if isinstance(vendor.get("vendor_params"), Mapping) else {}
            return build_xiaomi_p2p_url(
                host=host,
                did=did,
                model=model,
                vendor_id=vendor.get("vendor", 0),
                uid=str(v_params.get("p2p_id") or ""),
                client_public=pub_hex,
                client_private=priv_hex,
                device_public=str(miss.get("public_key") or ""),
                sign=str(miss.get("sign") or ""),
            )

        leg = await self._post_plain(
            "/device/devicepass",
            {"did": did, "toSignAppData": pub_hex},
        )
        return build_xiaomi_p2p_url(
            host=host,
            did=did,
            model=model,
            uid=str(leg.get("p2p_id") or ""),
            client_public=pub_hex,
            client_private=priv_hex,
            device_public=str(leg.get("p2p_dev_public_key") or ""),
            sign=str(leg.get("signForAppData") or ""),
            password=str(leg.get("password") or ""),
        )

    async def async_stop_p2p_stream(
        self,
        *,
        did: str,
        stop_action: tuple[int, int] | None = None,
    ) -> None:
        """Ask battery cateye/lock to stop P2P streaming so it returns to deep sleep."""
        if stop_action is None or self.runtime is None:
            return
        siid, aiid = stop_action
        with contextlib.suppress(Exception):
            async with asyncio.timeout(3.0):
                await self.runtime.async_action(did, siid, aiid, ())

    async def async_get_cloud_event_still(self, did: str, model: str) -> bytes | None:
        """Fetch latest motion/doorbell thumbnail from smartcamera cloud without waking device."""
        now = time.monotonic()
        self._prune_still_cache(now)
        cached = self._still_cache.get(did)
        if cached is not None:
            self._still_cache.move_to_end(did)
            return cached[0]
        api = await self.async_get_api()
        if api is None:
            return None
        base = self._endpoints().smartcamera_api_base
        end_ms = int(time.time() * 1000) + 60_000
        try:
            res = await self._post_plain(
                "/common/app/get/eventlist",
                {
                    "did": did,
                    "model": model,
                    "doorBell": "doorbell" in (model or "").lower() or "cateye" in (model or "").lower(),
                    "eventType": "Default",
                    "needMerge": True,
                    "sortType": "DESC",
                    "region": self._endpoints().region.upper(),
                    "language": "zh_CN",
                    "beginTime": 0,
                    "endTime": end_ms,
                    "limit": 1,
                },
                base_url=base,
            )
        except Exception as err:
            _LOG.debug("smartcamera eventlist unavailable for %s (%s)", did, type(err).__name__)
            self._cache_still(did, None, now)
            return None

        events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(events, list) or not events or not isinstance(events[0], Mapping):
            self._cache_still(did, None, now)
            return None
        ev = events[0]
        img_url = str(ev.get("imgStoreUrl") or ev.get("picUrl") or "").strip()
        if not img_url or not img_url.startswith("https://"):
            self._cache_still(did, None, now)
            return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        try:
            sess = async_get_clientsession(self.hass)
            async with asyncio.timeout(5.0):
                async with sess.get(img_url, allow_redirects=False) as resp:
                    if resp.status != 200:
                        self._cache_still(did, None, now)
                        return None
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if ctype and not ctype.startswith("image/"):
                        self._cache_still(did, None, now)
                        return None
                    content = getattr(resp, "content", None)
                    if content is not None and callable(getattr(content, "read", None)):
                        data = await content.read(_EVENT_STILL_MAX_BYTES + 1)
                    else:
                        data = await resp.read()
                    if (
                        isinstance(data, (bytes, bytearray))
                        and len(data) <= _EVENT_STILL_MAX_BYTES
                        and data.startswith((b"\xff\xd8", b"\x89PNG"))
                    ):
                        raw = bytes(data)
                        self._cache_still(did, raw, now)
                        return raw
        except Exception as err:
            _LOG.debug("smartcamera event thumbnail download failed (%s)", type(err).__name__)
        self._cache_still(did, None, now)
        return None
