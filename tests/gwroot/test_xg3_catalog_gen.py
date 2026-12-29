"""XG3 catalog generator: walrus/concatenated ``spec`` values and the 9d98b3a sync (issue #142)."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NEW_MODELS = (
    "TRADFRI SHORTCUT Button", 8179, 35845, 15599, 23985, 22819, 28245,
    21608, 21504, 30198, 35413, 18110, 24462,
)


def _gen():
    spec = importlib.util.spec_from_file_location("xg3_catalog_gen", ROOT / "third_party/xg3/catalog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def doc():
    return _gen().extract()


def _entry(doc, model):
    return next(e for e in doc["devices"] if any(m["model"] == model for m in e["models"]))


def test_walrus_and_concatenated_specs_are_extracted(doc):
    yeelight = _entry(doc, 17160)["spec"]   # ``(es1_spec := [...])``
    es1 = _entry(doc, 10441)["spec"]        # ``es1_spec + [...]``
    assert yeelight and es1
    base = [c["attr"] for c in yeelight]
    assert [c["attr"] for c in es1[: len(yeelight)]] == base
    assert {"occupancy_delay", "sensitivity", "approach_event"} <= {c["attr"] for c in es1[len(yeelight):]}
    assert {"occupancy", "absence_duration"} <= set(base)


def test_spec_name_reuse_resolves_in_order(tmp_path):
    gen = _gen()
    src = (
        "DEVICES = [{1: ['A', 'a', 'a.x'], 'spec': (base := [BaseConv('one', 'sensor', mi='2.p.1')])},\n"
        "           {2: ['B', 'b', 'b.x'], 'spec': base + [BaseConv('two', 'sensor', mi='2.p.2')]}]\n"
    )
    dev = tmp_path / "devices.py"
    dev.write_text(src, encoding="utf-8")
    out = gen.extract(dev, ROOT / "third_party/xg3/upstream/core/converters/const.py")
    specs = [[c["attr"] for c in e["spec"]] for e in out["devices"]]
    assert specs == [["one"], ["one", "two"]]


def test_unknown_spec_name_is_an_error(tmp_path):
    gen = _gen()
    dev = tmp_path / "devices.py"
    dev.write_text("DEVICES = [{1: ['A', 'a', 'a.x'], 'spec': missing + []}]\n", encoding="utf-8")
    with pytest.raises(gen._Unresolved):
        gen.extract(dev, ROOT / "third_party/xg3/upstream/core/converters/const.py")


def test_new_upstream_models_are_in_the_catalog(doc):
    models = {m["model"] for e in doc["devices"] for m in e["models"]}
    assert set(NEW_MODELS) <= models
    assert doc["meta"]["commit"] == "9d98b3a4058fcc7fd6f8c53a0ff6be185361e035"


def test_no_spec_uses_an_unsupported_expression():
    tree = ast.parse((ROOT / "third_party/xg3/upstream/core/devices.py").read_text(encoding="utf-8"))
    ok = (ast.List, ast.NamedExpr, ast.BinOp, ast.Name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "spec":
                    assert isinstance(v, ok), ast.dump(v)[:80]
