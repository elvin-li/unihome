"""State Grid (95598) pure-HTTP platform support and HA Energy statistics."""

from __future__ import annotations

from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_BUDGET": (".budget", "DEFAULT_BUDGET"),
    "budget_status": (".budget", "budget_status"),
    "consume": (".budget", "consume"),
    "load_state": (".budget", "load_state"),
    "save_state": (".budget", "save_state"),
    "try_consume": (".budget", "try_consume"),
    "ApiAuthError": (".client", "ApiAuthError"),
    "ApiError": (".client", "ApiError"),
    "ApiNeedsHuman": (".client", "ApiNeedsHuman"),
    "ApiRateLimited": (".client", "ApiRateLimited"),
    "ApiSessionDead": (".client", "ApiSessionDead"),
    "SGCCApi": (".client", "SGCCApi"),
    "classify_login_failure": (".client", "classify_login_failure"),
    "decrypt_response": (".client", "decrypt_response"),
    "parse_account_meta": (".client", "parse_account_meta"),
    "parse_balance": (".client", "parse_balance"),
    "parse_daily_rows": (".client", "parse_daily_rows"),
    "parse_month_rows": (".client", "parse_month_rows"),
    "password_digest": (".client", "password_digest"),
    "session_dead": (".client", "session_dead"),
    "CSGApi": (".csg_client", "CSGApi"),
    "COST_UNIT": (".statistics", "COST_UNIT"),
    "ENERGY_UNIT": (".statistics", "ENERGY_UNIT"),
    "MEAN_TYPE_NONE": (".statistics", "MEAN_TYPE_NONE"),
    "STAT_SOURCE": (".statistics", "STAT_SOURCE"),
    "UNIT_CLASS_ENERGY": (".statistics", "UNIT_CLASS_ENERGY"),
    "UNIT_CLASS_NONE": (".statistics", "UNIT_CLASS_NONE"),
    "active_periods": (".statistics", "active_periods"),
    "build_all_account_statistics": (".statistics", "build_all_account_statistics"),
    "build_daily_cost_statistics": (".statistics", "build_daily_cost_statistics"),
    "build_period_cost_statistics": (".statistics", "build_period_cost_statistics"),
    "build_period_usage_statistics": (".statistics", "build_period_usage_statistics"),
    "build_usage_statistics": (".statistics", "build_usage_statistics"),
    "display_tag": (".statistics", "display_tag"),
    "slug_user": (".statistics", "slug_user"),
    "SgccStore": (".store", "SgccStore"),
    "FUJIAN_EV_TOU": (".tariff", "FUJIAN_EV_TOU"),
    "FUJIAN_RESIDENT_TOU": (".tariff", "FUJIAN_RESIDENT_TOU"),
    "GD_RESIDENT_SUMMER": (".tariff", "GD_RESIDENT_SUMMER"),
    "GD_RESIDENT_WINTER": (".tariff", "GD_RESIDENT_WINTER"),
    "PRESETS": (".tariff", "PRESETS"),
    "Tariff": (".tariff", "Tariff"),
    "calibrate": (".tariff", "calibrate"),
    "daily_costs": (".tariff", "daily_costs"),
    "day_cost": (".tariff", "day_cost"),
    "day_period_costs": (".tariff", "day_period_costs"),
    "estimate_month": (".tariff", "estimate_month"),
    "flat_tariff": (".tariff", "flat_tariff"),
    "month_status": (".tariff", "month_status"),
    "price_table": (".tariff", "price_table"),
    "select_tariff": (".tariff", "select_tariff"),
}

__all__ = [
    "COST_UNIT",
    "DEFAULT_BUDGET",
    "ENERGY_UNIT",
    "FUJIAN_EV_TOU",
    "FUJIAN_RESIDENT_TOU",
    "GD_RESIDENT_SUMMER",
    "GD_RESIDENT_WINTER",
    "MEAN_TYPE_NONE",
    "PRESETS",
    "STAT_SOURCE",
    "UNIT_CLASS_ENERGY",
    "UNIT_CLASS_NONE",
    "ApiAuthError",
    "ApiError",
    "ApiNeedsHuman",
    "ApiRateLimited",
    "ApiSessionDead",
    "CSGApi",
    "SGCCApi",
    "SgccStore",
    "Tariff",
    "active_periods",
    "budget_status",
    "build_all_account_statistics",
    "build_daily_cost_statistics",
    "build_period_cost_statistics",
    "build_period_usage_statistics",
    "build_usage_statistics",
    "calibrate",
    "classify_login_failure",
    "consume",
    "daily_costs",
    "day_cost",
    "day_period_costs",
    "decrypt_response",
    "display_tag",
    "estimate_month",
    "flat_tariff",
    "load_state",
    "month_status",
    "parse_account_meta",
    "parse_balance",
    "parse_daily_rows",
    "parse_month_rows",
    "password_digest",
    "price_table",
    "save_state",
    "select_tariff",
    "session_dead",
    "slug_user",
    "try_consume",
]


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".budget":
        from . import budget as mod
    elif sub == ".client":
        from . import client as mod
    elif sub == ".csg_client":
        from . import csg_client as mod
    elif sub == ".statistics":
        from . import statistics as mod
    elif sub == ".store":
        from . import store as mod
    elif sub == ".tariff":
        from . import tariff as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
