import asyncio

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from unihome.transports.cloud import (
    AuthError, CloudAccount, LegacyApi, LegacyAuth, LoginManager, MemoryTokenStore, OAuthApi,
    OAuthClient, sync_account,
)
from tests.cloud.fakes import FAKE_CLIENT_ID, FAKE_PASSWORD, FAKE_REDIRECT, FAKE_USER
from tests.cloud.test_oauth_http import logged_in


def manager(cloud, legacy_store=None, oauth_store=None, ttl=5.0):
    return LoginManager(
        make_legacy=lambda: LegacyAuth(cloud.endpoints(), legacy_store or MemoryTokenStore()),
        make_oauth=lambda: OAuthClient(cloud.endpoints(), oauth_store or MemoryTokenStore(),
                                       client_id=FAKE_CLIENT_ID, redirect_uri=FAKE_REDIRECT),
        ttl=ttl, qr_poll_timeout=1.0)


async def test_qr_flow_start_poll_done(cloud):
    store = MemoryTokenStore()
    m = manager(cloud, legacy_store=store)
    assert m.methods == ["qr", "oauth"]
    s = await m.start("qr")
    assert s.qr_image_url == cloud.base + "/qr.png" and s.url == "https://example.invalid/qr"
    await asyncio.sleep(0.4)  # at least one "not yet" poll
    assert (await m.poll(s.flow_id)).state == "pending"
    cloud.qr_scanned.set()
    for _ in range(100):
        st = await m.poll(s.flow_id)
        if st.state != "pending":
            break
        await asyncio.sleep(0.05)
    assert st.state == "done" and st.error == ""
    assert (await store.load())["ssecurity"]
    api = m.take_api(s.flow_id)
    assert isinstance(api, LegacyApi)
    with pytest.raises(AuthError):
        m.take_api(s.flow_id)
    snap = await sync_account(api, region="cn")
    assert len(snap.devices) == 3 and snap.user_id == "424242"
    await api.close()
    await m.close()


async def test_qr_flow_expires(cloud):
    m = manager(cloud, ttl=0.5)
    s = await m.start("qr")
    for _ in range(60):
        st = await m.poll(s.flow_id)
        if st.state != "pending":
            break
        await asyncio.sleep(0.05)
    assert st.state == "expired"
    await m.close()


async def test_oauth_flow(cloud):
    store = MemoryTokenStore()
    m = manager(cloud, oauth_store=store)
    s = await m.start("oauth")
    assert s.url.startswith(cloud.base + "/oauth2/authorize?") and s.qr_image_url == ""
    state = s.url.split("state=")[1].split("&")[0]
    assert m.find_oauth_flow(state) == s.flow_id and m.find_oauth_flow("zzz") is None
    assert (await m.poll(s.flow_id)).state == "pending"
    st = await m.submit_oauth_code(s.flow_id, "fake-code", state)
    assert st.state == "done" and (await store.load())["access_token"] == cloud.access_token
    api = m.take_api(s.flow_id)
    assert isinstance(api, OAuthApi)
    await api.close()
    await m.close()


async def test_oauth_flow_bad_state_and_bad_code(cloud):
    m = manager(cloud)
    s = await m.start("oauth")
    st = await m.submit_oauth_code(s.flow_id, "fake-code", "wrong")
    assert st.state == "error" and "state" in st.error
    s2 = await m.start("oauth")
    state = s2.url.split("state=")[1].split("&")[0]
    st = await m.submit_oauth_code(s2.flow_id, "bad-code", state)
    assert st.state == "error"
    assert (await m.poll("nope")).state == "expired"
    with pytest.raises(AuthError):
        await m.submit_oauth_code("nope", "c", "s")
    await m.close()


async def test_unconfigured_methods():
    m = LoginManager()
    assert m.methods == []
    with pytest.raises(AuthError):
        await m.start("qr")
    with pytest.raises(AuthError):
        await m.start("oauth")
    with pytest.raises(ValueError):
        await m.start("sms")


async def test_sync_account_oauth_everything(cloud):
    api = OAuthApi(await logged_in(cloud))
    snap = await CloudAccount(api, region="cn", device_id="unihome.test").sync_account()
    assert [d.did for d in snap.devices] == ["1001", "blt.3.abc", "1002"]
    assert snap.auth_style == "oauth" and snap.user_id == "424242"
    assert set(snap.miio_tokens) == {"1001", "1002"}
    assert snap.ble_bindkeys == {"blt.3.abc": cloud.bindkeys["blt.3.abc"]}
    assert [r.name for r in snap.rooms] == ["Living"] and snap.homes[0].dids == ["1002"]
    assert snap.room_of("blt.3.abc").id == "r1" and snap.room_of("1002") is None
    cc = snap.central_cert
    assert cc is not None and cc.cn.startswith("mips.424242.") and cloud.signed_cns == [cc.cn]
    cert = x509.load_pem_x509_certificate(cc.cert_pem.encode())
    key = load_pem_private_key(cc.key_pem, None)
    from cryptography.hazmat.primitives import serialization as _s

    def _spki(k):
        return k.public_bytes(_s.Encoding.DER, _s.PublicFormat.SubjectPublicKeyInfo)

    assert _spki(cert.public_key()) == _spki(key.public_key())
    r = repr(snap)
    for secret in [*snap.miio_tokens.values(), *snap.ble_bindkeys.values(), "PRIVATE KEY"]:
        assert secret not in r
    assert "PRIVATE" not in repr(cc)
    assert snap.warnings == []
    await api.close()


async def test_sync_account_legacy_best_effort(cloud):
    api = LegacyApi(LegacyAuth(cloud.endpoints(), MemoryTokenStore(),
                               username=FAKE_USER, password=FAKE_PASSWORD))
    cloud.homes = None  # rooms endpoint returns junk -> still fine
    snap = await sync_account(api, region="cn")
    assert len(snap.devices) == 3 and snap.ble_bindkeys and snap.central_cert is None
    assert any("OAuth" in w for w in snap.warnings)
    await api.close()


async def test_sync_account_partial_failures(cloud):
    api = OAuthApi(await logged_in(cloud))

    async def boom(*a, **k):
        from unihome.transports.cloud import CloudError
        raise CloudError("fake outage")
    api.get_homes = boom
    api.ble_bindkey = boom
    snap = await sync_account(api, region="cn")
    assert snap.homes == [] and snap.ble_bindkeys == {} and snap.central_cert is None
    assert any(w.startswith("rooms") for w in snap.warnings)
    assert any(w.startswith("bindkey") for w in snap.warnings)
    assert any("uid unknown" in w for w in snap.warnings)
    await api.close()
