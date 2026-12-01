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
