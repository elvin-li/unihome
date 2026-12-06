"""Regression tests for Hassbian #110 (ESPHome adoption/rounding, mobile CSS, BLE replay/routing, gateway_root Mesh)."""
from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge, UniHomeEspSensor  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime  # noqa: E402
from tests.ha.conftest import harness, hass, spec_loader  # noqa: E402, F401
from unihome.ble import BleAdapter, BleKeyInfo, BleSettings, CachedKeyProvider, HaBluetoothSource  # noqa: E402
from unihome.ble.mibeacon import build_frame  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropValue, TransportKind  # noqa: E402
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402
from unihome.transports.gateway_root import (  # noqa: E402
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
    _resolve_gateway_seed,
)
from unihome.transports.gateway_root.converters.mgl03 import decode_miio_events  # noqa: E402


def test_esphome_sensor_rounds_float32_noise_and_sets_suggested_object_id() -> None:
    mgr = EspHomeManager(persistent=False)
    mgr.set_specs([
        EspHomeNodeSpec(node_id="pm", name="power_meter", friendly_name="Power Meter", host="10.10.10.63", mac="aa:bb:cc:dd:ee:02")
    ])
    mgr._nodes["pm"].raw_states = {
        1: SimpleNamespace(state=1.57200002670288, missing_state=False),
        2: SimpleNamespace(state=230.100006103516, missing_state=False),
        3: SimpleNamespace(state=33.4930000305176, missing_state=False),
    }
    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr))

    s1 = UniHomeEspSensor(
        bridge, "pm", "AA:BB:CC:DD:EE:02",
        SimpleNamespace(key=1, name="Main Current", object_id="main_current", unit_of_measurement="A", accuracy_decimals=3),
        "sensor",
    )
    s2 = UniHomeEspSensor(
        bridge, "pm", "AA:BB:CC:DD:EE:02",
        SimpleNamespace(key=2, name="Main Voltage", object_id="main_voltage", unit_of_measurement="V", accuracy_decimals=1),
        "sensor",
    )
    s3 = UniHomeEspSensor(
        bridge, "pm", "AA:BB:CC:DD:EE:02",
        SimpleNamespace(key=3, name="Main Energy", object_id="main_energy", unit_of_measurement="kWh", accuracy_decimals=None),
        "sensor",
    )
    assert s1.suggested_object_id == "main_current"
    assert s1.native_value == 1.572
    assert s2.native_value == 230.1
    assert s3.native_value == 33.493


def test_esphome_adopts_disabled_official_entity_ids_and_restores_on_reenable(hass) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    official_entry = SimpleNamespace(entry_id="esp_official_1", domain="esphome", disabled_by="user", source="user")
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    dev = dev_reg.async_get_or_create(
        config_entry_id="esp_official_1",
        connections={("mac", "aa:bb:cc:dd:ee:02")},
        identifiers={("esphome", "aabbccddee02")},
        name="Power Meter",
    )
    old_ent = ent_reg.async_get_or_create(
        "sensor", "esphome", "aabbccddee02-sensor-main_current",
        config_entry=official_entry,
        suggested_object_id="main_current",
        device_id=dev.id,
        original_name="Main Current",
        disabled_by="config_entry",
    )
    ent_reg.async_update_entity(
        old_ent.entity_id,
        name="客厅总电流",
        icon="mdi:current-ac",
        area_id="living_room",
        aliases={"主电流"},
        labels={"energy"},
    )

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="pm",
        name="power_meter",
        friendly_name="Power Meter",
        host="10.10.10.63",
        mac="aa:bb:cc:dd:ee:02",
        ha_entry_id="esp_official_1",
    )
    mgr.set_specs([spec])
    SensorInfo = type("SensorInfo", (), {})
    s_info = SensorInfo()
    s_info.key = 1
    s_info.name = "Main Current"
    s_info.object_id = "main_current"
    s_info.unit_of_measurement = "A"
    s_info.accuracy_decimals = 3
    mgr._nodes["pm"].raw_infos = {1: s_info}
    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=SimpleNamespace(entry_id="unihome_entry_1"))
    bridge = EspHomeHaBridge(rt)
    added: list[Any] = []
    bridge.register_platform("sensor", lambda ents: added.extend(ents))

    assert len(added) == 1
    assert ent_reg.async_get("sensor.main_current_esphome_backup") is None
    assert ("sensor", "esphome", "aabbccddee02-sensor-main_current") in ent_reg.deleted_entities
    new_reg = ent_reg.async_get("sensor.main_current")
    assert new_reg is not None and new_reg.platform == DOMAIN
    assert new_reg.name == "客厅总电流"
    assert new_reg.icon == "mdi:current-ac"
    assert new_reg.area_id == "living_room"
    assert new_reg.aliases == {"主电流"}
    assert new_reg.labels == {"energy"}

    # Re-enabling official esphome cleans UniHome entity & allows official entry to restore its exact ID
    official_entry.disabled_by = None
    bridge._cleaned_dup_nodes.clear()
    removed = bridge._cleanup_stale_duplicate_entities("pm", spec)
    assert removed >= 1
    restored = ent_reg.async_get_or_create(
        "sensor",
        "esphome",
        "aabbccddee02-sensor-main_current",
        config_entry=official_entry,
        suggested_object_id="main_current",
    )
    assert restored.entity_id == "sensor.main_current"
    assert restored.disabled_by is None
    assert ent_reg.async_get("sensor.main_current_esphome_backup") is None


def test_ha_bluetooth_source_replays_cached_discovered_service_info(hass, monkeypatch) -> None:
    import homeassistant.components as ha_components

    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe("prop", published.append)
    mac = "C4:7C:8D:6A:1B:F1"
    adapter = BleAdapter(
        bus,
        CachedKeyProvider([BleKeyInfo(mac=mac, did="blt.3.1bf1", model="hhcc.plantmonitor.v1", name="Plant Sensor 1BF1")]),
        BleSettings(),
    )
    frame = build_frame(
        version=5, product_id=0x0098, frame_cnt=7, mac=mac,
        objects=bytes.fromhex("0410020101"),
    )
    cached_info = SimpleNamespace(
        address=mac,
        rssi=-58,
        name="Flower care",
        service_data={"0000fe95-0000-1000-8000-00805f9b34fb": frame},
    )

    fake_bt = ModuleType("homeassistant.components.bluetooth")
    fake_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")
    fake_bt.async_register_callback = lambda *_a, **_kw: (lambda: None)
    fake_bt.async_discovered_service_info = lambda _hass, connectable=False: [cached_info]
    monkeypatch.setitem(sys.modules, "homeassistant.components.bluetooth", fake_bt)
    monkeypatch.setattr(ha_components, "bluetooth", fake_bt, raising=False)

    src = HaBluetoothSource(adapter, hass)
    assert src.start() is True
    assert adapter.can_reach("blt.3.1bf1") is True
    assert any(p.key.did == "blt.3.1bf1" and p.value == 25.7 for p in published)


async def test_runtime_promotes_ble_pushed_device_over_cloud_and_exposes_ble_transport(hass, harness) -> None:
    dev = DeviceInfo(
        did="blt.3.1bf1",
        model="hhcc.plantmonitor.v1",
        name="Plant Sensor 1BF1",
        mac="C4:7C:8D:6A:1B:F1",
        protocol="ble",
    )
    harness.add(TransportKind.CLOUD_HTTP, [dev])
    entry = await harness.setup(options={"transports": {"cloud_http": {"enabled": True}}})
    rt: UniHomeRuntime = entry.runtime_data

    # Inject a MiBeacon update through the stack's BleAdapter (as ESPHome BLE proxy / HA BT does)
    frame = build_frame(
        version=5, product_id=0x0098, frame_cnt=8, mac="C4:7C:8D:6A:1B:F1",
        objects=bytes.fromhex("0410020101"),
    )
    if rt.stack.ble is not None:
        rt.stack.ble.keys.replace([BleKeyInfo(mac="C4:7C:8D:6A:1B:F1", did="blt.3.1bf1", model="hhcc.plantmonitor.v1")])
        assert rt.stack.ble.ingest_mibeacon(frame, -61) > 0

    payload = rt.device_payload("blt.3.1bf1")
    assert payload["path"] == "ble"
    assert payload["kind"] == "ble"
    assert payload["badge"]["locality"] == "local"
    assert "cloud_http" in payload["fallbacks"]

    t_rows = {r["kind"]: r for r in rt.transport_rows()}
    assert "ble" in t_rows
    assert t_rows["ble"]["connected"] is True
    assert t_rows["ble"]["devices"] >= 1


def test_gateway_root_seeds_ble_mesh_across_multi_gateways_and_decodes_events() -> None:
    gw1 = DeviceInfo(did="gw_mgl03", model="lumi.gateway.mgl03", ip="10.10.10.198", mac="AA:BB:CC:DD:EE:01", extra={"home_id": "h1"})
    gw2 = DeviceInfo(did="gw_hub", model="xiaomi.gateway.hub1", ip="10.10.10.200", extra={"home_id": "h1"})
    linp_mesh = DeviceInfo(
        did="108001",
        model="linp.sensor_occupy.hb01",
        name="Linptech Presence",
        urn="urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-hb01:2:0000C824",
        protocol="ble_mesh",
        parent_did="xiaoai_speaker_other",
        extra={"home_id": "h1"},
    )
    other_home_mesh = DeviceInfo(
        did="108999",
        model="linp.sensor_occupy.hb01",
        protocol="ble_mesh",
        extra={"home_id": "h2"},
    )
    unparented_zigbee = DeviceInfo(did="lumi.z1", model="lumi.sensor_ht", protocol="zigbee", parent_did=None)

    prov = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [gw1, gw2, linp_mesh, other_home_mesh, unparented_zigbee]))
    gw_did, seeded = _resolve_gateway_seed({"host": "10.10.10.198"}, prov)
    assert gw_did == "gw_mgl03"
    seeded_dids = {d.did for d in seeded}
    assert "108001" in seeded_dids
    assert "108999" not in seeded_dids
    assert "lumi.z1" not in seeded_dids

    bus = EventBus()
    fake_client = SimpleNamespace(on_message=lambda _cb: None, on_close=lambda _cb: None)
    tr = GatewayRootTransport(
        bus,
        GatewayRootConfig(host="10.10.10.198", gateway_did="gw_mgl03", devices=seeded),
        bridge=MqttBridge(bus, fake_client, GatewayRootConfig(host="10.10.10.198", gateway_did="gw_mgl03", devices=seeded)),
    )
    assert tr._is_gateway_miio("108001") is True
    assert tr._is_ble("108001") is False

    evs = decode_miio_events({"method": "event_occured", "params": {"did": "108001", "siid": 3, "eiid": 1, "arguments": [{"piid": 1, "value": 2}]}})
    assert len(evs) == 1 and evs[0].did == "108001" and evs[0].siid == 3 and evs[0].eiid == 1


def test_panel_mobile_eco_rounding_safe_area_and_gzip_budget() -> None:
    fe = _ROOT / "custom_components" / "unihome" / "frontend"
    panel_js = (fe / "unihome-panel.js").read_text(encoding="utf-8")
    assert ".field input:not(.sw),.field select{width:100%}" in panel_js
    assert "env(safe-area-inset-top,0px)" in panel_js
    assert ".row{flex-wrap:wrap}.row .acts{width:100%}" in panel_js

    total_gz = sum(len(gzip.compress((fe / f).read_bytes(), 9)) for f in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    assert total_gz < 52_900, f"gzip-9 {total_gz} >= 52,900"

    eco_uri = (fe / "ecosystems-view.js").as_uri()
    shim = (_ROOT / "tests" / "panel" / "dom_shim.mjs").resolve()
    probe = f"""
import {{ fmtEcoState }} from {json.dumps(eco_uri)};
console.log(JSON.stringify({{
  c: fmtEcoState("1.57200002670288", true),
  v: fmtEcoState(230.100006103516, false),
  f: fmtEcoState("0.560000002384186", true),
  freq: fmtEcoState("50.0", true),
}}));
"""
    out = subprocess.run(
        ["node", "--import", str(shim), "--input-type=module", "-e", probe],
        check=True,
        capture_output=True,
        text=True,
    )
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got == {"c": "1.572", "v": "230.1", "f": "0.56", "freq": "50.0"}
