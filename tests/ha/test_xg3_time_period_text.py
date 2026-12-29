"""xg3 time-period text entities (GiotTimePatternConv / AqaraDNDTimeConv) on MIoT properties.

The catalog puts both converters on MIoT properties (Giot mesh light ``3.p.16``, Aqara
``lumi.switch.acn040`` ``6.p.3``). MIoT values stay raw on the bus, so the HA text entity
decodes them to ``HH:MM-HH:MM`` and encodes writes back to the device int.
"""
from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.unihome.text import UniHomeText
from unihome.ble import catalog as ble_catalog
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root.converters import zigbee

PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]-([01][0-9]|2[0-3]):[0-5][0-9]$"
DND_RAW = 23 | 59 << 8 | 10 << 16 | 44 << 24


class _Rt:
    def __init__(self) -> None:
        self.hass = None
        self.entry = SimpleNamespace(entry_id="e_x3", options={})
        self.language = "en"
        self.values: dict[tuple[str, int, int], Any] = {}
        self.writes: list[tuple[str, dict]] = []
        self.hub = SimpleNamespace(device=lambda did: None, spec_for=lambda did: None, overrides=None)

    def value(self, did: str, siid: int, piid: int) -> Any:
        return self.values.get((did, siid, piid))

    def available(self, _did: str) -> bool:
        return True

    def option(self, key: str, default: Any = None) -> Any:
        return default

    def device_info(self, info: Any) -> dict[str, Any]:
        return {"identifiers": {("unihome", info.did)}}

    async def async_set(self, did: str, out: dict) -> None:
        self.writes.append((did, dict(out)))


def _desc(descs: list[EntityDesc], key: str) -> EntityDesc:
    return next(d for d in descs if d.key == key)


@pytest.fixture
def giot_desc() -> EntityDesc:
    return _desc(ble_catalog.mesh_entities(11724), "night_light_time")


@pytest.fixture
def dnd_desc() -> EntityDesc:
    return _desc(zigbee.entities_for("lumi.switch.acn040"), "led_dnd_time")


def test_catalog_text_descs_carry_pattern(giot_desc, dnd_desc):
    for desc, conv, ref in ((giot_desc, "GiotTimePatternConv", PropRef(3, 16)),
                            (dnd_desc, "AqaraDNDTimeConv", PropRef(6, 3))):
        assert desc.platform is Platform.TEXT
        assert desc.props == {"value": ref}
        assert desc.options["time_period"] == conv
        assert desc.options["pattern"] == PATTERN


def test_other_miot_entities_unchanged():
    descs = ble_catalog.mesh_entities(11724) + zigbee.entities_for("lumi.switch.acn040")
    others = [d for d in descs if d.key not in ("night_light_time", "led_dnd_time")]
    assert others
    assert not any("time_period" in d.options or "pattern" in d.options for d in others)


def test_giot_uplink_decodes(giot_desc):
    rt = _Rt()
    ent = UniHomeText(rt, DeviceInfo(did="g1", model="giot.light.v5ssm"), giot_desc)
    assert ent.pattern == PATTERN
    rt.values[("g1", 3, 16)] = 5300700
    assert ent.native_value == "05:30-07:00"
    assert re.fullmatch(ent.pattern, ent.native_value)  # what HA state() checks
    rt.values[("g1", 3, 16)] = 23591044
    assert ent.native_value == "23:59-10:44"
    rt.values[("g1", 3, 16)] = None
    assert ent.native_value is None
    rt.values[("g1", 3, 16)] = 99999999  # not a valid period: no state rather than a bad one
    assert ent.native_value is None


def test_dnd_uplink_decodes(dnd_desc):
    rt = _Rt()
    ent = UniHomeText(rt, DeviceInfo(did="lumi.1", model="lumi.switch.acn040"), dnd_desc)
    rt.values[("lumi.1", 6, 3)] = DND_RAW
    assert ent.native_value == "23:59-10:44"


@pytest.mark.asyncio
async def test_write_encodes_to_device_int(giot_desc, dnd_desc):
    rt = _Rt()
    g = UniHomeText(rt, DeviceInfo(did="g1", model="giot.light.v5ssm"), giot_desc)
    d = UniHomeText(rt, DeviceInfo(did="lumi.1", model="lumi.switch.acn040"), dnd_desc)
    await g.async_set_value("23:59-10:44")
    await g.async_set_value("05:30-07:00")
    await d.async_set_value("23:59-10:44")
    assert rt.writes == [("g1", {(3, 16): 23591044}), ("g1", {(3, 16): 5300700}),
                         ("lumi.1", {(6, 3): DND_RAW})]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["24:00-10:00", "23:60-10:00", "3:00-10:00", "2300-1000",
                                 "23:00 - 10:00", "23:00-10:00\n", "", "abc"])
async def test_write_rejects_invalid(giot_desc, dnd_desc, bad):
    rt = _Rt()
    for did, desc in (("g1", giot_desc), ("lumi.1", dnd_desc)):
        ent = UniHomeText(rt, DeviceInfo(did=did, model="m"), desc)
        with pytest.raises(ServiceValidationError):
            await ent.async_set_value(bad)
    assert rt.writes == []


@pytest.mark.asyncio
async def test_plain_text_entity_unchanged():
    rt = _Rt()
    desc = EntityDesc(Platform.TEXT, "note", "Note", 2, props={"value": PropRef(2, 1)})
    ent = UniHomeText(rt, DeviceInfo(did="t1", model="m"), desc)
    assert ent.pattern is None
    rt.values[("t1", 2, 1)] = 5300700
    assert ent.native_value == "5300700"
    await ent.async_set_value("anything")
    assert rt.writes == [("t1", {(2, 1): "anything"})]
