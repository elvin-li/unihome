"""Hypothesis settings for the fuzz/property tests.

Deterministic by default (``derandomize``) so CI never flakes on a random seed,
and no example database on disk. ``UNIHOME_FUZZ_EXAMPLES`` raises the example
count for a long local run, e.g. ``UNIHOME_FUZZ_EXAMPLES=5000``.
"""
from __future__ import annotations

import os

try:
    from hypothesis import HealthCheck, settings
except ModuleNotFoundError:  # pragma: no cover - allow pure-stdlib tests in tests/tfuzz/ to run without hypothesis
    settings = None  # type: ignore[assignment]
else:
    settings.register_profile(
        "unihome-fuzz",
        max_examples=int(os.environ.get("UNIHOME_FUZZ_EXAMPLES", "200")),
        deadline=None,
        derandomize=not os.environ.get("UNIHOME_FUZZ_RANDOM"),
        database=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
    )
    settings.load_profile("unihome-fuzz")
