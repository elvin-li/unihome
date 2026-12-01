"""Tiny builders for invented MIoT specs used by the entities tests (fake vendor names only)."""
from __future__ import annotations

from typing import Any

from unihome.core.spec import DeviceSpec, parse_spec

RW = ["read", "write", "notify"]
RN = ["read", "notify"]


def P(iid: int, name: str, fmt: str, access: list[str], desc: str | None = None,
      unit: str | None = None, rng: list[float] | None = None,
      vl: list[tuple[Any, str]] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {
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


def A(iid: int, name: str, ins: tuple[int, ...] = ()) -> dict[str, Any]:
    return {
        "iid": iid,
        "type": f"urn:miot-spec-v2:action:{name}:0000{iid:04X}:fake:1",
        "description": name.replace("-", " ").title(),
        "in": list(ins),
        "out": [],
    }


def S(iid: int, name: str, props: list[dict] = (), actions: list[dict] = (),  # type: ignore[assignment]
      events: list[dict] = ()) -> dict[str, Any]:  # type: ignore[assignment]
    return {
        "iid": iid,
        "type": f"urn:miot-spec-v2:service:{name}:0000{iid:04X}:fake:1",
        "description": name.replace("-", " ").title(),
        "properties": list(props),
        "actions": list(actions),
        "events": list(events),
    }


def spec(kind: str, *services: dict[str, Any]) -> DeviceSpec:
    info = S(1, "device-information", [P(1, "manufacturer", "string", ["read"])])
    return parse_spec({
        "type": f"urn:miot-spec-v2:device:{kind}:0000A001:fake-{kind}:1",
        "description": kind,
        "services": [info, *services],
    })


# ---------------------------------------------------------------- devices

def ac_no_switch() -> DeviceSpec:
    """AC whose 'off' is a mode value (no on property)."""
    return spec(
        "air-conditioner",
        S(2, "air-conditioner", [
            P(1, "mode", "uint8", RW, vl=[(0, "Off"), (1, "Cool"), (2, "Heat"), (3, "Dry"), (4, "Fan"), (5, "Auto")]),
            P(2, "target-temperature", "uint8", RW, rng=[16, 30, 1]),
        ]),
        S(3, "fan-control", [P(1, "fan-level", "uint8", RW, vl=[(0, "Auto"), (1, "Low"), (2, "High")])]),
    )


def heater() -> DeviceSpec:
    return spec(
        "heater",
        S(2, "heater", [
            P(1, "on", "bool", RW),
            P(2, "target-temperature", "uint8", RW, rng=[16, 32, 1]),
        ]),
        S(3, "environment", [P(1, "temperature", "float", RN, rng=[-20, 80, 0.1])]),
    )


def fan_levels() -> DeviceSpec:
    return spec(
        "fan",
        S(2, "fan", [
            P(1, "on", "bool", RW),
            P(2, "fan-level", "uint8", RW, vl=[(1, "Level 1"), (2, "Level 2"), (3, "Level 3"), (4, "Level 4")]),
            P(3, "mode", "uint8", RW, vl=[(0, "Normal"), (1, "Nature")]),
            P(4, "horizontal-swing", "bool", RW),
        ]),
    )


def fan_stepless() -> DeviceSpec:
    return spec(
        "fan",
        S(2, "fan", [
            P(1, "on", "bool", RW),
            P(2, "stepless-fan-level", "uint8", RW, rng=[1, 100, 1]),
        ]),
    )


def airer() -> DeviceSpec:
    return spec(
        "airer",
        S(2, "airer", [
            P(1, "motor-control", "uint8", ["write"], vl=[(0, "Pause"), (1, "Up"), (2, "Down")]),
            P(2, "current-position", "uint8", RN, rng=[0, 100, 1]),
            P(3, "target-position", "uint8", RW, rng=[0, 100, 1]),
        ]),
    )


def curtain_target_only() -> DeviceSpec:
    return spec(
        "curtain",
        S(2, "curtain", [
            P(1, "motor-control", "uint8", ["write"], vl=[(0, "Pause"), (1, "Open"), (2, "Close")]),
            P(2, "target-position", "uint8", RW, rng=[0, 100, 1]),
        ]),
    )


def humidifier() -> DeviceSpec:
    return spec(
        "humidifier",
        S(2, "humidifier", [
            P(1, "on", "bool", RW),
            P(2, "target-humidity", "uint8", RW, rng=[30, 80, 10]),
            P(3, "mode", "uint8", RW, vl=[(0, "Auto"), (1, "Sleep"), (2, "Strong")]),
        ]),
        S(3, "environment", [P(1, "relative-humidity", "uint8", RN, rng=[0, 100, 1])]),
    )


def speaker() -> DeviceSpec:
    return spec(
        "speaker",
        S(2, "speaker", [
            P(1, "volume", "uint8", RW, rng=[0, 100, 1]),
            P(2, "mute", "bool", RW),
        ]),
        S(3, "play-control", [
            P(1, "playing-state", "uint8", RN, vl=[(1, "Playing"), (2, "Paused"), (3, "Stopped")]),
        ], actions=[A(1, "play"), A(2, "pause"), A(3, "next"), A(4, "previous")]),
    )


def water_purifier() -> DeviceSpec:
    return spec(
        "water-purifier",
        S(2, "water-purifier", [
            P(1, "status", "uint8", RN, vl=[(1, "Purifying"), (2, "Idle")]),
            P(2, "fault", "uint8", RN, vl=[(0, "No Faults"), (1, "Leak")]),
        ]),
        S(3, "tds-sensor", [P(1, "tds-in", "uint16", RN, rng=[0, 1000, 1]),
                            P(2, "tds-out", "uint16", RN, rng=[0, 1000, 1])]),
        S(4, "filter", [P(1, "filter-life-level", "uint8", RN, rng=[0, 100, 1])]),
    )


def camera() -> DeviceSpec:
    return spec(
        "camera",
        S(2, "camera-control", [
            P(1, "on", "bool", RW),
            P(2, "image-rollover", "uint16", RW, rng=[0, 360, 180]),
            P(3, "night-shot", "uint8", RW, vl=[(0, "Off"), (1, "On"), (2, "Auto")]),
            P(4, "motion-detection", "bool", RW),
        ], actions=[A(1, "snapshot")]),
        S(3, "battery", [P(1, "battery-level", "uint8", RN, rng=[0, 100, 1])]),
    )


def generic() -> DeviceSpec:
    """A spec with a few properties for forcing platforms and ratios."""
    return spec(
        "gadget",
        S(2, "gadget", [
            P(1, "mode", "uint8", RW, vl=[(0, "A"), (1, "B")]),
            P(2, "level", "uint8", RW, rng=[0, 10, 1]),
            P(3, "voltage", "uint16", RN, rng=[0, 30000, 1]),
            P(4, "flag", "uint8", RW, rng=[0, 1, 1]),
            P(5, "secret-counter", "uint32", RN, rng=[0, 1000000, 1]),
            P(6, "water-level", "uint8", RN, rng=[0, 120, 1]),
        ], actions=[A(1, "reset"), A(2, "calibrate")]),
        S(3, "battery", [P(1, "battery-level", "uint8", RN, rng=[0, 100, 1])]),
    )
