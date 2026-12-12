"""Tests for State Grid (95598) SM crypto, budget, tariff, statistics, and HA Energy hub."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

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

