"""perf3: the (name set, pattern tuple) -> hit cache gives the same answers as matching each glob."""
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from unihome.core.customizes import names as N


def _ref_hit(names, patterns):
    pats = [N._compile(p) for p in patterns if p and p.strip()]
    return bool(pats) and any(p.match(n) for n in names for p in pats)


_glob = st.text(alphabet="ab*?[]!.-_ ", max_size=6)
_names = st.lists(st.text(alphabet="ab.-_", max_size=6), max_size=5)


@settings(max_examples=500, deadline=None)
@given(_names, st.lists(_glob, max_size=4))
def test_cached_path_matches_reference(names, patterns):
    want = _ref_hit(names, patterns)
    assert N._hit(frozenset(names), tuple(patterns)) is want
    assert N._hit(frozenset(names), list(patterns)) is want      # list patterns take the same path
    assert N._hit(frozenset(names), tuple(patterns)) is want      # second call answers from the cache


def test_frozensets_hit_the_cache_and_plain_sets_do_not():
    N._hit_cached.cache_clear()
    key = frozenset({"fan", "fan-2"})
    assert N._hit(key, ("fan*",)) is True
    assert N._hit(key, ("fan*",)) is True
    info = N._hit_cached.cache_info()
    assert (info.hits, info.misses) == (1, 1)
    assert N._hit({"fan"}, ("fan*",)) is True                     # a mutable set is never a cache key
    assert N._hit_cached.cache_info().currsize == 1


def test_blank_and_empty_patterns_never_hit_on_the_cached_path():
    assert N._hit(frozenset({"fan"}), ("", "  ")) is False
    assert N._hit(frozenset({"fan"}), ()) is False
    assert N._hit(frozenset(), ("*",)) is False
