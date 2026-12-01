"""Fuzz/property tests for legacy miio->miot mapping and customizes store parsing (R8 fuzz3)."""
from __future__ import annotations

import json
import math

from hypothesis import given
from hypothesis import strategies as st

from unihome.core.customizes import miio2miot as M2M
from unihome.core.customizes import store as ST

from .strategies import json_values

_TEMPLATES = st.one_of(
    st.none(),
    st.sampled_from([
        "{{ value / 100 }}",
        "{{ value|default(0) / 10 }}",
        "{{ value / 0 }}",
        "{{ value / 1.2.3 }}",
        "{{ value / . }}",
        "{{ [value] }}",
        "{{ [value|int] }}",
        "{{ [value|int(0)] }}",
        "{{ [value|int - 1] }}",
        "{{ [value|int(0) * 25] }}",
        "{{ [100 if value else 0] }}",
        "{{ [\"on\" if value else \"off\"] }}",
    ]),
    st.text(max_size=30),
)

_FMTS = st.one_of(st.none(), st.sampled_from(["onoff", "bool", "other"]), st.text(max_size=8))
_RATIOS = st.one_of(
    st.none(),
    st.floats(allow_nan=True, allow_infinity=True),
    st.sampled_from([0.0, 0.01, 0.1, 1.0, 10.0, float("inf"), float("nan")]),
)
_MAPS = st.one_of(st.none(), st.dictionaries(st.text(max_size=6), json_values, max_size=4))


@given(
    prop=st.text(max_size=12),
    setter=st.one_of(st.none(), st.text(max_size=12)),
    set_tpl=_TEMPLATES,
    tpl=_TEMPLATES,
    mapping=_MAPS,
    fmt=_FMTS,
    ratio=_RATIOS,
    raw=json_values,
)
def test_miio_rule_decode_encode_never_raises(prop, setter, set_tpl, tpl, mapping, fmt, ratio, raw):
    rule = M2M.MiioRule(prop=prop, setter=setter, set_template=set_tpl, template=tpl,
                        mapping=mapping, fmt=fmt, ratio=ratio)
    out = rule.decode(raw)
    if isinstance(out, float):
        assert math.isfinite(out) or (isinstance(raw, float) and not math.isfinite(raw))
    enc = rule.encode(raw)
    assert enc is None or (isinstance(enc, tuple) and len(enc) == 2 and isinstance(enc[1], list))


_SPEC_VAL = st.one_of(
    json_values,
    st.fixed_dictionaries({}, optional={
        "prop": st.one_of(st.text(max_size=10), json_values),
        "setter": st.one_of(st.booleans(), st.text(max_size=10), json_values),
        "set_template": st.one_of(_TEMPLATES, json_values),
        "template": st.one_of(_TEMPLATES, json_values),
        "dict": st.one_of(_MAPS, json_values),
        "format": st.one_of(_FMTS, json_values),
        "value_ratio": st.one_of(_RATIOS, json_values),
    }),
)

_MODEL_ENTRY = st.one_of(
    json_values,
    st.text(max_size=12),
    st.fixed_dictionaries({}, optional={
        "without_props": json_values,
        "extend_model": st.one_of(st.text(max_size=12), json_values),
        "miio_specs": st.one_of(
            json_values,
            st.dictionaries(
                st.one_of(st.sampled_from(["prop.2.1", "prop.2.2", "prop.3.1", "bad"]), st.text(max_size=10)),
                _SPEC_VAL,
                max_size=4,
            ),
        ),
    }),
)

_MODEL_TABLE = st.dictionaries(
    st.one_of(st.sampled_from(["a.b.c", "a.b.d"]), st.text(max_size=10)),
    _MODEL_ENTRY,
    max_size=5,
)


@given(_MODEL_TABLE, st.one_of(st.none(), st.sampled_from(["a.b.c", "a.b.d"]), st.text(max_size=10)))
def test_miio2miot_for_model_handles_arbitrary_tables(monkeypatch_table, model):
    orig = M2M._data
    M2M._data = lambda: monkeypatch_table  # type: ignore[assignment]
    try:
        res = M2M.for_model(model)
        assert res is None or isinstance(res, M2M.MiioModelMap)
        if res is not None:
            assert isinstance(res.legacy_map(), dict)
            for rule in res.rules.values():
                rule.decode("on")
                rule.encode(True)
    finally:
        M2M._data = orig


def test_miio2miot_regressions(tmp_path, monkeypatch):
    # Regression: division by zero in template, inf/nan ratio, OverflowError on int(inf), non-dict JSON root
    r_div0 = M2M.MiioRule(prop="p", template="{{ value / 0 }}")
    assert r_div0.decode(5) == 5
    r_bad = M2M.MiioRule(prop="p", template="{{ value / 1.2.3 }}")
    assert r_bad.decode(5) == 5
    r_ratio = M2M.MiioRule(prop="p", setter="set_p", ratio=0.1)
    assert r_ratio.encode(float("inf")) is None
    assert r_ratio.encode(float("nan")) is None
    assert r_ratio.encode("not-a-num") is None
    r_int = M2M.MiioRule(prop="p", setter="set_p", set_template="{{ [value|int] }}")
    assert r_int.encode(float("inf")) == ("set_p", [0])

    # Non-dict JSON data file never crashes _data()
    bad_file = tmp_path / "miio2miot.json"
    bad_file.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    monkeypatch.setattr(M2M, "DATA", bad_file)
    M2M._data.cache_clear()
    try:
        assert M2M._data() == {}
        assert M2M.for_model("any.model.v1") is None
    finally:
        M2M._data.cache_clear()


@given(json_values)
def test_customizes_store_parse_never_raises(doc):
    c = ST.parse(doc)
    assert isinstance(c, ST.Customizes)
    c.model_options("xiaomi.light.v1")
    c.entity_options("xiaomi.light.v1")
    c.has_model("xiaomi.light.v1")
    c.known_models()
