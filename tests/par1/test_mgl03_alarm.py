"""Tests for par1 item 4: rooted mgl03 gateway alarm panel & buzzer entities."""
from __future__ import annotations

import asyncio
import json

import pytest
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)

from custom_components.unihome.alarm_control_panel import UniHomeAlarm
from unihome.core.bus import PROP, EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.gateway_root.converters.mgl03 import (
    PROP_ALARM_MODE,
    PROP_ALARM_TRIGGER,
    decode_miio_props,
    is_mgl03,
)
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport


class _FakeMqtt:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []
        self._cb = None
        self.auto_echo = True

    def on_message(self, cb) -> None:
        self._cb = cb

    def on_close(self, cb) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def subscribe(self, topics) -> None:
        pass

    async def publish(self, topic: str, payload: bytes) -> None:
        self.published.append((topic, payload))
        if self.auto_echo and topic == "miio/command" and self._cb is not None:
            doc = json.loads(payload)
            if doc.get("method") == "set_properties":
                self._cb("miio/report", json.dumps({
                    "method": "properties_changed",
                    "params": doc["params"],
                }).encode())
            elif doc.get("method") == "get_properties":
                self._cb("miio/report", json.dumps({
                    "id": doc["id"],
                    "result": [{**p, "value": 2, "code": 0} for p in doc["params"]],
                }).encode())

    def inject(self, topic: str, obj: dict) -> None:
        assert self._cb is not None
        self._cb(topic, json.dumps(obj).encode())


def test_mgl03_model_detection_and_decode():
    assert is_mgl03("lumi.gateway.mgl03") is True
    assert is_mgl03("lumi.gateway.mgl03.v1") is True
    assert is_mgl03("lumi.gateway.mcn001") is False

    props = decode_miio_props({
        "method": "properties_changed",
        "params": [
            {"did": "gw1", "siid": 3, "piid": 1, "value": 2},
            {"did": "gw1", "siid": 3, "piid": 22, "value": True},
        ],
    })
    assert [(p.key.did, p.key.siid, p.key.piid, p.value) for p in props] == [
        ("gw1", 3, 1, 2),
        ("gw1", 3, 22, True),
    ]


@pytest.mark.asyncio
async def test_gateway_root_transport_routes_mgl03_props_over_miio_command():
    bus = EventBus()
    seen: list[PropValue] = []
    bus.subscribe(PROP, seen.append)
    mqtt = _FakeMqtt()
    gw = DeviceInfo(did="100999", model="lumi.gateway.mgl03", name="Hallway Hub", ip="192.0.2.40")
    t = GatewayRootTransport(bus, GatewayRootConfig(host="192.0.2.40", devices=[gw]), mqtt_client=mqtt)
    await t.start()
    try:
        # Inbound miio/report properties_changed updates bus & cache
        mqtt.inject("miio/report", {
            "method": "properties_changed",
            "params": [{"siid": 3, "piid": 1, "value": 1}],  # uses default gw did
        })
        await asyncio.sleep(0.01)
        assert any(p.key == PropKey("100999", 3, 1) and p.value == 1 for p in seen)

        # set_props for mgl03 goes over miio/command (not zigbee/send)
        res = await t.set_props([PropValue(PropKey("100999", 3, 22), True)])
        assert res[0].code == 0 and res[0].value is True
        topic, raw = mqtt.published[-1]
        assert topic == "miio/command"
        cmd = json.loads(raw)
        assert cmd["method"] == "set_properties"
        assert cmd["params"] == [{"did": "100999", "siid": 3, "piid": 22, "value": True}]

        # get_props for uncached mgl03 prop goes over miio/command
        got = await t.get_props([PropKey("100999", 6, 6)])
        assert got[0].code == 0 and got[0].value == 2
        assert mqtt.published[-1][0] == "miio/command"
    finally:
        await t.stop()


@pytest.mark.asyncio
async def test_ha_mgl03_alarm_panel_and_buzzer_entities(hass, harness):
    gw = DeviceInfo(did="200888", model="lumi.gateway.mgl03", name="Multimode Hub", ip="192.0.2.41")
    harness.add(TransportKind.GATEWAY_ROOT, [gw], state={
        ("200888", *PROP_ALARM_MODE): 0,
        ("200888", *PROP_ALARM_TRIGGER): False,
        ("200888", 6, 6): True,
    })
    entry = await harness.setup(options={"gateways": [{"host": "192.0.2.41"}]})
    ents = harness.entities(entry)
    assert "200888_mgl03_alarm" in ents
    assert "200888_mgl03_buzzer" in ents
    assert "200888_mgl03_led" in ents

    alarm: UniHomeAlarm = ents["200888_mgl03_alarm"]
    buzzer = ents["200888_mgl03_buzzer"]
    assert alarm.supported_features & AlarmControlPanelEntityFeature.TRIGGER
    assert alarm.supported_features & AlarmControlPanelEntityFeature.ARM_AWAY

    # Initial disarmed state
    gw_t = harness.transports[TransportKind.GATEWAY_ROOT]
    gw_t.emit("200888", *PROP_ALARM_MODE, 0)
    gw_t.emit("200888", *PROP_ALARM_TRIGGER, False)
    await asyncio.sleep(0.01)
    assert alarm.alarm_state == AlarmControlPanelState.DISARMED

    # Arm away -> writes 3.p.1 = 2
    await alarm.async_alarm_arm_away()
    assert alarm.alarm_state == AlarmControlPanelState.ARMED_AWAY

    # Trigger alarm / buzzer -> writes 3.p.22 = True -> state becomes TRIGGERED
    await alarm.async_alarm_trigger()
    assert alarm.alarm_state == AlarmControlPanelState.TRIGGERED
    assert buzzer.is_on is True

    # Disarm while triggered -> silences buzzer (3.p.22 = False) and sets mode 0
    await alarm.async_alarm_disarm()
    assert alarm.alarm_state == AlarmControlPanelState.DISARMED
    assert buzzer.is_on is False

    # Direct buzzer switch toggle rings/stops buzzer
    await buzzer.async_turn_on()
    assert alarm.alarm_state == AlarmControlPanelState.TRIGGERED
    await buzzer.async_turn_off()
    assert alarm.alarm_state == AlarmControlPanelState.DISARMED
