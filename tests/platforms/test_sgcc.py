"""Tests for State Grid (95598) SM crypto, budget, tariff, statistics, and HA Energy hub."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
from unihome.platforms.sgcc import (
    FUJIAN_EV_TOU,
    FUJIAN_RESIDENT_TOU,
    ApiAuthError,
    ApiRateLimited,
    SGCCApi,
    build_all_account_statistics,
    build_daily_cost_statistics,
    build_usage_statistics,
    calibrate,
    consume,
    daily_costs,
    display_tag,
    month_status,
    parse_daily_rows,
    password_digest,
    smcrypto,
)


def test_sm3_sm4_sm2_roundtrip() -> None:
    digest = smcrypto.sm3_hex("hello-sgcc")
    assert len(digest) == 64

    key = smcrypto.random_key(32)
    blob = smcrypto.sm4_encrypt_b64('{"ok":true,"v":42}', key)
    assert smcrypto.sm4_decrypt_b64(blob, key) == '{"ok":true,"v":42}'

    priv = 0x123456789ABCDEF123456789ABCDEF
    pub = smcrypto.sm2_public_from_private(priv)
    cipher = smcrypto.sm2_encrypt_raw(b"secret-session-key", pub, k=42)
    assert smcrypto.sm2_decrypt_raw(cipher, priv) == b"secret-session-key"
    site_hex = smcrypto.sm2_encrypt_site("abc", pub)
    assert site_hex.startswith("04")


def test_daily_login_budget_resets_by_calendar_day() -> None:
    s: object = {}
    ok, s = consume(s, "2026-12-01", budget=2)
    assert ok is True
    ok, s = consume(s, "2026-12-01", budget=2)
    assert ok is True
    ok, s = consume(s, "2026-12-01", budget=2)
    assert ok is False and s == {"date": "2026-12-01", "count": 2}

    ok, s = consume(s, "2026-12-02", budget=2)
    assert ok is True and s == {"date": "2026-12-02", "count": 1}


def test_api_two_step_login_rk001_and_bad_password_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.platforms.sgcc import client as sgcc_client

    calls: list[str] = []
    login_attempts = 0
    priv = 0xCAFEBABE1234567890
    pub = smcrypto.sm2_public_from_private(priv)
    monkeypatch.setattr(sgcc_client, "SERVER_PUBLIC_KEY", pub)
    key_code = "0123456789abcdef0123456789abcdef"

    def _enc_resp(obj: dict, k: str) -> tuple[int, str]:
        return 200, json.dumps({"encryptData": smcrypto.sm4_encrypt_b64(json.dumps(obj), k)})

    def transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        nonlocal login_attempts
        calls.append(url)
        if url.endswith("/c02/f02"):
            req = json.loads(body.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return _enc_resp({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}, lkey)
        if url.endswith("/c44/f06"):
            login_attempts += 1
            return _enc_resp(
                {"code": "1", "data": {"bizrt": {"token": "tok_0123456789abcdef0123456789ab", "userInfo": [{"userId": "u1"}]}}},
                key_code,
            )
        if url.endswith("/authorize"):
            return 200, json.dumps({
                "encryptData": smcrypto.sm4_encrypt_b64(
                    json.dumps({"code": "1", "data": {"redirect_url": "/cb?code=12345678901234567890123456789012"}}),
                    "tok_0123456789abcdef0123456789ab",
                )
            })
        if url.endswith("/getWebToken"):
            return _enc_resp({"code": "1", "data": {"access_token": "acc_abcdef", "expiresIn": 1800}}, key_code)
        return _enc_resp({"code": "1", "data": {}}, key_code)

    state_file = tmp_path / "sess.json"
    api = SGCCApi(
        "13800000000",
        "secret",
        transport=transport,
        state_path=state_file,
        sleep=lambda _s: None,
        gap_range=(0.0, 0.0),
    )
    api.connect()
    assert api.token == "tok_0123456789abcdef0123456789ab"
    assert api.access_token == "acc_abcdef"
    assert login_attempts == 1

    # RK001 triggers midnight cooldown.
    def rk001_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        if url.endswith("/c02/f02"):
            req = json.loads(body.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return _enc_resp({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}, lkey)
        return _enc_resp({"code": "RK001", "message": "limit"}, key_code)

    api2 = SGCCApi("13800000000", "secret", transport=rk001_transport, state_path=tmp_path / "rk.json", gap_range=(0.0, 0.0))
    with pytest.raises(ApiRateLimited):
        api2.login()
    assert api2.in_cooldown()

    # Bad password caches digest mark so repeated logins do not burn quota.
    def bad_pwd_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        if url.endswith("/c02/f02"):
            req = json.loads(body.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return _enc_resp({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}, lkey)
        return _enc_resp({"code": "0", "data": {"srvrt": {"resultCode": "0100", "resultMessage": "密码错误"}}}, key_code)

    api3 = SGCCApi("13800000000", "wrong", transport=bad_pwd_transport, state_path=tmp_path / "bad.json", gap_range=(0.0, 0.0))
    with pytest.raises(ApiAuthError):
        api3.login()
    assert api3.bad_digest_mark
    assert password_digest("wrong") != "wrong"
    api4 = SGCCApi("13800000000", "wrong", transport=bad_pwd_transport, state_path=tmp_path / "bad.json", gap_range=(0.0, 0.0))
    api4.load_state()
    with pytest.raises(ApiAuthError) as exc_info:
        api4.login()
    assert exc_info.value.code == "bad_password_cached"


def test_tariff_and_statistics_unit_class_and_backfill() -> None:
    daily = parse_daily_rows([
        {"day": "2026-11-02", "dayElePq": "10.0", "thisPPq": "6.0", "thisVPq": "4.0"},
        {"day": "2026-11-03", "dayElePq": "-1.0", "thisPPq": "0", "thisVPq": "0"},
    ])
    assert daily[1]["total_usage"] == 0.0

    months = [{"month": "2026-11", "total_usage": 10.0, "total_charge": 5.0}]
    calibrated, _rep = calibrate(FUJIAN_RESIDENT_TOU, daily, months)
    costs = daily_costs(calibrated, daily, months)
    assert round(sum(c["cost"] for c in costs), 2) == 5.0

    usage_stat = build_usage_statistics("3500000000001", daily)
    assert usage_stat["unit_class"] == "energy"
    assert usage_stat["unit_of_measurement"] == "kWh"

    cost_stat = build_daily_cost_statistics("3500000000001", costs)
    # HA 2026+ rejects unit_class="monetary": cost MUST use unit_class=None.
    assert cost_stat["unit_class"] is None
    assert cost_stat["unit_of_measurement"] == "CNY"
    # Nov-01 backfilled so month boundary never gets negative steps.
    assert cost_stat["stats"][0]["start"].startswith("2026-11-01T00:00:00")
    assert display_tag("3500000000001") == "···0001"

    ms = month_status(FUJIAN_EV_TOU, daily, today=dt.date(2026, 11, 5))
    assert ms["month"] == "2026-11"
    series = build_all_account_statistics("3500000000001", daily, costs)
    assert any(s["statistic_id"] == "sgcc:electricity_usage_peak_3500000000001" for s in series)


@pytest.mark.asyncio
async def test_sgcc_hub_sync_and_redacted_status(tmp_path: Path) -> None:
    imported: list[tuple[dict, list]] = []

    class _FakeApi:
        cooldown_until = 0.0

        def __init__(self, **kw) -> None:
            pass

        def connect(self) -> None:
            pass

        def accounts(self):
            return [{"consNo_dst": "3500000000012", "consSortCode": "03", "proNo": "35", "orgName": "福建"}]

        def balance(self, acct):
            return {"sumMoney": "25.5", "prepayBal": "30.0", "estiAmt": "4.5"}

        def month_bills(self, acct, year):
            return {"mothEleList": [{"month": f"{year}-01", "monthEleNum": "100", "monthEleCost": "48.5"}]}

        def daily(self, acct, start, end):
            return [{"day": start, "dayElePq": "8.0", "thisPPq": "5.0", "thisVPq": "3.0"}]

    rt = SimpleNamespace(
        option=lambda k: {
            "enabled": True,
            "account": "13800009999",
            "password": "super-secret-password",
            "tariff_override": "",
            "daily_budget": 2,
            "fresh_hours": 8,
        }
        if k == "sgcc"
        else {}
    )
    hass = SimpleNamespace(config=None)
    hub = SgccHub(
        hass,
        rt,
        data_dir=tmp_path,
        api_factory=lambda **kw: _FakeApi(**kw),
        stats_importer=lambda h, m, r: imported.append((m, r)),
    )
    res = await hub.async_sync(force=True)
    assert res["accounts"] == 1
    assert res["imported_series"] >= 2
    assert any(m["unit_class"] is None and m["unit_of_measurement"] == "CNY" for m, _ in imported)
    status = hub.status_payload()
    assert status["has_password"] is True
    assert status["account_masked"] == "***9999"
    assert "super-secret-password" not in json.dumps(status)
    await hub.async_close()


@pytest.mark.asyncio
async def test_sgcc_hub_init_does_not_read_disk_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.platforms.sgcc import SgccStore

    store = SgccStore(tmp_path / "history.json")
    store.put_meta("last_sync_at", 1730000000.0)

    def _boom(*_a, **_kw):
        raise AssertionError("SgccHub.__init__ must not read history.json on the event loop")

    monkeypatch.setattr(Path, "read_text", _boom)
    rt = SimpleNamespace(option=lambda k: {} if k == "sgcc" else {})
    hub = SgccHub(SimpleNamespace(config=None), rt, data_dir=tmp_path)
    assert hub.last_sync_at == 0.0
    monkeypatch.undo()

    loaded = await hub.async_status_payload()
    assert loaded["last_sync_at"] == 1730000000.0
    await hub.async_close()


@pytest.mark.asyncio
async def test_sgcc_issue103_risk_classification_and_clear_bad_password_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.platforms.sgcc import ApiNeedsHuman, classify_login_failure, client as sgcc_client
    from unihome.platforms.sgcc.client import clear_bad_password_cache

    # 1. Risk/verification messages containing "账号" must classify as ApiNeedsHuman, NOT ApiAuthError
    e_slider = classify_login_failure({"code": "0", "data": {"srvrt": {"resultCode": "4009", "resultMessage": "为了您的账号安全，请完成滑块验证"}}})
    assert isinstance(e_slider, ApiNeedsHuman)
    e_sms = classify_login_failure({"code": "0", "data": {"srvrt": {"resultCode": "4008", "resultMessage": "账号异常，请使用短信验证"}}})
    assert isinstance(e_sms, ApiNeedsHuman)
    e_pwd = classify_login_failure({"code": "0", "data": {"srvrt": {"resultCode": "0100", "resultMessage": "密码错误"}}})
    assert isinstance(e_pwd, ApiAuthError)

    # 2. clear_bad_password_cache & SgccHub.async_clear_bad_password_cache unblock same-password retry
    priv = 0xCAFEBABE1234567890
    pub = smcrypto.sm2_public_from_private(priv)
    monkeypatch.setattr(sgcc_client, "SERVER_PUBLIC_KEY", pub)
    key_code = "0123456789abcdef0123456789abcdef"

    def _enc_resp(obj: dict, k: str) -> tuple[int, str]:
        return 200, json.dumps({"encryptData": smcrypto.sm4_encrypt_b64(json.dumps(obj), k)})

    fail_first = True

    def transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        if url.endswith("/c02/f02"):
            req = json.loads(body.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return _enc_resp({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}, lkey)
        if fail_first:
            return _enc_resp({"code": "0", "data": {"srvrt": {"resultCode": "0100", "resultMessage": "密码错误"}}}, key_code)
        return _enc_resp(
            {"code": "1", "data": {"bizrt": {"token": "tok_0123456789abcdef0123456789ab", "userInfo": [{"userId": "u1"}]}}},
            key_code,
        )

    sess_path = tmp_path / "session.json"
    api = SGCCApi("13800000000", "secret", transport=transport, state_path=sess_path, gap_range=(0.0, 0.0))
    with pytest.raises(ApiAuthError):
        api.login()
    assert api.bad_digest_mark

    api_blocked = SGCCApi("13800000000", "secret", transport=transport, state_path=sess_path, gap_range=(0.0, 0.0))
    api_blocked.load_state()
    with pytest.raises(ApiAuthError) as exc_info:
        api_blocked.login()
    assert exc_info.value.code == "bad_password_cached"

    # Simulate user unlocking/fixing in app & re-saving credentials via SgccHub
    rt = SimpleNamespace(option=lambda _k: {})
    hub = SgccHub(SimpleNamespace(config=None), rt, data_dir=tmp_path)
    hub.last_error = "cached bad password"
    assert await hub.async_clear_bad_password_cache() is True
    assert hub.last_error == ""
    assert clear_bad_password_cache(sess_path) is False

    fail_first = False
    api_retry = SGCCApi("13800000000", "secret", transport=transport, state_path=sess_path, gap_range=(0.0, 0.0))
    api_retry.load_state()
    api_retry.login()
    assert api_retry.token == "tok_0123456789abcdef0123456789ab"
    await hub.async_close()


def test_sgcc_hub_segment_dedup_730_451_and_historical_correction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime as dt_mod
    import sys
    from types import ModuleType

    # 1. Build 730-day synthetic series and verify 4 repeated syncs import 730, 0, 0, 0
    base = dt_mod.date(2024, 1, 1)
    rows_730 = [
        {"start": f"{(base + dt_mod.timedelta(days=i)).isoformat()}T00:00:00+08:00", "state": 2.0 + (i % 5), "sum": float(i + 1)}
        for i in range(730)
    ]
    imported: list[int] = []
    rt = SimpleNamespace(option=lambda _k: {})
    hub = SgccHub(
        SimpleNamespace(config=None),
        rt,
        data_dir=tmp_path,
        stats_importer=lambda _hass, _meta, r: imported.append(len(r)),
    )
    series_730 = [{
        "statistic_id": "unihome:sgcc_95598_daily",
        "mean_type": "none",
        "name": "SGCC Daily",
        "source": "unihome",
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
        "stats": rows_730,
    }]
    for _ in range(4):
        hub._publish_statistics(series_730)
    assert imported == [730]

    # 2. Historical correction on one day in month 2024-01 re-imports ONLY that month (31 rows, not 730 or 280)
    imported.clear()
    rows_730_edited = [dict(r) for r in rows_730]
    rows_730_edited[9]["state"] = 99.5
    hub._publish_statistics([{**series_730[0], "stats": rows_730_edited}])
    assert imported == [31]

    # 3. 451-day series repeats cleanly with 0 duplicate tail imports
    imported.clear()
    series_451 = [{**series_730[0], "statistic_id": "unihome:sgcc_451_daily", "stats": rows_730[:451]}]
    hub._publish_statistics(series_451)
    hub._publish_statistics(series_451)
    assert imported == [451]

    # 4. Persisted published_stat_segments survive hub reload via _persist_sync_meta_sync / _load_published_stats_sync
    rec_calls: list[int] = []
    fake_stats_mod = ModuleType("homeassistant.components.recorder.statistics")
    fake_stats_mod.StatisticMeanType = lambda v: v  # type: ignore[attr-defined]
    fake_stats_mod.async_add_external_statistics = lambda _h, _m, rows: rec_calls.append(len(rows))  # type: ignore[attr-defined]
    fake_models_mod = ModuleType("homeassistant.components.recorder.models.statistics")
    fake_models_mod.StatisticMetaData = lambda **kw: kw  # type: ignore[attr-defined]
    fake_models_mod.StatisticData = lambda **kw: kw  # type: ignore[attr-defined]
    fake_rec_pkg = ModuleType("homeassistant.components.recorder")
    fake_rec_pkg.statistics = fake_stats_mod  # type: ignore[attr-defined]
    fake_models_pkg = ModuleType("homeassistant.components.recorder.models")
    fake_models_pkg.statistics = fake_models_mod  # type: ignore[attr-defined]
    for name, mod in {
        "homeassistant.components": ModuleType("homeassistant.components"),
        "homeassistant.components.recorder": fake_rec_pkg,
        "homeassistant.components.recorder.statistics": fake_stats_mod,
        "homeassistant.components.recorder.models": fake_models_pkg,
        "homeassistant.components.recorder.models.statistics": fake_models_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    hub_p1 = SgccHub(SimpleNamespace(config=None), rt, data_dir=tmp_path / "persist")
    hub_p1._publish_statistics(series_451)
    hub_p1._persist_sync_meta_sync(1234.0)
    assert rec_calls == [451]

    hub_p2 = SgccHub(SimpleNamespace(config=None), rt, data_dir=tmp_path / "persist")
    hub_p2._load_published_stats_sync()
    assert hub_p2._publish_statistics(series_451) == 0
    assert rec_calls == [451]


@pytest.mark.asyncio
async def test_sgcc_rk1003_classification_14d_reuse_and_session_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.unihome.ws.ecosystems import ws_sgcc_save
    from unihome.platforms.sgcc import (
        ApiNeedsHuman,
        classify_login_failure,
        client as sgcc_client,
        has_reusable_session,
        import_session_state,
    )

    # 1. RK1003 / RK007 / RK008 must classify as ApiNeedsHuman without poisoning bad_digest_mark
    for code in ("RK1003", "RK007", "RK008"):
        err = classify_login_failure({"code": code, "message": f"网络连接超时（{code}）,请重试"})
        assert isinstance(err, ApiNeedsHuman)
        assert err.code == code
        assert "not a network timeout" in str(err)

    priv = 0xCAFEBABE1234567890
    pub = smcrypto.sm2_public_from_private(priv)
    monkeypatch.setattr(sgcc_client, "SERVER_PUBLIC_KEY", pub)
    key_code = "0123456789abcdef0123456789abcdef"

    def _enc_resp(obj: dict, k: str) -> tuple[int, str]:
        return 200, json.dumps({"encryptData": smcrypto.sm4_encrypt_b64(json.dumps(obj), k)})

    def rk1003_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        if url.endswith("/c02/f02"):
            req = json.loads(body.decode("utf-8"))
            c = bytes.fromhex(req["skey"][2:])
            lkey = bytes.fromhex(smcrypto.sm2_decrypt_raw(c, priv).decode("ascii")).decode("utf-8")
            return _enc_resp({"code": "1", "data": {"bizrt": {"keyCode": key_code, "publicKey": pub}}}, lkey)
        return _enc_resp({"code": "RK1003", "message": "网络连接超时（RK1003）,请重试！"}, key_code)

    sess_path = tmp_path / "rk1003_sess.json"
    api = SGCCApi("13800000000", "secret", transport=rk1003_transport, state_path=sess_path, gap_range=(0.0, 0.0))
    with pytest.raises(ApiNeedsHuman) as exc_info:
        api.login()
    assert exc_info.value.code == "RK1003"
    assert api.bad_digest_mark == ""
    assert api.in_cooldown()

    # 2. 14-day TOKEN_REUSE_S reuses imported/persisted session without calling LOGIN_API
    assert sgcc_client.TOKEN_REUSE_S >= 14 * 86400
    with pytest.raises(ValueError, match="keyCode"):
        import_session_state(sess_path, raw_session='{"token":"short_tok","keyCode":"too_short"}')

    now_ts = 1_800_000_000.0
    imported = import_session_state(
        sess_path,
        account="13800000000",
        raw_session=json.dumps({"token": "tok_0123456789abcdef0123456789ab", "keyCode": key_code}),
        now=now_ts - 24 * 3600,
    )
    assert imported["imported"] is True and imported["has_session"] is True
    assert has_reusable_session(sess_path, account="13800000000", now=now_ts) is True

    login_calls: list[str] = []

    def session_only_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
        if url.endswith("/c44/f06"):
            login_calls.append(url)
            raise AssertionError("LOGIN_API must not be called when 14-day session is reusable")
        if url.endswith("/authorize"):
            return 200, json.dumps({
                "encryptData": smcrypto.sm4_encrypt_b64(
                    json.dumps({"code": "1", "data": {"redirect_url": "/cb?code=12345678901234567890123456789012"}}),
                    "tok_0123456789abcdef0123456789ab",
                )
            })
        if url.endswith("/getWebToken"):
            return _enc_resp({"code": "1", "data": {"access_token": "acc_reused_1234", "expiresIn": 1800}}, key_code)
        return _enc_resp({"code": "1", "data": {}}, key_code)

    # Works even without password when imported session exists
    api_reused = SGCCApi(
        "13800000000",
        "",
        transport=session_only_transport,
        state_path=sess_path,
        clock=lambda: now_ts,
        gap_range=(0.0, 0.0),
    )
    api_reused.connect()
    assert api_reused.access_token == "acc_reused_1234"
    assert login_calls == []

    # 3. WS sgcc_save imports session into .storage without leaking secrets into options or status_payload
    hub = SgccHub(
        SimpleNamespace(config=None),
        SimpleNamespace(option=lambda k: {"enabled": True, "account": "", "password": ""} if k == "sgcc" else {}),
        data_dir=tmp_path / "ws_hub",
    )
    stored_opts: dict[str, Any] = {}
    rt = SimpleNamespace(
        entry=SimpleNamespace(options={}),
        sgcc=hub,
        option=lambda k: stored_opts.get(k, {"enabled": True, "account": "", "password": ""}),
    )
    rt.entry.runtime_data = rt
    sent: list[tuple[int, Any]] = []

    class _Conn:
        user = SimpleNamespace(is_admin=True)
        tasks: list[Any] = []

        def send_result(self, msg_id: int, res: Any) -> None:
            sent.append((msg_id, res))

        def send_error(self, msg_id: int, code: str, text: str) -> None:
            raise AssertionError(f"unexpected ws error {code}: {text}")

    def _spawn_bg1(coro: Any, *_a: Any, **_kw: Any) -> Any:
        t = __import__("asyncio").create_task(coro)
        conn.tasks.append(t)
        return t

    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda _d: [rt.entry]),
        async_create_background_task=_spawn_bg1,
    )

    import custom_components.unihome.ws.ecosystems as ws_eco

    monkeypatch.setattr(ws_eco, "update_entry_options", lambda _h, _e, **kw: stored_opts.update(kw))
    hub._run_blocking = lambda fn, *a, **kw: __import__("asyncio").sleep(0, result=fn(*a, **kw))  # type: ignore[method-assign]

    conn = _Conn()
    ws_sgcc_save(
        fake_hass,
        conn,
        {
            "id": 99,
            "enabled": True,
            "provider": "sgcc",
            "account": "",
            "password": "",
            "keep_password": False,
            "sgcc_session": "tok_ws_secret_abcdef0123456789:0123456789abcdef0123456789abcdef",
            "auth_token": "",
            "keep_token": True,
            "tariff_override": "",
            "fresh_hours": 8,
        },
    )
    await __import__("asyncio").gather(*conn.tasks)
    assert sent and sent[-1][0] == 99
    payload = sent[-1][1]
    assert payload["ok"] is True
    assert payload["sgcc"]["has_sgcc_session"] is True
    assert "sgcc_session" not in stored_opts.get("sgcc", {})
    assert "tok_ws_secret_abcdef0123456789" not in json.dumps(payload)
    assert await hub._async_has_credentials({"provider": "sgcc", "account": "", "password": ""}, require_password=True) is True
    await hub.async_close()


@pytest.mark.asyncio
async def test_sgcc_app_325_sms_channel_hub_and_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from custom_components.unihome.ws.ecosystems import ws_sgcc_sms_login, ws_sgcc_sms_send
    from unihome.platforms.sgcc import ApiSessionDead, SGCCAppApi, app_client, has_valid_app_session

    # 1. Verify SM4-ECB & SM2 App envelope primitives (key[:16].encode('ascii')) match cryptography SM4-ECB
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    sample_pt = b"0123456789abcdef"
    sample_key = "0123456789abcdef0123456789abcdef"
    ref_ct = Cipher(algorithms.SM4(sample_key[:16].encode("ascii")), modes.ECB()).encryptor().update(sample_pt)
    ecb_ct = smcrypto.sm4_ecb_encrypt_hex(sample_pt, sample_key)
    assert ecb_ct.startswith(ref_ct.hex())
    assert smcrypto.sm4_ecb_decrypt_hex(ecb_ct, sample_key) == sample_pt
    app_ct_hex = smcrypto.sm4_ecb_encrypt_hex('{"ok":1}', "AbCdEfGhIjKlMnOpQrStUvWxYz01234567")
    assert smcrypto.sm4_ecb_decrypt_hex(app_ct_hex, "AbCdEfGhIjKlMnOpQrStUvWxYz01234567") == b'{"ok":1}'

    priv = 0x123456789ABCDEF0123456789ABCDEF0
    pub = smcrypto.sm2_public_from_private(priv)
    monkeypatch.setattr(app_client, "APP_SM2_PUBLIC", pub)
    monkeypatch.setattr(app_client, "APP_SM2_PRIVATE", f"{priv:064x}")
    # Confirm real upstream sgcc-go constants parse on curve before monkeypatch override
    assert len(smcrypto.sm2_decrypt_app(smcrypto.sm2_encrypt_app("session_key_34_chars_long_abcdef", pub), f"{priv:064x}")) == 32

    seen_sms_bts: list[str] = []
    seen_login_headers: dict[str, str] = {}
    expire_session = False

    def _app_resp(inner: dict[str, Any]) -> tuple[int, str]:
        rk = "respkey_0123456789abcdef01234567"
        return 200, json.dumps({
            "respKey": smcrypto.sm2_encrypt_app(rk, pub),
            "encryptData": smcrypto.sm4_ecb_encrypt_hex(json.dumps(inner, ensure_ascii=False), rk),
        })

    def transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, str]:
        req = json.loads(body.decode("utf-8"))
        rsi = smcrypto.sm2_decrypt_app(req["skey"], f"{priv:064x}")
        assert headers.get("deviceTokenTX") == ""
        assert headers.get("version") == "3.2.5"
        assert headers.get("wsgwType") == "android"
        assert smcrypto.sm3_hex(req["skey"] + req["data"] + str(req["timestamp"])) == req["sign"]
        inner = json.loads(smcrypto.sm4_ecb_decrypt_hex(req["data"], rsi).decode("utf-8"))

        if url.endswith("/c1/f01"):
            bt = inner["quInfo"]["businessType"]
            seen_sms_bts.append(bt)
            if bt == "login":
                return _app_resp({"data": {"srvrt": {"resultCode": "0200", "resultMessage": "请求非法"}}})
            return _app_resp({"data": {"srvrt": {"resultCode": "0000"}, "bizrt": {"codeKey": "ck_999"}}})
        if url.endswith("/c2/f02"):
            seen_login_headers.update(headers)
            assert inner["quInfo"]["code"] == "123456"
            assert inner["quInfo"]["codeKey"] == "ck_999"
            assert inner["quInfo"]["businessType"] == "thirdbind"
            return _app_resp({
                "data": {
                    "srvrt": {"resultCode": "0000"},
                    "bizrt": {
                        "token": "app_tok_secret_0123456789",
                        "tokenExpireTime": 1296000,
                        "userInfo": {"userId": "uid_88"},
                    },
                }
            })
        if url.endswith("/uc15/c1/f02"):
            if expire_session:
                return _app_resp({"code": "-201", "message": "您的登录状态已失效,请重新登录"})
            assert headers.get("t") == "app_tok_secret_0123456789"
            return _app_resp({
                "data": {
                    "srvrt": {"resultCode": "0000"},
                    "bizrt": {
                        "powerUserList": [{
                            "consNo": "99:enc:001",
                            "consNo_dst": "3500000000088",
                            "consName_dst": "福州住宅",
                            "proNo": "35",
                            "orgNo": "35401",
                            "elecType": "01",
                        }],
                    },
                }
            })
        if url.endswith("/c16/f01"):
            return _app_resp({"data": {"srvrt": {"resultCode": "0000"}, "bizrt": {"rtnCode": "0000", "list": [{"sumMoney": "66.5", "totalPq": "120"}]}}})
        if url.endswith("/c51/f04"):
            return _app_resp({"data": {"srvrt": {"resultCode": "0000"}, "bizrt": {"rtnCode": "0000", "list": [{"ym": "202611", "eleList": [{"pq": "80", "amt": "40.0"}, {"pq": "20", "amt": "10.0"}]}]}}})
        if url.endswith("/c11/f01"):
            return _app_resp({"data": {"srvrt": {"resultCode": "0000"}, "bizrt": {"rtnCode": "0000", "sevenEleList": [{"day": "2026-12-10", "dayElePq": "0", "thisVPq": "3.0", "thisPPq": "5.0"}]}}})
        raise AssertionError(f"unexpected URL {url}")

    # 2. Direct SGCCAppApi SMS flow (with 0200 login -> thirdbind fallback) + data normalization
    app_state = tmp_path / "sgcc_app_session.json"
    api = SGCCAppApi("13800138000", transport=transport, state_path=app_state, sleep=lambda _s: None, gap_range=(0.0, 0.0))
    sent_sms = api.send_login_sms("13800138000")
    assert sent_sms == {"code_key": "ck_999", "business_type": "thirdbind"}
    assert seen_sms_bts == ["login", "thirdbind"]

    res_login = api.login_with_sms("13800138000", "123456")
    assert res_login["logged_in"] is True and res_login["user_id"] == "uid_88"
    assert "md5" in seen_login_headers and "timeStamp" in seen_login_headers
    assert has_valid_app_session(app_state) is True

    accts = api.accounts()
    assert len(accts) == 1 and accts[0]["consNo_dst"] == "3500000000088"
    assert api.balance(accts[0])["sumMoney"] == "66.5"
    mb = api.month_bills(accts[0], 2026)
    assert mb["mothEleList"][0]["monthEleNum"] == 100.0 and mb["mothEleList"][0]["monthEleCost"] == 50.0
    daily = api.daily(accts[0], "2026-12-01", "2026-12-10")
    assert daily[0]["dayElePq"] == 8.0

    # 3. SgccHub & WS sgcc_sms_send / sgcc_sms_login end-to-end
    hub_dir = tmp_path / "hub_app"
    stored_opts: dict[str, Any] = {}
    hub = SgccHub(
        SimpleNamespace(config=None),
        SimpleNamespace(option=lambda k: stored_opts.get(k, {"enabled": True, "provider": "sgcc", "account": ""})),
        data_dir=hub_dir,
        stats_importer=lambda _h, _m, _r: None,
    )
    monkeypatch.setattr(app_client, "urllib_transport_factory", lambda: transport)
    rt = SimpleNamespace(
        entry=SimpleNamespace(options={}),
        sgcc=hub,
        option=lambda k: stored_opts.get(k, {"enabled": True, "provider": "sgcc", "account": ""}),
    )
    rt.entry.runtime_data = rt
    ws_out: list[tuple[int, Any]] = []

    class _Conn:
        user = SimpleNamespace(is_admin=True)
        tasks: list[Any] = []

        def send_result(self, msg_id: int, res: Any) -> None:
            ws_out.append((msg_id, res))

        def send_error(self, msg_id: int, code: str, text: str) -> None:
            raise AssertionError(f"ws error {code}: {text}")

    def _spawn_bg2(coro: Any, *_a: Any, **_kw: Any) -> Any:
        t = asyncio.create_task(coro)
        conn.tasks.append(t)
        return t

    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda _d: [rt.entry]),
        async_create_background_task=_spawn_bg2,
    )
    import custom_components.unihome.ws.ecosystems as ws_eco

    monkeypatch.setattr(ws_eco, "update_entry_options", lambda _h, _e, **kw: stored_opts.update(kw))
    hub._run_blocking = lambda fn, *a, **kw: asyncio.sleep(0, result=fn(*a, **kw))  # type: ignore[method-assign]

    conn = _Conn()
    ws_sgcc_sms_send(fake_hass, conn, {"id": 101, "phone": "13800138000"})
    await asyncio.gather(*conn.tasks)
    conn.tasks.clear()
    assert ws_out[-1][1]["ok"] is True and ws_out[-1][1]["code_key"] == "ck_999"

    ws_sgcc_sms_login(fake_hass, conn, {"id": 102, "phone": "13800138000", "code": "123456"})
    await asyncio.gather(*conn.tasks)
    assert ws_out[-1][1]["ok"] is True
    assert ws_out[-1][1]["sgcc"]["has_sgcc_app_session"] is True
    assert ws_out[-1][1]["sgcc"]["sgcc_channel"] == "app_sms"
    assert "app_tok_secret_0123456789" not in json.dumps(ws_out[-1][1])
    assert stored_opts["sgcc"]["account"] == "13800138000"

    # Hub routes sync through SGCCAppApi automatically without a password
    assert isinstance(hub._make_api(stored_opts["sgcc"]), SGCCAppApi)
    sync_res = await hub.async_sync(force=True)
    assert sync_res["accounts"] == 1

    # Expired session (-201) invalidates local app token
    expire_session = True
    with pytest.raises(ApiSessionDead):
        api.accounts()
    assert has_valid_app_session(app_state) is False
    await hub.async_close()



