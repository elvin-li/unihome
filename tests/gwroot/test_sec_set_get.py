"""R2 sec regression (G2): set_props listens before publishing and needs an echo."""
from __future__ import annotations

import json

from unihome.core.bus import PROP
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.transports.gateway_root.mqtt_bridge import (
    CODE_TIMEOUT, GatewayRootConfig, GatewayRootTransport,
)

from .conftest import FakeMqttClient


class EchoDuringPublish(FakeMqttClient):
    """Delivers the gateway's write echo synchronously inside publish()."""

    async def publish(self, topic, payload, *, qos=0):
        await super().publish(topic, payload, qos=qos)
        msg = json.loads(payload)
        if topic == "zigbee/send" and msg.get("cmd") == "write":
            await self.feed("zigbee/recv", {"cmd": "write_rsp", "did": msg["did"],
                                            "mi_spec": msg["mi_spec"]})


def _t(bus, client, **kw):
    kw.setdefault("set_timeout", 0.2)
    kw.setdefault("get_timeout", 0.2)
    cfg = GatewayRootConfig(devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")], **kw)
    return GatewayRootTransport(bus, cfg, mqtt_client=client)


async def test_g2_echo_during_publish_is_not_lost(bus):
    t = _t(bus, EchoDuringPublish(), set_timeout=1.0)
    await t.start()
    res = await t.set_props([PropValue(key=PropKey("lumi.w", 2, 1), value=True)])
    assert res[0].code == 0 and res[0].value is True


async def test_g2_no_echo_is_timeout_code(bus):
    t = _t(bus, FakeMqttClient())
    await t.start()
    res = await t.set_props([PropValue(key=PropKey("lumi.w", 2, 1), value=True)])
    assert res[0].code == CODE_TIMEOUT


async def test_g2_collector_unsubscribes_when_publish_fails(bus):
    class Boom(FakeMqttClient):
        async def publish(self, topic, payload, *, qos=0):
            raise ConnectionError("gone")

    t = _t(bus, Boom())
    await t.start()
    before = len(bus._subs.get(PROP, ()))
    try:
        await t.set_props([PropValue(key=PropKey("lumi.w", 2, 1), value=True)])
    except ConnectionError:
        pass
    import asyncio
    await asyncio.sleep(0)
    assert len(bus._subs.get(PROP, ())) == before
