"""Regression tests for UniHome v0.2.5: GitHub issues #82, #85, and #86."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.rev5.test_r47_gateway3_resilience_and_throttle import _FakeMqtt
from tests.rev5.test_r49_v023_fixes import _ScriptedCloudApi
from unihome.core.bus import EventBus
from unihome.core.customizes.store import load_customizes
from unihome.core.entities import build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router.router import RouterConfig, TransportRouter
from unihome.transports.base import Transport
from unihome.transports.gateway_root import _resolve_gateway_seed
from unihome.transports.gateway_root.mqtt_bridge import (
    CODE_NO_VALUE,
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)


def test_issue_82_homekit_accessory_mode_banner_in_frontend() -> None:
    """Accessory Mode cards render a green active banner instead of a yellow Accessory Mode warning."""
    js = Path("custom_components/unihome/frontend/ecosystems-view.js").read_text(encoding="utf-8")
    bridges_js = Path("custom_components/unihome/frontend/ecosystems-view-bridges.js").read_text(encoding="utf-8")
    assert 'hk_acc_mode_ok: "已使用独立配件模式"' in js
    assert 'hk_acc_mode_ok: "Accessory Mode active"' in js
    assert 'const isAccMode = String(b.mode || "bridge").toLowerCase() === "accessory";' in bridges_js
    assert 'isAccMode' in bridges_js and 'banner ok' in bridges_js and 's.hk_acc_mode_ok' in bridges_js


@pytest.mark.asyncio
async def test_issue_85_group_unheard_skips_gwroot_and_failed_write_falls_back_to_cloud() -> None:
    """mijia.light.group3 without local gateway evidence skips gwroot; failed local writes fall back to cloud."""
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi", ip="192.0.2.20")
    cloud_grp = DeviceInfo(
        did="group.99",
        model="mijia.light.group3",
        urn="urn:miot-spec-v2:device:light:0000A001:mijia-group3:1:0000C802",
        protocol="mesh_group",
    )

    class _FakeTokens:
        def devices(self) -> list[DeviceInfo]:
            return [gw, cloud_grp]

    class _FakeProviders:
        tokens = _FakeTokens()

    gw_did, seeded = _resolve_gateway_seed({"host": "192.0.2.20", "did": "gw1"}, _FakeProviders())
    assert gw_did == "gw1"
    assert [d.did for d in seeded] == ["gw1"]

    # If the group device is in bridge.devices (e.g. from cloud/panel), unheard group.* is unreachable locally
    # so TransportRouter routes straight to cloud_http instead of returning silent -4001.
    bus = EventBus()
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="192.0.2.20", gateway_did="gw1", devices=[gw, cloud_grp], set_timeout=0.4)
    bridge = MqttBridge(bus, mqtt, cfg)
    gw_tr = GatewayRootTransport(bus, cfg, bridge=bridge)

    cloud_reads: list[tuple[str, int, int]] = []
    cloud_writes: list[tuple[str, int, int, Any]] = []

    class _FakeCloud(Transport):
        kind = TransportKind.CLOUD_HTTP

        def __init__(self) -> None:
            super().__init__(bus)
            self.health.connected = True

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def list_devices(self) -> list[DeviceInfo]:
            return [cloud_grp]

        def can_reach(self, did: str) -> bool:
            return did == "group.99"

        async def call_action(self, call: Any) -> dict[str, Any]:
            return {"code": 0}

        async def get_props(self, keys: Any) -> list[PropValue]:
            out = []
            for k in keys:
                cloud_reads.append((k.did, k.siid, k.piid))
                out.append(PropValue(key=k, value=75, code=0, source=self.kind))
            return out

        async def set_props(self, values: Any) -> list[PropValue]:
            out = []
            for v in values:
                cloud_writes.append((v.key.did, v.key.siid, v.key.piid, v.value))
                out.append(PropValue(key=v.key, value=v.value, code=0, source=self.kind))
            return out

    cloud_tr = _FakeCloud()
    router = TransportRouter([gw_tr, cloud_tr], bus, config=RouterConfig(hedge_reads=False))

    def _reject_group(topic: str, obj: dict[str, Any]) -> None:
        if topic != cfg.miio_send_topic or obj.get("method") != "set_properties":
            return
        rid = obj["id"]
        # Simulate mgl03 answering -4001 for unsupported group.* local dimming
        ack = {
            "id": rid,
            "result": [
                {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": CODE_NO_VALUE}
                for p in obj["params"]
            ],
        }
        mqtt.cb("miio/command_ack", json.dumps(ack).encode("utf-8"))

    mqtt.auto_ack = _reject_group
    await gw_tr.start()
    try:
        # Unheard group.* is not reachable via gw_tr -> routes cleanly to cloud_http.
        assert gw_tr.can_reach("group.99") is False
        r1 = await router.get_props([PropKey("group.99", 2, 2)])
        assert r1[0].code == 0 and r1[0].value == 75
        w1 = await router.set_props([PropValue(PropKey("group.99", 2, 2), 90)])
        assert w1[0].code == 0 and w1[0].value == 90
        assert cloud_reads == [("group.99", 2, 2)]
        assert cloud_writes == [("group.99", 2, 2, 90)]

        # When heard on MQTT, gw_tr is queried first, returns fast CODE_NO_VALUE (-4001) without 3s hang,
        # triggers member fan-out on -4001/-4003, and falls back cleanly to cloud_http if local rejects it.
        bridge.heard.add("group.99")
        assert gw_tr.can_reach("group.99") is True
        r2 = await router.get_props([PropKey("group.99", 2, 2)])
        assert r2[0].code == 0 and r2[0].source == TransportKind.CLOUD_HTTP
        w2 = await router.set_props([PropValue(PropKey("group.99", 2, 2), 45)])
        assert w2[0].code == 0 and w2[0].source == TransportKind.CLOUD_HTTP
        assert cloud_writes[-1] == ("group.99", 2, 2, 45)
    finally:
        await gw_tr.stop()


@pytest.mark.asyncio
async def test_issue_85_miio_command_ack_empty_result_fails_fast() -> None:
    """When mgl03 replies to set_properties with an empty result list, all targets fail fast with -4004."""
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    grp = DeviceInfo(did="group.88", model="mijia.light.group3", protocol="mesh_group")
    bus = EventBus()
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="192.0.2.21", gateway_did="gw1", devices=[gw, grp], set_timeout=5.0)
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    bridge.heard.add("group.88")

    def _empty_result(topic: str, obj: dict[str, Any]) -> None:
        if topic == cfg.miio_send_topic and obj.get("method") == "set_properties":
            mqtt.cb("miio/command_ack", json.dumps({"id": obj["id"], "result": []}).encode("utf-8"))

    mqtt.auto_ack = _empty_result
    await tr.start()
    try:
        res = await tr.set_props([PropValue(PropKey("group.88", 2, 2), 80)])
        assert len(res) == 1 and res[0].code == -4004
    finally:
        await tr.stop()


@pytest.mark.asyncio
async def test_issue_86_bhf_light_v13_excludes_yl_bath_heater_and_cloud_does_not_overwrite_ok() -> None:
    """yeelink.bhf_light.v13 excludes write-only yl_bath_heater (light-delayoff), and cloud keeps OK ds=1 values."""
    cust = load_customizes().model_options("yeelink.bhf_light.v13")
    assert "yl_bath_heater" in (cust.get("exclude_miot_services") or ())

    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:bath-heater:0000A028:yeelink-v13:1",
            "description": "Bath Heater",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:light:00007802:yeelink-v13:1",
                    "description": "Light",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:yeelink-v13:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:yl-bath-heater:00007801:yeelink-v13:1",
                    "description": "yl-bath-heater",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:light-delayoff:00000001:yeelink-v13:1",
                            "description": "light-delayoff",
                            "format": "uint8",
                            "access": ["write"],
                            "value-range": [1, 90, 1],
                        }
                    ],
                },
            ],
        }
    )
    ents = build_entities(spec, model="yeelink.bhf_light.v13")
    assert not any((ref.siid == 4) for e in ents for ref in e.props.values())

    # Ensure datasource=1 OK results with old updateTime never trigger datasource=2 overwrite.
    seen_ds: list[int] = []

    async def handle(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        seen_ds.append(int(payload["datasource"]))
        return {
            "code": 0,
            "result": [{"did": "bhf13", "siid": 2, "piid": 1, "code": 0, "value": False, "updateTime": 1000}],
        }

    api = _ScriptedCloudApi(handle)
    res = await api.prop_get([PropKey("bhf13", 2, 1)], TransportKind.CLOUD_HTTP)
    assert seen_ds == [1]
    assert res[0].code == 0 and res[0].value is False
