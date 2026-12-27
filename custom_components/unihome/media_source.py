"""Home Assistant Media Source exposing locally archived UniHome event clips."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .video.archive import (
    CLIP_VIEW_URL_PREFIX,
    VideoClipArchive,
    ensure_clip_view_registered,
)


async def async_get_media_source(hass: HomeAssistant) -> UniHomeMediaSource:
    """Set up UniHome media source platform."""
    return UniHomeMediaSource(hass)


def _find_archive(hass: HomeAssistant) -> VideoClipArchive | None:
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        rt = getattr(entry, "runtime_data", None)
        vid = getattr(rt, "attached_video", None) if rt is not None else None
        arc = getattr(vid, "archive", None) if vid is not None else None
        if arc is not None:
            return arc
    return None


def _clip_title(clip: dict[str, Any]) -> str:
    ms = int(clip.get("create_time_ms") or 0)
    if ms > 0:
        dt_str = datetime.fromtimestamp(ms / 1000.0).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    else:
        dt_str = str(clip.get("stem") or clip.get("filename") or "")
    ev_type = str(clip.get("event_type") or "Event")
    dur = float(clip.get("duration_s") or 0.0)
    return f"{dt_str} · {ev_type} ({dur:.1f}s)" if dur > 0 else f"{dt_str} · {ev_type}"


class UniHomeMediaSource(MediaSource):
    """Browse and resolve locally archived Xiaomi event clips."""

    name = "UniHome"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        ident = str(item.identifier or "").strip("/")
        arc = _find_archive(self.hass)
        if arc is None:
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=ident or None,
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.VIDEO,
                title="UniHome",
                can_play=False,
                can_expand=True,
                children=[],
            )

        if not ident or ident == "clips":
            clips = await arc.async_list_clips(limit=200)
            by_did: dict[str, str] = {}
            for clip in clips:
                did = str(clip["did"])
                by_did.setdefault(did, str(clip.get("name") or did))
            children = [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"clips/{did}",
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.VIDEO,
                    title=name,
                    can_play=False,
                    can_expand=True,
                )
                for did, name in by_did.items()
            ]
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=ident or None,
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.VIDEO,
                title="UniHome",
                can_play=False,
                can_expand=True,
                children_media_class=MediaClass.DIRECTORY,
                children=children,
            )

        parts = ident.split("/")
        if len(parts) == 2 and parts[0] == "clips":
            did = parts[1]
            clips = await arc.async_list_clips(did=did, limit=200)
            dev_title = str(clips[0]["name"]) if clips else did
            children = [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"clips/{clip['did']}/{clip['filename']}",
                    media_class=MediaClass.VIDEO,
                    media_content_type=MediaType.VIDEO,
                    title=_clip_title(clip),
                    thumbnail=str(clip.get("thumb_url") or "") or None,
                    can_play=True,
                    can_expand=False,
                )
                for clip in clips
            ]
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=ident,
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.VIDEO,
                title=dev_title,
                can_play=False,
                can_expand=True,
                children_media_class=MediaClass.VIDEO,
                children=children,
            )

        raise BrowseError(f"Unknown UniHome media path: {ident}")

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        ident = str(item.identifier or "").strip("/")
        parts = ident.split("/")
        if len(parts) != 3 or parts[0] != "clips":
            raise Unresolvable(f"Invalid UniHome clip identifier: {ident}")
        did, filename = parts[1], parts[2]
        if not did or not filename or ".." in (did, filename) or "\\" in ident or "\x00" in ident:
            raise Unresolvable(f"Invalid UniHome clip identifier: {ident}")
        if not filename.endswith(".mp4"):
            raise Unresolvable(f"Unsupported UniHome clip file: {filename}")
        arc = _find_archive(self.hass)
        if arc is None:
            raise Unresolvable("UniHome archive unavailable")
        ensure_clip_view_registered(self.hass)
        try:
            hit = await arc.async_resolve_clip_file(did, filename)
        except ValueError as err:
            raise Unresolvable(f"Invalid UniHome clip identifier: {ident}") from err
        if hit is None:
            raise Unresolvable(f"UniHome clip not found: {ident}")
        path, mime_type = hit
        return PlayMedia(
            f"{CLIP_VIEW_URL_PREFIX}/{did}/{filename}",
            mime_type,
            path=path,
        )
