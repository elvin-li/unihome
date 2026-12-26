"""Daily re-login budget guard to prevent RK001 account lockout."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import time
from typing import Any

from unihome.core._io import atomic_write_json

DEFAULT_BUDGET = 2
_CHINA_TZ = dt.timezone(dt.timedelta(hours=8))


def _today(now: float | None = None) -> str:
    ts = now if now is not None else time.time()
    return dt.datetime.fromtimestamp(ts, tz=_CHINA_TZ).strftime("%Y-%m-%d")


def _normalize(state: object, today: str) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {"date": today, "count": 0}
    date = state.get("date")
    count = state.get("count")
    if date != today or isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return {"date": today, "count": 0}
    return {"date": today, "count": count}


def consume(state: object, today: str, budget: int = DEFAULT_BUDGET) -> tuple[bool, dict[str, Any]]:
    """Pure transition: consume 1 daily login attempt if under budget."""
    cur = _normalize(state, today)
    if cur["count"] >= max(0, int(budget)):
        return False, cur
    cur["count"] += 1
    return True, cur


def load_state(path: Path) -> object:
    """Read budget JSON state, returning {} on missing or corrupt file."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, Any], path: Path) -> None:
    """Atomically write budget state."""
    atomic_write_json(path, state, indent=None, trailing_newline=False, separators=(",", ":"))


def try_consume(path: Path, now: float | None = None, budget: int = DEFAULT_BUDGET) -> tuple[bool, int, int]:
    """Read, consume, and persist 1 login attempt for today."""
    today = _today(now)
    raw = load_state(path)
    allowed, new_state = consume(raw, today, budget)
    if allowed or raw != new_state:
        save_state(new_state, path)
    return allowed, int(new_state["count"]), max(0, int(budget))


def budget_status(path: Path, now: float | None = None, budget: int = DEFAULT_BUDGET) -> dict[str, int | str]:
    """Inspect today's login attempt count without consuming."""
    today = _today(now)
    cur = _normalize(load_state(path), today)
    b = max(0, int(budget))
    used = int(cur["count"])
    return {"date": today, "used": used, "budget": b, "remaining": max(0, b - used)}
