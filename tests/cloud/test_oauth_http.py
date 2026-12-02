import logging

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.transports.base import TransportError
from unihome.transports.cloud import (
    AuthError, CloudHttpTransport, MemoryTokenStore, OAuthApi, OAuthClient,
)
from tests.cloud.fakes import FAKE_CLIENT_ID, FAKE_REDIRECT


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def make_client(cloud, store=None, clock=None):
    return OAuthClient(cloud.endpoints(), store or MemoryTokenStore(), client_id=FAKE_CLIENT_ID,
                       redirect_uri=FAKE_REDIRECT, device_id="unihome.test", clock=clock or Clock())


async def test_authorize_url_and_code_exchange(cloud):
    store = MemoryTokenStore()
    c = make_client(cloud, store)
    url = c.authorize_url(state="st1")
    assert url.startswith(cloud.base + "/oauth2/authorize?")
    assert "client_id=" + FAKE_CLIENT_ID in url and "state=st1" in url and "response_type=code" in url
    with pytest.raises(AuthError):
        await c.exchange_code("fake-code", state="other")
    await c.exchange_code("fake-code", state="st1")
    saved = await store.load()
    assert saved["kind"] == "oauth" and saved["access_token"] == cloud.access_token
    assert cloud.token_calls[-1]["device_id"] == "unihome.test"
    assert "fake-access" not in repr(c)
    await c.close()


async def test_bad_code_is_auth_error(cloud):
    c = make_client(cloud)
    with pytest.raises(AuthError):
        c.authorize_url(state="st0")
        await c.exchange_code("nope", state="st0")
    with pytest.raises(AuthError):
        await c.access_token()
    await c.close()


async def test_refresh_when_near_expiry(cloud):
    clock = Clock()
    store = MemoryTokenStore()
    c = make_client(cloud, store, clock)
    c.authorize_url(state="st0")
    await c.exchange_code("fake-code", state="st0")
    first = await c.access_token()
    assert await c.access_token() == first and len(cloud.token_calls) == 1
    clock.t += 3600 - 100  # inside refresh margin
    second = await c.access_token()
    assert second != first and second == cloud.access_token
    assert "refresh_token" in cloud.token_calls[-1]
    assert (await store.load())["access_token"] == second
    await c.close()


async def test_token_restored_from_store(cloud):
    s = MemoryTokenStore()
    c1 = make_client(cloud, s)
    c1.authorize_url(state="st0")
    await c1.exchange_code("fake-code", state="st0")
    await c1.close()
    c2 = make_client(cloud, s)
    assert await c2.access_token() == cloud.access_token
    assert len(cloud.token_calls) == 1
    await c2.close()


async def logged_in(cloud):
    c = make_client(cloud)
    c.authorize_url(state="st0")
    await c.exchange_code("fake-code", state="st0")
    return c


async def test_http_transport_oauth_full(cloud, caplog):
    caplog.set_level(logging.DEBUG)
    bus = EventBus()
    seen_dev, seen_av = [], []
    bus.subscribe(topics.DEVICES, seen_dev.append)
    bus.subscribe(topics.AVAILABILITY, seen_av.append)
    t = CloudHttpTransport(bus, OAuthApi(await logged_in(cloud)))
    await t.start()
    assert [d.did for d in t.devices.values()] == ["1001", "blt.3.abc", "1002"]  # paged 2+1
    assert cloud.api_calls.count("/v2/home/device_list_page") == 2
    assert seen_dev[0][0] is TransportKind.CLOUD_HTTP and len(seen_dev[0][1]) == 3
    assert ("blt.3.abc", False, TransportKind.CLOUD_HTTP) in seen_av
    lamp = t.devices["1001"]
    assert lamp.token and lamp.ip == "10.0.0.5" and lamp.urn.startswith("urn:miot-spec-v2")
    assert lamp.token not in repr(lamp)
    assert t.can_reach("1001") and not t.can_reach("nope")

    res = await t.get_props([PropKey("1001", 2, 1), PropKey("1001", 9, 9), PropKey("1003", 2, 1)])
    assert [(r.value, r.code) for r in res] == [(True, 0), (None, -704030013), (None, -1)]
    assert all(r.source is TransportKind.CLOUD_HTTP for r in res)

    res = await t.set_props([PropValue(PropKey("1001", 2, 2), 80), PropValue(PropKey("1001", 7, 7), 1)])
    assert [r.code for r in res] == [0, -704030013]
    assert cloud.props[("1001", 2, 2)] == 80

    out = await t.call_action(ActionCall("1001", 5, 1, (1, "x")))
    assert out["out"] == [1, "x"]
    with pytest.raises(TransportError):
        await t.call_action(ActionCall("bad", 5, 1))
    assert t.health.errors == 1 and t.health.rtt_ms_ewma is not None
    assert await t.get_props([]) == [] and await t.set_props([]) == []
    assert cloud.access_token not in caplog.text
    await t.stop()


async def test_bearer_401_refreshes_once(cloud):
    api = OAuthApi(await logged_in(cloud))
    t = CloudHttpTransport(EventBus(), api, list_on_start=False)
    before = len(cloud.token_calls)
    cloud.reject_bearer_once = True
    res = await t.get_props([PropKey("1001", 2, 1)])
    assert res[0].value is True and len(cloud.token_calls) == before + 1
    await t.stop()


async def test_unreachable_cloud_is_transport_error(cloud):
    api = OAuthApi(await logged_in(cloud))
    t = CloudHttpTransport(EventBus(), api, list_on_start=False)
    await cloud.close()
    with pytest.raises(TransportError):
        await t.get_props([PropKey("1001", 2, 1)])
    assert not t.health.connected and t.health.errors == 1
    await t.stop()


async def test_start_survives_failure(cloud):
    t = CloudHttpTransport(EventBus(), OAuthApi(make_client(cloud)))  # not logged in
    await t.start()
    assert t.devices == {} and t.health.errors == 1
    await t.stop()


async def test_seeded_devices_and_background_retry_recovery(cloud):
    import asyncio
    from unihome.core.types import DeviceInfo

    bus = EventBus()
    seen_dev: list = []
    bus.subscribe(topics.DEVICES, seen_dev.append)

    seeded = [DeviceInfo(did="1001", model="lumi.light.v1", name="Lamp")]
    client = make_client(cloud)  # not logged in yet -> initial start() fails
    t = CloudHttpTransport(bus, OAuthApi(client), initial_devices=seeded, retry_delay_s=0.02)
    await t.start()
    assert t.can_reach("1001") is True
    assert not t.health.connected and t.health.errors == 1

    # Complete login so background _retry_list_devices recovers automatically
    client.authorize_url(state="st0")
    await client.exchange_code("fake-code", state="st0")
    for _ in range(40):
        if t.health.connected and seen_dev:
            break
        await asyncio.sleep(0.02)
    assert t.health.connected is True
    assert t.health.state == "connected"
    assert len(seen_dev) == 1 and seen_dev[0][0] is TransportKind.CLOUD_HTTP
    assert t.can_reach("blt.3.abc") is True
    await t.stop()


# -- R2 sec regression (S8): exchange_code fails closed on state ------------

async def test_s8_missing_state_is_refused(cloud):
    c = make_client(cloud)
    c.authorize_url(state="st1")
    with pytest.raises(AuthError):
        await c.exchange_code("fake-code")
    assert cloud.token_calls == []
    await c.close()


async def test_s8_no_issued_state_is_refused(cloud):
    c = make_client(cloud)
    with pytest.raises(AuthError):
        await c.exchange_code("fake-code", state="anything")
    assert cloud.token_calls == []
    await c.close()


async def test_s8_state_is_single_use(cloud):
    c = make_client(cloud)
    c.authorize_url(state="st1")
    await c.exchange_code("fake-code", state="st1")
    with pytest.raises(AuthError):
        await c.exchange_code("fake-code", state="st1")
    assert len(cloud.token_calls) == 1
    await c.close()


async def test_s8_wrong_state_keeps_pending_login(cloud):
    c = make_client(cloud)
    c.authorize_url(state="st1")
    with pytest.raises(AuthError):
        await c.exchange_code("fake-code", state="forged")
    await c.exchange_code("fake-code", state="st1")  # the real redirect still works
    await c.close()
