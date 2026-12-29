"""P207: broker auth refusals must not refresh the token on every reconnect, and a
partial shared-home device fetch must not mark the missing devices offline."""
from __future__ import annotations

import time
from typing import Any

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.net.backoff import Backoff
from unihome.transports.cloud import CloudHttpTransport, LegacyApi, LegacyAuth, MemoryTokenStore
from unihome.transports.cloud.api import AuthError, CloudError
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.oauth import OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints

_EP = CloudEndpoints.for_region("cn").with_overrides(mqtt_tls=False)


class _FakeClient:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.connected = False
        self.reconnect = kwargs.get("reconnect", True)
        self.backoff = Backoff(0.5, 60.0, jitter="equal", rng=lambda: 0.0)

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass


def _oauth() -> tuple[OAuthClient, list[int]]:
    store = MemoryTokenStore({
        "kind": OAuthClient._TOKEN_KIND, "access_token": "tok-0", "refresh_token": "rt", "expires_at": time.time() + 86400,
    })
    oauth = OAuthClient(_EP, store, client_id="12345", redirect_uri="http://127.0.0.1/cb")
    calls: list[int] = []

    async def _token_request(extra: dict[str, str]) -> None:
        calls.append(1)
        oauth._token = {
            "kind": OAuthClient._TOKEN_KIND, "access_token": f"tok-{len(calls)}", "refresh_token": "rt",
            "expires_at": time.time() + 86400,
        }

    oauth._token_request = _token_request  # type: ignore[method-assign]
    return oauth, calls


async def test_persistent_broker_auth_refusal_refreshes_token_only_once() -> None:
    oauth, calls = _oauth()
    tr = CloudMqttTransport(EventBus(), oauth, client_factory=_FakeClient)
    normal = tr.client.backoff
    for _ in range(6):
        await tr._credentials()
        tr._on_auth_failed()  # broker answers 0x87 every time
    assert len(calls) == 1
    # the refreshed token was refused as well: reconnect delay grows from the normal cap
    long_bo = tr.client.backoff
    assert long_bo is not normal
    assert long_bo.delay(0) <= 72.0 and 1200.0 <= long_bo.delay(20) <= 1800.0
    assert tr.client.reconnect is True  # still retrying, just slowly

    # an accepted CONNACK ends the streak and restores the normal backoff
    tr._on_connect()
    assert tr.client.backoff is normal
    await tr._credentials()
    tr._on_auth_failed()
    await tr._credentials()
    assert len(calls) == 2


async def test_auth_refusal_after_update_oauth_forces_refresh_again() -> None:
    oauth, calls = _oauth()
    tr = CloudMqttTransport(EventBus(), oauth, client_factory=_FakeClient)
    normal = tr.client.backoff
    for _ in range(3):
        await tr._credentials()
        tr._on_auth_failed()
    assert len(calls) == 1
    oauth2, calls2 = _oauth()
    await tr.update_oauth(oauth2)
    assert tr.client.backoff is normal
    await tr._credentials()
    tr._on_auth_failed()
    await tr._credentials()
    assert len(calls2) == 1


async def test_auth_reject_backoff_grows_gradually_to_20_30_min() -> None:
    oauth, _calls = _oauth()
    tr = CloudMqttTransport(EventBus(), oauth, client_factory=_FakeClient)
    for _ in range(2):
        await tr._credentials()
        tr._on_auth_failed()
    bo = tr.client.backoff
    for rng in (0.0, 1.0):
        bo.rng = lambda r=rng: r
        delays = [bo.delay(i) for i in range(12)]
        assert 48.0 <= delays[0] <= 72.001  # starts at the normal backoff cap (60 s)
        assert delays == sorted(delays)
        assert delays[1] < 2 * 72.001  # no jump straight to 20 min
        assert 1200.0 <= delays[-1] <= 1800.001


async def test_new_token_from_provider_ends_reject_streak() -> None:
    oauth, calls = _oauth()
    tr = CloudMqttTransport(EventBus(), oauth, client_factory=_FakeClient)
    normal = tr.client.backoff
    for _ in range(3):
        await tr._credentials()
        tr._on_auth_failed()
    assert tr.client.backoff is not normal
    normal.attempt = 7
    # The HTTP side refreshed the token (e.g. after a 401) while MQTT was backing off.
    await oauth.access_token(force_refresh=True)
    assert len(calls) == 2
    _cid, token = await tr._credentials()
    assert token == "tok-2"
    assert tr.client.backoff is normal
    assert normal.attempt == 0
    # The new token may be refused again: one forced refresh is allowed before slowing down.
    tr._on_auth_failed()
    await tr._credentials()
    assert len(calls) == 3


# ---- (b) partial shared-home device list ----

def _row(did: str) -> dict[str, Any]:
    return {"did": did, "model": "xiaomi.plug.v1", "isOnline": True, "name": did}


class _HomeApi(LegacyApi):
    def __init__(self) -> None:
        super().__init__(LegacyAuth(_EP, MemoryTokenStore()))
        self._known_homes = [(424242, 1)]
        self.fail_page2: BaseException | None = None

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:  # type: ignore[override]
        if path == self.path_devices:
            return {"code": 0, "result": {"list": [_row("d1")]}}
        assert path == self.path_home_devices
        if not payload["start_did"]:
            return {"code": 0, "result": {"device_info": [_row("h1")], "has_more": True, "max_did": "h1"}}
        if self.fail_page2 is not None:
            raise self.fail_page2
        return {"code": 0, "result": {"device_info": [_row("h2")], "has_more": False}}


async def test_partial_home_fetch_keeps_missing_devices_online() -> None:
    bus = EventBus()
    api = _HomeApi()
    tr = CloudHttpTransport(bus, api, list_on_start=False, refresh_interval_s=0)
    avail: list[tuple[str, bool]] = []
    bus.subscribe(topics.AVAILABILITY, lambda e: avail.append((e[0], e[1])))
    await tr.list_devices()
    assert set(tr.devices) == {"d1", "h1", "h2"}
    assert api.last_device_list_complete is True

    avail.clear()
    api.fail_page2 = CloudError("home_device_list: timeout")
    devs = await tr.list_devices()
    assert api.last_device_list_complete is False
    assert all(did != "h2" for did, _ in avail)  # no stale state replayed either
    assert "h2" in tr.devices and "h2" in {d.did for d in devs}

    # a complete list that really drops h2 still reports it offline
    avail.clear()
    api.fail_page2 = None
    api._call_orig = api._call  # type: ignore[attr-defined]

    async def _no_h2(path: str, payload: dict[str, Any]) -> Any:
        if path == api.path_home_devices and payload["start_did"]:
            return {"code": 0, "result": {"device_info": [], "has_more": False}}
        return await api._call_orig(path, payload)  # type: ignore[attr-defined]

    api._call = _no_h2  # type: ignore[method-assign]
    await tr.list_devices()
    assert api.last_device_list_complete is True
    assert ("h2", False) in avail
    assert "h2" not in tr.devices


async def test_home_fetch_auth_error_propagates() -> None:
    api = _HomeApi()
    api.fail_page2 = AuthError("session rejected")
    with pytest.raises(AuthError):
        await api.device_list()
    with pytest.raises(AuthError):
        await api.home_devices([{"id": 1, "uid": 424242}])
