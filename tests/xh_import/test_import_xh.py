"""Tests for clean-room HA xiaomi_home credential auto-import and OAuth restoration."""
from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from custom_components.unihome.cloud import SNAPSHOT_KEY, TOKEN_KEY, CloudAccountManager
from custom_components.unihome.import_xh import (
    DEFAULT_HA_OAUTH_CLIENT_ID,
    discover_xiaomi_home_storage,
)
from custom_components.unihome.login_flow import CloudLoginSteps
from unihome.core.types import DeviceInfo
from unihome.transports.cloud import AccountSnapshot, CloudApi, CloudError, OAuthApi, sync_account
from unihome.transports.cloud.account import default_central_cn


def _write_sha256_dict(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    path.write_bytes(body + hashlib.sha256(body).digest())


def _make_self_signed_cert(cn: str, *, days: int = 10) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()),
    )


def _populate_fake_xh_storage(tmp_path: Path, *, uid: str = "1234567890", region: str = "cn",
                              virtual_did: str = "9988776655443322") -> None:
    st = tmp_path / ".storage"
    xh = st / "xiaomi_home"
    _write_sha256_dict(
        xh / "miot_config" / f"{uid}_{region}.dict",
        {
            "auth_info": {
                "access_token": "fake-access-token-abc",
                "refresh_token": "fake-refresh-token-xyz",
                "device_id": "ha.deadbeef01",
                "expires_ts": 4102444800,
            }
        },
    )
    cn = default_central_cn(uid, virtual_did)
    cert_pem, key_pem = _make_self_signed_cert(cn, days=15)
    (xh / "cert").mkdir(parents=True, exist_ok=True)
    (xh / "cert" / f"{uid}_{region}.cert").write_bytes(cert_pem)
    (xh / "cert" / f"{uid}_{region}.key").write_bytes(key_pem)

    (st / "core.config_entries").write_text(json.dumps({
        "version": 1,
        "data": {
            "entries": [{
                "domain": "xiaomi_home",
                "data": {
                    "uid": uid,
                    "cloud_server": region,
                    "oauth_redirect_url": "http://homeassistant.local:8123/api/webhook/fake123",
                    "virtual_did": virtual_did,
                },
            }]
        },
    }), encoding="utf-8")


def test_discover_xiaomi_home_storage_verifies_checksum_and_redacts_repr(tmp_path: Path):
    _populate_fake_xh_storage(tmp_path)
    imp = discover_xiaomi_home_storage(tmp_path)
    assert imp is not None
    assert imp.region == "cn"
    assert imp.user_id == "1234567890"
    assert imp.client_id == DEFAULT_HA_OAUTH_CLIENT_ID
    assert imp.device_id == "ha.deadbeef01"
    assert imp.central_client_id == "9988776655443322"
    assert imp.central_cn == default_central_cn("1234567890", "9988776655443322")
    assert "BEGIN CERTIFICATE" in imp.central_cert_pem
    assert "BEGIN PRIVATE KEY" in imp.central_key_pem
    # Secrets must never leak in repr
    r = repr(imp)
    assert "fake-access-token" not in r
    assert "fake-refresh-token" not in r
    assert "BEGIN PRIVATE KEY" not in r

    # Tampered checksum is rejected
    p = tmp_path / ".storage" / "xiaomi_home" / "miot_config" / "1234567890_cn.dict"
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 0xFF
    p.write_bytes(bytes(raw))
    assert discover_xiaomi_home_storage(tmp_path) is None


class _MemStore:
    def __init__(self) -> None:
        self.val: Any = None

    async def async_load(self) -> Any:
        return self.val

    async def async_save(self, v: Any) -> None:
        self.val = v


@pytest.mark.asyncio
async def test_cloud_account_manager_auto_imports_restores_oauth_and_enables_mqtt(tmp_path: Path):
    _populate_fake_xh_storage(tmp_path)
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(async_entries=lambda dom: []),
    )
    stores: dict[str, _MemStore] = {}
    sync_calls: list[dict[str, Any]] = []

    async def fake_sync(api: Any, region: str, client_id: str = "", want_central_cert: bool = True):
        sync_calls.append({"style": api.style, "region": region, "client_id": client_id,
                           "want_central_cert": want_central_cert})
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1234567890",
            devices=[DeviceInfo(did="d1", model="cuco.plug.v3", name="Plug", token="0" * 32)],
        )

    acc = CloudAccountManager(
        hass,
        store_factory=lambda k: stores.setdefault(k, _MemStore()),
        sync=fake_sync,
    )
    await acc.async_load()
    try:
        assert acc.logged_in is True
        assert isinstance(acc.api, OAuthApi)
        assert acc.client_id == "9988776655443322"
        # Existing valid central cert was reused (no unnecessary cloud re-signing!)
        assert sync_calls == [{"style": "oauth", "region": "cn", "client_id": "9988776655443322",
                               "want_central_cert": False}]
        assert acc.data["central"]["client_id"] == "9988776655443322"
        # Cloud session exposes BOTH api (CLOUD_HTTP) AND oauth (CLOUD_MQTT push!)
        sess = acc.cloud()
        assert sess is not None and sess["api"] is not None and sess["oauth"] is acc.api.auth
        # Stored in UniHome's own stores independently of xiaomi_home
        assert stores[TOKEN_KEY].val["kind"] == "oauth"
        assert stores[SNAPSHOT_KEY].val["user_id"] == "1234567890"
    finally:
        await acc.async_close()

    # After xiaomi_home folder is deleted, UniHome still restores OAuthApi from its own Store!
    import shutil
    shutil.rmtree(tmp_path / ".storage" / "xiaomi_home")
    acc2 = CloudAccountManager(
        hass,
        store_factory=lambda k: stores.setdefault(k, _MemStore()),
        sync=fake_sync,
    )
    await acc2.async_load()
    try:
        assert isinstance(acc2.api, OAuthApi)
        assert acc2.cloud()["oauth"] is acc2.api.auth
    finally:
        await acc2.async_close()


@pytest.mark.asyncio
async def test_config_flow_auto_imports_without_showing_qr(tmp_path: Path):
    _populate_fake_xh_storage(tmp_path)
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(async_entries=lambda dom: []),
        data={"unihome": {}},
    )
    stores: dict[str, _MemStore] = {}

    async def fake_sync(api: Any, region: str, **kw: Any):
        return AccountSnapshot(region=region, auth_style="oauth", user_id="1234567890", devices=[])

    hass.data["unihome"]["account_factory"] = lambda h, e: CloudAccountManager(
        h, store_factory=lambda k: stores.setdefault(k, _MemStore()), sync=fake_sync,
    )

    class _Flow(CloudLoginSteps):
        def __init__(self) -> None:
            self.hass = hass
            self.created: list[dict[str, Any]] = []

        def async_create_entry(self, *, title: str, data: dict, options: dict) -> dict:
            res = {"type": "create_entry", "title": title, "data": data, "options": options}
            self.created.append(res)
            return res

        def async_show_form(self, **kw: Any) -> dict:
            return {"type": "form", **kw}

    flow = _Flow()
    res = await flow.async_step_cloud_qr(None)
    assert res["type"] == "create_entry"
    assert res["options"]["central_client_id"] == "9988776655443322"


@pytest.mark.asyncio
async def test_sync_account_404_on_scenes_and_bindkeys_produces_zero_spam_warnings():
    calls: list[str] = []

    class _OAuth404Api(CloudApi):
        style = "oauth"
        path_prop_get = "/v2/miotspec/prop/get"
        path_prop_set = "/v2/miotspec/prop/set"
        path_action = "/v2/miotspec/action"

        async def _call(self, path: str, payload: dict[str, Any]) -> Any:
            calls.append(path)
            if path == self.path_homes:
                return {"code": 0, "result": {"homelist": [{"id": "h1", "name": "H", "uid": "1"}]}}
            if path in (self.path_scenes_list, self.path_beaconkey):
                raise CloudError("HTTP 404", status=404)
            return {"code": 0, "result": {}}

        async def device_list(self) -> list[DeviceInfo]:
            return [
                DeviceInfo(did="blt.3.a", model="a.b.c", protocol="ble"),
                DeviceInfo(did="blt.3.b", model="a.b.c", protocol="ble"),
                DeviceInfo(did="blt.3.c", model="a.b.c", protocol="ble"),
            ]

    snap = await sync_account(_OAuth404Api(), region="cn", want_central_cert=False)
    assert snap.warnings == []
    # Stopped probing bindkeys after first 404 (only 1 call instead of 3!)
    assert calls.count("/v2/device/blt_get_beaconkey") == 1


@pytest.mark.asyncio
async def test_import_alongside_active_xiaomi_home_issues_independent_client_id(tmp_path: Path):
    _populate_fake_xh_storage(tmp_path)
    (tmp_path / ".storage" / "xiaomi_home" / "cert" / "mihome_ca.cert").write_text(
        "-----BEGIN CERTIFICATE-----\nFAKE-CA\n-----END CERTIFICATE-----\n",
        encoding="utf-8",
    )
    xh_entry = SimpleNamespace(
        entry_id="xh1",
        domain="xiaomi_home",
        disabled_by=None,
        data={"uid": "1234567890", "cloud_server": "cn", "virtual_did": "9988776655443322"},
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(async_entries=lambda dom: [xh_entry] if dom == "xiaomi_home" else []),
    )
    stores: dict[str, _MemStore] = {}
    sync_calls: list[dict[str, Any]] = []

    async def fake_sync(api: Any, region: str, client_id: str = "", want_central_cert: bool = True):
        sync_calls.append({"client_id": client_id, "want_central_cert": want_central_cert})
        from unihome.transports.cloud.account import CentralCert

        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1234567890",
            central_cert=CentralCert(
                cn=default_central_cn("1234567890", client_id),
                cert_pem="NEW-CERT",
                key_pem="NEW-KEY",
                client_id=client_id,
            ),
        )

    # Even if mihome_ca parsing is skipped for fake PEM, stub mijia_root_from clean
    import custom_components.unihome.import_xh as ixh
    orig_ca = ixh.mijia_root_from
    ixh.mijia_root_from = lambda raw: raw
    try:
        acc = CloudAccountManager(
            hass,
            store_factory=lambda k: stores.setdefault(k, _MemStore()),
            sync=fake_sync,
            client_id="9988776655443322",
        )
        await acc.async_load()
        assert acc.client_id and acc.client_id != "9988776655443322"
        assert sync_calls == [{"client_id": acc.client_id, "want_central_cert": True}]
        assert acc.data["central"]["client_id"] == acc.client_id
        assert "FAKE-CA" in acc.data["central"]["ca_pem"]
    finally:
        ixh.mijia_root_from = orig_ca
        await acc.async_close()


@pytest.mark.asyncio
async def test_async_load_rotates_colliding_client_id_when_xiaomi_home_active(tmp_path: Path):
    xh_entry = SimpleNamespace(
        entry_id="xh1",
        domain="xiaomi_home",
        disabled_by=None,
        data={"uid": "1234567890", "cloud_server": "cn", "virtual_did": "9988776655443322"},
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(async_entries=lambda dom: [xh_entry] if dom == "xiaomi_home" else []),
    )
    snap_store = _MemStore()
    snap_store.val = {
        "region": "cn",
        "auth_style": "oauth",
        "user_id": "1234567890",
        "devices": [],
        "central": {
            "cn": "mips.old",
            "cert_pem": "OLD-CERT",
            "key_pem": "OLD-KEY",
            "ca_pem": "ROOT-CA",
            "client_id": "9988776655443322",
        },
    }
    tok_store = _MemStore()
    tok_store.val = {"kind": "oauth", "access_token": "a", "refresh_token": "r", "expires_at": 4102444800}

    class _FakeOAuthApi:
        style = "oauth"
        auth = None

        async def central_cert(self, csr_pem: bytes) -> str:
            return "ROTATED-CERT"

    acc = CloudAccountManager(
        hass,
        store_factory=lambda k: snap_store if k == SNAPSHOT_KEY else tok_store,
        restore=lambda r, s, t: _FakeOAuthApi(),
        client_id="9988776655443322",
    )
    await acc.async_load()
    try:
        assert acc.client_id and acc.client_id != "9988776655443322"
        assert acc.data["central"]["client_id"] == acc.client_id
        assert acc.data["central"]["cert_pem"] == "ROTATED-CERT"
        assert acc.data["central"]["ca_pem"] == "ROOT-CA"
    finally:
        await acc.async_close()
