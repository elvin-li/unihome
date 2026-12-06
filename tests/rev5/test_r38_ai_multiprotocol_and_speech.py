"""Multi-protocol AI, conversation memory, STT, TTS, and AI Task clean-room verification."""
from __future__ import annotations

import base64
import io
import json
import logging
import sys
import types
import wave
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from tests.ai1.conftest import Clock
from tests.ha.conftest import FakeConnection, harness, hass, light_info, plug_info, spec_loader, ws  # noqa: F401
from tests.voice2.conftest import DOMAIN, FakeMedia, ai_on, fake_ai, media, session, setup_home  # noqa: F401
from unihome.ai.client import ChatClient, extract_json, strip_emoji, strip_thinking
from unihome.ai.pipeline import plan_pipeline
from unihome.ai.presets import preset_payload, resolve_protocol, voices_for_endpoint
from unihome.ai.service import AiService, build_messages
from unihome.ai.speech import SpeechError, SttClient, TtsClient, parse_stt, parse_task, parse_tts, pcm_to_wav

ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-test-secret-key-9999"


def test_strip_thinking_strip_emoji_and_extract_json() -> None:
    raw = '<think>Consider {"actions": [{"device": "bad"}]}</think>\nSure! ```json\n{"actions": [], "reply": "ok"}\n```'
    assert strip_thinking(raw).startswith("Sure!")
    assert extract_json(raw) == {"actions": [], "reply": "ok"}
    unclosed = 'Hello<thought>internal draft {"x": 1}'
    assert strip_thinking(unclosed) == "Hello"
    assert strip_emoji("客厅灯已打开💡✨😊") == "客厅灯已打开"


def test_presets_and_protocol_resolution() -> None:
    assert resolve_protocol("auto", "https://api.anthropic.com") == "anthropic"
    assert resolve_protocol("auto", "https://proxy.example/v1/messages") == "anthropic"
    assert resolve_protocol("auto", "http://127.0.0.1:11434") == "ollama"
    assert resolve_protocol("auto", "http://127.0.0.1:11434/v1") == "openai"
    assert resolve_protocol("auto", "https://api.deepseek.com/v1") == "openai"
    assert resolve_protocol("ollama", "https://custom.local/v1") == "ollama"
    presets = preset_payload()
    ids = {p["id"] for p in presets}
    assert {"custom", "openai", "deepseek", "siliconflow", "anthropic", "ollama"} <= ids
    assert any(v[0].startswith("FunAudioLLM/") for v in voices_for_endpoint("https://api.siliconflow.cn/v1"))


async def test_anthropic_ollama_and_image_protocols(session, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.DEBUG)
    seen: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
    png_sample = b"\x89PNG\r\n\x1a\nfake-png"

    async def handle(req: web.Request) -> web.Response:
        body: Any = None
        if req.method == "POST":
            body = await req.json()
        seen.append((req.method, req.path, body, dict(req.headers)))
        if req.path == "/v1/messages":
            return web.json_response({
                "content": [
                    {"type": "thinking", "thinking": "hidden plan"},
                    {"type": "text", "text": '{"actions": [], "reply": "claude ok"}'},
                ]
            })
        if req.path == "/v1/models":
            return web.json_response({"data": [{"id": "claude-sonnet-4-20250514"}]})
        if req.path == "/api/tags":
            return web.json_response({"models": [{"name": "qwen2.5:7b"}]})
        if req.path == "/api/chat":
            return web.json_response({"message": {"content": "ollama ok"}})
        if req.path == "/v1/images/generations":
            return web.json_response({
                "data": [{"b64_json": base64.b64encode(png_sample).decode("ascii"), "revised_prompt": "lamp"}]
            })
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    try:
        ant = ChatClient(
            session,
            f"{base}/v1",
            api_key=SECRET,
            model="claude-sonnet-4-20250514",
            protocol="anthropic",
            max_tokens=512,
            extra_headers={"X-Custom": "safe-val"},
        )
        assert await ant.models() == ["claude-sonnet-4-20250514"]
        res = await ant.chat_json([
            {"role": "system", "content": "sys prompt"},
            {"role": "user", "content": [
                {"type": "text", "text": "describe"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ]},
        ])
        assert res == {"actions": [], "reply": "claude ok"}
        _m, _p, ant_body, ant_hdr = seen[-1]
        assert ant_hdr["x-api-key"] == SECRET and ant_hdr["X-Custom"] == "safe-val"
        assert ant_body["system"] == "sys prompt" and ant_body["max_tokens"] == 512
        assert ant_body["messages"][0]["content"][1]["source"]["type"] == "base64"

        oll = ChatClient(session, f"{base}/v1", model="qwen2.5:7b", protocol="ollama", max_tokens=256)
        assert await oll.models() == ["qwen2.5:7b"]
        out = await oll.chat(
            [{"role": "user", "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBBB"}},
            ]}],
            response_format={"type": "json_object"},
        )
        assert out == "ollama ok"
        _m, _p, oll_body, _h = seen[-1]
        assert oll_body["options"]["num_predict"] == 256
        assert oll_body["format"] == "json"
        assert oll_body["messages"][0]["images"] == ["BBBB"]

        img_client = ChatClient(session, f"{base}/v1", api_key=SECRET, model="dall-e-3")
        raw_img, mime, revised = await img_client.generate_image("draw a lamp")
        assert raw_img == png_sample and mime == "image/png" and revised == "lamp"
    finally:
        await runner.cleanup()

    assert SECRET not in caplog.text
    assert "safe-val" not in caplog.text


async def test_memory_context_and_assist_conversation(harness, session, fake_ai) -> None:  # noqa: F811
    from homeassistant.components.conversation import ConversationInput
    from homeassistant.helpers import area_registry as ar, device_registry as dr

    entry, rt = await setup_home(
        harness,
        session,
        fake_ai,
        ai={**ai_on(fake_ai), "history_turns": 2, "strip_emoji": True},
    )
    devs = dr.async_get(harness.hass)
    areas = ar.async_get(harness.hass)
    room = areas.async_get_or_create("客厅")
    room.floor_id = "f1"
    sat = devs.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "sat1")}, name="Sat")
    sat.area_id = room.id
    # Provide floor_registry in stubs dynamically then restore.
    floor_mod = types.ModuleType("homeassistant.helpers.floor_registry")
    floor_mod.async_get = lambda _h: types.SimpleNamespace(
        async_get_floor=lambda fid: types.SimpleNamespace(name="二楼") if fid == "f1" else None
    )
    sys.modules["homeassistant.helpers.floor_registry"] = floor_mod
    try:
        agent = next(e for e in harness.hass.config_entries.entities[entry.entry_id]
                     if type(e).__name__ == "UniHomeConversationAgent")
        fake_ai.reply({"actions": [], "reply": "你好💡"})
        r1 = await agent.async_process(ConversationInput(
            text="你好", language="zh-Hans", conversation_id="conv-1", device_id=sat.id
        ))
        assert r1.response.speech["plain"]["speech"] == "你好"
        sys_msg = fake_ai.requests[0]["messages"][0]["content"]
        assert "CONTEXT:" in sys_msg and "Area: 客厅" in sys_msg and "Floor: 二楼" in sys_msg
        # DEVICES must stay intact as the tail of system prompt.
        assert json.loads(sys_msg.split("DEVICES: ", 1)[1])[0]["name"] == "Desk Lamp"

        fake_ai.reply({"actions": [], "reply": "明白"})
        await agent.async_process(ConversationInput(
            text="那现在呢", language="zh-Hans", conversation_id="conv-1", device_id=sat.id
        ))
        msgs = fake_ai.requests[1]["messages"]
        assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
        assert msgs[1]["content"] == "你好" and msgs[2]["content"] == "你好"
    finally:
        sys.modules.pop("homeassistant.helpers.floor_registry", None)

    # Dry run and steward stay stateless; TTL expires history cleanly.
    clk = Clock()
    svc = AiService(
        client=lambda: None,
        catalog=lambda: rt.ai.catalog(),
        executor=rt.ai.executor,
        clock=clk,
        history_turns=2,
    )
    svc.memory.append("s1", "q1", "a1")
    assert len(svc.memory.get("s1")) == 2
    clk.advance(700)
    assert svc.memory.get("s1") == []
    assert build_messages("hi", rt.ai.catalog(), "en")[0]["content"].endswith(rt.ai.catalog().text)


async def test_speech_clients_and_ha_stt_tts_entities(harness, session, fake_ai, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.DEBUG)
    wav_bytes, fname, ctype = pcm_to_wav(b"\x01\x00" * 160, sample_rate=16000, channels=1)
    assert fname == "audio.wav" and ctype == "audio/wav" and wav_bytes[:4] == b"RIFF"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (16000, 1, 2)

    captured_stt: dict[str, Any] = {}
    captured_tts: list[dict[str, Any]] = []
    audio_out = b"ID3-fake-mp3-data"

    async def speech_handler(req: web.Request) -> web.Response:
        if req.path == "/v1/audio/transcriptions":
            reader = await req.multipart()
            fields: dict[str, Any] = {}
            while True:
                part = await reader.next()
                if part is None:
                    break
                data = await part.read()
                fields[part.name] = len(data) if part.name == "file" else data.decode("utf-8")
            captured_stt.update(fields)
            return web.json_response({"text": "<think>ok</think>打开客厅灯"})
        if req.path == "/v1/audio/speech":
            body = await req.json()
            captured_tts.append(body)
            return web.Response(body=audio_out, content_type="audio/mpeg")
        return web.Response(status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", speech_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    sp_base = f"http://127.0.0.1:{port}/v1"

    try:
        stt_c = SttClient(session, sp_base, api_key=SECRET, model="whisper-1", language="zh")
        assert await stt_c.transcribe(b"\x00\x01" * 100) == "打开客厅灯"
        assert captured_stt["model"] == "whisper-1" and captured_stt["language"] == "zh"

        tts_c = TtsClient(session, sp_base, api_key=SECRET, model="tts-1", voice="alloy", strip_emoji_flag=True)
        fmt, raw_audio = await tts_c.synthesize("晚安🌙")
        assert fmt == "mp3" and raw_audio == audio_out
        assert captured_tts[0]["input"] == "晚安"

        # Test HA STT & TTS entity integration.
        entry, rt = await setup_home(
            harness,
            session,
            fake_ai,
            ai={
                **ai_on(fake_ai),
                "stt": {"enabled": True, "base_url": sp_base, "api_key": SECRET, "model": "whisper-1"},
                "tts": {"enabled": True, "base_url": sp_base, "api_key": SECRET, "model": "tts-1", "voice": "nova"},
            },
        )
        from homeassistant.components import stt as ha_stt, tts as ha_tts

        stt_ent = next(e for e in harness.hass.config_entries.entities[entry.entry_id]
                       if type(e).__name__ == "UniHomeSttEntity")
        tts_ent = next(e for e in harness.hass.config_entries.entities[entry.entry_id]
                       if type(e).__name__ == "UniHomeTtsEntity")

        async def _audio_gen():
            yield b"\x00\x01" * 120

        res = await stt_ent.async_process_audio_stream(ha_stt.SpeechMetadata(language="zh-CN"), _audio_gen())
        assert res.result == ha_stt.SpeechResultState.SUCCESS and res.text == "打开客厅灯"

        ext, blob = await tts_ent.async_get_tts_audio("客厅灯开了", "zh-CN", {ha_tts.ATTR_VOICE: "echo"})
        assert ext == "mp3" and blob == audio_out and captured_tts[-1]["voice"] == "echo"
        voices = await tts_ent.async_get_supported_voices("zh-CN")
        assert voices and any(v.voice_id == "nova" for v in voices)

        # Failed speech calls stay quiet (nothing emitted above DEBUG).
        caplog.clear()
        rt.ai.set_stt({"enabled": True, "base_url": "http://127.0.0.1:9/v1", "model": "whisper-1"})
        rt.ai.set_tts({"enabled": True, "base_url": "http://127.0.0.1:9/v1", "model": "tts-1"})
        err_stt = await stt_ent.async_process_audio_stream(ha_stt.SpeechMetadata(language="zh-CN"), _audio_gen())
        err_tts = await tts_ent.async_get_tts_audio("hello", "en", {})
        assert err_stt.result == ha_stt.SpeechResultState.ERROR and err_tts == (None, None)
        assert not [r for r in caplog.records if r.levelno > logging.DEBUG]
    finally:
        await runner.cleanup()

    assert SECRET not in caplog.text
    assert "打开客厅灯" not in caplog.text
    assert "客厅灯开了" not in caplog.text


async def test_ai_task_entity_native_ha_2026_9(harness, session, fake_ai, tmp_path) -> None:  # noqa: F811
    from homeassistant.components import ai_task as ha_ai_task

    from custom_components.unihome import ai_task as ai_task_mod

    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    rt.ai.set_task({"enabled": True, "image_model": "dall-e-3"})
    ents: list[Any] = []
    await ai_task_mod.async_setup_entry(harness.hass, entry, ents.extend)
    assert len(ents) == 1
    ent = ents[0]
    ent.hass = harness.hass
    assert ent.supported_features & ha_ai_task.AITaskEntityFeature.GENERATE_IMAGE

    img_file = tmp_path / "snap.png"
    img_file.write_bytes(b"png-bytes")
    att = types.SimpleNamespace(mime_type="image/png", path=img_file)
    fake_ai.reply('<think>plan</think>{"room": "living", "ok": true}')
    task = types.SimpleNamespace(instructions="Inspect snapshot", structure=object(), attachments=[att])
    chat_log = types.SimpleNamespace(conversation_id="c-task")
    res = await ent._async_generate_data(task, chat_log)
    assert res.data == {"room": "living", "ok": True} and res.conversation_id == "c-task"
    assert fake_ai.requests[-1]["messages"][1]["content"][1]["type"] == "image_url"

    # Image generation task against loopback images/generations server.
    png_bytes = b"\x89PNG\r\n\x1a\ntask-image"

    async def img_handler(req: web.Request) -> web.Response:
        return web.json_response({
            "data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii"), "revised_prompt": "desk"}]
        })

    app = web.Application()
    app.router.add_post("/v1/images/generations", img_handler)
    img_runner = web.AppRunner(app)
    await img_runner.setup()
    img_site = web.TCPSite(img_runner, "127.0.0.1", 0)
    await img_site.start()
    img_port = img_site._server.sockets[0].getsockname()[1]
    try:
        rt.ai.set_task({
            "enabled": True,
            "image_base_url": f"http://127.0.0.1:{img_port}/v1",
            "image_model": "dall-e-3",
        })
        img_task = types.SimpleNamespace(instructions="Draw a desk lamp")
        img_res = await ent._async_generate_image(img_task, chat_log)
        assert img_res.image_data == png_bytes and img_res.mime_type == "image/png"
        assert img_res.model == "dall-e-3" and img_res.revised_prompt == "desk"
    finally:
        await img_runner.cleanup()


async def test_lazy_forwarding_ws_secret_mask_pipeline_and_diag(harness, session, fake_ai, media, ws) -> None:  # noqa: F811
    from custom_components.unihome.diagnostics import async_get_config_entry_diagnostics

    media.states.set("media_player.ke_ting", "idle", friendly_name="Living")
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    # Only conversation exists initially (STT/TTS/AI Task off).
    names = {type(e).__name__ for e in harness.hass.config_entries.entities[entry.entry_id]}
    assert "UniHomeConversationAgent" in names
    assert "UniHomeSttEntity" not in names and "UniHomeTtsEntity" not in names

    # Enable STT & TTS live via WS; secret must be masked and preserved across "***" saves.
    _c, _i, res = await ws("unihome/ai_voice_set", stt={
        "enabled": True, "api_key": SECRET, "model": "FunAudioLLM/SenseVoiceSmall",
    }, tts={
        "enabled": True, "api_key": SECRET, "model": "tts-1", "voice": "alloy",
    })
    assert res["stt"]["api_key"] == "***" and res["tts"]["api_key"] == "***"
    assert SECRET not in json.dumps(res)
    await harness.hass.async_block_till_done()
    names = {type(e).__name__ for e in harness.hass.config_entries.entities[entry.entry_id]}
    assert {"UniHomeSttEntity", "UniHomeTtsEntity"} <= names

    # Updating voice preserves stored STT/TTS secrets when "***" is echoed back.
    _c, _i, res2 = await ws("unihome/ai_voice_set", tts={
        "enabled": True, "api_key": "***", "model": "tts-1", "voice": "nova",
    })
    assert rt.ai.tts_cfg.api_key == SECRET and res2["tts"]["voice"] == "nova"

    # Reject bad speech config and empty voice_set payload cleanly.
    _c, _i, err = await ws("unihome/ai_voice_set")
    assert err[0] == "invalid_voice"
    _c, _i, err = await ws("unihome/ai_voice_set", tts={"enabled": True, "speed": 99.0})
    assert err[0] == "invalid_voice"

    # Diagnostics never reveals STT/TTS/task secrets.
    diag = await async_get_config_entry_diagnostics(harness.hass, entry)
    assert SECRET not in json.dumps(diag)

    # Auto-wire UniHome STT & TTS into pipeline when source lacks speech engines.
    plan = plan_pipeline(
        [{"id": "a", "name": "HA", "language": "zh-CN", "stt_engine": None, "tts_engine": None}],
        agent_id="conversation.unihome_ai",
        stt_entity="stt.unihome_stt",
        tts_entity="tts.unihome_tts",
        tts_voice="nova",
    )
    assert plan["settings"]["stt_engine"] == "stt.unihome_stt"
    assert plan["settings"]["tts_engine"] == "tts.unihome_tts"
    assert plan["settings"]["tts_voice"] == "nova"


def test_clean_room_and_no_noisy_speech_errors() -> None:
    targets = [
        ROOT / "unihome" / "ai" / "presets.py",
        ROOT / "unihome" / "ai" / "speech.py",
        ROOT / "unihome" / "ai" / "client.py",
        ROOT / "unihome" / "ai" / "service.py",
        ROOT / "custom_components" / "unihome" / "stt.py",
        ROOT / "custom_components" / "unihome" / "tts.py",
        ROOT / "custom_components" / "unihome" / "ai_task.py",
        ROOT / "custom_components" / "unihome" / "conversation.py",
        ROOT / "custom_components" / "unihome" / "frontend" / "ai-view.js",
        ROOT / "custom_components" / "unihome" / "frontend" / "ai-i18n.js",
    ]
    for p in targets:
        txt = p.read_text(encoding="utf-8").lower()
        assert "lingxi" not in txt and "hlhk2017" not in txt, p
    with pytest.raises(SpeechError):
        parse_stt({"base_url": "ftp://bad"}, strict=True)
    with pytest.raises(SpeechError):
        parse_tts({"response_format": "wma"}, strict=True)
    with pytest.raises(SpeechError):
        parse_task({"protocol": "unknown"}, strict=True)
