import json
import textwrap

import pytest

from unihome.core.customizes import importer

SRC = textwrap.dedent('''
    import os
    CHUNK_1 = ["a", "b"]
    RATIO = 1 / 1000
    BASE = {"interval_seconds": 30}
    GLOBAL_CONVERTERS = [
        {"services": ["indicator_light"], "converters": [{"props": ["on"], "domain": "light", "option": {"entity_category": "config"}}]},
        {"services": "light", "class": "MiotLightConv", "kwargs": {"main_props": "on,brightness"}},
    ]
    DEVICE_CUSTOMIZES = {
        "a.b.c1": {"sensor_properties": "x, y ,,z", "slectt_properties": "q", "chunk_coordinators": [{"interval": 5, "props": "a,b"}]},
        "a.b.c1:temp": {"value_ratio": RATIO, "device_class": "temperature"},
        "a.b.*": {**BASE, "chunk_properties": 3 * 2, "append_converters": [{"class": MiotSwitchConv}]},
        "bad": {"x": some_call.attr()},
        "neg": {"time_start_offset": -31536000, "neg": -2.5},
        "a.b.c1": {"select_properties": ["u"]},
    }
    os.system("echo should-never-run > /dev/null")
''')


def test_convert_source_parses_without_executing():
    doc = importer.convert_source(SRC, sha="deadbeef")
    m = doc["meta"]
    assert m["sha"] == "deadbeef" and m["license"] == "Apache-2.0"
    assert m["skipped"] and m["skipped"][0].startswith("bad")
    models = doc["models"]
    # comma lists split, typo key fixed, duplicate model merged
    assert models["a.b.c1"]["sensor_properties"] == ["x", "y", "z"]
    assert models["a.b.c1"]["select_properties"] == ["q", "u"] or models["a.b.c1"]["select_properties"] == ["u"]
    assert models["a.b.c1"]["chunk_coordinators"] == [{"interval": 5, "props": ["a", "b"]}]
    assert m["merged_duplicates"] >= 1
    # spread, arithmetic, converter classes by name
    assert models["a.b.*"]["interval_seconds"] == 30 and models["a.b.*"]["chunk_properties"] == 6
    assert models["a.b.*"]["append_converters"] == [{"class": "MiotSwitchConv"}]
    assert models["neg"] == {"time_start_offset": -31536000, "neg": -2.5}
    assert doc["entities"]["a.b.c1"]["temp"] == {"value_ratio": 0.001, "device_class": "temperature"}
    g = doc["global_converters"]
    assert g[0]["converters"][0]["props"] == ["on"] and g[1]["kwargs"]["main_props"] == ["on", "brightness"]
    assert g[1]["services"] == ["light"] and g[1]["class"] == "MiotLightConv"


def test_missing_table_is_an_error():
    with pytest.raises(ValueError):
        importer.convert_source("X = 1")


def test_dump_is_stable_and_valid_json():
    doc = importer.convert_source(SRC)
    text = importer.dump(doc)
    assert json.loads(text) == json.loads(json.dumps(doc))
    assert importer.dump(importer.convert_source(SRC)) == text
    assert text.count("\n") < 30  # one model per line keeps diffs small


def test_cli(tmp_path, capsys):
    src = tmp_path / "dc.py"
    src.write_text(SRC)
    out = tmp_path / "o" / "x.json"
    assert importer.main([str(src), "--out", str(out), "--sha", "abc"]) == 0
    assert json.loads(out.read_text())["meta"]["sha"] == "abc"
    assert "models" in capsys.readouterr().out
