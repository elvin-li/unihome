"""Invented MIoT spec documents for lane xa tests (fake vendor names, no real data)."""
from __future__ import annotations

from typing import Any

RW = ["read", "write", "notify"]
RN = ["read", "notify"]


def prop(iid: int, name: str, fmt: str, access: list[str], unit: str | None = None,
         rng: list[float] | None = None, vl: list[tuple[Any, str]] | None = None,
         desc: str | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"iid": iid, "type": f"urn:miot-spec-v2:property:{name}:0000{iid:04X}:xa:1",
                         "description": desc or name.replace("-", " ").title(), "format": fmt,
                         "access": access}
    if unit:
        d["unit"] = unit
    if rng:
        d["value-range"] = rng
    if vl:
        d["value-list"] = [{"value": v, "description": t} for v, t in vl]
    return d


def action(iid: int, name: str, ins: tuple[int, ...] = ()) -> dict[str, Any]:
    return {"iid": iid, "type": f"urn:miot-spec-v2:action:{name}:0000{iid:04X}:xa:1",
            "description": name.replace("-", " ").title(), "in": list(ins), "out": []}


def event(iid: int, name: str, args: tuple[int, ...] = ()) -> dict[str, Any]:
    return {"iid": iid, "type": f"urn:miot-spec-v2:event:{name}:0000{iid:04X}:xa:1",
            "description": name.replace("-", " ").title(), "arguments": list(args)}


def service(iid: int, name: str, props=(), actions=(), events=()) -> dict[str, Any]:
    return {"iid": iid, "type": f"urn:miot-spec-v2:service:{name}:0000{iid:04X}:xa:1",
            "description": name.replace("-", " ").title(), "properties": list(props),
            "actions": list(actions), "events": list(events)}


def device(kind: str, model_tag: str, *services: dict[str, Any], version: int = 1) -> dict[str, Any]:
    info = service(1, "device-information", [prop(1, "manufacturer", "string", ["read"]),
                                             prop(2, "model", "string", ["read"]),
                                             prop(4, "firmware-revision", "string", ["read"])])
    return {"type": f"urn:miot-spec-v2:device:{kind}:0000A0{len(kind):02X}:{model_tag}:{version}",
            "description": kind.replace("-", " ").title(), "services": [info, *services]}


BUTTON = device("switch-sensor", "xa-button", service(
    2, "switch-sensor", [prop(1, "button-type", "uint8", ["read"])],
    events=[event(1, "click"), event(2, "double-click"), event(3, "long-press")]))

CENTRAL = device("gateway", "xa-central", service(
    2, "virtual-event", [prop(1, "event-name", "string", ["read"], desc="Event Name"),
                         prop(2, "scene-id", "string", ["read"])],
    events=[event(1, "virtual-event", (1, 2))]))


# ---------------------------------------------------------------- golden set (P0-4)
# 32 models: a few real model ids (so per-model customizes take part) and invented ones.

def _on(iid=1):
    return prop(iid, "on", "bool", RW)


def _level(iid, name, lo, hi, unit=None, step=1):
    return prop(iid, name, "uint8" if hi < 256 else "uint16", RW, unit=unit, rng=[lo, hi, step])


def _mode(iid, *names):
    return prop(iid, "mode", "uint8", RW, vl=[(i, n) for i, n in enumerate(names)])


def _ro(iid, name, fmt="float", unit=None, rng=None):
    return prop(iid, name, fmt, RN, unit=unit, rng=rng)


BATTERY = service(9, "battery", [_ro(1, "battery-level", "uint8", "percentage", [0, 100, 1])])

GOLDEN: dict[str, dict[str, Any]] = {
    "xa.light.color1": device("light", "xa-light-color", service(2, "light", [
        _on(), _level(2, "brightness", 1, 100, "percentage"),
        prop(3, "color-temperature", "uint32", RW, "kelvin", [1700, 6500, 1]),
        prop(4, "color", "uint32", RW, rng=[1, 16777215, 1]), _mode(5, "Day", "Night")])),
    "xa.light.mono": device("light", "xa-light-mono", service(2, "light", [
        _on(), _level(2, "brightness", 1, 100, "percentage")])),
    "chuangmi.plug.v3": device("outlet", "chuangmi-v3", service(2, "switch", [
        _on(), _ro(2, "temperature", "float", "celsius", [-30, 100, 1])]),
        service(3, "power-consumption", [_ro(1, "electric-power", "float", "watt", [0, 3000, 1])])),
    "cuco.plug.v3": device("outlet", "cuco-v3", service(2, "switch", [_on()]),
        service(11, "power-consumption", [_ro(1, "power-consumption", "float", "kWh", [0, 99999, 0.01]),
                                         _ro(2, "electric-power", "float", "watt", [0, 3000, 1])])),
    "xa.plug.strip3": device("outlet", "xa-strip3", service(2, "switch", [_on()]),
        service(3, "switch", [_on()]), service(4, "switch", [_on()])),
    "xa.switch.wall2": device("switch", "xa-wall2", service(2, "switch", [_on(), _mode(2, "Wired", "Wireless")]),
        service(3, "switch", [_on(), _mode(2, "Wired", "Wireless")])),
    "xa.sensor.ht": device("temperature-humidity-sensor", "xa-ht", service(2, "temperature-humidity-sensor", [
        _ro(1, "temperature", "float", "celsius", [-30, 100, 0.1]),
        _ro(2, "relative-humidity", "uint8", "percentage", [0, 100, 1])]), BATTERY),
    "xa.sensor.motion": device("motion-sensor", "xa-motion", service(2, "motion-sensor", [
        _ro(1, "illumination", "float", "lux", [0, 10000, 1])],
        events=[event(1, "motion-detected")]), BATTERY),
    "xa.sensor.magnet": device("magnet-sensor", "xa-magnet", service(2, "magnet-sensor", [
        _ro(1, "contact-state", "bool")]), BATTERY),
    "xa.sensor.leak": device("submersion-sensor", "xa-leak", service(2, "submersion-sensor", [
        _ro(1, "submersion-state", "bool")]), BATTERY),
    "xa.sensor.smoke": device("gas-sensor", "xa-smoke", service(2, "smoke-sensor", [
        _ro(1, "smoke-status", "bool"), _ro(2, "smoke-concentration", "uint16", "ppm", [0, 1000, 1])])),
    "xa.airpurifier.m1": device("air-purifier", "xa-purifier", service(2, "air-purifier", [
        _on(), _mode(2, "Auto", "Sleep", "Favorite"), _ro(3, "fault", "uint8", rng=[0, 10, 1])]),
        service(3, "environment", [_ro(1, "pm2.5-density", "float", "μg/m3", [0, 1000, 1])]),
        service(4, "filter", [_ro(1, "filter-life-level", "uint8", "percentage", [0, 100, 1])])),
    "zhimi.fan.za4": device("fan", "zhimi-za4", service(2, "fan", [
        _on(), prop(2, "fan-level", "uint8", RW, vl=[(1, "Level1"), (2, "Level2"), (3, "Level3")]),
        prop(3, "horizontal-swing", "bool", RW)])),
    "xa.fan.stepless": device("fan", "xa-fan-stepless", service(2, "fan", [
        _on(), _level(2, "fan-level", 1, 100, "percentage")])),
    "xa.heater.h1": device("heater", "xa-heater", service(2, "heater", [
        _on(), prop(2, "target-temperature", "uint8", RW, "celsius", [16, 28, 1]),
        _ro(3, "temperature", "float", "celsius", [-30, 100, 0.1])])),
    "xiaomi.aircondition.mc1": device("air-conditioner", "xiaomi-mc1", service(2, "air-conditioner", [
        _on(), _mode(2, "Cool", "Heat", "Dry", "Fan"),
        prop(3, "target-temperature", "float", RW, "celsius", [16, 31, 0.5])]),
        service(3, "fan-control", [prop(1, "fan-level", "uint8", RW, vl=[(0, "Auto"), (1, "Low"), (2, "High")])])),
    "deerma.humidifier.jsq": device("humidifier", "deerma-jsq", service(2, "humidifier", [
        _on(), _mode(2, "Low", "Mid", "High"), prop(3, "target-humidity", "uint8", RW, "percentage", [30, 80, 1])])),
    "xa.dehumidifier.d1": device("dehumidifier", "xa-dehum", service(2, "dehumidifier", [
        _on(), prop(2, "target-humidity", "uint8", RW, "percentage", [30, 70, 5]),
        _ro(3, "relative-humidity", "uint8", "percentage", [0, 100, 1])])),
    "xa.curtain.c1": device("curtain", "xa-curtain", service(2, "curtain", [
        prop(1, "motor-control", "uint8", ["write"], vl=[(0, "Pause"), (1, "Open"), (2, "Close")]),
        _ro(2, "current-position", "uint8", "percentage", [0, 100, 1]),
        _level(3, "target-position", 0, 100, "percentage")])),
    "dreame.vacuum.p2008": device("vacuum", "dreame-p2008", service(2, "vacuum", [
        _ro(1, "status", "uint8", rng=None) | {"value-list": [{"value": 1, "description": "Sweeping"},
                                                              {"value": 2, "description": "Idle"},
                                                              {"value": 3, "description": "Charging"}]},
        prop(2, "fan-level", "uint8", RW, vl=[(0, "Silent"), (1, "Standard"), (2, "Strong")])],
        actions=[action(1, "start-sweep"), action(2, "stop-sweeping")]),
        service(3, "battery", [_ro(1, "battery-level", "uint8", "percentage", [0, 100, 1])],
                actions=[action(1, "start-charge")])),
    "xa.lock.l1": device("lock", "xa-lock", service(2, "lock", [
        _ro(1, "lock-state", "uint8", rng=[0, 3, 1])], events=[event(1, "lock-event")]), BATTERY),
    "xa.kettle.k1": device("kettle", "xa-kettle", service(2, "kettle", [
        _ro(1, "status", "uint8", rng=[0, 3, 1]), _ro(2, "temperature", "uint8", "celsius", [0, 100, 1]),
        prop(3, "target-temperature", "uint8", RW, "celsius", [40, 90, 1])])),
    "viomi.waterheater.e1": device("water-heater", "viomi-e1", service(2, "water-heater", [
        _on(), prop(2, "target-temperature", "uint8", RW, "celsius", [30, 75, 1]),
        _ro(3, "temperature", "uint8", "celsius", [0, 100, 1])])),
    "xa.speaker.s1": device("speaker", "xa-speaker", service(2, "speaker", [
        _level(1, "volume", 0, 100, "percentage"), prop(2, "mute", "bool", RW)]),
        service(3, "play-control", [], actions=[action(1, "play"), action(2, "pause")])),
    "xa.camera.c1": device("camera", "xa-camera", service(2, "camera-control", [
        _on(), prop(2, "night-shot", "uint8", RW, vl=[(0, "Auto"), (1, "Off"), (2, "On")])])),
    "xa.washer.w1": device("washer", "xa-washer", service(2, "washer", [
        _ro(1, "status", "uint8", rng=[0, 5, 1]), _mode(2, "Daily", "Quick", "Delicate")],
        actions=[action(1, "start-wash"), action(2, "pause")])),
    "xa.airer.a1": device("airer", "xa-airer", service(2, "airer", [
        prop(1, "motor-control", "uint8", ["write"], vl=[(0, "Pause"), (1, "Up"), (2, "Down")]),
        prop(2, "dryer", "uint8", RW, vl=[(0, "Off"), (1, "Hot")])]),
        service(3, "light", [_on()])),
    "xa.thermostat.t1": device("thermostat", "xa-thermostat", service(2, "thermostat", [
        _on(), _mode(2, "Heat", "Cool"), prop(3, "target-temperature", "float", RW, "celsius", [5, 35, 0.5]),
        _ro(4, "temperature", "float", "celsius", [-30, 100, 0.1])])),
    "xa.button.b1": device("switch-sensor", "xa-button-b1", service(2, "switch-sensor", [],
        events=[event(1, "click"), event(2, "double-click"), event(3, "long-press")]), BATTERY),
    "xa.gateway.g1": device("gateway", "xa-gateway", service(2, "gateway", [
        prop(1, "access-mode", "uint8", RW, vl=[(0, "Normal"), (1, "Pairing")])]),
        service(3, "light", [_on(), _level(2, "brightness", 1, 100, "percentage")])),
    "xa.sensor.light": device("illumination-sensor", "xa-lux", service(2, "illumination-sensor", [
        _ro(1, "illumination", "float", "lux", [0, 83000, 1])]), BATTERY),
    "xa.cooker.r1": device("cooker", "xa-cooker", service(2, "cooker", [
        _ro(1, "status", "uint8", rng=[0, 4, 1]), _mode(2, "Rice", "Porridge", "Soup"),
        _ro(3, "left-time", "uint16", "minutes", [0, 1440, 1])], actions=[action(1, "start-cook"),
                                                                           action(2, "cancel-cooking")])),
}
