import aiohttp
import pytest

from unihome.core.types import PropKey
from unihome.daemon.config import HttpConfig
from unihome.daemon.demo import LAMP, DemoHub
from unihome.daemon.http_api import HttpApi
from unihome.daemon.metrics import Metrics
from unihome.core.bus import EventBus


@pytest.fixture
async def api():
    hub = DemoHub(EventBus())
    a = HttpApi(HttpConfig(port=0, token="s3cret"), hub, Metrics(), lambda: {"mqtt": True})
    await a.start()
    a.base = f"http://127.0.0.1:{a.port}"
    a.hub = hub
    a.auth = {"Authorization": "Bearer s3cret"}
    yield a
    await a.stop()


async def req(api, method, path, auth=True, **kw):
    async with aiohttp.ClientSession(headers=api.auth if auth else {}) as s:
        async with s.request(method, api.base + path, **kw) as r:
            ctype = r.content_type
            return r.status, (await r.json() if ctype == "application/json" else await r.text())


async def test_auth_required_except_healthz(api):
    assert (await req(api, "GET", "/healthz", auth=False))[0] == 200
    assert (await req(api, "GET", "/api/devices", auth=False))[0] == 401
    assert (await req(api, "GET", "/metrics", auth=False))[0] == 401
    async with aiohttp.ClientSession(headers={"Authorization": "Bearer nope"}) as s:
        async with s.get(api.base + "/api/devices") as r:
            assert r.status == 401


async def test_devices_have_no_token(api):
    api.hub.devices[0].token = "00112233445566778899aabbccddeeff"
    status, body = await req(api, "GET", "/api/devices")
    assert status == 200 and [d["did"] for d in body["devices"]] == [LAMP, "demo.sensor"]
    assert "token" not in str(body) and "0011" not in str(body)


async def test_get_and_set_props(api):
    status, body = await req(api, "GET", f"/api/props?key={LAMP}:2:2&key={LAMP}:2:1")
    assert status == 200 and [p["value"] for p in body["props"]] == [50, False]
    status, body = await req(api, "POST", "/api/props",
                             json={"props": [{"did": LAMP, "siid": 2, "piid": 1, "value": True}]})
    assert status == 200 and body["props"][0]["code"] == 0
    assert api.hub.props[PropKey(LAMP, 2, 1)] is True


async def test_action_and_latency_and_health(api):
    status, body = await req(api, "POST", "/api/action", json={"did": LAMP, "siid": 4, "aiid": 1, "params": [1]})
    assert status == 200 and body["result"]["code"] == 0 and api.hub.action_calls[0].params == (1,)
    status, body = await req(api, "GET", "/api/latency")
    assert body["transports"]["xiaomihub"]["connected"] is True
    assert body["transports"]["xiaomihub"]["p50_ms"] == 1.0
    assert await req(api, "GET", "/healthz", auth=False) == (200, {"ok": True, "mqtt": True})


@pytest.mark.parametrize("method,path,kw", [
    ("GET", "/api/props", {}),
    ("GET", "/api/props?key=bad", {}),
    ("GET", "/api/props?key=a:x:1", {}),
    ("POST", "/api/props", {"data": "notjson"}),
    ("POST", "/api/props", {"json": []}),
    ("POST", "/api/props", {"json": {"props": []}}),
    ("POST", "/api/props", {"json": {"props": [{"did": "a", "siid": -1, "piid": 1, "value": 1}]}}),
    ("POST", "/api/props", {"json": {"props": [{"did": "a", "siid": True, "piid": 1, "value": 1}]}}),
    ("POST", "/api/props", {"json": {"props": [{"did": "a", "siid": 1, "piid": 1}]}}),
    ("POST", "/api/action", {"json": {"did": "a", "siid": 1, "aiid": 1, "params": "x"}}),
    ("POST", "/api/action", {"json": {"siid": 1, "aiid": 1}}),
])
async def test_bad_requests_are_400(api, method, path, kw):
    status, body = await req(api, method, path, **kw)
    assert status == 400 and "error" in body


async def test_404_oversize_and_hub_errors(api):
    assert (await req(api, "GET", "/nope"))[0] == 404
    status, _ = await req(api, "POST", "/api/props", data="x" * 70000)
    assert status == 413

    async def boom(_call):
        raise RuntimeError("secret internals")
    api.hub.call_action = boom
    status, body = await req(api, "POST", "/api/action", json={"did": "a", "siid": 1, "aiid": 1})
    assert status == 500 and body == {"error": "internal error"}


async def test_metrics_endpoint_counts_requests(api):
    await req(api, "GET", "/api/devices")
    status, text = await req(api, "GET", "/metrics")
    assert status == 200
    assert 'unihome_http_requests_total{path="/api/devices",status="200"} 1' in text
