"""docs/voice.md names every error code and websocket command the voice code really uses."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "voice.md").read_text(encoding="utf-8")


def test_every_speak_error_code_is_documented():
    src = (ROOT / "custom_components" / "unihome" / "ai" / "voice.py").read_text(encoding="utf-8")
    core = (ROOT / "unihome" / "ai" / "voice.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'SpeakError\("([a-z_]+)"\)', src)) | {"timeout"}
    gates = set(re.findall(r'return "([a-z_]+)"', core.split("def _gate")[1].split("async def _one")[0]))
    assert {"not_found", "unavailable", "no_tts", "tts_failed", "no_text_action", "device_refused"} <= codes
    for c in sorted(codes | gates):
        if c in ("no_service", "voice_off", "answers_off", "alerts_off"):
            continue                       # setup states the page already shows, not failures
        assert f"`{c}`" in DOC, c


def test_every_voice_command_and_pipeline_warning_is_documented():
    from custom_components.unihome.ws.ai import AI_COMMANDS

    names = {
        c._ws_command
        for c in AI_COMMANDS
        if "voice" in c._ws_command or "pipeline" in c._ws_command or "shortcut" in c._ws_command
    }
    assert len(names) == 7
    for n in names:
        assert f"`{n}`" in DOC, n
    from unihome.ai import pipeline

    for w in (pipeline.W_NO_STT, pipeline.W_NO_TTS, pipeline.W_STT_LANG, pipeline.W_TTS_LANG):
        assert w in DOC, w


def test_the_stored_settings_line_matches_the_code():
    from unihome.ai.voice import VoiceConfig

    for key in VoiceConfig().to_dict():
        assert f"`{key}`" in DOC, key
