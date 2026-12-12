"""Coverage for unihome.platforms.sgcc.client against an in-process fake 95598 server."""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from unihome.platforms.sgcc import client as cl
from unihome.platforms.sgcc import smcrypto
from unihome.platforms.sgcc.client import (
    ApiAuthError,
    ApiError,
    ApiNeedsHuman,
    ApiRateLimited,
    ApiSessionDead,
    SGCCApi,
)

PRIV = 0xCAFEBABE1234567890
KEY_CODE = "0123456789abcdef0123456789abcdef"
TOKEN = "tok_0123456789abcdef0123456789ab"
CODE = "12345678901234567890123456789012"


class FakeServer:
    """Scriptable transport: each endpoint answers from `routes` or the defaults."""

    def __init__(self) -> None:
        self.pub = smcrypto.sm2_public_from_private(PRIV)
        self.calls: list[str] = []
        self.routes: dict[str, Any] = {}
        self.counts: dict[str, int] = {}

    def enc(self, obj: dict, key: str) -> tuple[int, str]:
        return 200, json.dumps({"encryptData": smcrypto.sm4_encrypt_b64(json.dumps(obj), key)})

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        api = url[len(cl.BASE_API):]
        self.calls.append(api)
        self.counts[api] = self.counts.get(api, 0) + 1
        route = self.routes.get(api)
        if callable(route):
            out = route(self.counts[api], body)
            if out is not None:
                return out
        elif route is not None:
            return route
        return self.default(api, body)

    def default(self, api: str, body: bytes | None) -> tuple[int, str]:
        if api == cl.KEY_API:
            req = json.loads(body.decode("utf-8"))
            lkey = bytes.fromhex(
                smcrypto.sm2_decrypt_raw(bytes.fromhex(req["skey"][2:]), PRIV).decode("ascii")
            ).decode("utf-8")
            return self.enc({"code": "1", "data": {"bizrt": {"keyCode": KEY_CODE, "publicKey": self.pub}}}, lkey)
        if api == cl.LOGIN_API:
            return self.enc({"code": "1", "data": {"bizrt": {"token": TOKEN, "userInfo": [{"userId": "u1", "loginAccount": "acc"}]}}}, KEY_CODE)
        if api == cl.AUTHORIZE_API:
            return self.enc({"code": "1", "data": {"redirect_url": f"/cb?code={CODE}"}}, TOKEN)
        if api == cl.WEB_TOKEN_API:
            return self.enc({"code": "1", "data": {"access_token": "acc_abcdef", "expiresIn": "1800"}}, KEY_CODE)
        if api == cl.ACCOUNTS_API:
            rows = [{"consNo_dst": "35001", "elecTypeCode": "01", "proNo": "35"}, {"elecTypeCode": "05"}, "junk"]
            return self.enc({"code": "1", "data": {"bizrt": {"powerUserList": rows}}}, KEY_CODE)
        if api == cl.BALANCE_API:
            return self.enc({"code": "1", "data": {"list": [{"sumMoney": "3.5"}]}}, KEY_CODE)
        if api == cl.MONTH_BILL_API:
            return self.enc({"code": "1", "data": {"dataInfo": {"x": 1}}}, KEY_CODE)
        if api == cl.DAILY_API:
            return self.enc({"code": "1", "data": {"sevenEleList": [{"day": "20261101"}, "bad"]}}, KEY_CODE)
        return self.enc({"code": "1", "data": {}}, KEY_CODE)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    srv = FakeServer()
    monkeypatch.setattr(cl, "SERVER_PUBLIC_KEY", srv.pub)
    return srv


def make_api(server: FakeServer, tmp_path: Path, **kw: Any) -> SGCCApi:
    kw.setdefault("sleep", lambda _s: None)
    kw.setdefault("gap_range", (0.0, 0.0))
    kw.setdefault("state_path", tmp_path / "sess.json")
    return SGCCApi("13800000000", kw.pop("password", "secret"), transport=server, **kw)


def test_full_query_flow_and_state_reuse(server: FakeServer, tmp_path: Path) -> None:
    with make_api(server, tmp_path) as api:
        api.connect()
        assert api.user_id == "u1" and api.login_account == "acc"
        rows = api.accounts()
        assert [r.get("consNo_dst") for r in rows] == ["35001"]
        assert api.balance(rows[0]) == {"sumMoney": "3.5"}
        assert api.month_bills(rows[0], 2026) == {"dataInfo": {"x": 1}}
        assert api.daily(rows[0], "2026-11-01", "2026-11-30") == [{"day": "20261101"}]
    assert server.counts[cl.LOGIN_API] == 1

    # a fresh client reuses the stored session without logging in again
    again = make_api(server, tmp_path)
    again.connect()
    assert server.counts[cl.LOGIN_API] == 1
    assert again.token == TOKEN


def test_connect_fails_when_bearer_cannot_be_issued(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.AUTHORIZE_API] = server.enc({"code": "0", "data": {}}, TOKEN)
    api = make_api(server, tmp_path)
    with pytest.raises(ApiSessionDead, match="without bearer"):
        api.connect()
    # missing tokens means no bearer exchange at all
    assert make_api(server, tmp_path / "x").ensure_bearer() is False


def test_bearer_without_access_token_or_with_bad_lifetime(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.WEB_TOKEN_API] = server.enc({"code": "1", "data": {"msg": "none"}}, KEY_CODE)
    api = make_api(server, tmp_path)
    api.login()
    assert api.ensure_bearer() is False
    server.routes[cl.WEB_TOKEN_API] = server.enc(
        {"code": "1", "data": {"access_token": "a" * 8, "expiresIn": "soon"}}, KEY_CODE
    )
    assert api.ensure_bearer() is True
    assert api.bearer_deadline > 0


def test_call_relogins_once_when_session_dies(server: FakeServer, tmp_path: Path) -> None:
    def route(n: int, _b: bytes | None):
        if n == 1:
            return server.enc({"code": "-200", "message": "登录状态已失效"}, KEY_CODE)
        return None

    server.routes[cl.ACCOUNTS_API] = route
    api = make_api(server, tmp_path)
    api.connect()
    assert len(api.accounts()) == 1
    assert server.counts[cl.LOGIN_API] == 2


def test_call_raises_api_error_on_failure_code(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.BALANCE_API] = server.enc(
        {"code": "9", "data": {"srvrt": {"resultMessage": "boom"}}}, KEY_CODE
    )
    api = make_api(server, tmp_path)
    api.connect()
    with pytest.raises(ApiError, match="boom") as exc:
        api.balance({})
    assert exc.value.code == "9"


def test_call_logs_in_when_bearer_missing_and_fails_when_still_missing(server: FakeServer, tmp_path: Path) -> None:
    api = make_api(server, tmp_path)
    api.load_state()
    assert api.call(cl.ACCOUNTS_API, {})["code"] == "1"
    bad = FakeServer()
    bad.routes[cl.AUTHORIZE_API] = bad.enc({"code": "0"}, TOKEN)
    api2 = make_api(bad, tmp_path / "b")
    with pytest.raises(ApiSessionDead, match="unable to exchange bearer"):
        api2.call(cl.ACCOUNTS_API, {})


def test_call_fails_if_relogin_gives_no_bearer(server: FakeServer, tmp_path: Path) -> None:
    api = make_api(server, tmp_path)
    api.connect()
    server.routes[cl.ACCOUNTS_API] = server.enc({"code": "-201"}, KEY_CODE)
    server.routes[cl.AUTHORIZE_API] = server.enc({"code": "0"}, TOKEN)
    with pytest.raises(ApiSessionDead, match="relogin"):
        api.call(cl.ACCOUNTS_API, {})


@pytest.mark.parametrize(
    ("status", "text", "match"),
    [(500, "", "non-JSON"), (200, "<html>", "non-JSON"), (200, "{bad json", "invalid JSON")],
)
def test_send_rejects_unusable_bodies(server: FakeServer, tmp_path: Path, status: int, text: str, match: str) -> None:
    server.routes[cl.KEY_API] = (status, text)
    with pytest.raises(ApiError, match=match):
        make_api(server, tmp_path).handshake()


def test_send_non_object_json_and_missing_keycode(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.KEY_API] = (200, "{}")
    with pytest.raises(ApiError, match="handshake failed"):
        make_api(server, tmp_path).handshake()
    api = make_api(server, tmp_path)
    server.routes["/x"] = (200, "{}")
    assert api._send("/x", b"", {}) == {}


def test_login_precondition_errors(server: FakeServer, tmp_path: Path) -> None:
    with pytest.raises(ApiAuthError) as exc:
        SGCCApi("", "x", transport=server).login()
    assert exc.value.code == "missing_credentials"
    seen: list[int] = []
    api = make_api(server, tmp_path, login_gate=lambda: seen.append(1))
    api.login()
    assert seen == [1]
    api.cooldown_until = api._clock() + 1000
    with pytest.raises(ApiRateLimited, match="cooldown"):
        api.login()
    assert api.in_cooldown()


def test_login_needs_human_is_fatal_and_sets_cooldown(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.LOGIN_API] = server.enc(
        {"code": "0", "data": {"srvrt": {"resultCode": "4006", "resultMessage": "新设备需短信"}}}, KEY_CODE
    )
    api = make_api(server, tmp_path)
    with pytest.raises(ApiNeedsHuman):
        api.login()
    assert api.in_cooldown()
    api.cooldown_until = 0.0
    before = server.counts[cl.LOGIN_API]
    with pytest.raises(ApiNeedsHuman):
        api.login()
    assert server.counts[cl.LOGIN_API] == before


def test_login_second_step_failure_and_unknown_error(server: FakeServer, tmp_path: Path) -> None:
    server.routes[cl.LOGIN_API] = server.enc({"code": "55", "message": "weird"}, KEY_CODE)
    api = make_api(server, tmp_path)
    with pytest.raises(ApiError, match="login incomplete") as exc:
        api.login()
    assert not isinstance(exc.value, (ApiAuthError, ApiNeedsHuman, ApiRateLimited))
    server.routes[cl.LOGIN_API] = server.enc({"code": "RK1003", "message": "captcha"}, KEY_CODE)
    with pytest.raises(ApiError, match="RK1003"):
        make_api(server, tmp_path / "rk").login()
    # empty body decrypts to {}: classified as cannot_connect
    server.routes[cl.LOGIN_API] = (200, "{}")
    with pytest.raises(ApiError) as exc2:
        make_api(server, tmp_path / "e").login()
    assert exc2.value.code == "cannot_connect"


def test_envelope_build_failure_is_reported(server: FakeServer, tmp_path: Path) -> None:
    api = make_api(server, tmp_path)
    api.key_code = "short"
    with pytest.raises(ApiError) as exc:
        api._post("/x", {})
    assert exc.value.code == "bad_protocol"


def test_load_state_edge_cases(server: FakeServer, tmp_path: Path) -> None:
    path = tmp_path / "sess.json"
    api = make_api(server, tmp_path)
    api.load_state()  # missing file
    path.write_text("[1]", encoding="utf-8")
    api.load_state()  # not an object
    path.write_text(json.dumps({"account": "other", "token": "t"}), encoding="utf-8")
    api.load_state()
    assert api.token == ""
    path.write_text(
        json.dumps({"account": "13800000000", "token": "t", "userInfo": "bad", "tokenAt": "x"}),
        encoding="utf-8",
    )
    api.load_state()
    assert api.token == "t" and api.user_info == {} and api.token_at == 0.0
    assert api.public_key == cl.SERVER_PUBLIC_KEY


def test_worth_reusing_rules(server: FakeServer, tmp_path: Path) -> None:
    now = [10_000.0]
    api = make_api(server, tmp_path, clock=lambda: now[0])
    api.access_token, api.bearer_deadline = "a", now[0] + 10
    assert api._worth_reusing() is True
    api.access_token = ""
    api.token_at = now[0] - cl.TOKEN_REUSE_S - 1
    assert api._worth_reusing() is False
    api.token_at = now[0] - 5
    assert api._worth_reusing() is True
    # stale token forces a new login in connect()
    api.token, api.key_code, api.token_at = TOKEN, KEY_CODE, now[0] - cl.TOKEN_REUSE_S - 1
    api.save_state()
    api2 = make_api(server, tmp_path, clock=lambda: now[0])
    api2.connect()
    assert server.counts.get(cl.LOGIN_API) == 1


def test_parsers_and_helpers() -> None:
    assert cl.safe_float("x", default=1.5) == 1.5
    assert cl.normalize_ym("202611") == "2026-11"
    assert cl.normalize_ym("2026/11/05") == "2026-11"
    assert cl.normalize_ym("26") == "26"
    assert cl.ymd("20261105") == "2026-11-05"
    assert cl.ymd("2026/11/05") == "2026-11-05"
    assert cl.ymd("bad") == ""
    assert cl._nonneg("-3") == 0.0 and cl._nonneg(None) == 0.0 and cl._nonneg("2") == 2.0
    rows = cl.parse_daily_rows([
        {"day": "20261102", "dayElePq": "5", "meterList": [{"thisVPq": "2", "thisPPq": "3"}]},
        {"day": "20261102", "dayElePq": "6", "thisVPq": "1"},
        {"day": "", "dayElePq": "1"},
        {"day": "20261103", "dayElePq": "oops"},
        "junk",
    ])
    assert [r["date"] for r in rows] == ["2026-11-02"] and rows[0]["total_usage"] == 6.0
    meter = cl.parse_daily_rows([{"day": "20261102", "dayElePq": "5", "meterList": [{"thisVPq": "2"}]}])
    assert meter[0]["valley_usage"] == 2.0
    months = cl.parse_month_rows([
        {"month": "202612", "monthEleNum": "3", "monthEleCost": "1.5"},
        {"month": "202611"},
        {"month": "bad"},
        "junk",
    ])
    assert [m["month"] for m in months] == ["2026-11", "2026-12"]
    assert cl.parse_balance("junk", "u")["amount_due"] is None
    meta = cl.parse_account_meta({"consNo_dst": 1, "provinceId": 35})
    assert meta["user_id"] == "1" and meta["province"] == "35"
    assert cl.parse_account_meta(None)["org_name"] == ""
    assert cl._end_of_day_ts(0.0) > 0
    assert cl.payload_of("x") == {}
    assert cl.payload_of({"data": {"a": 1}}) == {"a": 1}
    assert cl.payload_of({"a": 1}) == {"a": 1}
    assert cl.srvrt_of("x") == {}
    assert cl.srvrt_of({"data": {"srvrt": 3}}) == {}


def test_decrypt_and_classify() -> None:
    assert cl.decrypt_response("x", "k") == {}
    key = "0123456789abcdef"
    blob = smcrypto.sm4_encrypt_b64(json.dumps({"a": 1}), key)
    assert cl.decrypt_response({"data": blob}, key) == {"a": 1}
    assert cl.decrypt_response({"encryptData": "!!", "x": 1}, key) == {"encryptData": "!!", "x": 1}
    list_blob = smcrypto.sm4_encrypt_b64("[1]", key)
    assert cl.decrypt_response({"encryptData": list_blob}, key) == {"encryptData": list_blob}
    assert isinstance(cl.classify_login_failure({"code": "11401"}), ApiRateLimited)
    assert isinstance(cl.classify_login_failure({"message": "RK001"}), ApiRateLimited)
    assert isinstance(cl.classify_login_failure({"message": "请输入短信验证码"}), ApiNeedsHuman)
    assert isinstance(cl.classify_login_failure({"message": "账号不存在"}), ApiAuthError)
    assert cl.classify_login_failure({}).code == "cannot_connect"
    assert cl.session_dead({"message": "登录状态已失效"}) is True
    assert cl.is_ok({"code": "0000"}) is True and cl.is_ok({}) is False


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        if self.path == "/err":
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b'{"err":1}')
            return
        self.send_response(200)
        self.send_header("Set-Cookie", "a=b; Path=/")
        self.end_headers()
        self.wfile.write(b'{"ok":1}')

    def log_message(self, *_a: Any) -> None:
        pass


def test_urllib_transport_against_loopback_server() -> None:
    httpd = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        port = httpd.server_address[1]
        transport = cl.urllib_transport_factory()
        assert transport("POST", f"http://127.0.0.1:{port}/ok", {}, b"x") == (200, '{"ok":1}')
        assert transport("POST", f"http://127.0.0.1:{port}/err", {}, b"x") == (503, '{"err":1}')
        transport.close()  # type: ignore[attr-defined]
        transport.close()  # type: ignore[attr-defined]  # second close with no opener
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=5)
    dead = cl.urllib_transport_factory()
    status, _text = dead("POST", f"http://127.0.0.1:{port}/ok", {}, b"x")
    assert status == 0


def test_close_tolerates_transport_without_close() -> None:
    api = SGCCApi("a", "b", transport=lambda *a: (200, "{}"))
    api.close()
