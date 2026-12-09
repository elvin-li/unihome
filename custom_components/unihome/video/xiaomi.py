"""Xiaomi P2P camera/cateye WebRTC signing, dedicated QR auth, and cloud event stills."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import contextlib
import logging
import time
from typing import Any
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from .._util import close_obj as _close_obj
from ..core.cloud import StoreTokenStore, make_qr_fetcher
from unihome.transports.cloud.api import AuthError, CloudError
from unihome.transports.cloud.legacy import LegacyApi, LegacyAuth
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)

_VIDEO_TOKEN_KEY = "unihome.video_xiaomi_token"
_EVENT_STILL_TTL_S = 300.0
_VENDOR_NAMES = {
    1: "tutk",
    3: "agora",
    4: "cs2",
    6: "mtp",
}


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
        self._qr_sessions: dict[str, tuple[LegacyAuth, str, float]] = {}
        self._still_cache: dict[str, tuple[bytes, float]] = {}

    def _ensure_store(self) -> Any:
        if self._store is None and self.hass is not None and callable(getattr(getattr(self.hass, "config", None), "path", None)):
            from homeassistant.helpers.storage import Store

            self._store = StoreTokenStore(Store(self.hass, 1, _VIDEO_TOKEN_KEY))
        return self._store

    def _endpoints(self) -> CloudEndpoints:
        reg = str(getattr(getattr(self.runtime, "account", None), "region", "") or self.region or "cn")
        return CloudEndpoints.for_region(reg)

    async def _ensure_dedicated_api(self) -> LegacyApi | None:
        if self._api is not None:
            return self._api
        store = self._ensure_store()
        if store is None:
            return None
        if not self._loaded:
            self._loaded = True
            saved = await store.load()
            if not saved or not saved.get("ssecurity") or not saved.get("service_token"):
                return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        auth = LegacyAuth(
            self._endpoints(),
            store,
            session=async_get_clientsession(self.hass),
        )
        await auth._load()
        if not auth._token:
            return None
        self._auth = auth
        self._api = LegacyApi(auth)
        return self._api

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

    async def async_qr_start(self, region: str = "cn") -> dict[str, Any]:
        """Start a dedicated Mi Home QR login solely for Xiaomi P2P video (leaves OAuth untouched)."""
        store = self._ensure_store()
        if store is None:
            raise RuntimeError("Home Assistant storage is not ready")
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        sess = async_get_clientsession(self.hass)
        ep = CloudEndpoints.for_region(region or self._endpoints().region)
        auth = LegacyAuth(ep, store, session=sess)
        started = await auth.qr_start()
        qr_raw = str(started.get("qr") or started.get("login_url") or "")
        if self._fetch_qr is not None:
            qr_data_url = await self._fetch_qr(qr_raw)
        elif started.get("qr"):
            qr_data_url = (await make_qr_fetcher(sess)(str(started["qr"]))) or ""
        else:
            qr_data_url = ""
        login_id = f"xmv_{int(time.monotonic() * 1000)}_{len(self._qr_sessions)}"
        deadline = time.monotonic() + 240.0
        self._qr_sessions[login_id] = (auth, str(started["lp"]), deadline)
        return {
            "ok": True,
            "login_id": login_id,
            "qr": qr_data_url or str(started.get("qr") or ""),
            "login_url": str(started.get("login_url") or ""),
        }

    async def async_qr_poll(self, login_id: str) -> dict[str, Any]:
        """Check whether the user confirmed the Xiaomi P2P QR login in Mi Home."""
        entry = self._qr_sessions.get(login_id)
        if entry is None:
            return {"ok": False, "status": "expired", "error": "QR session expired"}
        auth, lp, deadline = entry
        if time.monotonic() >= deadline:
            self._qr_sessions.pop(login_id, None)
            return {"ok": False, "status": "expired", "error": "QR code timed out"}
        try:
            await asyncio.wait_for(auth.qr_wait(lp, deadline=deadline, poll_timeout=1.5), timeout=1.6)
        except TimeoutError:
            return {"ok": True, "status": "pending"}
        except AuthError as err:
            self._qr_sessions.pop(login_id, None)
            return {"ok": False, "status": "error", "error": str(err)}
        except Exception as err:
            return {"ok": False, "status": "error", "error": str(err)}

        self._qr_sessions.pop(login_id, None)
        await _close_obj(self._auth)
        self._auth = auth
        self._api = LegacyApi(auth)
        self._loaded = True
        return {"ok": True, "status": "confirmed", **(await self.async_status())}

    async def async_logout(self) -> dict[str, Any]:
        """Clear dedicated Xiaomi video P2P QR session without touching the main account."""
        self._qr_sessions.clear()
        self._still_cache.clear()
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._api = None
        self._auth = None
        store = self._ensure_store()
        if store is not None:
            await store.clear()
        return {"ok": True, **(await self.async_status())}

    async def async_close(self) -> None:
        self._qr_sessions.clear()
        self._still_cache.clear()
        await _close_obj(self._api)
        await _close_obj(self._auth)
        self._api = None
        self._auth = None

    def invalidate_still(self, did: str) -> None:
        self._still_cache.pop(did, None)

    async def _post_plain(self, path: str, payload: dict[str, Any], *, base_url: str | None = None) -> dict[str, Any]:
        api = await self.async_get_api()
        if api is None:
            raise AuthError("请先在「多生态 -> 安防摄像」扫码授权米家视频 P2P（不影响现有中枢 OAuth 连接）")
        if hasattr(api, "request_base"):
            body = await api.request_base(path, payload, base_url=base_url, plain_headers=True)
        else:
            body = await api._call(path, payload)
        return _unwrap_result(body)

    async def async_build_live_p2p_url(
        self,
        *,
        did: str,
        model: str,
        host: str = "",
        p2p_start_action: tuple[int, int] | None = None,
    ) -> str:
        """Wake battery cateye/lock on demand and mint an ephemeral X25519 ``xiaomi://`` URL."""
        if is_battery_p2p_model(model):
            with contextlib.suppress(Exception):
                async with asyncio.timeout(4.0):
                    await self._post_plain(
                        f"/home/rpc/{did}",
                        {"id": 1, "method": "wakeup", "params": {"video": "1"}},
                    )
            if p2p_start_action is not None and self.runtime is not None:
                siid, aiid = p2p_start_action
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(3.0):
                        await self.runtime.async_action(did, siid, aiid, ())

        pub_hex, priv_hex = generate_x25519_keypair_hex()
        try:
            miss = await self._post_plain(
                "/v2/device/miss_get_vendor",
                {"app_pubkey": pub_hex, "did": did, "support_vendors": "TUTK_CS2_MTP"},
            )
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
        except CloudError as err:
            if "no available vendor support" not in str(err).lower() and "-8" not in str(err):
                raise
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
        cached = self._still_cache.get(did)
        now = time.monotonic()
        if cached is not None and (now - cached[1]) < _EVENT_STILL_TTL_S:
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
            return None

        events = res.get("thirdPartPlayUnits") or res.get("eventList") or res.get("list") or []
        if not isinstance(events, list) or not events or not isinstance(events[0], Mapping):
            return None
        ev = events[0]
        img_url = str(ev.get("imgStoreUrl") or ev.get("picUrl") or "").strip()
        if not img_url or not img_url.startswith("https://"):
            return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        try:
            sess = async_get_clientsession(self.hass)
            async with asyncio.timeout(5.0):
                async with sess.get(img_url, allow_redirects=False) as resp:
                    if resp.status != 200:
                        return None
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if ctype and not ctype.startswith("image/"):
                        return None
                    data = await resp.read()
                    if data.startswith((b"\xff\xd8", b"\x89PNG")):
                        self._still_cache[did] = (data, now)
                        return data
        except Exception as err:
            _LOG.debug("smartcamera event thumbnail download failed (%s)", type(err).__name__)
        return None
