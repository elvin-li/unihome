"""PARITY P1-8: legacy miio -> MIoT maps (hass-xiaomi-miot data, Apache-2.0) drive get_prop
reads and setter writes for old Wi-Fi models on the LAN path (loopback fake device)."""
from __future__ import annotations

import json

import pytest

from unihome.core.bus import EventBus
from unihome.core.customizes import miio2miot as mm
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.transports.miio_lan import MiioLanTransport

from tests.miio.fake_device import FAKE_TOKEN, FakeDevice

MODEL = "zhimi.airpurifier.m1"
DID = "55500011"


def test_data_is_vendored_and_resolves():
    doc = json.loads(mm.DATA.read_text(encoding="utf-8"))
    assert "Apache-2.0" in doc["source"]
    assert len(mm.models()) >= 140
    usable = [m for m in mm.models() if mm.for_model(m) is not None]
    assert len(usable) >= 100
    assert "__code__" not in json.dumps([mm.for_model(m).legacy_map() for m in usable])


def test_rules_for_one_model_follow_extend_model():
    m = mm.for_model(MODEL)
    assert m is not None
    mode = m.rules[(2, 2)]
    assert mode.prop == "mode" and mode.setter == "set_mode"
    assert mode.decode("silent") == 1 and mode.decode("favorite") == 2
    assert mode.encode(0) == ("set_mode", ["auto"])
    temp = m.rules[(3, 3)]
    assert temp.decode(215) == pytest.approx(21.5) and temp.encode(20) is None
    assert m.rules[(8, 1)].encode(9) == ("set_level_favorite", [9])
    assert (2, 1) in m.rules                                  # inherited from zhimi.airpurifier.v3
    assert mm.for_model("nobody.knows.v1") is None


@pytest.mark.parametrize("tpl, value, want", [
    ("{{ [value|int] }}", "3", [3]),
    ("{{ [value|int(1)] }}", None, [1]),
    ("{{ [value,\"smooth\",500] }}", 40, [40, "smooth", 500]),
    ("{{ [100 if value else 0] }}", True, [100]),
    ("{{ [value|int - 1] }}", 2, [1]),
    ("{{ props.x|default(1) }}", 1, None),
])
def test_set_shapes(tpl, value, want):
    r = mm.MiioRule(prop="p", setter="set_p", set_template=tpl)
    got = r.encode(value)
    assert (got[1] if got else None) == want


def test_onoff_both_ways():
    r = mm.MiioRule(prop="power", setter="set_power", fmt="onoff")
    assert r.decode("on") is True and r.decode("off") is False
    assert r.encode(False) == ("set_power", ["off"])


class LegacyPurifier(FakeDevice):
    def handle(self, method, params):
        if method.startswith("set_") and method != "set_properties":
            name = method[4:]
            self.legacy_props[name] = params[0]
            return {"result": ["ok"]}
        return super().handle(method, params)


async def test_lan_read_and_write_through_the_shipped_map():
    dev = await LegacyPurifier.create(legacy=True)
    dev.legacy_props = {"power": "on", "mode": "silent", "temp_dec": 236, "aqi": 12}
    info = DeviceInfo(did=DID, model=MODEL, token=FAKE_TOKEN, ip="127.0.0.1", extra={"miio_port": dev.port})
    t = MiioLanTransport(EventBus(), [info], bind_host="127.0.0.1", timeout=0.2, retry_delay=0.01)
    await t.start()
    try:
        # a write as first contact learns "legacy" from the refusal and uses the setter
        res = await t.set_props([PropValue(PropKey(DID, 2, 2), 2)])
        assert res[0].code == 0 and dev.legacy_props["mode"] == "favorite"
        vals = await t.get_props([PropKey(DID, 2, 2), PropKey(DID, 3, 3), PropKey(DID, 3, 2)])
        assert [v.value for v in vals] == [2, pytest.approx(23.6), 12]
        assert dev.requests[-1]["method"] == "get_prop"
    finally:
        await t.stop()
        dev.close()
