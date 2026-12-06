"""Tests for UniHome zero-overhead multi-protocol Ecosystem Hub."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from custom_components.unihome import ecosystems as eco_mod
from custom_components.unihome.const import DEFAULT_OPTIONS, DOMAIN, LIVE_KEYS
from custom_components.unihome.ws import ws_ecosystem_action
from unihome.platforms.esphome import EspHomeManager


class _DevReg:
    def __init__(self, devices: dict[str, SimpleNamespace]) -> None:
        self.devices = devices


def _make_dev(
    dev_id: str,
    entry_ids: list[str],
    name: str,
    *,
    identifiers=(),
    manufacturer: str = "",
    model: str = "",
    configuration_url: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=dev_id,
        disabled_by=None,
        config_entries=entry_ids,
        identifiers=set(identifiers),
        connections=set(),
        name=name,
        name_by_user=None,
        manufacturer=manufacturer,
        model=model,
        sw_version="1.0",
        configuration_url=configuration_url,
    )


def _setup_fake_ha(monkeypatch) -> tuple[SimpleNamespace, dict[str, int]]:
    from homeassistant.helpers import device_registry as dr_mod
    from homeassistant.helpers import entity_registry as er_mod

    entries = [
        SimpleNamespace(entry_id="e_otbr", domain="otbr", title="OpenThread BR", source="user", disabled_by=None, data={"url": "http://127.0.0.1:8081"}),
        SimpleNamespace(entry_id="e_zha", domain="zha", title="ZHA SkyConnect", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_deconz", domain="deconz", title="ConBee", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_mqtt", domain="mqtt", title="Mosquitto", source="user", disabled_by=None, data={"broker": "127.0.0.1", "port": 1883}),
        SimpleNamespace(entry_id="e_aq", domain="aqara_gateway", title="Aqara G2H", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_mat", domain="matter", title="Matter Server", source="user", disabled_by=None, data={"url": "ws://127.0.0.1:5580/ws"}),
        SimpleNamespace(entry_id="e_hkc", domain="homekit_controller", title="Nanoleaf", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_hkb", domain="homekit", title="HASS Bridge", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_bt", domain="bthome", title="BTHome", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_sb", domain="switchbot", title="SwitchBot", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_hue", domain="hue", title="Hue Bridge", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_sh", domain="shelly", title="Shelly Plug", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_wled", domain="wled", title="WLED Strip", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_tuya", domain="tuya", title="Tuya Cloud", source="user", disabled_by=None, data={}),
        SimpleNamespace(entry_id="e_ign", domain="hue", title="Ignored Hue", source="ignore", disabled_by=None, data={}),
    ]
    devices = {
        "d_thr": _make_dev("d_thr", ["e_otbr"], "Border Router", manufacturer="OpenThread", model="OTBR"),
        "d_zha": _make_dev("d_zha", ["e_zha"], "ZHA Contact", manufacturer="LUMI", model="lumi.sensor_magnet"),
        "d_z2m": _make_dev("d_z2m", ["e_mqtt"], "Z2M Relay", identifiers={("mqtt", "zigbee2mqtt_0x1234")}, manufacturer="Aqara", model="T1"),
        "d_dcz": _make_dev("d_dcz", ["e_deconz"], "deCONZ Dimmer", manufacturer="IKEA", model="TRADFRI"),
        "d_aq": _make_dev("d_aq", ["e_aq"], "Aqara Cam", manufacturer="Aqara", model="G2H"),
        "d_mat": _make_dev("d_mat", ["e_mat"], "Eve Energy", manufacturer="Eve", model="Energy"),
        "d_hkl": _make_dev("d_hkl", ["e_hkc"], "HomeKit Desk Light", manufacturer="Nanoleaf", model="A19"),
        "d_hkc": _make_dev("d_hkc", ["e_hkb"], "HomeKit Cam", manufacturer="Apple", model="BridgeCam"),
        "d_bt": _make_dev("d_bt", ["e_bt"], "BTHome Temp", manufacturer="Shelly", model="SBBT"),
        "d_sb": _make_dev("d_sb", ["e_sb"], "SwitchBot Bot", manufacturer="Woan", model="Bot"),
        "d_mqtt": _make_dev("d_mqtt", ["e_mqtt"], "Tasmota Plug", identifiers={("mqtt", "tasmota_01")}, manufacturer="Tasmota", model="Generic"),
        "d_hue": _make_dev("d_hue", ["e_hue"], "Hue Play", manufacturer="Signify", model="LCT024"),
        "d_sh": _make_dev("d_sh", ["e_sh"], "Shelly 1PM", manufacturer="Shelly", model="SHPLG-S"),
        "d_wled": _make_dev("d_wled", ["e_wled"], "Desk WLED", manufacturer="WLED", model="ESP32"),
        "d_tuya": _make_dev("d_tuya", ["e_tuya"], "Tuya Dehumidifier", manufacturer="Tuya", model="DH01"),
    }

    entity_calls: dict[str, int] = {}

    def _ents_for_dev(_reg, dev_id: str):
        entity_calls[dev_id] = entity_calls.get(dev_id, 0) + 1
        if dev_id in ("d_aq", "d_hkc"):
            return [SimpleNamespace(entity_id=f"camera.{dev_id}", name="Stream", original_name="Stream", domain="camera", disabled_by=None)]
        return [SimpleNamespace(entity_id=f"sensor.{dev_id}", name="State", original_name="State", domain="sensor", disabled_by=None)]

    monkeypatch.setattr(dr_mod, "async_get", lambda _h: _DevReg(devices))
    monkeypatch.setattr(er_mod, "async_get", lambda _h: SimpleNamespace(entities={}))
    monkeypatch.setattr(er_mod, "async_entries_for_device", _ents_for_dev, raising=False)

    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda dom=None: [e for e in entries if dom is None or e.domain == dom]),
        states=SimpleNamespace(get=lambda eid: SimpleNamespace(state="on", attributes={})),
    )
    return hass, entity_calls


def test_live_keys_and_defaults() -> None:
    assert "ecosystems" in LIVE_KEYS
    assert "ecosystems" in DEFAULT_OPTIONS


def test_single_pass_collects_all_protocols_and_redacts_secrets(monkeypatch) -> None:
    hass, entity_calls = _setup_fake_ha(monkeypatch)
    mgr = EspHomeManager(client_factory=lambda _s: None)
    opts = {
        "esphome": {"enabled": False},
        "aqara": {"enabled": True, "hosts": ["10.0.0.6"], "lan_password": "super-secret-lumi-key"},
        "aqara_hubs": [{"host": "10.0.0.6", "model": "lumi.gateway.aqcn02", "name": "Aqara Hub"}],
    }
    payload = eco_mod.build_ecosystems_payload(hass, mgr, opts, yaml_specs=[], versions={})
    assert "super-secret-lumi-key" not in repr(payload)

    protos = payload["protocols"]
    assert [d["id"] for d in protos["thread"]["devices"]] == ["d_thr"]
    assert {d["id"] for d in protos["zigbee"]["devices"]} == {"d_zha", "d_z2m", "d_dcz"}
    assert [d["id"] for d in protos["aqara"]["devices"]] == ["d_aq"]
    assert protos["aqara"]["config"]["has_password"] is True
    assert [d["id"] for d in protos["matter"]["devices"]] == ["d_mat"]
    assert {d["id"] for d in protos["homekit"]["devices"]} == {"d_hkl", "d_hkc"}
    assert {d["id"] for d in protos["ble"]["devices"]} == {"d_bt", "d_sb"}
    assert {d["id"] for d in protos["lan_iot"]["devices"]} == {"d_mqtt", "d_hue", "d_sh", "d_wled", "d_tuya"}

    # Cameras still includes aqara_gateway + HomeKit camera, and each device scanned ER only once!
    assert {d["id"] for d in payload["cameras"]} == {"d_aq", "d_hkc"}
    assert all(cnt == 1 for cnt in entity_calls.values())


def test_disabled_protocol_skips_collection_and_rejects_probe(monkeypatch) -> None:
    hass, _ = _setup_fake_ha(monkeypatch)
    mgr = EspHomeManager(client_factory=lambda _s: None)
    opts = {
        "esphome": {"enabled": False},
        "aqara": {"enabled": False, "hosts": ["10.0.0.6"], "lan_password": "pw"},
        "ecosystems": {"zigbee": {"enabled": False}, "thread": {"enabled": False}},
    }
    payload = eco_mod.build_ecosystems_payload(hass, mgr, opts, yaml_specs=[], versions={})
    assert payload["protocols"]["zigbee"]["enabled"] is False
    assert payload["protocols"]["zigbee"]["devices"] == []
    assert payload["protocols"]["thread"]["devices"] == []
    assert payload["protocols"]["aqara"]["enabled"] is False
    assert payload["protocols"]["aqara"]["devices"] == []


@pytest.mark.asyncio
async def test_probes_validation_and_ws_actions(monkeypatch) -> None:
    hass, _ = _setup_fake_ha(monkeypatch)

    async def _handle_otbr(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1024)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nleader")
        await writer.drain()
        writer.close()

    async def _handle_tcp(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    otbr_srv = await asyncio.start_server(_handle_otbr, "127.0.0.1", 0)
    tcp_srv = await asyncio.start_server(_handle_tcp, "127.0.0.1", 0)
    otbr_port = otbr_srv.sockets[0].getsockname()[1]
    tcp_port = tcp_srv.sockets[0].getsockname()[1]

    try:
        # 1) OTBR probe
        thr_res = await eco_mod.async_probe_protocol(
            hass,
            "thread",
            {"otbr_url": f"http://127.0.0.1:{otbr_port}"},
            {},
        )
        assert thr_res["reachable"] is True
        assert thr_res["state"] == "leader"

        # 2) Matter & MQTT TCP probes
        mat_res = await eco_mod.async_probe_protocol(
            hass,
            "matter",
            {"server_url": f"ws://127.0.0.1:{tcp_port}/ws"},
            {},
        )
        assert mat_res["reachable"] is True
        lan_res = await eco_mod.async_probe_protocol(
            hass,
            "lan_iot",
            {"mqtt_host": "127.0.0.1", "mqtt_port": tcp_port},
            {},
        )
        assert lan_res["reachable"] is True

        # 3) Fake IP & invalid URL scheme rejected
        with pytest.raises(ValueError):
            eco_mod.validate_protocol_config("matter", {"server_url": "ftp://10.0.0.1:21"})
        with pytest.raises(ValueError):
            eco_mod.validate_protocol_config("lan_iot", {"mqtt_host": "198.18.0.10", "mqtt_port": 1883})

        # 4) Websocket action end-to-end (toggle, save with Aqara secret preservation, probe when disabled)
        mgr = EspHomeManager(client_factory=lambda _s: None)
        entry = SimpleNamespace(
            entry_id="e_uni",
            domain=DOMAIN,
            options={
                "esphome": {"enabled": False},
                "aqara": {"enabled": None, "hosts": ["10.0.0.6"], "lan_password": "keep-this-password"},
                "ecosystems": {},
            },
        )
        rt = SimpleNamespace(
            entry=entry,
            esphome=mgr,
            stack=None,
            options=dict(entry.options),
            option=lambda k, d=None: rt.options.get(k, d),
        )

        def _update_entry(_e, *, options):
            entry.options = dict(options)
            rt.options = dict(options)

        entry.runtime_data = rt
        orig_entries = list(hass.config_entries.async_entries())
        hass.data[DOMAIN] = {"e_uni": rt}
        hass.config_entries = SimpleNamespace(
            async_entries=lambda dom=None: [entry] if dom == DOMAIN else [e for e in orig_entries if dom is None or e.domain == dom],
            async_update_entry=_update_entry,
        )
        results: list[tuple[int, dict]] = []
        errors: list[tuple[int, str, str]] = []
        conn = SimpleNamespace(
            send_result=lambda mid, res: results.append((mid, res)),
            send_error=lambda mid, code, msg: errors.append((mid, code, msg)),
        )

        await ws_ecosystem_action.__wrapped__.__wrapped__(
            hass,
            conn,
            {"id": 1, "type": "unihome/ecosystem_action", "protocol": "zigbee", "action": "toggle", "enabled": False},
        )
        assert results[-1][1]["protocols"]["zigbee"]["enabled"] is False
        assert results[-1][1]["protocols"]["zigbee"]["devices"] == []

        await ws_ecosystem_action.__wrapped__.__wrapped__(
            hass,
            conn,
            {"id": 2, "type": "unihome/ecosystem_action", "protocol": "zigbee", "action": "probe"},
        )
        assert errors[-1][:2] == (2, "protocol_disabled")

        await ws_ecosystem_action.__wrapped__.__wrapped__(
            hass,
            conn,
            {
                "id": 3,
                "type": "unihome/ecosystem_action",
                "protocol": "aqara",
                "action": "save",
                "enabled": "on",
                "config": {"hosts": "10.0.0.6, 10.0.0.9", "lan_password": "", "keep_password": True},
            },
        )
        assert entry.options["aqara"]["lan_password"] == "keep-this-password"
        assert entry.options["aqara"]["hosts"] == ["10.0.0.6", "10.0.0.9"]
        assert results[-1][1]["protocols"]["aqara"]["config"]["has_password"] is True
        assert "keep-this-password" not in repr(results[-1][1])
    finally:
        otbr_srv.close()
        tcp_srv.close()
        await otbr_srv.wait_closed()
        await tcp_srv.wait_closed()
