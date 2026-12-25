"""Tests for automatic deduplication of dual-mode ESPHome + Mijia BLE/Cloud shadow devices."""
from __future__ import annotations

from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import area_registry as ar, device_registry as dr

from custom_components.unihome import _util
from unihome.core.types import DeviceInfo, TransportKind

import pytest

from .conftest import DOMAIN, LIGHT_URN, load_doc


@pytest.fixture(autouse=True)
def _register_test_models(spec_loader, harness):
    spec_loader.add(load_doc("light"), model="shuse.airm.ss006")
    spec_loader.add(load_doc("light"), model="miaomiaoce.sensor_ht.t9")
    harness.probe_open.add(("127.0.0.1", 1883))


def _shadow_ble_info(did: str, mac: str, *, model: str = "shuse.airm.ss006", name: str = "树色空气检测仪", room: str = "书房") -> DeviceInfo:
    return DeviceInfo(
        did=did,
        model=model,
        name=name,
        urn=LIGHT_URN,
        mac=mac,
        protocol="ble",
        extra={"room": room},
    )


def test_esp32_derived_bt_mac_arithmetic():
    assert _util.esp32_derived_bt_mac("EC:62:60:FF:D9:90") == "ec:62:60:ff:d9:92"
    assert _util.esp32_derived_bt_mac("3c-e9-0e-40-99-b8") == "3c:e9:0e:40:99:ba"
    assert _util.esp32_derived_bt_mac("AA:BB:CC:DD:EE:FE") == "aa:bb:cc:dd:ee:00"
    assert _util.esp32_derived_bt_mac("") == ""


async def test_auto_dedup_mijia_shadow_with_explicit_and_derived_esphome_mac(hass, harness):
    shadow = _shadow_ble_info("blt.3.1r9hl6mes4c01", "EC:62:60:FF:D9:92", room="书房")
    standalone = _shadow_ble_info(
        "blt.3.standalone01",
        "A4:C1:38:11:22:33",
        model="miaomiaoce.sensor_ht.t9",
        name="温湿度计 3 Pro",
        room="主卧",
    )
    harness.add(TransportKind.XIAOMIHUB, [shadow, standalone])
    entry = await harness.setup(options={"esphome": {"enabled": True, "persistent": False}})
    rt = entry.runtime_data

    # Before ESPHome node is registered, both BLE devices exist normally.
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    assert rt._lookup_ha_device(dev_reg, shadow.did) is not None
    assert rt._lookup_ha_device(dev_reg, standalone.did) is not None

    # Register local ESPHome node with Wi-Fi MAC EC:62:60:FF:D9:90 (universal BT MAC = +2 -> :92), initially roomless.
    esp_did = "esphome:EC:62:60:FF:D9:90"
    esp_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, esp_did)},
        connections={("mac", "ec:62:60:ff:d9:90")},
        name="大金空气检测仪 2",
        manufacturer="Daikin",
        model="BRY88AB151K",
    )
    assert esp_dev.area_id is None

    rt._esphome = SimpleNamespace(
        node_ids=lambda: ["daikin_2"],
        get_spec=lambda nid: SimpleNamespace(node_id=nid, mac="EC:62:60:FF:D9:90", bt_mac=""),
        device_info=lambda nid: {"mac_address": "EC:62:60:FF:D9:90"},
        async_close=lambda: None,
    )

    assert rt._esphome_shadow_owner(shadow.did, shadow) == esp_did
    assert rt._esphome_shadow_owner(standalone.did, standalone) is None
    assert "ec:62:60:ff:d9:90" in rt._esphome_owned_macs()
    assert "ec:62:60:ff:d9:92" in rt._esphome_owned_macs()

    cleaned = await rt.async_reconcile_esphome_shadow_devices()
    assert cleaned == 1
    assert shadow.did in rt.excluded
    assert standalone.did not in rt.excluded

    # Duplicate shadow HA device and entities are removed; roomless ESPHome device inherits "书房" area.
    assert rt._lookup_ha_device(dev_reg, shadow.did) is None
    assert shadow.did not in rt.manager.descs
    assert not any(getattr(e, "did", None) == shadow.did for e in rt.manager.objects.values())
    assert rt._lookup_ha_device(dev_reg, standalone.did) is not None
    updated_esp_dev = rt._lookup_ha_device(dev_reg, esp_did)
    assert updated_esp_dev is not None
    study_area = area_reg.async_get_area_by_name("书房")
    assert study_area is not None and updated_esp_dev.area_id == study_area.id

    # Panel payload, device delta, tracked BLE MACs, and unknown BLE candidate discovery all exclude the shadow.
    panel_dids = {row["did"] for row in rt.devices_payload()["devices"]}
    assert shadow.did not in panel_dids
    assert standalone.did in panel_dids
    delta = rt._build_device_delta_items([shadow.did, standalone.did])
    assert delta[0] == {"did": shadow.did, "removed": True}
    assert delta[1]["did"] == standalone.did
    assert "EC:62:60:FF:D9:92" not in rt._tracked_ble_macs()
    assert "A4:C1:38:11:22:33" in rt._tracked_ble_macs()

    rt.stack.ble = SimpleNamespace(
        unknown_candidates=lambda max_age_s=600.0: [
            {"mac": "EC:62:60:FF:D9:92", "pdid": 0x6651, "rssi": -48, "unprovisioned": False, "is_mesh": False},
            {"mac": "A4:C1:38:99:88:77", "pdid": 0x9AB9, "rssi": -55, "unprovisioned": False, "is_mesh": False},
        ]
    )
    cands = rt.ble_discovered_candidates()
    assert [c["mac"] for c in cands] == ["a4:c1:38:99:88:77"]


async def test_cold_boot_official_esphome_registry_suppresses_ble_shadow_before_connect(hass, harness):
    # Pre-seed an official HA ESPHome config entry + device_registry entry with explicit bluetooth connection.
    esp_entry = ConfigEntry("esphome", data={}, options={}, title="daikin-2", unique_id="esphome_daikin_2")
    hass.config_entries.entries[esp_entry.entry_id] = esp_entry
    dev_reg = dr.async_get(hass)
    dev_reg.async_get_or_create(
        config_entry_id=esp_entry.entry_id,
        identifiers={("esphome", "3c:e9:0e:40:99:b8")},
        connections={("mac", "3c:e9:0e:40:99:b8"), ("bluetooth", "3c:e9:0e:40:99:ba")},
        name="大金空气检测仪 3",
    )

    shadow_ble = _shadow_ble_info("ble_3ce90e4099ba", "3C:E9:0E:40:99:BA", room="次卧")
    standalone = _shadow_ble_info("blt.3.other02", "58:2D:34:AA:BB:CC", room="客厅")
    harness.add(TransportKind.XIAOMIHUB, [shadow_ble, standalone])

    entry = await harness.setup(options={"esphome": {"enabled": True, "persistent": False}})
    rt = entry.runtime_data

    assert shadow_ble.did in rt.excluded
    assert rt._lookup_ha_device(dev_reg, shadow_ble.did) is None
    assert rt._lookup_ha_device(dev_reg, standalone.did) is not None
