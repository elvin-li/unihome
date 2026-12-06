"""Coverage for sgcc.tariff selection, calibration/fitting, daily costs, plus statistics/store gaps."""
from __future__ import annotations

import calendar
import datetime as dt
from pathlib import Path

import pytest

from unihome.platforms.sgcc import store as sgcc_store
from unihome.platforms.sgcc import tariff as tf
from unihome.platforms.sgcc.statistics import slug_user
from unihome.platforms.sgcc.tariff import (
    FUJIAN_EV_TOU,
    FUJIAN_RESIDENT_TOU,
    Tariff,
    calibrate,
    complete_months,
    daily_costs,
    day_cost,
    day_period_costs,
    estimate_month,
    flat_tariff,
    month_status,
    price_table,
    select_tariff,
    tier_cost,
)


def _month_rows(year: int, month: int, peak: float, valley: float, flat: float = 3.0) -> list[dict]:
    days = calendar.monthrange(year, month)[1]
    return [
        {
            "date": f"{year}-{month:02d}-{d:02d}",
            "total_usage": peak + valley + flat,
            "peak_usage": peak,
            "tip_usage": 0.0,
            "valley_usage": valley,
            "flat_usage": flat,
        }
        for d in range(1, days + 1)
    ]


def test_tariff_helpers_and_selection() -> None:
    t = Tariff("k", "n", (), (), {"flat": 0.1})
    assert t.price(0, "peak") == 0.1          # no tier prices: adjustment only
    assert t.adj("peak") == 0.1               # falls back to the flat adjustment
    assert FUJIAN_RESIDENT_TOU.tier_of(1000) == 2
    assert FUJIAN_RESIDENT_TOU.price(99, "flat") == 0.7983   # tier index is clamped
    assert select_tariff({}, [], override="fj_ev_tou") is FUJIAN_EV_TOU
    assert select_tariff({"province": "35", "sort_code": "02"}, []) is FUJIAN_EV_TOU
    assert select_tariff({"province": "35"}, []) is FUJIAN_RESIDENT_TOU
    billed = [
        {"month": "2026-10", "total_usage": 100.0, "total_charge": 50.0},
        {"month": "2026-11", "total_usage": 200.0, "total_charge": 80.0},
        {"month": "2026-09", "total_usage": 0.0, "total_charge": 0.0},
    ]
    avg = select_tariff({"province": "11"}, billed)
    assert avg.key == "flat" and avg.tier_prices == (0.4,) and "2026-11" in avg.source
    assert select_tariff({}, []).tier_prices == (0.0,)
    assert flat_tariff(1.23456, "s").tier_prices == (1.2346,)


def test_tier_and_day_costs() -> None:
    t = FUJIAN_RESIDENT_TOU
    assert tier_cost(t, 5, 5) == 0.0
    assert tier_cost(t, 220, 240) == pytest.approx(10 * 0.4983 + 10 * 0.5483)
    assert day_cost(t, {"total_usage": 0}, 0) == 0.0
    assert day_period_costs(t, {"total_usage": -1}, 0) == dict.fromkeys(tf.PERIODS, 0.0)
    row = {"total_usage": 10.0, "peak_usage": 2.0, "valley_usage": 3.0}   # 5 kWh untimed
    parts = day_period_costs(t, row, 0.0)
    assert sum(parts.values()) == pytest.approx(day_cost(t, row, 0.0))
    assert parts["flat"] > 0


def test_complete_months_filters() -> None:
    rows = _month_rows(2026, 11, 1, 1)
    total = sum(r["total_usage"] for r in rows)
    bills = {"2026-11": {"total_usage": total, "total_charge": 100.0}}
    assert complete_months({"2026-11": rows}, bills) == ["2026-11"]
    assert complete_months({"2026-11": rows[:-1]}, bills) == []                  # incomplete month
    assert complete_months({"2026-11": rows}, {"2026-11": {"total_usage": total * 2, "total_charge": 1}}) == []
    assert complete_months({"2026-11": rows}, {"2026-11": {"total_usage": total}}) == []   # no charge
    assert complete_months({"2026-11": rows}, {}) == []
    assert complete_months({"bad": rows, "2026-13": rows}, {"bad": bills["2026-11"], "2026-13": bills["2026-11"]}) == []


def test_calibrate_fits_peak_valley_and_reports_residuals() -> None:
    truth = FUJIAN_RESIDENT_TOU.with_adjust({"peak": 0.20, "tip": 0.20, "valley": -0.35}, "truth")
    daily: list[dict] = []
    months: list[dict] = []
    for month, (peak, valley) in zip((8, 9, 10, 11), ((5.0, 1.0), (1.0, 6.0), (4.0, 4.0), (2.0, 7.0))):
        rows = _month_rows(2026, month, peak, valley)
        daily += rows
        est = estimate_month(truth, rows)
        months.append({
            "month": f"2026-{month:02d}",
            "total_usage": sum(r["total_usage"] for r in rows),
            "total_charge": sum(d["cost"] for d in est),
        })
    fitted, report = calibrate(FUJIAN_RESIDENT_TOU, daily, months)
    assert fitted is not FUJIAN_RESIDENT_TOU
    assert report["max_residual"] < 0.5 and "账单拟合" in report["source"]
    assert fitted.adj("peak") == pytest.approx(0.20, abs=0.01)
    assert fitted.adj("valley") == pytest.approx(-0.35, abs=0.01)

    # too few months: residual is large but nothing can be fitted
    same, rep2 = calibrate(FUJIAN_RESIDENT_TOU, daily[:61], months[:2])
    assert same is FUJIAN_RESIDENT_TOU and rep2["max_residual"] > 2.0

    # no usable months
    _t, rep3 = calibrate(FUJIAN_RESIDENT_TOU, daily, [])
    assert rep3["max_residual"] is None

    # a flat tariff is never fitted even when residuals are big
    flat = flat_tariff(0.1, "x")
    t4, rep4 = calibrate(flat, daily, months)
    assert t4 is flat and rep4["max_residual"] > 2.0


def test_fit_is_skipped_for_degenerate_usage() -> None:
    rows = []
    for month in (8, 9, 10):
        rows += _month_rows(2026, month, 0.0, 0.0, 5.0)    # no peak/valley split: det == 0
    bills = {
        f"2026-{m:02d}": {"total_usage": 5.0 * calendar.monthrange(2026, m)[1], "total_charge": 999.0}
        for m in (8, 9, 10)
    }
    by_month = tf.group_by_month(rows)
    assert tf.fit_peak_valley(FUJIAN_RESIDENT_TOU, by_month, bills, sorted(bills)) is None


def test_daily_costs_open_month_missing_rows_and_zero_total() -> None:
    rows_nov = _month_rows(2026, 11, 2.0, 2.0)[:5]
    out = daily_costs(FUJIAN_RESIDENT_TOU, rows_nov, [])
    assert len(out) == 5 and all(r["estimated"] for r in out)

    # month with a bill but no daily rows becomes one entry on the 1st
    out2 = daily_costs(FUJIAN_RESIDENT_TOU, [], [{"month": "2026-10", "total_usage": 1, "total_charge": 12.345}])
    assert [(r["date"], r["estimated"]) for r in out2] == [("2026-10-01", False)]
    assert out2[0]["cost"] == round(12.345, 2)
    # months without a bill and without rows are skipped entirely
    assert daily_costs(FUJIAN_RESIDENT_TOU, [], [{"month": "2026-10", "total_charge": 0}]) == []

    # zero estimated total: the whole bill lands on the last day
    zero = [{"date": "2026-11-01", "total_usage": 0.0}, {"date": "2026-11-02", "total_usage": 0.0}]
    out3 = daily_costs(FUJIAN_RESIDENT_TOU, zero, [{"month": "2026-11", "total_charge": 7.0}])
    assert [r["cost"] for r in out3] == [0.0, 7.0]
    assert out3[-1]["periods"]["flat"] == 7.0

    # scaled to the bill
    out4 = daily_costs(FUJIAN_RESIDENT_TOU, rows_nov, [{"month": "2026-11", "total_charge": 50.0}])
    assert sum(r["cost"] for r in out4) == pytest.approx(50.0)
    assert all(sum(r["periods"].values()) == pytest.approx(r["cost"], abs=1e-3) for r in out4)


def test_periods_to_scaling() -> None:
    scaled = tf._periods_to({"peak": 2.0, "valley": 1.0}, 6.0)
    assert sum(scaled.values()) == pytest.approx(6.0) and scaled["peak"] == 4.0
    assert tf._periods_to({}, 3.0)["flat"] == 3.0


def test_month_status_for_empty_and_tierless_tariffs() -> None:
    empty = month_status(FUJIAN_EV_TOU, [], today=dt.date(2026, 11, 5))
    assert empty["usage"] == 0 and empty["avg_price"] is None
    assert empty["days_covered"] == 0 and empty["projected_usage"] == 0
    assert empty["tier_name"] == "不分档" and empty["tier_limit"] is None
    full = month_status(FUJIAN_RESIDENT_TOU, _month_rows(2026, 11, 10, 5)[:3], today=dt.date(2026, 11, 5))
    assert full["tier"] == 0 and full["to_next_tier"] > 0 and full["projected_cost"] > 0
    bad_date = [{"date": "2026-11-xx", "total_usage": 3.0}]
    assert month_status(FUJIAN_RESIDENT_TOU, bad_date, today=dt.date(2026, 11, 5))["days_covered"] == 0
    table = price_table(FUJIAN_RESIDENT_TOU)
    assert set(table["prices"]) == {"第一档", "第二档", "第三档"}
    assert set(price_table(FUJIAN_EV_TOU)["prices"]) == {"全部"}


def test_slug_user_requires_digits() -> None:
    assert slug_user("ab12-34") == "1234"
    with pytest.raises(ValueError, match="no digits"):
        slug_user("abc")


def test_store_atomic_write_cleans_up_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "d" / "s.json"
    sgcc_store.atomic_write_json(target, {"a": 1})
    assert target.read_text(encoding="utf-8").strip().startswith("{")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    from unihome.core import _io as core_io

    monkeypatch.setattr(core_io.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        sgcc_store.atomic_write_json(target, {"a": 2})
    assert list(target.parent.glob("*.tmp")) == [] and "1" in target.read_text(encoding="utf-8")
