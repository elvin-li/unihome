"""Low-latency, zero-idle-overhead WebRTC video subsystem for UniHome."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .archive import (
        DEFAULT_ARCHIVE_OPTIONS,
        VideoClipArchive,
        normalize_archive_options,
        parse_hls_playlist,
        resolve_archive_dir,
    )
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

from unihome.core._lazy import expand_exports, resolve_lazy_export

_LAZY_EXPORTS = expand_exports({
    ".archive": (
        "DEFAULT_ARCHIVE_OPTIONS",
        "VideoClipArchive",
        "normalize_archive_options",
        "parse_hls_playlist",
        "resolve_archive_dir",
    ),
    ".g2h": (
        "async_enable_g2h_ram_rtsp",
        "async_probe_rtsp",
        "async_restore_g2h_ram_binary",
        "build_g2h_busybox_patch_cmd",
        "discover_local_video_candidates",
        "find_g2h_patch_offsets",
        "patch_g2h_camera_binary",
    ),
    ".go2rtc": ("Go2RtcSupervisor", "UniHomeWebRTCProvider", "scrub_media_url"),
    ".manager": (
        "DEFAULT_VIDEO_OPTIONS",
        "VideoManager",
        "normalize_video_options",
        "redact_video_options",
    ),
    ".xiaomi": (
        "XiaomiVideoAuth",
        "build_xiaomi_p2p_url",
        "generate_x25519_keypair_hex",
        "is_battery_p2p_model",
    ),
})


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _LAZY_EXPORTS)


__all__ = [
    "DEFAULT_ARCHIVE_OPTIONS",
    "DEFAULT_VIDEO_OPTIONS",
    "Go2RtcSupervisor",
    "UniHomeWebRTCProvider",
    "VideoClipArchive",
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
    "normalize_archive_options",
    "normalize_video_options",
    "parse_hls_playlist",
    "patch_g2h_camera_binary",
    "redact_video_options",
    "resolve_archive_dir",
    "scrub_media_url",
]
