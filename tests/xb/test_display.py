"""P1-11: per-entity display options (binary as text/bool, cover dead zone, cover reverse),
edited through the panel's websocket command and applied live (no reload)."""
from __future__ import annotations

import pytest

from custom_components.unihome.core import display as disp
from unihome.core.spec import SpecLoader
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import Harness

ROOT = __import__("pathlib").Path(__file__).parents[1]
CURTAIN = "urn:miot-spec-v2:device:curtain:0000A00C:fake-curtain1:1"
HT = "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:fake-ht1:1"


def _doc(name):
    import json

    return json.loads((ROOT / "core" / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("pos,dz,rev,want", [(3, 5, False, 0), (96, 5, False, 100), (50, 5, False, 50),
                                             (30, 0, True, 70), (98, 3, True, 0), (None, 2, False, None)])
def test_cover_position(pos, dz, rev, want):
    assert disp.cover_position(pos, dz, rev) == want


@pytest.mark.parametrize("platform,body", [("cover", {"dead_zone": 6}), ("cover", {"dead_zone": True}),
                                           ("cover", {"reverse": "yes"}), ("binary_sensor", {"binary": "x"}),
                                           ("switch", {}), ("cover", {"binary": "text"})])
def test_validation(platform, body):
    with pytest.raises(disp.DisplayError):
        disp.normalize_one(platform, body)


def test_defaults_are_not_stored():
    assert disp.normalize_one("cover", {"dead_zone": 0, "reverse": False}) == {}
    assert disp.normalize_one("binary_sensor", {"binary": "text"}) == {"binary": "text"}


@pytest.fixture
async def loaded(hass, tmp_path):
    loader = SpecLoader(None, None)
    loader.add(_doc("curtain"), model="fake.curtain.v1")
    loader.add(_doc("sensor"), model="fake.ht.v1")
    h = Harness(hass, loader)
    h.add(TransportKind.XIAOMIHUB, [
        DeviceInfo(did="c1", model="fake.curtain.v1", name="Curtain", urn=CURTAIN, protocol="wifi"),
        DeviceInfo(did="s1", model="fake.ht.v1", name="Door", urn=HT, protocol="zigbee"),
    ], state={("c1", 2, 2): 97, ("c1", 2, 3): 97, ("s1", 4, 1): True})
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup()
    await hass.async_block_till_done()
    return h, entry


async def test_cover_dead_zone_and_reverse_live(hass, loaded, ws):
    h, entry = loaded
    reloads = hass.config_entries.reloads
    cover = h.entities(entry)["c1_cover_2"]
    assert cover.current_cover_position == 97
    _, _, res = await ws("unihome/display_set", did="c1", key="cover_2", options={"dead_zone": 5})
    assert res["display"] == {"dead_zone": 5, "reverse": False}
    await hass.async_block_till_done()
    assert cover.current_cover_position == 100
    await ws("unihome/display_set", did="c1", key="cover_2", options={"dead_zone": 0, "reverse": True})
    await hass.async_block_till_done()
    assert cover.current_cover_position == 3
    t = h.transports[TransportKind.XIAOMIHUB]
    await cover.async_open_cover()
    assert t.state[("c1", 2, 1)] == 2                   # reversed: "open" drives the close motor
    await cover.async_set_cover_position(position=20)
    assert t.state[("c1", 2, 3)] == 80
    assert hass.config_entries.reloads == reloads and h.entities(entry)["c1_cover_2"] is cover
    _, _, dev = await ws("unihome/devices")
    row = next(e for d in dev["devices"] if d["did"] == "c1" for e in d["entities"] if e["key"] == "cover_2")
    assert row["display"] == {"dead_zone": 0, "reverse": True}


async def test_binary_as_text_and_back(hass, loaded, ws):
    h, entry = loaded
    reloads = hass.config_entries.reloads
    assert "s1_binary_sensor_4_1" in h.entities(entry)
    await ws("unihome/display_set", did="s1", key="binary_sensor_4_1", options={"binary": "both"})
    await hass.async_block_till_done()
    ents = {u: e for u, e in h.entities(entry).items() if not getattr(e, "removed", False)}
    text = ents["s1_binary_sensor_4_1_text"]
    assert "s1_binary_sensor_4_1" in ents
    assert text.native_value == "Closed" and text.options == ["Open", "Closed"]   # contact true = closed
    await ws("unihome/display_set", did="s1", key="binary_sensor_4_1", options={"binary": "text"})
    await hass.async_block_till_done()
    ents = {u: e for u, e in h.entities(entry).items() if not getattr(e, "removed", False)}
    assert "s1_binary_sensor_4_1" not in ents and "s1_binary_sensor_4_1_text" in ents
    await ws("unihome/display_set", did="s1", key="binary_sensor_4_1", options={"binary": "bool"})
    await hass.async_block_till_done()
    ents = {u: e for u, e in h.entities(entry).items() if not getattr(e, "removed", False)}
    assert "s1_binary_sensor_4_1" in ents and "s1_binary_sensor_4_1_text" not in ents
    assert entry.options["display"] == {}
    assert hass.config_entries.reloads == reloads


async def test_text_words_follow_language(hass, loaded, ws):
    h, entry = loaded
    hass.config.language = "zh-Hans"
    await ws("unihome/display_set", did="s1", key="binary_sensor_4_1", options={"binary": "text"})
    await hass.async_block_till_done()
    text = next(e for u, e in h.entities(entry).items()
                if u == "s1_binary_sensor_4_1_text" and not getattr(e, "removed", False))
    assert text.native_value == "关闭"


async def test_display_set_errors(hass, loaded, ws):
    _, _, err = await ws("unihome/display_set", did="s1", key="sensor_2_1", options={})
    assert err[0] == "invalid_display"
    _, _, err = await ws("unihome/display_set", did="s1", key="nope", options={})
    assert err[0] == "not_found"
    _, _, err = await ws("unihome/display_set", did="c1", key="cover_2", options={"dead_zone": 9})
    assert err[0] == "invalid_display"
