"""services.py branch coverage: every error path of every service, plus gateway_control
routing (no gateway, ambiguous, by host, by did) and control errors."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.core import Context, ServiceCall, User
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from custom_components.unihome import services as svc
from unihome.core.types import TransportKind
from unihome.transports.gateway_root.control import ControlError

from .conftest import DOMAIN, light_info, plug_info


@pytest.fixture
async def rt(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                state={("1002", 2, 1): False, ("1002", 3, 2): 42.5})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    return entry.runtime_data


def call(name, **data):
    return ServiceCall(DOMAIN, name, data)


async def run(hass, name, **data):
    return await svc.HANDLERS[name][0](hass, call(name, **data))


async def test_not_loaded(hass):
    with pytest.raises(HomeAssistantError, match="not loaded"):
        svc.get_runtime(hass)


def test_small_helpers():
    with pytest.raises(HomeAssistantError):
        svc._int({"siid": True}, "siid")
    with pytest.raises(HomeAssistantError, match="range"):
        svc._int({"siid": 0}, "siid")
    assert svc._jsonable({1: (b"x", None)}) == {"1": ["b'x'", None]}
    assert svc.mask_secret("abc") == "***" and svc.mask_secret("0123456789") == "0123****6789"
    assert svc.api_path_allowed("/home/rpc/miIO.info") and not svc.api_path_allowed("/home/rpc/a b")
    assert not svc.api_path_allowed("/nope")


async def test_admin_checks(hass, rt):
    hass.auth.users["u1"] = User("u1", is_admin=False)
    c = ServiceCall(DOMAIN, "renew_devices", {}, Context(user_id="u1"))
    with pytest.raises(Unauthorized):
        await svc._require_admin(hass, c)
    with pytest.raises(Unauthorized):
        await svc._require_admin(hass, ServiceCall(DOMAIN, "x", {}, Context(user_id="ghost")))


async def test_property_and_action_errors(hass, rt, monkeypatch):
    async def boom(keys):
        raise RuntimeError("x")

    monkeypatch.setattr(rt.hub, "get_props", boom)
    with pytest.raises(HomeAssistantError, match="read failed"):
        await run(hass, "get_property", did="1002", siid=2, piid=1)
    with pytest.raises(HomeAssistantError, match="params must be a list"):
        await run(hass, "call_action", did="1002", siid=2, aiid=1, params="x")


async def test_send_command_errors(hass, rt, harness):
    with pytest.raises(HomeAssistantError, match="method is required"):
        await run(hass, "send_command", did="1002", method="")
    t = harness.transports[TransportKind.XIAOMIHUB]

    async def bad(did, method, params=None):
        raise OSError("x")

    t.request = bad
    with pytest.raises(HomeAssistantError, match="failed on"):
        await run(hass, "send_command", did="1002", method="miIO.info")
    t.request = None
    with pytest.raises(HomeAssistantError, match="no transport"):
        await run(hass, "send_command", did="1002", method="miIO.info")


class Api:
    def __init__(self, fail=False):
        self.fail = fail

    async def request(self, path, data):
        if self.fail:
            raise ValueError("x")
        return {"ok": path}


async def test_request_api_errors(hass, rt):
    with pytest.raises(HomeAssistantError, match="not logged in"):
        await run(hass, "request_api", path="/home/device_list")
    rt.account.cloud = lambda: {"api": Api()}
    for path in ("home", "/a/../b", "https://x", "/" + "a" * 201):
        with pytest.raises(HomeAssistantError, match="API path"):
            await run(hass, "request_api", path=path)
    with pytest.raises(HomeAssistantError, match="allow list"):
        await run(hass, "request_api", path="/user/delete")
    with pytest.raises(HomeAssistantError, match="data must be an object"):
        await run(hass, "request_api", path="/home/device_list", data=[1])
    assert (await run(hass, "request_api", path="/home/device_list"))["result"] == {"ok": "/home/device_list"}
    rt.account.cloud = lambda: {"api": Api(fail=True)}
    with pytest.raises(HomeAssistantError, match="cloud request failed"):
        await run(hass, "request_api", path="/home/device_list")
    rt.account.cloud = lambda: {"api": object()}
    with pytest.raises(HomeAssistantError, match="raw requests"):
        await run(hass, "request_api", path="/home/device_list")


async def test_secrets_from_cloud_and_missing(hass, rt):
    rt.account.tokens = lambda: {"1001": "aaaabbbbccccdddd"}
    rt.account.bindkeys = lambda: {"1001": "1111222233334444"}
    rt.hub.device("1001").token = None
    t = await run(hass, "get_token", did="1001")
    assert t["source"] == "cloud" and t["masked"]
    b = await run(hass, "get_bindkey", did="1001", reveal=True)
    assert b["bindkey"] == "1111222233334444" and b["source"] == "cloud"
    none = await run(hass, "get_bindkey", did="1002")
    assert none["bindkey"] is None


async def test_renew_errors(hass, rt):
    with pytest.raises(HomeAssistantError, match="not logged in"):
        await run(hass, "renew_devices")
    rt.account.data = {"region": "cn"}

    class LoginError(Exception):
        pass

    async def fail_login():
        raise LoginError("session gone")

    rt.account.async_renew = fail_login
    with pytest.raises(HomeAssistantError, match="session gone"):
        await run(hass, "renew_devices")

    async def fail_other():
        raise OSError("x")

    rt.account.async_renew = fail_other
    with pytest.raises(HomeAssistantError, match="device sync failed"):
        await run(hass, "renew_devices")


async def test_refresh_spec_targets(hass, rt):
    # no fetcher in tests: both fail, but the list form was accepted and each did checked
    res = await run(hass, "refresh_spec", did=["1001", "1002"])
    assert sorted(res["failed"]) == ["1001", "1002"]
    with pytest.raises(HomeAssistantError):
        await run(hass, "refresh_spec", did="nope")
    assert sorted((await run(hass, "refresh_spec"))["failed"]) == ["1001", "1002"]


async def test_speaker_errors(hass, rt):
    with pytest.raises(HomeAssistantError, match="mode"):
        await run(hass, "intelligent_speaker", did="1002", text="x", mode="sing")
    with pytest.raises(HomeAssistantError, match="text must be"):
        await run(hass, "intelligent_speaker", did="1002", text="x" * 501)
    with pytest.raises(HomeAssistantError, match="wake-up"):
        await run(hass, "intelligent_speaker", did="1002", mode="wake_up")
    with pytest.raises(HomeAssistantError, match="text action"):
        await run(hass, "intelligent_speaker", did="1002", text="hi")


def test_speaker_call_unknown_inputs():
    act = SimpleNamespace(name="execute-text-directive", siid=5, aiid=4, in_=(1, 2, 3))
    props = {2: SimpleNamespace(is_bool=False, is_numeric=True), 3: SimpleNamespace(is_bool=False, is_numeric=False)}
    s = SimpleNamespace(actions={4: act}, properties=props)
    spec = SimpleNamespace(services_named=lambda n: [s], service=lambda siid: s)
    with pytest.raises(HomeAssistantError, match="inputs"):
        svc.speaker_call(spec, "t", "execute", True)
    act.in_ = (1, 2)
    assert svc.speaker_call(spec, "t", "execute", True) == (5, 4, ["t", 1])
    assert svc.speaker_call(spec, "t", "play", True) == (5, 4, ["t", 0])
    spec2 = SimpleNamespace(services_named=lambda n: [s], service=lambda siid: None)
    with pytest.raises(HomeAssistantError):
        svc.speaker_call(spec2, "t", "execute", False)


# ------------------------------------------------------------------ gateway_control routing


class Gw:
    kind = TransportKind.GATEWAY_ROOT

    def __init__(self, host, err=None):
        self.config = SimpleNamespace(host=host)
        self.err = err
        self.calls = []

    async def control(self, action, **kw):
        self.calls.append((action, kw))
        if self.err:
            raise self.err
        return {"ran": True, "results": [{"step": "x", "ok": False}], "plan": {}}


async def test_gateway_routing(hass, rt, monkeypatch):
    with pytest.raises(HomeAssistantError, match="no rooted gateway"):
        await run(hass, "gateway_control", action="pair")
    a, b = Gw("192.0.2.50"), Gw("192.0.2.51")
    monkeypatch.setattr(rt.stack, "transports", [a, b, *rt.stack.transports])
    with pytest.raises(HomeAssistantError, match="name the rooted gateway"):
        await run(hass, "gateway_control", action="pair")
    res = await run(hass, "gateway_control", action="pair", gateway="192.0.2.51", dry_run=False, confirm="pair")
    assert res["ran"] and b.calls and not a.calls
    rt.hub.device("1001").ip = "192.0.2.50"
    await run(hass, "gateway_control", action="pair", gateway="1001")
    assert a.calls and a.calls[0][1]["dry_run"] is True
    a.err = ControlError("bad did")
    with pytest.raises(HomeAssistantError, match="bad did"):
        await run(hass, "gateway_control", action="remove", gateway="1001")


def test_shell_factory_default(hass):
    from unihome.transports.gateway_root import TelnetShell

    assert svc._shell_factory(hass) is TelnetShell


async def test_register_twice_and_unregister(hass, rt):
    svc.async_register_services(hass)                 # already there: no-op
    svc.async_unregister_services(hass)
    assert not hass.services.has_service(DOMAIN, "set_property")
