"""P1-12: refresh spec from the panel or a service; entities rebuilt, unique ids unchanged."""
from __future__ import annotations

import copy

import pytest
from homeassistant.core import Context

from unihome.core.spec import SpecLoader
from unihome.core.types import TransportKind

from .conftest import Harness, light_info, load_doc, plug_info

LIGHT = "urn:miot-spec-v2:device:light:0000A001:fake-light1:1"
PLUG = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"


class Fetcher:
    def __init__(self) -> None:
        self.docs = {LIGHT: load_doc("light"), PLUG: load_doc("plug")}
        self.instance_calls: list[str] = []
        self.trans = {LIGHT: {"zh_cn": {"service:002": "灯"}}}
        self.trans_calls: list[str] = []

    async def fetch_instance(self, urn):
        self.instance_calls.append(urn)
        return copy.deepcopy(self.docs[urn])

    async def fetch_index(self):
        return []

    async def fetch_translations(self, urn):
        self.trans_calls.append(urn)
        return self.trans.get(urn, {})


@pytest.fixture
async def setup(hass, tmp_path):
    f = Fetcher()
    loader = SpecLoader(f, tmp_path / "spec")
    h = Harness(hass, loader)
    h.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup()
    return h, entry, f


async def test_ws_refresh_one_device_keeps_unique_ids(hass, setup, ws):
    h, entry, f = setup
    before = set(h.entities(entry))
    f.instance_calls.clear()
    # the new spec drops the light-extension action and renames a property
    doc = f.docs[LIGHT]
    doc["services"][2]["actions"] = []
    doc["services"][2]["properties"][0]["description"] = "Power-on State"
    _, _, res = await ws("unihome/spec_refresh", did="1001")
    assert res["devices"] == 1 and res["failed"] == [] and f.instance_calls == [LIGHT]
    await hass.async_block_till_done()
    rt = entry.runtime_data
    keys = {d.key for d in rt.manager.descs["1001"]}
    assert "button_3_1" not in keys and {"light_2", "select_3_1", "switch_3_2"} <= keys
    names = {d.key: d.name for d in rt.manager.descs["1001"]}
    assert names["select_3_1"].endswith("Power-on State")
    live = {u for u, e in h.entities(entry).items() if not getattr(e, "removed", False)}
    # Step (3.3) was only an action input; with the actions gone it becomes a number entity
    assert live == (before - {"1001_button_3_1"}) | {"1001_number_3_3"}
    # plug untouched
    assert all(not getattr(e, "removed", False) for u, e in h.entities(entry).items() if u.startswith("1002_"))


async def test_service_refresh_all_and_translations_refetched(hass, setup):
    h, entry, f = setup
    hass.config.language = "zh-Hans"
    rt = entry.runtime_data
    await rt.localize("1001", list(rt.manager.descs["1001"]))
    f.trans["urn:x"] = {}
    f.trans[LIGHT] = {"zh_cn": {"service:002": "主灯"}}
    res = await hass.services.async_call("unihome", "refresh_spec", {}, return_response=True)
    assert res["devices"] == 2 and res["specs"] == 2 and sorted(f.instance_calls[-2:]) == sorted([LIGHT, PLUG])
    await hass.async_block_till_done()
    assert {d.key: d.name for d in rt.manager.descs["1001"]}["light_2"] == "主灯"


async def test_service_unknown_device_and_admin(hass, setup):
    from homeassistant.exceptions import HomeAssistantError, Unauthorized

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("unihome", "refresh_spec", {"did": "nope"})
    with pytest.raises(Unauthorized):
        await hass.services.async_call("unihome", "refresh_spec", {"did": "1001"},
                                       context=Context(user_id="kid"))


async def test_failed_fetch_keeps_the_old_spec(hass, setup, ws):
    h, entry, f = setup

    async def boom(urn):
        raise OSError("offline")

    f.fetch_instance = boom
    _, _, res = await ws("unihome/spec_refresh", did="1001")
    assert res["failed"] == ["1001"] and res["devices"] == 0
    rt = entry.runtime_data
    assert rt.hub.spec_for("1001") is not None and "1001_light_2" in h.entities(entry)
    _, _, err = await ws("unihome/spec_refresh", did="zzz")
    assert err[0] == "not_found"
