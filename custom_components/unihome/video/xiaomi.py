"""Xiaomi P2P camera/cateye WebRTC signing, dedicated QR auth, and cloud event stills."""
from __future__ import annotations



import asyncio
import base64
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass
import json
import logging
import math
import os
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from .._util import cancel_and_await, close_obj as _close_obj
from ..core.cloud import StoreTokenStore, make_qr_fetcher
from ._still_cache import StillImageCache
from unihome.core.device_classify import BATTERY_P2P_MODEL_TOKENS, is_battery_p2p_model
from unihome.net.engine import read_bounded_response
from unihome.transports.cloud.api import AuthError, CloudError, TwoFactorRequired
from unihome.transports.cloud.legacy import (
    LegacyApi,
    LegacyAuth,
    _extract_sts_cookies,
    _is_allowed_xiaomi_url,
    _strip,
)
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)

_VIDEO_TOKEN_KEY = "unihome.video_xiaomi_token"
_EVENT_STILL_TTL_S = 300.0
_EVENT_STILL_NEG_TTL_S = 60.0
_EVENT_STILL_MAX_ENTRIES = 12
_EVENT_STILL_MAX_BYTES = 4 * 1024 * 1024
_MAX_AUTH_SESSIONS = 4
_CONFIRMED_QR_GRACE_S = 60.0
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
    confirmed_at: float | None = None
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
    try:
        from ..native import get_native_core

        pub_bytes, priv_bytes = get_native_core().xiaomi_x25519_keypair()
        return bytes(pub_bytes).hex(), bytes(priv_bytes).hex()
    except Exception:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            PublicFormat,
        )

        priv = X25519PrivateKey.generate()
        pub_bytes = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        priv_bytes = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        return pub_bytes.hex(), priv_bytes.hex()


def derive_x25519_shared_secret_hex(private_hex: str, peer_public_hex: str) -> str:
    """Derive a 32-byte X25519 shared secret hex string via ``unihome_core`` with cryptography fallback."""
    priv_bytes = bytes.fromhex(private_hex)
    peer_bytes = bytes.fromhex(peer_public_hex)
    try:
        from ..native import get_native_core

        return bytes(get_native_core().xiaomi_x25519_shared_secret(priv_bytes, peer_bytes)).hex()
    except Exception:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey,
            X25519PublicKey,
        )

        priv = X25519PrivateKey.from_private_bytes(priv_bytes)
        pub = X25519PublicKey.from_public_bytes(peer_bytes)
        return priv.exchange(pub).hex()


_BATTERY_P2P_MODEL_TOKENS = BATTERY_P2P_MODEL_TOKENS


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
    if isinstance(res, Mapping):
        return dict(res)
    dat = body.get("data")
    if isinstance(dat, Mapping):
        return dict(dat)
    return dict(body)


def decrypt_smartcamera_image(enc_bytes: bytes, ssecurity_b64: str, iv: bytes) -> bytes | None:
    """Decrypt AES-CBC + PKCS7 Xiaomi smartcamera thumbnail via Rust ``unihome_core``."""
    if not enc_bytes:
        return None
    from unihome.core.native import get_native_core

    plain = get_native_core().decrypt_smartcamera_image(
        bytes(enc_bytes), str(ssecurity_b64 or ""), bytes(iv)
    )
    if plain is None or len(plain) > _EVENT_STILL_MAX_BYTES:
        return None
    return bytes(plain)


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
        except (TypeError, ValueError, OverflowError):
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
        self._api_lock: asyncio.Lock | None = None
        self._session_seq = 0
        self._qr_sessions: dict[str, Any] = {}
        self._2fa_sessions: dict[str, _TwoFactorFlow] = {}
        self._still = StillImageCache(
            ttl_s=_EVENT_STILL_TTL_S,
            neg_ttl_s=_EVENT_STILL_NEG_TTL_S,
            max_entries=_EVENT_STILL_MAX_ENTRIES,
            max_bytes=_EVENT_STILL_MAX_BYTES,
        )
        self._still_cache = self._still.cache
        self._still_inflight = self._still.inflight
        self._still_gen = self._still.gen
        self._wake_tasks: set[asyncio.Task[Any]] = set()
        self._wake_retry_interval_s = 0.35
        self._post_wake_settle_s = 0.12

    @property
    def _still_cache_bytes(self) -> int:
        return self._still.total_bytes

    @_still_cache_bytes.setter
    def _still_cache_bytes(self, value: int) -> None:
        self._still.total_bytes = max(0, int(value))
    async def async_preload(self) -> None:
        """Warm dedicated video token store from disk so readiness checks avoid disk I/O later."""
        if self.is_ready() or self._no_dedicated_token:
            return
        with contextlib.suppress(Exception):
            await self._ensure_dedicated_api()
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
        if self._api_lock is None:
            self._api_lock = asyncio.Lock()
        async with self._api_lock:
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
                await cancel_and_await(entry.task)
            await _close_obj(entry.auth)
        else:
            auth, _lp, _deadline = entry
            await _close_obj(auth)
    async def _dispose_qr_sessions(self, *, only_done: bool = False, max_keep: int | None = None) -> None:
        now = time.monotonic()
        for lid, entry in list(self._qr_sessions.items()):
            if isinstance(entry, _QrFlow):
                if entry.state == "confirmed":
                    grace_until = max(entry.deadline, entry.confirmed_at or entry.deadline) + _CONFIRMED_QR_GRACE_S
                    stale = now >= grace_until
                else:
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
            flow.confirmed_at = time.monotonic()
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
        flow.task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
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
            entry.task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            self._qr_sessions[login_id] = entry
        await asyncio.sleep(0)
        if entry.state == "pending":
            rem = entry.deadline - time.monotonic()
            if rem <= 0:
                self._qr_sessions.pop(login_id, None)
                if entry.task is not None and not entry.task.done():
                    await cancel_and_await(entry.task)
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
        self.clear_still_cache()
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
        self.clear_still_cache()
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
        adopted_auth = False
        try:
            async with sess.post(
                f"{base}/identity/auth/verify{vname}?_flag={flow.flag}&ticket={quote(ticket)}&trust=false&_json=true",
                headers=hdr,
                cookies=cookies,
            ) as r:
                v1 = _strip(await r.text())
            if int(v1.get("code") or 0) != 0 or not v1.get("location"):
                return {"ok": False, "status": "error", "error": f"验证码校验失败 ({v1.get('desc') or v1.get('code')})"}

            url = str(v1["location"])
            api_host = (urlparse(flow.auth.endpoints.legacy_api_base).hostname or "").strip().lower()
            preferred_hosts = (
                (api_host, "api.io.mi.com") if api_host and api_host != "api.io.mi.com" else ("api.io.mi.com",)
            )
            best_token: tuple[int, int, str] | None = None
            seq = 0
            user_id = c_user_id = pass_token = ssecurity = ""
            followed_skip = False
            for _ in range(8):
                parsed = urlparse(url)
                if not _is_allowed_xiaomi_url(url, flow.auth.endpoints):
                    self._2fa_sessions.pop(verify_id, None)
                    await _close_obj(flow.auth)
                    return {"ok": False, "status": "error", "error": "二次验证跳转地址不受信任"}
                async with sess.get(url, headers=hdr, allow_redirects=False) as r:
                    cands, pt, uid_ck, cuid_ck = _extract_sts_cookies(
                        r, parsed.hostname or "", preferred_hosts
                    )
                    if pt:
                        pass_token = pt
                    if uid_ck:
                        user_id = uid_ck
                    if cuid_ck:
                        c_user_id = cuid_ck
                    for tier, val in cands:
                        seq += 1
                        cand = (tier, seq, val)
                        if best_token is None or (cand[0], cand[1]) > (best_token[0], best_token[1]):
                            best_token = cand
                    ext = r.headers.get("Extension-Pragma")
                    if ext and not ssecurity:
                        with contextlib.suppress(ValueError, TypeError):
                            ssecurity = str(json.loads(ext).get("ssecurity") or "")
                    if ssecurity and best_token is not None and best_token[0] >= 3:
                        break
                    loc = r.headers.get("Location")
                    if 300 <= r.status < 400 and loc:
                        next_url = urljoin(url, loc)
                        if not _is_allowed_xiaomi_url(next_url, flow.auth.endpoints):
                            self._2fa_sessions.pop(verify_id, None)
                            await _close_obj(flow.auth)
                            return {"ok": False, "status": "error", "error": "二次验证跳转地址不受信任"}
                        url = next_url
                        continue
                    if not followed_skip:
                        skip_vals = parse_qs(parsed.query).get("skipUrl")
                        if skip_vals and skip_vals[0]:
                            followed_skip = True
                            next_url = urljoin(url, skip_vals[0])
                            if not _is_allowed_xiaomi_url(next_url, flow.auth.endpoints):
                                self._2fa_sessions.pop(verify_id, None)
                                await _close_obj(flow.auth)
                                return {"ok": False, "status": "error", "error": "二次验证跳转地址不受信任"}
                            url = next_url
                            continue
                    break

            service_token = best_token[2] if best_token is not None else ""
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
            adopted_auth = True
            self._loaded = True
            self._no_dedicated_token = False
            self.clear_still_cache()
            return {"ok": True, "status": "confirmed", **(await self.async_status())}
        except BaseException:
            if not adopted_auth:
                self._2fa_sessions.pop(verify_id, None)
                await _close_obj(flow.auth)
            raise
    async def _cancel_and_await_background_tasks(self) -> None:
        pending: list[asyncio.Task[Any]] = list(self._still.drain_tasks())
        for task in self._wake_tasks:
            if not task.done():
                task.cancel()
            pending.append(task)
        self._wake_tasks.clear()
        self._still.clear_entries()
        self._still.gen.clear()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    async def async_logout(self) -> dict[str, Any]:
        """Clear dedicated Xiaomi video P2P QR session without touching the main account."""
        await self._dispose_qr_sessions()
        await self._dispose_2fa_sessions()
        await self._cancel_and_await_background_tasks()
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
        await self._cancel_and_await_background_tasks()
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._api = None
        self._auth = None
        self._loaded = False
        self._no_dedicated_token = False
    def _cache_still_if_current(
        self,
        did: str,
        data: bytes | None,
        now: float,
        gen: int | None,
    ) -> None:
        if not self._still.is_gen_current(did, gen):
            return
        self._still.put(did, data, now)
    def invalidate_still(self, did: str) -> None:
        self._still.invalidate(did, cancel_inflight=False)
    def clear_still_cache(self) -> None:
        self._still.clear()
    async def _post_plain(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
        method: str = "POST",
        raw_bytes: bool = False,
        extra_params: Mapping[str, str] | None = None,
    ) -> Any:
        api = await self.async_get_api()
        if api is None:
            raise AuthError("请先在「多生态 -> 安防摄像」扫码授权米家视频 P2P（不影响现有中枢 OAuth 连接）")
        if hasattr(api, "request_base"):
            if method == "POST" and not raw_bytes and not extra_params:
                body = await api.request_base(path, payload, base_url=base_url, plain_headers=True)
            else:
                body = await api.request_base(
                    path,
                    payload,
                    base_url=base_url,
                    plain_headers=True,
                    method=method,
                    raw_bytes=raw_bytes,
                    extra_params=extra_params,
                )
        else:
            body = await api._call(path, payload)
        if raw_bytes:
            return bytes(body) if isinstance(body, (bytes, bytearray)) else b""
        return _unwrap_result(body)
    async def _async_wake_p2p_device(
        self, did: str, p2p_start_action: tuple[int, int] | None
    ) -> None:
        """Push cloud wakeup + start-p2p-stream without blocking on sleeping LAN sockets."""

        async def _send(path: str, payload: dict[str, Any], timeout_s: float) -> bool:
            try:
                async with asyncio.timeout(timeout_s):
                    await self._post_plain(path, payload)
                return True
            except Exception:
                return False

        tasks: list[asyncio.Task[bool]] = [
            asyncio.create_task(
                _send(
                    f"/home/rpc/{did}",
                    {"id": 1, "method": "wakeup", "params": {"video": "1"}},
                    3.5,
                )
            )
        ]
        if p2p_start_action is not None:
            siid, aiid = p2p_start_action
            tasks.append(
                asyncio.create_task(
                    _send(
                        "/miotspec/action",
                        {"params": {"did": did, "siid": int(siid), "aiid": int(aiid), "in": []}},
                        3.5,
                    )
                )
            )
        def _on_wake_done(done_t: asyncio.Task[bool]) -> None:
            self._wake_tasks.discard(done_t)
            if not done_t.cancelled():
                exc = done_t.exception()
                if exc is not None:
                    _LOG.debug("camera wake task failed: %s", type(exc).__name__)

        for task in tasks:
            self._wake_tasks.add(task)
            task.add_done_callback(_on_wake_done)

        pending: set[asyncio.Task[bool]] = set(tasks)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            if any(t.result() for t in done if not t.cancelled() and t.exception() is None):
                break

    async def async_build_live_p2p_url(
        self,
        *,
        did: str,
        model: str,
        host: str = "",
        p2p_start_action: tuple[int, int] | None = None,
        is_battery: bool | None = None,
    ) -> str:
        """Wake battery cateye/lock on demand and mint an ephemeral X25519 ``xiaomi://`` URL."""
        battery_model = is_battery_p2p_model(model) or bool(is_battery)
        if battery_model:
            await self._async_wake_p2p_device(did, p2p_start_action)

        pub_hex, priv_hex = generate_x25519_keypair_hex()
        max_attempts = 18
        miss: dict[str, Any] | None = None
        woke_attempts = 0
        legacy_fallback = False

        for attempt in range(max_attempts):
            try:
                async with asyncio.timeout(5.0):
                    miss = await self._post_plain(
                        "/v2/device/miss_get_vendor",
                        {"app_pubkey": pub_hex, "did": did, "support_vendors": "TUTK_CS2_MTP"},
                    )
                woke_attempts = attempt
                break
            except TimeoutError:
                if attempt + 1 < max_attempts:
                    if (attempt == 0 and not battery_model) or attempt in (6, 12):
                        await self._async_wake_p2p_device(did, p2p_start_action)
                    await asyncio.sleep(self._wake_retry_interval_s)
                    continue
                raise
            except CloudError as err:
                if "no available vendor support" in str(err).lower() or err.code == -8 or "-8" in str(err):
                    legacy_fallback = True
                    break
                if _is_transient_p2p_wake_error(err) and attempt + 1 < max_attempts:
                    if (attempt == 0 and not battery_model) or attempt in (6, 12):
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

        async with asyncio.timeout(5.0):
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
        if stop_action is None:
            return
        siid, aiid = stop_action
        api = await self.async_get_api()
        if api is not None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3.0):
                    await self._post_plain(
                        "/miotspec/action",
                        {"params": {"did": did, "siid": int(siid), "aiid": int(aiid), "in": []}},
                    )
            return
        if self.runtime is None:
            return
        with contextlib.suppress(Exception):
            async with asyncio.timeout(3.0):
                await self.runtime.async_action(did, siid, aiid, ())
    async def async_get_cloud_event_still(self, did: str, model: str, *, force: bool = False) -> bytes | None:
        """Fetch latest motion/doorbell thumbnail from smartcamera cloud without waking device."""
        did_s = str(did or "").strip()
        if not did_s:
            return None
        if not self.is_ready() and self._no_dedicated_token:
            return None
        if force:
            self.invalidate_still(did_s)
        else:
            hit, cached_val = self._still.get(did_s, time.monotonic())
            if hit:
                return cached_val
        inflight = self._still_inflight.get(did_s)
        if inflight is not None and not inflight.done():
            return await asyncio.shield(inflight)
        gen = self._still.current_gen(did_s)
        task = asyncio.create_task(self._async_fetch_cloud_event_still(did_s, model, gen=gen))
        self._still.track_task(did_s, task)
        return await asyncio.shield(task)
    async def _async_fetch_cloud_event_still(
        self,
        did: str,
        model: str,
        *,
        gen: int | None = None,
    ) -> bytes | None:
        now = time.monotonic()
        if gen is None:
            gen = self._still_gen.get(did, 0)
        api = await self.async_get_api()
        if api is None:
            return None
        ep = self._endpoints()
        base = ep.smartcamera_api_base
        end_ms = int(time.time() * 1000) + 60_000
        begin_ms = max(0, end_ms - 30 * 86_400_000)
        try:
            async with asyncio.timeout(5.0):
                res = await self._post_plain(
                    "/common/app/get/eventlist",
                    {
                        "did": did,
                        "model": model,
                        "doorBell": is_battery_p2p_model(model),
                        "eventType": "Default",
                        "needMerge": True,
                        "sortType": "DESC",
                        "region": ep.region.upper(),
                        "language": "zh_CN",
                        "beginTime": begin_ms,
                        "endTime": end_ms,
                        "limit": 2,
                    },
                    base_url=base,
                    method="GET",
                )
        except Exception as err:
            _LOG.debug("smartcamera eventlist unavailable for %s (%s)", did, type(err).__name__)
            self._cache_still_if_current(did, None, now, gen)
            return None

        events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(events, list) or not events or not isinstance(events[0], Mapping):
            self._cache_still_if_current(did, None, now, gen)
            return None
        ev = events[0]
        file_id = str(ev.get("fileId") or "").strip()
        sto_id = str(ev.get("imgStoreId") or "").strip()
        if file_id and sto_id:
            plain = await self._download_encrypted_still(api, ep, did, file_id, sto_id)
            if plain is not None:
                self._cache_still_if_current(did, plain, now, gen)
                return plain

        img_url = str(ev.get("imgStoreUrl") or ev.get("picUrl") or "").strip()
        if not img_url or not img_url.startswith("https://") or not _is_allowed_xiaomi_url(img_url, ep):
            self._cache_still_if_current(did, None, now, gen)
            return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        try:
            sess = async_get_clientsession(self.hass)
            cur_url = img_url
            async with asyncio.timeout(5.0):
                for _ in range(4):
                    if not cur_url.startswith("https://") or not _is_allowed_xiaomi_url(cur_url, ep):
                        self._cache_still_if_current(did, None, now, gen)
                        return None
                    async with sess.get(cur_url, allow_redirects=False) as resp:
                        if 300 <= resp.status < 400:
                            loc = resp.headers.get("Location")
                            if not loc:
                                self._cache_still_if_current(did, None, now, gen)
                                return None
                            cur_url = urljoin(cur_url, loc)
                            continue
                        if resp.status != 200:
                            self._cache_still_if_current(did, None, now, gen)
                            return None
                        ctype = str(resp.headers.get("Content-Type") or "").lower()
                        if ctype and not ctype.startswith("image/"):
                            self._cache_still_if_current(did, None, now, gen)
                            return None
                        data = await read_bounded_response(resp, _EVENT_STILL_MAX_BYTES)
                        if (
                            isinstance(data, (bytes, bytearray))
                            and len(data) <= _EVENT_STILL_MAX_BYTES
                            and data.startswith((b"\xff\xd8", b"\x89PNG"))
                        ):
                            raw = bytes(data)
                            self._cache_still_if_current(did, raw, now, gen)
                            return raw
                        break
        except Exception as err:
            _LOG.debug("smartcamera event thumbnail download failed (%s)", type(err).__name__)
        self._cache_still_if_current(did, None, now, gen)
        return None
    async def async_list_cloud_events(
        self,
        did: str,
        model: str,
        *,
        begin_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List recent SmartCamera cloud events without waking battery devices."""
        did_s = str(did or "").strip()
        model_s = str(model or "").strip()
        if not did_s:
            return []
        api = await self.async_get_api()
        if api is None:
            return []
        ep = self._endpoints()
        eff_end = int(end_ms) if end_ms is not None else int(time.time() * 1000) + 60_000
        eff_begin = max(0, int(begin_ms)) if begin_ms is not None else max(0, eff_end - 86_400_000)
        eff_limit = max(1, min(int(limit), 50))
        async with asyncio.timeout(8.0):
            res = await self._post_plain(
                "/common/app/get/eventlist",
                {
                    "did": did_s,
                    "model": model_s,
                    "doorBell": is_battery_p2p_model(model_s),
                    "eventType": "Default",
                    "needMerge": True,
                    "sortType": "DESC",
                    "region": ep.region.upper(),
                    "language": "zh_CN",
                    "beginTime": eff_begin,
                    "endTime": eff_end,
                    "limit": eff_limit,
                },
                base_url=ep.smartcamera_api_base,
                method="GET",
            )
        raw_events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(raw_events, list):
            return []
        out: list[dict[str, Any]] = []
        for ev in raw_events:
            if not isinstance(ev, Mapping):
                continue
            file_id = str(ev.get("fileId") or "").strip()
            if not file_id:
                continue
            is_over = True
            raw_extra = ev.get("extraInfo")
            if isinstance(raw_extra, str) and raw_extra.strip():
                with contextlib.suppress(ValueError, TypeError):
                    extra_obj = json.loads(raw_extra)
                    if isinstance(extra_obj, Mapping) and "is_over" in extra_obj:
                        is_over = bool(int(extra_obj["is_over"]))
            elif isinstance(raw_extra, Mapping) and "is_over" in raw_extra:
                with contextlib.suppress(ValueError, TypeError):
                    is_over = bool(int(raw_extra["is_over"]))
            try:
                create_ms = int(ev.get("createTime") or 0)
            except (TypeError, ValueError, OverflowError):
                create_ms = 0
            try:
                raw_dur = float(ev.get("duration") or 0.0)
                dur_s = max(0.0, raw_dur) if math.isfinite(raw_dur) else 0.0
            except (TypeError, ValueError, OverflowError):
                dur_s = 0.0
            try:
                exp_ms = int(ev.get("expireTime") or 0)
            except (TypeError, ValueError, OverflowError):
                exp_ms = 0
            out.append({
                "did": did_s,
                "model": model_s,
                "file_id": file_id,
                "img_store_id": str(ev.get("imgStoreId") or "").strip(),
                "event_type": str(ev.get("eventType") or "").strip() or "Event",
                "create_time_ms": create_ms,
                "duration_s": dur_s,
                "is_alarm": bool(ev.get("isAlarm", True)),
                "is_over": is_over,
                "expire_time_ms": exp_ms,
            })
        return out
    async def async_fetch_cloud_event_m3u8(
        self,
        did: str,
        model: str,
        file_id: str,
        *,
        is_alarm: bool = True,
        video_codec: str = "H264",
    ) -> str | None:
        """Fetch the SmartCamera HLS ``.m3u8`` playlist text for *file_id*."""
        did_s = str(did or "").strip()
        fid_s = str(file_id or "").strip()
        if not did_s or not fid_s:
            return None
        api = await self.async_get_api()
        if api is None:
            return None
        ep = self._endpoints()
        tok_fn = getattr(getattr(api, "auth", None), "session_token", None)
        tok = await tok_fn() if callable(tok_fn) else {}
        svc_tok = str((tok or {}).get("service_token") or "")
        async with asyncio.timeout(10.0):
            raw = await self._post_plain(
                "/common/app/m3u8",
                {
                    "did": did_s,
                    "model": str(model or "").strip(),
                    "fileId": fid_s,
                    "isAlarm": bool(is_alarm),
                    "videoCodec": str(video_codec or "H264"),
                },
                base_url=ep.smartcamera_api_base,
                method="GET",
                raw_bytes=True,
                extra_params={"yetAnotherServiceToken": svc_tok} if svc_tok else None,
            )
        txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else ""
        return txt if txt.lstrip().startswith("#EXTM3U") else None
    async def _download_encrypted_still(
        self,
        api: LegacyApi,
        ep: CloudEndpoints,
        did: str,
        file_id: str,
        img_store_id: str,
    ) -> bytes | None:
        try:
            tok_fn = getattr(getattr(api, "auth", None), "session_token", None)
            tok = await tok_fn() if callable(tok_fn) else {}
            ssecurity = str((tok or {}).get("ssecurity") or "")
            svc_tok = str((tok or {}).get("service_token") or "")
            iv = os.urandom(16)
            async with asyncio.timeout(5.0):
                enc_raw = await self._post_plain(
                    "/miot/camera/app/v1/img",
                    {
                        "did": str(did),
                        "fileId": str(file_id),
                        "stoId": str(img_store_id),
                        "segmentIv": base64.b64encode(iv).decode("ascii"),
                    },
                    base_url=ep.smartcamera_processor_base,
                    method="GET",
                    raw_bytes=True,
                    extra_params={"yetAnotherServiceToken": svc_tok} if svc_tok else None,
                )
            return decrypt_smartcamera_image(enc_raw, ssecurity, iv)
        except Exception as err:
            _LOG.debug("smartcamera encrypted image fetch failed (%s)", type(err).__name__)
            return None
    async def async_download_cloud_still_by_id(
        self,
        did: str,
        file_id: str,
        img_store_id: str,
    ) -> bytes | None:
        """Download and decrypt a SmartCamera event thumbnail by explicit ``file_id`` / ``img_store_id``."""
        did_s = str(did or "").strip()
        fid_s = str(file_id or "").strip()
        sto_s = str(img_store_id or "").strip()
        if not (did_s and fid_s and sto_s):
            return None
        api = await self.async_get_api()
        if api is None:
            return None
        return await self._download_encrypted_still(api, self._endpoints(), did_s, fid_s, sto_s)
