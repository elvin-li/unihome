"""Model-scoped unique_id migration for the XG3 9d98b3a key renames (issue #142)."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from custom_components.unihome.migration import legacy
from custom_components.unihome.migration.legacy import MODEL_KEY_RENAMES, async_migrate_unique_ids
from unihome.core.types import DeviceInfo
from unihome.transports.gateway_root.converters import catalog

from .conftest import DOMAIN


@pytest.mark.parametrize(("model", "old", "new"), MODEL_KEY_RENAMES)
def test_rows_match_the_shipped_catalog(model, old, new):
    prof = catalog.profile(model)
    assert prof is not None
    attrs = {c.attr for c in prof.spec if c.domain}
    assert new in attrs and old not in attrs


def test_rows_are_unique_and_never_chain():
    seen = {(m, o) for m, o, _n in MODEL_KEY_RENAMES}
    assert len(seen) == len(MODEL_KEY_RENAMES)
    assert not {(m, n) for m, _o, n in MODEL_KEY_RENAMES} & seen


def test_registry_model_parsing():
    dev = SimpleNamespace(model="Xiaomi Smart Wall Switch Pro (2 Gang) (xiaomi.switch.2wpro2)")
    assert legacy._registry_model(dev) == "xiaomi.switch.2wpro2"
    assert legacy._registry_model(SimpleNamespace(model="yeelink.light.bulb1")) == "yeelink.light.bulb1"
    assert legacy._registry_model(SimpleNamespace(model=None)) == ""


def test_catalog_keys_cover_the_whole_profile():
    assert {9387, 12594} <= legacy._catalog_keys(("12594",))
    assert 21504 in legacy._catalog_keys(("xiaomi.switch.2wpro2",))
    assert 17768 not in legacy._catalog_keys(("xiaomi.switch.2wpro2",))


def _setup(hass, rows):
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, unique_id=DOMAIN)
    hass.config_entries.entries[entry.entry_id] = entry
    dev_reg, reg = dr.async_get(hass), er.async_get(hass)
    out = {}
    for did, model, key, platform in rows:
        dev = dev_reg.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, did)},
                                          model=model)
        out[(did, key)] = reg.async_get_or_create(platform, DOMAIN, f"{did}_{key}", config_entry=entry,
                                                  device_id=dev.id, suggested_object_id=f"{did}_{key}")
    return entry, reg


async def test_migration_is_model_scoped_idempotent_and_keeps_entity_ids(hass, caplog):
    entry, reg = _setup(hass, [
        ("m1", "Yeelight Bulb (yeelink.light.bulb1)", "night_light_switch", "switch"),
        ("m2", "xiaomi.switch.2wpro2", "channel_1", "switch"),
        ("m2", "xiaomi.switch.2wpro2", "led", "switch"),
        ("m3", "xiaomi.switch.w2b", "channel_1", "switch"),            # UniHome key kept
        ("m4", "lumi.plug", "occupy", "binary_sensor"),                # other model: not ours
        ("m5", "Presence (linp.sensor_occupy.hb01)", "not_occupancy_duration", "sensor"),
        ("m5", "Presence (linp.sensor_occupy.hb01)", "absence_duration", "sensor"),   # target taken
    ])
    before = {e.unique_id: e.entity_id for e in reg.entities.values()}
    with caplog.at_level(logging.WARNING, logger=legacy.__name__):
        n = await async_migrate_unique_ids(hass, entry)
    assert n == 3
    uid = {e.entity_id: e.unique_id for e in reg.entities.values()}
    assert uid[before["m1_night_light_switch"]] == "m1_night_light"
    assert uid[before["m2_channel_1"]] == "m2_switch_1"
    assert uid[before["m2_led"]] == "m2_indicator_light"
    assert uid[before["m3_channel_1"]] == "m3_channel_1"
    assert uid[before["m4_occupy"]] == "m4_occupy"
    assert uid[before["m5_not_occupancy_duration"]] == "m5_not_occupancy_duration"
    assert "m5_absence_duration already exists" in caplog.text
    assert await async_migrate_unique_ids(hass, entry) == 0


async def test_runtime_pdid_scopes_rows_when_the_registry_has_no_model(hass):
    entry, reg = _setup(hass, [("m6", "", "target_temp", "number"), ("m7", "", "target_temp", "number")])
    devices = {"m6": DeviceInfo(did="m6", model="", extra={"pdid": 21667})}
    entry.runtime_data = SimpleNamespace(hub=SimpleNamespace(device=devices.get))
    assert await async_migrate_unique_ids(hass, entry) == 1
    assert reg.async_get_entity_id("number", DOMAIN, "m6_ac_target_temp") is not None
    assert reg.async_get_entity_id("number", DOMAIN, "m7_target_temp") is not None
    # the new key ends with the old one; a second run must not stack the prefix
    assert await async_migrate_unique_ids(hass, entry) == 0
