"""Regression tests for v0.1.33 (Hassbian #126 Zigbee contact false-open & sleepy Zigbee reads)."""
from __future__ import annotations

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

from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue  # noqa: E402
from unihome.router import TransportRouter  # noqa: E402
from unihome.transports.cloud.api import CloudApi, is_lumi_motion_model  # noqa: E402
from unihome.transports.cloud.http_transport import CloudHttpTransport  # noqa: E402
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    CODE_NO_VALUE,
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)


class _FakeCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, rows: list[dict[str, Any]], devices: list[DeviceInfo] | None = None) -> None:
        self._rows = rows
        self._devs = list(devices or [])
        self.calls: int = 0

    async def _call(self, _path: str, _payload: dict[str, Any]) -> Any:
        self.calls += 1
        return {"code": 0, "result": self._rows}

    async def device_list(self) -> list[DeviceInfo]:
        self.register_device_models(self._devs)
        return list(self._devs)


class _DummyMqtt:
    def __init__(self) -> None:
        self.cb = None
        self.published: list[tuple[str, bytes]] = []

    def on_message(self, cb: Any) -> None:
        self.cb = cb

    def on_close(self, _cb: Any) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def subscribe(self, _topics: Any) -> None:
        pass

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        self.published.append((topic, payload))

    async def disconnect(self) -> None:
        pass


def test_is_lumi_motion_model_scope() -> None:
    assert is_lumi_motion_model("lumi.sensor_motion") is True
    assert is_lumi_motion_model("lumi.sensor_motion.v2") is True
    assert is_lumi_motion_model("lumi.sensor_motion.aq2") is True
    assert is_lumi_motion_model("lumi.motion.aq2") is True
    assert is_lumi_motion_model("lumi.motion.ac02") is True
    # mmWave presence, contact, leak, smoke, switch, unknown must NEVER be treated as stuck PIR
    assert is_lumi_motion_model("lumi.motion.ac01") is False
    assert is_lumi_motion_model("lumi.sensor_magnet") is False
    assert is_lumi_motion_model("lumi.sensor_magnet.v2") is False
    assert is_lumi_motion_model("lumi.sensor_magnet.aq2") is False
    assert is_lumi_motion_model("lumi.magnet.acn001") is False
    assert is_lumi_motion_model("lumi.sensor_wleak.aq1") is False
    assert is_lumi_motion_model("lumi.sensor_smoke.v1") is False
    assert is_lumi_motion_model("lumi.switch.b1nacn02") is False
    assert is_lumi_motion_model("") is False
    assert is_lumi_motion_model(None) is False


@pytest.mark.asyncio
async def test_cloud_stale_updatetime_never_flips_closed_contact_or_switch() -> None:
    """Hassbian #126: closed Zigbee door/window sensors (2.1 == True) stay True after silence poll."""
    now = int(time.time())
    stale_ut = now - 360  # 6 minutes ago (> 90 s PIR timeout, > 300 s silence limit)
    devs = [
        DeviceInfo(did="lumi.mag_aq2", model="lumi.sensor_magnet.aq2"),
        DeviceInfo(did="lumi.mag_v2", model="lumi.sensor_magnet.v2"),
        DeviceInfo(did="lumi.mag_e1", model="lumi.magnet.acn001"),
        DeviceInfo(did="lumi.sw_1", model="lumi.switch.b1nacn02"),
        DeviceInfo(did="lumi.wleak_1", model="lumi.sensor_wleak.aq1"),
        DeviceInfo(did="lumi.fp1", model="lumi.motion.ac01"),
        DeviceInfo(did="lumi.pir_v2", model="lumi.sensor_motion.v2"),
    ]
    rows = [
        {"did": d.did, "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": stale_ut}
        for d in devs
    ] + [
        {"did": "lumi.unknown_did", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": stale_ut},
    ]

    api = _FakeCloudApi(rows, devices=devs)
    bus = EventBus()
    # initial_devices registers models even before list_devices() runs
    cloud = CloudHttpTransport(bus, api, list_on_start=False, initial_devices=devs)
    keys = [PropKey(r["did"], 2, 1) for r in rows]
    got = {pv.key.did: pv.value for pv in await cloud.get_props(keys)}

    assert got["lumi.mag_aq2"] is True
    assert got["lumi.mag_v2"] is True
    assert got["lumi.mag_e1"] is True
    assert got["lumi.sw_1"] is True
    assert got["lumi.wleak_1"] is True
    assert got["lumi.fp1"] is True
    assert got["lumi.unknown_did"] is True
    # PIR motion sensor still clears stuck-True cloud bug (ha_xiaomi_home #1167)
    assert got["lumi.pir_v2"] is False


@pytest.mark.asyncio
async def test_gateway_root_magnet_bridge_cache_and_cloud_fallthrough_preserves_closed() -> None:
    """End-to-end #126: gateway_root -4001 fallthrough & local 3.1.85 -> MIoT (2, 1) bridging."""
    now = int(time.time())
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    mag_miot = DeviceInfo(
        did="lumi.158d000aaa",
        model="lumi.sensor_magnet.aq2",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:magnet-sensor:0000A016:lumi-aq2:1",
    )
    mag_local_only = DeviceInfo(
        did="lumi.158d000bbb",
        model="lumi.sensor_magnet.aq2",
        protocol="zigbee",
        parent_did="gw1",
        urn="",
    )
    lux_sleepy = DeviceInfo(did="lumi.158d000ccc", model="lumi.sen_ill.mgl01", protocol="zigbee", parent_did="gw1")
    flood_sleepy = DeviceInfo(did="lumi.158d000ddd", model="lumi.flood.agl02", protocol="zigbee", parent_did="gw1")

    mqtt = _DummyMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.10",
        gateway_did="gw1",
        devices=[gw, mag_miot, mag_local_only, lux_sleepy, flood_sleepy],
        get_timeout=3.0,
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    gw_tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    cloud_api = _FakeCloudApi(
        [{"did": mag_miot.did, "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now - 600}],
        devices=[mag_miot],
    )
    cloud_tr = CloudHttpTransport(bus, cloud_api, list_on_start=False, initial_devices=[mag_miot])
    router = TransportRouter([gw_tr, cloud_tr], bus)

    await gw_tr.start()
    try:
        # 1. Before any local push, silence read falls through -4001 -> cloud and keeps True (closed!)
        res = await router.get_props([PropKey(mag_miot.did, 2, 1)])
        assert res[0].code == 0 and res[0].value is True
        assert cloud_api.calls == 1

        # 2. Local zigbee/send 3.1.85=0 (closed) bridges to MIoT (2, 1)=True and caches locally
        bridge._handle_zigbee(
            json.dumps({"cmd": "report", "did": mag_miot.did, "params": [{"res_name": "3.1.85", "value": 0}]}).encode()
        )
        assert any((p.key.did, p.key.siid, p.key.piid, p.value) == (mag_miot.did, 2, 1, True) for p in props)
        cached_res = await router.get_props([PropKey(mag_miot.did, 2, 1)])
        assert cached_res[0].code == 0 and cached_res[0].value is True
        assert cloud_api.calls == 1  # served straight from local gateway_root cache

        # 3. Local zigbee/send 3.1.85=1 (open) bridges to MIoT (2, 1)=False
        props.clear()
        bridge._handle_zigbee(
            json.dumps({"cmd": "report", "did": mag_miot.did, "params": [{"res_name": "3.1.85", "value": 1}]}).encode()
        )
        assert any((p.key.did, p.key.siid, p.key.piid, p.value) == (mag_miot.did, 2, 1, False) for p in props)

        # 4. Local-only sensor with empty urn does NOT emit MIoT (2, 1)
        props.clear()
        bridge._handle_zigbee(
            json.dumps({"cmd": "report", "did": mag_local_only.did, "params": [{"res_name": "3.1.85", "value": 0}]}).encode()
        )
        assert not any((p.key.did, p.key.siid, p.key.piid) == (mag_local_only.did, 2, 1) for p in props)

        # 5. Expanded sleepy Zigbee models skip 3.0s MQTT read timeout and return -4001 immediately
        t0 = time.monotonic()
        miss = await gw_tr.get_props([PropKey(lux_sleepy.did, 2, 1), PropKey(flood_sleepy.did, 2, 1)])
        assert (time.monotonic() - t0) < 0.5
        assert [r.code for r in miss] == [CODE_NO_VALUE, CODE_NO_VALUE]
    finally:
        await gw_tr.stop()


@pytest.mark.asyncio
async def test_lumi_plug_v1_and_wall_switches_local_miot_bridge() -> None:
    """Hassbian #126 follow-up: lumi.plug.v1, ctrl_86plug, ctrl_neutral2 & Stack URN backfill."""
    from unihome.core.spec import DeviceSpec, Urn
    from unihome.core.types import ActionCall
    from unihome.stack import Stack

    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    plug_v1 = DeviceInfo(
        did="lumi.158d000plug1",
        model="lumi.plug.v1",
        protocol="zigbee",
        parent_did="gw1",
        urn="",  # Initially empty as in legacy /home/device_list
    )
    wall_86 = DeviceInfo(
        did="lumi.158d00086p",
        model="lumi.ctrl_86plug.aq1",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:outlet:0000A002:lumi-ctrl-86plug-aq1:1",
    )
    sw2 = DeviceInfo(
        did="lumi.158d000sw2",
        model="lumi.ctrl_neutral2.v1",
        protocol="zigbee",
        parent_did="gw1",
        urn="urn:miot-spec-v2:device:switch:0000A003:lumi-ctrl-neutral2-v1:1",
    )

    mqtt = _DummyMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.10",
        gateway_did="gw1",
        devices=[gw, plug_v1, wall_86, sw2],
        get_timeout=0.5,
        set_timeout=0.5,
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    gw_tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    await gw_tr.start()
    try:
        # 1. Stack._on_hub_spec backfills empty URN onto gateway_root device
        stack = Stack.__new__(Stack)
        stack.transports = [gw_tr]
        stack._on_hub_spec(
            plug_v1.did,
            DeviceSpec(urn=Urn.parse("urn:miot-spec-v2:device:outlet:0000A002:lumi-v1:1")),
        )
        assert bridge.devices[plug_v1.did].urn.endswith(":lumi-v1:1")

        # 2. Inbound zigbee/send report updates both synthetic & MIoT keys
        bridge._handle_zigbee(
            json.dumps({
                "cmd": "report",
                "did": plug_v1.did,
                "params": [
                    {"res_name": "4.1.85", "value": 0},
                    {"res_name": "0.12.85", "value": 42.5},
                    {"res_name": "8.0.2030", "value": 1},
                ],
            }).encode()
        )
        assert bridge.cache[(plug_v1.did, 2, 1)].value is False
        assert bridge.cache[(plug_v1.did, 3, 2)].value == pytest.approx(42.5)
        assert bridge.cache[(plug_v1.did, 2, 3)].value == 1

        # 3. set_props (2, 1)=True translates to zigbee/recv params 4.1.85=1 & resolves on report echo
        async def _echo_write() -> None:
            for _ in range(40):
                if mqtt.published:
                    break
                await __import__("asyncio").sleep(0.01)
            bridge._handle_zigbee(
                json.dumps({"cmd": "report", "did": plug_v1.did, "params": [{"res_name": "4.1.85", "value": 1}]}).encode()
            )

        echo_task = __import__("asyncio").create_task(_echo_write())
        res_on = await gw_tr.set_props([PropValue(PropKey(plug_v1.did, 2, 1), True)])
        await echo_task
        assert res_on[0].code == 0 and res_on[0].value is True
        sent_on = json.loads(mqtt.published[-1][1])
        assert mqtt.published[-1][0] == "zigbee/recv"
        assert sent_on == {"cmd": "write", "did": plug_v1.did, "params": [{"res_name": "4.1.85", "value": 1}]}

        # 4. Default power-on state (2, 3) -> 8.0.2030 & dual-channel + LED writes
        mqtt.published.clear()
        bridge._handle_zigbee(
            json.dumps({"cmd": "report", "did": plug_v1.did, "params": [{"res_name": "8.0.2030", "value": 0}]}).encode()
        )
        assert bridge.cache[(plug_v1.did, 2, 3)].value == 0
        # Test encode_set directly for power-on state, 86plug LED, and ctrl_neutral2 ch2
        from unihome.transports.gateway_root.converters import zigbee as zconv

        w_pon = json.loads(zconv.encode_set(plug_v1.did, [PropValue(PropKey(plug_v1.did, 2, 3), 0)], model="lumi.plug.v1"))
        assert w_pon == {"cmd": "write", "did": plug_v1.did, "params": [{"res_name": "8.0.2030", "value": 0}]}

        w_led = json.loads(zconv.encode_set(wall_86.did, [PropValue(PropKey(wall_86.did, 3, 1), False)], model="lumi.ctrl_86plug.aq1"))
        assert w_led == {"cmd": "write", "did": wall_86.did, "params": [{"res_name": "8.0.2032", "value": 0}]}

        w_sw2 = json.loads(zconv.encode_set(sw2.did, [PropValue(PropKey(sw2.did, 3, 1), True)], model="lumi.ctrl_neutral2.v1"))
        assert w_sw2 == {"cmd": "write", "did": sw2.did, "params": [{"res_name": "4.2.85", "value": 1}]}

        # 5. call_action toggle on (2, 1) flips cached True -> writes 4.1.85=0
        async def _echo_toggle() -> None:
            for _ in range(40):
                if mqtt.published:
                    break
                await __import__("asyncio").sleep(0.01)
            bridge._handle_zigbee(
                json.dumps({"cmd": "report", "did": plug_v1.did, "params": [{"res_name": "4.1.85", "value": 0}]}).encode()
            )

        t_task = __import__("asyncio").create_task(_echo_toggle())
        act_res = await gw_tr.call_action(ActionCall(did=plug_v1.did, siid=2, aiid=1, params=[]))
        await t_task
        assert act_res["code"] == 0
        assert json.loads(mqtt.published[-1][1]) == {"cmd": "write", "did": plug_v1.did, "params": [{"res_name": "4.1.85", "value": 0}]}

        # 6. Active get_props on cold lumi.plug.v1 (2, 1) sends res_name read 4.1.85
        mqtt.published.clear()
        bridge.cache.pop((plug_v1.did, 2, 1), None)

        async def _echo_read() -> None:
            for _ in range(40):
                if mqtt.published:
                    break
                await __import__("asyncio").sleep(0.01)
            bridge._handle_zigbee(
                json.dumps({"cmd": "read_rsp", "did": plug_v1.did, "params": [{"res_name": "4.1.85", "value": 1}]}).encode()
            )

        r_task = __import__("asyncio").create_task(_echo_read())
        got = await gw_tr.get_props([PropKey(plug_v1.did, 2, 1)])
        await r_task
        assert got[0].code == 0 and got[0].value is True
        assert json.loads(mqtt.published[0][1]) == {"cmd": "read", "did": plug_v1.did, "params": [{"res_name": "4.1.85"}]}
    finally:
        await gw_tr.stop()
