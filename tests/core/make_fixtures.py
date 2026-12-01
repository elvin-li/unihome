"""Regenerate the hand-made spec fixtures: ``python tests/core/make_fixtures.py``.

All specs are invented for tests (fake vendor names); they follow the public
miot-spec instance layout only.
"""
import json
from pathlib import Path

OUT = Path(__file__).parent / "fixtures"
R = ["read"]
RW = ["read", "write", "notify"]
RN = ["read", "notify"]


def P(iid, name, fmt, access, desc=None, unit=None, rng=None, vl=None):
    d = {
        "iid": iid,
        "type": f"urn:miot-spec-v2:property:{name}:0000{iid:04X}:fake:1",
        "description": desc or name.replace("-", " ").title(),
        "format": fmt,
        "access": access,
    }
    if unit:
        d["unit"] = unit
    if rng:
        d["value-range"] = rng
    if vl:
        d["value-list"] = [{"value": v, "description": t} for v, t in vl]
    return d


def S(iid, name, props=(), actions=(), events=(), desc=None):
    return {
        "iid": iid,
        "type": f"urn:miot-spec-v2:service:{name}:0000{iid:04X}:fake:1",
        "description": desc or name.replace("-", " ").title(),
        "properties": list(props),
        "actions": list(actions),
        "events": list(events),
    }


def A(iid, name, ins=(), out=(), desc=None):
    return {
        "iid": iid,
        "type": f"urn:miot-spec-v2:action:{name}:0000{iid:04X}:fake:1",
        "description": desc or name.replace("-", " ").title(),
        "in": list(ins),
        "out": list(out),
    }


def E(iid, name, args=(), desc=None):
    return {
        "iid": iid,
        "type": f"urn:miot-spec-v2:event:{name}:0000{iid:04X}:fake:1",
        "description": desc or name.replace("-", " ").title(),
        "arguments": list(args),
    }


INFO = S(1, "device-information", [P(1, "manufacturer", "string", R), P(2, "model", "string", R)])

DOCS = {
    "light.json": {
        "type": "urn:miot-spec-v2:device:light:0000A001:fake-light1:1",
        "description": "Light",
        "services": [
            INFO,
            S(2, "light", [
                P(1, "on", "bool", RW),
                P(2, "brightness", "uint8", RW, unit="percentage", rng=[1, 100, 1]),
                P(3, "color-temperature", "uint32", RW, unit="kelvin", rng=[2700, 6500, 1]),
                P(4, "color", "uint32", RW, rng=[1, 16777215, 1]),
                P(5, "mode", "uint8", RW, vl=[(0, "Day"), (1, "Night"), (2, "Reading")]),
            ]),
            S(3, "light-extension", [
                P(1, "default-power-on-state", "uint8", RW, vl=[(0, "Off"), (1, "On"), (2, "Previous")]),
                P(2, "flex-switch", "bool", RW),
                P(3, "step", "uint8", ["write"], rng=[1, 50, 1]),
            ], [A(1, "toggle"), A(2, "brightness-up", [3])]),
        ],
    },
    "plug.json": {
        "type": "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2",
        "description": "Outlet",
        "services": [
            INFO,
            S(2, "switch", [
                P(1, "on", "bool", RW),
                P(2, "temperature", "float", RN, unit="celsius", rng=[-40, 125, 0.1]),
            ]),
            S(3, "power-consumption", [
                P(1, "power-consumption", "float", RN, unit="kWh", rng=[0, 1000000, 0.01]),
                P(2, "electric-power", "float", RN, unit="watt", rng=[0, 4000, 0.1]),
            ]),
            S(4, "indicator-light", [P(1, "on", "bool", RW)]),
            S(5, "physical-controls-locked", [P(1, "physical-controls-locked", "bool", RW)]),
            S(6, "maintenance",
              [P(1, "countdown", "uint16", ["write"], unit="minutes", rng=[0, 1440, 1])],
              [A(1, "start-countdown", [1])]),
        ],
    },
    "ac.json": {
        "type": "urn:miot-spec-v2:device:air-conditioner:0000A004:fake-ac1:1",
        "description": "Air Conditioner",
        "services": [
            INFO,
            S(2, "air-conditioner", [
                P(1, "on", "bool", RW),
                P(2, "mode", "uint8", RW, vl=[(0, "Auto"), (1, "Cool"), (2, "Dry"), (3, "Heat"), (4, "Fan")]),
                P(3, "target-temperature", "float", RW, unit="celsius", rng=[16, 31, 0.5]),
            ]),
            S(3, "fan-control", [
                P(1, "fan-level", "uint8", RW, vl=[(0, "Auto"), (1, "Low"), (2, "Medium"), (3, "High")]),
                P(2, "vertical-swing", "bool", RW),
            ]),
            S(4, "environment", [
                P(1, "temperature", "float", RN, unit="celsius", rng=[-30, 100, 0.1]),
                P(2, "relative-humidity", "uint8", RN, unit="percentage", rng=[0, 100, 1]),
            ]),
            S(5, "alarm", [P(1, "alarm", "bool", RW)]),
        ],
    },
    "curtain.json": {
        "type": "urn:miot-spec-v2:device:curtain:0000A00C:fake-curtain1:1",
        "description": "Curtain",
        "services": [
            INFO,
            S(2, "curtain", [
                P(1, "motor-control", "uint8", ["write"], vl=[(0, "Pause"), (1, "Open"), (2, "Close")]),
                P(2, "current-position", "uint8", RN, unit="percentage", rng=[0, 100, 1]),
                P(3, "target-position", "uint8", RW, unit="percentage", rng=[0, 100, 1]),
                P(4, "status", "uint8", RN, vl=[(0, "Stopped"), (1, "Opening"), (2, "Closing")]),
            ]),
        ],
    },
    "sensor.json": {
        "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:fake-ht1:1",
        "description": "Temperature Humidity Sensor",
        "services": [
            INFO,
            S(2, "temperature-humidity-sensor", [
                P(1, "temperature", "float", RN, unit="celsius", rng=[-30, 100, 0.1]),
                P(2, "relative-humidity", "uint8", RN, unit="percentage", rng=[0, 100, 1]),
            ]),
            S(3, "battery", [P(1, "battery-level", "uint8", RN, unit="percentage", rng=[0, 100, 1])]),
            S(4, "magnet-sensor", [P(1, "contact-state", "bool", RN)]),
            S(5, "button", [P(1, "click-count", "uint8", [], rng=[1, 10, 1])],
              [], [E(1, "click", [1]), E(2, "double-click")]),
        ],
    },
    "vacuum.json": {
        "type": "urn:miot-spec-v2:device:vacuum:0000A006:fake-vac1:1",
        "description": "Robot Cleaner",
        "services": [
            INFO,
            S(2, "vacuum", [
                P(1, "status", "uint8", RN, vl=[(1, "Sweeping"), (2, "Idle"), (3, "Paused"), (5, "Charging")]),
                P(2, "fan-level", "uint8", RW, vl=[(0, "Silent"), (1, "Standard"), (2, "Strong")]),
            ], [A(1, "start-sweep"), A(2, "stop-sweeping")]),
            S(3, "battery",
              [P(1, "battery-level", "uint8", RN, unit="percentage", rng=[0, 100, 1])],
              [A(1, "start-charge")]),
        ],
    },
}

if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, doc in DOCS.items():
        (OUT / name).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
