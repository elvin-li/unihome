"""Router tuning reaches the stack through the entry options (panel "Routing" section)."""
from __future__ import annotations

import dataclasses

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.unihome.core import settings as S
from custom_components.unihome.core.stack_adapter import to_stack_options
from unihome.core.types import TransportKind
from unihome.router.config import RouterConfig

from ..ha.conftest import light_info


def test_router_field_defaults_match_router_config():
    cfg = RouterConfig()
    names = {f.name for f in dataclasses.fields(RouterConfig)}
    for key, (name, typ, dflt, lo, hi) in S.ROUTER_FIELDS.items():
        assert name in names, key
        assert getattr(cfg, name) == dflt, key
        f = next(f for f in S.SCHEMA if f["key"] == key)
        assert f["type"] == typ and f["default"] == dflt and f["section"] == "routing"
        assert {"zh", "en"} <= set(f["label"]) and {"zh", "en"} <= set(f["help"])
        if lo is not None:
            assert f["min"] == lo and f["max"] == hi and lo <= dflt <= hi


def test_defaults_store_nothing_and_stack_gets_no_overrides():
    assert S.flat_options({})["router_attempt_timeout"] == 10.0
    assert to_stack_options({})["router"] == {}
    out = S.apply_flat({"router_attempt_timeout": 10, "router_hedge_reads": True}, {})
    assert out["router"] == {}


def test_changed_values_are_stored_by_router_name_and_passed_on():
    out = S.apply_flat({"router_attempt_timeout": 2.5, "router_hedge_to_cloud": True,
                        "router_breaker_failures": 5, "router_breaker_cooldown": 30}, {})
    assert out["router"] == {"attempt_timeout": 2.5, "hedge_to_cloud": True,
                             "breaker_failures": 5, "breaker_cooldown": 30.0}
    flat = S.flat_options(out)
    assert flat["router_attempt_timeout"] == 2.5 and flat["router_breaker_failures"] == 5
    assert to_stack_options(out)["router"] == out["router"]
    # back to the default removes the override
    again = S.apply_flat({"router_attempt_timeout": 10.0}, out)
    assert "attempt_timeout" not in again["router"] and again["router"]["breaker_failures"] == 5


@pytest.mark.parametrize("bad", [
    {"router_attempt_timeout": 0.1}, {"router_attempt_timeout": 61}, {"router_attempt_timeout": "5"},
    {"router_attempt_timeout": True}, {"router_hedge_reads": 1}, {"router_breaker_failures": 2.5},
    {"router_breaker_failures": 0}, {"router_breaker_cooldown": 601},
])
def test_bad_router_values_are_rejected(bad):
    with pytest.raises(S.SettingsError):
        S.apply_flat(bad, {})


def test_bad_or_unknown_stored_router_values_are_dropped():
    stored = {"router": {"attempt_timeout": "x", "hedge_reads": False, "coalesce_window": 9,
                         "breaker_failures": 99}}
    assert S.router_overrides(stored) == {"hedge_reads": False}
    flat = S.flat_options(stored)
    assert flat["router_attempt_timeout"] == 10.0 and flat["router_breaker_failures"] == 3
    assert flat["router_hedge_reads"] is False
    assert S.router_overrides({"router": "nope"}) == {}
    assert S.flat_options({"router": "nope"})["router_hedge_reads"] is True


@given(st.floats(min_value=0.5, max_value=60.0, allow_nan=False))
def test_any_valid_timeout_roundtrips(v):
    out = S.apply_flat({"router_attempt_timeout": v}, {})
    assert S.flat_options(out)["router_attempt_timeout"] == v
    assert S.router_overrides(out).get("attempt_timeout", 10.0) == v


async def test_panel_setting_reaches_the_running_router(hass, harness, ws):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    assert entry.runtime_data.stack.router.config.attempt_timeout == 10.0
    _, _, res = await ws("unihome/settings_set", options={"router_attempt_timeout": 1.5,
                                                         "router_hedge_reads": False})
    assert res["options"]["router_attempt_timeout"] == 1.5
    await hass.async_block_till_done()
    assert hass.config_entries.reloads == 1
    cfg = entry.runtime_data.stack.router.config
    assert cfg.attempt_timeout == 1.5 and cfg.hedge_reads is False
    _, _, got = await ws("unihome/settings_get")
    assert got["options"]["router_hedge_reads"] is False
    assert {"router_attempt_timeout", "router_breaker_cooldown"} <= {f["key"] for f in got["schema"]}
