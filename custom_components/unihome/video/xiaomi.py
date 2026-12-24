# ruff: noqa: E402, F401, F811, F821, F822
"""Xiaomi P2P camera/cateye WebRTC signing, dedicated QR auth, and cloud event stills."""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import base64
from collections.abc import Awaitable, Callable, Mapping
import contextlib
from dataclasses import dataclass
import json
import logging
import os
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from .._util import close_obj as _close_obj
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


_load_split_part('_xiaomi_xiaomivideoauth_1_1', globals())
_load_split_part('_xiaomi_xiaomivideoauth_2_2', globals())
class XiaomiVideoAuth(_XiaomiVideoAuthSplitMixin1, _XiaomiVideoAuthSplitMixin2):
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
