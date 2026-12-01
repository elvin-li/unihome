"""Build Home Assistant long-term statistics payloads for SGCC energy & cost."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .tariff import PERIOD_FIELDS, PERIOD_NAMES, PERIODS

STAT_SOURCE = "sgcc"
ENERGY_UNIT = "kWh"
COST_UNIT = "CNY"
MEAN_TYPE_NONE = 0
UNIT_CLASS_ENERGY = "energy"
UNIT_CLASS_NONE = None


def slug_user(user_id: str) -> str:
    digits = "".join(ch for ch in str(user_id) if ch.isdigit())
    if not digits:
        raise ValueError(f"user_id has no digits: {user_id!r}")
    return digits


def display_tag(user_id: str) -> str:
    digits = slug_user(user_id)
    return f"···{digits[-4:]}" if len(digits) > 4 else digits


def usage_statistic_id(user_id: str) -> str:
    return f"{STAT_SOURCE}:electricity_usage_{slug_user(user_id)}"


def cost_statistic_id(user_id: str) -> str:
    return f"{STAT_SOURCE}:electricity_cost_{slug_user(user_id)}"


def period_usage_statistic_id(user_id: str, period: str) -> str:
    return f"{STAT_SOURCE}:electricity_usage_{period}_{slug_user(user_id)}"


def period_cost_statistic_id(user_id: str, period: str) -> str:
    return f"{STAT_SOURCE}:electricity_cost_{period}_{slug_user(user_id)}"


def running_sum(values: Iterable[float | None]) -> list[float]:
    total = 0.0
    out: list[float] = []
    for v in values:
        total += float(v or 0.0)
        out.append(round(total, 3))
    return out


def period_usage(row: dict[str, Any], period: str) -> float:
    val = max(0.0, float(row.get(PERIOD_FIELDS[period]) or 0.0))
    if period == "flat":
        total = max(0.0, float(row.get("total_usage") or 0.0))
        timed = sum(max(0.0, float(row.get(PERIOD_FIELDS[p]) or 0.0)) for p in PERIODS)
        val += max(0.0, total - timed)
    return val


def active_periods(daily: list[dict[str, Any]]) -> list[str]:
    return [p for p in PERIODS if any(period_usage(r, p) > 0 for r in daily)]


def _with_month_first_points(costs: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = sorted((dict(c) for c in costs if c.get("date")), key=lambda c: str(c["date"]))
    have = {str(c["date"]) for c in rows}
    months = {str(c["date"])[:7] for c in rows}
    for m in months:
        first = f"{m}-01"
        if first not in have:
            rows.append({"date": first, "cost": 0.0, "estimated": True, "periods": {}})
    rows.sort(key=lambda c: str(c["date"]))
    return rows


def build_usage_statistics(user_id: str, daily: list[dict[str, Any]], tz_suffix: str = "+08:00") -> dict[str, Any]:
    rows = sorted((r for r in daily if r.get("date")), key=lambda r: str(r["date"]))
    states = [max(0.0, float(r.get("total_usage") or 0.0)) for r in rows]
    sums = running_sum(states)
    return {
        "has_mean": False,
        "has_sum": True,
        "mean_type": MEAN_TYPE_NONE,
        "unit_class": UNIT_CLASS_ENERGY,
        "statistic_id": usage_statistic_id(user_id),
        "source": STAT_SOURCE,
        "name": f"国网用电量 {slug_user(user_id)}",
        "unit_of_measurement": ENERGY_UNIT,
        "stats": [
            {"start": f'{r["date"]}T00:00:00{tz_suffix}', "state": s_state, "sum": s}
            for r, s_state, s in zip(rows, states, sums)
        ],
    }


def build_daily_cost_statistics(user_id: str, costs: list[dict[str, Any]], tz_suffix: str = "+08:00") -> dict[str, Any]:
    rows = _with_month_first_points(c for c in costs if c.get("date"))
    states = [max(0.0, round(float(c.get("cost") or 0.0), 4)) for c in rows]
    sums = running_sum(states)
    return {
        "has_mean": False,
        "has_sum": True,
        "mean_type": MEAN_TYPE_NONE,
        "unit_class": UNIT_CLASS_NONE,
        "statistic_id": cost_statistic_id(user_id),
        "source": STAT_SOURCE,
        "name": f"国网电费 {slug_user(user_id)}",
        "unit_of_measurement": COST_UNIT,
        "stats": [
            {"start": f'{c["date"]}T00:00:00{tz_suffix}', "state": s_state, "sum": s}
            for c, s_state, s in zip(rows, states, sums)
        ],
    }


def build_period_usage_statistics(
    user_id: str,
    daily: list[dict[str, Any]],
    period: str,
    tz_suffix: str = "+08:00",
) -> dict[str, Any]:
    rows = sorted((r for r in daily if r.get("date")), key=lambda r: str(r["date"]))
    states = [period_usage(r, period) for r in rows]
    sums = running_sum(states)
    return {
        "has_mean": False,
        "has_sum": True,
        "mean_type": MEAN_TYPE_NONE,
        "unit_class": UNIT_CLASS_ENERGY,
        "statistic_id": period_usage_statistic_id(user_id, period),
        "source": STAT_SOURCE,
        "name": f"国网{PERIOD_NAMES[period]}电量 {slug_user(user_id)}",
        "unit_of_measurement": ENERGY_UNIT,
        "stats": [
            {"start": f'{r["date"]}T00:00:00{tz_suffix}', "state": s_state, "sum": s}
            for r, s_state, s in zip(rows, states, sums)
        ],
    }


def build_period_cost_statistics(
    user_id: str,
    costs: list[dict[str, Any]],
    period: str,
    tz_suffix: str = "+08:00",
) -> dict[str, Any]:
    rows = sorted(
        (c for c in costs if c.get("date") and isinstance(c.get("periods"), dict) and period in c["periods"]),
        key=lambda c: str(c["date"]),
    )
    states = [max(0.0, round(float(c["periods"].get(period) or 0.0), 4)) for c in rows]
    sums = running_sum(states)
    return {
        "has_mean": False,
        "has_sum": True,
        "mean_type": MEAN_TYPE_NONE,
        "unit_class": UNIT_CLASS_NONE,
        "statistic_id": period_cost_statistic_id(user_id, period),
        "source": STAT_SOURCE,
        "name": f"国网{PERIOD_NAMES[period]}电费 {slug_user(user_id)}",
        "unit_of_measurement": COST_UNIT,
        "stats": [
            {"start": f'{c["date"]}T00:00:00{tz_suffix}', "state": s_state, "sum": s}
            for c, s_state, s in zip(rows, states, sums)
        ],
    }


def build_all_account_statistics(
    user_id: str,
    daily: list[dict[str, Any]],
    costs: list[dict[str, Any]],
    tz_suffix: str = "+08:00",
) -> list[dict[str, Any]]:
    """Build all Energy statistics series (usage, cost, and active TOU sub-series)."""
    series: list[dict[str, Any]] = []
    if daily:
        series.append(build_usage_statistics(user_id, daily, tz_suffix))
    if costs:
        series.append(build_daily_cost_statistics(user_id, costs, tz_suffix))
    for period in active_periods(daily):
        series.append(build_period_usage_statistics(user_id, daily, period, tz_suffix))
        pc = build_period_cost_statistics(user_id, costs, period, tz_suffix)
        if pc["stats"]:
            series.append(pc)
    return series
