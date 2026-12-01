import asyncio
import json

from unihome.core import bus as busmod
from unihome.core.types import PropKey, PropValue, TransportKind
from unihome.daemon.app import Daemon
from unihome.daemon.demo import LAMP, SENSOR, demo_stack_factory

from .conftest import make_config, until

BASE = "unihome/t"
LIGHT_CFG = "homeassistant/light/t_demo_lamp/light/config"


def disc(broker, topic):
    return json.loads(broker.retained[topic])


async def test_status_online_and_will_registered(daemon, broker):
    assert broker.retained[f"{BASE}/status"] == b"online"
    assert broker.connects[0]["will_topic"] == f"{BASE}/status"


async def test_light_discovery_payload(daemon, broker):
    await until(lambda: LIGHT_CFG in broker.retained)
    p = disc(broker, LIGHT_CFG)
    assert p["unique_id"] == "t_demo_lamp_light"
    assert p["state_topic"] == f"{BASE}/demo_lamp/light/state"
    assert p["command_topic"] == f"{BASE}/demo_lamp/light/set"
    assert p["brightness_command_topic"] == f"{BASE}/demo_lamp/light/brightness/set"
    assert p["brightness_scale"] == 100
    assert p["color_temp_kelvin"] is True and p["min_kelvin"] == 2700 and p["max_kelvin"] == 6500
    assert p["supported_color_modes"] == ["color_temp"]
    assert p["availability_mode"] == "all"
    assert [a["topic"] for a in p["availability"]] == [f"{BASE}/status", f"{BASE}/demo_lamp/availability"]
    assert p["device"]["identifiers"] == ["unihome_demo.lamp"] and p["device"]["manufacturer"] == "Xiaomi"
    assert "token" not in json.dumps(p).lower()


async def test_sensor_and_button_discovery(daemon, broker):
    await until(lambda: "homeassistant/button/t_demo_lamp/identify/config" in broker.retained)
    t = disc(broker, "homeassistant/sensor/t_demo_sensor/temperature/config")
    assert t["device_class"] == "temperature" and t["unit_of_measurement"] == "°C"
    assert t["state_class"] == "measurement" and "command_topic" not in t
    b = disc(broker, "homeassistant/button/t_demo_lamp/identify/config")
    assert b["command_topic"] == f"{BASE}/demo_lamp/identify/press" and b["entity_category"] == "config"
    assert disc(broker, "homeassistant/sensor/t_demo_sensor/battery/config")["entity_category"] == "diagnostic"


async def test_initial_state_and_availability_published(daemon, broker):
    await until(lambda: f"{BASE}/demo_sensor/temperature/state" in broker.retained)
    assert broker.retained[f"{BASE}/demo_sensor/temperature/state"] == b"21.5"
    assert broker.retained[f"{BASE}/demo_lamp/light/state"] == b"OFF"
    assert broker.retained[f"{BASE}/demo_lamp/light/brightness"] == b"50"
    assert broker.retained[f"{BASE}/demo_lamp/light/color_temp"] == b"4000"
    assert broker.retained[f"{BASE}/demo_lamp/availability"] == b"online"


async def test_push_updates_state_and_dedupes(daemon, broker):
    await until(lambda: f"{BASE}/demo_sensor/temperature/state" in broker.retained)
    n0 = len(broker.messages(f"{BASE}/demo_sensor/temperature/state"))
    daemon.hub.push(PropKey(SENSOR, 2, 1), 23.0)
    await until(lambda: broker.retained[f"{BASE}/demo_sensor/temperature/state"] == b"23")
    daemon.hub.push(PropKey(SENSOR, 2, 1), 23.0)    # unchanged: no new publish
    await asyncio.sleep(0.1)
    assert len(broker.messages(f"{BASE}/demo_sensor/temperature/state")) == n0 + 1


async def test_failed_prop_not_published(daemon, broker):
    await until(lambda: f"{BASE}/demo_sensor/temperature/state" in broker.retained)
    daemon.hub.bus.publish(busmod.PROP, PropValue(PropKey(SENSOR, 2, 1), 99, code=-4004))
    await asyncio.sleep(0.1)
    assert broker.retained[f"{BASE}/demo_sensor/temperature/state"] != b"99"


async def test_commands_switch_brightness_ct_and_button(daemon, broker):
    hub = daemon.hub
    await until(lambda: f"{BASE}/demo_lamp/light/state" in broker.retained)
    broker.inject(f"{BASE}/demo_lamp/light/set", "ON")
    await until(lambda: hub.props[PropKey(LAMP, 2, 1)] is True)
    await until(lambda: broker.retained[f"{BASE}/demo_lamp/light/state"] == b"ON")
    broker.inject(f"{BASE}/demo_lamp/light/brightness/set", "80")
    await until(lambda: hub.props[PropKey(LAMP, 2, 2)] == 80)
    broker.inject(f"{BASE}/demo_lamp/light/color_temp/set", "3000")
    await until(lambda: hub.props[PropKey(LAMP, 2, 3)] == 3000)
    broker.inject(f"{BASE}/demo_lamp/identify/press", "PRESS")
    await until(lambda: len(hub.action_calls) == 1)
    assert (hub.action_calls[0].siid, hub.action_calls[0].aiid) == (4, 1)
    assert daemon.metrics.counter_value("unihome_commands_total", {"result": "ok"}) >= 4
    assert daemon.metrics.hist_count("unihome_command_seconds") >= 4


async def test_invalid_and_retained_commands_ignored(daemon, broker):
    hub = daemon.hub
    await until(lambda: f"{BASE}/demo_lamp/light/state" in broker.retained)
    broker.inject(f"{BASE}/demo_lamp/light/set", "banana")
    broker.inject(f"{BASE}/demo_lamp/light/brightness/set", "500")     # outside 0..100
    broker.inject(f"{BASE}/demo_lamp/nothing/set", "ON")                 # unknown entity
    await until(lambda: daemon.metrics.counter_value("unihome_commands_total", {"result": "invalid"}) == 2)
    # a stale retained command is redelivered with retain=1 on reconnect and must be dropped
    broker.retained[f"{BASE}/demo_lamp/light/set"] = b"ON"
    n = len(broker.connects)
    broker.drop_all()
    await until(lambda: len(broker.connects) == n + 1 and daemon.mqtt.connected, timeout=6)
    await asyncio.sleep(0.2)
    assert hub.set_calls == []


async def test_hub_failure_counts_as_error(daemon, broker):
    await until(lambda: f"{BASE}/demo_lamp/light/state" in broker.retained)
    daemon.hub.props.pop(PropKey(LAMP, 2, 2))                           # device rejects with code != 0
    broker.inject(f"{BASE}/demo_lamp/light/brightness/set", "10")
    await until(lambda: daemon.metrics.counter_value("unihome_commands_total", {"result": "error"}) == 1)


async def test_availability_events_any_source_online(daemon, broker):
    bus = daemon.hub.bus
    topic = f"{BASE}/demo_lamp/availability"
    await until(lambda: topic in broker.retained)
    bus.publish(busmod.AVAILABILITY, (LAMP, True, TransportKind.MIIO_LAN))
    bus.publish(busmod.AVAILABILITY, (LAMP, False, TransportKind.XIAOMIHUB))
    await asyncio.sleep(0.1)
    assert broker.retained[topic] == b"online"            # miio still sees it
    bus.publish(busmod.AVAILABILITY, (LAMP, False, TransportKind.MIIO_LAN))
    await until(lambda: broker.retained[topic] == b"offline")


async def test_ha_birth_republishes_discovery(daemon, broker):
    await until(lambda: LIGHT_CFG in broker.retained)
    del broker.retained[LIGHT_CFG]
    broker.inject("homeassistant/status", "online")
    await until(lambda: LIGHT_CFG in broker.retained)


async def test_reconnect_republishes_everything(daemon, broker):
    await until(lambda: LIGHT_CFG in broker.retained)
    broker.retained.clear()
    broker.drop_all()
    await until(lambda: LIGHT_CFG in broker.retained and broker.retained.get(f"{BASE}/status") == b"online",
                timeout=6)


async def test_device_removed_clears_discovery(daemon, broker):
    await until(lambda: "homeassistant/sensor/t_demo_sensor/temperature/config" in broker.retained)
    daemon.hub.devices = [d for d in daemon.hub.devices if d.did != SENSOR]
    daemon.hub.bus.publish(busmod.DEVICES, (TransportKind.XIAOMIHUB, daemon.hub.devices))
    await until(lambda: "homeassistant/sensor/t_demo_sensor/temperature/config" not in broker.retained)
    assert LIGHT_CFG in broker.retained


async def test_clean_stop_publishes_offline(broker):
    d = Daemon(make_config(broker), stack_factory=demo_stack_factory)
    await d.start()
    await until(lambda: broker.retained.get(f"{BASE}/status") == b"online")
    await d.stop()
    assert broker.retained[f"{BASE}/status"] == b"offline"


async def test_config_overrides_entities_name_ignore_and_bad_entities(broker):
    cfg = make_config(broker, devices=[
        {"did": LAMP, "name": "Reading lamp", "room": "Study", "entities": [
            {"component": "switch", "object_id": "Main Power", "name": "Power", "siid": 2, "piid": 1},
            {"component": "switch", "object_id": "bad"},                         # missing siid/piid
            {"component": "teapot", "object_id": "x", "siid": 1, "piid": 1},     # unknown component
        ]},
        {"did": SENSOR, "ignore": True},
    ])
    d = Daemon(cfg, stack_factory=demo_stack_factory)
    await d.start()
    try:
        topic = "homeassistant/switch/t_demo_lamp/main_power/config"
        await until(lambda: topic in broker.retained)
        p = disc(broker, topic)
        assert p["device"]["name"] == "Reading lamp" and p["device"]["suggested_area"] == "Study"
        assert not any("bad" in t or "teapot" in t for t in broker.retained)
        assert not any("demo_sensor" in t for t in broker.retained)          # ignored
        assert "homeassistant/light/t_demo_lamp/light/config" not in broker.retained  # replaced
        broker.inject(f"{BASE}/demo_lamp/main_power/set", "ON")
        await until(lambda: d.hub.props[PropKey(LAMP, 2, 1)] is True)
    finally:
        await d.stop()


async def test_state_dedup_race_keeps_latest(daemon, broker):
    """D1: pushes v1, v2, v1 with a slow v2 publish must end retained as v1."""
    topic = f"{BASE}/demo_sensor/temperature/state"
    await until(lambda: topic in broker.retained)
    br = daemon.bridge
    real = br.mqtt.publish
    gate = asyncio.Event()

    async def slow(t, payload, **kw):
        if t == topic and payload == "2":
            await gate.wait()
        return await real(t, payload, **kw)

    br.mqtt.publish = slow
    try:
        await br._pub_state(topic, "1")
        b = asyncio.create_task(br._pub_state(topic, "2"))
        await asyncio.sleep(0.02)
        c = asyncio.create_task(br._pub_state(topic, "1"))
        await asyncio.sleep(0.02)
        gate.set()
        await asyncio.gather(b, c)
    finally:
        br.mqtt.publish = real
    await until(lambda: broker.retained[topic] == b"1")
    assert br._last[topic] == "1"


async def test_state_publish_failure_rolls_back(daemon, broker):
    topic = f"{BASE}/demo_sensor/temperature/state"
    await until(lambda: topic in broker.retained)
    br = daemon.bridge
    real = br.mqtt.publish
    before = br._last.get(topic)

    async def fail(t, payload, **kw):
        return False

    br.mqtt.publish = fail
    try:
        await br._pub_state(topic, "77")
    finally:
        br.mqtt.publish = real
    assert br._last.get(topic) == before


async def test_commands_for_one_device_run_in_order(daemon, broker):
    """D2: ON then OFF must reach the device as ON, OFF even if ON is slow."""
    hub = daemon.hub
    await until(lambda: f"{BASE}/demo_lamp/light/state" in broker.retained)
    real = hub.set_props
    applied = []

    async def slow_first(values):
        values = list(values)
        if values[0].value is True:
            await asyncio.sleep(0.15)
        applied.append(values[0].value)
        return await real(values)

    hub.set_props = slow_first
    try:
        broker.inject(f"{BASE}/demo_lamp/light/set", "ON")
        broker.inject(f"{BASE}/demo_lamp/light/set", "OFF")
        await until(lambda: len(applied) == 2)
    finally:
        hub.set_props = real
    assert applied == [True, False]
    assert hub.props[PropKey(LAMP, 2, 1)] is False
