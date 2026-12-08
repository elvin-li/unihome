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
from dataclasses import dataclass, fields
from typing import Any, TypeVar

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


_T = TypeVar("_T")


class _SpeechConfigMixin:
    """Shared serialization and secret masking for speech/task dataclasses."""

    _secret_pairs: tuple[tuple[str, str], ...] = (("api_key", "key_set"),)

    def to_store(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}  # type: ignore[arg-type]

    def to_public_dict(self) -> dict[str, Any]:
        out = self.to_store()
        for key_field, set_field in self._secret_pairs:
            raw = str(out.get(key_field) or "")
            out[key_field] = MASK if raw else ""
            out[set_field] = bool(raw)
        return out


@dataclass(slots=True)
class SttConfig(_SpeechConfigMixin):
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    language: str = ""
    prompt: str = ""


@dataclass(slots=True)
class TtsConfig(_SpeechConfigMixin):
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    voice: str = ""
    response_format: str = "mp3"
    speed: float = 1.0
    strip_emoji: bool = True


@dataclass(slots=True)
class TaskConfig(_SpeechConfigMixin):
    _secret_pairs = (("api_key", "key_set"), ("image_api_key", "image_key_set"))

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


def _parse_common_config(
    cfg_cls: type[_T],
    raw: Any,
    *,
    strict: bool,
    known: set[str],
    what: str,
    prev_key: str = "",
) -> tuple[_T, Mapping[str, Any] | None]:
    cfg = cfg_cls()
    if raw is None:
        return cfg, None
    if not isinstance(raw, Mapping):
        if strict:
            raise SpeechError(f"{what} settings must be an object")
        return cfg, None
    if strict and set(raw) - known:
        raise SpeechError(f"unknown {what} settings {sorted(str(k)[:20] for k in set(raw) - known)}")
    cfg.enabled = _bool_opt(raw, "enabled", False, strict)  # type: ignore[attr-defined]
    cfg.base_url = _opt_url(raw.get("base_url", ""), strict, f"{what} base_url")  # type: ignore[attr-defined]
    cfg.api_key = _opt_key(raw.get("api_key", ""), prev_key, strict, what)  # type: ignore[attr-defined]
    cfg.model = _opt_str(raw.get("model", ""), 128, strict, f"{what} model")  # type: ignore[attr-defined]
    return cfg, raw


def parse_stt(raw: Any, *, strict: bool = False, prev_key: str = "") -> SttConfig:
    known = {"enabled", "base_url", "api_key", "key_set", "model", "language", "prompt"}
    cfg, data = _parse_common_config(SttConfig, raw, strict=strict, known=known, what="stt", prev_key=prev_key)
    if data is None:
        return cfg
    cfg.language = _opt_str(data.get("language", ""), 16, strict, "stt language")
    cfg.prompt = clean_text(data.get("prompt", ""), 200) if isinstance(data.get("prompt"), str) else ""
    if strict and data.get("prompt") not in (None, "") and not isinstance(data.get("prompt"), str):
        raise SpeechError("stt prompt must be text")
    return cfg


def parse_tts(raw: Any, *, strict: bool = False, prev_key: str = "") -> TtsConfig:
    known = {"enabled", "base_url", "api_key", "key_set", "model", "voice", "response_format", "speed", "strip_emoji"}
    cfg, data = _parse_common_config(TtsConfig, raw, strict=strict, known=known, what="tts", prev_key=prev_key)
    if data is None:
        return cfg
    cfg.voice = _opt_str(data.get("voice", ""), 128, strict, "tts voice")
    fmt = data.get("response_format", "mp3")
    if fmt in TTS_FORMATS:
        cfg.response_format = fmt
    elif strict:
        raise SpeechError(f"response_format must be one of {list(TTS_FORMATS)}")
    spd = data.get("speed", 1.0)
    if not isinstance(spd, bool) and isinstance(spd, (int, float)) and 0.25 <= float(spd) <= 4.0:
        cfg.speed = round(float(spd), 2)
    elif strict:
        raise SpeechError("speed must be between 0.25 and 4.0")
    cfg.strip_emoji = _bool_opt(data, "strip_emoji", True, strict)
    return cfg


def parse_task(raw: Any, *, strict: bool = False, prev_key: str = "", prev_image_key: str = "") -> TaskConfig:
    known = {
        "enabled", "base_url", "api_key", "key_set", "protocol", "model", "temperature",
        "max_tokens", "image_base_url", "image_api_key", "image_key_set", "image_model",
    }
    cfg, data = _parse_common_config(TaskConfig, raw, strict=strict, known=known, what="task", prev_key=prev_key)
    if data is None:
        return cfg
    proto = str(data.get("protocol", "auto") or "auto").strip().lower()
    if proto in AI_PROTOCOLS:
        cfg.protocol = proto
    elif strict:
        raise SpeechError(f"protocol must be one of {list(AI_PROTOCOLS)}")
    temp = data.get("temperature", 0.2)
    if not isinstance(temp, bool) and isinstance(temp, (int, float)) and 0.0 <= float(temp) <= 2.0:
        cfg.temperature = round(float(temp), 2)
    elif strict:
        raise SpeechError("task temperature must be between 0.0 and 2.0")
    mtok = data.get("max_tokens", 1024)
    if not isinstance(mtok, bool) and isinstance(mtok, int) and 0 <= mtok <= 32768:
        cfg.max_tokens = mtok
    elif strict:
        raise SpeechError("task max_tokens must be 0..32768")
    cfg.image_base_url = _opt_url(data.get("image_base_url", ""), strict, "image_base_url")
    cfg.image_api_key = _opt_key(data.get("image_api_key", ""), prev_image_key, strict, "image")
    cfg.image_model = _opt_str(data.get("image_model", ""), 128, strict, "image_model")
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
        if u.endswith(("/api/chat", "/api/tags")):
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


async def _post_speech(
    session: Any,
    url: str,
    *,
    timeout: float,
    headers: dict[str, str],
    max_bytes: int,
    service_name: str,
    **request_kw: Any,
) -> bytes:
    """POST to an OpenAI-compatible speech endpoint with timeout, status, and cap checks."""
    import aiohttp

    try:
        async with asyncio.timeout(timeout):
            async with session.request(
                "POST",
                url,
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout),
                **request_kw,
            ) as resp:
                raw = await resp.content.read(max_bytes + 1)
                status = resp.status
    except TimeoutError:
        raise AiTimeout(f"{service_name} service did not answer in time") from None
    except aiohttp.ClientError as e:
        raise AiError(f"cannot reach {service_name} service: {type(e).__name__}") from None
    _check_status(status)
    if len(raw) > max_bytes:
        raise AiReplyError(f"{service_name} reply is too big")
    return raw


class SttClient:
    """OpenAI-compatible ``POST {base}/audio/transcriptions`` client."""

    __slots__ = ("_key", "_session", "base_url", "language", "model", "prompt", "timeout")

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
        raw = await _post_speech(
            self._session,
            url,
            timeout=self.timeout,
            headers=headers,
            max_bytes=64_000,
            service_name="STT",
            data=form,
        )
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
        "_key",
        "_session",
        "base_url",
        "model",
        "response_format",
        "speed",
        "strip_emoji",
        "timeout",
        "voice",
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
        raw = await _post_speech(
            self._session,
            url,
            timeout=self.timeout,
            headers=headers,
            max_bytes=MAX_TTS_BYTES,
            service_name="TTS",
            json=body,
        )
        if not raw:
            raise AiReplyError("TTS audio payload invalid or too big")
        return self.response_format, raw


__all__ = [
    "DEFAULT_SPEECH_TIMEOUT",
    "MASK",
    "MAX_STT_BYTES",
    "MAX_TTS_BYTES",
    "MAX_TTS_CHARS",
    "TTS_FORMATS",
    "SpeechError",
    "SttClient",
    "SttConfig",
    "TaskConfig",
    "TtsClient",
    "TtsConfig",
    "parse_stt",
    "parse_task",
    "parse_tts",
    "pcm_to_wav",
]
