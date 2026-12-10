"""In-memory hub with two fake devices. Used by ``unihome run --demo`` and by tests.

It never opens a socket and never touches a real device.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportHealth,
    TransportKind,
)

from .config import Config
from .entities import EntitySpec

LAMP = "demo.lamp"
SENSOR = "demo.sensor"


class DemoHub:
    __slots__ = ("__dict__", "action_calls", "bus", "devices", "latency_s", "props", "set_calls", "started")

    def __init__(self, bus: EventBus, latency_s: float = 0.0) -> None:
        self.bus = bus
        self.latency_s = latency_s
        self.started = False
        self.props: dict[PropKey, Any] = {
            PropKey(LAMP, 2, 1): False,
            PropKey(LAMP, 2, 2): 50,
            PropKey(LAMP, 2, 3): 4000,
            PropKey(SENSOR, 2, 1): 21.5,
            PropKey(SENSOR, 3, 1): 87,
        }
        self.devices = [
            DeviceInfo(LAMP, "demo.light.v1", "Demo lamp", protocol="wifi", online=True),
            DeviceInfo(SENSOR, "demo.sensor.v1", "Demo sensor", protocol="zigbee", online=True),
        ]
        self.set_calls: list[list[PropValue]] = []
        self.action_calls: list[ActionCall] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        await self._delay()
        return [PropValue(k, self.props.get(k), 0 if k in self.props else -4001,
                          source=TransportKind.XIAOMIHUB) for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        await self._delay()
        vals = list(values)
        self.set_calls.append(vals)
        out = []
        for v in vals:
            ok = v.key in self.props
            if ok:
                self.props[v.key] = v.value
                self.bus.publish(busmod.PROP, PropValue(v.key, v.value, source=TransportKind.XIAOMIHUB))
            out.append(PropValue(v.key, v.value, 0 if ok else -4001, source=TransportKind.XIAOMIHUB))
        return out

    async def call_action(self, call: ActionCall) -> dict:
        await self._delay()
        self.action_calls.append(call)
        return {"code": 0, "out": []}

    async def _delay(self) -> None:
        if self.latency_s:
            await asyncio.sleep(self.latency_s)

    # optional extras
    def entities_for(self, dev: DeviceInfo) -> list[EntitySpec]:
        if dev.did == LAMP:
            return [
                EntitySpec("light", "light", "Light", siid=2, piid=1, bright_siid=2, bright_piid=2,
                           bright_max=100, ct_siid=2, ct_piid=3, ct_min=2700, ct_max=6500),
                EntitySpec("button", "identify", "Identify", siid=4, aiid=1, entity_category="config"),
            ]
        if dev.did == SENSOR:
            return [
                EntitySpec("sensor", "temperature", "Temperature", siid=2, piid=1,
                           device_class="temperature", unit="°C", state_class="measurement"),
                EntitySpec("sensor", "battery", "Battery", siid=3, piid=1, device_class="battery",
                           unit="%", state_class="measurement", entity_category="diagnostic"),
            ]
        return []

    def health(self) -> list[TransportHealth]:
        return [TransportHealth(TransportKind.XIAOMIHUB, connected=True, rtt_ms_ewma=1.0)]

    def latency(self) -> dict[str, dict]:
        return {TransportKind.XIAOMIHUB.value: {"p50_ms": 1.0, "samples": 0}}

    # test helper: emulate a device-side push
    def push(self, key: PropKey, value: Any) -> None:
        self.props[key] = value
        self.bus.publish(busmod.PROP, PropValue(key, value, source=TransportKind.XIAOMIHUB))


async def demo_stack_factory(cfg: Config) -> tuple[EventBus, DemoHub]:
    bus = EventBus()
    return bus, DemoHub(bus)
