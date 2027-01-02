"""Fetch and decode Xiaomi Cloud vacuum map snapshots without retaining map content."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import zlib
from collections.abc import Callable
from datetime import UTC
from email.utils import parsedate_to_datetime
from time import monotonic, time as _epoch_now
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar
from yarl import URL

from unihome.core.native import NativeKernelUnavailableError, get_native_core

from .._util import run_blocking

try:
    _NATIVE_DECODE_VACUUM_MAP = getattr(get_native_core(), "decode_vacuum_map_py", None)
except NativeKernelUnavailableError:
    _NATIVE_DECODE_VACUUM_MAP = None

_LOG = logging.getLogger(__name__)

_FDS_AUTHORITY = re.compile(r"[a-z0-9-]+\.fds\.api\.xiaomi\.com(?::443)?", re.ASCII | re.IGNORECASE)
_EXPIRY_MARGIN_S = 10.0
_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
_MAX_JSON_BYTES = 16 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
_SIGNING_TIMEOUT_S = 15.0
_DOWNLOAD_TIMEOUT = ClientTimeout(total=15.0)
_MAX_BACKOFF_S = 300.0
_MAX_RETRY_AFTER_S = 3600.0
MAP_FETCH_SKIPPED = object()


class VacuumMapError(Exception):
    """A transport or decode failure whose message is safe to log or surface."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _fds_url(value: object) -> URL:
    if isinstance(value, str) and value and not any(ord(c) <= 32 or ord(c) == 127 for c in value):
        try:
            # Preserve exact signed path/query encoding.
            url = URL(value, encoded=True)
            if (
                url.scheme == "https"
                and _FDS_AUTHORITY.fullmatch(url.raw_authority)
                and url.raw_path != "/"
                and "#" not in value
            ):
                return url
        except ValueError:
            pass
    raise VacuumMapError("Vacuum map signing returned an unsafe URL")


def _signed_download(response: object) -> tuple[URL, float]:
    code = response.get("code") if isinstance(response, dict) else None
    if type(code) is not int or code != 0:
        raise VacuumMapError("Vacuum map signing failed")
    result = response.get("result")
    if not isinstance(result, dict) or result.get("method", "GET") != "GET":
        raise VacuumMapError("Vacuum map signing returned invalid metadata")
    url = _fds_url(result.get("url"))
    raw_expiry = result.get("expires_time")
    try:
        if isinstance(raw_expiry, bool):
            raise ValueError
        expiry = float(raw_expiry)
    except (TypeError, ValueError, OverflowError):
        raise VacuumMapError("Vacuum map signing returned invalid expiry") from None
    if not math.isfinite(expiry):
        raise VacuumMapError("Vacuum map signing returned invalid expiry")
    if expiry >= 100_000_000_000:
        expiry /= 1000.0
    if expiry <= _epoch_now():
        raise VacuumMapError("Vacuum map signing returned an expired URL")
    return url, expiry


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    try:
        if text.isascii() and text.isdecimal():
            seconds = float(text)
        else:
            dt = parsedate_to_datetime(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            seconds = max(0.0, dt.timestamp() - _epoch_now())
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    return seconds if math.isfinite(seconds) else None


def _decode_map(data: bytearray | bytes) -> dict[str, Any]:
    stripped = bytes(data).strip()
    if stripped.startswith(b"{"):
        if len(stripped) > _MAX_JSON_BYTES:
            raise VacuumMapError("Vacuum map decode: JSON too large")
        try:
            decoded = json.loads(stripped)
        except (ValueError, RecursionError):
            raise VacuumMapError("Vacuum map decode: invalid payload") from None
        if not isinstance(decoded, dict):
            raise VacuumMapError("Vacuum map decode: expected a JSON object")
        return decoded
    if _NATIVE_DECODE_VACUUM_MAP is not None:
        try:
            res = _NATIVE_DECODE_VACUUM_MAP(stripped, int(_MAX_JSON_BYTES))
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            if msg.startswith("Vacuum map decode:"):
                raise VacuumMapError(msg) from None
            raise VacuumMapError("Vacuum map decode: invalid payload") from None
        if not isinstance(res, dict):
            raise VacuumMapError("Vacuum map decode: expected a JSON object")
        return res
    try:
        compressed = base64.b64decode(bytes(data).strip(), validate=True)
        inflater = zlib.decompressobj()
        raw = inflater.decompress(compressed, _MAX_JSON_BYTES + 1)
        if len(raw) > _MAX_JSON_BYTES:
            raise VacuumMapError("Vacuum map decode: JSON too large")
        if not inflater.eof or inflater.unused_data:
            raise VacuumMapError("Vacuum map decode: invalid zlib stream")
        decoded = json.loads(raw)
    except VacuumMapError:
        raise
    except (ValueError, zlib.error, RecursionError):
        raise VacuumMapError("Vacuum map decode: invalid payload") from None
    if not isinstance(decoded, dict):
        raise VacuumMapError("Vacuum map decode: expected a JSON object")
    return decoded


def vacuum_map_cloud_scope(api: Any) -> tuple[str, str]:
    """Snapshot the region and account identifier of a UniHome CloudApi."""
    if api is None:
        return ("", "")
    auth = getattr(api, "auth", None)
    endpoints = getattr(auth, "endpoints", None) or getattr(api, "endpoints", None)
    region = str(getattr(endpoints, "region", "") or "")
    uid = str(getattr(auth, "user_id", "") or "")
    if not uid and auth is not None:
        tok = getattr(auth, "_token", None)
        if isinstance(tok, dict):
            uid = str(tok.get("user_id") or "")
        if not uid:
            uid = str(getattr(auth, "username", "") or "")
    if not uid:
        uid = str(getattr(api, "user_id", "") or "")
    return (region, uid)


class VacuumMapClient:
    """Cache only the signed FDS URL; callers serialize fetches per device."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self._cached: tuple[tuple[Any, str, str, str], URL, float] | None = None
        self._generation = 0

    def clear(self) -> None:
        """Invalidate the cached signed URL and any signing request in flight."""
        self._cached = None
        self._generation += 1

    @staticmethod
    def _key(api: Any, obj_name: str) -> tuple[Any, str, str, str]:
        region, uid = vacuum_map_cloud_scope(api)
        return (api, region, uid, obj_name)

    async def async_fetch(self, api: Any, obj_name: str) -> dict[str, Any]:
        """Download fresh map JSON, re-signing once on HTTP 401/403."""
        if api is None or not callable(getattr(api, "get_interim_file_url", None)):
            self.clear()
            raise VacuumMapError("Vacuum map signing requires Xiaomi CloudApi")
        if not isinstance(obj_name, str) or not obj_name.strip():
            self.clear()
            raise VacuumMapError("Vacuum map signing requires an object name")

        generation = self._generation
        key = self._key(api, obj_name)

        def _check_scope() -> None:
            if vacuum_map_cloud_scope(api) != key[1:3]:
                self._cached = None
                raise VacuumMapError("Vacuum map cloud scope changed")

        for attempt in range(2):
            cached = self._cached
            if (
                cached is not None
                and cached[0][0] is api
                and cached[0][1:] == key[1:]
                and cached[2] > _epoch_now() + _EXPIRY_MARGIN_S
            ):
                _, url, _ = cached
            else:
                self._cached = None
                try:
                    async with asyncio.timeout(_SIGNING_TIMEOUT_S):
                        response = await api.get_interim_file_url(obj_name)
                except TimeoutError:
                    raise VacuumMapError("Vacuum map signing request timed out") from None
                except Exception:
                    raise VacuumMapError("Vacuum map signing request failed") from None
                _check_scope()
                url, expiry = _signed_download(response)
                if generation == self._generation:
                    self._cached = (key, url, expiry)

            status, body = await self._async_download(url)
            _check_scope()
            if status not in (401, 403):
                result = await run_blocking(self._hass, _decode_map, body)
                _check_scope()
                return result
            self._cached = None
            if attempt:
                raise VacuumMapError(f"Vacuum map download: HTTP {status}")
        raise VacuumMapError("Vacuum map download failed")

    async def _async_download(self, url: URL) -> tuple[int, bytearray]:
        try:
            async with (
                ClientSession(
                    cookie_jar=DummyCookieJar(),
                    trust_env=False,
                    auto_decompress=False,
                    headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"},
                ) as session,
                session.get(url, allow_redirects=False, timeout=_DOWNLOAD_TIMEOUT) as response,
            ):
                status = response.status
                if status in (401, 403):
                    return status, bytearray()
                if status != 200:
                    retry_after = (
                        _retry_after(response.headers.get("Retry-After"))
                        if status in (429, 503)
                        else None
                    )
                    raise VacuumMapError(
                        f"Vacuum map download: HTTP {status}",
                        retry_after=retry_after,
                    )
                if response.content_length is not None and response.content_length > _MAX_DOWNLOAD_BYTES:
                    raise VacuumMapError("Vacuum map download: body too large")
                body = bytearray()
                async for chunk in response.content.iter_chunked(_CHUNK_BYTES):
                    if len(body) + len(chunk) > _MAX_DOWNLOAD_BYTES:
                        raise VacuumMapError("Vacuum map download: body too large")
                    body.extend(chunk)
                return status, body
        except VacuumMapError:
            raise
        except TimeoutError:
            raise VacuumMapError("Vacuum map download timed out") from None
        except (ClientError, ValueError, OSError):
            raise VacuumMapError("Vacuum map download failed") from None


class VacuumMapSource:
    """Share a single download task and retry schedule per vacuum device."""

    def __init__(self, hass: Any, *, clock: Callable[[], float] = monotonic) -> None:
        self.client = VacuumMapClient(hass)
        self._clock = clock
        self.users = 0
        self.task: asyncio.Task[dict[str, Any] | None] | None = None
        self.key: tuple[Any, ...] | None = None
        self.generation = 0
        self.retry_at = 0.0
        self.rate_limit_until = 0.0
        self.failures = 0

    async def async_request(
        self, key: tuple[Any, str, str, str] | None, retry_interval: float
    ) -> dict[str, Any] | object | None:
        """Return one shared map fetch, or a sentinel when another key is in flight."""
        if key is None:
            return MAP_FETCH_SKIPPED
        task = self.task
        if task is not None and not task.done():
            if self.key != key:
                return MAP_FETCH_SKIPPED
        else:
            if self.key != key:
                if self.key is None or self.key[2:] != key[2:]:
                    self.rate_limit_until = 0.0
                self.key = key
                self.retry_at = 0.0
                self.failures = 0
            if self._clock() < max(self.retry_at, self.rate_limit_until):
                return MAP_FETCH_SKIPPED
            task = self.task = asyncio.create_task(
                self.fetch(key[0], key[1], retry_interval),
                name="unihome vacuum map download",
            )
            task.add_done_callback(self.release)
        generation = self.generation
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not task.cancelled() or (current is not None and current.cancelling()):
                raise
            return MAP_FETCH_SKIPPED
        return result if self.generation == generation else MAP_FETCH_SKIPPED

    def clear(self) -> None:
        self.client.clear()
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self.generation += 1
        self.retry_at = 0.0
        self.failures = 0

    def release(self, task: asyncio.Task[Any]) -> None:
        if self.task is task:
            self.task = None
        if not task.cancelled():
            try:
                exc = task.exception()
            except BaseException:
                return
            if exc is not None:
                _LOG.debug("Vacuum map background task failed: %s", exc)

    async def fetch(self, api: Any, obj_name: str, retry_interval: float) -> dict[str, Any] | None:
        try:
            result = await self.client.async_fetch(api, obj_name)
        except VacuumMapError as exc:
            self.failures += 1
            delay = min(_MAX_BACKOFF_S, max(1.0, float(retry_interval)) * (2 ** min(self.failures, 8)))
            now = self._clock()
            self.retry_at = now + delay
            if exc.retry_after is not None:
                raw_ra = float(exc.retry_after)
                if math.isfinite(raw_ra):
                    self.rate_limit_until = now + max(0.0, min(_MAX_RETRY_AFTER_S, raw_ra))
            _LOG.debug("Vacuum map refresh failed: %s", exc)
            return None
        self.failures = 0
        self.retry_at = 0.0
        return result
