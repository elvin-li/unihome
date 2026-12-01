"""Per-transport round trip against loopback fakes.

Every number is wall time from the call into the transport to its return (or, for
push, from the fake's send to the PROP landing on the bus). The fakes live in
``tests/<lane>/``; this module only drives them. The number therefore measures the
transport's own code (framing, crypto, parsing, bookkeeping) plus loopback I/O, not a
real device or network.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, PropValue

from .common import idle_probe, measure, summarize, until


class Sizes:
    def __init__(self, quick: bool) -> None:
        self.n = 15 if quick else 300
        self.warm = 3 if quick else 30


async def _push_latency(bus: EventBus, trigger, n: int, match=lambda pv: True, warm: int = 5) -> list[float]:
    """``trigger(i)`` makes the fake push; return ms until the PROP reaches the bus."""
    arrived = asyncio.Event()
    stamp = {"t": 0.0, "dt": 0.0}

    def on(pv: Any) -> None:
        if match(pv) and not arrived.is_set():
            stamp["dt"] = (time.perf_counter() - stamp["t"]) * 1000.0
            arrived.set()

    unsub = bus.subscribe(busmod.PROP, on)
    out: list[float] = []
    try:
        for i in range(n + warm):
            arrived.clear()
            stamp["t"] = time.perf_counter()
            await trigger(i)
            await asyncio.wait_for(arrived.wait(), 2.0)
            if i >= warm:
                out.append(stamp["dt"])
    finally:
        unsub()
    return out


# --------------------------------------------------------------------- xiaomihub
async def bench_xiaomihub(sz: Sizes) -> dict[str, Any]:
    from tests.xhub.fakes import FakeBroker, FakeHub
    from unihome.transports.xiaomihub import XhubConfig, XiaomiHubTransport

    broker = await FakeBroker().start()
    hub = FakeHub(broker)
    hub.availability(True)
    hub.add_mesh_switch("5001")
    bus = EventBus()
    cfg = XhubConfig(mqtt_ports=(broker.port,), http_ports=(1,), probe_window_s=0.3,
                     discovery_settle_s=0.05, probe_connect_timeout_s=0.5, http_timeout_s=0.5,
                     http_refresh_s=3600.0, confirm_timeout_s=1.0)
    t = XiaomiHubTransport(bus, cfg)
    t0 = time.perf_counter()
    await t.start()
    start_ms = (time.perf_counter() - t0) * 1000.0
    try:
        t.register_dids(["5001"])
        hub.state("5001", {"rssi": -50, "s2_p1": False, "s2_p2": 0})
        await asyncio.sleep(0.05)
        k = PropKey("5001", 2, 1)
        i = {"v": 0}

        async def set_confirmed():
            i["v"] += 1
            r = await t.set_props([PropValue(k, bool(i["v"] % 2))])
            assert r[0].code == 0

        async def get_cached():
            await t.get_props([k])

        async def action():
            await t.call_action(ActionCall("5001", 5, 1))

        res = {
            "set_confirmed": summarize(await measure(set_confirmed, sz.n, sz.warm)),
            "get_cached": summarize(await measure(get_cached, sz.n, sz.warm)),
            "action_publish": summarize(await measure(action, sz.n, sz.warm)),
        }
        j = {"v": 0}

        async def trig(_):
            j["v"] += 1
            hub.state("5001", {"rssi": -50, "s2_p2": j["v"]})

        res["push_to_bus"] = summarize(await _push_latency(
            bus, trig, sz.n, match=lambda pv: pv.key == PropKey("5001", 2, 2)))
        res["start_ms"] = round(start_ms, 1)
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        return res
    finally:
        await t.stop()
        await broker.stop()


# ------------------------------------------------------------------- gateway_root
async def bench_gateway_root(sz: Sizes) -> dict[str, Any]:
    """Real AsyncMqttClient to a loopback broker that answers like the in-gateway daemon."""
    from tests.xhub.fakes import FakeBroker
    from unihome.core.types import DeviceInfo
    from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport

    broker = await FakeBroker().start()

    def answer(topic: str, payload: bytes) -> None:
        if topic != "zigbee/send":
            return
        req = json.loads(payload)
        did = req["did"]
        if req["cmd"] in ("read", "write"):
            items = [{"siid": it["siid"], "piid": it["piid"], "value": it.get("value", 1), "code": 0}
                     for it in req["mi_spec"]]
            broker.inject("zigbee/recv", {"cmd": "read_rsp" if req["cmd"] == "read" else "write_rsp",
                                          "did": did, "mi_spec": items})

    broker.hooks.append(answer)
    bus = EventBus()
    cfg = GatewayRootConfig(host="127.0.0.1", port=broker.port, get_timeout=1.0, set_timeout=1.0,
                            devices=[DeviceInfo(did="lumi.a", model="lumi.fake")])
    t = GatewayRootTransport(bus, cfg)
    t0 = time.perf_counter()
    await t.start()
    start_ms = (time.perf_counter() - t0) * 1000.0
    try:
        ctr = {"p": 100}

        async def get_cold():           # unseen prop each time, so the request goes to the gateway
            ctr["p"] += 1
            r = await t.get_props([PropKey("lumi.a", 2, ctr["p"])])
            assert r[0].code == 0

        async def get_cached():
            await t.get_props([PropKey("lumi.a", 2, 101)])

        async def set_echoed():
            r = await t.set_props([PropValue(PropKey("lumi.a", 2, 1), True)])
            assert r[0].code == 0

        async def action():
            await t.call_action(ActionCall("lumi.a", 3, 1))

        res = {
            "get_cold": summarize(await measure(get_cold, sz.n, sz.warm)),
            "get_cached": summarize(await measure(get_cached, sz.n, sz.warm)),
            "set_echoed": summarize(await measure(set_echoed, sz.n, sz.warm)),
            "action_publish": summarize(await measure(action, sz.n, sz.warm)),
        }
        j = {"v": 0}

        async def trig(_):
            j["v"] += 1
            broker.inject("zigbee/recv", {"cmd": "report", "did": "lumi.a",
                                          "mi_spec": [{"siid": 9, "piid": 9, "value": j["v"]}]})

        res["push_to_bus"] = summarize(await _push_latency(
            bus, trig, sz.n, match=lambda pv: pv.key == PropKey("lumi.a", 9, 9)))
        res["start_ms"] = round(start_ms, 1)
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        return res
    finally:
        await t.stop()
        await broker.stop()


# ------------------------------------------------------------------- central_mips
async def bench_central_mips(sz: Sizes) -> dict[str, Any]:
    from tests.central.dnsbuild import FakeBrowser, profile, response
    from tests.central.fakes import FakeHub, Pki
    from unihome.transports.central_mips import CentralMipsTransport, StaticCertProvider

    t_pki = time.perf_counter()
    pki = Pki()
    pki_ms = (time.perf_counter() - t_pki) * 1000.0
    hub = FakeHub(pki.server_context())
    await hub.start()
    bus = EventBus()
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    cfg = {"request_timeout": 1.0, "connect_timeout": 3.0, "reconnect_min": 0.05, "reconnect_max": 0.2,
           "keepalive": 0, "rediscover_interval": 0.5}
    t = CentralMipsTransport(bus, cfg, cert_provider=StaticCertProvider(pki.client_bundle()), browser=browser)
    t0 = time.perf_counter()
    await t.start()
    ok = await until(lambda: t.connected, 5.0)
    start_ms = (time.perf_counter() - t0) * 1000.0
    assert ok, "central_mips fake did not connect"
    try:
        k = PropKey("1001", 2, 2)
        ctr = {"v": 0}

        async def get1():
            r = await t.get_props([k])
            assert r[0].code == 0

        async def get2():
            r = await t.get_props([PropKey("1001", 2, 1), k])
            assert r[0].code == 0

        async def set1():
            ctr["v"] += 1
            r = await t.set_props([PropValue(k, ctr["v"] % 100)])
            assert r[0].code == 0

        async def action():
            await t.call_action(ActionCall("1001", 3, 1, (1, 2)))

        res = {
            "get_1": summarize(await measure(get1, sz.n, sz.warm)),
            "get_2": summarize(await measure(get2, sz.n, sz.warm)),
            "set_1": summarize(await measure(set1, sz.n, sz.warm)),
            "action": summarize(await measure(action, sz.n, sz.warm)),
        }
        j = {"v": 0}

        async def trig(_):
            j["v"] += 1
            await hub.push(f"{t.client_id}/appMsg/notify/iot/1001/property/2.1",
                           {"params": {"did": "1001", "siid": 2, "piid": 1, "value": j["v"]}})

        res["push_to_bus"] = summarize(await _push_latency(
            bus, trig, sz.n, match=lambda pv: pv.key == PropKey("1001", 2, 1)))
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        res["start_ms"] = round(start_ms, 1)
        res["test_pki_gen_ms"] = round(pki_ms, 1)
        res["tls"] = "TLS 1.2+ loopback, ECDSA P-256 certs"
        return res
    finally:
        await t.stop()
        await hub.stop()


# -------------------------------------------------------------------------- miio
async def bench_miio_lan(sz: Sizes) -> dict[str, Any]:
    from tests.miio.fake_device import FAKE_TOKEN, FakeDevice
    from unihome.core.types import DeviceInfo
    from unihome.transports.miio_lan import MiioLanTransport

    dev = await FakeDevice.create()
    dev.props = {(2, p): p * 10 for p in range(1, 41)}
    did = "123456789"
    info = DeviceInfo(did=did, model="fake.miot.v1", token=FAKE_TOKEN, ip="127.0.0.1",
                      extra={"miio_port": dev.port})
    bus = EventBus()
    t = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=1.0, retry_delay=0.01)
    t0 = time.perf_counter()
    await t.start()
    try:
        # first request includes the UDP handshake ("hello")
        t1 = time.perf_counter()
        await t.get_props([PropKey(did, 2, 1)])
        first_ms = (time.perf_counter() - t1) * 1000.0
        start_ms = (t1 - t0) * 1000.0
        keys1 = [PropKey(did, 2, 1)]
        keys16 = [PropKey(did, 2, p) for p in range(1, 17)]
        keys40 = [PropKey(did, 2, p) for p in range(1, 41)]
        ctr = {"v": 0}

        async def get1():
            await t.get_props(keys1)

        async def get16():
            await t.get_props(keys16)

        async def get40():
            await t.get_props(keys40)

        async def set1():
            ctr["v"] += 1
            r = await t.set_props([PropValue(PropKey(did, 2, 1), ctr["v"])])
            assert r[0].code == 0

        async def action():
            await t.call_action(ActionCall(did, 3, 1, (1, 2)))

        req0 = len(dev.requests)
        res = {
            "get_1": summarize(await measure(get1, sz.n, sz.warm)),
            "get_16_one_packet": summarize(await measure(get16, sz.n, sz.warm)),
            "get_40_three_packets": summarize(await measure(get40, sz.n, sz.warm)),
            "set_1": summarize(await measure(set1, sz.n, sz.warm)),
            "action": summarize(await measure(action, sz.n, sz.warm)),
        }
        res["udp_requests_sent"] = len(dev.requests) - req0
        # R3 (H5): packets of one get in flight together with max_inflight=2, on loopback and
        # with a fake 5 ms device reply delay (a LAN round trip is 5 to 30 ms)
        t2 = MiioLanTransport(bus, [info], bind_host="127.0.0.1", timeout=1.0, retry_delay=0.01,
                              max_inflight=2)
        await t2.start()
        try:
            await t2.get_props(keys1)

            async def get40_par():
                await t2.get_props(keys40)

            res["get_40_parallel_2"] = summarize(await measure(get40_par, sz.n, sz.warm))
            dev.delay = 0.005
            m = max(10, sz.n // 10)
            res["get_40_rtt5ms_sequential"] = summarize(await measure(get40, m, 2))
            res["get_40_rtt5ms_parallel_2"] = summarize(await measure(get40_par, m, 2))
        finally:
            dev.delay = 0.0
            await t2.stop()
        res["first_request_with_handshake_ms"] = round(first_ms, 3)
        res["start_ms"] = round(start_ms, 1)
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        return res
    finally:
        await t.stop()
        dev.close()


# ------------------------------------------------------------------- cloud_http
async def _logged_in(cloud):
    from tests.cloud.fakes import FAKE_CLIENT_ID, FAKE_REDIRECT
    from unihome.transports.cloud import MemoryTokenStore, OAuthClient

    class Clock:
        t = 1_000_000.0

        def __call__(self):
            return self.t

    c = OAuthClient(cloud.endpoints(), MemoryTokenStore(), client_id=FAKE_CLIENT_ID,
                    redirect_uri=FAKE_REDIRECT, device_id="unihome.bench", clock=Clock())
    c.authorize_url(state="bench-state")
    await c.exchange_code("fake-code", state="bench-state")
    return c


async def bench_cloud_http(sz: Sizes) -> dict[str, Any]:
    from tests.cloud.fakes import FakeCloud
    from unihome.transports.cloud import CloudHttpTransport, OAuthApi

    cloud = await FakeCloud().start()
    oauth = await _logged_in(cloud)
    bus = EventBus()
    t = CloudHttpTransport(bus, OAuthApi(oauth), list_on_start=False)
    t0 = time.perf_counter()
    await t.start()
    start_ms = (time.perf_counter() - t0) * 1000.0
    try:
        ctr = {"v": 0}

        async def get1():
            r = await t.get_props([PropKey("1001", 2, 1)])
            assert r[0].code == 0

        async def get2():
            r = await t.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
            assert r[0].code == 0

        async def set1():
            ctr["v"] += 1
            r = await t.set_props([PropValue(PropKey("1001", 2, 2), ctr["v"] % 100)])
            assert r[0].code == 0

        async def action():
            await t.call_action(ActionCall("1001", 3, 1, (1,)))

        res = {
            "get_1": summarize(await measure(get1, sz.n, sz.warm)),
            "get_2": summarize(await measure(get2, sz.n, sz.warm)),
            "set_1": summarize(await measure(set1, sz.n, sz.warm)),
            "action": summarize(await measure(action, sz.n, sz.warm)),
            "start_ms": round(start_ms, 1),
            "note": "loopback HTTP, no TLS, no real cloud latency; adds only client-side cost",
        }
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        return res
    finally:
        await t.stop()
        await oauth.close()
        await cloud.close()


# -------------------------------------------------------------------- cloud_mqtt
async def bench_cloud_mqtt(sz: Sizes) -> dict[str, Any]:
    """Cloud MQTT is push only; measure broker publish -> PROP on the bus."""
    from tests.cloud.fakes import FAKE_CLIENT_ID, FakeBroker, FakeCloud
    from unihome.transports.cloud import CloudHttpTransport, CloudMqttTransport, OAuthApi

    cloud = await FakeCloud().start()
    oauth = await _logged_in(cloud)
    broker = await FakeBroker(username=FAKE_CLIENT_ID, password=cloud.access_token).start()
    bus = EventBus()
    http = CloudHttpTransport(EventBus(), OAuthApi(oauth), list_on_start=False)
    ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
    t = CloudMqttTransport(bus, oauth, endpoints=ep, device_source=http, client_uuid="bench",
                           backoff_min=0.02, backoff_max=0.05)
    t0 = time.perf_counter()
    await t.start()
    await t.client.wait_connected(3)
    ok = await until(lambda: bool(broker.clients) and len(broker.clients[0]["subs"]) >= 3, 3.0)
    start_ms = (time.perf_counter() - t0) * 1000.0
    try:
        assert ok
        j = {"v": 0}

        async def trig(_):
            j["v"] += 1
            await broker.publish(
                "device/1001/up/properties_changed/2/1",
                json.dumps({"params": {"did": "1001", "siid": 2, "piid": 1, "value": j["v"]}}).encode(), 0)

        res = {"push_to_bus": summarize(await _push_latency(bus, trig, sz.n)),
               "start_ms": round(start_ms, 1)}
        res["idle_1s"] = await idle_probe(0.5 if sz.n < 50 else 1.0)
        return res
    finally:
        await t.stop()
        await http.stop()
        await oauth.close()
        await broker.close()
        await cloud.close()


SCENARIOS = {
    "xiaomihub": bench_xiaomihub,
    "gateway_root": bench_gateway_root,
    "central_mips": bench_central_mips,
    "miio_lan": bench_miio_lan,
    "cloud_http": bench_cloud_http,
    "cloud_mqtt": bench_cloud_mqtt,
}


async def run(quick: bool = False, only: list[str] | None = None) -> dict[str, Any]:
    sz = Sizes(quick)
    out: dict[str, Any] = {}
    for name, fn in SCENARIOS.items():
        if only and name not in only:
            continue
        try:
            out[name] = await fn(sz)
        except Exception as e:  # keep going; the report shows which transport broke
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out
