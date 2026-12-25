"""Small client for the XiaoAI ("Mina") speaker cloud: device list, recent conversation
records, pause and text-to-speech.

Mina cloud protocol:

* The Mina hosts take a ``serviceToken`` for the account service id ``micoapi``. It is not the
  ``xiaomiio`` token the MIoT API uses, but it comes from the same account login: the account
  server hands it out for a still-valid ``passToken`` without asking for the password again
  (``/pass/serviceLogin?sid=micoapi``, then the STS ``location`` with a ``clientSign``).
* ``GET api2.mina.mi.com/admin/v2/device_list?master=0`` lists the speakers with their Mina
  ``deviceID``, ``hardware`` (model code such as ``LX06``) and ``miotDID``.
* ``GET userprofile.mina.mi.com/device_profile/v2/conversation?source=dialogu&hardware=..&
  timestamp=..&limit=..`` with a ``deviceId`` cookie returns the latest utterances
  (``data`` is a JSON string with ``records``: ``time`` in ms, ``query``, ``answers``).
* ``POST api2.mina.mi.com/remote/ubus`` (form ``deviceId``, ``method``, ``path``, ``message``)
  runs one speaker command: ``mediaplayer``/``player_play_operation`` ``{"action":"pause"}``
  stops what the speaker is saying, ``mibrain``/``text_to_speech`` ``{"text":..}`` speaks.

Every URL is injectable so tests point the client at a loopback fake. Tokens are held in memory
only, never logged and never shown in ``repr``. Replies are size-capped and type-checked; a bad
reply raises :class:`MinaError`, a rejected session :class:`MinaAuthError`.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
from unihome.net import jsonwire
import logging
import secrets
import string
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

if TYPE_CHECKING:
    import aiohttp

_LOG = logging.getLogger(__name__)

SID = "micoapi"
ACCOUNT_BASE = "https://account.xiaomi.com"
API_BASE = "https://api2.mina.mi.com"
PROFILE_BASE = "https://userprofile.mina.mi.com"
USER_AGENT = ("MiHome/6.0.103 (com.xiaomi.mihome; build:6.0.103.1; iOS 14.4.0) "
              "Alamofire/6.0.103 MICO/iOSApp/appStore/6.0.103")
MAX_REPLY_BYTES = 256 * 1024
MAX_RECORDS = 10
MAX_TEXT = 500
MAX_DEVICES = 64
REQUEST_TIMEOUT_S = 10.0
_JSON_PREFIX = "&&&START&&&"
_ID_ALPHABET = string.ascii_letters + string.digits
_HEADERS = {"User-Agent": USER_AGENT}


class MinaError(Exception):
    """The Mina cloud answered with something unusable (HTTP error, bad JSON, error code)."""

    __slots__ = ()


class MinaAuthError(MinaError):
    """The session was rejected, or there is no account session to get one from."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class MinaToken:
    user_id: str
    service_token: str = field(repr=False)

    def __repr__(self) -> str:      # never show the token
        return f"MinaToken(user_id={self.user_id!r})"


@dataclass(frozen=True, slots=True)
class MinaDevice:
    device_id: str          # Mina deviceID (cookie / ubus target)
    hardware: str           # model code, e.g. LX06
    miot_did: str           # MIoT did, the id UniHome knows the speaker by
    name: str


@dataclass(frozen=True, slots=True)
class Record:
    time_ms: int
    query: str
    answer: str = ""


@dataclass(frozen=True, slots=True)
class AccountSession:
    """What the existing cloud login still holds that can mint a ``micoapi`` token."""

    user_id: str
    pass_token: str = field(repr=False)
    device_id: str = ""

    def __repr__(self) -> str:
        return f"AccountSession(user_id={self.user_id!r})"


async def _read_capped(r: aiohttp.ClientResponse) -> bytes:
    """The body, or at most ``MAX_REPLY_BYTES + 1`` bytes of it (caller checks the size)."""
    buf = bytearray()
    while len(buf) <= MAX_REPLY_BYTES:
        chunk = await r.content.read(MAX_REPLY_BYTES + 1 - len(buf))
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


def _rand_id(n: int) -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(n))


def _strip_prefix(text: str) -> dict[str, Any]:
    text = text.removeprefix(_JSON_PREFIX)
    try:
        v = jsonwire.loads(text)
    except ValueError as e:
        raise MinaAuthError("account server sent non-JSON reply") from e
    if not isinstance(v, dict):
        raise MinaAuthError("account server sent unexpected reply")
    return v


def client_sign(nonce: Any, ssecurity: str) -> str:
    """base64(sha1("nonce=<nonce>&<ssecurity>")), the STS proof for a service token."""
    raw = hashlib.sha1(f"nonce={nonce}&{ssecurity}".encode()).digest()
    return base64.b64encode(raw).decode()


def _is_allowed_sts_host(host: str, base_host: str | None) -> bool:
    h = host.lower().rstrip(".")
    if not h:
        return False
    host_ip_str = h.split("%", 1)[0]
    try:
        raw_ip = ipaddress.ip_address(host_ip_str)
    except ValueError:
        raw_ip = None
    if raw_ip is not None:
        eff_ip = getattr(raw_ip, "ipv4_mapped", None) or raw_ip
        if eff_ip.is_unspecified or eff_ip.is_multicast or eff_ip.is_link_local:
            return False
    if base_host and h == base_host.lower().rstrip("."):
        return True
    return h == "account.xiaomi.com" or h.endswith(".mi.com") or h.endswith(".xiaomi.com")


def _validate_sts_location(loc: str, account_base: str) -> str:
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in loc):
        raise MinaAuthError("account server returned invalid STS location")
    try:
        loc_parts = urlsplit(loc)
        _ = loc_parts.port
        base_parts = urlsplit(account_base)
    except ValueError as exc:
        raise MinaAuthError("account server returned invalid STS location") from exc
    if (
        loc_parts.fragment
        or loc_parts.username is not None
        or loc_parts.password is not None
        or "\\" in loc_parts.netloc
    ):
        raise MinaAuthError("account server returned invalid STS location")
    base_scheme = base_parts.scheme.lower()
    loc_scheme = loc_parts.scheme.lower()
    if base_scheme == "https":
        if loc_scheme != "https" or not loc_parts.hostname:
            raise MinaAuthError("account server returned unsafe STS location")
        if not _is_allowed_sts_host(loc_parts.hostname, base_parts.hostname):
            raise MinaAuthError("account server returned disallowed STS host")
    elif not base_scheme:
        # Preserve relative injectable test fakes (e.g. account_base="/account", location="/sts?d=1")
        # while rejecting scheme-relative ("//evil.example/...") or absolute URLs.
        if loc_scheme or loc_parts.netloc or not loc.startswith("/"):
            raise MinaAuthError("account server returned invalid STS location")
    else:
        # Non-https injectable fakes (e.g. http://127.0.0.1:<port>): allow matching host or Xiaomi domains.
        if loc_scheme not in ("http", "https") or not loc_parts.hostname:
            raise MinaAuthError("account server returned unsafe STS location")
        if not _is_allowed_sts_host(loc_parts.hostname, base_parts.hostname):
            raise MinaAuthError("account server returned disallowed STS host")
    return loc


class PassTokenExchange:
    """Mint a ``micoapi`` token from the existing account session (no password, no new login).

    ``source`` returns the :class:`AccountSession` of the cloud login UniHome already has, or
    ``None`` when that login holds no ``passToken`` (OAuth-only logins). The minted token is
    cached in memory until :meth:`token` is called with ``refresh=True``.
    """

    __slots__ = ("_device_id", "_http", "_lock", "_source", "_token", "account_base")

    def __init__(self, session: aiohttp.ClientSession,
                 source: Callable[[], Awaitable[AccountSession | None]], *,
                 account_base: str = ACCOUNT_BASE) -> None:
        self._http = session
        self._source = source
        self.account_base = account_base.rstrip("/")
        self._token: MinaToken | None = None
        self._lock = asyncio.Lock()
        self._device_id = _rand_id(16).upper()

    def __repr__(self) -> str:
        return f"PassTokenExchange(cached={self._token is not None})"

    async def available(self) -> bool:
        """True when the cloud login can mint a token (local check, no network)."""
        if self._token is not None:
            return True
        acc = await self._source()
        return acc is not None and bool(acc.pass_token) and bool(acc.user_id)

    async def token(self, *, refresh: bool = False, failed_token: MinaToken | None = None) -> MinaToken:
        async with self._lock:
            if self._token is not None:
                if not refresh:
                    return self._token
                if failed_token is not None and self._token is not failed_token:
                    return self._token
            self._token = None
            if refresh:
                inv = getattr(self._source, "invalidate", None)
                if callable(inv):
                    inv()
            acc = await self._source()
            if acc is None or not acc.pass_token or not acc.user_id:
                raise MinaAuthError("the cloud login holds no session XiaoAI can use")
            self._token = await self._mint(acc)
            return self._token

    async def _mint(self, acc: AccountSession) -> MinaToken:
        import aiohttp

        cookies = {"userId": acc.user_id, "passToken": acc.pass_token,
                   "deviceId": acc.device_id or self._device_id, "sdkVersion": "3.9"}
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)
        try:
            async with self._http.get(f"{self.account_base}/pass/serviceLogin",
                                      params={"sid": SID, "_json": "true"}, cookies=cookies,
                                      headers=_HEADERS, timeout=timeout,
                                      allow_redirects=False) as r:
                if r.status != 200:
                    raise MinaAuthError(f"account server HTTP {r.status}")
                raw = await _read_capped(r)
                if len(raw) > MAX_REPLY_BYTES:
                    raise MinaAuthError("account server reply too large")
                body = _strip_prefix(raw.decode("utf-8", "replace"))
            loc, nonce, ssec = body.get("location"), body.get("nonce"), body.get("ssecurity")
            bcode = body.get("code")
            if isinstance(bcode, bool) or bcode != 0 or not isinstance(loc, str) or not loc \
                    or nonce is None or not isinstance(ssec, str) or not ssec:
                raise MinaAuthError("account session expired; log in to the cloud again")
            loc = _validate_sts_location(loc, self.account_base)
            sep = "&" if "?" in loc else "?"
            url = f"{loc}{sep}clientSign={quote(client_sign(nonce, ssec), safe='')}"
            async with self._http.get(url, headers=_HEADERS, timeout=timeout,
                                      allow_redirects=False) as r:
                if r.status not in (200, 302, 303):
                    raise MinaAuthError(f"account server STS HTTP {r.status}")
                st = r.cookies.get("serviceToken")
                if st is None or not st.value:
                    raise MinaAuthError("account server returned no XiaoAI session")
                service_token = st.value
        except (aiohttp.ClientError, TimeoutError) as e:
            raise MinaError(f"account server unreachable: {type(e).__name__}") from e
        uid = str(body.get("userId") or acc.user_id)
        return MinaToken(user_id=uid, service_token=service_token)


class MinaClient:
    """Authenticated Mina calls. ``tokens`` is a :class:`PassTokenExchange` (or a fake with the
    same ``token(refresh=)`` / ``available()``). One re-mint is tried on a rejected session."""

    def __init__(self, session: aiohttp.ClientSession, tokens: Any, *,
                 api_base: str = API_BASE, profile_base: str = PROFILE_BASE,
                 clock: Callable[[], float] = time.time) -> None:
        self._http = session
        self.tokens = tokens
        self.api_base = api_base.rstrip("/")
        self.profile_base = profile_base.rstrip("/")
        self._clock = clock

    def __repr__(self) -> str:
        return f"MinaClient(api={self.api_base!r})"

    async def available(self) -> bool:
        return bool(await self.tokens.available())

    async def _request(self, method: str, url: str, *, params: dict[str, str] | None = None,
                       data: dict[str, str] | None = None,
                       cookies: dict[str, str] | None = None) -> dict[str, Any]:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)
        prev_tok: MinaToken | None = None
        for attempt in (0, 1):
            if attempt == 1 and isinstance(self.tokens, PassTokenExchange):
                tok = await self.tokens.token(refresh=True, failed_token=prev_tok)
            else:
                tok = await self.tokens.token(refresh=attempt == 1)
            prev_tok = tok
            jar = {"userId": tok.user_id, "serviceToken": tok.service_token, **(cookies or {})}
            try:
                async with self._http.request(
                        method, url, params=params, data=data, cookies=jar,
                        headers=_HEADERS,
                        timeout=timeout,
                        allow_redirects=False) as r:
                    status = r.status
                    raw = await _read_capped(r)
            except (aiohttp.ClientError, TimeoutError) as e:
                raise MinaError(f"XiaoAI cloud unreachable: {type(e).__name__}") from e
            if status in (401, 403):
                if attempt == 0:
                    continue
                raise MinaAuthError(f"XiaoAI cloud rejected the session (HTTP {status})")
            if status != 200:
                raise MinaError(f"XiaoAI cloud HTTP {status}")
            if len(raw) > MAX_REPLY_BYTES:
                raise MinaError("XiaoAI cloud reply too large")
            try:
                body = jsonwire.loads(raw.decode("utf-8", "replace"))
            except ValueError as e:
                raise MinaError("XiaoAI cloud sent non-JSON reply") from e
            if not isinstance(body, dict):
                raise MinaError("XiaoAI cloud sent unexpected reply")
            code = body.get("code")
            if isinstance(code, bool) or code != 0:
                msg = str(body.get("message") or "")[:80]
                if "auth" in msg.lower() or (not isinstance(code, bool) and str(code) == "401"):
                    if attempt == 0:
                        continue
                    raise MinaAuthError("XiaoAI cloud rejected the session")
                raise MinaError(f"XiaoAI cloud code {code}")
            return body
        raise MinaAuthError("XiaoAI cloud rejected the session")  # pragma: no cover

    async def device_list(self) -> list[MinaDevice]:
        body = await self._request("GET", f"{self.api_base}/admin/v2/device_list",
                                   params={"master": "0", "requestId": "app_ios_" + _rand_id(30)})
        rows = body.get("data")
        if not isinstance(rows, list):
            raise MinaError("device list: unexpected reply")
        out: list[MinaDevice] = []
        for row in rows[:MAX_DEVICES]:
            if not isinstance(row, dict):
                continue
            dev_id, hw = row.get("deviceID"), row.get("hardware")
            if not isinstance(dev_id, str) or not dev_id or not isinstance(hw, str) or not hw:
                continue
            name = row.get("alias") or row.get("name") or hw
            out.append(MinaDevice(device_id=dev_id[:64], hardware=hw[:32],
                                  miot_did=str(row.get("miotDID") or "")[:64],
                                  name=str(name)[:64]))
        return out

    async def conversations(self, dev: MinaDevice, *, limit: int = 2) -> list[Record]:
        """Latest records of one speaker, oldest first."""
        limit = max(1, min(int(limit), MAX_RECORDS))
        body = await self._request(
            "GET", f"{self.profile_base}/device_profile/v2/conversation",
            params={"source": "dialogu", "hardware": dev.hardware,
                    "timestamp": str(int(self._clock() * 1000)), "limit": str(limit)},
            cookies={"deviceId": dev.device_id})
        return parse_records(body.get("data"))[-limit:]

    async def ubus(self, dev: MinaDevice, method: str, path: str,
                   message: dict[str, Any]) -> bool:
        body = await self._request("POST", f"{self.api_base}/remote/ubus", data={
            "deviceId": dev.device_id, "method": method, "path": path,
            "message": jsonwire.dumps_compact(message, ensure_ascii=False),
            "requestId": "app_ios_" + _rand_id(30)})
        inner = _as_dict(body.get("data"))
        if inner is not None:
            code = inner.get("code", 0)
            if isinstance(code, bool) or code != 0:
                return False
            info = _as_dict(inner.get("info"))
            if info is not None:
                icode = info.get("code", 0)
                if isinstance(icode, bool) or icode != 0:
                    return False
        return True

    async def pause(self, dev: MinaDevice) -> bool:
        return await self.ubus(dev, "player_play_operation", "mediaplayer",
                               {"action": "pause", "media": "app_ios"})

    async def tts(self, dev: MinaDevice, text: str) -> bool:
        return await self.ubus(dev, "text_to_speech", "mibrain", {"text": text[:MAX_TEXT]})

    async def nlp_execute(self, dev: MinaDevice, text: str, *, silent: bool = False) -> bool:
        """Execute a natural-language text command on the speaker via MiNA ``mibrain/ai_service``."""
        return await self.ubus(
            dev,
            "ai_service",
            "mibrain",
            {"tts": 0 if silent else 1, "nlp": 1, "nlp_text": text[:MAX_TEXT]},
        )

    async def set_loop(self, dev: MinaDevice, loop_type: int) -> bool:
        """Set playback loop mode via MiNA ``mediaplayer/player_set_loop`` (0=single, 1=all, 3=shuffle)."""
        return await self.ubus(dev, "player_set_loop", "mediaplayer", {"media": "common", "type": int(loop_type)})


def _as_dict(v: Any) -> dict[str, Any] | None:
    if isinstance(v, str):
        try:
            v = jsonwire.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def _answer_text(answers: Any) -> str:
    if not isinstance(answers, list):
        return ""
    for a in answers:
        if isinstance(a, dict):
            tts = a.get("tts")
            if isinstance(tts, dict) and isinstance(tts.get("text"), str):
                return tts["text"][:MAX_TEXT]
    return ""


def parse_records(data: Any) -> list[Record]:
    """``data`` of a conversation reply (a JSON string or an object) -> records, oldest first.
    Rows without an int time or a string query are skipped; text is capped."""
    if isinstance(data, str):
        if len(data) > MAX_REPLY_BYTES:
            raise MinaError("conversation reply too large")
        try:
            data = jsonwire.loads(data)
        except ValueError as e:
            raise MinaError("conversation reply is not JSON") from e
    if data is None:
        return []
    if not isinstance(data, dict):
        raise MinaError("conversation reply: unexpected data")
    rows = data.get("records")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise MinaError("conversation reply: unexpected records")
    out: list[Record] = []
    for row in rows[:MAX_RECORDS * 5]:
        if not isinstance(row, dict):
            continue
        t, q = row.get("time"), row.get("query")
        if type(t) is not int or not isinstance(q, str):
            continue
        out.append(Record(time_ms=t, query=q[:MAX_TEXT], answer=_answer_text(row.get("answers"))))
    out.sort(key=lambda r: r.time_ms)
    return out


__all__ = [
    "AccountSession", "MinaAuthError", "MinaClient", "MinaDevice", "MinaError", "MinaToken",
    "PassTokenExchange", "Record", "client_sign", "parse_records",
]
