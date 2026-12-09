"""Regression tests for lane1 gateway_root fixes: BLE/Mesh keepalive, MGW2, zigbee_lumi MIoT."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue  # noqa: E402
from unihome.transports.gateway_root.converters import mgl03 as mgl03_conv  # noqa: E402
from unihome.transports.gateway_root.converters import zigbee as zigbee_conv  # noqa: E402
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    CODE_NO_VALUE,
    DEFAULT_SUB_TOPICS,
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)
from unihome.transports.gateway_root.root import RootManager  # noqa: E402


class _FakeMqtt:
    def __init__(self) -> None:
        self.cb: Any = None
        self.subscribed: list[str] = []
        self.published: list[tuple[str, bytes]] = []

    def on_message(self, cb: Any) -> None:
        self.cb = cb

    def on_close(self, _cb: Any) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def subscribe(self, topics: list[str]) -> None:
        self.subscribed.extend(topics)

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        self.published.append((topic, payload))

    async def disconnect(self) -> None:
        pass

    def inject(self, topic: str, payload: dict[str, Any]) -> None:
        assert self.cb is not None
        self.cb(topic, json.dumps(payload).encode("utf-8"))


@pytest.mark.asyncio
async def test_ble_mesh_and_ble_keepalive_and_offline_frames() -> None:
    bus = EventBus()
    avail: list[Any] = []
    bus.subscribe(AVAILABILITY, avail.append)

    gw = DeviceInfo(did="gw_mcn", model="lumi.gateway.mcn001", protocol="wifi")
    mesh_other = DeviceInfo(
        did="1161972800",
        model="linp.sensor_occupy.hb01",
        protocol="ble_mesh",
        parent_did="other_speaker",
        online=False,
    )
    ble_dev = DeviceInfo(
        did="blt.3.keep1",
        model="miaomiaoce.sensor_ht.t2",
        protocol="ble",
        online=False,
    )
    excluded = DeviceInfo(did="1161972999", model="linp.sensor_occupy.hb01", protocol="ble_mesh")

    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.20",
        gateway_did="gw_mcn",
        devices=[gw, mesh_other, ble_dev, excluded],
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    tr.set_excluded(["1161972999"])
    await tr.start()
    try:
        # Cross-parent BLE Mesh starts unreachable because it isn't in bridge.heard yet
        assert tr.can_reach("1161972800") is False

        # _sync.ble_mesh_keep_alive on miio/report warms bridge.heard, online, and rssi
        mqtt.inject(
            "miio/report",
            {
                "method": "_sync.ble_mesh_keep_alive",
                "params": [
                    {"did": "1161972800", "rssi": -61},
                    {"did": "1161972999", "rssi": -50},  # excluded
                    {"did": "1161972888", "rssi": -72},  # unknown -> auto-registered
                ],
            },
        )
        assert "1161972800" in bridge.heard
        assert tr.can_reach("1161972800") is True
        assert bridge.devices["1161972800"].online is True
        assert bridge.devices["1161972800"].extra["rssi"] == -61
        assert "1161972999" not in bridge.heard
        assert bridge.devices["1161972888"].extra["rssi"] == -72

        # _sync.ble_keep_alive on central/report marks BLE device online & updates rssi
        mqtt.inject(
            "central/report",
            {"method": "_sync.ble_keep_alive", "params": [{"did": "blt.3.keep1", "rssi": -68}]},
        )
        assert "blt.3.keep1" in bridge.heard
        assert bridge.devices["blt.3.keep1"].online is True
        assert bridge.devices["blt.3.keep1"].extra["rssi"] == -68

        # _sync.ble_mesh_offline ({"list": [...]}) discards from heard and marks offline
        mqtt.inject(
            "central/report",
            {"method": "_sync.ble_mesh_offline", "params": {"list": [{"did": "1161972800"}]}},
        )
        assert "1161972800" not in bridge.heard
        assert tr.can_reach("1161972800") is False
        assert bridge.devices["1161972800"].online is False
        assert any(a[0] == "1161972800" and a[1] is False for a in avail)

        # List form of _sync.ble_mesh_offline also handled cleanly
        mqtt.inject(
            "miio/report",
            {"method": "_sync.ble_mesh_offline", "params": [{"did": "1161972888"}]},
        )
        assert "1161972888" not in bridge.heard
        assert bridge.devices["1161972888"].online is False
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_mgw2_and_broader_gateways_central_report_and_root_classify() -> None:
    assert DEFAULT_SUB_TOPICS == ("zigbee/send", "miio/report", "miio/command_ack")
    assert mgl03_conv.is_mgl03("lumi.gateway.mcn001") is False
    assert mgl03_conv.is_gateway_model("lumi.gateway.mgl03") is True
    assert mgl03_conv.is_gateway_model("lumi.gateway.mcn001") is True
    assert mgl03_conv.is_gateway_model("lumi.gateway.mgl001") is True
    assert mgl03_conv.is_gateway_model("lumi.gateway.mgl01") is True
    assert mgl03_conv.is_gateway_model("xiaomi.gateway.hub1") is True
    assert mgl03_conv.is_gateway_model("lumi.sensor_ht") is False

    mgr = RootManager()
    assert mgr.classify(DeviceInfo(did="g1", model="lumi.gateway.mgl001")) == "multimode_gw2"
    assert mgr.classify(DeviceInfo(did="g2", model="lumi.gateway.mcn001")) == "multimode_gw2"

    bus = EventBus()
    props: list[PropValue] = []
    events: list[Event] = []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)

    gw2 = DeviceInfo(did="900001", model="lumi.gateway.mcn001", protocol="wifi")
    hub1 = DeviceInfo(did="900002", model="xiaomi.gateway.hub1", protocol="wifi")
    mqtt = _FakeMqtt()
    # Intentionally omit gateway_did to verify fallback works for mcn001 (not only mgl03)
    cfg = GatewayRootConfig(host="10.0.0.21", devices=[gw2])
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    await tr.start()
    try:
        assert "central/report" in mqtt.subscribed
        assert tr._is_gateway_miio("900001") is True
        assert tr._is_mesh_subdevice("900001") is False

        # central/report routes properties_changed and event_occured using gw_did fallback
        mqtt.inject(
            "central/report",
            {
                "method": "properties_changed",
                "params": [{"siid": 6, "piid": 3, "value": 80}],
            },
        )
        mqtt.inject(
            "central/report",
            {
                "method": "event_occured",
                "params": {"siid": 4, "eiid": 1, "arguments": []},
            },
        )
        assert any(p.key == PropKey("900001", 6, 3) and p.value == 80 for p in props)
        assert any(e.did == "900001" and e.siid == 4 and e.eiid == 1 for e in events)
    finally:
        await tr.stop()

    # Non-numeric or hub1 gateway model also resolves _is_gateway_miio / not _is_mesh_subdevice
    tr2 = GatewayRootTransport(bus, GatewayRootConfig(host="10.0.0.22", devices=[hub1]), mqtt_client=_FakeMqtt())
    assert tr2._is_gateway_miio("900002") is True
    assert tr2._is_mesh_subdevice("900002") is False


@pytest.mark.asyncio
async def test_zigbee_lumi_ht_weather_wleak_smoke_natgas_miot_bridges() -> None:
    bus = EventBus()
    props: list[PropValue] = []
    events: list[Event] = []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    weather = DeviceInfo(
        did="lumi.w1",
        model="lumi.weather",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:lumi-weather-v1:1",
    )
    ht_local = DeviceInfo(did="lumi.ht_local", model="lumi.sensor_ht", protocol="zigbee", parent_did="gw1", urn="")
    wleak = DeviceInfo(
        did="lumi.wl1",
        model="lumi.sensor_wleak.aq1",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:submersion-sensor:0000A024:lumi-aq1:1",
    )
    smoke = DeviceInfo(
        did="lumi.sm1",
        model="lumi.sensor_smoke",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:smoke-sensor:0000A023:lumi-v1:1",
    )
    natgas = DeviceInfo(
        did="lumi.ng1",
        model="lumi.sensor_natgas",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:gas-sensor:0000A022:lumi-v1:1",
    )

    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.30",
        gateway_did="gw1",
        devices=[gw, weather, ht_local, wleak, smoke, natgas],
        get_timeout=3.0,
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    await tr.start()
    try:
        # lumi.weather without trailing dot is recognized as sleepy zigbee -> fast -4001
        t0 = time.monotonic()
        miss = await tr.get_props([PropKey("lumi.w1", 2, 1)])
        assert (time.monotonic() - t0) < 0.5
        assert miss[0].code == CODE_NO_VALUE

        # 1. lumi.weather 0.1.85 / 0.2.85 / 0.3.85 (Pa -> hPa -> Pa) / 8.0.2008
        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.w1",
                "params": [
                    {"res_name": "0.1.85", "value": 2345},
                    {"res_name": "0.2.85", "value": 5560},
                    {"res_name": "0.3.85", "value": 101325},
                    {"res_name": "8.0.2008", "value": 3050},
                ],
            },
        )
        assert bridge.cache[("lumi.w1", 2, 1)].value == pytest.approx(23.45)
        assert bridge.cache[("lumi.w1", 2, 2)].value == pytest.approx(55.6)
        assert bridge.cache[("lumi.w1", 2, 3)].value == pytest.approx(101325.0)
        assert bridge.cache[("lumi.w1", 3, 1)].value == 70

        # Without dev.urn, MIoT keys are NOT emitted
        mqtt.inject(
            "zigbee/send",
            {"cmd": "report", "did": "lumi.ht_local", "params": [{"res_name": "0.1.85", "value": 2100}]},
        )
        assert ("lumi.ht_local", 2, 1) not in bridge.cache

        # 2. lumi.sensor_wleak.aq1 -> (2, 1) + (3, 1) + E2.1 / E2.2 (with heartbeat dedup)
        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.wl1",
                "params": [{"res_name": "3.1.85", "value": 1}, {"res_name": "8.0.2008", "value": 3050}],
            },
        )
        assert bridge.cache[("lumi.wl1", 2, 1)].value is True
        assert bridge.cache[("lumi.wl1", 3, 1)].value == 70
        assert any(e.did == "lumi.wl1" and (e.siid, e.eiid) == (2, 1) for e in events)

        events.clear()
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.wl1", "params": [{"res_name": "3.1.85", "value": 0}]})
        assert bridge.cache[("lumi.wl1", 2, 1)].value is False
        assert any(e.did == "lumi.wl1" and (e.siid, e.eiid) == (2, 2) for e in events)

        # Hourly heartbeat while already dry does not spam no-submersion event
        events.clear()
        mqtt.inject(
            "zigbee/send",
            {"cmd": "heartbeat", "params": [{"did": "lumi.wl1", "res_list": [{"res_name": "3.1.85", "value": 0}]}]},
        )
        assert not any(e.did == "lumi.wl1" and (e.siid, e.eiid) == (2, 2) for e in events)

        # 3. lumi.sensor_smoke & lumi.sensor_natgas -> (2, 1) density, (2, 2) Idle/Busy, E2.1 smoke
        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.sm1",
                "params": [
                    {"res_name": "0.1.85", "value": 12.5},
                    {"res_name": "13.1.85", "value": 1},
                    {"res_name": "8.0.2008", "value": 3100},
                ],
            },
        )
        assert bridge.cache[("lumi.sm1", 2, 1)].value == pytest.approx(12.5)
        assert bridge.cache[("lumi.sm1", 2, 2)].value == 2
        assert bridge.cache[("lumi.sm1", 3, 1)].value == 80
        assert any(e.did == "lumi.sm1" and (e.siid, e.eiid) == (2, 1) for e in events)

        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.ng1",
                "params": [{"res_name": "0.1.85", "value": 0.0}, {"res_name": "13.1.85", "value": 0}],
            },
        )
        assert bridge.cache[("lumi.ng1", 2, 1)].value == pytest.approx(0.0)
        assert bridge.cache[("lumi.ng1", 2, 2)].value == 1
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_wireless_switch_and_curtain_miot_bridges() -> None:
    bus = EventBus()
    events: list[Event] = []
    bus.subscribe(EVENT, events.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    sw86_1 = DeviceInfo(
        did="lumi.86_1",
        model="lumi.sensor_86sw1",
        protocol="zigbee",
        urn="urn:miot-spec-v2:device:remote-control:0000A021:lumi-sensor-86sw1-v1:1",
    )
    sw86_2 = DeviceInfo(
        did="lumi.86_2",
        model="lumi.remote.b286acn01",
        protocol="zigbee",
        urn="urn:miot-spec-v2:device:remote-control:0000A021:lumi-b286acn01:1",
    )
    opple6 = DeviceInfo(
        did="lumi.op6",
        model="lumi.remote.b686opcn01",
        protocol="zigbee",
        urn="urn:miot-spec-v2:device:remote-control:0000A021:lumi-b686opcn01:1",
    )
    curtain_v1 = DeviceInfo(
        did="lumi.cur_v1",
        model="lumi.curtain.v1",
        protocol="zigbee",
        urn="urn:miot-spec-v2:device:curtain:0000A00C:lumi-v1:1",
    )
    curtain_hagl = DeviceInfo(
        did="lumi.cur_b1",
        model="lumi.curtain.hagl04",
        protocol="zigbee",
        urn="urn:miot-spec-v2:device:curtain:0000A00C:lumi-hagl04:1",
    )

    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.31",
        gateway_did="gw1",
        devices=[gw, sw86_1, sw86_2, opple6, curtain_v1, curtain_hagl],
        get_timeout=0.5,
        set_timeout=0.5,
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    await tr.start()
    try:
        # 1. Single & dual 86 wireless switches + Opple 6-button
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.86_1", "params": [{"res_name": "13.1.85", "value": 1}]})
        assert any(e.did == "lumi.86_1" and (e.siid, e.eiid) == (2, 1) for e in events)

        events.clear()
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.86_2", "params": [{"res_name": "13.2.85", "value": 2}]})
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.86_2", "params": [{"res_name": "13.5.85", "value": 4}]})
        assert any(e.did == "lumi.86_2" and (e.siid, e.eiid) == (3, 2) for e in events)
        assert any(e.did == "lumi.86_2" and (e.siid, e.eiid) == (4, 1) for e in events)

        events.clear()
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.op6", "params": [{"res_name": "13.4.85", "value": 16}]})
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.op6", "params": [{"res_name": "13.6.85", "value": 1}]})
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.op6", "params": [{"res_name": "13.7.85", "value": 2}]})
        mqtt.inject("zigbee/send", {"cmd": "report", "did": "lumi.op6", "params": [{"res_name": "13.5.85", "value": 4}]})
        assert any(e.did == "lumi.op6" and (e.siid, e.eiid) == (5, 3) for e in events)
        assert any(e.did == "lumi.op6" and (e.siid, e.eiid) == (6, 1) for e in events)
        assert any(e.did == "lumi.op6" and (e.siid, e.eiid) == (7, 2) for e in events)
        # Opple has no Both Switch Sensor in MIoT spec -> 13.5.85 must NOT emit siid=4
        assert not any(e.did == "lumi.op6" and e.siid == 4 for e in events)

        # 2. Curtains: v1 (motor=2.1, status=2.2) vs hagl04/aq2 (status=2.1, motor=2.2)
        # Check motor value inversion: MIoT 0=Pause -> lumi 2=stop; MIoT 2=Close -> lumi 0=close; MIoT 1=Open -> lumi 1=open
        w_v1_pause = json.loads(
            zigbee_conv.encode_set("lumi.cur_v1", [PropValue(PropKey("lumi.cur_v1", 2, 1), 0)], model="lumi.curtain.v1")
        )
        assert w_v1_pause == {"cmd": "write", "did": "lumi.cur_v1", "params": [{"res_name": "14.2.85", "value": 2}]}
        w_v1_close = json.loads(
            zigbee_conv.encode_set("lumi.cur_v1", [PropValue(PropKey("lumi.cur_v1", 2, 1), 2)], model="lumi.curtain.v1")
        )
        assert w_v1_close == {"cmd": "write", "did": "lumi.cur_v1", "params": [{"res_name": "14.2.85", "value": 0}]}

        w_hagl_close = json.loads(
            zigbee_conv.encode_set(
                "lumi.cur_b1", [PropValue(PropKey("lumi.cur_b1", 2, 2), 2)], model="lumi.curtain.hagl04"
            )
        )
        assert w_hagl_close == {"cmd": "write", "did": "lumi.cur_b1", "params": [{"res_name": "14.2.85", "value": 0}]}

        # Inbound curtain reports update position (2.3 & 2.4), status, and hagl04 battery (3.1)
        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.cur_v1",
                "params": [{"res_name": "1.1.85", "value": 65}, {"res_name": "14.4.85", "value": 0}],
            },
        )
        assert bridge.cache[("lumi.cur_v1", 2, 3)].value == 65
        assert bridge.cache[("lumi.cur_v1", 2, 4)].value == 65
        assert bridge.cache[("lumi.cur_v1", 2, 2)].value == 2  # closing -> MIoT 2

        mqtt.inject(
            "zigbee/send",
            {
                "cmd": "report",
                "did": "lumi.cur_b1",
                "params": [
                    {"res_name": "1.1.85", "value": 30},
                    {"res_name": "14.4.85", "value": 1},
                    {"res_name": "8.0.2001", "value": 88},
                ],
            },
        )
        assert bridge.cache[("lumi.cur_b1", 2, 3)].value == 30
        assert bridge.cache[("lumi.cur_b1", 2, 1)].value == 1  # opening -> MIoT 1
        assert bridge.cache[("lumi.cur_b1", 3, 1)].value == 88

        # set_props on curtain target-position (2, 4) -> writes 1.1.85 and correlates on echo
        async def _echo_curtain() -> None:
            for _ in range(40):
                if mqtt.published:
                    break
                await asyncio.sleep(0.01)
            mqtt.inject(
                "zigbee/send",
                {"cmd": "write_rsp", "did": "lumi.cur_v1", "params": [{"res_name": "1.1.85", "value": 40}]},
            )

        t_echo = asyncio.create_task(_echo_curtain())
        set_res = await tr.set_props([PropValue(PropKey("lumi.cur_v1", 2, 4), 40)])
        await t_echo
        assert set_res[0].code == 0 and set_res[0].value == 40
        assert json.loads(mqtt.published[-1][1]) == {
            "cmd": "write",
            "did": "lumi.cur_v1",
            "params": [{"res_name": "1.1.85", "value": 40}],
        }

        # get_props deduplicates 1.1.85 when requesting both (2, 3) and (2, 4)
        get_raw = json.loads(
            zigbee_conv.encode_get(
                "lumi.cur_v1",
                [PropKey("lumi.cur_v1", 2, 3), PropKey("lumi.cur_v1", 2, 4)],
                model="lumi.curtain.v1",
            )
        )
        assert get_raw == {"cmd": "read", "did": "lumi.cur_v1", "params": [{"res_name": "1.1.85"}]}
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_gateway_root_boot_failure_reports_connecting_and_error_then_recovers() -> None:
    bus = EventBus()

    class _BootFailMqtt(_FakeMqtt):
        def __init__(self) -> None:
            super().__init__()
            self.fail_left = 1
            self.connected = False

        async def connect(self) -> None:
            if self.fail_left > 0:
                self.fail_left -= 1
                raise ConnectionRefusedError("port 1883 refused")
            self.connected = True

    mqtt = _BootFailMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.43",
        gateway_did="gw1",
        devices=[DeviceInfo(did="gw1", model="lumi.gateway.mcn001", protocol="wifi")],
        reconnect_min=0.01,
        reconnect_max=0.02,
    )
    tr = GatewayRootTransport(bus, cfg, mqtt_client=mqtt)
    with pytest.raises(ConnectionRefusedError):
        await tr.start()
    try:
        assert tr.health.connected is False
        assert tr.health.state == "connecting"
        assert tr.health.errors >= 1
        assert tr.health.last_error_type == "ConnectionRefusedError"
        assert "port 1883 refused" in tr.health.last_error
        for _ in range(50):
            if tr.bridge.connected:
                break
            await asyncio.sleep(0.01)
        assert tr.bridge.connected is True
        assert tr.health.connected is True
        assert tr.health.state == "connected"
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_dual_multimode_gateway_ble_mesh_standby_and_failover() -> None:
    from unihome.core.types import TransportKind
    from unihome.router import RouterConfig, TransportRouter
    from unihome.transports.base import Transport

    bus = EventBus()
    gw1_dev = DeviceInfo(did="gw1", model="lumi.gateway.mcn001", protocol="wifi", ip="10.0.0.43")
    gw2_dev = DeviceInfo(did="gw2", model="lumi.gateway.mcn001", protocol="wifi", ip="10.0.0.63")
    mesh_dev = DeviceInfo(
        did="1161972801",
        model="yeelink.light.mesh1",
        protocol="ble_mesh",
        parent_did="gw2",
        online=True,
    )

    class _DualMqtt(_FakeMqtt):
        def __init__(self, *, offline_mesh: bool = False) -> None:
            super().__init__()
            self.close_cb: Any = None
            self.connected = False
            self.offline_mesh = offline_mesh

        def on_close(self, cb: Any) -> None:
            self.close_cb = cb

        async def connect(self) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
            await super().publish(topic, payload, qos=qos)
            if topic != "miio/command":
                return
            obj = json.loads(payload.decode("utf-8"))
            rid = obj["id"]
            if obj.get("method") == "set_properties":
                if self.offline_mesh:
                    ack = {"id": rid, "error": {"code": -30013, "message": "mesh offline"}}
                else:
                    ack = {
                        "id": rid,
                        "result": [
                            {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0}
                            for p in obj["params"]
                        ],
                    }
                self.inject("miio/command_ack", ack)

        def drop(self) -> None:
            self.connected = False
            if self.close_cb is not None:
                self.close_cb()

    class _CloudDummy(Transport):
        kind = TransportKind.CLOUD_HTTP

        def __init__(self, b: EventBus) -> None:
            super().__init__(b)
            self.writes = 0

        def can_reach(self, did: str) -> bool:
            return did == "1161972801"

        async def start(self) -> None:
            self.health.connected = True
            self.health.state = "connected"

        async def stop(self) -> None:
            self.health.connected = False
            self.health.state = "idle"

        async def list_devices(self) -> list[DeviceInfo]:
            return [mesh_dev]

        async def get_props(self, keys):
            return [PropValue(key=k, value=None, code=-1, source=self.kind) for k in keys]

        async def set_props(self, values):
            self.writes += 1
            return [PropValue(key=v.key, value=v.value, code=0, source=self.kind) for v in values]

        async def call_action(self, call):
            return {"code": 0}

    mqtt1 = _DualMqtt()
    mqtt2 = _DualMqtt()
    gw1 = GatewayRootTransport(
        bus,
        GatewayRootConfig(
            host="10.0.0.43",
            gateway_did="gw1",
            devices=[gw1_dev, mesh_dev],
            set_timeout=0.3,
            get_timeout=0.3,
            reconnect_min=0.01,
            reconnect_max=0.02,
        ),
        mqtt_client=mqtt1,
    )
    gw2 = GatewayRootTransport(
        bus,
        GatewayRootConfig(
            host="10.0.0.63",
            gateway_did="gw2",
            devices=[gw2_dev, mesh_dev],
            set_timeout=0.3,
            get_timeout=0.3,
            reconnect_min=0.01,
            reconnect_max=0.02,
        ),
        mqtt_client=mqtt2,
    )
    cloud = _CloudDummy(bus)
    gw1.set_peers([gw1, gw2])
    gw2.set_peers([gw1, gw2])

    router = TransportRouter([gw1, gw2, cloud], bus, config=RouterConfig(hedge_reads=False))
    await router.start()
    try:
        # Steady state: gw2 is active primary; gw1 is local standby fallback before cloud.
        assert gw1.can_reach("1161972801") is True
        assert gw1.is_standby_for("1161972801") is True
        assert gw2.is_standby_for("1161972801") is False
        assert router.candidates("1161972801", "write") == [gw2, gw1, cloud]
        explained = router.explain("1161972801")
        assert "standby" in explained["ops"]["write"]["paths"][1]["why"]

        # gw2 inbound push marks only gw2 push_fresh; standby gw1 stays behind gw2.
        mqtt2.inject(
            "miio/report",
            {"method": "properties_changed", "params": [{"did": "1161972801", "siid": 2, "piid": 1, "value": True}]},
        )
        assert router.candidates("1161972801", "read") == [gw2, gw1, cloud]

        # Standby read miss must not record fake 0.2 ms RTT on gw1.
        standby_reads = await gw1.get_props([PropKey("1161972801", 2, 2)])
        assert standby_reads[0].code == CODE_NO_VALUE
        assert gw1.pop_op_rtt_ms("1161972801") is None

        # Per-bridge isolation: frames on gw2 never leak into gw1's bus/collector.
        seen_on_gw1: list[PropValue] = []
        unsub_gw1 = gw1.bridge.on_prop(seen_on_gw1.append)
        try:
            mqtt2.inject(
                "miio/report",
                {"method": "properties_changed", "params": [{"did": "1161972801", "siid": 2, "piid": 2, "value": 80}]},
            )
            assert seen_on_gw1 == []
        finally:
            unsub_gw1()

        # Steady write goes through active gw2.
        res1 = await router.set_props([PropValue(PropKey("1161972801", 2, 1), False)])
        assert res1[0].code == 0 and res1[0].source is TransportKind.GATEWAY_ROOT
        assert any(tp == "miio/command" for tp, _ in mqtt2.published)
        assert not any(tp == "miio/command" for tp, _ in mqtt1.published)
        assert cloud.writes == 0

        # Active gw2 drops -> write fails over immediately to local standby gw1 (never hitting cloud).
        mqtt2.published.clear()
        mqtt2.drop()
        assert gw2.can_reach("1161972801") is False
        res2 = await router.set_props([PropValue(PropKey("1161972801", 2, 1), True)])
        assert res2[0].code == 0
        assert any(tp == "miio/command" for tp, _ in mqtt1.published)
        assert cloud.writes == 0
        # Successful local failover promotes mesh_dev into gw1.bridge.heard.
        assert "1161972801" in gw1.bridge.heard
        assert gw1.is_standby_for("1161972801") is False

        # When gw2 reconnects, it clears stale heard and takes standby role behind active gw1 (no hijack).
        for _ in range(50):
            if gw2.bridge.connected:
                break
            await asyncio.sleep(0.01)
        assert gw2.bridge.connected is True
        assert "1161972801" not in gw2.bridge.heard
        assert gw2.is_standby_for("1161972801") is True
        assert router.candidates("1161972801", "write")[0] is gw1
    finally:
        await router.stop()


def test_multimode_plan_checks_lan_wildcard_1883_and_dual_gw_standby_rows() -> None:
    from types import SimpleNamespace
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core.types import TransportKind

    mgr = RootManager()
    plan = mgr.plan(DeviceInfo(did="g1", model="lumi.gateway.mcn001", ip="10.0.0.43", token="0" * 32))
    assert plan.steps[2].command == "netstat -ltn | grep ':1883'"

    gw1_dev = DeviceInfo(did="gw1", model="lumi.gateway.mcn001", protocol="wifi", ip="10.0.0.63")
    gw2_dev = DeviceInfo(did="gw2", model="lumi.gateway.mcn001", protocol="wifi", ip="10.0.0.43")
    sub_shared = DeviceInfo(did="sub1", model="lumi.sensor_ht.v1", protocol="zigbee", parent_did="gw1")
    sub_gw2_only = DeviceInfo(did="sub2", model="lumi.sensor_ht.v1", protocol="zigbee", parent_did="gw2")

    def _make_tr(gw_did: str, devs: list[DeviceInfo], *, connected: bool, state: str, errors: int, err: str = ""):
        return SimpleNamespace(
            kind=TransportKind.GATEWAY_ROOT,
            supports_push=True,
            channel="mqtt",
            health=SimpleNamespace(
                instance_id=f"gw_{gw_did}",
                connected=connected,
                state=state,
                rtt_ms_ewma=3.4 if connected else None,
                errors=errors,
                last_error=err,
                last_error_type="ConnectionRefusedError" if err else "",
            ),
            can_reach=lambda did, c=connected, ds={d.did for d in devs}: (c and did in ds),
            is_standby_for=lambda _did: False,
            bridge=SimpleNamespace(_gateway_did=lambda gd=gw_did: gd, devices={d.did: d for d in devs}),
        )

    # 1. Dual multimode where gw1 is connected (covering gw1 + sub1) and backup gw2 failed with 0 stranded subdevices -> standby
    tr_ok = _make_tr("gw1", [gw1_dev, sub_shared], connected=True, state="connected", errors=0)
    tr_bk = _make_tr("gw2", [gw2_dev], connected=False, state="connecting", errors=4, err="refused")
    rt = SimpleNamespace(
        excluded=set(),
        account=None,
        hub=SimpleNamespace(devices={d.did: d for d in (gw1_dev, gw2_dev, sub_shared)}),
        stack=SimpleNamespace(transports=[tr_ok, tr_bk]),
        manager=SimpleNamespace(),
        language="zh-Hans",
        option=lambda _k, d=None: d,
        _router_transports=lambda: [("gateway_root#1", tr_ok), ("gateway_root#2", tr_bk)],
    )
    rows = UniHomeRuntime.transport_rows(rt)  # type: ignore[arg-type]
    by_name = {r["name"]: r for r in rows}
    assert by_name["gateway_root#1"]["state"] == "connected"
    assert by_name["gateway_root#2"]["state"] == "standby"
    assert by_name["gateway_root#2"]["errors"] == 0
    assert by_name["gateway_root#2"]["last_error"] == ""

    # 2. If gw2 owns an exclusive child subdevice unreachable elsewhere, keep connecting + error visible
    tr_stranded = _make_tr("gw2", [gw2_dev, sub_gw2_only], connected=False, state="connecting", errors=4, err="refused")
    rt2 = SimpleNamespace(
        excluded=set(),
        account=None,
        hub=SimpleNamespace(devices={d.did: d for d in (gw1_dev, gw2_dev, sub_shared, sub_gw2_only)}),
        stack=SimpleNamespace(transports=[tr_ok, tr_stranded]),
        manager=SimpleNamespace(),
        language="zh-Hans",
        option=lambda _k, d=None: d,
        _router_transports=lambda: [("gateway_root#1", tr_ok), ("gateway_root#2", tr_stranded)],
    )
    rows2 = UniHomeRuntime.transport_rows(rt2)  # type: ignore[arg-type]
    by_name2 = {r["name"]: r for r in rows2}
    assert by_name2["gateway_root#2"]["state"] == "connecting"
    assert by_name2["gateway_root#2"]["errors"] == 4
