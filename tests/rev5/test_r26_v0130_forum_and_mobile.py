"""Regression tests for v0.1.30 (Hassbian #115/#116 & mobile UI fixes)."""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.ecosystems.payload import sync_esphome_specs  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402, F401
from tests.router.fakes import FakeTransport  # noqa: E402
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402
from unihome.router import TransportRouter  # noqa: E402
from unihome.transports.gateway_root.converters.mgl03 import (  # noqa: E402
    decode_miio_props,
    decode_miio_write_acks,
)
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    CODE_NO_VALUE,
    DEFAULT_SUB_TOPICS,
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)


def test_esphome_sync_specs_extracts_entry_mac_and_adopts_v3_chinese_and_existing_entities(hass) -> None:
    """Hassbian 115#1: HA 2026.12 v3 unique_id, UTF-8 Chinese names & already-created *_2 rename."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    official_entry = SimpleNamespace(
        entry_id="esp_official_v3",
        domain="esphome",
        title="客厅电表",
        unique_id="aa:bb:cc:dd:ee:77",
        data={"host": "10.10.10.77", "port": 6053, "device_name": "living_meter"},
        disabled_by="user",
        source="user",
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    dev = dev_reg.async_get_or_create(
        config_entry_id="esp_official_v3",
        connections={("mac", "aa:bb:cc:dd:ee:77")},
        identifiers={("esphome", "aabbccddee77")},
        name="客厅电表",
    )
    # v3 slash unique_id with Chinese entity name + existing UniHome _2 collision entity
    old_ent = ent_reg.async_get_or_create(
        "sensor",
        "esphome",
        "aa:bb:cc:dd:ee:77/0/sensor/总功率",
        config_entry=official_entry,
        suggested_object_id="living_meter_zong_gong_lu",
        device_id=dev.id,
        original_name="总功率",
        disabled_by="user",
    )
    ent_reg.async_update_entity(old_ent.entity_id, name="客厅总功率", area_id="living_room")

    mgr = EspHomeManager(persistent=False)
    specs = sync_esphome_specs(
        hass,
        mgr,
        yaml_specs=[
            EspHomeNodeSpec(
                node_id="living_meter",
                name="living_meter",
                friendly_name="客厅电表",
                host="10.10.10.77",
            )
        ],
    )
    assert len(specs) == 1
    assert specs[0].mac == "aa:bb:cc:dd:ee:77"
    assert specs[0].ha_entry_id == "esp_official_v3"

    SensorInfo = type("SensorInfo", (), {})
    s_info = SensorInfo()
    s_info.key = 1
    s_info.name = "总功率"
    s_info.object_id = "___"
    s_info.device_id = 0
    s_info.unit_of_measurement = "W"
    mgr._nodes["living_meter"].raw_infos = {1: s_info}

    unihome_entry = SimpleNamespace(entry_id="unihome_entry_v3")
    unihome_uid = "esphome:AA:BB:CC:DD:EE:77:sensor:总功率"
    # Simulate an existing UniHome entity already registered under a suffixed _2 entity_id.
    unihome_dup = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        unihome_uid,
        config_entry=unihome_entry,
        suggested_object_id="living_meter_zong_gong_lu_2",
        original_name="总功率",
    )
    assert unihome_dup.entity_id == "sensor.living_meter_zong_gong_lu_2"

    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)
    added: list[Any] = []
    bridge.register_platform("sensor", lambda ents: added.extend(ents))

    assert ent_reg.async_get("sensor.living_meter_zong_gong_lu_esphome_backup") is None
    assert ("sensor", "esphome", "aa:bb:cc:dd:ee:77/0/sensor/总功率") in ent_reg.deleted_entities
    adopted = ent_reg.async_get("sensor.living_meter_zong_gong_lu")
    assert adopted is not None and adopted.platform == DOMAIN and adopted.unique_id == unihome_uid
    assert adopted.name == "客厅总功率"
    assert adopted.area_id == "living_room"


@pytest.mark.asyncio
async def test_gateway_root_command_ack_push_cache_and_cross_parent_mesh() -> None:
    """Hassbian 115#2 & 116: miio/command_ack, sub-ms push-cache & cross-hub Mesh gating."""
    assert "miio/command_ack" in DEFAULT_SUB_TOPICS

    # write ack without "value" must not emit None on PROP
    ack_payload = {"id": 101, "result": [{"did": "gw1", "siid": 3, "piid": 22, "code": 0}]}
    assert decode_miio_props(ack_payload) == []
    assert decode_miio_write_acks(ack_payload) == [("gw1", 3, 22, 0)]

    class _FakeMqtt:
        def __init__(self) -> None:
            self.cb = None
            self.published: list[tuple[str, bytes]] = []
            self.subscribed: list[str] = []

        def on_message(self, cb) -> None:
            self.cb = cb

        def on_close(self, _cb) -> None:
            pass

        async def connect(self) -> None:
            pass

        async def subscribe(self, topics) -> None:
            self.subscribed = list(topics)

        async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
            self.published.append((topic, payload))
            doc = json.loads(payload)
            if topic == "miio/command" and doc.get("method") == "set_properties" and self.cb is not None:
                self.cb(
                    "miio/command_ack",
                    json.dumps({
                        "id": doc["id"],
                        "result": [
                            {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0}
                            for p in doc["params"]
                        ],
                    }).encode(),
                )

        async def disconnect(self) -> None:
            pass

    bus = EventBus()
    prop_events: list[PropValue] = []
    bus.subscribe(PROP, prop_events.append)
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    mesh_same_home_other_parent = DeviceInfo(
        did="1161972700",
        model="linp.sensor_occupy.hb01",
        protocol="ble_mesh",
        parent_did="central_hub_did",
    )
    mesh_own = DeviceInfo(
        did="1161972701",
        model="linp.sensor_occupy.hb01",
        protocol="ble_mesh",
        parent_did="gw1",
    )
    sleepy = DeviceInfo(
        did="lumi.158d0001",
        model="lumi.sensor_motion.v2",
        protocol="zigbee",
        parent_did="gw1",
    )
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(
        host="10.0.0.10",
        gateway_did="gw1",
        devices=[gw, mesh_same_home_other_parent, mesh_own, sleepy],
        get_timeout=3.0,
        set_timeout=3.0,
    )
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    cloud = FakeTransport(TransportKind.CLOUD_HTTP, bus, reach={"1161972701"})
    cloud.store[PropKey("1161972701", 3, 1)] = 5

    await tr.start()
    try:
        assert "miio/command_ack" in mqtt.subscribed

        # Cross-parent BLE Mesh device is NOT claimed until mgl03 actually hears it
        assert tr.can_reach("1161972700") is False
        assert tr.can_reach("1161972701") is True

        # write_ack on miio/command_ack resolves set_props quickly without PROP value=None noise
        t0 = time.monotonic()
        set_res = await tr.set_props([PropValue(PropKey("gw1", 3, 22), True)])
        assert (time.monotonic() - t0) < 0.5
        assert set_res[0].code == 0 and set_res[0].value is True
        assert not any(p.key == PropKey("gw1", 3, 22) and p.value is None for p in prop_events)

        # Uncached Mesh / sleepy Zigbee read MUST NOT wait 3.0s get_timeout; returns -4001 immediately
        t1 = time.monotonic()
        mesh_miss = await tr.get_props([PropKey("1161972701", 3, 1), PropKey("lumi.158d0001", 2, 1)])
        assert (time.monotonic() - t1) < 0.5
        assert [r.code for r in mesh_miss] == [CODE_NO_VALUE, CODE_NO_VALUE]

        # Through Router, cache miss on push-only BLE Mesh falls through to cloud_http rapidly
        router = TransportRouter([tr, cloud], bus)
        t2 = time.monotonic()
        routed = await router.get_props([PropKey("1161972701", 3, 1)])
        assert (time.monotonic() - t2) < 0.5
        assert routed[0].code == 0 and routed[0].value == 5

        # Once mgl03 hears miio/report for cross-parent BLE Mesh device, can_reach flips True & RTT is ~0.2ms
        mqtt.cb(
            "miio/report",
            json.dumps({
                "method": "properties_changed",
                "params": [{"did": "1161972700", "siid": 2, "piid": 1, "value": True}],
            }).encode(),
        )
        await asyncio.sleep(0)
        assert tr.can_reach("1161972700") is True
        hit = await tr.get_props([PropKey("1161972700", 2, 1)])
        assert hit[0].code == 0 and hit[0].value is True
        assert (tr.pop_op_rtt_ms("1161972700") or 999) < 5.0
    finally:
        await tr.stop()


def test_mobile_ui_key_and_path_layout_rules_and_gzip_budget() -> None:
    """Verify mobile fixes for adv:keys, adv:paths, device-view, and gzip-9 < 52,900 B."""
    fe = _ROOT / "custom_components" / "unihome" / "frontend"
    panel_js = (fe / "unihome-panel.js").read_text(encoding="utf-8")
    root_js = (fe / "root-view.js").read_text(encoding="utf-8")
    dev_js = (fe / "device-view.js").read_text(encoding="utf-8")

    assert 'class="acts kform"><input class="kin"' in root_js
    assert ".kform{flex-wrap:nowrap}.kin{flex:1;min-width:0;width:auto}" in root_js
    assert ".prow .name{flex:1 1 calc(100% - 122px)}.prow>:is(.pill,.badge){order:2}" in panel_js
    assert ".row .spark{display:none}.row .name{min-width:136px}" in panel_js
    assert ".route-flow>span:first-child,.route-flow>span:last-child" in dev_js
    assert ".route-flow{flex-wrap:wrap;gap:6px}" in dev_js
    assert ".ios-row-top .spark{display:none}" in dev_js

    total_gz = sum(len(gzip.compress((fe / f).read_bytes(), 9)) for f in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    assert total_gz < 52_900, f"gzip-9 {total_gz} >= 52,900"
