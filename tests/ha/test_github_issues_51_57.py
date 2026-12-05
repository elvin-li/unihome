"""Regression tests for GitHub Issues #51 and #57."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.binary_sensor import UniHomeBinarySensor
from custom_components.unihome.const import DOMAIN
from custom_components.unihome.runtime import get_device_by_did
from unihome.core.bus import EVENT, PROP, EventBus
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.transports.cloud.api import CloudApi
from unihome.transports.gateway_root import create_transport
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge


def test_issue_51_get_device_by_did_prefers_new_ha_api_and_scopes_entry_id() -> None:
    calls: list[tuple[Any, ...]] = []
    target = SimpleNamespace(id="dev_own", identifiers={(DOMAIN, "1001")}, config_entries={"entry_a"})

    class ModernRegistry:
        def async_get_device(self, **_kw: Any) -> Any:
            raise AssertionError("deprecated async_get_device must not be called when async_get_device_by_identifier exists")

        def async_get_device_by_identifier(self, ident: tuple[str, str], config_entry_id: str | None = None) -> Any:
            calls.append((ident, config_entry_id))
            return target if ident == (DOMAIN, "1001") and config_entry_id == "entry_a" else None

    reg = ModernRegistry()
    assert get_device_by_did(reg, "1001", "entry_a") is target
    assert calls == [((DOMAIN, "1001"), "entry_a")]


def test_issue_57_gateway_root_seeds_child_zigbee_devices_and_bridges_motion() -> None:
    bus = EventBus()
    gw = DeviceInfo(did="290001", model="lumi.gateway.mgl03", ip="10.0.0.5", name="Gateway 3")
    m1 = DeviceInfo(
        did="lumi.158d000111",
        model="lumi.sensor_motion.v2",
        parent_did="290001",
        urn="urn:miot-spec-v2:device:motion-sensor:0000A014:lumi-v2:1",
    )
    other = DeviceInfo(did="lumi.158d000999", model="lumi.sensor_motion.v2", parent_did="999999")

    providers = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [gw, m1, other]))
    t = create_transport(TransportKind.GATEWAY_ROOT, bus, {"host": "10.0.0.5"}, providers)
    assert "290001" in t.bridge.devices
    assert "lumi.158d000111" in t.bridge.devices
    assert "lumi.158d000999" not in t.bridge.devices

    props: list[PropValue] = []
    events: list[Event] = []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)

    class DummyClient:
        def on_message(self, _cb: Any) -> None:
            pass

    bridge = MqttBridge(bus, DummyClient(), GatewayRootConfig(host="10.0.0.5", devices=[gw, m1]))
    frame = json.dumps({"cmd": "report", "did": "lumi.158d000111", "params": [{"res_name": "3.1.85", "value": 1}]}).encode()
    bridge._handle_zigbee(frame)

    miot_motion = [p for p in props if (p.key.did, p.key.siid, p.key.piid) == ("lumi.158d000111", 2, 1)]
    assert len(miot_motion) == 1 and miot_motion[0].value is True
    assert any((e.did, e.siid, e.eiid) == ("lumi.158d000111", 2, 1) for e in events)


@pytest.mark.asyncio
async def test_issue_57_cloud_stale_updatetime_filtered_and_motion_timer_resets() -> None:
    now = int(time.time())

    class FakeCloud(CloudApi):
        style = "oauth"
        path_prop_get = "/v2/miotspec/prop/get"
        path_prop_set = "/v2/miotspec/prop/set"
        path_action = "/v2/miotspec/action"

        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        async def _call(self, _path: str, _payload: dict[str, Any]) -> Any:
            return {"code": 0, "result": self._rows}

        async def device_list(self) -> list[DeviceInfo]:
            return []

    stale_api = FakeCloud([
        {"did": "lumi.158d000111", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now - 2400},
        {"did": "lumi.158d000222", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now - 5},
    ])
    stale_api.register_device_models([
        DeviceInfo(did="lumi.158d000111", model="lumi.sensor_motion.v2"),
        DeviceInfo(did="lumi.158d000222", model="lumi.sensor_motion.aq2"),
    ])
    got = await stale_api.prop_get(
        [PropKey("lumi.158d000111", 2, 1), PropKey("lumi.158d000222", 2, 1)],
        TransportKind.CLOUD_HTTP,
    )
    assert got[0].value is False  # 40-min stale True cleared immediately
    assert got[1].value is True   # fresh 5s motion preserved

    # Now test UniHomeBinarySensor auto-reset on short custom timeout
    bus = EventBus()
    state_map: dict[tuple[int, int], Any] = {}
    listeners: list[Any] = []

    def _on_prop(pv: PropValue) -> None:
        state_map[(pv.key.siid, pv.key.piid)] = pv.value
        for cb in list(listeners):
            cb("prop", (pv.key.siid, pv.key.piid))

    bus.subscribe(PROP, _on_prop)

    rt = SimpleNamespace(
        bus=bus,
        manager=SimpleNamespace(device_info_for=lambda info: {"identifiers": {(DOMAIN, info.did)}}),
        value=lambda _did, s, p: state_map.get((s, p)),
        subscribe=lambda _did, cb: (listeners.append(cb) or (lambda: listeners.remove(cb))),
        is_online=lambda _did: True,
    )
    info = DeviceInfo(did="lumi.158d000111", model="lumi.sensor_motion.v2", name="玄关人体")
    desc = EntityDesc(
        platform=Platform.BINARY_SENSOR,
        key="motion_2_1",
        name="Motion",
        siid=2,
        device_class="motion",
        props={"value": PropRef(2, 1)},
    )
    ent = UniHomeBinarySensor(rt, info, desc)
    ent._motion_timeout = 0.05
    ent.async_write_ha_state = lambda: None  # type: ignore[method-assign]
    await ent.async_added_to_hass()

    bus.publish(EVENT, Event(did="lumi.158d000111", siid=2, eiid=1))
    assert ent.is_on is True
    await asyncio.sleep(0.08)
    assert ent.is_on is False
    ent._cancel_motion_timer()
