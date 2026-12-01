"""R7 perf2 bug found by the lookup equivalence test: list options holding dicts could not be
unioned (``TypeError: unhashable type: 'dict'``), so dmaker.fan.p11/p15/p33 lost every
customization and fell back to plain spec rules."""
from __future__ import annotations

from unihome.core.customizes.store import Customizes, _merge_opts, load_customizes
from unihome.core.entities import build_entities


def test_lists_of_dicts_are_unioned_by_value():
    conv = {"class": "MiotFanConv", "services": ["fan"]}
    other = {"class": "MiotLightConv", "services": ["light"]}
    into = {"append_converters": [dict(conv)]}
    _merge_opts(into, {"append_converters": [dict(conv), other]})
    assert into["append_converters"] == [conv, other]
    into["append_converters"][1]["services"].append("x")      # a copy, not the source
    assert other["services"] == ["light"]


def test_hashable_lists_keep_their_union_order():
    into = {"a": ["x", "y"]}
    _merge_opts(into, {"a": ["y", "z"]})
    assert into["a"] == ["x", "y", "z"]


def test_every_shipped_model_merges():
    cz = load_customizes()
    for m in cz.known_models():
        cz.model_options(m)
        cz.entity_options(m)
    opts = cz.model_options("dmaker.fan.p11")
    assert opts["percentage_property"] == "fan.status"
    assert isinstance(opts["append_converters"], list) and opts["append_converters"]


def test_layered_patterns_with_dict_lists():
    cz = Customizes(models={"dmaker.fan.*": {"append_converters": [{"c": 1}]},
                            "dmaker.fan.p11": {"append_converters": [{"c": 1}, {"c": 2}]}})
    assert cz.model_options("dmaker.fan.p11") == {"append_converters": [{"c": 1}, {"c": 2}]}


def test_entities_for_p11_do_not_fall_back(caplog):
    from tests.entities.specs import fan_levels
    ents = build_entities(fan_levels(), "dmaker.fan.p11")
    assert ents
    assert "customizations failed" not in caplog.text
