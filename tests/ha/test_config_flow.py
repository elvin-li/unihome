"""One-step config flow (cloud login or local only) and browse-only zeroconf discovery."""
from __future__ import annotations

from dataclasses import dataclass

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.data_entry_flow import AbortFlow

from custom_components.unihome.config_flow import UniHomeConfigFlow

from .conftest import DOMAIN


def make_flow(hass) -> UniHomeConfigFlow:
    flow = UniHomeConfigFlow()
    flow.hass = hass
    flow.context = {}
    return flow


async def test_form_has_mode_and_esphome_fields(hass):
    res = await make_flow(hass).async_step_user()
    assert res["type"] == "form" and res["step_id"] == "user"
    assert [getattr(k, "key", k) for k in res["data_schema"].schema] == ["mode", "enable_esphome"]


_LOCAL_TRANSPORTS = {"cloud_http": {"enabled": False}, "cloud_mqtt": {"enabled": False}}


async def test_create_entry_local(hass):
    res = await make_flow(hass).async_step_user({"mode": "local"})
    assert res["type"] == "create_entry"
    assert res["data"] == {"mode": "local"}
    assert res["options"] == {"transports": _LOCAL_TRANSPORTS}
    assert res["unique_id"] == DOMAIN


async def test_create_entry_local_esphome_disabled(hass):
    res = await make_flow(hass).async_step_user({"mode": "local", "enable_esphome": False})
    assert res["type"] == "create_entry"
    assert res["data"] == {"mode": "local"}
    assert res["options"] == {"transports": _LOCAL_TRANSPORTS, "esphome": {"enabled": False}}


async def test_cloud_goes_to_qr_step(hass):
    # R5 P1-5: cloud mode shows the QR login next (tests/xd/test_flow_login.py covers it)
    flow = make_flow(hass)
    flow._login_account = object()          # start fails: form with cannot_connect, no crash
    res = await flow.async_step_user({"mode": "cloud"})
    assert res["type"] == "form" and res["step_id"] == "cloud_qr"
    assert res["errors"] == {"base": "cannot_connect"}


async def test_invalid_mode(hass):
    res = await make_flow(hass).async_step_user({"mode": "weird"})
    assert res["errors"] == {"base": "invalid_mode"}


async def test_single_instance(hass):
    hass.config_entries.entries["x"] = ConfigEntry(DOMAIN, data={"mode": "local"}, unique_id=DOMAIN)
    res = await make_flow(hass).async_step_user()
    assert res == {"type": "abort", "reason": "single_instance_allowed"}


@dataclass
class Discovery:
    host: str
    port: int
    name: str = "central._miot-central._tcp.local."


async def test_zeroconf_adds_central_host_to_existing_entry(hass):
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, unique_id=DOMAIN)
    hass.config_entries.entries[entry.entry_id] = entry
    res = await make_flow(hass).async_step_zeroconf(Discovery("192.0.2.30", 8883))
    assert res["reason"] == "already_configured"
    assert entry.options["central_hosts"] == [{"host": "192.0.2.30", "port": 8883}]
    await make_flow(hass).async_step_zeroconf(Discovery("192.0.2.30", 8883))
    assert len(entry.options["central_hosts"]) == 1
    # Manual entry with extra name/manual keys is also not duplicated by zeroconf
    entry.options = {"central_hosts": [{"host": "192.0.2.31", "port": 18883, "name": "Hub31", "manual": True}]}
    await make_flow(hass).async_step_zeroconf(Discovery("192.0.2.31", 18883))
    assert len(entry.options["central_hosts"]) == 1


async def test_zeroconf_new_install_shows_the_one_step_form(hass):
    flow = make_flow(hass)
    res = await flow.async_step_zeroconf(Discovery("192.0.2.30", 8883))
    assert res["type"] == "form"
    res = await flow.async_step_user({"mode": "local"})
    assert res["options"] == {
        "transports": _LOCAL_TRANSPORTS,
        "central_hosts": [{"host": "192.0.2.30", "port": 8883}],
    }


async def test_zeroconf_without_host(hass):
    res = await make_flow(hass).async_step_zeroconf(Discovery("", 0))
    assert res["reason"] == "no_host"


async def test_unique_id_guard(hass):
    flow = make_flow(hass)
    hass.config_entries.entries["y"] = ConfigEntry(DOMAIN, unique_id=DOMAIN)
    await flow.async_set_unique_id(DOMAIN)
    with pytest.raises(AbortFlow):
        flow._abort_if_unique_id_configured()


def test_manifest_and_strings():
    import json
    from pathlib import Path

    base = Path(__file__).parents[2] / "custom_components" / "unihome"
    man = json.loads((base / "manifest.json").read_text())
    assert man["config_flow"] is True and man["domain"] == DOMAIN
    assert man["zeroconf"] == ["_miot-central._tcp.local.", "_aqara._tcp.local.", "_aqara-setup._tcp.local."]
    for name in ("strings.json", "translations/en.json", "translations/zh-Hans.json"):
        doc = json.loads((base / name).read_text(encoding="utf-8"))
        assert set(doc["services"]) == {"send_command", "call_action", "set_property",
                                        "get_property", "request_api", "get_token", "get_bindkey",
                                        "renew_devices", "refresh_spec", "intelligent_speaker",
                                        "gateway_control", "migrate_takeover", "migrate_restore",
                                        "ai_command"}
        assert "user" in doc["config"]["step"]


async def test_options_flow_points_to_panel_and_changes_nothing(hass):
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={"poll_interval": 30})
    flow = UniHomeConfigFlow.async_get_options_flow(entry)
    res = await flow.async_step_init()
    assert res["type"] == "form" and res["description_placeholders"] == {"panel": "/unihome"}
    res = await flow.async_step_init({})
    assert res["type"] == "create_entry" and res["data"] == {"poll_interval": 30}


async def test_cloud_qr_skips_broken_xiaomi_home_import(hass):
    flow = make_flow(hass)

    class _Acc:
        client_id = "cid-1"
        data = {}

        async def async_import_xiaomi_home(self):
            raise RuntimeError("corrupt storage")

        async def async_login_start(self, region, method):
            return {"flow_id": "f1", "qr_image_url": "https://example.invalid/qr.png", "url": "https://example.invalid"}

    flow._login_client_id = "cid-1"
    flow._login_account = _Acc()
    res = await flow.async_step_cloud_qr()
    assert res["type"] == "form" and res["step_id"] == "cloud_qr" and res["errors"] == {}


async def test_cloud_qr_aborts_cleanly_when_core_missing(hass, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _fail_core(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "unihome.transports.cloud.account":
            raise ImportError("missing unihome")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _fail_core)
    res = await make_flow(hass).async_step_cloud_qr()
    assert res == {"type": "abort", "reason": "core_missing"}


async def test_user_step_aborts_cleanly_when_core_missing(hass, monkeypatch):
    from custom_components.unihome import config_flow as cf

    monkeypatch.setattr(cf, "ensure_core_importable", lambda: False)
    res = await make_flow(hass).async_step_user()
    assert res == {"type": "abort", "reason": "core_missing"}
