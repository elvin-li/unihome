"""Low-latency, zero-idle-overhead WebRTC video subsystem for UniHome."""
from __future__ import annotations

from .g2h import (
    async_enable_g2h_ram_rtsp,
    async_probe_rtsp,
    async_restore_g2h_ram_binary,
    build_g2h_busybox_patch_cmd,
    discover_local_video_candidates,
    find_g2h_patch_offsets,
    patch_g2h_camera_binary,
)
from .go2rtc import Go2RtcSupervisor, UniHomeWebRTCProvider, scrub_media_url
from .manager import (
    DEFAULT_VIDEO_OPTIONS,
    VideoManager,
    normalize_video_options,
    redact_video_options,
)
from .xiaomi import (
    XiaomiVideoAuth,
    build_xiaomi_p2p_url,
    generate_x25519_keypair_hex,
    is_battery_p2p_model,
)

__all__ = [
    "DEFAULT_VIDEO_OPTIONS",
    "Go2RtcSupervisor",
    "UniHomeWebRTCProvider",
    "VideoManager",
    "XiaomiVideoAuth",
    "async_enable_g2h_ram_rtsp",
    "async_probe_rtsp",
    "async_restore_g2h_ram_binary",
    "build_g2h_busybox_patch_cmd",
    "build_xiaomi_p2p_url",
    "discover_local_video_candidates",
    "find_g2h_patch_offsets",
    "generate_x25519_keypair_hex",
    "is_battery_p2p_model",
    "normalize_video_options",
    "patch_g2h_camera_binary",
    "redact_video_options",
    "scrub_media_url",
]
