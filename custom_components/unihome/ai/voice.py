"""HA glue for spoken AI answers and steward alerts (core in ``unihome/ai/voice.py``).

Backends:

* ``media_player``:
  1. Music Assistant AirPlay 2 (``via == "music_assistant"`` +
     ``music_assistant.play_announcement``)
  2. Pre-warmed cached local-file ``apple_tv`` HomePod TTS (chunked + ``media_player.play_media``
     with top-level ``announce=True``)
  3. Standard ``tts.speak(..., cache=True)`` for Cast / Sonos / DLNA / ESPHome, with
     ``media_player.play_media`` fallback
* ``xiaoai``: the speaker's own ``play-text`` action (same as ``unihome.intelligent_speaker``).

Nothing is logged except debug lines without the text. Voice is off until the user turns it on.
"""
from __future__ import annotations

import contextlib
import importlib.util
import logging
import time
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

from homeassistant.exceptions import HomeAssistantError

from unihome.ai.catalog import clean_text
from unihome.ai.client import strip_emoji
from unihome.ai.presets import preset_payload
from unihome.ai.voice import (
    KIND_ALERT,
    KIND_ANSWER,
    KIND_MEDIA_PLAYER,
    KIND_TEST,
    KIND_XIAOAI,
    TEST_TEXT,
    SpeakError,
    Speaker,
    VoiceConfig,
    VoiceTarget,
    airplay_access_hint,
    parse_voice,
    split_tts_chunks,
)
from unihome.core.types import is_write_ok

from .._util import update_entry_options
from ..const import DOMAIN

_LOG = logging.getLogger(__name__)
_MISSING = object()
_SPEAK_OVERRIDE: ContextVar[tuple[bool | None, VoiceTarget | None] | None] = ContextVar(
    "unihome_speak_override",
    default=None,
)

MAX_CANDIDATES = 60
# Typed commands only; Assist voice already speaks itself.
SPEAK_SOURCES = frozenset({"panel", "service"})


@contextlib.contextmanager
def speak_override(speak: bool | None, target: VoiceTarget | None = None) -> Iterator[None]:
    """Temporarily override spoken answer routing for the current coroutine task."""
    token = _SPEAK_OVERRIDE.set((speak, target))
    try:
        yield
    finally:
        _SPEAK_OVERRIDE.reset(token)


def _kind_hint(eid: str, via: str, name: str, attrs: Mapping[str, Any]) -> str:
    via_low = via.lower()
    hay = f"{eid} {name} {attrs.get('model_name', '')} {attrs.get('manufacturer', '')}".lower()
    if via_low == "esphome" or "assist_satellite" in hay:
        return "esphome_voice"
    if via_low == "cast" or any(k in hay for k in ("nest", "chromecast", "google")):
        return "nest_cast"
    if via_low == "music_assistant":
        return "homepod_ma"
    if via_low == "apple_tv" or "homepod" in hay or "airplay" in hay:
        return "homepod_atv"
    return "other"


def _generate_tts_media_source_id(
    hass: Any,
    tts_entity: str,
    text: str,
    lang: str,
    *,
    cache: bool = True,
) -> str:
    from homeassistant.components import tts as tts_mod

    gen = getattr(tts_mod, "generate_media_source_id", None)
    if callable(gen):
        try:
            tts_lang = "zh-CN" if lang == "zh" else ("en" if lang == "en" else lang)
            return str(gen(hass, text, engine=tts_entity, language=tts_lang or None, cache=cache))
        except (KeyError, AttributeError, Exception):
            pass
    suffix = "&cache=true" if cache else ""
    return f"media-source://tts/{tts_entity}?message={quote(text, safe='')}{suffix}"


async def _prewarm_tts_audio(hass: Any, ms_id: str) -> None:
    from homeassistant.components import tts as tts_mod

    get_audio = getattr(tts_mod, "async_get_media_source_audio", None)
    if not callable(get_audio):
        return
    data_key = str(getattr(tts_mod, "DATA_TTS_MANAGER", "tts_manager"))
    try:
        await get_audio(hass, ms_id)
    except KeyError as e:
        if str(e).strip("'") != data_key:
            raise


def _now_hhmm() -> str:
    try:
        from homeassistant.util import dt as dt_util

        return dt_util.now().strftime("%H:%M")
    except Exception:
        return time.strftime("%H:%M")


class AiVoice:
    """HA voice output adapter for spoken AI answers and steward alerts."""

    __slots__ = ("_cfg_cache", "_cfg_raw", "hass", "mgr", "speaker")

    def __init__(self, hass: Any, mgr: Any) -> None:
        self.hass = hass
        self.mgr = mgr
        self.speaker = Speaker({KIND_MEDIA_PLAYER: self._media_player, KIND_XIAOAI: self._xiaoai},
                               local_hhmm=_now_hhmm)
        self._cfg_raw: Any = _MISSING
        self._cfg_cache: VoiceConfig | None = None

    @property
    def cfg(self) -> VoiceConfig:
        raw = self.mgr.cfg.get("voice")
        if raw is None:
            return VoiceConfig()
        if self._cfg_cache is not None and raw == self._cfg_raw:
            return self._cfg_cache
        parsed = parse_voice(raw)
        self._cfg_raw = dict(raw) if isinstance(raw, dict) else raw
        self._cfg_cache = parsed
        return parsed

    @property
    def lang(self) -> str:
        return self.mgr._lang()

    # ------------------------------------------------------------- speaking

    def _states(self) -> Any:
        return getattr(self.hass, "states", None)

    def _tts_entities(self) -> list[str]:
        st = self._states()
        if st is None:
            return []
        return sorted(
            str(s.entity_id)
            for s in st.async_all("tts")
            if getattr(s, "state", "") != "unavailable"
        )

    def _player_via(self, entity_id: str) -> str:
        try:
            from homeassistant.helpers import entity_registry as er

            ent = er.async_get(self.hass).async_get(entity_id)
            return str(getattr(ent, "platform", "") or "")
        except Exception:
            return ""

    def _is_airplay_target(self, target: VoiceTarget) -> bool:
        if target.kind != KIND_MEDIA_PLAYER:
            return False
        via = self._player_via(target.id).lower()
        hay = f"{target.id} {target.name}".lower()
        return via == "apple_tv" or "homepod" in hay or "airplay" in hay

    async def _media_player(self, t: VoiceTarget, text: str, lang: str) -> dict[str, Any]:
        st = self._states()
        state = st.get(t.id) if st is not None else None
        if state is None:
            raise SpeakError("not_found")
        if getattr(state, "state", "") == "unavailable":
            raise SpeakError("unavailable")
        tts = self.cfg.tts_entity or next(iter(self._tts_entities()), "")
        if not tts:
            raise SpeakError("no_tts")
        via = self._player_via(t.id).lower()
        is_airplay = via == "apple_tv" or "homepod" in f"{t.id} {t.name}".lower()
        svc = self.hass.services
        first: Exception | None = None

        # Route 1: Music Assistant AirPlay 2 announcement with cached media source.
        if via == "music_assistant" and svc.has_service("music_assistant", "play_announcement"):
            try:
                t0 = time.monotonic()
                ms_id = _generate_tts_media_source_id(self.hass, tts, text, lang, cache=True)
                tts_ms = round((time.monotonic() - t0) * 1000)
                t1 = time.monotonic()
                await svc.async_call(
                    "music_assistant",
                    "play_announcement",
                    {"entity_id": t.id, "url": ms_id},
                    blocking=True,
                )
                play_ms = round((time.monotonic() - t1) * 1000)
                return {
                    "method": "music_assistant.play_announcement",
                    "tts_ms": tts_ms,
                    "play_ms": play_ms,
                }
            except Exception as e:
                first = e
                _LOG.debug(
                    "music_assistant.play_announcement on %s failed: %s",
                    t.id,
                    type(e).__name__,
                )

        # Route 2: Pre-warmed cached local-file apple_tv HomePod TTS (chunked, announce=True).
        if via == "apple_tv" and svc.has_service("media_player", "play_media"):
            chunks = split_tts_chunks(text) or [text]
            tts_s = 0.0
            play_s = 0.0
            try:
                for chunk in chunks:
                    t0 = time.monotonic()
                    ms_id = _generate_tts_media_source_id(self.hass, tts, chunk, lang, cache=True)
                    await _prewarm_tts_audio(self.hass, ms_id)
                    tts_s += time.monotonic() - t0
                    t1 = time.monotonic()
                    await svc.async_call(
                        "media_player",
                        "play_media",
                        {
                            "entity_id": t.id,
                            "media_content_id": ms_id,
                            "media_content_type": "music",
                            "announce": True,
                        },
                        blocking=True,
                    )
                    play_s += time.monotonic() - t1
                return {
                    "method": "apple_tv.local_file",
                    "tts_ms": round(tts_s * 1000),
                    "play_ms": round(play_s * 1000),
                }
            except Exception as e:
                first = e
                _LOG.debug(
                    "apple_tv local_file play_media on %s failed: %s",
                    t.id,
                    type(e).__name__,
                )
                hint = airplay_access_hint(type(e).__name__, str(e))
                raise SpeakError("tts_failed").with_hint(hint) from None

        # Route 3: Standard tts.speak with cache=True for Cast/Sonos/DLNA/ESPHome.
        if svc.has_service("tts", "speak"):
            try:
                t0 = time.monotonic()
                await svc.async_call("tts", "speak", {
                    "entity_id": tts, "media_player_entity_id": t.id, "message": text,
                    "cache": True}, blocking=True)
                return {
                    "method": "tts.speak",
                    "tts_ms": 0,
                    "play_ms": round((time.monotonic() - t0) * 1000),
                }
            except Exception as e:
                first = e
                _LOG.debug("tts.speak on %s failed: %s", t.id, type(e).__name__)
        if svc.has_service("media_player", "play_media"):
            try:
                t0 = time.monotonic()
                await svc.async_call("media_player", "play_media", {
                    "entity_id": t.id, "media_content_type": "music",
                    "media_content_id": f"media-source://tts/{tts}?message={quote(text, safe='')}",
                    "extra": {"announce": True}}, blocking=True)
                return {
                    "method": "play_media",
                    "tts_ms": 0,
                    "play_ms": round((time.monotonic() - t0) * 1000),
                }
            except Exception as e:
                first = first or e
                _LOG.debug("play_media on %s failed: %s", t.id, type(e).__name__)
        if first is not None:
            hint = airplay_access_hint(type(first).__name__, str(first)) if is_airplay else ""
            raise SpeakError("tts_failed").with_hint(hint)
        raise SpeakError("no_service")

    async def _xiaoai(self, t: VoiceTarget, text: str, lang: str) -> str:
        from ..services import speaker_call

        hub, rt = self.mgr.hub, self.mgr.rt
        if hub.device(t.id) is None:
            raise SpeakError("not_found")
        await hub.ensure_spec(t.id)
        try:
            siid, aiid, params = speaker_call(hub.spec_for(t.id), text, "play", False)
        except HomeAssistantError:
            raise SpeakError("no_text_action") from None
        res = await rt.async_action(t.id, siid, aiid, tuple(params))
        code = res.get("code", 0) if isinstance(res, dict) else 0
        if not is_write_ok(code):
            raise SpeakError("device_refused")
        return "play-text"

    async def speak(self, text: str, *, kind: str = KIND_ANSWER, lang: str | None = None,
                    only: VoiceTarget | None = None, force: bool = False) -> dict[str, Any]:
        spoken = strip_emoji(text) if self.mgr.cfg.get("strip_emoji") else text
        return await self.speaker.say(
            self.cfg, spoken, lang or self.lang, kind=kind, only=only, force=force
        )

    def spawn_answer(self, text: str, lang: str | None) -> None:
        """Speak an AI answer in the background (typed commands only; never delays the answer)."""
        if not text:
            return
        ov = _SPEAK_OVERRIDE.get()
        speak_flag, only_target = ov if ov is not None else (None, None)
        if speak_flag is False:
            return
        force = speak_flag is True
        if force or self.cfg.enabled:
            self.mgr._spawn(self._safe(text, KIND_ANSWER, lang, only=only_target, force=force))

    async def speak_alert(self, text: str) -> None:
        if text and self.cfg.enabled:
            await self._safe(text, KIND_ALERT, None)

    async def _safe(
        self,
        text: str,
        kind: str,
        lang: str | None,
        *,
        only: VoiceTarget | None = None,
        force: bool = False,
    ) -> None:
        try:
            await self.speak(text, kind=kind, lang=lang, only=only, force=force)
        except Exception as e:                      # speaking must never break a command
            _LOG.debug("spoken %s failed: %s", kind, type(e).__name__)

    async def test(self, target_id: str | None = None) -> dict[str, Any]:
        cfg = self.cfg
        only = None
        if target_id:
            only = next((t for t in cfg.targets if t.id == target_id), None)
            if only is None:
                raise KeyError(target_id)
        text = TEST_TEXT["zh" if self.lang == "zh" else "en"]
        res = await self.speaker.say(cfg, text, self.lang, kind=KIND_TEST, only=only)
        attempts = res.get("attempts") or []
        chosen = (
            next((a for a in attempts if a.get("ok")), None)
            or (attempts[0] if attempts else {})
        )
        err = "" if res.get("ok") else str(chosen.get("error") or res.get("skipped") or "failed")
        hint = str(
            chosen.get("hint")
            or next((a.get("hint") for a in attempts if a.get("hint")), "")
            or ""
        )
        if not res.get("ok") and not hint:
            checked = [only] if only is not None else list(cfg.targets)
            if any(self._is_airplay_target(tg) for tg in checked):
                hint = airplay_access_hint(err)
        return {
            **res,
            "method": str(chosen.get("method") or ""),
            "tts_ms": int(chosen.get("tts_ms") or 0),
            "play_ms": int(chosen.get("play_ms") or 0),
            "error": err,
            "hint": hint,
        }

    # ----------------------------------------------------------- settings

    def set(self, raw: Any) -> VoiceConfig:
        cfg = parse_voice(raw, strict=True)
        stored = cfg.to_dict()
        update_opt = getattr(self.mgr, "_update_ai_option", None)
        if callable(update_opt):
            update_opt("voice", stored)
        else:
            from .control import ai_options

            ai = {**ai_options(self.mgr.rt.entry.options), "voice": stored}
            update_entry_options(self.hass, self.mgr.rt.entry, ai=ai)
            self.mgr.cfg["voice"] = stored
        return cfg

    def candidates(self) -> dict[str, Any]:
        """Return candidate media players, XiaoAI speakers, and TTS entities for the AI page."""
        players: list[dict[str, Any]] = []
        st = self._states()
        if st is not None:
            try:
                from homeassistant.helpers import entity_registry as er

                reg = er.async_get(self.hass)
            except Exception:
                reg = None
            for s in sorted(st.async_all("media_player"), key=lambda x: str(x.entity_id)):
                eid = str(s.entity_id)
                ent = reg.async_get(eid) if reg is not None else None
                via = str(getattr(ent, "platform", "") or "")
                if via == DOMAIN:
                    continue                        # UniHome's own speakers: use the XiaoAI list
                attrs = getattr(s, "attributes", None) or {}
                name = clean_text(attrs.get("friendly_name") or eid, 40)
                hint = _kind_hint(eid, via, name, attrs)
                players.append({
                    "id": eid,
                    "name": name,
                    "via": clean_text(via, 30),
                    "state": str(getattr(s, "state", "")),
                    "kind_hint": hint,
                    "recommended": hint == "homepod_ma",
                })
                if len(players) >= MAX_CANDIDATES:
                    break
            if any(p["kind_hint"] == "homepod_ma" for p in players):
                rank = {"homepod_ma": 0, "homepod_atv": 2}
                players.sort(key=lambda p: (rank.get(p["kind_hint"], 1), p["id"]))
        xiaoai = []
        hub = self.mgr.hub
        for did, info in hub.devices.items():
            spec = hub.spec_for(did)
            if spec is not None and spec.services_named("intelligent-speaker"):
                xiaoai.append({"did": did, "name": clean_text(info.name or info.model or did, 40)})
                if len(xiaoai) >= MAX_CANDIDATES:
                    break
        return {
            "media_players": players,
            "xiaoai": xiaoai,
            "tts": self._tts_entities()[:MAX_CANDIDATES],
        }

    def payload(self) -> dict[str, Any]:
        return {
            "voice": self.cfg.to_dict(),
            "candidates": self.candidates(),
            "last": self.speaker.last,
            "pipeline": self.mgr.pipeline.status(),
            "stt": self.mgr.stt_cfg.to_public_dict(),
            "tts": self.mgr.tts_cfg.to_public_dict(),
            "task": self.mgr.task_cfg.to_public_dict(),
            "task_supported": bool(importlib.util.find_spec("homeassistant.components.ai_task")),
            "presets": preset_payload(),
        }


__all__ = ["SPEAK_SOURCES", "AiVoice", "speak_override"]
