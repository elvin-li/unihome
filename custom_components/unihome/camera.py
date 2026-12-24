"""Camera platform: zero-wake Xiaomi P2P cameras/cateyes and managed local RTSP/G2H cameras."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import contextvars
import logging
import math
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from unihome.core.device_classify import is_camera_model
from unihome.core.values import safe_bool
from unihome.net.engine import read_bounded_response

from ._platform_helpers import const_role_method, make_platform_setup, video_device_info
from ._util import valid_port
from .entity import UniHomeEntity, role_ref

_LOG = logging.getLogger(__name__)

_STREAM_SCHEMES = frozenset({"rtsp", "rtsps", "http", "https"})
_IMAGE_SCHEMES = frozenset({"http", "https"})
_STREAM_SOURCE_OVERRIDE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_unihome_camera_stream_source_override", default=None
)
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


def _resolve_webrtc_provider(rt: Any) -> Any:
    """Return the active UniHomeWebRTCProvider from ``rt.video`` or raise."""
    video = getattr(rt, "video", None)
    if video is None:
        raise HomeAssistantError("UniHome video subsystem is unavailable")
    ensure_fn = getattr(video, "ensure_provider", None)
    provider = ensure_fn() if callable(ensure_fn) else getattr(video, "provider", None)
    if provider is None:
        raise HomeAssistantError("UniHome WebRTC provider is unavailable")
    return provider


def _close_webrtc_session_on_rt(rt: Any, session_id: str) -> None:
    video = getattr(rt, "video", None)
    provider = getattr(video, "provider", None) if video is not None else None
    if provider is not None:
        provider.async_close_session(session_id)


def _is_xiaomi_p2p_capable(ent: UniHomeCamera) -> bool:
    """True when device supports on-demand Xiaomi cloud P2P streaming without polling/waking idle."""
    info = getattr(ent, "info", None)
    model = str(getattr(info, "model", "") or "").lower()
    urn = str(getattr(info, "urn", "") or "").lower()
    return bool(
        is_camera_model(model)
        or "doorbell" in urn
        or ent.has("cloud_video_id")
        or ent.has_action("start_p2p_stream")
        or ent.has_action("start_p2p")
    )


class UniHomeCamera(UniHomeEntity, Camera):
    """Home Assistant ``camera`` entity backed by MIoT ``camera-control`` / ``video-doorbell`` / ``p2p-stream``."""

    __slots__ = (
        "_dev_info",
        "_p2p_capable",
        "_supports_native_async_webrtc",
    )

    _unrecorded_attributes = Camera._unrecorded_attributes | frozenset(
        {
            "night_shot",
            "recording_mode",
            "motion_detection",
            "battery_level",
            "video_mode",
            "zero_wake_idle",
            "p2p_auth_ready",
            "last_clip_time",
            "last_clip_type",
            "last_clip_media_source_id",
        }
    )

    _attr_frame_interval = 10.0
    use_stream_for_stills = False
    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)

    @property
    def is_on(self) -> bool:
        if not self.has("on"):
            return True
        val = safe_bool(self.pv("on"))
        return True if val is None else val

    @property
    def info(self) -> Any:
        hub = getattr(self.rt, "hub", None)
        fn = getattr(hub, "device", None)
        dev = fn(self.did) if callable(fn) else None
        return dev if dev is not None else getattr(self, "_dev_info", None)

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        self._dev_info = info
        Camera.__init__(self)
        super().__init__(rt, info, desc, use_device_name)
        self._p2p_capable = not self.has("stream_url") and self._raw_stream_url() is None and _is_xiaomi_p2p_capable(self)
        # P2P cameras stream exclusively via UniHome WebRTC; skip PyAV HLS stream_worker.
        self._supports_native_async_webrtc = bool(self._p2p_capable)
        if self._p2p_capable:
            self._attr_frame_interval = 30.0
        f = CameraEntityFeature(0)
        if self.has("on"):
            f |= CameraEntityFeature.ON_OFF
        if self.has("stream_url") or self._raw_stream_url() is not None or self._p2p_capable:
            f |= CameraEntityFeature.STREAM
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
        return safe_bool(self.pv("motion_detection"))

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
        if self.is_on is False:
            return False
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
        if self._p2p_capable:
            video = getattr(self.rt, "video", None)
            attrs["video_mode"] = "xiaomi_p2p_webrtc"
            attrs["zero_wake_idle"] = True
            attrs["p2p_auth_ready"] = bool(video is not None and video.xiaomi.is_ready())
            if video is not None:
                lc = video.archive.last_clip(self.did)
                if lc:
                    attrs["last_clip_time"] = lc.get("create_time_ms")
                    attrs["last_clip_type"] = lc.get("event_type")
                    attrs["last_clip_media_source_id"] = lc.get("media_content_id")
        return attrs or None

    def _on_push(self, kind: Any, payload: Any = None) -> None:
        if (
            self._p2p_capable
            and kind == "prop"
            and payload is not None
            and payload == role_ref(self.desc, "cloud_video_id")
        ):
            video = getattr(self.rt, "video", None)
            if video is not None:
                video.xiaomi.invalidate_still(self.did)
                video.note_device_event(self.did)
        super()._on_push(kind, payload)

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
        """Return raw stream URL or a static zero-wake virtual URI resolved only when streaming starts."""
        raw = self._raw_stream_url()
        if raw is not None:
            return raw
        if self._p2p_capable:
            return f"unihome-xiaomi://{self.did}"
        return None

    async def async_create_stream(self) -> Any:
        """Create an HA Stream only when ``stream_source()`` yields a real FFmpeg-compatible URL."""
        source = await self.stream_source()
        if _validate_url(source, _STREAM_SCHEMES) is None:
            return None
        sup_create = getattr(super(), "async_create_stream", None)
        return await sup_create() if callable(sup_create) else None

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: Any
    ) -> None:
        if self._supports_native_async_webrtc:
            await _resolve_webrtc_provider(self.rt).async_handle_async_webrtc_offer(
                self, offer_sdp, session_id, send_message
            )
            return
        await super().async_handle_async_webrtc_offer(offer_sdp, session_id, send_message)

    async def async_on_webrtc_candidate(self, session_id: str, candidate: Any) -> None:
        if self._supports_native_async_webrtc:
            await _resolve_webrtc_provider(self.rt).async_on_webrtc_candidate(session_id, candidate)
            return
        await super().async_on_webrtc_candidate(session_id, candidate)

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        if self._supports_native_async_webrtc:
            _close_webrtc_session_on_rt(self.rt, session_id)
            return
        super().close_webrtc_session(session_id)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        source = self._raw_image_source()
        if source is None:
            if self._p2p_capable:
                video = getattr(self.rt, "video", None)
                if video is not None:
                    return await video.async_get_xiaomi_still(self.did, str(getattr(self.info, "model", "") or ""))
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
                    data = await read_bounded_response(resp, _SNAPSHOT_MAX_BYTES)
                    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > _SNAPSHOT_MAX_BYTES:
                        return None
                    return bytes(data)
        except Exception as exc:
            _LOG.debug("camera %s snapshot fetch failed (%s)", self.did, type(exc).__name__)
            return None


class UniHomeDirectCamera(Camera):
    """Zero-polling HA camera entity for Aqara G2H RAM RTSP, G2H Pro :8554, and LAN RTSP/ONVIF cameras."""

    __slots__ = (
        "_cfg",
        "_disabled",
        "_supports_native_async_webrtc",
        "rt",
        "source_id",
    )

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_frame_interval = 10.0
    _unrecorded_attributes = getattr(Camera, "_unrecorded_attributes", frozenset()) | frozenset(
        {"source_id", "video_kind", "video_mode", "host", "port"}
    )
    use_stream_for_stills = False

    def __init__(self, rt: Any, source_id: str, cfg: Mapping[str, Any]) -> None:
        cam_init = getattr(Camera, "__init__", None)
        if callable(cam_init) and cam_init is not object.__init__:
            Camera.__init__(self)
        self.rt = rt
        self.source_id = source_id
        self._cfg: dict[str, Any] = dict(cfg)
        self._disabled = False
        self._attr_unique_id = f"unihome_video_{source_id}"
        self._attr_supported_features = CameraEntityFeature.STREAM
        self._supports_native_async_webrtc = True
        self._attr_extra_state_attributes = self._build_attrs()

    def _build_attrs(self) -> dict[str, Any]:
        kind = str(self._cfg.get("kind") or "rtsp")
        default_port = 8554 if kind == "aqara_rtsp" else 554
        return {
            "source_id": self.source_id,
            "video_kind": kind,
            "video_mode": "webrtc_passthrough",
            "host": str(self._cfg.get("host") or ""),
            "port": valid_port(self._cfg.get("port"), default_port),
        }

    def update_source_config(self, cfg: Mapping[str, Any]) -> None:
        new_cfg = dict(cfg)
        if not self._disabled and new_cfg == self._cfg:
            return
        self._cfg = new_cfg
        self._disabled = False
        self._attr_extra_state_attributes = self._build_attrs()
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    def mark_disabled(self) -> None:
        self._disabled = True
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return not self._disabled and bool(self._cfg.get("enabled", True)) and bool(self._cfg.get("host"))

    @property
    def device_info(self) -> Any:
        return video_device_info(
            self.rt,
            self.source_id,
            self._cfg,
            default_manufacturer="UniHome Video",
            default_model="RTSP",
            use_kind_for_model=True,
        )

    async def stream_source(self) -> str | None:
        override = _STREAM_SOURCE_OVERRIDE.get()
        if override is not None:
            return override
        if not self.available:
            return None
        kind = str(self._cfg.get("kind") or "rtsp")
        host = str(self._cfg.get("host") or "").strip()
        if not host:
            return None
        if kind == "g2h_ram":
            chan = str(self._cfg.get("path") or "/14").lstrip("/") or "14"
            return f"unihome-g2h://{host}:554/{chan}"
        if kind == "aqara_rtsp":
            port = valid_port(self._cfg.get("port"), 8554)
            chan = str(self._cfg.get("path") or "/1080p").lstrip("/") or "1080p"
            return f"unihome-aqara-rtsp://{host}:{port}/{chan}"
        video = getattr(self.rt, "video", None)
        if video is None:
            return None
        urls = video.build_source_stream_urls(self._cfg)
        return urls[0] if urls else None

    async def async_create_stream(self) -> Any:
        """Resolve virtual URIs to a real RTSP/HTTP URL before delegating to HA ``stream_worker``."""
        if not self.available:
            return None
        source = await self.stream_source()
        if not source:
            return None
        sup_create = getattr(super(), "async_create_stream", None)
        if _validate_url(source, _STREAM_SCHEMES) is not None:
            return await sup_create() if callable(sup_create) else None
        video = getattr(self.rt, "video", None)
        resolve_fn = getattr(video, "async_resolve_live_stream", None) if video is not None else None
        if not callable(resolve_fn):
            return None
        try:
            resolved_urls = await resolve_fn(self)
        except Exception as exc:
            _LOG.debug("direct camera %s stream resolution skipped (%s)", self.source_id, type(exc).__name__)
            return None
        real_url = next(
            (valid for u in (resolved_urls or ()) if (valid := _validate_url(u, _STREAM_SCHEMES)) is not None),
            None,
        )
        if real_url is None:
            return None
        if not callable(sup_create):
            return None
        tok = _STREAM_SOURCE_OVERRIDE.set(real_url)
        try:
            return await sup_create()
        finally:
            _STREAM_SOURCE_OVERRIDE.reset(tok)

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: Any
    ) -> None:
        await _resolve_webrtc_provider(self.rt).async_handle_async_webrtc_offer(
            self, offer_sdp, session_id, send_message
        )

    async def async_on_webrtc_candidate(self, session_id: str, candidate: Any) -> None:
        await _resolve_webrtc_provider(self.rt).async_on_webrtc_candidate(session_id, candidate)

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        _close_webrtc_session_on_rt(self.rt, session_id)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        if not self.available:
            return None
        video = getattr(self.rt, "video", None)
        if video is None:
            return None
        return await video.async_get_direct_still(self.source_id)


async def _async_setup_direct_cameras(hass: Any, entry: Any, async_add_entities: Any) -> None:
    """Attach the dynamic local RTSP/G2H camera platform adder to ``rt.video``."""
    rt = getattr(entry, "runtime_data", None)
    if rt is None:
        return
    video = getattr(rt, "attached_video", None)
    if video is None and not isinstance(getattr(type(rt), "video", None), property):
        video = getattr(rt, "video", None)
    if video is not None:
        video.attach_camera_platform(async_add_entities)
    else:
        rt._pending_camera_adder = async_add_entities


async_setup_entry = make_platform_setup(
    "camera",
    UniHomeCamera,
    post_setup=_async_setup_direct_cameras,
)
