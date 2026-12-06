"""P0-5: import filters and the home picker, stored in entry options, applied live."""
from __future__ import annotations

import pytest

from custom_components.unihome.core import filters as flt
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import light_info, plug_info


def dev(did, model="fake.plug.v1", home="", room="", protocol="wifi", **kw):
    extra = {k: v for k, v in (("home", home), ("room", room)) if v}
    return DeviceInfo(did=did, model=model, name=f"dev {did}", protocol=protocol, extra=extra, **kw)


DEVS = [
    dev("1", home="Flat", room="Study", model="m.a"),
    dev("2", home="Flat", room="Kitchen", model="m.b", protocol="ble"),
    dev("3", home="Cottage", room="Study", model="m.a"),
    dev("4", model="m.c"),                                     # LAN only, no home
    dev("5", home="Cottage", room="Garden", model="m.b", protocol="zigbee"),
]


def keep(f):
    return flt.included(DEVS, flt.normalize(f))


def test_default_keeps_everything():
    assert keep(None) == {"1", "2", "3", "4", "5"}
    assert flt.is_default(flt.normalize({}))


def test_home_picker_keeps_devices_without_home():
    assert keep({"homes": ["Flat"]}) == {"1", "2", "4"}


@pytest.mark.parametrize("logic,want", [("or", {"1", "3", "2", "5"}), ("and", {"1", "3"})])
def test_include_or_and(logic, want):
    f = {"rooms": {"mode": "include", "items": ["Study"]},
         "models": {"mode": "include", "items": ["m.a", "m.b"]}, "logic": logic}
    assert keep(f) == want


def test_exclude_categories_and_logic():
    f = {"connection": {"mode": "exclude", "items": ["ble"]},
         "devices": {"mode": "exclude", "items": ["3"]}}
    assert keep(f) == {"1", "4", "5"}
    f["logic"] = "and"          # excluded only when BOTH match: nothing is ble and did 3
    assert keep(f) == {"1", "2", "3", "4", "5"}


def test_include_then_exclude():
    f = {"homes": ["Cottage"], "rooms": {"mode": "include", "items": ["Study", "Garden"]},
         "models": {"mode": "exclude", "items": ["m.b"]}}
    assert keep(f) == {"3"}


@pytest.mark.parametrize("bad", [
    {"rooms": {"mode": "maybe", "items": []}},
    {"logic": "xor"},
    {"weird": 1},
    {"homes": "Flat"},
    {"models": {"mode": "include", "items": [True]}},
    {"devices": {"mode": "include", "items": ["x" * 200]}},
])
def test_validation(bad):
    with pytest.raises(flt.FilterError):
        flt.normalize(bad)


def test_choices_counts():
    ch = flt.choices(DEVS)
    assert ch["homes"] == [{"value": "Cottage", "count": 2}, {"value": "Flat", "count": 2}]
    assert {"value": "Study", "count": 2} in ch["rooms"]
    assert {c["value"] for c in ch["connection"]} == {"wifi", "ble", "zigbee"}
    assert len(ch["devices"]) == 5


# ------------------------------------------------------------------ HA integration

@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [
        light_info(extra={"room": "Study", "home": "Flat"}),
        plug_info(extra={"room": "Kitchen", "home": "Flat"}),
        DeviceInfo(did="blt.9", model="fake.plug.v1", name="Thermo", mac="a4:c1:38:00:00:09",
                   protocol="ble", extra={"room": "Garden", "home": "Cottage"}),
    ])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"filters": {"devices": {"mode": "exclude", "items": ["1002"]}}})
    return entry


def _ha_dids(hass):
    from homeassistant.helpers import device_registry as dr

    return {next(iter(d.identifiers))[1] for d in dr.async_get(hass).devices.values()}


async def test_excluded_at_setup_has_no_device_no_entities_no_poll(hass, harness, loaded):
    rt = loaded.runtime_data
    assert rt.excluded == {"1002"}
    assert "1002" not in _ha_dids(hass) and "1001" in _ha_dids(hass)
    assert not [u for u in harness.entities(loaded) if u.startswith("1002_")]
    assert "1002" not in rt.manager.descs
    rt.stack.transports[0].push = False      # make every device a poll candidate
    calls = []
    orig = rt.hub.refresh

    async def spy(did, **kw):
        calls.append(did)
        return await orig(did, **kw)

    rt.hub.refresh = spy
    await rt.async_poll_once()
    assert "1002" not in calls and "1001" in calls


async def test_preview_counts_without_saving(hass, loaded, ws):
    _, _, res = await ws("unihome/filters_get")
    assert res["preview"]["total"] == 3 and res["preview"]["included"] == 2
    assert {h["value"] for h in res["choices"]["homes"]} == {"Flat", "Cottage"}
    _, _, pv = await ws("unihome/filters_preview", filters={"homes": ["Cottage"]})
    assert pv["included"] == 1 and pv["included_dids"] == ["blt.9"]
    assert loaded.options["filters"]["devices"]["items"] == ["1002"]      # nothing saved
    _, _, err = await ws("unihome/filters_preview", filters={"logic": "nope"})
    assert err[0] == "invalid_filters"


async def test_set_applies_live_without_reload(hass, harness, loaded, ws):
    rt = loaded.runtime_data
    reloads = hass.config_entries.reloads
    _, _, res = await ws("unihome/filters_set", filters={"homes": ["Flat"]})
    assert res["preview"]["included"] == 2
    await hass.async_block_till_done()
    assert hass.config_entries.reloads == reloads and loaded.runtime_data is rt
    assert rt.excluded == {"blt.9"}
    assert "1002" in _ha_dids(hass) and "blt.9" not in _ha_dids(hass)
    assert [u for u in harness.entities(loaded) if u.startswith("1002_")]
    removed = [e for e in harness.entities(loaded).values() if e.did == "blt.9"]
    assert all(getattr(e, "removed", False) for e in removed)
    # an excluded device gets no state writes from pushes
    before = [getattr(e, "writes", 0) for e in removed]
    lamp = harness.transports[TransportKind.XIAOMIHUB]
    lamp.emit("blt.9", 2, 1, True)
    lamp.emit("1002", 2, 1, True)
    await hass.async_block_till_done()
    assert [getattr(e, "writes", 0) for e in removed] == before


async def test_devices_payload_flags_excluded(hass, loaded, ws):
    _, _, res = await ws("unihome/devices")
    by = {d["did"]: d for d in res["devices"]}
    assert by["1002"]["excluded"] is True and by["1001"]["excluded"] is False
    _, _, st = await ws("unihome/status")
    assert st["excluded"] == 1
    assert st["counts"]["devices"] == 2
    xh = next(r for r in st["transports"] if r["name"] == "xiaomihub")
    assert xh["devices"] == 2
    assert res["rooms"] == ["Garden", "Study"]


async def test_live_filter_updates_status_counts_and_transport_subscriptions(hass, harness, loaded, ws):
    from unittest.mock import AsyncMock, MagicMock
    from unihome.core.bus import EventBus
    from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
    from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport

    sub_events = []
    loaded.runtime_data.panel_subscribe(sub_events.append)
    _, _, res = await ws("unihome/filters_set", filters={"devices": {"mode": "exclude", "items": ["1002", "blt.9"]}})
    assert res["preview"]["included"] == 1
    await hass.async_block_till_done()
    _, _, st = await ws("unihome/status")
    assert st["counts"]["devices"] == 1
    assert st["excluded"] == 2
    xh = next(r for r in st["transports"] if r["name"] == "xiaomihub")
    assert xh["devices"] == 1
    assert any(
        ev.get("event") == "status" and ev["data"]["counts"]["devices"] == 1
        for ev in sub_events
    )

    # Transport-level MQTT exclusion: CloudMqttTransport & CentralMipsTransport
    mqtt_client = MagicMock()
    mqtt_client.connected = True
    mqtt_client.subscribe = AsyncMock()
    mqtt_client.subscribe_many = AsyncMock()
    mqtt_client.unsubscribe = AsyncMock()
    oauth = MagicMock()
    oauth.endpoints.mqtt_host = "mqtt.example.invalid"
    oauth.endpoints.mqtt_port = 8883
    oauth.endpoints.mqtt_tls = False
    ct = CloudMqttTransport(EventBus(), oauth, initial_dids=["1001", "1002"], client_factory=lambda *a, **k: mqtt_client)
    await ct.watch(["1001", "1002"])
    assert ct.watched == frozenset({"1001", "1002"})
    await ct.set_excluded(["1002"])
    assert ct.watched == frozenset({"1001"})
    assert mqtt_client.unsubscribe.await_count == 3
    await ct.set_excluded([])
    assert ct.watched == frozenset({"1001", "1002"})

    cm = CentralMipsTransport(EventBus(), CentralMipsConfig(host="10.0.0.2"))
    cm._mqtt = MagicMock()
    cm._mqtt.connected = True
    cm._mqtt.subscribe = AsyncMock()
    cm._mqtt.unsubscribe = AsyncMock()
    cm.state = "connected"
    cm._devices = {
        "1001": DeviceInfo(did="1001", model="fake.plug.v1", name="dev 1001", extra={"pushAvailable": True}),
        "1002": DeviceInfo(did="1002", model="fake.plug.v1", name="dev 1002", extra={"pushAvailable": True}),
    }
    await cm.set_excluded(["1002"])
    assert cm._subscribed == {"1001"} and cm.can_reach("1002") is False
    await cm.set_excluded([])
    assert cm._subscribed == {"1001", "1002"} and cm.can_reach("1002") is True


async def test_set_rejects_bad_filters(hass, loaded, ws):
    _, _, err = await ws("unihome/filters_set", filters={"rooms": {"mode": "x", "items": []}})
    assert err[0] == "invalid_filters"
