"""Home Assistant Text-to-Speech (TTS) entity for UniHome AI."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components import tts
from homeassistant.core import HomeAssistant

from unihome.ai.presets import voices_for_endpoint
from unihome.ai.speech import SUPPORTED_LANGUAGES as _SUPPORTED_LANGUAGES

from .const import DOMAIN

_LOG = logging.getLogger(__name__)
_ATTR_VOICE = getattr(tts, "ATTR_VOICE", "voice")

SUPPORTED_LANGUAGES: list[str] = list(_SUPPORTED_LANGUAGES)


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
    async_add_entities([UniHomeTtsEntity(entry)])


class UniHomeTtsEntity(tts.TextToSpeechEntity):
    """OpenAI-compatible TTS entity backed by :class:`unihome.ai.speech.TtsClient`."""

    _attr_has_entity_name = False
    _attr_name = "UniHome TTS"
    _attr_should_poll = False

    def __init__(self, entry: Any) -> None:
        self._entry = entry
        self._attr_unique_id = f"{getattr(entry, 'entry_id', DOMAIN)}_ai_tts"

    def _ai(self) -> Any:
        rt = getattr(self._entry, "runtime_data", None)
        return getattr(rt, "ai", None) if rt is not None else None

    @property
    def default_language(self) -> str:
        return "zh-CN"

    @property
    def supported_languages(self) -> list[str]:
        return SUPPORTED_LANGUAGES

    @property
    def supported_options(self) -> list[str]:
        return [_ATTR_VOICE]

    @property
    def default_options(self) -> dict[str, Any]:
        ai = self._ai()
        voice = ai.tts_cfg.voice if ai is not None else ""
        return {_ATTR_VOICE: voice} if voice else {}

    async def async_get_supported_voices(self, language: str) -> list[tts.Voice] | None:
        ai = self._ai()
        base = ""
        model = ""
        cur_voice = ""
        if ai is not None:
            base = ai.tts_cfg.base_url or ai.endpoint()[0]
            model = ai.tts_cfg.model
            cur_voice = ai.tts_cfg.voice
        items = list(voices_for_endpoint(base, model))
        out: list[tts.Voice] = []
        seen: set[str] = set()
        if cur_voice and cur_voice not in {vid for vid, _lab in items}:
            seen.add(cur_voice)
            out.append(tts.Voice(cur_voice, cur_voice))
        for vid, label in items:
            if vid not in seen:
                seen.add(vid)
                out.append(tts.Voice(vid, label))
        return out

    async def async_get_tts_audio(
        self,
        message: str,
        language: str,
        options: dict[str, Any],
    ) -> tts.TtsAudioType:
        ai = self._ai()
        if ai is None or not ai.enabled or not ai.tts_cfg.enabled:
            return None, None
        voice = (options or {}).get(_ATTR_VOICE)
        try:
            return await ai.synthesize_speech(message, voice=voice, language=language)
        except Exception as e:
            _LOG.debug("UniHome TTS request failed: %s", type(e).__name__)
            return None, None
