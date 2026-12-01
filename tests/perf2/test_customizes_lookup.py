"""R7 perf2: the cached model lookup in Customizes returns exactly what the plain scan did."""
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from unihome.core.customizes.store import Customizes, _specificity, load_customizes


def _scan(model, table):
    """The pre-R7 lookup: every key tried, stable sort by specificity."""
    hits = [(s, v) for p, v in table.items() if (s := _specificity(p, model)) is not None]
    hits.sort(key=lambda t: t[0])
    return [v for _, v in hits]


_part = st.sampled_from(["a", "b", "ab", "x.y", "*", "?", "[ab]", ".", "1", "lumi", "*.v1"])
_pat = st.lists(_part, min_size=1, max_size=4).map("".join)


@settings(max_examples=300, deadline=None)
@given(st.lists(_pat, max_size=12, unique=True), st.lists(_pat, min_size=1, max_size=5))
def test_same_values_same_order_as_a_full_scan(keys, models):
    table = {k: {"i": i} for i, k in enumerate(keys)}
    cz = Customizes(models=table)
    for m in [*models, *models]:                     # second pass comes from the cache
        got = cz._ordered(m, cz.models)
        assert got == _scan(m, table)
        assert all(a is b for a, b in zip(got, _scan(m, table)))


def test_shipped_data_every_model_matches_the_scan():
    cz = load_customizes()
    names = [*cz.known_models()[:150], "lumi.sensor_x.v9", "zhimi.fan.za9", "nobody.none.v1"]
    for m in names:
        assert cz._ordered(m, cz.models) == _scan(m, cz.models)
        assert cz._ordered(m, cz.entities) == _scan(m, cz.entities)
        assert cz.model_options(m) == cz.model_options(m)


def test_exact_key_with_glob_characters_counts_once():
    cz = Customizes(models={"a*": {"g": 1}, "a?": {"q": 1}})
    assert cz._ordered("a*", cz.models) == [{"q": 1}, {"g": 1}]   # "a?" glob, then exact "a*"
    assert cz._ordered("ab", cz.models) == [{"g": 1}, {"q": 1}]   # equal scores keep table order


def test_a_new_table_object_is_not_served_from_the_old_cache():
    cz = Customizes(models={"a.*": {"v": 1}})
    assert cz._ordered("a.b", cz.models) == [{"v": 1}]
    cz.models = {"a.b": {"v": 2}}
    assert cz._ordered("a.b", cz.models) == [{"v": 2}]
    cz.models["a.*"] = {"v": 3}                       # grown in place: index rebuilt
    assert cz._ordered("a.b", cz.models) == [{"v": 3}, {"v": 2}]


def test_cache_is_bounded():
    cz = Customizes(models={"m.*": {}})
    for i in range(5000):
        cz._ordered(f"m.{i}", cz.models)
    assert len(cz._hits) <= 4097


def test_with_user_starts_with_empty_caches():
    base = Customizes(models={"m.*": {"a": 1}})
    base._ordered("m.x", base.models)
    user = base.with_user({"m.x": {"b": 2}})
    assert user._hits == {} and user.model_options("m.x") == {"a": 1, "b": 2}
