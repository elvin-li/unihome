"""P1-8: intelligent_speaker service (text, mode, silent) picks the action from each model's spec;
the speaker media_player has a state after the first read."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError

from unihome.core.spec import SpecLoader
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import Harness

FIX = Path(__file__).parent / "fixtures"


def doc(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
async def loaded(hass):
    loader = SpecLoader(None, None)
    a, b = doc("speaker"), doc("speaker_noplay")
    loader.add(a, model="fake.wifispeaker.a")
    loader.add(b, model="fake.wifispeaker.b")
    h = Harness(hass, loader)
    h.add(TransportKind.XIAOMIHUB, [
        DeviceInfo(did="sp1", model="fake.wifispeaker.a", name="Living speaker", urn=a["type"], protocol="wifi"),
        DeviceInfo(did="sp2", model="fake.wifispeaker.b", name="Bed speaker", urn=b["type"], protocol="wifi"),
    ], state={("sp1", 2, 1): 40, ("sp1", 3, 1): 1})
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup()
    await hass.async_block_till_done()
    return h, entry, h.transports[TransportKind.XIAOMIHUB]


async def call(hass, **data):
    return await hass.services.async_call("unihome", "intelligent_speaker", data, return_response=True)


async def test_play_uses_play_text(hass, loaded):
    _, _, t = loaded
    res = await call(hass, did="sp1", text="hello")
    assert (res["siid"], res["aiid"], res["mode"]) == (5, 1, "play")
    a = t.actions[-1]
    assert (a.siid, a.aiid, list(a.params)) == (5, 1, ["hello"])


@pytest.mark.parametrize("silent", [True, False])
async def test_execute_passes_silent_when_the_model_takes_it(hass, loaded, silent):
    _, _, t = loaded
    await call(hass, did="sp1", text="turn on the light", mode="execute", silent=silent)
    a = t.actions[-1]
    assert (a.siid, a.aiid, list(a.params)) == (5, 4, ["turn on the light", silent])


async def test_single_input_model(hass, loaded):
    _, _, t = loaded
    await call(hass, did="sp2", text="what time is it", mode="execute", silent=True)
    assert list(t.actions[-1].params) == ["what time is it"]
    # no play-text on this model: play falls back to execute, answer spoken aloud
    res = await call(hass, did="sp2", text="hi")
    assert (res["siid"], res["aiid"]) == (5, 4) and list(t.actions[-1].params) == ["hi"]


async def test_errors(hass, loaded):
    with pytest.raises(HomeAssistantError):
        await call(hass, did="sp1", text="")
    with pytest.raises(HomeAssistantError):
        await call(hass, did="nope", text="x")


async def test_media_player_state_after_first_read(hass, loaded):
    h, entry, _ = loaded
    ents = h.entities(entry)
    mp1 = next(e for u, e in ents.items() if u.startswith("sp1_media_player"))
    mp2 = next(e for u, e in ents.items() if u.startswith("sp2_media_player"))
    assert str(mp1.state).lower().endswith("playing") and mp1.volume_level == 0.4
    assert mp2.state is not None            # playing state never read: still a known state
