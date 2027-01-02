"""Offline unit tests for Round 10 bug fixes across UniHome platform modules."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from unihome.core.bus import EventBus
from unihome.platforms.gree.client import GreeConfig, GreeLanClient
from unihome.platforms.haier.cloud import HaierCredentials, _token_bundle
from unihome.platforms.matter_bridge.client import _normalize_bridge_record
from unihome.platforms.midea import converter as midea_conv
from unihome.platforms.sgcc import app_client as sgcc_app
from unihome.platforms.sgcc import client as sgcc_web
from unihome.platforms.shelly.client import ShellyConfig, ShellyLanClient
from unihome.platforms.shelly.transport import ShellyTransport
from unihome.platforms.yeelight.client import YeelightConfig, YeelightLanClient


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_gen", ["bad", True, float("inf"), float("nan"), {}])
async def test_shelly_poll_device_ignores_invalid_gen(
    monkeypatch: pytest.MonkeyPatch,
    bad_gen: Any,
) -> None:
    bus = EventBus()
    cfg = ShellyConfig(host="192.0.2.10", device_id="shelly1", gen=2)
    transport = ShellyTransport(bus, [cfg])
    dev = next(iter(transport._devices.values()))
    monkeypatch.setattr(
        ShellyLanClient,
        "refresh",
        AsyncMock(
            return_value={
                "gen": bad_gen,
                "info": {"mac": "AABBCCDDEEFF", "model": "SNSW-001P16EU"},
                "status": {"switch:0": {"output": True}},
            }
        ),
    )

    await transport._poll_device(dev)

    assert dev.info.extra["gen"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_sub", ["bad", True, float("inf"), -3, {"x": 1}])
async def test_gree_scan_sanitizes_invalid_sub_cnt(
    monkeypatch: pytest.MonkeyPatch,
    bad_sub: Any,
) -> None:
    client = GreeLanClient(GreeConfig(host="192.0.2.20"))
    monkeypatch.setattr(
        GreeLanClient,
        "_exchange",
        AsyncMock(
            return_value=(
                {"cid": "aabbccddeeff"},
                {"t": "dev", "mac": "aabbccddeeff", "subCnt": bad_sub},
                1,
            )
        ),
    )

    disc = await client.scan()

    assert disc.sub_cnt == 0
    assert client.sub_cnt == 0


@pytest.mark.parametrize("bad_fabrics", ["bad", True, -5, float("inf"), {"n": 1}])
def test_matter_bridge_normalize_sanitizes_fabric_count(bad_fabrics: Any) -> None:
    rec = _normalize_bridge_record(
        {"id": "b1", "name": "Bridge", "fabric_count": bad_fabrics},
        "hamh",
    )

    assert rec["fabric_count"] == 0


@pytest.mark.parametrize("bad_val", ["inf", "nan", True, "bad"])
def test_sgcc_web_session_sanitizes_nonfinite_and_bool_timestamps(
    tmp_path: Path,
    bad_val: Any,
) -> None:
    raw = json.dumps(
        {
            "token": "tok_12345678",
            "keyCode": "0123456789abcdef",
            "bearerDeadline": bad_val,
        }
    )
    parsed = sgcc_web.parse_imported_session(raw)
    assert parsed["bearer_deadline"] == 0.0

    state_file = tmp_path / "sgcc_web.json"
    state_file.write_text(
        json.dumps(
            {
                "account": "acct1",
                "token": "tok_12345678",
                "keyCode": "0123456789abcdef",
                "bearerDeadline": bad_val,
                "cooldownUntil": bad_val,
                "tokenAt": bad_val,
            }
        ),
        encoding="utf-8",
    )

    assert sgcc_web.has_reusable_session(state_file, account="acct1", now=1000.0) is True
    api = sgcc_web.SGCCApi("acct1", "pw", state_path=state_file, clock=lambda: 1000.0)
    api.load_state()
    assert api.bearer_deadline == 0.0
    assert api.cooldown_until == 0.0
    assert api.token_at == 0.0
    assert api.in_cooldown() is False


@pytest.mark.parametrize("bad_exp", [True, "inf", "nan", -10, "bad"])
def test_sgcc_web_renew_bearer_rejects_bool_and_nonfinite_expires_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_exp: Any,
) -> None:
    api = sgcc_web.SGCCApi(
        "acct1",
        "pw",
        state_path=tmp_path / "state.json",
        clock=lambda: 1000.0,
    )
    api.token = "tok_12345678"
    api.key_code = "0123456789abcdef"
    monkeypatch.setattr(
        sgcc_web.SGCCApi,
        "_authorize",
        MagicMock(return_value=({}, "/cb?code=abc123")),
    )
    monkeypatch.setattr(
        sgcc_web.SGCCApi,
        "_post",
        MagicMock(return_value={"data": {"access_token": "acc_xyz", "expiresIn": bad_exp}}),
    )

    assert api._renew_bearer() is True
    assert api.bearer_deadline == 1000.0 + (1800 - sgcc_web.BEARER_SAFETY_S)


@pytest.mark.parametrize("bad_val", ["inf", "nan", True, "bad"])
def test_sgcc_app_session_sanitizes_nonfinite_and_bool_expires_at(
    tmp_path: Path,
    bad_val: Any,
) -> None:
    state_file = tmp_path / "sgcc_app.json"
    state_file.write_text(
        json.dumps(
            {
                "phone": "13800138000",
                "token": "tok_12345678",
                "expiresAt": bad_val,
            }
        ),
        encoding="utf-8",
    )

    api = sgcc_app.SGCCAppApi("13800138000", state_path=state_file, clock=lambda: 5000.0)
    api.load_state()
    assert api.expires_at == 0.0
    assert sgcc_app.has_valid_app_session(state_file, now=5000.0) is True


@pytest.mark.parametrize("bad_exp", [True, "inf", "nan", -5, "bad"])
def test_sgcc_app_login_with_sms_rejects_bool_and_nonfinite_expire_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_exp: Any,
) -> None:
    api = sgcc_app.SGCCAppApi(
        "13800138000",
        state_path=tmp_path / "sgcc_app_login.json",
        clock=lambda: 2000.0,
    )
    api.assoc_id = "assoc_1234567890"
    monkeypatch.setattr(
        sgcc_app.SGCCAppApi,
        "_native_api",
        MagicMock(
            return_value={
                "data": {
                    "srvrt": {"resultCode": "0000"},
                    "bizrt": {
                        "token": "tok_sms_9999",
                        "userId": "u1",
                        "tokenExpireTime": bad_exp,
                    },
                }
            }
        ),
    )

    res = api.login_with_sms("13800138000", "123456", code_key="ck1")

    assert res["expires_at"] == 2000.0 + sgcc_app.APP_TOKEN_FALLBACK_S


@pytest.mark.parametrize("bad_exp", ["bad", True, "inf", "nan"])
def test_haier_credentials_and_token_bundle_sanitize_expiry(bad_exp: Any) -> None:
    creds = HaierCredentials.from_store({"access_token": "a1", "expires_at": bad_exp})
    assert creds.expires_at == 0.0

    bundle = _token_bundle(
        {"access_token": "a1", "expiresIn": bad_exp},
        now=1000.0,
    )
    assert math.isfinite(bundle.expires_at)
    assert bundle.expires_at == 1000.0 + 7200.0


def test_midea_converters_reject_bool_and_nonfinite_inputs() -> None:
    for prop, bad in (
        (midea_conv.MODE, True),
        (midea_conv.FAN_LEVEL, True),
        (midea_conv.TARGET_TEMP, True),
        (midea_conv.TARGET_TEMP, float("nan")),
        (midea_conv.TARGET_TEMP, float("inf")),
    ):
        with pytest.raises(ValueError):
            midea_conv.encode_ac_set({prop: bad})
        with pytest.raises(ValueError):
            midea_conv.encode_cc_set({prop: bad}, is_fe=True)
        with pytest.raises(ValueError):
            midea_conv.encode_cc_set({prop: bad}, is_fe=False)

    # 0.0 temperature must not silently fall back to default 25.0 / 26.0 via `or`.
    ac_zero = midea_conv.encode_ac_set({midea_conv.TARGET_TEMP: 0.0})
    ac_default = midea_conv.encode_ac_set({})
    assert ac_zero != ac_default

    cc_zero = midea_conv.encode_cc_set({midea_conv.TARGET_TEMP: 0.0}, is_fe=False)
    cc_default = midea_conv.encode_cc_set({}, is_fe=False)
    assert cc_zero != cc_default


@pytest.mark.asyncio
async def test_yeelight_read_loop_ignores_boolean_rpc_id() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"id": true, "result": ["bogus"]}\r\n')
    reader.feed_data(b'{"id": 1, "result": ["ok"]}\r\n')
    reader.feed_eof()

    client = YeelightLanClient(YeelightConfig(host="192.0.2.30"))
    client._reader = reader
    fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    client._pending[1] = fut

    await client._read_loop()

    assert fut.done()
    assert fut.result() == ["ok"]
