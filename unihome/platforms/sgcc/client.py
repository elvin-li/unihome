"""Pure-HTTP 95598 client and response parsers (no browser required)."""

from __future__ import annotations



from collections.abc import Callable
import datetime as dt
import hashlib
import http.cookiejar
import json
from pathlib import Path
import random
import sys
import threading
import time
from typing import Any, NamedTuple
import urllib.error
import urllib.parse
import urllib.request

from unihome.core.values import safe_float

from .store import atomic_write_json

BASE_API = "https://www.95598.cn/api"
KEY_API = "/oauth2/outer/c02/f02"
AUTHORIZE_API = "/oauth2/oauth/authorize"
WEB_TOKEN_API = "/oauth2/outer/getWebToken"
LOGIN_API = "/osg-web0004/open/c44/f06"

ACCOUNTS_API = "/osg-open-uc0001/member/c9/f02"
BALANCE_API = "/osg-open-bc0001/member/c05/f01"
MONTH_BILL_API = "/osg-open-bc0001/member/c01/f02"
LADDER_API = "/osg-open-bc0001/member/c04/f03"
DAILY_API = "/osg-web0004/member/c24/f01"

AUTH_APIS = (ACCOUNTS_API, BALANCE_API, MONTH_BILL_API, LADDER_API, DAILY_API)

APP_KEY = "0329843199564c55809c77959792b558"
APP_SECRET = "4c1974786ee54d3bb4fb82c1ec5cd1a8"
SERVER_PUBLIC_KEY = (
    "04461932EDC916BFEF2EA324056296214E8281FDF9F962C82E28D59C7B98BB5ED"
    "479801B8AB8F86E933B73A136A431D40E0FF769A7209E63E67C8B9326F277A058"
)
TOKEN_STATE = "464606a4-184c-4beb-b442-2ab7761d0796"
USC_INFO = {"member": "0902", "devciceIp": "", "devciceId": "", "tenant": "state_grid"}
JSON_TYPE = "application/json;charset=UTF-8"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.8078.4 Safari/537.36"
)

BEARER_SAFETY_S = 300
GAP_RANGE_S = (0.3, 0.6)
TOKEN_REUSE_S = 14 * 86400
OK_CODES = ("1", "0000", "000000")
CAPTCHA_CODES = ("RK1003", "RK007", "RK008")

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, str]]


class _Session(NamedTuple):
    key_code: str
    public_key: str
    token: str
    access_token: str


class ApiError(RuntimeError):
    """95598 API failure without sensitive fields."""

    __slots__ = ("code",)

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class ApiRateLimited(ApiError):
    """RK001 / 11401 rate limit."""

    __slots__ = ()


class ApiAuthError(ApiError):
    """Invalid credentials."""

    __slots__ = ()


class ApiNeedsHuman(ApiError):
    """Interactive verification requested by server."""

    __slots__ = ()


class ApiSessionDead(ApiError):
    """Session expired."""

    __slots__ = ()


def _smcrypto() -> Any:
    mod = globals().get("smcrypto")
    if mod is None:
        from . import smcrypto as mod
        globals()["smcrypto"] = mod
    return mod


def __getattr__(name: str) -> Any:
    if name == "smcrypto":
        return _smcrypto()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def normalize_ym(value: Any) -> str:
    text = str(value or "").strip().replace("/", "-")
    if len(text) == 6 and text.isdigit():
        return f"{text[:4]}-{text[4:]}"
    if len(text) >= 7:
        return text[:7]
    return text


def _nonneg(value: Any) -> float:
    v = safe_float(value, default=0.0)
    return 0.0 if v is None or v < 0 else v


def ymd(day: Any) -> str:
    text = str(day or "").strip().replace("/", "-")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return ""


def parse_daily_rows(raw_rows: Any) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for raw in raw_rows or ():
        if not isinstance(raw, dict):
            continue
        date = ymd(raw.get("day"))
        total = safe_float(raw.get("dayElePq"))
        if not date or total is None:
            continue
        src = raw
        ml = raw.get("meterList")
        if raw.get("thisVPq") in (None, "") and isinstance(ml, list) and ml and isinstance(ml[0], dict):
            src = ml[0]
        row_out: dict[str, Any] = {
            "date": date,
            "total_usage": 0.0 if total < 0 else total,
            "valley_usage": _nonneg(src.get("thisVPq")),
            "flat_usage": _nonneg(src.get("thisNPq")),
            "peak_usage": _nonneg(src.get("thisPPq")),
            "tip_usage": _nonneg(src.get("thisTPq")),
        }
        raw_cost = safe_float(src.get("dayEleCost") if src.get("dayEleCost") not in (None, "") else src.get("charge"))
        if raw_cost is not None and raw_cost >= 0:
            row_out["charge"] = round(raw_cost, 4)
        by_date[date] = row_out
    return [by_date[d] for d in sorted(by_date)]


def parse_month_rows(raw_rows: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in raw_rows or ():
        if not isinstance(raw, dict):
            continue
        month = normalize_ym(raw.get("month"))
        if len(month) != 7:
            continue
        out.append({
            "month": month,
            "total_usage": safe_float(raw.get("monthEleNum")),
            "total_charge": safe_float(raw.get("monthEleCost")),
            "begin_date": raw.get("begDate"),
            "end_date": raw.get("endDate"),
            "meter_read_time": raw.get("mrDate"),
        })
    out.sort(key=lambda m: m["month"])
    return out


def parse_balance(raw: Any, user_id: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "as_of": raw.get("amtTime") or raw.get("date"),
        "amount_due": safe_float(raw.get("sumMoney")),
        "user_id": str(user_id),
        "prepay_balance": safe_float(raw.get("prepayBal")),
        "month_estimate": safe_float(raw.get("estiAmt")),
        "history_owe": safe_float(raw.get("historyOwe")),
        "penalty": safe_float(raw.get("penalty")),
        "last_bill_usage": safe_float(raw.get("totalPq")),
    }


def parse_account_meta(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "user_id": str(raw.get("consNo_dst") or ""),
        "sort_code": str(raw.get("consSortCode") or ""),
        "elec_type": str(raw.get("elecTypeCode") or ""),
        "province": str(raw.get("proNo") or raw.get("provinceId") or ""),
        "org_name": str(raw.get("orgName") or ""),
    }


def password_digest(password: str) -> str:
    return hashlib.md5(password.encode("utf-8")).hexdigest().upper()


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _end_of_day_ts(now: float | None = None) -> float:
    tz = dt.timezone(dt.timedelta(hours=8))
    t = dt.datetime.fromtimestamp(now if now is not None else time.time(), tz)
    return t.replace(hour=23, minute=59, second=59, microsecond=0).timestamp()


def payload_of(plain: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(plain, dict):
        return {}
    data = plain.get("data")
    if isinstance(data, dict):
        biz = data.get("bizrt")
        return biz if isinstance(biz, dict) else data
    return plain


def srvrt_of(plain: dict[str, Any]) -> dict[str, Any]:
    data = plain.get("data") if isinstance(plain, dict) else None
    srv = data.get("srvrt") if isinstance(data, dict) else None
    return srv if isinstance(srv, dict) else {}


def message_of(plain: dict[str, Any]) -> str:
    srv = srvrt_of(plain)
    return str(srv.get("resultMessage") or plain.get("message") or "")[:80]


def decrypt_response(plain: dict[str, Any], key: str) -> dict[str, Any]:
    if not isinstance(plain, dict):
        return {}
    blob = plain.get("encryptData")
    if not blob and isinstance(plain.get("data"), str):
        blob = plain["data"]
    if blob and key:
        try:
            inner = json.loads(_smcrypto().sm4_decrypt_b64(str(blob), key))
            if isinstance(inner, dict):
                return inner
        except Exception:
            pass
    return plain


def classify_login_failure(plain: dict[str, Any]) -> ApiError:
    code = str(plain.get("code") or "")
    srv = srvrt_of(plain)
    text = message_of(plain)
    result_code = str(srv.get("resultCode") or "")
    if code in ("11401", "RK001") or "RK001" in text:
        return ApiRateLimited(f"RK001 daily limit reached: {text}", code)
    if code in CAPTCHA_CODES or any(tok in text for tok in CAPTCHA_CODES):
        tag = code if code in CAPTCHA_CODES else next((tok for tok in CAPTCHA_CODES if tok in text), "RK1003")
        return ApiNeedsHuman(
            f"human verification required ({tag}): 95598 requested graphic/slider verification (not a network timeout); "
            "log in on www.95598.cn in your browser and import session",
            tag,
        )
    if result_code == "4006" or any(
        tok in text
        for tok in ("新设备", "短信", "验证码", "滑块", "图形", "风险", "风控", "锁定", "冻结", "账号安全", "账号异常")
    ):
        return ApiNeedsHuman(f"verification required: {text}", code or result_code)
    if result_code in ("0100", "0101") or any(
        tok in text
        for tok in ("密码错误", "密码不正确", "密码有误", "密码无效", "账号或密码", "用户名或密码", "账号不存在", "未注册")
    ):
        return ApiAuthError(f"invalid account or password: {text}", code or result_code)
    if not plain:
        return ApiError("empty response from 95598", "cannot_connect")
    return ApiError(f"login incomplete: code={code} {text}", code)


def clear_bad_password_cache(state_path: Path | str) -> bool:
    """Clear any persisted ``badDigestMark`` in *state_path* so saved password changes can retry."""
    target = Path(state_path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not data.get("badDigestMark"):
        return False
    data["badDigestMark"] = ""
    atomic_write_json(target, data, indent=None, separators=(",", ":"))
    return True


def parse_imported_session(
    raw_session: str = "",
    *,
    token: str = "",
    key_code: str = "",
    public_key: str = "",
    account: str = "",
) -> dict[str, Any]:
    """Parse browser-exported 95598 session credentials into normalized fields."""
    tok = str(token or "").strip()
    kcode = str(key_code or "").strip()
    pubkey = str(public_key or "").strip()
    acct = str(account or "").strip()
    access_tok = ""
    bearer_deadline = 0.0
    user_info: dict[str, Any] = {}

    raw = str(raw_session or "").strip()
    if raw:
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
            except ValueError as err:
                raise ValueError("SGCC session requires both token and keyCode (keyCode >= 16 chars)") from err
            if not isinstance(parsed, dict):
                raise ValueError("SGCC session requires both token and keyCode (keyCode >= 16 chars)")
            tok = str(parsed.get("token") or parsed.get("rsi") or tok).strip()
            kcode = str(parsed.get("keyCode") or parsed.get("key_code") or kcode).strip()
            pubkey = str(parsed.get("publicKey") or parsed.get("public_key") or pubkey).strip()
            access_tok = str(parsed.get("accessToken") or parsed.get("access_token") or "").strip()
            try:
                bearer_deadline = float(parsed.get("bearerDeadline") or parsed.get("bearer_deadline") or 0.0)
            except (TypeError, ValueError):
                bearer_deadline = 0.0
            raw_info = parsed.get("userInfo") if "userInfo" in parsed else parsed.get("user_info")
            if isinstance(raw_info, dict):
                user_info = dict(raw_info)
            acct = str(
                acct
                or parsed.get("account")
                or parsed.get("loginAccount")
                or user_info.get("loginAccount")
                or ""
            ).strip()
        elif ";" in raw and "=" in raw:
            kv: dict[str, str] = {}
            for seg in raw.split(";"):
                if "=" in seg:
                    k, v = seg.split("=", 1)
                    kv[k.strip()] = v.strip()
            tok = str(kv.get("token") or kv.get("rsi") or tok).strip()
            kcode = str(kv.get("keyCode") or kv.get("key_code") or kcode).strip()
            pubkey = str(kv.get("publicKey") or kv.get("public_key") or pubkey).strip()
            acct = str(acct or kv.get("account") or kv.get("loginAccount") or "").strip()
        elif ":" in raw:
            left, right = raw.split(":", 1)
            tok = tok or left.strip()
            kcode = kcode or right.strip()
        else:
            parts = raw.split()
            if len(parts) >= 2:
                tok = tok or parts[0].strip()
                kcode = kcode or parts[1].strip()

    if len(tok) < 8 or len(kcode) < 16:
        raise ValueError("SGCC session requires both token and keyCode (keyCode >= 16 chars)")

    return {
        "token": tok,
        "key_code": kcode,
        "public_key": pubkey,
        "account": acct,
        "access_token": access_tok,
        "bearer_deadline": bearer_deadline,
        "user_info": user_info,
    }


def import_session_state(
    state_path: Path | str,
    *,
    account: str = "",
    raw_session: str = "",
    token: str = "",
    key_code: str = "",
    public_key: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Validate and persist a browser-verified 95598 session into *state_path*."""
    parsed = parse_imported_session(
        raw_session,
        token=token,
        key_code=key_code,
        public_key=public_key,
        account=account,
    )
    target = Path(state_path)
    existing: dict[str, Any] = {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded
    except (OSError, ValueError):
        pass

    ts = float(time.time() if now is None else now)
    eff_account = str(account or parsed["account"] or existing.get("account") or "").strip()
    eff_pubkey = str(parsed["public_key"] or existing.get("publicKey") or SERVER_PUBLIC_KEY).strip()
    eff_info = parsed["user_info"] or (existing.get("userInfo") if isinstance(existing.get("userInfo"), dict) else {})
    data = {
        "account": eff_account,
        "keyCode": parsed["key_code"],
        "publicKey": eff_pubkey or SERVER_PUBLIC_KEY,
        "token": parsed["token"],
        "userInfo": eff_info,
        "accessToken": parsed["access_token"],
        "bearerDeadline": float(parsed["bearer_deadline"] or 0.0),
        "cooldownUntil": 0.0,
        "badDigestMark": "",
        "tokenAt": ts,
        "savedAt": int(ts),
    }
    atomic_write_json(target, data, indent=None, separators=(",", ":"))
    return {"imported": True, "has_session": True, "token_at": ts}


def has_reusable_session(
    state_path: Path | str,
    *,
    account: str = "",
    now: float | None = None,
) -> bool:
    """Return True if *state_path* contains a reusable imported/persisted 95598 session."""
    target = Path(state_path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    tok = str(data.get("token") or "").strip()
    kcode = str(data.get("keyCode") or "").strip()
    if len(tok) < 8 or len(kcode) < 16:
        return False
    saved_acct = str(data.get("account") or "").strip()
    want_acct = str(account or "").strip()
    if want_acct and saved_acct and saved_acct != want_acct:
        return False
    try:
        token_at = float(data.get("tokenAt") or 0.0)
    except (TypeError, ValueError):
        token_at = 0.0
    ts = float(time.time() if now is None else now)
    return not token_at or (ts - token_at) < TOKEN_REUSE_S


def session_dead(plain: dict[str, Any]) -> bool:
    code = str(plain.get("code") or "")
    return code in ("-200", "-201") or "登录状态已失效" in message_of(plain)


def is_ok(plain: dict[str, Any]) -> bool:
    return str(plain.get("code") or "") in OK_CODES


class _LockedCookieJar(http.cookiejar.CookieJar):
    def __init__(self) -> None:
        super().__init__()
        self._thread_lock = threading.RLock()

    def add_cookie_header(self, request: Any) -> None:
        with self._thread_lock:
            super().add_cookie_header(request)

    def extract_cookies(self, response: Any, request: Any) -> None:
        with self._thread_lock:
            super().extract_cookies(response, request)

    def set_cookie(self, cookie: Any) -> None:
        with self._thread_lock:
            super().set_cookie(cookie)


def urllib_transport_factory() -> Transport:
    jar = _LockedCookieJar()
    local = threading.local()

    def opener() -> urllib.request.OpenerDirector:
        op = getattr(local, "opener", None)
        if op is None:
            op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            local.opener = op
        return op

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, str]:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with opener().open(req, timeout=30) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8", "replace")
            finally:
                exc.close()
        except Exception as exc:
            return 0, type(exc).__name__

    def close() -> None:
        with jar._thread_lock:
            jar.clear()
        op = getattr(local, "opener", None)
        if op is not None:
            close_fn = getattr(op, "close", None)
            if callable(close_fn):
                close_fn()
            local.opener = None

    transport.close = close  # type: ignore[attr-defined]
    return transport


class SGCCApi:
    """State Grid web session client supporting SM2/SM3/SM4 handshake and queries."""
    __slots__ = (
        "_auth_lock",
        "_clock",
        "_digest",
        "_fatal_login",
        "_gap_range",
        "_log",
        "_login_gate",
        "_next_send",
        "_pace_clock",
        "_saved_state",
        "_send_lock",
        "_sleep",
        "_state_path",
        "_transport",
        "access_token",
        "account",
        "bad_digest_mark",
        "bearer_deadline",
        "cooldown_until",
        "key_code",
        "logins",
        "public_key",
        "requests_sent",
        "token",
        "token_at",
        "user_info",
    )
    def __init__(
        self,
        account: str,
        password: str,
        *,
        transport: Transport | None = None,
        state_path: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        log: Callable[[str], None] | None = None,
        login_gate: Callable[[], None] | None = None,
        gap_range: tuple[float, float] = GAP_RANGE_S,
    ) -> None:
        self.account = str(account or "").strip()
        self._digest = password_digest(password) if password else ""
        self._transport = transport or urllib_transport_factory()
        self._state_path = Path(state_path) if state_path else Path(".sgcc_api_session")
        self._sleep = sleep
        self._clock = clock
        # request pacing runs on the monotonic clock: a wall-clock step back must not
        # turn the next gap into a sleep of the same length
        self._pace_clock: Callable[[], float] = time.monotonic
        self._log = log or (lambda _m: None)
        self.key_code = ""
        self.public_key = SERVER_PUBLIC_KEY
        self.token = ""
        self.user_info: dict[str, Any] = {}
        self.access_token = ""
        self.bearer_deadline = 0.0
        self.cooldown_until = 0.0
        self.requests_sent = 0
        self.logins = 0
        self.bad_digest_mark = ""
        self._login_gate = login_gate
        self._auth_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._next_send = 0.0
        lo, hi = float(gap_range[0]), float(gap_range[1])
        self._gap_range = (max(0.0, lo), max(0.0, lo, hi))
        self._fatal_login: ApiError | None = None
        self.token_at = 0.0
        self._saved_state: tuple[Any, ...] | None = None

    def _state_tuple(self) -> tuple[Any, ...]:
        return (
            self.account,
            self.key_code,
            self.public_key,
            self.token,
            dict(self.user_info),
            self.access_token,
            self.bearer_deadline,
            self.cooldown_until,
            self.bad_digest_mark,
            self.token_at,
        )
    def _digest_mark(self) -> str:
        return hashlib.sha256(self._digest.encode("utf-8")).hexdigest() if self._digest else ""
    def load_state(self) -> None:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        saved_acct = str(data.get("account") or "")
        if saved_acct and self.account and saved_acct != self.account:
            return
        self.key_code = str(data.get("keyCode") or "")
        self.public_key = str(data.get("publicKey") or "") or SERVER_PUBLIC_KEY
        self.token = str(data.get("token") or "")
        info = data.get("userInfo")
        self.user_info = info if isinstance(info, dict) else {}
        self.access_token = str(data.get("accessToken") or "")
        for attr, key in (
            ("bearer_deadline", "bearerDeadline"),
            ("cooldown_until", "cooldownUntil"),
            ("token_at", "tokenAt"),
        ):
            try:
                setattr(self, attr, float(data.get(key) or 0))
            except (TypeError, ValueError):
                setattr(self, attr, 0.0)
        self.bad_digest_mark = str(data.get("badDigestMark") or "")
        self._saved_state = self._state_tuple()
    def save_state(self) -> None:
        state = self._state_tuple()
        if state == self._saved_state:
            return
        data = {
            "account": self.account,
            "keyCode": self.key_code,
            "publicKey": self.public_key,
            "token": self.token,
            "userInfo": self.user_info,
            "accessToken": self.access_token,
            "bearerDeadline": self.bearer_deadline,
            "cooldownUntil": self.cooldown_until,
            "badDigestMark": self.bad_digest_mark,
            "tokenAt": self.token_at,
            "savedAt": int(self._clock()),
        }
        atomic_write_json(self._state_path, data, indent=None, separators=(",", ":"))
        self._saved_state = state
    def close(self) -> None:
        """Release any underlying HTTP transport resources (cookies/opener)."""
        close_fn = getattr(self._transport, "close", None)
        if callable(close_fn):
            close_fn()
        sm = globals().get("smcrypto") or sys.modules.get(f"{__package__}.smcrypto")
        if sm is not None:
            sm.clear_g_table()
    def __enter__(self) -> SGCCApi:
        return self
    def __exit__(self, *_exc: Any) -> None:
        self.close()
    def in_cooldown(self) -> bool:
        return self.cooldown_until > self._clock()
    def _snapshot(self) -> _Session:
        with self._auth_lock:
            return _Session(self.key_code, self.public_key, self.token, self.access_token)
    def _headers(self, api: str, ts: int, snap: _Session, with_key: bool = True) -> dict[str, str]:
        headers = {
            "Accept": JSON_TYPE,
            "Content-Type": JSON_TYPE,
            "version": "1.0",
            "source": "0901",
            "timestamp": str(ts),
            "wsgwType": "web",
            "appKey": APP_KEY,
            "User-Agent": USER_AGENT,
        }
        if with_key:
            headers["keyCode"] = snap.key_code
        if api in AUTH_APIS and snap.access_token:
            headers["Authorization"] = "Bearer " + snap.access_token[: len(snap.access_token) // 2]
            headers["t"] = snap.token[: len(snap.token) // 2]
        return headers
    def _send(self, api: str, body: bytes, headers: dict[str, str]) -> dict[str, Any]:
        with self._send_lock:
            now = self._pace_clock()
            start = max(now, self._next_send)
            self._next_send = start + random.uniform(*self._gap_range)
            self.requests_sent += 1
        delay = start - self._pace_clock()
        if delay > 0:
            self._sleep(delay)
        status, text = self._transport("POST", BASE_API + api, headers, body)
        if not text or not text.lstrip().startswith("{"):
            raise ApiError(f"{api} non-JSON response (HTTP {status})", "cannot_connect")
        try:
            plain = json.loads(text)
        except ValueError as err:
            raise ApiError(f"{api} invalid JSON", "bad_json") from err
        return plain if isinstance(plain, dict) else {}
    def _envelope(self, payload: Any, ts: int, wrap: bool, snap: _Session) -> dict[str, str]:
        inner = payload if not wrap else {
            "_access_token": snap.access_token[len(snap.access_token) // 2 :] if snap.access_token else "",
            "_t": snap.token[len(snap.token) // 2 :] if snap.token else "",
            "_data": payload,
            "_s": ts,
        }
        sm = _smcrypto()
        try:
            cipher = sm.sm4_encrypt_b64(_dump(inner), snap.key_code)
            skey = sm.sm2_encrypt_site(snap.key_code, snap.public_key)
        except ValueError as err:
            raise ApiError(f"envelope build failed: {err}", "bad_protocol") from err
        return {"data": cipher + sm.sm3_hex(cipher + str(ts)), "skey": skey, "timestamp": str(ts)}
    def _post(self, api: str, payload: Any, ts: int = 0, wrap: bool = True, snap: _Session | None = None) -> dict[str, Any]:
        ts = ts or int(self._clock() * 1000)
        snap = snap or self._snapshot()
        body = _dump(self._envelope(payload, ts, wrap, snap)).encode("utf-8")
        plain = self._send(api, body, self._headers(api, ts, snap))
        return decrypt_response(plain, snap.key_code)
    def handshake(self) -> None:
        sm = _smcrypto()
        local_key = sm.random_key(32)
        ts = int(self._clock() * 1000)
        cipher = sm.sm4_encrypt_b64(_dump({"client_id": APP_KEY, "client_secret": APP_SECRET}), local_key)
        body = {
            "data": cipher + sm.sm3_hex(cipher + str(ts)),
            "skey": sm.sm2_encrypt_site(local_key, SERVER_PUBLIC_KEY),
            "client_id": APP_KEY,
            "timestamp": str(ts),
        }
        headers = self._headers(KEY_API, ts, self._snapshot(), with_key=False)
        plain = self._send(KEY_API, _dump(body).encode("utf-8"), headers)
        biz = payload_of(decrypt_response(plain, local_key))
        self.key_code = str(biz.get("keyCode") or "")
        self.public_key = str(biz.get("publicKey") or "") or SERVER_PUBLIC_KEY
        if not self.key_code:
            raise ApiError(f"handshake failed: code={plain.get('code')}", str(plain.get("code") or ""))
    def _login_body(self) -> dict[str, Any]:
        return {
            "params": {
                "uscInfo": dict(USC_INFO),
                "quInfo": {
                    "optSys": "android",
                    "pushId": "000000",
                    "addressProvince": "110100",
                    "password": self._digest,
                    "addressRegion": "110101",
                    "account": self.account,
                    "addressCity": "330100",
                },
            }
        }
    def login(self) -> None:
        if not self.account or not self._digest:
            raise ApiAuthError("missing account or password", "missing_credentials")
        if self._fatal_login is not None:
            raise self._fatal_login
        if self.bad_digest_mark and self.bad_digest_mark == self._digest_mark():
            raise ApiAuthError("cached bad password; update password first", "bad_password_cached")
        if self.in_cooldown():
            raise ApiRateLimited("RK001 cooldown active until midnight", "RK001")
        try:
            if self._login_gate is not None:
                self._login_gate()
            self.handshake()
            self.logins += 1
            ts = int(self._clock() * 1000)
            plain = self._post(LOGIN_API, self._login_body(), ts)
            biz = payload_of(plain)
            if not biz.get("token"):
                self._fail_login(plain)
        except ApiError as exc:
            if isinstance(exc, (ApiAuthError, ApiNeedsHuman)) and self._fatal_login is None:
                self._fatal_login = exc
            raise
        self.token = str(biz["token"])
        self.token_at = self._clock()
        info = biz.get("userInfo")
        self.user_info = info[0] if isinstance(info, list) and info else (info if isinstance(info, dict) else {})
        self.access_token = ""
        self.bearer_deadline = 0.0
        self.bad_digest_mark = ""
        self.save_state()
    def _fail_login(self, plain: dict[str, Any]) -> None:
        err = classify_login_failure(plain)
        if isinstance(err, (ApiRateLimited, ApiNeedsHuman)):
            self.cooldown_until = _end_of_day_ts(self._clock())
            if isinstance(err, ApiNeedsHuman):
                self._fatal_login = err
        elif isinstance(err, ApiAuthError):
            self.bad_digest_mark = self._digest_mark()
            self._fatal_login = err
        self.save_state()
        raise err
    def ensure_bearer(self) -> bool:
        if self.access_token and self._clock() < self.bearer_deadline:
            return True
        with self._auth_lock:
            if self.access_token and self._clock() < self.bearer_deadline:
                return True
            return self._renew_bearer()
    def _renew_bearer(self) -> bool:
        snap = self._snapshot()
        if not snap.token or not snap.key_code:
            return False
        ts = int(self._clock() * 1000)
        auth, url = self._authorize(snap, ts)
        codes = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("code")
        code = codes[0] if codes else ""
        if not code:
            self._log(f"authorize missing code: {auth.get('code')}")
            return False
        tok = self._post(
            WEB_TOKEN_API,
            {
                "grant_type": "authorization_code",
                "sign": _smcrypto().sm3_hex(APP_KEY + str(ts)),
                "client_secret": APP_SECRET,
                "state": TOKEN_STATE,
                "key_code": snap.key_code,
                "client_id": APP_KEY,
                "timestamp": ts,
                "code": code,
            },
            ts,
            wrap=False,
            snap=snap,
        )
        biz = payload_of(tok)
        self.access_token = str(biz.get("access_token") or "")
        if not self.access_token:
            return False
        try:
            life = int(float(biz.get("expiresIn") or 1800))
        except (TypeError, ValueError):
            life = 1800
        self.bearer_deadline = self._clock() + max(60, life - BEARER_SAFETY_S)
        self.save_state()
        return True
    def _authorize(self, snap: _Session, ts: int) -> tuple[dict[str, Any], str]:
        form = urllib.parse.urlencode({
            "client_id": APP_KEY,
            "response_type": "code",
            "redirect_url": "/test",
            "timestamp": ts,
            "rsi": snap.token,
        }).encode("utf-8")
        headers = self._headers(AUTHORIZE_API, ts, snap, with_key=False)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        auth = decrypt_response(self._send(AUTHORIZE_API, form, headers), snap.token)
        return auth, str(payload_of(auth).get("redirect_url") or "")
    def _worth_reusing(self) -> bool:
        if self.access_token and self._clock() < self.bearer_deadline:
            return True
        return not self.token_at or self._clock() - self.token_at < TOKEN_REUSE_S
    def connect(self) -> None:
        self.load_state()
        if self.token and self.key_code and self._worth_reusing() and self.ensure_bearer():
            return
        self.login()
        if not self.ensure_bearer():
            raise ApiSessionDead("login succeeded without bearer")
    def call(self, api: str, payload: Any) -> dict[str, Any]:
        if not self.ensure_bearer():
            with self._auth_lock:
                if not self.ensure_bearer():
                    self.login()
                    if not self.ensure_bearer():
                        raise ApiSessionDead("unable to exchange bearer")
        token_used = self.access_token
        plain = self._post(api, payload)
        if session_dead(plain):
            with self._auth_lock:
                if self.access_token == token_used:
                    self.login()
                    if not self.ensure_bearer():
                        raise ApiSessionDead("relogin did not yield bearer")
            plain = self._post(api, payload)
        if not is_ok(plain):
            raise ApiError(f"{api} failed: code={plain.get('code')} {message_of(plain)}", str(plain.get("code") or ""))
        return plain
    @property
    def user_id(self) -> str:
        return str(self.user_info.get("userId") or "")
    @property
    def login_account(self) -> str:
        return str(self.user_info.get("loginAccount") or self.user_info.get("nickname") or "")
    def accounts(self) -> list[dict[str, Any]]:
        plain = self.call(
            ACCOUNTS_API,
            {
                "serviceCode": "01010049",
                "source": "0902",
                "target": "-1",
                "uscInfo": dict(USC_INFO),
                "quInfo": {"userId": self.user_id},
                "token": self.token,
            },
        )
        rows = payload_of(plain).get("powerUserList") or []
        return [r for r in rows if isinstance(r, dict) and r.get("elecTypeCode") != "05"]
    @staticmethod
    def _pro(acct: dict[str, Any]) -> str:
        return str(acct.get("proNo") or acct.get("provinceId") or "")
    def balance(self, acct: dict[str, Any]) -> dict[str, Any]:
        plain = self.call(
            BALANCE_API,
            {
                "data": {
                    "srvCode": "",
                    "serialNo": "",
                    "channelCode": "0902",
                    "funcCode": "WEBA1007200",
                    "acctId": self.user_id,
                    "userName": self.login_account,
                    "promotType": "1",
                    "promotCode": "1",
                    "userAccountId": self.user_id,
                    "list": [{
                        "consNoSrc": acct.get("consNo_dst"),
                        "proCode": self._pro(acct),
                        "sceneType": acct.get("consSortCode") or acct.get("elecTypeCode"),
                        "consNo": acct.get("consNo"),
                        "orgNo": acct.get("orgNo"),
                    }],
                },
                "serviceCode": "0101143",
                "source": "SGAPP",
                "target": self._pro(acct),
            },
        )
        rows = (plain.get("data") or {}).get("list") or []
        return rows[0] if rows and isinstance(rows[0], dict) else {}
    def month_bills(self, acct: dict[str, Any], year: int) -> dict[str, Any]:
        plain = self.call(
            MONTH_BILL_API,
            {
                "data": {
                    "acctId": self.user_id,
                    "channelCode": "0902",
                    "clearCache": "11",
                    "consType": acct.get("constType"),
                    "funcCode": "ALIPAY_01",
                    "orgNo": acct.get("orgNo"),
                    "proCode": self._pro(acct),
                    "promotCode": "1",
                    "promotType": "1",
                    "serialNo": "",
                    "srvCode": "",
                    "userName": "",
                    "provinceCode": self._pro(acct),
                    "userAccountId": self.user_id,
                    "consNo": acct.get("consNo_dst"),
                    "queryYear": str(year),
                },
                "serviceCode": "BCP_000026",
                "source": "app",
                "target": self._pro(acct),
            },
        )
        data = plain.get("data")
        return data if isinstance(data, dict) else {}
    def daily(self, acct: dict[str, Any], start: str, end: str) -> list[dict[str, Any]]:
        year = int(start[:4])
        plain = self.call(
            DAILY_API,
            {
                "params1": {
                    "serviceCode": {
                        "order": "0101154",
                        "uploadPic": "0101296",
                        "pauseSCode": "0101250",
                        "pauseTCode": "0101251",
                        "listconsumers": "0101093",
                        "messageList": "0101343",
                        "submit": "0101003",
                        "sbcMsg": "0101210",
                        "powercut": "0104514",
                        "BkAuth01": "f15",
                        "BkAuth02": "f18",
                        "BkAuth03": "f02",
                        "BkAuth04": "f17",
                        "BkAuth05": "f05",
                        "BkAuth06": "f16",
                        "BkAuth07": "f01",
                        "BkAuth08": "f03",
                    },
                    "source": "SGAPP",
                    "target": self._pro(acct),
                    "uscInfo": dict(USC_INFO),
                    "quInfo": {"userId": self.user_id},
                    "token": self.token,
                },
                "params3": {
                    "data": {
                        "acctId": self.user_id,
                        "consNo": acct.get("consNo_dst"),
                        "consType": "01",
                        "endTime": end,
                        "orgNo": acct.get("orgNo"),
                        "queryYear": year,
                        "proCode": self._pro(acct),
                        "serialNo": "",
                        "srvCode": "",
                        "startTime": start,
                        "userName": self.login_account,
                        "funcCode": "WEBALIPAY_01",
                        "channelCode": "0902",
                        "clearCache": "11",
                        "promotCode": "1",
                        "promotType": "1",
                    },
                    "serviceCode": "BCP_000026",
                    "source": "app",
                    "target": self._pro(acct),
                },
                "params4": "010103",
            },
        )
        rows = (plain.get("data") or {}).get("sevenEleList") or []
        return [r for r in rows if isinstance(r, dict)]
