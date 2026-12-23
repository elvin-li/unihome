# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import control as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


class _AiManagerSplitMixin1:
    __slots__ = ()

    def _sync_allowed(self) -> None:
        a = self.cfg.get("allowed")
        vals = tuple(d for d in a if isinstance(d, str)) if isinstance(a, list) else ()
        self._allowed = vals
        self._allowed_set = frozenset(vals)
    @property
    def executor(self) -> Executor:
        if self._executor is None:
            from unihome.ai.executor import RATE_PER_MIN, Executor

            max_act = max(1, int(self.cfg.get("plan_max_actions") or 64))
            ex = Executor(self.hub, rate_per_min=max(RATE_PER_MIN, max_act * 2))
            ex.enabled = self.enabled and bool(self.cfg.get("actions_enabled", True))
            ex.listeners.append(self._on_audit)
            self._executor = ex
        return self._executor
    @property
    def service(self) -> AiService:
        if self._service is None:
            from unihome.ai.service import AiService

            ht = self.cfg.get("history_turns")
            max_act = max(1, int(self.cfg.get("plan_max_actions") or 64))
            self._service = AiService(
                client=self.client,
                catalog=self.catalog,
                executor=self.executor,
                history_turns=int(6 if ht is None else ht),
                strip_emoji_flag=bool(self.cfg.get("strip_emoji", False)),
                max_actions=max_act,
            )
        return self._service
    @property
    def engine(self) -> RuleEngine:
        if self._engine is None:
            from unihome.ai.rules import RuleEngine

            self._engine = RuleEngine(self.executor, self.catalog, read=self._read,
                                      now_local=now_local, spawn=self._spawn)
        return self._engine
    @property
    def book(self) -> RuleBook:
        if self._book is None:
            from unihome.ai.rules import RuleBook

            self._book = RuleBook(self.engine, self.catalog, device_pending=self._device_pending)
        return self._book
    @property
    def steward(self) -> Steward:
        if self._steward is None:
            from unihome.ai.steward import Steward

            st = Steward(self.service, lang=self._lang())
            st.configure(enabled=self.enabled and bool(self.cfg.get("steward")),
                         interval_s=int(self.cfg.get("steward_interval_s") or 900))
            self._steward = st
        return self._steward
    @property
    def voice(self) -> AiVoice:
        if self._voice is None:
            from .voice import AiVoice

            self._voice = AiVoice(self.hass, self)
        return self._voice
    @property
    def pipeline(self) -> AiPipeline:
        if self._pipeline is None:
            from .pipeline import AiPipeline

            self._pipeline = AiPipeline(self.hass, self)
        return self._pipeline
    # ----------------------------------------------------------- lifecycle

    def _sync_subscriptions(self) -> None:
        need_spec = self.enabled and not self._stopped and bool(self._allowed_set)
        need_prop = need_spec and (
            (self._steward is not None and self._steward.enabled)
            or (self._engine is not None and bool(self._engine._watch))
        )
        if need_prop:
            if self._unsub is None:
                self._unsub = self.rt.bus.subscribe(topics.PROP, self._on_prop)
        elif self._unsub is not None:
            self._unsub()
            self._unsub = None
        if need_spec:
            if self._spec_unsub is None:
                on_spec = getattr(self.hub, "on_spec", None)
                if callable(on_spec):
                    self._spec_unsub = on_spec(self._on_spec_ready)
        elif self._spec_unsub is not None:
            self._spec_unsub()
            self._spec_unsub = None
    def start(self) -> None:
        self.apply_options()
    async def async_stop(self) -> None:
        self._stopped = True
        self._sync_subscriptions()
        if self._tick_handle is not None:
            self._tick_handle.cancel()
            self._tick_handle = None
        if self._engine is not None:
            self._engine.cancel()
        for t in tuple(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._service is not None:
            self._service.memory.clear()
    def _spawn(self, coro: Any) -> None:
        if self._stopped:
            coro.close()
            return
        create_bg = getattr(self.hass, "async_create_background_task", None)
        if callable(create_bg):
            task = create_bg(coro, name="unihome_ai")
        else:
            create_task = getattr(self.hass, "async_create_task", None)
            task = create_task(coro) if callable(create_task) else self.hass.loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
    def apply_options(self) -> None:
        """Re-read the AI settings and stored rules (called on every options change)."""
        self.cfg = _ai_cfg_from_rt(self.rt)
        self._sync_allowed()
        self._cat = None
        self._cat_dirty = True
        self._risk_cache.clear()
        self._stt_cfg = None
        self._tts_cfg = None
        self._task_cfg = None
        max_act = max(1, int(self.cfg.get("plan_max_actions") or 64))
        if self._service is not None:
            ht = self.cfg.get("history_turns")
            self._service.memory.max_turns = max(0, int(6 if ht is None else ht))
            self._service.strip_emoji = bool(self.cfg.get("strip_emoji", False))
            self._service.max_actions = max_act
            if not self.enabled:
                self._service.memory.clear()
        if self._executor is not None:
            from unihome.ai.executor import RATE_PER_MIN

            self._executor.enabled = self.enabled and bool(self.cfg.get("actions_enabled", True))
            self._executor.rate_per_min = max(RATE_PER_MIN, max_act * 2)
        steward_on = self.enabled and bool(self.cfg.get("steward"))
        if self._steward is not None or steward_on:
            self.steward.lang = self._lang()
            self.steward.configure(enabled=steward_on,
                                   interval_s=int(self.cfg.get("steward_interval_s") or 900))
        raw_rules = (getattr(self.rt.entry, "options", None) or {}).get("ai_rules")
        stored = fast_copy(raw_rules) if raw_rules else list(DEFAULT_OPTIONS["ai_rules"])
        if stored:
            if stored != self.book.to_store():
                self.book.load(stored)
        elif self._book is not None and self._book.rules:
            self._book.load([])
        self._sync_subscriptions()
        self._schedule_tick()
    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled"))
    def _lang(self) -> str:
        return "zh" if str(getattr(self.rt, "language", "en")).lower().startswith("zh") else "en"
    def _needs_tick(self) -> bool:
        if not self.enabled or self._stopped:
            return False
        if self._steward is not None and self._steward.enabled:
            return True
        if self._engine is not None:
            return self._engine.has_timed_triggers
        return False
    def _schedule_tick(self) -> None:
        if self._tick_handle is not None:
            self._tick_handle.cancel()
            self._tick_handle = None
        if self._needs_tick():
            self._tick_handle = self.hass.loop.call_later(TICK_S, self._tick)
    def _tick(self) -> None:
        self._tick_handle = None
        if not self._needs_tick():
            return
        if self._engine is not None:
            try:
                self._engine.tick()
            except Exception:
                _LOG.exception("AI rule tick failed")
        if self._steward is not None and self._steward.due():
            self._spawn(self._steward_run())
        self._tick_handle = self.hass.loop.call_later(TICK_S, self._tick)
    def _device_pending(self, did: str) -> bool:
        return did in self._allowed_set and self.hub.spec_for(did) is None
    def _on_spec_ready(self, did: str, _spec: Any) -> None:
        self._risk_cache.pop(did, None)
        if not self.enabled or did not in self._allowed_set:
            return
        self._cat = None
        self._cat_dirty = True
        if self._book is not None:
            self._book.reindex()
            self._sync_subscriptions()
        self._schedule_tick()
    async def _steward_run(self) -> None:
        try:
            from unihome.ai.voice import alert_text

            await self.ensure_ready()
            res = await self.steward.run_once()
            await self.voice.speak_alert(alert_text(res))
        except Exception as e:
            _LOG.debug("AI steward run failed: %s", type(e).__name__)   # not in the HA log
    # ------------------------------------------------------------- inputs

    def _on_prop(self, pv: Any) -> None:
        if not self.enabled or not isinstance(pv, PropValue) or pv.code != 0:
            return
        did = pv.key.did
        if did not in self._allowed_set:
            return
        self._cat_dirty = True
        eng = self._engine
        st = self._steward
        watch = eng is not None and eng.watches(did, pv.key.siid, pv.key.piid)
        st_on = st is not None and st.enabled
        if not watch and not st_on:
            return
        if watch:
            cur = self.hub.cached(pv.key)
            value = cur.value if cur is not None else pv.value
            eng.on_prop(did, pv.key.siid, pv.key.piid, value)
        if st_on:
            st.note_event()
    def _read(self, did: str, siid: int, piid: int) -> Any:
        pv = self.hub.cached(PropKey(did, siid, piid))
        return pv.value if pv is not None and pv.code == 0 else None
    def _on_audit(self, row: dict[str, Any]) -> None:
        try:
            self.rt.panel_push("ai_audit", row)
        except Exception:
            _LOG.debug("AI audit push failed")
    # ------------------------------------------------------------ catalog

    @property
    def allowed(self) -> list[str]:
        return list(self._allowed)
    def _features(self) -> dict[str, bool]:
        opt_fn = getattr(self.rt, "option", None)
        if callable(opt_fn):
            raw = opt_fn("features")
            if isinstance(raw, Mapping):
                return {**DEFAULT_FEATURES, **{k: bool(v) for k, v in raw.items() if k in DEFAULT_FEATURES}}
        raw = (getattr(getattr(self.rt, "entry", None), "options", None) or {}).get("features")
        if isinstance(raw, Mapping):
            return {**DEFAULT_FEATURES, **{k: bool(v) for k, v in raw.items() if k in DEFAULT_FEATURES}}
        return dict(DEFAULT_FEATURES)
    def _catalog_budgets(self) -> dict[str, Any]:
        out = dict(DEFAULT_AI_CATALOG_BUDGETS)
        for key in DEFAULT_AI_CATALOG_BUDGETS:
            val = self.cfg.get(key)
            if val is not None:
                out[key] = val
        return out
    def _device_has_ai_direct_label(self, did: str, *, _dev_reg: Any = None) -> bool:
        if not self._features().get("ai_direct_label", False):
            return False
        dev_reg = _dev_reg
        if dev_reg is None:
            reg_lookups = getattr(self.rt, "_reg_lookups", None)
            if callable(reg_lookups):
                dev_reg, _ = reg_lookups()
        if dev_reg is None:
            return False
        lookup = getattr(self.rt, "_lookup_ha_device", None)
        ha_dev = lookup(dev_reg, did) if callable(lookup) else None
        if ha_dev is None:
            return False
        labels = getattr(ha_dev, "labels", None) or ()
        return AI_DIRECT_LABEL in labels
    def should_skip_risk_confirm(self, did: str, *, _dev_reg: Any = None) -> bool:
        """Return True only when ``features.ai_direct_label`` is on AND device carries ``ai_direct``."""
        return self._device_has_ai_direct_label(did, _dev_reg=_dev_reg)
    def catalog(self) -> Catalog:
        from unihome.ai.catalog import Catalog, build_catalog, device_from_spec

        if not self.enabled:
            return Catalog()
        now = time.monotonic()
        if self._cat is not None and not self._cat_dirty and now - self._cat_at < CATALOG_TTL_S:
            return self._cat
        budgets = self._catalog_budgets()
        max_devices = int(budgets["catalog_max_devices"])
        max_chars = int(budgets["catalog_max_chars"])
        max_chars_per_device = int(budgets["catalog_max_chars_per_device"])
        max_props_per_device = int(budgets["catalog_max_props_per_device"])
        sensors_first = bool(budgets["catalog_sensors_first"])
        devices = []
        if self._allowed:
            dev_reg, area_reg = self.rt._reg_lookups()
            raw_excluded = getattr(self.rt, "excluded", ())
            excluded = (
                raw_excluded
                if isinstance(raw_excluded, (set, frozenset))
                else frozenset(raw_excluded)
            )
            device_fn = self.hub.device
            spec_for = self.hub.spec_for
            state_fn = self.hub.state
            name_and_room = self.rt._reg_name_and_room
            for did in self._allowed:
                if did in excluded:
                    continue
                info = device_fn(did)
                spec = spec_for(did)
                if info is None or spec is None:
                    continue
                name, room = name_and_room(did, info, _dev_reg=dev_reg, _area_reg=area_reg)
                devices.append(
                    device_from_spec(
                        did,
                        name,
                        spec,
                        room=room or "",
                        state=state_fn(did),
                        max_props=max_props_per_device,
                        sensors_first=sensors_first,
                    )
                )
        self._cat = build_catalog(
            devices,
            max_devices=max_devices,
            max_chars=max_chars,
            max_chars_per_device=max_chars_per_device,
            max_props_per_device=max_props_per_device,
            sensors_first=sensors_first,
        )
        self._cat_at = now
        self._cat_dirty = False
        if self._unsub is None:
            self._sync_subscriptions()
        return self._cat
    # ------------------------------------------------------------- client

    def _session(self) -> Any:
        s = self.hass.data.get(DOMAIN, {}).get(INJECT_SESSION)
        if s is not None:
            return s
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        return async_get_clientsession(self.hass)
    def endpoint(self) -> tuple[str, str]:
        base = (
            str(self.cfg.get("base_url") or "")
            or str((self.detected or {}).get("base_url") or "")
        )
        model = str(self.cfg.get("model") or "")
        if not model and self.detected and self.detected.get("models"):
            model = str(self.detected["models"][0])
        return base, model
    def _make_chat_client(
        self,
        base: str,
        model: str,
        *,
        api_key: str,
        protocol: str,
        temperature: Any = None,
        max_tokens: int = 0,
    ) -> ChatClient | None:
        from unihome.ai.client import AiConfigError, ChatClient

        try:
            return ChatClient(
                self._session(),
                base,
                api_key=api_key,
                model=model,
                protocol=protocol,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except AiConfigError:
            return None
    def client(self) -> ChatClient | None:
        if not self.enabled:
            return None
        base, model = self.endpoint()
        if not base:
            return None
        proto = str(self.cfg.get("protocol") or "auto")
        temp = self.cfg.get("temperature")
        mtok = int(self.cfg.get("max_tokens") or 0)
        key = (base, model, str(self.cfg.get("api_key") or ""), proto, temp, mtok)
        if self._client is None or self._client_key != key:
            created = self._make_chat_client(
                base,
                model,
                api_key=key[2],
                protocol=proto,
                temperature=temp,
                max_tokens=mtok,
            )
            if created is None:
                return None
            self._client = created
            self._client_key = key
        return self._client
    @property
    def stt_cfg(self) -> SttConfig:
        if self._stt_cfg is None:
            from unihome.ai.speech import parse_stt

            self._stt_cfg = parse_stt(self.cfg.get("stt"))
        return self._stt_cfg
    @property
    def tts_cfg(self) -> TtsConfig:
        if self._tts_cfg is None:
            from unihome.ai.speech import parse_tts

            self._tts_cfg = parse_tts(self.cfg.get("tts"))
        return self._tts_cfg
    @property
    def task_cfg(self) -> TaskConfig:
        if self._task_cfg is None:
            from unihome.ai.speech import parse_task

            self._task_cfg = parse_task(self.cfg.get("task"))
        return self._task_cfg
    def _build_speech_client(
        self, cfg: Any, factory: Callable[..., Any], **kwargs: Any,
    ) -> Any:
        if not self.enabled or not cfg.enabled:
            return None
        base = cfg.base_url or self.endpoint()[0]
        if not base:
            return None
        key = cfg.api_key or str(self.cfg.get("api_key") or "")
        from unihome.ai.client import AiConfigError

        try:
            return factory(self._session(), base, api_key=key, **kwargs)
        except AiConfigError:
            return None
    def stt_client(self) -> SttClient | None:
        from unihome.ai.speech import SttClient

        cfg = self.stt_cfg
        return self._build_speech_client(
            cfg,
            SttClient,
            model=cfg.model or "whisper-1",
            language=cfg.language,
            prompt=cfg.prompt,
        )
    def tts_client(self) -> TtsClient | None:
        from unihome.ai.speech import TtsClient

        cfg = self.tts_cfg
        eff_base = (cfg.base_url or self.endpoint()[0] or "").lower()
        default_model = "gpt-realtime-2.1-mini" if "api.openai.com" in eff_base else "tts-1"
        return self._build_speech_client(
            cfg,
            TtsClient,
            model=cfg.model or default_model,
            voice=cfg.voice or "alloy",
            response_format=cfg.response_format,
            speed=cfg.speed,
            strip_emoji_flag=cfg.strip_emoji,
        )
    def task_client(self) -> ChatClient | None:
        if not self.enabled or not self.task_cfg.enabled:
            return None
        cfg = self.task_cfg
        main_base, main_model = self.endpoint()
        base = cfg.base_url or main_base
        model = cfg.model or main_model
        if not base or not model:
            return None
        key = cfg.api_key or str(self.cfg.get("api_key") or "")
        return self._make_chat_client(
            base,
            model,
            api_key=key,
            protocol=cfg.protocol,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
        )
    def image_client(self) -> ChatClient | None:
        if not self.enabled or not self.task_cfg.enabled:
            return None
        cfg = self.task_cfg
        model = cfg.image_model
        if not model:
            return None
        main_base, _main_model = self.endpoint()
        base = cfg.image_base_url or cfg.base_url or main_base
        if not base:
            return None
        key = cfg.image_api_key or cfg.api_key or str(self.cfg.get("api_key") or "")
        return self._make_chat_client(base, model, api_key=key, protocol="openai")
    async def transcribe_audio(
        self,
        audio: bytes | bytearray,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        sample_width: int = 2,
        language: str | None = None,
    ) -> str:
        from unihome.ai.client import AiConfigError

        await self.ensure_ready()
        client = self.stt_client()
        if client is None:
            raise AiConfigError("UniHome STT is not configured")
        return await client.transcribe(
            audio,
            sample_rate=sample_rate,
            channels=channels,
            sample_width=sample_width,
            language=language,
        )
    async def synthesize_speech(
        self,
        text: str,
        *,
        voice: str | None = None,
        language: str | None = None,
    ) -> tuple[str, bytes]:
        from unihome.ai.client import AiConfigError

        await self.ensure_ready()
        client = self.tts_client()
        if client is None:
            raise AiConfigError("UniHome TTS is not configured")
        return await client.synthesize(text, voice=voice, language=language)
    def _update_ai_options(self, **updates: Any) -> bool:
        if not updates:
            return False
        raw_ai = (getattr(self.rt.entry, "options", None) or {}).get("ai")
        cur_ai = fast_copy(dict(raw_ai)) if isinstance(raw_ai, Mapping) else {}
        next_ai = {**cur_ai, **updates}
        self.cfg.update(updates)
        if next_ai == cur_ai:
            return False
        update_entry_options(self.hass, self.rt.entry, ai=next_ai)
        return True
    def set_stt(self, raw: Any) -> SttConfig:
        from unihome.ai.speech import parse_stt

        prev = parse_stt(self.cfg.get("stt"))
        cfg = parse_stt(raw, strict=True, prev_key=prev.api_key)
        self._update_ai_options(stt=cfg.to_store())
        self._stt_cfg = cfg
        return cfg
    def set_tts(self, raw: Any) -> TtsConfig:
        from unihome.ai.speech import parse_tts

        prev = parse_tts(self.cfg.get("tts"))
        cfg = parse_tts(raw, strict=True, prev_key=prev.api_key)
        self._update_ai_options(tts=cfg.to_store())
        self._tts_cfg = cfg
        return cfg
    def set_task(self, raw: Any) -> TaskConfig:
        from unihome.ai.speech import parse_task

        prev = parse_task(self.cfg.get("task"))
        cfg = parse_task(raw, strict=True, prev_key=prev.api_key, prev_image_key=prev.image_api_key)
        self._update_ai_options(task=cfg.to_store())
        self._task_cfg = cfg
        return cfg
    async def async_detect(self, *, force: bool = False) -> dict[str, Any] | None:
        """Browse loopback only for an OpenAI-compatible endpoint (never a LAN or cloud host)."""
        if self._detect_lock is None:
            self._detect_lock = asyncio.Lock()
        async with self._detect_lock:
            if self.detected is not None and not force:
                return self.detected
            from unihome.ai.client import DETECT_CANDIDATES, detect_endpoint

            cands = self.hass.data.get(DOMAIN, {}).get(INJECT_DETECT) or DETECT_CANDIDATES
            self.detected = await detect_endpoint(self._session(), cands)
            return self.detected
    async def ensure_ready(self) -> None:
        if self.enabled and not self.cfg.get("base_url") and self.detected is None:
            await self.async_detect()
    async def async_models(self) -> list[str]:
        await self.ensure_ready()
        c = self.client()
        if c is None:
            return list((self.detected or {}).get("models") or [])
        return await c.models()
