"""Stand-in for homeassistant.components.tts (entity + Voice type)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components._base import Entity

ATTR_VOICE = "voice"
TtsAudioType = tuple[str | None, bytes | None]


@dataclass
class Voice:
    voice_id: str
    name: str


class TextToSpeechEntity(Entity):
    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> TtsAudioType:
        raise NotImplementedError
