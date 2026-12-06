"""Spoken answers and steward alerts through the real HA glue, fake media players and loopback AI."""
from __future__ import annotations

import pytest

from custom_components.unihome.ai.voice import SPEAK_SOURCES
from tests.ha.conftest import FakeConnection
from tests.voice2.conftest import (  # noqa: F401  (fixtures)
    DOMAIN,
    FakeMedia,
    ai_on,
    fake_ai,
    harness,
    hass,
    media,
    session,
    setup_home,
    spec_loader,
    ws,
)

HP = {"kind": "media_player", "id": "media_player.ke_ting", "name": "HomePod"}
NEST = {"kind": "media_player", "id": "media_player.nest_hub"}
XA = {"kind": "xiaoai", "id": "sp1"}


def _players(media):
    media.states.set("media_player.ke_ting", "idle", friendly_name="客厅 HomePod")
    media.states.set("media_player.nest_hub", "idle", friendly_name="Nest Hub")
    media.states.set("tts.edge_tts", "unknown")


def _lamp_on(fake_ai):
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}],
                   "reply": "ok", "reason": "test"})


async def _drain(hass):
    await hass.async_block_till_done()
    for t in list(getattr(hass, "_tasks", ())):
        await t


async def _wait_tasks(rt):
    import asyncio

    while rt.ai._tasks:
        await asyncio.gather(*list(rt.ai._tasks), return_exceptions=True)


async def test_voice_is_off_and_silent_by_default(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    assert rt.ai.voice.cfg.enabled is False
    _lamp_on(fake_ai)
    out = await rt.ai.command("开灯", lang="zh", source="panel")
    await _wait_tasks(rt)
    assert out["done"] and media.calls == []
    assert "voice" not in rt.ai.cfg or not rt.ai.cfg["voice"].get("enabled")


async def test_typed_command_answer_is_spoken_on_the_first_target(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [HP, NEST], "tts_entity": "tts.edge_tts"}))
    _lamp_on(fake_ai)
    out = await rt.ai.command("开灯", lang="zh", source="service")
    await _wait_tasks(rt)
    speak = media.of("tts.speak")
    assert len(speak) == 1 and speak[0]["media_player_entity_id"] == "media_player.ke_ting"
    assert speak[0]["entity_id"] == "tts.edge_tts" and speak[0]["message"] == out["answer"]
    assert "已完成" in speak[0]["message"]
    assert media.of("media_player.play_media") == []


@pytest.mark.parametrize("source,dry", [("conversation", False), ("steward", False),
                                        ("xiaoai", False), ("panel", True)])
async def test_only_typed_commands_are_spoken(harness, session, fake_ai, media, source, dry):
    assert SPEAK_SOURCES == {"panel", "service"}
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [HP]}))
    _lamp_on(fake_ai)
    await rt.ai.command("开灯", lang="zh", source=source, dry_run=dry)
    await _wait_tasks(rt)
    assert media.calls == []        # Assist already speaks its own answer; previews stay quiet


async def test_fallback_to_play_media_then_next_target(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [HP, NEST]}))
    # tts.speak fails on the HomePod only; play_media then also fails on it; the Nest takes over
    media.fail_for["tts.speak"] = {"media_player.ke_ting"}
    media.fail_for["media_player.play_media"] = {"media_player.ke_ting"}
    res = await rt.ai.voice.speak("Hello & welcome 你好")
    assert res["ok"]
    assert [(a["id"], a["ok"], a["error"]) for a in res["attempts"]] == [
        ("media_player.ke_ting", False, "tts_failed"), ("media_player.nest_hub", True, "")]
    assert res["attempts"][1]["method"] == "tts.speak"
    # the first target was tried with both methods, in order
    first = [(c[0], c[1]) for c in media.calls[:2]]
    assert first == [("tts", "speak"), ("media_player", "play_media")]
    pm = media.of("media_player.play_media")[0]
    assert pm["media_content_id"].startswith("media-source://tts/tts.edge_tts?message=Hello%20%26%20welcome")
    assert pm["media_content_type"] == "music" and pm["extra"] == {"announce": True}


async def test_play_media_second_method_succeeds(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [HP]}))
    media.fail["tts.speak"] = RuntimeError("apple_tv timeout")
    res = await rt.ai.voice.speak("hi", lang="en")
    assert res["ok"] and res["attempts"][0]["method"] == "play_media"


async def test_target_problems_are_reported_not_raised(harness, session, fake_ai, media):
    media.states.set("media_player.off", "unavailable")
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "mode": "all", "targets": [
            {"kind": "media_player", "id": "media_player.gone"},
            {"kind": "media_player", "id": "media_player.off"},
            {"kind": "media_player", "id": "media_player.nest_hub"},
            {"kind": "xiaoai", "id": "nope"}]}))
    media.states.set("media_player.nest_hub", "idle")          # no TTS entity anywhere yet
    res = await rt.ai.voice.speak("hi")
    assert [a["error"] for a in res["attempts"]] == ["not_found", "unavailable", "no_tts", "not_found"]
    assert res["ok"] is False and media.calls == []


async def test_xiaoai_speaks_through_play_text(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [XA, HP]}))
    t = harness.transports[next(iter(harness.transports))]
    res = await rt.ai.voice.speak("晚上好", lang="zh")
    assert res["ok"] and res["attempts"][0]["method"] == "play-text"
    a = t.actions[-1]
    assert (a.siid, a.aiid, list(a.params)) == (5, 1, ["晚上好"]) and media.calls == []


async def test_xiaoai_without_text_action_falls_through(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [
            {"kind": "xiaoai", "id": "1001"}, HP]}))       # the lamp has no speaker service
    res = await rt.ai.voice.speak("hi")
    assert res["attempts"][0]["error"] == "no_text_action" and res["ok"]
    assert media.of("tts.speak")


async def test_steward_alert_spoken_once_and_only_for_news(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, steward=True, voice={"enabled": True, "targets": [HP]}))
    # a run that changes something: spoken
    _lamp_on(fake_ai)
    await rt.ai._steward_run()
    assert len(media.of("tts.speak")) == 1
    # nothing to do: silent
    fake_ai.reply({"actions": [], "reply": "all fine"})
    rt.ai.executor._last_by_did.clear()
    await rt.ai._steward_run()
    assert len(media.of("tts.speak")) == 1
    # the AI service is down: an error is not an alert
    fake_ai.reply("not json")
    await rt.ai._steward_run()
    assert len(media.of("tts.speak")) == 1
    # the very same alert again within the hour is not repeated
    rt.ai.executor._last_by_did.clear()
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": False}],
                   "reply": "x", "reason": "t"})
    await rt.ai._steward_run()
    n = len(media.of("tts.speak"))
    rt.ai.executor._last_by_did.clear()
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": False}],
                   "reply": "x", "reason": "t"})
    await rt.ai._steward_run()
    assert len(media.of("tts.speak")) == n


async def test_steward_alert_respects_voice_off(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, steward=True, voice={"enabled": False, "targets": [HP]}))
    _lamp_on(fake_ai)
    await rt.ai._steward_run()
    assert media.calls == []


async def test_a_failing_speaker_never_breaks_the_command(harness, session, fake_ai, media):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": True, "targets": [HP]}))
    media.fail["tts.speak"] = RuntimeError("boom")
    media.fail["media_player.play_media"] = RuntimeError("boom")
    _lamp_on(fake_ai)
    out = await rt.ai.command("开灯", lang="zh", source="panel")
    await _wait_tasks(rt)
    assert out["done"] and rt.ai.voice.speaker.last["ok"] is False


# ------------------------------------------------------------------ websocket


async def test_ws_voice_get_set_and_candidates(harness, session, fake_ai, media, ws):
    from homeassistant.helpers import entity_registry as er

    _players(media)
    reg = er.async_get(harness.hass)
    reg.async_get_or_create("media_player", "apple_tv", "a1", suggested_object_id="ke_ting")
    reg.async_get_or_create("media_player", "music_assistant", "m1", suggested_object_id="nest_hub")
    reg.async_get_or_create("media_player", DOMAIN, "u1", suggested_object_id="own")
    media.states.set("media_player.own", "idle")
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    _c, _i, got = await ws("unihome/ai_voice_get")
    assert got["voice"]["enabled"] is False and got["voice"]["targets"] == []
    cands = got["candidates"]
    assert [(p["id"], p["via"]) for p in cands["media_players"]] == [
        ("media_player.ke_ting", "apple_tv"), ("media_player.nest_hub", "music_assistant")]
    assert cands["media_players"][0]["name"] == "客厅 HomePod"
    assert cands["xiaoai"] == [{"did": "sp1", "name": "Living speaker"}]
    assert cands["tts"] == ["tts.edge_tts"]
    _c, _i, res = await ws("unihome/ai_voice_set", voice={
        "enabled": True, "mode": "all", "targets": [HP, XA], "tts_entity": "tts.edge_tts"})
    assert res["voice"]["enabled"] and [t["id"] for t in res["voice"]["targets"]] == [
        "media_player.ke_ting", "sp1"]
    assert entry.options["ai"]["voice"]["mode"] == "all"
    # the other AI settings keep it, and a reload still has it
    _c, _i, _ = await ws("unihome/ai_settings_set", options={"ai_steward": False})
    assert entry.options["ai"]["voice"]["mode"] == "all"
    assert rt.ai.voice.cfg.enabled
    await harness.hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.ai.voice.cfg.targets[1].id == "sp1"


async def test_ws_voice_set_rejects_bad_input(harness, session, fake_ai, media, ws):
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    for bad in ({"targets": [{"kind": "media_player", "id": "light.x"}]}, {"mode": "x"},
                {"unknown": 1}, {"enabled": 1}):
        _c, _i, err = await ws("unihome/ai_voice_set", voice=bad)
        assert err[0] == "invalid_voice", bad
    assert "voice" not in entry.options.get("ai", {})


async def test_ws_voice_test_button(harness, session, fake_ai, media, ws):
    _players(media)
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(
        fake_ai, voice={"enabled": False, "targets": [HP, NEST]}))
    # the test works even while spoken answers are off
    _c, _i, res = await ws("unihome/ai_voice_test")
    assert res["ok"] and media.of("tts.speak")[0]["message"] == "This is a UniHome AI voice test."
    # one chosen target, in Chinese when the UI language is Chinese
    harness.hass.config.language = "zh-Hans"
    media.calls.clear()
    _c, _i, res = await ws("unihome/ai_voice_test", target="media_player.nest_hub")
    assert [a["id"] for a in res["attempts"]] == ["media_player.nest_hub"]
    assert media.of("tts.speak")[0]["message"] == "这是 UniHome AI 的语音测试。"
    _c, _i, err = await ws("unihome/ai_voice_test", target="media_player.unsaved")
    assert err[0] == "not_found"
    _c, _i, err = await ws("unihome/ai_voice_test", target="x" * 100)
    assert err[0] == "invalid_format"
    # a test with nothing saved says so
    entry2_cfg = {"voice": {"enabled": True, "targets": []}}
    await ws("unihome/ai_voice_set", voice=entry2_cfg["voice"])
    _c, _i, res = await ws("unihome/ai_voice_test")
    assert res["ok"] is False and res["skipped"] == "no_targets"


async def test_ws_voice_is_admin_only_and_needs_ai(harness, session, fake_ai, media, ws):
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    for t, kw in (("unihome/ai_voice_get", {}), ("unihome/ai_voice_set", {"voice": {}}),
                  ("unihome/ai_voice_test", {})):
        _c, _i, err = await ws(t, admin=False, **kw)
        assert err[0] == "unauthorized"
    conn = FakeConnection()
    from custom_components.unihome.ws.ai import ws_ai_voice_get

    harness.hass.config_entries.entries.clear()
    ws_ai_voice_get(harness.hass, conn, {"id": 1, "type": "unihome/ai_voice_get"})
    assert conn.errors[1][0] == "not_loaded"
