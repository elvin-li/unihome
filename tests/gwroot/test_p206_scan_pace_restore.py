"""P206: parent_scan is paced; manual recovery restores only devices the loss took offline."""
from __future__ import annotations

import asyncio
import json

from unihome.core.bus import AVAILABILITY
from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root import mqtt_bridge as mb_mod
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport
from unihome.transports.gateway_root.root import MqttRecoveryResult

from .conftest import FakeMqttClient


class _DropFake(FakeMqttClient):
    def __init__(self) -> None:
        super().__init__()
        self.close_cb = None
        self.refuse = False

    def on_close(self, cb) -> None:
        self.close_cb = cb

    async def connect(self) -> None:
        if self.refuse:
            raise ConnectionRefusedError("down")
        await super().connect()

    def drop(self) -> None:
        self.connected = False
        self.close_cb()


async def test_parent_scan_paces_publishes(bus, monkeypatch) -> None:
    children = [f"lumi.158d0001a2b3{i:02x}" for i in range(10)]
    client = FakeMqttClient()
    cfg = GatewayRootConfig(host="192.0.2.21", devices=[DeviceInfo(did=d, model="lumi.sensor_magnet.aq2")
                                                        for d in children])
    t = GatewayRootTransport(bus, cfg, mqtt_client=client)
    await t.start()
    pauses: list[int] = []
    real_sleep = asyncio.sleep

    async def _rec_sleep(delay, *a, **kw):
        if delay == mb_mod._PARENT_SCAN_PACE_S:
            pauses.append(len(client.published))
            delay = 0
        return await real_sleep(delay, *a, **kw)

    monkeypatch.setattr(asyncio, "sleep", _rec_sleep)
    try:
        client.published.clear()
        res = await t.control("parent_scan", dry_run=False, confirm="parent_scan")
        assert res["ran"] is True
        assert len(res["results"]) == 10 and all(r["ok"] for r in res["results"])
        assert [json.loads(p)["did"] for _, p in client.published] == children
        every = mb_mod._PARENT_SCAN_PACE_EVERY
        assert pauses == list(range(every, 10, every))
        assert 0.05 <= mb_mod._PARENT_SCAN_PACE_S <= 0.1
    finally:
        monkeypatch.setattr(asyncio, "sleep", real_sleep)
        await t.stop()


async def test_force_recovery_keeps_reported_offline_devices_offline(bus) -> None:
    client = _DropFake()
    cfg = GatewayRootConfig(
        host="192.0.2.22",
        devices=[DeviceInfo(did="lumi.alive", model="m", online=True),
                 DeviceInfo(did="lumi.dead", model="m", online=True)],
        reconnect_min=30.0, reconnect_max=60.0,
    )
    t = GatewayRootTransport(bus, cfg, mqtt_client=client)
    avail: list = []
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    try:
        br = t.bridge
        assert br.connected
        br.devices["lumi.dead"].online = False      # gateway reported 8.0.2102=offline
        client.refuse = True
        client.drop()
        assert br.devices["lumi.alive"].online is False
        client.refuse = False
        avail.clear()

        async def _ok():
            return MqttRecoveryResult(status="recovered", ok=True, reason="", hint="")

        res = await br.trigger_mqtt_recovery(force=True, recover_fn=_ok)
        assert res.ok and br.connected
        assert br.devices["lumi.alive"].online is True
        assert br.devices["lumi.dead"].online is False
        assert not any(a[0] == "lumi.dead" and a[1] is True for a in avail)
    finally:
        await t.stop()
