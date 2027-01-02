"""Pure non-socket tests for Haier LocalKeyRotatedError recovery and error deduplication."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from tests.ha.conftest import hass  # noqa: E402, F401
from unihome.platforms.haier.cloud import HaierCloudError, HaierCredentials  # noqa: E402
from unihome.platforms.haier.uss import HaierUssSession, LocalKeyRotatedError  # noqa: E402


@pytest.mark.asyncio
async def test_try_refresh_key_detects_change_when_callback_hot_updates_in_place() -> None:
    sess = HaierUssSession(
        "192.0.2.10",
        "04E229A94F38",
        "00112233445566778899aabbccddeeff",
        expected_version=5205,
        clock=lambda: 1000.0,
    )

    async def on_refresh(_did: str) -> tuple[str, int]:
        # Simulate HaierAccountManager._async_persist_device_key -> hot_update_key()
        # mutating the session in place before returning.
        sess.local_key = "ffeeddccbbaa99887766554433221100"
        sess.expected_version = 5210
        return sess.local_key, sess.expected_version

    sess._on_key_refresh = on_refresh
    changed = await sess._try_refresh_key()
    assert changed is True
    assert sess.local_key == "ffeeddccbbaa99887766554433221100"
    assert sess.expected_version == 5210


@pytest.mark.asyncio
async def test_supervisor_deduplicates_repeated_localkey_rotated_errors_and_backs_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _DummyWriter:
        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

        def get_extra_info(self, _name: str, default: Any = None) -> Any:
            return default

    async def fake_open_connection(_host: str, _port: int) -> tuple[Any, Any]:
        return object(), _DummyWriter()

    async def fake_handshake(*_args: Any, **_kwargs: Any) -> tuple[int, int, int, int]:
        raise LocalKeyRotatedError(5210, 5205)

    sleeps: list[float] = []
    state_events: list[tuple[bool, Exception | None]] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) >= 5:
            sess._stopped = True
        await real_sleep(0)

    monkeypatch.setattr("unihome.platforms.haier.uss.asyncio.open_connection", fake_open_connection)
    monkeypatch.setattr("unihome.platforms.haier.uss._perform_uss_handshake", fake_handshake)
    monkeypatch.setattr("unihome.platforms.haier.uss.asyncio.sleep", fake_sleep)

    sess = HaierUssSession(
        "192.0.2.10",
        "04E229A94F38",
        "00112233445566778899aabbccddeeff",
        expected_version=5205,
        on_state=lambda up, err: state_events.append((up, err)),
        clock=lambda: 1000.0,
    )
    await sess._supervisor()

    # The exact same (5210, 5205) mismatch is emitted once instead of flooding health.errors.
    assert len(state_events) == 1
    assert state_events[0][0] is False
    assert isinstance(state_events[0][1], LocalKeyRotatedError)
    # After 4 consecutive failures, key rotation backoff relaxes to 300s.
    assert sleeps[:3] == [30.0, 30.0, 30.0]
    assert sleeps[3] == 300.0
    assert sleeps[4] == 300.0


@pytest.mark.asyncio
async def test_haier_account_manager_refresh_local_key_forces_token_refresh_on_gateway_refusal(
    hass: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.haier_cloud import INJECT_HAIER_CLOUD, HaierAccountManager

    entry = SimpleNamespace(
        entry_id="entry-haier-rot",
        options={
            "haier": {
                "enabled": True,
                "devices": [
                    {
                        "host": "192.0.2.10",
                        "port": 56800,
                        "mac": "04E229A94F38",
                        "key": "00112233445566778899aabbccddeeff",
                        "localkey_version": 5205,
                    }
                ],
            }
        },
        runtime_data=None,
    )
    monkeypatch.setattr(
        hass.config_entries,
        "async_update_entry",
        lambda ent, options=None, **_kw: setattr(ent, "options", dict(options or {})),
    )

    class _StaleTokenCloud:
        def __init__(self) -> None:
            self.fetch_tokens: list[str] = []

        async def ensure_access_token(self, creds: HaierCredentials) -> tuple[str, HaierCredentials, bool]:
            if creds.expires_at <= 1.0:
                upd = HaierCredentials(
                    access_token="fresh-tok",
                    refresh_token=creds.refresh_token,
                    client_id=creds.client_id,
                    expires_at=9_999_999_999.0,
                )
                return upd.access_token, upd, True
            return creds.access_token, creds, False

        async def fetch_local_key(self, creds: HaierCredentials, _did: str) -> tuple[str, int | None]:
            self.fetch_tokens.append(creds.access_token)
            if creds.access_token == "stale-tok":
                raise HaierCloudError("haier_key", "gateway devLocalkey refused (errNo=-10004)")
            return "ffeeddccbbaa99887766554433221100", 5210

    cloud = _StaleTokenCloud()
    hass.data.setdefault(DOMAIN, {})[INJECT_HAIER_CLOUD] = cloud
    mgr = HaierAccountManager(hass, entry)
    await mgr._save_creds(
        HaierCredentials(
            access_token="stale-tok",
            refresh_token="valid-rtok",
            client_id="cid-1",
            expires_at=9_999_999_999.0,
        )
    )

    res = await mgr.async_refresh_local_key("04E229A94F38")
    assert res == ("ffeeddccbbaa99887766554433221100", 5210)
    assert cloud.fetch_tokens == ["stale-tok", "fresh-tok"]
    assert entry.options["haier"]["devices"][0]["localkey_version"] == 5210


@pytest.mark.asyncio
async def test_ensure_access_token_falls_back_from_wxapp_to_oauth_and_classifies_invalid_token() -> None:
    from unihome.platforms.haier.cloud import HaierCloudClient, _extract_data

    with pytest.raises(HaierCloudError) as exc_info:
        _extract_data({"retCode": "99999", "retInfo": "无效token"})
    assert exc_info.value.code == "haier_auth"

    cli = HaierCloudClient(session=None)
    tried: list[str] = []

    async def fake_refresh(creds: HaierCredentials) -> HaierCredentials:
        tried.append(creds.app_source)
        if creds.app_source != "oauth":
            raise HaierCloudError("haier_auth", "授权异常或失败")
        return HaierCredentials(
            access_token="oauth-fresh-tok",
            refresh_token="oauth-fresh-rtok",
            client_id=creds.client_id,
            app_source="oauth",
            expires_at=9_999_999_999.0,
        )

    cli.refresh_tokens = fake_refresh  # type: ignore[method-assign]
    tok, upd, changed = await cli.ensure_access_token(
        HaierCredentials(
            access_token="old-tok",
            refresh_token="oauth-rtok",
            client_id="MacOSX2620arm641766677509223",
            app_source="wxapp",
            expires_at=1.0,
        ),
        now=1000.0,
    )
    assert changed is True
    assert tok == "oauth-fresh-tok"
    assert upd.app_source == "oauth"
    assert tried == ["wxapp", "oauth"]


def test_extract_external_haier_creds_defaults_oauth_when_client_id_without_password() -> None:
    from custom_components.unihome.ecosystems.haier_cloud import _extract_external_haier_creds

    fake_entry = SimpleNamespace(
        title="haier:13800001234",
        data={
            "account": {
                "token": "t1",
                "refresh_token": "r1",
                "client_id": "MacOSX2620arm641766677509223",
                "expires_at": 1798689576.0,
            }
        },
    )
    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda dom: [fake_entry] if dom == "haier" else [])
    )
    creds = _extract_external_haier_creds(fake_hass)
    assert creds is not None
    assert creds.app_source == "oauth"

