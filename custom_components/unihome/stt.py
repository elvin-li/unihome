"""Home Assistant Speech-to-Text (STT) entity for UniHome AI."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterable

from homeassistant.components import stt

from unihome.ai.speech import MAX_STT_BYTES

from .ai.entity_base import SUPPORTED_LANGUAGES, _UniHomeAiEntityMixin, make_setup_entry

_LOG = logging.getLogger(__name__)

_SUPPORTED_FORMATS: list[stt.AudioFormats] = [stt.AudioFormats.WAV, stt.AudioFormats.OGG]
_SUPPORTED_CODECS: list[stt.AudioCodecs] = [stt.AudioCodecs.PCM, stt.AudioCodecs.OPUS]
_SUPPORTED_BIT_RATES: list[stt.AudioBitRates] = [stt.AudioBitRates.BITRATE_16]
_SUPPORTED_SAMPLE_RATES: list[stt.AudioSampleRates] = [
    stt.AudioSampleRates.SAMPLERATE_8000,
    stt.AudioSampleRates.SAMPLERATE_16000,
    stt.AudioSampleRates.SAMPLERATE_22000,
    stt.AudioSampleRates.SAMPLERATE_44100,
    stt.AudioSampleRates.SAMPLERATE_48000,
]
_SUPPORTED_CHANNELS: list[stt.AudioChannels] = [
    stt.AudioChannels.CHANNEL_MONO,
    stt.AudioChannels.CHANNEL_STEREO,
]


class UniHomeSttEntity(_UniHomeAiEntityMixin, stt.SpeechToTextEntity):
    """OpenAI-compatible STT entity backed by :class:`unihome.ai.speech.SttClient`."""

    _attr_name = "UniHome STT"
    _unique_suffix = "_ai_stt"

    @property
    def supported_languages(self) -> list[str]:
        return SUPPORTED_LANGUAGES

    @property
    def supported_formats(self) -> list[stt.AudioFormats]:
        return _SUPPORTED_FORMATS

    @property
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        return _SUPPORTED_CODECS

    @property
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        return _SUPPORTED_BIT_RATES

    @property
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        return _SUPPORTED_SAMPLE_RATES

    @property
    def supported_channels(self) -> list[stt.AudioChannels]:
        return _SUPPORTED_CHANNELS

    async def async_process_audio_stream(
        self,
        metadata: stt.SpeechMetadata,
        stream: AsyncIterable[bytes],
    ) -> stt.SpeechResult:
        ai = self._ai()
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
            text = await ai.transcribe_audio(buf, sample_rate=sr, channels=ch, language=lang)
        except Exception as e:
            _LOG.debug("UniHome STT request failed: %s", type(e).__name__)
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        if not text:
            return stt.SpeechResult(None, stt.SpeechResultState.ERROR)
        return stt.SpeechResult(text, stt.SpeechResultState.SUCCESS)


async_setup_entry = make_setup_entry(UniHomeSttEntity)
