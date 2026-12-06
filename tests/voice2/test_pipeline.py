"""The one-click "UniHome AI" voice pipeline: settings choice, create/update, and the HA adapter."""
from __future__ import annotations

import sys
import types
import pytest

from custom_components.unihome.ai.pipeline import HaPipelines, PipelineError
from tests.voice2.conftest import (  # noqa: F401  (fixtures)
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
from unihome.ai.pipeline import PIPELINE_NAME, describe, plan_pipeline

AGENT = "conversation.unihome_ai"


def pipe(pid, name, lang, *, stt="stt.macos_hear", tts="tts.macos_say", sl=None, tl=None, conv="conversation.home_assistant"):
    return {"id": pid, "name": name, "language": lang, "conversation_engine": conv,
            "conversation_language": lang, "stt_engine": stt, "stt_language": sl or lang,
            "tts_engine": tts, "tts_language": tl or lang, "tts_voice": "Ting-Ting" if tts else None,
            "wake_word_entity": None, "wake_word_id": None, "prefer_local_intents": False}


HOME = [pipe("a", "Home Assistant", "en", stt=None, tts=None),
        pipe("b", "OPENAI", "zh-CN", conv="conversation.codex_proxy"),
        pipe("c", "本地 Qwen", "zh", stt="stt.other", tts="tts.other", conv="conversation.qwen")]


# ------------------------------------------------------------------ settings choice


def test_new_pipeline_is_chinese_local_first_with_the_current_speech_engines():
    plan = plan_pipeline(HOME, agent_id=AGENT, preferred="a", ha_language="en")
    assert plan["action"] == "create" and plan["id"] is None and plan["warnings"] == []
    s = plan["settings"]
    assert s == {
        "name": PIPELINE_NAME, "language": "zh-CN", "conversation_engine": AGENT,
        "conversation_language": "zh-CN", "wake_word_entity": None, "wake_word_id": None,
        "prefer_local_intents": True, "stt_engine": "stt.macos_hear", "stt_language": "zh-CN",
        "tts_engine": "tts.macos_say", "tts_language": "zh-CN", "tts_voice": "Ting-Ting"}
    assert plan["source"] == "OPENAI"


def test_no_chinese_pipeline_falls_back_to_the_preferred_and_warns():
    pipes = [pipe("a", "Home Assistant", "en", stt="stt.cloud", tts="tts.cloud"),
             pipe("x", "Other", "en", stt="stt.other", tts="tts.other")]
    plan = plan_pipeline(pipes, agent_id=AGENT, preferred="a", ha_language="zh-Hans")
    s = plan["settings"]
    assert (s["stt_engine"], s["tts_engine"]) == ("stt.cloud", "tts.cloud")
    assert s["language"] == "zh-Hans" and s["conversation_language"] == "zh-Hans"
    assert plan["warnings"] == ["stt_language_not_zh", "tts_language_not_zh"]


def test_no_speech_engines_still_makes_a_text_pipeline_with_warnings():
    plan = plan_pipeline([pipe("a", "Home Assistant", "en", stt=None, tts=None)], agent_id=AGENT,
                         preferred="a")
    s = plan["settings"]
    assert s["stt_engine"] is None and s["tts_engine"] is None and s["language"] == "zh-CN"
    assert plan["warnings"] == ["no_stt", "no_tts"]
    assert plan_pipeline([], agent_id=AGENT)["action"] == "create"


def test_running_again_updates_the_same_pipeline_and_keeps_user_tweaks():
    mine = pipe("m", PIPELINE_NAME, "zh-CN", conv=AGENT, stt="stt.mine", tts=None)
    mine["tts_voice"] = "Custom"
    plan = plan_pipeline(HOME + [mine], agent_id=AGENT, preferred="a")
    assert plan["action"] == "update" and plan["id"] == "m"
    # its own STT and voice stay; only the missing TTS engine is filled in
    assert plan["settings"] == {"conversation_engine": AGENT, "prefer_local_intents": True,
                                "tts_engine": "tts.macos_say"}
    # our own pipeline is never the source of the speech engines
    only_mine = plan_pipeline([mine], agent_id=AGENT)
    assert only_mine["settings"] == {"conversation_engine": AGENT, "prefer_local_intents": True}
    assert only_mine["warnings"] == ["no_stt", "no_tts"]


def test_a_renamed_pipeline_is_still_found_by_its_agent():
    mine = pipe("m", "Mein Haus", "zh-CN", conv=AGENT)
    assert plan_pipeline([mine], agent_id=AGENT)["id"] == "m"
    assert describe([mine], AGENT)["exists"] is True
    assert describe(HOME, AGENT) == {"exists": False, "id": None, "prefer_local_intents": False, "name": ""}
    assert describe(HOME, None)["exists"] is False


def test_agent_id_must_be_a_conversation_entity():
    for bad in ("light.lamp", "", None):
        with pytest.raises(ValueError):
            plan_pipeline(HOME, agent_id=bad)  # type: ignore[arg-type]


# ------------------------------------------------------------------ HA side


class FakeApi:
    def __init__(self, pipes=None, preferred="a"):
        self.pipes = list(pipes if pipes is not None else HOME)
        self.preferred_id = preferred
        self.created: list[dict] = []
        self.updated: list[tuple[str, dict]] = []
        self.fail: Exception | None = None

    def pipelines(self):
        return [dict(p) for p in self.pipes]

    def preferred(self):
        return self.preferred_id

    async def create(self, settings):
        if self.fail:
            raise self.fail
        self.created.append(dict(settings))
        self.pipes.append({"id": "new1", **settings})
        return "new1"

    async def update(self, pid, settings):
        if self.fail:
            raise self.fail
        self.updated.append((pid, dict(settings)))
        for p in self.pipes:
            if p["id"] == pid:
                p.update(settings)


def register_agent(harness, entry):
    from homeassistant.helpers import entity_registry as er

    er.async_get(harness.hass).async_get_or_create(
        "conversation", DOMAIN, f"{entry.entry_id}_ai_agent", suggested_object_id="unihome_ai")


async def _home(harness, session, fake_ai, api, *, agent=True):
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    harness.hass.data[DOMAIN]["pipeline_api"] = api
    if agent:
        register_agent(harness, entry)
    return entry, rt


async def test_ws_creates_the_pipeline_once_then_updates_it(harness, session, fake_ai, ws):
    api = FakeApi()
    entry, rt = await _home(harness, session, fake_ai, api)
    _c, _i, got = await ws("unihome/ai_voice_get")
    assert got["pipeline"]["exists"] is False and got["pipeline"]["agent"] == AGENT
    _c, _i, res = await ws("unihome/ai_pipeline_create")
    assert res["action"] == "create" and res["id"] == "new1" and res["warnings"] == []
    assert res["status"]["exists"] is True and res["status"]["prefer_local_intents"] is True
    made = api.created[0]
    assert made["conversation_engine"] == AGENT and made["prefer_local_intents"] is True
    assert made["language"] == "zh-CN" and made["stt_engine"] == "stt.macos_hear"
    # the user's preferred pipeline is not touched
    assert api.preferred_id == "a" and [p["id"] for p in api.pipes if p["id"] in "abc"] == ["a", "b", "c"]
    # a second click updates, it never makes a duplicate
    _c, _i, again = await ws("unihome/ai_pipeline_create")
    assert again["action"] == "update" and again["id"] == "new1"
    assert len(api.created) == 1 and api.updated[0][0] == "new1"
    assert sum(1 for p in api.pipes if p["name"] == PIPELINE_NAME) == 1


async def test_ws_pipeline_needs_the_agent_and_assist(harness, session, fake_ai, ws):
    api = FakeApi()
    entry, rt = await _home(harness, session, fake_ai, api, agent=False)
    _c, _i, err = await ws("unihome/ai_pipeline_create")
    assert err[0] == "ai_agent_missing" and api.created == []
    register_agent(harness, entry)
    api.fail = RuntimeError("storage said no: secret")
    _c, _i, err = await ws("unihome/ai_pipeline_create")
    assert err[0] == "ai_pipeline_failed" and "secret" not in err[1] and "RuntimeError" in err[1]
    # Assist missing: the status says so and the page hides the card
    del harness.hass.data[DOMAIN]["pipeline_api"]
    _c, _i, got = await ws("unihome/ai_voice_get")
    assert got["pipeline"]["available"] is False
    _c, _i, err = await ws("unihome/ai_pipeline_create")
    assert err[0] == "ai_assist_unavailable"


async def test_ws_pipeline_is_admin_only(harness, session, fake_ai, ws):
    entry, rt = await _home(harness, session, fake_ai, FakeApi())
    _c, _i, err = await ws("unihome/ai_pipeline_create", admin=False)
    assert err[0] == "unauthorized"


async def test_ai_off_by_default_creates_nothing(harness, session, fake_ai, ws):
    api = FakeApi()
    entry, rt = await setup_home(harness, session, fake_ai)           # no AI settings at all
    harness.hass.data[DOMAIN]["pipeline_api"] = api
    assert rt.ai.enabled is False
    _c, _i, err = await ws("unihome/ai_pipeline_create")
    assert err[0] == "ai_agent_missing" and api.created == [] and api.updated == []


# ------------------------------------------------------------------ the real adapter on a stub core


class _P:
    def __init__(self, data):
        self.data = data
        self.id = data["id"]

    def to_json(self):
        return dict(self.data)


class _Store:
    def __init__(self, pipes):
        self.items = pipes
        self.created: list[dict] = []

    async def async_create_item(self, settings):
        self.created.append(settings)
        p = _P({"id": f"id{len(self.items) + 1}", **settings})
        self.items.append(p)
        return p

    def async_get_preferred_item(self):
        return self.items[0].id


@pytest.fixture
def stub_core(monkeypatch, hass):
    """A stand-in for homeassistant.components.assist_pipeline with the documented API."""
    pipes = [_P(p) for p in HOME]
    store = _Store(pipes)
    calls: list[tuple[str, dict]] = []
    mod = types.ModuleType("homeassistant.components.assist_pipeline")
    mod.DOMAIN = "assist_pipeline"
    mod.async_get_pipelines = lambda hass_: list(store.items)

    async def update(hass_, pipeline, **kw):
        calls.append((pipeline.id, kw))
        pipeline.data.update(kw)

    mod.async_update_pipeline = update
    sub = types.ModuleType("homeassistant.components.assist_pipeline.pipeline")
    sub.KEY_ASSIST_PIPELINE = "assist_pipeline_key"
    mod.pipeline = sub
    monkeypatch.setitem(sys.modules, "homeassistant.components.assist_pipeline", mod)
    monkeypatch.setitem(sys.modules, "homeassistant.components.assist_pipeline.pipeline", sub)
    import homeassistant.components as comps

    monkeypatch.setattr(comps, "assist_pipeline", mod, raising=False)
    hass.data["assist_pipeline_key"] = types.SimpleNamespace(pipeline_store=store)
    return store, calls


async def test_ha_adapter_lists_creates_and_updates(hass, stub_core):
    store, calls = stub_core
    api = HaPipelines(hass)
    assert [p["id"] for p in api.pipelines()] == ["a", "b", "c"] and api.preferred() == "a"
    pid = await api.create({"name": "X"})
    assert pid == "id4" and store.created == [{"name": "X"}]
    await api.update("b", {"prefer_local_intents": True})
    assert calls == [("b", {"prefer_local_intents": True})]
    with pytest.raises(PipelineError) as e:
        await api.update("zzz", {})
    assert e.value.code == "not_found"


async def test_ha_adapter_without_assist(hass, monkeypatch):
    monkeypatch.setitem(sys.modules, "homeassistant.components.assist_pipeline", None)
    with pytest.raises(PipelineError) as e:
        HaPipelines(hass).pipelines()
    assert e.value.code == "ai_assist_unavailable"


async def test_ha_adapter_store_not_loaded(hass, stub_core):
    del hass.data["assist_pipeline_key"]
    with pytest.raises(PipelineError) as e:
        HaPipelines(hass).pipelines()
    assert e.value.code == "ai_assist_unavailable"
    assert HaPipelines(hass).preferred() is None


async def test_full_flow_through_the_stub_core(harness, session, fake_ai, ws, stub_core):
    store, calls = stub_core
    entry, rt = await setup_home(harness, session, fake_ai, ai=ai_on(fake_ai))
    register_agent(harness, entry)
    harness.hass.data["assist_pipeline_key"] = types.SimpleNamespace(pipeline_store=store)
    _c, _i, res = await ws("unihome/ai_pipeline_create")
    assert res["action"] == "create" and store.created[0]["prefer_local_intents"] is True
    _c, _i, res = await ws("unihome/ai_pipeline_create")
    assert res["action"] == "update" and calls[0][1]["conversation_engine"] == AGENT
    assert len(store.created) == 1


def test_the_core_module_has_no_home_assistant_imports():
    import unihome.ai.pipeline as m

    src = open(m.__file__, encoding="utf-8").read()
    assert "import homeassistant" not in src and "from homeassistant" not in src
