"""End-to-end (R8 wire3): device-list changes through the real stack give one HA notification
and ``unihome_device_added`` / ``unihome_device_removed`` bus events; reload keeps the list."""
from __future__ import annotations

import pytest

from custom_components.unihome.core import device_notices as dn

from .helpers import until
from .home import Home, device


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def async_fire(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))

    def dids(self, kind: str) -> list[str]:
        return sorted(d["did"] for t, d in self.events if t == kind)


@pytest.fixture
def home(hass, spec_loader):
    hass.bus = FakeBus()
    return Home(hass, spec_loader)


def notes(hass) -> dict:
    return hass.data.get("_notifications", {})


async def test_device_added_and_removed_after_list_changes(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    n = rt.notices
    assert await until(lambda: n.loaded)
    assert hass.bus.events == []                     # first run: the starting list is silent
    n._seed_until, n.debounce_s = None, 0.05
    cloud, hub = home.paths["cloud_http"], home.paths["xiaomihub"]
    del cloud.devices["1005"]                        # deleted in Mi Home: next cloud sync
    hub.devices["2001"] = device("2001", name="New Plug")   # paired on the hub
    cloud._announce()
    hub._announce()
    assert await until(lambda: notes(hass))
    assert hass.bus.dids(dn.EVENT_ADDED) == ["2001"]
    assert hass.bus.dids(dn.EVENT_REMOVED) == ["1005"]
    (note,) = notes(hass).values()
    assert "1 device added: New Plug" in note["message"] and "1 device removed:" in note["message"]

    # reload with the same home: the stored list is the baseline, nothing is announced again
    kind, dids, delay, push = home.layout["cloud_http"]
    home.layout["cloud_http"] = (kind, tuple(d for d in dids if d != "1005"), delay, push)
    kind, dids, delay, push = home.layout["xiaomihub"]
    home.layout["xiaomihub"] = (kind, (*dids, "2001"), delay, push)
    home.dids.append("2001")
    hass.bus.events.clear()
    await hass.config_entries.async_reload(entry.entry_id)
    rt2 = entry.runtime_data
    assert rt2 is not rt and await until(lambda: rt2.notices.loaded)
    assert rt2.notices._seed_until is None and "2001" in rt2.notices.known
    rt2.notices.debounce_s = 0.05
    home.paths["xiaomihub"]._announce()
    await hass.async_block_till_done()
    await rt2.notices.async_stop()
    assert hass.bus.events == []
