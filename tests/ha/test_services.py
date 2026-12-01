"""Services: set_property, get_property, call_action, send_command, request_api."""
from __future__ import annotations

import pytest
from homeassistant.core import Context, User
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from unihome.core.types import TransportKind

from .conftest import DOMAIN, light_info, plug_info


@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                state={("1002", 2, 1): False, ("1002", 3, 2): 42.5})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    return entry, harness.transports[TransportKind.XIAOMIHUB]


async def test_all_services_registered(hass, loaded):
    names = {s for (d, s) in hass.services.services if d == DOMAIN}
    assert names == {"send_command", "call_action", "set_property", "get_property", "request_api"}


async def test_set_property(hass, loaded):
    entry, t = loaded
    res = await hass.services.async_call(DOMAIN, "set_property",
                                         {"did": "1002", "siid": 2, "piid": 1, "value": True},
                                         return_response=True)
    assert res["code"] == 0
    assert t.state[("1002", 2, 1)] is True


async def test_set_property_checks_spec(hass, loaded):
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "set_property",
                                       {"did": "1002", "siid": 3, "piid": 2, "value": 1})  # read-only


async def test_get_property(hass, loaded):
    res = await hass.services.async_call(DOMAIN, "get_property", {"did": "1002", "siid": 3, "piid": 2})
    assert res["value"] == 42.5
    assert res["code"] == 0
    assert res["source"] == "xiaomihub"


async def test_unknown_device(hass, loaded):
    with pytest.raises(HomeAssistantError, match="unknown"):
        await hass.services.async_call(DOMAIN, "get_property", {"did": "nope", "siid": 2, "piid": 1})


async def test_bad_ids(hass, loaded):
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "get_property", {"did": "1002", "siid": "x", "piid": 1})


async def test_call_action(hass, loaded):
    entry, t = loaded
    res = await hass.services.async_call(DOMAIN, "call_action",
                                         {"did": "1001", "siid": 3, "aiid": 1, "params": []},
                                         return_response=True)
    assert res["result"] == {"code": 0, "out": []}
    assert t.actions[-1].aiid == 1


async def test_send_command_uses_raw_transport(hass, loaded):
    entry, t = loaded
    res = await hass.services.async_call(DOMAIN, "send_command",
                                         {"did": "1002", "method": "miIO.info"}, return_response=True)
    assert res["via"] == "xiaomihub"
    assert t.requests == [("1002", "miIO.info", None)]


async def test_request_api_needs_login(hass, loaded):
    with pytest.raises(HomeAssistantError, match="not logged in"):
        await hass.services.async_call(DOMAIN, "request_api", {"path": "/home/device_list"})


class FakeApi:
    def __init__(self):
        self.calls = []

    async def _call(self, path, payload):
        self.calls.append((path, payload))
        return {"list": []}


async def test_request_api_admin_only(hass, loaded):
    entry, t = loaded
    api = FakeApi()
    entry.runtime_data.account.api = api
    hass.auth.users["admin"] = User("admin", is_admin=True)
    hass.auth.users["kid"] = User("kid", is_admin=False)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(DOMAIN, "request_api", {"path": "/home/device_list"},
                                       context=Context(user_id="kid"))
    res = await hass.services.async_call(DOMAIN, "request_api", {"path": "/home/device_list", "data": {"a": 1}},
                                         context=Context(user_id="admin"), return_response=True)
    assert res == {"path": "/home/device_list", "result": {"list": []}}
    assert api.calls == [("/home/device_list", {"a": 1})]
    with pytest.raises(HomeAssistantError, match="path"):
        await hass.services.async_call(DOMAIN, "request_api", {"path": "https://evil.example/x"})


async def test_services_fail_cleanly_when_not_loaded(hass, harness):
    entry = await harness.setup()
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="not loaded"):
        await hass.services.async_call(DOMAIN, "get_property", {"did": "1", "siid": 1, "piid": 1})
