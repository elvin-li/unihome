"""One click: create the "UniHome AI" Assist voice pipeline.

Settings live in ``unihome/ai/pipeline.py``. Uses Home Assistant's ``assist_pipeline``
storage to list, create, and update pipelines (``async_update_pipeline``). The user's
preferred (default) pipeline stays untouched unless ``set_preferred=True``.
``hass.data["unihome"]["pipeline_api"]`` can replace the HA adapter for tests.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any

from unihome.ai.pipeline import describe, plan_pipeline

from ..const import DOMAIN

_LOG = logging.getLogger(__name__)
INJECT_PIPELINES = "pipeline_api"


class PipelineError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class HaPipelines:
    """The few assist_pipeline calls we need."""

    __slots__ = ("hass",)

    def __init__(self, hass: Any) -> None:
        self.hass = hass

    def _mod(self) -> Any:
        try:
            from homeassistant.components import assist_pipeline

            return assist_pipeline
        except Exception:
            raise PipelineError(
                "ai_assist_unavailable",
                "Assist is not available in this Home Assistant",
            ) from None

    def _store(self) -> Any:
        mod = self._mod()
        from homeassistant.components.assist_pipeline.pipeline import KEY_ASSIST_PIPELINE

        data = self.hass.data.get(KEY_ASSIST_PIPELINE) or self.hass.data.get(mod.DOMAIN)
        store = getattr(data, "pipeline_store", None)
        if store is None:
            raise PipelineError("ai_assist_unavailable", "Assist pipelines are not loaded")
        return store

    def pipelines(self) -> list[dict[str, Any]]:
        self._store()
        return [dict(p.to_json()) for p in self._mod().async_get_pipelines(self.hass)]

    def preferred(self) -> str | None:
        try:
            return str(self._store().async_get_preferred_item())
        except Exception:
            return None

    async def create(self, settings: dict[str, Any]) -> str:
        pipeline = await self._store().async_create_item(settings)
        return str(pipeline.id)

    async def update(self, pid: str, settings: dict[str, Any]) -> None:
        mod = self._mod()
        pipeline = next((p for p in mod.async_get_pipelines(self.hass) if p.id == pid), None)
        if pipeline is None:
            raise PipelineError("not_found", "the pipeline is gone")
        await mod.async_update_pipeline(self.hass, pipeline, **settings)

    async def set_preferred(self, pid: str) -> None:
        res = self._store().async_set_preferred_item(pid)
        if inspect.isawaitable(res):
            await res


class AiPipeline:
    """Manage creation and status reporting of the UniHome AI Assist pipeline."""

    __slots__ = ("hass", "mgr")

    def __init__(self, hass: Any, mgr: Any) -> None:
        self.hass = hass
        self.mgr = mgr

    def api(self) -> Any:
        return (self.hass.data.get(DOMAIN) or {}).get(INJECT_PIPELINES) or HaPipelines(self.hass)

    def _own_entity_id(self, domain: str, suffix: str) -> str | None:
        try:
            from homeassistant.helpers import entity_registry as er

            uid = f"{getattr(self.mgr.rt.entry, 'entry_id', DOMAIN)}{suffix}"
            return er.async_get(self.hass).async_get_entity_id(domain, DOMAIN, uid)
        except Exception:
            return None

    def agent_id(self) -> str | None:
        """Entity id of the UniHome AI conversation agent (it exists once AI is on)."""
        return self._own_entity_id("conversation", "_ai_agent")

    def status(self) -> dict[str, Any]:
        """Status for the page; never raises (Assist may be missing)."""
        agent = self.agent_id()
        out = {"agent": agent or "", "available": True, "exists": False, "id": None,
               "prefer_local_intents": False, "name": ""}
        try:
            out.update(describe(self.api().pipelines(), agent))
        except Exception as e:
            out["available"] = False
            _LOG.debug("assist pipelines unavailable: %s", type(e).__name__)
        return out

    async def create(self, *, set_preferred: bool = False) -> dict[str, Any]:
        agent = self.agent_id()
        if agent is None:
            raise PipelineError(
                "ai_agent_missing",
                "Turn on AI control first; the UniHome AI agent appears then",
            )
        api = self.api()
        try:
            pipes = list(api.pipelines())
            preferred = api.preferred()
        except PipelineError:
            raise
        except Exception:
            raise PipelineError(
                "ai_assist_unavailable",
                "Assist is not available in this Home Assistant",
            ) from None
        plan = plan_pipeline(
            pipes,
            agent_id=agent,
            preferred=preferred,
            ha_language=str(getattr(getattr(self.hass, "config", None), "language", "") or ""),
            stt_entity=self._own_entity_id("stt", "_ai_stt"),
            tts_entity=self._own_entity_id("tts", "_ai_tts"),
            tts_voice=self.mgr.tts_cfg.voice or None,
        )
        try:
            if plan["action"] == "update":
                await api.update(plan["id"], plan["settings"])
                pid = plan["id"]
            else:
                pid = await api.create(plan["settings"])
            if set_preferred and preferred != pid:
                set_pref = getattr(api, "set_preferred", None)
                if callable(set_pref):
                    res = set_pref(pid)
                    if inspect.isawaitable(res):
                        await res
        except PipelineError:
            raise
        except Exception as e:
            _LOG.debug("creating the voice pipeline failed: %s", type(e).__name__)
            raise PipelineError(
                "ai_pipeline_failed",
                f"Home Assistant refused the pipeline ({type(e).__name__})",
            ) from None
        return {
            "action": plan["action"],
            "id": pid,
            "name": plan["settings"].get("name", ""),
            "warnings": plan["warnings"],
            "source": plan["source"],
            "status": self.status(),
            "preferred": bool(set_preferred),
        }


__all__ = ["INJECT_PIPELINES", "AiPipeline", "HaPipelines", "PipelineError"]
