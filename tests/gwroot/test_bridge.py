"""MqttBridge decode-to-bus and GatewayRootTransport control paths."""
from __future__ import annotations

import asyncio
import json

import pytest

from unihome.core.bus import AVAILABILITY, EVENT, PROP
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.gateway_root.mqtt_bridge import (
    GatewayRootConfig,
    GatewayRootTransport,
)


def _transport(bus, fake_mqtt, **cfg):
    cfg.setdefault("get_timeout", 0.4)
    cfg.setdefault("set_timeout", 0.2)
    config = GatewayRootConfig(**cfg)
    return GatewayRootTransport(bus, config, mqtt_client=fake_mqtt)


async def test_start_subscribes_and_seeds_devices(bus, fake_mqtt):
    dev = DeviceInfo(did="lumi.a", model="lumi.sensor_ht")
    t = _transport(bus, fake_mqtt, devices=[dev])
    seen = []
    bus.subscribe("devices", lambda p: seen.append(p))
    await t.start()
    assert fake_mqtt.connected
    assert "zigbee/recv" in fake_mqtt.subscribed and "miio/report" in fake_mqtt.subscribed
    assert t.can_reach("lumi.a")
    assert seen and seen[0][0] is TransportKind.GATEWAY_ROOT


async def test_inbound_zigbee_report_updates_bus_and_cache(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    props, avail = [], []
    bus.subscribe(PROP, props.append)
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    await fake_mqtt.feed("zigbee/recv", {"cmd": "report", "did": "lumi.new",
                                         "mi_spec": [{"siid": 2, "piid": 1, "value": 21}]})
    assert len(props) == 1 and props[0].value == 21
    assert t.can_reach("lumi.new")  # auto-registered from the report
    assert avail and avail[0] == ("lumi.new", True, TransportKind.GATEWAY_ROOT)
    assert bus is t.bus
    # cache now serves get_props without any request to the gateway
    before = len(fake_mqtt.published)
    res = await t.get_props([PropKey("lumi.new", 2, 1)])
    assert res[0].value == 21 and len(fake_mqtt.published) == before


async def test_inbound_ble_event_to_bus(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    props, events = [], []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)
    await t.start()
    await fake_mqtt.feed("miio/report", {
        "method": "_async.ble_event",
        "params": {"dev": {"did": "blt.3.s"},
                   "evt": [{"eid": 0x1004, "edata": "e400"},
                           {"eid": 0x0003, "edata": "01"}]},
    })
    assert any(p.value == 22.8 for p in props)
    assert events and events[0].eiid == 2


async def test_get_props_requests_and_collects(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.q", model="m")])
    await t.start()
    key = PropKey("lumi.q", 2, 1)

    async def responder():
        # wait until the read command is published, then reply with a report
        for _ in range(50):
            if any(tp == "zigbee/send" for tp, _ in fake_mqtt.published):
                break
            await asyncio.sleep(0.005)
        await fake_mqtt.feed("zigbee/recv", {"cmd": "read_rsp", "did": "lumi.q",
                                             "mi_spec": [{"siid": 2, "piid": 1, "value": 99}]})

    resp = asyncio.ensure_future(responder())
    res = await t.get_props([key])
    await resp
    assert res[0].value == 99
    sent = json.loads(fake_mqtt.published[0][1])
    assert sent["cmd"] == "read" and fake_mqtt.published[0][0] == "zigbee/send"


async def test_get_props_timeout_returns_error_code(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.q", model="m")])
    await t.start()
    res = await t.get_props([PropKey("lumi.q", 9, 9)])
    assert res[0].value is None and res[0].code == -1


async def test_set_props_publishes_and_times_out_without_echo(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")])
    await t.start()
    res = await t.set_props([PropValue(key=PropKey("lumi.w", 2, 1), value=True)])
    assert res[0].value is True and res[0].code == -704001  # G2: no echo is not success
    sent = json.loads(fake_mqtt.published[-1][1])
    assert sent["cmd"] == "write" and sent["mi_spec"][0]["value"] is True


async def test_set_props_uses_echo_when_present(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")],
                   set_timeout=0.5)
    await t.start()
    key = PropKey("lumi.w", 2, 1)

    async def echo():
        for _ in range(50):
            if any(tp == "zigbee/send" for tp, _ in fake_mqtt.published):
                break
            await asyncio.sleep(0.005)
        await fake_mqtt.feed("zigbee/recv", {"cmd": "write_rsp", "did": "lumi.w",
                                             "mi_spec": [{"siid": 2, "piid": 1, "value": False}]})

    e = asyncio.ensure_future(echo())
    res = await t.set_props([PropValue(key=key, value=True)])
    await e
    assert res[0].value is False  # the gateway's echoed value wins


async def test_ble_set_and_action_not_supported(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="blt.3.s", model="m", protocol="ble")])
    await t.start()
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(key=PropKey("blt.3.s", 2, 1), value=1)])
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall(did="blt.3.s", siid=2, aiid=1))


async def test_call_action_publishes(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.v", model="m", protocol="zigbee")])
    await t.start()
    out = await t.call_action(ActionCall(did="lumi.v", siid=4, aiid=1, params=(3,)))
    assert out["code"] == 0
    sent = json.loads(fake_mqtt.published[-1][1])
    assert sent["cmd"] == "action" and sent["mi_spec"][0]["in"] == [3]


async def test_control_requires_connection(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    with pytest.raises(TransportError):
        await t.get_props([PropKey("x", 1, 1)])


async def test_stop_disconnects(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    await t.start()
    await t.stop()
    assert not fake_mqtt.connected and not t.health.connected


async def test_supports_push(bus, fake_mqtt):
    assert _transport(bus, fake_mqtt).supports_push is True
