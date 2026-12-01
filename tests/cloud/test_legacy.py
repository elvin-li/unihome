import pytest

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue
from unihome.transports.cloud import (
    AuthError, CloudHttpTransport, LegacyApi, LegacyAuth, MemoryTokenStore, TwoFactorRequired,
)
from tests.cloud.fakes import FAKE_PASSWORD, FAKE_SERVICE_TOKEN, FAKE_SSECURITY, FAKE_USER


def auth(cloud, store=None, user=FAKE_USER, pw=FAKE_PASSWORD):
    return LegacyAuth(cloud.endpoints(), store or MemoryTokenStore(), username=user, password=pw)


async def test_password_login_saves_session(cloud):
    store = MemoryTokenStore()
    a = auth(cloud, store)
    await a.login()
    tok = await store.load()
    assert tok == {"kind": "legacy", "user_id": "424242", "c_user_id": "fake-c",
                   "ssecurity": FAKE_SSECURITY, "service_token": FAKE_SERVICE_TOKEN}
    assert FAKE_SERVICE_TOKEN not in repr(a) and FAKE_PASSWORD not in repr(a)
    await a.close()


async def test_bad_password_and_2fa(cloud):
    a = auth(cloud, pw="wrong")
    with pytest.raises(AuthError):
        await a.login()
    await a.close()
    cloud.need_2fa = True
    a = auth(cloud)
    with pytest.raises(TwoFactorRequired) as ei:
        await a.login()
    assert ei.value.url == cloud.base + "/fake/verify"
    await a.close()


async def test_no_credentials(cloud):
    a = LegacyAuth(cloud.endpoints(), MemoryTokenStore())
    with pytest.raises(AuthError):
        await a.session_token()
    await a.close()


async def test_signed_requests_through_transport(cloud):
    t = CloudHttpTransport(EventBus(), LegacyApi(auth(cloud)))
    await t.start()
    assert set(t.devices) == {"1001", "blt.3.abc", "1002"}
    assert t.api.account_uid() == "424242"
    res = await t.get_props([PropKey("1001", 2, 2)])
    assert res[0].value == 50 and res[0].code == 0
    res = await t.set_props([PropValue(PropKey("1001", 2, 2), 10)])
    assert res[0].code == 0 and cloud.props[("1001", 2, 2)] == 10
    assert (await t.call_action(ActionCall("1001", 3, 1, (5,))))["out"] == [5]
    assert "/miotspec/prop/get" in cloud.api_calls and "/home/device_list" in cloud.api_calls
    await t.stop()


async def test_restored_session_relogins_on_401(cloud):
    store = MemoryTokenStore({"kind": "legacy", "user_id": "424242", "ssecurity": FAKE_SSECURITY,
                              "service_token": FAKE_SERVICE_TOKEN})
    api = LegacyApi(auth(cloud, store))
    cloud.legacy_reject_once = True
    t = CloudHttpTransport(EventBus(), api, list_on_start=False)
    res = await t.get_props([PropKey("1001", 2, 1)])
    assert res[0].value is True and store.saves == 1  # re-login happened
    await t.stop()
