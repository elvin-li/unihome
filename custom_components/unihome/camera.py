"""Camera platform: camera-control and video-doorbell entities."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
import math
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components.camera import Camera, CameraEntityFeature

from ._platform_helpers import const_role_method, make_platform_setup
from .entity import UniHomeEntity

_LOG = logging.getLogger(__name__)

_STREAM_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https"})
_IMAGE_SCHEMES = frozenset({"http", "https"})
_SNAPSHOT_TIMEOUT_S = 5.0
_SNAPSHOT_MAX_BYTES = 10 * 1024 * 1024
_INACTIVE_RECORDING_WORDS = (
    "off",
    "stop",
    "disable",
    "none",
    "not recording",
    "idle",
    "关闭",
    "停止",
    "不录像",
)


def _validate_url(raw: Any, allowed_schemes: frozenset[str]) -> str | None:
    """Return a stripped URL if it uses an allowed scheme and valid netloc, else None."""
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in allowed_schemes or not parts.netloc or not parts.hostname:
        return None
    return url


def _coerce_bool_state(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("false", "0", "off", "disabled", "no", ""):
            return False
        if low in ("true", "1", "on", "enabled", "yes"):
            return True
    return bool(val)


class UniHomeCamera(UniHomeEntity, Camera):
    """Home Assistant ``camera`` entity backed by MIoT ``camera-control`` / ``video-doorbell``."""

    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)

    @property
    def is_on(self) -> bool | None:
        return _coerce_bool_state(self.pv("on"))

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        cam_init = getattr(Camera, "__init__", None)
        if callable(cam_init) and cam_init is not object.__init__:
            Camera.__init__(self)
        super().__init__(rt, info, desc, use_device_name)
        f = CameraEntityFeature(0)
        if self.has("on"):
            f |= getattr(CameraEntityFeature, "ON_OFF", CameraEntityFeature(0))
        if self.has("stream_url") or self._raw_stream_url() is not None:
            f |= getattr(CameraEntityFeature, "STREAM", CameraEntityFeature(0))
        self._attr_supported_features = f

    def _raw_stream_url(self) -> str | None:
        raw = self.pv("stream_url") if self.has("stream_url") else None
        if raw is None:
            raw = self.desc_opts.get("stream_url")
        return _validate_url(raw, _STREAM_SCHEMES)

    def _raw_image_source(self) -> bytes | str | None:
        raw = self.pv("image_url") if self.has("image_url") else None
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw) if raw else None
        if raw is None:
            snap = self.desc_opts.get("snapshot_bytes")
            if isinstance(snap, (bytes, bytearray)):
                return bytes(snap) if snap else None
            raw = self.desc_opts.get("image_url")
        return _validate_url(raw, _IMAGE_SCHEMES)

    @property
    def motion_detection_enabled(self) -> bool | None:
        if not self.has("motion_detection"):
            return None
        return _coerce_bool_state(self.pv("motion_detection"))

    @property
    def is_recording(self) -> bool:
        if not self.has("recording_mode"):
            return False
        v = self.pv("recording_mode")
        if v is None:
            return False
        if isinstance(v, bool):
            return v
        desc = (self.describe("recording_mode", v) or "").strip().lower()
        if desc:
            return not any(word in desc for word in _INACTIVE_RECORDING_WORDS)
        if isinstance(v, (int, float)):
            return math.isfinite(v) and v != 0
        if isinstance(v, str):
            return v.strip().lower() not in ("", "0", "false", "off", "none", "disabled", "stop")
        return bool(v)

    @property
    def is_streaming(self) -> bool:
        return bool(self._raw_stream_url())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs: dict[str, Any] = {}
        if self.has("night_shot"):
            v = self.pv("night_shot")
            if v is not None:
                attrs["night_shot"] = self.describe("night_shot", v) or v
        if self.has("recording_mode"):
            v = self.pv("recording_mode")
            if v is not None:
                attrs["recording_mode"] = self.describe("recording_mode", v) or v
        if self.has("motion_detection"):
            md = self.motion_detection_enabled
            if md is not None:
                attrs["motion_detection"] = md
        if self.has("battery_level"):
            bat = self.pv("battery_level")
            if bat is not None:
                attrs["battery_level"] = bat
        return attrs or None

    async def _set_motion_detection(self, enabled: bool) -> None:
        if not self.has("motion_detection"):
            return
        vlist = self.vlist("motion_detection")
        if vlist:
            target = "on" if enabled else "off"
            for val, desc in vlist:
                if desc.strip().lower() == target:
                    await self.async_set_roles({"motion_detection": val})
                    return
        await self.async_set_roles({"motion_detection": enabled})

    async def async_enable_motion_detection(self) -> None:
        await self._set_motion_detection(True)

    async def async_disable_motion_detection(self) -> None:
        await self._set_motion_detection(False)

    async def stream_source(self) -> str | None:
        return self._raw_stream_url()

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        source = self._raw_image_source()
        if source is None:
            return None
        if isinstance(source, bytes):
            return source
        hass = getattr(self, "hass", None) or getattr(self.rt, "hass", None)
        if hass is None:
            return None
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        session = async_get_clientsession(hass)
        get_fn = getattr(session, "get", None)
        if not callable(get_fn):
            return None
        try:
            async with asyncio.timeout(_SNAPSHOT_TIMEOUT_S):
                async with get_fn(source, allow_redirects=False) as resp:
                    status = int(getattr(resp, "status", 0) or 0)
                    if status != 200:
                        return None
                    headers = getattr(resp, "headers", None)
                    if isinstance(headers, Mapping):
                        ctype = str(headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                        if ctype and not (ctype.startswith("image/") or ctype == "application/octet-stream"):
                            return None
                    content = getattr(resp, "content", None)
                    if content is not None and callable(getattr(content, "read", None)):
                        data = await content.read(_SNAPSHOT_MAX_BYTES + 1)
                    elif callable(getattr(resp, "read", None)):
                        data = await resp.read()
                    else:
                        return None
                    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > _SNAPSHOT_MAX_BYTES:
                        return None
                    return bytes(data)
        except Exception as exc:
            _LOG.debug("camera %s snapshot fetch failed (%s)", self.did, type(exc).__name__)
            return None


async_setup_entry = make_platform_setup("camera", UniHomeCamera)
