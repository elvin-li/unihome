"""PARITY P1-7 link statistics entities: last seen, active path, latency, failed requests and
RSSI where a receiver reports it; opt-in, diagnostic, follow traffic."""
from __future__ import annotations

from unihome.core.types import TransportKind

from .conftest import light_info, plug_info


async def _setup(harness, **opts):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info(extra={"rssi": -61})],
                state={("1001", 2, 1): True, ("1001", 2, 2): 50, ("1002", 2, 1): False})
    harness.probe_open.add(("127.0.0.1", 1883))
    return await harness.setup(options=opts)


async def test_off_by_default(hass, harness):
    entry = await _setup(harness)
    assert not [u for u in harness.entities(entry) if "_link_" in u]


async def test_link_stats_entities(hass, harness):
    entry = await _setup(harness, link_stats=True)
    rt = entry.runtime_data
    ents = harness.entities(entry)
    lamp = {u.split("_link_")[1]: e for u, e in ents.items() if u.startswith("1001_link_")}
    plug = {u.split("_link_")[1]: e for u, e in ents.items() if u.startswith("1002_link_")}
    assert set(lamp) == {"last_seen", "path", "latency", "failed"}
    assert set(plug) == set(lamp) | {"rssi"}
    assert all(str(e.entity_category) == "diagnostic" for e in lamp.values())

    await rt.async_set("1001", {(2, 1): False})
    assert lamp["path"].native_value == "xiaomihub"
    assert isinstance(lamp["latency"].native_value, float)
    assert lamp["failed"].native_value == 0
    assert plug["rssi"].native_value == -61 and plug["rssi"].native_unit_of_measurement == "dBm"

    assert lamp["last_seen"].native_value is None or lamp["last_seen"].native_value.tzinfo
    before = lamp["last_seen"].writes if hasattr(lamp["last_seen"], "writes") else 0
    harness.transports[TransportKind.XIAOMIHUB].emit("1001", 2, 2, 70)
    await hass.async_block_till_done()
    ts = lamp["last_seen"].native_value
    assert ts is not None and ts.tzinfo is not None
    assert lamp["last_seen"].__dict__.get("writes", 0) > before
