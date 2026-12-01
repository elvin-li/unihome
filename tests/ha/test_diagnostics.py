"""Diagnostics download: full picture, no secrets."""
from __future__ import annotations

import json

from unihome.core.types import TransportKind

from custom_components.unihome.diagnostics import (
    REDACTED,
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
    redact,
)

from .conftest import DOMAIN, FAKE_TOKEN, light_info

FAKE_BINDKEY = "ffeeddccbbaa99887766554433221100"


async def test_entry_diagnostics_redacts_tokens_and_keys(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(token=FAKE_TOKEN, mac="AA:BB:CC:00:11:22")],
                state={("1001", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"bindkeys": {"A4:C1:38:00:00:01": FAKE_BINDKEY}})
    import logging

    logging.getLogger("unihome.x").warning("using token %s", FAKE_TOKEN)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag, default=str)
    assert FAKE_TOKEN not in text
    assert FAKE_BINDKEY not in text
    assert "AA:BB:CC:00:11:22" not in text
    assert diag["entry"]["options"]["bindkeys"] == REDACTED
    dev = diag["devices"][0]
    assert dev["did"] == "1001" and dev["token"] == REDACTED and dev["sources"] == ["xiaomihub"]
    assert diag["status"]["devices"] == 1
    assert any(r["kind"] == "xiaomihub" for r in diag["stack"]["transports"])


async def test_device_diagnostics(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(token=FAKE_TOKEN)], state={("1001", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    from homeassistant.helpers import device_registry as dr

    dev = dr.async_get(hass).async_get_device({(DOMAIN, "1001")})
    diag = await async_get_device_diagnostics(hass, entry, dev)
    assert diag["state"]["2.1"] is True
    assert diag["token"] == REDACTED


def test_redact_nested_and_free_text():
    out = redact({"a": [{"ssecurity": "x"}], "msg": f"token={FAKE_TOKEN}", "central": {"key_pem": "k"},
                  "empty_token": {"token": None}})
    assert out["a"][0]["ssecurity"] == REDACTED
    assert FAKE_TOKEN not in out["msg"]
    assert out["central"]["key_pem"] == REDACTED
    assert out["empty_token"]["token"] is None


async def test_diagnostics_include_router_stats_and_mask_ips(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(token=FAKE_TOKEN)], state={("1001", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"ble_bindkeys": {"A4:C1:38:00:00:01": FAKE_BINDKEY}})
    lamp = harness.entities(entry)["1001_light_2"]
    await lamp.async_turn_on()                 # one routed write -> router metrics
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert FAKE_BINDKEY not in json.dumps(diag, default=str)
    assert diag["entry"]["options"]["ble_bindkeys"] == REDACTED
    assert any(p["name"] == "xiaomihub" for p in diag["paths"])
    assert "xiaomihub" in diag["status"]["router_metrics"]
    dev = diag["devices"][0]
    assert dev["ip"] == "192.0.2.x"
    assert dev["route"]["path"] == "xiaomihub"
    assert dev["path_metrics"]["xiaomihub"]["ok"] >= 1
    from homeassistant.helpers import device_registry as dr

    d = dr.async_get(hass).async_get_device({(DOMAIN, "1001")})
    one = await async_get_device_diagnostics(hass, entry, d)
    assert one["customizes"]["matched"] in (True, False)
    assert any(e["entity_key"] == "light_2" for e in one["entity_list"])


def test_redact_masks_host_lists_and_aqara_lan_key():
    out = redact({"aqara": {"hosts": ["10.1.2.3", "hub.lan", 7], "lan_password": "fake-lan-key",
                            "enabled": True}})
    assert out["aqara"]["hosts"] == ["10.1.2.x", "hub.lan", 7]
    assert out["aqara"]["lan_password"] == REDACTED and out["aqara"]["enabled"] is True


def test_redact_counts_stay_and_macs_go():
    out = redact({"with_token": 3, "note": "seen AA:BB:CC:00:11:22", "host": "10.1.2.3", "my_token": "abc"})
    assert out["with_token"] == 3 and "AA:BB" not in out["note"]
    assert out["host"] == "10.1.2.x" and out["my_token"] == REDACTED
