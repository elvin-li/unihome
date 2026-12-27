"""Multi-protocol AI chat client (OpenAI, Anthropic, and Ollama).

* Uses HA's shared aiohttp session, non-streaming, 45 s timeout, one retry on 5xx or timeout.
* Strips reasoning blocks and emojis cleanly, and extracts JSON with tolerance for fences/prose.
* Typed errors (:class:`AiError` and subclasses).
* Never logs the API key, custom headers, prompts, or reply text; replies above size caps fail.
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import re
import socket
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from unihome.net.engine import read_bounded_response

from .presets import AI_PROTOCOLS, REASONING_EFFORTS, resolve_protocol

_LOG = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 45.0
MAX_REPLY_BYTES = 64_000          # whole HTTP body for text/JSON
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 32_000           # model text scanned by extract_json
MAX_JSON_TRIES = 64               # opening braces tried by extract_json
MAX_MODELS = 200
MAX_EXTRA_HEADERS = 8
RETRY_DELAY = 0.5
ANTHROPIC_VERSION = "2023-06-01"

# Loopback endpoints browsed by auto-detect, in order.
DETECT_CANDIDATES: tuple[str, ...] = (
    "http://127.0.0.1:8092/v1",
    "http://127.0.0.1:11434/v1",
    "http://127.0.0.1:1234/v1",
)

_HEADER_NAME_RE: re.Pattern[str] | None = None
_THINK_PAIRED_RE: re.Pattern[str] | None = None
_THINK_UNCLOSED_RE: re.Pattern[str] | None = None
_EMOJI_RE: re.Pattern[str] | None = None
_DATA_URI_RE: re.Pattern[str] | None = None


class AiError(Exception):
    """Base of every AI client error. ``code`` is a short machine word for the panel."""

    __slots__ = ()
    code = "ai_error"


class AiConfigError(AiError):
    __slots__ = ()
    code = "ai_config"


class AiTimeout(AiError):
    __slots__ = ()
    code = "ai_timeout"


class AiHttpError(AiError):
    __slots__ = ("status",)
    code = "ai_http"

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"AI service answered HTTP {status}")
        self.status = status


class AiAuthError(AiHttpError):
    __slots__ = ()
    code = "ai_auth"


class AiRateLimited(AiHttpError):
    __slots__ = ()
    code = "ai_rate_limited"


class AiReplyError(AiError):
    """The reply was too big, not JSON, or not the shape we asked for."""

    __slots__ = ()
    code = "ai_bad_reply"


_OPENAI_NEW_MODEL_PREFIXES: tuple[str, ...] = ("o1", "o3", "o4", "gpt-5", "gpt-6")


def _is_openai_reasoning_or_new_model(model: str) -> bool:
    """True for OpenAI reasoning / GPT-5+ models using ``max_completion_tokens`` and default temperature."""
    name = str(model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name.startswith(_OPENAI_NEW_MODEL_PREFIXES)


def strip_thinking(text: Any) -> str:
    """Remove ``<think>`` / ``<thought>`` / ``<reasoning>`` blocks (including unclosed tails)."""
    if not isinstance(text, str):
        return ""
    if "<" not in text:
        return text.strip()
    global _THINK_PAIRED_RE, _THINK_UNCLOSED_RE
    if _THINK_PAIRED_RE is None:
        _THINK_PAIRED_RE = re.compile(r"(?is)<(?:think|thought|reasoning)>.*?</(?:think|thought|reasoning)>")
    if _THINK_UNCLOSED_RE is None:
        _THINK_UNCLOSED_RE = re.compile(r"(?is)<(?:think|thought|reasoning)>.*\Z")
    cleaned = _THINK_PAIRED_RE.sub("", text)
    cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def strip_emoji(text: Any) -> str:
    """Remove pictographic emojis and joiners while keeping punctuation and line layout tidy."""
    if not isinstance(text, str):
        return ""
    global _EMOJI_RE
    if _EMOJI_RE is None:
        _EMOJI_RE = re.compile(
            "["
            "\U0001F300-\U0001FAFF"
            "\U00002600-\U000027BF"
            "\U0001F000-\U0001F02F"
            "\u200d\ufe0f"
            "]+"
        )
    cleaned = _EMOJI_RE.sub(" ", text)
    return " ".join(cleaned.split())


def _is_non_public_host(host: str) -> bool:
    h = host.strip().rstrip(".").lower()
    if not h:
        return True
    ip_part = h.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(ip_part)
    except ValueError:
        return "." not in h or h.endswith((".localhost", ".local", ".internal", ".arpa", ".lan", ".home"))
    eff = getattr(addr, "ipv4_mapped", None) or addr
    return not eff.is_global


def _effective_port(parts: Any) -> int | None:
    if parts.port is not None:
        return int(parts.port)
    if parts.scheme == "http":
        return 80
    if parts.scheme == "https":
        return 443
    return None


def is_loopback_url(url: str) -> bool:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    return addr.is_loopback or (mapped is not None and mapped.is_loopback)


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
    host_ip_str = parts.hostname.split("%", 1)[0]
    try:
        raw_ip = ipaddress.ip_address(host_ip_str)
    except ValueError:
        raw_ip = None
    if raw_ip is not None:
        eff_ip = getattr(raw_ip, "ipv4_mapped", None) or raw_ip
        if (
            eff_ip.is_unspecified
            or eff_ip.is_multicast
            or (isinstance(eff_ip, ipaddress.IPv4Address) and eff_ip.is_link_local)
        ):
            raise AiConfigError("AI endpoint must not target link-local metadata, unspecified, or multicast addresses")
    return u


def _validate_extra_headers(raw: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not raw:
        return ()
    if not isinstance(raw, Mapping) or len(raw) > MAX_EXTRA_HEADERS:
        raise AiConfigError(f"extra_headers may hold at most {MAX_EXTRA_HEADERS} items")
    global _HEADER_NAME_RE
    if _HEADER_NAME_RE is None:
        _HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
    items: list[tuple[str, str]] = []
    for k, v in raw.items():
        if not isinstance(k, str) or not _HEADER_NAME_RE.match(k) or len(k) > 64:
            raise AiConfigError("invalid HTTP header name")
        if not isinstance(v, str) or len(v) > 512 or any(c in v for c in ("\r", "\n", "\0")):
            raise AiConfigError("invalid HTTP header value")
        items.append((k, v))
    return tuple(items)


_FENCE: re.Pattern[str] | None = None


def _scan_json_object(text: str) -> dict[str, Any] | None:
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
    return None


def extract_json(text: Any) -> dict[str, Any]:
    """The first JSON object in ``text`` outside reasoning tags, in a fence, or with prose."""
    if not isinstance(text, str):
        raise AiReplyError("reply has no text")
    if len(text) > MAX_TEXT_CHARS:
        raise AiReplyError("reply is too long")
    cleaned = strip_thinking(text)
    target = cleaned if cleaned else text
    obj = _scan_json_object(target)
    if obj is not None:
        return obj
    raise AiReplyError("reply has no JSON object")


def _split_data_uri(url: str) -> tuple[str, str] | None:
    global _DATA_URI_RE
    if _DATA_URI_RE is None:
        _DATA_URI_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.DOTALL)
    m = _DATA_URI_RE.match(url.strip())
    if not m:
        return None
    return m.group(1).strip().lower(), m.group(2).strip()


def _to_anthropic_messages(messages: Sequence[Mapping[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    sys_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if role == "system":
            if isinstance(content, str) and content:
                sys_parts.append(content)
            continue
        a_role = "assistant" if role == "assistant" else "user"
        if isinstance(content, str):
            out.append({"role": a_role, "content": content})
            continue
        if isinstance(content, list):
            blocks: list[dict[str, Any]] = []
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                ptype = part.get("type")
                if ptype == "text" and isinstance(part.get("text"), str):
                    blocks.append({"type": "text", "text": part["text"]})
                elif ptype == "image_url":
                    img = part.get("image_url")
                    url = img.get("url") if isinstance(img, Mapping) else ""
                    parsed = _split_data_uri(str(url or ""))
                    if parsed is not None:
                        blocks.append({
                            "type": "image",
                            "source": {"type": "base64", "media_type": parsed[0], "data": parsed[1]},
                        })
            if blocks:
                out.append({"role": a_role, "content": blocks})
    return "\n\n".join(sys_parts), out


def _to_ollama_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if isinstance(content, list):
            texts: list[str] = []
            images: list[str] = []
            for part in content:
                if not isinstance(part, Mapping):
                    continue
                ptype = part.get("type")
                if ptype == "text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                elif ptype == "image_url":
                    img = part.get("image_url")
                    url = img.get("url") if isinstance(img, Mapping) else ""
                    parsed = _split_data_uri(str(url or ""))
                    if parsed is not None:
                        images.append(parsed[1])
            row: dict[str, Any] = {"role": role, "content": "\n".join(texts)}
            if images:
                row["images"] = images
            out.append(row)
    return out


def ollama_root(base_url: str) -> str:
    """Strip Ollama API suffixes from *base_url*."""
    u = base_url.rstrip("/")
    for suffix in ("/api/chat", "/api/tags", "/api", "/v1"):
        if u.endswith(suffix):
            return u[: -len(suffix)]
    return u


async def request_bytes(
    session: Any,
    method: str,
    url: str,
    *,
    timeout: float,
    headers: dict[str, str],
    max_bytes: int,
    service_name: str = "AI",
    **request_kw: Any,
) -> tuple[bytes, str]:
    """Perform one HTTP request with timeout, status, and reply-size checks."""
    import aiohttp

    try:
        async with asyncio.timeout(timeout):
            async with session.request(
                method,
                url,
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout),
                **request_kw,
            ) as resp:
                status = resp.status
                if status in (401, 403):
                    raise AiAuthError(status, "AI service refused the API key")
                if status == 429:
                    raise AiRateLimited(status, "AI service is rate limiting")
                if status >= 400:
                    raise AiHttpError(status)
                raw = await read_bounded_response(resp, max_bytes) or b""
                ctype = str(resp.headers.get("Content-Type") or "")
    except TimeoutError:
        raise AiTimeout(f"{service_name} service did not answer in time") from None
    except aiohttp.ClientError as e:
        prefix = "cannot reach the AI service" if service_name == "AI" else f"cannot reach {service_name} service"
        raise AiError(f"{prefix}: {type(e).__name__}") from None
    if len(raw) > max_bytes:
        raise AiReplyError(f"{service_name} reply is too big")
    return raw, ctype


class ChatClient:
    """One configured AI endpoint. ``session`` is owned by the caller (HA's shared session)."""

    __slots__ = (
        "_extra_headers",
        "_key",
        "_session",
        "base_url",
        "max_reply_bytes",
        "max_tokens",
        "model",
        "protocol",
        "reasoning_effort",
        "retry_delay",
        "temperature",
        "timeout",
    )

    def __init__(
        self,
        session: Any,
        base_url: str,
        *,
        api_key: str = "",
        model: str = "",
        protocol: str = "auto",
        temperature: float | None = None,
        max_tokens: int = 0,
        reasoning_effort: str = "",
        extra_headers: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        retry_delay: float = RETRY_DELAY,
        max_reply_bytes: int = MAX_REPLY_BYTES,
    ) -> None:
        self._session = session
        self.base_url = normalize_base_url(base_url)
        proto = str(protocol or "auto").strip().lower()
        if proto not in AI_PROTOCOLS:
            raise AiConfigError(f"unsupported AI protocol: {proto}")
        self.protocol = resolve_protocol(proto, self.base_url)
        if temperature is not None:
            if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0.0 <= float(temperature) <= 2.0:
                raise AiConfigError("temperature must be between 0.0 and 2.0")
            self.temperature: float | None = float(temperature)
        else:
            self.temperature = None
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 0 <= max_tokens <= 65536:
            raise AiConfigError("max_tokens must be 0..65536")
        self.max_tokens = max_tokens
        effort = str(reasoning_effort or "").strip().lower()
        if effort not in REASONING_EFFORTS:
            raise AiConfigError("unsupported reasoning_effort")
        self.reasoning_effort = effort
        self._extra_headers = _validate_extra_headers(extra_headers)
        self._key = str(api_key or "")
        self.model = str(model or "")
        self.timeout = float(timeout)
        self.retry_delay = float(retry_delay)
        self.max_reply_bytes = int(max_reply_bytes)

    def __repr__(self) -> str:    # never shows the key or custom headers
        return (
            f"ChatClient({self.base_url!r}, protocol={self.protocol!r}, "
            f"model={self.model!r}, key={'set' if self._key else 'none'})"
        )

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.protocol == "anthropic":
            h["anthropic-version"] = ANTHROPIC_VERSION
            if self._key:
                h["x-api-key"] = self._key
        elif self._key:
            h["Authorization"] = f"Bearer {self._key}"
        h.update(self._extra_headers)
        return h

    def _anthropic_root(self) -> str:
        u = self.base_url
        for suffix in ("/v1/messages", "/messages", "/v1"):
            if u.endswith(suffix):
                return u[: -len(suffix)]
        return u

    def _ollama_root(self) -> str:
        return ollama_root(self.base_url)

    def _url_for(self, path: str) -> str:
        if self.protocol == "anthropic":
            return f"{self._anthropic_root()}{path}"
        if self.protocol == "ollama":
            return f"{self._ollama_root()}{path}"
        return f"{self.base_url}{path}"

    async def _request(self, method: str, path: str, body: dict[str, Any] | None,
                       timeout: float | None = None) -> Any:
        url = self._url_for(path)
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

    async def _once_bytes(self, method: str, url: str, body: dict[str, Any] | None,
                          timeout: float, max_bytes: int, headers: dict[str, str] | None = None
                          ) -> tuple[bytes, str]:
        req_headers = headers if headers is not None else self._headers()
        return await request_bytes(
            self._session,
            method,
            url,
            timeout=timeout,
            headers=req_headers,
            max_bytes=max_bytes,
            json=body,
        )

    async def _once(self, method: str, url: str, body: dict[str, Any] | None, timeout: float) -> Any:
        raw, _ctype = await self._once_bytes(method, url, body, timeout, self.max_reply_bytes)
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            raise AiReplyError("AI service did not answer JSON") from None

    async def models(self, timeout: float | None = None) -> list[str]:
        if self.protocol == "ollama":
            data = await self._request("GET", "/api/tags", None, timeout)
            items = data.get("models") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise AiReplyError("model list has no models")
            out: list[str] = []
            for it in items[:MAX_MODELS]:
                mid = (it.get("name") or it.get("model")) if isinstance(it, dict) else None
                if isinstance(mid, str) and 0 < len(mid) <= 128 and mid not in out:
                    out.append(mid)
            return out
        if self.protocol == "anthropic":
            try:
                data = await self._request("GET", "/v1/models", None, timeout)
            except AiHttpError as e:
                if e.status == 404:
                    return []
                raise
        else:
            data = await self._request("GET", "/models", None, timeout)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise AiReplyError("model list has no data")
        out = []
        for it in items[:MAX_MODELS]:
            mid = it.get("id") if isinstance(it, dict) else None
            if isinstance(mid, str) and 0 < len(mid) <= 128 and mid not in out:
                out.append(mid)
        return out

    async def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        if not self.model:
            raise AiConfigError("no AI model selected")
        eff_temp = (self.temperature if self.temperature is not None else 0.0) if temperature is None else float(temperature)
        eff_max = self.max_tokens if max_tokens is None else int(max_tokens)

        if self.protocol == "anthropic":
            system_text, conv = _to_anthropic_messages(messages)
            body: dict[str, Any] = {
                "model": self.model,
                "messages": conv,
                "max_tokens": eff_max if eff_max > 0 else 4096,
                "temperature": eff_temp,
                "stream": False,
            }
            if system_text:
                body["system"] = system_text
            data = await self._request("POST", "/v1/messages", body)
            blocks = data.get("content") if isinstance(data, dict) else None
            if not isinstance(blocks, list):
                raise AiReplyError("AI reply has no message")
            texts = [
                b.get("text")
                for b in blocks
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            ]
            if not texts:
                raise AiReplyError("AI reply has no text")
            return "\n".join(texts)

        if self.protocol == "ollama":
            opts: dict[str, Any] = {"temperature": eff_temp}
            if eff_max > 0:
                opts["num_predict"] = eff_max
            body = {
                "model": self.model,
                "messages": _to_ollama_messages(messages),
                "stream": False,
                "options": opts,
            }
            if isinstance(response_format, Mapping):
                js = response_format.get("json_schema")
                if isinstance(js, Mapping) and isinstance(js.get("schema"), Mapping):
                    body["format"] = js["schema"]
                elif response_format.get("type") == "json_object":
                    body["format"] = "json"
            data = await self._request("POST", "/api/chat", body)
            try:
                content = data["message"]["content"]
            except (KeyError, TypeError):
                raise AiReplyError("AI reply has no message") from None
            if not isinstance(content, str):
                raise AiReplyError("AI reply has no text")
            return content

        is_new_openai = _is_openai_reasoning_or_new_model(self.model)
        body = {
            "model": self.model,
            "messages": list(messages),
            "stream": False,
        }
        if not is_new_openai or eff_temp == 1.0:
            body["temperature"] = eff_temp
        if eff_max > 0:
            body["max_completion_tokens" if is_new_openai else "max_tokens"] = eff_max
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if response_format is not None:
            body["response_format"] = response_format
        data = await self._request("POST", "/chat/completions", body)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise AiReplyError("AI reply has no message") from None
        if not isinstance(content, str):
            raise AiReplyError("AI reply has no text")
        return content

    async def chat_json(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return extract_json(
            await self.chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
        )

    async def generate_image(
        self,
        prompt: str,
        *,
        model: str = "",
        size: str = "1024x1024",
        timeout: float | None = None,
    ) -> tuple[bytes, str, str]:
        """Generate one image via ``POST {base}/images/generations``.

        Returns ``(image_bytes, mime_type, revised_prompt)``.
        """
        eff_model = str(model or self.model or "").strip()
        if not eff_model:
            raise AiConfigError("no image model selected")
        text = str(prompt or "").strip()
        if not text:
            raise AiConfigError("image prompt cannot be empty")
        url = f"{self.base_url}/images/generations"
        body = {
            "model": eff_model,
            "prompt": text[:4000],
            "n": 1,
            "size": size,
            "response_format": "b64_json",
        }
        raw_resp, _ctype = await self._once_bytes(
            "POST", url, body, timeout or self.timeout, (MAX_IMAGE_BYTES * 4) // 3 + 65_536
        )
        try:
            data = json.loads(raw_resp.decode("utf-8", errors="replace"))
        except (ValueError, RecursionError):
            raise AiReplyError("AI service did not answer JSON") from None
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise AiReplyError("image reply has no data")
        first = items[0]
        revised = str(first.get("revised_prompt") or "")
        b64 = first.get("b64_json")
        if isinstance(b64, str) and b64:
            try:
                raw = base64.b64decode(b64, validate=True)
            except Exception:
                raise AiReplyError("invalid image base64 payload") from None
            if len(raw) > MAX_IMAGE_BYTES or not raw:
                raise AiReplyError("generated image size out of bounds")
            return raw, "image/png", revised
        img_url = first.get("url")
        if isinstance(img_url, str) and img_url:
            try:
                parts = urlsplit(img_url)
                img_port = _effective_port(parts)
            except ValueError:
                raise AiReplyError("invalid generated image URL") from None
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise AiReplyError("invalid generated image URL")
            img_host = parts.hostname.strip().rstrip(".").lower()
            base_parts = urlsplit(self.base_url)
            base_host = (base_parts.hostname or "").strip().rstrip(".").lower()
            if (img_host, img_port) != (base_host, _effective_port(base_parts)):
                if _is_non_public_host(img_host):
                    raise AiReplyError("generated image URL targets a non-public host")
                try:
                    addr_infos = await asyncio.get_running_loop().getaddrinfo(
                        img_host, img_port, type=socket.SOCK_STREAM
                    )
                except OSError as exc:
                    raise AiError(f"cannot resolve generated image host: {type(exc).__name__}") from None
                if not addr_infos:
                    raise AiReplyError("generated image URL host did not resolve")
                for info in addr_infos:
                    resolved_ip = str(info[4][0]).split("%", 1)[0]
                    if _is_non_public_host(resolved_ip):
                        raise AiReplyError("generated image URL targets a non-public host")
            raw, ctype = await self._once_bytes(
                "GET", img_url, None, timeout or self.timeout, MAX_IMAGE_BYTES, headers={}
            )
            mime = ctype.split(";", 1)[0].strip().lower() or "image/png"
            if not mime.startswith("image/"):
                mime = "image/png"
            return raw, mime, revised
        raise AiReplyError("image reply has neither b64_json nor url")


async def detect_endpoint(
    session: Any,
    candidates: Iterable[str] = DETECT_CANDIDATES,
    *,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """First loopback candidate whose ``/models`` answers: ``{"base_url", "models"}``.

    Only loopback addresses are browsed; anything else in ``candidates`` is skipped.
    """
    loopback_bases = [base for base in candidates if is_loopback_url(base)]
    if not loopback_bases:
        return None

    async def _probe(base: str) -> dict[str, Any] | None:
        try:
            client = ChatClient(session, base, timeout=timeout, retry_delay=0)
            models = await client._once("GET", f"{client.base_url}/models", None, timeout)
        except AiError:
            return None
        items = models.get("data") if isinstance(models, dict) else None
        if not isinstance(items, list):
            return None
        names = [
            it["id"]
            for it in items[:MAX_MODELS]
            if isinstance(it, dict) and isinstance(it.get("id"), str) and 0 < len(it["id"]) <= 128
        ]
        return {"base_url": client.base_url, "models": names}

    results = await asyncio.gather(*(_probe(base) for base in loopback_bases), return_exceptions=True)
    for res in results:
        if isinstance(res, dict):
            return res
    return None


__all__ = [
    "ANTHROPIC_VERSION",
    "DETECT_CANDIDATES",
    "MAX_IMAGE_BYTES",
    "AiAuthError",
    "AiConfigError",
    "AiError",
    "AiHttpError",
    "AiRateLimited",
    "AiReplyError",
    "AiTimeout",
    "ChatClient",
    "detect_endpoint",
    "extract_json",
    "is_loopback_url",
    "normalize_base_url",
    "ollama_root",
    "request_bytes",
    "strip_emoji",
    "strip_thinking",
]
