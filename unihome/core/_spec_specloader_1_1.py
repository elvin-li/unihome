# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'spec' == '__init__' else _il.import_module('.spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _SpecLoaderSplitMixin1:
    __slots__ = ()

    # -- public

    def add(self, doc_or_spec: dict[str, Any] | DeviceSpec, model: str | None = None) -> DeviceSpec:
        """Register a spec directly (tests, bundled specs)."""
        if isinstance(doc_or_spec, DeviceSpec):
            spec = normalize_spec_descriptions(doc_or_spec)
            self._direct_specs[spec.type] = spec
            self._inline_docs.pop(spec.type, None)
        else:
            raw_doc = dict(doc_or_spec)
            spec = self._parse(raw_doc, model=model)
            self._inline_docs[spec.type] = (raw_doc, model)
            self._direct_specs.pop(spec.type, None)
        self._specs[spec.type] = spec
        if model:
            self._model_urn[model] = spec.type
        return spec
    def prime(self, urn: str, doc: dict[str, Any], model: str | None = None) -> DeviceSpec:
        """Register a synthesized spec document for ``urn`` (idempotent if already cached)."""
        spec = self._specs.get(urn)
        if spec is None:
            raw_doc = dict(doc) if doc.get("type") else {**doc, "type": urn}
            spec = self._parse(raw_doc, urn=urn, model=model)
            self._specs[urn] = spec
            self._inline_docs[urn] = (raw_doc, model)
            self._direct_specs.pop(urn, None)
        if model:
            self._model_urn.setdefault(model, urn)
        return spec
    def _parse(
        self,
        doc: dict[str, Any],
        *,
        urn: str | None = None,
        model: str | None = None,
    ) -> DeviceSpec:
        if isinstance(doc, dict) and not str(doc.get("type") or "").strip():
            m = _extract_model(doc, model)
            resolved_hint = urn or (self._model_urn.get(m) if m else None)
            resolved = _resolve_doc_urn(doc, urn=resolved_hint, model=m or None)
            if resolved:
                doc = {**doc, "type": resolved}
        if self.patches is not None:
            try:
                doc = self.patches.apply(doc)
            except Exception as e:      # a bad patch never costs the device its spec
                _LOG.warning("spec patch for %s failed: %s", doc.get("type"), type(e).__name__)
        return parse_spec(doc)
    def set_patches(self, patches: Any) -> None:
        """New patch data (start, "refresh spec"); parsed instances are dropped so the next
        ``get`` re-parses them from the disk cache with the new patches."""
        if _patches_equal(self.patches, patches):
            self.patches = patches
            return
        self.patches = patches
        self._generation += 1
        self._urn_gen.clear()
        self._specs.clear()
        self._inflight.clear()
        for urn, spec in self._direct_specs.items():
            self._specs[urn] = spec
        for urn, (raw_doc, model) in self._inline_docs.items():
            try:
                self._specs[urn] = self._parse(raw_doc, urn=urn, model=model)
            except Exception:
                _LOG.warning("re-parsing inline spec %s failed", urn, exc_info=True)
    def cached(self, urn: str) -> DeviceSpec | None:
        return self._specs.get(urn)
    async def get(self, urn: str) -> DeviceSpec:
        spec = self._specs.get(urn)
        if spec is not None:
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
            return spec
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        task = self._inflight.get(urn)
        if task is None:
            gen = self._generation
            ugen = self._urn_gen.get(urn, 0)

            async def _fetch_and_cache() -> DeviceSpec:
                loaded = await self._load(urn)
                if self._generation == gen and self._urn_gen.get(urn, 0) == ugen:
                    self._specs[urn] = loaded
                return loaded

            task = asyncio.ensure_future(_fetch_and_cache())
            self._inflight[urn] = task

            def _cleanup(t: asyncio.Future[DeviceSpec], u: str = urn) -> None:
                if self._inflight.get(u) is t:
                    del self._inflight[u]
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)
    async def urn_for_model(self, model: str) -> str:
        override_urn = await _async_hint_miot_type(model)
        if override_urn:
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
            self._model_urn[model] = override_urn
            return override_urn
        return await self._urn_for_model_base(model)
    async def _urn_for_model_base(self, model: str) -> str:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        urn = self._model_urn.get(model)
        if urn:
            return urn

        from unihome.core.customizes import catalog as _cat_mod

        if self._index_loaded_at is None and not self._index_disk_checked and self._dir is not None:
            async with self._index_lock:
                if self._index_loaded_at is None and not self._index_disk_checked:
                    self._index_disk_checked = True
                    cached = await asyncio.to_thread(_read_index_cached, self._dir / "index.json")
                    if cached is not None:
                        self._has_disk_index = True
                        if time.time() - cached["fetched_at"] < self._index_ttl:
                            self._stale_index_doc = None
                            self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                            self._index_loaded_at = cached["fetched_at"]
                        else:
                            # Hold the parsed stale doc once so _ensure_index reuses it instead of re-reading index.json.
                            self._stale_index_doc = cached
            urn = self._model_urn.get(model)
            if urn:
                return urn
        use_sync_rodata = (
            _cat_mod.load_market_index.cache_info().currsize > 0
            or _cat_mod.MARKET_INDEX_FILE == _cat_mod._DEFAULT_MARKET_INDEX_FILE
        )
        urn = (
            _cat_mod.bundled_model_urn(model)
            if use_sync_rodata
            else await asyncio.to_thread(_cat_mod.bundled_model_urn, model)
        )
        if urn:
            self._model_urn[model] = urn
            return urn
        await self._ensure_index()
        urn = self._model_urn.get(model)
        if not urn:
            raise SpecError(f"no spec instance for model {model!r}")
        return urn
    async def get_by_model(self, model: str) -> DeviceSpec:
        override_urn = await _async_hint_miot_type(model)
        if override_urn:
            is_user = _user_hint_miot_type(model) == override_urn
            if not is_user:
                cached_urn = self._model_urn.get(model)
                if cached_urn and cached_urn in self._specs:
                    return self._specs[cached_urn]
            try:
                spec = await self.get(override_urn)
                self._model_urn[model] = override_urn
                return spec
            except SpecError:
                if is_user:
                    raise
        return await self._get_by_model_base(model)
    async def _get_by_model_base(self, model: str) -> DeviceSpec:
        urn = self._model_urn.get(model)
        if urn is not None:
            spec = self._specs.get(urn)
            if spec is not None:
                return spec
        return await self.get(await self._urn_for_model_base(model))
    async def resolve(self, urn: str | None, model: str | None) -> DeviceSpec:
        override_urn = await _async_hint_miot_type(model)
        if override_urn:
            is_user = bool(model and _user_hint_miot_type(model) == override_urn)
            if is_user:
                assert model is not None
                self._model_urn[model] = override_urn
                spec = self._specs.get(override_urn)
                if spec is not None:
                    return spec
                try:
                    return await self.get(override_urn)
                except SpecError:
                    pass
            else:
                if urn:
                    spec = self._specs.get(urn)
                    if spec is not None:
                        return spec
                spec = self._specs.get(override_urn)
                if spec is not None:
                    if model:
                        self._model_urn[model] = override_urn
                    return spec
                try:
                    spec = await self.get(override_urn)
                    if model:
                        self._model_urn[model] = override_urn
                    return spec
                except SpecError:
                    pass
        if urn:
            spec = self._specs.get(urn)
            if spec is not None:
                return spec
        if model:
            cached_urn = self._model_urn.get(model)
            if cached_urn:
                spec = self._specs.get(cached_urn)
                if spec is not None:
                    return spec
        if urn:
            return await self.get(urn)
        if model:
            return await self._get_by_model_base(model)
        raise SpecError("need urn or model")
    # -- translations
    # Per-instance translations from miot-spec multiLanguage, cached on disk next to the instance.

    def _drop_trans_picked(self, urn: str) -> None:
        if not self._trans_picked:
            return
        for k in [k for k in self._trans_picked if k[0] == urn]:
            del self._trans_picked[k]
    async def translations(self, urn: str, lang: str | None) -> dict[str, str]:
        """Translated names for one instance in ``lang``, keyed ``s:<siid>``, ``p:<siid>:<piid>``,
        ``a:<siid>:<aiid>``, ``e:<siid>:<eiid>``, ``v:<siid>:<piid>:<index>``. Empty for English,
        an unknown language, or when nothing could be fetched (callers keep the spec text)."""
        if not urn or not lang or lang.lower().startswith("en"):
            return {}
        from unihome.core.spec_i18n import pick_language, site_keys

        raw = await self.raw_translations(urn)
        if not raw:
            return {}
        ckey = (urn, site_keys(str(lang)))
        raw_id = id(raw)
        hit = self._trans_picked.get(ckey)
        if hit is not None and hit[0] == raw_id:
            self._trans_picked[ckey] = self._trans_picked.pop(ckey)
            return dict(hit[1])
        picked = pick_language(raw, lang)
        if ckey in self._trans_picked:
            self._trans_picked.pop(ckey)
        elif len(self._trans_picked) >= 128:
            self._trans_picked.pop(next(iter(self._trans_picked)), None)
        self._trans_picked[ckey] = (raw_id, picked)
        return dict(picked)
    async def raw_translations(self, urn: str) -> Mapping[str, dict[str, str]]:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        if urn in self._trans:
            doc = self._trans.pop(urn)
            if type(doc) is not MappingProxyType:
                doc = MappingProxyType(doc)
            self._trans[urn] = doc
            return doc
        task = self._trans_inflight.get(urn)
        if task is None:          # one load per urn even when many devices ask at once
            task = asyncio.ensure_future(self._load_translations(urn))
            self._trans_inflight[urn] = task

            def _cleanup(t: asyncio.Future[Mapping[str, dict[str, str]]], u: str = urn) -> None:
                if self._trans_inflight.get(u) is t:
                    del self._trans_inflight[u]
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)
    def _prune_trans_failed(self, now: float) -> None:
        if not self._trans_failed:
            return
        cutoff = now - TRANSLATION_RETRY_S
        for u_old in [u for u, ts in self._trans_failed.items() if ts <= cutoff]:
            del self._trans_failed[u_old]
    async def _load_translations(self, urn: str) -> Mapping[str, dict[str, str]]:
        gen = self._generation
        tgen = self._trans_gen.get(urn, 0)
        path = self._lang_path(urn)
        if path is not None:
            doc = await asyncio.to_thread(_read_json, path)
            if self._generation != gen or self._trans_gen.get(urn, 0) != tgen:
                return MappingProxyType({})
            if isinstance(doc, dict):
                cleaned = MappingProxyType(_clean_translations(doc))
                self._trans[urn] = cleaned
                if len(self._trans) > _TRANS_CACHE_MAX and self._dir is not None:
                    self._trans.pop(next(iter(self._trans)), None)
                return cleaned
        fetch = getattr(self._fetcher, "fetch_translations", None)
        now = time.time()
        if not callable(fetch) or now - self._trans_failed.get(urn, -1e9) < TRANSLATION_RETRY_S:
            return MappingProxyType({})
        try:
            data = await fetch(urn)
        except Exception as e:
            if self._generation != gen or self._trans_gen.get(urn, 0) != tgen:
                return MappingProxyType({})
            now = time.time()
            self._trans_failed[urn] = now
            if len(self._trans_failed) > 1024:
                self._prune_trans_failed(now)
                if len(self._trans_failed) > 1024:
                    drop_n = len(self._trans_failed) // 2
                    for u_old, _ in sorted(self._trans_failed.items(), key=lambda kv: kv[1])[:drop_n]:
                        del self._trans_failed[u_old]
            _LOG.info("spec translations for %s not fetched: %s", urn, type(e).__name__)
            return MappingProxyType({})
        if self._generation != gen or self._trans_gen.get(urn, 0) != tgen:
            return MappingProxyType({})
        cleaned_data = _clean_translations(data)
        proxy = MappingProxyType(cleaned_data)
        self._trans[urn] = proxy
        if len(self._trans) > _TRANS_CACHE_MAX and self._dir is not None:
            # Keep RAM footprint tiny: disk cache already stores every fetched lang file.
            self._trans.pop(next(iter(self._trans)), None)
        if path is not None:
            await asyncio.to_thread(_write_json, path, cleaned_data)
        return proxy
    def _reset_transient_caches(self, has_index: bool) -> int:
        self._prune_trans_failed(time.time())
        self._trans_picked.clear()
        if self._dir is None:
            return 0
        if has_index:
            self._has_disk_index = True
        dropped = len(self._trans)
        self._trans.clear()
        self._index_disk_checked = not has_index
        self._stale_index_doc = None
        if self._model_urn and has_index:
            dropped += len(self._model_urn)
            self._model_urn.clear()
            self._index_loaded_at = None
        return dropped
    def trim_caches(self) -> int:
        """Release transient disk-backed caches (translations & full model index) to reduce RAM."""
        from unihome.core.customizes.catalog import clear_market_index_cache

        clear_market_index_cache()
        try:
            from unihome.core import spec_store

            spec_store.clear_cache()
        except Exception:
            pass
        _parse_urn_cached.cache_clear()
        _norm_str.cache_clear()
        _safe_name.cache_clear()
        on_loop = False
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        if on_loop:
            has_index = self._dir is not None and self._has_disk_index
        else:
            has_index = bool(
                self._dir is not None and (self._has_disk_index or (self._dir / "index.json").is_file())
            )
        if not on_loop and self._loop is not None and self._loop.is_running():
            # Never mutate event-loop dicts from a worker thread; schedule reset on the loop.
            self._loop.call_soon_threadsafe(self._reset_transient_caches, has_index)
            return 0
        return self._reset_transient_caches(has_index)
    async def forget(self, urn: str) -> None:
        """Drop the cached instance and translations of ``urn`` (memory and disk) so the next
        ``get`` / ``translations`` fetches them again."""
        self._urn_gen[urn] = self._urn_gen.get(urn, 0) + 1
        self._specs.pop(urn, None)
        self._inline_docs.pop(urn, None)
        self._direct_specs.pop(urn, None)
        self._inflight.pop(urn, None)
        for m in [m for m, u in self._model_urn.items() if u == urn]:
            del self._model_urn[m]
        self._trans.pop(urn, None)
        self._drop_trans_picked(urn)
        self._trans_failed.pop(urn, None)
        self._trans_gen[urn] = self._trans_gen.get(urn, 0) + 1
        self._trans_inflight.pop(urn, None)
        for path in (self._instance_path(urn), self._lang_path(urn)):
            if path is not None:
                await asyncio.to_thread(_unlink, path)
    async def refresh(self, urn: str) -> DeviceSpec:
        """Re-fetch one instance. The old copy stays when the fetch fails."""
        if self._fetcher is None:
            raise SpecError("no spec fetcher")
        gen = self._generation
        ugen = self._urn_gen.get(urn, 0)
        try:
            doc = await self._fetcher.fetch_instance(urn)
        except SpecError:
            raise
        except Exception as e:
            raise SpecError(f"fetch {urn!r} failed: {e}") from e
        spec = await asyncio.to_thread(self._parse, doc, urn=urn)
        if self._generation != gen or self._urn_gen.get(urn, 0) != ugen:
            return spec
        path = self._instance_path(urn)
        if path is not None:
            old_doc = await asyncio.to_thread(_read_json, path)
            if self._generation != gen or self._urn_gen.get(urn, 0) != ugen:
                return spec
            if old_doc != doc:
                await asyncio.to_thread(_write_json, path, doc)
        if self._generation != gen or self._urn_gen.get(urn, 0) != ugen:
            return spec
        self._specs[urn] = spec
        self._trans_gen[urn] = self._trans_gen.get(urn, 0) + 1
        self._trans_inflight.pop(urn, None)
        self._trans.pop(urn, None)
        self._drop_trans_picked(urn)
        self._trans_failed.pop(urn, None)
        lp = self._lang_path(urn)
        if lp is not None:
            await asyncio.to_thread(_unlink, lp)
        return spec
    def _lang_path(self, urn: str) -> Path | None:
        return self._dir / "lang" / f"{_safe_name(urn)}.json" if self._dir else None
    # -- internals

    async def _load(self, urn: str) -> DeviceSpec:
        gen = self._generation
        ugen = self._urn_gen.get(urn, 0)
        path = self._instance_path(urn)
        if path is not None:
            doc = await asyncio.to_thread(_read_json, path)
            if doc is not None:
                try:
                    return await asyncio.to_thread(self._parse, doc, urn=urn)
                except SpecError:
                    _LOG.warning("ignoring corrupt spec cache for %s", urn)
        if self._fetcher is None:
            raise SpecError(f"spec {urn!r} not cached and no fetcher")
        try:
            doc = await self._fetcher.fetch_instance(urn)
        except SpecError:
            raise
        except Exception as e:
            raise SpecError(f"fetch {urn!r} failed: {e}") from e
        spec = await asyncio.to_thread(self._parse, doc, urn=urn)
        if path is not None and self._generation == gen and self._urn_gen.get(urn, 0) == ugen:
            await asyncio.to_thread(_write_json, path, doc)
        return spec
    def _instance_path(self, urn: str) -> Path | None:
        return self._dir / "instances" / f"{_safe_name(urn)}.json" if self._dir else None
    async def _ensure_index(self) -> None:
        async with self._index_lock:
            now = time.time()
            if self._index_loaded_at is not None and now - self._index_loaded_at < self._index_ttl:
                return
            index_path = self._dir / "index.json" if self._dir else None
            cached: dict[str, Any] | None = self._stale_index_doc
            self._stale_index_doc = None
            if cached is None and index_path is not None and not self._index_disk_checked:
                self._index_disk_checked = True
                cached = await asyncio.to_thread(_read_index_cached, index_path)
                if cached is not None:
                    self._has_disk_index = True
            elif index_path is not None:
                self._index_disk_checked = True
            if cached and now - cached["fetched_at"] < self._index_ttl:
                self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                self._index_loaded_at = cached["fetched_at"]
                return
            if self._fetcher is not None:
                try:
                    fetch_models = getattr(self._fetcher, "fetch_index_models", None)
                    if callable(fetch_models):
                        items = await fetch_models()
                    else:
                        items = await self._fetcher.fetch_index()
                    if not isinstance(items, (list, dict)):
                        raise SpecError("spec index is not a list")
                except Exception as e:  # fall back to stale cache
                    _LOG.warning("spec index fetch failed: %s", type(e).__name__)
                else:
                    best_models = self._apply_index(items)
                    self._index_loaded_at = now
                    if index_path is not None:
                        same_models = (
                            cached is not None
                            and "models" in cached
                            and cached["models"] == best_models
                        )
                        if same_models and await asyncio.to_thread(index_path.is_file):
                            raw_fetched_at = cached.get("_raw_fetched_at", cached["fetched_at"]) if cached else 0.0
                            try:
                                await asyncio.to_thread(_touch_index_meta, index_path, now, float(raw_fetched_at))
                            except OSError:
                                await asyncio.to_thread(
                                    _write_index_file, index_path, {"fetched_at": now, "models": best_models}
                                )
                        else:
                            await asyncio.to_thread(
                                _write_index_file, index_path, {"fetched_at": now, "models": best_models}
                            )
                        self._has_disk_index = True
                    return
            if cached:
                self._apply_index(cached["models"] if "models" in cached else cached["instances"])
                self._index_loaded_at = now  # stale; retry after ttl
            elif self._fetcher is not None:
                self._index_loaded_at = now - self._index_ttl + 300.0  # negative cache failed index fetch 5m
    def _apply_index(self, items: list[dict[str, Any]] | dict[str, str]) -> dict[str, str]:
        best_models = _best_models_from_items(items)
        for model, urn in best_models.items():
            self._model_urn.setdefault(model, urn)
        return best_models
