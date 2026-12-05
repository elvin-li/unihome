"""OpenAI-compatible chat client (``POST {base}/chat/completions``, ``GET {base}/models``).

* aiohttp, no streaming, 45 s timeout per request, one retry on a 5xx answer or a timeout.
* Tolerant JSON extraction: code fences and prose around the object are fine.
* Typed errors (:class:`AiError` and subclasses).
* Never logs the API key, the prompt or the reply text; replies above a size cap are refused.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import Iterable, Sequence
from typing import Any
from urllib.parse import urlsplit

_LOG = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 45.0
MAX_REPLY_BYTES = 64_000          # whole HTTP body
MAX_TEXT_CHARS = 32_000           # model text we try to read JSON from
MAX_JSON_TRIES = 64               # opening braces tried by extract_json
MAX_MODELS = 200
RETRY_DELAY = 0.5

# loopback endpoints browsed by auto-detect, in order (perplexity2api, Ollama-style, LM Studio)
DETECT_CANDIDATES: tuple[str, ...] = (
    "http://127.0.0.1:8092/v1",
    "http://127.0.0.1:11434/v1",
    "http://127.0.0.1:1234/v1",
)


class AiError(Exception):
    """Base of every AI client error. ``code`` is a short machine word for the panel."""

    code = "ai_error"


class AiConfigError(AiError):
    code = "ai_config"


class AiTimeout(AiError):
    code = "ai_timeout"


class AiHttpError(AiError):
    code = "ai_http"

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"AI service answered HTTP {status}")
        self.status = status


class AiAuthError(AiHttpError):
    code = "ai_auth"


class AiRateLimited(AiHttpError):
    code = "ai_rate_limited"


class AiReplyError(AiError):
    """The reply was too big, not JSON, or not the shape we asked for."""

    code = "ai_bad_reply"


def is_loopback_url(url: str) -> bool:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_base_url(url: Any) -> str:
    """``http(s)://host[:port]/path`` without a trailing slash, or :class:`AiConfigError`."""
    if not isinstance(url, str) or not url.strip() or len(url) > 300:
        raise AiConfigError("AI endpoint must be an http(s) URL")
    u = url.strip().rstrip("/")
    try:
        parts = urlsplit(u)
        _ = parts.port
    except ValueError:
        raise AiConfigError("AI endpoint must be an http(s) URL") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AiConfigError("AI endpoint must be an http(s) URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise AiConfigError("AI endpoint must not carry credentials, a query or a fragment")
    if any(c.isspace() for c in u):
        raise AiConfigError("AI endpoint must be an http(s) URL")
    return u


_FENCE: re.Pattern[str] | None = None


def extract_json(text: Any) -> dict[str, Any]:
    """The first JSON object in ``text``: plain, inside a code fence, or with prose around it."""
    if not isinstance(text, str):
        raise AiReplyError("reply has no text")
    if len(text) > MAX_TEXT_CHARS:
        raise AiReplyError("reply is too long")
    dec = json.JSONDecoder()
    if "```" in text:
        global _FENCE
        if _FENCE is None:
            _FENCE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n?(.*?)```", re.DOTALL)
        chunks = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    else:
        chunks = [text]
    for chunk in chunks:
        s = chunk.strip()
        tries = 0
        pos = s.find("{")
        while pos != -1 and tries < MAX_JSON_TRIES:
            tries += 1
            try:
                obj, _end = dec.raw_decode(s, pos)
            except (ValueError, RecursionError):
                obj = None
            if isinstance(obj, dict):
                return obj
            pos = s.find("{", pos + 1)
    raise AiReplyError("reply has no JSON object")


class ChatClient:
    """One configured endpoint. ``session`` is owned by the caller (HA's shared session)."""

    __slots__ = ("_session", "base_url", "_key", "model", "timeout", "retry_delay", "max_reply_bytes")

    def __init__(
        self,
        session: Any,
        base_url: str,
        *,
        api_key: str = "",
        model: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        retry_delay: float = RETRY_DELAY,
        max_reply_bytes: int = MAX_REPLY_BYTES,
    ) -> None:
        self._session = session
        self.base_url = normalize_base_url(base_url)
        self._key = str(api_key or "")
        self.model = str(model or "")
        self.timeout = float(timeout)
        self.retry_delay = float(retry_delay)
        self.max_reply_bytes = int(max_reply_bytes)

    def __repr__(self) -> str:    # never shows the key
        return f"ChatClient({self.base_url!r}, model={self.model!r}, key={'set' if self._key else 'none'})"

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._key:
            h["Authorization"] = f"Bearer {self._key}"
        return h

    async def _request(self, method: str, path: str, body: dict[str, Any] | None,
                       timeout: float | None = None) -> Any:
        url = f"{self.base_url}{path}"
        attempts = 2
        last: AiError | None = None
        for attempt in range(attempts):
            try:
                return await self._once(method, url, body, timeout or self.timeout)
            except AiTimeout as e:
                last = e
            except AiHttpError as e:
                if e.status < 500:
                    raise
                last = e
            if attempt + 1 < attempts:
                _LOG.debug("AI request %s %s failed (%s); retrying once", method, path,
                           type(last).__name__)
                await asyncio.sleep(self.retry_delay)
        assert last is not None
        raise last

    async def _once(self, method: str, url: str, body: dict[str, Any] | None, timeout: float) -> Any:
        import aiohttp

        try:
            async with asyncio.timeout(timeout):
                async with self._session.request(
                    method, url, json=body, headers=self._headers(), allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    raw = await resp.content.read(self.max_reply_bytes + 1)
                    status = resp.status
        except TimeoutError:
            raise AiTimeout("AI service did not answer in time") from None
        except aiohttp.ClientError as e:
            raise AiError(f"cannot reach the AI service: {type(e).__name__}") from None
        if status in (401, 403):
            raise AiAuthError(status, "AI service refused the API key")
        if status == 429:
            raise AiRateLimited(status, "AI service is rate limiting")
        if status >= 400:
            raise AiHttpError(status)
        if len(raw) > self.max_reply_bytes:
            raise AiReplyError("AI reply is too big")
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise AiReplyError("AI service did not answer JSON") from None

    async def models(self, timeout: float | None = None) -> list[str]:
        data = await self._request("GET", "/models", None, timeout)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise AiReplyError("model list has no data")
        out: list[str] = []
        for it in items[:MAX_MODELS]:
            mid = it.get("id") if isinstance(it, dict) else None
            if isinstance(mid, str) and 0 < len(mid) <= 128 and mid not in out:
                out.append(mid)
        return out

    async def chat(self, messages: Sequence[dict[str, str]], *, temperature: float = 0.0) -> str:
        if not self.model:
            raise AiConfigError("no AI model selected")
        body = {"model": self.model, "messages": list(messages), "stream": False,
                "temperature": temperature}
        data = await self._request("POST", "/chat/completions", body)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AiReplyError("AI reply has no message") from None
        if not isinstance(content, str):
            raise AiReplyError("AI reply has no text")
        return content

    async def chat_json(self, messages: Sequence[dict[str, str]]) -> dict[str, Any]:
        return extract_json(await self.chat(messages))


async def detect_endpoint(
    session: Any,
    candidates: Iterable[str] = DETECT_CANDIDATES,
    *,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """First loopback candidate whose ``/models`` answers: ``{"base_url", "models"}``.

    Only loopback addresses are browsed; anything else in ``candidates`` is skipped.
    """
    for base in candidates:
        if not is_loopback_url(base):
            continue
        client = ChatClient(session, base, timeout=timeout, retry_delay=0)
        try:
            models = await client._once("GET", f"{client.base_url}/models", None, timeout)
        except AiError:
            continue
        items = models.get("data") if isinstance(models, dict) else None
        if not isinstance(items, list):
            continue
        names = [it["id"] for it in items[:MAX_MODELS]
                 if isinstance(it, dict) and isinstance(it.get("id"), str) and 0 < len(it["id"]) <= 128]
        return {"base_url": client.base_url, "models": names}
    return None


__all__ = [
    "AiAuthError", "AiConfigError", "AiError", "AiHttpError", "AiRateLimited", "AiReplyError",
    "AiTimeout", "ChatClient", "DETECT_CANDIDATES", "detect_endpoint", "extract_json",
    "is_loopback_url", "normalize_base_url",
]
