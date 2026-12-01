"""Config entry setup runs the real stack (build_stack -> router -> Hub) with fake transports."""
from __future__ import annotations

from unihome.core.types import TransportKind

from .conftest import DOMAIN, light_info, plug_info


async def test_local_xiaomihub_devices_become_entities(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()],
                state={("1001", 2, 1): True, ("1001", 2, 2): 50, ("1002", 2, 1): False})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()

    rt = entry.runtime_data
    assert rt.stack.started
    assert harness.transports[TransportKind.XIAOMIHUB].started
    # detection was a loopback probe only
    assert harness.probes == [("127.0.0.1", 1883)]
    assert set(rt.hub.devices) == {"1001", "1002"}

    ents = harness.entities(entry)
    assert {"1001_light_2", "1002_switch_2", "1002_sensor_3_2", "1001_select_3_1",
            "1001_button_3_1"} <= set(ents)
    lamp = ents["1001_light_2"]
    assert lamp.is_on is True            # initial refresh read the state
    assert lamp.brightness is not None
    assert lamp.device_info["identifiers"] == {(DOMAIN, "1001")}
    assert lamp.available


async def test_nothing_found_still_loads(hass, harness):
    entry = await harness.setup()
    rt = entry.runtime_data
    assert rt.hub.devices == {}
    rows = {r["kind"]: r for r in rt.status()["transports"]}
    assert rows["xiaomihub"]["enabled"] is False
    assert "nothing listening" in rows["xiaomihub"]["reason"]
    assert rows["cloud_http"]["reason"] == "not logged in to the cloud"
    assert rows["central_mips"]["reason"] == "no central hub announced on the network"


async def test_transport_switched_off_in_settings(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"transports": {"xiaomihub": {"enabled": False}}})
    rt = entry.runtime_data
    assert TransportKind.XIAOMIHUB not in harness.transports
    rows = {r["kind"]: r for r in rt.status()["transports"]}
    assert rows["xiaomihub"]["source"] == "config"
    assert harness.probes == []


async def test_xiaomihub_host_setting_is_probed(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("192.0.2.5", 18883))
    entry = await harness.setup(options={"xiaomihub": {"host": "192.0.2.5", "mqtt_port": 18883}})
    assert harness.probes == [("192.0.2.5", 18883)]
    assert harness.transports[TransportKind.XIAOMIHUB].ctx_options == {"host": "192.0.2.5", "port": 18883}
    assert "1001" in entry.runtime_data.hub.devices


async def test_unload_stops_stack_and_entities(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    t = harness.transports[TransportKind.XIAOMIHUB]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not t.started
    assert not rt.stack.started
    assert entry.runtime_data is None
    assert "unihome" not in hass.data.get("_panels", {})


async def test_panel_registered(hass, harness):
    await harness.setup()
    panel = hass.data["_panels"]["unihome"]
    assert panel["webcomponent_name"] == "unihome-panel"
    assert panel["require_admin"] is True
    assert hass.http.static[0].url_path == "/unihome_static"
    assert hass.http.static[0].cache_headers is False
    assert hass.http.static[1].url_path.startswith("/unihome_static/")
    assert hass.http.static[1].cache_headers is True
    assert panel["module_url"] == f"{hass.http.static[1].url_path}/unihome-panel.js"
