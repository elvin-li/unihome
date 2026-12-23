"""Tests for PR #127 optional top-level ``unihome:`` YAML overrides and ``ai_direct`` gate."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import pytest
import voluptuous as vol
from homeassistant.helpers import device_registry as dr

from custom_components.unihome import CONFIG_SCHEMA, async_setup
from custom_components.unihome.ai.control import AiManager
from custom_components.unihome.const import (
    AI_DIRECT_LABEL,
    DATA_YAML_OPTIONS,
    DEFAULT_AI_CATALOG_BUDGETS,
    DEFAULT_FEATURES,
    DOMAIN,
    merge_yaml_options,
    normalize_yaml_options,
)
from unihome.ai.catalog import RISK_LOCK
from unihome.ai.plan import Step
from unihome.ai.service import _Pending
from unihome.core.spec import parse_spec
from unihome.core.types import PropKey, PropValue

from tests.ai1.conftest import HEATER, LOCK


def test_normalize_yaml_options_allowlist_and_coercion():
    assert normalize_yaml_options(None) == {}
    assert normalize_yaml_options({}) == {}
    assert normalize_yaml_options({"unknown": 123, "ble_bindkeys": {"aa": "bb"}}) == {}

    raw = {
        "extra_top": "drop",
        "ai": {
            "catalog_max_devices": "9999",       # clamped to 500
            "catalog_max_chars": 10,             # clamped to 256
            "catalog_max_chars_per_device": -5,  # clamped to 0
            "catalog_max_props_per_device": 4.0, # float int -> 4
            "catalog_sensors_first": "true",     # str bool -> True
            "api_key": "secret-should-drop",
            "base_url": "http://evil",
            "enabled": True,
        },
        "features": {
            "primary_labels": "yes",
            "fridge_card": True,
            "ai_direct_label": "false",
            "feature_settings_as_config": 1,     # non-bool int ignored
            "bogus": True,
        },
    }
    norm = normalize_yaml_options(raw)
    assert norm == {
        "ai": {
            "catalog_max_devices": 500,
            "catalog_max_chars": 256,
            "catalog_max_chars_per_device": 0,
            "catalog_max_props_per_device": 4,
            "catalog_sensors_first": True,
        },
        "features": {
            "primary_labels": True,
            "fridge_card": True,
            "ai_direct_label": False,
        },
    }

    # Booleans must never coerce to integers, NaN/inf/fractional floats dropped.
    bad = {
        "ai": {
            "catalog_max_devices": True,
            "catalog_max_chars": float("nan"),
            "catalog_max_chars_per_device": float("inf"),
            "catalog_max_props_per_device": 3.5,
            "catalog_sensors_first": "maybe",
        }
    }
    assert normalize_yaml_options(bad) == {}


def test_merge_yaml_options_non_mutating_and_fallback():
    stored = {
        "log_level": "info",
        "ai": {"enabled": True, "catalog_max_devices": 25, "api_key": "keep"},
        "features": {"primary_labels": True, "fridge_card": False},
    }
    snap = copy.deepcopy(stored)

    merged = merge_yaml_options(
        stored,
        {
            "log_level": "debug",  # not allowlisted -> ignored
            "ai": {"catalog_max_devices": 12, "api_key": "override-ignored"},
            "features": {"fridge_card": True, "unknown": True},
        },
    )
    assert stored == snap  # never mutated
    assert merged["log_level"] == "info"
    assert merged["ai"] == {"enabled": True, "catalog_max_devices": 12, "api_key": "keep"}
    assert merged["features"] == {"primary_labels": True, "fridge_card": True}

    # Removing catalog_max_devices from YAML falls back to stored value (25).
    after_remove = merge_yaml_options(stored, {})
    assert after_remove["ai"]["catalog_max_devices"] == 25
    assert after_remove["features"]["fridge_card"] is False
    assert stored == snap


def test_config_schema_validation():
    assert CONFIG_SCHEMA({}) == {}
    assert CONFIG_SCHEMA({"homeassistant": {"name": "Home"}}) == {"homeassistant": {"name": "Home"}}
    assert CONFIG_SCHEMA({DOMAIN: None}) == {DOMAIN: None}

    valid = {
        DOMAIN: {
            "ai": {
                "catalog_max_devices": 40,
                "catalog_max_chars": 12000,
                "catalog_max_chars_per_device": 400,
                "catalog_max_props_per_device": 8,
                "catalog_sensors_first": True,
            },
            "features": {
                "primary_labels": True,
                "fridge_card": True,
                "ai_direct_label": False,
                "feature_settings_as_config": False,
            },
        }
    }
    assert CONFIG_SCHEMA(valid)[DOMAIN]["ai"]["catalog_max_devices"] == 40

    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"unknown": True}})
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"api_key": "nope"}}})
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"catalog_max_devices": True}}})
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"catalog_max_devices": 0}}})


async def test_async_setup_runtime_options_and_status_payload(hass, harness):
    # Absent unihome: block returns True with empty YAML overrides.
    assert await async_setup(hass, {}) is True
    assert hass.data[DOMAIN][DATA_YAML_OPTIONS] == {}

    # With YAML block present, overrides live only in hass.data and never in entry.options.
    cfg = {
        DOMAIN: {
            "ai": {
                "catalog_max_devices": 15,
                "catalog_max_props_per_device": 6,
                "catalog_sensors_first": True,
            },
            "features": {"fridge_card": True, "ai_direct_label": True},
        }
    }
    assert await async_setup(hass, cfg) is True
    hass.data["_setup_done"] = True  # prevent test stub ConfigEntries.async_setup from re-running with {}
    entry = await harness.setup(options={"ai": {"enabled": True, "catalog_max_devices": 30}})
    rt = entry.runtime_data

    # Stored entry.options untouched.
    assert entry.options["ai"] == {"enabled": True, "catalog_max_devices": 30}
    assert "features" not in entry.options

    # Runtime merged view reflects YAML overrides.
    assert rt.option("ai")["catalog_max_devices"] == 15
    assert rt.option("ai")["catalog_max_props_per_device"] == 6
    assert rt.option("ai")["catalog_sensors_first"] is True
    assert rt.option("ai")["catalog_max_chars"] == DEFAULT_AI_CATALOG_BUDGETS["catalog_max_chars"]
    assert rt.options["features"] == {
        **DEFAULT_FEATURES,
        "fridge_card": True,
        "ai_direct_label": True,
    }

    # Panel status payload exposes features dict.
    st = rt.status_payload()
    assert st["features"]["fridge_card"] is True
    assert st["features"]["ai_direct_label"] is True
    assert st["features"]["primary_labels"] is False

    # Removing YAML key falls back to stored value / default immediately on cache check.
    hass.data[DOMAIN][DATA_YAML_OPTIONS] = {}
    assert rt.option("ai")["catalog_max_devices"] == 30
    assert rt.option("ai")["catalog_max_props_per_device"] == DEFAULT_AI_CATALOG_BUDGETS["catalog_max_props_per_device"]
    assert rt.status_payload()["features"] == DEFAULT_FEATURES


class _FakeAiClient:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply

    async def chat_json(self, _messages: Any) -> dict[str, Any]:
        return dict(self.reply)


class _FakeAiHub:
    def __init__(self) -> None:
        self.specs = {
            "h1": parse_spec(HEATER),
            "h2": parse_spec(HEATER),
            "l1": parse_spec(LOCK),
        }
        self.infos = {
            "h1": SimpleNamespace(did="h1", name="Heater One", model="fake.heater.1"),
            "h2": SimpleNamespace(did="h2", name="Heater Two", model="fake.heater.1"),
            "l1": SimpleNamespace(did="l1", name="Front Door Lock", model="fake.lock.1"),
        }
        self.writes: list[tuple[str, dict[tuple[int, int], Any]]] = []
        self.actions: list[tuple[str, int, int, tuple[Any, ...]]] = []

    @property
    def devices(self) -> dict[str, Any]:
        return self.infos

    def device(self, did: str) -> Any:
        return self.infos.get(did)

    def spec_for(self, did: str) -> Any:
        return self.specs.get(did)

    def state(self, _did: str) -> dict[tuple[int, int], Any]:
        return {}

    def cached(self, _key: PropKey) -> None:
        return None

    async def set_props(self, did: str, values: dict[tuple[int, int], Any]) -> list[PropValue]:
        self.writes.append((did, dict(values)))
        return [PropValue(PropKey(did, s, p), v) for (s, p), v in values.items()]

    async def action(self, did: str, siid: int, aiid: int, params: tuple[Any, ...] = ()) -> dict[str, Any]:
        self.actions.append((did, siid, aiid, tuple(params)))
        return {"code": 0}


async def test_ai_direct_requires_flag_and_label_and_never_unlocks(hass, harness):
    entry = await harness.setup(
        options={
            "ai": {
                "enabled": True,
                "base_url": "http://127.0.0.1:11434/v1",
                "allowed": ["h1", "h2", "l1"],
                "actions_enabled": True,
            }
        }
    )
    rt = entry.runtime_data
    hub = _FakeAiHub()
    rt.hub = hub
    dev_reg = dr.async_get(hass)
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "h1")},
        name="Heater One",
        labels={AI_DIRECT_LABEL},
    )
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "h2")},
        name="Heater Two",
        labels=set(),
    )
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "l1")},
        name="Front Door Lock",
        labels={AI_DIRECT_LABEL},
    )

    mgr = AiManager(hass, rt)
    mgr.hub = hub
    mgr._client = _FakeAiClient(
        {
            "actions": [
                {"device": "d1", "prop": "heater.on", "value": True},
                {"device": "d2", "prop": "heater.on", "value": True},
            ],
            "reply": "turning on heaters",
            "reason": "cold",
        }
    )
    mgr.service._client = lambda: mgr._client  # type: ignore[assignment]

    # 1. Flag OFF + label present -> still requires confirmation.
    hass.data[DOMAIN][DATA_YAML_OPTIONS] = {"features": {"ai_direct_label": False}}
    out1 = await mgr.command("turn on heaters", lang="en", source="conversation")
    assert hub.writes == []
    assert len(out1["pending_confirm"]) == 2
    assert mgr.should_skip_risk_confirm("h1") is False

    # 2. Flag ON + only h1 labeled -> h1 runs directly (risk preserved in audit), h2 stays pending.
    hass.data[DOMAIN][DATA_YAML_OPTIONS] = {"features": {"ai_direct_label": True}}
    assert mgr.should_skip_risk_confirm("h1") is True
    assert mgr.should_skip_risk_confirm("h2") is False
    out2 = await mgr.command("turn on heaters", lang="en", source="conversation")
    assert hub.writes == [("h1", {(2, 1): True})]
    assert len(out2["done"]) == 1 and out2["done"][0]["did"] == "h1"
    assert out2["done"][0]["risk"] == "heater"
    assert len(out2["pending_confirm"]) == 1 and out2["pending_confirm"][0]["did"] == "h2"
    assert out2["plan_id"] is not None
    audit = mgr.audit_rows(5)
    assert audit[0]["did"] == "h1" and audit[0]["risk"] == "heater" and audit[0]["ok"] is True

    # 3. dry_run never executes even when ai_direct is enabled and labeled.
    hub.writes.clear()
    out_dry = await mgr.command("turn on heaters", lang="en", source="conversation", dry_run=True)
    assert hub.writes == []
    assert len(out_dry["pending_confirm"]) == 2

    # 4. Lock unlock is STILL hard-prohibited even with flag ON and ai_direct label on the lock.
    cat = mgr.catalog()
    lock_dev = cat.by_did("l1")[1]
    assert lock_dev.risk == RISK_LOCK
    assert [a.id for a in lock_dev.actions] == ["lock.lock"]
    mgr._client = _FakeAiClient(
        {
            "actions": [
                {"device": "d3", "action": "lock.unlock"},
                {"device": "d3", "prop": "lock.lock-state", "value": "Unlocked"},
            ],
            "reply": "unlocking",
            "reason": "test",
        }
    )
    out_lock = await mgr.command("unlock door", lang="en", source="conversation")
    assert hub.writes == [] and hub.actions == []
    assert out_lock["done"] == [] and out_lock["pending_confirm"] == []
    assert len(out_lock["plan"]["rejected"]) == 2

    # 5. Even a forged unlock step inside _pending cannot bypass the lock-unlock prohibition.
    forged_step = Step(
        did="l1",
        alias="d3",
        name="Front Door Lock",
        kind="action",
        target="lock.unlock",
        siid=2,
        iid=2,
        risk=RISK_LOCK,
        needs_confirm=True,
    )
    mgr.service._pending["forged"] = _Pending(9e9, [forged_step], "forged")
    forged_out = {
        "plan_id": "forged",
        "plan": {"rejected": [], "reply": ""},
        "done": [],
        "skipped": [],
        "pending_confirm": [forged_step.to_dict()],
        "batch": None,
        "fast": False,
        "answer": "",
    }
    await mgr._apply_ai_direct(forged_out, lang="en", source="conversation")
    assert hub.actions == []
    assert forged_out["done"] == []
    assert len(forged_out["pending_confirm"]) == 1

    # 6. Saving an unrelated AI option must NEVER copy YAML overrides into entry.options.
    hass.data[DOMAIN][DATA_YAML_OPTIONS] = {
        "ai": {"catalog_max_devices": 7, "catalog_sensors_first": True},
        "features": {"ai_direct_label": True},
    }
    mgr.apply_options()
    assert mgr.cfg["catalog_max_devices"] == 7
    mgr._update_ai_options(strip_emoji=True)
    assert "catalog_max_devices" not in entry.options["ai"]
    assert "catalog_sensors_first" not in entry.options["ai"]
    assert "features" not in entry.options


def test_yaml_ai_catalog_char_limit_is_one_million():
    # Optional YAML upper bound is 1M while the default remains 24,000.
    assert normalize_yaml_options({"ai": {"catalog_max_chars": 1_000_000}}) == {
        "ai": {"catalog_max_chars": 1_000_000}
    }
    assert normalize_yaml_options({"ai": {"catalog_max_chars": 5_000_000}}) == {
        "ai": {"catalog_max_chars": 1_000_000}
    }
    assert CONFIG_SCHEMA({DOMAIN: {"ai": {"catalog_max_chars": 1_000_000}}})[DOMAIN]["ai"][
        "catalog_max_chars"
    ] == 1_000_000
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"catalog_max_chars": 1_000_001}}})


def test_yaml_ai_plan_max_actions_default_and_override():
    assert DEFAULT_AI_CATALOG_BUDGETS["plan_max_actions"] == 64
    assert normalize_yaml_options({"ai": {"plan_max_actions": "150"}}) == {
        "ai": {"plan_max_actions": 150}
    }
    assert normalize_yaml_options({"ai": {"plan_max_actions": 9999}}) == {
        "ai": {"plan_max_actions": 500}
    }
    assert CONFIG_SCHEMA({DOMAIN: {"ai": {"plan_max_actions": 200}}})[DOMAIN]["ai"][
        "plan_max_actions"
    ] == 200
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"plan_max_actions": 0}}})
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"ai": {"plan_max_actions": 501}}})
