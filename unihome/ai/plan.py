"""Strict reply schema and validator for AI plans.

The model must answer one JSON object::

    {"actions": [{"device": "d1", "prop": "light.on", "value": true},
                 {"device": "d2", "action": "fan.toggle", "args": []}],
     "reply": "short answer for the user", "reason": "why"}

Nothing else is accepted: unknown keys, raw miio or gateway commands, devices the user did
not allow, read-only or string props, values out of type, range, step or enum, and actions
that are not in the catalog are rejected one by one with a reason. Steps on risky devices are
kept but marked ``needs_confirm`` (they only run after a confirm in the panel), and any step
that could unlock a lock is rejected outright.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .catalog import _LOCK_OPEN_WORDS, RISK_LOCK, AiAction, AiDevice, AiProp, Catalog, clean_text

MAX_ACTIONS = 64
REPLY_LEN = 300
REASON_LEN = 200
TOP_KEYS = frozenset({"actions", "reply", "reason"})
SET_KEYS = frozenset({"device", "prop", "value"})
ACTION_KEYS = frozenset({"device", "action", "args"})
_LOCKING = ("lock",)
_UNLOCKING = _LOCK_OPEN_WORDS
_LOCKING_ALL = (*_LOCKING, "上锁", "反锁", "落锁", "锁门")
_UNLOCKING_ALL = (*_UNLOCKING, "toggle", "切换", "解锁", "开锁", "开门")


class PlanError(ValueError):
    """The reply as a whole is not a plan (not an object, unknown top-level keys, too many)."""


@dataclass(slots=True)
class Step:
    did: str
    alias: str
    name: str                       # device name (cleaned)
    kind: str                       # "set" | "action"
    target: str                     # prop id or action id
    siid: int
    iid: int                        # piid for "set", aiid for "action"
    value: Any = None               # "set": the coerced spec value
    args: tuple[Any, ...] = ()      # "action": coerced params
    risk: str | None = None
    needs_confirm: bool = False
    shown: Any = None               # value as the user reads it (enum label)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"did": self.did, "device": self.alias, "name": self.name,
                             "kind": self.kind, "target": self.target,
                             "needs_confirm": self.needs_confirm}
        if self.kind == "set":
            d["value"] = self.shown if self.shown is not None else self.value
        else:
            d["args"] = list(self.args)
        if self.risk:
            d["risk"] = self.risk
        return d

    def key(self) -> tuple[str, str, int, int]:
        return (self.did, self.kind, self.siid, self.iid)


@dataclass(slots=True)
class Rejection:
    index: int
    reason: str
    device: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "reason": self.reason, "device": self.device}


@dataclass(slots=True)
class Plan:
    steps: list[Step] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    reply: str = ""
    reason: str = ""

    @property
    def safe_steps(self) -> list[Step]:
        return [s for s in self.steps if not s.needs_confirm]

    @property
    def confirm_steps(self) -> list[Step]:
        return [s for s in self.steps if s.needs_confirm]

    def to_dict(self) -> dict[str, Any]:
        return {"steps": [s.to_dict() for s in self.steps],
                "rejected": [r.to_dict() for r in self.rejected],
                "reply": self.reply, "reason": self.reason}


class StepError(ValueError):
    pass


def check_value(p: AiProp, v: Any) -> tuple[Any, Any]:
    """``(spec value, shown value)`` for ``v`` on prop ``p``, or :class:`StepError`."""
    if p.type == "bool":
        if not isinstance(v, bool):
            raise StepError(f"{p.id} needs true or false")
        return v, v
    if p.type == "enum":
        for val, label in p.enum:
            if isinstance(v, str) and label.lower() == v.strip().lower():
                return val, label
        for val, label in p.enum:
            if not isinstance(v, bool) and type(v) in (int, float) and v == val:
                return val, label
        raise StepError(f"{p.id} must be one of {[lab for _v, lab in p.enum]}")
    if p.type in ("int", "float"):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise StepError(f"{p.id} needs a number")
        if p.type == "int":
            if v != int(v):
                raise StepError(f"{p.id} needs a whole number")
            v = int(v)
        if p.min is not None and p.max is not None:
            if not p.min <= v <= p.max:
                raise StepError(f"{p.id} must be within {p.min:g}..{p.max:g}")
        elif p.min is not None and v < p.min:
            raise StepError(f"{p.id} must be >= {p.min:g}")
        elif p.max is not None and v > p.max:
            raise StepError(f"{p.id} must be <= {p.max:g}")
        if p.step and p.step > 0 and math.isfinite(p.step) and p.min is not None:
            q = (v - p.min) / p.step
            if abs(q - round(q)) > 1e-6:
                raise StepError(f"{p.id} must be a multiple of {p.step:g}")
        return v, v
    raise StepError(f"{p.id} cannot be written by AI")


def _lock_safe(d: AiDevice, kind: str, target: str, shown: Any, args: tuple[Any, ...]) -> bool:
    """On a lock only clearly locking steps survive; everything else could unlock it."""
    t = target.lower().split(".")[-1]
    if kind == "action":
        return any(w in t for w in _LOCKING_ALL) and not any(w in t for w in _UNLOCKING_ALL) and not args
    if isinstance(shown, str):
        s = shown.lower()
        return any(w in s for w in _LOCKING_ALL) and not any(w in s for w in _UNLOCKING_ALL)
    return False


def check_step(raw: Any, cat: Catalog) -> Step:
    if not isinstance(raw, dict):
        raise StepError("an action must be an object")
    keys = set(raw)
    if "action" in raw:
        allowed = ACTION_KEYS
    elif "prop" in raw:
        allowed = SET_KEYS
    else:
        raise StepError("an action needs prop + value or action + args")
    extra = keys - allowed
    if extra:
        raise StepError(f"unknown keys {sorted(str(k)[:20] for k in extra)}")
    hit = cat.resolve(raw.get("device"))
    if hit is None:
        raise StepError("device is not allowed for AI")
    alias, d = hit
    if "action" in raw:
        aid = raw.get("action")
        a: AiAction | None = d.action(aid) if isinstance(aid, str) else None
        if a is None:
            raise StepError("action is not allowed")
        rargs = raw.get("args", [])
        if rargs is None:
            rargs = []
        if not isinstance(rargs, list) or len(rargs) != len(a.args):
            raise StepError(f"{a.id} takes {len(a.args)} args")
        args = tuple(check_value(p, v)[0] for p, v in zip(a.args, rargs))
        step = Step(did=d.did, alias=alias, name=d.name, kind="action", target=a.id,
                    siid=a.siid, iid=a.aiid, args=args, risk=d.risk)
    else:
        if "value" not in raw:
            raise StepError("value is missing")
        pid = raw.get("prop")
        p = d.prop(pid) if isinstance(pid, str) else None
        if p is None:
            raise StepError("prop is not in the catalog")
        if not p.writable:
            raise StepError(f"{p.id} is read only")
        value, shown = check_value(p, raw.get("value"))
        step = Step(did=d.did, alias=alias, name=d.name, kind="set", target=p.id, siid=p.siid,
                    iid=p.piid, value=value, risk=d.risk, shown=shown)
    if d.risk == RISK_LOCK and not _lock_safe(d, step.kind, step.target, step.shown, step.args):
        raise StepError("AI never unlocks a lock")
    step.needs_confirm = d.risk is not None
    return step


def validate_plan(obj: Any, cat: Catalog, *, max_actions: int = MAX_ACTIONS) -> Plan:
    """Check a model reply against the catalog. Raises :class:`PlanError` for a broken whole."""
    if not isinstance(obj, dict):
        raise PlanError("the reply must be a JSON object")
    extra = set(obj) - TOP_KEYS
    if extra:
        raise PlanError(f"unknown keys {sorted(str(k)[:20] for k in extra)[:5]}")
    actions = obj.get("actions", [])
    if actions is None:
        actions = []
    if not isinstance(actions, list):
        raise PlanError("actions must be a list")
    if len(actions) > max_actions:
        raise PlanError(f"at most {max_actions} actions")
    reply, reason = obj.get("reply", ""), obj.get("reason", "")
    plan = Plan(reply=clean_text(reply, REPLY_LEN) if isinstance(reply, str) else "",
                reason=clean_text(reason, REASON_LEN) if isinstance(reason, str) else "")
    seen: set[tuple[str, str, int, int]] = set()
    for i, raw in enumerate(actions):
        dev = raw.get("device") if isinstance(raw, dict) else None
        dev_s = clean_text(dev, 20) if isinstance(dev, str) else ""
        try:
            step = check_step(raw, cat)
        except StepError as e:
            plan.rejected.append(Rejection(i, clean_text(str(e), 120), dev_s))
            continue
        if step.key() in seen:
            plan.rejected.append(Rejection(i, "duplicate action", dev_s))
            continue
        seen.add(step.key())
        plan.steps.append(step)
    return plan


__all__ = ["MAX_ACTIONS", "Plan", "PlanError", "Rejection", "Step", "StepError", "check_step",
           "check_value", "validate_plan"]
