"""HA glue for spoken AI answers and steward alerts (core in ``unihome/ai/voice.py``).

Backends:

* ``media_player``: ``tts.speak`` on the chosen player (works for HomePod through ``apple_tv`` or
  Music Assistant, and for Nest / cast), then ``media_player.play_media`` with a TTS media
  source as the second method. Services are called with ``blocking=True`` so a failure is seen.
* ``xiaoai``: the speaker's own ``play-text`` action (the same call as ``unihome.intelligent_speaker``).

Nothing is logged except debug lines without the text. Voice is off until the user turns it on.
"""
from __future__ import annotations

import importlib.util
import logging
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
    parse_voice,
)
from unihome.core.types import is_write_ok

from .._util import update_entry_options
from ..const import DOMAIN

_LOG = logging.getLogger(__name__)
_MISSING = object()

MAX_CANDIDATES = 60
SPEAK_SOURCES = frozenset({"panel", "service"})   # typed commands; Assist voice already speaks itself


def _now_hhmm() -> str:
    try:
        from homeassistant.util import dt as dt_util

        return dt_util.now().strftime("%H:%M")
    except Exception:
        import time

        return time.strftime("%H:%M")


class AiVoice:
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
        out = []
        for s in st.async_all("tts"):
            if getattr(s, "state", "") != "unavailable":
                out.append(str(s.entity_id))
        return sorted(out)

    async def _media_player(self, t: VoiceTarget, text: str, lang: str) -> str:
        st = self._states()
        state = st.get(t.id) if st is not None else None
        if state is None:
            raise SpeakError("not_found")
        if getattr(state, "state", "") == "unavailable":
            raise SpeakError("unavailable")
        tts = self.cfg.tts_entity or next(iter(self._tts_entities()), "")
        if not tts:
            raise SpeakError("no_tts")
        svc = self.hass.services
        first: Exception | None = None
        if svc.has_service("tts", "speak"):
            try:
                await svc.async_call("tts", "speak", {
                    "entity_id": tts, "media_player_entity_id": t.id, "message": text,
                    "cache": False}, blocking=True)
                return "tts.speak"
            except Exception as e:
                first = e
                _LOG.debug("tts.speak on %s failed: %s", t.id, type(e).__name__)
        if svc.has_service("media_player", "play_media"):
            try:
                await svc.async_call("media_player", "play_media", {
                    "entity_id": t.id, "media_content_type": "music",
                    "media_content_id": f"media-source://tts/{tts}?message={quote(text, safe='')}",
                    "extra": {"announce": True}}, blocking=True)
                return "play_media"
            except Exception as e:
                first = first or e
                _LOG.debug("play_media on %s failed: %s", t.id, type(e).__name__)
        if first is not None:
            raise SpeakError("tts_failed")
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
                    only: VoiceTarget | None = None) -> dict[str, Any]:
        spoken = strip_emoji(text) if self.mgr.cfg.get("strip_emoji") else text
        return await self.speaker.say(self.cfg, spoken, lang or self.lang, kind=kind, only=only)

    def spawn_answer(self, text: str, lang: str | None) -> None:
        """Speak an AI answer in the background (typed commands only; never delays the answer)."""
        if text and self.cfg.enabled:
            self.mgr._spawn(self._safe(text, KIND_ANSWER, lang))

    async def speak_alert(self, text: str) -> None:
        if text and self.cfg.enabled:
            await self._safe(text, KIND_ALERT, None)

    async def _safe(self, text: str, kind: str, lang: str | None) -> None:
        try:
            await self.speak(text, kind=kind, lang=lang)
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
        return await self.speaker.say(cfg, text, self.lang, kind=KIND_TEST, only=only)

    # ----------------------------------------------------------- settings

    def set(self, raw: Any) -> VoiceConfig:
        cfg = parse_voice(raw, strict=True)
        from .control import ai_options

        ai = {**ai_options(self.mgr.rt.entry.options), "voice": cfg.to_dict()}
        update_entry_options(self.hass, self.mgr.rt.entry, ai=ai)
        self.mgr.cfg["voice"] = cfg.to_dict()
        return cfg

    def candidates(self) -> dict[str, Any]:
        """What the page can offer: media players (with their integration), XiaoAI speakers, TTS."""
        players: list[dict[str, str]] = []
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
                players.append({"id": eid, "name": clean_text(attrs.get("friendly_name") or eid, 40),
                                "via": clean_text(via, 30), "state": str(getattr(s, "state", ""))})
                if len(players) >= MAX_CANDIDATES:
                    break
        xiaoai = []
        hub = self.mgr.hub
        for did, info in hub.devices.items():
            spec = hub.spec_for(did)
            if spec is not None and spec.services_named("intelligent-speaker"):
                xiaoai.append({"did": did, "name": clean_text(info.name or info.model or did, 40)})
        return {"media_players": players, "xiaoai": xiaoai[:MAX_CANDIDATES],
                "tts": self._tts_entities()[:MAX_CANDIDATES]}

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


__all__ = ["AiVoice", "SPEAK_SOURCES"]
