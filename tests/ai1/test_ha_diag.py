"""Diagnostics redact the AI key; prompts are not stored; the audit keeps short reasons."""
from __future__ import annotations

import json

from tests.ha.conftest import harness, hass, spec_loader  # noqa: F401  (fixtures)

from .test_ha import KEY, _ai_on, _setup


async def test_diagnostics_redact_key_and_keep_no_prompts(harness, session, fake_ai):
    from custom_components.unihome.diagnostics import async_get_config_entry_diagnostics

    entry, rt = await _setup(harness, session, fake_ai, ai={**_ai_on(fake_ai), "api_key": KEY})
    fake_ai.reply({"actions": [{"device": "d1", "prop": "light.on", "value": True}],
                   "reason": "short why"})
    await rt.ai.command("PRIVATE-PROMPT-WORDS please", lang="en", source="conversation")
    diag = await async_get_config_entry_diagnostics(harness.hass, entry)
    text = json.dumps(diag, default=str)
    assert KEY not in text
    assert "PRIVATE-PROMPT-WORDS" not in text
    assert diag["ai"]["key_set"] is True and diag["ai"]["audit"][0]["reason"] == "short why"


def test_redact_api_key_anywhere():
    from custom_components.unihome.diagnostics import redact

    from custom_components.unihome.core.redact import REDACTED

    plain = "sk-fakeABCDEF0123"            # no secret-looking word inside the value itself
    out = redact({"entry": {"options": {"ai": {"api_key": plain, "base_url": "x"}}},
                  "x": [{"apikey": plain}], "msg": f"Authorization: Bearer {plain}"})
    assert plain not in json.dumps(out)
    assert out["entry"]["options"]["ai"]["api_key"] == REDACTED
    assert out["x"][0]["apikey"] == REDACTED and out["entry"]["options"]["ai"]["base_url"] == "x"
