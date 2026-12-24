# ruff: noqa: E402, F401, F811, F821, F822
"""Home Assistant hub coordinating pure-HTTP State Grid sync and HA Energy stats."""

from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
from collections.abc import Callable
import datetime as dt
import hashlib
import json
import logging
from pathlib import Path
import tempfile
import time
from typing import Any

from unihome.platforms.sgcc import app_client as _sgcc_app_client
from unihome.platforms.sgcc.client import (
    ApiAuthError,
    ApiError,
    ApiSessionDead,
    clear_bad_password_cache,
    has_reusable_session,
    import_session_state,
)

from .. import _util

_LOG = logging.getLogger(__name__)
FRESH_HOURS_DEFAULT = 8
FIRST_SYNC_DAYS = 90
RESYNC_OVERLAP_DAYS = 14
FIRST_WAKE_MIN_S = 300.0       # never sync in the first minutes after HA starts


def _storage_dir(hass: Any) -> Path:
    cfg = getattr(hass, "config", None)
    path_fn = getattr(cfg, "path", None)
    if callable(path_fn):
        return Path(path_fn(".storage", "unihome_sgcc"))
    return Path(tempfile.gettempdir()) / "unihome_sgcc"


def _local_tz_suffix() -> str:
    tz = dt.datetime.now().astimezone().utcoffset() or dt.timedelta(hours=8)
    mins = int(tz.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    return f"{sign}{mins // 60:02d}:{mins % 60:02d}"


def _year_spans(start: dt.date, end: dt.date) -> list[tuple[str, str]]:
    spans: list[tuple[str, str]] = []
    cur = start
    while cur <= end:
        stop = min(end, dt.date(cur.year, 12, 31))
        spans.append((cur.isoformat(), stop.isoformat()))
        cur = stop + dt.timedelta(days=1)
    return spans


def _stat_meta_kwargs(ha_stats: Any, _ha_stat_models: Any, item: dict[str, Any]) -> dict[str, Any]:
    """Build StatisticMetaData fields using HA 2026.9+ native schema."""
    return {
        "has_sum": True,
        "mean_type": ha_stats.StatisticMeanType(item["mean_type"]),
        "name": item["name"],
        "source": item["source"],
        "statistic_id": item["statistic_id"],
        "unit_class": item["unit_class"],
        "unit_of_measurement": item["unit_of_measurement"],
    }


from .base import EcosystemAdapter


_load_split_part('_sgcc_hub_sgcchub_1_1', globals())
_load_split_part('_sgcc_hub_sgcchub_2_2', globals())
class SgccHub(_SgccHubSplitMixin1, _SgccHubSplitMixin2, EcosystemAdapter):
    """In-process State Grid (95598) fetcher and HA Energy statistics publisher."""
    def __init__(
        self,
        hass: Any,
        runtime: Any,
        *,
        data_dir: Path | None = None,
        api_factory: Callable[..., Any] | None = None,
        stats_importer: Callable[[Any, Any, list[Any]], Any] | None = None,
    ) -> None:
        self.hass = hass
        self.runtime = runtime
        self._dir = Path(data_dir) if data_dir else _storage_dir(hass)
        self._store_obj: Any = None
        self._budget_path = self._dir / "budget.json"
        self._session_path = self._dir / "session.json"
        self._sgcc_app_session_path = self._dir / "sgcc_app_session.json"
        self._csg_session_path = self._dir / "csg_session.json"
        self._api_factory = api_factory
        self._stats_importer = stats_importer
        self._task: asyncio.Task[None] | None = None
        self._sync_lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self.last_error = ""
        self.last_sync_at = 0.0
        self._meta_loaded = False
        self.cooldown_until = 0.0
        self._published_stat_points: dict[str, dict[str, tuple[float, float]]] = {}
        self._published_stat_segments: dict[str, dict[str, str]] = {}
        self._stats_seeded = False
        self._csg_session_present: bool | None = None
        self._sgcc_session_present: bool | None = None
        self._sgcc_app_session_present: bool | None = None
        self._account_data_changed: bool = False
        self._tariff_cache: dict[tuple[Any, ...], Any] = {}


def __getattr__(name: str) -> Any:
    if name in ("cost_statistic_id", "usage_statistic_id"):
        from unihome.platforms.sgcc import statistics as _stats

        val = getattr(_stats, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
