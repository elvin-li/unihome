import json
import re
from pathlib import Path

import pytest

from unihome.core.customizes import load_customizes
from unihome.core.customizes.store import DATA_FILE, Customizes, parse

REPO = Path(__file__).resolve().parents[2]


def test_shipped_data_is_large_and_attributed():
    cz = load_customizes()
    m = cz.meta
    assert m["license"] == "Apache-2.0" and m["source"] == "al-one/hass-xiaomi-miot"
    assert re.fullmatch(r"[0-9a-f]{40}", m["sha"])
    assert m["models"] >= 500 and m["entity_options"] >= 150 and m["global_converters"] >= 30
    assert len(cz.known_models()) >= 350
    assert m["skipped"] == []
    # counts in meta agree with the data
    assert len(set(cz.models) | set(cz.entities)) == m["models"]
    assert sum(len(v) for v in cz.entities.values()) == m["entity_options"]


def test_notice_names_the_pinned_commit():
    notice = (REPO / "third_party/miot/NOTICE.md").read_text()
    assert load_customizes().meta["sha"] in notice and "Apache License 2.0" in notice
    assert "Apache License" in (REPO / "third_party/miot/LICENSE").read_text()[:200]


def test_no_personal_data_in_shipped_file():
    text = DATA_FILE.read_text(encoding="utf-8")
    assert not re.search(r"\b192\.168\.|/Users/|/home/|\btoken\b.*[0-9a-f]{32}", text)
    assert not re.search(r"\b[0-9a-f]{32}\b", text)  # nothing key shaped


def test_pattern_specificity_exact_beats_glob():
    cz = parse({"models": {
        "a.*": {"interval_seconds": 10, "sensor_properties": ["x"]},
        "a.b.*": {"interval_seconds": 20, "sensor_properties": ["y"]},
        "a.b.c": {"interval_seconds": 30},
    }})
    o = cz.model_options("a.b.c")
    assert o["interval_seconds"] == 30
    assert o["sensor_properties"] == ["x", "y"]      # lists union across patterns
    assert cz.model_options("a.b.d")["interval_seconds"] == 20
    assert cz.model_options("a.z")["interval_seconds"] == 10
    assert cz.model_options("q.z") == {}
    assert cz.has_model("a.z") and not cz.has_model("q.z")


def test_replace_lists_are_not_unioned():
    cz = parse({"models": {"a.*": {"open_texts": ["up"]}, "a.b": {"open_texts": ["rise"]}}})
    assert cz.model_options("a.b")["open_texts"] == ["rise"]


def test_entity_options_merge_by_property():
    cz = parse({"entities": {"a.*": {"t": {"unit_of_measurement": "C"}}, "a.b": {"t": {"value_ratio": 0.1}, "h": {"x": 1}}}})
    assert cz.entity_options("a.b") == {"t": {"unit_of_measurement": "C", "value_ratio": 0.1}, "h": {"x": 1}}


def test_user_layer_wins_and_does_not_mutate_shipped():
    base = parse({"models": {"a.b": {"select_properties": ["x"], "interval_seconds": 5}}})
    user = {"a.b": {"select_properties": "y, z", "interval_seconds": 1}, "a.b:t": {"value_ratio": 2},
            "bogus": "not a mapping"}
    merged = base.with_user(user)
    o = merged.model_options("a.b")
    assert o["select_properties"] == ["y", "z"] and o["interval_seconds"] == 1
    assert merged.entity_options("a.b") == {"t": {"value_ratio": 2}}
    assert base.model_options("a.b")["select_properties"] == ["x"]
    assert base.entity_options("a.b") == {}
    assert base.with_user(None) is base


def test_shipped_cache_is_shared_and_user_copy_is_isolated():
    a = load_customizes()
    assert load_customizes() is a
    b = load_customizes({"zz.model": {"interval_seconds": 3}})
    assert b is not a and not a.has_model("zz.model") and b.has_model("zz.model")


def test_known_models_have_no_globs():
    assert all(not any(c in m for c in "*?[") for m in load_customizes().known_models())


@pytest.mark.parametrize("model,prop,key,value", [
    ("zhimi.humidifier.ca4", "water_level", "value_ratio", pytest.approx(0.8333, abs=1e-3)),
    ("lumi.sensor_wleak.aq1", None, "time_start_offset", -31536000),
])
def test_known_upstream_entries(model, prop, key, value):
    cz = load_customizes()
    got = cz.entity_options(model)[prop] if prop else cz.model_options(model)
    assert got[key] == value


def test_data_file_is_valid_json_with_expected_sections():
    doc = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    assert set(doc) == {"meta", "models", "entities", "global_converters"}
    assert isinstance(Customizes, type)
