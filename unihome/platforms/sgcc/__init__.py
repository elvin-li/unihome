"""State Grid (95598) pure-HTTP platform support and HA Energy statistics."""

from __future__ import annotations

from typing import Any

from unihome.platforms._lan_common import expand_exports

_EXPORTS = expand_exports({
    ".budget": ("DEFAULT_BUDGET", "budget_status", "consume", "load_state", "save_state", "try_consume"),
    ".client": ("ApiAuthError", "ApiError", "ApiNeedsHuman", "ApiRateLimited", "ApiSessionDead", "SGCCApi", "classify_login_failure", "decrypt_response", "parse_account_meta", "parse_balance", "parse_daily_rows", "parse_month_rows", "password_digest", "session_dead"),
    ".csg_client": ("CSGApi",),
    ".statistics": ("COST_UNIT", "ENERGY_UNIT", "MEAN_TYPE_NONE", "STAT_SOURCE", "UNIT_CLASS_ENERGY", "UNIT_CLASS_NONE", "active_periods", "build_all_account_statistics", "build_daily_cost_statistics", "build_period_cost_statistics", "build_period_usage_statistics", "build_usage_statistics", "display_tag", "slug_user"),
    ".store": ("SgccStore",),
    ".tariff": ("FUJIAN_EV_TOU", "FUJIAN_RESIDENT_TOU", "GD_RESIDENT_SUMMER", "GD_RESIDENT_WINTER", "PRESETS", "Tariff", "calibrate", "daily_costs", "day_cost", "day_period_costs", "estimate_month", "flat_tariff", "month_status", "price_table", "select_tariff"),
})

__all__ = sorted(_EXPORTS)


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
