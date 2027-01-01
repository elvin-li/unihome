"""R2 sec regression (G3): cached props expire after cache_ttl."""
from __future__ import annotations

import json

from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.transports.gateway_root.mqtt_bridge import (
    GatewayRootConfig,
    GatewayRootTransport,
    _partition_collected,
)

from .conftest import FakeMqttClient


def _t(bus, client, **kw):
    kw.setdefault("get_timeout", 0.2)
    cfg = GatewayRootConfig(devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")], **kw)
    return GatewayRootTransport(bus, cfg, mqtt_client=client)


def test_collected_mesh_results_are_partitioned_in_one_scan() -> None:
    class CountingResults(dict):
        items_calls = 0

        def items(self):
            self.items_calls += 1
            return super().items()

    results = CountingResults(
        {
            ("mesh.a", 2, 1): PropValue(PropKey("mesh.a", 2, 1), 10),
            ("mesh.a", 2, 2): PropValue(PropKey("mesh.a", 2, 2), None, code=-1),
            ("mesh.b", 2, 1): PropValue(PropKey("mesh.b", 2, 1), None, code=-1),
        }
    )

    ok, seen_dids, ok_dids = _partition_collected(results)

    assert results.items_calls == 1
    assert list(ok) == [("mesh.a", 2, 1)]
    assert seen_dids == {"mesh.a", "mesh.b"}
    assert ok_dids == {"mesh.a"}


async def test_g3_stale_cache_is_requeried(bus):
    client = FakeMqttClient()
    t = _t(bus, client, cache_ttl=30.0)
    await t.start()
    now = [1000.0]
    t.bridge.clock = lambda: now[0]
    await client.feed("zigbee/send", {"cmd": "report", "did": "lumi.w",
                                      "mi_spec": [{"siid": 2, "piid": 1, "value": 1}]})
    n = len(client.published)
    res = await t.get_props([PropKey("lumi.w", 2, 1)])
    assert res[0].value == 1 and len(client.published) == n  # fresh: served from cache

    now[0] += 31
    res = await t.get_props([PropKey("lumi.w", 2, 1)])
    assert len(client.published) == n + 1  # stale: re-read from the device
    assert json.loads(client.published[-1][1])["cmd"] == "read"
    assert res[0].value == 1  # no reply in time: last known value still returned


async def test_g3_ttl_zero_disables_cache(bus):
    client = FakeMqttClient()
    t = _t(bus, client, cache_ttl=0)
    await t.start()
    await client.feed("zigbee/send", {"cmd": "report", "did": "lumi.w",
                                      "mi_spec": [{"siid": 2, "piid": 1, "value": 1}]})
    n = len(client.published)
    await t.get_props([PropKey("lumi.w", 2, 1)])
    assert len(client.published) == n + 1


async def test_g3_stale_ble_value_served_without_waiting(bus):
    import asyncio
    client = FakeMqttClient()
    cfg = GatewayRootConfig(devices=[DeviceInfo(did="blt.3.x", model="m", protocol="ble")],
                            cache_ttl=0, get_timeout=5.0)
    t = GatewayRootTransport(bus, cfg, mqtt_client=client)
    await t.start()
    t.bridge.cache[("blt.3.x", 2, 1)] = __import__(
        "unihome.core.types", fromlist=["PropValue"]).PropValue(
        key=PropKey("blt.3.x", 2, 1), value=7)
    t.bridge.cache_ts[("blt.3.x", 2, 1)] = 0.0
    res = await asyncio.wait_for(t.get_props([PropKey("blt.3.x", 2, 1)]), 1.0)
    assert res[0].value == 7
