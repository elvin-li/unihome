"""Tests for multi-cycle ESPHome handover without backup IDs and climate/cover/fan/lock/text/water_heater bridges."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.components.climate import HVACMode  # noqa: E402
from homeassistant.const import UnitOfTemperature  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.bridges.esphome import (  # noqa: E402
    EspHomeHaBridge,
    UniHomeEspClimate,
    UniHomeEspCover,
    UniHomeEspFan,
    UniHomeEspLock,
    UniHomeEspText,
    UniHomeEspWaterHeater,
    esphome_kind_for_info,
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


@pytest.mark.asyncio
async def test_esphome_disable_reenable_disable_cycle_preserves_history_without_backup_ids() -> None:
    """Hassbian #136 (1 & 2): disable -> enable -> disable works repeatedly with zero _esphome_backup or _2."""
    from homeassistant.helpers import entity_registry as er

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

    rename_calls: list[tuple[str, str]] = []
    orig_update = ent_reg.async_update_entity

    def spy_update(eid: str, **kw: Any):
        if kw.get("new_entity_id"):
            rename_calls.append((eid, str(kw["new_entity_id"])))
        return orig_update(eid, **kw)

    ent_reg.async_update_entity = spy_update  # type: ignore[method-assign]

    official_entry = SimpleNamespace(
        entry_id="esp_noritz_136",
        domain="esphome",
        title="Noritz Controller",
        unique_id="11:22:33:44:55:77",
        data={"host": "10.0.0.77", "port": 6053},
        disabled_by=None,
        state="loaded",
        source="user",
        _on_unload=[],
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry
    unihome_entry = SimpleNamespace(entry_id="unihome_entry_136")

    def _register_official() -> list[Any]:
        specs = [
            ("number", "11:22:33:44:55:77/0/number/Set Water Volume", "noritzcontroller_set_water_volume", "Set Water Volume"),
            ("sensor", "11:22:33:44:55:77/0/sensor/WiFi Signal Sensor", "wifi_signal_sensor", "WiFi Signal Sensor"),
            ("climate", "11:22:33:44:55:77/0/climate/Noritz Water Heater", "noritz_water_heater", "Noritz Water Heater"),
        ]
        entries = []
        for dom, uid, obj_id, orig_name in specs:
            e = ent_reg.async_get_or_create(
                dom,
                "esphome",
                uid,
                config_entry=official_entry,
                suggested_object_id=obj_id,
                original_name=orig_name,
            )
            states.active.add(e.entity_id)
            entries.append(e)
        return entries

    old_ents = _register_official()
    ent_reg.async_update_entity(old_ents[0].entity_id, name="设定水量", area_id="kitchen")
    ent_reg.async_update_entity(old_ents[2].entity_id, name="能率热水器", aliases={"热水器温控"})

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(
        node_id="noritzcontroller",
        name="noritzcontroller",
        friendly_name="Noritz Controller",
        host="10.0.0.77",
        mac="11:22:33:44:55:77",
        ha_entry_id=official_entry.entry_id,
    )
    mgr.set_specs([spec])
    mgr._nodes["noritzcontroller"].connected = True
    mgr._nodes["noritzcontroller"].device_info = {
        "name": "noritzcontroller",
        "mac_address": "11:22:33:44:55:77",
    }
    mgr._nodes["noritzcontroller"].raw_infos = {
        1: _make_info("NumberInfo", key=1, name="Set Water Volume", object_id="set_water_volume", min_value=3.0, max_value=16.0, step=1.0),
        2: _make_info("SensorInfo", key=2, name="WiFi Signal Sensor", object_id="wifi_signal_sensor", unit_of_measurement="dBm"),
        3: _make_info(
            "ClimateInfo",
            key=3,
            name="Noritz Water Heater",
            object_id="noritz_water_heater",
            supported_modes=[0, 3],
            visual_min_temperature=35.0,
            visual_max_temperature=60.0,
            visual_target_temperature_step=1.0,
        ),
    }

    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)
    active_by_eid: dict[str, Any] = {}

    def _make_adder(dom: str):
        def _add(ents: list[Any]) -> None:
            for ent in ents:
                ent.hass = hass
                if ent_reg.async_get_entity_id(dom, DOMAIN, ent.unique_id) is None:
                    hint = ent._object_id or ent._attr_name
                    cand = hint
                    n = 2
                    while ent_reg.async_get(f"{dom}.{cand}") is not None or not states.async_available(f"{dom}.{cand}"):
                        cand = f"{hint}_{n}"
                        n += 1
                    reg = ent_reg.async_get_or_create(
                        dom,
                        DOMAIN,
                        ent.unique_id,
                        config_entry=unihome_entry,
                        suggested_object_id=cand,
                        original_name=ent.name,
                    )
                    ent.entity_id = reg.entity_id
                else:
                    ent.entity_id = ent_reg.async_get_entity_id(dom, DOMAIN, ent.unique_id)
                states.active.add(ent.entity_id)
                active_by_eid[ent.entity_id] = ent
                ent.async_write_ha_state = lambda e=ent: None
                hass.async_create_task(ent.async_added_to_hass())

        return _add

    for dom in ("number", "sensor", "climate"):
        bridge.register_platform(dom, _make_adder(dom))
    await hass.async_block_till_done()

    # Cycle 1: Disable official ESPHome -> UniHome takes over exact entity IDs (including custom climate)
    official_entry.disabled_by = "user"
    official_entry.state = "not_loaded"
    for e in old_ents:
        states.async_remove(e.entity_id)
        ent_reg.async_update_entity(e.entity_id, disabled_by="config_entry")
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()

    for expected_eid in (
        "number.noritzcontroller_set_water_volume",
        "sensor.wifi_signal_sensor",
        "climate.noritz_water_heater",
    ):
        reg = ent_reg.async_get(expected_eid)
        assert reg is not None and reg.platform == DOMAIN
        assert ent_reg.async_get(f"{expected_eid}_esphome_backup") is None
        assert ent_reg.async_get(f"{expected_eid}_2") is None

    # Official entities were removed to deleted_entities, never renamed to *_esphome_backup.
    assert not any(new.endswith("_esphome_backup") or old.endswith("_esphome_backup") for old, new in rename_calls)

    # Cycle 2: Re-enable official ESPHome -> UniHome entities removed cleanly & official reclaims exact IDs
    official_entry.disabled_by = None
    official_entry.state = "loaded"
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()

    restored_ents = _register_official()
    assert [e.entity_id for e in restored_ents] == [
        "number.noritzcontroller_set_water_volume",
        "sensor.wifi_signal_sensor",
        "climate.noritz_water_heater",
    ]
    assert all(e.disabled_by is None for e in restored_ents)
    assert restored_ents[0].name == "设定水量"
    assert restored_ents[2].aliases == {"热水器温控"}
    assert "noritzcontroller" not in bridge._entities_by_node

    # Cycle 3: Disable official ESPHome a 2nd time -> UniHome MUST recreate & adopt seamlessly (not empty!)
    active_by_eid.clear()
    official_entry.disabled_by = "user"
    official_entry.state = "not_loaded"
    for e in restored_ents:
        states.async_remove(e.entity_id)
        ent_reg.async_update_entity(e.entity_id, disabled_by="config_entry")
    bridge._on_config_entry_changed("updated", official_entry)
    await hass.async_block_till_done()

    for expected_eid in (
        "number.noritzcontroller_set_water_volume",
        "sensor.wifi_signal_sensor",
        "climate.noritz_water_heater",
    ):
        reg = ent_reg.async_get(expected_eid)
        assert reg is not None and reg.platform == DOMAIN
        assert ent_reg.async_get(f"{expected_eid}_esphome_backup") is None
        assert ent_reg.async_get(f"{expected_eid}_2") is None
    assert "climate.noritz_water_heater" in active_by_eid

    # Verify live state pushed into recreated UniHomeEspClimate entity
    c_state = _make_info("ClimateState", key=3, mode=3, action=3, current_temperature=41.5, target_temperature=45.0)
    mgr._nodes["noritzcontroller"].raw_states[3] = c_state
    bridge._on_state_frame("noritzcontroller", 3, c_state)
    c_ent = active_by_eid["climate.noritz_water_heater"]
    assert isinstance(c_ent, UniHomeEspClimate)
    assert c_ent.hvac_mode == HVACMode.HEAT
    assert c_ent.native_current_temperature == 41.5
    assert c_ent.native_target_temperature == 45.0
    assert not any("_esphome_backup" in f"{old}->{new}" for old, new in rename_calls)
    bridge.close()


@pytest.mark.asyncio
async def test_esphome_climate_cover_fan_lock_text_and_water_heater_entities() -> None:
    calls: list[tuple[str, Any, dict[str, Any]]] = []

    class _FakeCli:
        def climate_command(self, key: int, **kw: Any) -> None:
            calls.append(("climate", key, kw))

        def cover_command(self, key: int, **kw: Any) -> None:
            calls.append(("cover", key, kw))

        def fan_command(self, key: int, **kw: Any) -> None:
            calls.append(("fan", key, kw))

        def lock_command(self, key: int, cmd: Any, code: str | None = None) -> None:
            calls.append(("lock", key, {"cmd": int(cmd), "code": code}))

        def text_command(self, key: int, state: str) -> None:
            calls.append(("text", key, {"state": state}))

        def water_heater_command(self, key: int, **kw: Any) -> None:
            calls.append(("water_heater", key, kw))

    mgr = EspHomeManager(persistent=False)
    spec = EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="N1", host="10.0.0.50", mac="AA:BB:CC:DD:EE:11")
    mgr.set_specs([spec])
    mgr._nodes["n1"].client = _FakeCli()
    mgr._nodes["n1"].connected = True

    c_info = _make_info(
        "ClimateInfo",
        key=10,
        name="Noritz Water Heater",
        object_id="noritzwaterheater",
        supported_modes=[0, 3, 6],
        visual_min_temperature=35.0,
        visual_max_temperature=60.0,
        visual_target_temperature_step=1.0,
        supported_fan_modes=[2, 5],
        supported_custom_fan_modes=["Turbo"],
        supported_swing_modes=[0, 1],
        supported_presets=[0, 5],
        supported_custom_presets=["Bath"],
        supports_target_humidity=True,
        visual_min_humidity=30.0,
        visual_max_humidity=80.0,
    )
    assert esphome_kind_for_info(c_info) == ("climate", "climate")
    assert esphome_kind_for_info(_make_info("CoverInfo")) == ("cover", "cover")
    assert esphome_kind_for_info(_make_info("FanInfo")) == ("fan", "fan")
    assert esphome_kind_for_info(_make_info("LockInfo")) == ("lock", "lock")
    assert esphome_kind_for_info(_make_info("TextInfo")) == ("text", "text")
    assert esphome_kind_for_info(_make_info("WaterHeaterInfo")) == ("water_heater", "water_heater")

    bridge = SimpleNamespace(
        manager=mgr,
        build_device_info=lambda nid, m: {"name": nid, "mac": m},
        is_node_connected=lambda _nid: True,
    )

    c_ent = UniHomeEspClimate(bridge, "n1", "AA:BB:CC:DD:EE:11", c_info, "climate")
    assert c_ent.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert c_ent.min_temp == 35.0 and c_ent.max_temp == 60.0
    assert c_ent.hvac_modes == [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
    mgr._nodes["n1"].raw_states[10] = _make_info(
        "ClimateState",
        key=10,
        mode=3,
        action=3,
        current_temperature=float("nan"),
        target_temperature=46.0,
        fan_mode=5,
        swing_mode=1,
        preset=5,
        custom_preset="",
        custom_fan_mode="",
        current_humidity=55.0,
        target_humidity=60.0,
    )
    assert c_ent.native_current_temperature is None
    assert c_ent.native_target_temperature == 46.0
    assert c_ent.fan_mode == "high"
    assert c_ent.swing_mode == "both"
    assert c_ent.preset_mode == "eco"
    await c_ent.async_set_temperature(temperature=48.0, hvac_mode=HVACMode.HEAT)
    await c_ent.async_set_fan_mode("Turbo")
    await c_ent.async_set_preset_mode("eco")
    await c_ent.async_turn_off()
    assert calls[0][0] == "climate" and calls[0][2]["target_temperature"] == 48.0 and int(calls[0][2]["mode"]) == 3
    assert calls[1] == ("climate", 10, {"custom_fan_mode": "Turbo"})
    assert calls[2][0] == "climate" and int(calls[2][2]["preset"]) == 5
    assert calls[3][0] == "climate" and int(calls[3][2]["mode"]) == 0

    cov = UniHomeEspCover(bridge, "n1", "AA:BB:CC:DD:EE:11", _make_info("CoverInfo", key=11, name="Blind", supports_position=True), "cover")
    mgr._nodes["n1"].raw_states[11] = _make_info("CoverState", key=11, position=0.5, tilt=0.25, current_operation=1)
    assert cov.current_cover_position == 50 and cov.current_cover_tilt_position == 25 and cov.is_opening is True
    await cov.async_set_cover_position(position=80)
    await cov.async_stop_cover()
    assert calls[4] == ("cover", 11, {"position": 0.8})
    assert calls[5] == ("cover", 11, {"stop": True})

    fan = UniHomeEspFan(bridge, "n1", "AA:BB:CC:DD:EE:11", _make_info("FanInfo", key=12, name="Fan", supports_speed=True, supported_speed_count=4), "fan")
    mgr._nodes["n1"].raw_states[12] = _make_info("FanState", key=12, state=True, speed_level=2, oscillating=True, direction=0)
    assert fan.is_on is True and fan.percentage == 50 and fan.oscillating is True and fan.current_direction == "forward"
    await fan.async_set_percentage(75)
    assert calls[6] == ("fan", 12, {"state": True, "speed_level": 3})

    lck = UniHomeEspLock(bridge, "n1", "AA:BB:CC:DD:EE:11", _make_info("LockInfo", key=13, name="Door", supports_open=True), "lock")
    mgr._nodes["n1"].raw_states[13] = _make_info("LockEntityState", key=13, state=1)
    assert lck.is_locked is True
    await lck.async_unlock(code="1234")
    assert calls[7] == ("lock", 13, {"cmd": 0, "code": "1234"})

    txt = UniHomeEspText(bridge, "n1", "AA:BB:CC:DD:EE:11", _make_info("TextInfo", key=14, name="Label", min_length=1, max_length=10, mode=0), "text")
    mgr._nodes["n1"].raw_states[14] = _make_info("TextState", key=14, state="hello")
    assert txt.native_value == "hello"
    await txt.async_set_value("world!")
    assert calls[8] == ("text", 14, {"state": "world!"})

    wh = UniHomeEspWaterHeater(bridge, "n1", "AA:BB:CC:DD:EE:11", _make_info("WaterHeaterInfo", key=15, name="Tank", supported_modes=[0, 1]), "water_heater")
    mgr._nodes["n1"].raw_states[15] = _make_info("WaterHeaterState", key=15, current_temperature=42.0, target_temperature=50.0, mode=1)
    assert wh.native_current_temperature == 42.0 and wh.current_operation == "eco"
    await wh.async_set_temperature(temperature=52.0)
    assert calls[9] == ("water_heater", 15, {"target_temperature": 52.0})
    await asyncio.sleep(0)
