"""Tests for OAuth2 cloud login submission and manual non-SSH central hub hosts."""
from __future__ import annotations

from types import SimpleNamespace

from custom_components.unihome.core.cloud import _default_login_manager
from unihome.transports.cloud.account import AccountSnapshot, CentralCert


class _FakeStore:
    def __init__(self) -> None:
        self.data = None

    async def load(self):
        return self.data

    async def save(self, data):
        self.data = dict(data)

    async def clear(self):
        self.data = None


def test_default_login_manager_offers_qr_and_oauth() -> None:
    mgr = _default_login_manager("cn", _FakeStore())
    assert mgr.methods == ["qr", "oauth"]


async def test_default_oauth_protocol_contract_matches_xiaomi_ha() -> None:
    import hashlib
    from urllib.parse import parse_qs, urlsplit
    from custom_components.unihome.core.cloud import CloudAccountManager, _extract_oauth_webhook_id

    mgr = _default_login_manager("cn", _FakeStore())
    start = await mgr.start("oauth")
    qs = parse_qs(urlsplit(start.url).query)
    dev_id = qs["device_id"][0]
    state = qs["state"][0]
    redir = qs["redirect_uri"][0]
    assert dev_id.startswith("ha.") and len(dev_id) == 35
    assert state == hashlib.sha1(f"d={dev_id}".encode()).hexdigest()
    assert redir.startswith("http://homeassistant.local:8123/api/webhook/")
    wid = _extract_oauth_webhook_id(start.url)
    assert wid.isdigit() and len(wid) >= 18
    assert CloudAccountManager._parse_oauth_input("https://account.xiaomi.com/oauth2/authorize?response_type=code") == ("", "")
    assert CloudAccountManager._parse_oauth_input("http://homeassistant.local:8123/lovelace/0") == ("", "")
    assert CloudAccountManager._parse_oauth_input(
        f"无法访问此网站 http://homeassistant.local:8123/api/webhook/{wid}?code=C1_OK&state={state}"
    ) == ("C1_OK", state)
    await mgr.close()


async def test_oauth_submit_ws_and_central_hosts(hass, harness, ws) -> None:
    submitted: list[tuple[str, str, str]] = []

    class _FakeOAuthFlowMgr:
        methods = ["qr", "oauth"]

        def __init__(self, region, store):
            self._flows = {"flow-oauth": SimpleNamespace(oauth_state="st-xyz")}

        async def start(self, method="qr"):
            return SimpleNamespace(
                flow_id="flow-oauth",
                method=method,
                url="https://account.xiaomi.com/oauth2/authorize?state=st-xyz",
                qr_image_url="",
                expires_in=300.0,
            )

        async def submit_oauth_code(self, flow_id, code, state):
            submitted.append((flow_id, code, state))
            if state != "st-xyz":
                return SimpleNamespace(flow_id=flow_id, method="oauth", state="error", error="OAuth state mismatch")
            return SimpleNamespace(flow_id=flow_id, method="oauth", state="done", error="")

        def take_api(self, flow_id):
            return object()

        async def close(self):
            pass

    async def _fake_sync(api, region, **kw):
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1000001",
            central_cert=CentralCert(
                cn="mips.1000001.abc.2",
                key_pem=b"KEY",
                cert_pem="CERT",
                client_id=str(kw.get("device_id") or "90001"),
            ),
        )

    harness.account_kw = {"login_factory": _FakeOAuthFlowMgr, "sync": _fake_sync, "restore": None}
    entry = await harness.setup()

    # Manual non-SSH central host save & clear
    _, _, err_bad = await ws("unihome/central_host_save", host="bad host;rm")
    assert err_bad[0] == "invalid_settings"
    _, _, saved = await ws("unihome/central_host_save", host="10.0.0.44", port=18883, name="Hub44")
    assert saved["ok"] is True
    assert entry.options["central_hosts"] == [{"host": "10.0.0.44", "port": 18883, "name": "Hub44", "manual": True}]

    _, _, cleared = await ws("unihome/central_host_clear", host="10.0.0.44")
    assert cleared["ok"] is True and entry.options["central_hosts"] == []

    # Start OAuth flow and submit full callback redirect URL
    _, _, started = await ws("unihome/cloud_login_start", method="oauth", region="cn")
    assert started["flow_id"] == "flow-oauth" and started["method"] == "oauth"

    _, _, bad_res = await ws(
        "unihome/cloud_oauth_submit",
        flow_id="flow-oauth",
        code_or_url="http://homeassistant.local:8123/?code=MYCODE&state=wrong",
    )
    assert bad_res["state"] == "error"

    _, _, ok_res = await ws(
        "unihome/cloud_oauth_submit",
        flow_id="flow-oauth",
        code_or_url="http://homeassistant.local:8123/?code=MYCODE&state=st-xyz",
    )
    assert ok_res["state"] == "done"
    assert ("flow-oauth", "MYCODE", "st-xyz") in submitted
    assert harness.account.data["central"]["cert_pem"] == "CERT"
