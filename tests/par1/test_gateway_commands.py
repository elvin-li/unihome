"""Tests for par1 item 2: gateway force_pair, parent_scan and panel hubs WS/UI controls."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.unihome.websocket import ws_gateway_control
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root import control as ctl
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport


class _FakeMqtt:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []
        self._cb = None
        self.connected = False

    def on_message(self, cb) -> None:
        self._cb = cb

    def on_close(self, cb) -> None:
        pass

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def subscribe(self, topics) -> None:
        pass

    async def publish(self, topic: str, payload: bytes) -> None:
        self.published.append((topic, payload))

    def inject(self, topic: str, obj: dict) -> None:
        assert self._cb is not None
        self._cb(topic, json.dumps(obj).encode())


@pytest.mark.asyncio
async def test_force_pair_plan_confirm_and_auto_accept():
    bus = EventBus()
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="192.0.2.20", devices=[
        DeviceInfo(did="lumi.158d0001a2b3c4", model="lumi.sensor_switch.aq2"),
    ])
    t = GatewayRootTransport(bus, cfg, mqtt_client=mqtt)
    await t.start()
    try:
        # Dry run by default: nothing published
        preview = await t.control("force_pair", seconds=45)
        assert preview["ran"] is False
        assert preview["dry_run"] is True
        assert preview["plan"]["warning"]
        assert mqtt.published == []

        # Wrong confirm refuses
        bad = await t.control("force_pair", dry_run=False, confirm="pair")
        assert bad["ran"] is False
        assert mqtt.published == []

        # Real confirmed force_pair opens 8.0.2109 and arms 8.0.2110 -> 8.0.2111 responder
        res = await t.control("force_pair", seconds=45, dry_run=False, confirm="force_pair")
        assert res["ran"] is True
        assert len(mqtt.published) == 1
        topic, raw = mqtt.published[0]
        assert topic == "zigbee/recv"
        msg = json.loads(raw)
        assert msg["did"] == "lumi.0"
        assert msg["params"] == [{"res_name": ctl.RES_PAIR, "value": 45}]

        # Incoming discovered_mac (8.0.2110) triggers local pair_command (8.0.2111)
        mqtt.inject("zigbee/send", {
            "cmd": "report",
            "did": "lumi.0",
            "params": [{"res_name": ctl.RES_PAIR_DISCOVERED, "value": "0x00158d0001abcdef"}],
        })
        end = asyncio.get_running_loop().time() + 10
        while len(mqtt.published) < 2:
            assert asyncio.get_running_loop().time() < end, "no pair command published"
            await asyncio.sleep(0.005)
        assert len(mqtt.published) == 2
        reply = json.loads(mqtt.published[1][1])
        assert reply == {
            "cmd": "write",
            "did": "lumi.0",
            "params": [{"res_name": ctl.RES_PAIR_CMD, "value": "0x00158d0001abcdef"}],
        }

        # pair_stop disarms force pair
        await t.control("pair_stop", dry_run=False, confirm="pair_stop")
        mqtt.published.clear()
        mqtt.inject("zigbee/send", {
            "cmd": "report",
            "did": "lumi.0",
            "params": [{"res_name": ctl.RES_PAIR_DISCOVERED, "value": "0x00158d0001ffffff"}],
        })
        await asyncio.sleep(0.02)
        assert mqtt.published == []
    finally:
        await t.stop()


@pytest.mark.asyncio
async def test_parent_scan_queries_zigbee_children_or_gateway():
    bus = EventBus()
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="192.0.2.21", devices=[
        DeviceInfo(did="lumi.158d0001a2b3c4", model="lumi.sensor_switch.aq2"),
        DeviceInfo(did="lumi.158d0001d5e6f7", model="lumi.sensor_magnet.aq2"),
    ])
    t = GatewayRootTransport(bus, cfg, mqtt_client=mqtt)
    await t.start()
    try:
        # Dry run lists both Zigbee children
        preview = await t.control("parent_scan")
        assert preview["ran"] is False
        assert len(preview["plan"]["steps"]) == 2
        assert mqtt.published == []

        # Confirmed run publishes read for 8.0.2036 on each child
        res = await t.control("parent_scan", dry_run=False, confirm="parent_scan")
        assert res["ran"] is True
        assert len(mqtt.published) == 2
        dids = {json.loads(p)["did"] for _, p in mqtt.published}
        assert dids == {"lumi.158d0001a2b3c4", "lumi.158d0001d5e6f7"}
        for _, raw in mqtt.published:
            body = json.loads(raw)
            assert body["cmd"] == "read"
            assert body["params"] == [{"res_name": ctl.RES_PARENT}]
    finally:
        await t.stop()


@pytest.mark.asyncio
async def test_ws_gateway_control_preview_and_confirm():
    bus = EventBus()
    mqtt = _FakeMqtt()
    t = GatewayRootTransport(bus, GatewayRootConfig(host="192.0.2.30"), mqtt_client=mqtt)
    await t.start()
    try:
        rt = SimpleNamespace(
            stack=SimpleNamespace(transports=[t]),
            hub=SimpleNamespace(device=lambda _: None),
        )
        entry = SimpleNamespace(runtime_data=rt)
        hass = SimpleNamespace(
            data={"unihome": {}},
            config_entries=SimpleNamespace(async_entries=lambda dom: [entry]),
        )
        conn = MagicMock()
        fn = ws_gateway_control
        while hasattr(fn, "__wrapped__"):
            fn = fn.__wrapped__

        # Dry run preview via WS
        await fn(hass, conn, {"id": 1, "type": "unihome/gateway_control",
                              "gateway": "192.0.2.30", "action": "parent_scan", "dry_run": True})
        res1 = conn.send_result.call_args[0][1]
        assert res1["ran"] is False
        assert len(res1["plan"]["steps"]) == 1

        # Confirmed execution via WS
        await fn(hass, conn, {"id": 2, "type": "unihome/gateway_control",
                              "gateway": "192.0.2.30", "action": "parent_scan",
                              "dry_run": False, "confirm": "parent_scan"})
        res2 = conn.send_result.call_args[0][1]
        assert res2["ran"] is True
        assert len(mqtt.published) == 1
    finally:
        await t.stop()
