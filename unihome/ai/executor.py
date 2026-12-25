"""Run validated plan steps through the hub, with cooldowns, a rate limit, audit and undo.

``control`` is duck typed like :class:`unihome.core.hub.Hub`:

* ``cached(PropKey) -> PropValue | None``
* ``async set_props(did, {(siid, piid): value}) -> list[PropValue]``
* ``async action(did, siid, aiid, params) -> dict``

so every write still goes through the hub's spec check and then the router.

Safety:

* one switch (:attr:`Executor.enabled`) stops every AI action, rules and steward included;
* steps marked ``needs_confirm`` run only with ``confirm=True`` from the panel source;
* per-device cooldown and a global sliding-window rate limit for every AI source;
* the audit ring keeps time, source, action, value before and after and a short reason,
  never prompts or replies;
* :meth:`Executor.undo` writes the values from before back (actions cannot be undone).
"""
from __future__ import annotations

import itertools
import logging
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from unihome.core.types import PropKey, is_write_ok

from .catalog import RISK_LOCK, clean_text
from .plan import Step

_LOG = logging.getLogger(__name__)

DEVICE_COOLDOWN_S = 2.0
RATE_PER_MIN = 128
AUDIT_SIZE = 200
CONFIRM_SOURCES = frozenset({"panel"})
SOURCE_UNDO = "undo"


@dataclass(slots=True)
class AuditEntry:
    ts: float
    batch: int
    source: str
    did: str
    name: str
    kind: str
    target: str
    siid: int
    iid: int
    value: Any
    before: Any = None
    after: Any = None
    ok: bool = False
    error: str = ""
    reason: str = ""
    undone: bool = False
    risk: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts, "batch": self.batch, "source": self.source, "did": self.did,
            "name": self.name, "kind": self.kind, "target": self.target,
            "siid": self.siid, "iid": self.iid, "value": self.value,
            "before": self.before, "after": self.after, "ok": self.ok,
            "error": self.error, "reason": self.reason, "undone": self.undone,
            "risk": self.risk,
        }


@dataclass(slots=True)
class RunResult:
    batch: int
    done: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"batch": self.batch, "done": self.done, "skipped": self.skipped}


class Executor:
    __slots__ = (
        "_audit",
        "_batches",
        "_last_by_did",
        "_window",
        "clock",
        "control",
        "cooldown_s",
        "enabled",
        "listeners",
        "rate_per_min",
        "wall",
    )

    def __init__(
        self,
        control: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        cooldown_s: float = DEVICE_COOLDOWN_S,
        rate_per_min: int = RATE_PER_MIN,
        audit_size: int = AUDIT_SIZE,
    ) -> None:
        self.control = control
        self.clock = clock
        self.wall = wall
        self.cooldown_s = float(cooldown_s)
        self.rate_per_min = int(rate_per_min)
        self.enabled = True
        self._audit: deque[AuditEntry] = deque(maxlen=max(0, int(audit_size)))
        self._last_by_did: dict[str, float] = {}
        self._window: deque[float] = deque()
        self._batches = itertools.count(1)
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    # ------------------------------------------------------------ helpers

    def _before(self, step: Step) -> Any:
        if step.kind != "set":
            return None
        cached = getattr(self.control, "cached", None)
        pv = cached(PropKey(step.did, step.siid, step.iid)) if callable(cached) else None
        return pv.value if pv is not None and getattr(pv, "code", 0) == 0 else None

    def _rate_ok(self, now: float) -> bool:
        while self._window and now - self._window[0] >= 60.0:
            self._window.popleft()
        return len(self._window) < self.rate_per_min

    def _record(self, row: AuditEntry) -> AuditEntry:
        self._audit.append(row)
        if self.listeners:
            d = row.to_dict()
            for cb in tuple(self.listeners):
                try:
                    cb(dict(d))
                except Exception:
                    _LOG.exception("AI audit listener failed")
        return row

    def _row(self, batch: int, step: Step, source: str, reason: str) -> AuditEntry:
        return AuditEntry(
            ts=round(self.wall(), 3), batch=batch, source=clean_text(source, 40),
            did=step.did, name=step.name, kind=step.kind, target=step.target,
            siid=step.siid, iid=step.iid,
            value=step.value if step.kind == "set" else list(step.args),
            reason=clean_text(reason, 120), risk=step.risk,
        )

    # --------------------------------------------------------------- run

    async def run(
        self,
        steps: Iterable[Step],
        *,
        source: str,
        reason: str = "",
        confirm: bool = False,
        cooldown: bool = True,
    ) -> RunResult:
        """Run ``steps``. ``cooldown=False`` is for an explicit user command (the fast path):
        the same device may be written again at once; the global rate limit still applies."""
        return await self._run(steps, source=source, reason=reason, confirm=confirm,
                               cooldown=cooldown)

    async def _run(
        self,
        steps: Iterable[Step],
        *,
        source: str,
        reason: str = "",
        confirm: bool = False,
        cooldown: bool = True,
        outcomes: list[bool] | None = None,
    ) -> RunResult:
        res = RunResult(batch=next(self._batches))
        confirmed = confirm and source in CONFIRM_SOURCES
        batch_allowed_dids: set[str] = set()
        batch_seen_targets: set[tuple[str, str, int, int]] = set()
        for step in steps:
            row = self._row(res.batch, step, source, reason)
            target_key = (step.did, step.kind, step.siid, step.iid)
            eff_cooldown = cooldown and not (
                step.did in batch_allowed_dids and target_key not in batch_seen_targets
            )
            why = self._gate(step, source, confirmed, eff_cooldown)
            if why:
                row.error = why
                self._record(row)
                res.skipped.append({**step.to_dict(), "why": why})
                if outcomes is not None:
                    outcomes.append(False)
                continue
            batch_allowed_dids.add(step.did)
            batch_seen_targets.add(target_key)
            now = self.clock()
            if len(self._last_by_did) > 256:
                cutoff = now - self.cooldown_s
                self._last_by_did = {k: t for k, t in self._last_by_did.items() if t > cutoff}
                if len(self._last_by_did) >= 1024:
                    oldest_key = min(self._last_by_did, key=self._last_by_did.__getitem__)
                    self._last_by_did.pop(oldest_key, None)
            self._last_by_did[step.did] = now
            if source != SOURCE_UNDO:
                self._window.append(now)
            row.before = self._before(step)
            try:
                ok, after = await self._apply(step)
            except Exception as e:      # spec check or transport failure: audited, not raised
                ok, after = False, None
                row.error = clean_text(type(e).__name__, 40)
            row.ok, row.after = ok, after
            if not ok and not row.error:
                row.error = "device refused"
            self._record(row)
            if outcomes is not None:
                outcomes.append(ok)
            (res.done if ok else res.skipped).append(
                {**step.to_dict(), **({} if ok else {"why": row.error})})
        return res

    def _gate(self, step: Step, source: str, confirmed: bool, cooldown: bool = True) -> str:
        if not self.enabled:
            return "AI actions are switched off"
        if step.needs_confirm and not confirmed and source != SOURCE_UNDO:
            return "needs confirm in the UniHome panel"
        if source == SOURCE_UNDO:
            return ""
        now = self.clock()
        if len(self._last_by_did) > 128:
            cutoff = now - self.cooldown_s
            self._last_by_did = {k: t for k, t in self._last_by_did.items() if t > cutoff}
        last = self._last_by_did.get(step.did)
        if cooldown and last is not None and now - last < self.cooldown_s:
            return "device cooldown"
        if not self._rate_ok(now):
            return "rate limit"
        return ""

    async def _apply(self, step: Step) -> tuple[bool, Any]:
        if step.kind == "set":
            res = await self.control.set_props(step.did, {(step.siid, step.iid): step.value})
            codes = [getattr(r, "code", -1) for r in res or ()]
            ok = bool(codes) and all(is_write_ok(c) for c in codes)
            return ok, step.value if ok else None
        out = await self.control.action(step.did, step.siid, step.iid, step.args)
        code = out.get("code", 0) if isinstance(out, dict) else 0
        return is_write_ok(code), None

    # -------------------------------------------------------------- audit

    def audit(self, limit: int = AUDIT_SIZE) -> list[dict[str, Any]]:
        n = max(0, int(limit))
        if n == 0:
            return []
        rows = list(self._audit)[-n:]
        return [r.to_dict() for r in reversed(rows)]

    def last_batch(self, *, undoable: bool = True) -> int | None:
        for r in reversed(self._audit):
            if r.source == SOURCE_UNDO:
                continue
            if not undoable or (r.ok and r.kind == "set" and not r.undone
                                and r.before is not None):
                return int(r.batch)
        return None

    async def undo(self, batch: int | None = None) -> RunResult:
        """Write back the values from before ``batch`` (default: the last undoable batch)."""
        if batch is None:
            batch = self.last_batch()
        rows = [r for r in self._audit if batch is not None and r.batch == batch
                and r.source != SOURCE_UNDO]
        pairs: list[tuple[AuditEntry, Step]] = []
        skipped: list[dict[str, Any]] = []
        for r in reversed(rows):
            if not r.ok or r.undone:
                continue
            if r.risk == RISK_LOCK:
                skipped.append({"did": r.did, "target": r.target,
                                "why": "AI never unlocks a lock"})
                continue
            if r.kind != "set" or r.before is None:
                skipped.append({"did": r.did, "target": r.target,
                                "why": "cannot be undone"})
                continue
            pairs.append((r, Step(did=r.did, alias="", name=r.name, kind="set",
                                  target=r.target, siid=r.siid, iid=r.iid,
                                  value=r.before, risk=r.risk)))
        outcomes: list[bool] = []
        res = await self._run([s for _, s in pairs], source=SOURCE_UNDO,
                              reason=f"undo batch {batch}", outcomes=outcomes)
        for (orig_row, _step), ok in zip(pairs, outcomes):
            if ok:
                orig_row.undone = True
        res.skipped.extend(skipped)
        return res


__all__ = ["CONFIRM_SOURCES", "RATE_PER_MIN", "SOURCE_UNDO", "AuditEntry", "Executor", "RunResult"]
