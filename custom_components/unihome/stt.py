"""Home Assistant Speech-to-Text (STT) entity for UniHome AI."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterable
from typing import Any

from homeassistant.components import stt
from homeassistant.core import HomeAssistant

from unihome.ai.speech import MAX_STT_BYTES

from .const import DOMAIN

_LOG = logging.getLogger(__name__)

SUPPORTED_LANGUAGES: list[str] = [
    "zh-CN", "zh-Hans", "zh-Hant", "en", "de", "es", "fr", "it", "ja", "nl", "pt", "ru", "tr",
]


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
    async_add_entities([UniHomeSttEntity(entry)])


class UniHomeSttEntity(stt.SpeechToTextEntity):
    """OpenAI-compatible STT entity backed by :class:`unihome.ai.speech.SttClient`."""

    _attr_has_entity_name = False
    _attr_name = "UniHome STT"
    _attr_should_poll = False

    def __init__(self, entry: Any) -> None:
        self._entry = entry
        self._attr_unique_id = f"{getattr(entry, 'entry_id', DOMAIN)}_ai_stt"

    @property
    def supported_languages(self) -> list[str]:
        return SUPPORTED_LANGUAGES

    @property
    def supported_formats(self) -> list[stt.AudioFormats]:
        return [stt.AudioFormats.WAV, stt.AudioFormats.OGG]

    @property
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        return [stt.AudioCodecs.PCM, stt.AudioCodecs.OPUS]

    @property
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        return [stt.AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        return [
            stt.AudioSampleRates.SAMPLERATE_8000,
            stt.AudioSampleRates.SAMPLERATE_16000,
            stt.AudioSampleRates.SAMPLERATE_22000,
            stt.AudioSampleRates.SAMPLERATE_44100,
            stt.AudioSampleRates.SAMPLERATE_48000,
        ]

    @property
    def supported_channels(self) -> list[stt.AudioChannels]:
        return [stt.AudioChannels.CHANNEL_MONO, stt.AudioChannels.CHANNEL_STEREO]

    async def async_process_audio_stream(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[bytes],
    ) -> stt.SpeechResult:
        rt = getattr(self._entry, "runtime_data", None)
        ai = getattr(rt, "ai", None) if rt is not None else None
        if ai is None or not ai.enabled or not ai.stt_cfg.enabled:
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        buf = bytearray()
        try:
            async for chunk in stream:
                if not chunk:
                    continue
                if len(buf) + len(chunk) > MAX_STT_BYTES:
                    _LOG.debug("UniHome STT stream exceeded size cap")
                    return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
                buf.extend(chunk)
        except Exception as e:
            _LOG.debug("UniHome STT stream read failed: %s", type(e).__name__)
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        if not buf:
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        try:
            sr = int(getattr(getattr(metadata, "sample_rate", 16000), "value", getattr(metadata, "sample_rate", 16000)))
            ch = int(getattr(getattr(metadata, "channel", 1), "value", getattr(metadata, "channel", 1)))
            lang = getattr(metadata, "language", None)
            text = await ai.transcribe_audio(bytes(buf), sample_rate=sr, channels=ch, language=lang)
        except Exception as e:
            _LOG.debug("UniHome STT request failed: %s", type(e).__name__)
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        if not text:
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)
