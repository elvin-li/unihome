"""Pure-core STT, TTS, and AI Task configuration and OpenAI-compatible HTTP clients.

No Home Assistant imports. Secrets are masked on serialization and never logged; transcripts,
prompts, TTS text, and audio bytes are never logged or persisted.
"""
from __future__ import annotations

import asyncio
import io
import json
import wave
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .catalog import clean_text
from .client import (
    AiAuthError,
    AiConfigError,
    AiError,
    AiHttpError,
    AiRateLimited,
    AiReplyError,
    AiTimeout,
    normalize_base_url,
    strip_emoji,
    strip_thinking,
)
from .presets import AI_PROTOCOLS, resolve_protocol

MASK = "***"
MAX_STT_BYTES = 10 * 1024 * 1024
MAX_TTS_CHARS = 2000
MAX_TTS_BYTES = 10 * 1024 * 1024
MAX_KEY_LEN = 256
DEFAULT_SPEECH_TIMEOUT = 30.0
TTS_FORMATS: tuple[str, ...] = ("mp3", "wav", "opus", "aac", "flac")
SUPPORTED_LANGUAGES: tuple[str, ...] = (
    "zh-CN", "zh-Hans", "zh-Hant", "en", "de", "es", "fr", "it", "ja", "nl", "pt", "ru", "tr",
)


class SpeechError(ValueError):
    """Bad STT, TTS, or AI Task settings."""


def _opt_url(v: Any, strict: bool, what: str) -> str:
    if v in (None, ""):
        return ""
    try:
        return normalize_base_url(v)
    except AiConfigError as e:
        if strict:
            raise SpeechError(f"{what}: {e}") from None
        return ""


def _opt_key(v: Any, prev: str, strict: bool, what: str) -> str:
    if v == MASK:
        return prev
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or len(v) > MAX_KEY_LEN or any(ord(c) < 32 for c in v):
        if strict:
            raise SpeechError(f"invalid {what} api_key")
        return ""
    return v.strip()


def _opt_str(v: Any, limit: int, strict: bool, what: str, *, allow_space: bool = False) -> str:
    if v in (None, ""):
        return ""
    if not isinstance(v, str):
        if strict:
            raise SpeechError(f"{what} must be text")
        return ""
    s = v.strip()
    if len(s) > limit or any(ord(c) < 32 for c in s) or (not allow_space and any(c.isspace() for c in s)):
        if strict:
            raise SpeechError(f"invalid {what}")
        return ""
    return s


def _bool_opt(raw: Mapping[str, Any], key: str, default: bool, strict: bool) -> bool:
    if key not in raw:
        return default
    v = raw[key]
    if isinstance(v, bool):
        return v
    if strict:
        raise SpeechError(f"{key} must be true or false")
    return default


@dataclass(slots=True)
class SttConfig:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    language: str = ""
    prompt: str = ""

    def to_store(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "language": self.language,
            "prompt": self.prompt,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": MASK if self.api_key else "",
            "key_set": bool(self.api_key),
            "model": self.model,
            "language": self.language,
            "prompt": self.prompt,
        }


@dataclass(slots=True)
class TtsConfig:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    voice: str = ""
    response_format: str = "mp3"
    speed: float = 1.0
    strip_emoji: bool = True

    def to_store(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "voice": self.voice,
            "response_format": self.response_format,
            "speed": self.speed,
            "strip_emoji": self.strip_emoji,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": MASK if self.api_key else "",
            "key_set": bool(self.api_key),
            "model": self.model,
            "voice": self.voice,
            "response_format": self.response_format,
            "speed": self.speed,
            "strip_emoji": self.strip_emoji,
        }


@dataclass(slots=True)
class TaskConfig:
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    protocol: str = "auto"
    model: str = ""
    temperature: float = 0.2
    max_tokens: int = 1024
    image_base_url: str = ""
    image_api_key: str = ""
    image_model: str = ""

    def to_store(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "protocol": self.protocol,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "image_base_url": self.image_base_url,
            "image_api_key": self.image_api_key,
            "image_model": self.image_model,
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "api_key": MASK if self.api_key else "",
            "key_set": bool(self.api_key),
            "protocol": self.protocol,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "image_base_url": self.image_base_url,
            "image_api_key": MASK if self.image_api_key else "",
            "image_key_set": bool(self.image_api_key),
            "image_model": self.image_model,
        }


def parse_stt(raw: Any, *, strict: bool = False, prev_key: str = "") -> SttConfig:
    cfg = SttConfig()
    if raw is None:
        return cfg
    if not isinstance(raw, Mapping):
        if strict:
            raise SpeechError("stt settings must be an object")
        return cfg
    known = {"enabled", "base_url", "api_key", "key_set", "model", "language", "prompt"}
    if strict and set(raw) - known:
        raise SpeechError(f"unknown stt settings {sorted(str(k)[:20] for k in set(raw) - known)}")
    cfg.enabled = _bool_opt(raw, "enabled", False, strict)
    cfg.base_url = _opt_url(raw.get("base_url", ""), strict, "stt base_url")
    cfg.api_key = _opt_key(raw.get("api_key", ""), prev_key, strict, "stt")
    cfg.model = _opt_str(raw.get("model", ""), 128, strict, "stt model")
    cfg.language = _opt_str(raw.get("language", ""), 16, strict, "stt language")
    cfg.prompt = clean_text(raw.get("prompt", ""), 200) if isinstance(raw.get("prompt"), str) else ""
    if strict and raw.get("prompt") not in (None, "") and not isinstance(raw.get("prompt"), str):
        raise SpeechError("stt prompt must be text")
    return cfg


def parse_tts(raw: Any, *, strict: bool = False, prev_key: str = "") -> TtsConfig:
    cfg = TtsConfig()
    if raw is None:
        return cfg
    if not isinstance(raw, Mapping):
        if strict:
            raise SpeechError("tts settings must be an object")
        return cfg
    known = {"enabled", "base_url", "api_key", "key_set", "model", "voice", "response_format", "speed", "strip_emoji"}
    if strict and set(raw) - known:
        raise SpeechError(f"unknown tts settings {sorted(str(k)[:20] for k in set(raw) - known)}")
    cfg.enabled = _bool_opt(raw, "enabled", False, strict)
    cfg.base_url = _opt_url(raw.get("base_url", ""), strict, "tts base_url")
    cfg.api_key = _opt_key(raw.get("api_key", ""), prev_key, strict, "tts")
    cfg.model = _opt_str(raw.get("model", ""), 128, strict, "tts model")
    cfg.voice = _opt_str(raw.get("voice", ""), 128, strict, "tts voice")
    fmt = raw.get("response_format", "mp3")
    if fmt in TTS_FORMATS:
        cfg.response_format = fmt
    elif strict:
        raise SpeechError(f"response_format must be one of {list(TTS_FORMATS)}")
    spd = raw.get("speed", 1.0)
    if not isinstance(spd, bool) and isinstance(spd, (int, float)) and 0.25 <= float(spd) <= 4.0:
        cfg.speed = round(float(spd), 2)
    elif strict:
        raise SpeechError("speed must be between 0.25 and 4.0")
    cfg.strip_emoji = _bool_opt(raw, "strip_emoji", True, strict)
    return cfg


def parse_task(raw: Any, *, strict: bool = False, prev_key: str = "", prev_image_key: str = "") -> TaskConfig:
    cfg = TaskConfig()
    if raw is None:
        return cfg
    if not isinstance(raw, Mapping):
        if strict:
            raise SpeechError("task settings must be an object")
        return cfg
    known = {
        "enabled", "base_url", "api_key", "key_set", "protocol", "model", "temperature",
        "max_tokens", "image_base_url", "image_api_key", "image_key_set", "image_model",
    }
    if strict and set(raw) - known:
        raise SpeechError(f"unknown task settings {sorted(str(k)[:20] for k in set(raw) - known)}")
    cfg.enabled = _bool_opt(raw, "enabled", False, strict)
    cfg.base_url = _opt_url(raw.get("base_url", ""), strict, "task base_url")
    cfg.api_key = _opt_key(raw.get("api_key", ""), prev_key, strict, "task")
    proto = str(raw.get("protocol", "auto") or "auto").strip().lower()
    if proto in AI_PROTOCOLS:
        cfg.protocol = proto
    elif strict:
        raise SpeechError(f"protocol must be one of {list(AI_PROTOCOLS)}")
    cfg.model = _opt_str(raw.get("model", ""), 128, strict, "task model")
    temp = raw.get("temperature", 0.2)
    if not isinstance(temp, bool) and isinstance(temp, (int, float)) and 0.0 <= float(temp) <= 2.0:
        cfg.temperature = round(float(temp), 2)
    elif strict:
        raise SpeechError("task temperature must be between 0.0 and 2.0")
    mtok = raw.get("max_tokens", 1024)
    if not isinstance(mtok, bool) and isinstance(mtok, int) and 0 <= mtok <= 32768:
        cfg.max_tokens = mtok
    elif strict:
        raise SpeechError("task max_tokens must be 0..32768")
    cfg.image_base_url = _opt_url(raw.get("image_base_url", ""), strict, "image_base_url")
    cfg.image_api_key = _opt_key(raw.get("image_api_key", ""), prev_image_key, strict, "image")
    cfg.image_model = _opt_str(raw.get("image_model", ""), 128, strict, "image_model")
    return cfg


def pcm_to_wav(
    data: bytes,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
) -> tuple[bytes, str, str]:
    """Return ``(payload, filename, content_type)``, wrapping raw PCM in WAV when needed."""
    if len(data) > MAX_STT_BYTES:
        raise AiReplyError("audio payload exceeds limit")
    if data[:4] == b"RIFF" and len(data) >= 12 and data[8:12] == b"WAVE":
        return data, "audio.wav", "audio/wav"
    if data[:4] == b"OggS":
        return data, "audio.ogg", "audio/ogg"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(max(1, min(2, int(channels))))
        wf.setsampwidth(max(1, min(4, int(sample_width))))
        wf.setframerate(max(8000, min(48000, int(sample_rate))))
        wf.writeframes(data)
    return buf.getvalue(), "audio.wav", "audio/wav"


def _openai_speech_base(base_url: str, fallback: str = "") -> str:
    raw = base_url or fallback
    norm = normalize_base_url(raw)
    if resolve_protocol("auto", norm) == "ollama":
        u = norm.rstrip("/")
        if u.endswith("/api/chat") or u.endswith("/api/tags"):
            u = u[: u.rfind("/api")]
        elif u.endswith("/api"):
            u = u[:-4]
        return f"{u}/v1" if not u.endswith("/v1") else u
    return norm


def _check_status(status: int) -> None:
    if status in (401, 403):
        raise AiAuthError(status, "AI service refused the API key")
    if status == 429:
        raise AiRateLimited(status, "AI service is rate limiting")
    if status >= 400:
        raise AiHttpError(status)


class SttClient:
    """OpenAI-compatible ``POST {base}/audio/transcriptions`` client."""

    __slots__ = ("_session", "base_url", "_key", "model", "language", "prompt", "timeout")

    def __init__(
        self,
        session: Any,
        base_url: str,
        *,
        api_key: str = "",
        model: str = "whisper-1",
        language: str = "",
        prompt: str = "",
        timeout: float = DEFAULT_SPEECH_TIMEOUT,
    ) -> None:
        self._session = session
        self.base_url = _openai_speech_base(base_url)
        self._key = str(api_key or "")
        self.model = str(model or "whisper-1")
        self.language = str(language or "")
        self.prompt = str(prompt or "")
        self.timeout = float(timeout)

    def __repr__(self) -> str:
        return f"SttClient({self.base_url!r}, model={self.model!r}, key={'set' if self._key else 'none'})"

    async def transcribe(
        self,
        audio: bytes,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        sample_width: int = 2,
        language: str | None = None,
    ) -> str:
        import aiohttp

        if not audio:
            raise AiConfigError("empty audio stream")
        payload, filename, content_type = pcm_to_wav(
            audio, sample_rate=sample_rate, channels=channels, sample_width=sample_width
        )
        form = aiohttp.FormData()
        form.add_field("file", payload, filename=filename, content_type=content_type)
        form.add_field("model", self.model or "whisper-1")
        eff_lang = str(language or self.language or "").strip()
        if eff_lang:
            form.add_field("language", eff_lang.split("-", 1)[0].split("_", 1)[0])
        if self.prompt:
            form.add_field("prompt", self.prompt)
        form.add_field("response_format", "json")
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        url = f"{self.base_url}/audio/transcriptions"
        try:
            async with asyncio.timeout(self.timeout):
                async with self._session.request(
                    "POST",
                    url,
                    data=form,
                    headers=headers,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=self.timeout),
                ) as resp:
                    raw = await resp.content.read(64_001)
                    status = resp.status
        except TimeoutError:
            raise AiTimeout("STT service did not answer in time") from None
        except aiohttp.ClientError as e:
            raise AiError(f"cannot reach STT service: {type(e).__name__}") from None
        _check_status(status)
        if len(raw) > 64_000:
            raise AiReplyError("STT reply is too big")
        txt = raw.decode("utf-8", errors="replace").strip()
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict) and isinstance(obj.get("text"), str):
                return strip_thinking(obj["text"]).strip()
        except ValueError:
            pass
        return strip_thinking(txt).strip()


class TtsClient:
    """OpenAI-compatible ``POST {base}/audio/speech`` client."""

    __slots__ = (
        "_session",
        "base_url",
        "_key",
        "model",
        "voice",
        "response_format",
        "speed",
        "strip_emoji",
        "timeout",
    )

    def __init__(
        self,
        session: Any,
        base_url: str,
        *,
        api_key: str = "",
        model: str = "tts-1",
        voice: str = "alloy",
        response_format: str = "mp3",
        speed: float = 1.0,
        strip_emoji_flag: bool = True,
        timeout: float = DEFAULT_SPEECH_TIMEOUT,
    ) -> None:
        self._session = session
        self.base_url = _openai_speech_base(base_url)
        self._key = str(api_key or "")
        self.model = str(model or "tts-1")
        self.voice = str(voice or "alloy")
        self.response_format = response_format if response_format in TTS_FORMATS else "mp3"
        self.speed = float(speed)
        self.strip_emoji = bool(strip_emoji_flag)
        self.timeout = float(timeout)

    def __repr__(self) -> str:
        return f"TtsClient({self.base_url!r}, model={self.model!r}, key={'set' if self._key else 'none'})"

    async def synthesize(
        self,
        text: str,
        *,
        voice: str | None = None,
        language: str | None = None,
    ) -> tuple[str, bytes]:
        import aiohttp

        msg = str(text or "")
        if self.strip_emoji:
            msg = strip_emoji(msg)
        msg = " ".join(msg.split())[:MAX_TTS_CHARS]
        if not msg:
            raise AiConfigError("TTS message is empty")
        eff_voice = str(voice or self.voice or "alloy").strip()
        body: dict[str, Any] = {
            "model": self.model or "tts-1",
            "input": msg,
            "voice": eff_voice,
            "response_format": self.response_format,
            "speed": self.speed,
        }
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        url = f"{self.base_url}/audio/speech"
        try:
            async with asyncio.timeout(self.timeout):
                async with self._session.request(
                    "POST",
                    url,
                    json=body,
                    headers=headers,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=self.timeout),
                ) as resp:
                    raw = await resp.content.read(MAX_TTS_BYTES + 1)
                    status = resp.status
        except TimeoutError:
            raise AiTimeout("TTS service did not answer in time") from None
        except aiohttp.ClientError as e:
            raise AiError(f"cannot reach TTS service: {type(e).__name__}") from None
        _check_status(status)
        if not raw or len(raw) > MAX_TTS_BYTES:
            raise AiReplyError("TTS audio payload invalid or too big")
        return self.response_format, raw


__all__ = [
    "DEFAULT_SPEECH_TIMEOUT",
    "MASK",
    "MAX_STT_BYTES",
    "MAX_TTS_BYTES",
    "MAX_TTS_CHARS",
    "SpeechError",
    "SttClient",
    "SttConfig",
    "TTS_FORMATS",
    "TtsClient",
    "TtsConfig",
    "TaskConfig",
    "parse_stt",
    "parse_task",
    "parse_tts",
    "pcm_to_wav",
]
