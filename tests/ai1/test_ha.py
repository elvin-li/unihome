"""HA side of AI control: conversation agent, ai_command service, websocket API, settings,
diagnostics. The real stack runs with fake transports; the AI service is the loopback fake."""
from __future__ import annotations

import json

import pytest

from tests.ha.conftest import (  # noqa: F401  (fixtures)
    DOMAIN,
    FakeConnection,
    harness,
    hass,
    light_info,
    plug_info,
    spec_loader,
    ws,
)
from unihome.core.types import TransportKind

KEY = "sk-fake-ai-key-0000-not-real"


async def _setup(harness, session, fake_ai=None, *, ai=None, extra=None):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                state={("1001", 2, 1): False, ("1001", 2, 2): 40, ("1002", 2, 1): False})
    harness.probe_open.add(("127.0.0.1", 1883))
    data = harness.hass.data.setdefault(DOMAIN, {})
    data["ai_session"] = session
    # never browse the real loopback ports in tests
    data["ai_detect_candidates"] = [fake_ai.base_url] if fake_ai else ["http://127.0.0.1:9/v1"]
    opts = dict(extra or {})
    if ai is not None:
        opts["ai"] = ai
    entry = await harness.setup(options=opts)
    rt = entry.runtime_data
    await rt.hub.ensure_spec("1001")
    await rt.hub.ensure_spec("1002")
    return entry, rt


def _ai_on(fake_ai, **kw):
    return {"enabled": True, "base_url": fake_ai.base_url, "model": "claude55sonnet",
            "allowed": ["1001"], **kw}


def _agent(harness, entry):
    return next(e for e in harness.hass.config_entries.entities[entry.entry_id]
                if type(e).__name__ == "UniHomeConversationAgent")


async def _say(harness, entry, text, lang):
    from homeassistant.components.conversation import ConversationInput

    res = await _agent(harness, entry).async_process(ConversationInput(text=text, language=lang,
                                                                       conversation_id="c1"))
    assert res.conversation_id == "c1"
    return res.response.speech["plain"]["speech"]


async def test_ai_is_off_by_default(harness, session, fake_ai):
    entry, rt = await _setup(harness, session, fake_ai)
    assert rt.ai.enabled is False and rt.ai.client() is None
    assert rt.ai.catalog().devices == {}
    # no conversation agent entity until AI is turned on
    assert not any(type(e).__name__ == "UniHomeConversationAgent"
                   for e in harness.hass.config_entries.entities[entry.entry_id])
    out = await rt.ai.command("开灯", lang="zh-Hans", source="conversation")
    assert out["answer"] == "AI 控制未开启。"
    assert fake_ai.requests == [] and rt.ai._tick_handle is None
    # the default flat settings
    from custom_components.unihome.core.settings import flat_options

    o = flat_options(dict(entry.options))
    assert o["ai_enabled"] is False and o["ai_steward"] is False and o["ai_actions_enabled"]


async def test_conversation_runs_allowed_device_zh_and_en(harness, session, fake_ai):
    entry, rt = await _setup(harness, session, fake_ai, ai=_ai_on(fake_ai))
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}],
                   "reply": "好的"})
    answer = await _say(harness, entry, "打开台灯", "zh-Hans")
    assert answer.startswith("已完成") and "Desk Lamp" in answer
    t = harness.transports[TransportKind.XIAOMIHUB]
    assert [(w.key.did, w.key.siid, w.key.piid, w.value) for w in t.writes] == [
        ("1001", 2, 1, True)]
    sys_msg = fake_ai.requests[0]["messages"][0]["content"]
    assert "Desk Lamp" in sys_msg and "Kettle Plug" not in sys_msg     # plug not allowed
    fake_ai.reply({"actions": [{"device": "1002", "prop": "switch.on", "value": True}],
                   "reply": "Done, the kettle is on"})
    answer = await _say(harness, entry, "turn the kettle on", "en")
    assert answer == "1 action(s) were not allowed and did not run."
    assert len(t.writes) == 1                                         # plug never written


async def test_service_ai_command_dry_run_and_admin_only(harness, session, fake_ai):
    from homeassistant.core import Context, User
    from homeassistant.exceptions import Unauthorized

    entry, rt = await _setup(harness, session, fake_ai, ai=_ai_on(fake_ai))
    hass_ = harness.hass
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.brightness", "value": 70}]})
    res = await hass_.services.async_call(DOMAIN, "ai_command",
                                          {"text": "brighter", "dry_run": True},
                                          return_response=True)
    assert res["plan"]["steps"][0]["target"] == "light.brightness" and res["done"] == []
    assert harness.transports[TransportKind.XIAOMIHUB].writes == []
    hass_.auth.users["u1"] = User("u1", is_admin=False)
    with pytest.raises(Unauthorized):
        await hass_.services.async_call(DOMAIN, "ai_command", {"text": "x"},
                                        context=Context(user_id="u1"), return_response=True)


async def test_ws_plan_run_audit_undo_stop(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai, ai=_ai_on(fake_ai))
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.brightness", "value": 90}]})
    _c, _i, plan = await ws("unihome/ai_plan", text="brighter")
    assert plan["plan_id"] and plan["done"] == []
    _c, _i, err = await ws("unihome/ai_run", plan_id=plan["plan_id"], confirm=False)
    assert err[0] == "confirm_required"
    _c, _i, res = await ws("unihome/ai_run", plan_id=plan["plan_id"], confirm=True)
    assert res["done"][0]["target"] == "light.brightness"
    assert rt.hub.cached(__import__("unihome.core.types", fromlist=["PropKey"]).PropKey(
        "1001", 2, 2)).value == 90
    _c, _i, audit = await ws("unihome/ai_audit")
    assert audit["audit"][0]["before"] == 40 and audit["audit"][0]["source"] == "panel"
    _c, _i, undo = await ws("unihome/ai_undo")
    assert undo["done"][0]["value"] == 40
    _c, _i, res = await ws("unihome/ai_stop")
    assert res == {"actions_enabled": False}
    assert entry.options["ai"]["actions_enabled"] is False
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}]})
    out = await rt.ai.command("on", lang="en", source="conversation")
    assert out["done"] == [] and "switched off" in out["skipped"][0]["why"]
    # non-admin users get nothing
    _c, _i, err = await ws("unihome/ai_status", admin=False)
    assert err[0] == "unauthorized"


async def test_ws_status_allow_and_settings(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai,
                             ai={**_ai_on(fake_ai), "api_key": KEY, "allowed": []})
    _c, _i, st = await ws("unihome/ai_status")
    assert {d["did"]: d["allowed"] for d in st["devices"]} == {"1001": False, "1002": False}
    assert st["key_set"] is True and KEY not in json.dumps(st)
    assert "名称和状态" in st["privacy"]["zh"]
    _c, _i, res = await ws("unihome/ai_allow", did="1002", allowed=True)
    assert res["allowed"] == ["1002"] and entry.options["ai"]["allowed"] == ["1002"]
    _c, _i, err = await ws("unihome/ai_allow", did="nope", allowed=True)
    assert err[0] == "not_found"
    _c, _i, s = await ws("unihome/ai_settings_get")
    assert s["options"]["ai_api_key"] == "***" and KEY not in json.dumps(s)
    assert {f["key"] for f in s["schema"]} >= {"ai_enabled", "ai_base_url", "ai_model"}
    _c, _i, s = await ws("unihome/ai_settings_set",
                         options={"ai_api_key": "***", "ai_steward": True,
                                  "ai_steward_interval": 600})
    assert entry.options["ai"]["api_key"] == KEY and entry.options["ai"]["steward"] is True
    assert rt.ai.steward.enabled and rt.ai.steward.interval_s == 600
    assert rt.ai._tick_handle is not None               # the steward needs the tick
    _c, _i, err = await ws("unihome/ai_settings_set", options={"poll_interval": 5})
    assert err[0] == "invalid_settings"
    _c, _i, err = await ws("unihome/ai_settings_set", options={"ai_steward_interval": 10})
    assert err[0] == "invalid_settings"
    _c, _i, err = await ws("unihome/ai_settings_set", options={"ai_base_url": "ftp://x"})
    assert err[0] == "invalid_settings"
    _c, _i, m = await ws("unihome/ai_models")
    assert m["models"] == ["claude55sonnet", "gpt-fake"]
    assert fake_ai.headers[-1]["Authorization"] == f"Bearer {KEY}"


async def test_settings_set_through_the_main_form(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai)
    _c, _i, res = await ws("unihome/settings_set",
                           options={"ai_enabled": True, "ai_base_url": fake_ai.base_url + "/"})
    assert res["options"]["ai_enabled"] is True
    assert entry.options["ai"]["base_url"] == fake_ai.base_url
    await harness.hass.async_block_till_done()
    assert harness.hass.config_entries.reloads == 0          # a live key: no stack rebuild
    assert rt.ai.enabled
    _agent(harness, entry)                                   # the agent appears once AI is on
    await harness.hass.config_entries.async_unload(entry.entry_id)
    assert not harness.hass.config_entries.entities.get(entry.entry_id)


async def test_detect_browses_loopback_candidates_only(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai,
                             ai={"enabled": True, "allowed": ["1001"]})
    harness.hass.data[DOMAIN]["ai_detect_candidates"] = [
        "http://192.0.2.10:8092/v1", "http://127.0.0.1:9/v1", fake_ai.base_url]
    _c, _i, res = await ws("unihome/ai_detect")
    assert res["found"]["base_url"] == fake_ai.base_url
    # no model chosen: the first one listed is used
    assert rt.ai.endpoint() == (fake_ai.base_url, "claude55sonnet")
    fake_ai.reply({"actions": [], "reply": "nothing"})
    out = await rt.ai.command("hi", lang="en", source="conversation")
    assert out["answer"] == "nothing"
    assert fake_ai.requests[0]["model"] == "claude55sonnet"


async def test_rules_compile_approve_run_locally_and_persist(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai,
                             ai=_ai_on(fake_ai, allowed=["1001", "1002"]))
    fake_ai.reply({"name": "Lamp follows plug",
                   "triggers": [{"type": "state", "device": "d2", "prop": "switch.on",
                                 "op": "eq", "value": True}],
                   "actions": [{"device": "d1", "prop": "light.on", "value": True}],
                   "reply": "When the plug turns on, the lamp turns on"})
    _c, _i, res = await ws("unihome/ai_rule_compile", text="插座开了就开台灯")
    rule = res["rule"]
    assert rule["status"] == "pending" and entry.options["ai_rules"][0]["id"] == rule["id"]
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("1002", 2, 1, True)
    await rt.ai.engine.drain()
    assert t.writes == []                                 # pending: never runs
    t.emit("1002", 2, 1, False)
    _c, _i, res = await ws("unihome/ai_rule_approve", rule_id=rule["id"])
    assert res["rule"]["status"] == "enabled"
    assert entry.options["ai_rules"][0]["status"] == "enabled"
    n_calls = len(fake_ai.requests)
    t.emit("1002", 2, 1, True)
    for task in list(rt.ai._tasks):
        await task
    assert [(w.key.did, w.value) for w in t.writes] == [("1001", True)]
    assert len(fake_ai.requests) == n_calls               # no AI call per trigger
    # reload keeps the rule enabled
    await harness.hass.config_entries.async_reload(entry.entry_id)
    rt2 = entry.runtime_data
    assert rt2.ai.book.get(rule["id"])["status"] == "enabled"
    _c, _i, res = await ws("unihome/ai_rule_delete", rule_id=rule["id"])
    assert entry.options["ai_rules"] == []
    _c, _i, err = await ws("unihome/ai_rule_approve", rule_id="zzz")
    assert err[0] == "not_found"


async def test_rule_compile_refuses_risky_and_bad_json(harness, session, fake_ai, ws):
    entry, rt = await _setup(harness, session, fake_ai, ai=_ai_on(fake_ai))
    fake_ai.reply({"triggers": [{"type": "interval", "minutes": 5}],
                   "actions": [{"device": "d1", "method": "miIO.set_power", "params": ["on"]}]})
    _c, _i, err = await ws("unihome/ai_rule_compile", text="x")
    assert err[0] == "invalid_rule"
    fake_ai.reply("no json")
    _c, _i, err = await ws("unihome/ai_rule_compile", text="x")
    assert err[0] == "ai_bad_reply"
    assert entry.options.get("ai_rules", []) == []


async def test_unload_stops_ai_cleanly(harness, session, fake_ai):
    entry, rt = await _setup(harness, session, fake_ai,
                             ai=_ai_on(fake_ai, steward=True))
    assert rt.ai._tick_handle is not None
    await harness.hass.config_entries.async_unload(entry.entry_id)
    assert rt.ai._tick_handle is None and rt.ai._unsub is None


def test_conversation_agent_shape():
    from custom_components.unihome.conversation import UniHomeConversationAgent

    class E:
        entry_id = "e1"
        runtime_data = None

    a = UniHomeConversationAgent(E())
    assert a.supported_languages == "*" and a.unique_id == "e1_ai_agent"
    assert a.name == "UniHome AI"


async def test_conversation_when_not_ready():
    from homeassistant.components.conversation import ConversationInput

    from custom_components.unihome.conversation import UniHomeConversationAgent

    class E:
        entry_id = "e1"
        runtime_data = None

    res = await UniHomeConversationAgent(E()).async_process(ConversationInput(text="x",
                                                                              language="en"))
    assert res.response.speech["plain"]["speech"] == "UniHome is not ready."


def test_fake_connection_import_is_used():
    assert FakeConnection(admin=False).user.is_admin is False
