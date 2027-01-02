"""Home Assistant hub coordinating pure-HTTP State Grid sync and HA Energy stats."""

from __future__ import annotations



import asyncio
import contextlib
from collections.abc import Callable
import datetime as dt
import hashlib
import json
import logging
import math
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
from .base import EcosystemAdapter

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
    # HA's configured zone (dt_util.now()), not the process/system zone. UTC's zero offset is valid.
    now = _util.now_local()
    tz = (now if now.tzinfo is not None else now.astimezone()).utcoffset()
    if tz is None:
        tz = dt.timedelta(hours=8)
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




class SgccHub(EcosystemAdapter):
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

    @property
    def ecosystem_id(self) -> str:
        return "sgcc_hub"
    @property
    def is_ecosystem_active(self) -> bool:
        return bool(self._task is not None and not self._task.done())
    @property
    def _store(self) -> Any:
        if self._store_obj is None:
            from unihome.platforms.sgcc.store import SgccStore

            self._store_obj = SgccStore(self._dir / "history.json")
        return self._store_obj
    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Register a sync completion listener and return an unsubscribe callback."""
        self._listeners.append(cb)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(cb)

        return _unsub
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                _LOG.debug("sgcc listener callback failed", exc_info=True)
    async def _run_blocking(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await _util.run_blocking(self.hass, fn, *args, **kwargs)
    @staticmethod
    def _trim_stat_points(seen: dict[str, Any], limit: int = 450) -> None:
        if len(seen) > limit:
            for old_k in sorted(seen)[: len(seen) - limit]:
                del seen[old_k]
    def _load_published_stats_sync(self) -> None:
        if self._stats_importer is not None or self._stats_seeded:
            return
        self._stats_seeded = True
        get_meta = getattr(self._store, "get_meta", None)
        raw = get_meta("published_stats") if callable(get_meta) else None
        if isinstance(raw, dict):
            for sid, pts in raw.items():
                if not isinstance(pts, dict):
                    continue
                seen = self._published_stat_points.setdefault(str(sid), {})
                for start_key, pair in pts.items():
                    if (
                        isinstance(pair, (list, tuple))
                        and len(pair) == 2
                        and not isinstance(pair[0], bool)
                        and not isinstance(pair[1], bool)
                    ):
                        try:
                            p0, p1 = float(pair[0]), float(pair[1])
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if math.isfinite(p0) and math.isfinite(p1):
                            seen.setdefault(str(start_key), (p0, p1))
                self._trim_stat_points(seen)
        raw_segs = get_meta("published_stat_segments") if callable(get_meta) else None
        if isinstance(raw_segs, dict):
            for sid, segs in raw_segs.items():
                if not isinstance(segs, dict):
                    continue
                seg_map = {
                    str(k): str(v) for k, v in segs.items() if k and v
                }
                self._trim_stat_points(seg_map)
                self._published_stat_segments[str(sid)] = seg_map
    def _load_last_sync_at_sync(self) -> float:
        if not self._meta_loaded:
            raw_ts = self._store.get_meta("last_sync_at")
            val = 0.0
            if raw_ts is not None and not isinstance(raw_ts, bool):
                with contextlib.suppress(TypeError, ValueError, OverflowError):
                    cand = float(raw_ts)
                    if math.isfinite(cand):
                        val = cand
            self.last_sync_at = max(self.last_sync_at, val)
            self._meta_loaded = True
        self._load_published_stats_sync()
        return self.last_sync_at
    def _cfg(self) -> dict[str, Any]:
        return dict(self.runtime.option("sgcc") or {})
    @staticmethod
    def _provider(cfg: dict[str, Any]) -> str:
        return "csg" if str(cfg.get("provider") or "").strip().lower() == "csg" else "sgcc"
    async def _async_has_credentials(self, cfg: dict[str, Any], *, require_password: bool = False) -> bool:
        if self._provider(cfg) == "csg":
            if cfg.get("auth_token"):
                return True
            self._csg_session_present = bool(await self._run_blocking(self._csg_session_path.is_file))
            return bool(self._csg_session_present)
        if cfg.get("account") and (not require_password or cfg.get("password")):
            return True

        self._sgcc_app_session_present = bool(
            await self._run_blocking(_sgcc_app_client.has_valid_app_session, self._sgcc_app_session_path)
        )
        if self._sgcc_app_session_present:
            return True
        self._sgcc_session_present = bool(
            await self._run_blocking(
                has_reusable_session,
                self._session_path,
                account=str(cfg.get("account") or ""),
            )
        )
        return bool(self._sgcc_session_present)
    def start(self) -> None:
        """Start periodic background refresh if SGCC is enabled, or stop if disabled."""
        cfg = self._cfg()
        if self._provider(cfg) == "csg":
            has_creds = bool(cfg.get("auth_token") or self._csg_session_present is True)
            if not has_creds and self._csg_session_present is None:
                has_creds = self._csg_session_path.is_file()
        else:
            has_creds = bool(
                (cfg.get("account") and cfg.get("password"))
                or self._sgcc_app_session_present is True
                or self._sgcc_session_present is True
            )
            if not has_creds and (
                self._sgcc_app_session_present is None or self._sgcc_session_present is None
            ):
                has_creds = (
                    (self._sgcc_app_session_present is None and self._sgcc_app_session_path.is_file())
                    or (self._sgcc_session_present is None and self._session_path.is_file())
                )
        if not cfg.get("enabled") or not has_creds:
            if self._task is not None:
                task, self._task = self._task, None
                if not task.done():
                    task.cancel()
            return
        if self._task is not None and not self._task.done():
            return
        bg = getattr(self.hass, "async_create_background_task", None)
        if callable(bg):
            self._task = bg(self._loop(), name="unihome_sgcc_sync")
    async def async_close(self) -> None:
        self._listeners.clear()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    async def _first_delay(self, fresh_s: float) -> float:
        """Seconds until the stored last sync goes stale.

        Uses the remaining window since the last successful sync (clamped by
        ``FIRST_WAKE_MIN_S``) so restarts do not defer syncing indefinitely; a
        first-time setup with no prior sync waits the full interval.
        """
        if not self._meta_loaded:
            await self._run_blocking(self._load_last_sync_at_sync)
        if not self.last_sync_at:
            return fresh_s
        due = self.last_sync_at + fresh_s - time.time()
        return max(FIRST_WAKE_MIN_S, min(fresh_s, due))
    async def _loop(self) -> None:
        first = True
        while True:
            cfg = self._cfg()
            if not cfg.get("enabled") or not await self._async_has_credentials(cfg, require_password=True):
                break
            hours = max(1, int(cfg.get("fresh_hours") or FRESH_HOURS_DEFAULT))
            delay: float = hours * 3600
            if first:
                first = False
                delay = await self._first_delay(delay)
            await asyncio.sleep(delay)
            cfg = self._cfg()
            if not cfg.get("enabled") or not await self._async_has_credentials(cfg, require_password=True):
                break
            try:
                await self.async_sync(force=False)
            except Exception as err:
                _LOG.debug("sgcc periodic sync skipped/failed: %s", err)
    def _login_gate(self, cfg: dict[str, Any]) -> Callable[[], None]:
        from unihome.platforms.sgcc.budget import DEFAULT_BUDGET, try_consume

        budget = max(1, int(cfg.get("daily_budget") or DEFAULT_BUDGET))

        def _gate() -> None:
            from unihome.platforms.sgcc import ApiRateLimited

            allowed, used, lim = try_consume(self._budget_path, budget=budget)
            if not allowed:
                raise ApiRateLimited(f"daily login budget exhausted ({used}/{lim})", "BUDGET")

        return _gate
    def _make_api(self, cfg: dict[str, Any]) -> Any:
        gate = self._login_gate(cfg)
        if self._api_factory is not None:
            return self._api_factory(
                account=str(cfg.get("account") or ""),
                password=str(cfg.get("password") or ""),
                state_path=self._session_path,
                login_gate=gate,
            )
        if self._provider(cfg) == "csg":
            from unihome.platforms.sgcc.csg_client import CSGApi

            return CSGApi(
                auth_token=str(cfg.get("auth_token") or ""),
                state_path=self._csg_session_path,
                login_gate=gate,
            )
        from unihome.platforms.sgcc.app_client import SGCCAppApi, has_valid_app_session

        if has_valid_app_session(self._sgcc_app_session_path):
            return SGCCAppApi(
                phone=str(cfg.get("account") or ""),
                state_path=self._sgcc_app_session_path,
            )
        from unihome.platforms.sgcc.client import SGCCApi

        return SGCCApi(
            account=str(cfg.get("account") or ""),
            password=str(cfg.get("password") or ""),
            state_path=self._session_path,
            login_gate=gate,
        )
    def _make_sgcc_app_api(self, phone: str = "") -> Any:
        from unihome.platforms.sgcc.app_client import SGCCAppApi

        return SGCCAppApi(
            phone=phone or str(self._cfg().get("account") or ""),
            state_path=self._sgcc_app_session_path,
        )
    @staticmethod
    def _call_and_close(api: Any, fn: Callable[[Any], Any]) -> Any:
        try:
            return fn(api)
        finally:
            close = getattr(api, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
    async def async_sgcc_sms_send(self, phone: str) -> dict[str, str]:
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_sgcc_app_api(phone),
                lambda api: api.send_login_sms(phone),
            )
        )
    async def async_sgcc_sms_login(
        self,
        phone: str,
        code: str,
        code_key: str = "",
        business_type: str = "",
    ) -> dict[str, Any]:
        res = await self._run_blocking(
            lambda: self._call_and_close(
                self._make_sgcc_app_api(phone),
                lambda api: api.login_with_sms(
                    phone,
                    code,
                    code_key=code_key,
                    business_type=business_type,
                ),
            )
        )
        self.cooldown_until = 0.0
        self.last_error = ""
        self._sgcc_app_session_present = True
        return res
    def _make_csg_auth_api(self) -> Any:
        from unihome.platforms.sgcc.csg_client import CSGApi

        cfg = self._cfg()
        return CSGApi(
            auth_token=str(cfg.get("auth_token") or ""),
            state_path=self._csg_session_path,
            login_gate=self._login_gate(cfg),
        )
    async def async_csg_qr_start(self, channel: str = "app") -> dict[str, str]:
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.create_login_qr(channel),
            )
        )
    async def async_csg_qr_poll(self, login_id: str) -> tuple[bool, str]:
        done, token = await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.poll_login_qr(login_id),
            )
        )
        if done:
            self.cooldown_until = 0.0
            self.last_error = ""
            self._csg_session_present = True
        return done, token
    async def async_csg_sms_send(self, phone: str) -> bool:
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.send_login_sms(phone),
            )
        )
    async def async_csg_sms_login(self, phone: str, code: str, password: str = "") -> str:
        token = await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.login_with_sms(phone, code, password),
            )
        )
        if token:
            self.cooldown_until = 0.0
            self.last_error = ""
            self._csg_session_present = True
        return token
    async def async_import_sgcc_session(self, raw_session: str = "", *, account: str = "") -> dict[str, Any]:
        """Validate and store a browser-verified 95598 session, clearing cooldown locks."""
        await self._run_blocking(
            import_session_state,
            self._session_path,
            account=account,
            raw_session=raw_session,
        )
        self.cooldown_until = 0.0
        self.last_error = ""
        self._sgcc_session_present = True
        return await self.async_status_payload()
    async def async_clear_bad_password_cache(self) -> bool:
        """Clear cached SGCC bad-password mark so re-saved credentials can attempt login."""
        self.last_error = ""
        return bool(await self._run_blocking(clear_bad_password_cache, self._session_path))
    def _flush_store_sync(self) -> None:
        save_fn = getattr(self._store, "save", None)
        if callable(save_fn):
            save_fn()
    def _sync_blocking(self, cfg: dict[str, Any], *, save: bool = True) -> list[str]:
        from unihome.platforms.sgcc.client import (
            parse_account_meta,
            parse_balance,
            parse_daily_rows,
            parse_month_rows,
        )

        api = self._make_api(cfg)
        ver_before = getattr(self._store, "version", None)
        updated_ids: list[str] = []
        supports_save = False
        succeeded = False
        try:
            api.connect()
            today = dt.date.today()
            yesterday = today - dt.timedelta(days=1)
            raw_accounts = api.accounts()
            upsert_fn = self._store.upsert_account
            supports_save = _util.accepts_kw(upsert_fn, "save")
            for acct in raw_accounts:
                meta = parse_account_meta(acct)
                uid = meta["user_id"]
                if not uid:
                    continue
                snap = self._store.account_snapshot(uid)
                existing_days = [r.get("date") for r in snap["daily"] if r.get("date")]
                if existing_days:
                    last_day = dt.date.fromisoformat(str(existing_days[-1]))
                    since = min(yesterday, last_day - dt.timedelta(days=RESYNC_OVERLAP_DAYS))
                else:
                    since = yesterday - dt.timedelta(days=FIRST_SYNC_DAYS)

                bal = parse_balance(api.balance(acct), uid)
                cached_by_year: dict[int, set[str]] = {}
                for mrow in snap["months"]:
                    ym = str(mrow.get("month") or "")
                    if len(ym) >= 7 and ym[:4].isascii() and ym[:4].isdigit():
                        cached_by_year.setdefault(int(ym[:4]), set()).add(ym)
                months: list[dict[str, Any]] = []
                for year in (today.year - 2, today.year - 1, today.year):
                    if year < today.year and len(cached_by_year.get(year, ())) >= 12:
                        continue
                    try:
                        mb = api.month_bills(acct, year)
                        months.extend(parse_month_rows(mb.get("mothEleList")))
                    except Exception:
                        if year >= today.year - 1:
                            raise

                raw_daily: list[dict[str, Any]] = []
                for s, e in _year_spans(since, yesterday):
                    raw_daily.extend(api.daily(acct, s, e))

                charge_detail_fn = getattr(api, "current_month_charge_detail", None)
                if callable(charge_detail_fn):
                    try:
                        detail = charge_detail_fn(acct, yesterday.year, yesterday.month)
                    except Exception as err:
                        _LOG.debug("CSG charge detail skipped for %s: %s", uid, err)
                        detail = None
                    if isinstance(detail, dict):
                        daily_chgs = detail.get("daily_charges") or {}
                        daily_pwrs = detail.get("daily_powers") or {}
                        seen_days: set[str] = set()
                        for r in raw_daily:
                            d_key = str(r.get("day") or "")[:10]
                            if d_key:
                                seen_days.add(d_key)
                                if d_key in daily_chgs:
                                    r["dayEleCost"] = daily_chgs[d_key]
                        for d_key, pwr_val in daily_pwrs.items():
                            if d_key not in seen_days:
                                raw_daily.append({
                                    "day": d_key,
                                    "dayElePq": pwr_val,
                                    **({"dayEleCost": daily_chgs[d_key]} if d_key in daily_chgs else {}),
                                })
                        ladder_meta = {
                            k: detail[k]
                            for k in ("month", "tier", "tariff", "remaining_kwh", "total_cost")
                            if detail.get(k) is not None
                        }
                        if any(k in ladder_meta for k in ("tier", "tariff", "total_cost")):
                            meta["csg_ladder"] = ladder_meta

                upsert_kw: dict[str, Any] = {
                    "meta": meta,
                    "balance": bal,
                    "months": months,
                    "daily": parse_daily_rows(raw_daily),
                    "synced_at": time.time(),
                }
                if supports_save:
                    upsert_kw["save"] = False
                upsert_fn(uid, **upsert_kw)
                updated_ids.append(uid)
            succeeded = True
            return updated_ids
        finally:
            ver_after = getattr(self._store, "version", None)
            if (ver_before is None and bool(updated_ids)) or (ver_before != ver_after):
                self._account_data_changed = True
            if supports_save and self._account_data_changed and (save or not succeeded):
                with contextlib.suppress(Exception):
                    self._flush_store_sync()
                    self._account_data_changed = False
            raw_cd = getattr(api, "cooldown_until", None)
            if not isinstance(raw_cd, bool) and raw_cd is not None:
                try:
                    cd_val = float(raw_cd)
                except (TypeError, ValueError, OverflowError):
                    cd_val = 0.0
                if math.isfinite(cd_val) and cd_val > self.cooldown_until:
                    self.cooldown_until = cd_val
            # one SGCCApi (cookie jar, HTTP opener) per sync: release it, also after a failure
            close = getattr(api, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
    def _get_calibrated_tariff(self, uid: str, snap: dict[str, Any], override: str) -> Any:
        from unihome.platforms.sgcc.tariff import calibrate, select_tariff

        ver = getattr(self._store, "version", None)
        key = (
            (uid, override, int(ver))
            if ver is not None
            else (uid, override, len(snap["daily"]), len(snap["months"]), snap.get("synced_at"))
        )
        cached = self._tariff_cache.get(key)
        if cached is not None:
            return cached
        base_tariff = select_tariff(snap["meta"], snap["months"], override=override, daily=snap["daily"])
        tariff, _rep = calibrate(base_tariff, snap["daily"], snap["months"])
        if len(self._tariff_cache) > 64:
            self._tariff_cache.clear()
        self._tariff_cache[key] = tariff
        return tariff
    def _prepare_statistics_sync(self, cfg: dict[str, Any], account_ids: list[str]) -> list[dict[str, Any]]:
        from unihome.platforms.sgcc.statistics import build_all_account_statistics
        from unihome.platforms.sgcc.tariff import daily_costs

        override = str(cfg.get("tariff_override") or "")
        tz_suffix = _local_tz_suffix()
        series_list: list[dict[str, Any]] = []
        for uid in account_ids:
            snap = self._store.account_snapshot(uid)
            tariff = self._get_calibrated_tariff(uid, snap, override)
            costs = daily_costs(tariff, snap["daily"], snap["months"])
            series_list.extend(build_all_account_statistics(uid, snap["daily"], costs, tz_suffix=tz_suffix))
        return series_list
    @staticmethod
    def _segment_stats(stats: list[dict[str, Any]]) -> list[tuple[str, str, list[dict[str, Any]]]]:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for st in stats:
            start_key = str(st["start"])
            seg_key = start_key[:7] if len(start_key) >= 7 else start_key
            buckets.setdefault(seg_key, []).append(st)
        out: list[tuple[str, str, list[dict[str, Any]]]] = []
        for seg_key in sorted(buckets):
            rows = sorted(buckets[seg_key], key=lambda item: str(item["start"]))
            canonical = json.dumps(
                [[str(r["start"]), float(r["state"]), float(r["sum"])] for r in rows],
                separators=(",", ":"),
            )
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
            out.append((seg_key, digest, rows))
        return out
    def _publish_statistics(self, series_list: list[dict[str, Any]]) -> int:
        if not series_list:
            return 0

        published = self._published_stat_points
        pub_segs = self._published_stat_segments
        deltas: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, tuple[float, float]], dict[str, str]]] = []
        for item in series_list:
            stat_id = str(item["statistic_id"])
            seen = published.get(stat_id)
            if seen is None:
                seen = {}
            seen_segs = pub_segs.get(stat_id)
            if seen_segs is None:
                seen_segs = {}
            delta_items: list[dict[str, Any]] = []
            next_segs: dict[str, str] = {}
            for seg_key, seg_digest, seg_rows in self._segment_stats(item["stats"]):
                next_segs[seg_key] = seg_digest
                if seen_segs.get(seg_key) == seg_digest:
                    continue
                for st in seg_rows:
                    start_key = str(st["start"])
                    pair = (float(st["state"]), float(st["sum"]))
                    if seen.get(start_key) != pair:
                        delta_items.append(st)
            if delta_items:
                deltas.append((item, delta_items, seen, next_segs))
            elif next_segs and not seen_segs:
                pub_segs[stat_id] = next_segs
        if not deltas:
            return 0

        if self._stats_importer is not None:
            for item, delta_items, seen, next_segs in deltas:
                stat_id = str(item["statistic_id"])
                meta = {
                    "has_sum": True,
                    "mean_type": item["mean_type"],
                    "name": item["name"],
                    "source": item["source"],
                    "statistic_id": stat_id,
                    "unit_class": item["unit_class"],
                    "unit_of_measurement": item["unit_of_measurement"],
                }
                rows = [
                    {"start": dt.datetime.fromisoformat(st["start"]), "state": st["state"], "sum": st["sum"]}
                    for st in delta_items
                ]
                self._stats_importer(self.hass, meta, rows)
                if stat_id not in published:
                    published[stat_id] = seen
                for st in delta_items:
                    seen[str(st["start"])] = (float(st["state"]), float(st["sum"]))
                self._trim_stat_points(seen)
                seg_slot = pub_segs.setdefault(stat_id, {})
                seg_slot.update(next_segs)
                self._trim_stat_points(seg_slot)
            return len(deltas)

        try:
            from homeassistant.components.recorder import statistics as ha_stats
            from homeassistant.components.recorder.models import statistics as ha_stat_models
        except Exception as err:
            _LOG.debug("HA recorder statistics unavailable: %s", err)
            return 0

        for item, delta_items, seen, next_segs in deltas:
            stat_id = str(item["statistic_id"])
            meta: Any = ha_stat_models.StatisticMetaData(**_stat_meta_kwargs(ha_stats, ha_stat_models, item))
            rows = [
                ha_stat_models.StatisticData(
                    start=dt.datetime.fromisoformat(st["start"]),
                    state=float(st["state"]),
                    sum=float(st["sum"]),
                )
                for st in delta_items
            ]
            ha_stats.async_add_external_statistics(self.hass, meta, rows)
            if stat_id not in published:
                published[stat_id] = seen
            for st in delta_items:
                seen[str(st["start"])] = (float(st["state"]), float(st["sum"]))
            self._trim_stat_points(seen)
            seg_slot = pub_segs.setdefault(stat_id, {})
            seg_slot.update(next_segs)
            self._trim_stat_points(seg_slot)
        return len(deltas)
    def _compact_published_stats(self) -> dict[str, dict[str, list[float]]] | None:
        if self._stats_importer is not None or not self._published_stat_points:
            return None
        return {
            sid: {k: [v[0], v[1]] for k, v in pts.items()}
            for sid, pts in self._published_stat_points.items()
            if pts
        }
    def _compact_published_segments(self) -> dict[str, dict[str, str]] | None:
        if self._stats_importer is not None or not self._published_stat_segments:
            return None
        return {
            sid: dict(segs)
            for sid, segs in self._published_stat_segments.items()
            if segs
        }

    def _persist_sync_meta_sync(self, synced_at: float) -> None:
        data_changed = self._account_data_changed
        compact_stats = self._compact_published_stats()
        compact_segs = self._compact_published_segments()
        load_fn = getattr(self._store, "load", None)
        save_fn = getattr(self._store, "save", None)
        if callable(load_fn) and callable(save_fn):
            lock = getattr(self._store, "_lock", None) or contextlib.nullcontext()
            with lock:
                root = load_fn()
                dirty = data_changed
                if isinstance(root, dict):
                    meta = root.setdefault("meta", {})
                    if compact_stats is not None and meta.get("published_stats") != compact_stats:
                        meta["published_stats"] = compact_stats
                        dirty = True
                    if compact_segs is not None and meta.get("published_stat_segments") != compact_segs:
                        meta["published_stat_segments"] = compact_segs
                        dirty = True
                    if "last_sync_at" not in meta:
                        dirty = True
                    if dirty:
                        meta["last_sync_at"] = synced_at
                if dirty:
                    save_fn()
                self._account_data_changed = False
            return
        put_meta = getattr(self._store, "put_meta", None)
        if callable(put_meta):
            get_meta = getattr(self._store, "get_meta", None)
            has_last = callable(get_meta) and get_meta("last_sync_at") is not None
            stats_dirty = compact_stats is not None and (
                not callable(get_meta) or get_meta("published_stats") != compact_stats
            )
            segs_dirty = compact_segs is not None and (
                not callable(get_meta) or get_meta("published_stat_segments") != compact_segs
            )
            if not (data_changed or stats_dirty or segs_dirty or not has_last):
                self._account_data_changed = False
                return
            if _util.accepts_kw(put_meta, "save"):
                if compact_stats is not None:
                    put_meta("published_stats", compact_stats, save=False)
                if compact_segs is not None:
                    put_meta("published_stat_segments", compact_segs, save=False)
                put_meta("last_sync_at", synced_at, save=True)
            else:
                if compact_stats is not None:
                    put_meta("published_stats", compact_stats)
                if compact_segs is not None:
                    put_meta("published_stat_segments", compact_segs)
                put_meta("last_sync_at", synced_at)
            self._account_data_changed = False
        elif not data_changed:
            self._account_data_changed = False
    def _prepare_sync_outputs(
        self,
        cfg: dict[str, Any],
        account_ids: list[str],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        self._load_published_stats_sync()
        series_list = self._prepare_statistics_sync(cfg, account_ids or self._store.list_account_ids())
        return series_list, self.status_payload()
    async def async_status_payload(self) -> dict[str, Any]:
        """Load SGCC summary and budget off the event loop."""
        return await self._run_blocking(self.status_payload)
    async def async_sync(self, *, force: bool = False) -> dict[str, Any]:
        """Synchronize 95598 accounts and push statistics into HA Energy."""
        cfg = self._cfg()
        if not force and not cfg.get("enabled"):
            return {"skipped": True, "reason": "disabled", "status": await self.async_status_payload()}
        if not await self._async_has_credentials(cfg, require_password=True):
            if self._provider(cfg) == "csg":
                raise ValueError("csg auth_token missing; please scan QR or login via SMS first")
            raise ValueError("sgcc account and password must be configured first")

        async with self._sync_lock:
            if not self._meta_loaded:
                await self._run_blocking(self._load_last_sync_at_sync)
            fresh_s = max(1, int(cfg.get("fresh_hours") or FRESH_HOURS_DEFAULT)) * 3600
            if not force and self.last_sync_at and (time.time() - self.last_sync_at) < fresh_s:
                return {"skipped": True, "reason": "fresh", "status": await self.async_status_payload()}

            try:
                account_ids = await self._run_blocking(self._sync_blocking, cfg, save=False)
            except ApiError as err:
                self.last_error = str(err)
                if isinstance(err, (ApiSessionDead, ApiAuthError)):
                    self._csg_session_present = None
                    self._sgcc_app_session_present = None
                    self._sgcc_session_present = None
                raise

            try:
                series_list, status = await self._run_blocking(
                    self._prepare_sync_outputs,
                    cfg,
                    account_ids,
                )
                imported = self._publish_statistics(series_list)
            except Exception:
                if self._account_data_changed:
                    with contextlib.suppress(Exception):
                        await self._run_blocking(self._flush_store_sync)
                        self._account_data_changed = False
                raise

            sync_ts = time.time()
            await self._run_blocking(self._persist_sync_meta_sync, sync_ts)
            self.last_error = ""
            self.last_sync_at = sync_ts
            self._meta_loaded = True
            self._notify_listeners()
            return {
                "skipped": False,
                "accounts": len(account_ids),
                "imported_series": imported,
                "status": status,
            }
    def _build_account_record(self, uid: str, override: str) -> dict[str, Any]:
        from unihome.platforms.sgcc.statistics import cost_statistic_id as _cost_sid, display_tag, usage_statistic_id as _usage_sid
        from unihome.platforms.sgcc.tariff import daily_costs, month_status, price_table

        snap = self._store.account_snapshot(uid)
        tariff = self._get_calibrated_tariff(uid, snap, override)
        latest_day = snap["daily"][-1] if snap["daily"] else {}
        latest_date = latest_day.get("date")
        status_date: dt.date | None = None
        if isinstance(latest_date, dt.date):
            status_date = latest_date
        elif isinstance(latest_date, str):
            with contextlib.suppress(ValueError):
                status_date = dt.date.fromisoformat(latest_date[:10])
        ms = month_status(
            tariff,
            snap["daily"],
            today=status_date,
            months=snap["months"],
            meta=snap["meta"],
        )
        monthly_history = []
        for m in snap["months"][-24:]:
            mon = m.get("month")
            if not mon:
                continue
            u = m.get("total_usage")
            c = m.get("total_charge")
            u_f = float(u) if isinstance(u, (int, float)) and not isinstance(u, bool) and math.isfinite(float(u)) else None
            c_f = float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(float(c)) else None
            monthly_history.append({
                "month": mon,
                "usage": round(u_f, 2) if u_f is not None else None,
                "cost": round(c_f, 2) if c_f is not None else None,
                "avg_price": round(c_f / u_f, 4) if u_f is not None and c_f is not None and u_f > 0 else None,
            })
        bal = dict(snap["balance"] or {})
        last_day_cost: float | None = None
        last_day_cost_estimated: bool | None = None
        if latest_date:
            for row in daily_costs(tariff, snap["daily"], snap["months"]):
                if row.get("date") == latest_date:
                    cost_val = row.get("cost")
                    if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool) and math.isfinite(float(cost_val)):
                        last_day_cost = round(float(cost_val), 2)
                        last_day_cost_estimated = bool(row.get("estimated", True))
                    break
        usage_sid_fn = globals().get("usage_statistic_id") or _usage_sid
        cost_sid_fn = globals().get("cost_statistic_id") or _cost_sid
        try:
            usage_stat_id = usage_sid_fn(uid)
            cost_stat_id = cost_sid_fn(uid)
        except ValueError:
            usage_stat_id = f"sgcc:electricity_usage_{uid}"
            cost_stat_id = f"sgcc:electricity_cost_{uid}"
        balance_val = bal.get("amount_due")
        if balance_val is None:
            balance_val = bal.get("prepay_balance")
        estimate_val = bal.get("month_estimate")
        if estimate_val is None:
            estimate_val = ms.get("projected_cost")
        prov = "csg" if str(snap["meta"].get("province") or "").startswith("csg_") else "sgcc"
        return {
            "uid": uid,
            "provider": prov,
            "tag": display_tag(uid),
            "statistic_usage_id": usage_stat_id,
            "statistic_cost_id": cost_stat_id,
            "org_name": snap["meta"].get("org_name") or "",
            "balance": balance_val,
            "raw_amount_due": bal.get("amount_due"),
            "raw_month_estimate": bal.get("month_estimate"),
            "balance_detail": bal,
            "month_estimate": estimate_val,
            "last_day_usage": latest_day.get("total_usage"),
            "last_day_date": latest_day.get("date"),
            "last_day_cost": last_day_cost,
            "last_day_cost_estimated": last_day_cost_estimated,
            "month": ms,
            "monthly_history": monthly_history,
            "price_table": price_table(tariff),
            "synced_at": snap["synced_at"],
        }
    def account_records(self) -> dict[str, dict[str, Any]]:
        """Return non-redacted per-account snapshots keyed by account ID for HA sensor entities."""
        if self._store_obj is None and not (self._dir / "history.json").is_file():
            return {}
        override = str(self._cfg().get("tariff_override") or "")
        return {uid: self._build_account_record(uid, override) for uid in self._store.list_account_ids()}
    def status_payload(self) -> dict[str, Any]:
        """Return redacted SGCC state and cached account summaries."""
        from unihome.platforms.sgcc.budget import DEFAULT_BUDGET, budget_status

        self._load_last_sync_at_sync()
        cfg = self._cfg()
        account = str(cfg.get("account") or "")
        masked_account = f"***{account[-4:]}" if len(account) >= 4 else ("***" if account else "")
        override = str(cfg.get("tariff_override") or "")
        budget = max(1, int(cfg.get("daily_budget") or DEFAULT_BUDGET))
        accounts_out: list[dict[str, Any]] = []

        for uid in self._store.list_account_ids():
            rec = self._build_account_record(uid, override)
            accounts_out.append({
                "provider": rec.get("provider", "sgcc"),
                "tag": rec["tag"],
                "statistic_usage_id": rec["statistic_usage_id"],
                "statistic_cost_id": rec["statistic_cost_id"],
                "org_name": rec["org_name"],
                "balance": rec["raw_amount_due"],
                "month_estimate": rec["raw_month_estimate"],
                "last_day_usage": rec["last_day_usage"],
                "last_day_date": rec["last_day_date"],
                "last_day_cost": rec["last_day_cost"],
                "last_day_cost_estimated": rec["last_day_cost_estimated"],
                "month": rec["month"],
                "monthly_history": rec["monthly_history"],
                "price_table": rec["price_table"],
                "synced_at": rec["synced_at"],
            })

        from unihome.platforms.sgcc.app_client import has_valid_app_session
        from unihome.platforms.sgcc.client import has_reusable_session

        has_csg_sess = bool(cfg.get("auth_token") or self._csg_session_path.is_file())
        self._csg_session_present = bool(self._csg_session_present or has_csg_sess) if cfg.get("auth_token") else has_csg_sess
        has_sgcc_app_sess = has_valid_app_session(self._sgcc_app_session_path)
        self._sgcc_app_session_present = has_sgcc_app_sess
        has_sgcc_sess = has_reusable_session(self._session_path, account=account)
        self._sgcc_session_present = has_sgcc_sess
        return {
            "enabled": bool(cfg.get("enabled")),
            "provider": self._provider(cfg),
            "account_masked": masked_account,
            "has_password": bool(cfg.get("password")),
            "has_sgcc_app_session": has_sgcc_app_sess,
            "sgcc_channel": "app_sms" if has_sgcc_app_sess else "web",
            "has_sgcc_session": has_sgcc_sess,
            "has_token": has_csg_sess,
            "tariff_override": override,
            "daily_budget": budget_status(self._budget_path, budget=budget),
            "fresh_hours": int(cfg.get("fresh_hours") or FRESH_HOURS_DEFAULT),
            "cooldown_active": self.cooldown_until > time.time(),
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "browser_fallback_note": "Captcha/SMS browser login fallback stays external outside UniHome.",
            "accounts": accounts_out,
        }


def __getattr__(name: str) -> Any:
    if name in ("cost_statistic_id", "usage_statistic_id"):
        from unihome.platforms.sgcc import statistics as _stats

        val = getattr(_stats, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
