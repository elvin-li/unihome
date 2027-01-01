"""OAuth2 authorization-code flow with refresh, plus the bearer-token MIoT API."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import math
import secrets
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from unihome.core.types import DeviceInfo
from unihome.net import jsonwire
from unihome.net.engine import read_bounded_response
from unihome.net.jsonwire import dumps_compact

if TYPE_CHECKING:
    import aiohttp
from unihome.transports.cloud.api import (
    AuthError, CloudApi, CloudError, _result, device_rows, fold_split_devices, parse_device,
)
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.cloud.tokens import TokenStore

TOKEN_PATH = "/v2/ha/oauth/get_token"
REFRESH_MARGIN_S = 300.0  # refresh this long before expiry
DEFAULT_EXPIRES_S = 3600.0
MIN_EXPIRES_S = 1.0
MAX_EXPIRES_S = 315_360_000.0  # 10 years; prevents epoch+ttl overflow or subnormal rounding
KEEPALIVE_S = 120.0  # idle HTTPS connection kept for the next poll
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_OAUTH_AUTH_ERROR_CODES = frozenset({
    401,
    403,
    70016,
    96001,
    96006,
    96008,
    96009,
    96010,
    96011,
    96012,
    96013,
    96014,
    96015,
    96016,
    96017,
})
_OAUTH_AUTH_ERROR_HINTS = (
    "invalid_grant",
    "invalid_client",
    "invalid_token",
    "invalid code",
    "invalid refresh",
    "bad code",
    "bad refresh",
    "token invalid",
    "expired",
    "unauthorized",
    "revoked",
    "access denied",
)


def _is_oauth_auth_rejection(exc: CloudError) -> bool:
    code = exc.code
    if isinstance(code, int) and not isinstance(code, bool) and code in _OAUTH_AUTH_ERROR_CODES:
        return True
    msg = str(exc).lower()
    return any(hint in msg for hint in _OAUTH_AUTH_ERROR_HINTS)


def _expires_in(v: Any) -> float:
    """Token lifetime in seconds; a missing, non-numeric, non-finite or out-of-range value
    (NaN would never compare stale, subnormals round away when added to epoch, huge floats
    overflow to Infinity) falls back to the default."""
    if isinstance(v, bool):
        return DEFAULT_EXPIRES_S
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_EXPIRES_S
    return f if MIN_EXPIRES_S <= f <= MAX_EXPIRES_S else DEFAULT_EXPIRES_S


async def _json_body(r: Any, what: str) -> Any:
    try:
        if type(r).__module__.startswith("aiohttp"):
            raw = await read_bounded_response(r, _MAX_RESPONSE_BYTES)
            if raw is None or len(raw) > _MAX_RESPONSE_BYTES:
                raise CloudError(f"{what}: reply exceeded {_MAX_RESPONSE_BYTES} bytes")
            return jsonwire.loads(raw)
        return await r.json(content_type=None)
    except ValueError as e:   # JSONDecodeError, UnicodeDecodeError
        raise CloudError(f"{what}: reply is not JSON") from e
    except RecursionError:
        raise CloudError(f"{what}: reply JSON nested too deep") from None


class _SessionOwner:
    #: ``kind`` of the stored token this client owns; :meth:`_load` ignores any other kind.
    _TOKEN_KIND = ""
    __slots__ = ("_close_task", "_own", "_session")

    def __init__(self, session: aiohttp.ClientSession | None) -> None:
        self._session = session
        self._own = session is None
        self._close_task: asyncio.Task[None] | None = None

    async def _load(self) -> None:
        """Read the stored token once (needs ``store``, ``_token`` and ``_loaded``)."""
        if not self._loaded:
            data = await self.store.load()
            if isinstance(data, dict) and data.get("kind") == self._TOKEN_KIND:
                self._token = data
            self._loaded = True

    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            import aiohttp

            # Polling is every 60 s or slower. aiohttp closes an idle connection after 15 s by
            # default, so every poll would pay DNS + TCP + TLS again; keep it for the poll interval.
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                json_serialize=dumps_compact,
                connector=aiohttp.TCPConnector(keepalive_timeout=KEEPALIVE_S, ttl_dns_cache=300))
            self._own = True
        return self._session

    async def close_session(self) -> None:
        if not self._own:
            return
        sess = self._session
        prev_task = getattr(self, "_close_task", None)
        task = prev_task
        if sess is not None:
            self._session = None

            async def _close_both(
                closing_sess: aiohttp.ClientSession,
                pending: asyncio.Task[None] | None,
            ) -> None:
                try:
                    await closing_sess.close()
                finally:
                    if pending is not None and not pending.done():
                        await asyncio.shield(pending)

            task = asyncio.ensure_future(_close_both(sess, prev_task))
            self._close_task = task

            def _on_close_done(done: asyncio.Task[None]) -> None:
                if getattr(self, "_close_task", None) is done:
                    self._close_task = None
                if not done.cancelled():
                    with contextlib.suppress(BaseException):
                        done.exception()

            task.add_done_callback(_on_close_done)
        if task is not None:
            try:
                await asyncio.shield(task)
            finally:
                if task.done() and getattr(self, "_close_task", None) is task:
                    self._close_task = None


class OAuthClient(_SessionOwner):
    """Holds and refreshes the OAuth2 token. The ``store`` is the source of truth.

    ``client_id`` / ``redirect_uri`` are the app registration values; there is
    deliberately no built-in default.
    """

    _TOKEN_KIND = "oauth"

    def __init__(
        self,
        endpoints: CloudEndpoints,
        store: TokenStore,
        *,
        client_id: str,
        redirect_uri: str,
        device_id: str | None = None,
        session: aiohttp.ClientSession | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(session)
        self.endpoints = endpoints
        self.store = store
        self.client_id = str(client_id)
        self.redirect_uri = redirect_uri
        self.device_id = device_id or f"ha.{secrets.token_hex(16)}"
        self._clock = clock
        self._token: dict[str, Any] | None = None
        self._loaded = False
        self._state: str | None = None
        self._lock = asyncio.Lock()

    @property
    def default_state(self) -> str:
        """Xiaomi Passport device-bound state hash (``sha1("d=" + device_id)``)."""
        return hashlib.sha1(f"d={self.device_id}".encode()).hexdigest()

    # ---- authorization code step (user opens the URL in a browser) ----
    def _client_id_param(self) -> int | str:
        return int(self.client_id) if (self.client_id.isascii() and self.client_id.isdigit()) else self.client_id

    def authorize_url(self, *, state: str | None = None, skip_confirm: bool = False) -> str:
        self._state = state or self.default_state
        cid = self._client_id_param()
        q = {
            "redirect_uri": self.redirect_uri,
            "client_id": cid,
            "response_type": "code",
            "device_id": self.device_id,
            "state": self._state,
            "skip_confirm": skip_confirm,
        }
        return f"{self.endpoints.account_base}/oauth2/authorize?{urlencode(q)}"

    async def exchange_code(self, code: str, *, state: str | None = None) -> None:
        # Fail closed: a code is accepted only for a state we issued (CSRF).
        expected = self._state
        if (expected is None or not isinstance(state, str)
                or not secrets.compare_digest(state.encode(), expected.encode())):
            raise AuthError("OAuth state mismatch")
        self._state = None  # one use: a replayed code/state pair is refused
        async with self._lock:
            await self._token_request({"code": code})

    # ---- token lifecycle ----
    @property
    def has_token(self) -> bool:
        return bool(self._token and self._token.get("access_token"))

    async def _token_request(self, extra: dict[str, str]) -> None:
        import aiohttp

        data: dict[str, Any] = {"client_id": self._client_id_param(), "redirect_uri": self.redirect_uri}
        if "code" in extra:
            data["code"] = extra["code"]
            data["device_id"] = self.device_id
        else:
            data.update(extra)
        url = self.endpoints.oauth_api_base + TOKEN_PATH
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": f"ha_xiaomi_home/0.5.0 client/{self.device_id}",
        }
        try:
            async with self.session().get(
                url, params={"data": dumps_compact(data)}, headers=headers,
            ) as r:
                if r.status in (401, 403):
                    raise AuthError("token endpoint rejected the grant", status=r.status)
                if r.status != 200:
                    raise CloudError(f"token endpoint HTTP {r.status}", status=r.status)
                body = await _json_body(r, "get_token")
        except (TimeoutError, aiohttp.ClientError) as e:
            raise CloudError(f"token endpoint unreachable: {type(e).__name__}") from e
        try:
            res = _result(body, "get_token")
        except CloudError as e:
            if _is_oauth_auth_rejection(e):
                raise AuthError(str(e), code=e.code) from None
            raise
        if not isinstance(res, dict) or not res.get("access_token") or not res.get("refresh_token"):
            raise AuthError("token endpoint returned no token")
        prev = self._token if isinstance(self._token, dict) else {}
        tok = {
            **{k: prev[k] for k in ("user_id", "region") if k in prev},
            "client_id": self.client_id or prev.get("client_id", ""),
            "redirect_uri": self.redirect_uri or prev.get("redirect_uri", ""),
            "device_id": self.device_id or prev.get("device_id", ""),
            "kind": "oauth",
            "access_token": res["access_token"],
            "refresh_token": res["refresh_token"],
            "expires_at": self._clock() + _expires_in(res.get("expires_in")),
        }
        self._token = tok
        self._loaded = True
        await self.store.save(tok)

    async def refresh(self) -> None:
        async with self._lock:
            await self._load()
            if not self._token or not self._token.get("refresh_token"):
                raise AuthError("no refresh token; run the OAuth login")
            await self._token_request({"refresh_token": self._token["refresh_token"]})

    async def access_token(self, *, force_refresh: bool = False, failed_token: str | None = None) -> str:
        async with self._lock:
            await self._load()
            if not isinstance(self._token, dict) or not self._token.get("access_token"):
                raise AuthError("not logged in; run the OAuth login")
            cur = str(self._token["access_token"])
            try:
                exp = float(self._token.get("expires_at", 0))
            except (TypeError, ValueError, OverflowError):
                exp = 0.0
            stale = not math.isfinite(exp) or self._clock() >= exp - REFRESH_MARGIN_S
            if failed_token is not None and cur != failed_token and not stale:
                return cur
            if force_refresh or stale:
                rtok = self._token.get("refresh_token")
                if not isinstance(rtok, str) or not rtok:
                    raise AuthError("no refresh token; run the OAuth login")
                await self._token_request({"refresh_token": rtok})
            return str(self._token["access_token"])

    async def close(self) -> None:
        await self.close_session()

    def __repr__(self) -> str:
        return f"OAuthClient(region={self.endpoints.region!r}, has_token={self.has_token})"


class OAuthApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"
    path_devices = "/v2/home/device_list_page"
    page_size = 200

    def __init__(self, auth: OAuthClient) -> None:
        self.auth = auth
        self._base_headers = {
            "Content-Type": "application/json",
            "User-Agent": f"ha_xiaomi_home/0.5.0 client/{auth.device_id}",
            "X-Client-BizId": "haapi",
            "X-Client-AppId": auth.client_id,
        }
        self._auth_headers: tuple[str, dict[str, str]] | None = None

    async def close(self) -> None:
        await self.auth.close()

    def _headers_for(self, token: str) -> dict[str, str]:
        cached = self._auth_headers
        if cached is None or cached[0] != token:
            # Xiaomi OAuth wire format omits the space after "Bearer".
            headers = {**self._base_headers, "Authorization": f"Bearer{token}"}
            self._auth_headers = (token, headers)
            return headers
        return cached[1]

    async def _post(self, path: str, payload: dict[str, Any], token: str):
        headers = self._headers_for(token)
        url = self.auth.endpoints.oauth_api_base + path
        async with self.auth.session().post(url, json=payload, headers=headers) as r:
            if r.status == 401:
                return 401, None
            if r.status != 200:
                raise CloudError(f"{path}: HTTP {r.status}", status=r.status)
            return 200, await _json_body(r, path)

    async def _post_raw_bytes(
        self,
        path: str,
        payload: dict[str, Any],
        token: str,
    ) -> tuple[int, bytes | None]:
        headers = self._headers_for(token)
        url = self.auth.endpoints.oauth_api_base + path
        async with self.auth.session().post(url, json=payload, headers=headers) as r:
            if r.status == 401:
                return 401, None
            if r.status != 200:
                raise CloudError(f"{path}: HTTP {r.status}", status=r.status)
            if type(r).__module__.startswith("aiohttp"):
                raw = await read_bounded_response(r, _MAX_RESPONSE_BYTES)
                if raw is None or len(raw) > _MAX_RESPONSE_BYTES:
                    raise CloudError(f"{path}: reply exceeded {_MAX_RESPONSE_BYTES} bytes")
                return 200, raw
            body = await _json_body(r, path)
            try:
                return 200, jsonwire.dumps_bytes(body)
            except (TypeError, ValueError) as e:
                raise CloudError(f"{path}: reply is not JSON") from e

    async def _call_raw_json_bytes(self, path: str, payload: dict[str, Any]) -> bytes | None:
        if (
            "_call" in self.__dict__
            or "_post" in self.__dict__
            or type(self)._call is not OAuthApi._call
            or type(self)._post is not OAuthApi._post
        ):
            return None

        raw = await self._call_with_refresh(
            path,
            lambda tok: self._post_raw_bytes(path, payload, tok),
            self.auth.access_token,
            self._refresh_token,
            rejected_msg="token rejected after refresh",
        )
        return bytes(raw) if isinstance(raw, (bytes, bytearray, memoryview)) else None

    def _refresh_token(self, tok: str) -> Any:
        if isinstance(self.auth, OAuthClient):
            return self.auth.access_token(force_refresh=True, failed_token=tok)
        return self.auth.access_token(force_refresh=True)

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        return await self._call_with_refresh(
            path,
            lambda tok: self._post(path, payload, tok),
            self.auth.access_token,
            self._refresh_token,
            rejected_msg="token rejected after refresh",
        )

    path_central_crt = "/v2/ha/oauth/get_central_crt"

    async def central_cert(self, csr_pem: bytes) -> str | None:
        res = _result(await self._call(self.path_central_crt,
                                       {"csr": base64.b64encode(csr_pem).decode()}), "central_crt")
        cert = res.get("cert") if isinstance(res, dict) else None
        return str(cert) if cert else None

    async def _device_list_pages(self, extra_payload: dict[str, Any] | None = None) -> list[DeviceInfo]:
        out: list[DeviceInfo] = []
        start: str | None = None
        for _ in range(1000):  # hard stop against a looping cursor
            payload: dict[str, Any] = {
                "limit": self.page_size,
                "get_split_device": True,
                "get_third_device": True,
                "dids": [],
            }
            if extra_payload:
                payload.update(extra_payload)
            if start:
                payload["start_did"] = start
            raw_b = await self._call_raw_json_bytes(self.path_devices, payload)
            if raw_b is not None:
                page_devs, has_more, nxt = self.parse_device_list_page_bytes(raw_b, fold=False)
                out.extend(page_devs)
                if not has_more or not nxt or nxt == start:
                    break
                start = nxt
                continue
            res = _result(await self._call(self.path_devices, payload), "device_list")
            for d in device_rows(res, "device_list"):
                dev = parse_device(d)
                if dev:
                    out.append(dev)
            if not isinstance(res, dict):
                break
            nxt = res.get("next_start_did")
            if not res.get("has_more") or not nxt or nxt == start:
                break
            start = nxt
        return out

    async def device_list(self) -> list[DeviceInfo]:
        devs = fold_split_devices(await self._device_list_pages())
        self.register_device_models(devs)
        return devs

    async def devices_by_dids(self, dids: list[str]) -> list[DeviceInfo]:
        wanted = [str(d) for d in dict.fromkeys(dids) if d]
        if not wanted:
            return []
        out: list[DeviceInfo] = []
        for i in range(0, len(wanted), 150):
            chunk = wanted[i : i + 150]
            out.extend(await self._device_list_pages({"dids": chunk}))
        devs = fold_split_devices(out)
        self.register_device_models(devs)
        return devs
