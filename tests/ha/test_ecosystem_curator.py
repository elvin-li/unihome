"""Comprehensive tests for Multi-Ecosystem Smart Curator & Room Mapping."""

from __future__ import annotations



import copy
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.bridges.esphome import UniHomeEspLight, UniHomeEspSwitch  # noqa: E402
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.ecosystems.bridges import async_bridge_overview  # noqa: E402
from custom_components.unihome.ecosystems.curator import (  # noqa: E402
    async_curate_apply,
    async_curate_plan,
    async_curate_rollback,
    async_get_room_mapping,
    async_set_room_mapping,
    detect_three_way_overlaps,
)
from custom_components.unihome.switch import UniHomeG2hIrSwitch  # noqa: E402
from homeassistant.components import switch as ha_switch  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.const import EntityCategory  # noqa: E402
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er  # noqa: E402
from unihome.core.entities import Platform, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.platforms.haier.profiles import LHPA200_PROFILE, profile_spec_doc  # noqa: E402
from unihome.platforms.matter_bridge import EntitySnapshot, map_entity_to_matter  # noqa: E402
class _MemStates:
    def __init__(self) -> None:
        self._items: dict[str, Any] = {}

    def set(self, entity_id: str, state: str = "on", **attrs: Any) -> None:
        self._items[entity_id] = SimpleNamespace(
            entity_id=entity_id,
            domain=entity_id.split(".", 1)[0],
            state=state,
            attributes=dict(attrs),
        )

    def get(self, entity_id: str) -> Any:
        return self._items.get(entity_id)

    def async_all(self, domain: str | None = None) -> list[Any]:
        return [
            s
            for s in self._items.values()
            if domain is None or s.entity_id.split(".", 1)[0] == domain
        ]
def _install_fake_exposed(hass: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, dict[str, Any]]]:
    store: dict[str, dict[str, dict[str, Any]]] = {}
    data_key = "homeassistant.exposed_entities"
    hass.data[data_key] = store

    def _async_expose_entity(_hass: Any, assistant: str, entity_id: str, should_expose: bool) -> None:
        store.setdefault(assistant, {})[entity_id] = {"should_expose": bool(should_expose)}

    def _async_should_expose(_hass: Any, assistant: str, entity_id: str) -> bool:
        return bool((store.get(assistant) or {}).get(entity_id, {}).get("should_expose", False))

    def _async_get_assistant_settings(_hass: Any, assistant: str) -> dict[str, dict[str, Any]]:
        return dict(store.get(assistant) or {})

    mod = ModuleType("homeassistant.components.homeassistant.exposed_entities")
    mod.DATA_EXPOSED_ENTITIES = data_key  # type: ignore[attr-defined]
    mod.async_expose_entity = _async_expose_entity  # type: ignore[attr-defined]
    mod.async_should_expose = _async_should_expose  # type: ignore[attr-defined]
    mod.async_get_assistant_settings = _async_get_assistant_settings  # type: ignore[attr-defined]

    ha_pkg = sys.modules.get("homeassistant.components.homeassistant")
    if ha_pkg is None:
        ha_pkg = ModuleType("homeassistant.components.homeassistant")
        monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", ha_pkg)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant.exposed_entities", mod)
    monkeypatch.setattr(ha_pkg, "exposed_entities", mod, raising=False)
    return store
# ---------------------------------------------------------------------------
# Suite 1: Layer 1 entity classification & SwitchDeviceClass.OUTLET
# ---------------------------------------------------------------------------


def test_layer1_entity_classifications_and_outlets(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Plug with device:outlet + service:switch gets device_class == "outlet"
    zimi_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:2:0000C816",
        "description": "Smart Wall Outlet",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:zimi-zncz01:1:0000C816",
                "description": "Switch",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:zimi-zncz01:1:0000C816",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            }
        ],
    })
    zimi_ents = build_entities(zimi_spec, customizes=False)
    sw = next(e for e in zimi_ents if e.platform is Platform.SWITCH)
    assert sw.device_class == "outlet"
    assert sw.options["device_class"] == "outlet"

    # 2. Floor lamp delay/focus & purifier holiday-mode & occupancy sensor light -> config
    lamp_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:light:0000A001:xiaomi-lamp34:1",
        "description": "Floor Lamp",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:light:00007802:xiaomi-lamp34:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006", "format": "bool", "access": ["read", "write"]},
                    {"iid": 13, "type": "urn:miot-spec-v2:property:sleep-aid-mode:0000010B", "format": "bool", "access": ["read", "write"]},
                    {"iid": 14, "type": "urn:miot-spec-v2:property:wake-up-mode:00000107", "format": "bool", "access": ["read", "write"]},
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:delay:000078BB:xiaomi-lamp34:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:delay:0000014F", "format": "bool", "access": ["read", "write"]},
                ],
            },
            {
                "iid": 7,
                "type": "urn:miot-spec-v2:service:focus-mode:000078EE:xiaomi-lamp34:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006", "format": "bool", "access": ["read", "write"]},
                ],
            },
        ],
    })
    lamp_by_key = {e.key: e for e in build_entities(lamp_spec, customizes=False)}
    assert lamp_by_key["switch_2_13"].options.get("entity_category") == "config"
    assert lamp_by_key["switch_2_14"].options.get("entity_category") == "config"
    assert lamp_by_key["switch_3_1"].options.get("entity_category") == "config"
    assert lamp_by_key["switch_7_1"].options.get("entity_category") == "config"

    occ_spec = parse_spec({
        "type": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-es2:1",
        "description": "Linp Sensor",
        "services": [
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:light:00007802:linp-es2:1",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006", "format": "bool", "access": ["read", "write"]},
                ],
            }
        ],
    })
    occ_ents = build_entities(occ_spec, customizes=False)
    assert occ_ents[0].options.get("entity_category") == "config"

    # 3. Haier LHPA200 auxiliary switches retain config via SpecProperty.entity_category
    haier_spec = parse_spec(profile_spec_doc(LHPA200_PROFILE))
    haier_ents = {e.name: e for e in build_entities(haier_spec, customizes=False)}
    for aux_name in ("双源速热", "锁定禁止双源速热", "预约1启停", "预约1循环", "预约2启停", "预约2循环"):
        matched = [e for k, e in haier_ents.items() if aux_name in k]
        assert matched and matched[0].options.get("entity_category") == "config", aux_name

    # 4. G2H IR LED switch is EntityCategory.CONFIG
    assert UniHomeG2hIrSwitch._attr_entity_category == EntityCategory.CONFIG

    # 5. ESPHome switch & light Layer 1 rules
    monkeypatch.setattr(ha_switch, "SwitchDeviceClass", SimpleNamespace(OUTLET="outlet"), raising=False)
    fake_mgr = SimpleNamespace(
        _nodes={
            "plug-node": SimpleNamespace(device_info={"name": "冰箱洗碗机插线板", "model": "esp12e"}),
            "daikin-node": SimpleNamespace(device_info={"name": "大金空气检测仪", "model": "nodemcu-32s"}),
        }
    )
    fake_bridge = SimpleNamespace(manager=fake_mgr)
    main_sw = UniHomeEspSwitch(
        fake_bridge,
        "plug-node",
        "DC:4F:22:26:ED:C9",
        SimpleNamespace(key=1, name="冰箱洗碗机总电源", object_id="a1_kai_guan"),
        "switch",
    )
    lock_sw = UniHomeEspSwitch(
        fake_bridge,
        "plug-node",
        "DC:4F:22:26:ED:C9",
        SimpleNamespace(key=2, name="A5.按键锁", object_id="a5_an_jian_suo"),
        "switch",
    )
    aq_led = UniHomeEspSwitch(
        fake_bridge,
        "daikin-node",
        "EC:62:60:FF:E2:40",
        SimpleNamespace(key=3, name="LED 空气质量指示灯", object_id="led"),
        "switch",
    )
    ind_light = UniHomeEspLight(
        fake_bridge,
        "plug-node",
        "DC:4F:22:26:ED:C9",
        SimpleNamespace(key=4, name="L1.白色指示灯", object_id="l1"),
        "light",
    )
    assert main_sw.device_class == "outlet"
    assert main_sw.entity_category is None
    assert lock_sw.entity_category == EntityCategory.CONFIG
    assert aq_led.entity_category == EntityCategory.CONFIG
    assert ind_light.entity_category == EntityCategory.CONFIG
# ---------------------------------------------------------------------------
# Suite 2 & 3: Clustering, Primary Election, Penetration Guards & Policies
# ---------------------------------------------------------------------------


async def test_curator_clustering_dedup_guards_and_light_groups(hass: Any, harness: Any) -> None:
    area_reg = ar.async_get(hass)
    a_kit = area_reg.async_get_or_create("厨房")
    a_bal = area_reg.async_get_or_create("阳台")
    a_bed = area_reg.async_get_or_create("主卧")
    a_din = area_reg.async_get_or_create("餐厅")
    a_bath = area_reg.async_get_or_create("次卫生间")

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # Light group config entry for 主卧廊灯 -> switch wrapped by switch_as_x
    uh_entry = await harness.setup(options={
        "light_groups": {
            "lg_hall": {
                "name": "主卧廊灯",
                "room": "主卧",
                "entities": ["switch.hall_raw_1"],
                "member_dids": ["1001"],
            }
        }
    })
    sax_entry = ConfigEntry(
        domain="switch_as_x",
        title="主卧廊灯1",
        data={},
        options={"entity_id": "switch.hall_raw_1", "target_domain": "light"},
    )
    hass.config_entries.entries[sax_entry.entry_id] = sax_entry

    # ESPHome power strip: 1 critical main power switch + 3 indicator lights + 1 button lock
    d_strip = dev_reg.async_get_or_create(
        identifiers={(DOMAIN, "esphome:DC:4F:22:26:ED:C9")},
        name="冰箱洗碗机插线板",
        model="esp12e",
        manufacturer="Espressif",
    )
    dev_reg.async_update_device(d_strip.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "strip_a1", suggested_object_id="kit_fridge_strip_a1", device_id=d_strip.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "strip_a5", suggested_object_id="kit_strip_a5_lock", device_id=d_strip.id)
    ent_reg.async_get_or_create("light", DOMAIN, "strip_l1", suggested_object_id="kit_strip_l1_led", device_id=d_strip.id)
    ent_reg.async_get_or_create("light", DOMAIN, "strip_l2", suggested_object_id="kit_strip_l2_led", device_id=d_strip.id)

    # Normal wall plug in kitchen (non-critical)
    d_plug = dev_reg.async_get_or_create(identifiers={(DOMAIN, "1045")}, name="厨房炖锅插座", model="zimi.plug.zncz01")
    dev_reg.async_update_device(d_plug.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "kit_pot_plug", suggested_object_id="kit_pot_plug", device_id=d_plug.id)

    # Haier water heater + 4 auxiliary switches
    d_wh = dev_reg.async_get_or_create(identifiers={(DOMAIN, "haier:04E2")}, name="热水器", model="LHPA200-1.0HU1", manufacturer="Haier")
    dev_reg.async_update_device(d_wh.id, area_id=a_bal.id)
    ent_reg.async_get_or_create("water_heater", DOMAIN, "wh_main", suggested_object_id="re_shui", device_id=d_wh.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "wh_dual", suggested_object_id="re_shui_dual_heat", device_id=d_wh.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "wh_lock", suggested_object_id="re_shui_lock_dual", device_id=d_wh.id)

    # Same-platform, same-model devices in same area (热水循环泵 vs 阳台灯) MUST NOT merge!
    d_pump = dev_reg.async_get_or_create(identifiers={(DOMAIN, "pump99")}, name="热水循环泵", model="lemesh.switch.sw0a02", manufacturer="Xiaomi")
    dev_reg.async_update_device(d_pump.id, area_id=a_bal.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "pump_sw", suggested_object_id="bal_water_pump", device_id=d_pump.id)
    d_bal_light = dev_reg.async_get_or_create(identifiers={(DOMAIN, "blight88")}, name="主阳台灯", model="lemesh.switch.sw0a02", manufacturer="Xiaomi")
    dev_reg.async_update_device(d_bal_light.id, area_id=a_bal.id)
    ent_reg.async_get_or_create("light", DOMAIN, "bal_light", suggested_object_id="bal_light", device_id=d_bal_light.id)

    # Cross-integration Bosch dishwasher: home_connect + unihome
    d_bosch_hc = dev_reg.async_get_or_create(identifiers={("home_connect", "294050535841001629")}, name="洗碗机", model="SJS4HMB99C", manufacturer="Bosch")
    dev_reg.async_update_device(d_bosch_hc.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", "home_connect", "hc_pow", suggested_object_id="bosch_hc_power", device_id=d_bosch_hc.id)
    ent_reg.async_get_or_create("switch", "home_connect", "hc_hyg", suggested_object_id="bosch_hc_hygiene", device_id=d_bosch_hc.id)

    d_bosch_uh = dev_reg.async_get_or_create(identifiers={(DOMAIN, "homeconnect:294050535841001629")}, name="洗碗机", model="bosch.dishwasher.sjs4hmb99c", manufacturer="Bosch")
    dev_reg.async_update_device(d_bosch_uh.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "uh_pow", suggested_object_id="bosch_uh_power", device_id=d_bosch_uh.id)

    # Occupancy fake light + Daikin LED switch + Camera
    d_occ = dev_reg.async_get_or_create(identifiers={(DOMAIN, "occ1")}, name="次卫存在传感器", model="linp.sensor_occupy.es2")
    dev_reg.async_update_device(d_occ.id, area_id=a_bath.id)
    ent_reg.async_get_or_create("light", DOMAIN, "occ_fake", suggested_object_id="bath_occ_fake_light", device_id=d_occ.id)

    d_daikin = dev_reg.async_get_or_create(identifiers={(DOMAIN, "esphome:EC:62")}, name="大金空气检测仪", model="nodemcu-32s")
    dev_reg.async_update_device(d_daikin.id, area_id=a_din.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "daikin_led", suggested_object_id="daikin_led_indicator", device_id=d_daikin.id)

    d_cam = dev_reg.async_get_or_create(identifiers={(DOMAIN, "cam1")}, name="客厅摄像头", model="lumi.camera.gwagl02")
    ent_reg.async_get_or_create("camera", DOMAIN, "cam1", suggested_object_id="lr_camera", device_id=d_cam.id)

    # Switch_as_x light + underlying switch + light group
    d_hall1 = dev_reg.async_get_or_create(identifiers={(DOMAIN, "1001")}, name="主卧廊灯1", model="lemesh.switch.sw0a02")
    dev_reg.async_update_device(d_hall1.id, area_id=a_bed.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "hall_raw_1", suggested_object_id="hall_raw_1", device_id=d_hall1.id)
    ent_reg.async_get_or_create("light", "switch_as_x", "sax_hall_1", suggested_object_id="hall_sax_1", config_entry=sax_entry)
    ent_reg.async_get_or_create("light", DOMAIN, "unihome_lg_lg_hall", suggested_object_id="master_hall_group")

    # Disabled / hidden / config / diagnostic entities + Lock + Dehumidifier + Companion sensors
    d_lock = dev_reg.async_get_or_create(identifiers={(DOMAIN, "lock1")}, name="入户门锁")
    ent_reg.async_get_or_create("lock", DOMAIN, "front_lock", suggested_object_id="front_lock", device_id=d_lock.id)
    ent_reg.async_get_or_create("light", DOMAIN, "dis_l", suggested_object_id="disabled_light", disabled_by=er.RegistryEntryDisabler.USER)
    ent_reg.async_get_or_create("light", DOMAIN, "hid_l", suggested_object_id="hidden_light", hidden_by=er.RegistryEntryHider.USER)
    ent_reg.async_get_or_create("switch", DOMAIN, "cfg_s", suggested_object_id="cfg_switch", entity_category=EntityCategory.CONFIG)
    ent_reg.async_get_or_create("sensor", DOMAIN, "diag_s", suggested_object_id="diag_temp", original_device_class="temperature", entity_category=EntityCategory.DIAGNOSTIC)

    d_dehum = dev_reg.async_get_or_create(identifiers={(DOMAIN, "deh1")}, name="除湿机")
    dev_reg.async_update_device(d_dehum.id, area_id=a_bed.id)
    ent_reg.async_get_or_create("humidifier", DOMAIN, "deh1", suggested_object_id="bed_dehum", device_id=d_dehum.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "deh1_hum", suggested_object_id="bed_dehum_hum", device_id=d_dehum.id, original_device_class="humidity")

    states = _MemStates()
    for eid, fname in (
        ("switch.kit_fridge_strip_a1", "冰箱洗碗机总电源"),
        ("switch.kit_strip_a5_lock", "A5.按键锁"),
        ("light.kit_strip_l1_led", "L1.白色指示灯"),
        ("light.kit_strip_l2_led", "L2.蓝色指示灯"),
        ("switch.kit_pot_plug", "厨房炖锅插座"),
        ("water_heater.re_shui", "热水器"),
        ("switch.re_shui_dual_heat", "热水器 双源速热"),
        ("switch.re_shui_lock_dual", "热水器 锁定禁止双源速热"),
        ("switch.bal_water_pump", "热水循环泵"),
        ("light.bal_light", "主阳台灯"),
        ("switch.bosch_hc_power", "电源"),
        ("switch.bosch_hc_hygiene", "卫生 +"),
        ("switch.bosch_uh_power", "洗碗机开关"),
        ("light.bath_occ_fake_light", "次卫存在传感器"),
        ("switch.daikin_led_indicator", "LED 空气质量指示灯"),
        ("camera.lr_camera", "客厅摄像头"),
        ("switch.hall_raw_1", "主卧廊灯1"),
        ("light.hall_sax_1", "主卧廊灯1"),
        ("light.master_hall_group", "主卧廊灯"),
        ("lock.front_lock", "入户门锁"),
        ("light.disabled_light", "禁用灯"),
        ("light.hidden_light", "隐藏灯"),
        ("switch.cfg_switch", "配置开关"),
        ("sensor.diag_temp", "诊断温度"),
        ("humidifier.bed_dehum", "除湿机"),
        ("sensor.bed_dehum_hum", "湿度"),
    ):
        states.set(eid, "on", friendly_name=fname)
    states.set("humidifier.bed_dehum", "on", friendly_name="除湿机", device_class="dehumidifier")
    states.set("sensor.bed_dehum_hum", "55", friendly_name="湿度", device_class="humidity")
    hass.states = states

    plan = await async_curate_plan(hass, "homekit", entry=uh_entry, options={"include_climate_sensors": True})
    inc = set(plan["recommended_entity_ids"])
    by_eid = {it["entity_id"]: it for it in plan["items"]}

    # Kept core devices
    assert "switch.kit_pot_plug" in inc
    assert "water_heater.re_shui" in inc
    assert "switch.bal_water_pump" in inc
    assert "light.bal_light" in inc
    assert "light.hall_sax_1" in inc
    assert "humidifier.bed_dehum" in inc

    # Excluded noise, critical loads, duplicates, folded linked sensors, disabled/hidden/config
    assert by_eid["switch.kit_fridge_strip_a1"]["reason"] == "critical_power_guard"
    assert by_eid["switch.kit_fridge_strip_a1"]["risk_level"] == "high"
    assert by_eid["light.kit_strip_l1_led"]["reason"] == "auxiliary_indicator_light"
    assert by_eid["switch.kit_strip_a5_lock"]["reason"] == "auxiliary_setting_switch"
    assert by_eid["switch.re_shui_dual_heat"]["decision"] == "exclude"
    assert by_eid["light.bath_occ_fake_light"]["reason"] == "occupancy_fake_light"
    assert by_eid["switch.daikin_led_indicator"]["reason"] == "auxiliary_setting_switch"
    assert by_eid["camera.lr_camera"]["reason"] == "camera_needs_accessory_mode"
    assert by_eid["switch.bosch_hc_power"]["reason"] == "cross_integration_duplicate"
    assert by_eid["switch.bosch_uh_power"]["reason"] == "appliance_power_switch"
    assert by_eid["lock.front_lock"]["reason"] == "security_opt_in"
    assert by_eid["switch.hall_raw_1"]["reason"] == "wrapped_by_switch_as_x"
    assert by_eid["light.master_hall_group"]["reason"] == "light_group_prefer_individual"
    assert by_eid["sensor.bed_dehum_hum"]["reason"] == "folded_by_homekit_linked_sensor"
    for blocked in ("light.disabled_light", "light.hidden_light", "switch.cfg_switch", "sensor.diag_temp"):
        assert blocked not in inc

    # Override penetration test: disabled/hidden/config/diagnostic MUST be rejected!
    apply_res = await async_curate_apply(
        hass,
        "google_assistant",
        dry_run=True,
        overrides={
            "light.disabled_light": True,
            "light.hidden_light": True,
            "switch.cfg_switch": True,
            "sensor.diag_temp": True,
        },
    )
    assert not any(
        b in apply_res["recommended_entity_ids"]
        for b in ("light.disabled_light", "light.hidden_light", "switch.cfg_switch", "sensor.diag_temp")
    )
    assert len(apply_res["rejected_overrides"]) == 4

    # Test light_group_policy == "prefer_group" & "keep_both"
    plan_grp = await async_curate_plan(hass, "homekit", options={"light_group_policy": "prefer_group"})
    assert "light.master_hall_group" in plan_grp["recommended_entity_ids"]
    assert "light.hall_sax_1" not in plan_grp["recommended_entity_ids"]

    plan_both = await async_curate_plan(hass, "homekit", options={"light_group_policy": "keep_both"})
    assert "light.master_hall_group" in plan_both["recommended_entity_ids"]
    assert "light.hall_sax_1" in plan_both["recommended_entity_ids"]

    # Include Bosch power switch opt-in -> exactly 1 Bosch switch
    plan_app = await async_curate_plan(hass, "homekit", options={"include_appliance_switches": True})
    assert "switch.bosch_uh_power" in plan_app["recommended_entity_ids"]
    assert "switch.bosch_hc_power" not in plan_app["recommended_entity_ids"]
# ---------------------------------------------------------------------------
# Suite 4: Room Hygiene Audit & Bilingual Room Mapping
# ---------------------------------------------------------------------------


async def test_room_hygiene_audit_and_bilingual_mapping(hass: Any) -> None:
    area_reg = ar.async_get(hass)
    a_dining = area_reg.async_get_or_create("餐厅")
    a_living = area_reg.async_get_or_create("客厅")
    a_balcony = area_reg.async_get_or_create("阳台")
    a_master = area_reg.async_get_or_create("主卧")
    _a_ambig = area_reg.async_get_or_create("卧室")
    _a_empty = area_reg.async_get_or_create("佳佳的家")

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # Unassigned Nest Hub with English name -> suggests 餐厅 & Dining Room
    d_nest = dev_reg.async_get_or_create(identifiers={("cast", "n1")}, name="Dining Room Display")
    ent_reg.async_get_or_create("media_player", "cast", "nest_1", suggested_object_id="nesthub_dr", device_id=d_nest.id)

    # Entity vs Device area mismatch
    d_lamp = dev_reg.async_get_or_create(identifiers={(DOMAIN, "l_mis")}, name="床头灯")
    dev_reg.async_update_device(d_lamp.id, area_id=a_master.id)
    e_mis = ent_reg.async_get_or_create("light", DOMAIN, "l_mis", suggested_object_id="bed_mis", device_id=d_lamp.id)
    ent_reg.async_update_entity(e_mis.entity_id, area_id=a_living.id)

    # Name vs Area mismatch
    d_bal = dev_reg.async_get_or_create(identifiers={(DOMAIN, "bal_l")}, name="客厅阳台灯")
    dev_reg.async_update_device(d_bal.id, area_id=a_balcony.id)
    ent_reg.async_get_or_create("light", DOMAIN, "bal_l", suggested_object_id="bal_l", device_id=d_bal.id)

    res = await async_get_room_mapping(hass)
    audit = res["audit"]
    assert any(u["entity_id"] == "media_player.nesthub_dr" and u["suggested_area_name"] == "餐厅" and u["detected_google_room"] == "Dining Room" for u in audit["unassigned_entities"])
    assert any(r["ha_name"] == "卧室" and "ambiguous_with_specific_bedrooms" in r["reasons"] for r in audit["redundant_or_ambiguous_areas"])
    assert any(r["ha_name"] == "佳佳的家" and "empty_area" in r["reasons"] for r in audit["redundant_or_ambiguous_areas"])
    assert any(m["entity_id"] == "light.bed_mis" and m["kind"] == "entity_vs_device" for m in audit["entity_device_area_mismatches"])
    assert any(m["name"] == "客厅阳台灯" and m["assigned_area_name"] == "阳台" for m in audit["name_area_mismatches"])

    dr_row = res["by_area_id"][a_dining.id]
    assert dr_row["google_room"] == "Dining Room"
    assert dr_row["recommended_google_en"] == "Dining Room"

    # Persistence round-trip
    saved = await async_set_room_mapping(hass, {
        a_dining.id: {
            "ha_name": "餐厅",
            "homekit_room": "餐厅",
            "google_room": "餐厅",
            "matter_room": "Dining Room",
        }
    })
    assert saved["by_area_id"][a_dining.id]["google_room"] == "餐厅"
    assert saved["by_area_id"][a_dining.id]["matter_room"] == "Dining Room"
# ---------------------------------------------------------------------------
# Suite 5: Google/Gemini Home YAML, Advisories, Exposed Entities & 3-Way Overlap
# ---------------------------------------------------------------------------


async def test_google_yaml_advisories_exposed_apply_and_three_way_overlap(
    hass: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    area_reg = ar.async_get(hass)
    a_dining = area_reg.async_get_or_create("餐厅")
    a_living = area_reg.async_get_or_create("客厅")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    d_ac = dev_reg.async_get_or_create(identifiers={(DOMAIN, "ac1")}, name="餐厅: \"主\"空调 #1")
    dev_reg.async_update_device(d_ac.id, area_id=a_dining.id)
    ent_reg.async_get_or_create("climate", DOMAIN, "ac1", suggested_object_id="dr_ac", device_id=d_ac.id)

    d_plug = dev_reg.async_get_or_create(identifiers={(DOMAIN, "pl1")}, name="客厅插座", model="cuco.plug.v1")
    dev_reg.async_update_device(d_plug.id, area_id=a_living.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "pl1", suggested_object_id="lr_plug", device_id=d_plug.id)

    d_strip = dev_reg.async_get_or_create(identifiers={(DOMAIN, "st1")}, name="客厅灯带")
    dev_reg.async_update_device(d_strip.id, area_id=a_living.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "st1", suggested_object_id="lr_strip_sw", device_id=d_strip.id)

    hass.data["google_assistant"] = {
        "project_id": "elvin-ha",
        "report_state": False,
        "expose_by_default": True,
    }
    await async_set_room_mapping(hass, {
        a_dining.id: {"ha_name": "餐厅", "homekit_room": "餐厅", "google_room": "Dining Room", "matter_room": "餐厅"},
        a_living.id: {"ha_name": "客厅", "homekit_room": "客厅", "google_room": "Living Room", "matter_room": "客厅"},
    })

    states = _MemStates()
    states.set("climate.dr_ac", "cool", friendly_name='餐厅: "主"空调 #1')
    states.set("switch.lr_plug", "on", friendly_name="客厅插座")
    states.set("switch.lr_strip_sw", "off", friendly_name="客厅灯带")
    hass.states = states

    gg_plan = await async_curate_plan(hass, "google_assistant", options={"bilingual_aliases": True})
    assert gg_plan["expose_by_default"] is True
    assert gg_plan["before_domain_count"] == 22
    assert "expose_by_default: false" in gg_plan["yaml_preview"]
    assert "room: Dining Room" in gg_plan["yaml_preview"]
    assert 'name: "餐厅: \\"主\\"空调 #1"' in gg_plan["yaml_preview"]
    assert any(w["entity_id"] == "switch.lr_plug" for w in gg_plan["device_class_warnings"])
    assert "device_class: outlet" in gg_plan["customize_outlet_yaml"]
    assert any(w["entity_id"] == "switch.lr_strip_sw" for w in gg_plan["switch_as_x_warnings"])

    # 3-way overlaps: HK + GA alone -> 0; GA + Matter -> duplicate_google_home_tile; all 3 -> multi
    assert detect_three_way_overlaps(hass, homekit_eids={"climate.dr_ac"}, google_eids={"climate.dr_ac"}) == []
    ov_ga_mb = detect_three_way_overlaps(hass, google_eids={"climate.dr_ac"}, matter_eids={"climate.dr_ac"})
    assert ov_ga_mb[0]["warning"] == "duplicate_google_home_tile"
    ov_all = detect_three_way_overlaps(
        hass, homekit_eids={"climate.dr_ac"}, google_eids={"climate.dr_ac"}, matter_eids={"climate.dr_ac"}
    )
    assert ov_all[0]["warning"] == "duplicate_multi_ecosystem_tile"

    # Nabu Casa / Assist exposed_entities apply + request_sync + rollback
    exp_store = _install_fake_exposed(hass, monkeypatch)
    exp_store["cloud.google_assistant"] = {"switch.legacy_junk": {"should_expose": True}}
    sync_calls: list[str] = []

    async def _fake_call(dom: str, svc: str, data: dict[str, Any], blocking: bool = False) -> None:
        sync_calls.append(f"{dom}.{svc}")

    hass.services = SimpleNamespace(
        has_service=lambda d, s: d == "google_assistant" and s == "request_sync",
        async_call=_fake_call,
    )

    res = await async_curate_apply(
        hass, "google_assistant", dry_run=False, auto_request_sync=True
    )
    assert res["applied"] is True
    assert sync_calls == ["google_assistant.request_sync"]
    assert exp_store["cloud.google_assistant"]["climate.dr_ac"]["should_expose"] is True
    assert exp_store["cloud.google_assistant"]["switch.legacy_junk"]["should_expose"] is False

    rb = await async_curate_rollback(hass, res["snapshot_id"])
    assert rb["ok"] is True
    assert exp_store["cloud.google_assistant"]["switch.legacy_junk"]["should_expose"] is True
    assert exp_store["cloud.google_assistant"]["climate.dr_ac"]["should_expose"] is False
# ---------------------------------------------------------------------------
# Suite 6: HomeKit Safe Hot Apply, SOURCE_IMPORT Guard, Rollback & Multi-Bridge
# ---------------------------------------------------------------------------


async def test_homekit_safe_apply_source_import_rollback_and_multibridge(
    hass: Any,
    harness: Any,
) -> None:
    area_reg = ar.async_get(hass)
    a_kit = area_reg.async_get_or_create("厨房")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    d_plug = dev_reg.async_get_or_create(identifiers={(DOMAIN, "hk_p1")}, name="炖锅插座", model="zimi.plug.zncz01")
    dev_reg.async_update_device(d_plug.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "hk_p1", suggested_object_id="hk_kit_plug", device_id=d_plug.id)

    d_ac = dev_reg.async_get_or_create(identifiers={(DOMAIN, "hk_ac1")}, name="客厅空调")
    ent_reg.async_get_or_create("climate", DOMAIN, "hk_ac1", suggested_object_id="hk_lr_ac", device_id=d_ac.id)

    states = _MemStates()
    states.set("switch.hk_kit_plug", "on", friendly_name="炖锅插座")
    states.set("climate.hk_lr_ac", "cool", friendly_name="客厅空调")
    hass.states = states

    orig_opts = {
        "mode": "bridge",
        "exclude_accessory_mode": True,
        "devices": ["dev-1"],
        "filter": {"include_domains": ["switch", "climate", "light"], "exclude_entities": []},
        "entity_config": {"climate.hk_lr_ac": {"min_temp": 16, "max_temp": 30}},
    }
    hk_entry = SimpleNamespace(
        entry_id="hk-ui-1",
        domain="homekit",
        title="HASS Bridge:21064",
        data={"port": 21064},
        options=copy.deepcopy(orig_opts),
        source="user",
        state=SimpleNamespace(name="LOADED"),
        disabled_by=None,
        runtime_data=None,
    )
    updated_opts_log: list[dict[str, Any]] = []
    reset_calls: list[list[str]] = []

    async def _hk_call(dom: str, svc: str, data: dict[str, Any], blocking: bool = False) -> None:
        if dom == "homekit" and svc == "reset_accessory":
            reset_calls.append(list(data.get("entity_id") or ()))

    hass.services = SimpleNamespace(
        has_service=lambda d, s: d == "homekit" and s == "reset_accessory",
        async_call=_hk_call,
    )
    hass.config_entries.entries[hk_entry.entry_id] = hk_entry
    orig_update = hass.config_entries.async_update_entry

    def _spy_update(entry: Any, *, options: Any = None, **kw: Any) -> Any:
        if entry is hk_entry and options is not None:
            updated_opts_log.append(copy.deepcopy(options))
            hk_entry.options = copy.deepcopy(options)
            return True
        return orig_update(entry, options=options, **kw)

    hass.config_entries.async_update_entry = _spy_update  # type: ignore[method-assign]

    # 1. Dry-run does NOT mutate entry or call reset_accessory
    dry = await async_curate_apply(hass, "homekit", options={"entry_id": "hk-ui-1"}, dry_run=True)
    assert dry["applied"] is False
    assert updated_opts_log == []
    assert dry["snapshots"] == []

    # 2. Hot apply updates filter to strict whitelist while preserving mode/devices/climate config
    res = await async_curate_apply(
        hass, "homekit", options={"entry_id": "hk-ui-1", "reset_changed_types": False}, dry_run=False
    )
    assert res["applied"] is True
    assert reset_calls == []  # default reset_changed_types=False preserves iOS rooms
    saved_opts = hk_entry.options
    assert saved_opts["mode"] == "bridge"
    assert saved_opts["devices"] == ["dev-1"]
    assert saved_opts["entity_config"]["climate.hk_lr_ac"] == {"min_temp": 16, "max_temp": 30}
    assert saved_opts["entity_config"]["switch.hk_kit_plug"]["type"] == "outlet"
    assert saved_opts["filter"] == {
        "include_domains": [],
        "include_entities": ["climate.hk_lr_ac", "switch.hk_kit_plug"],
        "exclude_domains": [],
        "exclude_entities": [],
    }

    # 3. Rollback restores exact previous options
    rb = await async_curate_rollback(hass, res["snapshot_id"])
    assert rb["ok"] is True
    assert hk_entry.options == orig_opts

    # 4. Explicit reset_changed_types=True triggers homekit.reset_accessory on changed outlets
    res2 = await async_curate_apply(
        hass, "homekit", options={"entry_id": "hk-ui-1", "reset_changed_types": True}, dry_run=False
    )
    assert res2["applied"] is True
    assert reset_calls == [["switch.hk_kit_plug"]]

    # 5. SOURCE_IMPORT HomeKit bridge refuses mutation and outputs YAML
    hk_import = SimpleNamespace(
        entry_id="hk-yaml-1",
        domain="homekit",
        title="YAML Bridge",
        data={},
        options=copy.deepcopy(orig_opts),
        source="import",
        state=SimpleNamespace(name="LOADED"),
        disabled_by=None,
        runtime_data=None,
    )
    hass.config_entries.entries[hk_import.entry_id] = hk_import
    yaml_res = await async_curate_apply(hass, "homekit", options={"entry_id": "hk-yaml-1"}, dry_run=False)
    assert yaml_res["applied"] is False
    assert yaml_res["reason"] == "yaml_import_read_only"
    assert "include_entities:" in yaml_res["yaml_preview"]

    # 6. >149 accessories multi-bridge split planner keeps every bridge <= 149
    for i in range(160):
        ent_reg.async_get_or_create("light", DOMAIN, f"bulk_l_{i}", suggested_object_id=f"bulk_l_{i}")
        states.set(f"light.bulk_l_{i}", "on", friendly_name=f"灯 {i}")
    big_plan = await async_curate_plan(
        hass, "homekit", options={"entry_id": "hk-ui-1"}, include_multi_bridge_plan=True
    )
    assert big_plan["over_budget"] is True
    assert len(big_plan["multi_bridge_plan"]) >= 2
    assert all(b["within_cap"] and b["entity_count"] <= 149 for b in big_plan["multi_bridge_plan"])
# ---------------------------------------------------------------------------
# Suite 7: Matter water_heater, Bridge Overview Drift, and WS End-to-End
# ---------------------------------------------------------------------------


async def test_matter_water_heater_bridge_overview_and_ws_commands(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    wh_spec = map_entity_to_matter(EntitySnapshot.from_mapping({
        "entity_id": "water_heater.re_shui",
        "domain": "water_heater",
        "name": "热水器",
        "state": "heat_pump",
    }))
    assert wh_spec is not None
    assert wh_spec.device_type == 0x050F
    assert wh_spec.device_type_name == "WaterHeater"

    area_reg = ar.async_get(hass)
    a_liv = area_reg.async_get_or_create("客厅")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    await harness.setup()
    d_l1 = dev_reg.async_get_or_create(identifiers={(DOMAIN, "ov_l1")}, name="客厅主灯")
    dev_reg.async_update_device(d_l1.id, area_id=a_liv.id)
    ent_reg.async_get_or_create("light", DOMAIN, "ov_l1", suggested_object_id="ov_living_light", device_id=d_l1.id)
    ent_reg.async_get_or_create("light", DOMAIN, "ov_old", suggested_object_id="ov_old_disabled", disabled_by=er.RegistryEntryDisabler.USER)

    states = _MemStates()
    states.set("light.ov_living_light", "on", friendly_name="客厅主灯")
    hass.states = states

    hk_entry = ConfigEntry(
        domain="homekit",
        title="HASS Bridge:21064",
        data={"port": 21064},
        options={
            "mode": "bridge",
            "filter": {"include_entities": ["light.ov_old_disabled", "light.missing_gone"]},
        },
    )
    hk_entry.entry_id = "hk-drift-1"
    hk_entry.source = "user"  # type: ignore[attr-defined]
    hk_entry.state = "loaded"  # type: ignore[attr-defined]
    hass.config_entries.entries[hk_entry.entry_id] = hk_entry

    ov = await async_bridge_overview(hass)
    assert any(x["entity_id"] == "light.ov_old_disabled" and x["reason"] == "disabled" for x in ov["stale_in_filter"])
    assert any(x["entity_id"] == "light.missing_gone" and x["reason"] == "missing" for x in ov["stale_in_filter"])
    assert any(x["entity_id"] == "light.ov_living_light" for x in ov["new_recommended"])

    _, _, rm_get = await ws("unihome/room_mapping_get")
    assert rm_get["ok"] is True
    assert len(rm_get["rooms"]) == 1

    _, _, rm_set = await ws("unihome/room_mapping_set", mapping={
        a_liv.id: {"ha_name": "客厅", "homekit_room": "客厅", "google_room": "Living Room", "matter_room": "客厅"}
    })
    assert rm_set["by_area_id"][a_liv.id]["google_room"] == "Living Room"

    _, _, cur_plan = await ws("unihome/ecosystem_curate_plan", target="homekit", entry_id="hk-drift-1")
    assert cur_plan["ok"] is True
    assert "light.ov_living_light" in cur_plan["recommended_entity_ids"]

    _, _, cur_apply = await ws(
        "unihome/ecosystem_curate_apply",
        target="homekit",
        entry_id="hk-drift-1",
        dry_run=False,
    )
    assert cur_apply["applied"] is True
    snap_id = cur_apply["snapshot_id"]

    _, _, cur_rb = await ws("unihome/ecosystem_curate_rollback", snapshot_id=snap_id)
    assert cur_rb["ok"] is True
    assert "light.missing_gone" in hk_entry.options["filter"]["include_entities"]
# ---------------------------------------------------------------------------
# Suite 8: Google room_lang selector, alias fixes, critical override & prefs
# ---------------------------------------------------------------------------


async def test_google_room_lang_aliases_and_critical_outlet_override(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    from custom_components.unihome.ecosystems.curator.engine import generate_voice_aliases

    # Alias deduplication, Ceiling Fan wording, and numeric suffix preservation
    assert "Balcony Light" in generate_voice_aliases("主阳台灯", "阳台", "阳台")
    assert "Balcony Balcony Light" not in generate_voice_aliases("主阳台灯", "阳台", "阳台")
    assert "Kitchen Ceiling Fan" in generate_voice_aliases("厨房凉霸", "厨房", "厨房")
    assert "Kitchen Bathroom Fan" not in generate_voice_aliases("厨房凉霸", "厨房", "厨房")
    assert "Living Room Spotlight 1" in generate_voice_aliases("客厅射灯1", "客厅", "客厅")
    assert "Master Bedroom Reading Light 2" in generate_voice_aliases("主卧阅读灯2", "主卧", "主卧")

    area_reg = ar.async_get(hass)
    a_liv = area_reg.async_get_or_create("客厅")
    a_kit = area_reg.async_get_or_create("厨房")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    await harness.setup()
    # Cast device hints Dining / Living Room? Use area without hint to test zh vs en vs detected
    d_cast = dev_reg.async_get_or_create(identifiers={("cast", "c1")}, name="Living Room speaker")
    dev_reg.async_update_device(d_cast.id, area_id=a_liv.id)
    ent_reg.async_get_or_create(
        "media_player",
        "cast",
        "c1_mp",
        suggested_object_id="living_room_speaker",
        device_id=d_cast.id,
    )

    d_fridge = dev_reg.async_get_or_create(
        identifiers={(DOMAIN, "fridge_plug")},
        name="冰箱洗碗机插线板",
        model="cuco.plug.cp1",
    )
    dev_reg.async_update_device(d_fridge.id, area_id=a_kit.id)
    ent_reg.async_get_or_create(
        "switch",
        DOMAIN,
        "fridge_outlet",
        suggested_object_id="fridge_outlet",
        device_id=d_fridge.id,
    )

    states = _MemStates()
    states.set("switch.fridge_outlet", "on", friendly_name="冰箱洗碗机总电源")
    hass.states = states

    hk_entry = ConfigEntry(
        domain="homekit",
        title="HASS Bridge:21064",
        data={"port": 21064},
        options={"mode": "bridge", "filter": {"include_entities": []}},
    )
    hk_entry.entry_id = "hk-ov-1"
    hk_entry.source = "user"  # type: ignore[attr-defined]
    hk_entry.state = "loaded"  # type: ignore[attr-defined]
    hass.config_entries.entries[hk_entry.entry_id] = hk_entry

    # Test google_room_lang switching via WS: zh -> en -> detected
    _, _, rm_zh = await ws("unihome/room_mapping_set", mapping={}, google_room_lang="zh")
    assert rm_zh["google_room_lang"] == "zh"
    assert rm_zh["by_area_id"][a_liv.id]["google_room"] == "客厅"
    assert rm_zh["by_area_id"][a_kit.id]["google_room"] == "厨房"

    _, _, rm_en = await ws("unihome/room_mapping_set", mapping={}, google_room_lang="en")
    assert rm_en["google_room_lang"] == "en"
    assert rm_en["by_area_id"][a_liv.id]["google_room"] == "Living Room"
    assert rm_en["by_area_id"][a_kit.id]["google_room"] == "Kitchen"

    _, _, rm_det = await ws("unihome/room_mapping_set", mapping={}, google_room_lang="detected")
    assert rm_det["google_room_lang"] == "detected"
    assert rm_det["by_area_id"][a_liv.id]["google_room"] == "Living Room"
    assert rm_det["by_area_id"][a_kit.id]["google_room"] == "厨房"

    # Override a critical-power-guarded plug switch -> kept in HK & GA, typed as outlet, customized, persisted
    ov = {"switch.fridge_outlet": True}
    hk_res = await async_curate_apply(
        hass,
        "homekit",
        options={"entry_id": "hk-ov-1", "light_group_policy": "prefer_group"},
        dry_run=False,
        overrides=ov,
    )
    assert hk_res["applied"] is True
    assert "switch.fridge_outlet" in hk_res["recommended_entity_ids"]
    assert hk_res["entity_config"]["switch.fridge_outlet"]["type"] == "outlet"

    gg_res = await async_curate_apply(
        hass,
        "google_assistant",
        options={"light_group_policy": "prefer_group"},
        dry_run=True,
        overrides=ov,
    )
    assert "switch.fridge_outlet" in gg_res["recommended_entity_ids"]
    assert any(w["entity_id"] == "switch.fridge_outlet" for w in gg_res["device_class_warnings"])
    assert "switch.fridge_outlet:\n      device_class: outlet" in gg_res["customize_outlet_yaml"]

    _, _, rm_after = await ws("unihome/room_mapping_get")
    assert rm_after["prefs"]["google_room_lang"] == "detected"
    assert rm_after["prefs"]["homekit"]["light_group_policy"] == "prefer_group"
    assert rm_after["prefs"]["homekit"]["overrides"] == {"switch.fridge_outlet": True}
async def test_comprehensive_mapping_rules_and_room_management(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HA Core HomeKit/Google rules, linked sensors, Matter fixes, cmpower outlets, Study detection & room_manage WS."""
    monkeypatch.setattr(ha_switch, "SwitchDeviceClass", SimpleNamespace(OUTLET="outlet"), raising=False)
    area_reg = ar.async_get(hass)
    a_study = area_reg.async_get_or_create("书房")
    a_master = area_reg.async_get_or_create("主卧")
    a_yard = area_reg.async_get_or_create("庭院")

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # Device-only Cast Display (no entity) -> must detect Master Bedroom for 主卧
    dev_reg.async_get_or_create(identifiers={("cast", "master_disp_only")}, name="Master Bedroom Display", manufacturer="Google Inc.", model="Google Nest Hub")

    # Study devices: Middle AC (HeaterCooler), Valve switch, AirPurifier + 5 linked sensors, AQI vs CO2, minij washer, cmpower
    d_ac = dev_reg.async_get_or_create(identifiers={(DOMAIN, "zhonghong:1-2")}, name="书房空调", model="zhonghong.vrf.indoor")
    dev_reg.async_update_device(d_ac.id, area_id=a_study.id)
    ent_reg.async_get_or_create("climate", DOMAIN, "study_ac", suggested_object_id="study_ac", device_id=d_ac.id)

    d_pur = dev_reg.async_get_or_create(identifiers={(DOMAIN, "pur1")}, name="书房空气净化器", model="zhimi.airpurifier.mb4")
    dev_reg.async_update_device(d_pur.id, area_id=a_study.id)
    ent_reg.async_get_or_create("fan", DOMAIN, "pur_fan", suggested_object_id="study_purifier", device_id=d_pur.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "pur_pm25", suggested_object_id="study_purifier_pm25", device_id=d_pur.id, original_device_class="pm25")
    ent_reg.async_get_or_create("sensor", DOMAIN, "pur_hum", suggested_object_id="study_purifier_hum", device_id=d_pur.id, original_device_class="humidity")
    ent_reg.async_get_or_create("sensor", DOMAIN, "pur_temp", suggested_object_id="study_purifier_temp", device_id=d_pur.id, original_device_class="temperature")
    ent_reg.async_get_or_create("sensor", DOMAIN, "pur_flife", suggested_object_id="study_purifier_filter_life", device_id=d_pur.id, entity_category=EntityCategory.DIAGNOSTIC)
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "pur_find", suggested_object_id="study_purifier_filter_change", device_id=d_pur.id, entity_category=EntityCategory.DIAGNOSTIC)

    d_aq = dev_reg.async_get_or_create(identifiers={(DOMAIN, "daikin_st")}, name="大金空气检测仪", model="nodemcu-32s")
    dev_reg.async_update_device(d_aq.id, area_id=a_study.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "aq_aqi", suggested_object_id="study_aqi", device_id=d_aq.id, original_device_class="aqi")
    ent_reg.async_get_or_create("sensor", DOMAIN, "aq_co2", suggested_object_id="study_co2", device_id=d_aq.id, original_device_class="carbon_dioxide")

    d_safety = dev_reg.async_get_or_create(identifiers={(DOMAIN, "saf1")}, name="安全套件")
    dev_reg.async_update_device(d_safety.id, area_id=a_master.id)
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "gas_bs", suggested_object_id="kitchen_gas", device_id=d_safety.id, original_device_class="gas")
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "mot_bs", suggested_object_id="hall_motion", device_id=d_safety.id, original_device_class="motion")
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "smk_bs", suggested_object_id="kitchen_smoke", device_id=d_safety.id, original_device_class="smoke")

    d_valve = dev_reg.async_get_or_create(identifiers={(DOMAIN, "v1")}, name="庭院喷淋阀")
    dev_reg.async_update_device(d_valve.id, area_id=a_yard.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "sprink_sw", suggested_object_id="yard_sprinkler", device_id=d_valve.id)

    d_wash = dev_reg.async_get_or_create(identifiers={(DOMAIN, "w1")}, name="迷你洗衣机", model="minij.washer.v20")
    dev_reg.async_update_device(d_wash.id, area_id=a_master.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "washer_sw", suggested_object_id="bal_washer", device_id=d_wash.id)

    d_unassigned = dev_reg.async_get_or_create(identifiers={(DOMAIN, "un1")}, name="bookroom lamp")
    ent_reg.async_get_or_create("light", DOMAIN, "un_lamp", suggested_object_id="unassigned_lamp", device_id=d_unassigned.id)

    # ESPHome cmpower prefix sets SwitchDeviceClass.OUTLET at Layer 1
    esp_mgr = SimpleNamespace(_nodes={"cmp1": SimpleNamespace(device_info={"name": "书房打印机", "model": "esp12e"})})
    cmp_sw = UniHomeEspSwitch(
        SimpleNamespace(manager=esp_mgr),
        "cmp1",
        "DC:4F:22:27:14:C2",
        SimpleNamespace(key=1, name="书房打印机电源", object_id="cmpower_w1_a1_kai_guan"),
        "switch",
    )
    assert cmp_sw.device_class == "outlet"

    states = _MemStates()
    states.set("climate.study_ac", "cool", friendly_name="书房空调", supported_features=41, fan_modes=["auto", "low", "medium", "high"], swing_modes=["off", "vertical"])
    states.set("fan.study_purifier", "on", friendly_name="书房空气净化器")
    states.set("sensor.study_purifier_pm25", "12", friendly_name="PM2.5", device_class="pm25")
    states.set("sensor.study_purifier_hum", "50", friendly_name="湿度", device_class="humidity", unit_of_measurement="%")
    states.set("sensor.study_purifier_temp", "24", friendly_name="温度", device_class="temperature", unit_of_measurement="°C")
    states.set("sensor.study_purifier_filter_life", "80", friendly_name="滤芯寿命")
    states.set("binary_sensor.study_purifier_filter_change", "off", friendly_name="滤芯更换")
    states.set("sensor.study_aqi", "25", friendly_name="AQI", device_class="aqi")
    states.set("sensor.study_co2", "650", friendly_name="CO2", device_class="carbon_dioxide")
    states.set("binary_sensor.kitchen_gas", "off", friendly_name="燃气告警", device_class="gas")
    states.set("binary_sensor.hall_motion", "off", friendly_name="人体移动", device_class="motion")
    states.set("binary_sensor.kitchen_smoke", "off", friendly_name="烟雾告警", device_class="smoke")
    states.set("switch.yard_sprinkler", "off", friendly_name="庭院喷淋")
    states.set("switch.bal_washer", "off", friendly_name="洗衣机开关")
    states.set("light.unassigned_lamp", "off", friendly_name="bookroom lamp")
    hass.states = states

    await harness.setup()

    # 1. Room mapping detects device-only Master Bedroom Display + provides Study EN candidates & assigns bookroom
    conn0, mid0, rm0 = await ws("unihome/room_mapping_get")
    assert mid0 not in conn0.errors
    assert rm0["by_area_id"][a_master.id]["detected_google_hint"] == "Master Bedroom"
    assert rm0["by_area_id"][a_study.id]["detected_google_hint"] == ""
    assert rm0["by_area_id"][a_study.id]["en_candidates"][:3] == ["Study", "Office", "Home Office"]
    assert "Bookroom" in rm0["by_area_id"][a_study.id]["en_candidates"]
    assert any(u["entity_id"] == "light.unassigned_lamp" and u["suggested_area_name"] == "书房" for u in rm0["audit"]["unassigned_entities"])

    # 2. HomeKit curation: HeaterCooler, AirPurifier + 5 linked sensors, Sprinkler valve, minij washer folded, AQI excluded
    hk_plan = await async_curate_plan(hass, "homekit", options={"include_climate_sensors": True, "include_safety_sensors": True})
    hk_by = {it["entity_id"]: it for it in hk_plan["items"]}
    assert hk_by["climate.study_ac"]["mapping"]["accessory_type"] == "HeaterCooler"
    assert hk_by["fan.study_purifier"]["mapping"]["accessory_type"] == "AirPurifier"
    assert hk_plan["entity_config"]["fan.study_purifier"]["type"] == "air_purifier"
    assert hk_plan["entity_config"]["fan.study_purifier"]["linked_pm25_sensor"] == "sensor.study_purifier_pm25"
    assert hk_plan["entity_config"]["fan.study_purifier"]["linked_filter_life_level_sensor"] == "sensor.study_purifier_filter_life"
    assert hk_by["sensor.study_purifier_pm25"]["reason"] == "folded_by_homekit_linked_sensor"
    assert hk_by["sensor.study_co2"]["decision"] == "include"
    assert hk_by["sensor.study_aqi"]["decision"] == "exclude"
    assert "aqi" in hk_by["sensor.study_aqi"]["reason"]
    assert hk_by["switch.yard_sprinkler"]["mapping"]["config_type"] == "sprinkler"
    assert hk_plan["entity_config"]["switch.yard_sprinkler"]["type"] == "sprinkler"
    assert hk_by["switch.bal_washer"]["reason"] == "appliance_power_switch"

    # 3. Google curation: smoke included; gas & motion rejected by Google trait contract
    gg_plan = await async_curate_plan(hass, "google_assistant", options={"include_safety_sensors": True, "include_climate_sensors": True})
    gg_by = {it["entity_id"]: it for it in gg_plan["items"]}
    assert gg_by["binary_sensor.kitchen_smoke"]["decision"] == "include"
    assert gg_by["binary_sensor.kitchen_gas"]["decision"] == "exclude"
    assert gg_by["binary_sensor.hall_motion"]["decision"] == "exclude"
    assert gg_by["sensor.study_aqi"]["decision"] == "include"

    # 4. Room management WS: create_area, rename_area, assign_area, delete_area (guard non-empty, allow empty)
    conn_cr, mid_cr, res_cr = await ws("unihome/room_manage", action="create_area", name="电竞房", google_room="Gaming Room")
    assert mid_cr not in conn_cr.errors and res_cr["action_result"]["name"] == "电竞房"
    new_aid = res_cr["action_result"]["area_id"]
    assert res_cr["by_area_id"][new_aid]["google_room"] == "Gaming Room"

    conn_rn, mid_rn, res_rn = await ws("unihome/room_manage", action="rename_area", area_id=new_aid, name="游戏室")
    assert mid_rn not in conn_rn.errors and res_rn["by_area_id"][new_aid]["ha_name"] == "游戏室"

    conn_as, mid_as, res_as = await ws("unihome/room_manage", action="assign_area", area_id=new_aid, entity_ids=["light.unassigned_lamp"])
    assert mid_as not in conn_as.errors and res_as["by_area_id"][new_aid]["entity_count"] == 1

    conn_del, mid_del, err_del = await ws("unihome/room_manage", action="delete_area", area_id=new_aid)
    assert mid_del in conn_del.errors and err_del[0] == "invalid_args"

    conn_clr, mid_clr, _ = await ws("unihome/room_manage", action="assign_area", area_id="", entity_ids=["light.unassigned_lamp"])
    assert mid_clr not in conn_clr.errors
    conn_del2, mid_del2, res_del = await ws("unihome/room_manage", action="delete_area", area_id=new_aid)
    assert mid_del2 not in conn_del2.errors and new_aid not in res_del["by_area_id"]
async def test_category_audit_attachable_only_registry_fallbacks_and_future_profiles(
    hass: Any,
    harness: Any,
) -> None:
    """Verify full 15-category audit: capabilities fallback, attachable-only HomeKit rules, orphans, phantoms & future schema."""
    from custom_components.unihome.ecosystems.curator.mapping_rules import resolve_ecosystem_mapping

    area_reg = ar.async_get(hass)
    a_study = area_reg.async_get_or_create("书房")
    a_kit = area_reg.async_get_or_create("厨房")
    a_liv = area_reg.async_get_or_create("客厅")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    # 1. Registry-only capabilities/supported_features without live state: Climate -> HeaterCooler, Light -> ColorTemperatureLight
    d_ac = dev_reg.async_get_or_create(identifiers={(DOMAIN, "zh_study")}, name="书房空调", model="zhonghong.vrf.indoor")
    dev_reg.async_update_device(d_ac.id, area_id=a_study.id)
    ent_reg.async_get_or_create(
        "climate",
        DOMAIN,
        "zh_study_ac",
        suggested_object_id="zhong_hong_hvac_1_2",
        device_id=d_ac.id,
        capabilities={"fan_modes": ["Auto", "Low", "Medium", "High"]},
        supported_features=393,
    )
    d_lt = dev_reg.async_get_or_create(identifiers={(DOMAIN, "st_lt1")}, name="书房射灯1", model="lemesh.light.wy0c15")
    dev_reg.async_update_device(d_lt.id, area_id=a_study.id)
    ent_reg.async_get_or_create(
        "light",
        DOMAIN,
        "st_lt1",
        suggested_object_id="study_spot_1",
        device_id=d_lt.id,
        capabilities={"supported_color_modes": ["color_temp"]},
        supported_features=4,
    )

    # 2. Non-hardware mobile_app & internal appliance sensors (heater tank, purifier temp) must be excluded
    d_mob = dev_reg.async_get_or_create(identifiers={("mobile_app", "ip1")}, name="iPhone", model="iPhone18,4")
    ent_reg.async_get_or_create("sensor", "mobile_app", "ip_press", suggested_object_id="iphone_pressure", device_id=d_mob.id, original_device_class="pressure")

    d_wp = dev_reg.async_get_or_create(identifiers={(DOMAIN, "wp1")}, name="小米即热净水器Q600", model="chunmi.waterpuri.600j6")
    dev_reg.async_update_device(d_wp.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "wp_temp", suggested_object_id="waterpuri_temp", device_id=d_wp.id, original_device_class="temperature", original_name="净水器温度")

    # 3. Smart lock: active door sensor + battery remain linkable; unknown gas/smoke BLE phantom sensors excluded
    d_lock = dev_reg.async_get_or_create(identifiers={(DOMAIN, "lk1")}, name="入户门锁", model="小米智能门锁 1S (lumi.lock.bmcn04)")
    dev_reg.async_update_device(d_lock.id, area_id=a_liv.id)
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "lk_door", suggested_object_id="front_lock_door", device_id=d_lock.id, original_device_class="door")
    ent_reg.async_get_or_create("binary_sensor", DOMAIN, "lk_gas", suggested_object_id="front_lock_gas", device_id=d_lock.id, original_device_class="gas")
    ent_reg.async_get_or_create("sensor", DOMAIN, "lk_bat", suggested_object_id="front_lock_bat", device_id=d_lock.id, original_device_class="battery")

    # 4. Small-appliance auxiliary switches (kettle beep/warm, scrubber self-clean) -> auxiliary_setting_switch
    d_ket = dev_reg.async_get_or_create(identifiers={(DOMAIN, "ket1")}, name="米家智能多功能养生壶 P1")
    dev_reg.async_update_device(d_ket.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "ket_beep", suggested_object_id="kettle_beep", device_id=d_ket.id, original_name="提示音")
    d_scr = dev_reg.async_get_or_create(identifiers={(DOMAIN, "scr1")}, name="米家高温无线洗地机")
    dev_reg.async_update_device(d_scr.id, area_id=a_kit.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "scr_clean", suggested_object_id="scrubber_self_clean", device_id=d_scr.id, original_name="开始/停止自清洁")

    # 5. Event doorbell -> direct Google/Matter check
    ent_doorbell = ent_reg.async_get_or_create("event", DOMAIN, "doorbell_evt", suggested_object_id="front_doorbell", original_device_class="doorbell")

    states = _MemStates()
    states.set("binary_sensor.front_lock_door", "on", friendly_name="入户门锁 门状态", device_class="door")
    states.set("binary_sensor.front_lock_gas", "unknown", friendly_name="入户门锁 燃气告警", device_class="gas")
    states.set("sensor.front_lock_bat", "85", friendly_name="入户门锁 电池电量", device_class="battery", unit_of_measurement="%")
    states.set("sensor.waterpuri_temp", "25", friendly_name="小米即热净水器Q600 净水器温度", device_class="temperature")
    states.set("sensor.iphone_pressure", "1013", friendly_name="iPhone Pressure", device_class="pressure")
    # State-only restored/unavailable ghost entities MUST be flagged orphaned_restored_entity
    states.set("switch.yang_sheng_hu_old", "unavailable", friendly_name="养生壶 提示音", restored=True)
    states.set("sensor.hotwater_tank_temperature", "unavailable", friendly_name="热水器水箱实测温度")
    hass.states = states

    await harness.setup()

    hk_plan = await async_curate_plan(hass, "homekit", options={"include_climate_sensors": True, "include_safety_sensors": True})
    hk_by = {it["entity_id"]: it for it in hk_plan["items"]}
    assert hk_by["climate.zhong_hong_hvac_1_2"]["mapping"]["accessory_type"] == "HeaterCooler"
    assert hk_by["climate.zhong_hong_hvac_1_2"]["mapping"]["semantic_profile"]["future_google_type"] == "AC_UNIT"
    assert hk_by["climate.zhong_hong_hvac_1_2"]["mapping"]["semantic_profile"]["future_matter_type"] == "0x0072 RoomAirConditioner"
    assert hk_by["light.study_spot_1"]["mapping"]["semantic_profile"]["semantic_type"] == "color_temp_light"
    assert hk_by["switch.yang_sheng_hu_old"]["reason"] == "orphaned_restored_entity"
    assert hk_by["sensor.hotwater_tank_temperature"]["reason"] == "orphaned_restored_entity"
    assert hk_by["switch.kettle_beep"]["reason"] == "auxiliary_setting_switch"
    assert hk_by["switch.kettle_beep"]["mapping"]["semantic_profile"]["homekit_attachable_only"] is True
    assert hk_by["switch.kettle_beep"]["mapping"]["semantic_profile"]["future_google_type"] == "KETTLE"
    assert hk_by["switch.scrubber_self_clean"]["reason"] == "auxiliary_setting_switch"
    assert hk_by["switch.scrubber_self_clean"]["mapping"]["semantic_profile"]["future_google_type"] == "MOP"
    assert hk_by["sensor.waterpuri_temp"]["reason"] == "appliance_internal_sensor"
    assert hk_by["binary_sensor.front_lock_gas"]["reason"] == "phantom_unreported_sensor"
    assert hk_by["binary_sensor.front_lock_door"]["decision"] == "include"
    assert hk_plan["entity_config"]["binary_sensor.front_lock_door"]["linked_battery_sensor"] == "sensor.front_lock_bat"

    mt_plan = await async_curate_plan(hass, "matter_bridge", options={"include_climate_sensors": True, "include_safety_sensors": True})
    mt_by = {it["entity_id"]: it for it in mt_plan["items"]}
    assert mt_by["light.study_spot_1"]["mapping"]["device_type_name"] == "ColorTemperatureLight"
    assert mt_by["sensor.iphone_pressure"]["reason"] == "non_home_hardware_platform"

    from custom_components.unihome.ecosystems.curator.engine import _collect_entity_records
    recs = _collect_entity_records(hass)
    db_rec = recs[ent_doorbell.entity_id]
    db_gg = resolve_ecosystem_mapping(db_rec, (), "google_assistant")
    db_mt = resolve_ecosystem_mapping(db_rec, (), "matter_bridge")
    assert db_gg["supported"] is True and db_gg["google_type"] == "DOORBELL"
    assert db_mt["supported"] is True and db_mt["device_type_hex"] == "0x0148"
async def test_independent_ecosystem_room_scopes_and_batch_assign(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    """Verify HomeKit/Google/Matter room systems save independently without overwriting each other."""
    area_reg = ar.async_get(hass)
    a_liv = area_reg.async_get_or_create("客厅")
    a_study = area_reg.async_get_or_create("书房")
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create("light", DOMAIN, "un_living", suggested_object_id="un_living")
    ent_reg.async_get_or_create("light", DOMAIN, "liv_ceiling", suggested_object_id="liv_ceiling")
    ent_reg.async_update_entity("light.liv_ceiling", area_id=a_liv.id)

    states = _MemStates()
    states.set("light.un_living", "off", friendly_name="客厅灯带")
    states.set("light.liv_ceiling", "on", friendly_name="客厅吸顶灯")
    hass.states = states

    await harness.setup()

    # 1. Save Apple HomeKit room table independently
    _, _, hk_res = await ws(
        "unihome/room_mapping_set",
        scope="homekit",
        homekit_room_lang="zh",
        mapping={
            a_liv.id: {"ha_name": "客厅", "homekit_room": "HomeKit 客厅", "name_prefix_policy": "strip_for_hk_keep_for_voice"},
            a_study.id: {"ha_name": "书房", "homekit_room": "书房"},
        },
    )
    assert hk_res["ok"] is True
    assert hk_res["homekit_room_lang"] == "zh"

    # 2. Save Google room table independently -> MUST NOT clobber Apple HomeKit rooms
    _, _, gg_res = await ws(
        "unihome/room_mapping_set",
        scope="google_assistant",
        google_room_lang="en",
        mapping={
            a_liv.id: {"ha_name": "客厅", "google_room": "Living Room"},
            a_study.id: {"ha_name": "书房", "google_room": "Study"},
        },
    )
    assert gg_res["ok"] is True
    assert gg_res["google_room_lang"] == "en"
    assert gg_res["by_area_id"][a_liv.id]["homekit_room"] == "HomeKit 客厅"
    assert gg_res["by_area_id"][a_liv.id]["google_room"] == "Living Room"

    # 3. Save Matter room table independently -> MUST preserve both HomeKit and Google
    _, _, mt_res = await ws(
        "unihome/room_mapping_set",
        scope="matter_bridge",
        matter_room_lang="en",
        mapping={
            a_liv.id: {"ha_name": "客厅", "matter_room": "Matter Living"},
            a_study.id: {"ha_name": "书房", "matter_room": "Study"},
        },
    )
    assert mt_res["ok"] is True
    assert mt_res["matter_room_lang"] == "en"
    row_liv = mt_res["by_area_id"][a_liv.id]
    assert row_liv["homekit_room"] == "HomeKit 客厅"
    assert row_liv["google_room"] == "Living Room"
    assert row_liv["matter_room"] == "Matter Living"

    # 4. Batch assign unassigned entity via WS room_manage
    _, _, ba_res = await ws(
        "unihome/room_manage",
        action="batch_assign",
        assignments=[{"area_id": a_liv.id, "entity_ids": ["light.un_living"]}],
    )
    assert ba_res["ok"] is True
    assert ba_res["action"] == "batch_assign"
    assert "light.un_living" in ba_res["action_result"]["updated_entities"]
    assert ba_res["audit"]["counts"]["unassigned"] == 0

    # 5. async_curate_apply(homekit, dry_run=True) exposes setup_sheet
    plan_res = await async_curate_apply(hass, "homekit", dry_run=True)
    assert "setup_sheet" in plan_res
    assert isinstance(plan_res["setup_sheet"], list)

    # 6. WS ecosystem_curate_plan accepts reset_changed_types across all targets without schema error
    _, _, gg_plan = await ws(
        "unihome/ecosystem_curate_plan",
        target="google_assistant",
        reset_changed_types=False,
        include_multi_bridge_plan=True,
    )
    assert gg_plan["target"] == "google_assistant"
    _, _, mt_plan = await ws(
        "unihome/ecosystem_curate_plan",
        target="matter_bridge",
        reset_changed_types=False,
        include_multi_bridge_plan=True,
    )
    assert mt_plan["target"] == "matter_bridge"
