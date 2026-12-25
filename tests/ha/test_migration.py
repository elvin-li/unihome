"""Comprehensive tests for UniHome Migration & Rollback Assistant ("切换助理")."""
from __future__ import annotations



import json
import shutil
import subprocess
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.unihome import migration
from custom_components.unihome.migration import (
    MigrationIntegrityError,
    async_apply_migration,
    async_create_backup,
    async_restore_backup,
    async_scan_migration,
    delete_backup,
    export_backup,
    import_backup,
    list_backups,
)
from unihome.cli import main as cli
ROOT = Path(__file__).resolve().parents[2]
FE_DIR = ROOT / "custom_components" / "unihome" / "frontend"
def _add_entry(hass, domain: str, title: str, unique_id: str | None = None) -> ConfigEntry:
    entry = ConfigEntry(domain=domain, title=title, unique_id=unique_id or domain)
    entry.state = "loaded"
    hass.config_entries.entries[entry.entry_id] = entry
    return entry
def _write_ha_refs(config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "automations.yaml").write_text(
        "- id: a1\n  trigger:\n    - platform: state\n      entity_id: light.study_lamp\n"
        "  action:\n    - service: switch.turn_on\n      target:\n        entity_id: switch.kettle_plug\n",
        encoding="utf-8",
    )
    (config_dir / "scripts.yaml").write_text(
        "morning:\n  sequence:\n    - service: button.press\n      target:\n        entity_id: button.lamp_toggle\n",
        encoding="utf-8",
    )
    (config_dir / "scenes.yaml").write_text(
        "- id: s1\n  entities:\n    light.study_lamp: 'on'\n    sensor.orphan_temp: '22'\n",
        encoding="utf-8",
    )
    storage = config_dir / ".storage"
    storage.mkdir(parents=True, exist_ok=True)
    (storage / "lovelace").write_text(
        json.dumps({"data": {"config": {"views": [{"cards": [{"entity": "sensor.ble_temp"}, {"entity": "switch.cross_lamp"}]}]}}}),
        encoding="utf-8",
    )
async def _populate_full_ha_scenario(hass):
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)
    study_area = area_reg.async_get_or_create("Study")
    living_area = area_reg.async_get_or_create("Living Room")

    cfg_dir = Path(hass.config.path())
    _write_ha_refs(cfg_dir)

    xh_entry = _add_entry(hass, "xiaomi_home", "Xiaomi Home", "xh_1")
    miot_entry = _add_entry(hass, "xiaomi_miot", "Xiaomi Miot", "miot_1")
    miio_entry = _add_entry(hass, "xiaomi_miio", "Xiaomi Miio", "miio_1")
    ble_entry = _add_entry(hass, "xiaomi_ble", "Xiaomi BLE", "ble_1")
    aqara_entry = _add_entry(hass, "aqara_gateway", "Aqara GW", "aqara_1")
    gw3_entry = _add_entry(hass, "xiaomi_gateway3", "Gateway 3", "gw3_1")
    uh_entry = _add_entry(hass, "unihome", "UniHome", "unihome")

    # 1. xiaomi_home -> UniHome (DID match): light (_s_2), button (_a_3_1), event (_e_4_1), prop (_p_5_1)
    d_xh = dev_reg.async_get_or_create(
        identifiers={("xiaomi_home", "u1_1001")},
        config_entry_id=xh_entry.entry_id,
        name="Study Lamp",
        model="yeelink.light.lamp1",
    )
    dev_reg.async_update_device(d_xh.id, area_id=study_area.id, name_by_user="My Study Lamp", labels={"lighting"})

    d_uh_1001 = dev_reg.async_get_or_create(
        identifiers={("unihome", "1001")},
        config_entry_id=uh_entry.entry_id,
        name="Desk Lamp",
        model="yeelink.light.lamp1",
    )

    e_xh_light = ent_reg.async_get_or_create(
        "light", "xiaomi_home", "xiaomi_home.light_1001_s_2",
        config_entry=xh_entry, suggested_object_id="study_lamp", device_id=d_xh.id,
    )
    ent_reg.async_update_entity(
        e_xh_light.entity_id,
        name="Custom Study Lamp",
        icon="mdi:desk-lamp",
        area_id=study_area.id,
        aliases=[er.COMPUTED_NAME, "Reading Light", "Desk Light"],
        labels={"fav", "study"},
    )
    ent_reg.async_update_entity_options(e_xh_light.entity_id, "recorder", {"include": True})
    ent_reg.async_update_entity_options(e_xh_light.entity_id, "homekit", {"name": "Desk Lamp"})

    e_xh_btn = ent_reg.async_get_or_create(
        "button", "xiaomi_home", "xiaomi_home.button_1001_a_3_1",
        config_entry=xh_entry, suggested_object_id="lamp_toggle", device_id=d_xh.id,
    )
    e_xh_evt = ent_reg.async_get_or_create(
        "event", "xiaomi_home", "xiaomi_home.event_1001_e_4_1",
        config_entry=xh_entry, suggested_object_id="lamp_click", device_id=d_xh.id,
    )
    e_xh_prop = ent_reg.async_get_or_create(
        "sensor", "xiaomi_home", "xiaomi_home.sensor_1001_p_5_1",
        config_entry=xh_entry, suggested_object_id="lamp_power", device_id=d_xh.id,
    )

    ent_reg.async_get_or_create(
        "light", "unihome", "1001_light_2",
        config_entry=uh_entry, suggested_object_id="1001_light_2", device_id=d_uh_1001.id,
    )
    ent_reg.async_get_or_create(
        "button", "unihome", "1001_button_3_1",
        config_entry=uh_entry, suggested_object_id="1001_button_3_1", device_id=d_uh_1001.id,
    )
    ent_reg.async_get_or_create(
        "event", "unihome", "1001_event_4_1",
        config_entry=uh_entry, suggested_object_id="1001_event_4_1", device_id=d_uh_1001.id,
    )
    ent_reg.async_get_or_create(
        "sensor", "unihome", "1001_sensor_5_1",
        config_entry=uh_entry, suggested_object_id="1001_sensor_5_1", device_id=d_uh_1001.id,
    )

    # 2. xiaomi_miot -> UniHome (MAC match + cross-domain test): <did>-<siid>.<prop>-<piid>, <did>-<siid>, <did>-<attr>
    d_miot = dev_reg.async_get_or_create(
        identifiers={("xiaomi_miot", "aabbccddeeff-1002")},
        config_entry_id=miot_entry.entry_id,
        name="Kettle Plug",
        model="chuangmi.plug.v3",
    )
    d_uh_1002 = dev_reg.async_get_or_create(
        identifiers={("unihome", "1002")},
        config_entry_id=uh_entry.entry_id,
        name="Kettle Plug",
        model="chuangmi.plug.v3",
    )
    dev_reg.async_update_device(d_uh_1002.id, new_connections={("mac", "aa:bb:cc:dd:ee:ff")})

    ent_reg.async_get_or_create(
        "switch", "xiaomi_miot", "1002-2",
        config_entry=miot_entry, suggested_object_id="kettle_plug", device_id=d_miot.id,
    )
    ent_reg.async_get_or_create(
        "sensor", "xiaomi_miot", "1002-3.power-2",
        config_entry=miot_entry, suggested_object_id="kettle_power", device_id=d_miot.id,
    )
    ent_reg.async_get_or_create(
        "sensor", "xiaomi_miot", "1002-temperature",
        config_entry=miot_entry, suggested_object_id="kettle_temp", device_id=d_miot.id,
        original_device_class="temperature",
    )
    # Cross-domain: source switch at 4.1 while UniHome modeled 4 as light
    ent_reg.async_get_or_create(
        "switch", "xiaomi_miot", "1002-4.on-1",
        config_entry=miot_entry, suggested_object_id="cross_lamp", device_id=d_miot.id,
    )

    ent_reg.async_get_or_create(
        "switch", "unihome", "1002_switch_2",
        config_entry=uh_entry, suggested_object_id="1002_switch_2", device_id=d_uh_1002.id,
    )
    ent_reg.async_get_or_create(
        "sensor", "unihome", "1002_sensor_3_2",
        config_entry=uh_entry, suggested_object_id="1002_sensor_3_2", device_id=d_uh_1002.id,
    )
    ent_reg.async_get_or_create(
        "sensor", "unihome", "1002_sensor_5_1",
        config_entry=uh_entry, suggested_object_id="1002_sensor_5_1", device_id=d_uh_1002.id,
        original_device_class="temperature",
    )
    ent_reg.async_get_or_create(
        "light", "unihome", "1002_light_4",
        config_entry=uh_entry, suggested_object_id="1002_light_4", device_id=d_uh_1002.id,
    )

    # 3. xiaomi_ble -> UniHome (BLE MAC match)
    d_ble = dev_reg.async_get_or_create(
        identifiers={("xiaomi_ble", "A4:C1:38:11:22:33")},
        config_entry_id=ble_entry.entry_id,
        name="BLE Thermo",
        model="miaomiaoce.sensor_ht.t2",
    )
    d_uh_ble = dev_reg.async_get_or_create(
        identifiers={("unihome", "blt.3.abc123")},
        config_entry_id=uh_entry.entry_id,
        name="BLE Thermo",
        model="miaomiaoce.sensor_ht.t2",
    )
    dev_reg.async_update_device(d_uh_ble.id, new_connections={("bluetooth", "a4:c1:38:11:22:33")})
    ent_reg.async_get_or_create(
        "sensor", "xiaomi_ble", "A4:C1:38:11:22:33_temperature",
        config_entry=ble_entry, suggested_object_id="ble_temp", device_id=d_ble.id,
        original_device_class="temperature",
    )
    ent_reg.async_get_or_create(
        "sensor", "unihome", "blt.3.abc123_sensor_2_1",
        config_entry=uh_entry, suggested_object_id="blt_temp", device_id=d_uh_ble.id,
        original_device_class="temperature",
    )

    # 4. xiaomi_miio -> UniHome (model+name heuristic fallback)
    d_miio = dev_reg.async_get_or_create(
        identifiers={("xiaomi_miio", "miio_opaque_99")},
        config_entry_id=miio_entry.entry_id,
        name="Living Air Purifier",
        model="zhimi.airpurifier.mb3",
    )
    dev_reg.async_update_device(d_miio.id, area_id=living_area.id)
    d_uh_miio = dev_reg.async_get_or_create(
        identifiers={("unihome", "2001")},
        config_entry_id=uh_entry.entry_id,
        name="Living Air Purifier",
        model="zhimi.airpurifier.mb3",
    )
    ent_reg.async_get_or_create(
        "fan", "xiaomi_miio", "miio_opaque_99",
        config_entry=miio_entry, suggested_object_id="living_purifier", device_id=d_miio.id,
    )
    ent_reg.async_get_or_create(
        "fan", "unihome", "2001_fan_2",
        config_entry=uh_entry, suggested_object_id="2001_fan_2", device_id=d_uh_miio.id,
    )

    # 5. aqara_gateway & xiaomi_gateway3 -> UniHome (lumi IEEE & DID match)
    d_aq = dev_reg.async_get_or_create(
        identifiers={("aqara_gateway", "0x158d0001234567")},
        config_entry_id=aqara_entry.entry_id,
        name="Door Sensor",
        model="lumi.sensor_magnet.aq2",
    )
    d_uh_aq = dev_reg.async_get_or_create(
        identifiers={("unihome", "lumi.158d0001234567")},
        config_entry_id=uh_entry.entry_id,
        name="Door Sensor",
        model="lumi.sensor_magnet.aq2",
    )
    ent_reg.async_get_or_create(
        "binary_sensor", "aqara_gateway", "0x158d0001234567_contact",
        config_entry=aqara_entry, suggested_object_id="front_door", device_id=d_aq.id,
        original_device_class="door",
    )
    ent_reg.async_get_or_create(
        "binary_sensor", "unihome", "lumi.158d0001234567_binary_sensor_2_1",
        config_entry=uh_entry, suggested_object_id="aq_door", device_id=d_uh_aq.id,
        original_device_class="door",
    )

    d_gw3 = dev_reg.async_get_or_create(
        identifiers={("xiaomi_gateway3", "3001")},
        config_entry_id=gw3_entry.entry_id,
        name="Hall Motion",
        model="lumi.sensor_motion.aq2",
    )
    d_uh_gw3 = dev_reg.async_get_or_create(
        identifiers={("unihome", "3001")},
        config_entry_id=uh_entry.entry_id,
        name="Hall Motion",
        model="lumi.sensor_motion.aq2",
    )
    ent_reg.async_get_or_create(
        "binary_sensor", "xiaomi_gateway3", "3001_motion",
        config_entry=gw3_entry, suggested_object_id="hall_motion", device_id=d_gw3.id,
        original_device_class="motion",
    )
    ent_reg.async_get_or_create(
        "binary_sensor", "unihome", "3001_binary_sensor_2_1",
        config_entry=uh_entry, suggested_object_id="gw3_motion", device_id=d_uh_gw3.id,
        original_device_class="motion",
    )

    # 6. Unmatched orphan entity
    d_orphan = dev_reg.async_get_or_create(
        identifiers={("xiaomi_home", "999999")},
        config_entry_id=xh_entry.entry_id,
        name="Orphan Sensor",
    )
    ent_reg.async_get_or_create(
        "sensor", "xiaomi_home", "xiaomi_home.sensor_999999_p_2_1",
        config_entry=xh_entry, suggested_object_id="orphan_temp", device_id=d_orphan.id,
    )

    return {
        "xh_entry": xh_entry,
        "miot_entry": miot_entry,
        "uh_entry": uh_entry,
        "d_xh": d_xh,
        "d_uh_1001": d_uh_1001,
        "e_xh_light": e_xh_light,
        "e_xh_btn": e_xh_btn,
        "e_xh_evt": e_xh_evt,
        "e_xh_prop": e_xh_prop,
    }
async def test_scan_matches_all_six_sources_cross_domain_and_refs(hass):
    await _populate_full_ha_scenario(hass)

    plan = await async_scan_migration(hass)

    assert plan["counts"]["matched_devices"] == 6
    assert plan["counts"]["source_devices"] == 7

    by_src_eid = {m["source_entity_id"]: m for m in plan["matches"]}
    assert by_src_eid["light.study_lamp"]["target_entity_id"] == "light.1001_light_2"
    assert by_src_eid["button.lamp_toggle"]["target_entity_id"] == "button.1001_button_3_1"
    assert by_src_eid["event.lamp_click"]["target_entity_id"] == "event.1001_event_4_1"
    assert by_src_eid["sensor.lamp_power"]["target_entity_id"] == "sensor.1001_sensor_5_1"
    assert by_src_eid["switch.kettle_plug"]["target_entity_id"] == "switch.1002_switch_2"
    assert by_src_eid["sensor.kettle_power"]["target_entity_id"] == "sensor.1002_sensor_3_2"
    assert by_src_eid["sensor.kettle_temp"]["target_entity_id"] == "sensor.1002_sensor_5_1"
    assert by_src_eid["sensor.ble_temp"]["target_entity_id"] == "sensor.blt_temp"
    assert by_src_eid["fan.living_purifier"]["target_entity_id"] == "fan.2001_fan_2"
    assert by_src_eid["binary_sensor.front_door"]["target_entity_id"] == "binary_sensor.aq_door"
    assert by_src_eid["binary_sensor.hall_motion"]["target_entity_id"] == "binary_sensor.gw3_motion"

    # Cross-domain detection
    assert len(plan["cross_domain"]) == 1
    assert plan["cross_domain"][0]["source_entity_id"] == "switch.cross_lamp"
    assert plan["cross_domain"][0]["target_entity_id"] == "light.1002_light_4"
    assert plan["cross_domain"][0]["can_preserve_entity_id"] is False

    # Unmatched detection
    assert [u["entity_id"] for u in plan["unmatched"]] == ["sensor.orphan_temp"]
    assert plan["unmatched"][0]["reason"] == "device_not_matched"

    # Reference scanner: preserved vs warnings
    refs = {r["entity_id"]: r for r in plan["references"]}
    assert refs["light.study_lamp"]["status"] == "preserved"
    assert {loc["file"] for loc in refs["light.study_lamp"]["locations"]} == {"automations.yaml", "scenes.yaml"}
    assert refs["switch.kettle_plug"]["status"] == "preserved"
    assert refs["button.lamp_toggle"]["status"] == "preserved"
    assert refs["sensor.ble_temp"]["status"] == "preserved"
    assert refs["switch.cross_lamp"]["status"] == "rename_warning"
    assert refs["sensor.orphan_temp"]["status"] == "rename_warning"
async def test_dry_run_apply_and_lossless_one_click_rollback(hass):
    ctx = await _populate_full_ha_scenario(hass)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    plan = await async_scan_migration(hass)

    # Dry-run: zero mutations and zero backup files written
    dry = await async_apply_migration(hass, plan, dry_run=True, disable_source_entries=True)
    assert dry["dry_run"] is True
    assert dry["applied"] is False
    assert len(dry["entity_handovers"]) == 11
    assert len(dry["skipped_cross_domain"]) == 1
    assert list_backups(hass) == []
    assert ent_reg.async_get("light.study_lamp").platform == "xiaomi_home"

    # Live apply with full cutover
    res = await async_apply_migration(
        hass,
        plan,
        backup=True,
        disable_source_entries=True,
        disable_source_entities=True,
        rename_entity_ids=True,
        copy_metadata=True,
        tag="pre_cutover",
    )
    assert res["applied"] is True
    backup_id = res["backup_id"]
    assert backup_id

    # Original entity_id now belongs to UniHome with all metadata copied
    new_lamp = ent_reg.async_get("light.study_lamp")
    assert new_lamp is not None
    assert new_lamp.platform == "unihome"
    assert new_lamp.unique_id == "1001_light_2"
    assert new_lamp.name == "Custom Study Lamp"
    assert new_lamp.icon == "mdi:desk-lamp"
    assert new_lamp.area_id == ctx["d_xh"].area_id
    assert isinstance(new_lamp.aliases, list)
    assert new_lamp.aliases == [er.COMPUTED_NAME, "Reading Light", "Desk Light"]
    assert new_lamp.labels == {"fav", "study"}
    assert new_lamp.options == {"recorder": {"include": True}, "homekit": {"name": "Desk Lamp"}}

    # Source entity parked and disabled
    parked_lamp = ent_reg.async_get("light.study_lamp_migrated_backup")
    assert parked_lamp is not None
    assert parked_lamp.platform == "xiaomi_home"
    assert parked_lamp.disabled_by == "user"

    # Cross-domain entity was NOT touched / corrupted
    assert ent_reg.async_get("switch.cross_lamp").platform == "xiaomi_miot"
    assert ent_reg.async_get("light.1002_light_4").platform == "unihome"

    # Target device inherited area, user name, and labels
    uh_dev = dev_reg.async_get(ctx["d_uh_1001"].id)
    assert uh_dev.area_id == ctx["d_xh"].area_id
    assert uh_dev.name_by_user == "My Study Lamp"
    assert uh_dev.labels == {"lighting"}

    # Source config entries disabled
    assert ctx["xh_entry"].disabled_by == ConfigEntryDisabler.USER
    assert ctx["miot_entry"].disabled_by == ConfigEntryDisabler.USER

    # One-click lossless rollback
    rb = await async_restore_backup(hass, backup_id)
    assert rb["restored"] is True
    assert "light.study_lamp" in rb["restored_entities"]

    restored_xh = ent_reg.async_get("light.study_lamp")
    assert restored_xh is not None
    assert restored_xh.platform == "xiaomi_home"
    assert restored_xh.unique_id == "xiaomi_home.light_1001_s_2"
    assert restored_xh.disabled_by is None
    assert restored_xh.name == "Custom Study Lamp"
    assert isinstance(restored_xh.aliases, list)
    assert sorted(restored_xh.aliases) == ["Desk Light", "Reading Light"]
    assert restored_xh.labels == {"fav", "study"}
    assert restored_xh.options == {"recorder": {"include": True}, "homekit": {"name": "Desk Lamp"}}

    restored_uh = ent_reg.async_get("light.1001_light_2")
    assert restored_uh is not None
    assert restored_uh.platform == "unihome"
    assert restored_uh.name is None
    assert isinstance(restored_uh.aliases, list)
    assert restored_uh.aliases == []
    assert restored_uh.labels == set()
    assert restored_uh.options == {}

    # Source config entries re-enabled
    assert ctx["xh_entry"].disabled_by is None
    assert ctx["miot_entry"].disabled_by is None

    # Idempotent second restore works cleanly
    rb2 = await async_restore_backup(hass, backup_id)
    assert rb2["restored"] is True
async def test_backup_sha256_integrity_export_import_and_delete(hass, tmp_path):
    await _populate_full_ha_scenario(hass)
    plan = await async_scan_migration(hass)

    bkp = await async_create_backup(hass, plan, tag="golden")
    bid = bkp["backup_id"]
    assert len(bkp["sha256"]) == 64

    backups = list_backups(hass)
    assert len(backups) == 1
    assert backups[0]["backup_id"] == bid
    assert backups[0]["valid"] is True
    assert backups[0]["tag"] == "golden"

    export_path = tmp_path / "exported.json"
    exported = export_backup(hass, bid, export_path)
    assert exported["sha256"] == bkp["sha256"]
    assert export_path.is_file()

    # Delete and re-import verified copy
    assert delete_backup(hass, bid) is True
    assert delete_backup(hass, bid) is False
    assert list_backups(hass) == []

    imported = import_backup(hass, export_path)
    assert imported["backup_id"] == bid
    assert len(list_backups(hass)) == 1

    # Tamper with exported JSON -> import_backup must reject
    tampered = json.loads(export_path.read_text(encoding="utf-8"))
    tampered["tag"] = "tampered"
    with pytest.raises(MigrationIntegrityError, match="SHA-256"):
        import_backup(hass, tampered)

    # Tamper on disk -> async_restore_backup must reject before touching registries
    on_disk = Path(hass.config.path(".storage", "unihome_migration", f"{bid}.json"))
    disk_doc = json.loads(on_disk.read_text(encoding="utf-8"))
    disk_doc["summary"]["entity_count"] = 999
    on_disk.write_text(json.dumps(disk_doc), encoding="utf-8")

    listed = list_backups(hass)
    assert listed[0]["valid"] is False
    with pytest.raises(MigrationIntegrityError, match="SHA-256"):
        await async_restore_backup(hass, bid)

    # Path traversal rejected
    with pytest.raises(MigrationIntegrityError):
        delete_backup(hass, "../evil")
def _build_offline_ha_config(ha_dir: Path) -> None:
    storage = ha_dir / ".storage"
    storage.mkdir(parents=True, exist_ok=True)
    _write_ha_refs(ha_dir)

    (storage / "core.config_entries").write_text(
        json.dumps({
            "version": 1,
            "key": "core.config_entries",
            "data": {
                "entries": [
                    {"entry_id": "e_xh", "domain": "xiaomi_home", "title": "Xiaomi Home", "disabled_by": None},
                    {"entry_id": "e_uh", "domain": "unihome", "title": "UniHome", "disabled_by": None},
                ]
            },
        }),
        encoding="utf-8",
    )
    (storage / "core.device_registry").write_text(
        json.dumps({
            "version": 1,
            "key": "core.device_registry",
            "data": {
                "devices": [
                    {
                        "id": "dev_xh_1",
                        "identifiers": [["xiaomi_home", "u1_1001"]],
                        "connections": [],
                        "config_entries": ["e_xh"],
                        "area_id": "study",
                        "name": "Study Lamp",
                        "name_by_user": "Desk Lamp",
                        "model": "yeelink.light.lamp1",
                        "labels": ["fav"],
                    },
                    {
                        "id": "dev_uh_1",
                        "identifiers": [["unihome", "1001"]],
                        "connections": [],
                        "config_entries": ["e_uh"],
                        "area_id": None,
                        "name": "Desk Lamp",
                        "name_by_user": None,
                        "model": "yeelink.light.lamp1",
                        "labels": [],
                    },
                ]
            },
        }),
        encoding="utf-8",
    )
    (storage / "core.entity_registry").write_text(
        json.dumps({
            "version": 1,
            "key": "core.entity_registry",
            "data": {
                "entities": [
                    {
                        "entity_id": "light.study_lamp",
                        "unique_id": "xiaomi_home.light_1001_s_2",
                        "platform": "xiaomi_home",
                        "config_entry_id": "e_xh",
                        "device_id": "dev_xh_1",
                        "name": "My Study Lamp",
                        "icon": "mdi:lamp",
                        "area_id": "study",
                        "labels": ["lighting"],
                        "aliases": ["Reading Light"],
                        "disabled_by": None,
                        "hidden_by": None,
                        "options": {"recorder": {"include": True}},
                    },
                    {
                        "entity_id": "light.1001_light_2",
                        "unique_id": "1001_light_2",
                        "platform": "unihome",
                        "config_entry_id": "e_uh",
                        "device_id": "dev_uh_1",
                        "name": None,
                        "icon": None,
                        "area_id": None,
                        "labels": [],
                        "aliases": [],
                        "disabled_by": None,
                        "hidden_by": None,
                        "options": {},
                    },
                ]
            },
        }),
        encoding="utf-8",
    )
def test_offline_cli_scan_backup_apply_restore(tmp_path, capsys):
    ha_dir = tmp_path / "ha_config"
    _build_offline_ha_config(ha_dir)

    # 1. scan
    assert cli.main(["migrate", "scan", "--ha-config", str(ha_dir), "--json"]) == 0
    scan_out = json.loads(capsys.readouterr().out)
    assert scan_out["counts"]["matched_entities"] == 1
    assert scan_out["matches"][0]["source_entity_id"] == "light.study_lamp"
    assert scan_out["references"][0]["status"] == "preserved"

    # 2. dry-run apply does not modify .storage
    assert cli.main(["migrate", "apply", "--ha-config", str(ha_dir), "--dry-run", "--json"]) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert len(dry_out["entity_handovers"]) == 1

    # 3. real apply with --disable-sources
    assert cli.main([
        "migrate", "apply", "--ha-config", str(ha_dir), "--disable-sources", "--tag", "cli_cutover", "--json"
    ]) == 0
    apply_out = json.loads(capsys.readouterr().out)
    assert apply_out["applied"] is True
    bid = apply_out["backup_id"]

    ent_doc = json.loads((ha_dir / ".storage" / "core.entity_registry").read_text(encoding="utf-8"))
    by_uid = {e["unique_id"]: e for e in ent_doc["data"]["entities"]}
    assert by_uid["1001_light_2"]["entity_id"] == "light.study_lamp"
    assert by_uid["1001_light_2"]["name"] == "My Study Lamp"
    assert by_uid["1001_light_2"]["options"] == {"recorder": {"include": True}}
    assert by_uid["xiaomi_home.light_1001_s_2"]["entity_id"] == "light.study_lamp_migrated_backup"
    assert by_uid["xiaomi_home.light_1001_s_2"]["disabled_by"] == "user"

    cfg_doc = json.loads((ha_dir / ".storage" / "core.config_entries").read_text(encoding="utf-8"))
    assert cfg_doc["data"]["entries"][0]["disabled_by"] == "user"

    # 4. backups list
    assert cli.main(["migrate", "backups", "--ha-config", str(ha_dir), "--json"]) == 0
    bkps = json.loads(capsys.readouterr().out)
    assert len(bkps) == 1 and bkps[0]["backup_id"] == bid and bkps[0]["valid"] is True

    # 5. backup --out export
    exported = tmp_path / "cli_export.json"
    assert cli.main(["migrate", "backup", "--ha-config", str(ha_dir), "--out", str(exported)]) == 0
    capsys.readouterr()
    assert exported.is_file()

    # 6. restore
    assert cli.main(["migrate", "restore", "--ha-config", str(ha_dir), "--backup", bid, "--json"]) == 0
    res_out = json.loads(capsys.readouterr().out)
    assert res_out["restored"] is True

    ent_after = json.loads((ha_dir / ".storage" / "core.entity_registry").read_text(encoding="utf-8"))
    by_uid_after = {e["unique_id"]: e for e in ent_after["data"]["entities"]}
    assert by_uid_after["xiaomi_home.light_1001_s_2"]["entity_id"] == "light.study_lamp"
    assert by_uid_after["xiaomi_home.light_1001_s_2"]["disabled_by"] is None
    assert by_uid_after["1001_light_2"]["entity_id"] == "light.1001_light_2"
    assert by_uid_after["1001_light_2"]["options"] == {}

    cfg_after = json.loads((ha_dir / ".storage" / "core.config_entries").read_text(encoding="utf-8"))
    assert cfg_after["data"]["entries"][0]["disabled_by"] is None

    # 7. corrupted backup fails restore with exit code 1
    tamper_file = ha_dir / ".storage" / "unihome_migration" / f"{bid}.json"
    bad = json.loads(tamper_file.read_text(encoding="utf-8"))
    bad["tag"] = "corrupted"
    tamper_file.write_text(json.dumps(bad), encoding="utf-8")
    assert cli.main(["migrate", "restore", "--ha-config", str(ha_dir), "--backup", bid]) == 1
    assert "integrity check failed" in capsys.readouterr().err


def _run_migration_view(script: str, ok_marker: str) -> None:
    """Run ``script`` as an ES module in node with MIGRATION_VIEW_PATH set; it must print ``ok_marker``."""
    import os
    r = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        env={**os.environ, "MIGRATION_VIEW_PATH": str(FE_DIR / "migration-view.js")},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert ok_marker in r.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_migration_view_js_renders_and_handles_actions():
    script = """
import { pathToFileURL } from "node:url";
const mod = await import(pathToFileURL(process.env.MIGRATION_VIEW_PATH).href);
const icon = (n) => `<svg data-icon="${n}"></svg>`;
const esc = (v) => String(v ?? "");
for (const lang of ["zh", "en"]) {
  const emptyHtml = mod.render({ data: null, busy: new Set(), esc, icon, lang, draft: {} });
  if (emptyHtml.includes("undefined") || emptyHtml.includes("NaN") || emptyHtml.includes("[object ")) {
    throw new Error("bad empty render: " + lang);
  }
  const fullHtml = mod.render({
    data: {
      plan: {
        counts: { matched_devices: 1, source_devices: 1, matched_entities: 1, cross_domain: 1, references_preserved: 1, references_total: 2, references_warn: 1 },
        by_source: { xiaomi_home: { devices: 1, matched_devices: 1, entities: 2, exact_matches: 1, cross_domain: 1, unmatched: 0 } },
        matches: [{ source_entity_id: "light.a", target_entity_id: "light.1001_light_2", match_reason: "exact_siid_service", source_platform: "xiaomi_home" }],
        cross_domain: [{ source_entity_id: "switch.b", target_entity_id: "light.1001_light_3", source_domain: "switch", target_domain: "light" }],
        references: [{ entity_id: "light.a", status: "preserved", locations: [{ file: "automations.yaml", count: 1 }] }],
      },
      backups: [{ backup_id: "mig_1", created_at: "2026-12-03T00:00:00Z", entity_count: 2, sha256: "abcdef1234567890", valid: true, tag: "t1" }],
    },
    busy: new Set(),
    esc,
    icon,
    lang,
    draft: {},
  });
  if (!fullHtml.includes("light.a") || !fullHtml.includes("mig_1") || fullHtml.includes("undefined") || fullHtml.includes("NaN")) {
    throw new Error("bad full render: " + lang);
  }
}
const calls = [];
const panel = {
  _s: { lazyDraft: {} },
  _busy: new Set(),
  t: { saved: "saved" },
  _render() {},
  _toast() {},
  async _ws(type, payload) { calls.push([type, payload]); return type.endsWith("backups") ? [] : { ok: true }; },
};
await mod.handleAction({ fn: "scan", ds: {}, panel, WS: {} });
await mod.handleAction({ fn: "dry_run", ds: {}, panel, WS: {} });
await mod.handleAction({ fn: "apply", ds: {}, panel, WS: {} });
await mod.handleAction({ fn: "restore", ds: { id: "mig_1" }, panel, WS: {} });
if (calls.length < 5) throw new Error("expected ws calls");
console.log("migration_view_ok");
"""
    _run_migration_view(script, "migration_view_ok")


def test_migration_constants_present():
    assert set(migration.SUPPORTED_SOURCES) == {
        "xiaomi_home",
        "xiaomi_miot",
        "xiaomi_miio",
        "xiaomi_ble",
        "aqara_gateway",
        "xiaomi_gateway3",
    }


async def _setup_single_lamp_for_regression(hass, *, with_reg_ids: bool = False):
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    xh_entry = _add_entry(hass, "xiaomi_home", "Xiaomi Home", "xh_1")
    uh_entry = _add_entry(hass, "unihome", "UniHome", "unihome")

    d_xh = dev_reg.async_get_or_create(
        identifiers={("xiaomi_home", "u1_1001")},
        config_entry_id=xh_entry.entry_id,
        name="Study Lamp",
        model="yeelink.light.lamp1",
    )
    d_uh = dev_reg.async_get_or_create(
        identifiers={("unihome", "1001")},
        config_entry_id=uh_entry.entry_id,
        name="Desk Lamp",
        model="yeelink.light.lamp1",
    )
    e_xh = ent_reg.async_get_or_create(
        "light", "xiaomi_home", "xiaomi_home.light_1001_s_2",
        config_entry=xh_entry, suggested_object_id="study_lamp", device_id=d_xh.id,
    )
    ent_reg.async_update_entity(
        e_xh.entity_id,
        name="Custom Study Lamp",
        aliases=[er.COMPUTED_NAME, "Desk"],
        labels={"fav"},
    )
    ent_reg.async_update_entity_options(e_xh.entity_id, "recorder", {"include": True})

    e_uh = ent_reg.async_get_or_create(
        "light", "unihome", "1001_light_2",
        config_entry=uh_entry, suggested_object_id="1001_light_2", device_id=d_uh.id,
    )
    if with_reg_ids:
        e_xh.id = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
        e_uh.id = "0f9e8d7c6b5a49382716152433425160"
    return {
        "xh_entry": xh_entry,
        "uh_entry": uh_entry,
        "d_xh": d_xh,
        "d_uh": d_uh,
        "e_xh": e_xh,
        "e_uh": e_uh,
    }


async def test_reapply_same_plan_is_idempotent_and_never_disables_unihome(hass, tmp_path):
    await _setup_single_lamp_for_regression(hass, with_reg_ids=True)
    ent_reg = er.async_get(hass)

    plan = await async_scan_migration(hass)
    m = plan["matches"][0]
    assert m["source_unique_id"] == "xiaomi_home.light_1001_s_2"
    assert m["source_registry_id"] == "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    assert m["target_unique_id"] == "1001_light_2"
    assert m["target_registry_id"] == "0f9e8d7c6b5a49382716152433425160"
    assert set(m["sources"]) == set(migration.SUPPORTED_SOURCES)

    res1 = await async_apply_migration(hass, plan, backup=True, disable_source_entries=True)
    assert res1["applied"] is True
    assert len(list_backups(hass)) == 1

    # Re-apply exact same plan: MUST be an idempotent no-op, never disabling UniHome!
    res2 = await async_apply_migration(hass, plan, backup=True, disable_source_entries=True)
    assert res2["applied"] is False
    assert res2["already_migrated"] is True
    assert res2["already_migrated_count"] == 1
    assert len(list_backups(hass)) == 1  # zero side effects

    uh_live = ent_reg.async_get("light.study_lamp")
    assert uh_live is not None
    assert uh_live.platform == "unihome"
    assert uh_live.unique_id == "1001_light_2"
    assert uh_live.disabled_by is None

    xh_parked = ent_reg.async_get("light.study_lamp_migrated_backup")
    assert xh_parked is not None
    assert xh_parked.platform == "xiaomi_home"
    assert xh_parked.disabled_by == "user"

    # Offline CLI idempotent re-apply
    ha_dir = tmp_path / "ha_offline"
    _build_offline_ha_config(ha_dir)
    from unihome.cli.migrate_cmd import offline_apply_migration, offline_scan

    off_plan = offline_scan(ha_dir)
    off1 = offline_apply_migration(ha_dir, off_plan, backup=True, disable_source_entries=True)
    assert off1["applied"] is True
    off2 = offline_apply_migration(ha_dir, off_plan, backup=True, disable_source_entries=True)
    assert off2["applied"] is False
    assert off2["already_migrated"] is True
    assert off2["already_migrated_count"] == 1
    ent_doc = json.loads((ha_dir / ".storage" / "core.entity_registry").read_text(encoding="utf-8"))
    by_uid = {e["unique_id"]: e for e in ent_doc["data"]["entities"]}
    assert by_uid["1001_light_2"]["entity_id"] == "light.study_lamp"
    assert by_uid["1001_light_2"]["disabled_by"] is None


async def test_stale_plan_error_on_sources_or_identity_mismatch(hass, tmp_path):
    ctx = await _setup_single_lamp_for_regression(hass, with_reg_ids=True)
    plan = await async_scan_migration(hass)

    assert migration.MigrationStalePlanError.code == "stale_plan"

    # Mismatched sources arg
    with pytest.raises(migration.MigrationStalePlanError):
        await async_apply_migration(hass, plan, sources=["xiaomi_miot"])

    # Registry id mismatch
    ctx["e_xh"].id = "ffffffffffffffffffffffffffffffff"
    with pytest.raises(migration.MigrationStalePlanError):
        await async_apply_migration(hass, plan)

    # Offline stale plan check
    ha_dir = tmp_path / "ha_offline_stale"
    _build_offline_ha_config(ha_dir)
    from unihome.cli.migrate_cmd import MigrationStalePlanError, offline_apply_migration, offline_scan

    off_plan = offline_scan(ha_dir)
    with pytest.raises(MigrationStalePlanError):
        offline_apply_migration(ha_dir, off_plan, sources=["xiaomi_miot"])


async def test_apply_conflict_leaves_third_party_entity_untouched(hass):
    ctx = await _setup_single_lamp_for_regression(hass)
    ent_reg = er.async_get(hass)
    hue_entry = _add_entry(hass, "hue", "Philips Hue", "hue_1")

    plan = await async_scan_migration(hass)

    # Move source entity aside and let third-party Hue take light.study_lamp
    ent_reg.async_update_entity(ctx["e_xh"].entity_id, new_entity_id="light.study_lamp_old")
    hue_ent = ent_reg.async_get_or_create(
        "light", "hue", "hue_lamp_1", config_entry=hue_entry, suggested_object_id="study_lamp",
    )
    ent_reg.async_update_entity(
        hue_ent.entity_id, name="Hue Study", aliases=["Hue Alias"], labels={"hue_lbl"},
    )
    ent_reg.async_update_entity_options(hue_ent.entity_id, "hue", {"keep": True})

    res = await async_apply_migration(hass, plan, backup=False)
    assert res["applied"] is False
    assert len(res["conflicts"]) == 1
    c = res["conflicts"][0]
    assert c["reason"] == "occupied_by_third_party"
    assert c["entity_id"] == "light.study_lamp"
    assert c["occupant_platform"] == "hue"
    assert c["occupant_unique_id"] == "hue_lamp_1"

    hue_after = ent_reg.async_get("light.study_lamp")
    assert hue_after is not None
    assert hue_after.platform == "hue"
    assert hue_after.name == "Hue Study"
    assert hue_after.disabled_by is None
    assert hue_after.aliases == ["Hue Alias"]
    assert hue_after.labels == {"hue_lbl"}
    assert hue_after.options == {"hue": {"keep": True}}


async def test_restore_conflict_leaves_third_party_entity_untouched(hass, tmp_path):
    # Multi-entity scenario: study_lamp conflicts with hue, kettle_plug restores cleanly -> partial=True
    await _populate_full_ha_scenario(hass)
    ent_reg = er.async_get(hass)
    hue_entry = _add_entry(hass, "hue", "Philips Hue", "hue_1")

    plan = await async_scan_migration(hass)
    res = await async_apply_migration(hass, plan, backup=True)
    bid = res["backup_id"]

    # Remove UniHome entity from light.study_lamp and replace with third-party Hue
    ent_reg.async_remove("light.study_lamp")
    hue_ent = ent_reg.async_get_or_create(
        "light", "hue", "hue_lamp_99", config_entry=hue_entry, suggested_object_id="study_lamp",
    )
    ent_reg.async_update_entity(
        hue_ent.entity_id, name="Hue Untouched", aliases=["KeepMe"], labels={"hue"},
    )
    ent_reg.async_update_entity_options(hue_ent.entity_id, "hue", {"scene": "warm"})

    rb = await async_restore_backup(hass, bid)
    assert rb["restored"] is False
    assert rb["partial"] is True
    assert "switch.kettle_plug" in rb["restored_entities"]
    assert len(rb["conflicts"]) == 1
    assert rb["conflicts"][0]["entity_id"] == "light.study_lamp"
    assert rb["conflicts"][0]["occupant_platform"] == "hue"

    hue_after = ent_reg.async_get("light.study_lamp")
    assert hue_after is not None
    assert hue_after.platform == "hue"
    assert hue_after.unique_id == "hue_lamp_99"
    assert hue_after.name == "Hue Untouched"
    assert hue_after.disabled_by is None
    assert hue_after.aliases == ["KeepMe"]
    assert hue_after.labels == {"hue"}
    assert hue_after.options == {"hue": {"scene": "warm"}}

    # Source xiaomi_home entity remains parked rather than clobbering hue
    xh_parked = ent_reg.async_get("light.study_lamp_migrated_backup")
    assert xh_parked is not None and xh_parked.platform == "xiaomi_home"

    # Offline CLI restore conflict
    ha_dir = tmp_path / "ha_offline_restore_conflict"
    _build_offline_ha_config(ha_dir)
    from unihome.cli.migrate_cmd import offline_apply_migration, offline_restore_backup

    off_res = offline_apply_migration(ha_dir, backup=True)
    off_bid = off_res["backup_id"]
    ent_path = ha_dir / ".storage" / "core.entity_registry"
    ent_doc = json.loads(ent_path.read_text(encoding="utf-8"))
    ent_doc["data"]["entities"] = [
        e for e in ent_doc["data"]["entities"] if e["unique_id"] != "1001_light_2"
    ]
    ent_doc["data"]["entities"].append({
        "entity_id": "light.study_lamp",
        "unique_id": "hue_lamp_off",
        "platform": "hue",
        "name": "Hue Offline",
        "aliases": ["HueA"],
        "labels": ["hl"],
        "disabled_by": None,
        "hidden_by": None,
        "options": {"hue": {"v": 1}},
    })
    ent_path.write_text(json.dumps(ent_doc), encoding="utf-8")

    off_rb = offline_restore_backup(ha_dir, off_bid)
    assert off_rb["restored"] is False
    assert len(off_rb["conflicts"]) == 1
    ent_after = json.loads(ent_path.read_text(encoding="utf-8"))
    hue_rows = [e for e in ent_after["data"]["entities"] if e["unique_id"] == "hue_lamp_off"]
    assert len(hue_rows) == 1
    assert hue_rows[0]["entity_id"] == "light.study_lamp"
    assert hue_rows[0]["name"] == "Hue Offline"
    assert hue_rows[0]["options"] == {"hue": {"v": 1}}


async def test_reference_scanner_split_yaml_ids_security_and_dynamic_options(hass, tmp_path):
    ctx = await _setup_single_lamp_for_regression(hass, with_reg_ids=True)
    cfg_dir = Path(hass.config.path())

    # Outside secret file that must NOT be read via ../ or symlink
    outside = tmp_path / "outside_secret.yaml"
    outside.write_text("- id: leak\n  entity_id: light.study_lamp\n", encoding="utf-8")

    (cfg_dir / "configuration.yaml").write_text(
        "automation manual: !include custom/my_auto.yaml\n"
        "automation dir: !include_dir_merge_list automations/\n"
        "script: !include_dir_named scripts/\n"
        "scene: !include_dir_list scenes/\n"
        "homeassistant:\n"
        "  packages: !include_dir_merge_named packages/\n"
        "bad_escape: !include ../outside_secret.yaml\n"
        "cycle_a: !include cycle_a.yaml\n",
        encoding="utf-8",
    )
    (cfg_dir / "cycle_a.yaml").write_text("next: !include cycle_b.yaml\n", encoding="utf-8")
    (cfg_dir / "cycle_b.yaml").write_text("back: !include cycle_a.yaml\n", encoding="utf-8")

    (cfg_dir / "custom").mkdir()
    (cfg_dir / "custom" / "my_auto.yaml").write_text(
        f"- alias: RegIdRef\n  action:\n    - target:\n        entity_id: {ctx['e_xh'].id}\n",
        encoding="utf-8",
    )
    (cfg_dir / "automations" / "room").mkdir(parents=True)
    (cfg_dir / "automations" / "room" / "lamp.yaml").write_text(
        f"- alias: DevIdRef\n  trigger:\n    - platform: device\n      device_id: {ctx['d_xh'].id}\n",
        encoding="utf-8",
    )
    (cfg_dir / "scripts" / "sub").mkdir(parents=True)
    (cfg_dir / "scripts" / "sub" / "night.yaml").write_text(
        "sequence:\n  - service: light.turn_off\n    target:\n      entity_id: light.study_lamp\n",
        encoding="utf-8",
    )
    (cfg_dir / "scenes").mkdir()
    (cfg_dir / "scenes" / "relax.yaml").write_text(
        "entities:\n  light.study_lamp: 'on'\n", encoding="utf-8",
    )
    (cfg_dir / "packages").mkdir()
    (cfg_dir / "packages" / "lighting.yaml").write_text(
        "automation:\n  - trigger:\n      - platform: state\n        entity_id: light.study_lamp\n",
        encoding="utf-8",
    )
    # Symlink escaping config_dir
    escape_link = cfg_dir / "automations" / "escape_link.yaml"
    escape_link.symlink_to(outside)

    plan = await async_scan_migration(hass)
    unscanned_files = {u["file"] for u in plan.get("unscanned", [])}
    assert any("outside_secret.yaml" in f for f in unscanned_files)
    assert any("escape_link.yaml" in f for f in unscanned_files)

    refs = plan["references"]
    # Text entity_id from scripts/sub/night.yaml, scenes/relax.yaml, packages/lighting.yaml (NOT outside_secret.yaml!)
    eid_refs = [r for r in refs if r.get("ref_type") == "entity_id" and r.get("entity_id") == "light.study_lamp"]
    assert len(eid_refs) == 1
    eid_files = {loc["file"] for loc in eid_refs[0]["locations"]}
    assert "scripts/sub/night.yaml" in eid_files
    assert "scenes/relax.yaml" in eid_files
    assert "packages/lighting.yaml" in eid_files
    assert not any("outside_secret" in f for f in eid_files)
    assert eid_refs[0]["category"] == "preserved"

    # 32-hex entity registry id ref -> needs_manual_update
    reg_refs = [r for r in refs if r.get("ref_type") == "entity_registry_id"]
    assert len(reg_refs) == 1
    assert reg_refs[0]["category"] == "needs_manual_update"

    # Matched source device_id ref -> needs_manual_update
    dev_refs = [r for r in refs if r.get("ref_type") == "device_id"]
    assert len(dev_refs) == 1
    assert dev_refs[0]["device_id"] == ctx["d_xh"].id
    assert dev_refs[0]["category"] == "needs_manual_update"

    # Dry-run with rename_entity_ids=False moves text entity_id ref to needs_manual_update
    dry_no_rename = await async_apply_migration(hass, plan, dry_run=True, rename_entity_ids=False)
    dry_eid_ref = [
        r for r in dry_no_rename["references"]
        if r.get("ref_type") == "entity_id" and r.get("entity_id") == "light.study_lamp"
    ][0]
    assert dry_eid_ref["category"] == "needs_manual_update"
    assert len(dry_no_rename["needs_manual_update"]) == 3
    assert len(dry_no_rename["preserved"]) == 0


async def test_async_migration_nonblocking_event_loop(hass, monkeypatch):
    import asyncio
    import time

    from unihome.cli import migrate_cmd

    await _setup_single_lamp_for_regression(hass)
    orig_assemble = migrate_cmd.assemble_migration_plan
    orig_save = migrate_cmd.save_backup_file
    orig_load = migrate_cmd.load_backup_file

    def slow_assemble(*args, **kwargs):
        time.sleep(0.08)
        return orig_assemble(*args, **kwargs)

    def slow_save(*args, **kwargs):
        time.sleep(0.08)
        return orig_save(*args, **kwargs)

    def slow_load(*args, **kwargs):
        time.sleep(0.08)
        return orig_load(*args, **kwargs)

    monkeypatch.setattr(migration, "assemble_migration_plan", slow_assemble)
    monkeypatch.setattr(migration, "save_backup_file", slow_save)
    monkeypatch.setattr(migration, "load_backup_file", slow_load)

    ticks = 0
    stop = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    try:
        plan = await async_scan_migration(hass)
        bkp = await async_create_backup(hass, plan)
        await async_restore_backup(hass, bkp["backup_id"])
    finally:
        stop.set()
        await task

    # With ~0.24s total blocking I/O on executor, ticker must have run many times (>= 5)
    assert ticks >= 5, f"Event loop was blocked during migration I/O (ticks={ticks})"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_migration_view_js_stale_plan_hygiene_and_dynamic_categories():
    script = """
import { pathToFileURL } from "node:url";
const mod = await import(pathToFileURL(process.env.MIGRATION_VIEW_PATH).href);
const icon = (n) => `<svg data-icon="${n}"></svg>`;
const esc = (v) => String(v ?? "");

// 1. Dynamic option preview: rename_entity_ids=false shifts preserved entity_id ref into needs_manual_update
const plan = {
  sources: ["xiaomi_home"],
  counts: { matched_devices: 1, source_devices: 1, matched_entities: 1, cross_domain: 0, references_preserved: 1, references_total: 2, references_warn: 1 },
  by_source: { xiaomi_home: { devices: 1, matched_devices: 1, entities: 1, exact_matches: 1, cross_domain: 0, unmatched: 0 } },
  matches: [{ source_entity_id: "light.a", target_entity_id: "light.1001_light_2", match_reason: "exact_siid_service", source_platform: "xiaomi_home" }],
  cross_domain: [],
  references: [
    { entity_id: "light.a", ref_type: "entity_id", status: "preserved", category: "preserved", locations: [{ file: "automations.yaml", count: 1 }] },
    { device_id: "dev_xh_1", ref_type: "device_id", status: "rename_warning", category: "needs_manual_update", locations: [{ file: "automations.yaml", count: 1 }] },
  ],
  unscanned: [{ file: "../secret.yaml", reason: "outside_config_dir" }],
};
const htmlRenameOn = mod.render({
  data: { plan, backups: [], last_apply: { applied: false, already_migrated: true, already_migrated_count: 1, conflicts: [{ entity_id: "light.c", reason: "occupied_by_third_party", occupant_platform: "hue" }] } },
  busy: new Set(), esc, icon, lang: "en", draft: { rename_entity_ids: true },
});
const htmlRenameOff = mod.render({
  data: { plan, backups: [] },
  busy: new Set(), esc, icon, lang: "en", draft: { rename_entity_ids: false },
});
if (!htmlRenameOn.includes("1/2") || !htmlRenameOff.includes("0/2")) {
  throw new Error("Dynamic reference count did not update with rename_entity_ids");
}
if (!htmlRenameOn.includes("../secret.yaml") || !htmlRenameOn.includes("light.c") || !htmlRenameOn.includes("hue")) {
  throw new Error("unscanned or conflicts not rendered");
}
if (htmlRenameOn.includes("undefined") || htmlRenameOn.includes("NaN") || htmlRenameOn.includes("[object ")) {
  throw new Error("bad render output");
}

// 2. Stale plan cleared on src_toggle / src_all and auto-rescanned on apply / restore
const calls = [];
const panel = {
  _s: {
    lazyDraft: { migration: {} },
    migration: { plan: { sources: ["xiaomi_home"] }, dry_run: { dry_run: true }, backups: [] },
  },
  _busy: new Set(),
  t: { saved: "saved" },
  _render() {},
  _toast() {},
  async _ws(type, payload) {
    calls.push([type, payload]);
    if (type.endsWith("scan")) return { sources: payload?.sources || ["xiaomi_home", "xiaomi_miot"], counts: {}, by_source: {} };
    if (type.endsWith("backups")) return [];
    return { applied: true };
  },
};
await mod.handleAction({ fn: "src_toggle", ds: { src: "xiaomi_home" }, panel, WS: {} });
if (panel._s.migration.plan !== null || panel._s.migration.dry_run !== null) {
  throw new Error("src_toggle must clear cur.plan and cur.dry_run");
}
await mod.handleAction({ fn: "scan", ds: {}, panel, WS: {} });
panel._s.migration.dry_run = { dry_run: true };
await mod.handleAction({ fn: "src_all", ds: {}, panel, WS: {} });
if (panel._s.migration.plan !== null || panel._s.migration.dry_run !== null) {
  throw new Error("src_all must clear cur.plan and cur.dry_run");
}
await mod.handleAction({ fn: "scan", ds: {}, panel, WS: {} });
calls.length = 0;
await mod.handleAction({ fn: "apply", ds: {}, panel, WS: {} });
if (!calls.some(([t]) => t === "unihome/migration_scan")) {
  throw new Error("apply must auto re-scan");
}
calls.length = 0;
await mod.handleAction({ fn: "restore", ds: { id: "mig_1" }, panel, WS: {} });
if (!calls.some(([t]) => t === "unihome/migration_scan")) {
  throw new Error("restore must auto re-scan");
}
console.log("hygiene_ok");
"""
    _run_migration_view(script, "hygiene_ok")


def test_snapshot_handles_mapping_proxy_entity_options(hass):
    from types import MappingProxyType
    from homeassistant.helpers import entity_registry as er
    from custom_components.unihome.migration import _snapshot_hass_state

    reg = er.async_get(hass)
    ent = reg.async_get_or_create("sensor", "xiaomi_home", "uid_proxy_1")
    ent.options = MappingProxyType({"sensor": MappingProxyType({"precision": 2})})
    snap = _snapshot_hass_state(hass, sources=("xiaomi_home",))
    got = snap["all_entities_by_id"][ent.entity_id]
    assert got.options == {"sensor": {"precision": 2}}
