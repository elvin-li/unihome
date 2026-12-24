# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import sgcc_hub as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _SgccHubSplitMixin1:
    __slots__ = ()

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
    def _trim_stat_points(seen: dict[str, tuple[float, float]], limit: int = 450) -> None:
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
                    if isinstance(pair, (list, tuple)) and len(pair) == 2:
                        try:
                            seen.setdefault(str(start_key), (float(pair[0]), float(pair[1])))
                        except (TypeError, ValueError):
                            continue
                self._trim_stat_points(seen)
        raw_segs = get_meta("published_stat_segments") if callable(get_meta) else None
        if isinstance(raw_segs, dict):
            for sid, segs in raw_segs.items():
                if not isinstance(segs, dict):
                    continue
                self._published_stat_segments[str(sid)] = {
                    str(k): str(v) for k, v in segs.items() if k and v
                }
    def _load_last_sync_at_sync(self) -> float:
        if not self._meta_loaded:
            val = float(self._store.get_meta("last_sync_at") or 0.0)
            self.last_sync_at = max(self.last_sync_at, val)
            self._meta_loaded = True
        self._load_published_stats_sync()
        return self.last_sync_at
    def _cfg(self) -> dict[str, Any]:
        return dict(self.runtime.option("sgcc") or {})
    @staticmethod
    def _provider(cfg: dict[str, Any]) -> str:
        return "csg" if str(cfg.get("provider") or "").strip().lower() == "csg" else "sgcc"
    def _has_credentials(self, cfg: dict[str, Any], *, require_password: bool = False) -> bool:
        if self._provider(cfg) == "csg":
            return bool(cfg.get("auth_token") or self._csg_session_present)
        if self._sgcc_app_session_present or self._sgcc_session_present:
            return True
        return bool(cfg.get("account") and (not require_password or cfg.get("password")))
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
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.poll_login_qr(login_id),
            )
        )
    async def async_csg_sms_send(self, phone: str) -> bool:
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.send_login_sms(phone),
            )
        )
    async def async_csg_sms_login(self, phone: str, code: str, password: str = "") -> str:
        return await self._run_blocking(
            lambda: self._call_and_close(
                self._make_csg_auth_api(),
                lambda api: api.login_with_sms(phone, code, password),
            )
        )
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
                    if len(ym) >= 7 and ym[:4].isdigit():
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
            self.cooldown_until = max(self.cooldown_until, float(api.cooldown_until or 0.0))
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
                pub_segs.setdefault(stat_id, {}).update(next_segs)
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
            pub_segs.setdefault(stat_id, {}).update(next_segs)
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
