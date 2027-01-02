"""Clean-room pure-HTTP China Southern Power Grid (南方电网 / 95598.csg.cn) client.

Covers 广东, 广西, 云南, 贵州, 海南, 深圳 via QR code, SMS code, or restored
``x-auth-token`` sessions using stdlib ``urllib`` and ``cryptography`` only.
"""

from __future__ import annotations

from base64 import b64decode, b64encode
from collections.abc import Callable
import contextlib
import datetime as dt
import functools
import http.client
import json
import math
from pathlib import Path
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from cryptography.hazmat.primitives import padding as sym_padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .client import ApiAuthError, ApiError, ApiSessionDead, _dump
from .store import atomic_write_json

BASE_APP = "https://95598.csg.cn/ucs/ma/zt/"
BASE_WEB = "https://95598.csg.cn/ucs/ma/wt/"

PARAM_KEY = b"cOdHFNHUNkZrjNaN"
PARAM_IV = b"oMChoRLZnTivcQyR"
AREACODE_GUANGDONG = "030000"

CREDENTIAL_PUBKEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQD1RJE6GBKJlFQvTU6g0ws9R"
    "+qXFccKl4i1Rf4KVR8Rh3XtlBtvBxEyTxnVT294RVvYz6THzHGQwREnlgdkjZyGBf7tmV2CgwaHF+ttvupuzOmRVQ"
    "/difIJtXKM+SM0aCOqBk0fFaLiHrZlZS4qI2/rBQN8VBoVKfGinVMM+USswwIDAQAB"
)

PROVINCE_BY_PREFIX: dict[str, str] = {
    "03": "广东",
    "04": "广西",
    "05": "云南",
    "06": "贵州",
    "07": "海南",
    "09": "深圳",
}

QR_CHANNELS: dict[str, str] = {
    "app": "app",
    "wechat": "wechat",
    "alipay": "alipay",
}

_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)


@functools.lru_cache(maxsize=1)
def _param_cipher() -> Cipher:
    return Cipher(algorithms.AES(PARAM_KEY), modes.CBC(PARAM_IV))


@functools.lru_cache(maxsize=1)
def _credential_pubkey() -> Any:
    return serialization.load_der_public_key(b64decode(CREDENTIAL_PUBKEY))


def encrypt_params(payload: dict[str, Any]) -> str:
    """Encrypt CSG login parameter payload with AES-128-CBC (PKCS7 padding)."""
    raw = _dump(payload).encode("utf-8")
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(raw) + padder.finalize()
    enc = _param_cipher().encryptor()
    return b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


def encrypt_credential(password: str) -> str:
    """Encrypt password with CSG's RSA public key using PKCS#1 v1.5."""
    pub = _credential_pubkey()
    ct = pub.encrypt(password.encode("utf-8"), asym_padding.PKCS1v15())  # type: ignore[union-attr]
    return b64encode(ct).decode("ascii")


def _extract_json_object(raw: bytes) -> dict[str, Any]:
    text = raw.decode("utf-8", errors="ignore").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        return {}
    try:
        obj = json.loads(text[start : end + 1])
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _month_span(start_iso: str, end_iso: str) -> list[tuple[int, int]]:
    s = dt.date.fromisoformat(start_iso)
    e = dt.date.fromisoformat(end_iso)
    months: list[tuple[int, int]] = []
    y, m = s.year, s.month
    while (y, m) <= (e.year, e.month):
        months.append((y, m))
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1
    return months


def _csg_meta(acct: dict[str, Any]) -> tuple[str, str, str]:
    meta = acct.get("_csg") if isinstance(acct.get("_csg"), dict) else {}
    return (
        str(meta.get("area_code") or AREACODE_GUANGDONG),
        str(meta.get("binding_id") or ""),
        str(meta.get("metering_point_id") or ""),
    )


class CSGApi:
    """Pure-HTTP client for China Southern Power Grid (南方电网) 95598 APIs."""

    __slots__ = (
        "_login_gate",
        "_opener",
        "_saved_pair",
        "_timeout",
        "auth_token",
        "cooldown_until",
        "customer_number",
        "state_path",
    )

    def __init__(
        self,
        *,
        auth_token: str = "",
        customer_number: str = "",
        state_path: Path | str | None = None,
        login_gate: Callable[[], None] | None = None,
        timeout: float = 25.0,
        opener: Any = None,
    ) -> None:
        self.auth_token = str(auth_token or "").strip()
        self.customer_number = str(customer_number or "").strip()
        self.state_path = Path(state_path) if state_path else None
        self._login_gate = login_gate
        self._timeout = float(timeout)
        self._opener = opener
        self.cooldown_until = 0.0
        self._saved_pair: tuple[str, str] | None = None

    def _load_session(self) -> None:
        if not self.state_path or not self.state_path.is_file():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if isinstance(data, dict):
            disk_tok = str(data.get("auth_token") or "").strip()
            disk_cust = str(data.get("customer_number") or "").strip()
            if not self.auth_token:
                self.auth_token = disk_tok
            if not self.customer_number:
                self.customer_number = disk_cust
            if disk_tok:
                self._saved_pair = (disk_tok, disk_cust)

    def _save_session(self) -> None:
        if not self.state_path or not self.auth_token:
            return
        pair = (self.auth_token, self.customer_number)
        if pair == self._saved_pair:
            return
        with contextlib.suppress(Exception):
            atomic_write_json(
                self.state_path,
                {
                    "auth_token": self.auth_token,
                    "customer_number": self.customer_number,
                    "saved_at": int(time.time()),
                },
                indent=None,
                separators=(",", ":"),
            )
            self._saved_pair = pair

    def _post(
        self,
        path: str,
        payload: dict[str, Any] | None,
        *,
        with_auth: bool = True,
        base_path: str = BASE_APP,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], dict[str, Any]]:
        url = base_path + path
        headers: dict[str, str] = {
            "User-Agent": _UA,
            "Content-Type": "application/json;charset=UTF-8",
            "Accept": "application/json, text/plain, */*",
        }
        if extra_headers:
            headers.update(extra_headers)
        if with_auth:
            if not self.auth_token:
                raise ApiSessionDead("CSG auth_token missing", "04")
            headers["x-auth-token"] = self.auth_token
            if self.customer_number:
                headers["custNumber"] = self.customer_number

        body = _dump(payload).encode("utf-8") if payload is not None else b"null"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            if self._opener is not None:
                resp = self._opener.open(req, timeout=self._timeout)
            else:
                resp = urllib.request.urlopen(req, timeout=self._timeout)
            with resp:
                raw_headers = {str(k).lower(): str(v) for k, v in dict(resp.headers).items()}
                raw_bytes = resp.read()
        except urllib.error.HTTPError as err:
            try:
                raise ApiError(f"CSG HTTP {err.code} on {path}", str(err.code)) from err
            finally:
                err.close()
        except urllib.error.URLError as err:
            raise ApiError(f"CSG network error on {path}: {err.reason}") from err
        except (OSError, http.client.HTTPException) as err:
            raise ApiError(f"CSG network error on {path}: {err}") from err

        try:
            data = _extract_json_object(raw_bytes)
        except json.JSONDecodeError as err:
            raise ApiError(f"CSG invalid JSON response on {path}") from err
        if not data:
            raise ApiError(f"CSG invalid JSON response on {path}")
        return raw_headers, data

    @staticmethod
    def _raise_for_status(path: str, data: dict[str, Any]) -> None:
        sta = str(data.get("sta") or "")
        msg = str(data.get("message") or data.get("msg") or "").strip()
        if sta == "00":
            return
        if sta == "04":
            raise ApiSessionDead(f"CSG session expired on {path}: {msg or sta}", sta)
        if sta == "00010002":
            raise ApiAuthError(f"CSG invalid credentials: {msg or sta}", sta)
        raise ApiError(f"CSG error {sta} on {path}: {msg}" if msg else f"CSG error {sta} on {path}", sta)

    # ------------------------------------------------------------------ auth flows

    def create_login_qr(self, channel: str = "app") -> dict[str, str]:
        """Request a CSG QR login code (`app`, `wechat`, or `alipay`)."""
        ch = QR_CHANNELS.get(str(channel or "app").strip().lower(), "app")
        login_id = str(uuid.uuid4())
        _, data = self._post(
            "center/createLoginQrcode",
            {
                "areaCode": AREACODE_GUANGDONG,
                "channel": ch,
                # Intentional upstream spelling on 95598.csg.cn createLoginQrcode
                "lgoinId": login_id,
            },
            with_auth=False,
            base_path=BASE_WEB,
        )
        self._raise_for_status("center/createLoginQrcode", data)
        return {"login_id": login_id, "qr_url": str(data.get("data") or "")}

    def poll_login_qr(self, login_id: str) -> tuple[bool, str]:
        """Poll CSG QR status; return ``(True, x_auth_token)`` once scanned."""
        headers, data = self._post(
            "center/getLoginInfo",
            {"areaCode": AREACODE_GUANGDONG, "loginId": str(login_id or "").strip()},
            with_auth=False,
            base_path=BASE_WEB,
        )
        sta = str(data.get("sta") or "")
        if sta == "09":
            return False, ""
        self._raise_for_status("center/getLoginInfo", data)
        tok = headers.get("x-auth-token", "").strip()
        if not tok:
            raise ApiError("CSG QR login succeeded but x-auth-token header missing")
        self.auth_token = tok
        self._save_session()
        return True, tok

    def send_login_sms(self, phone: str) -> bool:
        """Send a CSG SMS login code."""
        if self._login_gate is not None:
            self._login_gate()
        _, data = self._post(
            "center/sendMsg",
            {
                "areaCode": AREACODE_GUANGDONG,
                "phoneNumber": str(phone or "").strip(),
                "vcType": "1",
                "msgType": "1",
            },
            with_auth=False,
        )
        self._raise_for_status("center/sendMsg", data)
        return True

    def login_with_sms(self, phone: str, code: str, password: str = "") -> str:
        """Login to CSG using phone + SMS verification code (and optional password)."""
        if self._login_gate is not None:
            self._login_gate()
        phone_s = str(phone or "").strip()
        code_s = str(code or "").strip()
        pwd_s = str(password or "")
        if not phone_s or not code_s:
            raise ApiAuthError("phone and SMS code are required")
        if pwd_s:
            path = "center/loginByPwdAndMsg"
            inner = {
                "areaCode": AREACODE_GUANGDONG,
                "acctId": phone_s,
                "logonChan": "4",
                "credType": "1011",
                "credentials": encrypt_credential(pwd_s),
                "code": code_s,
                "checkPwd": True,
            }
        else:
            path = "center/login"
            inner = {
                "areaCode": AREACODE_GUANGDONG,
                "acctId": phone_s,
                "logonChan": "4",
                "credType": "11",
                "code": code_s,
            }
        headers, data = self._post(
            path,
            {"param": encrypt_params(inner)},
            with_auth=False,
            extra_headers={"need-crypto": "true"},
        )
        self._raise_for_status(path, data)
        tok = headers.get("x-auth-token", "").strip()
        if not tok:
            raise ApiError(f"CSG login succeeded on {path} but x-auth-token header missing")
        self.auth_token = tok
        self._save_session()
        return tok

    # ------------------------------------------------------------------ SGCCApi-compatible sync interface

    def connect(self) -> None:
        self._load_session()
        if not self.auth_token:
            raise ApiSessionDead("CSG auth_token missing; please scan QR or login via SMS")
        _, data = self._post("user/getUserInfo", None, with_auth=True)
        self._raise_for_status("user/getUserInfo", data)
        info = data.get("data") or {}
        if isinstance(info, dict):
            cust = str(info.get("custNumber") or "").strip()
            if cust:
                self.customer_number = cust
        self._save_session()

    def close(self) -> None:
        _param_cipher.cache_clear()
        _credential_pubkey.cache_clear()

    def accounts(self) -> list[dict[str, Any]]:
        _, data = self._post("eleCustNumber/queryBindEleUsers", {}, with_auth=True)
        self._raise_for_status("eleCustNumber/queryBindEleUsers", data)
        raw_list = data.get("data") or []
        out: list[dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            area_code = str(item.get("areaCode") or AREACODE_GUANGDONG)
            binding_id = str(item.get("bindingId") or "")
            ele_no = str(item.get("eleCustNumber") or binding_id)
            if not ele_no:
                continue
            mp_id = ""
            mp_num = ""
            if binding_id:
                _, mp_resp = self._post(
                    "charge/queryMeteringPoint",
                    {
                        "areaCode": area_code,
                        "eleCustNumberList": [{"eleCustId": binding_id, "areaCode": area_code}],
                    },
                    with_auth=True,
                )
                self._raise_for_status("charge/queryMeteringPoint", mp_resp)
                mps = mp_resp.get("data") or []
                if isinstance(mps, list) and mps and isinstance(mps[0], dict):
                    mp_id = str(mps[0].get("meteringPointId") or "")
                    mp_num = str(mps[0].get("meteringPointNumber") or "")
            prov_name = PROVINCE_BY_PREFIX.get(area_code[:2], "")
            out.append({
                "consNo_dst": ele_no,
                "orgName": f"南方电网 · {prov_name}" if prov_name else "南方电网",
                "proNo": f"csg_{area_code}",
                "elecAddr_dst": str(item.get("eleAddress") or ""),
                "consName_dst": str(item.get("userName") or ""),
                "_csg": {
                    "area_code": area_code,
                    "binding_id": binding_id,
                    "metering_point_id": mp_id,
                    "metering_point_number": mp_num,
                },
            })
        return out

    def balance(self, acct: dict[str, Any]) -> dict[str, Any]:
        area_code, binding_id, _ = _csg_meta(acct)
        _, data = self._post(
            "charge/queryUserAccountNumberSurplus",
            {"areaCode": area_code, "eleCustId": binding_id},
            with_auth=True,
        )
        self._raise_for_status("charge/queryUserAccountNumberSurplus", data)
        rows = data.get("data") or []
        first = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
        bal = first.get("balance")
        arrears = first.get("arrears")
        amt_time = str(first.get("amtTime") or first.get("updateTime") or first.get("queryTime") or "")
        return {
            "sumMoney": str(bal) if bal is not None else "",
            "historyOwe": str(arrears) if arrears is not None else "0",
            "amtTime": amt_time,
        }

    def month_bills(self, acct: dict[str, Any], year: int) -> dict[str, Any]:
        area_code, binding_id, _ = _csg_meta(acct)
        _, data = self._post(
            "charge/getAnalyzeFeeDetails",
            {
                "areaCode": area_code,
                "electricityBillYear": int(year),
                "eleCustId": binding_id,
                "meteringPointId": None,
            },
            with_auth=True,
        )
        self._raise_for_status("charge/getAnalyzeFeeDetails", data)
        payload = data.get("data") or {}
        rows = payload.get("electricAndChargeList") if isinstance(payload, dict) else []
        moth_list: list[dict[str, Any]] = []
        for row in rows or ():
            if not isinstance(row, dict):
                continue
            ym = row.get("yearMonth")
            if not ym:
                continue
            moth_list.append({
                "month": str(ym),
                "monthEleNum": row.get("billingElectricity"),
                "monthEleCost": row.get("actualTotalAmount"),
            })
        return {"mothEleList": moth_list}

    def daily(self, acct: dict[str, Any], start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        area_code, binding_id, mp_id = _csg_meta(acct)
        rows: list[dict[str, Any]] = []
        for year, month in _month_span(start_iso, end_iso):
            _, data = self._post(
                "charge/queryDayElectricByMPoint",
                {
                    "areaCode": area_code,
                    "eleCustId": binding_id,
                    "yearMonth": f"{year}{month:02d}",
                    "meteringPointId": mp_id,
                },
                with_auth=True,
            )
            self._raise_for_status("charge/queryDayElectricByMPoint", data)
            payload = data.get("data") or {}
            items = payload.get("result") if isinstance(payload, dict) else []
            for item in items or ():
                if not isinstance(item, dict):
                    continue
                d_str = str(item.get("date") or "").strip()[:10]
                if not d_str or d_str < start_iso or d_str > end_iso:
                    continue
                rows.append({"day": d_str, "dayElePq": item.get("power")})
        return rows

    def current_month_charge_detail(self, acct: dict[str, Any], year: int, month: int) -> dict[str, Any] | None:
        """Fetch current-month daily charges and live ladder tariff via ``charge/queryDayElectricChargeByMPoint``."""
        area_code, binding_id, mp_id = _csg_meta(acct)
        ym = f"{int(year)}{int(month):02d}"
        _, data = self._post(
            "charge/queryDayElectricChargeByMPoint",
            {
                "areaCode": area_code,
                "eleCustId": binding_id,
                "yearMonth": ym,
                "meteringPointId": mp_id,
            },
            with_auth=True,
        )
        self._raise_for_status("charge/queryDayElectricChargeByMPoint", data)
        payload = data.get("data")
        if not isinstance(payload, dict):
            return None

        def _f(v: Any) -> float | None:
            if v in (None, "") or isinstance(v, bool):
                return None
            try:
                val = float(v)
            except (TypeError, ValueError, OverflowError):
                return None
            return val if math.isfinite(val) and val >= 0 else None

        daily_charges: dict[str, float] = {}
        daily_powers: dict[str, float] = {}
        for item in payload.get("result") or ():
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date") or "").strip()[:10]
            if not d_str:
                continue
            chg = _f(item.get("charge"))
            if chg is not None:
                daily_charges[d_str] = round(chg, 4)
            pwr = _f(item.get("power"))
            if pwr is not None:
                daily_powers[d_str] = pwr

        raw_tier = payload.get("ladderEle")
        tier: int | None = None
        if not isinstance(raw_tier, bool) and raw_tier not in (None, ""):
            try:
                t_int = int(raw_tier)
                if t_int in (1, 2, 3):
                    tier = t_int
            except (TypeError, ValueError):
                pass
        return {
            "month": f"{int(year):04d}-{int(month):02d}",
            "daily_charges": daily_charges,
            "daily_powers": daily_powers,
            "total_cost": _f(payload.get("totalElectricity")),
            "total_usage": _f(payload.get("totalPower")),
            "tier": tier,
            "remaining_kwh": _f(payload.get("ladderEleSurplus")),
            "tariff": _f(payload.get("ladderEleTariff")),
        }
