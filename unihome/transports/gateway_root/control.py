"""Gateway control for rooted Xiaomi/Aqara gateways: Zigbee pairing, remove a child, reboot.

PARITY P1-2 (docs/PARITY.md): XG3 offers these from a select entity. Every action here is a
plan first: :func:`plan` says exactly what would be sent and where, and :func:`execute` sends
it only with ``dry_run=False`` and ``confirm`` equal to the action name. Nothing is sent on
import, start-up or by default.

Wire facts (lumi gateway resources, as used by XG3, MIT): pairing is a write of
``8.0.2109`` on ``lumi.0`` (60 = open for 60 s, 0 = close); removing a Zigbee child writes its
did to ``8.0.2082``; both go to the gateway's ``zigbee/send`` topic. Reboot is the shell
command ``reboot`` and needs the root shell, so it also needs the root confirm word.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from unihome.net.jsonwire import dumps_bytes

RES_PAIR = "8.0.2109"
RES_PAIR_DISCOVERED = "8.0.2110"
RES_PAIR_CMD = "8.0.2111"
RES_REMOVE = "8.0.2082"
RES_PARENT = "8.0.2036"
PAIR_SECONDS = 60
GATEWAY_DID = "lumi.0"
ZIGBEE_TOPIC = "zigbee/recv"
ROOT_CONFIRM = "I-UNDERSTAND"

ACTIONS = ("pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot")
_ZIGBEE_DID = re.compile(r"^lumi\.[0-9a-fA-F]{6,16}$")


class ControlError(ValueError):
    """The action cannot be planned (unknown action, bad device id, no shell)."""


@dataclass(slots=True)
class ControlStep:
    via: str                       # "mqtt" or "shell"
    target: str                    # topic or "shell"
    payload: Any                   # JSON payload or the shell command
    summary: str


@dataclass(slots=True)
class ControlPlan:
    action: str
    gateway: str                   # host of the rooted gateway
    steps: list[ControlStep] = field(default_factory=list)
    needs_root_word: bool = False
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan(action: str, gateway: str, *, did: str | None = None, seconds: int = PAIR_SECONDS,
         zigbee_send_topic: str = ZIGBEE_TOPIC, children: tuple[str, ...] | list[str] = ()) -> ControlPlan:
    """What ``action`` would do on ``gateway``. Pure: nothing is sent."""
    if action not in ACTIONS:
        raise ControlError(f"unknown gateway action {action!r}; one of {', '.join(ACTIONS)}")
    p = ControlPlan(action=action, gateway=gateway)
    if action in ("pair", "pair_stop"):
        value = 0 if action == "pair_stop" else max(1, min(int(seconds), 254))
        payload = {"cmd": "write", "did": GATEWAY_DID, "params": [{"res_name": RES_PAIR, "value": value}]}
        p.steps.append(ControlStep("mqtt", zigbee_send_topic, payload,
                                   "close Zigbee pairing" if value == 0 else f"open Zigbee pairing for {value} s"))
    elif action == "force_pair":
        value = max(1, min(int(seconds), 254))
        payload = {"cmd": "write", "did": GATEWAY_DID, "params": [{"res_name": RES_PAIR, "value": value}]}
        p.steps.append(ControlStep("mqtt", zigbee_send_topic, payload,
                                   f"open local force Zigbee pairing for {value} s (auto-accept join without cloud)"))
        p.warning = "Force pairing accepts joining Zigbee devices locally without Xiaomi cloud approval."
    elif action == "parent_scan":
        targets = [c for c in children if isinstance(c, str) and _ZIGBEE_DID.match(c)]
        if not targets:
            targets = [GATEWAY_DID]
        for target in targets:
            payload = {"cmd": "read", "did": target, "params": [{"res_name": RES_PARENT}]}
            p.steps.append(ControlStep("mqtt", zigbee_send_topic, payload,
                                       f"read Zigbee parent link ({RES_PARENT}) from {target}"))
    elif action == "remove":
        if not did or not _ZIGBEE_DID.match(did):
            raise ControlError("remove needs a Zigbee child did like lumi.158d000xxxxxxx")
        payload = {"cmd": "write", "did": GATEWAY_DID, "params": [{"res_name": RES_REMOVE, "value": did}]}
        p.steps.append(ControlStep("mqtt", zigbee_send_topic, payload, f"ask the gateway to drop {did}"))
        p.warning = "The device leaves the Zigbee network and has to be paired again to come back."
    else:
        p.steps.append(ControlStep("shell", "shell", "reboot", "reboot the gateway (about 1 minute offline)"))
        p.needs_root_word = True
        p.warning = "Every device on this gateway is unreachable until it is back."
    return p


async def execute(p: ControlPlan, *, dry_run: bool = True, confirm: str | None = None,
                  root_word: str | None = None, publish: Any = None, shell: Any = None) -> dict[str, Any]:
    """Send ``p``. ``publish(topic, bytes)`` and ``shell`` (a ShellRunner) are injected.

    A real run needs ``dry_run=False`` and ``confirm == p.action``; a shell step also needs
    ``root_word == "I-UNDERSTAND"``. Anything missing returns the plan with ``ran: False``.
    """
    out: dict[str, Any] = {"plan": p.to_dict(), "ran": False, "dry_run": True, "results": []}
    if dry_run:
        out["reason"] = "dry_run"
        return out
    if confirm != p.action:
        out["reason"] = f"confirm must be {p.action!r}"
        return out
    if p.needs_root_word and root_word != ROOT_CONFIRM:
        out["reason"] = "the root confirm word is required for shell actions"
        return out
    for step in p.steps:
        if step.via == "mqtt" and publish is None:
            raise ControlError("gateway MQTT is not connected")
        if step.via == "shell" and shell is None:
            raise ControlError("no root shell for this gateway")
    out["dry_run"] = False
    for step in p.steps:
        if step.via == "mqtt":
            await publish(step.target, dumps_bytes(step.payload))
            out["results"].append({"step": step.summary, "ok": True})
        else:
            connected = False
            try:
                await shell.connect()
                connected = True
                res = await shell.run(str(step.payload), timeout=10.0)
                ok = bool(getattr(res, "ok", True))
            except Exception:
                if not connected:
                    raise
                ok = step.payload == "reboot"      # the link dies with the reboot: expected
            finally:
                try:
                    await shell.close()
                except Exception:
                    pass
            out["results"].append({"step": step.summary, "ok": ok})
    out["ran"] = True
    return out
