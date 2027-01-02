"""HA glue for UniHome AI control (core in ``unihome/ai``).

``AiManager`` lives on the runtime (``rt.ai``) and wires:

* the OpenAI-compatible client (HA's shared aiohttp session) to the endpoint in the settings,
  or to one found by browsing loopback only (127.0.0.1:8092, :11434, :1234 ``/v1/models``);
* the catalog of devices the user allowed for AI (``options["ai"]["allowed"]``, default none);
* the executor (through the core hub), the rule engine (bus prop events + a 30 s tick only
  while something needs it) and the optional steward;
* rules stored in ``options["ai_rules"]`` (a live key: no stack rebuild).

AI is off by default. With AI off, or with the "allow AI actions" switch off, nothing runs.
Prompts and replies are never stored or logged; the audit keeps actions and short reasons.
"""
from __future__ import annotations



import asyncio
import dataclasses
import logging
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from unihome.core import bus as topics
from unihome.core.types import PropKey, PropValue

from .._util import now_local, update_entry_options
from ..const import (
    AI_DIRECT_LABEL,
    DEFAULT_AI_CATALOG_BUDGETS,
    DEFAULT_FEATURES,
    DEFAULT_OPTIONS,
    DOMAIN,
    fast_copy,
)

if TYPE_CHECKING:
    from unihome.ai.catalog import Catalog
    from unihome.ai.client import AiError, ChatClient
    from unihome.ai.executor import Executor
    from unihome.ai.rules import RuleBook, RuleEngine, RuleError
    from unihome.ai.service import AiService
    from unihome.ai.speech import (
        SttClient,
        SttConfig,
        TaskConfig,
        TtsClient,
        TtsConfig,
    )
    from unihome.ai.steward import Steward

    from .pipeline import AiPipeline
    from .voice import AiVoice


def __getattr__(name: str) -> Any:
    if name == "AiError":
        from unihome.ai.client import AiError

        globals()["AiError"] = AiError
        return AiError
    if name == "RuleError":
        from unihome.ai.rules import RuleError

        globals()["RuleError"] = RuleError
        return RuleError
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_LOG = logging.getLogger(__name__)

TICK_S = 30.0
CATALOG_TTL_S = 1.0
INJECT_DETECT = "ai_detect_candidates"     # hass.data[DOMAIN] key: loopback URLs for tests
INJECT_SESSION = "ai_session"              # hass.data[DOMAIN] key: aiohttp session for tests

PRIVACY = {
    "zh": "AI 请求会把允许 AI 控制的设备名称和状态发送到所配置的 AI 服务。",
    "en": "AI requests send the names and states of the devices you allowed for AI to the "
          "configured AI service.",
}


def ai_options(options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return merged AI configuration from entry options."""
    opts = options or {}
    if "ai" in opts:
        raw = opts["ai"]
        if not isinstance(raw, Mapping):
            return {}
        copied = fast_copy(raw if isinstance(raw, dict) else dict(raw))
        return {**fast_copy(DEFAULT_OPTIONS["ai"]), **copied}
    return fast_copy(DEFAULT_OPTIONS["ai"])


def _ai_cfg_from_rt(rt: Any) -> dict[str, Any]:
    opt_fn = getattr(rt, "option", None)
    if callable(opt_fn):
        ai_val = opt_fn("ai")
        if isinstance(ai_val, Mapping):
            return ai_options({"ai": ai_val})
    entry_opts = getattr(getattr(rt, "entry", None), "options", None)
    return ai_options(entry_opts if isinstance(entry_opts, Mapping) else None)


class AiManager:
    __slots__ = (
        "__dict__",
        "_action_ledger",
        "_allowed",
        "_home_memory",
        "_task_engine",
        "_allowed_set",
        "_book",
        "_cat",
        "_cat_at",
        "_cat_dirty",
        "_client",
        "_client_key",
        "_detect_lock",
        "_engine",
        "_executor",
        "_pipeline",
        "_risk_cache",
        "_service",
        "_spec_unsub",
        "_steward",
        "_stopped",
        "_stt_cfg",
        "_task_cfg",
        "_tasks",
        "_tick_handle",
        "_tts_cfg",
        "_unsub",
        "_vision_gates",
        "_voice",
        "agent_loaded",
        "cfg",
        "detected",
        "hass",
        "hub",
        "rt",
        "stt_loaded",
        "task_loaded",
        "tts_loaded",
    )
    def __init__(self, hass: HomeAssistant, rt: Any) -> None:
        self.hass = hass
        self.rt = rt
        self.hub = rt.hub
        self.cfg: dict[str, Any] = _ai_cfg_from_rt(rt)
        self._allowed: tuple[str, ...] = ()
        self._allowed_set: frozenset[str] = frozenset()
        self._sync_allowed()
        self.detected: dict[str, Any] | None = None
        self._detect_lock: asyncio.Lock | None = None
        self._client: ChatClient | None = None
        self._client_key: tuple | None = None
        self._cat: Catalog | None = None
        self._cat_at = 0.0
        self._cat_dirty = True
        self._risk_cache: dict[str, tuple[Any, str, str | None]] = {}
        self._executor: Executor | None = None
        self._action_ledger: Any = None
        self._home_memory: Any = None
        self._task_engine: Any = None
        self._service: AiService | None = None
        self._engine: RuleEngine | None = None
        self._book: RuleBook | None = None
        self._steward: Steward | None = None
        self._voice: AiVoice | None = None
        self._pipeline: AiPipeline | None = None
        self._unsub: Any = None
        self._spec_unsub: Any = None
        self._vision_gates: dict[str, Any] = {}
        self._tick_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._stopped = False
        self.agent_loaded = False          # conversation platform forwarded (only once AI is on)
        self.stt_loaded = False
        self.tts_loaded = False
        self.task_loaded = False
        self._stt_cfg: SttConfig | None = None
        self._tts_cfg: TtsConfig | None = None
        self._task_cfg: TaskConfig | None = None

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
    def action_ledger(self) -> Any:
        if self._action_ledger is None:
            from unihome.ai.agent_core import ActionLedger

            self._action_ledger = ActionLedger(max_entries=256)
        return self._action_ledger

    @property
    def home_memory(self) -> Any:
        if self._home_memory is None:
            from unihome.ai.agent_core import HomeMemoryStore

            store = HomeMemoryStore(max_entries=128)
            raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_memory")
            store.load_entries(raw)
            self._home_memory = store
        return self._home_memory

    @property
    def task_engine(self) -> Any:
        if self._task_engine is None:
            from unihome.ai.agent_core import HouseholdTaskEngine

            eng = HouseholdTaskEngine(ledger_capacity=256)
            eng.ledger = self.action_ledger
            raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_tasks")
            eng.load_tasks(raw)
            self._task_engine = eng
        return self._task_engine

    def _has_enabled_tasks(self) -> bool:
        if self._task_engine is not None:
            return any(t.get("enabled", True) for t in self._task_engine.list_tasks())
        raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_tasks")
        return isinstance(raw, list) and any(
            isinstance(t, Mapping) and t.get("enabled", True) for t in raw
        )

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
                home_memory=self.home_memory,
                action_ledger=self.action_ledger,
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
            or self._has_enabled_tasks()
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
    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("AI background task failed: %s", type(exc).__name__)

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
        task.add_done_callback(self._on_task_done)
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
        opts_map = getattr(self.rt.entry, "options", None) or {}
        raw_rules = opts_map.get("ai_rules")
        stored = fast_copy(raw_rules) if raw_rules else list(DEFAULT_OPTIONS["ai_rules"])
        if stored:
            if stored != self.book.to_store():
                self.book.load(stored)
        elif self._book is not None and self._book.rules:
            self._book.load([])
        if self._home_memory is not None:
            raw_mem = opts_map.get("ai_memory")
            mem_list = fast_copy(raw_mem) if isinstance(raw_mem, list) else []
            if mem_list != self._home_memory.to_store():
                self._home_memory.load_entries(mem_list)
        if self._task_engine is not None:
            raw_tasks = opts_map.get("ai_tasks")
            task_list = fast_copy(raw_tasks) if isinstance(raw_tasks, list) else []
            if task_list != self._task_engine.to_store():
                self._task_engine.load_tasks(task_list)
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
        has_tasks = self._has_enabled_tasks()
        if not watch and not st_on and not has_tasks:
            return
        if watch:
            cur = self.hub.cached(pv.key)
            value = cur.value if cur is not None else pv.value
            eng.on_prop(did, pv.key.siid, pv.key.piid, value)
        if has_tasks:
            watch_dids, watch_keys = self.task_engine.watched_scope()
            if did in watch_dids:
                self._eval_household_tasks(
                    f"prop:{did}:{pv.key.siid}.{pv.key.piid}",
                    watch_keys=watch_keys,
                    changed_did=did,
                    changed_siid=pv.key.siid,
                    changed_piid=pv.key.piid,
                )
        if st_on:
            st.note_event()

    def _eval_household_tasks(
        self,
        trigger_event_id: str,
        *,
        watch_keys: frozenset[tuple[str, str]] | None = None,
        changed_did: str | None = None,
        changed_siid: int | None = None,
        changed_piid: int | None = None,
    ) -> None:
        keys = watch_keys if watch_keys is not None else self.task_engine.watched_scope()[1]
        if not keys:
            return
        cat = self.catalog()
        now_s = time.monotonic()
        if (
            changed_did
            and changed_siid is not None
            and changed_piid is not None
            and self._action_ledger is not None
        ):
            ch_hit = cat.resolve(changed_did)
            if ch_hit is not None:
                _al, ch_dev = ch_hit
                for p in ch_dev.props:
                    if p.siid == changed_siid and p.piid == changed_piid:
                        if self._action_ledger.is_recent_echo(
                            ch_dev.did, p.id, now_s, echo_s=self.task_engine.echo_s
                        ):
                            return
                        break
        state: dict[tuple[str, str], Any] = {}
        for d_id, prop_id in keys:
            hit = cat.resolve(d_id)
            if hit is None:
                continue
            _alias, dev = hit
            prop = dev.prop(prop_id)
            if prop is None:
                continue
            val = self._read(dev.did, prop.siid, prop.piid)
            if val is not None:
                state[(dev.did, prop.id)] = val
        fired = self.task_engine.evaluate(
            state, trigger_event_id=trigger_event_id, now_s=now_s
        )
        if fired:
            self._spawn(self._run_fired_tasks(fired))

    async def _run_fired_tasks(self, fired: list[dict[str, Any]]) -> None:
        from unihome.ai.plan import StepError, check_step

        cat = self.catalog()
        now_s = time.monotonic()
        for item in fired:
            tid = str(item.get("task_id") or "")
            rid = str(item.get("rule_id") or "")
            ev_id = str(item.get("trigger_event_id") or "")
            steps = []
            for raw_act in item.get("actions") or ():
                try:
                    step = check_step(raw_act, cat)
                except StepError:
                    continue
                if step.needs_confirm:
                    continue
                steps.append(step)
            if not steps:
                continue
            acquired: list[str] = []
            owner = f"task:{tid}:{rid}"
            for step in steps:
                if self.task_engine.try_acquire_device_slot(step.did, owner, now_s, 10.0):
                    acquired.append(step.did)
            if len(acquired) < len(steps):
                for d_id in acquired:
                    self.task_engine.release_device_slot(d_id, owner)
                continue
            try:
                res = await self.executor.run(
                    steps,
                    source=f"task:{tid}",
                    reason=f"{tid}/{rid} ({ev_id})"[:120],
                )
                done_ts = time.monotonic()
                for row in res.done:
                    self.action_ledger.record(
                        task_id=tid,
                        rule_id=rid,
                        trigger_event_id=ev_id,
                        device=str(row.get("did") or ""),
                        target=str(row.get("target") or ""),
                        value=row.get("value"),
                        source=f"task:{tid}",
                        ts_s=done_ts,
                        status="ok",
                    )
            finally:
                for d_id in acquired:
                    self.task_engine.release_device_slot(d_id, owner)
    def _read(self, did: str, siid: int, piid: int) -> Any:
        pv = self.hub.cached(PropKey(did, siid, piid))
        return pv.value if pv is not None and pv.code == 0 else None
    def _on_audit(self, row: dict[str, Any]) -> None:
        src = str(row.get("source") or "")
        if (
            row.get("ok")
            and src
            and not src.startswith("task:")
            and src != "undo"
            and (self._action_ledger is not None or self._has_enabled_tasks())
        ):
            val = row.get("value") if row.get("after") is None else row.get("after")
            self.action_ledger.record(
                task_id="",
                rule_id=f"src:{src}",
                trigger_event_id="",
                device=str(row.get("did") or ""),
                target=str(row.get("target") or ""),
                value=val,
                source=src,
                status="ok",
            )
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

    async def command(
        self,
        text: str,
        *,
        lang: str | None,
        source: str,
        dry_run: bool = False,
        conversation_id: str | None = None,
        context_note: str = "",
    ) -> dict[str, Any]:
        if not self.enabled:
            zh = str(lang or "").lower().startswith("zh")
            return {
                "plan_id": None, "plan": None, "done": [], "skipped": [],
                "pending_confirm": [], "batch": None, "error": "ai_disabled", "fast": False,
                "answer": "AI 控制未开启。" if zh else "AI control is off.",
            }
        from unihome.ai.agent_core import extract_forget_command, extract_memory_command
        from .voice import SPEAK_SOURCES

        if source != "steward":
            mem_cmd = extract_memory_command(text)
            if mem_cmd is not None:
                kind, scope, body = mem_cmd
                entry = self.upsert_memory(kind=kind, scope=scope, text=body)
                zh = str(lang or self._lang()).lower().startswith("zh")
                ans = f"已记住：{body}" if zh else f"Remembered: {body}"
                if not dry_run and source in SPEAK_SOURCES:
                    self.voice.spawn_answer(ans, lang)
                return {
                    "plan_id": None, "plan": None, "done": [], "skipped": [],
                    "pending_confirm": [], "batch": None, "error": None, "fast": True,
                    "memory_saved": entry, "answer": ans,
                }
            forget_q = extract_forget_command(text)
            if forget_q is not None:
                zh = str(lang or self._lang()).lower().startswith("zh")
                hits = self.home_memory.query(forget_q, top_k=1)
                deleted_entry = None
                if hits and float(hits[0].get("score", 0.0)) >= 0.15:
                    cand = hits[0]["entry"]
                    if self.delete_memory(str(cand["id"])):
                        deleted_entry = cand
                if deleted_entry is not None:
                    ans = f"已忘记：{deleted_entry['text']}" if zh else f"Forgot: {deleted_entry['text']}"
                else:
                    ans = f"未找到相关记忆：{forget_q}" if zh else f"No matching memory found: {forget_q}"
                if not dry_run and source in SPEAK_SOURCES:
                    self.voice.spawn_answer(ans, lang)
                return {
                    "plan_id": None, "plan": None, "done": [], "skipped": [],
                    "pending_confirm": [], "batch": None, "error": None, "fast": True,
                    "memory_deleted": deleted_entry, "answer": ans,
                }

        fast = self.service.try_fast(text, source=source)
        if fast is None:
            await self.ensure_ready()          # a simple command needs no endpoint lookup
        out = await self.service.command(
            text,
            lang=lang,
            source=source,
            dry_run=dry_run,
            conversation_id=conversation_id,
            context_note=context_note,
            fast=fast,
        )
        if not dry_run and out.get("plan_id") and out.get("pending_confirm"):
            await self._apply_ai_direct(out, lang=lang, source=source)
        if out.get("done"):
            self._cat_dirty = True
        if not dry_run and source in SPEAK_SOURCES:
            self.voice.spawn_answer(str(out.get("answer") or ""), lang)
        return out
    async def _apply_ai_direct(self, out: dict[str, Any], *, lang: str | None, source: str) -> None:
        if not self._features().get("ai_direct_label", False):
            return
        plan_id = out.get("plan_id")
        pending = self.service._pending.get(plan_id) if isinstance(plan_id, str) else None
        if pending is None or not pending.steps:
            return
        from unihome.ai.catalog import RISK_LOCK
        from unihome.ai.client import strip_emoji
        from unihome.ai.plan import _lock_safe
        from unihome.ai.service import compose_answer

        reg_lookups = getattr(self.rt, "_reg_lookups", None)
        dev_reg = reg_lookups()[0] if callable(reg_lookups) else None
        if dev_reg is None:
            return
        direct_steps = []
        remaining_steps = []
        for step in pending.steps:
            is_direct = self._device_has_ai_direct_label(step.did, _dev_reg=dev_reg)
            if is_direct and step.risk == RISK_LOCK and not _lock_safe(
                None, step.kind, step.target, step.shown, step.args  # type: ignore[arg-type]
            ):
                is_direct = False
            if is_direct:
                # Keep step.risk intact so audit logs and undo lock protections remain enforced.
                direct_steps.append(dataclasses.replace(step, needs_confirm=False))
            else:
                remaining_steps.append(step)
        if not direct_steps:
            return
        if remaining_steps:
            pending.steps = remaining_steps
            out["pending_confirm"] = [s.to_dict() for s in remaining_steps]
        else:
            self.service._pending.pop(plan_id, None)
            out["plan_id"] = None
            out["pending_confirm"] = []
        res = await self.executor.run(
            direct_steps,
            source=source,
            reason=pending.reason,
            cooldown=not out.get("fast"),
        )
        out["done"] = [*out.get("done", ()), *res.done]
        out["skipped"] = [*out.get("skipped", ()), *res.skipped]
        if out.get("batch") is None:
            out["batch"] = res.batch
        rejected = len((out.get("plan") or {}).get("rejected") or ())
        reply = str((out.get("plan") or {}).get("reply") or "")
        ans = compose_answer(
            lang,
            done=out["done"],
            pending=out["pending_confirm"],
            skipped=out["skipped"],
            reply=reply,
            rejected=rejected,
        )
        if self.service.strip_emoji and ans:
            ans = strip_emoji(ans)
        out["answer"] = ans
    async def compile_rule(self, text: str, lang: str | None) -> dict[str, Any]:
        from unihome.ai.rules import compile_rule

        await self.ensure_ready()
        rule = await compile_rule(self.service, text, lang)
        self._ensure_book_loaded().add(rule)
        self._save_rules()
        return rule
    def _ensure_book_loaded(self) -> RuleBook:
        if self._book is None:
            raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_rules")
            stored = fast_copy(raw) if raw else list(DEFAULT_OPTIONS["ai_rules"])
            if stored:
                self.book.load(stored)
        return self.book
    def approve_rule(self, rid: str) -> dict[str, Any]:
        r = self._ensure_book_loaded().approve(rid)
        self._save_rules()
        return r
    def disable_rule(self, rid: str) -> dict[str, Any]:
        r = self._ensure_book_loaded().disable(rid)
        self._save_rules()
        return r
    def delete_rule(self, rid: str) -> None:
        self._ensure_book_loaded().delete(rid)
        self._save_rules()
    def _save_rules(self) -> None:
        rules_store = self.book.to_store()
        if isinstance(getattr(self.rt, "applied_options", None), dict):
            self.rt.applied_options["ai_rules"] = fast_copy(rules_store)
        update_entry_options(self.hass, self.rt.entry, ai_rules=rules_store)
        self._sync_subscriptions()
        self._schedule_tick()
    def set_allowed_many(self, dids: list[str], allowed: bool) -> list[str]:
        target = set(dids)
        if not target:
            return list(self._allowed)
        if allowed and target <= self._allowed_set:
            return list(self._allowed)
        if not allowed and target.isdisjoint(self._allowed_set):
            return list(self._allowed)
        cur = [d for d in self._allowed if d not in target]
        if allowed:
            seen = set(cur)
            for d in dids:
                if d not in seen:
                    cur.append(d)
                    seen.add(d)
        self._update_ai_options(allowed=cur)
        self._sync_allowed()
        self._cat = None
        self._cat_dirty = True
        if self._book is not None:
            self._book.reindex()
        self._sync_subscriptions()
        return cur
    def set_allowed(self, did: str, allowed: bool) -> list[str]:
        return self.set_allowed_many([did], allowed)
    def stop_all(self) -> None:
        """The one switch: AI actions off (rules and steward included), persisted."""
        if self.cfg.get("actions_enabled", True) is False and (
            self._executor is None or not self._executor.enabled
        ):
            return
        self._update_ai_options(actions_enabled=False)
        if self._executor is not None:
            self._executor.enabled = False
    def rule_rows(self) -> list[dict[str, Any]]:
        """Return rule summary rows without instantiating RuleBook when AI is off."""
        if self._book is not None:
            return self._book.rows()
        raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_rules")
        return [dict(r) for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []
    def pending_rows(self) -> list[dict[str, Any]]:
        """Return pending confirm plans without instantiating AiService."""
        return self._service.pending() if self._service is not None else []
    def audit_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return audit log rows without instantiating Executor."""
        return self._executor.audit(limit) if self._executor is not None else []
    # ------------------------------------------------ phase 2a: memory, tasks, quick setup

    def _save_memory(self) -> None:
        mem_store = self.home_memory.to_store()
        if isinstance(getattr(self.rt, "applied_options", None), dict):
            self.rt.applied_options["ai_memory"] = fast_copy(mem_store)
        update_entry_options(self.hass, self.rt.entry, ai_memory=mem_store)

    def memory_rows(self) -> list[dict[str, Any]]:
        if self._home_memory is not None:
            return self._home_memory.list_entries()
        raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_memory")
        return [dict(r) for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []

    def upsert_memory(
        self,
        *,
        text: str,
        kind: str = "preference",
        scope: str = "global",
        tags: list[str] | tuple[str, ...] = (),
        weight: float = 1.0,
        entry_id: str | None = None,
    ) -> dict[str, Any]:
        entry = self.home_memory.upsert(
            kind=kind, scope=scope, text=text, tags=tags, weight=weight, entry_id=entry_id
        )
        self._save_memory()
        return entry

    def delete_memory(self, entry_id: str) -> bool:
        removed = self.home_memory.remove(entry_id)
        if removed:
            self._save_memory()
        return removed

    def _save_tasks(self) -> None:
        tasks_store = self.task_engine.to_store()
        if isinstance(getattr(self.rt, "applied_options", None), dict):
            self.rt.applied_options["ai_tasks"] = fast_copy(tasks_store)
        update_entry_options(self.hass, self.rt.entry, ai_tasks=tasks_store)
        self._sync_subscriptions()

    def task_rows(self) -> list[dict[str, Any]]:
        if self._task_engine is not None:
            return self._task_engine.list_tasks()
        raw = (getattr(self.rt.entry, "options", None) or {}).get("ai_tasks")
        return [dict(r) for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []

    def upsert_task(self, task: Mapping[str, Any]) -> dict[str, Any]:
        tid = str(task.get("id") or "").strip()
        if not tid or len(tid) > 64:
            raise ValueError("task id must be 1..64 characters")
        clean = {
            "id": tid,
            "name": str(task.get("name") or tid)[:80],
            "enabled": bool(task.get("enabled", True)),
            "rules": list(task.get("rules") or ()),
        }
        self.task_engine.upsert_task(clean)
        self._save_tasks()
        return clean

    def delete_task(self, task_id: str) -> bool:
        removed = self.task_engine.remove_task(task_id)
        if removed:
            self._save_tasks()
        return removed

    def ledger_rows(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._action_ledger.recent(limit) if self._action_ledger is not None else []

    def vision_gate_status(self) -> dict[str, Any]:
        return {
            "cameras": sorted(self._vision_gates),
            "count": len(self._vision_gates),
        }

    def vision_gate_reset(self, camera_id: str | None = None) -> dict[str, Any]:
        if camera_id:
            gate = self._vision_gates.pop(camera_id, None)
            if gate is not None:
                gate.reset()
        else:
            for gate in self._vision_gates.values():
                gate.reset()
            self._vision_gates.clear()
        return self.vision_gate_status()

    async def vision_gate_check(
        self,
        camera_id: str,
        *,
        luma: bytes | bytearray | None = None,
        width: int = 0,
        height: int = 0,
        ts_s: float | None = None,
    ) -> dict[str, Any]:
        """On-demand zero-idle motion gate & Smart Crop check for a camera."""
        from unihome.ai.agent_core import VisionMotionGate

        cid = str(camera_id or "").strip()
        if not cid or len(cid) > 128:
            raise ValueError("camera_id must be 1..128 characters")
        if luma is None:
            from homeassistant.components.camera import async_get_image

            img = await async_get_image(self.hass, cid)
            raw_bytes = getattr(img, "content", None)
            if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
                raise ValueError("camera snapshot unavailable")
            try:
                import io
                from PIL import Image
            except Exception as exc:
                raise ValueError("Pillow is required to decode camera snapshots") from exc
            w = max(16, min(320, int(width or 160)))
            h = max(16, min(240, int(height or 120)))
            with Image.open(io.BytesIO(raw_bytes)) as im:
                luma = im.convert("L").resize((w, h)).tobytes()
            width, height = w, h
        gate = self._vision_gates.get(cid)
        if gate is None:
            if len(self._vision_gates) >= 16:
                self._vision_gates.pop(next(iter(self._vision_gates)))
            gate = VisionMotionGate()
            self._vision_gates[cid] = gate
        dec = gate.push_frame(luma, int(width), int(height), ts_s=ts_s)
        return {
            "camera_id": cid,
            "triggered": dec.triggered,
            "reason": dec.reason,
            "motion_score": dec.motion_score,
            "changed_pixels": dec.changed_pixels,
            "total_pixels": dec.total_pixels,
            "active_tiles": dec.active_tiles,
            "crop": dec.crop.to_dict() if dec.crop is not None else None,
        }

    def allow_safe_devices(self) -> dict[str, Any]:
        """Auto-authorize all non-risky, non-protected devices with specs in one click."""
        from unihome.ai.steward import is_steward_protected_name

        safe_dids: list[str] = []
        skipped_risky: list[str] = []
        for dev in self.devices():
            did = str(dev["did"])
            if not dev.get("has_spec"):
                continue
            if dev.get("risk") is not None or is_steward_protected_name(str(dev.get("name") or "")):
                skipped_risky.append(did)
                continue
            safe_dids.append(did)
        before = set(self._allowed)
        updated = self.set_allowed_many(safe_dids, True) if safe_dids else list(self._allowed)
        added = [d for d in safe_dids if d not in before]
        return {
            "allowed": updated,
            "added": added,
            "skipped_risky": skipped_risky,
        }

    async def quick_setup(
        self,
        *,
        enabled: bool = True,
        preset: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        protocol: str | None = None,
        auto_allow_safe: bool = True,
        steward: bool | None = None,
        sync_gemini: bool = True,
    ) -> dict[str, Any]:
        """One-step minimal AI configuration unifying AiManager, safe devices, and Gemini Home."""
        from unihome.ai.presets import preset_payload, resolve_protocol

        updates: dict[str, Any] = {"enabled": bool(enabled), "actions_enabled": True}
        if preset:
            hit = next((x for x in preset_payload() if x.get("id") == preset), None)
            if hit is not None:
                if base_url is None and hit.get("base_url"):
                    base_url = str(hit["base_url"])
                if model is None and (hit.get("default_model") or hit.get("model")):
                    model = str(hit.get("default_model") or hit.get("model"))
                if protocol is None and hit.get("protocol"):
                    protocol = str(hit["protocol"])
        if base_url is not None:
            updates["base_url"] = str(base_url).strip()
        if api_key is not None and str(api_key).strip():
            updates["api_key"] = str(api_key).strip()
        if model is not None:
            updates["model"] = str(model).strip()
        if protocol is not None:
            updates["protocol"] = str(protocol).strip().lower()
        if steward is not None:
            updates["steward"] = bool(steward)

        self._update_ai_options(**updates)
        self.apply_options()

        safe_res: dict[str, Any] | None = None
        if auto_allow_safe and self.enabled:
            safe_res = self.allow_safe_devices()

        gemini_synced = False
        if sync_gemini:
            sc = getattr(self.rt, "smartcore", None)
            gem = getattr(sc, "gemini", None) if sc is not None else None
            if gem is not None and hasattr(gem, "async_save_config"):
                eff_base, eff_model = self.endpoint()
                eff_proto = resolve_protocol(str(self.cfg.get("protocol") or "auto"), eff_base)
                gem_patch: dict[str, Any] = {
                    "enabled": bool(self.enabled),
                    "protocol": eff_proto if eff_proto in ("auto", "gemini", "openai") else "auto",
                }
                if eff_base:
                    gem_patch["base_url"] = eff_base
                if eff_model:
                    gem_patch["model"] = eff_model
                if self.cfg.get("api_key"):
                    gem_patch["api_key"] = str(self.cfg["api_key"])
                try:
                    await gem.async_save_config(gem_patch)
                    gemini_synced = True
                except Exception:
                    _LOG.debug("Quick setup Gemini Home sync skipped", exc_info=True)

        return {
            "status": self.status(),
            "safe_allow": safe_res,
            "gemini_synced": gemini_synced,
        }

    # ------------------------------------------------------------ payload

    def status(self) -> dict[str, Any]:
        base, model = self.endpoint()
        actions_on = self._executor.enabled if self._executor is not None else (
            self.enabled and bool(self.cfg.get("actions_enabled", True))
        )
        if self._steward is not None:
            steward_st = self._steward.status()
        else:
            from unihome.ai.steward import STEWARD_PROMPT

            steward_st = {
                "enabled": self.enabled and bool(self.cfg.get("steward")),
                "interval_s": max(300, int(self.cfg.get("steward_interval_s") or 900)),
                "last": None,
                "prompt": STEWARD_PROMPT,
            }
        from unihome.ai.presets import preset_payload, resolve_protocol

        proto = resolve_protocol(str(self.cfg.get("protocol") or "auto"), base)
        return {
            "enabled": self.enabled,
            "actions_enabled": actions_on,
            "endpoint": base, "model": model, "protocol": proto,
            "presets": preset_payload(),
            "detected": bool(self.detected) and not self.cfg.get("base_url"),
            "key_set": bool(self.cfg.get("api_key")),
            "allowed": self.allowed,
            "steward": steward_st,
            "rules": len(self.rule_rows()),
            "memory_count": len(self.memory_rows()),
            "task_count": len(self.task_rows()),
            "ledger_count": len(self._action_ledger) if self._action_ledger is not None else 0,
            "pending": len(self._service.pending()) if self._service is not None else 0,
            "privacy": dict(PRIVACY),
        }
    def devices(self) -> list[dict[str, Any]]:
        devs = self.hub.devices
        if not devs:
            return []
        from unihome.ai.catalog import _slug, risk_of

        allowed = self._allowed_set
        spec_for = self.hub.spec_for
        cache = self._risk_cache
        dev_reg, area_reg = self.rt._reg_lookups()
        name_and_room = self.rt._reg_name_and_room
        out = []
        for did, info in devs.items():
            reg_name, _room = name_and_room(did, info, _dev_reg=dev_reg, _area_reg=area_reg)
            display_name = reg_name or info.name or info.model or did
            spec = spec_for(did)
            risk = None
            if spec is not None:
                cached = cache.get(did)
                if cached is not None and cached[0] is spec and cached[1] == display_name:
                    risk = cached[2]
                else:
                    risk = risk_of(
                        _slug(spec.urn.name),
                        (svc.name for svc in spec.services.values()),
                        display_name,
                    )
                    cache[did] = (spec, display_name, risk)
            out.append({
                "did": did,
                "name": display_name,
                "allowed": did in allowed,
                "risk": risk,
                "has_spec": spec is not None,
            })
        return out


def attach(hass: HomeAssistant, rt: Any) -> AiManager:
    mgr = AiManager(hass, rt)
    rt.ai = mgr
    mgr.start()
    return mgr


__all__ = ["PRIVACY", "AiError", "AiManager", "RuleError", "ai_options", "attach"]
