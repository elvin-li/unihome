"""Live push updates, control through the router, rooms -> areas, sub-devices."""
from __future__ import annotations

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError

from unihome.core import bus as topics
from unihome.core.types import TransportKind

from .conftest import DOMAIN, light_info, plug_info


@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                state={("1001", 2, 1): False, ("1001", 2, 2): 10, ("1002", 2, 1): False,
                       ("1002", 3, 2): 0.0})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    return entry, harness.entities(entry), harness.transports[TransportKind.XIAOMIHUB]


async def test_push_updates_entity_state(hass, loaded):
    entry, ents, t = loaded
    lamp, power = ents["1001_light_2"], ents["1002_sensor_3_2"]
    w_lamp, w_power = lamp.writes, power.writes
    t.emit("1002", 3, 2, 1200.5)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert power.native_value == 1200.5
    assert power.writes == w_power + 1
    assert lamp.writes == w_lamp     # other device's entity was not touched


async def test_push_only_wakes_entities_using_that_prop(hass, loaded):
    entry, ents, t = loaded
    sw, ind = ents["1002_switch_2"], ents["1002_light_4"]  # customizes: indicator-light is a light
    w_sw, w_ind = sw.writes, ind.writes
    t.emit("1002", 2, 1, True)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert sw.is_on is True
    assert sw.writes == w_sw + 1
    assert ind.writes == w_ind


async def test_availability_push(hass, loaded):
    entry, ents, t = loaded
    lamp = ents["1001_light_2"]
    assert lamp.available
    t.bus.publish(topics.AVAILABILITY, ("1001", False, TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    assert lamp.available is False


async def test_light_turn_on_writes_through_router(hass, loaded):
    entry, ents, t = loaded
    lamp = ents["1001_light_2"]
    await lamp.async_turn_on(brightness=255, color_temp_kelvin=4000)
    await hass.async_block_till_done()
    written = {(v.key.siid, v.key.piid): v.value for v in t.writes}
    assert written[(2, 1)] is True
    assert written[(2, 2)] == 100
    assert written[(2, 3)] == 4000
    assert lamp.is_on is True        # optimistic cache after the device accepted


async def test_switch_rejected_write_raises(hass, loaded):
    entry, ents, t = loaded
    t.reject.add((2, 1))
    with pytest.raises(HomeAssistantError, match="rejected"):
        await ents["1002_switch_2"].async_turn_on()


async def test_button_runs_action(hass, loaded):
    entry, ents, t = loaded
    await ents["1001_button_3_1"].async_press()
    assert [(a.did, a.siid, a.aiid) for a in t.actions] == [("1001", 3, 1)]


async def test_new_device_later_gets_entities(hass, loaded):
    entry, ents, t = loaded
    t.bus.publish(topics.DEVICES, (TransportKind.XIAOMIHUB, [plug_info(did="2002", name="Fan Plug")]))
    await hass.async_block_till_done()
    uids = {e.unique_id for e in hass.config_entries.entities[entry.entry_id]}
    assert "2002_switch_2" in uids


async def test_rooms_become_areas_and_children_link_to_parent(hass, harness):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr

    gw = plug_info(did="900", name="Gateway", extra={"room": "Hall"})
    child = light_info(did="901", parent_did="900", protocol="zigbee", extra={"room": "Bedroom"})
    harness.add(TransportKind.XIAOMIHUB, [gw, child])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    reg = dr.async_get(hass)
    d_gw = reg.async_get_device({(DOMAIN, "900")})
    d_child = reg.async_get_device({(DOMAIN, "901")})
    areas = ar.async_get(hass).areas
    assert areas[d_gw.area_id].name == "Hall"
    assert areas[d_child.area_id].name == "Bedroom"
    assert d_child.via_device_id == d_gw.id
    cinfo = entry.runtime_data.device_info(child)
    assert "via_device" not in cinfo and cinfo["via_device_id"] == d_gw.id


async def test_user_area_choice_is_kept(hass, harness):
    from homeassistant.helpers import device_registry as dr

    harness.add(TransportKind.XIAOMIHUB, [light_info(extra={"room": "Study"})])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    reg = dr.async_get(hass)
    dev = reg.async_get_device({(DOMAIN, "1001")})
    reg.async_update_device(dev.id, area_id="kitchen")
    entry.runtime_data.async_register_device(entry.runtime_data.hub.device("1001"))
    assert dev.area_id == "kitchen"


async def test_poll_once_refreshes_devices_without_push(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [plug_info()], push=False, state={("1002", 3, 2): 5.0})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.state[("1002", 3, 2)] = 77.0
    assert await entry.runtime_data.async_poll_once() == 1
    assert entry.runtime_data.value("1002", 3, 2) == 77.0


async def test_push_device_is_not_polled(hass, loaded):
    entry, ents, t = loaded
    assert await entry.runtime_data.async_poll_once() == 0


async def test_entity_rows_exposes_spec_metadata_for_panel(hass, loaded):
    entry, ents, t = loaded
    rows = {r["key"]: r for r in entry.runtime_data.manager.entity_rows("1001")}
    assert rows["light_2"]["siid"] == 2 and rows["light_2"]["piid"] == 1
    assert rows["light_2"]["entity_id"] == ents["1001_light_2"].entity_id
    assert rows["button_3_1"]["siid"] == 3 and rows["button_3_1"]["aiid"] == 1


async def test_device_payload_reflects_ha_user_name_and_area(hass, loaded):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr

    entry, ents, t = loaded
    reg = dr.async_get(hass)
    ha_dev = reg.async_get_device({(DOMAIN, "1001")})
    area = ar.async_get(hass).async_get_or_create("MasterBedroom")
    reg.async_update_device(ha_dev.id, name_by_user="RenamedLamp", area_id=area.id)
    row = entry.runtime_data.device_payload("1001")
    assert row["name"] == "RenamedLamp"
    assert row["room"] == "MasterBedroom"
    assert ha_dev.id not in str(row)


async def test_refresh_skips_disabled_entities(hass, loaded):
    from homeassistant.helpers import entity_registry as er

    from unihome.core.types import PropKey
    from unihome.transports.central_mips.transport import CentralMipsTransport

    entry, ents, _ = loaded
    rt = entry.runtime_data
    reg = er.async_get(hass)
    # Register 1002 entities in entity_registry and disable switch + indicator light, keep power enabled.
    for key, dis in (("1002_switch_2", er.RegistryEntryDisabler.USER),
                     ("1002_light_4", er.RegistryEntryDisabler.USER),
                     ("1002_sensor_3_2", None)):
        ent = ents[key]
        dom, obj_id = ent.entity_id.split(".", 1)
        reg.async_get_or_create(
            dom, DOMAIN, ent.unique_id, suggested_object_id=obj_id, disabled_by=dis
        )

    active = rt._active_refresh_keys(
        "1002", [PropKey("1002", 2, 1), PropKey("1002", 3, 2), PropKey("1002", 4, 1)]
    )
    assert active == [PropKey("1002", 3, 2)]

    # Verify CentralMipsTransport semaphore capacities match low-latency fan-out & hub read bounds.
    t = CentralMipsTransport(rt.hub.bus)
    assert t._inflight._value == 16
    assert t._read_inflight._value == 3


async def test_superseded_entity_registry_orphans_pruned_safely(hass, harness, monkeypatch):
    from homeassistant.helpers import entity_registry as er

    from custom_components.unihome.entity import _sanitize_entity_name
    from unihome.core.entities import EntityDesc, Platform, PropRef
    from unihome.core.spec import parse_spec
    from unihome.core.types import DeviceInfo

    dev = DeviceInfo(did="fan1", model="zhimi.fan.za5", name="Smart Fan")
    harness.add(TransportKind.XIAOMIHUB, [dev])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:fan:0000A005:zhimi-za5:1",
        "description": "Fan",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:fan:00007808:zhimi-za5:1",
            "description": "Fan",
            "properties": [{
                "iid": 1,
                "type": "urn:miot-spec-v2:property:on:00000006:zhimi-za5:1",
                "description": "On",
                "format": "bool",
                "access": ["read", "write", "notify"],
            }],
        }],
    })
    rt.hub.set_spec("fan1", spec)
    rt.manager._built.pop("fan1", None)

    new_descs = [
        EntityDesc(
            platform=Platform.FAN,
            key="fan_2",
            name="Fan (极客版专享)",
            siid=2,
            props={"on": PropRef(2, 1), "speed": PropRef(2, 2)},
        ),
        EntityDesc(
            platform=Platform.BINARY_SENSOR,
            key="binary_sensor_2_1078",
            name="Mode 字节[0] bit0",
            siid=2,
            props={"value": PropRef(2, 1078)},
            options={"binary_text": True},
        ),
        EntityDesc(
            platform=Platform.BINARY_SENSOR,
            key="binary_sensor_3_1078",
            name="Fault 0:无故障 1-11:硬件异常",
            siid=3,
            props={"value": PropRef(3, 1078)},
        ),
    ]

    async def fake_raw(_did: str):
        return list(new_descs)

    monkeypatch.setattr(rt.manager, "_raw_descriptions", fake_raw)

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create("switch", DOMAIN, "fan1_switch_2_1", suggested_object_id="fan1_on")
    ent_reg.async_get_or_create("select", DOMAIN, "fan1_select_2_2", suggested_object_id="fan1_speed")
    ent_reg.async_get_or_create(
        "binary_sensor", DOMAIN, "fan1_binary_sensor_2_1078", suggested_object_id="fan1_mode_bin"
    )
    ent_reg.async_get_or_create(
        "sensor", DOMAIN, "fan1_sensor_3_1078", suggested_object_id="fan1_fault_num"
    )
    ent_reg.async_get_or_create(
        "sensor", DOMAIN, "fan1_sensor_9_99", suggested_object_id="fan1_unclaimed"
    )
    ent_reg.async_get_or_create(
        "sensor", DOMAIN, "fan1_custom_note", suggested_object_id="fan1_custom"
    )
    ent_reg.async_get_or_create(
        "switch", "other_integration", "fan1_switch_2_1", suggested_object_id="other_ext"
    )

    await rt.manager.async_add_device("fan1")

    # (a) Superseded switch_2_1 / select_2_2 claimed by fan_2 are pruned
    assert ent_reg.async_get("switch.fan1_on") is None
    assert ent_reg.async_get("select.fan1_speed") is None
    # (b) Cross-platform sensor <-> binary_sensor replacements on the same property are pruned
    assert ent_reg.async_get("binary_sensor.fan1_mode_bin") is None
    assert ent_reg.async_get("sensor.fan1_fault_num") is None
    # (c) Unclaimed, custom, and foreign-platform entries are never pruned
    assert ent_reg.async_get("sensor.fan1_unclaimed") is not None
    assert ent_reg.async_get("sensor.fan1_custom") is not None
    assert ent_reg.async_get("switch.other_ext") is not None

    # Resolved names have verbose engineering remarks stripped while keeping meaningful labels
    resolved = {d.key: d.name for d in rt.manager.descs["fan1"]}
    assert resolved["fan_2"] == "Fan"
    assert resolved["binary_sensor_2_1078"] == "Mode"
    assert resolved["binary_sensor_3_1078"] == "Fault"
    assert _sanitize_entity_name("插座开关（极客版：支持本地触发）") == "插座开关"
    assert _sanitize_entity_name("主灯开关 (左)") == "主灯开关 (左)"
