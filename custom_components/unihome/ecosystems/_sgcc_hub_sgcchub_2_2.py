# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import sgcc_hub as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _SgccHubSplitMixin2:
    __slots__ = ()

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
        ms = month_status(tariff, snap["daily"], months=snap["months"], meta=snap["meta"])
        monthly_history = []
        for m in snap["months"][-24:]:
            mon = m.get("month")
            if not mon:
                continue
            u = m.get("total_usage")
            c = m.get("total_charge")
            monthly_history.append({
                "month": mon,
                "usage": round(float(u), 2) if isinstance(u, (int, float)) else None,
                "cost": round(float(c), 2) if isinstance(c, (int, float)) else None,
                "avg_price": round(float(c) / float(u), 4)
                if isinstance(u, (int, float)) and isinstance(c, (int, float)) and float(u) > 0
                else None,
            })
        bal = dict(snap["balance"] or {})
        latest_day = snap["daily"][-1] if snap["daily"] else {}
        latest_date = latest_day.get("date")
        last_day_cost: float | None = None
        last_day_cost_estimated: bool | None = None
        if latest_date:
            for row in daily_costs(tariff, snap["daily"], snap["months"]):
                if row.get("date") == latest_date:
                    cost_val = row.get("cost")
                    if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool):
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
