"""Pure-HTTP 95598 native Android App 3.2.5 client (SMS OTP login + SM2/SM3/SM4 envelope)."""

from __future__ import annotations

from collections.abc import Callable
import datetime as dt
import hashlib
from unihome.net import jsonwire
from pathlib import Path
import random
import threading
import time
from typing import Any

from unihome.core.values import safe_float

from .client import (
    CAPTCHA_CODES,
    ApiAuthError,
    ApiError,
    ApiNeedsHuman,
    ApiRateLimited,
    ApiSessionDead,
    Transport,
    urllib_transport_factory,
)
from .store import atomic_write_json

APP_BASE_URL = "https://csc-service.sgcc.com.cn:28630"
APP_SM2_PUBLIC = (
    "04D54900D0B810444F98F4ECBA5DE20CACE10BF02635F3B4358EE24367519148"
    "B34CC4EB8421B220BA112BCA0CA6A43EAB10B96DD35A61E27921F09E81E622F10C"
)
APP_SM2_PRIVATE = "7915640AAC310B269B0EB6A6D1978113F41DD56E3F2C6368D4696E9C90BE82F4"
APP_CLIENT_ID = "WSGW-SG1001-APP"
APP_VERSION = "3.2.5"
APP_TOKEN_FALLBACK_S = 15 * 86400
GAP_RANGE_S = (0.3, 0.5)
CHINA_TZ = dt.timezone(dt.timedelta(hours=8))

SMS_SEND_PATH = "/emss-uia-center-front/member/c1/f01"
SMS_LOGIN_PATH = "/emss-uia-center-front/member/c2/f02"
ACCOUNTS_PATH = "/emss-uia-bind-front/member/uc15/c1/f02"
BALANCE_PATH = "/emss-bia-balance-front/member/c16/f01"
DAILY_PATH = "/emss-bia-bill-front/member/c11/f01"
MONTHLY_PATH = "/emss-bia-bill-front/member/c51/f04"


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


def _dump(obj: Any) -> str:
    return jsonwire.dumps_compact(obj, ensure_ascii=False)


def _native_usc(dev_id: str, dev_ip: str = "127.0.0.1") -> dict[str, str]:
    return {
        "isEncrypt": "0",
        "devciceIp": dev_ip,
        "devciceId": dev_id,
        "tenant": "state_grid",
        "member": "2202",
    }


def _native_biz(resp: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    data = resp.get("data")
    if not isinstance(data, dict):
        return "", str(resp.get("message") or ""), {}
    srv = data.get("srvrt")
    biz = data.get("bizrt")
    rc = str(srv.get("resultCode") or "") if isinstance(srv, dict) else ""
    msg = str(srv.get("resultMessage") or resp.get("message") or "") if isinstance(srv, dict) else str(resp.get("message") or "")
    return rc, msg[:120], biz if isinstance(biz, dict) else {}


def _find_list(obj: Any, key: str) -> list[Any]:
    if not isinstance(obj, dict):
        return []
    val = obj.get(key)
    if isinstance(val, list):
        return val
    for sub in ("userInfo", "data", "bizrt"):
        inner = obj.get(sub)
        if isinstance(inner, dict):
            found = _find_list(inner, key)
            if found:
                return found
        elif isinstance(inner, list):
            for elem in inner:
                if isinstance(elem, dict):
                    found = _find_list(elem, key)
                    if found:
                        return found
    return []


def _plain_name(val: Any) -> str:
    text = str(val or "").strip()
    if not text or ":osg-" in text or text.startswith("99:"):
        return ""
    return text


def _first_non_empty(*vals: Any) -> str:
    for v in vals:
        s = str(v or "").strip()
        if s:
            return s
    return ""


def _app_md5_header(plain: dict[str, Any]) -> str:
    parts = [f"{k}{_dump(plain[k])}" for k in sorted(plain)]
    return hashlib.md5("".join(parts).encode("utf-8")).hexdigest()


def _translate_app_error(code: str, msg: str) -> ApiError:
    if code in ("RK001", "11401"):
        return ApiRateLimited(f"RK001 daily limit reached: {msg}", code)
    if code in CAPTCHA_CODES or any(tok in msg for tok in CAPTCHA_CODES):
        tag = code if code in CAPTCHA_CODES else next((t for t in CAPTCHA_CODES if t in msg), "RK1003")
        return ApiNeedsHuman(f"security check requested ({tag}): {msg}", tag)
    if code in ("-200", "-201") or "登录状态已失效" in msg:
        return ApiSessionDead(f"SGCC app session expired: {msg}", code or "-201")
    if code in ("4003", "0100", "0101"):
        return ApiAuthError(msg or f"verification code rejected ({code})", code)
    return ApiError(msg or f"SGCC app API failed ({code})", code)


def has_valid_app_session(state_path: Path | str, *, now: float | None = None) -> bool:
    """Return True if *state_path* holds an unexpired 95598 native App token."""
    try:
        data = jsonwire.loads(Path(state_path).read_bytes())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    token = str(data.get("token") or "").strip()
    if len(token) < 8:
        return False
    try:
        expires_at = float(data.get("expiresAt") or 0.0)
    except (TypeError, ValueError):
        expires_at = 0.0
    ts = float(time.time() if now is None else now)
    return not expires_at or expires_at > ts


class SGCCAppApi:
    """Native Android App 3.2.5 client for 95598 (SMS OTP login + SM2/SM3/SM4 data sync)."""

    __slots__ = (
        "_clock",
        "_gap_range",
        "_next_send",
        "_pace_clock",
        "_saved_state",
        "_send_lock",
        "_sleep",
        "_state_path",
        "_transport",
        "assoc_id",
        "cooldown_until",
        "expires_at",
        "pending_business_type",
        "pending_code_key",
        "phone",
        "requests_sent",
        "token",
        "user_id",
        "user_info",
    )

    def __init__(
        self,
        phone: str = "",
        *,
        transport: Transport | None = None,
        state_path: Path | str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        gap_range: tuple[float, float] = GAP_RANGE_S,
    ) -> None:
        self.phone = str(phone or "").strip()
        self._transport = transport or urllib_transport_factory()
        self._state_path = Path(state_path) if state_path else Path(".sgcc_app_session")
        self._sleep = sleep
        self._clock = clock
        self._pace_clock: Callable[[], float] = time.monotonic
        self._send_lock = threading.Lock()
        self._next_send = 0.0
        lo, hi = float(gap_range[0]), float(gap_range[1])
        self._gap_range = (max(0.0, lo), max(0.0, lo, hi))
        self.assoc_id = ""
        self.token = ""
        self.user_id = ""
        self.expires_at = 0.0
        self.user_info: dict[str, Any] = {}
        self.pending_code_key = ""
        self.pending_business_type = "login"
        self.cooldown_until = 0.0
        self.requests_sent = 0
        self._saved_state: tuple[Any, ...] | None = None

    def _state_tuple(self) -> tuple[Any, ...]:
        return (
            self.phone,
            self.assoc_id,
            self.token,
            self.user_id,
            self.expires_at,
            dict(self.user_info),
            self.pending_code_key,
            self.pending_business_type,
        )

    def load_state(self) -> None:
        try:
            data = jsonwire.loads(self._state_path.read_bytes())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self.assoc_id = str(data.get("assocId") or "")
        saved_phone = str(data.get("phone") or "").strip()
        if saved_phone and not self.phone:
            self.phone = saved_phone
        if saved_phone and self.phone and saved_phone != self.phone:
            # New phone number replaces old account token while retaining assoc_id.
            return
        self.token = str(data.get("token") or "")
        self.user_id = str(data.get("userId") or "")
        try:
            self.expires_at = float(data.get("expiresAt") or 0.0)
        except (TypeError, ValueError):
            self.expires_at = 0.0
        info = data.get("userInfo")
        self.user_info = info if isinstance(info, dict) else {}
        self.pending_code_key = str(data.get("pendingCodeKey") or "")
        self.pending_business_type = str(data.get("pendingBusinessType") or "login")
        self._saved_state = self._state_tuple()

    def save_state(self) -> None:
        state = self._state_tuple()
        if state == self._saved_state:
            return
        atomic_write_json(
            self._state_path,
            {
                "phone": self.phone,
                "assocId": self.assoc_id,
                "token": self.token,
                "userId": self.user_id,
                "expiresAt": self.expires_at,
                "userInfo": self.user_info,
                "pendingCodeKey": self.pending_code_key,
                "pendingBusinessType": self.pending_business_type,
                "savedAt": int(self._clock()),
            },
            indent=None,
            separators=(",", ":"),
        )
        self._saved_state = state

    def _ensure_assoc_id(self) -> str:
        if not self.assoc_id:
            self.assoc_id = _smcrypto().random_alnum(32)
        return self.assoc_id

    def close(self) -> None:
        close_fn = getattr(self._transport, "close", None)
        if callable(close_fn):
            close_fn()
        sm = globals().get("smcrypto")
        if sm is not None:
            sm.clear_g_table()

    def __enter__(self) -> SGCCAppApi:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _headers(
        self,
        *,
        plain: dict[str, Any],
        sign_headers: bool,
        header_token: str,
        province: str,
    ) -> dict[str, str]:
        aid = self._ensure_assoc_id()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "wsgwType": "android",
            "version": APP_VERSION,
            "t": header_token or "wsgwToken",
            "UserId": self.user_id or "0",
            "AppGuid": aid,
            "AppGuidNew": aid,
            "security": "android",
            "appcode": APP_CLIENT_ID,
            "datacenter": "99",
            "AccessMethod": "App",
            "province": province or "410000",
            "deviceTokenTX": "",
            "User-Agent": "okhttp/4.9.0",
        }
        if sign_headers:
            now_dt = dt.datetime.fromtimestamp(self._clock(), CHINA_TZ)
            headers["timeStamp"] = now_dt.strftime("%Y%m%d%H%M%S")
            headers["md5"] = _app_md5_header(plain)
        return headers

    def _native_api(
        self,
        path: str,
        plain: dict[str, Any],
        *,
        sign_headers: bool = False,
        header_token: str = "",
        province: str = "410000",
    ) -> dict[str, Any]:
        sm = _smcrypto()
        rsi = sm.random_alnum(34)
        skey = sm.sm2_encrypt_app(rsi, APP_SM2_PUBLIC)
        data = sm.sm4_ecb_encrypt_hex(_dump(plain), rsi)
        ts = int(self._clock() * 1000)
        wire = _dump({
            "client_id": APP_CLIENT_ID,
            "skey": skey,
            "data": data,
            "sign": sm.sm3_hex(skey + data + str(ts)),
            "timestamp": ts,
        }).encode("utf-8")
        headers = self._headers(
            plain=plain,
            sign_headers=sign_headers,
            header_token=header_token,
            province=province,
        )

        with self._send_lock:
            now = self._pace_clock()
            start = max(now, self._next_send)
            self._next_send = start + random.uniform(*self._gap_range)
            self.requests_sent += 1
        delay = start - self._pace_clock()
        if delay > 0:
            self._sleep(delay)

        status, text = self._transport("POST", APP_BASE_URL + path, headers, wire)
        if status >= 500 or not text or not text.lstrip().startswith("{"):
            raise ApiError(f"{path} non-JSON response (HTTP {status})", "cannot_connect")
        try:
            outer = jsonwire.loads(text)
        except ValueError as err:
            raise ApiError(f"{path} invalid JSON", "bad_json") from err
        if not isinstance(outer, dict):
            return {}

        enc = str(outer.get("encryptData") or "")
        resp_key = str(outer.get("respKey") or "")
        if not enc or not resp_key:
            top_code = str(outer.get("code") or "")
            top_msg = str(outer.get("message") or "")[:120]
            raise _translate_app_error(top_code, top_msg)

        try:
            plain_key = sm.sm2_decrypt_app(resp_key, APP_SM2_PRIVATE)
            dec_bytes = sm.sm4_ecb_decrypt_hex(enc, plain_key)
            decoded = jsonwire.loads(dec_bytes)
        except Exception as err:
            raise ApiError(f"{path} envelope decrypt failed: {type(err).__name__}", "bad_protocol") from err
        return decoded if isinstance(decoded, dict) else {}

    def send_login_sms(self, phone: str) -> dict[str, str]:
        """Request a 6-digit login SMS verification code via native App c1/f01."""
        phone_clean = str(phone or self.phone or "").strip()
        if not phone_clean:
            raise ApiAuthError("phone number is required", "missing_credentials")
        self.load_state()
        self.phone = phone_clean
        aid = self._ensure_assoc_id()
        last_err: ApiError | None = None
        for bt in ("login", "thirdbind"):
            resp = self._native_api(
                SMS_SEND_PATH,
                {
                    "token": "",
                    "quInfo": {"account": phone_clean, "businessType": bt, "sendType": "0"},
                    "uscInfo": _native_usc(aid),
                },
                sign_headers=False,
            )
            rc, msg, biz = _native_biz(resp)
            code_key = str(biz.get("codeKey") or "")
            if code_key:
                self.pending_code_key = code_key
                self.pending_business_type = bt
                self.save_state()
                return {"code_key": code_key, "business_type": bt}
            err_code = rc or str(resp.get("code") or "")
            last_err = _translate_app_error(err_code, msg or str(resp.get("message") or ""))
            # Only fall through to "thirdbind" on 0200 (server rejected "login" before sending SMS).
            if rc != "0200":
                break
        raise last_err or ApiError("failed to send SMS verification code", "sms_send_failed")

    def login_with_sms(
        self,
        phone: str,
        code: str,
        code_key: str = "",
        business_type: str = "",
    ) -> dict[str, Any]:
        """Verify 6-digit SMS OTP via native App c2/f02 and persist the ~15-day session."""
        phone_clean = str(phone or self.phone or "").strip()
        code_clean = str(code or "").strip()
        if not phone_clean or len(code_clean) != 6 or not code_clean.isdigit():
            raise ApiAuthError("phone number and 6-digit SMS code are required", "invalid_code")
        self.load_state()
        self.phone = phone_clean
        aid = self._ensure_assoc_id()
        eff_key = str(code_key or self.pending_code_key or "").strip()
        if not eff_key:
            raise ApiAuthError("SMS codeKey missing; send SMS code first", "missing_code_key")
        eff_bt = str(business_type or self.pending_business_type or "login").strip() or "login"

        resp = self._native_api(
            SMS_LOGIN_PATH,
            {
                "token": "",
                "quInfo": {
                    "account": phone_clean,
                    "code": code_clean,
                    "codeKey": eff_key,
                    "businessType": eff_bt,
                    "isAgree": "1",
                    "optSys": "android",
                    "pushId": aid,
                },
                "uscInfo": _native_usc(aid),
            },
            sign_headers=True,
        )
        rc, msg, biz = _native_biz(resp)
        tok = str(biz.get("token") or "")
        if not tok:
            err_code = rc or str(resp.get("code") or "")
            raise _translate_app_error(err_code, msg or str(resp.get("message") or ""))

        raw_info = biz.get("userInfo")
        info = raw_info[0] if isinstance(raw_info, list) and raw_info else (raw_info if isinstance(raw_info, dict) else {})
        self.token = tok
        self.user_info = dict(info)
        self.user_id = _first_non_empty(info.get("userId"), info.get("userID"), biz.get("userId"), "0")
        try:
            life = int(float(biz.get("tokenExpireTime") or APP_TOKEN_FALLBACK_S))
        except (TypeError, ValueError):
            life = APP_TOKEN_FALLBACK_S
        self.expires_at = self._clock() + max(300, life)
        self.pending_code_key = ""
        self.save_state()
        return {
            "logged_in": True,
            "user_id": self.user_id,
            "expires_at": self.expires_at,
        }

    def connect(self) -> None:
        self.load_state()
        if not self.token or (self.expires_at and self._clock() >= self.expires_at):
            raise ApiSessionDead(
                "SGCC App SMS session missing or expired; verify via SMS code",
                "session_expired",
            )

    def _call_auth(self, path: str, body: dict[str, Any], *, province: str = "410000") -> dict[str, Any]:
        if not self.token:
            raise ApiSessionDead("SGCC App SMS token missing", "session_expired")
        resp = self._native_api(path, body, sign_headers=False, header_token=self.token, province=province)
        rc, msg, biz = _native_biz(resp)
        top_code = str(resp.get("code") or "")
        top_msg = str(resp.get("message") or "")
        if top_code in ("-200", "-201") or rc in ("-200", "-201") or "登录状态已失效" in top_msg or "登录状态已失效" in msg:
            self.token = ""
            self.expires_at = 0.0
            self.save_state()
            raise ApiSessionDead("SGCC App SMS session expired; please verify via SMS again", "-201")
        if rc and rc != "0000":
            raise _translate_app_error(rc, msg or top_msg)
        if not rc and top_code and top_code not in ("0", "1", "0000", "000000"):
            raise _translate_app_error(top_code, top_msg or msg)
        out = biz if biz else (resp.get("data") if isinstance(resp.get("data"), dict) else resp)
        rtn = _first_non_empty(out.get("rtnCode"), out.get("returnCode"))
        if rtn and rtn not in ("0", "1", "0000", "000000"):
            raise _translate_app_error(rtn, _first_non_empty(out.get("rtnMsg"), out.get("returnMsg")))
        return out

    def accounts(self) -> list[dict[str, Any]]:
        aid = self._ensure_assoc_id()
        biz = self._call_auth(
            ACCOUNTS_PATH,
            {
                "token": self.token,
                "quInfo": {
                    "mobile": "mobile",
                    "provinceId": "",
                    "powerType": "",
                    "userId": self.user_id,
                },
                "uscInfo": _native_usc(aid),
            },
        )
        rows = _find_list(biz, "powerUserList") or _find_list({"userInfo": self.user_info}, "powerUserList")
        out: list[dict[str, Any]] = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            cons_no = _first_non_empty(raw.get("powerUserNo"), raw.get("consNo"))
            cons_dst = _first_non_empty(raw.get("consNo_dst"), raw.get("powerUserNo_dst"), raw.get("consNoDst"), raw.get("consNoSrc"), cons_no)
            if not cons_dst:
                continue
            elec_type = _first_non_empty(raw.get("elecType"), raw.get("constType"), raw.get("elecTypeCode"))
            if elec_type == "05":
                continue
            pro = _first_non_empty(raw.get("proNo"), raw.get("provinceId"), raw.get("proCode"))
            out.append({
                "consNo": cons_no,
                "consNo_dst": cons_dst,
                "proNo": pro,
                "orgNo": _first_non_empty(raw.get("orgNo"), pro),
                "orgName": _first_non_empty(raw.get("orgName"), raw.get("consName_dst"), _plain_name(raw.get("consName"))),
                "consSortCode": _first_non_empty(raw.get("consSortCode"), elec_type),
                "elecTypeCode": elec_type,
                "constType": _first_non_empty(raw.get("constType"), elec_type),
                "sumMoney": raw.get("sumMoney"),
                "totalPq": raw.get("totalPq"),
            })
        return out

    @staticmethod
    def _pro(acct: dict[str, Any]) -> str:
        return str(acct.get("proNo") or acct.get("provinceId") or "")

    def balance(self, acct: dict[str, Any]) -> dict[str, Any]:
        pro = self._pro(acct)
        try:
            biz = self._call_auth(
                BALANCE_PATH,
                {
                    "serviceCode": "0101143",
                    "source": "app",
                    "target": pro,
                    "data": {
                        "srvCode": "",
                        "serialNo": "",
                        "channelCode": "0902",
                        "funcCode": "A1007200",
                        "acctId": self.user_id,
                        "userName": "acctid01",
                        "promotType": "1",
                        "promotCode": "1",
                        "userAccountId": self.user_id,
                        "list": [{
                            "consNoSrc": acct.get("consNo_dst") or acct.get("consNo"),
                            "proCode": pro,
                            "sceneType": acct.get("elecTypeCode") or acct.get("consSortCode"),
                            "consNo": acct.get("consNo") or acct.get("consNo_dst"),
                            "orgNo": acct.get("orgNo") or pro,
                        }],
                    },
                },
                province=pro,
            )
            rows = _find_list(biz, "list")
            if rows and isinstance(rows[0], dict):
                return rows[0]
        except (ApiSessionDead, ApiRateLimited, ApiNeedsHuman, ApiAuthError):
            raise
        except ApiError:
            if acct.get("sumMoney") not in (None, "") or acct.get("totalPq") not in (None, ""):
                return {"sumMoney": acct.get("sumMoney"), "totalPq": acct.get("totalPq")}
            raise
        if acct.get("sumMoney") not in (None, "") or acct.get("totalPq") not in (None, ""):
            return {"sumMoney": acct.get("sumMoney"), "totalPq": acct.get("totalPq")}
        return {}

    def month_bills(self, acct: dict[str, Any], year: int) -> dict[str, Any]:
        pro = self._pro(acct)
        src = str(acct.get("consNo_dst") or acct.get("consNo") or "")
        biz = self._call_auth(
            MONTHLY_PATH,
            {
                "serviceCode": "BCP_000026",
                "source": "app",
                "target": pro,
                "data": {
                    "year": year,
                    "consNo": src,
                    "provinceCode": pro,
                    "startYm": f"{year}01",
                    "endYm": f"{year}12",
                    "funcCode": "ALIPAY_01",
                },
            },
            province=pro,
        )
        raw_rows = _find_list(biz, "list") or _find_list(biz, "mothEleList")
        normalized: list[dict[str, Any]] = []
        for raw in raw_rows:
            if not isinstance(raw, dict):
                continue
            ym = _first_non_empty(raw.get("ym"), raw.get("month"))
            pq = safe_float(
                raw.get("monthPq")
                if raw.get("monthPq") not in (None, "")
                else raw.get("monthEleNum")
                if raw.get("monthEleNum") not in (None, "")
                else raw.get("pq")
            )
            cost = safe_float(
                raw.get("monthAmt")
                if raw.get("monthAmt") not in (None, "")
                else raw.get("monthEleCost")
                if raw.get("monthEleCost") not in (None, "")
                else raw.get("amt")
            )
            if pq in (None, 0.0) or cost in (None, 0.0):
                sub_items = raw.get("eleList")
                if isinstance(sub_items, list) and sub_items:
                    spq = sum((safe_float(s.get("pq")) or 0.0) for s in sub_items if isinstance(s, dict))
                    scost = sum((safe_float(s.get("amt")) or 0.0) for s in sub_items if isinstance(s, dict))
                    if pq in (None, 0.0) and spq > 0:
                        pq = spq
                    if cost in (None, 0.0) and scost > 0:
                        cost = scost
            normalized.append({
                "month": ym,
                "monthEleNum": pq,
                "monthEleCost": cost,
                "begDate": raw.get("begDate"),
                "endDate": raw.get("endDate"),
                "mrDate": raw.get("mrDate"),
            })
        return {"mothEleList": normalized}

    def daily(self, acct: dict[str, Any], start: str, end: str) -> list[dict[str, Any]]:
        pro = self._pro(acct)
        src = str(acct.get("consNo_dst") or acct.get("consNo") or "")
        elec_type = str(acct.get("elecTypeCode") or acct.get("constType") or acct.get("consSortCode") or "")
        cons_type = "02" if elec_type == "04" or (elec_type == "02" and pro == "11102") else "01"
        biz = self._call_auth(
            DAILY_PATH,
            {
                "serviceCode": "BCP_000026",
                "source": "app",
                "target": pro,
                "data": {
                    "acctId": "acctid01",
                    "channelCode": "SGAPP",
                    "consNo": src,
                    "consNosrc": src,
                    "startTime": start,
                    "endTime": end,
                    "consType": cons_type,
                    "funcCode": "ALIPAY_01",
                    "orgNo": acct.get("orgNo") or pro,
                    "proCode": pro,
                    "promotCode": "1",
                    "promotType": "1",
                    "serialNo": "",
                    "srvCode": "",
                    "userName": "acctid01",
                },
            },
            province=pro,
        )
        rows = _find_list(biz, "sevenEleList")
        out: list[dict[str, Any]] = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            tot = safe_float(item.get("dayElePq"))
            if tot is None or tot == 0.0:
                tou_sum = sum(
                    max(0.0, safe_float(item.get(k)) or 0.0)
                    for k in ("thisVPq", "thisNPq", "thisPPq", "thisTPq")
                )
                if tou_sum > 0.0:
                    item["dayElePq"] = round(tou_sum, 4)
            out.append(item)
        return out
