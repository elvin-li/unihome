"""P1-10: a device whose spec cannot be fetched still has an HA device, availability and a
"spec missing" diagnostic entity; diagnostics carry the model and urn for a report."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr

from custom_components.unihome.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import DOMAIN, light_info

ODD_URN = "urn:miot-spec-v2:device:heater:0000A0FF:odd-heater1:1"


def odd(**kw) -> DeviceInfo:
    base = dict(did="3001", model="odd.heater.v1", name="Odd Heater", urn=ODD_URN, protocol="wifi")
    base.update(kw)
    return DeviceInfo(**base)


async def test_device_without_spec_gets_diagnostic_entity(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), odd()],
                state={("1001", 2, 1): True, ("1001", 2, 2): 50})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    ents = harness.entities(entry)

    # the light is unaffected, the odd heater has exactly one diagnostic entity
    assert "1001_spec_missing" not in ents
    diag = ents["3001_spec_missing"]
    assert str(diag.entity_category) == "diagnostic"
    assert diag.native_value == "missing"
    attrs = diag.extra_state_attributes
    assert attrs["model"] == "odd.heater.v1" and attrs["urn"] == ODD_URN
    assert "not cached" in attrs["reason"] or "fetch" in attrs["reason"]
    assert [u for u in ents if u.startswith("3001_")] == ["3001_spec_missing"]

    # HA device exists and follows availability
    reg = dr.async_get(hass)
    assert reg.async_get_device(identifiers={(DOMAIN, "3001")}) is not None
    assert diag.available is True
    harness.transports[TransportKind.XIAOMIHUB].devices["3001"].online = False
    rt.hub.merge_devices(TransportKind.XIAOMIHUB, [odd(online=False)])
    assert diag.available is False

    # diagnostics: model, urn and the reason, for a report
    full = await async_get_config_entry_diagnostics(hass, entry)
    row = next(d for d in full["devices"] if d["did"] == "3001")
    assert row["model"] == "odd.heater.v1" and row["urn"] == ODD_URN
    assert row["has_spec"] is False and row["spec_error"]
    dev = reg.async_get_device(identifiers={(DOMAIN, "3001")})
    one = await async_get_device_diagnostics(hass, entry, dev)
    assert one["spec_error"] and one["urn"] == ODD_URN


async def test_refresh_spec_replaces_diagnostic_with_real_entities(hass, harness, spec_loader):
    # model known but no urn mapping yet (index fetch failed): spec missing at start
    urn = spec_loader._model_urn.pop("fake.plug.v1")
    harness.add(TransportKind.XIAOMIHUB, [odd(urn="", model="fake.plug.v1")])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    assert "3001_spec_missing" in harness.entities(entry)
    assert "fake.plug.v1" in rt.hub.spec_errors["3001"]

    # the index works again: refresh rebuilds real entities and drops the diagnostic
    spec_loader._model_urn["fake.plug.v1"] = urn
    res = await rt.async_refresh_spec(["3001"])
    await hass.async_block_till_done()
    assert res["failed"] == []
    keys = {d.key for d in rt.manager.descs["3001"]}
    assert keys and "spec_missing" not in keys
    assert "3001" not in rt.hub.spec_errors
