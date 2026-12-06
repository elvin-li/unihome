"""Lane ai2: the AI page's contract with the real websocket handlers.

The page (frontend/ai-view.js) is driven here the way it drives HA: the same commands with the
same arguments, and every reply field the page reads is checked on the real stack. The AI service
is the loopback fake from tests/ai1; nothing reaches a real AI endpoint.
"""
from __future__ import annotations

import json

import pytest

from tests.ai1.conftest import fake_ai, session  # noqa: F401  (fixtures)
from tests.ai1.test_ha import KEY, _ai_on, _setup
from tests.ha.conftest import (  # noqa: F401  (fixtures)
    FakeConnection,
    harness,
    hass,
    light_info,
    plug_info,
    spec_loader,
    ws,
)
from unihome.core.types import TransportKind

STATUS_KEYS = {"enabled", "actions_enabled", "endpoint", "model", "detected", "key_set", "allowed",
               "steward", "devices", "rule_list", "pending_list"}
DEVICE_KEYS = {"did", "name", "allowed", "risk", "has_spec"}
STEP_KEYS = {"did", "name", "kind", "target", "needs_confirm"}
AUDIT_KEYS = {"ts", "batch", "source", "did", "name", "kind", "target", "value", "before", "after",
              "ok", "error", "undone", "risk"}
RULE_KEYS = {"id", "text", "status", "error", "name", "triggers", "conditions", "actions",
             "cooldown_s", "max_per_hour", "runs_last_hour", "last_run", "skipped"}


async def test_page_walkthrough_on_the_real_handlers(harness, session, fake_ai, ws):  # noqa: F811
    entry, rt = await _setup(harness, session, fake_ai,
                             ai={**_ai_on(fake_ai), "api_key": KEY, "allowed": []})
    # opening the page: status, audit (limit 50), the AI settings
    _c, _i, st = await ws("unihome/ai_status")
    assert STATUS_KEYS <= set(st)
    assert {"enabled", "interval_s", "last"} <= set(st["steward"])
    assert st["devices"] and all(DEVICE_KEYS <= set(d) for d in st["devices"])
    assert isinstance(st["rule_list"], list) and isinstance(st["pending_list"], list)
    assert KEY not in json.dumps(st)
    _c, _i, audit = await ws("unihome/ai_audit", limit=50)
    assert audit == {"audit": []}
    _c, _i, s = await ws("unihome/ai_settings_get")
    assert {"ai_enabled", "ai_steward", "ai_model"} <= set(s["options"])
    assert KEY not in json.dumps(s)

    # the allow switch (one device), then the switches the status card writes
    _c, _i, res = await ws("unihome/ai_allow", did="1001", allowed=True)
    assert res == {"allowed": ["1001"]}
    for key, value in (("ai_steward", True), ("ai_steward", False), ("ai_model", "gpt-fake"),
                       ("ai_actions_enabled", True), ("ai_enabled", True)):
        _c, _i, s = await ws("unihome/ai_settings_set", options={key: value})
        assert s["options"][key] == value, key
    _c, _i, m = await ws("unihome/ai_models")
    assert isinstance(m["models"], list) and "model" in m

    # command box: preview (nothing runs), then run with confirm: true
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.brightness", "value": 80}],
                   "reply": "Brighter"})
    _c, _i, pv = await ws("unihome/ai_plan", text="brighter", language="en")
    assert pv["plan_id"] and pv["error"] is None
    assert {"steps", "rejected", "reply"} <= set(pv["plan"])
    assert all(STEP_KEYS <= set(x) for x in pv["plan"]["steps"])
    assert harness.transports[TransportKind.XIAOMIHUB].writes == []
    _c, _i, res = await ws("unihome/ai_run", plan_id=pv["plan_id"], confirm=True)
    assert {"batch", "done", "skipped"} <= set(res) and res["done"]
    _c, _i, audit = await ws("unihome/ai_audit", limit=50)
    row = audit["audit"][0]
    assert AUDIT_KEYS <= set(row) and row["ok"] and row["kind"] == "set" and row["before"] == 40
    # the audit's undo button sends the row's batch
    _c, _i, undo = await ws("unihome/ai_undo", batch=row["batch"])
    assert undo["done"][0]["value"] == 40
    # a second preview, discarded
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": False}]})
    _c, _i, pv = await ws("unihome/ai_plan", text="off", language="en")
    _c, _i, res = await ws("unihome/ai_discard", plan_id=pv["plan_id"])
    assert res == {"discarded": True}
    _c, _i, err = await ws("unihome/ai_run", plan_id=pv["plan_id"], confirm=True)
    assert err[0] == "not_found"

    # rules: compile -> list -> approve -> pause -> delete
    fake_ai.reply({"name": "Evening", "triggers": [{"type": "time", "at": "19:00", "days": [0, 1]}],
                   "conditions": [{"type": "time", "after": "18:00", "before": "23:00"}],
                   "actions": [{"device": "d1", "prop": "light.on", "value": True}],
                   "reply": "At 19:00 on Monday and Tuesday the lamp turns on"})
    _c, _i, res = await ws("unihome/ai_rule_compile", text="evening light", language="en")
    rid = res["rule"]["id"]
    _c, _i, rules = await ws("unihome/ai_rules")
    r = rules["rules"][0]
    assert RULE_KEYS <= set(r) and r["status"] == "pending" and r["summary"]
    assert r["triggers"] == [{"type": "time", "at": "19:00", "days": [0, 1]}]
    assert r["actions"][0]["device"] == "1001"          # device ids, the page maps them to names
    for cmd, want in (("unihome/ai_rule_approve", "enabled"), ("unihome/ai_rule_disable", "disabled")):
        _c, _i, res = await ws(cmd, rule_id=rid)
        assert res["rules"][0]["status"] == want
    _c, _i, res = await ws("unihome/ai_rule_delete", rule_id=rid)
    assert res["rules"] == []

    # detect, then the one stop switch
    harness.hass.data["unihome"]["ai_detect_candidates"] = [fake_ai.base_url]
    _c, _i, res = await ws("unihome/ai_detect")
    assert res["found"]["base_url"] == fake_ai.base_url
    _c, _i, res = await ws("unihome/ai_stop")
    assert res == {"actions_enabled": False}
    _c, _i, st = await ws("unihome/ai_status")
    assert st["actions_enabled"] is False


def test_page_labels_every_risk_class_in_13_languages():
    from pathlib import Path

    from unihome.ai.catalog import RISK_CLASSES

    import re

    fe = Path(__file__).resolve().parents[2] / "custom_components/unihome/frontend"
    src = "\n".join(p.read_text(encoding="utf-8") for p in sorted(fe.glob("ai-i18n*.js")))
    for risk in RISK_CLASSES:
        assert len(re.findall(rf"""["']?risk_{re.escape(risk)}["']?:""", src)) == 13, risk


@pytest.mark.parametrize("cmd,payload", [
    ("unihome/ai_status", {}), ("unihome/ai_settings_get", {}),
    ("unihome/ai_settings_set", {"options": {"ai_steward": True}}), ("unihome/ai_detect", {}),
    ("unihome/ai_models", {}), ("unihome/ai_allow", {"did": "1001", "allowed": True}),
    ("unihome/ai_plan", {"text": "x"}), ("unihome/ai_run", {"plan_id": "p", "confirm": True}),
    ("unihome/ai_discard", {"plan_id": "p"}), ("unihome/ai_audit", {"limit": 50}),
    ("unihome/ai_undo", {}), ("unihome/ai_stop", {}), ("unihome/ai_rules", {}),
    ("unihome/ai_rule_compile", {"text": "x"}), ("unihome/ai_rule_approve", {"rule_id": "r"}),
    ("unihome/ai_rule_disable", {"rule_id": "r"}), ("unihome/ai_rule_delete", {"rule_id": "r"}),
])
async def test_every_command_the_page_uses_is_admin_only(harness, session, fake_ai, ws, cmd, payload):  # noqa: F811
    entry, rt = await _setup(harness, session, fake_ai, ai=_ai_on(fake_ai))
    before = dict(entry.options)
    _c, _i, err = await ws(cmd, admin=False, **payload)
    assert err[0] == "unauthorized"
    assert dict(entry.options) == before and fake_ai.requests == []
