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
import datetime as dt
import logging
import time
from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from unihome.ai.catalog import Catalog, build_catalog, device_from_spec
from unihome.ai.client import (
    DETECT_CANDIDATES,
    AiConfigError,
    AiError,
    ChatClient,
    detect_endpoint,
)
from unihome.ai.executor import Executor
from unihome.ai.rules import RuleBook, RuleEngine, RuleError, compile_rule
from unihome.ai.service import AiService
from unihome.ai.steward import Steward
from unihome.ai.voice import alert_text
from unihome.core import bus as topics
from unihome.core.types import PropKey, PropValue

from ._util import update_entry_options
from .ai_pipeline import AiPipeline
from .ai_voice import SPEAK_SOURCES, AiVoice
from .const import DOMAIN, merged_options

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
    raw = merged_options(dict(options or {})).get("ai")
    return dict(raw) if isinstance(raw, Mapping) else {}


def _now_local() -> dt.datetime:
    try:
        from homeassistant.util import dt as dt_util

        return dt_util.now()
    except Exception:
        return dt.datetime.now()


class AiManager:
    def __init__(self, hass: HomeAssistant, rt: Any) -> None:
        self.hass = hass
        self.rt = rt
        self.hub = rt.hub
        self.cfg: dict[str, Any] = ai_options(rt.entry.options)
        self.detected: dict[str, Any] | None = None
        self._detect_lock = asyncio.Lock()
        self._client: ChatClient | None = None
        self._client_key: tuple | None = None
        self._cat: Catalog | None = None
        self._cat_at = 0.0
        self.executor = Executor(self.hub)
        self.service = AiService(client=self.client, catalog=self.catalog, executor=self.executor)
        self.engine = RuleEngine(self.executor, self.catalog, read=self._read,
                                 now_local=_now_local, spawn=self._spawn)
        self.book = RuleBook(self.engine, self.catalog, device_pending=self._device_pending)
        self.steward = Steward(self.service, lang=self._lang())
        self.voice = AiVoice(hass, self)
        self.pipeline = AiPipeline(hass, self)
        self.executor.listeners.append(self._on_audit)
        self._unsub: Any = None
        self._spec_unsub: Any = None
        self._tick_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._stopped = False
        self.agent_loaded = False          # conversation platform forwarded (only once AI is on)

    # ----------------------------------------------------------- lifecycle

    def start(self) -> None:
        self._unsub = self.rt.bus.subscribe(topics.PROP, self._on_prop)
        on_spec = getattr(self.hub, "on_spec", None)
        if callable(on_spec):
            self._spec_unsub = on_spec(self._on_spec_ready)
        self.apply_options()

    async def async_stop(self) -> None:
        self._stopped = True
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._spec_unsub is not None:
            self._spec_unsub()
            self._spec_unsub = None
        if self._tick_handle is not None:
            self._tick_handle.cancel()
            self._tick_handle = None
        self.engine.cancel()
        for t in tuple(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def _spawn(self, coro: Any) -> None:
        if self._stopped:
            coro.close()
            return
        task = self.hass.loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def apply_options(self) -> None:
        """Re-read the AI settings and stored rules (called on every options change)."""
        self.cfg = ai_options(self.rt.entry.options)
        self._cat = None
        self.executor.enabled = self.enabled and bool(self.cfg.get("actions_enabled", True))
        self.steward.lang = self._lang()
        self.steward.configure(enabled=self.enabled and bool(self.cfg.get("steward")),
                               interval_s=int(self.cfg.get("steward_interval_s") or 900))
        stored = merged_options(dict(self.rt.entry.options)).get("ai_rules") or []
        if stored != self.book.to_store():
            self.book.load(stored)
        self._schedule_tick()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled"))

    def _lang(self) -> str:
        return "zh" if str(getattr(self.rt, "language", "en")).lower().startswith("zh") else "en"

    def _needs_tick(self) -> bool:
        if not self.enabled or self._stopped:
            return False
        if self.steward.enabled:
            return True
        return any(r.get("status") == "enabled" and any(
            t.get("type") in ("time", "interval") for t in r.get("triggers") or ())
            for r in self.book.rules)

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
        try:
            self.engine.tick()
        except Exception:
            _LOG.exception("AI rule tick failed")
        if self.steward.due():
            self._spawn(self._steward_run())
        self._tick_handle = self.hass.loop.call_later(TICK_S, self._tick)

    def _device_pending(self, did: str) -> bool:
        return did in self.allowed and self.hub.spec_for(did) is None

    def _on_spec_ready(self, did: str, _spec: Any) -> None:
        if not self.enabled or did not in self.allowed:
            return
        self._cat = None
        self.book.reindex()
        self._schedule_tick()

    async def _steward_run(self) -> None:
        try:
            await self.ensure_ready()
            res = await self.steward.run_once()
            await self.voice.speak_alert(alert_text(res))
        except Exception as e:
            _LOG.debug("AI steward run failed: %s", type(e).__name__)   # not in the HA log

    # ------------------------------------------------------------- inputs

    def _on_prop(self, pv: Any) -> None:
        if not isinstance(pv, PropValue) or pv.code != 0 or not self.enabled:
            return
        did = pv.key.did
        if did not in self.allowed:
            return
        cur = self.hub.cached(pv.key)
        value = cur.value if cur is not None else pv.value
        self.engine.on_prop(did, pv.key.siid, pv.key.piid, value)
        self.steward.note_event()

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
        a = self.cfg.get("allowed")
        return [d for d in a if isinstance(d, str)] if isinstance(a, list) else []

    def catalog(self) -> Catalog:
        now = time.monotonic()
        if self._cat is not None and now - self._cat_at < CATALOG_TTL_S:
            return self._cat
        devices = []
        if self.enabled:
            dev_reg, area_reg = self.rt._reg_lookups()
            for did in self.allowed:
                info = self.hub.device(did)
                spec = self.hub.spec_for(did)
                if info is None or spec is None or did in getattr(self.rt, "excluded", ()):
                    continue
                name, room = self.rt._reg_name_and_room(did, info, _dev_reg=dev_reg,
                                                        _area_reg=area_reg)
                devices.append(device_from_spec(did, name, spec, room=room or "",
                                                state=self.hub.state(did)))
        self._cat = build_catalog(devices)
        self._cat_at = now
        return self._cat

    # ------------------------------------------------------------- client

    def _session(self) -> Any:
        s = self.hass.data.get(DOMAIN, {}).get(INJECT_SESSION)
        if s is not None:
            return s
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        return async_get_clientsession(self.hass)

    def endpoint(self) -> tuple[str, str]:
        base = str(self.cfg.get("base_url") or "") or str((self.detected or {}).get("base_url") or "")
        model = str(self.cfg.get("model") or "")
        if not model and self.detected and self.detected.get("models"):
            model = str(self.detected["models"][0])
        return base, model

    def client(self) -> ChatClient | None:
        if not self.enabled:
            return None
        base, model = self.endpoint()
        if not base:
            return None
        key = (base, model, str(self.cfg.get("api_key") or ""))
        if self._client is None or self._client_key != key:
            try:
                self._client = ChatClient(self._session(), base, api_key=key[2], model=model)
            except AiConfigError:
                return None
            self._client_key = key
        return self._client

    async def async_detect(self, *, force: bool = False) -> dict[str, Any] | None:
        """Browse loopback only for an OpenAI-compatible endpoint (never a LAN or cloud host)."""
        async with self._detect_lock:
            if self.detected is not None and not force:
                return self.detected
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

    # ------------------------------------------------------------ actions

    async def command(self, text: str, *, lang: str | None, source: str,
                      dry_run: bool = False) -> dict[str, Any]:
        if self.service.try_fast(text, source=source) is None:
            await self.ensure_ready()          # a simple command needs no endpoint lookup
        out = await self.service.command(text, lang=lang, source=source, dry_run=dry_run)
        if not dry_run and source in SPEAK_SOURCES:
            self.voice.spawn_answer(str(out.get("answer") or ""), lang)
        return out

    async def compile_rule(self, text: str, lang: str | None) -> dict[str, Any]:
        await self.ensure_ready()
        rule = await compile_rule(self.service, text, lang)
        self.book.add(rule)
        self._save_rules()
        return rule

    def approve_rule(self, rid: str) -> dict[str, Any]:
        r = self.book.approve(rid)
        self._save_rules()
        return r

    def disable_rule(self, rid: str) -> dict[str, Any]:
        r = self.book.disable(rid)
        self._save_rules()
        return r

    def delete_rule(self, rid: str) -> None:
        self.book.delete(rid)
        self._save_rules()

    def _save_rules(self) -> None:
        update_entry_options(self.hass, self.rt.entry, ai_rules=self.book.to_store())
        self._schedule_tick()

    def set_allowed(self, did: str, allowed: bool) -> list[str]:
        cur = [d for d in self.allowed if d != did]
        if allowed:
            cur.append(did)
        ai = {**ai_options(self.rt.entry.options), "allowed": cur}
        update_entry_options(self.hass, self.rt.entry, ai=ai)
        self.cfg["allowed"] = cur
        self._cat = None
        self.book.reindex()
        return cur

    def stop_all(self) -> None:
        """The one switch: AI actions off (rules and steward included), persisted."""
        ai = {**ai_options(self.rt.entry.options), "actions_enabled": False}
        update_entry_options(self.hass, self.rt.entry, ai=ai)
        self.cfg["actions_enabled"] = False
        self.executor.enabled = False

    # ------------------------------------------------------------ payload

    def status(self) -> dict[str, Any]:
        base, model = self.endpoint()
        return {
            "enabled": self.enabled,
            "actions_enabled": self.executor.enabled,
            "endpoint": base, "model": model,
            "detected": bool(self.detected) and not self.cfg.get("base_url"),
            "key_set": bool(self.cfg.get("api_key")),
            "allowed": self.allowed,
            "steward": self.steward.status(),
            "rules": len(self.book.rules),
            "pending": len(self.service.pending()),
            "privacy": dict(PRIVACY),
        }

    def devices(self) -> list[dict[str, Any]]:
        allowed = set(self.allowed)
        out = []
        for did, info in self.hub.devices.items():
            spec = self.hub.spec_for(did)
            risk = None
            if spec is not None:
                risk = device_from_spec(did, info.name or did, spec).risk
            out.append({"did": did, "name": info.name or info.model or did, "allowed": did in allowed,
                        "risk": risk, "has_spec": spec is not None})
        return out


def attach(hass: HomeAssistant, rt: Any) -> AiManager:
    mgr = AiManager(hass, rt)
    rt.ai = mgr
    mgr.start()
    return mgr


__all__ = ["AiError", "AiManager", "PRIVACY", "RuleError", "ai_options", "attach"]
