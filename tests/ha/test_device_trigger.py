"""Event platform + device triggers from spec events and catalog actions (PARITY P1-3)."""
from __future__ import annotations

import pytest

from unihome.ble import catalog as ble_catalog
from unihome.core import bus as topics
from unihome.core.types import DeviceInfo, Event, TransportKind
from unihome.transports.gateway_root.converters import catalog, zigbee

NS = "miot-spec-v2"
BTN_URN = f"urn:{NS}:device:switch-sensor:0000A00E:fake-btn:1"
BTN = {"type": BTN_URN, "description": "Button", "services": [
    {"iid": 2, "type": f"urn:{NS}:service:switch-sensor:00007828:fake:1", "description": "Button",
     "properties": [], "actions": [],
     "events": [
         {"iid": 1, "type": f"urn:{NS}:event:click:00005007:fake:1", "description": "Click", "arguments": []},
         {"iid": 2, "type": f"urn:{NS}:event:double-click:00005008:fake:1", "description": "Double Click",
          "arguments": []},
     ]},
]}


@pytest.fixture
async def loaded(hass, harness, spec_loader):
    spec_loader.add(BTN)
    harness.add(TransportKind.XIAOMIHUB,
                [DeviceInfo(did="4001", model="fake.btn.v1", name="Button", urn=BTN_URN)])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    return entry, harness.transports[TransportKind.XIAOMIHUB]


def _device_id(hass, did):
    from homeassistant.helpers import device_registry as dr

    dev = dr.async_get(hass).async_get_device({("unihome", did)})
    assert dev is not None
    return dev.id


async def test_spec_event_triggers(hass, loaded):
    from custom_components.unihome import device_trigger as dt

    entry, t = loaded
    dev_id = _device_id(hass, "4001")
    trig = await dt.async_get_triggers(hass, dev_id)
    pairs = {(x["subtype"], x["type"]) for x in trig}
    assert ("event_2_1", "click") in pairs and ("event_2_2", "double-click") in pairs
    assert all(x["domain"] == "unihome" and x["platform"] == "device" for x in trig)

    cfg = await dt.async_validate_trigger_config(hass, {"platform": "device", "domain": "unihome",
                                                        "device_id": dev_id, "type": "double-click",
                                                        "subtype": "event_2_2"})
    fired = []
    unsub = await dt.async_attach_trigger(hass, cfg, fired.append, {"trigger_id": "t1"})
    t.bus.publish(topics.EVENT, Event("4001", 2, 1, []))
    t.bus.publish(topics.EVENT, Event("4001", 2, 2, [{"piid": 1, "value": 7}]))
    await hass.async_block_till_done()
    assert len(fired) == 1
    tr = fired[0]["trigger"]
    assert tr["type"] == "double-click" and tr["did"] == "4001" and tr["arg_1"] == 7
    assert tr["trigger_id"] == "t1"
    unsub()
    t.bus.publish(topics.EVENT, Event("4001", 2, 2, []))
    await hass.async_block_till_done()
    assert len(fired) == 1

    with pytest.raises(dt.InvalidDeviceAutomationConfig):
        await dt.async_validate_trigger_config(hass, {"platform": "device", "domain": "unihome",
                                                      "device_id": dev_id, "type": "nope",
                                                      "subtype": "event_2_2"})
    assert await dt.async_get_triggers(hass, "no-such-device") == []


async def test_spec_event_entity(hass, loaded, harness):
    entry, t = loaded
    ents = {e.unique_id: e for e in hass.config_entries.entities[entry.entry_id]}
    ev = ents["4001_event_2_1"]
    assert ev._attr_event_types == ["click"]
    t.bus.publish(topics.EVENT, Event("4001", 2, 1, [{"piid": 3, "value": 1}]))
    await hass.async_block_till_done()
    etype, attrs = ev.last_event
    assert attrs.pop("received_at")        # receive time (R4 P1-7)
    assert (etype, attrs) == ("click", {"arguments": [{"piid": 3, "value": 1}], "arg_3": 1})


async def test_catalog_action_triggers(hass, loaded):
    """Catalog action entities (XG3 Zigbee) produce typed triggers and typed events."""
    from custom_components.unihome import device_trigger as dt
    from custom_components.unihome.event import UniHomeEvent

    entry, t = loaded
    rt = entry.runtime_data
    action = next(e for e in zigbee.entities_for("lumi.sensor_cube") if e.key == "action")
    rt.manager.descs["4001"] = [action]           # as the hub would describe a cube
    dev_id = _device_id(hass, "4001")
    types = {x["type"] for x in await dt.async_get_triggers(hass, dev_id)}
    assert {"flip90", "tap", "shake", "rotate"} <= types

    fired = []
    cfg = {"platform": "device", "domain": "unihome", "device_id": dev_id,
           "type": "flip90", "subtype": "action"}
    unsub = await dt.async_attach_trigger(hass, await dt.async_validate_trigger_config(hass, cfg),
                                          fired.append)
    evs = zigbee.decode_event({"cmd": "report", "did": "4001",
                               "params": [{"res_name": "13.1.85", "value": 0x40 | (1 << 3) | 2}]},
                              model="lumi.sensor_cube")
    evs += zigbee.decode_event({"cmd": "report", "did": "4001",
                                "params": [{"res_name": "13.1.85", "value": 0}]}, model="lumi.sensor_cube")
    for e in evs:
        t.bus.publish(topics.EVENT, e)
    await hass.async_block_till_done()
    assert len(fired) == 1
    assert fired[0]["trigger"]["from_side"] == 1 and fired[0]["trigger"]["to_side"] == 2
    unsub()

    ent = UniHomeEvent(rt, rt.hub.device("4001"), action)
    assert "flip90" in ent._attr_event_types
    assert ent._handle_event(evs[1]) and ent.last_event[0] == "shake"
    assert not ent._handle_event(Event("4001", 9, 9, []))


async def test_ble_action_types_from_type_arg(hass, loaded):
    from custom_components.unihome.event import resolve_event_type

    action = next(e for e in ble_catalog.ble_entities(5480) if e.key == "action")
    assert resolve_event_type(action, Event("x", 6, 2, [{"piid": 1, "value": "button_1_hold"}])) == "button_1_hold"
    assert resolve_event_type(action, Event("x", 6, 2, [{"piid": 1, "value": "bogus"}])) is None
    # the MIoT event of the same button carries the catalog name as an action arg
    assert resolve_event_type(action, Event("x", 2, 2, [{"action": "button_1_double"}])) == "button_1_double"
    # a MIoT event ref with exactly one mapped type needs no args
    assert resolve_event_type(action, Event("x", 2, 3, [])) == "button_1_hold"
    assert catalog.load().profile(5480) is not None
