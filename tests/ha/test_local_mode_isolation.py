"""Tests verifying local-only (MODE_LOCAL) isolation from cloud auto-import and cloud transports."""
from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from homeassistant.config_entries import ConfigEntry

from custom_components.unihome.cloud import CloudAccountManager
from custom_components.unihome.config_flow import UniHomeConfigFlow
from custom_components.unihome.const import MODE_CLOUD, MODE_LOCAL
from unihome.core.types import TransportKind
from unihome.transports.cloud import AccountSnapshot
from unihome.transports.cloud.account import default_central_cn

from .conftest import DOMAIN, MemStore, light_info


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
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def _populate_fake_xh_storage(
    base_dir: Path,
    *,
    uid: str = "1234567890",
    region: str = "cn",
    virtual_did: str = "9988776655443322",
) -> dict[str, Any]:
    st = base_dir / ".storage"
    xh = st / "xiaomi_home"
    _write_sha256_dict(
        xh / "miot_config" / f"{uid}_{region}.dict",
        {
            "auth_info": {
                "access_token": "fake-access-token-local-iso",
                "refresh_token": "fake-refresh-token-local-iso",
                "device_id": "ha.localiso01",
                "expires_ts": 4102444800,
            }
        },
    )
    cn = default_central_cn(uid, virtual_did)
    cert_pem, key_pem = _make_self_signed_cert(cn, days=15)
    (xh / "cert").mkdir(parents=True, exist_ok=True)
    (xh / "cert" / f"{uid}_{region}.cert").write_bytes(cert_pem)
    (xh / "cert" / f"{uid}_{region}.key").write_bytes(key_pem)
    entry_data = {
        "uid": uid,
        "cloud_server": region,
        "oauth_redirect_url": "http://homeassistant.local:8123/api/webhook/fake123",
        "virtual_did": virtual_did,
    }
    (st / "core.config_entries").write_text(
        json.dumps(
            {
                "version": 1,
                "data": {"entries": [{"domain": "xiaomi_home", "data": entry_data}]},
            }
        ),
        encoding="utf-8",
    )
    return entry_data


def _make_flow(hass: Any) -> UniHomeConfigFlow:
    flow = UniHomeConfigFlow()
    flow.hass = hass
    flow.context = {}
    return flow


async def test_config_flow_local_mode_disables_cloud_transports(hass):
    res = await _make_flow(hass).async_step_user({"mode": MODE_LOCAL})
    assert res["type"] == "create_entry"
    assert res["data"] == {"mode": MODE_LOCAL}
    assert res["options"]["transports"] == {
        "cloud_http": {"enabled": False},
        "cloud_mqtt": {"enabled": False},
    }

    res_no_esp = await _make_flow(hass).async_step_user(
        {"mode": MODE_LOCAL, "enable_esphome": False}
    )
    assert res_no_esp["type"] == "create_entry"
    assert res_no_esp["options"]["transports"] == {
        "cloud_http": {"enabled": False},
        "cloud_mqtt": {"enabled": False},
    }
    assert res_no_esp["options"]["esphome"] == {"enabled": False}


async def test_cloud_account_async_load_auto_import_false_skips_xiaomi_home(tmp_path: Path):
    entry_data = _populate_fake_xh_storage(tmp_path)
    xh_entry = SimpleNamespace(
        entry_id="xh-entry-1",
        domain="xiaomi_home",
        disabled_by=None,
        data=entry_data,
    )
    fake_hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: [xh_entry] if dom in (None, "xiaomi_home") else []
        ),
    )
    mem: dict[str, Any] = {}
    sync_calls: list[str] = []

    async def fake_sync(api: Any, region: str, **kw: Any) -> AccountSnapshot:
        sync_calls.append(region)
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1234567890",
            devices=[light_info()],
        )

    acc = CloudAccountManager(
        fake_hass,
        store_factory=lambda k: MemStore(mem, k),
        sync=fake_sync,
    )
    import_calls = 0
    orig_import = acc.async_import_xiaomi_home

    async def spy_import(*args: Any, **kwargs: Any) -> bool:
        nonlocal import_calls
        import_calls += 1
        return await orig_import(*args, **kwargs)

    acc.async_import_xiaomi_home = spy_import  # type: ignore[method-assign]
    try:
        await acc.async_load(auto_import=False)
        assert import_calls == 0
        assert sync_calls == []
        assert acc.logged_in is False
        assert acc.api is None
        assert acc.data == {}
        assert acc.cloud() is None

        # Default auto_import=True still imports when allowed
        await acc.async_load()
        assert import_calls == 1
        assert sync_calls == ["cn"]
        assert acc.logged_in is True
        assert acc.cloud() is not None
    finally:
        await acc.async_close()


async def test_setup_entry_local_mode_skips_auto_import_and_disables_cloud_transports(
    hass, harness
):
    entry_data = _populate_fake_xh_storage(Path(hass.config.config_dir))
    xh_entry = ConfigEntry("xiaomi_home", data=entry_data, title="Xiaomi Home", unique_id="xh-1")
    hass.config_entries.entries[xh_entry.entry_id] = xh_entry

    sync_calls: list[str] = []

    async def fake_sync(api: Any, region: str, **kw: Any) -> AccountSnapshot:
        sync_calls.append(region)
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1234567890",
            devices=[light_info()],
        )

    harness.account_kw["sync"] = fake_sync
    harness.add(TransportKind.CLOUD_HTTP, [light_info()])
    harness.add(TransportKind.CLOUD_MQTT, [light_info()])
    harness.install()

    flow_res = await _make_flow(hass).async_step_user({"mode": MODE_LOCAL})
    entry = ConfigEntry(
        DOMAIN,
        data=flow_res["data"],
        options={"poll_interval": 0, **flow_res["options"]},
        title=flow_res["title"],
        unique_id=DOMAIN,
    )
    assert await hass.config_entries.async_add(entry)

    assert sync_calls == []
    assert harness.account.logged_in is False
    assert harness.account.api is None
    assert TransportKind.CLOUD_HTTP not in harness.transports
    assert TransportKind.CLOUD_MQTT not in harness.transports

    rows = {r["kind"]: r for r in entry.runtime_data.status()["transports"]}
    assert rows["cloud_http"]["enabled"] is False
    assert rows["cloud_http"]["source"] == "config"
    assert rows["cloud_mqtt"]["enabled"] is False
    assert rows["cloud_mqtt"]["source"] == "config"


async def test_setup_entry_cloud_mode_allows_xiaomi_home_auto_import(hass, harness):
    entry_data = _populate_fake_xh_storage(Path(hass.config.config_dir))
    xh_entry = ConfigEntry("xiaomi_home", data=entry_data, title="Xiaomi Home", unique_id="xh-1")
    hass.config_entries.entries[xh_entry.entry_id] = xh_entry

    sync_calls: list[str] = []

    async def fake_sync(api: Any, region: str, **kw: Any) -> AccountSnapshot:
        sync_calls.append(region)
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="1234567890",
            devices=[light_info()],
        )

    harness.account_kw["sync"] = fake_sync
    harness.add(TransportKind.CLOUD_HTTP, [light_info()])
    harness.add(TransportKind.CLOUD_MQTT, [light_info()])

    entry = await harness.setup(mode=MODE_CLOUD)
    try:
        assert sync_calls == ["cn"]
        assert harness.account.logged_in is True
        assert TransportKind.CLOUD_HTTP in harness.transports
        assert TransportKind.CLOUD_MQTT in harness.transports
        rows = {r["kind"]: r for r in entry.runtime_data.status()["transports"]}
        assert rows["cloud_http"]["enabled"] is True
        assert rows["cloud_mqtt"]["enabled"] is True
    finally:
        await harness.account.async_close()


async def test_setup_entry_compatible_with_parameterless_fake_account_async_load(hass, harness):
    loaded: list[bool] = []

    class _FakeAccount:
        client_id = "fake-cid"
        data: dict[str, Any] = {}
        cert_listeners: list[Any] = []
        on_auth_error: Any = None
        on_auth_ok: Any = None

        async def async_load(self) -> None:
            loaded.append(True)

        def devices(self):
            return []

        def cloud(self):
            return None

        def central_cert(self):
            return None

        def key_provider(self):
            return None

    harness.install()
    hass.data[DOMAIN]["account_factory"] = lambda _h, _e: _FakeAccount()
    entry = ConfigEntry(
        DOMAIN,
        data={"mode": MODE_LOCAL},
        options={"poll_interval": 0},
        title="UniHome",
        unique_id=DOMAIN,
    )
    assert await hass.config_entries.async_add(entry)
    assert loaded == [True]
