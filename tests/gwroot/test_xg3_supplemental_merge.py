"""UniHome supplemental XG3 entries win over upstream entries and take their extra converters."""
from __future__ import annotations

import gzip
import json

import pytest

from unihome.ble import catalog as ble_cat
from unihome.transports.gateway_root.converters import catalog

CLAIMED = {
    8179: (8179, "xiaomi.toothbrush.t501", "soocare.toothbrush.1501"),
    23985: (23985, "vchon.sensor_ht.mbs17"),
    "yeeloc.etool.m09": ("yeeloc.etool.m09", 15599),
    "xiaomi.switch.w2b": ("xiaomi.switch.w2b", 28245, "28245"),
    "xiaomi.switch.w3": ("xiaomi.switch.w3", 21608),
    "TRADFRI SHORTCUT Button": ("TRADFRI SHORTCUT Button", "E1812", "ikea.remote.e1812"),
    30198: (30198, "dooya.motor.1545mc"),
}


@pytest.fixture(scope="module")
def cat() -> catalog.Catalog:
    with gzip.open(catalog.DATA, "rt", encoding="utf-8") as f:
        return catalog.Catalog(json.load(f))


def _attrs(prof, mi=False):
    return [(c.attr, c.mi) if mi else c.attr for c in prof.spec]


def test_every_key_of_a_claimed_model_resolves_to_the_unihome_entry(cat):
    sup = {e["models"][0]["model"]: e for e in catalog._supplemental_entries()}
    for model, keys in CLAIMED.items():
        own = [c["attr"] for c in sup[model]["spec"]]
        for k in keys:
            prof = cat.profile(k)
            assert prof is not None, k
            assert _attrs(prof)[: len(own)] == own, k


def test_unihome_converters_come_first_and_upstream_ones_are_merged(cat):
    t501 = cat.profile(8179)
    assert ("battery", 4106) in _attrs(t501, mi=True) and ("brush_head_left", "4.p.1041") in _attrs(t501, mi=True)
    mbs = cat.profile(23985)
    assert {4100, 4102, 4106, 18433, 18434, 19459} <= {c.mi for c in mbs.spec}
    w2b = cat.profile("xiaomi.switch.w2b")
    assert {"channel_1", "channel_2", "led", "fault", "wiring_method", "chip_temperature",
            "anti_flicker", "sensor_mode_1", "sensor_mode_2"} <= set(_attrs(w2b))
    # one converter per MIoT property: upstream switch_1/indicator_light share mi with ours
    assert not {"switch_1", "switch_2", "indicator_light"} & set(_attrs(w2b))
    w3 = cat.profile(21608)
    assert {"channel_3", "led", "fault", "temperature", "wiring_method", "switch_mode_3",
            "sensor_mode_3"} <= set(_attrs(w3))
    assert not {"switch_1", "indicator_light_all"} & set(_attrs(w3))
    sc = cat.profile("E1812")
    assert _attrs(sc)[:2] == ["button", "battery"] and _attrs(sc).count("battery") == 1


def test_dooya_run_state_follows_miot_spec(cat):
    runs = [c for c in cat.profile(30198).spec if c.attr == "run_state"]
    assert len(runs) == 1
    assert dict(runs[0].params["map"]) == {1: "opening", 2: "closing", 3: "stop"}
    assert {"position", "target_position", "motor_reverse"} <= set(_attrs(cat.profile(30198)))


def test_moved_model_rows_leave_their_upstream_entry(cat):
    w2 = cat.profile(21607)
    assert [m.model for m in w2.models] == [21607]
    assert {"switch_1", "switch_2", "indicator_light"} <= set(_attrs(w2))
    assert all(15599 not in [m.model for m in p.models] for p in cat.profiles if p is not cat.profile(15599))


def test_2wpro2_resolves_to_upstream_21504(cat):
    hit = cat.lookup("xiaomi.switch.2wpro2")
    assert hit is not None and hit[1].model == 21504
    assert cat.lookup(17768)[1].model == 17768
    assert "xiaomi.switch.2wpro2" not in {k for keys in catalog._EXTRA_ALIASES.values() for k in keys}


def test_rodata_matches_python_catalog(cat):
    if not catalog._use_rodata():
        pytest.skip("native .rodata catalog not loaded")
    keys = {k for ks in CLAIMED.values() for k in ks} | {21607, 21504, "xiaomi.switch.2wpro2", 17768}
    for k in keys:
        a, b = cat.lookup(k), catalog._rodata_lookup_cached(k)
        assert a is not None and b is not None, k
        assert a[0].spec == b[0].spec and a[0].models == b[0].models and a[1] == b[1], k


def test_entities_keep_unihome_keys():
    assert {"channel_1", "channel_2", "led", "fault"} <= {e.key for e in ble_cat.entities_for("xiaomi.switch.w2b")}
    assert {"channel_1", "channel_2", "channel_3", "led", "temperature"} <= {
        e.key for e in ble_cat.entities_for("xiaomi.switch.w3")}
