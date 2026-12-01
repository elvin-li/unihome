"""Shared hypothesis strategies for wire-format fuzzing."""
from __future__ import annotations

import json

from hypothesis import strategies as st

# JSON scalars including the values Python's json accepts beyond the RFC
# (NaN/Infinity) and integers far outside 64 bits.
json_scalars = st.one_of(
    st.none(), st.booleans(),
    st.integers(min_value=-(1 << 70), max_value=1 << 70),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=20),
)
json_values = st.recursive(
    json_scalars,
    lambda kids: st.one_of(st.lists(kids, max_size=5),
                           st.dictionaries(st.text(max_size=8), kids, max_size=5)),
    max_leaves=25,
)


def json_text(obj) -> str:
    return json.dumps(obj)


# JSON documents that are hostile to a parser rather than random
HOSTILE_JSON = [
    b"[" * 100_000,
    b"{\"a\":" * 50_000,
    b"[" * 2_000 + b"]" * 2_000,
    b"\xff\xfe\x00",
    b"",
    b"null",
    b"1e999999",
    b"-Infinity",
    b"NaN",
    b"\"" + b"\\ud800" + b"\"",
    b"1" * 5_000,
    b"{\"id\":1" + b",," * 10 + b"}",
]


def mutate(seed: bytes):
    """Bytes derived from a valid ``seed``: truncations, bit flips, splices."""
    n = len(seed)
    trunc = st.integers(0, n).map(lambda i: seed[:i])
    flip = st.tuples(st.integers(0, max(n - 1, 0)), st.integers(0, 255)).map(
        lambda t: seed[:t[0]] + bytes([(seed[t[0]] if n else 0) ^ (t[1] or 1)]) + seed[t[0] + 1:] if n else bytes([t[1]]))
    splice = st.tuples(st.integers(0, n), st.binary(max_size=16)).map(
        lambda t: seed[:t[0]] + t[1] + seed[t[0]:])
    return st.one_of(trunc, flip, splice, st.binary(max_size=2 * n + 8))
