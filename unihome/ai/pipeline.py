"""Settings for the "UniHome AI" Assist voice pipeline. No Home Assistant imports.

The pipeline answers in Chinese through the UniHome AI conversation agent, asks Home Assistant to
try its own local intents first (``prefer_local_intents``: "turn on the lamp" never waits for the
AI), and keeps the user's current speech-to-text and text-to-speech. The user's default
pipeline is never changed. Running it again updates the same pipeline (no duplicates).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PIPELINE_NAME = "UniHome AI"
DEFAULT_LANGUAGE = "zh-CN"
_ENGINE_KEYS = ("stt_engine", "stt_language", "tts_engine", "tts_language", "tts_voice")

W_NO_STT = "no_stt"
W_NO_TTS = "no_tts"
W_STT_LANG = "stt_language_not_zh"
W_TTS_LANG = "tts_language_not_zh"


def _zh(v: Any) -> bool:
    return isinstance(v, str) and v.lower().startswith("zh")


def _pick_source(pipes: list[Mapping[str, Any]], preferred: str | None, agent_id: str
                 ) -> Mapping[str, Any] | None:
    """The pipeline whose speech engines we copy: a Chinese one first, then the preferred one."""
    usable = [p for p in pipes if p.get("conversation_engine") != agent_id
              and p.get("name") != PIPELINE_NAME and p.get("stt_engine") and p.get("tts_engine")]
    for p in usable:
        if _zh(p.get("language")) and _zh(p.get("stt_language")) and _zh(p.get("tts_language")):
            return p
    for p in usable:
        if _zh(p.get("language")):
            return p
    for p in usable:
        if p.get("id") == preferred:
            return p
    return usable[0] if usable else None


def plan_pipeline(
    pipes: list[Mapping[str, Any]],
    *,
    agent_id: str,
    preferred: str | None = None,
    ha_language: str | None = None,
    stt_entity: str | None = None,
    tts_entity: str | None = None,
    tts_voice: str | None = None,
) -> dict[str, Any]:
    """What to do: ``{"action": "create"|"update", "id", "settings", "warnings", "source"}``.

    ``pipes`` are the existing pipelines as plain dicts (with ``id``).
    """
    if not isinstance(agent_id, str) or not agent_id.startswith("conversation."):
        raise ValueError("agent_id must be a conversation entity id")
    src = _pick_source(pipes, preferred, agent_id)
    lang = next((v for v in (src.get("language") if src else None, ha_language) if _zh(v)),
                DEFAULT_LANGUAGE)
    conv_lang = src.get("conversation_language") if src and _zh(src.get("conversation_language")) else lang
    settings: dict[str, Any] = {
        "name": PIPELINE_NAME, "language": lang, "conversation_engine": agent_id,
        "conversation_language": conv_lang, "wake_word_entity": None, "wake_word_id": None,
        "prefer_local_intents": True,
        **{k: (src.get(k) if src else None) for k in _ENGINE_KEYS},
    }
    if not settings["stt_engine"] and isinstance(stt_entity, str) and stt_entity.startswith("stt."):
        settings["stt_engine"] = stt_entity
        settings["stt_language"] = lang
    if not settings["tts_engine"] and isinstance(tts_entity, str) and tts_entity.startswith("tts."):
        settings["tts_engine"] = tts_entity
        settings["tts_language"] = lang
        if tts_voice:
            settings["tts_voice"] = tts_voice
    warnings: list[str] = []
    if not settings["stt_engine"]:
        warnings.append(W_NO_STT)
    elif not _zh(settings["stt_language"]):
        warnings.append(W_STT_LANG)
    if not settings["tts_engine"]:
        warnings.append(W_NO_TTS)
    elif not _zh(settings["tts_language"]):
        warnings.append(W_TTS_LANG)
    mine = next((p for p in pipes if p.get("conversation_engine") == agent_id
                 or p.get("name") == PIPELINE_NAME), None)
    out: dict[str, Any] = {"action": "create", "id": None, "settings": settings,
                           "warnings": warnings,
                           "source": str(src.get("name") or "") if src else ""}
    if mine is not None:
        # same pipeline again: only the parts that make it a UniHome AI pipeline, and any
        # speech engine it lacks; whatever the user tuned (voice, languages) stays
        upd: dict[str, Any] = {"conversation_engine": agent_id, "prefer_local_intents": True}
        for k in _ENGINE_KEYS:
            if not mine.get(k) and settings.get(k):
                upd[k] = settings[k]
        out.update(action="update", id=mine.get("id"), settings=upd)
    return out


def describe(pipes: list[Mapping[str, Any]], agent_id: str | None) -> dict[str, Any]:
    """Status for the AI page: is the pipeline there, and does it prefer local intents."""
    mine = next((p for p in pipes if agent_id and p.get("conversation_engine") == agent_id), None)
    return {"exists": mine is not None, "id": mine.get("id") if mine else None,
            "prefer_local_intents": bool(mine.get("prefer_local_intents")) if mine else False,
            "name": str(mine.get("name") or "") if mine else ""}


__all__ = ["DEFAULT_LANGUAGE", "PIPELINE_NAME", "W_NO_STT", "W_NO_TTS", "W_STT_LANG", "W_TTS_LANG",
           "describe", "plan_pipeline"]
