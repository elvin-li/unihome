"""State Grid (95598) pure-HTTP platform support and HA Energy statistics."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from unihome.platforms._lan_common import expand_exports, resolve_lazy_export

_EXPORTS = expand_exports({
    ".app_client": ("SGCCAppApi", "has_valid_app_session"),
    ".budget": ("DEFAULT_BUDGET", "budget_status", "consume", "load_state", "save_state", "try_consume"),
    ".client": ("ApiAuthError", "ApiError", "ApiNeedsHuman", "ApiRateLimited", "ApiSessionDead", "CAPTCHA_CODES", "SGCCApi", "classify_login_failure", "decrypt_response", "has_reusable_session", "import_session_state", "parse_account_meta", "parse_balance", "parse_daily_rows", "parse_imported_session", "parse_month_rows", "password_digest", "session_dead"),
    ".csg_client": ("CSGApi",),
    ".statistics": ("COST_UNIT", "ENERGY_UNIT", "MEAN_TYPE_NONE", "STAT_SOURCE", "UNIT_CLASS_ENERGY", "UNIT_CLASS_NONE", "active_periods", "build_all_account_statistics", "build_daily_cost_statistics", "build_usage_statistics", "display_tag", "slug_user"),
    ".store": ("SgccStore",),
    ".tariff": ("FUJIAN_EV_TOU", "FUJIAN_RESIDENT_TOU", "GD_RESIDENT_SUMMER", "GD_RESIDENT_WINTER", "SZ_RESIDENT_SUMMER", "SZ_RESIDENT_WINTER", "PRESETS", "Tariff", "calibrate", "daily_costs", "day_cost", "day_period_costs", "estimate_month", "flat_tariff", "month_status", "price_table", "select_tariff"),
})

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def lazy_smcrypto(ns: dict[str, Any]) -> Any:
    """Resolve and cache ``unihome.platforms.sgcc.smcrypto`` in *ns*."""
    mod = ns.get("smcrypto")
    if mod is None:
        from . import smcrypto as mod

        ns["smcrypto"] = mod
    return mod


def make_lazy_smcrypto(ns: dict[str, Any]) -> Callable[[], Any]:
    """Return a zero-arg callable resolving ``smcrypto`` in *ns*."""
    return lambda: lazy_smcrypto(ns)
