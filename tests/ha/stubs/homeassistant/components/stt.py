"""Stand-in for homeassistant.components.stt (entity + metadata/result types)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

from homeassistant.components._base import Entity, StrEnum


class AudioFormats(StrEnum):
    WAV = "wav"
    OGG = "ogg"


class AudioCodecs(StrEnum):
    PCM = "pcm"
    OPUS = "opus"


class AudioBitRates(IntEnum):
    BITRATE_8 = 8
    BITRATE_16 = 16
    BITRATE_24 = 24
    BITRATE_32 = 32


class AudioSampleRates(IntEnum):
    SAMPLERATE_8000 = 8000
    SAMPLERATE_11000 = 11000
    SAMPLERATE_16000 = 16000
    SAMPLERATE_18900 = 18900
    SAMPLERATE_22000 = 22000
    SAMPLERATE_32000 = 32000
    SAMPLERATE_37800 = 37800
    SAMPLERATE_44100 = 44100
    SAMPLERATE_48000 = 48000


class AudioChannels(IntEnum):
    CHANNEL_MONO = 1
    CHANNEL_STEREO = 2


class SpeechResultState(Enum):
    SUCCESS = "success"
    ERROR = "error"


@dataclass
class SpeechMetadata:
    language: str
    format: AudioFormats = AudioFormats.WAV
    codec: AudioCodecs = AudioCodecs.PCM
    bit_rate: AudioBitRates = AudioBitRates.BITRATE_16
    sample_rate: AudioSampleRates = AudioSampleRates.SAMPLERATE_16000
    channel: AudioChannels = AudioChannels.CHANNEL_MONO


@dataclass
class SpeechResult:
    text: str | None
    result: SpeechResultState


class SpeechToTextEntity(Entity):
    async def async_process_audio_stream(self, metadata: SpeechMetadata, stream: Any) -> SpeechResult:
        raise NotImplementedError
