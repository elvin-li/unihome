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
    digits = "".join(ch for ch in str(user_id) if ch.isascii() and ch.isdigit())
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


def _with_month_first_points(costs: Iterable[dict[str, Any]], *, is_sorted: bool = False) -> list[dict[str, Any]]:
    rows = [dict(c) for c in costs if c.get("date")]
    if not is_sorted:
        rows.sort(key=lambda c: str(c["date"]))
    have = {str(c["date"]) for c in rows}
    months = {str(c["date"])[:7] for c in rows}
    added = False
    for m in months:
        first = f"{m}-01"
        if first not in have:
            rows.append({"date": first, "cost": 0.0, "estimated": True, "periods": {}})
            added = True
    if added:
        rows.sort(key=lambda c: str(c["date"]))
    return rows


def _series(rows: list[dict[str, Any]], states: list[float], *, statistic_id: str, name: str, unit: str,
            unit_class: str | None, tz_suffix: str) -> dict[str, Any]:
    """One HA long-term statistics series: a daily ``state`` and its running ``sum`` per row."""
    sums = running_sum(states)
    return {
        "has_sum": True,
        "mean_type": MEAN_TYPE_NONE,
        "unit_class": unit_class,
        "statistic_id": statistic_id,
        "source": STAT_SOURCE,
        "name": name,
        "unit_of_measurement": unit,
        "stats": [
            {"start": f'{r["date"]}T00:00:00{tz_suffix}', "state": s_state, "sum": s}
            for r, s_state, s in zip(rows, states, sums, strict=True)
        ],
    }


def _usage_stats(user_id: str, rows: list[dict[str, Any]], tz_suffix: str) -> dict[str, Any]:
    states = [max(0.0, float(r.get("total_usage") or 0.0)) for r in rows]
    return _series(rows, states, statistic_id=usage_statistic_id(user_id), name=f"国网用电量 {slug_user(user_id)}",
                   unit=ENERGY_UNIT, unit_class=UNIT_CLASS_ENERGY, tz_suffix=tz_suffix)


def _daily_cost_stats(user_id: str, rows: list[dict[str, Any]], tz_suffix: str) -> dict[str, Any]:
    states = [max(0.0, round(float(c.get("cost") or 0.0), 4)) for c in rows]
    return _series(rows, states, statistic_id=cost_statistic_id(user_id), name=f"国网电费 {slug_user(user_id)}",
                   unit=COST_UNIT, unit_class=UNIT_CLASS_NONE, tz_suffix=tz_suffix)


def _period_usage_stats(user_id: str, rows: list[dict[str, Any]], period: str, tz_suffix: str) -> dict[str, Any]:
    states = [period_usage(r, period) for r in rows]
    return _series(rows, states, statistic_id=period_usage_statistic_id(user_id, period), name=f"国网{PERIOD_NAMES[period]}电量 {slug_user(user_id)}",
                   unit=ENERGY_UNIT, unit_class=UNIT_CLASS_ENERGY, tz_suffix=tz_suffix)


def _period_cost_stats(user_id: str, rows: list[dict[str, Any]], period: str, tz_suffix: str) -> dict[str, Any]:
    states = [max(0.0, round(float(c["periods"].get(period) or 0.0), 4)) for c in rows]
    return _series(rows, states, statistic_id=period_cost_statistic_id(user_id, period), name=f"国网{PERIOD_NAMES[period]}电费 {slug_user(user_id)}",
                   unit=COST_UNIT, unit_class=UNIT_CLASS_NONE, tz_suffix=tz_suffix)


def resolve_ha_tz_suffix(hass: Any = None, fallback: str = "+08:00") -> str:
    """Resolve the formatted UTC offset (e.g. ``+08:00``) for Home Assistant's configured time zone."""
    tz_name = getattr(getattr(hass, "config", None), "time_zone", None) if hass is not None else None
    if not tz_name or not isinstance(tz_name, str):
        return fallback
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        off = datetime.now(ZoneInfo(tz_name)).utcoffset()
        if off is None:
            return fallback
        total_min = int(off.total_seconds() // 60)
        sign = "+" if total_min >= 0 else "-"
        abs_min = abs(total_min)
        return f"{sign}{abs_min // 60:02d}:{abs_min % 60:02d}"
    except Exception:
        return fallback


def build_usage_statistics(user_id: str, daily: list[dict[str, Any]], tz_suffix: str = "+08:00") -> dict[str, Any]:
    rows = sorted((r for r in daily if r.get("date")), key=lambda r: str(r["date"]))
    return _usage_stats(user_id, rows, tz_suffix)


def build_daily_cost_statistics(user_id: str, costs: list[dict[str, Any]], tz_suffix: str = "+08:00") -> dict[str, Any]:
    rows = _with_month_first_points(c for c in costs if c.get("date"))
    return _daily_cost_stats(user_id, rows, tz_suffix)


def build_all_account_statistics(
    user_id: str,
    daily: list[dict[str, Any]],
    costs: list[dict[str, Any]],
    tz_suffix: str = "+08:00",
) -> list[dict[str, Any]]:
    """Build all Energy statistics series (usage, cost, and active TOU sub-series)."""
    series: list[dict[str, Any]] = []
    sorted_daily = sorted((r for r in daily if r.get("date")), key=lambda r: str(r["date"])) if daily else []
    sorted_costs = sorted((c for c in costs if c.get("date")), key=lambda c: str(c["date"])) if costs else []
    if daily:
        series.append(_usage_stats(user_id, sorted_daily, tz_suffix))
    if costs:
        series.append(_daily_cost_stats(user_id, _with_month_first_points(sorted_costs, is_sorted=True), tz_suffix))
    for period in active_periods(daily):
        series.append(_period_usage_stats(user_id, sorted_daily, period, tz_suffix))
        p_rows = [c for c in sorted_costs if isinstance(c.get("periods"), dict) and period in c["periods"]]
        pc = _period_cost_stats(user_id, p_rows, period, tz_suffix)
        if pc["stats"]:
            series.append(pc)
    return series
