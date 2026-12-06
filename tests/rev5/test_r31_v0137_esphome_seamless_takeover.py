"""Regression tests for v0.1.37 (Hassbian #131 seamless ESPHome entity_id takeover)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge, _entry_name_variants  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402, F401
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402


class _FakeStates:
    """Minimal stand-in for hass.states tracking active state occupancy."""

    def __init__(self) -> None:
        self.active: set[str] = set()

    def async_available(self, entity_id: str) -> bool:
        return entity_id not in self.active

    def async_remove(self, entity_id: str) -> None:
        self.active.discard(entity_id)


def test_entry_name_variants_include_separator_free_forms() -> None:
    """'Noritz Controller' matches 'noritzcontroller' in addition to 'noritz_controller'."""
    variants = _entry_name_variants("Noritz Controller", "noritz-controller")
    assert "noritz_controller" in variants
    assert "noritzcontroller" in variants


@pytest.mark.asyncio
async def test_esphome_live_disable_waits_for_unload_and_avoids_suffix_2(hass) -> None:
    """Exact Hassbian #131 flow: disabling active official esphome entry takes over without _2."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    states = _FakeStates()
    hass.states = states

    official_entry = SimpleNamespace(
        entry_id="official_noritz_live",
        domain="esphome",
        title="Noritz Controller",
        unique_id="11:22:33:44:55:66",
        data={"host": "10.0.0.50", "port": 6053},
        disabled_by=None,
        state="loaded",
        source="user",
        _on_unload=[],
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    unihome_entry = SimpleNamespace(entry_id="unihome_entry_131")

    dev = dev_reg.async_get_or_create(
        config_entry_id=official_entry.entry_id,
        connections={("mac", "11:22:33:44:55:66")},
        identifiers={("esphome", "112233445566")},
        name="Noritz Controller",
    )
    old_ent = ent_reg.async_get_or_create(
        "number",
        "esphome",
        "11:22:33:44:55:66/0/number/set_water_volume",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_set_water_volume",
        device_id=dev.id,
        original_name="Set Water Volume",
        disabled_by=None,
    )
    ent_reg.async_update_entity(
        old_ent.entity_id,
        name="设定水量",
        icon="mdi:water-percent",
        area_id="kitchen",
        aliases={"出水量"},
        labels={"water"},
    )
    states.active.add(old_ent.entity_id)

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="noritzcontroller",
        name="noritzcontroller",
        friendly_name="热水器",
        host="noritzcontroller.local",
        mac="11:22:33:44:55:66",
        ha_entry_id=official_entry.entry_id,
    )
    mgr.set_specs([spec])
    mgr._nodes["noritzcontroller"].device_info = {
        "name": "noritzcontroller",
        "friendly_name": "热水器",
        "mac_address": "11:22:33:44:55:66",
        "esphome_version": "2025.12.0",
        "manufacturer": "Noritz",
        "model": "ESP32",
        "suggested_area": "Kitchen",
    }
    NumberInfo = type("NumberInfo", (), {})
    n_info = NumberInfo()
    n_info.key = 101
    n_info.name = "Set Water Volume"
    n_info.object_id = "set_water_volume"
    n_info.device_id = 0
    n_info.min_value = 3.0
    n_info.max_value = 16.0
    n_info.step = 1.0
    mgr._nodes["noritzcontroller"].raw_infos = {101: n_info}

    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)

    added_entities: list[Any] = []

    async def _async_register(ents: list[Any]) -> None:
        await asyncio.sleep(0)
        for ent in ents:
            ent.hass = hass
            dom = "update" if getattr(ent, "unique_id", "").endswith(":update:firmware") else "number"
            obj_hint = "noritzcontroller_firmware" if dom == "update" else "noritzcontroller_set_water_volume"
            if ent_reg.async_get_entity_id(dom, DOMAIN, ent.unique_id) is None:
                cand_obj = obj_hint
                n = 2
                while ent_reg.async_get(f"{dom}.{cand_obj}") is not None or not states.async_available(
                    f"{dom}.{cand_obj}"
                ):
                    cand_obj = f"{obj_hint}_{n}"
                    n += 1
                obj_hint = cand_obj
            reg = ent_reg.async_get_or_create(
                dom,
                DOMAIN,
                ent.unique_id,
                config_entry=unihome_entry,
                suggested_object_id=obj_hint,
                original_name=ent.name,
            )
            ent.entity_id = reg.entity_id
            states.active.add(reg.entity_id)
            await ent.async_added_to_hass()

    def _adder(ents: list[Any]) -> None:
        added_entities.extend(ents)
        hass.async_create_task(_async_register(list(ents)))

    bridge.register_platform("number", _adder)
    await hass.async_block_till_done()

    # While official esphome is enabled, UniHome adds nothing (no _2 either).
    assert added_entities == []
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_2") is None
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume") is old_ent

    # Step 1 of HA ConfigEntries.async_set_disabled_by:
    # entry.disabled_by becomes "user" and SIGNAL_CONFIG_ENTRY_CHANGED fires BEFORE async_reload unloads it!
    official_entry.disabled_by = "user"
    bridge._on_config_entry_changed("updated", official_entry)
    await asyncio.sleep(0)

    # Because official_entry.state == "loaded", UniHome waits instead of colliding mid-unload.
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume") is old_ent
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_2") is None

    # Step 2 of HA ConfigEntries.async_set_disabled_by:
    # async_reload finishes unloading the entity from hass.states and sets state="not_loaded",
    # then entity_registry propagates disabled_by="config_entry".
    await asyncio.sleep(0.03)
    states.async_remove("number.noritzcontroller_set_water_volume")
    official_entry.state = "not_loaded"
    ent_reg.async_update_entity(old_ent.entity_id, disabled_by="config_entry")
    await hass.async_block_till_done()

    adopted = ent_reg.async_get("number.noritzcontroller_set_water_volume")
    assert adopted is not None
    assert adopted.platform == DOMAIN
    assert adopted.unique_id == "esphome:11:22:33:44:55:66:number:Set Water Volume"
    assert adopted.name == "设定水量"
    assert adopted.icon == "mdi:water-percent"
    assert adopted.area_id == "kitchen"
    assert adopted.aliases == {"出水量"}
    assert adopted.labels == {"water"}
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_2") is None
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_esphome_backup") is None
    assert ("number", "esphome", "11:22:33:44:55:66/0/number/set_water_volume") in ent_reg.deleted_entities

    # Re-enabling official esphome cleans UniHome entity & lets official entry restore seamlessly.
    official_entry.disabled_by = None
    official_entry.state = "loaded"
    bridge._on_config_entry_changed("updated", official_entry)
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume") is None
    restored = ent_reg.async_get_or_create(
        "number",
        "esphome",
        "11:22:33:44:55:66/0/number/set_water_volume",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_set_water_volume",
    )
    assert restored.entity_id == "number.noritzcontroller_set_water_volume"
    assert restored.name == "设定水量"
    assert restored.disabled_by is None
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_esphome_backup") is None
    bridge.close()


@pytest.mark.asyncio
async def test_esphome_localized_name_with_object_id_and_async_suffix_reclaim(hass) -> None:
    """Chinese info.name + ASCII object_id + post-add _2 async reclaim after delayed unload."""
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    states = _FakeStates()
    hass.states = states

    official_entry = SimpleNamespace(
        entry_id="official_noritz_delay",
        domain="esphome",
        title="客厅热水器控制器",
        unique_id="AA:BB:CC:DD:EE:99",
        data={"host": "10.0.0.99", "port": 6053},
        disabled_by="user",
        state="not_loaded",
        source="user",
        _on_unload=[],
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    unihome_entry = SimpleNamespace(entry_id="unihome_entry_131b")

    # Official entity created using device name prefix + object_id, with ent.disabled_by still None briefly!
    old_num = ent_reg.async_get_or_create(
        "number",
        "esphome",
        "aabbccddee99-number-set_water_volume",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_set_water_volume",
        original_name="设定水量",
        disabled_by=None,
    )
    ent_reg.async_get_or_create(
        "update",
        "esphome",
        "aabbccddee99-update-firmware",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_firmware",
        original_name="Firmware",
        disabled_by="config_entry",
    )
    # Simulate old_num still releasing its state for 60ms right when UniHome registers
    states.active.add(old_num.entity_id)

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="noritz_alias",
        name="noritz_alias",
        friendly_name="客厅热水器",
        host="10.0.0.99",
        mac="AA:BB:CC:DD:EE:99",
    )
    mgr.set_specs([spec])
    mgr._nodes["noritz_alias"].device_info = {
        "name": "noritzcontroller",
        "friendly_name": "客厅热水器",
        "mac_address": "AA:BB:CC:DD:EE:99",
        "esphome_version": "2025.12.0",
    }
    NumberInfo = type("NumberInfo", (), {})
    n_info = NumberInfo()
    n_info.key = 202
    n_info.name = "设定水量"
    n_info.object_id = "set_water_volume"
    n_info.device_id = 0
    n_info.min_value = 3.0
    n_info.max_value = 16.0
    n_info.step = 1.0
    mgr._nodes["noritz_alias"].raw_infos = {202: n_info}

    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)

    async def _release_state() -> None:
        await asyncio.sleep(0.06)
        states.async_remove(old_num.entity_id)
        ent_reg.async_update_entity(old_num.entity_id, disabled_by="config_entry")

    def _sync_adder(ents: list[Any]) -> None:
        for ent in ents:
            ent.hass = hass
            is_upd = getattr(ent, "unique_id", "").endswith(":update:firmware")
            dom = "update" if is_upd else "number"
            obj_hint = "noritzcontroller_firmware" if is_upd else "noritzcontroller_set_water_volume"
            if ent_reg.async_get_entity_id(dom, DOMAIN, ent.unique_id) is None:
                cand_obj = obj_hint
                n = 2
                while ent_reg.async_get(f"{dom}.{cand_obj}") is not None or not states.async_available(
                    f"{dom}.{cand_obj}"
                ):
                    cand_obj = f"{obj_hint}_{n}"
                    n += 1
                obj_hint = cand_obj
            reg = ent_reg.async_get_or_create(
                dom,
                DOMAIN,
                ent.unique_id,
                config_entry=unihome_entry,
                suggested_object_id=obj_hint,
                original_name=ent.name,
            )
            ent.entity_id = reg.entity_id
            hass.async_create_task(ent.async_added_to_hass())

    hass.async_create_task(_release_state())
    bridge.register_platform("update", _sync_adder)
    bridge.register_platform("number", _sync_adder)
    await hass.async_block_till_done()

    # Wait past 60ms release for _async_reclaim_suffixed retry loop
    for _ in range(15):
        cur = ent_reg.async_get("number.noritzcontroller_set_water_volume")
        if cur is not None and cur.platform == DOMAIN:
            break
        await asyncio.sleep(0.03)

    num_ent = ent_reg.async_get("number.noritzcontroller_set_water_volume")
    assert num_ent is not None and num_ent.platform == DOMAIN
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_2") is None
    assert ent_reg.async_get("number.noritzcontroller_set_water_volume_esphome_backup") is None
    assert ("number", "esphome", "aabbccddee99-number-set_water_volume") in ent_reg.deleted_entities

    upd_ent = ent_reg.async_get("update.noritzcontroller_firmware")
    assert upd_ent is not None and upd_ent.platform == DOMAIN
    assert ent_reg.async_get("update.noritzcontroller_firmware_2") is None
    assert ent_reg.async_get("update.noritzcontroller_firmware_esphome_backup") is None
    assert ("update", "esphome", "aabbccddee99-update-firmware") in ent_reg.deleted_entities
    bridge.close()
