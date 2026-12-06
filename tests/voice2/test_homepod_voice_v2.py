"""Tests for Lane 1E: HomePod Voice v2, entity mixin, pipeline preferred, audit fixes, and Shortcuts."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from types import SimpleNamespace

import pytest
from homeassistant.components import tts as ha_tts
from homeassistant.components.conversation import ConversationInput
from homeassistant.core import Context, User
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from custom_components.unihome.ai.pipeline import HaPipelines
from custom_components.unihome.ai.voice_audit import (
    apply_voice_alias_fixes,
    audit_voice_readiness,
    build_shortcut_recipes,
)
from custom_components.unihome.bridges.xiaoai import _BridgeMinaClient
from custom_components.unihome.conversation import UniHomeConversationAgent
from custom_components.unihome.tts import UniHomeTtsEntity
from tests.voice2.conftest import (  # noqa: F401
    DOMAIN,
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
from unihome.ai.speech import TaskConfig, TtsConfig, SttConfig
from unihome.ai.voice import split_tts_chunks
from unihome.core.types import PropKey
from unihome.voice.mina import MinaDevice, Record


async def _wait_tasks(rt):
    while rt.ai._tasks:
        await asyncio.gather(*list(rt.ai._tasks), return_exceptions=True)


def test_tts_supported_voices_is_sync_callback_and_mixin_attrs(harness):
    entry = SimpleNamespace(entry_id="e_tts", runtime_data=None)
    ent = UniHomeTtsEntity(entry)
    assert ent.has_entity_name is False
    assert ent.should_poll is False
    assert ent.unique_id == "e_tts_ai_tts"
    assert ent.supported_options == [ha_tts.ATTR_VOICE]
    voices = ent.async_get_supported_voices("zh-CN")
    assert isinstance(voices, list) and len(voices) > 0
    assert not asyncio.iscoroutine(voices)


async def test_conversation_handle_message_chat_log_and_continue_conversation(harness, session, fake_ai):
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    agent = UniHomeConversationAgent(entry)
    assert agent.unique_id == f"{entry.entry_id}_ai_agent"
    assert agent.has_entity_name is False and agent.should_poll is False
    assert agent.supported_features == 1

    recorded: list[tuple[str, str]] = []
    cl_mod = types.ModuleType("homeassistant.components.conversation.chat_log")

    class _AssistantContent:
        def __init__(self, *, agent_id: str, content: str) -> None:
            self.agent_id = agent_id
            self.content = content

    cl_mod.AssistantContent = _AssistantContent
    orig_cl = sys.modules.get("homeassistant.components.conversation.chat_log")
    sys.modules["homeassistant.components.conversation.chat_log"] = cl_mod
    try:
        chat_log = SimpleNamespace(
            conversation_id="conv-q",
            async_add_assistant_content_without_tools=lambda c: recorded.append((c.agent_id, c.content)),
        )
        fake_ai.reply({"actions": [], "reply": "你想打开哪一盏灯？"})
        res_q = await agent._async_handle_message(
            ConversationInput(text="开灯", language="zh-Hans", conversation_id="conv-q"),
            chat_log,
        )
        assert res_q.continue_conversation is True
        assert recorded[-1][1] == "你想打开哪一盏灯?"

        fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}], "reply": "ok"})
        res_ok = await agent._async_handle_message(
            ConversationInput(text="打开台灯", language="zh-Hans", conversation_id="conv-q"),
            chat_log,
        )
        assert res_ok.continue_conversation is False
    finally:
        if orig_cl is None:
            sys.modules.pop("homeassistant.components.conversation.chat_log", None)
        else:
            sys.modules["homeassistant.components.conversation.chat_log"] = orig_cl


async def test_conversation_pending_confirm_sets_continue_conversation(harness, session, fake_ai, monkeypatch):
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    agent = UniHomeConversationAgent(entry)

    async def fake_cmd(*_a, **_kw):
        return {
            "answer": "有 1 项需要确认,请在 UniHome 页面确认。",
            "pending_confirm": [{"did": "d_lock"}],
            "error": None,
        }

    monkeypatch.setattr(rt.ai, "command", fake_cmd)
    res = await agent._async_handle_message(
        ConversationInput(text="开锁", language="zh-Hans", conversation_id="c2"),
        None,
    )
    assert res.continue_conversation is True


def test_split_tts_chunks_sentence_boundaries():
    text = (
        "客厅灯已打开。卧室空调已设为二十六度！阳台窗户目前处于关闭状态；"
        "空气净化器正在自动运行，请放心休息。"
    )
    chunks = split_tts_chunks(text)
    assert len(chunks) >= 2
    assert all(len(c) <= 44 for c in chunks)
    assert "".join(chunks) == text


async def test_voice_routes_music_assistant_apple_tv_and_cast(harness, session, fake_ai, media, monkeypatch):
    reg = er.async_get(harness.hass)
    reg.async_get_or_create("media_player", "music_assistant", "ma1", suggested_object_id="hp_ma")
    reg.async_get_or_create("media_player", "apple_tv", "atv1", suggested_object_id="hp_atv")
    reg.async_get_or_create("media_player", "cast", "cast1", suggested_object_id="nest_mini")

    media.states.set("media_player.hp_ma", "idle", friendly_name="Living HomePod")
    media.states.set("media_player.hp_atv", "idle", friendly_name="Living HomePod")
    media.states.set("media_player.nest_mini", "idle", friendly_name="Nest Mini")
    media.states.set("tts.edge_tts", "unknown")

    ma_calls: list[dict] = []

    async def handle_ma(call):
        ma_calls.append(dict(call.data))

    harness.hass.services.async_register("music_assistant", "play_announcement", handle_ma)

    prewarmed: list[str] = []
    monkeypatch.setattr(
        ha_tts,
        "generate_media_source_id",
        lambda hass_, msg, engine=None, language=None, cache=None: (
            f"media-source://tts/{engine}?message={msg}&cache={str(cache).lower()}"
        ),
        raising=False,
    )

    async def fake_get_audio(hass_, ms_id):
        prewarmed.append(ms_id)
        return ("mp3", b"audio")

    monkeypatch.setattr(ha_tts, "async_get_media_source_audio", fake_get_audio, raising=False)

    entry, rt = await setup_home(
        harness,
        session,
        fake_ai,
        ai=ai_on(
            fake_ai,
            voice={
                "enabled": True,
                "mode": "all",
                "tts_entity": "tts.edge_tts",
                "targets": [
                    {"kind": "media_player", "id": "media_player.hp_ma", "name": "MA HomePod"},
                    {"kind": "media_player", "id": "media_player.hp_atv", "name": "ATV HomePod"},
                    {"kind": "media_player", "id": "media_player.nest_mini", "name": "Nest Mini"},
                ],
            },
        ),
    )

    # Candidates tag kind_hint and recommend Music Assistant ahead of duplicate apple_tv HomePod.
    cands = rt.ai.voice.candidates()["media_players"]
    by_id = {c["id"]: c for c in cands}
    assert by_id["media_player.hp_ma"]["kind_hint"] == "homepod_ma"
    assert by_id["media_player.hp_ma"]["recommended"] is True
    assert by_id["media_player.hp_atv"]["kind_hint"] == "homepod_atv"
    assert by_id["media_player.nest_mini"]["kind_hint"] == "nest_cast"
    ids = [c["id"] for c in cands]
    assert ids.index("media_player.hp_ma") < ids.index("media_player.hp_atv")

    # Route 1: Music Assistant play_announcement.
    r1 = await rt.ai.voice.test("media_player.hp_ma")
    assert r1["ok"] is True
    assert r1["method"] == "music_assistant.play_announcement"
    assert {"ok", "method", "tts_ms", "play_ms", "error", "hint"} <= set(r1)
    assert ma_calls and ma_calls[0]["entity_id"] == "media_player.hp_ma"
    assert "cache=true" in ma_calls[0]["url"]

    # Route 2: Pre-warmed cached local-file apple_tv HomePod TTS with chunking and top-level announce=True.
    long_msg = (
        "客厅灯已打开。卧室空调已设为二十六度！阳台窗户目前处于关闭状态；"
        "空气净化器正在自动运行，请放心休息。"
    )
    r2 = await rt.ai.voice.speak(
        long_msg,
        lang="zh",
        only=rt.ai.voice.cfg.targets[1],
    )
    assert r2["ok"] is True
    assert r2["attempts"][0]["method"] == "apple_tv.local_file"
    assert len(prewarmed) >= 2
    pm_calls = media.of("media_player.play_media")
    assert len(pm_calls) == len(prewarmed)
    assert all(c.get("announce") is True and c.get("media_content_type") == "music" for c in pm_calls)

    # Route 3: Standard tts.speak with cache=True for Cast.
    r3 = await rt.ai.voice.test("media_player.nest_mini")
    assert r3["ok"] is True and r3["method"] == "tts.speak"
    assert media.of("tts.speak")[-1]["cache"] is True

    # AirPlay access hint on apple_tv failure/timeout.
    media.fail_for["media_player.play_media"] = {"media_player.hp_atv"}
    r_err = await rt.ai.voice.test("media_player.hp_atv")
    assert r_err["ok"] is False
    assert r_err["error"] == "tts_failed"
    assert "Speakers & TV Access -> Anyone on Same Network" in r_err["hint"]


async def test_pipeline_set_preferred(harness, session, fake_ai, ws, monkeypatch):
    from tests.voice2.test_pipeline import HOME, _P, _Store, register_agent

    pipes = [_P(p) for p in HOME]
    store = _Store(pipes)
    preferred_calls: list[str] = []

    def set_pref(pid: str) -> None:
        preferred_calls.append(pid)
        store.preferred = pid

    store.async_set_preferred_item = set_pref
    mod = types.ModuleType("homeassistant.components.assist_pipeline")
    mod.DOMAIN = "assist_pipeline"
    mod.async_get_pipelines = lambda hass_: list(store.items)

    async def update(hass_, pipeline, **kw):
        pipeline.data.update(kw)

    mod.async_update_pipeline = update
    sub = types.ModuleType("homeassistant.components.assist_pipeline.pipeline")
    sub.KEY_ASSIST_PIPELINE = "assist_pipeline_key"
    mod.pipeline = sub
    monkeypatch.setitem(sys.modules, "homeassistant.components.assist_pipeline", mod)
    monkeypatch.setitem(sys.modules, "homeassistant.components.assist_pipeline.pipeline", sub)
    import homeassistant.components as comps

    monkeypatch.setattr(comps, "assist_pipeline", mod, raising=False)

    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    register_agent(harness, entry)
    harness.hass.data["assist_pipeline_key"] = SimpleNamespace(pipeline_store=store)

    _c, _i, res = await ws("unihome/ai_pipeline_create", set_preferred=True)
    assert res["preferred"] is True
    assert preferred_calls == [res["id"]]
    assert HaPipelines(harness.hass).preferred() == "a"


async def test_voice_audit_apply_fixes_shortcuts_and_ws(harness, session, fake_ai, media, ws):
    devs = dr.async_get(harness.hass)
    areas = ar.async_get(harness.hass)
    reg = er.async_get(harness.hass)

    entry, rt = await setup_home(
        harness,
        session,
        fake_ai,
        ai=ai_on(fake_ai, voice={"enabled": True, "targets": [{"kind": "media_player", "id": "media_player.lr_hp"}]}),
    )
    # Use light_info "1001" -> rename device in HA device_registry to "客厅台灯" in area "客厅".
    room = areas.async_get_or_create("客厅")
    ha_dev = devs.async_get_device({(DOMAIN, "1001")})
    assert ha_dev is not None
    ha_dev.name_by_user = "客厅台灯"
    devs.async_update_device(ha_dev.id, area_id=room.id)
    ent_entry = reg.async_get_or_create("light", DOMAIN, "1001_light_2", suggested_object_id="1001_light_2")
    eid = ent_entry.entity_id
    reg.async_update_entity(eid, aliases=["旧别名"])

    # Default audit keeps redaction & exact keys; include_entities adds entity_id + aliases.
    plain = audit_voice_readiness(rt)
    assert "alias_fixes" not in plain
    assert plain["room_prefix_aliases"] == [{"room": "客厅", "name": "客厅台灯", "suggested_alias": "台灯"}]

    _c, _i, audited = await ws("unihome/ai_voice_audit")
    assert audited["alias_fixes"][0]["entity_id"] == eid
    assert audited["alias_fixes"][0]["aliases"] == ["旧别名"]
    assert audited["room_prefix_aliases"][0]["entity_id"] == eid

    # One-click alias fix via WS.
    _c, _i, fixed = await ws("unihome/ai_voice_fix")
    assert fixed["count"] == 1
    assert fixed["updated"][0]["alias"] == "台灯"
    assert set(reg.async_get(eid).aliases) == {"旧别名", "台灯"}

    # Non-UniHome entity is skipped cleanly.
    other = reg.async_get_or_create("light", "hue", "h1", suggested_object_id="hue_1")
    res_skip = apply_voice_alias_fixes(harness.hass, rt, [{"entity_id": other.entity_id, "alias": "Hue"}])
    assert res_skip["count"] == 0 and res_skip["skipped"][0]["reason"] == "not_unihome"

    # Shortcut recipes via helper and WS.
    recipes = build_shortcut_recipes(harness.hass, rt, room="客厅", speaker="media_player.lr_hp")
    assert recipes["iphone_assist"]["steps"]
    assert recipes["homepod_personal_request"]["payload"] == {
        "text": "{{text}}",
        "area": "客厅",
        "speaker": "media_player.lr_hp",
    }
    assert json.loads(recipes["homepod_personal_request"]["json"])["area"] == "客厅"
    assert "unihome.ai_command" in recipes["homekit_local_yaml"]

    _c, _i, ws_recipes = await ws("unihome/ai_shortcut_recipes", room="客厅", speaker="media_player.lr_hp")
    assert ws_recipes["homepod_personal_request"]["payload"]["speaker"] == "media_player.lr_hp"

    # Admin only for all 3 new commands.
    for cmd in ("unihome/ai_voice_audit", "unihome/ai_voice_fix", "unihome/ai_shortcut_recipes"):
        _c, _i, err = await ws(cmd, admin=False)
        assert err[0] == "unauthorized"


async def test_ai_command_service_speaker_area_speak_and_non_admin_opt_in(harness, session, fake_ai, media):
    areas = ar.async_get(harness.hass)
    devs = dr.async_get(harness.hass)
    reg = er.async_get(harness.hass)

    room = areas.async_get_or_create("Bedroom")
    reg.async_get_or_create("media_player", "cast", "c_bed", suggested_object_id="bedroom_speaker")
    bed_dev = devs.async_get_or_create(config_entry_id="other", identifiers={("cast", "c_bed")}, name="Bedroom Speaker")
    devs.async_update_device(bed_dev.id, area_id=room.id)
    reg.async_update_entity("media_player.bedroom_speaker", device_id=bed_dev.id, area_id=room.id)
    media.states.set("media_player.bedroom_speaker", "idle", friendly_name="Bedroom Speaker")
    media.states.set("tts.edge_tts", "unknown")

    entry, rt = await setup_home(
        harness,
        session,
        fake_ai,
        ai=ai_on(fake_ai, voice={"enabled": False}),
    )

    # Non-admin denied by default.
    harness.hass.auth.users["kid"] = User("kid", is_admin=False)
    with pytest.raises(Unauthorized):
        await harness.hass.services.async_call(
            DOMAIN,
            "ai_command",
            {"text": "turn on desk lamp"},
            context=Context(user_id="kid"),
            return_response=True,
        )

    # Opt-in allow_non_admin_service lets household member invoke safe commands & injects Area context.
    rt.ai.cfg["allow_non_admin_service"] = True
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}], "reply": "Done"})
    res = await harness.hass.services.async_call(
        DOMAIN,
        "ai_command",
        {"text": "is lamp ok", "area": "Bedroom", "speak": True},
        context=Context(user_id="kid"),
        return_response=True,
    )
    await _wait_tasks(rt)
    assert res["done"]
    assert "Area: Bedroom" in fake_ai.requests[-1]["messages"][0]["content"]
    assert media.of("tts.speak")[-1]["media_player_entity_id"] == "media_player.bedroom_speaker"

    # speak=False suppresses speaking even if voice is globally enabled.
    rt.ai.cfg["voice"] = {"enabled": True, "targets": [{"kind": "media_player", "id": "media_player.bedroom_speaker"}]}
    media.calls.clear()
    await harness.hass.services.async_call(
        DOMAIN,
        "ai_command",
        {"text": "turn off desk lamp", "speak": False},
        context=Context(user_id="kid"),
        return_response=True,
    )
    await _wait_tasks(rt)
    assert rt.hub.cached(PropKey("1001", 2, 1)).value is False
    assert media.calls == []


async def test_bridge_mina_client_preserves_records_on_cloud_null_and_speech_configs():
    assert not hasattr(_BridgeMinaClient, "last_records")

    class _FakeSession:
        def __init__(self, payloads):
            self.payloads = list(payloads)

        def request(self, *_a, **_kw):
            body = json.dumps(self.payloads.pop(0)).encode("utf-8")

            class _Content:
                def __init__(self, data: bytes) -> None:
                    self._data = data

                async def read(self, _n: int) -> bytes:
                    chunk, self._data = self._data, b""
                    return chunk

            class _Resp:
                status = 200

                def __init__(self, data: bytes) -> None:
                    self.content = _Content(data)

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_exc):
                    return False

            return _Resp(body)

    class _FakeTokens:
        async def available(self):
            return True

        async def token(self, *, refresh=False):
            return SimpleNamespace(user_id="u1", service_token="st1")

    sess = _FakeSession([
        {"code": 0, "data": {"records": [{"time": 100, "query": "管家开灯", "answers": []}]}},
        {"code": 0, "data": None},
    ])
    client = _BridgeMinaClient(sess, _FakeTokens())
    dev = MinaDevice(device_id="m1", hardware="LX06", miot_did="3001", name="XiaoAI")
    first = await client.conversations(dev, limit=2)
    second = await client.conversations(dev, limit=2)
    assert first == [Record(time_ms=100, query="管家开灯", answer="")]
    assert second == first

    stt_pub = SttConfig(enabled=True, api_key="secret").to_public_dict()
    tts_pub = TtsConfig(enabled=True, api_key="secret").to_public_dict()
    task_pub = TaskConfig(enabled=True, api_key="k1", image_api_key="k2").to_public_dict()
    assert stt_pub["api_key"] == "***" and stt_pub["key_set"] is True
    assert tts_pub["api_key"] == "***" and tts_pub["key_set"] is True
    assert task_pub["api_key"] == "***" and task_pub["image_api_key"] == "***" and task_pub["image_key_set"] is True
