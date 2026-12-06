"""Regression tests for Hassbian #140 ESPHome tombstone rebind and legacy HA temperature attrs."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.const import UnitOfTemperature  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.unihome.bridges import esphome as eb  # noqa: E402
from custom_components.unihome._platform_helpers import (  # noqa: E402
    alias_legacy_temperature_props,
    set_temperature_unit,
)
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.entity import UniHomeEntity  # noqa: E402
from custom_components.unihome.bridges.esphome import (  # noqa: E402
    EspHomeHaBridge,
    UniHomeEspClimate,
    UniHomeEspSensor,
    UniHomeEspWaterHeater,
    _purge_stale_tombstone,
    _rebind_entity_id_clean,
)
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402


class _FakeStates:
    def __init__(self) -> None:
        self.active: set[str] = set()

    def async_available(self, eid: str) -> bool:
        return eid not in self.active

    def async_remove(self, eid: str) -> None:
        self.active.discard(eid)


def _make_info(cls_name: str, **attrs: Any) -> Any:
    cls = type(cls_name, (), {})
    obj = cls()
    for k, v in attrs.items():
        setattr(obj, k, v)
    return obj


def _spy_renames(ent_reg: er.EntityRegistry) -> list[tuple[str, str]]:
    renames: list[tuple[str, str]] = []
    orig_update = ent_reg.async_update_entity

    def _wrapped(eid: str, **kw: Any) -> Any:
        if kw.get("new_entity_id"):
            renames.append((eid, str(kw["new_entity_id"])))
        return orig_update(eid, **kw)

    ent_reg.async_update_entity = _wrapped  # type: ignore[method-assign]
    return renames


@pytest.mark.asyncio
async def test_hassbian_140_1_repeated_cycles_purge_suffix_tombstones_without_renames() -> None:
    """Repeated enable/disable cycles restore exact IDs without ``..._2`` Recorder rename events."""
    hass = HomeAssistant()
    entries_map: dict[str, Any] = {}
    hass.config_entries = SimpleNamespace(
        entries=entries_map,
        async_entries=lambda dom=None: [e for e in entries_map.values() if dom is None or e.domain == dom],
        async_get_entry=lambda eid: entries_map.get(eid),
    )
    ent_reg = er.async_get(hass)
    states = _FakeStates()
    hass.states = states
    rename_calls = _spy_renames(ent_reg)

    mac = "AA:BB:CC:DD:EE:40"
    official_entry = SimpleNamespace(
        entry_id="esp_pm_140",
        domain="esphome",
        title="Power Meter",
        unique_id=mac,
        data={"host": "10.0.0.40", "port": 6053},
        disabled_by=None,
        state="loaded",
        source="user",
        _on_unload=[],
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    unihome_entry = SimpleNamespace(entry_id="unihome_entry_140")

    off_uid = f"{mac}/0/button/Meter Reset"
    uni_uid = f"esphome:{mac}:button:Meter Reset"
    off_ent = ent_reg.async_get_or_create(
        "button",
        "esphome",
        off_uid,
        config_entry=official_entry,
        suggested_object_id="power_meter_meter_reset",
        original_name="Meter Reset",
    )
    ent_reg.async_update_entity(off_ent.entity_id, name="电表清零", area_id="utility")
    states.active.add(off_ent.entity_id)

    # Seed a stale ..._2 tombstone in deleted_entities for the UniHome entity.
    stale_uni = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        uni_uid,
        config_entry=unihome_entry,
        suggested_object_id="power_meter_meter_reset_2",
        original_name="Meter Reset",
    )
    assert stale_uni.entity_id == "button.power_meter_meter_reset_2"
    ent_reg.async_remove(stale_uni.entity_id)
    assert ent_reg.deleted_entities[("button", DOMAIN, uni_uid)].entity_id == "button.power_meter_meter_reset_2"

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="power_meter",
        name="power_meter",
        friendly_name="Power Meter",
        host="10.0.0.40",
        mac=mac,
        ha_entry_id=official_entry.entry_id,
    )
    mgr.set_specs([spec])
    mgr._nodes["power_meter"].connected = True
    mgr._nodes["power_meter"].device_info = {"name": "power_meter", "mac_address": mac}
    mgr._nodes["power_meter"].raw_infos = {
        1: _make_info("ButtonInfo", key=1, name="Meter Reset", object_id="meter_reset"),
    }

    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)

    def _add_buttons(ents: list[Any]) -> None:
        for ent in ents:
            ent.hass = hass
            existing = ent_reg.async_get_entity_id("button", DOMAIN, ent.unique_id)
            if existing is None:
                reg = ent_reg.async_get_or_create(
                    "button",
                    DOMAIN,
                    ent.unique_id,
                    config_entry=unihome_entry,
                    suggested_object_id=ent._object_id or ent._attr_name,
                    original_name=ent.name,
                )
                ent.entity_id = reg.entity_id
            else:
                ent.entity_id = existing
            states.active.add(ent.entity_id)
            ent.async_write_ha_state = lambda: None
            hass.async_create_task(ent.async_added_to_hass())

    bridge.register_platform("button", _add_buttons)
    await hass.async_block_till_done()

    # Cycle 1: Disable official ESPHome -> UniHome adopts exact base ID with zero renames.
    official_entry.disabled_by = "user"
    official_entry.state = "not_loaded"
    states.async_remove("button.power_meter_meter_reset")
    ent_reg.async_update_entity("button.power_meter_meter_reset", disabled_by="config_entry")
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()

    reg = ent_reg.async_get("button.power_meter_meter_reset")
    assert reg is not None and reg.platform == DOMAIN
    assert reg.name == "电表清零"
    assert reg.area_id == "utility"
    assert ent_reg.async_get("button.power_meter_meter_reset_2") is None
    assert rename_calls == []

    # Cycle 2: Re-enable official ESPHome, then simulate a residual _2 UniHome entry cleanup.
    official_entry.disabled_by = None
    official_entry.state = "loaded"
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()
    assert ent_reg.async_get("button.power_meter_meter_reset") is None

    # Re-create official entity for Cycle 2 active state before creating a colliding _2 UniHome entry.
    off_restored = ent_reg.async_get_or_create(
        "button",
        "esphome",
        off_uid,
        config_entry=official_entry,
        suggested_object_id="power_meter_meter_reset",
        original_name="Meter Reset",
    )
    assert off_restored.entity_id == "button.power_meter_meter_reset"
    states.active.add(off_restored.entity_id)

    # Create a _2 UniHome entry and run _cleanup_stale_duplicate_entities; tombstone must be purged.
    dup_uni = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        uni_uid,
        config_entry=unihome_entry,
        suggested_object_id="power_meter_meter_reset_2",
        original_name="Meter Reset",
    )
    assert dup_uni.entity_id == "button.power_meter_meter_reset_2"
    bridge._cleaned_dup_nodes.clear()
    removed = bridge._cleanup_stale_duplicate_entities("power_meter", spec)
    assert removed == 1
    assert ("button", DOMAIN, uni_uid) not in ent_reg.deleted_entities

    # Cycle 3: Disable official ESPHome again -> still zero rename events.
    official_entry.disabled_by = "user"
    official_entry.state = "not_loaded"
    states.async_remove("button.power_meter_meter_reset")
    ent_reg.async_update_entity("button.power_meter_meter_reset", disabled_by="config_entry")
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()

    reg2 = ent_reg.async_get("button.power_meter_meter_reset")
    assert reg2 is not None and reg2.platform == DOMAIN
    assert ent_reg.async_get("button.power_meter_meter_reset_2") is None
    assert rename_calls == []
    bridge.close()


@pytest.mark.asyncio
async def test_hassbian_140_1_rebind_helper_and_adopt_cand_none_tombstone_purge() -> None:
    """``_rebind_entity_id_clean`` and cand-None adoption purge stale ``..._2`` tombstones without renames."""
    hass = HomeAssistant()
    ent_reg = er.async_get(hass)
    rename_calls = _spy_renames(ent_reg)
    unihome_entry = SimpleNamespace(entry_id="unihome_140_helper")
    hass.config_entries = SimpleNamespace(
        async_get_entry=lambda eid: unihome_entry if eid == unihome_entry.entry_id else None
    )

    uid = "esphome:11:22:33:44:55:66:button:Meter Reset"
    cur = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        uid,
        config_entry=unihome_entry,
        suggested_object_id="power_meter_meter_reset_2",
        original_name="Meter Reset",
    )
    ent_reg.async_update_entity(cur.entity_id, icon="mdi:restart", aliases={"清零"})

    meta_src = SimpleNamespace(name="清零按钮", area_id="garage", icon=None, aliases=set(), labels={"power"})
    ok, bound = _rebind_entity_id_clean(
        hass,
        ent_reg,
        ent_reg.async_update_entity,
        "button",
        uid,
        "button.power_meter_meter_reset_2",
        "button.power_meter_meter_reset",
        entry=unihome_entry,
        original_name="Meter Reset",
        is_live=False,
        meta_sources=(meta_src,),
    )
    assert ok is True
    assert bound.entity_id == "button.power_meter_meter_reset"
    assert bound.name == "清零按钮"
    assert bound.area_id == "garage"
    assert bound.icon == "mdi:restart"
    assert bound.aliases == {"清零"}
    assert bound.labels == {"power"}
    assert rename_calls == []

    # When cand is None and existing_eid is None, _adopt_disabled_official_esphome_entities purges ..._2 tombstone.
    uid2 = "esphome:11:22:33:44:55:66:button:Other Action"
    other = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        uid2,
        config_entry=unihome_entry,
        suggested_object_id="power_meter_other_action_2",
        original_name="Other Action",
    )
    ent_reg.async_remove(other.entity_id)
    assert ("button", DOMAIN, uid2) in ent_reg.deleted_entities

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="pm", name="pm", friendly_name="Power Meter", host="10.0.0.41", mac="11:22:33:44:55:66"
    )
    mgr.set_specs([spec])
    bridge = EspHomeHaBridge(SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry))
    info2 = _make_info("ButtonInfo", key=2, name="Other Action", object_id="other_action")
    bridge._adopt_disabled_official_esphome_entities(
        "pm", "11:22:33:44:55:66", spec, [("button", "button", info2, None)]
    )
    assert ("button", DOMAIN, uid2) not in ent_reg.deleted_entities
    assert _purge_stale_tombstone(ent_reg, "button", uid2) is None
    bridge.close()


def test_hassbian_140_2_legacy_and_modern_temperature_unit_and_props(monkeypatch: pytest.MonkeyPatch) -> None:
    """Legacy HA (<2026.12) and modern HA both expose temperature_unit and legacy temp properties."""

    class _LegacyClimateBase:
        """Simulates HA <2026.12 ClimateEntity without native_* attrs."""

        _attr_temperature_unit: Any = None

        @property
        def temperature_unit(self) -> Any:
            return self._attr_temperature_unit

    class _LegacyWaterHeaterBase:
        """Simulates HA <2026.12 WaterHeaterEntity without native_* attrs."""

        _attr_temperature_unit: Any = None

        @property
        def temperature_unit(self) -> Any:
            return self._attr_temperature_unit

    class _ModernClimateBase:
        _attr_native_temperature_unit: Any = None

        @property
        def native_temperature_unit(self) -> Any:
            return self._attr_native_temperature_unit

        @property
        def native_current_temperature(self) -> float | None:
            return None

    class _SampleLegacyClimate(_LegacyClimateBase):
        @property
        def native_current_temperature(self) -> float | None:
            return 22.5

        @property
        def native_target_temperature(self) -> float | None:
            return 24.0

        @property
        def native_target_temperature_low(self) -> float | None:
            return 20.0

        @property
        def native_target_temperature_high(self) -> float | None:
            return 26.0

    alias_legacy_temperature_props(_SampleLegacyClimate, _LegacyClimateBase)
    leg_c = _SampleLegacyClimate()
    set_temperature_unit(leg_c, _LegacyClimateBase, UnitOfTemperature.FAHRENHEIT)
    assert leg_c.temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert not hasattr(leg_c, "_attr_native_temperature_unit")
    assert leg_c.current_temperature == 22.5
    assert leg_c.target_temperature == 24.0
    assert leg_c.target_temperature_low == 20.0
    assert leg_c.target_temperature_high == 26.0

    class _SampleLegacyWaterHeater(_LegacyWaterHeaterBase):
        @property
        def native_current_temperature(self) -> float | None:
            return 41.0

        @property
        def native_target_temperature(self) -> float | None:
            return 45.0

    alias_legacy_temperature_props(_SampleLegacyWaterHeater, _LegacyWaterHeaterBase)
    leg_wh = _SampleLegacyWaterHeater()
    set_temperature_unit(leg_wh, _LegacyWaterHeaterBase, UnitOfTemperature.CELSIUS)
    assert leg_wh.temperature_unit == UnitOfTemperature.CELSIUS
    assert not hasattr(leg_wh, "_attr_native_temperature_unit")
    assert leg_wh.current_temperature == 41.0
    assert leg_wh.target_temperature == 45.0

    # Modern base class populates _attr_native_temperature_unit and leaves legacy aliases unbound.
    class _SampleModernClimate(_ModernClimateBase):
        @property
        def native_target_temperature(self) -> float | None:
            return 25.0

        @property
        def native_target_temperature_low(self) -> float | None:
            return 21.0

        @property
        def native_target_temperature_high(self) -> float | None:
            return 27.0

    alias_legacy_temperature_props(_SampleModernClimate, _ModernClimateBase)
    mod_c = _SampleModernClimate()
    set_temperature_unit(mod_c, _ModernClimateBase, UnitOfTemperature.CELSIUS)
    assert mod_c.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert not hasattr(mod_c, "_attr_temperature_unit")
    assert not hasattr(_SampleModernClimate, "target_temperature_low")

    # UniHomeEntity.init_temperature_range delegates to set_temperature_unit cleanly.
    dummy_ent = SimpleNamespace(desc_opts={"temp_range": (16, 30, 0.5)})
    UniHomeEntity.init_temperature_range(
        dummy_ent, _LegacyClimateBase, SimpleNamespace(unit="°F"), with_step=True
    )
    assert dummy_ent._attr_temperature_unit == UnitOfTemperature.FAHRENHEIT
    assert dummy_ent._attr_min_temp == 16.0 and dummy_ent._attr_max_temp == 30.0

    # Real UniHomeEspClimate and UniHomeEspWaterHeater under monkeypatched legacy base classes.
    mgr = EspHomeManager(persistent=False)
    mgr.set_specs([EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="N1", host="10.0.0.51", mac="AA:BB:CC:DD:EE:51")])
    mgr._nodes["n1"].connected = True
    mgr._nodes["n1"].raw_states[1] = _make_info(
        "ClimateState",
        key=1,
        mode=3,
        current_temperature=23.0,
        target_temperature=25.0,
        target_temperature_low=21.0,
        target_temperature_high=27.0,
    )
    mgr._nodes["n1"].raw_states[2] = _make_info(
        "WaterHeaterState", key=2, current_temperature=43.0, target_temperature=48.0, mode=1
    )
    fake_bridge = SimpleNamespace(
        manager=mgr,
        build_device_info=lambda nid, m: {"name": nid, "mac": m},
        is_node_connected=lambda _nid: True,
    )

    monkeypatch.setattr(eb, "ClimateEntity", _LegacyClimateBase)
    monkeypatch.setattr(eb, "WaterHeaterEntity", _LegacyWaterHeaterBase)

    c_ent = UniHomeEspClimate(
        fake_bridge,
        "n1",
        "AA:BB:CC:DD:EE:51",
        _make_info("ClimateInfo", key=1, name="AC", supports_two_point_target_temperature=True),
        "climate",
    )
    assert c_ent._attr_temperature_unit == UnitOfTemperature.CELSIUS
    assert "_attr_native_temperature_unit" not in c_ent.__dict__

    wh_ent = UniHomeEspWaterHeater(
        fake_bridge,
        "n1",
        "AA:BB:CC:DD:EE:51",
        _make_info("WaterHeaterInfo", key=2, name="Tank"),
        "water_heater",
    )
    assert wh_ent._attr_temperature_unit == UnitOfTemperature.CELSIUS
    assert "_attr_native_temperature_unit" not in wh_ent.__dict__

    # Dead write-only attributes are absent on ESPHome entity instances.
    s_ent = UniHomeEspSensor(
        fake_bridge,
        "n1",
        "AA:BB:CC:DD:EE:51",
        _make_info("SensorInfo", key=3, name="Power", unit_of_measurement="W"),
        "sensor",
    )
    assert not hasattr(s_ent, "_esp_kind")
    assert not hasattr(s_ent, "_is_text")
