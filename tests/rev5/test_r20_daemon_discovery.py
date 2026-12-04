"""Tests for UniHome R20: Daemon HA MQTT Discovery + state + commands for climate, fan, cover, vacuum."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from typing import Any

import pytest

from tests.daemon.conftest import make_config, until
from tests.daemon.fake_broker import FakeBroker
from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.entities import ActionRef, EntityDesc, Platform, PropRef
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.daemon.app import Daemon
from unihome.daemon.config import Config

BASE = "unihome/t"


@pytest.fixture
async def broker():
    b = FakeBroker()
    await b.start()
    yield b
    await b.stop()


def _disc(broker, topic: str) -> dict[str, Any]:
    return json.loads(broker.retained[topic])


class _RichFakeHub:
    """In-memory HubLike supporting EntityDesc/dict entities, props, and actions."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.started = False
        self.devices: list[DeviceInfo] = []
        self.entities_map: dict[str, list[Any]] = {}
        self.specs_map: dict[str, Any] = {}
        self.props: dict[PropKey, Any] = {}
        self.set_calls: list[list[PropValue]] = []
        self.action_calls: list[ActionCall] = []
        self.force_write_code: int | None = None

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        return [
            PropValue(k, self.props.get(k), 0 if k in self.props else -4001, source=TransportKind.MIIO_LAN)
            for k in keys
        ]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        vals = list(values)
        self.set_calls.append(vals)
        if self.force_write_code is not None:
            return [PropValue(v.key, v.value, code=self.force_write_code, source=TransportKind.MIIO_LAN) for v in vals]
        out: list[PropValue] = []
        for v in vals:
            ok = v.key in self.props
            if ok:
                self.props[v.key] = v.value
                self.bus.publish(busmod.PROP, PropValue(v.key, v.value, source=TransportKind.MIIO_LAN))
            out.append(PropValue(v.key, v.value, 0 if ok else -4001, source=TransportKind.MIIO_LAN))
        return out

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        self.action_calls.append(call)
        return {"code": 0, "out": []}

    def entities_for(self, dev: DeviceInfo) -> list[Any]:
        return list(self.entities_map.get(dev.did, ()))

    def spec_for(self, did: str) -> Any:
        return self.specs_map.get(did)

    def push(self, key: PropKey, value: Any) -> None:
        self.props[key] = value
        self.bus.publish(busmod.PROP, PropValue(key, value, source=TransportKind.MIIO_LAN))


def _make_ac_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:air-conditioner:0000A004:test-ac1:1",
            "description": "Test AC",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:air-conditioner:0000780F:test-ac1:1",
                    "description": "Air Conditioner",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:test-ac1:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:mode:00000008:test-ac1:1",
                            "description": "Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Auto"},
                                {"value": 1, "description": "Cool"},
                                {"value": 2, "description": "Dry"},
                                {"value": 3, "description": "Heat"},
                                {"value": 4, "description": "Fan"},
                            ],
                        },
                        {
                            "iid": 3,
                            "type": "urn:miot-spec-v2:property:target-temperature:00000021:test-ac1:1",
                            "description": "Target Temperature",
                            "format": "float",
                            "access": ["read", "write", "notify"],
                            "unit": "celsius",
                            "value-range": [16.0, 30.0, 0.5],
                        },
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:fan-control:00007809:test-ac1:1",
                    "description": "Fan Control",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:fan-level:00000016:test-ac1:1",
                            "description": "Fan Level",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Auto"},
                                {"value": 1, "description": "Low"},
                                {"value": 2, "description": "Medium"},
                                {"value": 3, "description": "High"},
                            ],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:vertical-swing:00000018:test-ac1:1",
                            "description": "Vertical Swing",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:environment:0000780A:test-ac1:1",
                    "description": "Environment",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:temperature:00000020:test-ac1:1",
                            "description": "Temperature",
                            "format": "float",
                            "access": ["read", "notify"],
                            "unit": "celsius",
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:relative-humidity:0000000C:test-ac1:1",
                            "description": "Relative Humidity",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "unit": "percentage",
                        },
                    ],
                },
            ],
        }
    )


def _make_fan_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:fan:0000A005:test-fan1:1",
            "description": "Test Fan",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:fan:00007808:test-fan1:1",
                    "description": "Fan",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:test-fan1:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:stepless-fan-level:00000027:test-fan1:1",
                            "description": "Speed",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-range": [1, 100, 1],
                        },
                        {
                            "iid": 3,
                            "type": "urn:miot-spec-v2:property:horizontal-swing:00000017:test-fan1:1",
                            "description": "Horizontal Swing",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                        {
                            "iid": 4,
                            "type": "urn:miot-spec-v2:property:mode:00000008:test-fan1:1",
                            "description": "Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Straight Wind"},
                                {"value": 1, "description": "Natural Wind"},
                                {"value": 2, "description": "Sleep"},
                            ],
                        },
                    ],
                }
            ],
        }
    )


def _make_cover_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:curtain:0000A00C:test-curtain1:1",
            "description": "Test Curtain",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:curtain:00007816:test-curtain1:1",
                    "description": "Curtain",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:motor-control:00000038:test-curtain1:1",
                            "description": "Motor Control",
                            "format": "uint8",
                            "access": ["write"],
                            "value-list": [
                                {"value": 0, "description": "Pause"},
                                {"value": 1, "description": "Open"},
                                {"value": 2, "description": "Close"},
                            ],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:target-position:0000003A:test-curtain1:1",
                            "description": "Target Position",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-range": [0, 100, 1],
                        },
                        {
                            "iid": 3,
                            "type": "urn:miot-spec-v2:property:current-position:00000039:test-curtain1:1",
                            "description": "Current Position",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "value-range": [0, 100, 1],
                        },
                        {
                            "iid": 4,
                            "type": "urn:miot-spec-v2:property:status:00000007:test-curtain1:1",
                            "description": "Status",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Stopped"},
                                {"value": 1, "description": "Opening"},
                                {"value": 2, "description": "Closing"},
                            ],
                        },
                    ],
                }
            ],
        }
    )


def _make_vacuum_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:vacuum:0000A006:test-vac1:1",
            "description": "Test Vacuum",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:vacuum:00007810:test-vac1:1",
                    "description": "Robot Cleaner",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:status:00000007:test-vac1:1",
                            "description": "Status",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "value-list": [
                                {"value": 1, "description": "Idle"},
                                {"value": 2, "description": "Sweeping"},
                                {"value": 3, "description": "Paused"},
                                {"value": 4, "description": "Charging"},
                                {"value": 5, "description": "Go Charging"},
                                {"value": 6, "description": "Error"},
                            ],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:fan-level:00000016:test-vac1:1",
                            "description": "Suction Level",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Silent"},
                                {"value": 1, "description": "Standard"},
                                {"value": 2, "description": "Strong"},
                                {"value": 3, "description": "Turbo"},
                            ],
                        },
                    ],
                    "actions": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:action:start-sweep:00002804:test-vac1:1",
                            "description": "Start Sweep",
                            "in": [],
                            "out": [],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:action:stop-sweeping:00002805:test-vac1:1",
                            "description": "Stop Sweeping",
                            "in": [],
                            "out": [],
                        },
                        {
                            "iid": 3,
                            "type": "urn:miot-spec-v2:action:pause-sweeping:0000280C:test-vac1:1",
                            "description": "Pause Sweeping",
                            "in": [],
                            "out": [],
                        },
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:battery:00007805:test-vac1:1",
                    "description": "Battery",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:battery-level:00000014:test-vac1:1",
                            "description": "Battery Level",
                            "format": "uint8",
                            "access": ["read", "notify"],
                            "unit": "percentage",
                        }
                    ],
                    "actions": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:action:start-charge:00002802:test-vac1:1",
                            "description": "Start Charge",
                            "in": [],
                            "out": [],
                        }
                    ],
                },
            ],
        }
    )


async def test_climate_discovery_state_and_commands(broker) -> None:
    hub_box: list[_RichFakeHub] = []

    async def factory(_cfg: Config) -> tuple[EventBus, _RichFakeHub]:
        bus = EventBus()
        hub = _RichFakeHub(bus)
        did = "ac.1"
        hub.devices = [DeviceInfo(did, "test.ac.v1", "Living Room AC", protocol="wifi", online=True)]
        hub.specs_map[did] = _make_ac_spec()
        hub.entities_map[did] = [
            EntityDesc(
                platform=Platform.CLIMATE,
                key="climate_2",
                name="Living Room AC",
                siid=2,
                unit="°C",
                props={
                    "on": PropRef(2, 1),
                    "mode": PropRef(2, 2),
                    "target_temperature": PropRef(2, 3),
                    "fan_level": PropRef(3, 1),
                    "swing": PropRef(3, 2),
                    "current_temperature": PropRef(4, 1),
                    "current_humidity": PropRef(4, 2),
                },
                options={
                    "temp_range": (16.0, 30.0, 0.5),
                    "hvac_modes": ["Auto", "Cool", "Dry", "Heat", "Fan"],
                    "fan_modes": ["Auto", "Low", "Medium", "High"],
                },
                primary=True,
            )
        ]
        hub.props = {
            PropKey(did, 2, 1): False,
            PropKey(did, 2, 2): 1,       # Cool, but on=False -> mode state must be "off"
            PropKey(did, 2, 3): 25.5,
            PropKey(did, 3, 1): 2,       # Medium
            PropKey(did, 3, 2): True,
            PropKey(did, 4, 1): 27.2,
            PropKey(did, 4, 2): 54,
        }
        hub_box.append(hub)
        return bus, hub

    d = Daemon(make_config(broker), stack_factory=factory)
    await d.start()
    try:
        cfg_topic = "homeassistant/climate/t_ac_1/climate_2/config"
        await until(lambda: cfg_topic in broker.retained)
        p = _disc(broker, cfg_topic)
        assert p["unique_id"] == "t_ac_1_climate_2"
        assert p["device"]["identifiers"] == ["unihome_ac.1"]
        assert p["availability_mode"] == "all"
        assert p["modes"] == ["off", "auto", "cool", "dry", "heat", "fan_only"]
        assert p["mode_state_topic"] == f"{BASE}/ac_1/climate_2/mode"
        assert p["mode_command_topic"] == f"{BASE}/ac_1/climate_2/mode/set"
        assert p["power_command_topic"] == f"{BASE}/ac_1/climate_2/power/set"
        assert p["temperature_state_topic"] == f"{BASE}/ac_1/climate_2/temperature"
        assert p["temperature_command_topic"] == f"{BASE}/ac_1/climate_2/temperature/set"
        assert p["min_temp"] == 16 and p["max_temp"] == 30 and p["temp_step"] == 0.5
        assert p["temperature_unit"] == "C"
        assert p["current_temperature_topic"] == f"{BASE}/ac_1/climate_2/current_temperature"
        assert p["current_humidity_topic"] == f"{BASE}/ac_1/climate_2/current_humidity"
        assert p["fan_mode_state_topic"] == f"{BASE}/ac_1/climate_2/fan_mode"
        assert p["fan_mode_command_topic"] == f"{BASE}/ac_1/climate_2/fan_mode/set"
        assert p["fan_modes"] == ["Auto", "Low", "Medium", "High"]
        assert p["swing_mode_state_topic"] == f"{BASE}/ac_1/climate_2/swing_mode"
        assert p["swing_mode_command_topic"] == f"{BASE}/ac_1/climate_2/swing_mode/set"

        # Initial state: on=False overrides mode=1 -> "off"
        await until(lambda: f"{BASE}/ac_1/climate_2/mode" in broker.retained)
        assert broker.retained[f"{BASE}/ac_1/climate_2/mode"] == b"off"
        assert broker.retained[f"{BASE}/ac_1/climate_2/temperature"] == b"25.5"
        assert broker.retained[f"{BASE}/ac_1/climate_2/current_temperature"] == b"27.2"
        assert broker.retained[f"{BASE}/ac_1/climate_2/current_humidity"] == b"54"
        assert broker.retained[f"{BASE}/ac_1/climate_2/fan_mode"] == b"Medium"
        assert broker.retained[f"{BASE}/ac_1/climate_2/swing_mode"] == b"on"

        hub = hub_box[0]
        # Turning on via device push restores cached mode ("cool")
        hub.push(PropKey("ac.1", 2, 1), True)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/mode"] == b"cool")

        # Command: mode/set -> "heat" sets on=True and mode=3
        broker.inject(f"{BASE}/ac_1/climate_2/mode/set", "heat")
        await until(lambda: hub.props[PropKey("ac.1", 2, 2)] == 3)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/mode"] == b"heat")

        # Command: mode/set -> "off" sets on=False
        broker.inject(f"{BASE}/ac_1/climate_2/mode/set", "off")
        await until(lambda: hub.props[PropKey("ac.1", 2, 1)] is False)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/mode"] == b"off")

        # Command: power/set -> "ON" restores "heat"
        broker.inject(f"{BASE}/ac_1/climate_2/power/set", "ON")
        await until(lambda: hub.props[PropKey("ac.1", 2, 1)] is True)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/mode"] == b"heat")

        # Command: temperature/set, fan_mode/set, swing_mode/set
        broker.inject(f"{BASE}/ac_1/climate_2/temperature/set", "22.5")
        await until(lambda: hub.props[PropKey("ac.1", 2, 3)] == 22.5)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/temperature"] == b"22.5")

        broker.inject(f"{BASE}/ac_1/climate_2/fan_mode/set", "High")
        await until(lambda: hub.props[PropKey("ac.1", 3, 1)] == 3)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/fan_mode"] == b"High")

        broker.inject(f"{BASE}/ac_1/climate_2/swing_mode/set", "off")
        await until(lambda: hub.props[PropKey("ac.1", 3, 2)] is False)
        await until(lambda: broker.retained[f"{BASE}/ac_1/climate_2/swing_mode"] == b"off")

        # Invalid commands rejected with invalid metric
        inv0 = d.metrics.counter_value("unihome_commands_total", {"result": "invalid"})
        broker.inject(f"{BASE}/ac_1/climate_2/mode/set", "warp_drive")
        broker.inject(f"{BASE}/ac_1/climate_2/temperature/set", "42")
        broker.inject(f"{BASE}/ac_1/climate_2/fan_mode/set", "Jet")
        await until(lambda: d.metrics.counter_value("unihome_commands_total", {"result": "invalid"}) == inv0 + 3)

        # Stale retained command redelivered on reconnect must be ignored
        broker.retained[f"{BASE}/ac_1/climate_2/mode/set"] = b"cool"
        n_conn = len(broker.connects)
        broker.drop_all()
        await until(lambda: len(broker.connects) == n_conn + 1 and d.mqtt.connected, timeout=6)
        await asyncio.sleep(0.15)
        assert hub.props[PropKey("ac.1", 2, 2)] == 3
    finally:
        await d.stop()


async def test_fan_discovery_state_and_commands(broker) -> None:
    hub_box: list[_RichFakeHub] = []

    async def factory(_cfg: Config) -> tuple[EventBus, _RichFakeHub]:
        bus = EventBus()
        hub = _RichFakeHub(bus)
        did = "fan.1"
        hub.devices = [DeviceInfo(did, "test.fan.v1", "Standing Fan", protocol="wifi", online=True)]
        hub.specs_map[did] = _make_fan_spec()
        hub.entities_map[did] = [
            EntityDesc(
                platform=Platform.FAN,
                key="fan_2",
                name="Standing Fan",
                siid=2,
                props={
                    "on": PropRef(2, 1),
                    "speed": PropRef(2, 2),
                    "swing": PropRef(2, 3),
                    "mode": PropRef(2, 4),
                },
                options={
                    "speed_range": (1, 100),
                    "modes": ["Straight Wind", "Natural Wind", "Sleep"],
                },
                primary=True,
            )
        ]
        hub.props = {
            PropKey(did, 2, 1): True,
            PropKey(did, 2, 2): 40,
            PropKey(did, 2, 3): False,
            PropKey(did, 2, 4): 0,
        }
        hub_box.append(hub)
        return bus, hub

    d = Daemon(make_config(broker), stack_factory=factory)
    await d.start()
    try:
        cfg_topic = "homeassistant/fan/t_fan_1/fan_2/config"
        await until(lambda: cfg_topic in broker.retained)
        p = _disc(broker, cfg_topic)
        assert p["state_topic"] == f"{BASE}/fan_1/fan_2/state"
        assert p["command_topic"] == f"{BASE}/fan_1/fan_2/set"
        assert p["percentage_state_topic"] == f"{BASE}/fan_1/fan_2/percentage"
        assert p["percentage_command_topic"] == f"{BASE}/fan_1/fan_2/percentage/set"
        assert p["oscillation_state_topic"] == f"{BASE}/fan_1/fan_2/oscillation"
        assert p["oscillation_command_topic"] == f"{BASE}/fan_1/fan_2/oscillation/set"
        assert p["payload_oscillation_on"] == "ON"
        assert p["payload_oscillation_off"] == "OFF"
        assert p["preset_mode_state_topic"] == f"{BASE}/fan_1/fan_2/preset_mode"
        assert p["preset_mode_command_topic"] == f"{BASE}/fan_1/fan_2/preset_mode/set"
        assert p["preset_modes"] == ["Straight Wind", "Natural Wind", "Sleep"]

        await until(lambda: f"{BASE}/fan_1/fan_2/percentage" in broker.retained)
        assert broker.retained[f"{BASE}/fan_1/fan_2/state"] == b"ON"
        assert broker.retained[f"{BASE}/fan_1/fan_2/percentage"] == b"40"
        assert broker.retained[f"{BASE}/fan_1/fan_2/oscillation"] == b"OFF"
        assert broker.retained[f"{BASE}/fan_1/fan_2/preset_mode"] == b"Straight Wind"

        hub = hub_box[0]
        # Set percentage -> updates speed & ensures on=True
        broker.inject(f"{BASE}/fan_1/fan_2/percentage/set", "75")
        await until(lambda: hub.props[PropKey("fan.1", 2, 2)] == 75)
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/percentage"] == b"75")

        # Set percentage 0 -> turns fan off, percentage state becomes 0
        broker.inject(f"{BASE}/fan_1/fan_2/percentage/set", "0")
        await until(lambda: hub.props[PropKey("fan.1", 2, 1)] is False)
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/state"] == b"OFF")
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/percentage"] == b"0")

        # Turn back ON -> percentage reflects cached speed 75
        broker.inject(f"{BASE}/fan_1/fan_2/set", "ON")
        await until(lambda: hub.props[PropKey("fan.1", 2, 1)] is True)
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/percentage"] == b"75")

        # Oscillation & preset mode
        broker.inject(f"{BASE}/fan_1/fan_2/oscillation/set", "ON")
        await until(lambda: hub.props[PropKey("fan.1", 2, 3)] is True)
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/oscillation"] == b"ON")

        broker.inject(f"{BASE}/fan_1/fan_2/preset_mode/set", "Natural Wind")
        await until(lambda: hub.props[PropKey("fan.1", 2, 4)] == 1)
        await until(lambda: broker.retained[f"{BASE}/fan_1/fan_2/preset_mode"] == b"Natural Wind")

        # Invalid percentage & preset rejected
        inv0 = d.metrics.counter_value("unihome_commands_total", {"result": "invalid"})
        broker.inject(f"{BASE}/fan_1/fan_2/percentage/set", "105")
        broker.inject(f"{BASE}/fan_1/fan_2/preset_mode/set", "Hurricane")
        await until(lambda: d.metrics.counter_value("unihome_commands_total", {"result": "invalid"}) == inv0 + 2)
    finally:
        await d.stop()


async def test_cover_discovery_state_and_commands(broker) -> None:
    hub_box: list[_RichFakeHub] = []

    async def factory(_cfg: Config) -> tuple[EventBus, _RichFakeHub]:
        bus = EventBus()
        hub = _RichFakeHub(bus)
        did = "curtain.1"
        hub.devices = [DeviceInfo(did, "test.curtain.v1", "Bedroom Curtain", protocol="zigbee", online=True)]
        hub.specs_map[did] = _make_cover_spec()
        hub.entities_map[did] = [
            EntityDesc(
                platform=Platform.COVER,
                key="cover_2",
                name="Bedroom Curtain",
                siid=2,
                device_class="curtain",
                props={
                    "motor": PropRef(2, 1),
                    "target_position": PropRef(2, 2),
                    "position": PropRef(2, 3),
                    "status": PropRef(2, 4),
                },
                options={
                    "motor_values": {"open": 1, "close": 2, "stop": 0},
                    "position_range": (0, 100),
                },
                primary=True,
            )
        ]
        hub.props = {
            PropKey(did, 2, 1): 0,
            PropKey(did, 2, 2): 0,
            PropKey(did, 2, 3): 0,
            PropKey(did, 2, 4): 0,  # Stopped at position 0 -> "closed"
        }
        hub_box.append(hub)
        return bus, hub

    d = Daemon(make_config(broker), stack_factory=factory)
    await d.start()
    try:
        cfg_topic = "homeassistant/cover/t_curtain_1/cover_2/config"
        await until(lambda: cfg_topic in broker.retained)
        p = _disc(broker, cfg_topic)
        assert p["device_class"] == "curtain"
        assert p["state_topic"] == f"{BASE}/curtain_1/cover_2/state"
        assert p["command_topic"] == f"{BASE}/curtain_1/cover_2/set"
        assert p["payload_open"] == "OPEN"
        assert p["payload_close"] == "CLOSE"
        assert p["payload_stop"] == "STOP"
        assert p["position_topic"] == f"{BASE}/curtain_1/cover_2/position"
        assert p["set_position_topic"] == f"{BASE}/curtain_1/cover_2/position/set"
        assert p["position_open"] == 100
        assert p["position_closed"] == 0

        await until(lambda: f"{BASE}/curtain_1/cover_2/state" in broker.retained)
        assert broker.retained[f"{BASE}/curtain_1/cover_2/position"] == b"0"
        assert broker.retained[f"{BASE}/curtain_1/cover_2/state"] == b"closed"

        hub = hub_box[0]
        # Device pushes status=Opening, then position=65 & status=Stopped -> "opening" then "open"
        hub.push(PropKey("curtain.1", 2, 4), 1)
        await until(lambda: broker.retained[f"{BASE}/curtain_1/cover_2/state"] == b"opening")
        hub.push(PropKey("curtain.1", 2, 3), 65)
        hub.push(PropKey("curtain.1", 2, 4), 0)
        await until(lambda: broker.retained[f"{BASE}/curtain_1/cover_2/position"] == b"65")
        await until(lambda: broker.retained[f"{BASE}/curtain_1/cover_2/state"] == b"open")

        # Commands OPEN / CLOSE / STOP / position
        broker.inject(f"{BASE}/curtain_1/cover_2/set", "OPEN")
        await until(lambda: hub.props[PropKey("curtain.1", 2, 1)] == 1)
        broker.inject(f"{BASE}/curtain_1/cover_2/set", "CLOSE")
        await until(lambda: hub.props[PropKey("curtain.1", 2, 1)] == 2)
        broker.inject(f"{BASE}/curtain_1/cover_2/set", "STOP")
        await until(lambda: hub.props[PropKey("curtain.1", 2, 1)] == 0)
        broker.inject(f"{BASE}/curtain_1/cover_2/position/set", "42")
        await until(lambda: hub.props[PropKey("curtain.1", 2, 2)] == 42)

        # Invalid cover command & out-of-range position
        inv0 = d.metrics.counter_value("unihome_commands_total", {"result": "invalid"})
        broker.inject(f"{BASE}/curtain_1/cover_2/set", "TILT")
        broker.inject(f"{BASE}/curtain_1/cover_2/position/set", "150")
        await until(lambda: d.metrics.counter_value("unihome_commands_total", {"result": "invalid"}) == inv0 + 2)
    finally:
        await d.stop()


async def test_vacuum_discovery_state_and_commands_with_and_without_extras(broker) -> None:
    hub_box: list[_RichFakeHub] = []

    async def factory(_cfg: Config) -> tuple[EventBus, _RichFakeHub]:
        bus = EventBus()
        hub = _RichFakeHub(bus)
        did_full = "vac.full"
        did_min = "vac.min"
        hub.devices = [
            DeviceInfo(did_full, "test.vac.v1", "RoboVac", protocol="wifi", online=True),
            DeviceInfo(did_min, "test.vac.v2", "SimpleVac", protocol="wifi", online=True),
        ]
        hub.specs_map[did_full] = _make_vacuum_spec()
        hub.entities_map[did_full] = [
            EntityDesc(
                platform=Platform.VACUUM,
                key="vacuum_2",
                name="RoboVac",
                siid=2,
                props={
                    "status": PropRef(2, 1),
                    "fan_level": PropRef(2, 2),
                    "battery": PropRef(3, 1),
                },
                actions={
                    "start": ActionRef(2, 1),
                    "stop": ActionRef(2, 2),
                    "pause": ActionRef(2, 3),
                    "dock": ActionRef(3, 1),
                    "locate": ActionRef(4, 1),
                },
                options={"fan_speeds": ["Silent", "Standard", "Strong", "Turbo"]},
                primary=True,
            )
        ]
        hub.entities_map[did_min] = [
            {
                "component": "vacuum",
                "object_id": "vacuum_2",
                "name": "SimpleVac",
                "status_siid": 2,
                "status_piid": 1,
                "status_options": {1: "Idle", 2: "Sweeping"},
                "start_siid": 2,
                "start_aiid": 1,
            }
        ]
        hub.props = {
            PropKey(did_full, 2, 1): 4,   # Charging -> "docked"
            PropKey(did_full, 2, 2): 1,   # Standard
            PropKey(did_full, 3, 1): 92,
            PropKey(did_min, 2, 1): 1,    # Idle -> "idle"
        }
        hub_box.append(hub)
        return bus, hub

    d = Daemon(make_config(broker), stack_factory=factory)
    await d.start()
    try:
        full_cfg = "homeassistant/vacuum/t_vac_full/vacuum_2/config"
        min_cfg = "homeassistant/vacuum/t_vac_min/vacuum_2/config"
        await until(lambda: full_cfg in broker.retained and min_cfg in broker.retained)

        pf = _disc(broker, full_cfg)
        assert pf["state_topic"] == f"{BASE}/vac_full/vacuum_2/state"
        assert pf["command_topic"] == f"{BASE}/vac_full/vacuum_2/set"
        assert pf["fan_speed_list"] == ["Silent", "Standard", "Strong", "Turbo"]
        assert pf["set_fan_speed_topic"] == f"{BASE}/vac_full/vacuum_2/fan_speed/set"
        assert pf["payload_start"] == "start"
        assert pf["payload_pause"] == "pause"
        assert pf["payload_stop"] == "stop"
        assert pf["payload_return_to_base"] == "return_to_base"
        assert pf["payload_locate"] == "locate"
        assert set(pf["supported_features"]) == {
            "start", "pause", "stop", "return_home", "locate", "status", "battery", "fan_speed"
        }

        pm = _disc(broker, min_cfg)
        assert "fan_speed_list" not in pm and "set_fan_speed_topic" not in pm
        assert "battery" not in pm["supported_features"]
        assert "locate" not in pm["supported_features"]
        assert set(pm["supported_features"]) == {"start", "status"}

        # Initial JSON state payload
        await until(lambda: f"{BASE}/vac_full/vacuum_2/state" in broker.retained)
        st = json.loads(broker.retained[f"{BASE}/vac_full/vacuum_2/state"])
        assert st == {"battery_level": 92, "fan_speed": "Standard", "state": "docked"}

        await until(lambda: f"{BASE}/vac_min/vacuum_2/state" in broker.retained)
        st_min = json.loads(broker.retained[f"{BASE}/vac_min/vacuum_2/state"])
        assert st_min == {"state": "idle"}

        hub = hub_box[0]
        # Push status -> cleaning & battery -> 85
        hub.push(PropKey("vac.full", 2, 1), 2)
        hub.push(PropKey("vac.full", 3, 1), 85)
        await until(
            lambda: json.loads(broker.retained[f"{BASE}/vac_full/vacuum_2/state"])
            == {"battery_level": 85, "fan_speed": "Standard", "state": "cleaning"}
        )

        # Commands: start / pause / stop / return_to_base / locate
        for cmd, expected in (
            ("start", (2, 1)),
            ("pause", (2, 3)),
            ("stop", (2, 2)),
            ("return_to_base", (3, 1)),
            ("locate", (4, 1)),
        ):
            before = len(hub.action_calls)
            broker.inject(f"{BASE}/vac_full/vacuum_2/set", cmd)
            await until(lambda b=before: len(hub.action_calls) == b + 1)
            last_call = hub.action_calls[-1]
            assert (last_call.did, last_call.siid, last_call.aiid) == ("vac.full", *expected)

        # Fan speed command echoes updated JSON state
        broker.inject(f"{BASE}/vac_full/vacuum_2/fan_speed/set", "Turbo")
        await until(lambda: hub.props[PropKey("vac.full", 2, 2)] == 3)
        await until(
            lambda: json.loads(broker.retained[f"{BASE}/vac_full/vacuum_2/state"])["fan_speed"] == "Turbo"
        )

        # Unsupported locate on minimal vacuum -> invalid
        inv0 = d.metrics.counter_value("unihome_commands_total", {"result": "invalid"})
        broker.inject(f"{BASE}/vac_min/vacuum_2/set", "locate")
        await until(lambda: d.metrics.counter_value("unihome_commands_total", {"result": "invalid"}) == inv0 + 1)
    finally:
        await d.stop()


async def test_config_dict_overrides_and_write_accepted_semantics(broker) -> None:
    """Dict-configured climate/fan/cover entities, reverse cover, and code==1 non-echo."""
    hub_box: list[_RichFakeHub] = []

    async def factory(_cfg: Config) -> tuple[EventBus, _RichFakeHub]:
        bus = EventBus()
        hub = _RichFakeHub(bus)
        hub.devices = [
            DeviceInfo("d.fan", "dict.fan.v1", "Level Fan", online=True),
            DeviceInfo("d.cov", "dict.cov.v1", "Target Cover", online=True),
        ]
        hub.props = {
            PropKey("d.fan", 2, 1): True,
            PropKey("d.fan", 2, 2): 2,
            PropKey("d.cov", 2, 2): 20,
        }
        hub_box.append(hub)
        return bus, hub

    cfg = make_config(
        broker,
        devices=[
            {
                "did": "d.fan",
                "entities": [
                    {
                        "component": "fan",
                        "object_id": "main_fan",
                        "name": "Main Fan",
                        "siid": 2,
                        "piid": 1,
                        "fan_level_siid": 2,
                        "fan_level_piid": 2,
                        "fan_levels": {1: "Low", 2: "Medium", 3: "High"},
                    }
                ],
            },
            {
                "did": "d.cov",
                "entities": [
                    {
                        "component": "cover",
                        "object_id": "shade",
                        "name": "Shade",
                        "target_position_siid": 2,
                        "target_position_piid": 2,
                        "position_reverse": True,
                    }
                ],
            },
        ],
    )
    d = Daemon(cfg, stack_factory=factory)
    await d.start()
    try:
        await until(lambda: f"{BASE}/d_fan/main_fan/percentage" in broker.retained)
        # Level 2 of 3 -> round(2 * 100 / 3) = 67
        assert broker.retained[f"{BASE}/d_fan/main_fan/percentage"] == b"67"
        assert broker.retained[f"{BASE}/d_fan/main_fan/preset_mode"] == b"Medium"
        # Position 20 reversed -> 80 ("open")
        await until(lambda: f"{BASE}/d_cov/shade/position" in broker.retained)
        assert broker.retained[f"{BASE}/d_cov/shade/position"] == b"80"
        assert broker.retained[f"{BASE}/d_cov/shade/state"] == b"open"

        hub = hub_box[0]
        # Command cover position 25 -> reversed writes raw 75
        broker.inject(f"{BASE}/d_cov/shade/position/set", "25")
        await until(lambda: hub.props[PropKey("d.cov", 2, 2)] == 75)
        await until(lambda: broker.retained[f"{BASE}/d_cov/shade/position"] == b"25")

        # code == 1 (WRITE_ACCEPTED) must NOT echo prematurely
        hub.force_write_code = 1
        ok0 = d.metrics.counter_value("unihome_commands_total", {"result": "ok"})
        broker.inject(f"{BASE}/d_fan/main_fan/percentage/set", "100")
        await until(lambda: d.metrics.counter_value("unihome_commands_total", {"result": "ok"}) == ok0 + 1)
        await asyncio.sleep(0.05)
        assert broker.retained[f"{BASE}/d_fan/main_fan/percentage"] == b"67"
    finally:
        await d.stop()


async def test_real_hub_entities_and_spec_resolution_end_to_end(broker) -> None:
    """Real unihome.core.hub.Hub with DeviceSpec + build_entities drives MqttBridge."""
    ac_spec = _make_ac_spec()
    cov_spec = _make_cover_spec()
    vac_spec = _make_vacuum_spec()
    fan_spec = _make_fan_spec()

    class _FakeRouter:
        def __init__(self) -> None:
            self.props: dict[PropKey, Any] = {
                PropKey("ac1", 2, 1): True,
                PropKey("ac1", 2, 2): 1,
                PropKey("ac1", 2, 3): 24.0,
                PropKey("ac1", 3, 1): 1,
                PropKey("ac1", 3, 2): False,
                PropKey("ac1", 4, 1): 26.5,
                PropKey("ac1", 4, 2): 50,
                PropKey("fan1", 2, 1): True,
                PropKey("fan1", 2, 2): 60,
                PropKey("fan1", 2, 3): True,
                PropKey("fan1", 2, 4): 2,
                PropKey("cov1", 2, 2): 100,
                PropKey("cov1", 2, 3): 100,
                PropKey("cov1", 2, 4): 0,
                PropKey("vac1", 2, 1): 1,
                PropKey("vac1", 2, 2): 2,
                PropKey("vac1", 3, 1): 77,
            }
            self.calls: list[ActionCall] = []

        async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
            return [PropValue(k, self.props.get(k), 0 if k in self.props else -4001) for k in keys]

        async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
            out = []
            for pv in values:
                self.props[pv.key] = pv.value
                out.append(PropValue(pv.key, pv.value, 0))
            return out

        async def call_action(self, call: ActionCall) -> dict[str, Any]:
            self.calls.append(call)
            return {"code": 0, "out": []}

    router = _FakeRouter()

    async def factory(_cfg: Config) -> tuple[EventBus, Any]:
        bus = EventBus()
        hub = Hub(bus, router, spec_loader=SpecLoader(None), validate=True)
        hub.merge_devices(
            TransportKind.MIIO_LAN,
            [
                DeviceInfo("ac1", "test.ac.v1", "AC", urn=ac_spec.type, online=True),
                DeviceInfo("fan1", "test.fan.v1", "Fan", urn=fan_spec.type, online=True),
                DeviceInfo("cov1", "test.curtain.v1", "Curtain", urn=cov_spec.type, online=True),
                DeviceInfo("vac1", "test.vac.v1", "Vacuum", urn=vac_spec.type, online=True),
            ],
        )
        hub.set_spec("ac1", ac_spec)
        hub.set_spec("fan1", fan_spec)
        hub.set_spec("cov1", cov_spec)
        hub.set_spec("vac1", vac_spec)

        # Minimal adapter matching _HubAdapter's shape
        class _Adapter:
            def __init__(self) -> None:
                self.hub = hub

            async def start(self) -> None:
                hub.start()

            async def stop(self) -> None:
                hub.stop()

            async def list_devices(self) -> list[DeviceInfo]:
                return list(hub.devices.values())

            async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
                return await hub.get_props(keys)

            async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
                vals = list(values)
                by_did: dict[str, dict[tuple[int, int], Any]] = {}
                for pv in vals:
                    by_did.setdefault(pv.key.did, {})[(pv.key.siid, pv.key.piid)] = pv.value
                res_map = {}
                for did, mapping in by_did.items():
                    for r in await hub.set_props(did, mapping):
                        res_map[r.key] = r
                return [res_map[pv.key] for pv in vals]

            async def call_action(self, call: ActionCall) -> dict[str, Any]:
                return await hub.action(call.did, call.siid, call.aiid, call.params)

        return bus, _Adapter()

    d = Daemon(make_config(broker), stack_factory=factory)
    await d.start()
    try:
        for t in (
            "homeassistant/climate/t_ac1/climate_2/config",
            "homeassistant/fan/t_fan1/fan_2/config",
            "homeassistant/cover/t_cov1/cover_2/config",
            "homeassistant/vacuum/t_vac1/vacuum_2/config",
        ):
            await until(lambda topic=t: topic in broker.retained)

        # Initial refresh did not fail on write-only motor-control (cov1 has readable props)
        await until(lambda: broker.retained.get(f"{BASE}/cov1/cover_2/position") == b"100")
        assert broker.retained[f"{BASE}/cov1/cover_2/state"] == b"open"
        assert broker.retained[f"{BASE}/ac1/climate_2/mode"] == b"cool"
        assert broker.retained[f"{BASE}/fan1/fan_2/percentage"] == b"60"
        assert json.loads(broker.retained[f"{BASE}/vac1/vacuum_2/state"]) == {
            "battery_level": 77,
            "fan_speed": "Strong",
            "state": "idle",
        }

        # Round-trip command through real Hub.set_props / Hub.action
        broker.inject(f"{BASE}/ac1/climate_2/temperature/set", "23.5")
        await until(lambda: router.props[PropKey("ac1", 2, 3)] == 23.5)

        broker.inject(f"{BASE}/vac1/vacuum_2/set", "return_to_base")
        await until(lambda: len(router.calls) == 1)
        assert (router.calls[0].did, router.calls[0].siid, router.calls[0].aiid) == ("vac1", 3, 1)
    finally:
        await d.stop()
