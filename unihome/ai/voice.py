"""Spoken AI answers and steward alerts on chosen speakers. No Home Assistant imports.

The user picks targets in the AI page, in a fallback order:

* ``media_player``: any HA media player (HomePod through ``apple_tv`` or Music Assistant,
  Nest and other cast devices). The HA glue speaks through ``tts.speak`` and falls back to
  ``media_player.play_media`` with a TTS media source.
* ``xiaoai``: a XiaoAI speaker known to UniHome, spoken through its own ``play-text`` action.

Mode ``first`` stops at the first target that worked (the fallback order); ``all`` speaks on
every target. Everything is off by default. Spoken text is cut to 300 characters; it is never
logged or stored. Alerts have a quiet-hours window, a repeat guard and a rate limit.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .catalog import clean_text, is_zh

KIND_MEDIA_PLAYER = "media_player"
KIND_XIAOAI = "xiaoai"
KINDS = (KIND_MEDIA_PLAYER, KIND_XIAOAI)
MODES = ("first", "all")
KIND_ANSWER = "answer"
KIND_ALERT = "alert"
KIND_TEST = "test"

MAX_TARGETS = 8
MAX_SPEAK = 300
TTS_CHUNK_MIN = 25
TTS_CHUNK_MAX = 40
ATTEMPT_TIMEOUT_S = 25.0          # a HomePod over AirPlay can take a while to wake
ALERT_REPEAT_S = 3600.0           # the same alert text is not spoken again within an hour
MAX_ALERTS = 64
RATE_PER_MIN = 6
_SENTENCE_SPLIT_RE: re.Pattern[str] | None = None
_CLAUSE_SPLIT_RE: re.Pattern[str] | None = None
_AIRPLAY_ACCESS_HINT = (
    "AirPlay failed or timed out. Check Apple Home -> Home Settings -> "
    "Speakers & TV Access -> Anyone on Same Network (no password), or switch to Music Assistant."
)
_AIRPLAY_HINT_TRIGGERS = (
    "timeout", "operationtimeouterror", "connectionlosterror", "blockedstateerror",
    "protocolerror", "authenticationerror", "access", "password", "pin", "pair",
    "not allowed", "forbidden", "unauthorized", "stream_failed", "tts_failed",
)
_MP_ID: re.Pattern[str] | None = None
_TTS_ID: re.Pattern[str] | None = None
_HHMM: re.Pattern[str] | None = None
_XIAOAI_ID: re.Pattern[str] | None = None


def _voice_res() -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    global _MP_ID, _TTS_ID, _HHMM, _XIAOAI_ID
    if _MP_ID is None:
        _MP_ID = re.compile(r"^media_player\.[a-z0-9_]{1,80}\Z")
        _TTS_ID = re.compile(r"^tts\.[a-z0-9_]{1,80}\Z")
        _HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)\Z")
        _XIAOAI_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}\Z")
    assert _TTS_ID is not None and _HHMM is not None and _XIAOAI_ID is not None
    return _MP_ID, _TTS_ID, _HHMM, _XIAOAI_ID

TEST_TEXT = {"zh": "这是 UniHome AI 的语音测试。", "en": "This is a UniHome AI voice test."}


class VoiceError(ValueError):
    """Bad voice settings."""

    __slots__ = ()


class SpeakError(Exception):
    """One target could not speak; ``code`` is a short machine word."""

    __slots__ = ("code", "hint")

    def __init__(self, code: str, *, hint: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.hint = hint

    def with_hint(self, hint: str) -> SpeakError:
        self.hint = hint
        return self


def airplay_access_hint(err_code: str, detail: str = "") -> str:
    """Return a safe Apple Home AirPlay access hint when an error/timeout matches."""
    hay = f"{err_code} {detail}".lower()
    if any(tok in hay for tok in _AIRPLAY_HINT_TRIGGERS):
        return _AIRPLAY_ACCESS_HINT
    return ""


def _slice_piece(piece: str, max_chars: int) -> list[str]:
    if len(piece) <= max_chars:
        return [piece]
    global _CLAUSE_SPLIT_RE
    if _CLAUSE_SPLIT_RE is None:
        _CLAUSE_SPLIT_RE = re.compile(r"([^，,、\s]+[，,、\s]*)")
    parts = [p.strip() for p in _CLAUSE_SPLIT_RE.findall(piece) if p.strip()]
    out: list[str] = []
    for p in parts:
        while len(p) > max_chars:
            out.append(p[:max_chars])
            p = p[max_chars:].lstrip()
        if p:
            out.append(p)
    return out


def split_tts_chunks(
    text: str,
    *,
    min_chars: int = TTS_CHUNK_MIN,
    max_chars: int = TTS_CHUNK_MAX,
) -> list[str]:
    """Split text on sentence boundaries into ~25-40 char chunks for reliable AirPlay streaming."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    global _SENTENCE_SPLIT_RE
    if _SENTENCE_SPLIT_RE is None:
        _SENTENCE_SPLIT_RE = re.compile(r"([^。！？.!?;；]+[。！？.!?;；]*)")
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.findall(cleaned) if s.strip()] or [cleaned]
    pieces: list[str] = []
    for s in sentences:
        pieces.extend(_slice_piece(s, max_chars))
    chunks: list[str] = []
    buf = ""
    for piece in pieces:
        if not buf:
            buf = piece
            continue
        sep = " " if buf[-1].isascii() and buf[-1].isalnum() and piece[0].isascii() else ""
        candidate = f"{buf}{sep}{piece}"
        if len(candidate) <= max_chars or (len(buf) < min_chars and len(candidate) <= max_chars + 4):
            buf = candidate
        else:
            chunks.append(buf)
            buf = piece
    if buf:
        chunks.append(buf)
    return chunks


@dataclass(frozen=True, slots=True)
class VoiceTarget:
    kind: str
    id: str                          # media_player entity id, or the XiaoAI device did
    name: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id, "name": self.name}


@dataclass(slots=True)
class VoiceConfig:
    enabled: bool = False
    targets: list[VoiceTarget] = field(default_factory=list)
    mode: str = "first"
    speak_answers: bool = True
    speak_alerts: bool = True
    tts_entity: str = ""
    quiet_from: str = ""
    quiet_to: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"enabled": self.enabled, "targets": [t.to_dict() for t in self.targets],
                             "mode": self.mode, "speak_answers": self.speak_answers,
                             "speak_alerts": self.speak_alerts, "tts_entity": self.tts_entity}
        d["quiet"] = {"from": self.quiet_from, "to": self.quiet_to}
        return d


def _target(raw: Any, strict: bool) -> VoiceTarget | None:
    def bad(msg: str) -> None:
        if strict:
            raise VoiceError(msg)

    if not isinstance(raw, Mapping):
        bad("a target must be an object")
        return None
    kind, tid = raw.get("kind"), raw.get("id")
    if kind not in KINDS:
        bad(f"target kind must be one of {list(KINDS)}")
        return None
    if not isinstance(tid, str) or not tid.strip() or len(tid) > 64:
        bad("a target needs an id")
        return None
    tid = tid.strip()
    mp_id, _tts_id, _hhmm, xiaoai_id = _voice_res()
    if kind == KIND_MEDIA_PLAYER and not mp_id.match(tid):
        bad("a media player id looks like media_player.living_room")
        return None
    if kind == KIND_XIAOAI and not xiaoai_id.match(tid):
        bad("a XiaoAI target needs a device id")
        return None
    name = raw.get("name")
    return VoiceTarget(kind, tid, clean_text(name, 40) if isinstance(name, str) else "")


def parse_voice(raw: Any, *, strict: bool = False) -> VoiceConfig:
    """Stored ``options["ai"]["voice"]`` (or the panel's form) -> :class:`VoiceConfig`.

    Stored data is read leniently (a bad entry is dropped); ``strict`` is for user input and
    raises :class:`VoiceError`.
    """
    cfg = VoiceConfig()
    if raw is None:
        return cfg
    if not isinstance(raw, Mapping):
        if strict:
            raise VoiceError("voice settings must be an object")
        return cfg
    known = {"enabled", "targets", "mode", "speak_answers", "speak_alerts", "tts_entity", "quiet"}
    if strict and set(raw) - known:
        raise VoiceError(f"unknown voice settings {sorted(str(k)[:20] for k in set(raw) - known)}")
    for key in ("enabled", "speak_answers", "speak_alerts"):
        if key in raw:
            if not isinstance(raw[key], bool):
                if strict:
                    raise VoiceError(f"{key} must be true or false")
                continue
            setattr(cfg, key, raw[key])
    mode = raw.get("mode", "first")
    if mode not in MODES:
        if strict:
            raise VoiceError(f"mode must be one of {list(MODES)}")
        mode = "first"
    cfg.mode = mode
    _mp_id, tts_id, hhmm_re, _xiaoai_id = _voice_res()
    tts = raw.get("tts_entity", "")
    if tts in (None, ""):
        cfg.tts_entity = ""
    elif isinstance(tts, str) and tts_id.match(tts):
        cfg.tts_entity = tts
    elif strict:
        raise VoiceError("tts_entity looks like tts.edge_tts")
    targets = raw.get("targets", [])
    if not isinstance(targets, list) or (strict and len(targets) > MAX_TARGETS):
        if strict:
            raise VoiceError(f"targets must be a list of at most {MAX_TARGETS}")
        targets = []
    seen: set[tuple[str, str]] = set()
    for t in targets[:MAX_TARGETS]:
        tg = _target(t, strict)
        if tg is not None and (tg.kind, tg.id) not in seen:
            seen.add((tg.kind, tg.id))
            cfg.targets.append(tg)
    quiet = raw.get("quiet")
    if isinstance(quiet, Mapping):
        a, b = quiet.get("from", ""), quiet.get("to", "")
        if a in ("", None) and b in ("", None):
            pass
        elif isinstance(a, str) and isinstance(b, str) and hhmm_re.match(a) and hhmm_re.match(b):
            cfg.quiet_from, cfg.quiet_to = a, b
        elif strict:
            raise VoiceError("quiet hours need from and to as HH:MM")
    elif quiet is not None and strict:
        raise VoiceError("quiet must be an object")
    return cfg


def in_quiet(cfg: VoiceConfig, hhmm: str) -> bool:
    """Is ``hhmm`` (local time, ``HH:MM``) inside the quiet window (it may cross midnight)?"""
    a, b = cfg.quiet_from, cfg.quiet_to
    if not a or not b or a == b:
        return False
    return a <= hhmm < b if a < b else (hhmm >= a or hhmm < b)


Backend = Callable[[VoiceTarget, str, str], Awaitable[str | Mapping[str, Any]]]


class Speaker:
    """Speak one line on the configured targets through per-kind backends.

    A backend is ``async (target, text, lang) -> method`` and raises :class:`SpeakError` (or
    anything else, reported by its type name only) when the target could not speak.
    """

    __slots__ = (
        "_alerts",
        "_window",
        "attempt_timeout_s",
        "backends",
        "clock",
        "last",
        "local_hhmm",
        "rate_per_min",
        "repeat_s",
    )

    def __init__(
        self,
        backends: Mapping[str, Backend],
        *,
        clock: Callable[[], float] = time.monotonic,
        local_hhmm: Callable[[], str] = lambda: time.strftime("%H:%M"),
        attempt_timeout_s: float = ATTEMPT_TIMEOUT_S,
        rate_per_min: int = RATE_PER_MIN,
        repeat_s: float = ALERT_REPEAT_S,
    ) -> None:
        self.backends = dict(backends)
        self.clock = clock
        self.local_hhmm = local_hhmm
        self.attempt_timeout_s = float(attempt_timeout_s)
        self.rate_per_min = int(rate_per_min)
        self.repeat_s = float(repeat_s)
        self._window: deque[float] = deque()
        self._alerts: dict[str, float] = {}
        self.last: dict[str, Any] | None = None

    def _gate(self, cfg: VoiceConfig, kind: str, text: str, *, force: bool = False) -> str:
        if kind == KIND_TEST:
            return ""
        if not force:
            if not cfg.enabled:
                return "voice_off"
            if kind == KIND_ANSWER and not cfg.speak_answers:
                return "answers_off"
        if kind == KIND_ALERT:
            if not cfg.speak_alerts:
                return "alerts_off"
            if in_quiet(cfg, self.local_hhmm()):
                return "quiet_hours"
            now = self.clock()
            for k in [k for k, t in self._alerts.items() if now - t >= self.repeat_s]:
                del self._alerts[k]
            if text in self._alerts:
                return "repeat"
        now = self.clock()
        while self._window and now - self._window[0] >= 60.0:
            self._window.popleft()
        if len(self._window) >= self.rate_per_min:
            return "rate_limit"
        return ""

    async def _one(self, t: VoiceTarget, text: str, lang: str) -> dict[str, Any]:
        row: dict[str, Any] = {"kind": t.kind, "id": t.id, "ok": False, "method": "", "error": ""}
        backend = self.backends.get(t.kind)
        if backend is None:
            row["error"] = "no_backend"
            return row
        try:
            res = await asyncio.wait_for(backend(t, text, lang), self.attempt_timeout_s)
            if isinstance(res, Mapping):
                row["method"] = str(res.get("method") or "")
                row["tts_ms"] = int(res.get("tts_ms") or 0)
                row["play_ms"] = int(res.get("play_ms") or 0)
                if res.get("hint"):
                    row["hint"] = str(res["hint"])
            else:
                row["method"] = str(res)
            row["ok"] = True
        except TimeoutError:
            row["error"] = "timeout"
        except SpeakError as e:
            row["error"] = e.code
            if e.hint:
                row["hint"] = e.hint
        except asyncio.CancelledError:
            raise
        except Exception as e:                       # reported by type only, never the message
            row["error"] = clean_text(type(e).__name__, 40)
        return row

    async def say(self, cfg: VoiceConfig, text: str, lang: str | None, *, kind: str = KIND_ANSWER,
                  only: VoiceTarget | None = None, force: bool = False) -> dict[str, Any]:
        """Speak ``text``. Returns ``{"ok", "skipped", "attempts"}``; never raises."""
        line = clean_text(text, MAX_SPEAK)
        lg = "zh" if is_zh(lang) else "en"
        out: dict[str, Any] = {"ok": False, "skipped": "", "attempts": []}
        targets = [only] if only is not None else list(cfg.targets)
        why = (
            "empty"
            if not line
            else ("no_targets" if not targets else self._gate(cfg, kind, line, force=force))
        )
        if why:
            out["skipped"] = why
            self.last = {"ok": False, "skipped": why, "kind": kind}
            return out
        if kind != KIND_TEST:
            self._window.append(self.clock())
        if kind == KIND_ALERT:
            self._alerts.pop(line, None)
            self._alerts[line] = self.clock()
            while len(self._alerts) > MAX_ALERTS:
                del self._alerts[next(iter(self._alerts))]
        for t in targets:
            row = await self._one(t, line, lg)
            out["attempts"].append(row)
            if row["ok"]:
                out["ok"] = True
                if cfg.mode == "first" or only is not None:
                    break
        self.last = {"ok": out["ok"], "kind": kind, "skipped": "",
                     "attempts": [{k: a[k] for k in ("kind", "id", "ok", "error")}
                                  for a in out["attempts"]]}
        return out


def alert_text(res: Mapping[str, Any]) -> str:
    """The line worth speaking after a steward run, or ``""`` (nothing happened, or an error)."""
    if res.get("error"):
        return ""
    if res.get("done") or res.get("pending_confirm"):
        return str(res.get("answer") or "")
    return ""


__all__ = [
    "ALERT_REPEAT_S",
    "ATTEMPT_TIMEOUT_S",
    "KINDS",
    "KIND_ALERT",
    "KIND_ANSWER",
    "KIND_MEDIA_PLAYER",
    "KIND_TEST",
    "KIND_XIAOAI",
    "MAX_SPEAK",
    "MAX_TARGETS",
    "MODES",
    "TEST_TEXT",
    "TTS_CHUNK_MAX",
    "TTS_CHUNK_MIN",
    "SpeakError",
    "Speaker",
    "VoiceConfig",
    "VoiceError",
    "VoiceTarget",
    "airplay_access_hint",
    "alert_text",
    "in_quiet",
    "parse_voice",
    "split_tts_chunks",
]
