"""PARITY P1-5 XiaoAI helpers: wake_up mode of intelligent_speaker, from the spec's wake-up action."""
from __future__ import annotations

import pytest
from homeassistant.exceptions import HomeAssistantError

from tests.xb.test_speaker import call, loaded  # noqa: F401  (fixture)


async def test_wake_up_runs_the_spec_action_without_text(hass, loaded):  # noqa: F811
    _, _, t = loaded
    res = await call(hass, did="sp1", mode="wake_up")
    assert res["mode"] == "wake_up" and (res["siid"], res["aiid"]) == (5, 5)
    a = t.actions[-1]
    assert (a.siid, a.aiid, list(a.params)) == (5, 5, [])


async def test_text_still_required_for_play(hass, loaded):  # noqa: F811
    with pytest.raises(HomeAssistantError):
        await call(hass, did="sp1", mode="play", text="")
