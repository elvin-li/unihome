"""Built-in AI provider presets and protocol resolution. No Home Assistant imports."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

AI_PROTOCOLS: tuple[str, ...] = ("auto", "openai", "anthropic", "ollama")
REASONING_EFFORTS: tuple[str, ...] = ("", "low", "medium", "high")

PROVIDER_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "custom",
        "name": {"zh": "自定义 / 本机服务", "en": "Custom / Local"},
        "base_url": "",
        "protocol": "auto",
        "default_model": "",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "siliconflow",
        "name": {"zh": "硅基流动 SiliconFlow", "en": "SiliconFlow"},
        "base_url": "https://api.siliconflow.cn/v1",
        "protocol": "openai",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
        "supports_stt": True,
        "supports_tts": True,
        "default_stt_model": "FunAudioLLM/SenseVoiceSmall",
        "default_tts_model": "FunAudioLLM/CosyVoice2-0.5B",
        "default_tts_voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
        "tts_voices": (
            ("FunAudioLLM/CosyVoice2-0.5B:alex", "Alex"),
            ("FunAudioLLM/CosyVoice2-0.5B:anna", "Anna"),
            ("FunAudioLLM/CosyVoice2-0.5B:bella", "Bella"),
            ("FunAudioLLM/CosyVoice2-0.5B:benjamin", "Benjamin"),
            ("FunAudioLLM/CosyVoice2-0.5B:charles", "Charles"),
            ("FunAudioLLM/CosyVoice2-0.5B:claire", "Claire"),
            ("FunAudioLLM/CosyVoice2-0.5B:david", "David"),
            ("FunAudioLLM/CosyVoice2-0.5B:diana", "Diana"),
        ),
    },
    {
        "id": "deepseek",
        "name": {"zh": "DeepSeek 深度求索", "en": "DeepSeek"},
        "base_url": "https://api.deepseek.com/v1",
        "protocol": "openai",
        "default_model": "deepseek-chat",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "dashscope",
        "name": {"zh": "阿里云百炼 DashScope", "en": "Alibaba DashScope"},
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "protocol": "openai",
        "default_model": "qwen-plus",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "moonshot",
        "name": {"zh": "月之暗面 Kimi", "en": "Moonshot Kimi"},
        "base_url": "https://api.moonshot.cn/v1",
        "protocol": "openai",
        "default_model": "moonshot-v1-8k",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "bigmodel",
        "name": {"zh": "智谱清言 BigModel", "en": "Zhipu BigModel"},
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "protocol": "openai",
        "default_model": "glm-4-flash",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "ark",
        "name": {"zh": "火山方舟 Ark", "en": "Volcengine Ark"},
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "protocol": "openai",
        "default_model": "",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "mimo",
        "name": {"zh": "小米 MiMo", "en": "Xiaomi MiMo"},
        "base_url": "https://api.xiaomimimo.com/v1",
        "protocol": "openai",
        "default_model": "mimo-v2-flash",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "groq",
        "name": {"zh": "Groq", "en": "Groq"},
        "base_url": "https://api.groq.com/openai/v1",
        "protocol": "openai",
        "default_model": "llama-3.3-70b-versatile",
        "supports_stt": True,
        "supports_tts": False,
        "default_stt_model": "whisper-large-v3-turbo",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "openai",
        "name": {"zh": "OpenAI", "en": "OpenAI"},
        "base_url": "https://api.openai.com/v1",
        "protocol": "openai",
        "default_model": "gpt-4o-mini",
        "supports_stt": True,
        "supports_tts": True,
        "default_stt_model": "whisper-1",
        "default_tts_model": "tts-1",
        "default_tts_voice": "alloy",
        "tts_voices": (
            ("alloy", "Alloy"),
            ("echo", "Echo"),
            ("fable", "Fable"),
            ("onyx", "Onyx"),
            ("nova", "Nova"),
            ("shimmer", "Shimmer"),
        ),
    },
    {
        "id": "anthropic",
        "name": {"zh": "Anthropic Claude", "en": "Anthropic Claude"},
        "base_url": "https://api.anthropic.com",
        "protocol": "anthropic",
        "default_model": "claude-sonnet-4-20250514",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
    {
        "id": "ollama",
        "name": {"zh": "Ollama (本地 / Cloud)", "en": "Ollama (Local / Cloud)"},
        "base_url": "http://127.0.0.1:11434",
        "protocol": "ollama",
        "default_model": "qwen2.5:7b",
        "supports_stt": False,
        "supports_tts": False,
        "default_stt_model": "",
        "default_tts_model": "",
        "default_tts_voice": "",
        "tts_voices": (),
    },
)

_PRESET_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in PROVIDER_PRESETS}


def resolve_protocol(protocol: str, base_url: str) -> str:
    """Resolve explicit or auto-detected chat protocol (``openai``, ``anthropic``, or ``ollama``)."""
    p = str(protocol or "auto").strip().lower()
    if p in ("openai", "anthropic", "ollama"):
        return p
    if not base_url:
        return "openai"
    try:
        parts = urlsplit(base_url.strip())
    except ValueError:
        return "openai"
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if "anthropic.com" in host or path.endswith("/messages"):
        return "anthropic"
    if (port == 11434 and not path.endswith("/v1")) or path.endswith("/api/chat") or path.endswith("/api/tags"):
        return "ollama"
    return "openai"


def preset_by_id(preset_id: str) -> dict[str, Any] | None:
    """Return a copy of the named provider preset, or ``None``."""
    hit = _PRESET_MAP.get(str(preset_id or "").strip().lower())
    return dict(hit) if hit is not None else None


def preset_payload() -> list[dict[str, Any]]:
    """JSON-safe preset metadata for UI selectors."""
    return [
        {
            "id": p["id"],
            "name": dict(p["name"]),
            "base_url": p["base_url"],
            "protocol": p["protocol"],
            "default_model": p["default_model"],
            "supports_stt": bool(p["supports_stt"]),
            "supports_tts": bool(p["supports_tts"]),
            "default_stt_model": p["default_stt_model"],
            "default_tts_model": p["default_tts_model"],
            "default_tts_voice": p["default_tts_voice"],
        }
        for p in PROVIDER_PRESETS
    ]


def voices_for_endpoint(base_url: str, model: str = "") -> list[tuple[str, str]]:
    """Suggested ``(voice_id, label)`` pairs matching the configured TTS endpoint or model."""
    url_low = str(base_url or "").lower()
    model_low = str(model or "").lower()
    if "siliconflow" in url_low or "cosyvoice" in model_low:
        return list(_PRESET_MAP["siliconflow"]["tts_voices"])
    if "openai.com" in url_low or "tts-1" in model_low or "gpt-4o-mini-tts" in model_low:
        return list(_PRESET_MAP["openai"]["tts_voices"])
    return list(_PRESET_MAP["openai"]["tts_voices"]) + list(_PRESET_MAP["siliconflow"]["tts_voices"])


__all__ = [
    "AI_PROTOCOLS",
    "PROVIDER_PRESETS",
    "REASONING_EFFORTS",
    "preset_by_id",
    "preset_payload",
    "resolve_protocol",
    "voices_for_endpoint",
]
