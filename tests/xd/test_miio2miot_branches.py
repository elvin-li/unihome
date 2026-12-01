"""PARITY P1-8 branch coverage: decode/encode shapes, data loading failures, alias depth,
malformed entries."""
from __future__ import annotations

import pytest

from unihome.core.customizes import miio2miot as mm
from unihome.core.customizes.miio2miot import MiioRule


@pytest.mark.parametrize("rule, raw, want", [
    (MiioRule("p", mapping={"true": 1}), True, 1),
    (MiioRule("p", mapping={"x": 1}), "y", "y"),
    (MiioRule("p", fmt="onoff"), 3, 3),
    (MiioRule("p", fmt="bool"), "1", True),
    (MiioRule("p", fmt="bool"), "false", False),
    (MiioRule("p", fmt="bool"), 2.5, 2.5),
    (MiioRule("p", ratio=0.5), 10, 5.0),
    (MiioRule("p", ratio=0.5), True, True),
    (MiioRule("p", template="{{ value / 10 }}"), "x", "x"),
    (MiioRule("p", template="{{ value|default(0) / 10 }}"), None, 0.0),
    (MiioRule("p", template="{{ value * 3 }}"), 7, 7),
])
def test_decode(rule, raw, want):
    assert rule.decode(raw) == want


@pytest.mark.parametrize("rule, value, want", [
    (MiioRule("p"), 1, None),
    (MiioRule("p", setter="s", mapping={"a": 1}), 9, None),
    (MiioRule("p", setter="s", mapping={"2": "two"}), "two", ("s", [2])),
    (MiioRule("p", setter="s", ratio=0.1), 3, ("s", [30])),
    (MiioRule("p", setter="s", template="{{ value / 10 }}"), 3, None),
    (MiioRule("p", setter="s"), "v", ("s", ["v"])),
    (MiioRule("p", setter="s", set_template="{{ [\"on\" if value else \"off\"] }}"), 0, ("s", ["off"])),
    (MiioRule("p", setter="s", set_template="{{ [value|int] }}"), "x", ("s", [0])),
    (MiioRule("p", setter="s", set_template="{{ [value|int(0) * 25] }}"), 2, ("s", [50])),
    (MiioRule("p", setter="s", set_template="{{ [value] }}"), 4, ("s", [4])),
])
def test_encode(rule, value, want):
    assert rule.encode(value) == want


@pytest.fixture
def fake_data(monkeypatch):
    def use(models):
        monkeypatch.setattr(mm, "_data", lambda: models)
    return use


def test_entries_aliases_and_malformed(fake_data):
    loop = {f"m{i}": f"m{i + 1}" for i in range(10)}
    fake_data({
        **loop,
        "a": "b", "b": {"extend_model": "c", "miio_specs": {"prop.2.1": {"prop": "power", "setter": True}}},
        "c": {"miio_specs": {"prop.2.2": {"prop": "mode", "setter": 5, "set_template": 3, "template": 4,
                                          "dict": "no", "format": 1, "value_ratio": True}}},
        "bad": 7, "empty": {"miio_specs": {"x.1": {"prop": "p"}, "prop.2.1": "no", "prop.2.2": {"prop": 1}}},
        "custom": {"without_props": True, "miio_specs": {"prop.2.1": {"prop": "p"}}},
    })
    m = mm.for_model("a")
    assert m.rules[(2, 1)].setter == "set_power"
    r = m.rules[(2, 2)]
    assert (r.setter, r.set_template, r.template, r.mapping, r.fmt, r.ratio) == (None,) * 6
    assert m.legacy_map() == {"2.1": "power", "2.2": "mode"}
    assert mm.for_model("m0") is None          # alias chain deeper than 6
    assert mm.for_model("bad") is None and mm.for_model("empty") is None
    assert mm.for_model("custom") is None and mm.for_model(None) is None and mm.for_model("") is None
    assert "a" in mm.models()


def test_unreadable_data_file(monkeypatch, tmp_path):
    mm._data.cache_clear()
    try:
        monkeypatch.setattr(mm, "DATA", tmp_path / "missing.json")
        assert mm._data() == {}
        mm._data.cache_clear()
        (tmp_path / "bad.json").write_text("{")
        monkeypatch.setattr(mm, "DATA", tmp_path / "bad.json")
        assert mm._data() == {}
    finally:
        mm._data.cache_clear()


# ------------------------------------------------------------------ LAN legacy writes

from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue  # noqa: E402
from unihome.transports.base import NotSupported  # noqa: E402
from unihome.transports.miio_lan import MiioError, MiioLanTransport  # noqa: E402

from tests.miio.fake_device import FAKE_TOKEN, FakeDevice  # noqa: E402

DID = "55500012"
MODEL = "zhimi.airpurifier.m1"


class Purifier(FakeDevice):
    """set_mode answers ok, set_led_b answers an error, set_level_favorite answers 'busy'."""

    def handle(self, method, params):
        if method == "set_mode":
            return {"result": ["ok"]}
        if method == "set_led_b":
            return {"error": {"code": -5001, "message": "busy"}}
        if method == "set_level_favorite":
            return {"result": ["busy"]}
        if method == "set_properties" and getattr(self, "set_error", None):
            return {"error": {"code": self.set_error, "message": "x"}}
        return super().handle(method, params)


async def _lan(dev, **extra):
    info = DeviceInfo(did=DID, model=MODEL, token=FAKE_TOKEN, ip="127.0.0.1",
                      extra={"miio_port": dev.port, **extra})
    t = MiioLanTransport(EventBus(), [info], bind_host="127.0.0.1", timeout=0.2, retry_delay=0.01)
    await t.start()
    return t


async def test_legacy_write_results_per_property():
    dev = await Purifier.create(legacy=True)
    t = await _lan(dev, miio_legacy=True)
    try:
        res = await t.set_props([PropValue(PropKey(DID, 2, 2), 1),        # ok
                                 PropValue(PropKey(DID, 5, 2), True),     # device error
                                 PropValue(PropKey(DID, 8, 1), 3),        # not ok answer
                                 PropValue(PropKey(DID, 3, 3), 20),       # templated read: no setter shape
                                 PropValue(PropKey(DID, 9, 9), 1)])       # not mapped
        assert [r.code for r in res] == [0, -5001, -1, -4004, -4004]
        with pytest.raises(NotSupported):
            await t.set_props([PropValue(PropKey(DID, 9, 9), 1)])
    finally:
        await t.stop()
        dev.close()


async def test_other_set_errors_still_raise():
    dev = await Purifier.create()
    dev.set_error = -4000
    dev.props = {(2, 2): 0}
    t = await _lan(dev)
    try:
        with pytest.raises(MiioError):
            await t.set_props([PropValue(PropKey(DID, 2, 2), 1)])
    finally:
        await t.stop()
        dev.close()


async def test_explicit_legacy_map_wins_over_shipped_data():
    dev = await Purifier.create(legacy=True)
    dev.legacy_props = {"custom": 5}
    t = await _lan(dev, miio_legacy_map={"2.2": "custom"})
    try:
        vals = await t.get_props([PropKey(DID, 2, 2)])
        assert vals[0].value == 5                  # raw: no shipped value map applied
    finally:
        await t.stop()
        dev.close()
