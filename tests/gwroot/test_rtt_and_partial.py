"""Regression tests for gateway_root MQTT ping RTT and partial-reply grace."""
from __future__ import annotations

import asyncio
import json
import time

from unihome.core.types import DeviceInfo, PropKey
from unihome.transports.gateway_root.mqtt_bridge import (
    CODE_NO_VALUE,
    GatewayRootConfig,
    GatewayRootTransport,
)


async def test_partial_get_props_finishes_in_grace_and_records_arrival_rtt(bus, fake_mqtt):
    dev = DeviceInfo(did="lumi.switch1", model="lumi.switch.b2lacn02")
    t = GatewayRootTransport(
        bus,
        GatewayRootConfig(get_timeout=3.0, partial_grace=0.05, devices=[dev]),
        mqtt_client=fake_mqtt,
    )
    await t.start()

    async def responder():
        for _ in range(50):
            if any(tp == "zigbee/recv" for tp, _ in fake_mqtt.published):
                break
            await asyncio.sleep(0.002)
        await asyncio.sleep(0.005)
        await fake_mqtt.feed("zigbee/send", {
            "cmd": "read_rsp",
            "did": "lumi.switch1",
            "mi_spec": [{"siid": 2, "piid": 1, "value": True}],
        })

    t0 = time.monotonic()
    resp = asyncio.ensure_future(responder())
    res = await t.get_props([PropKey("lumi.switch1", 2, 1), PropKey("lumi.switch1", 3, 1)])
    elapsed = time.monotonic() - t0
    await resp

    assert elapsed < 0.5
    assert res[0].value is True and res[0].code == 0
    assert res[1].code == -1
    op_rtt = t.pop_op_rtt_ms("lumi.switch1")
    assert op_rtt is not None and op_rtt < 150.0
    assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 150.0


async def test_miio_command_ack_partial_and_error_resolves_immediately(bus, fake_mqtt):
    gw = DeviceInfo(did="123456789", model="lumi.gateway.mgl03")
    t = GatewayRootTransport(
        bus,
        GatewayRootConfig(get_timeout=3.0, partial_grace=0.5, gateway_did="123456789", devices=[gw]),
        mqtt_client=fake_mqtt,
    )
    await t.start()

    async def responder():
        for _ in range(50):
            miio_cmds = [p for tp, p in fake_mqtt.published if tp == "miio/command"]
            if miio_cmds:
                req = json.loads(miio_cmds[-1])
                await fake_mqtt.feed("miio/command_ack", {
                    "id": req["id"],
                    "result": [{"did": "123456789", "siid": 3, "piid": 1, "code": 0, "value": 0}],
                })
                return
            await asyncio.sleep(0.002)

    t0 = time.monotonic()
    resp = asyncio.ensure_future(responder())
    res = await t.get_props([PropKey("123456789", 3, 1), PropKey("123456789", 6, 1)])
    elapsed = time.monotonic() - t0
    await resp

    assert elapsed < 0.2
    assert res[0].code == 0 and res[0].value == 0
    assert res[1].code == -4004
    assert ("123456789", 6, 1) not in t.bridge.cache

    # Also verify top-level error object resolves immediately without waiting 3.0s
    fake_mqtt.published.clear()

    async def responder_err():
        for _ in range(50):
            miio_cmds = [p for tp, p in fake_mqtt.published if tp == "miio/command"]
            if miio_cmds:
                req = json.loads(miio_cmds[-1])
                await fake_mqtt.feed("miio/command_ack", {
                    "id": req["id"],
                    "error": {"code": -4004, "message": "not found"},
                })
                return
            await asyncio.sleep(0.002)

    t1 = time.monotonic()
    resp2 = asyncio.ensure_future(responder_err())
    res2 = await t.get_props([PropKey("123456789", 7, 1)])
    elapsed2 = time.monotonic() - t1
    await resp2

    assert elapsed2 < 0.2
    assert res2[0].code == -4004


async def test_broker_ping_rtt_replaces_op_seed_and_resists_slow_device(bus, fake_mqtt):
    ping_cbs = []

    def on_ping(cb):
        ping_cbs.append(cb)

    async def ping(timeout: float = 5.0) -> float:
        rtt = 2.1
        for cb in ping_cbs:
            cb(rtt)
        return rtt

    fake_mqtt.on_ping = on_ping
    fake_mqtt.ping = ping

    dev = DeviceInfo(did="lumi.plug1", model="lumi.plug.mmeu01")
    t = GatewayRootTransport(
        bus,
        GatewayRootConfig(get_timeout=3.0, partial_grace=0.25, devices=[dev]),
        mqtt_client=fake_mqtt,
    )
    # Seed initial op-level slow RTT before first ping callback fires
    t._record_arrival_rtt({("lumi.plug1", 2, 1): None}, {}, time.monotonic() - 0.25)
    assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma >= 200.0

    await t.start()
    await asyncio.sleep(0)
    assert t.health.rtt_ms_ewma is not None and t.health.rtt_ms_ewma < 10.0

    # Subsequent slow device op RTT does not drag health.rtt_ms_ewma back up once ping RTT is active
    t._record_arrival_rtt({("lumi.plug1", 2, 1): None}, {}, time.monotonic() - 2.5)
    assert t.health.rtt_ms_ewma < 10.0
    await t.stop()


async def test_sleepy_zigbee_expanded_models_fast_no_value(bus, fake_mqtt):
    devs = [
        DeviceInfo(did="lumi.rem1", model="lumi.remote"),
        DeviceInfo(did="lumi.knob1", model="lumi.knob.v1"),
        DeviceInfo(did="lumi.sw86", model="lumi.ctrl_86sw1"),
    ]
    t = GatewayRootTransport(
        bus,
        GatewayRootConfig(get_timeout=3.0, devices=devs),
        mqtt_client=fake_mqtt,
    )
    await t.start()

    t0 = time.monotonic()
    res = await t.get_props([
        PropKey("lumi.rem1", 1, 1),
        PropKey("lumi.knob1", 1, 1),
        PropKey("lumi.sw86", 1, 1),
    ])
    elapsed = time.monotonic() - t0
    assert elapsed < 0.2
    assert all(r.code == CODE_NO_VALUE for r in res)
    assert not any(tp == "zigbee/recv" for tp, _ in fake_mqtt.published)
