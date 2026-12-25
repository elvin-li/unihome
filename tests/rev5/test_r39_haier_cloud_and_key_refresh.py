"""Clean-room tests for Haier cloud auth, localKey refresh, UDP 7083 sweep, and WS handlers."""

from __future__ import annotations



import asyncio
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from tests.ha.conftest import harness, hass, spec_loader, ws  # noqa: E402, F401
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import PropKey, PropValue  # noqa: E402
from unihome.platforms.haier.cloud import (  # noqa: E402
    APP_SOURCES,
    DEFAULT_APP_ID,
    OAUTH_REFRESH_APP_ID,
    TOKEN_REFRESH_MARGIN_S,
    HaierCloudClient,
    HaierCloudDevice,
    HaierCloudError,
    HaierCredentials,
    _sign_request,
)
from unihome.platforms.haier.protocol import HaierProtocolError  # noqa: E402
from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport  # noqa: E402
from unihome.platforms.haier.uss import (  # noqa: E402
    INFO_HELLO_RESP,
    TYPE_BYTE_V2,
    HaierUssSession,
    async_udiscovery_sweep,
    build_udiscovery_query,
    decode_uss,
    encode_uss,
    parse_udiscovery_reply,
)
from unihome.transports.base import NotSupported  # noqa: E402
SECRET_PW = "haier-super-secret-pw-123"
SECRET_ATOK = "at-secret-token-abcdef987654"
SECRET_RTOK = "rt-secret-refresh-zyxwv12345"
SECRET_LKEY = "00112233445566778899aabbccddeeff"
NEW_LKEY = "ffeeddccbbaa99887766554433221100"
class _FakeStreamContent:
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]
class _FakeResponse:
    def __init__(self, status: int, body: bytes | str | dict[str, Any]) -> None:
        self.status = status
        if isinstance(body, dict):
            raw = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = body
        self.content = _FakeStreamContent(raw)

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None
class _FakeHttpSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        res = self._handler(method, url, kwargs)
        if isinstance(res, Exception):
            raise res
        return res
def _build_udiscovery_reply(
    *,
    device_id: str = "04E229A94F38",
    host: str = "192.0.2.77",
    port: int = 56800,
    sdk_version: str = "2.0.0",
    fw1: str = "1.2.3",
    fw2: str = "4.5.6",
    protocol_tag: str = "uSSv2",
    cloud_state: int = 1,
    cmd: int = 0x684D,
) -> bytes:
    buf = bytearray(0x135)
    buf[0:5] = b"Haier"
    struct.pack_into(">I", buf, 5, cmd)
    did_b = device_id.encode("ascii")[:16]
    buf[0x15 : 0x15 + len(did_b)] = did_b
    buf[0x25:0x45] = b"\xaa" * 32
    struct.pack_into(">I", buf, 0x45, 1)
    buf[0x49] = 0x03
    buf[0x4A] = 4
    struct.pack_into(">I", buf, 0x4B, cloud_state)
    host_b = host.encode("ascii")[:16]
    buf[0xE5 : 0xE5 + len(host_b)] = host_b
    struct.pack_into(">H", buf, 0xF5, port)
    sdk_b = sdk_version.encode("ascii")[:5]
    buf[0xFD : 0xFD + len(sdk_b)] = sdk_b
    fw1_b = fw1.encode("ascii")[:8]
    fw2_b = fw2.encode("ascii")[:8]
    buf[0x105 : 0x105 + len(fw1_b)] = fw1_b
    buf[0x10D : 0x10D + len(fw2_b)] = fw2_b
    pt_b = protocol_tag.encode("ascii")[:32]
    buf[0x115 : 0x115 + len(pt_b)] = pt_b
    return bytes(buf)
def _assert_no_secrets(obj: Any) -> None:
    text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    for sec in (SECRET_PW, SECRET_ATOK, SECRET_RTOK, SECRET_LKEY, NEW_LKEY):
        assert sec not in text
async def test_haier_cloud_client_auth_devices_key_errors_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(method: str, url: str, kw: dict[str, Any]) -> _FakeResponse:
        if url.endswith("/api-gw/oauthserver/account/v1/login"):
            assert method == "POST"
            assert kw["json"]["username"] == "alice@example.com"
            assert kw["json"]["password"] == SECRET_PW
            hdrs = kw["headers"]
            assert hdrs["appId"] == APP_SOURCES["app"][0]
            assert hdrs["appKey"] == APP_SOURCES["app"][1]
            assert hdrs["sign"] == _sign_request(
                APP_SOURCES["app"][0],
                APP_SOURCES["app"][1],
                hdrs["timestamp"],
                url,
                json.dumps(kw["json"]),
            )
            return _FakeResponse(
                200,
                {
                    "retCode": "00000",
                    "data": {
                        "tokenInfo": {
                            "accountToken": SECRET_ATOK,
                            "refreshToken": SECRET_RTOK,
                            "expiresIn": 3600,
                        }
                    },
                },
            )
        if url.endswith("/api-gw/oauthserver/account/v1/refreshToken"):
            assert kw["json"]["refreshToken"] == SECRET_RTOK
            return _FakeResponse(
                200,
                {
                    "retCode": "00000",
                    "data": {
                        "tokenInfo": {
                            "accountToken": f"{SECRET_ATOK}-v2",
                            "expiresIn": 7200,
                        }
                    },
                },
            )
        if url.endswith("/api-gw/ha/se/account/refresh/token"):
            assert kw["json"]["grantType"] == "refresh_token"
            assert kw["headers"]["appId"] == OAUTH_REFRESH_APP_ID
            return _FakeResponse(
                200,
                {
                    "retCode": "00000",
                    "data": {
                        "accessToken": f"{SECRET_ATOK}-oauth",
                        "expiresIn": 86400,
                    },
                },
            )
        if url.endswith("/uds/v1/protected/deviceinfos"):
            assert method == "GET"
            assert kw["headers"]["accessToken"] == SECRET_ATOK
            return _FakeResponse(
                200,
                {
                    "retCode": "00000",
                    "deviceinfos": [
                        {
                            "deviceId": "04e229a94f38",
                            "deviceName": "Heat Pump",
                            "deviceModel": "LHPA200-1.0HU1",
                            "productCode": "P100",
                            "isOnline": True,
                            "wifiType": "uplus",
                        },
                        {"deviceId": "", "deviceName": "skip"},
                    ],
                },
            )
        return _FakeResponse(404, {})

    sess = _FakeHttpSession(handler)
    client = HaierCloudClient(sess)

    creds = await client.login_password("alice@example.com", SECRET_PW, client_id="cid-1")
    assert creds.access_token == SECRET_ATOK
    assert creds.refresh_token == SECRET_RTOK
    assert creds.client_id == "cid-1"
    assert creds.username == "alice@example.com"
    assert creds.password == SECRET_PW
    assert creds.app_source == "app"
    assert creds.account_hint == "al***@example.com"
    assert DEFAULT_APP_ID == APP_SOURCES["wxapp"][0]

    pub = creds.to_public_dict()
    assert pub["logged_in"] is True
    assert pub["has_refresh_token"] is True
    assert pub["has_password"] is True
    assert pub["account_hint"] == "al***@example.com"
    _assert_no_secrets(pub)

    # OAuth-sourced credentials route refresh to OAuth endpoint.
    oauth_creds = HaierCredentials(refresh_token=SECRET_RTOK, client_id="cid-oauth", app_source="oauth", expires_at=1.0)
    oauth_upd = await client.refresh_tokens(oauth_creds)
    assert oauth_upd.access_token == f"{SECRET_ATOK}-oauth"

    # When refresh_tokens fails and password was saved, ensure_access_token falls back to login_password.
    class _FailRefreshThenLogin(_FakeHttpSession):
        pass

    fallback_sess = _FailRefreshThenLogin(
        lambda m, u, kw: _FakeResponse(401, {})
        if u.endswith("/refreshToken")
        else handler(m, u, kw)
    )
    fb_client = HaierCloudClient(fallback_sess)
    expired_creds = HaierCredentials(
        access_token="expired",
        refresh_token=SECRET_RTOK,
        client_id="cid-1",
        app_source="app",
        expires_at=1.0,
        username="alice@example.com",
        password=SECRET_PW,
    )
    fb_tok, fb_upd, fb_chg = await fb_client.ensure_access_token(expired_creds, now=9999.0)
    assert fb_chg is True and fb_tok == SECRET_ATOK and fb_upd.password == SECRET_PW

    # Active token skips refresh_tokens HTTP request.
    tok, same, changed = await client.ensure_access_token(creds, now=creds.expires_at - TOKEN_REFRESH_MARGIN_S - 10)
    assert tok == SECRET_ATOK and same is creds and changed is False

    # Expiring token triggers refresh_tokens automatically and preserves fallback refresh_token.
    tok2, upd, changed2 = await client.ensure_access_token(creds, now=creds.expires_at - 10)
    assert changed2 is True
    assert tok2 == f"{SECRET_ATOK}-v2"
    assert upd.refresh_token == SECRET_RTOK

    devs = await client.list_devices(creds)
    assert devs == [
        HaierCloudDevice(
            device_id="04E229A94F38",
            name="Heat Pump",
            model="LHPA200-1.0HU1",
            product_code="P100",
            online=True,
            wifi_type="uplus",
        )
    ]

    # fetch_local_key delegates to fetch_china_local_key and maps protocol/network failures.
    async def fake_fetch_key(token: str, did: str, **_kw: Any) -> tuple[str, int | None]:
        assert token == SECRET_ATOK and did == "04E229A94F38"
        return SECRET_LKEY, 4

    monkeypatch.setattr("unihome.platforms.haier.cloud.fetch_china_local_key", fake_fetch_key)
    assert await client.fetch_local_key(creds, "04E229A94F38") == (SECRET_LKEY, 4)

    async def fail_fetch_key(*_a: Any, **_kw: Any) -> tuple[str, int | None]:
        raise HaierProtocolError("gateway refused")

    monkeypatch.setattr("unihome.platforms.haier.cloud.fetch_china_local_key", fail_fetch_key)
    with pytest.raises(HaierCloudError) as key_err:
        await client.fetch_local_key(creds, "04E229A94F38")
    assert key_err.value.code == "haier_key"
    _assert_no_secrets(str(key_err.value))
    _assert_no_secrets(repr(key_err.value))

    # Missing credentials and error classification checks never leak secrets.
    with pytest.raises(HaierCloudError) as cfg_err:
        await client.login_password("", SECRET_PW)
    assert cfg_err.value.code == "haier_config"
    _assert_no_secrets(f"{cfg_err.value!s} {cfg_err.value!r}")

    with pytest.raises(HaierCloudError) as miss_rt_err:
        await client.refresh_tokens(HaierCredentials())
    assert miss_rt_err.value.code == "haier_auth"

    with pytest.raises(HaierCloudError) as exp_err:
        await client.ensure_access_token(HaierCredentials())
    assert exp_err.value.code == "haier_auth"

    # Error classification across HTTP/retCode/JSON/size/timeout/ClientError.
    scenarios: list[tuple[Any, str]] = [
        (_FakeResponse(401, {}), "haier_auth"),
        (_FakeResponse(403, {}), "haier_auth"),
        (_FakeResponse(500, {}), "haier_http"),
        (_FakeResponse(200, {"retCode": "1002", "retInfo": "bad token"}), "haier_auth"),
        (_FakeResponse(200, {"retCode": "9999", "retInfo": "server busy"}), "haier_http"),
        (_FakeResponse(200, b"not-json"), "haier_bad_reply"),
        (_FakeResponse(200, b"x" * 260_000), "haier_bad_reply"),
        (TimeoutError("boom"), "haier_timeout"),
        (aiohttp.ClientError(f"conn error {SECRET_PW} {SECRET_ATOK} {SECRET_RTOK}"), "haier_http"),
    ]
    for outcome, expected_code in scenarios:
        bad_client = HaierCloudClient(_FakeHttpSession(lambda *_a, _o=outcome: _o))
        with pytest.raises(HaierCloudError) as err:
            await bad_client.login_password("alice@example.com", SECRET_PW)
        assert err.value.code == expected_code
        _assert_no_secrets(str(err.value))
        _assert_no_secrets(repr(err.value))
async def test_async_udiscovery_sweep_parses_replies_and_ignores_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[bytes, tuple[str, int]]] = []
    closed: list[bool] = []

    pkt_explicit = _build_udiscovery_reply(
        device_id="04E229A94F38",
        host="192.0.2.77",
        port=56800,
        sdk_version="2.0.0",
        fw1="1.2.3",
        fw2="4.5.6",
        protocol_tag="uSSv2",
        cloud_state=1,
    )
    pkt_peer_host = _build_udiscovery_reply(
        device_id="AABBCCDDEEFF",
        host="",
        port=0,
    )
    pkt_bad_cmd = _build_udiscovery_reply(cmd=0x1111)

    class _FakeTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent.append((data, addr))

        def close(self) -> None:
            closed.append(True)

    loop = asyncio.get_running_loop()

    async def fake_create_datagram_endpoint(factory: Any, **_kw: Any) -> tuple[_FakeTransport, Any]:
        proto = factory()
        proto.datagram_received(b"short", ("192.0.2.2", 7083))
        proto.datagram_received(pkt_bad_cmd, ("192.0.2.3", 7083))
        proto.datagram_received(pkt_explicit, ("192.0.2.77", 7083))
        proto.datagram_received(pkt_peer_host, ("192.0.2.88", 7083))
        proto.datagram_received(pkt_explicit, ("192.0.2.77", 7083))
        return _FakeTransport(), proto

    monkeypatch.setattr(loop, "create_datagram_endpoint", fake_create_datagram_endpoint)

    assert parse_udiscovery_reply(b"short") is None
    assert parse_udiscovery_reply(pkt_bad_cmd) is None

    found = await async_udiscovery_sweep(port=7083, timeout=0.05)
    assert sent == [(build_udiscovery_query(), ("255.255.255.255", 7083))]
    assert closed == [True]
    by_id = {d.device_id: d for d in found}
    assert set(by_id) == {"04E229A94F38", "AABBCCDDEEFF"}
    assert by_id["04E229A94F38"].host == "192.0.2.77"
    assert by_id["04E229A94F38"].port == 56800
    assert by_id["04E229A94F38"].firmware == ("1.2.3", "4.5.6")
    assert by_id["04E229A94F38"].protocol_tag == "uSSv2"
    assert by_id["04E229A94F38"].sdk_version == "2.0.0"
    assert by_id["04E229A94F38"].cloud_state == 1
    assert by_id["AABBCCDDEEFF"].host == "192.0.2.88"
    assert by_id["AABBCCDDEEFF"].port == 56800
async def test_uss_session_on_key_refresh_rate_limit_and_transport_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Local TCP server returns localKey version 2 on handshake to trigger rotation error.
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            chunk = await reader.read(1024)
            if chunk:
                msg, _ = decode_uss(chunk)
                writer.write(
                    encode_uss(
                        INFO_HELLO_RESP,
                        msg.sn,
                        struct.pack(">II", 1, 2),
                        type_byte=TYPE_BYTE_V2,
                        session=99,
                    )
                )
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    fake_now = [1000.0]
    refresh_calls: list[str] = []
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fast_sleep(delay: float) -> None:
        sleeps.append(delay)
        await real_sleep(0)

    monkeypatch.setattr("unihome.platforms.haier.uss.asyncio.sleep", fast_sleep)

    async def on_refresh(did: str) -> tuple[str, int] | None:
        refresh_calls.append(did)
        if len(refresh_calls) == 1:
            return NEW_LKEY, 2
        return NEW_LKEY, 3

    sess = HaierUssSession(
        "127.0.0.1",
        "04E229A94F38",
        SECRET_LKEY,
        port=port,
        timeout=1.0,
        expected_version=1,
        on_key_refresh=on_refresh,
        clock=lambda: fake_now[0],
    )
    try:
        # Step 1: initial mismatch triggers first key refresh immediately (0.2s delay).
        sess.start()
        for _ in range(30):
            if len(refresh_calls) >= 1 and len(sleeps) >= 1:
                break
            await real_sleep(0.005)
        assert refresh_calls == ["04E229A94F38"]
        assert sess.local_key == NEW_LKEY
        assert sess.expected_version == 2
        assert sleeps[0] == 0.2
        await sess.stop()

        # Step 2: mismatch within 120s is rate-limited (no callback invocation, 30s backoff).
        sleeps.clear()
        sess.expected_version = 1
        fake_now[0] += 60.0
        sess.start()
        for _ in range(30):
            if sleeps:
                break
            await real_sleep(0.005)
        assert refresh_calls == ["04E229A94F38"]
        assert sleeps[0] == 30.0
        await sess.stop()

        # Step 3: once >=120s elapses, on_key_refresh is invoked again.
        sleeps.clear()
        fake_now[0] += 60.0
        sess.start()
        for _ in range(30):
            if len(refresh_calls) >= 2:
                break
            await real_sleep(0.005)
        assert refresh_calls == ["04E229A94F38", "04E229A94F38"]
        assert sess.expected_version == 3
    finally:
        await sess.stop()
        server.close()
        await server.wait_closed()

    # Verify HaierLanTransport.hot_update_key and send_raw_attrs.
    bus = EventBus()
    cfg = HaierLanConfig(host="192.0.2.77", mac="04E229A94F38", key=SECRET_LKEY, localkey_version=1)
    tr = HaierLanTransport(bus, [cfg])
    did = "haier:04E229A94F38"
    live_sess = HaierUssSession("192.0.2.77", "04E229A94F38", SECRET_LKEY, expected_version=1)
    tr._devs[did].session = live_sess

    assert tr.hot_update_key("04:E2:29:A9:4F:38", NEW_LKEY, 5) is True
    assert tr._devs[did].cfg.key == NEW_LKEY and tr._devs[did].cfg.localkey_version == 5
    assert live_sess.local_key == NEW_LKEY and live_sess.expected_version == 5
    assert tr.hot_update_key("unknown-dev", NEW_LKEY, 6) is False

    written: list[tuple[PropKey, Any]] = []

    async def fake_set_props(pairs: Any) -> list[PropValue]:
        out: list[PropValue] = []
        for pk, val in pairs:
            written.append((pk, val))
            out.append(PropValue(key=pk, value=val, code=0))
        return out

    tr.set_props = fake_set_props  # type: ignore[method-assign]
    res = await tr.send_raw_attrs(did, {"power": True, "target_temp": 55.0})
    assert [(pv.key, pv.value) for pv in res] == [
        (PropKey(did, 2, 1), True),
        (PropKey(did, 2, 3), 55.0),
    ]
    with pytest.raises(NotSupported):
        await tr.send_raw_attrs("haier:missing", {"power": True})
    with pytest.raises(NotSupported):
        await tr.send_raw_attrs(did, {"nonexistent_attr": 1})
async def test_haier_account_manager_store_login_sync_refresh_and_logout(
    hass: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.haier_cloud import (
        INJECT_HAIER_CLOUD,
        STORE_KEY,
        HaierAccountManager,
        haier_manager,
    )

    hot_updates: list[tuple[str, str, int | None]] = []

    class _FakeHaierTransport:
        def hot_update_key(self, dev: str, key: str, vers: int | None = None) -> bool:
            hot_updates.append((dev, key, vers))
            return True

    entry = SimpleNamespace(
        entry_id="entry-haier-1",
        options={"haier": {"enabled": False, "devices": []}},
        runtime_data=None,
    )
    monkeypatch.setattr(
        hass.config_entries,
        "async_update_entry",
        lambda ent, options=None, **_kw: setattr(ent, "options", dict(options or {})),
    )

    class _FakeCloud:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def login_password(self, username: str, password: str, **_kw: Any) -> HaierCredentials:
            self.calls.append("login_password")
            return HaierCredentials(
                access_token=SECRET_ATOK,
                refresh_token=SECRET_RTOK,
                client_id="cid-mgr",
                expires_at=9_999_999_999.0,
                account_hint="138****5678",
            )

        async def refresh_tokens(self, creds: HaierCredentials) -> HaierCredentials:
            self.calls.append("refresh_tokens")
            return HaierCredentials(
                access_token=f"{SECRET_ATOK}-refreshed",
                refresh_token=creds.refresh_token,
                client_id=creds.client_id,
                expires_at=9_999_999_999.0,
                account_hint=creds.account_hint,
            )

        async def ensure_access_token(self, creds: HaierCredentials) -> tuple[str, HaierCredentials, bool]:
            self.calls.append("ensure_access_token")
            return creds.access_token, creds, False

        async def list_devices(self, creds: HaierCredentials) -> list[HaierCloudDevice]:
            self.calls.append("list_devices")
            return [
                HaierCloudDevice("04E229A94F38", "Hot Water", "LHPA200-1.0HU1", online=True),
            ]

        async def fetch_local_key(self, creds: HaierCredentials, did: str) -> tuple[str, int | None]:
            self.calls.append(f"fetch_local_key:{did}")
            return NEW_LKEY, 7

    fake_cloud = _FakeCloud()
    hass.data.setdefault(DOMAIN, {})[INJECT_HAIER_CLOUD] = fake_cloud

    mgr = haier_manager(hass, entry)
    assert haier_manager(hass, entry) is mgr

    # Password login persists to Store and returns redacted public dict.
    pub = await mgr.async_login(username="13800135678", password=SECRET_PW)
    assert pub["logged_in"] is True
    assert pub["has_refresh_token"] is True
    assert pub["account_hint"] == "138****5678"
    _assert_no_secrets(pub)
    assert hass.data["_stores"][STORE_KEY][entry.entry_id]["refresh_token"] == SECRET_RTOK

    # Clearing in-memory cache verifies Store reload on a new manager instance.
    hass.data[DOMAIN]["_haier_account"].clear()
    mgr_reloaded = HaierAccountManager(hass, entry)
    status_reloaded = await mgr_reloaded.async_status()
    assert status_reloaded["logged_in"] is True
    assert status_reloaded["has_refresh_token"] is True
    assert status_reloaded["account_hint"] == "138****5678"
    _assert_no_secrets(status_reloaded)

    # Refresh token login (without access_token) calls refresh_tokens; access_token login seeds directly.
    await mgr.async_login(refresh_token=SECRET_RTOK, username="13800135678")
    assert "refresh_tokens" in fake_cloud.calls
    tok_pub = await mgr.async_login(access_token=SECRET_ATOK, username="user@example.com")
    assert tok_pub["logged_in"] is True and tok_pub["has_refresh_token"] is False
    with pytest.raises(HaierCloudError):
        await mgr.async_login()

    # Sync combines LAN UDP discovery + cloud inventory + localKey fetch and hot-updates transport.
    async def fake_sweep(*_a: Any, **_kw: Any) -> list[Any]:
        return [
            SimpleNamespace(device_id="04E229A94F38", host="192.0.2.77", port=56800),
        ]

    monkeypatch.setattr("custom_components.unihome.ecosystems.haier_cloud.async_udiscovery_sweep", fake_sweep)
    rt = SimpleNamespace(
        applied_options={},
        stack=SimpleNamespace(transports=[_FakeHaierTransport()]),
    )
    entry.runtime_data = rt
    sync_res = await mgr.async_sync_devices(rt)
    assert sync_res["ok"] is True
    assert sync_res["haier_lan"][0]["has_key"] is True
    assert sync_res["haier_lan"][0]["localkey_version"] == 7
    assert "key" not in sync_res["haier_lan"][0]
    _assert_no_secrets(sync_res)
    assert entry.options["haier"]["devices"][0]["key"] == NEW_LKEY
    assert hot_updates[-1] == ("04E229A94F38", NEW_LKEY, 7)

    # Key rotation recovery updates options, applied_options, and live transport.
    hot_updates.clear()
    refreshed = await mgr.async_refresh_local_key("04:E2:29:A9:4F:38")
    assert refreshed == (NEW_LKEY, 7)
    assert rt.applied_options["haier"]["devices"][0]["localkey_version"] == 7
    assert hot_updates == [("04E229A94F38", NEW_LKEY, 7)]

    # Logout clears stored tokens cleanly and marks detached_external=True.
    out = await mgr.async_logout()
    assert out["logged_in"] is False and out["has_refresh_token"] is False
    assert hass.data["_stores"][STORE_KEY][entry.entry_id]["access_token"] == ""
    assert hass.data["_stores"][STORE_KEY][entry.entry_id]["refresh_token"] == ""
    assert hass.data["_stores"][STORE_KEY][entry.entry_id]["detached_external"] is True


async def test_external_haier_entry_sync_and_retention_after_uninstall(hass: Any) -> None:
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.haier_cloud import STORE_KEY, HaierAccountManager

    ext_entry = SimpleNamespace(
        entry_id="haier-ext-1",
        domain="haier",
        title="Haier: 13656037822",
        data={
            "account": {
                "token": SECRET_ATOK,
                "refresh_token": SECRET_RTOK,
                "client_id": "cid-ext",
                "app_source": "wxapp",
                "expires_at": 5000.0,
            }
        },
        options={},
    )
    hass.config_entries.entries["haier-ext-1"] = ext_entry
    entry = SimpleNamespace(entry_id="unihome-e1", options={}, runtime_data=None)

    mgr = HaierAccountManager(hass, entry)
    st1 = await mgr.async_status()
    assert st1["logged_in"] is True
    assert st1["external_haier_detected"] is True
    assert st1["client_id"] == "cid-ext"
    assert st1["account_hint"] == "136****7822"
    _assert_no_secrets(st1)
    assert hass.data["_stores"][STORE_KEY]["unihome-e1"]["refresh_token"] == SECRET_RTOK

    # Removing external haier entry keeps stored UniHome credentials intact.
    hass.config_entries.entries.pop("haier-ext-1", None)
    hass.data[DOMAIN]["_haier_account"].clear()
    mgr2 = HaierAccountManager(hass, entry)
    st2 = await mgr2.async_status()
    assert st2["logged_in"] is True
    assert st2["external_haier_detected"] is False
    assert st2["client_id"] == "cid-ext"

    # Explicit logout stays logged out even if external haier entry reappears.
    hass.config_entries.entries["haier-ext-1"] = ext_entry
    out = await mgr2.async_logout()
    assert out["logged_in"] is False
    hass.data[DOMAIN]["_haier_account"].clear()
    st3 = await HaierAccountManager(hass, entry).async_status()
    assert st3["logged_in"] is False


async def test_ws_haier_probe_actions_and_ws_haier_save_validation(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.haier_cloud import INJECT_HAIER_CLOUD

    entry = await harness.setup()

    class _FakeWsCloud:
        async def login_password(self, username: str, password: str, **_kw: Any) -> HaierCredentials:
            if password == "bad":
                raise HaierCloudError("haier_auth", "invalid password")
            return HaierCredentials(
                access_token=SECRET_ATOK,
                refresh_token=SECRET_RTOK,
                client_id="ws-cid",
                expires_at=9_999_999_999.0,
                account_hint="al***@example.com",
            )

        async def ensure_access_token(self, creds: HaierCredentials) -> tuple[str, HaierCredentials, bool]:
            return creds.access_token, creds, False

        async def list_devices(self, creds: HaierCredentials) -> list[HaierCloudDevice]:
            return [HaierCloudDevice("04E229A94F38", "Heater", "LHPA200-1.0HU1", online=True)]

        async def fetch_local_key(self, creds: HaierCredentials, did: str) -> tuple[str, int | None]:
            return SECRET_LKEY, 3

    hass.data.setdefault(DOMAIN, {})[INJECT_HAIER_CLOUD] = _FakeWsCloud()

    async def fake_sweep(*_a: Any, **_kw: Any) -> list[Any]:
        return [
            SimpleNamespace(
                device_id="04E229A94F38",
                host="192.0.2.77",
                port=56800,
                firmware=("1.0",),
                protocol_tag="uSSv2",
                sdk_version="2.0.0",
            )
        ]

    monkeypatch.setattr("custom_components.unihome.ecosystems.haier_cloud.async_udiscovery_sweep", fake_sweep)

    probed_args: list[dict[str, Any]] = []

    async def fake_probe_haier_lan(**kwargs: Any) -> dict[str, Any]:
        probed_args.append(kwargs)
        return {"ok": True, "protocol": "uss", "attrs": {"power": True}}

    monkeypatch.setattr("unihome.platforms.haier.probe_haier_lan", fake_probe_haier_lan)

    # ws_haier_save: validation rejects port=0 and port=True.
    _c, _i, err_zero = await ws("unihome/haier_save", host="192.0.2.77", port=0)
    assert err_zero[0] == "invalid_args"
    _c, _i, err_bool = await ws("unihome/haier_save", host="192.0.2.77", port=True)
    assert err_bool[0] in ("invalid_args", "invalid_format")

    # ws_haier_save: saves device + localkey_version and redacts key in response.
    _c, _i, saved = await ws(
        "unihome/haier_save",
        host="192.0.2.77",
        port=56800,
        mac="04E229A94F38",
        key=SECRET_LKEY,
        localkey_version=3,
        name="Water Heater",
    )
    assert saved["ok"] is True
    assert saved["haier_lan"][0]["has_key"] is True
    assert saved["haier_lan"][0]["localkey_version"] == 3
    _assert_no_secrets(saved)
    await hass.async_block_till_done()

    # Probe resolves masked key "***" from stored options.
    _c, _i, probe_res = await ws("unihome/haier_probe", action="probe", host="192.0.2.77", key="***")
    assert probe_res["ok"] is True
    assert probed_args[-1]["key"] == SECRET_LKEY

    # Discover, account_status, login (error + success), sync, logout actions.
    _c, _i, disc_res = await ws("unihome/haier_probe", action="discover")
    assert disc_res["ok"] is True and disc_res["discovered"][0]["device_id"] == "04E229A94F38"

    _c, _i, st_res = await ws("unihome/haier_probe", action="account_status")
    assert st_res["ok"] is True and st_res["haier_account"]["logged_in"] is False

    _c, _i, bad_login = await ws(
        "unihome/haier_probe", action="login", username="alice@example.com", password="bad"
    )
    assert bad_login[0] == "haier_auth"

    _c, _i, login_res = await ws(
        "unihome/haier_probe", action="login", username="alice@example.com", password=SECRET_PW
    )
    assert login_res["ok"] is True
    assert login_res["haier_account"]["logged_in"] is True
    assert login_res["haier_account"]["has_refresh_token"] is True
    _assert_no_secrets(login_res)
    await hass.async_block_till_done()

    _c, _i, sync_res = await ws("unihome/haier_probe", action="sync")
    assert sync_res["ok"] is True and sync_res["haier_lan"][0]["has_key"] is True
    _assert_no_secrets(sync_res)
    await hass.async_block_till_done()

    _c, _i, logout_res = await ws("unihome/haier_probe", action="logout")
    assert logout_res["ok"] is True and logout_res["haier_account"]["logged_in"] is False

    # delete_host removes device cleanly.
    _c, _i, del_res = await ws("unihome/haier_save", delete_host="192.0.2.77")
    assert del_res["ok"] is True and del_res["haier_lan"] == []
    await hass.async_block_till_done()
    assert entry.runtime_data.option("haier")["devices"] == []


def test_china_gateway_ssl_cn_only_hostname_verification() -> None:
    import ssl

    from unihome.platforms.haier.uss import (
        _china_gateway_ssl_context,
        _verify_gateway_peer_hostname,
    )

    ctx = _china_gateway_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is False

    class _FakeSsl:
        def __init__(self, cert: dict[str, Any]) -> None:
            self._cert = cert

        def getpeercert(self) -> dict[str, Any]:
            return self._cert

    class _FakeWriter:
        def __init__(self, cert: dict[str, Any]) -> None:
            self._ssl = _FakeSsl(cert)

        def get_extra_info(self, name: str) -> Any:
            return self._ssl if name == "ssl_object" else None

    _verify_gateway_peer_hostname(
        _FakeWriter({"subject": ((("commonName", "gw.haier.net"),),)}),  # type: ignore[arg-type]
        "gw.haier.net",
    )
    _verify_gateway_peer_hostname(
        _FakeWriter({"subjectAltName": (("DNS", "gw.haier.net"),)}),  # type: ignore[arg-type]
        "gw.haier.net",
    )
    with pytest.raises(HaierProtocolError):
        _verify_gateway_peer_hostname(
            _FakeWriter({"subject": ((("commonName", "evil.example"),),)}),  # type: ignore[arg-type]
            "gw.haier.net",
        )
    with pytest.raises(HaierProtocolError):
        _verify_gateway_peer_hostname(
            _FakeWriter({"subjectAltName": (("DNS", "evil.example"),)}),  # type: ignore[arg-type]
            "gw.haier.net",
        )


async def test_haier_list_devices_uses_product_name_and_type_for_washer() -> None:
    """Casarte/Haier appliances without deviceModel must use productNameT/productCodeT/deviceType, never LHPA200."""
    from unihome.platforms.haier.cloud import HaierCloudClient, HaierCredentials

    class _FakeResp:
        status = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload
            self.content = self

        async def read(self, _limit: int = -1) -> bytes:
            import json as _j

            return _j.dumps(self._payload).encode()

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeSess:
        def request(self, _method: str, _url: str, **_kw: Any) -> _FakeResp:
            return _FakeResp(
                {
                    "retCode": "00000",
                    "deviceinfos": [
                        {
                            "deviceId": "3429efd175ea",
                            "deviceName": "卡萨帝洗衣机",
                            "productNameT": "C8 HD13L5EU1",
                            "productCodeT": "CD0B40000",
                            "deviceType": "洗衣机",
                            "isOnline": True,
                            "wifiType": "2008610800820324020000000000000000000000",
                        }
                    ],
                }
            )

    creds = HaierCredentials(
        access_token="tok",
        refresh_token="rtok",
        client_id="cid-1",
        app_source="wxapp",
        expires_at=9999999999.0,
    )
    devs = await HaierCloudClient(_FakeSess()).list_devices(creds)
    assert len(devs) == 1
    assert devs[0].device_id == "3429EFD175EA"
    assert devs[0].model == "C8 HD13L5EU1"
    assert devs[0].product_code == "CD0B40000"


async def test_haier_login_retry_sync_isolation_and_wxapp_fallback(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    """Transient timeouts retry with Connection: close, post-login sync timeouts keep session logged in, and wxapp refresh_token falls back cleanly."""
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.haier_cloud import INJECT_HAIER_CLOUD, HaierAccountManager

    calls: list[dict[str, Any]] = []

    def retry_handler(_method: str, _url: str, kw: dict[str, Any]) -> Any:
        calls.append(dict(kw["headers"]))
        if len(calls) == 1:
            raise TimeoutError("stalled edge IP")
        return _FakeResponse(
            200,
            {
                "retCode": "00000",
                "data": {
                    "tokenInfo": {
                        "accountToken": SECRET_ATOK,
                        "refreshToken": SECRET_RTOK,
                        "expiresIn": 3600,
                    }
                },
            },
        )

    client_retry = HaierCloudClient(_FakeHttpSession(retry_handler), retries=2)
    creds = await client_retry.login_password("alice@example.com", SECRET_PW, app_source="haier")
    assert creds.access_token == SECRET_ATOK
    assert creds.app_source == "app"
    assert len(calls) == 2
    assert calls[1].get("Connection") == "close"

    # Exhausted retries surface haier_timeout naming host without leaking secrets.
    client_dead = HaierCloudClient(_FakeHttpSession(lambda *_a: TimeoutError("dead")), retries=2)
    with pytest.raises(HaierCloudError) as to_err:
        await client_dead.login_password("alice@example.com", SECRET_PW)
    assert to_err.value.code == "haier_timeout"
    assert "zj.haier.net" in str(to_err.value)
    _assert_no_secrets(str(to_err.value))

    # Post-login device sync timeout must not fail ws_haier_probe(action="login").
    await harness.setup()

    class _LoginOkSyncTimeoutCloud:
        async def login_password(self, username: str, password: str, **_kw: Any) -> HaierCredentials:
            return HaierCredentials(
                access_token=SECRET_ATOK,
                refresh_token=SECRET_RTOK,
                client_id="cid-sync-to",
                expires_at=9_999_999_999.0,
                account_hint="al***@example.com",
            )

        async def ensure_access_token(self, c: HaierCredentials) -> tuple[str, HaierCredentials, bool]:
            return c.access_token, c, False

        async def list_devices(self, _c: HaierCredentials) -> list[HaierCloudDevice]:
            raise HaierCloudError("haier_timeout", "Haier cloud request timed out (uws.haier.net)")

        async def refresh_tokens(self, c: HaierCredentials) -> HaierCredentials:
            if c.app_source != "wxapp":
                raise HaierCloudError("haier_auth", "Haier API error 43005")
            return HaierCredentials(
                access_token=f"{SECRET_ATOK}-wx",
                refresh_token=SECRET_RTOK,
                client_id=c.client_id,
                app_source="wxapp",
                expires_at=9_999_999_999.0,
            )

    hass.data.setdefault(DOMAIN, {})[INJECT_HAIER_CLOUD] = _LoginOkSyncTimeoutCloud()
    _c, iden, res = await ws(
        "unihome/haier_probe",
        action="login",
        username="alice@example.com",
        password=SECRET_PW,
    )
    assert iden not in _c.errors
    assert res["ok"] is True
    assert res["haier_account"]["logged_in"] is True
    assert res["sync_error_code"] == "haier_timeout"
    assert "uws.haier.net" in res["sync_error"]
    _assert_no_secrets(res)

    # Refresh-token login with app_source="app" or "haier" falls back to "wxapp" when 43005 rejects wrong appId.
    mgr = HaierAccountManager(hass, SimpleNamespace(entry_id="e-wx", options={}, runtime_data=None))
    pub = await mgr.async_login(refresh_token=SECRET_RTOK, app_source="haier")
    assert pub["logged_in"] is True and pub["app_source"] == "wxapp"
